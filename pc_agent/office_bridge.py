"""
pc_agent/office_bridge.py - Active Microsoft Office Live COM Bridge
=================================================================
Safely inspects and edits currently open Microsoft Word, Excel, and PowerPoint
documents over Win32 COM (`pywin32`), with:
  - Strict `pythoncom.CoInitialize()` / `CoUninitialize()` lifecycle per worker thread
  - Foreground window class detection (`OpusApp`, `XLMAIN`, `PPTFrameClass`) and
    last-connected Office handle retention when focus moves into the AI Sidebar
  - Capped context readers to prevent token bloat
  - Safe allowlisted live actions supporting `'human'` (character/cluster/cell-by-cell
    via `human_actions.py`) and `'fast'` modes with `stop_event` checks
  - Word `UndoRecord` grouping for easy `Ctrl+Z` rollback
  - Deterministic safety checks blocking VBA/macro/shell execution and flagging
    destructive edits (slide delete, full replace, overwriting >1 non-empty Excel cells)
"""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

try:
    import human_actions as _ha
    import layout_spec_renderer as _lsr
except ImportError:
    from pc_agent import human_actions as _ha  # type: ignore
    from pc_agent import layout_spec_renderer as _lsr  # type: ignore


OFFICE_CLASS_MAP: Dict[str, str] = {
    "OpusApp": "word",
    "XLMAIN": "excel",
    "PPTFrameClass": "powerpoint",
}

COM_PROG_IDS: Dict[str, str] = {
    "word": "Word.Application",
    "excel": "Excel.Application",
    "powerpoint": "PowerPoint.Application",
}

ALLOWED_ACTIONS = frozenset({
    "answer",
    "confirm_needed",
    # Word (Rich & In-Place)
    "word_insert_at_cursor",
    "word_replace_selection",
    "word_append_paragraph",
    "word_append_rich",
    "word_edit_section",
    "word_find_replace",
    "word_edit_table",
    "word_reconcile_source",
    "word_reformat_doc",
    "word_replace_all_rich",
    "word_insert_table",
    "word_apply_khmer_font",
    # Excel
    "excel_write_formula",
    "excel_fill_cells",
    "excel_create_table",
    "excel_create_chart",
    "excel_format_range",
    # PowerPoint
    "ppt_edit_active_slide",
    "ppt_add_new_slide",
    "ppt_add_speaker_notes",
    "ppt_replace_slide_text",
})

_BLOCKED_ACTION_KEYWORDS = ("vba", "macro", "shell", "powershell", "cmd", "exec", "eval", "script", "registry")

MAX_WORD_SELECTION_CHARS = 3500
MAX_WORD_PREVIEW_CHARS = 3200
MAX_EXCEL_ROWS = 150
MAX_EXCEL_COLS = 20

DEFAULT_KHMER_BODY_FONT = "Khmer OS Battambang"
DEFAULT_KHMER_HEADING_FONT = "Khmer OS Moul Light"


# ---------------------------------------------------------------------------
# Khmer Complex-Script (`Bi`) Word Font Helper & Sticky Document Helpers
# ---------------------------------------------------------------------------

def apply_word_font(
    font_obj: Any,
    name: str,
    size_pt: Optional[float] = None,
    bold: Optional[bool] = None,
    italic: Optional[bool] = None,
    color_rgb: Optional[Tuple[int, int, int]] = None,
    ascii_name: Optional[str] = None,
) -> None:
    """
    Sets BOTH Latin (`Name`, `Size`, `Bold`, `Italic`) AND Complex Script / Khmer
    (`NameBi`, `SizeBi`, `BoldBi`, `ItalicBi`) properties on a Word COM `Font` object
    so Khmer titles/headings render at the EXACT intended size (never smaller than body!).
    """
    if font_obj is None:
        return
    clean_name = str(name or DEFAULT_KHMER_BODY_FONT).strip()
    for attr, val in (
        ("Name", clean_name),
        ("NameBi", clean_name),
        ("NameAscii", str(ascii_name or clean_name).strip()),
    ):
        try:
            setattr(font_obj, attr, val)
        except Exception:
            pass
    if size_pt is not None:
        sz = float(size_pt)
        for attr in ("Size", "SizeBi"):
            try:
                setattr(font_obj, attr, sz)
            except Exception:
                pass
    if bold is not None:
        b = bool(bold)
        for attr in ("Bold", "BoldBi"):
            try:
                setattr(font_obj, attr, b)
            except Exception:
                pass
    if italic is not None:
        it = bool(italic)
        for attr in ("Italic", "ItalicBi"):
            try:
                setattr(font_obj, attr, it)
            except Exception:
                pass
    if color_rgb is not None and len(color_rgb) == 3:
        try:
            r, g, b_c = int(color_rgb[0]), int(color_rgb[1]), int(color_rgb[2])
            font_obj.Color = (b_c << 16) | (g << 8) | r  # Word COM expects BGR
        except Exception:
            pass


_EXPLICIT_NEW_FILE_PHRASES = (
    "បង្កើតផ្ទាំងថ្មី",
    "បង្កើតឯកសារថ្មី",
    "បើកឯកសារថ្មី",
    "បើកផ្ទាំងថ្មី",
    "file ថ្មី",
    "word ថ្មី",
    "excel ថ្មី",
    "powerpoint ថ្មី",
    "ppt ថ្មី",
    "new document",
    "new file",
    "new workbook",
    "new presentation",
    "new word",
    "new excel",
)

_IN_PLACE_NEW_ITEM_PHRASES = (
    "បន្ថែមស្លាយថ្មី",
    "add slide",
    "new slide",
    "បន្ថែម sheet ថ្មី",
    "add sheet",
    "new sheet",
    "បន្ថែមតារាង",
    "បន្ថែមចំណុច",
    "បន្ថែមជំពូក",
    "បន្ថែមកថាខណ្ឌ",
)


def detect_explicit_new_file_intent(prompt: str) -> bool:
    """
    Returns `True` ONLY when the user explicitly requests opening a brand-new FILE.
    'បន្ថែមស្លាយថ្មី' / 'add slide' / 'បន្ថែម sheet ថ្មី' / 'add sheet' return `False`
    (they add inside the SAME open presentation/workbook!).
    """
    low = str(prompt or "").strip().lower()
    if not low:
        return False
    if any(p in low for p in _EXPLICIT_NEW_FILE_PHRASES):
        return True
    if any(p in low for p in _IN_PLACE_NEW_ITEM_PHRASES):
        return False
    return False


def resolve_effective_doc_mode(
    prompt: str,
    requested_mode: str,
    active_doc_exists: bool,
) -> str:
    """
    Sticky same-document routing rule:
      - Returns `'new'` ONLY if:
        (1) user explicitly requested a new file via words,
        (2) user explicitly chose `'new'` mode button, OR
        (3) no open document exists for that app.
      - Otherwise returns `'edit'` (continue in same open document!).
    """
    if detect_explicit_new_file_intent(prompt):
        return "new"
    if str(requested_mode or "").strip().lower() == "new":
        return "new"
    if active_doc_exists:
        return "edit"
    return "new"


# ---------------------------------------------------------------------------
# COM Thread Lifecycle Helper
# ---------------------------------------------------------------------------

def com_call_retry(
    fn: Callable[[], Any],
    retries: int = 5,
    delay_sec: float = 0.25,
    stop_event: Any = None,
) -> Any:
    """Retries transient COM busy errors (`RPC_E_CALL_REJECTED`, `RPC_E_SERVERCALL_RETRYLATER`)."""
    last_exc: Optional[Exception] = None
    for attempt in range(max(1, int(retries))):
        if stop_event is not None and bool(getattr(stop_event, "is_set", lambda: False)()):
            raise _ha.TaskAbortedError("Stopped by user")
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            hres = getattr(exc, "hresult", None)
            msg_low = str(exc).lower()
            is_busy = hres in (-2147418111, -2147417846) or "call was rejected" in msg_low or "retry later" in msg_low
            if is_busy and attempt < (retries - 1):
                time.sleep(delay_sec)
                continue
            raise
    if last_exc is not None:
        raise last_exc
    return None


def _find_target_doc(app_obj: Any, kind: str, doc_name: str = "") -> Any:
    """Binds explicitly to the named open document (`Document1`, `Book1`, `Presentation1`), fallback active."""
    want = str(doc_name or "").strip().lower()
    coll_attr = {"word": "Documents", "excel": "Workbooks", "powerpoint": "Presentations"}.get(kind, "")
    active_attr = {"word": "ActiveDocument", "excel": "ActiveWorkbook", "powerpoint": "ActivePresentation"}.get(kind, "")
    if want and coll_attr and hasattr(app_obj, coll_attr):
        try:
            coll = getattr(app_obj, coll_attr)
            count = int(getattr(coll, "Count", 0) or 0)
            for idx in range(1, count + 1):
                item = coll(idx)
                nm = str(getattr(item, "Name", "") or "").strip().lower()
                fn = str(getattr(item, "FullName", "") or "").strip().lower()
                if nm == want or fn == want or (want and want in nm):
                    try:
                        item.Activate()
                    except Exception:
                        pass
                    return item
        except Exception:
            pass
    return getattr(app_obj, active_attr)


def list_open_office_docs(
    app_kind: str = "word",
    com_app: Any = None,
    win32com_mod: Any = None,
) -> List[Dict[str, str]]:
    """Lists all currently open documents for Word/Excel/PowerPoint (`Document1`, `Document2`, ...)."""
    norm_kind = str(app_kind or "word").strip().lower()
    if norm_kind not in COM_PROG_IDS:
        return []
    coll_attr = {"word": "Documents", "excel": "Workbooks", "powerpoint": "Presentations"}[norm_kind]

    def _collect(app_obj: Any) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        if app_obj is None or not hasattr(app_obj, coll_attr):
            return out
        coll = getattr(app_obj, coll_attr)
        count = int(getattr(coll, "Count", 0) or 0)
        for idx in range(1, count + 1):
            try:
                it = coll(idx)
                nm = _safe_str(getattr(it, "Name", ""))
                fn = _safe_str(getattr(it, "FullName", ""))
                if nm:
                    out.append({"app": norm_kind, "name": nm, "full_name": fn})
            except Exception:
                continue
        return out

    if com_app is not None:
        try:
            return _collect(com_app)
        except Exception:
            return []
    with com_session():
        try:
            app_obj = _get_active_com_app(norm_kind, win32com_mod=win32com_mod)
            return _collect(app_obj)
        except Exception:
            return []


@contextlib.contextmanager
def com_session() -> Iterator[bool]:
    """Initializes COM apartment safely on the current worker thread."""
    inited = False
    pythoncom_mod = None
    try:
        import pythoncom  # type: ignore
        pythoncom_mod = pythoncom
        pythoncom_mod.CoInitialize()
        inited = True
    except Exception:
        inited = False
    try:
        yield inited
    finally:
        if inited and pythoncom_mod is not None:
            try:
                pythoncom_mod.CoUninitialize()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Foreground Window Detection & Last-Connected Handle Retention
# ---------------------------------------------------------------------------

def detect_office_kind_from_class(class_name: str) -> str:
    """Maps Win32 window class name (`OpusApp`/`XLMAIN`/`PPTFrameClass`) -> `'word'|'excel'|'powerpoint'|''`."""
    cls = str(class_name or "").strip()
    return OFFICE_CLASS_MAP.get(cls, "")


class OfficeWindowTracker:
    """
    Tracks active foreground Office window and retains the last connected Office
    `(hwnd, kind, rect, title)` so clicking inside the AI Sidebar keeps editing the
    exact same Word/Excel/PowerPoint window.
    """

    def __init__(self, win32gui_mod: Any = None) -> None:
        self._w32 = win32gui_mod
        self._lock = threading.Lock()
        self._last_hwnd: int = 0
        self._last_kind: str = ""
        self._last_title: str = ""
        self._last_rect: Tuple[int, int, int, int] = (0, 0, 0, 0)

    def _get_w32(self) -> Any:
        if self._w32 is not None:
            return self._w32
        try:
            import win32gui  # type: ignore
            return win32gui
        except Exception:
            return None

    def poll(self, own_hwnds: Sequence[int] = ()) -> Dict[str, Any]:
        """
        Inspects foreground window:
        - If foreground is Word/Excel/PowerPoint -> updates & returns it (`focused=True`).
        - If foreground is the AI Sidebar (`hwnd in own_hwnds`) -> retains & returns last Office window (`sidebar_focused=True`).
        - Otherwise -> keeps last connected window metadata with `focused=False`.
        """
        w32 = self._get_w32()
        own_set = {int(h) for h in own_hwnds if h}
        fg_hwnd = 0
        fg_class = ""
        fg_title = ""

        if w32 is not None:
            try:
                fg_hwnd = int(w32.GetForegroundWindow() or 0)
                if fg_hwnd:
                    fg_class = str(w32.GetClassName(fg_hwnd) or "")
                    fg_title = str(w32.GetWindowText(fg_hwnd) or "")
            except Exception:
                fg_hwnd = 0

        kind = detect_office_kind_from_class(fg_class)
        with self._lock:
            if kind and fg_hwnd:
                rect = self._safe_rect(w32, fg_hwnd)
                self._last_hwnd = fg_hwnd
                self._last_kind = kind
                self._last_title = fg_title
                self._last_rect = rect
                return {
                    "kind": kind,
                    "hwnd": fg_hwnd,
                    "title": fg_title,
                    "rect": rect,
                    "focused": True,
                    "sidebar_focused": False,
                    "alive": True,
                }

            sidebar_focused = bool(fg_hwnd and fg_hwnd in own_set)
            alive = False
            rect = self._last_rect
            title = self._last_title
            if self._last_hwnd and w32 is not None:
                try:
                    alive = bool(w32.IsWindow(self._last_hwnd))
                    if alive:
                        rect = self._safe_rect(w32, self._last_hwnd)
                        self._last_rect = rect
                        title = str(w32.GetWindowText(self._last_hwnd) or title)
                        self._last_title = title
                except Exception:
                    alive = False
            elif self._last_hwnd:
                alive = True

            if not alive:
                self._last_hwnd = 0
                self._last_kind = ""
                self._last_title = ""
                self._last_rect = (0, 0, 0, 0)

            return {
                "kind": self._last_kind if alive else "",
                "hwnd": self._last_hwnd if alive else 0,
                "title": title if alive else "",
                "rect": rect if alive else (0, 0, 0, 0),
                "focused": False,
                "sidebar_focused": sidebar_focused and alive,
                "alive": alive,
            }

    @staticmethod
    def _safe_rect(w32: Any, hwnd: int) -> Tuple[int, int, int, int]:
        if w32 is None or not hwnd:
            return (0, 0, 0, 0)
        try:
            r = w32.GetWindowRect(hwnd)
            return (int(r[0]), int(r[1]), int(r[2]), int(r[3]))
        except Exception:
            return (0, 0, 0, 0)

    def get_last_connected(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "kind": self._last_kind,
                "hwnd": self._last_hwnd,
                "title": self._last_title,
                "rect": self._last_rect,
            }


def _get_active_com_app(kind: str, win32com_mod: Any = None) -> Any:
    prog_id = COM_PROG_IDS.get(kind, "")
    if not prog_id:
        return None
    mod = win32com_mod
    if mod is None:
        import win32com.client  # type: ignore
        mod = win32com.client
    return mod.GetActiveObject(prog_id)


# ---------------------------------------------------------------------------
# Context Readers (Capped to Avoid Token Bloat & Latency)
# ---------------------------------------------------------------------------

def _safe_str(val: Any, limit: int = 0) -> str:
    s = "" if val is None else str(val)
    s = s.replace("\r\x07", " | ").replace("\x07", "").replace("\r", "\n")
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    if limit > 0 and len(s) > limit:
        return s[:limit]
    return s


def read_office_context(
    kind: str,
    com_app: Any = None,
    win32com_mod: Any = None,
    doc_name: str = "",
) -> Dict[str, Any]:
    """
    Reads live capped context from active (or explicitly named `doc_name`) Word, Excel,
    or PowerPoint document. Safe inside a background thread (`com_session()` wraps COM calls).
    """
    norm_kind = str(kind or "").strip().lower()
    if norm_kind not in COM_PROG_IDS:
        return {"kind": "", "ok": False, "error": "No active Office app"}

    def _read_inner(app_obj: Any) -> Dict[str, Any]:
        if norm_kind == "word":
            doc = com_call_retry(lambda: _find_target_doc(app_obj, "word", doc_name=doc_name))
            resolved_name = _safe_str(getattr(doc, "Name", "Document"))
            sel = getattr(app_obj, "Selection", None)
            sel_text = _safe_str(getattr(sel, "Text", ""), MAX_WORD_SELECTION_CHARS)
            cursor_ctx = ""
            try:
                if sel is not None and hasattr(sel, "Paragraphs") and sel.Paragraphs.Count >= 1:
                    cursor_ctx = _safe_str(sel.Paragraphs(1).Range.Text, 800)
            except Exception:
                cursor_ctx = ""
            preview = ""
            try:
                content_rng = getattr(doc, "Content", None)
                if content_rng is not None:
                    full_txt = _safe_str(getattr(content_rng, "Text", ""))
                    if len(full_txt) <= MAX_WORD_PREVIEW_CHARS:
                        preview = full_txt
                    else:
                        head_n = MAX_WORD_PREVIEW_CHARS - 1200
                        preview = full_txt[:head_n] + "\n...\n" + full_txt[-1200:]
            except Exception:
                preview = ""
            headings: List[str] = []
            try:
                paras = getattr(doc, "Paragraphs", None)
                p_cnt = int(getattr(paras, "Count", 0) or 0)
                for pi in range(1, min(p_cnt, 40) + 1):
                    ptxt = _safe_str(getattr(paras(pi).Range, "Text", ""), 140)
                    if ptxt and (len(ptxt) <= 90 or ptxt.startswith(("១", "២", "៣", "៤", "៥", "1.", "2.", "3."))):
                        headings.append(f"{pi}: {ptxt}")
            except Exception:
                pass
            return {
                "kind": "word",
                "ok": True,
                "doc_name": resolved_name,
                "selected_text": sel_text,
                "cursor_context": cursor_ctx,
                "doc_preview": preview,
                "headings": headings[:20],
                "badge_label": f"📘 Word: {resolved_name}",
            }

        if norm_kind == "excel":
            wb = com_call_retry(lambda: _find_target_doc(app_obj, "excel", doc_name=doc_name))
            ws = getattr(wb, "ActiveSheet", None) or app_obj.ActiveSheet
            sel = getattr(app_obj, "Selection", None)
            wb_name = _safe_str(getattr(wb, "Name", "Workbook"))
            sh_name = _safe_str(getattr(ws, "Name", "Sheet1"))
            sel_addr = _safe_str(getattr(sel, "Address", "A1")).replace("$", "")

            used_shape = ""
            last_used_row = 0
            try:
                ur = ws.UsedRange
                used_shape = f"{int(ur.Rows.Count)}x{int(ur.Columns.Count)}"
                last_used_row = get_excel_last_used_row(ws)
            except Exception:
                used_shape = ""
                last_used_row = 0

            rows_vals: List[List[Any]] = []
            rows_forms: List[List[str]] = []
            headers: List[str] = []
            non_empty_sel_cells = 0
            if sel is not None:
                try:
                    n_rows = min(MAX_EXCEL_ROWS, int(sel.Rows.Count))
                    n_cols = min(MAX_EXCEL_COLS, int(sel.Columns.Count))
                    # Read capped sub-range safely
                    r0 = int(getattr(sel, "Row", 1))
                    c0 = int(getattr(sel, "Column", 1))
                    cap_rng = ws.Range(ws.Cells(r0, c0), ws.Cells(r0 + n_rows - 1, c0 + n_cols - 1))
                    raw_v = getattr(cap_rng, "Value", None)
                    raw_f = getattr(cap_rng, "Formula", None)
                    if n_rows == 1 and n_cols == 1:
                        rows_vals = [[raw_v]]
                        rows_forms = [[str(raw_f or "")]]
                    else:
                        if isinstance(raw_v, (tuple, list)):
                            rows_vals = [list(r) if isinstance(r, (tuple, list)) else [r] for r in raw_v[:MAX_EXCEL_ROWS]]
                        if isinstance(raw_f, (tuple, list)):
                            rows_forms = [[str(x or "") for x in (r if isinstance(r, (tuple, list)) else [r])] for r in raw_f[:MAX_EXCEL_ROWS]]
                    for rr in rows_vals:
                        for cell_v in rr:
                            if cell_v is not None and str(cell_v).strip() != "":
                                non_empty_sel_cells += 1
                    if rows_vals:
                        headers = [_safe_str(x, 60) for x in rows_vals[0][:MAX_EXCEL_COLS]]
                except Exception:
                    pass

            return {
                "kind": "excel",
                "ok": True,
                "doc_name": wb_name,
                "workbook_name": wb_name,
                "sheet_name": sh_name,
                "selection_address": sel_addr,
                "used_range_shape": used_shape,
                "last_used_row": last_used_row,
                "next_append_row": last_used_row + 1,
                "headers": headers,
                "values": rows_vals[:MAX_EXCEL_ROWS],
                "formulas": rows_forms[:MAX_EXCEL_ROWS],
                "non_empty_selected_cells": non_empty_sel_cells,
                "badge_label": f"📗 Excel: {wb_name} [{sel_addr or sh_name}]",
            }

        # PowerPoint
        prs = com_call_retry(lambda: _find_target_doc(app_obj, "powerpoint", doc_name=doc_name))
        prs_name = _safe_str(getattr(prs, "Name", "Presentation"))
        total_slides = int(prs.Slides.Count)
        active_idx = 1
        try:
            active_idx = int(app_obj.ActiveWindow.View.Slide.SlideIndex)
        except Exception:
            active_idx = 1 if total_slides >= 1 else 0

        all_titles: List[str] = []
        active_title = ""
        active_text_parts: List[str] = []
        for idx in range(1, min(total_slides, 60) + 1):
            try:
                sl = prs.Slides(idx)
                sl_title = ""
                try:
                    if getattr(sl.Shapes, "HasTitle", False):
                        sl_title = _safe_str(sl.Shapes.Title.TextFrame.TextRange.Text, 120)
                except Exception:
                    sl_title = ""
                if not sl_title:
                    for shp in sl.Shapes:
                        if getattr(shp, "HasTextFrame", False):
                            t = _safe_str(shp.TextFrame.TextRange.Text, 120)
                            if t:
                                sl_title = t
                                break
                all_titles.append(f"{idx}. {sl_title}" if sl_title else f"{idx}. (Slide {idx})")
                if idx == active_idx:
                    active_title = sl_title
                    for shp in sl.Shapes:
                        if getattr(shp, "HasTextFrame", False):
                            st = _safe_str(shp.TextFrame.TextRange.Text, 800)
                            if st:
                                active_text_parts.append(st)
            except Exception:
                continue

        return {
            "kind": "powerpoint",
            "ok": True,
            "doc_name": prs_name,
            "presentation_name": prs_name,
            "active_slide_index": active_idx,
            "total_slides": total_slides,
            "active_slide_title": active_title,
            "active_slide_text": "\n".join(active_text_parts)[:4000],
            "all_slide_titles": all_titles,
            "badge_label": f"📙 PowerPoint: {prs_name} [Slide {active_idx}/{total_slides}]",
        }

    if com_app is not None:
        try:
            return _read_inner(com_app)
        except Exception as exc:
            return {"kind": norm_kind, "ok": False, "error": f"{type(exc).__name__}: {str(exc)[:140]}"}

    with com_session():
        try:
            app_obj = _get_active_com_app(norm_kind, win32com_mod=win32com_mod)
            if app_obj is None:
                return {"kind": norm_kind, "ok": False, "error": "Office app not running"}
            return _read_inner(app_obj)
        except Exception as exc:
            return {"kind": norm_kind, "ok": False, "error": f"{type(exc).__name__}: {str(exc)[:140]}"}


# ---------------------------------------------------------------------------
# Deterministic Safety Gate (No VBA/Macros/Shell, Confirm Before Overwrites)
# ---------------------------------------------------------------------------

def check_action_safety(
    action: str,
    params: Optional[Dict[str, Any]],
    context: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, bool, str]:
    """
    Returns `(allowed, needs_confirm, reason_kh)`.
    - Blocks arbitrary VBA, macros, shell/script execution unconditionally.
    - Forces inline confirmation before deleting slides, replacing full content,
      or overwriting >1 non-empty Excel cells.
    """
    act = str(action or "answer").strip().lower()
    prms = params if isinstance(params, dict) else {}
    ctx = context if isinstance(context, dict) else {}

    if any(bad in act for bad in _BLOCKED_ACTION_KEYWORDS):
        return False, False, "⛔ មិនអនុញ្ញាតឱ្យរត់ VBA Macro ឬ Shell Command ពី AI ឡើយ។"

    if act not in ALLOWED_ACTIONS:
        return False, False, f"⛔ សកម្មភាពមិនស្គាល់ ({act}) ត្រូវបានបដិសេធ។"

    if act == "confirm_needed":
        return True, True, str(prms.get("confirm_summary_kh") or "តើអ្នកយល់ព្រមឱ្យអនុវត្តសកម្មភាពនេះទេ?")

    if act == "ppt_delete_slide":
        return True, True, "តើអ្នកពិតជាចង់លុបស្លាយនេះមែនទេ?"

    if act == "ppt_replace_slide_text":
        existing_txt = str(ctx.get("active_slide_text") or "").strip()
        if existing_txt:
            return True, True, "ស្លាយនេះមានអត្ថបទស្រាប់ — តើអ្នកយល់ព្រមឱ្យជំនួសអត្ថបទទាំងមូលលើស្លាយនេះទេ?"

    if act == "word_replace_all_rich":
        tgt_name = str(ctx.get("doc_name") or "ឯកសារនេះ")
        return True, True, f"ជំនួសអត្ថបទទាំងអស់ក្នុង {tgt_name}?"

    if act == "word_reconcile_source" and bool(prms.get("replace_all")):
        tgt_name = str(ctx.get("doc_name") or "ឯកសារនេះ")
        return True, True, f"ផ្ទៀងផ្ទាត់ និងជំនួសអត្ថបទទាំងអស់ក្នុង {tgt_name} តាម PDF/រូបដើម?"

    if act == "word_replace_selection" and bool(prms.get("replace_entire_doc")):
        tgt_name = str(ctx.get("doc_name") or "ឯកសារនេះ")
        return True, True, f"ជំនួសអត្ថបទទាំងអស់ក្នុង {tgt_name}?"

    if act in ("excel_fill_cells", "excel_create_table", "excel_write_formula"):
        non_empty = int(ctx.get("non_empty_selected_cells") or 0)
        overwrite_flag = bool(prms.get("overwrite_existing"))
        if act == "excel_write_formula":
            # Single-cell formula is safe; multi-cell overwrite asks confirmation
            if non_empty > 1:
                return True, True, f"ជួរក្រឡាដែលបានជ្រើសមានទិន្នន័យស្រាប់ {non_empty} ក្រឡា — តើអ្នកយល់ព្រមឱ្យសរសេរជាន់ទេ?"
        elif non_empty > 1 or overwrite_flag:
            return True, True, f"ជួរក្រឡា Excel មានទិន្នន័យស្រាប់ ({non_empty} ក្រឡា) — តើអ្នកយល់ព្រមឱ្យសរសេរជាន់ទេ?"

    return True, False, ""


# ---------------------------------------------------------------------------
# Safe Live Action Executors (Word / Excel / PowerPoint)
# ---------------------------------------------------------------------------

_ROW_REF_RE = re.compile(r"(\$?[A-Za-z]{1,3})(\$?)(\d+)")


def get_excel_last_used_row(ws: Any) -> int:
    """Returns the last used 1-indexed row on an Excel worksheet (0 if completely empty)."""
    try:
        ur = getattr(ws, "UsedRange", None)
        if ur is None:
            return 0
        start_r = int(getattr(ur, "Row", 1) or 1)
        count_r = int(getattr(ur, "Rows").Count or 0)
        if count_r <= 0:
            return 0
        # Handle default empty sheet (`UsedRange` is 1x1 at A1 with Value=None)
        if count_r == 1 and start_r == 1:
            try:
                v = getattr(ur, "Value", None)
                if v is None or str(v).strip() == "":
                    return 0
            except Exception:
                pass
        return start_r + count_r - 1
    except Exception:
        return 0


def align_excel_row_formulas(
    rows: Sequence[Sequence[Any]],
    first_data_row: int,
    expected_start_row: Optional[int] = None,
) -> List[List[Any]]:
    """
    Deterministically aligns row-relative Excel formulas (e.g. `=C4*D4`, `=SUM(C4:D4)`,
    `=C{r}*D{r}`) to match the EXACT target sheet row `actual_r = first_data_row + idx`.
    Fixes classic `+2` row shift (`10×5 -> 75`) when headers live on Row 1 (data starts Row 2)
    while AI emitted formulas assuming Row 4! Preserves absolute `$row` refs & multi-row ranges.
    """
    base_r = max(1, int(first_data_row or 1))
    # Auto-detect uniform shifted start row from single-row formulas (e.g. row 0 uses `=C4*D4`)
    if expected_start_row is None:
        detected_r0: Optional[int] = None
        for r_idx, row in enumerate(rows):
            for cell in row:
                if not isinstance(cell, str):
                    continue
                s = cell.strip()
                if not s.startswith("=") or "{r}" in s or "{R}" in s:
                    continue
                refs = [m for m in _ROW_REF_RE.finditer(s) if m.group(2) != "$"]
                if not refs:
                    continue
                nums = {int(m.group(3)) for m in refs}
                if len(nums) == 1:
                    only_num = next(iter(nums))
                    if only_num >= 1:
                        detected_r0 = only_num - r_idx
                        break
            if detected_r0 is not None:
                break
        expected_start_row = detected_r0 if detected_r0 is not None else base_r

    out_rows: List[List[Any]] = []
    for r_idx, row in enumerate(rows):
        actual_r = base_r + r_idx
        expected_r = int(expected_start_row) + r_idx
        new_row: List[Any] = []
        for cell in row:
            if isinstance(cell, str) and cell.strip().startswith("="):
                s = cell.strip()
                if "{r}" in s or "{R}" in s:
                    s = s.replace("{r}", str(actual_r)).replace("{R}", str(actual_r))
                elif expected_r != actual_r:
                    # Only shift relative single-row formulas whose relative row numbers all equal expected_r
                    rel_nums = {int(m.group(3)) for m in _ROW_REF_RE.finditer(s) if m.group(2) != "$"}
                    if rel_nums == {expected_r}:
                        def _repl(m: re.Match[str]) -> str:
                            if m.group(2) == "$":
                                return m.group(0)
                            if int(m.group(3)) == expected_r:
                                return f"{m.group(1)}{m.group(2)}{actual_r}"
                            return m.group(0)
                        s = _ROW_REF_RE.sub(_repl, s)
                new_row.append(s)
            else:
                new_row.append(cell)
        out_rows.append(new_row)
    return out_rows


def _rgb_to_excel_bgr(hex_color: str) -> int:
    h = str(hex_color or "#1E3A8A").lstrip("#")
    if len(h) != 6:
        h = "1E3A8A"
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return r + (g << 8) + (b << 16)


def _check_stop(stop_event: Any) -> bool:
    try:
        return stop_event is not None and bool(stop_event.is_set())
    except Exception:
        return False


def _type_into_word(sel: Any, text: str, mode: str, stop_event: Any) -> bool:
    """Types Khmer/English into Word Selection (`human` = snappy cluster-safe chunks, `fast` = direct TypeText)."""
    clean = str(text or "")
    if not clean:
        return True
    if mode == "fast":
        if _check_stop(stop_event):
            return False
        sel.TypeText(clean)
        return True
    _ha.type_human_unicode(
        clean,
        stop_event=stop_event,
        com_type_fn=lambda unit: sel.TypeText(unit),
        chunk_mode=(len(clean) > 6),
    )
    return True


@contextlib.contextmanager
def _suspend_screen_updating(app_obj: Any, suspend: bool = True) -> Iterator[None]:
    """Suspends COM `ScreenUpdating` during `fast` batch writes and ALWAYS restores `True` in `finally`."""
    if not suspend or app_obj is None:
        yield
        return
    prev_val = None
    had_attr = False
    try:
        prev_val = getattr(app_obj, "ScreenUpdating")
        had_attr = True
        setattr(app_obj, "ScreenUpdating", False)
    except Exception:
        had_attr = False
    try:
        yield
    finally:
        if had_attr:
            try:
                setattr(app_obj, "ScreenUpdating", True if prev_val is None else bool(prev_val))
            except Exception:
                pass


def execute_office_action(
    kind: str,
    action: str,
    params: Optional[Dict[str, Any]] = None,
    mode: str = "human",
    stop_event: Any = None,
    com_app: Any = None,
    win32com_mod: Any = None,
    image_fetcher: Optional[Callable[[str], Optional[bytes]]] = None,
    doc_name: str = "",
) -> Dict[str, Any]:
    """
    Executes an allowlisted safe edit against active Word/Excel/PowerPoint document.
    Supports `'human'` and `'fast'` execution modes and checks `stop_event` per unit/cell.
    """
    act = str(action or "answer").strip().lower()
    prms = params if isinstance(params, dict) else {}
    norm_kind = str(kind or "").strip().lower()
    norm_mode = "fast" if str(mode or "human").strip().lower() == "fast" else "human"

    if act == "answer":
        return {"ok": True, "action": "answer", "summary": "chat_only"}

    if any(bad in act for bad in _BLOCKED_ACTION_KEYWORDS) or act not in ALLOWED_ACTIONS:
        return {"ok": False, "action": act, "error": "Blocked disallowed action"}

    if _check_stop(stop_event):
        return {"ok": False, "action": act, "aborted": True, "error": "Stopped by user"}

    def _run_inner(app_obj: Any) -> Dict[str, Any]:
        # -------------------- WORD --------------------
        if act.startswith("word_"):
            doc = com_call_retry(lambda: _find_target_doc(app_obj, "word", doc_name=doc_name), stop_event=stop_event)
            active_doc_name = _safe_str(getattr(doc, "Name", "Document"))
            sel = app_obj.Selection
            undo_rec = None
            try:
                undo_rec = getattr(app_obj, "UndoRecord", None)
                if undo_rec is not None:
                    undo_rec.StartCustomRecord(f"AI Copilot: {act}")
            except Exception:
                undo_rec = None

            def _write_rich_blocks(target_doc: Any, target_sel: Any, data: Dict[str, Any]) -> int:
                # Exact LayoutSpec path (faithful 1:1 replica — NO forced blue headings or bullets!)
                if isinstance(data.get("layout_spec"), dict) and (data["layout_spec"].get("blocks") or []):
                    stats = _lsr.render_word_layout_spec(
                        target_doc,
                        target_sel,
                        data["layout_spec"],
                        apply_font_fn=apply_word_font,
                        type_fn=lambda s_obj, txt: _type_into_word(s_obj, txt, norm_mode, stop_event),
                        stop_event=stop_event,
                    )
                    return int(stats.get("blocks") or 0)
                written_blocks = 0
                t_val = str(data.get("title") or "").strip()
                if t_val:
                    apply_word_font(target_sel.Font, DEFAULT_KHMER_HEADING_FONT, size_pt=17.0, bold=True, color_rgb=(0x1E, 0x3A, 0x8A))
                    _type_into_word(target_sel, t_val, norm_mode, stop_event)
                    com_call_retry(lambda: target_sel.TypeParagraph(), stop_event=stop_event)
                    written_blocks += 1
                sub_val = str(data.get("subtitle") or "").strip()
                if sub_val:
                    apply_word_font(target_sel.Font, DEFAULT_KHMER_HEADING_FONT, size_pt=13.5, bold=True, color_rgb=(0x1D, 0x4E, 0xD8))
                    _type_into_word(target_sel, sub_val, norm_mode, stop_event)
                    com_call_retry(lambda: target_sel.TypeParagraph(), stop_event=stop_event)
                    written_blocks += 1
                for sec in list(data.get("sections") or []):
                    if _check_stop(stop_event):
                        raise _ha.TaskAbortedError("Stopped by user")
                    if isinstance(sec, str) and sec.strip():
                        apply_word_font(target_sel.Font, DEFAULT_KHMER_BODY_FONT, size_pt=11.5, bold=False, color_rgb=(0x11, 0x18, 0x27))
                        _type_into_word(target_sel, sec.strip(), norm_mode, stop_event)
                        com_call_retry(lambda: target_sel.TypeParagraph(), stop_event=stop_event)
                        written_blocks += 1
                        continue
                    if not isinstance(sec, dict):
                        continue
                    hd = str(sec.get("heading") or "").strip()
                    if hd:
                        apply_word_font(target_sel.Font, DEFAULT_KHMER_HEADING_FONT, size_pt=13.5, bold=True, color_rgb=(0x1D, 0x4E, 0xD8))
                        _type_into_word(target_sel, hd, norm_mode, stop_event)
                        com_call_retry(lambda: target_sel.TypeParagraph(), stop_event=stop_event)
                        written_blocks += 1
                    for p_txt in list(sec.get("paragraphs") or []):
                        ps = str(p_txt or "").strip()
                        if ps:
                            apply_word_font(target_sel.Font, DEFAULT_KHMER_BODY_FONT, size_pt=11.5, bold=False, color_rgb=(0x11, 0x18, 0x27))
                            _type_into_word(target_sel, ps, norm_mode, stop_event)
                            com_call_retry(lambda: target_sel.TypeParagraph(), stop_event=stop_event)
                            written_blocks += 1
                    for b_txt in list(sec.get("bullets") or []):
                        bs = str(b_txt or "").strip()
                        if bs:
                            apply_word_font(target_sel.Font, DEFAULT_KHMER_BODY_FONT, size_pt=11.5, bold=False, color_rgb=(0x11, 0x18, 0x27))
                            _type_into_word(target_sel, f"• {bs}", norm_mode, stop_event)
                            com_call_retry(lambda: target_sel.TypeParagraph(), stop_event=stop_event)
                            written_blocks += 1
                for tbl_spec in list(data.get("tables") or []):
                    if not isinstance(tbl_spec, dict):
                        continue
                    hdrs = [str(x) for x in (tbl_spec.get("headers") or [])]
                    r_list = [list(r) for r in (tbl_spec.get("rows") or [])]
                    all_r = ([hdrs] if hdrs else []) + r_list
                    if not all_r:
                        continue
                    nc = max(len(r) for r in all_r)
                    tbl = com_call_retry(lambda: target_doc.Tables.Add(target_sel.Range, len(all_r), nc), stop_event=stop_event)
                    try:
                        tbl.AutoFitBehavior(0)  # wdAutoFitFixed
                        tbl.PreferredWidthType = 3  # wdPreferredWidthPoints
                    except Exception:
                        pass
                    _lsr._apply_table_borders(tbl, tbl_spec.get("borders") or "all")
                    for r_i, rd in enumerate(all_r, start=1):
                        for c_i in range(1, nc + 1):
                            if _check_stop(stop_event):
                                raise _ha.TaskAbortedError("Stopped by user")
                            val = str(rd[c_i - 1]) if (c_i - 1) < len(rd) else ""
                            cr = tbl.Cell(r_i, c_i).Range
                            cr.Text = val
                            apply_word_font(cr.Font, DEFAULT_KHMER_BODY_FONT, size_pt=11.0, bold=(bool(hdrs) and r_i == 1))
                    written_blocks += 1
                concl = str(data.get("conclusion") or "").strip()
                if concl:
                    apply_word_font(target_sel.Font, DEFAULT_KHMER_HEADING_FONT, size_pt=13.0, bold=True, color_rgb=(0x1D, 0x4E, 0xD8))
                    _type_into_word(target_sel, "សេចក្ដីសន្និដ្ឋាន", norm_mode, stop_event)
                    com_call_retry(lambda: target_sel.TypeParagraph(), stop_event=stop_event)
                    apply_word_font(target_sel.Font, DEFAULT_KHMER_BODY_FONT, size_pt=11.5, bold=False, color_rgb=(0x11, 0x18, 0x27))
                    _type_into_word(target_sel, concl, norm_mode, stop_event)
                    written_blocks += 1
                return written_blocks

            try:
                text_val = str(prms.get("text") or "")
                if act == "word_insert_at_cursor":
                    _type_into_word(sel, text_val, norm_mode, stop_event)
                    return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"Inserted {len(text_val)} chars in {active_doc_name}"}

                if act == "word_replace_selection":
                    if prms.get("replace_entire_doc"):
                        doc.Content.Text = ""
                        sel = app_obj.Selection
                    _type_into_word(sel, text_val, norm_mode, stop_event)
                    return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"Replaced text in {active_doc_name}"}

                if act == "word_append_paragraph":
                    rng = doc.Content
                    rng.Collapse(0)  # wdCollapseEnd
                    sel.SetRange(rng.End, rng.End)
                    if text_val:
                        com_call_retry(lambda: sel.TypeParagraph(), stop_event=stop_event)
                        apply_word_font(sel.Font, DEFAULT_KHMER_BODY_FONT, size_pt=11.5, bold=False)
                        _type_into_word(sel, text_val, norm_mode, stop_event)
                    return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"Appended paragraph in {active_doc_name}"}

                if act == "word_append_rich":
                    rng = doc.Content
                    rng.Collapse(0)
                    sel.SetRange(rng.End, rng.End)
                    com_call_retry(lambda: sel.TypeParagraph(), stop_event=stop_event)
                    n_blk = _write_rich_blocks(doc, sel, prms)
                    return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"Appended {n_blk} rich block(s) in {active_doc_name}"}

                if act == "word_replace_all_rich":
                    doc.Content.Text = ""
                    sel = app_obj.Selection
                    sel.SetRange(0, 0)
                    n_blk = _write_rich_blocks(doc, sel, prms)
                    return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"Replaced {active_doc_name} with {n_blk} rich block(s)"}

                if act == "word_edit_section":
                    tgt_heading = str(prms.get("target_heading") or "").strip().lower()
                    sec_idx = int(prms.get("section_index") or 0)
                    paras = getattr(doc, "Paragraphs", None)
                    p_cnt = int(getattr(paras, "Count", 0) or 0)
                    matched_p = None
                    if paras is not None and p_cnt > 0:
                        if sec_idx >= 1 and sec_idx <= p_cnt:
                            matched_p = paras(sec_idx)
                        elif tgt_heading:
                            for pi in range(1, p_cnt + 1):
                                cand_txt = _safe_str(getattr(paras(pi).Range, "Text", "")).lower()
                                if tgt_heading in cand_txt:
                                    matched_p = paras(pi)
                                    break
                    if matched_p is not None:
                        p_rng = matched_p.Range
                        new_parts = []
                        if prms.get("new_heading"):
                            new_parts.append(str(prms["new_heading"]).strip())
                        if prms.get("new_text"):
                            new_parts.append(str(prms["new_text"]).strip())
                        for p_i in list(prms.get("paragraphs") or []):
                            if str(p_i or "").strip():
                                new_parts.append(str(p_i).strip())
                        for b_i in list(prms.get("bullets") or []):
                            if str(b_i or "").strip():
                                new_parts.append(f"• {str(b_i).strip()}")
                        p_rng.Text = "\r".join(new_parts) + "\r"
                        apply_word_font(p_rng.Font, DEFAULT_KHMER_BODY_FONT, size_pt=11.5, bold=False)
                        return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"Updated section in {active_doc_name}"}
                    # Safe fallback: append cleanly if target heading not found
                    rng = doc.Content
                    rng.Collapse(0)
                    sel.SetRange(rng.End, rng.End)
                    com_call_retry(lambda: sel.TypeParagraph(), stop_event=stop_event)
                    _write_rich_blocks(doc, sel, prms)
                    return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"Section not matched; appended to {active_doc_name}"}

                if act == "word_find_replace":
                    pairs = list(prms.get("pairs") or [])
                    if not pairs and prms.get("find"):
                        pairs = [{"find": str(prms.get("find")), "replace": str(prms.get("replace") or "")}]
                    n_hits = _lsr.apply_word_find_replace(doc, pairs)
                    return {"ok": True, "action": act, "doc_name": active_doc_name, "hits": n_hits, "summary": f"Replaced {n_hits} match(es) in {active_doc_name}"}

                if act == "word_edit_table":
                    t_res = _lsr.apply_word_table_edit(doc, prms, apply_font_fn=apply_word_font)
                    if not t_res.get("ok"):
                        return {"ok": False, "action": act, "doc_name": active_doc_name, "error": str(t_res.get("error") or "Table edit failed")}
                    return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"{t_res.get('summary')} ({active_doc_name})"}

                if act == "word_reconcile_source":
                    if prms.get("replace_all") and isinstance(prms.get("layout_spec"), dict):
                        doc.Content.Text = ""
                        sel = app_obj.Selection
                        sel.SetRange(0, 0)
                        n_blk = _write_rich_blocks(doc, sel, prms)
                        return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"Reconciled {active_doc_name} ({n_blk} block(s))"}
                    rng = doc.Content
                    rng.Collapse(0)
                    sel.SetRange(rng.End, rng.End)
                    com_call_retry(lambda: sel.TypeParagraph(), stop_event=stop_event)
                    n_blk = _write_rich_blocks(doc, sel, prms)
                    return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"Added {n_blk} missing block(s) in {active_doc_name}"}

                if act == "word_reformat_doc":
                    body_font = str(prms.get("body_font") or prms.get("font_name") or DEFAULT_KHMER_BODY_FONT).strip()
                    body_size = float(prms.get("body_size_pt") or prms.get("size_pt") or 11.5)
                    title_font = str(prms.get("title_font") or body_font).strip()
                    title_size = float(prms.get("title_size_pt") or body_size)
                    color_rgb = _lsr.parse_hex_rgb(prms.get("color_hex"), default=(0, 0, 0)) if prms.get("color_hex") else None
                    apply_word_font(doc.Content.Font, body_font, size_pt=body_size, bold=None, color_rgb=color_rgb)
                    if prms.get("alignment"):
                        align_val = _lsr.WD_ALIGN_MAP.get(str(prms["alignment"]).strip().lower())
                        if align_val is not None:
                            try:
                                doc.Content.ParagraphFormat.Alignment = align_val
                            except Exception:
                                pass
                    if prms.get("line_spacing_mult"):
                        try:
                            doc.Content.ParagraphFormat.LineSpacingRule = _lsr.WD_LINE_SPACING_MULTIPLE
                            doc.Content.ParagraphFormat.LineSpacing = max(0.8, min(3.5, float(prms["line_spacing_mult"]))) * 12.0
                        except Exception:
                            pass
                    if isinstance(prms.get("margins_cm"), dict):
                        _lsr.apply_word_page_setup(doc, {"margins_cm": prms["margins_cm"]})
                    paras = getattr(doc, "Paragraphs", None)
                    p_cnt = int(getattr(paras, "Count", 0) or 0)
                    if paras is not None and p_cnt >= 1 and (prms.get("title_font") or prms.get("title_size_pt")):
                        t_col = _lsr.parse_hex_rgb(prms.get("title_color_hex"), default=(0, 0, 0)) if prms.get("title_color_hex") else color_rgb
                        apply_word_font(paras(1).Range.Font, title_font, size_pt=title_size, bold=bool(prms.get("bold_headings", True)), color_rgb=t_col)
                        if prms.get("bold_headings"):
                            for pi in range(2, min(p_cnt, 80) + 1):
                                p_t = _safe_str(getattr(paras(pi).Range, "Text", ""))
                                if p_t and p_t.startswith(("១", "២", "៣", "៤", "៥", "៦", "៧", "៨", "សេចក្ដី")):
                                    apply_word_font(paras(pi).Range.Font, title_font, size_pt=max(body_size, 12.0), bold=True, color_rgb=t_col)
                    return {"ok": True, "action": act, "doc_name": active_doc_name, "summary": f"Reformatted Khmer Bi fonts in {active_doc_name}"}

                if act == "word_insert_table":
                    headers = [str(x) for x in (prms.get("headers") or [])]
                    rows = [list(r) for r in (prms.get("rows") or [])]
                    all_rows = ([headers] if headers else []) + rows
                    if not all_rows:
                        return {"ok": False, "action": act, "error": "Empty table data"}
                    n_r = len(all_rows)
                    n_c = max(len(r) for r in all_rows)
                    rng = sel.Range
                    tbl = doc.Tables.Add(rng, n_r, n_c)
                    for r_i, row_data in enumerate(all_rows, start=1):
                        for c_i in range(1, n_c + 1):
                            if _check_stop(stop_event):
                                return {"ok": False, "action": act, "aborted": True, "error": "Stopped by user"}
                            val = str(row_data[c_i - 1]) if c_i - 1 < len(row_data) else ""
                            cell_rng = tbl.Cell(r_i, c_i).Range
                            cell_rng.Text = val
                            if headers and r_i == 1:
                                apply_word_font(cell_rng.Font, DEFAULT_KHMER_BODY_FONT, size_pt=11.0, bold=True)
                            else:
                                apply_word_font(cell_rng.Font, DEFAULT_KHMER_BODY_FONT, size_pt=11.0, bold=False)
                            if norm_mode == "human":
                                _ha.interruptible_sleep(0.06, stop_event=stop_event)
                    return {"ok": True, "action": act, "summary": f"Inserted Word table {n_r}x{n_c}"}

                if act == "word_apply_khmer_font":
                    font_name = str(prms.get("font_name") or DEFAULT_KHMER_BODY_FONT).strip()
                    size_pt = prms.get("size_pt")
                    target_rng = sel.Range if str(getattr(sel, "Text", "") or "").strip() else doc.Content
                    apply_word_font(target_rng.Font, font_name, size_pt=float(size_pt) if size_pt else None)
                    return {"ok": True, "action": act, "summary": f"Applied font {font_name}"}
            finally:
                if undo_rec is not None:
                    try:
                        undo_rec.EndCustomRecord()
                    except Exception:
                        pass

        # -------------------- EXCEL --------------------
        if act.startswith("excel_"):
            wb = com_call_retry(lambda: _find_target_doc(app_obj, "excel", doc_name=doc_name), stop_event=stop_event)
            active_wb_name = _safe_str(getattr(wb, "Name", "Workbook"))
            ws = getattr(wb, "ActiveSheet", None) or app_obj.ActiveSheet
            if act == "excel_write_formula":
                cell_addr = str(prms.get("cell") or "").strip()
                formula = str(prms.get("formula") or prms.get("value") or "").strip()
                if not formula:
                    return {"ok": False, "action": act, "doc_name": active_wb_name, "error": "Empty formula"}
                tgt = ws.Range(cell_addr) if cell_addr else app_obj.ActiveCell
                if norm_mode == "human":
                    for i in range(1, len(formula) + 1):
                        if _check_stop(stop_event):
                            return {"ok": False, "action": act, "aborted": True, "error": "Stopped by user"}
                        _ha.interruptible_sleep(0.02, stop_event=stop_event)
                    com_call_retry(lambda: setattr(tgt, "Formula", formula), stop_event=stop_event)
                else:
                    com_call_retry(lambda: setattr(tgt, "Formula", formula), stop_event=stop_event)
                return {"ok": True, "action": act, "doc_name": active_wb_name, "summary": f"Wrote formula {formula} in {active_wb_name}"}

            if act in ("excel_fill_cells", "excel_create_table"):
                headers = [str(x) for x in (prms.get("headers") or [])]
                raw_rows = [list(r) for r in (prms.get("rows") or [])]
                start_cell = str(prms.get("start_cell") or "").strip()
                is_append = bool(prms.get("append"))
                last_row = get_excel_last_used_row(ws)
                if is_append or (not start_cell and not headers and last_row > 0):
                    r0 = last_row + 1
                    c0 = 1
                else:
                    anchor = ws.Range(start_cell) if start_cell else app_obj.ActiveCell
                    r0 = int(getattr(anchor, "Row", 1))
                    c0 = int(getattr(anchor, "Column", 1))
                first_data_row = r0 + (1 if headers else 0)
                rows = align_excel_row_formulas(raw_rows, first_data_row=first_data_row)
                cur_r = r0
                n_c = max(len(headers), max((len(r) for r in rows), default=1))
                if norm_mode == "fast" and rows and hasattr(ws, "Range") and hasattr(ws, "Cells"):
                    # Batch 2D array write in 1 COM round-trip for Fast mode!
                    if headers:
                        hdr_padded = [str(headers[j]) if j < len(headers) else "" for j in range(n_c)]
                        hdr_rng = ws.Range(ws.Cells(cur_r, c0), ws.Cells(cur_r, c0 + n_c - 1))
                        hdr_rng.Value = (tuple(hdr_padded),)
                        try:
                            hdr_rng.Font.Bold = True
                            hdr_rng.Font.Name = DEFAULT_KHMER_BODY_FONT
                            hdr_rng.Interior.Color = _rgb_to_excel_bgr("#1E3A8A")
                            hdr_rng.Font.Color = _rgb_to_excel_bgr("#FFFFFF")
                        except Exception:
                            pass
                        cur_r += 1
                    has_formulas = any(isinstance(v, str) and v.startswith("=") for r in rows for v in r)
                    matrix = tuple(
                        tuple(r[j] if j < len(r) else "" for j in range(n_c))
                        for r in rows
                    )
                    data_rng = ws.Range(ws.Cells(cur_r, c0), ws.Cells(cur_r + len(rows) - 1, c0 + n_c - 1))
                    if has_formulas:
                        data_rng.Formula = matrix
                    else:
                        data_rng.Value = matrix
                    cur_r += len(rows)
                else:
                    if headers:
                        for j, h_val in enumerate(headers):
                            if _check_stop(stop_event):
                                return {"ok": False, "action": act, "aborted": True, "error": "Stopped by user"}
                            c_obj = ws.Cells(cur_r, c0 + j)
                            c_obj.Value = h_val
                            try:
                                c_obj.Font.Bold = True
                                c_obj.Font.Name = DEFAULT_KHMER_BODY_FONT
                                c_obj.Interior.Color = _rgb_to_excel_bgr("#1E3A8A")
                                c_obj.Font.Color = _rgb_to_excel_bgr("#FFFFFF")
                            except Exception:
                                pass
                            if norm_mode == "human":
                                _ha.interruptible_sleep(_ha.get_human_chunk_delay(), stop_event=stop_event)
                        cur_r += 1
                    for r_data in rows:
                        for j, val in enumerate(r_data):
                            if _check_stop(stop_event):
                                return {"ok": False, "action": act, "aborted": True, "error": "Stopped by user"}
                            c_obj = ws.Cells(cur_r, c0 + j)
                            if isinstance(val, str) and val.startswith("="):
                                c_obj.Formula = val
                            else:
                                c_obj.Value = val
                            if norm_mode == "human":
                                _ha.interruptible_sleep(_ha.get_human_chunk_delay(), stop_event=stop_event)
                        cur_r += 1
                try:
                    full_rng = ws.Range(ws.Cells(r0, c0), ws.Cells(max(r0, cur_r - 1), c0 + max(1, n_c) - 1))
                    full_rng.Borders.LineStyle = 1
                    try:
                        full_rng.Font.Name = DEFAULT_KHMER_BODY_FONT
                    except Exception:
                        pass
                    ws.Columns.AutoFit()
                except Exception:
                    pass
                return {"ok": True, "action": act, "doc_name": active_wb_name, "first_data_row": first_data_row, "summary": f"Filled {cur_r - r0} Excel row(s) in {active_wb_name}"}

            if act == "excel_create_chart":
                rng_addr = str(prms.get("range") or "").strip()
                chart_title = str(prms.get("title") or "AI Chart").strip()
                src_rng = ws.Range(rng_addr) if rng_addr else app_obj.Selection
                chart_obj = ws.ChartObjects().Add(Left=220, Top=40, Width=420, Height=260)
                chart = chart_obj.Chart
                chart.SetSourceData(src_rng)
                chart.HasTitle = True
                chart.ChartTitle.Text = chart_title
                return {"ok": True, "action": act, "doc_name": active_wb_name, "summary": f"Created Excel chart: {chart_title}"}

            if act == "excel_format_range":
                rng_addr = str(prms.get("range") or "").strip()
                tgt_rng = ws.Range(rng_addr) if rng_addr else app_obj.Selection
                font_name = str(prms.get("font_name") or DEFAULT_KHMER_BODY_FONT)
                tgt_rng.Font.Name = font_name
                if prms.get("bold") is not None:
                    tgt_rng.Font.Bold = bool(prms["bold"])
                if prms.get("auto_fit", True):
                    try:
                        ws.Columns.AutoFit()
                    except Exception:
                        pass
                return {"ok": True, "action": act, "doc_name": active_wb_name, "summary": f"Formatted Excel range in {active_wb_name}"}

        # -------------------- POWERPOINT --------------------
        if act.startswith("ppt_"):
            prs = com_call_retry(lambda: _find_target_doc(app_obj, "powerpoint", doc_name=doc_name), stop_event=stop_event)
            active_prs_name = _safe_str(getattr(prs, "Name", "Presentation"))
            total_slides = int(prs.Slides.Count)
            if act == "ppt_add_new_slide":
                title = str(prms.get("title") or "").strip()
                bullets = [str(b).strip() for b in (prms.get("bullets") or []) if str(b).strip()]
                new_idx = total_slides + 1
                slide = prs.Slides.Add(new_idx, 2)  # ppLayoutText
                if title:
                    slide.Shapes.Title.TextFrame.TextRange.Text = title
                if bullets:
                    body_tr = slide.Shapes.Placeholders(2).TextFrame.TextRange
                    if norm_mode == "fast":
                        body_tr.Text = "\r".join(bullets)
                    else:
                        body_tr.Text = ""
                        for bi, b_txt in enumerate(bullets):
                            if _check_stop(stop_event):
                                return {"ok": False, "action": act, "aborted": True, "error": "Stopped by user"}
                            prefix = "\r" if bi > 0 else ""
                            body_tr.InsertAfter(prefix + b_txt)
                            _ha.interruptible_sleep(0.08, stop_event=stop_event)

                img_query = str(prms.get("image_query") or "").strip()
                if img_query:
                    try:
                        fetcher = image_fetcher
                        if fetcher is None:
                            import office_tools as _ot
                            fetcher = _ot.fetch_slide_image_bytes
                        img_bytes = fetcher(img_query)
                        if img_bytes:
                            fd, tmp_path = tempfile.mkstemp(suffix=".jpg")
                            try:
                                os.write(fd, img_bytes)
                                os.close(fd)
                                slide.Shapes.AddPicture(tmp_path, False, True, Left=430, Top=130, Width=240, Height=180)
                            finally:
                                try:
                                    os.remove(tmp_path)
                                except Exception:
                                    pass
                    except Exception:
                        pass
                return {"ok": True, "action": act, "doc_name": active_prs_name, "summary": f"Added slide {new_idx}: {title} in {active_prs_name}"}

            active_sl = app_obj.ActiveWindow.View.Slide
            if act == "ppt_add_speaker_notes":
                notes_txt = str(prms.get("notes") or prms.get("text") or "").strip()
                notes_tr = active_sl.NotesPage.Shapes.Placeholders(2).TextFrame.TextRange
                notes_tr.Text = notes_txt
                return {"ok": True, "action": act, "doc_name": active_prs_name, "summary": f"Added speaker notes in {active_prs_name}"}

            if act == "ppt_edit_active_slide":
                title = str(prms.get("title") or "").strip()
                bullets = [str(b).strip() for b in (prms.get("bullets") or []) if str(b).strip()]
                if title and getattr(active_sl.Shapes, "HasTitle", False):
                    active_sl.Shapes.Title.TextFrame.TextRange.Text = title
                if bullets:
                    for shp in active_sl.Shapes:
                        if getattr(shp, "HasTextFrame", False) and shp != getattr(active_sl.Shapes, "Title", None):
                            shp.TextFrame.TextRange.Text = "\r".join(bullets)
                            break
                return {"ok": True, "action": act, "doc_name": active_prs_name, "summary": f"Updated active slide in {active_prs_name}"}

            if act == "ppt_replace_slide_text":
                new_text = str(prms.get("text") or "").strip()
                for shp in active_sl.Shapes:
                    if getattr(shp, "HasTextFrame", False):
                        shp.TextFrame.TextRange.Text = new_text
                        break
                return {"ok": True, "action": act, "doc_name": active_prs_name, "summary": f"Replaced slide text in {active_prs_name}"}

        return {"ok": False, "action": act, "error": f"Unsupported action: {act}"}

    if com_app is not None:
        try:
            with _suspend_screen_updating(com_app, suspend=(norm_mode == "fast")):
                return _run_inner(com_app)
        except _ha.TaskAbortedError:
            return {"ok": False, "action": act, "aborted": True, "error": "Stopped by user"}
        except Exception as exc:
            return {"ok": False, "action": act, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}

    with com_session():
        try:
            app_obj = _get_active_com_app(norm_kind, win32com_mod=win32com_mod)
            if app_obj is None:
                return {"ok": False, "action": act, "error": "Office application is not open"}
            with _suspend_screen_updating(app_obj, suspend=(norm_mode == "fast")):
                return _run_inner(app_obj)
        except _ha.TaskAbortedError:
            return {"ok": False, "action": act, "aborted": True, "error": "Stopped by user"}
        except Exception as exc:
            return {"ok": False, "action": act, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}

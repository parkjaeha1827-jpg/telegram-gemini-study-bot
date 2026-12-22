"""
pc_agent/live_office.py - Strict Human Live GUI & Visible COM Office Automation
=============================================================================
Runs Word, Excel, PowerPoint, and Notepad tasks visibly on screen in `human` mode:
  1) Launches/focuses the target Windows app IN PARALLEL with Gemini generation
  2) Streams Word content via SSE (`streamGenerateContent?alt=sse`) so typing begins
     within ~1-2s as soon as the title arrives
  3) Uses Visible Office COM (`win32com.client`, `Visible=True`) when available, OR
     visible step-by-step GUI automation (`Ctrl+N`, `Tab`, `Enter`, unit-by-unit typing)
     when COM is unavailable — NEVER silently falling back to `office_tools.py` bulk files!
  4) Types every character (English/numbers/Excel formulas) and safe Khmer grapheme
     cluster via `human_actions.type_human_unicode`, respecting `stop_event` / FAILSAFE.
"""

from __future__ import annotations

import concurrent.futures
import logging
import os
import queue
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import human_actions as _ha

_LOGGER = logging.getLogger("dara.pc_agent")


def _log_info(msg: str) -> None:
    try:
        _LOGGER.info(msg)
    except Exception:
        pass


def _emit(progress_fn: Optional[Callable[[str], None]], msg: str) -> None:
    if progress_fn is not None and msg:
        try:
            progress_fn(msg)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Optional pywin32 COM Probing (Graceful GUI Step-by-Step Fallback if Absent)
# ---------------------------------------------------------------------------

def _try_import_win32com() -> Tuple[Any, str]:
    try:
        import pythoncom  # type: ignore
        import win32com.client  # type: ignore
        return (pythoncom, win32com.client), ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# Streamed Tagged Word Generator (Starts Typing Title on 1st Line via SSE)
# ---------------------------------------------------------------------------

def _stream_word_commands(
    topic: str,
    on_item: Callable[[str, str], None],
    api_key: Optional[str] = None,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
) -> Tuple[bool, str, str]:
    """
    Streams structured Word document lines (`[TITLE]`, `[SUBTITLE]`, `[INTRO]`, `[H2]`,
    `[P]`, `[B]`, `[TH]`, `[TR]`) in real time via Gemini SSE so Word begins typing immediately.
    """
    import desktop_agent as _da

    sys_prompt = (
        "អ្នកគឺជាអ្នកនិពន្ធឯកសារ Word អាជីពជាភាសាខ្មែរ/អង់គ្លេស។\n"
        "ចូរសរសេរអត្ថបទតាមទម្រង់ Line-by-Line Tags ខាងក្រោម (១ បន្ទាត់ ១ Tag, ហាមដាក់ ``` ឬ Markdown ផ្សេង)៖\n"
        "[TITLE] ចំណងជើងធំ\n"
        "[SUBTITLE] ចំណងជើងរងខ្លី\n"
        "[INTRO] កថាខណ្ឌសេចក្ដីផ្ដើម 2-4 ប្រយោគ\n"
        "[H2] ១. ចំណងជើងផ្នែកទី ១\n"
        "[P] កថាខណ្ឌពន្យល់ក្បោះក្បាយ\n"
        "[B] ចំណុចសំខាន់ ១\n"
        "[H2] ២. ចំណងជើងផ្នែកទី ២\n"
        "[P] ...\n"
        "[TH] ចំណុច | ការពិពណ៌នា\n"
        "[TR] ទិន្នន័យ ១ | ការបកស្រាយ ១\n"
        "[TR] ទិន្នន័យ ២ | ការបកស្រាយ ២\n"
        "[CONCLUSION] សេចក្ដីសន្និដ្ឋាន\n"
        "ត្រូវសរសេរ 3-4 ផ្នែកស្អាតត្រឹមត្រូវ ជាភាសាខ្មែរ (ឬអង់គ្លេសបើអ្នកប្រើសុំជាអង់គ្លេស)។"
    )
    user_parts = [{"text": f"ប្រធានបទអត្ថបទ Word៖ {topic}"}]
    title_seen = {"v": ""}

    def _handle_line(line: str) -> None:
        s = (line or "").strip()
        if not s or s.startswith("```"):
            return
        tag = "P"
        val = s
        for t in ("TITLE", "SUBTITLE", "INTRO", "H2", "P", "B", "TH", "TR", "CONCLUSION"):
            prefix = f"[{t}]"
            if s.upper().startswith(prefix):
                tag = t
                val = s[len(prefix):].strip()
                break
        if tag == "TITLE" and not title_seen["v"]:
            title_seen["v"] = val
        if val:
            on_item(tag, val)

    ok, _full, err = _da._call_gemini_stream_lines(
        system_instruction=sys_prompt,
        user_parts=user_parts,
        on_line=_handle_line,
        api_key=api_key,
        max_output_tokens=2800,
        temperature=0.3,
        stop_event=stop_event,
        abort_check_fn=abort_check_fn,
    )
    return ok, title_seen["v"] or "ឯកសារថ្មី", err


# ---------------------------------------------------------------------------
# Word Live Execution (COM Visible Selection.TypeText OR Visible GUI Steps)
# ---------------------------------------------------------------------------

def _word_com_worker_init() -> Tuple[Any, Any, str]:
    mods, mod_err = _try_import_win32com()
    if mods is None:
        return None, None, f"pywin32 unavailable ({mod_err})"
    pythoncom, win32 = mods
    try:
        pythoncom.CoInitialize()
        app = win32.Dispatch("Word.Application")
        app.Visible = True
        doc = app.Documents.Add()
        try:
            app.Activate()
        except Exception:
            pass
        sel = app.Selection
        try:
            sel.Font.Name = "Khmer OS Battambang"
            sel.Font.NameAscii = "Times New Roman"
            sel.Font.Size = 12
        except Exception:
            pass
        return (pythoncom, app, doc, sel), app, ""
    except Exception as exc:
        return None, None, f"Word COM error ({type(exc).__name__}: {exc})"


def _emit_word_item_com(
    com_ctx: Tuple[Any, Any, Any, Any],
    tag: str,
    val: str,
    pending_table: List[List[str]],
    stop_event: Any,
    abort_check_fn: Optional[Callable[[], bool]],
    on_first_char: Optional[Callable[[], None]],
) -> None:
    _pc, _app, doc, sel = com_ctx
    if tag in ("TH", "TR"):
        cols = [c.strip() for c in val.split("|") if c.strip()]
        if cols:
            pending_table.append(cols)
        return

    if pending_table:
        _flush_word_table_com(doc, sel, pending_table, stop_event, abort_check_fn, on_first_char)
        pending_table.clear()

    def _com_type(unit: str) -> None:
        if unit == "\n":
            sel.TypeParagraph()
        elif unit == "\t":
            sel.TypeText("\t")
        else:
            sel.TypeText(unit)

    if tag == "TITLE":
        try:
            sel.Font.Bold = True
            sel.Font.Size = 16
            sel.Font.Name = "Khmer OS Moul Light"
        except Exception:
            pass
    elif tag == "H2":
        try:
            sel.Font.Bold = True
            sel.Font.Size = 13
            sel.Font.Name = "Khmer OS Battambang"
        except Exception:
            pass
    else:
        try:
            sel.Font.Bold = False
            sel.Font.Size = 12
            sel.Font.Name = "Khmer OS Battambang"
            sel.Font.NameAscii = "Times New Roman"
        except Exception:
            pass

    txt = f"• {val}" if tag == "B" else (f"សេចក្ដីសន្និដ្ឋាន៖\n{val}" if tag == "CONCLUSION" else val)
    _ha.type_human_unicode(
        txt,
        press_enter=True,
        stop_event=stop_event,
        abort_check_fn=abort_check_fn,
        com_type_fn=_com_type,
        on_first_char=on_first_char,
    )


def _flush_word_table_com(
    doc: Any,
    sel: Any,
    rows: List[List[str]],
    stop_event: Any,
    abort_check_fn: Optional[Callable[[], bool]],
    on_first_char: Optional[Callable[[], None]],
) -> None:
    if not rows:
        return
    num_rows = len(rows)
    num_cols = max(len(r) for r in rows)
    if num_cols <= 0:
        return
    _ha.ensure_not_aborted(stop_event, abort_check_fn)
    tbl = doc.Tables.Add(sel.Range, num_rows, num_cols)
    try:
        tbl.Borders.Enable = 1
    except Exception:
        pass

    cell_delay = _ha.get_cell_delay()
    for r_idx, row in enumerate(rows, start=1):
        for c_idx in range(1, num_cols + 1):
            _ha.ensure_not_aborted(stop_event, abort_check_fn)
            cell = tbl.Cell(r_idx, c_idx)
            cell.Select()
            if r_idx == 1:
                try:
                    sel.Font.Bold = True
                    cell.Shading.BackgroundPatternColor = 0xF7EAD9  # BGR light blue (#D9EAF7)
                except Exception:
                    pass
            else:
                try:
                    sel.Font.Bold = False
                except Exception:
                    pass
            text_val = str(row[c_idx - 1]) if (c_idx - 1) < len(row) else ""
            if text_val:
                _ha.type_human_unicode(
                    text_val,
                    press_enter=False,
                    stop_event=stop_event,
                    abort_check_fn=abort_check_fn,
                    com_type_fn=lambda u: sel.TypeText(u),
                    on_first_char=on_first_char,
                )
            _ha.interruptible_sleep(cell_delay, stop_event, abort_check_fn)

    # Move selection cleanly below table
    try:
        end_pos = tbl.Range.End
        doc.Range(end_pos, end_pos).Select()
        sel.TypeParagraph()
    except Exception:
        pass


def _execute_word_live(
    topic: str,
    spec_override: Optional[Dict[str, Any]],
    gui: Any,
    clip: Any,
    stop_event: Any,
    abort_check_fn: Optional[Callable[[], bool]],
    progress_fn: Optional[Callable[[str], None]],
    sleep_fn: Optional[Callable[[float], None]],
    timing_out: Dict[str, Any],
) -> Dict[str, Any]:
    import app_launcher as _al

    t0 = time.monotonic()
    _emit(progress_fn, "កំពុងបើក Microsoft Word...")

    # Parallel Word COM / GUI launch AT THE EXACT SAME TIME as Gemini stream!
    launch_box: Dict[str, Any] = {"com_ctx": None, "fallback_used": False, "fb_reason": "", "ready": threading.Event()}

    def _launch_word() -> None:
        com_ctx, _app, fb_err = _word_com_worker_init()
        if com_ctx is not None:
            launch_box["com_ctx"] = com_ctx
            timing_out["route"] = "com"
            timing_out["fallback_used"] = False
        else:
            launch_box["fallback_used"] = True
            launch_box["fb_reason"] = fb_err
            timing_out["route"] = "gui"
            timing_out["fallback_used"] = True
            _log_info(f"[LiveOffice Word] COM unavailable ({fb_err}) — using visible GUI step-by-step")
            res_l = _al.focus_or_launch_app("word", wait_sec=1.2, sleep_fn=sleep_fn)
            launch_box["launch_res"] = res_l
            if res_l.get("ok"):
                _ha.interruptible_sleep(0.5, stop_event, abort_check_fn, sleep_fn=sleep_fn)
                gui.hotkey("ctrl", "n")
                _ha.interruptible_sleep(0.45, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        if timing_out.get("first_action_ms") is None:
            timing_out["first_action_ms"] = int(round((time.monotonic() - t0) * 1000))
        launch_box["ready"].set()

    launch_thread = threading.Thread(target=_launch_word, name="dara_live_word_launch", daemon=True)
    launch_thread.start()

    first_char_recorded = {"v": False}

    def _mark_first_char() -> None:
        if not first_char_recorded["v"]:
            first_char_recorded["v"] = True
            timing_out["first_char_ms"] = int(round((time.monotonic() - t0) * 1000))

    # If pre-built spec provided (`create_word_doc` in human mode), stream its sections into queue directly!
    item_q: "queue.Queue[Optional[Tuple[str, str]]]" = queue.Queue()
    gen_err = {"err": "", "title": str((spec_override or {}).get("title") or "ឯកសារថ្មី")}

    def _producer() -> None:
        try:
            if spec_override is not None:
                title = str(spec_override.get("title") or "ឯកសារថ្មី").strip()
                item_q.put(("TITLE", title))
                if spec_override.get("subtitle"):
                    item_q.put(("SUBTITLE", str(spec_override["subtitle"]).strip()))
                if spec_override.get("introduction"):
                    item_q.put(("INTRO", str(spec_override["introduction"]).strip()))
                for sec in spec_override.get("sections") or []:
                    if not isinstance(sec, dict):
                        continue
                    if sec.get("heading"):
                        item_q.put(("H2", str(sec["heading"]).strip()))
                    for p in sec.get("paragraphs") or []:
                        if str(p or "").strip():
                            item_q.put(("P", str(p).strip()))
                    for b in sec.get("bullets") or []:
                        if str(b or "").strip():
                            item_q.put(("B", str(b).strip()))
                for tbl in spec_override.get("tables") or []:
                    if not isinstance(tbl, dict):
                        continue
                    hdrs = [str(h) for h in (tbl.get("headers") or [])]
                    if hdrs:
                        item_q.put(("TH", " | ".join(hdrs)))
                    for row in tbl.get("rows") or []:
                        item_q.put(("TR", " | ".join(str(c) for c in row)))
                if spec_override.get("conclusion"):
                    item_q.put(("CONCLUSION", str(spec_override["conclusion"]).strip()))
            else:
                ok_s, title_s, err_s = _stream_word_commands(
                    topic=topic,
                    on_item=lambda tag, val: item_q.put((tag, val)),
                    stop_event=stop_event,
                    abort_check_fn=abort_check_fn,
                )
                gen_err["title"] = title_s
                if not ok_s:
                    gen_err["err"] = err_s
        except InterruptedError:
            pass
        except Exception as exc:
            gen_err["err"] = f"{type(exc).__name__}: {exc}"
        finally:
            item_q.put(None)

    prod_thread = threading.Thread(target=_producer, name="dara_live_word_stream", daemon=True)
    prod_thread.start()

    # Wait briefly for Word window / COM readiness, then consume streamed lines live!
    launch_box["ready"].wait(timeout=8.0)
    com_ctx = launch_box.get("com_ctx")
    if com_ctx is None:
        lr = launch_box.get("launch_res") or {}
        if lr and not lr.get("ok"):
            return {"ok": False, "filepath": "", "result": str(lr.get("result") or "មិនអាចបើក Word")}

    pending_table: List[List[str]] = []
    typed_any = False
    try:
        while True:
            _ha.ensure_not_aborted(stop_event, abort_check_fn)
            try:
                item = item_q.get(timeout=0.1)
            except queue.Empty:
                if not prod_thread.is_alive():
                    break
                continue
            if item is None:
                break
            tag, val = item
            typed_any = True
            _emit(progress_fn, f"កំពុងវាយ ({tag})៖ {val[:45]}...")
            if com_ctx is not None:
                _emit_word_item_com(com_ctx, tag, val, pending_table, stop_event, abort_check_fn, _mark_first_char)
            else:
                if tag in ("TH", "TR"):
                    line_txt = " | ".join(c.strip() for c in val.split("|") if c.strip())
                elif tag == "B":
                    line_txt = f"• {val}"
                elif tag == "CONCLUSION":
                    line_txt = f"សេចក្ដីសន្និដ្ឋាន៖\n{val}"
                else:
                    line_txt = val
                _ha.type_human_unicode(
                    line_txt,
                    press_enter=True,
                    stop_event=stop_event,
                    abort_check_fn=abort_check_fn,
                    on_first_char=_mark_first_char,
                    pyperclip_mod=clip,
                    pyautogui_mod=gui,
                    sleep_fn=sleep_fn,
                )
        if com_ctx is not None and pending_table:
            _flush_word_table_com(com_ctx[2], com_ctx[3], pending_table, stop_event, abort_check_fn, _mark_first_char)
    finally:
        if com_ctx is not None:
            try:
                com_ctx[0].CoUninitialize()
            except Exception:
                pass

    if not typed_any and gen_err["err"]:
        return {"ok": False, "filepath": "", "result": gen_err["err"]}
    return {"ok": True, "filepath": "", "result": f"បានវាយអត្ថបទ «{gen_err['title']}» តាមជំហានក្នុង Word រួចរាល់"}


# ---------------------------------------------------------------------------
# Excel Live Execution (COM Visible Cells + Borders + Char-by-Char Formula OR GUI)
# ---------------------------------------------------------------------------

def _execute_excel_live(
    topic: str,
    spec_override: Optional[Dict[str, Any]],
    gui: Any,
    clip: Any,
    stop_event: Any,
    abort_check_fn: Optional[Callable[[], bool]],
    progress_fn: Optional[Callable[[str], None]],
    sleep_fn: Optional[Callable[[float], None]],
    timing_out: Dict[str, Any],
) -> Dict[str, Any]:
    import app_launcher as _al
    import desktop_agent as _da

    t0 = time.monotonic()
    _emit(progress_fn, "កំពុងបើក Microsoft Excel...")

    launch_box: Dict[str, Any] = {"com_ctx": None, "launch_res": None, "ready": threading.Event()}

    def _launch_excel() -> None:
        mods, mod_err = _try_import_win32com()
        if mods is not None:
            pythoncom, win32 = mods
            try:
                pythoncom.CoInitialize()
                app = win32.Dispatch("Excel.Application")
                app.Visible = True
                app.ScreenUpdating = True
                wb = app.Workbooks.Add()
                ws = wb.ActiveSheet
                launch_box["com_ctx"] = (pythoncom, app, wb, ws)
                timing_out["route"] = "com"
                timing_out["fallback_used"] = False
            except Exception as exc:
                mod_err = f"Excel COM error ({type(exc).__name__}: {exc})"
        if launch_box["com_ctx"] is None:
            timing_out["route"] = "gui"
            timing_out["fallback_used"] = True
            _log_info(f"[LiveOffice Excel] COM unavailable ({mod_err}) — using visible GUI cell-by-cell")
            res_l = _al.focus_or_launch_app("excel", wait_sec=1.2, sleep_fn=sleep_fn)
            launch_box["launch_res"] = res_l
            if res_l.get("ok"):
                _ha.interruptible_sleep(0.5, stop_event, abort_check_fn, sleep_fn=sleep_fn)
                gui.hotkey("ctrl", "n")
                _ha.interruptible_sleep(0.45, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        if timing_out.get("first_action_ms") is None:
            timing_out["first_action_ms"] = int(round((time.monotonic() - t0) * 1000))
        launch_box["ready"].set()

    threading.Thread(target=_launch_excel, name="dara_live_excel_launch", daemon=True).start()

    if spec_override is not None:
        ok, spec, err = True, spec_override, ""
    else:
        ok, spec, err = _da.generate_structured_excel_json(topic=topic)

    launch_box["ready"].wait(timeout=8.0)
    com_ctx = launch_box.get("com_ctx")
    if not ok:
        if com_ctx is not None:
            try:
                com_ctx[0].CoUninitialize()
            except Exception:
                pass
        return {"ok": False, "filepath": "", "result": err or "មិនអាចបង្កើតទិន្នន័យ Excel"}

    headers = [str(h) for h in (spec.get("headers") or [])]
    rows = spec.get("rows") if isinstance(spec.get("rows"), list) else []
    formulas = spec.get("formulas") if isinstance(spec.get("formulas"), dict) else {}

    first_char_recorded = {"v": False}

    def _mark_first_char() -> None:
        if not first_char_recorded["v"]:
            first_char_recorded["v"] = True
            timing_out["first_char_ms"] = int(round((time.monotonic() - t0) * 1000))

    cell_delay = _ha.get_cell_delay()

    if com_ctx is not None:
        pythoncom, app, _wb, ws = com_ctx
        try:
            def _type_excel_cell_com(r_idx: int, c_idx: int, raw_val: Any, is_header: bool = False) -> None:
                _ha.ensure_not_aborted(stop_event, abort_check_fn)
                cell = ws.Cells(r_idx, c_idx)
                cell.Select()
                s_val = str(raw_val or "")
                is_formula = s_val.startswith("=")
                acc = {"text": ""}

                def _step_unit(unit: str) -> None:
                    acc["text"] += unit
                    # Keep literal formula display while typing character-by-character before finalizing Formula
                    cell.Value = ("'" + acc["text"]) if is_formula else acc["text"]

                if s_val:
                    _ha.type_human_unicode(
                        s_val,
                        press_enter=False,
                        stop_event=stop_event,
                        abort_check_fn=abort_check_fn,
                        com_type_fn=_step_unit,
                        on_first_char=_mark_first_char,
                    )
                if is_formula:
                    cell.Formula = s_val
                if is_header:
                    try:
                        cell.Font.Bold = True
                        cell.Interior.Color = 0xF7EAD9
                    except Exception:
                        pass
                _ha.interruptible_sleep(cell_delay, stop_event, abort_check_fn)

            if headers:
                _emit(progress_fn, "កំពុងបំពេញក្បាលតារាង Excel...")
                for ci, hdr in enumerate(headers, start=1):
                    _type_excel_cell_com(1, ci, hdr, is_header=True)

            start_r = 2 if headers else 1
            for r_off, row in enumerate(rows):
                if not isinstance(row, (list, tuple)):
                    continue
                _emit(progress_fn, f"កំពុងបំពេញជួរទី {r_off + 1}/{len(rows)} ក្នុង Excel...")
                for ci, val in enumerate(row, start=1):
                    _type_excel_cell_com(start_r + r_off, ci, val, is_header=False)

            for cell_ref, formula_str in formulas.items():
                _ha.ensure_not_aborted(stop_event, abort_check_fn)
                rng = ws.Range(str(cell_ref))
                rng.Select()
                _type_excel_cell_com(int(rng.Row), int(rng.Column), str(formula_str), is_header=True)

            # Borders + Auto-Fit
            try:
                max_r = max(1, start_r + len(rows) - 1)
                max_c = max(1, len(headers) or (len(rows[0]) if rows else 1))
                used = ws.Range(ws.Cells(1, 1), ws.Cells(max_r, max_c))
                used.Borders.LineStyle = 1
                ws.Columns.AutoFit()
            except Exception:
                pass
            return {"ok": True, "filepath": "", "result": f"បានបំពេញតារាង Excel ({len(rows)} ជួរ) តាមជំហានលើអេក្រង់រួចរាល់"}
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    # Visible GUI cell-by-cell fallback (NO office_tools!)
    lr = launch_box.get("launch_res") or {}
    if lr and not lr.get("ok"):
        return {"ok": False, "filepath": "", "result": str(lr.get("result") or "មិនអាចបើក Excel")}

    if headers:
        _emit(progress_fn, "កំពុងបំពេញក្បាលតារាង Excel...")
        for ci, hdr in enumerate(headers):
            _ha.type_human_unicode(
                hdr,
                press_enter=False,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                on_first_char=_mark_first_char,
                pyperclip_mod=clip,
                pyautogui_mod=gui,
                sleep_fn=sleep_fn,
            )
            gui.press("tab" if ci < len(headers) - 1 else "enter")
            _ha.interruptible_sleep(cell_delay, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        if len(headers) > 1:
            gui.press("home")

    for ri, row in enumerate(rows, start=1):
        if not isinstance(row, (list, tuple)):
            continue
        _emit(progress_fn, f"កំពុងបំពេញជួរទី {ri}/{len(rows)} ក្នុង Excel...")
        vals = [str(v) for v in row]
        for ci, val in enumerate(vals):
            _ha.type_human_unicode(
                val,
                press_enter=False,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                on_first_char=_mark_first_char,
                pyperclip_mod=clip,
                pyautogui_mod=gui,
                sleep_fn=sleep_fn,
            )
            gui.press("tab" if ci < len(vals) - 1 else "enter")
            _ha.interruptible_sleep(cell_delay, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        if len(vals) > 1:
            gui.press("home")

    if formulas:
        for _ref, formula_str in formulas.items():
            _ha.type_human_unicode(
                str(formula_str),
                press_enter=True,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                on_first_char=_mark_first_char,
                pyperclip_mod=clip,
                pyautogui_mod=gui,
                sleep_fn=sleep_fn,
            )
            gui.press("tab")
            _ha.interruptible_sleep(cell_delay, stop_event, abort_check_fn, sleep_fn=sleep_fn)

    return {"ok": True, "filepath": "", "result": f"បានបំពេញតារាង Excel ({len(rows)} ជួរ) ម្ដងមួយក្រឡាលើអេក្រង់រួចរាល់"}


# ---------------------------------------------------------------------------
# PowerPoint Live Execution (16:9 Parallel Photos + Slide-by-Slide COM or GUI)
# ---------------------------------------------------------------------------

def _paste_image_bytes_human(
    img_bytes: bytes,
    gui: Any,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> bool:
    if not img_bytes:
        return False
    _ha.ensure_not_aborted(stop_event, abort_check_fn)
    try:
        import io
        from PIL import Image
        import win32clipboard  # type: ignore

        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        bmp_buf = io.BytesIO()
        img.save(bmp_buf, "BMP")
        dib_data = bmp_buf.getvalue()[14:]
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib_data)
        finally:
            win32clipboard.CloseClipboard()
        gui.hotkey("ctrl", "v")
        _ha.interruptible_sleep(0.3, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        return True
    except Exception:
        return False


def _execute_powerpoint_live(
    topic: str,
    spec_override: Optional[Dict[str, Any]],
    gui: Any,
    clip: Any,
    stop_event: Any,
    abort_check_fn: Optional[Callable[[], bool]],
    progress_fn: Optional[Callable[[str], None]],
    sleep_fn: Optional[Callable[[float], None]],
    timing_out: Dict[str, Any],
) -> Dict[str, Any]:
    import app_launcher as _al
    import desktop_agent as _da
    import office_tools as _ot

    t0 = time.monotonic()
    _emit(progress_fn, "កំពុងបើក Microsoft PowerPoint...")

    launch_box: Dict[str, Any] = {"com_ctx": None, "launch_res": None, "ready": threading.Event()}

    def _launch_ppt() -> None:
        mods, mod_err = _try_import_win32com()
        if mods is not None:
            pythoncom, win32 = mods
            try:
                pythoncom.CoInitialize()
                app = win32.Dispatch("PowerPoint.Application")
                app.Visible = True
                prs = app.Presentations.Add()
                try:
                    prs.PageSetup.SlideWidth = 960
                    prs.PageSetup.SlideHeight = 540
                except Exception:
                    pass
                launch_box["com_ctx"] = (pythoncom, app, prs)
                timing_out["route"] = "com"
                timing_out["fallback_used"] = False
            except Exception as exc:
                mod_err = f"PowerPoint COM error ({type(exc).__name__}: {exc})"
        if launch_box["com_ctx"] is None:
            timing_out["route"] = "gui"
            timing_out["fallback_used"] = True
            _log_info(f"[LiveOffice PowerPoint] COM unavailable ({mod_err}) — using visible GUI slide-by-slide")
            res_l = _al.focus_or_launch_app("powerpoint", wait_sec=1.2, sleep_fn=sleep_fn)
            launch_box["launch_res"] = res_l
            if res_l.get("ok"):
                _ha.interruptible_sleep(0.55, stop_event, abort_check_fn, sleep_fn=sleep_fn)
                gui.hotkey("ctrl", "n")
                _ha.interruptible_sleep(0.45, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        if timing_out.get("first_action_ms") is None:
            timing_out["first_action_ms"] = int(round((time.monotonic() - t0) * 1000))
        launch_box["ready"].set()

    threading.Thread(target=_launch_ppt, name="dara_live_ppt_launch", daemon=True).start()

    if spec_override is not None:
        ok, spec, err = True, spec_override, ""
    else:
        n_slides = _ot.parse_requested_slide_count(topic, default=6)
        ok, spec, err = _da.generate_structured_slides_json(topic=topic, num_slides=n_slides)

    launch_box["ready"].wait(timeout=8.0)
    com_ctx = launch_box.get("com_ctx")
    if not ok:
        if com_ctx is not None:
            try:
                com_ctx[0].CoUninitialize()
            except Exception:
                pass
        return {"ok": False, "filepath": "", "result": err or "មិនអាចបង្កើតស្លាយ PowerPoint"}

    slides = spec.get("slides") if isinstance(spec.get("slides"), list) else []
    deck_title = str(spec.get("deck_title") or "បទបង្ហាញ").strip()

    # Prefetch Wikimedia photos in background pool while Slide 1 starts typing!
    img_futures: Dict[int, Any] = {}
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    for idx, sl in enumerate(slides, start=1):
        if isinstance(sl, dict) and sl.get("image_query") and idx <= 5:
            img_futures[idx] = pool.submit(_ot.fetch_wikimedia_image, str(sl["image_query"]))

    first_char_recorded = {"v": False}

    def _mark_first_char() -> None:
        if not first_char_recorded["v"]:
            first_char_recorded["v"] = True
            timing_out["first_char_ms"] = int(round((time.monotonic() - t0) * 1000))

    try:
        if com_ctx is not None:
            pythoncom, _app, prs = com_ctx
            try:
                for idx, slide in enumerate(slides, start=1):
                    if not isinstance(slide, dict):
                        continue
                    _ha.ensure_not_aborted(stop_event, abort_check_fn)
                    s_title = str(slide.get("title") or f"ស្លាយទី {idx}").strip()
                    s_sub = str(slide.get("subtitle") or "").strip()
                    bullets = [str(b).strip() for b in (slide.get("bullets") or []) if str(b).strip()]
                    _emit(progress_fn, f"កំពុងរៀបស្លាយទី {idx}/{len(slides)}៖ {s_title[:40]}")

                    layout_id = 1 if idx == 1 else 2  # ppLayoutTitle=1, ppLayoutText=2
                    sl_obj = prs.Slides.Add(idx, layout_id)
                    try:
                        sl_obj.Select()
                    except Exception:
                        pass

                    # Type title unit-by-unit into title shape
                    if sl_obj.Shapes.Count >= 1:
                        tr_title = sl_obj.Shapes(1).TextFrame.TextRange
                        title_acc = {"t": ""}

                        def _step_t(u: str) -> None:
                            title_acc["t"] += u
                            tr_title.Text = title_acc["t"]

                        _ha.type_human_unicode(s_title, press_enter=False, stop_event=stop_event, abort_check_fn=abort_check_fn, com_type_fn=_step_t, on_first_char=_mark_first_char)

                    # Type subtitle/bullets one bullet at a time
                    body_lines = ([s_sub] if s_sub else []) + [f"• {b}" for b in bullets]
                    if body_lines and sl_obj.Shapes.Count >= 2:
                        tr_body = sl_obj.Shapes(2).TextFrame.TextRange
                        body_acc = {"t": ""}

                        def _step_b(u: str) -> None:
                            body_acc["t"] += u
                            tr_body.Text = body_acc["t"]

                        _ha.type_human_unicode("\n".join(body_lines), press_enter=False, stop_event=stop_event, abort_check_fn=abort_check_fn, com_type_fn=_step_b, on_first_char=_mark_first_char)

                    # Insert background-downloaded real photo when ready
                    if idx in img_futures:
                        try:
                            img_bytes = img_futures[idx].result(timeout=4.0)
                            if img_bytes:
                                tmp_jpg = os.path.join(tempfile.gettempdir(), f"dara_ppt_live_{os.getpid()}_{idx}.jpg")
                                try:
                                    with open(tmp_jpg, "wb") as jf:
                                        jf.write(img_bytes)
                                    sl_obj.Shapes.AddPicture(tmp_jpg, False, True, 560, 120, 350, 260)
                                finally:
                                    if os.path.isfile(tmp_jpg):
                                        os.remove(tmp_jpg)
                        except Exception:
                            pass
                return {"ok": True, "filepath": "", "result": f"បានរៀបស្លាយ «{deck_title}» ({len(slides)} ស្លាយ) តាមជំហានក្នុង PowerPoint រួចរាល់"}
            finally:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass

        # Visible GUI fallback
        lr = launch_box.get("launch_res") or {}
        if lr and not lr.get("ok"):
            return {"ok": False, "filepath": "", "result": str(lr.get("result") or "មិនអាចបើក PowerPoint")}

        for idx, slide in enumerate(slides, start=1):
            if not isinstance(slide, dict):
                continue
            _ha.ensure_not_aborted(stop_event, abort_check_fn)
            s_title = str(slide.get("title") or f"ស្លាយទី {idx}").strip()
            s_sub = str(slide.get("subtitle") or "").strip()
            bullets = [str(b).strip() for b in (slide.get("bullets") or []) if str(b).strip()]
            _emit(progress_fn, f"កំពុងរៀបស្លាយទី {idx}/{len(slides)}៖ {s_title[:40]}")

            if idx > 1:
                gui.hotkey("ctrl", "m")
                _ha.interruptible_sleep(0.35, stop_event, abort_check_fn, sleep_fn=sleep_fn)

            gui.press("tab")
            _ha.interruptible_sleep(0.08, stop_event, abort_check_fn, sleep_fn=sleep_fn)
            gui.press("enter")
            _ha.type_human_unicode(
                s_title,
                press_enter=False,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                on_first_char=_mark_first_char,
                pyperclip_mod=clip,
                pyautogui_mod=gui,
                sleep_fn=sleep_fn,
            )
            gui.press("escape")
            gui.press("tab")
            gui.press("enter")

            body_lines = ([s_sub] if s_sub else []) + bullets
            if body_lines:
                _ha.type_human_unicode(
                    "\n".join(body_lines),
                    press_enter=False,
                    stop_event=stop_event,
                    abort_check_fn=abort_check_fn,
                    on_first_char=_mark_first_char,
                    pyperclip_mod=clip,
                    pyautogui_mod=gui,
                    sleep_fn=sleep_fn,
                )
            gui.press("escape")

            if idx in img_futures:
                try:
                    img_bytes = img_futures[idx].result(timeout=4.0)
                    if img_bytes:
                        _paste_image_bytes_human(img_bytes, gui, stop_event, abort_check_fn, sleep_fn=sleep_fn)
                except Exception:
                    pass

        return {"ok": True, "filepath": "", "result": f"បានរៀបស្លាយ «{deck_title}» ({len(slides)} ស្លាយ) តាមជំហានក្នុង PowerPoint រួចរាល់"}
    finally:
        pool.shutdown(wait=False)


# ---------------------------------------------------------------------------
# Public Entrypoints
# ---------------------------------------------------------------------------

def execute_live_office_task(
    goal: str,
    kind: str,
    allowed_dirs: Optional[Sequence[str]] = None,
    api_key: Optional[str] = None,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    pyautogui_mod: Any = None,
    pyperclip_mod: Any = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """
    Executes Word / Excel / PowerPoint visibly on screen in `human` mode with parallel
    app launch + streaming text + character/cluster human typing. Never calls `office_tools.py`
    to silently generate files behind the scenes.
    """
    _ha.ensure_not_aborted(stop_event, abort_check_fn)
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore
    clip = pyperclip_mod
    if clip is None:
        import pyperclip as clip  # type: ignore

    target = str(kind or "").strip().lower()
    timing: Dict[str, Any] = {"route": "gui", "fallback_used": False, "first_action_ms": None, "first_char_ms": None}

    try:
        if target == "word":
            res = _execute_word_live(goal, None, gui, clip, stop_event, abort_check_fn, progress_fn, sleep_fn, timing)
        elif target == "excel":
            res = _execute_excel_live(goal, None, gui, clip, stop_event, abort_check_fn, progress_fn, sleep_fn, timing)
        elif target == "powerpoint":
            res = _execute_powerpoint_live(goal, None, gui, clip, stop_event, abort_check_fn, progress_fn, sleep_fn, timing)
        else:
            res = {"ok": False, "filepath": "", "result": f"Unsupported live office kind: {target}"}
        res["perf"] = timing
        return res
    except InterruptedError as exc:
        return {"ok": False, "aborted": True, "filepath": "", "result": str(exc) or "បានបញ្ឈប់តាមសំណើ", "perf": timing}


def execute_live_office_spec(
    kind: str,
    spec: Dict[str, Any],
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    pyautogui_mod: Any = None,
    pyperclip_mod: Any = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """Executes an already-planned `word`/`excel`/`powerpoint` spec visibly on screen in `human` mode."""
    _ha.ensure_not_aborted(stop_event, abort_check_fn)
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore
    clip = pyperclip_mod
    if clip is None:
        import pyperclip as clip  # type: ignore

    target = str(kind or "").strip().lower()
    timing: Dict[str, Any] = {"route": "gui", "fallback_used": False, "first_action_ms": None, "first_char_ms": None}
    try:
        if target == "word":
            res = _execute_word_live("", spec, gui, clip, stop_event, abort_check_fn, progress_fn, sleep_fn, timing)
        elif target == "excel":
            res = _execute_excel_live("", spec, gui, clip, stop_event, abort_check_fn, progress_fn, sleep_fn, timing)
        elif target == "powerpoint":
            res = _execute_powerpoint_live("", spec, gui, clip, stop_event, abort_check_fn, progress_fn, sleep_fn, timing)
        else:
            res = {"ok": False, "filepath": "", "result": f"Unsupported live office kind: {target}"}
        res["perf"] = timing
        return res
    except InterruptedError as exc:
        return {"ok": False, "aborted": True, "filepath": "", "result": str(exc) or "បានបញ្ឈប់តាមសំណើ", "perf": timing}


def execute_live_notepad_task(
    text_or_topic: str,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    pyautogui_mod: Any = None,
    pyperclip_mod: Any = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """Opens Notepad immediately and types the requested text character/cluster-by-cluster (zero Vision screenshot)."""
    import app_launcher as _al

    _ha.ensure_not_aborted(stop_event, abort_check_fn)
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore
    clip = pyperclip_mod
    if clip is None:
        import pyperclip as clip  # type: ignore

    t0 = time.monotonic()
    _emit(progress_fn, "កំពុងបើក Notepad...")
    res_l = _al.focus_or_launch_app("notepad", wait_sec=0.8, sleep_fn=sleep_fn)
    first_action_ms = int(round((time.monotonic() - t0) * 1000))
    if not res_l.get("ok"):
        return {"ok": False, "result": str(res_l.get("result") or "មិនអាចបើក Notepad")}

    _ha.interruptible_sleep(0.35, stop_event, abort_check_fn, sleep_fn=sleep_fn)
    first_char_ms_box = {"ms": None}
    try:
        _ha.type_human_unicode(
            text_or_topic,
            press_enter=False,
            stop_event=stop_event,
            abort_check_fn=abort_check_fn,
            on_first_char=lambda: first_char_ms_box.__setitem__("ms", int(round((time.monotonic() - t0) * 1000))) if first_char_ms_box["ms"] is None else None,
            pyperclip_mod=clip,
            pyautogui_mod=gui,
            sleep_fn=sleep_fn,
        )
    except InterruptedError as exc:
        return {"ok": False, "aborted": True, "result": str(exc)}

    return {
        "ok": True,
        "result": f"បានបើក Notepad និងវាយអត្ថបទតាមជំហានរួចរាល់",
        "perf": {"route": "gui", "fallback_used": False, "first_action_ms": first_action_ms, "first_char_ms": first_char_ms_box["ms"]},
    }

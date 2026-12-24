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
try:
    import office_bridge as _ob
except ImportError:
    from pc_agent import office_bridge as _ob  # type: ignore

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

def _com_call_retry(fn: Callable[[], Any], retries: int = 4, delay_sec: float = 0.2) -> Any:
    """Retries transient COM `RPC_E_CALL_REJECTED` (-2147418111) while Office initializes."""
    last_exc: Optional[Exception] = None
    for attempt in range(max(1, int(retries))):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            hres = getattr(exc, "hresult", None)
            if hres == -2147418111 or "call was rejected by callee" in str(exc).lower():
                time.sleep(delay_sec * (attempt + 1))
                continue
            raise
    if last_exc is not None:
        raise last_exc
    return None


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
    include_conclusion: bool = False,
) -> Tuple[bool, str, str]:
    """
    Streams structured Word document lines (`[TITLE]`, `[SUBTITLE]`, `[INTRO]`, `[H2]`,
    `[P]`, `[B]`, `[TH]`, `[TR]`, optional `[CONCLUSION]`) in real time via Gemini SSE so Word begins typing immediately.
    """
    import desktop_agent as _da

    conc_block = (
        "[CONCLUSION] សេចក្ដីសន្និដ្ឋាន\n"
        if include_conclusion
        else "ហាមដាច់ខាតកុំដាក់ [CONCLUSION] ឬ សេចក្ដីសន្និដ្ឋាន!\n"
    )
    sys_prompt = (
        "អ្នកគឺជាអ្នកនិពន្ធឯកសារ Word អាជីពជាភាសាខ្មែរ/អង់គ្លេស។\n"
        "ចូរសរសេរអត្ថបទតាមទម្រង់ Line-by-Line Tags ខាងក្រោម (១ បន្ទាត់ ១ Tag, ហាមដាក់ ``` ឬ Markdown ផ្សេង)៖\n"
        "[TITLE] ចំណងជើងធំ\n"
        "[SUBTITLE] ចំណងជើងរងខ្លី\n"
        "[INTRO] កថាខណ្ឌសេចក្ដីផ្ដើម\n"
        "[H2] ១. ចំណងជើងផ្នែកទី ១\n"
        "[P] កថាខណ្ឌពន្យល់ក្បោះក្បាយ\n"
        "[B] ចំណុចសំខាន់ ១\n"
        "[TH] ចំណុច | ការពិពណ៌នា\n"
        "[TR] ទិន្នន័យ ១ | ការបកស្រាយ ១\n"
        f"{conc_block}"
        "ហាមប្រឌិតតួលេខ/កាលបរិច្ឆេទ/ឈ្មោះគ្មានប្រភពពិត (ដាក់ [គួរផ្ទៀងផ្ទាត់៖ ...] បើមិនច្បាស់)។\n"
        "សរសេរជាភាសាខ្មែរ (ឬអង់គ្លេសបើអ្នកប្រើសុំជាអង់គ្លេស) ឱ្យបានពេញលេញតាមប្រវែងដែលអ្នកប្រើសុំ។"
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
        max_output_tokens=8192,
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
            _ob.apply_word_font(sel.Font, "Khmer OS Battambang", size_pt=11.5, bold=False, italic=False, ascii_name="Times New Roman")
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
            _com_call_retry(lambda: sel.TypeParagraph())
        elif unit == "\t":
            _com_call_retry(lambda: sel.TypeText("\t"))
        else:
            _com_call_retry(lambda: sel.TypeText(unit))

    if tag == "TITLE":
        _ob.apply_word_font(sel.Font, "Khmer OS Moul Light", size_pt=17.0, bold=True, italic=False, color_rgb=(0x1E, 0x3A, 0x8A))
    elif tag in ("SUBTITLE", "H2"):
        _ob.apply_word_font(sel.Font, "Khmer OS Moul Light", size_pt=13.5, bold=True, italic=False, color_rgb=(0x1D, 0x4E, 0xD8))
    else:
        _ob.apply_word_font(sel.Font, "Khmer OS Battambang", size_pt=11.5, bold=False, italic=False, color_rgb=(0x11, 0x18, 0x27), ascii_name="Times New Roman")

    txt = f"• {val}" if tag == "B" else (f"សេចក្ដីសន្និដ្ឋាន៖\n{val}" if tag == "CONCLUSION" else val)
    _ha.type_human_unicode(
        txt,
        press_enter=True,
        stop_event=stop_event,
        abort_check_fn=abort_check_fn,
        com_type_fn=_com_type,
        on_first_char=on_first_char,
        chunk_mode=True,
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
                _ob.apply_word_font(sel.Font, "Khmer OS Battambang", size_pt=11.0, bold=True, italic=False)
                try:
                    cell.Shading.BackgroundPatternColor = 0xF7EAD9  # BGR light blue (#D9EAF7)
                except Exception:
                    pass
            else:
                _ob.apply_word_font(sel.Font, "Khmer OS Battambang", size_pt=11.0, bold=False, italic=False)
            text_val = str(row[c_idx - 1]) if (c_idx - 1) < len(row) else ""
            if text_val:
                _ha.type_human_unicode(
                    text_val,
                    press_enter=False,
                    stop_event=stop_event,
                    abort_check_fn=abort_check_fn,
                    com_type_fn=lambda u: sel.TypeText(u),
                    on_first_char=on_first_char,
                    chunk_mode=True,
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

    first_char_recorded = {"v": False}

    def _mark_first_char() -> None:
        if not first_char_recorded["v"]:
            first_char_recorded["v"] = True
            timing_out["first_char_ms"] = int(round((time.monotonic() - t0) * 1000))

    # Start Gemini SSE/spec producer thread FIRST so it overlaps with COM launch!
    # IMPORTANT: COM (`Word.Application`, `doc`, `sel`) MUST be created AND used on THIS SAME thread
    # to prevent `0x800401fd` (`CO_E_OBJNOTCONNECTED` / `AttributeError: <unknown>.TypeText`)!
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

    # Initialize Word COM DIRECTLY on this calling thread (exact same STA apartment!)
    com_ctx, _app, fb_err = _word_com_worker_init()
    launch_res: Dict[str, Any] = {}
    if com_ctx is not None:
        timing_out["route"] = "com"
        timing_out["fallback_used"] = False
    else:
        timing_out["route"] = "gui"
        timing_out["fallback_used"] = True
        _log_info(f"[LiveOffice Word] COM unavailable ({fb_err}) — using visible GUI step-by-step")
        launch_res = _al.focus_or_launch_app("word", wait_sec=1.2, sleep_fn=sleep_fn)
        if launch_res.get("ok"):
            _ha.interruptible_sleep(0.5, stop_event, abort_check_fn, sleep_fn=sleep_fn)
            gui.hotkey("ctrl", "n")
            _ha.interruptible_sleep(0.45, stop_event, abort_check_fn, sleep_fn=sleep_fn)
    if timing_out.get("first_action_ms") is None:
        timing_out["first_action_ms"] = int(round((time.monotonic() - t0) * 1000))

    if com_ctx is None and launch_res and not launch_res.get("ok"):
        return {"ok": False, "filepath": "", "result": str(launch_res.get("result") or "មិនអាចបើក Word")}

    pending_table: List[List[str]] = []
    typed_any = False
    com_failed_midway = False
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
            if com_ctx is not None and not com_failed_midway:
                try:
                    _emit_word_item_com(com_ctx, tag, val, pending_table, stop_event, abort_check_fn, _mark_first_char)
                    continue
                except InterruptedError:
                    raise
                except Exception as com_exc:
                    com_failed_midway = True
                    timing_out["route"] = "gui"
                    timing_out["fallback_used"] = True
                    _log_info(f"[LiveOffice Word] Mid-stream COM error ({type(com_exc).__name__}: {com_exc}) — switching to GUI typing")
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
        doc_name_seen = ""
        if com_ctx is not None and not com_failed_midway and pending_table:
            _flush_word_table_com(com_ctx[2], com_ctx[3], pending_table, stop_event, abort_check_fn, _mark_first_char)
        if com_ctx is not None:
            try:
                doc_name_seen = str(getattr(com_ctx[2], "Name", "") or "")
            except Exception:
                doc_name_seen = ""
    finally:
        if com_ctx is not None:
            try:
                com_ctx[0].CoUninitialize()
            except Exception:
                pass

    if not typed_any and gen_err["err"]:
        return {"ok": False, "filepath": "", "doc_name": doc_name_seen, "result": gen_err["err"]}
    return {"ok": True, "filepath": "", "doc_name": doc_name_seen, "result": f"បានវាយអត្ថបទ «{gen_err['title']}» តាមជំហានក្នុង Word រួចរាល់"}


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

    # Generate Excel JSON in parallel (pure HTTP, no COM) while THIS thread initializes Excel COM!
    gen_box: Dict[str, Any] = {"ok": False, "spec": None, "err": ""}

    def _gen_excel() -> None:
        if spec_override is not None:
            gen_box["ok"], gen_box["spec"], gen_box["err"] = True, spec_override, ""
        else:
            gen_box["ok"], gen_box["spec"], gen_box["err"] = _da.generate_structured_excel_json(topic=topic)

    gen_thread = threading.Thread(target=_gen_excel, name="dara_live_excel_gen", daemon=True)
    gen_thread.start()

    # Initialize Excel COM DIRECTLY on this calling thread (same STA apartment!)
    com_ctx = None
    launch_res: Dict[str, Any] = {}
    mods, mod_err = _try_import_win32com()
    if mods is not None:
        pythoncom, win32 = mods
        try:
            pythoncom.CoInitialize()
            app = win32.Dispatch("Excel.Application")
            app.Visible = True
            app.ScreenUpdating = True
            wb = _com_call_retry(lambda: app.Workbooks.Add())
            ws = wb.ActiveSheet
            com_ctx = (pythoncom, app, wb, ws)
            timing_out["route"] = "com"
            timing_out["fallback_used"] = False
        except Exception as exc:
            mod_err = f"Excel COM error ({type(exc).__name__}: {exc})"
    if com_ctx is None:
        timing_out["route"] = "gui"
        timing_out["fallback_used"] = True
        _log_info(f"[LiveOffice Excel] COM unavailable ({mod_err}) — using visible GUI cell-by-cell")
        launch_res = _al.focus_or_launch_app("excel", wait_sec=1.2, sleep_fn=sleep_fn)
        if launch_res.get("ok"):
            _ha.interruptible_sleep(0.5, stop_event, abort_check_fn, sleep_fn=sleep_fn)
            gui.hotkey("ctrl", "n")
            _ha.interruptible_sleep(0.45, stop_event, abort_check_fn, sleep_fn=sleep_fn)
    if timing_out.get("first_action_ms") is None:
        timing_out["first_action_ms"] = int(round((time.monotonic() - t0) * 1000))

    gen_thread.join(timeout=35.0)
    ok, spec, err = bool(gen_box["ok"]), gen_box["spec"] or {}, str(gen_box["err"] or "")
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
            aligned_rows = _ob.align_excel_row_formulas(rows, first_data_row=start_r)
            for r_off, row in enumerate(aligned_rows):
                if not isinstance(row, (list, tuple)):
                    continue
                _emit(progress_fn, f"កំពុងបំពេញជួរទី {r_off + 1}/{len(aligned_rows)} ក្នុង Excel...")
                for ci, val in enumerate(row, start=1):
                    _type_excel_cell_com(start_r + r_off, ci, val, is_header=False)

            # Re-align shifted formula refs (e.g. AI wrote E4..E7 assuming Row 4 while headers sit on Row 1!)
            formula_items: List[Tuple[str, str]] = [(str(k), str(v)) for k, v in formulas.items()]
            if headers and formula_items and aligned_rows:
                parsed_f = []
                for ref_s, f_s in formula_items:
                    m_ref = re.fullmatch(r"([A-Za-z]{1,3})(\d+)", ref_s.strip().replace("$", ""))
                    if m_ref:
                        parsed_f.append((m_ref.group(1).upper(), int(m_ref.group(2)), f_s))
                min_fr = min((x[1] for x in parsed_f), default=0)
                if parsed_f and min_fr >= 4 and (min_fr - start_r) > 0 and len(parsed_f) <= len(aligned_rows) + 2:
                    shift = min_fr - start_r
                    fixed_items: List[Tuple[str, str]] = []
                    for col_l, orig_r, f_s in parsed_f:
                        new_r = max(start_r, orig_r - shift)
                        def _shift_ref(m_r: re.Match[str]) -> str:
                            if m_r.group(2) == "$":
                                return m_r.group(0)
                            rn = int(m_r.group(3))
                            if rn >= min_fr and rn <= min_fr + len(aligned_rows) - 1:
                                return f"{m_r.group(1)}{m_r.group(2)}{max(start_r, rn - shift)}"
                            return m_r.group(0)
                        new_f = re.sub(r"(\$?[A-Za-z]{1,3})(\$?)(\d+)", _shift_ref, f_s)
                        fixed_items.append((f"{col_l}{new_r}", new_f))
                    formula_items = fixed_items

            for cell_ref, formula_str in formula_items:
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
    if launch_res and not launch_res.get("ok"):
        return {"ok": False, "filepath": "", "result": str(launch_res.get("result") or "មិនអាចបើក Excel")}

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

    # Generate slide JSON in parallel (pure HTTP, no COM) while THIS thread initializes PowerPoint COM!
    gen_box: Dict[str, Any] = {"ok": False, "spec": None, "err": ""}

    def _gen_ppt() -> None:
        if spec_override is not None:
            gen_box["ok"], gen_box["spec"], gen_box["err"] = True, spec_override, ""
        else:
            n_slides = _ot.parse_requested_slide_count(topic, default=6)
            gen_box["ok"], gen_box["spec"], gen_box["err"] = _da.generate_structured_slides_json(topic=topic, num_slides=n_slides)

    gen_thread = threading.Thread(target=_gen_ppt, name="dara_live_ppt_gen", daemon=True)
    gen_thread.start()

    # Initialize PowerPoint COM DIRECTLY on this calling thread (same STA apartment!)
    com_ctx = None
    launch_res: Dict[str, Any] = {}
    mods, mod_err = _try_import_win32com()
    if mods is not None:
        pythoncom, win32 = mods
        try:
            pythoncom.CoInitialize()
            app = win32.Dispatch("PowerPoint.Application")
            app.Visible = True
            prs = _com_call_retry(lambda: app.Presentations.Add())
            try:
                prs.PageSetup.SlideWidth = 960
                prs.PageSetup.SlideHeight = 540
            except Exception:
                pass
            com_ctx = (pythoncom, app, prs)
            timing_out["route"] = "com"
            timing_out["fallback_used"] = False
        except Exception as exc:
            mod_err = f"PowerPoint COM error ({type(exc).__name__}: {exc})"
    if com_ctx is None:
        timing_out["route"] = "gui"
        timing_out["fallback_used"] = True
        _log_info(f"[LiveOffice PowerPoint] COM unavailable ({mod_err}) — using visible GUI slide-by-slide")
        launch_res = _al.focus_or_launch_app("powerpoint", wait_sec=1.2, sleep_fn=sleep_fn)
        if launch_res.get("ok"):
            _ha.interruptible_sleep(0.55, stop_event, abort_check_fn, sleep_fn=sleep_fn)
            gui.hotkey("ctrl", "n")
            _ha.interruptible_sleep(0.45, stop_event, abort_check_fn, sleep_fn=sleep_fn)
    if timing_out.get("first_action_ms") is None:
        timing_out["first_action_ms"] = int(round((time.monotonic() - t0) * 1000))

    gen_thread.join(timeout=35.0)
    ok, spec, err = bool(gen_box["ok"]), gen_box["spec"] or {}, str(gen_box["err"] or "")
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
        if launch_res and not launch_res.get("ok"):
            return {"ok": False, "filepath": "", "result": str(launch_res.get("result") or "មិនអាចបើក PowerPoint")}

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


def _record_created_file_in_session(
    filepath: str,
    goal: str,
    app_kind: str,
    session_state_path: Optional[str] = None,
    doc_name: str = "",
) -> None:
    if not filepath and not doc_name:
        return
    try:
        import desktop_agent as _da
        prev = _da.load_session_state(state_path=session_state_path) or {}
        files = list(prev.get("last_created_files") or [])
        if filepath and filepath not in files:
            files.append(filepath)
        resolved_doc = str(doc_name or (os.path.basename(filepath) if filepath else "") or prev.get("last_doc_name") or "")
        _da.save_session_state(
            {
                "last_task_id": prev.get("last_task_id") or f"create_{int(time.time())}",
                "last_goal": goal or prev.get("last_goal") or "",
                "last_steps_summary": list(prev.get("last_steps_summary") or []) + [f"Created {app_kind}: {resolved_doc}"],
                "last_created_files": files[-10:],
                "last_active_app": app_kind,
                "last_target_app": app_kind,
                "last_doc_name": resolved_doc,
                "last_doc_hwnd": prev.get("last_doc_hwnd") or 0,
                "last_tg_chat_title": prev.get("last_tg_chat_title") or "",
                "last_status": "done",
            },
            state_path=session_state_path,
        )
    except Exception:
        pass


def _execute_rich_com_new(
    app_kind: str,
    spec: Dict[str, Any],
    com_app: Any,
    stop_event: Any,
    abort_check_fn: Optional[Callable[[], bool]],
    progress_fn: Optional[Callable[[str], None]],
) -> Dict[str, Any]:
    """Creates a BRAND-NEW document (`Add()`) over visible COM and populates it step-by-step."""
    target = str(app_kind or "").strip().lower()
    if target == "word":
        try:
            com_app.Visible = True
        except Exception:
            pass
        doc = com_app.Documents.Add()
        doc_name_out = str(getattr(doc, "Name", "") or "Document1")
        sel = com_app.Selection

        # Exact LayoutSpec 1:1 Replica Path (NO forced blue headings or black bullets!)
        if isinstance(spec.get("layout_spec"), dict) and (spec["layout_spec"].get("blocks") or []):
            try:
                import layout_spec_renderer as _lsr
                import office_bridge as _ob
            except ImportError:
                from pc_agent import layout_spec_renderer as _lsr  # type: ignore
                from pc_agent import office_bridge as _ob  # type: ignore

            def _type_replica(s_obj: Any, txt: str) -> None:
                _ha.ensure_not_aborted(stop_event, abort_check_fn)
                if not txt:
                    return
                _ha.type_human_unicode(
                    txt,
                    press_enter=False,
                    stop_event=stop_event,
                    abort_check_fn=abort_check_fn,
                    com_type_fn=lambda unit: s_obj.TypeText(unit),
                    chunk_mode=(len(txt) > 6),
                )

            stats = _lsr.render_word_layout_spec(
                doc,
                sel,
                spec["layout_spec"],
                apply_font_fn=_ob.apply_word_font,
                type_fn=_type_replica,
                stop_event=stop_event,
                progress_fn=progress_fn,
            )
            return {
                "ok": True,
                "filepath": "",
                "doc_name": doc_name_out,
                "replica_stats": stats,
                "result": (
                    f"បានចម្លងពេញលេញ — ទំព័រ {stats.get('pages', 1)} · "
                    f"កថាខណ្ឌ {stats.get('paragraphs', 0) + stats.get('headings', 0)} · "
                    f"តារាង {stats.get('tables', 0)} ({doc_name_out})"
                ),
            }

        pending_tbl: List[List[str]] = []
        com_ctx = (None, com_app, doc, sel)

        title = str(spec.get("title") or "ឯកសារថ្មី").strip()
        _emit(progress_fn, f"Word: កំពុងវាយចំណងជើង «{title[:35]}»...")
        _emit_word_item_com(com_ctx, "TITLE", title, pending_tbl, stop_event, abort_check_fn, None)
        if spec.get("subtitle"):
            _emit_word_item_com(com_ctx, "SUBTITLE", str(spec["subtitle"]).strip(), pending_tbl, stop_event, abort_check_fn, None)
        if spec.get("introduction"):
            _emit_word_item_com(com_ctx, "INTRO", str(spec["introduction"]).strip(), pending_tbl, stop_event, abort_check_fn, None)
        for sec in spec.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            if sec.get("heading"):
                _emit_word_item_com(com_ctx, "H2", str(sec["heading"]).strip(), pending_tbl, stop_event, abort_check_fn, None)
            for p in sec.get("paragraphs") or []:
                if str(p or "").strip():
                    _emit_word_item_com(com_ctx, "P", str(p).strip(), pending_tbl, stop_event, abort_check_fn, None)
            for b in sec.get("bullets") or []:
                if str(b or "").strip():
                    _emit_word_item_com(com_ctx, "B", str(b).strip(), pending_tbl, stop_event, abort_check_fn, None)
        for tbl in spec.get("tables") or []:
            if not isinstance(tbl, dict):
                continue
            hdrs = [str(h) for h in (tbl.get("headers") or [])]
            if hdrs:
                _emit_word_item_com(com_ctx, "TH", " | ".join(hdrs), pending_tbl, stop_event, abort_check_fn, None)
            for row in tbl.get("rows") or []:
                _emit_word_item_com(com_ctx, "TR", " | ".join(str(c) for c in row), pending_tbl, stop_event, abort_check_fn, None)
        if pending_tbl:
            _flush_word_table_com(doc, sel, pending_tbl, stop_event, abort_check_fn, None)
        if spec.get("conclusion"):
            _emit_word_item_com(com_ctx, "CONCLUSION", str(spec["conclusion"]).strip(), pending_tbl, stop_event, abort_check_fn, None)
        return {"ok": True, "filepath": "", "result": f"បានបង្កើត Word ថ្មី «{title}» តាមជំហានរួចរាល់"}

    if target == "excel":
        try:
            com_app.Visible = True
        except Exception:
            pass
        wb = com_app.Workbooks.Add()
        ws = wb.ActiveSheet
        headers = [str(h) for h in (spec.get("headers") or [])]
        rows = spec.get("rows") if isinstance(spec.get("rows"), list) else []
        formulas = spec.get("formulas") if isinstance(spec.get("formulas"), dict) else {}
        sum_row = spec.get("summary_row") if isinstance(spec.get("summary_row"), dict) else {}
        sum_formulas = sum_row.get("formulas") if isinstance(sum_row.get("formulas"), dict) else {}
        cell_delay = _ha.get_cell_delay()

        def _type_cell(r_i: int, c_i: int, val: Any, bold: bool = False) -> None:
            _ha.ensure_not_aborted(stop_event, abort_check_fn)
            cell = ws.Cells(r_i, c_i)
            s_val = str(val or "")
            is_f = s_val.startswith("=")
            acc = {"t": ""}
            def _step(u: str) -> None:
                acc["t"] += u
                cell.Value = ("'" + acc["t"]) if is_f else acc["t"]
            if s_val:
                _ha.type_human_unicode(s_val, press_enter=False, stop_event=stop_event, abort_check_fn=abort_check_fn, com_type_fn=_step)
            if is_f:
                cell.Formula = s_val
            if bold:
                try:
                    cell.Font.Bold = True
                except Exception:
                    pass
            _ha.interruptible_sleep(cell_delay, stop_event, abort_check_fn)

        cur_r = 1
        if spec.get("title"):
            _type_cell(cur_r, 1, str(spec["title"]), bold=True)
            cur_r += 1
        if spec.get("subtitle"):
            _type_cell(cur_r, 1, str(spec["subtitle"]), bold=False)
            cur_r += 1
        if headers:
            for ci, h in enumerate(headers, start=1):
                _type_cell(cur_r, ci, h, bold=True)
            cur_r += 1
        for r_off, row in enumerate(rows):
            if not isinstance(row, (list, tuple)):
                continue
            _emit(progress_fn, f"Excel: កំពុងបំពេញជួរទី {r_off + 1}/{len(rows)}...")
            for ci, v in enumerate(row, start=1):
                _type_cell(cur_r + r_off, ci, v, bold=False)
        for ref, expr in {**formulas, **sum_formulas}.items():
            _ha.ensure_not_aborted(stop_event, abort_check_fn)
            rng = ws.Range(str(ref))
            _type_cell(int(rng.Row), int(rng.Column), str(expr), bold=True)
        try:
            import layout_spec_renderer as _lsr_x
            _lsr_x.apply_excel_layout_spec(ws, spec)
        except Exception:
            pass
        try:
            ws.Columns.AutoFit()
        except Exception:
            pass
        wb_name_out = str(getattr(wb, "Name", "") or "Book1")
        return {"ok": True, "filepath": "", "doc_name": wb_name_out, "result": f"បានបង្កើត Excel ថ្មី ({len(rows)} ជួរ) តាមជំហានរួចរាល់"}

    if target == "powerpoint":
        try:
            com_app.Visible = True
        except Exception:
            pass
        prs = com_app.Presentations.Add()
        try:
            prs.PageSetup.SlideWidth = 960
            prs.PageSetup.SlideHeight = 540
        except Exception:
            pass
        slides = [s for s in (spec.get("slides") or []) if isinstance(s, dict)]
        for idx, s_data in enumerate(slides, start=1):
            _ha.ensure_not_aborted(stop_event, abort_check_fn)
            s_title = str(s_data.get("title") or f"ស្លាយទី {idx}").strip()
            bullets = [str(b).strip() for b in (s_data.get("bullets") or []) if str(b).strip()]
            _emit(progress_fn, f"PowerPoint: កំពុងរៀបស្លាយទី {idx}/{len(slides)}...")
            sl_obj = prs.Slides.Add(idx, 1 if idx == 1 else 2)
            if sl_obj.Shapes.Count >= 1:
                tr_t = sl_obj.Shapes(1).TextFrame.TextRange
                t_acc = {"t": ""}
                def _st(u: str) -> None:
                    t_acc["t"] += u
                    tr_t.Text = t_acc["t"]
                _ha.type_human_unicode(s_title, press_enter=False, stop_event=stop_event, abort_check_fn=abort_check_fn, com_type_fn=_st)
            if bullets and sl_obj.Shapes.Count >= 2:
                tr_b = sl_obj.Shapes(2).TextFrame.TextRange
                b_acc = {"t": ""}
                def _sb(u: str) -> None:
                    b_acc["t"] += u
                    tr_b.Text = b_acc["t"]
                _ha.type_human_unicode("\n".join(f"• {b}" for b in bullets), press_enter=False, stop_event=stop_event, abort_check_fn=abort_check_fn, com_type_fn=_sb)
            notes_txt = str(s_data.get("notes") or "").strip()
            if notes_txt:
                try:
                    sl_obj.NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text = notes_txt
                except Exception:
                    pass
        return {"ok": True, "filepath": "", "result": f"បានបង្កើត PowerPoint ថ្មី ({len(slides)} ស្លាយ) តាមជំហានរួចរាល់"}

    return {"ok": False, "filepath": "", "result": f"Unsupported app: {app_kind}"}


def execute_rich_live_document(
    app_kind: str,
    spec: Dict[str, Any],
    doc_mode: str = "new",
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    pyautogui_mod: Any = None,
    pyperclip_mod: Any = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
    com_app_override: Any = None,
) -> Dict[str, Any]:
    """
    Strict `human` mode document creation — NEVER falls back silently to `office_tools.py`.
    Always creates a brand-new empty document (`Add()`) when `doc_mode == 'new'`.
    """
    _ha.ensure_not_aborted(stop_event, abort_check_fn)
    if com_app_override is not None:
        try:
            res = _execute_rich_com_new(app_kind, spec, com_app_override, stop_event, abort_check_fn, progress_fn)
            res["perf"] = {"route": "com", "fallback_used": False}
            return res
        except InterruptedError as exc:
            return {"ok": False, "aborted": True, "filepath": "", "result": str(exc) or "បានបញ្ឈប់តាមសំណើ", "perf": {"route": "com"}}
    return execute_live_office_spec(
        kind=app_kind,
        spec=spec,
        stop_event=stop_event,
        abort_check_fn=abort_check_fn,
        progress_fn=progress_fn,
        pyautogui_mod=pyautogui_mod,
        pyperclip_mod=pyperclip_mod,
        sleep_fn=sleep_fn,
    )


def run_office_create_job(
    job: Dict[str, Any],
    execution_mode: str = "human",
    doc_mode: str = "new",
    goal: str = "",
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    allowed_dirs: Optional[Sequence[str]] = None,
    plan_ms: int = 0,
    session_state_path: Optional[str] = None,
    log_fn: Optional[Callable[[str], None]] = None,
    com_app_override: Any = None,
    image_fetcher: Optional[Callable[[str], Optional[bytes]]] = None,
    open_after: bool = True,
) -> Dict[str, Any]:
    """
    Unified runner for a single job from `office_copilot_engine.plan_document_from_wish`:
      - `execution_mode == 'human'`: strict visible live COM/GUI step-by-step (NO silent `office_tools.py` fallback!)
      - `execution_mode == 'fast'`: builds rich `.docx`/`.xlsx`/`.pptx` via `office_tools.py`, then opens it
      - Records created file in `session_state.json` for follow-up edits
      - Emits `[OfficeCreate] app=... mode=... action=... route=... plan_ms=... total_ms=... saved=...`
    """
    t0 = time.monotonic()
    app_kind = str(job.get("app") or "word").strip().lower()
    mode = "fast" if str(execution_mode or "human").strip().lower() == "fast" else "human"
    action = "edit" if str(doc_mode or "new").strip().lower() == "edit" else "new"
    filename = str(job.get("filename") or "").strip()
    spec = job.get("spec") if isinstance(job.get("spec"), dict) else {}

    if mode == "fast":
        import office_tools as _ot
        _emit(progress_fn, f"⚡ កំពុងបង្កើត {app_kind.upper()} ({filename or 'ថ្មី'})...")
        res = _ot.create_rich_office_document(
            app_kind=app_kind,
            spec=spec,
            filename=filename,
            open_after=open_after,
            allowed_dirs=allowed_dirs,
            image_fetcher=image_fetcher,
        )
        route = "fast"
    else:
        res = execute_rich_live_document(
            app_kind=app_kind,
            spec=spec,
            doc_mode=action,
            stop_event=stop_event,
            abort_check_fn=abort_check_fn,
            progress_fn=progress_fn,
            com_app_override=com_app_override,
        )
        route = str(((res.get("perf") or {}).get("route")) or "gui")

    saved_path = str(res.get("filepath") or "").strip()
    doc_name = str(res.get("doc_name") or (os.path.basename(saved_path) if saved_path else "") or "").strip()
    if saved_path or doc_name:
        _record_created_file_in_session(
            saved_path,
            goal=goal,
            app_kind=app_kind,
            session_state_path=session_state_path,
            doc_name=doc_name,
        )
    res["doc_name"] = doc_name

    total_ms = int(round((time.monotonic() - t0) * 1000)) + max(0, int(plan_ms or 0))
    log_line = (
        f"[OfficeCreate] app={app_kind} mode={mode} action={action} "
        f"route={route} plan_ms={int(plan_ms or 0)} total_ms={total_ms} saved={saved_path or 'live_unsaved'}"
    )
    print(log_line, flush=True)
    if log_fn is not None:
        try:
            log_fn(log_line)
        except Exception:
            pass
    res["route"] = route
    res["total_ms"] = total_ms
    return res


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

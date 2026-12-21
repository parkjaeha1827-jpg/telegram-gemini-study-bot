"""
pc_agent/live_office.py - Step-by-Step Live GUI Office Automation (Human Mode)
=============================================================================
Used when `PC_EXECUTION_MODE=human` (default) for Direct Voice Word / Excel / PowerPoint
commands so the owner visibly sees the app open, Khmer/English text typed word/phrase by
word, Excel cells entered one-by-one, and PowerPoint slides added slide-by-slide on screen,
with full `stop_event` / `abort_check_fn` support at every step.

Falls back cleanly to `office_tools.py` only when explicitly switched to Fast Mode (`⚡`)
or when the user explicitly requests `ធ្វើឱ្យលឿន`.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional, Sequence

import human_actions as _ha


def _emit(progress_fn: Optional[Callable[[str], None]], msg: str) -> None:
    if progress_fn is not None and msg:
        try:
            progress_fn(msg)
        except Exception:
            pass


def _paste_image_bytes_human(
    img_bytes: bytes,
    gui: Any,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> bool:
    """Copies image to Windows clipboard (if Pillow + win32clipboard present) and pastes into slide."""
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
        dib_data = bmp_buf.getvalue()[14:]  # Strip 14-byte BMP file header -> CF_DIB
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib_data)
        finally:
            win32clipboard.CloseClipboard()
        gui.hotkey("ctrl", "v")
        _ha.interruptible_sleep(0.35, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        return True
    except Exception:
        return False


def _type_live_word_doc(
    spec: Dict[str, Any],
    gui: Any,
    clip: Any,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    import app_launcher as _al

    _emit(progress_fn, "កំពុងបើក Microsoft Word...")
    launch = _al.focus_or_launch_app("word", wait_sec=1.5, sleep_fn=sleep_fn)
    if not launch.get("ok"):
        return {"ok": False, "filepath": "", "result": str(launch.get("result") or "មិនអាចបើក Word")}

    _ha.interruptible_sleep(0.6, stop_event, abort_check_fn, sleep_fn=sleep_fn)
    gui.hotkey("ctrl", "n")
    _ha.interruptible_sleep(0.6, stop_event, abort_check_fn, sleep_fn=sleep_fn)

    title = str(spec.get("title") or "ឯកសារថ្មី").strip()
    subtitle = str(spec.get("subtitle") or "").strip()
    intro = str(spec.get("introduction") or "").strip()
    sections = spec.get("sections") if isinstance(spec.get("sections"), list) else []
    conclusion = str(spec.get("conclusion") or "").strip()

    _emit(progress_fn, f"វាយចំណងជើង Word៖ {title[:50]}")
    _ha.type_human_unicode(
        title,
        press_enter=True,
        chunk_delay=0.05,
        stop_event=stop_event,
        abort_check_fn=abort_check_fn,
        pyperclip_mod=clip,
        pyautogui_mod=gui,
        sleep_fn=sleep_fn,
    )
    if subtitle:
        _ha.type_human_unicode(
            subtitle,
            press_enter=True,
            chunk_delay=0.05,
            stop_event=stop_event,
            abort_check_fn=abort_check_fn,
            pyperclip_mod=clip,
            pyautogui_mod=gui,
            sleep_fn=sleep_fn,
        )
    if intro:
        _emit(progress_fn, "កំពុងវាយសេចក្ដីផ្ដើមក្នុង Word...")
        _ha.type_human_unicode(
            intro,
            press_enter=True,
            chunk_delay=0.05,
            stop_event=stop_event,
            abort_check_fn=abort_check_fn,
            pyperclip_mod=clip,
            pyautogui_mod=gui,
            sleep_fn=sleep_fn,
        )

    for idx, sec in enumerate(sections, start=1):
        if not isinstance(sec, dict):
            continue
        heading = str(sec.get("heading") or f"ផ្នែកទី {idx}").strip()
        _emit(progress_fn, f"កំពុងវាយ {heading[:45]}...")
        _ha.type_human_unicode(
            heading,
            press_enter=True,
            chunk_delay=0.05,
            stop_event=stop_event,
            abort_check_fn=abort_check_fn,
            pyperclip_mod=clip,
            pyautogui_mod=gui,
            sleep_fn=sleep_fn,
        )
        for p in sec.get("paragraphs") or []:
            if str(p or "").strip():
                _ha.type_human_unicode(
                    str(p).strip(),
                    press_enter=True,
                    chunk_delay=0.05,
                    stop_event=stop_event,
                    abort_check_fn=abort_check_fn,
                    pyperclip_mod=clip,
                    pyautogui_mod=gui,
                    sleep_fn=sleep_fn,
                )
        for b in sec.get("bullets") or []:
            if str(b or "").strip():
                _ha.type_human_unicode(
                    f"• {str(b).strip()}",
                    press_enter=True,
                    chunk_delay=0.04,
                    stop_event=stop_event,
                    abort_check_fn=abort_check_fn,
                    pyperclip_mod=clip,
                    pyautogui_mod=gui,
                    sleep_fn=sleep_fn,
                )

    if conclusion:
        _emit(progress_fn, "កំពុងវាយសេចក្ដីសន្និដ្ឋាន...")
        _ha.type_human_unicode(
            f"សេចក្ដីសន្និដ្ឋាន៖\n{conclusion}",
            press_enter=True,
            chunk_delay=0.05,
            stop_event=stop_event,
            abort_check_fn=abort_check_fn,
            pyperclip_mod=clip,
            pyautogui_mod=gui,
            sleep_fn=sleep_fn,
        )

    return {"ok": True, "filepath": "", "result": f"បានវាយអត្ថបទ «{title}» តាមជំហានក្នុង Word រួចរាល់"}


def _type_live_excel_sheet(
    spec: Dict[str, Any],
    gui: Any,
    clip: Any,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    import app_launcher as _al

    _emit(progress_fn, "កំពុងបើក Microsoft Excel...")
    launch = _al.focus_or_launch_app("excel", wait_sec=1.5, sleep_fn=sleep_fn)
    if not launch.get("ok"):
        return {"ok": False, "filepath": "", "result": str(launch.get("result") or "មិនអាចបើក Excel")}

    _ha.interruptible_sleep(0.6, stop_event, abort_check_fn, sleep_fn=sleep_fn)
    gui.hotkey("ctrl", "n")
    _ha.interruptible_sleep(0.6, stop_event, abort_check_fn, sleep_fn=sleep_fn)

    headers = [str(h) for h in (spec.get("headers") or [])]
    rows = spec.get("rows") if isinstance(spec.get("rows"), list) else []

    if headers:
        _emit(progress_fn, "កំពុងបំពេញក្បាលតារាង Excel...")
        for ci, hdr in enumerate(headers):
            _ha.type_human_unicode(
                hdr,
                press_enter=False,
                chunk_delay=0.03,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                pyperclip_mod=clip,
                pyautogui_mod=gui,
                sleep_fn=sleep_fn,
            )
            if ci < len(headers) - 1:
                gui.press("tab")
            else:
                gui.press("enter")
            _ha.interruptible_sleep(0.05, stop_event, abort_check_fn, sleep_fn=sleep_fn)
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
                chunk_delay=0.03,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                pyperclip_mod=clip,
                pyautogui_mod=gui,
                sleep_fn=sleep_fn,
            )
            if ci < len(vals) - 1:
                gui.press("tab")
            else:
                gui.press("enter")
            _ha.interruptible_sleep(0.04, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        if len(vals) > 1:
            gui.press("home")

    return {"ok": True, "filepath": "", "result": f"បានបំពេញតារាង Excel ({len(rows)} ជួរ) ម្ដងមួយក្រឡាលើអេក្រង់រួចរាល់"}


def _type_live_powerpoint_deck(
    spec: Dict[str, Any],
    gui: Any,
    clip: Any,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    import app_launcher as _al
    import office_tools as _ot

    _emit(progress_fn, "កំពុងបើក Microsoft PowerPoint...")
    launch = _al.focus_or_launch_app("powerpoint", wait_sec=1.5, sleep_fn=sleep_fn)
    if not launch.get("ok"):
        return {"ok": False, "filepath": "", "result": str(launch.get("result") or "មិនអាចបើក PowerPoint")}

    _ha.interruptible_sleep(0.7, stop_event, abort_check_fn, sleep_fn=sleep_fn)
    gui.hotkey("ctrl", "n")
    _ha.interruptible_sleep(0.6, stop_event, abort_check_fn, sleep_fn=sleep_fn)

    slides = spec.get("slides") if isinstance(spec.get("slides"), list) else []
    deck_title = str(spec.get("deck_title") or "បទបង្ហាញ").strip()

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

        # Select Title placeholder & type slide title
        gui.press("tab")
        _ha.interruptible_sleep(0.08, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        gui.press("enter")
        _ha.type_human_unicode(
            s_title,
            press_enter=False,
            chunk_delay=0.04,
            stop_event=stop_event,
            abort_check_fn=abort_check_fn,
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
                chunk_delay=0.04,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                pyperclip_mod=clip,
                pyautogui_mod=gui,
                sleep_fn=sleep_fn,
            )
        gui.press("escape")

        q_img = str(slide.get("image_query") or "").strip()
        if q_img and idx <= 4:
            try:
                img_bytes = _ot.fetch_wikimedia_image(q_img)
                if img_bytes:
                    _paste_image_bytes_human(img_bytes, gui, stop_event, abort_check_fn, sleep_fn=sleep_fn)
            except Exception:
                pass

    return {"ok": True, "filepath": "", "result": f"បានរៀបស្លាយ «{deck_title}» ({len(slides)} ស្លាយ) តាមជំហានក្នុង PowerPoint រួចរាល់"}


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
    Plans structured Office content once via Gemini and executes visibly on screen
    step-by-step using `human_actions.py` (`type_human_unicode`, cell-by-cell, slide-by-slide).
    """
    import desktop_agent as _da
    import office_tools as _ot

    _ha.ensure_not_aborted(stop_event, abort_check_fn)
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore
    clip = pyperclip_mod
    if clip is None:
        import pyperclip as clip  # type: ignore

    target = str(kind or "").strip().lower()
    _emit(progress_fn, f"កំពុងរៀបចំខ្លឹមសារ ({target.upper()})...")
    try:
        if target == "word":
            ok, spec, err = _da.generate_structured_article_json(topic=goal, api_key=api_key)
            if not ok:
                return {"ok": False, "filepath": "", "result": err or "មិនអាចបង្កើតខ្លឹមសារ Word"}
            return _type_live_word_doc(
                spec, gui, clip,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                progress_fn=progress_fn,
                sleep_fn=sleep_fn,
            )
        if target == "excel":
            ok, spec, err = _da.generate_structured_excel_json(topic=goal, api_key=api_key)
            if not ok:
                return {"ok": False, "filepath": "", "result": err or "មិនអាចបង្កើតទិន្នន័យ Excel"}
            return _type_live_excel_sheet(
                spec, gui, clip,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                progress_fn=progress_fn,
                sleep_fn=sleep_fn,
            )
        if target == "powerpoint":
            n_slides = _ot.parse_requested_slide_count(goal, default=6)
            ok, spec, err = _da.generate_structured_slides_json(topic=goal, num_slides=n_slides, api_key=api_key)
            if not ok:
                return {"ok": False, "filepath": "", "result": err or "មិនអាចបង្កើតស្លាយ PowerPoint"}
            return _type_live_powerpoint_deck(
                spec, gui, clip,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                progress_fn=progress_fn,
                sleep_fn=sleep_fn,
            )
        return {"ok": False, "filepath": "", "result": f"Unsupported live office kind: {target}"}
    except InterruptedError as exc:
        return {"ok": False, "aborted": True, "filepath": "", "result": str(exc) or "បានបញ្ឈប់តាមសំណើ"}

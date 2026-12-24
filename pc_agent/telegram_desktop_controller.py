"""
pc_agent/telegram_desktop_controller.py - Safe Telegram Desktop Human-Step Controller
=====================================================================================
Automates ONLY the user's already-logged-in **Telegram Desktop** window over normal
UI automation (never touches sessions or other accounts!):
  - Supports `@username` or Display Name search + Gemini Vision disambiguation
    (`temperature=0.0`, `thinkingBudget=0`) — STOPS cleanly on ambiguous/not_found
  - Sticky Same-Chat Mode: skips search when continuing/refining in the currently open chat
  - Human cluster-by-cluster typing (`human_actions.type_human_unicode`) with **`Shift+Enter`**
    for ALL `\n` newlines (NEVER bare `Enter`, which sends prematurely!)
  - Safety gate: **`PC_AUTO_SEND_TELEGRAM=false` by default** — leaves drafted message
    in Telegram's input box and returns `needs_send_confirm=True` so the Drawer shows
    `✅ ផ្ញើសារឥឡូវ` / `🧹 សម្អាតប្រអប់សារ` / `❌ បោះបង់`!
  - Sanitized logging (never logs full private message content!)
"""

from __future__ import annotations

import base64
import os
import re
import time
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import app_launcher as _al
    import desktop_agent as _da
    import human_actions as _ha
except ImportError:
    from pc_agent import app_launcher as _al  # type: ignore
    from pc_agent import desktop_agent as _da  # type: ignore
    from pc_agent import human_actions as _ha  # type: ignore


MATCH_CONFIDENCE_MIN = 0.78

_TG_KEYWORDS = (
    "telegram",
    "តេលេក្រាម",
    "តេឡេក្រាម",
    "ផ្ញើសារទៅ",
    "ផ្ញើសារតេលេក្រាម",
    "send message to",
    "dm ",
)

_SAME_CHAT_HINTS = (
    "ឆាតនេះ",
    "ក្នុងឆាតនេះ",
    "សរសេរបន្ត",
    "បន្ថែមប្រយោគ",
    "កែឱ្យសុភាព",
    "same chat",
    "this chat",
    "continue typing",
)

_VISION_MATCH_PROMPT = (
    "You are inspecting a Windows Telegram Desktop screenshot AFTER typing a recipient name "
    "into Telegram's Search box.\n"
    "Find the EXACT matching chat/contact row in the left search results list.\n"
    "Rules:\n"
    "- Prefer a personal Contact/Chat over a Bot or Global Public Channel when names collide.\n"
    "- If multiple similar contacts exist and you cannot be sure which one, return status='ambiguous'.\n"
    "- If no match is visible, return status='not_found'.\n"
    "Return STRICT JSON ONLY:\n"
    '{"status": "matched|ambiguous|not_found", "x": 180, "y": 150, '
    '"confidence": 0.92, "chat_title": "...", "reason_kh": "..."}'
)

_DRAFT_SYSTEM_PROMPT = (
    "You are a polite Cambodian Khmer messaging assistant drafting a SHORT, natural, "
    "ready-to-send Telegram message.\n"
    "Return STRICT JSON ONLY: {\"message\": \"...\"}\n"
    "Rules: Respond in natural Khmer (Unicode NFC), polite and clear, 1-3 short sentences, "
    "no markdown headings, no quotes around the whole message."
)


def is_auto_send_enabled() -> bool:
    """Reads `PC_AUTO_SEND_TELEGRAM` — strictly `False` by default for safety!"""
    raw = str(os.environ.get("PC_AUTO_SEND_TELEGRAM") or "false").strip().lower()
    return raw in ("1", "true", "yes", "on")


def infer_is_telegram_prompt(prompt: str) -> bool:
    low = unicodedata.normalize("NFC", str(prompt or "")).strip().lower()
    if not low:
        return False
    if any(k in low for k in _TG_KEYWORDS):
        return True
    if re.search(r"@[A-Za-z0-9_]{4,}", low) and any(w in low for w in ("ផ្ញើ", "send", "msg", "សារ", "ឆាត")):
        return True
    return False


def parse_telegram_intent(prompt: str, force_same_chat: bool = False) -> Dict[str, Any]:
    """
    Extracts Telegram recipient, literal message vs AI draft instruction, and `same_chat` flag.
    """
    clean = unicodedata.normalize("NFC", str(prompt or "").strip())
    low = clean.lower()
    is_tg = infer_is_telegram_prompt(clean) or bool(force_same_chat)
    same_chat = bool(force_same_chat) or any(h in low for h in _SAME_CHAT_HINTS)

    recipient = ""
    # 1) Explicit @username
    m_user = re.search(r"(@[A-Za-z0-9_]{3,})", clean)
    if m_user:
        recipient = m_user.group(1).strip()
        same_chat = False
    else:
        # 2) Khmer "ទៅ <name> ថា|:" or English "to <name> saying|:"
        m_kh = re.search(r"(?:ទៅកាន់|ទៅ)\s+([^\s«\"':,\n]{1,40}(?:\s+[^\s«\"':,\n]{1,25})?)\s+(?:ថា|សួរសុខទុក្ខ|ជូនពរ|ផ្លូវការ|ស្ដីពី|:|«|\")", clean)
        if m_kh:
            cand = m_kh.group(1).strip()
            if cand not in ("[ឈ្មោះ/@username]", "ឆាតនេះ"):
                recipient = cand
                same_chat = False
        else:
            m_en = re.search(r"\bto\s+([A-Za-z0-9_.\- ]{2,35}?)\s+(?:saying|that|:|\"|')", clean, re.IGNORECASE)
            if m_en:
                recipient = m_en.group(1).strip()
                same_chat = False

    if recipient and recipient.startswith("[") and recipient.endswith("]"):
        recipient = ""

    # Extract quoted literal message (`«...»` or `"..."`) or text after `ថា`
    literal_msg = ""
    m_q = re.search(r"[«\"]([^»\"]+)[»\"]", clean)
    if m_q and ("ថា" in clean or "saying" in low or "បន្ថែមប្រយោគ" in clean or "ផ្ញើ" in clean):
        cand_m = m_q.group(1).strip()
        if cand_m and not (cand_m.startswith("[") and cand_m.endswith("]")):
            literal_msg = cand_m
    elif "ថា" in clean:
        after_tha = clean.split("ថា", 1)[1].strip(" :«»\"'")
        if after_tha and not (after_tha.startswith("[") and after_tha.endswith("]")):
            literal_msg = after_tha

    needs_draft = not bool(literal_msg)
    return {
        "is_telegram": is_tg,
        "recipient": recipient,
        "message_text": literal_msg,
        "needs_draft": needs_draft,
        "same_chat": same_chat if not recipient else False,
    }


def _emit(progress_fn: Optional[Callable[[str], None]], msg: str) -> None:
    if progress_fn is not None and msg:
        try:
            progress_fn(msg)
        except Exception:
            pass


def type_telegram_message_human(
    text: str,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    pyautogui_mod: Any = None,
    pyperclip_mod: Any = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """
    Types a Khmer/English message into Telegram Desktop unit-by-unit.
    CRITICAL: Uses **`Shift+Enter`** for every `\\n` newline — NEVER bare `Enter`!
    """
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore
    clip = pyperclip_mod
    if clip is None:
        import pyperclip as clip  # type: ignore

    clean = unicodedata.normalize("NFC", str(text or "").replace("\r\n", "\n").replace("\r", "\n"))
    lines = clean.split("\n")
    for idx, line in enumerate(lines):
        _ha.ensure_not_aborted(stop_event, abort_check_fn)
        if line:
            _ha.type_human_unicode(
                line,
                press_enter=False,
                stop_event=stop_event,
                abort_check_fn=abort_check_fn,
                pyperclip_mod=clip,
                pyautogui_mod=gui,
                sleep_fn=sleep_fn,
            )
        if idx < len(lines) - 1:
            gui.hotkey("shift", "enter")
            _ha.interruptible_sleep(0.08, stop_event, abort_check_fn, sleep_fn=sleep_fn)
    return {"ok": True, "lines": len(lines), "length": len(clean)}


def verify_search_results_with_vision(
    recipient: str,
    screenshot_jpeg: Optional[bytes] = None,
    gemini_caller: Any = None,
) -> Dict[str, Any]:
    """Verifies Telegram search results via Gemini Vision (`temperature=0.0`, `thinkingBudget=0`)."""
    img_bytes = screenshot_jpeg
    if img_bytes is None:
        try:
            img_bytes, _w, _h = _da.capture_screen_jpeg(max_width=1280, quality=76)
        except Exception as exc:
            return {
                "ok": False,
                "status": "error",
                "x": 0,
                "y": 0,
                "confidence": 0.0,
                "chat_title": "",
                "reason_kh": f"មិនអាចថតអេក្រង់ Telegram បានទេ៖ {exc}",
            }

    caller = gemini_caller or _da._call_gemini_rest_json
    parts = [
        {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(img_bytes).decode("ascii")}},
        {"text": f"Target recipient to match in Telegram search results: {recipient}"},
    ]
    ok, parsed, err = caller(
        system_instruction=_VISION_MATCH_PROMPT,
        user_parts=parts,
        max_output_tokens=512,
        temperature=0.0,
    )
    if not ok or not isinstance(parsed, dict):
        return {
            "ok": False,
            "status": "error",
            "x": 0,
            "y": 0,
            "confidence": 0.0,
            "chat_title": "",
            "reason_kh": f"មិនអាចផ្ទៀងផ្ទាត់លទ្ធផលស្វែងរកបានទេ៖ {str(err)[:100]}",
        }

    status = str(parsed.get("status") or "not_found").strip().lower()
    try:
        conf = float(parsed.get("confidence") or 0.0)
    except Exception:
        conf = 0.0
    x = int(parsed.get("x") or 0)
    y = int(parsed.get("y") or 0)
    title = unicodedata.normalize("NFC", str(parsed.get("chat_title") or recipient).strip())
    reason = unicodedata.normalize("NFC", str(parsed.get("reason_kh") or "").strip())

    if status != "matched" or conf < MATCH_CONFIDENCE_MIN or x <= 0 or y <= 0:
        return {
            "ok": False,
            "status": "ambiguous" if status == "ambiguous" or (status == "matched" and conf < MATCH_CONFIDENCE_MIN) else status,
            "x": x,
            "y": y,
            "confidence": conf,
            "chat_title": title,
            "reason_kh": reason or "⚠️ រកឃើញឆាតស្រដៀងគ្នាច្រើន/មិនច្បាស់ — សូមចុចជ្រើសឆាតត្រូវលើ Telegram រួចចុចវាយបន្ត",
        }
    return {
        "ok": True,
        "status": "matched",
        "x": x,
        "y": y,
        "confidence": conf,
        "chat_title": title,
        "reason_kh": reason or f"រកឃើញឆាត «{title}»",
    }


def draft_telegram_reply_kh(
    instruction: str,
    recipient: str = "",
    gemini_caller: Any = None,
    attachments: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bool, str, str]:
    """Drafts a concise natural Khmer NFC Telegram message via single-pass Gemini REST (supports optional Image/PDF attachments)."""
    caller = gemini_caller or _da._call_gemini_rest_json
    user_parts: List[Dict[str, Any]] = []
    if attachments:
        try:
            try:
                import attachment_loader as _aload
            except ImportError:
                from pc_agent import attachment_loader as _aload  # type: ignore
            att_parts, _att_sum = _aload.build_gemini_inline_parts(attachments, prompt=instruction)
            user_parts.extend(att_parts)
        except Exception:
            pass
    user_txt = f"Recipient: {recipient or '(current chat)'}\nRequest: {instruction}"
    if user_parts:
        user_txt += "\nSummarize or draft the message accurately from the attached image/PDF. Mark unreadable text as [មិនច្បាស់]."
    user_parts.append({"text": user_txt})
    to_val = (5.0, 35.0) if len(user_parts) > 1 else (4.0, 15.0)
    try:
        ok, parsed, err = caller(
            system_instruction=_DRAFT_SYSTEM_PROMPT,
            user_parts=user_parts,
            max_output_tokens=768 if len(user_parts) > 1 else 512,
            temperature=0.3,
            timeout_sec=to_val,
        )
    except TypeError:
        ok, parsed, err = caller(
            system_instruction=_DRAFT_SYSTEM_PROMPT,
            user_parts=user_parts,
            max_output_tokens=512,
            temperature=0.3,
        )
    if not ok or not isinstance(parsed, dict):
        return False, "", str(err or "draft_failed")
    msg = unicodedata.normalize("NFC", str(parsed.get("message") or "").strip())
    if not msg:
        return False, "", "empty_draft"
    return True, msg, ""


def _record_tg_chat_in_session(chat_title: str, session_state_path: Optional[str] = None) -> None:
    if not chat_title:
        return
    try:
        prev = _da.load_session_state(state_path=session_state_path) or {}
        _da.save_session_state(
            {
                "last_task_id": prev.get("last_task_id") or f"tg_{int(time.time())}",
                "last_goal": prev.get("last_goal") or "",
                "last_steps_summary": list(prev.get("last_steps_summary") or []) + [f"Telegram chat: {chat_title}"],
                "last_created_files": list(prev.get("last_created_files") or []),
                "last_active_app": "telegram",
                "last_target_app": "telegram",
                "last_doc_name": chat_title,
                "last_tg_chat_title": chat_title,
                "last_status": "done",
            },
            state_path=session_state_path,
        )
    except Exception:
        pass


def confirm_send_telegram_now(
    pyautogui_mod: Any = None,
    launcher_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Focuses Telegram Desktop and presses `Enter` ONLY after explicit user confirmation."""
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore
    launch = launcher_fn or _al.focus_or_launch_app
    res_l = launch("telegram", wait_sec=0.8)
    if not res_l.get("ok"):
        return {"ok": False, "result": "មិនអាច focus Telegram Desktop បានទេ"}
    gui.press("enter")
    print("[TgDesktop] action=confirm_send ok=True", flush=True)
    return {"ok": True, "result": "✅ បានផ្ញើសារក្នុង Telegram រួចរាល់!"}


def clear_telegram_input_box(
    pyautogui_mod: Any = None,
    launcher_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Clears the currently focused Telegram Desktop message box on explicit user click."""
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore
    launch = launcher_fn or _al.focus_or_launch_app
    res_l = launch("telegram", wait_sec=0.8)
    if not res_l.get("ok"):
        return {"ok": False, "result": "មិនអាច focus Telegram Desktop បានទេ"}
    gui.hotkey("ctrl", "a")
    gui.press("backspace")
    print("[TgDesktop] action=clear_box ok=True", flush=True)
    return {"ok": True, "result": "🧹 បានសម្អាតប្រអប់សារ Telegram"}


def run_telegram_desktop_task(
    prompt: str,
    same_chat: bool = False,
    execution_mode: str = "human",
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    auto_send: Optional[bool] = None,
    draft_only: bool = False,
    session_state_path: Optional[str] = None,
    log_fn: Optional[Callable[[str], None]] = None,
    gemini_caller: Any = None,
    launcher_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    vision_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    pyautogui_mod: Any = None,
    pyperclip_mod: Any = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
    attachments: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Runs safe human-step Telegram Desktop messaging flow:
      1) Focus/launch already-logged-in Telegram Desktop
      2) Sticky same-chat check (skip search when no new recipient!)
      3) Search + Vision disambiguation (stop cleanly on ambiguous/not_found)
      4) Type message via `type_human_unicode` (`Shift+Enter` for newlines!)
      5) Safety gate: NEVER auto-press `Enter` when `PC_AUTO_SEND_TELEGRAM=false`!
    """
    intent = parse_telegram_intent(prompt, force_same_chat=same_chat)
    use_auto_send = is_auto_send_enabled() if auto_send is None else bool(auto_send)
    if draft_only:
        use_auto_send = False
    mode_tag = "same_chat" if (intent["same_chat"] or not intent["recipient"]) else "new_chat"
    match_conf = 1.0 if mode_tag == "same_chat" else 0.0

    def _emit_log(ok_flag: bool, draft_len: int) -> None:
        line = (
            f"[TgDesktop] mode={mode_tag} match_conf={match_conf:.2f} "
            f"draft_len={draft_len} auto_send={str(use_auto_send).lower()} ok={str(ok_flag).lower()}"
        )
        print(line, flush=True)
        if log_fn is not None:
            try:
                log_fn(line)
            except Exception:
                pass

    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore
    clip = pyperclip_mod
    if clip is None:
        import pyperclip as clip  # type: ignore

    _ha.ensure_not_aborted(stop_event, abort_check_fn)
    _emit(progress_fn, "✈️ កំពុងបើក Telegram Desktop...")
    launch = launcher_fn or _al.focus_or_launch_app
    res_l = launch("telegram", wait_sec=1.0, sleep_fn=sleep_fn) if launcher_fn is None else launch("telegram")
    if not res_l.get("ok"):
        _emit_log(False, 0)
        return {"ok": False, "result": str(res_l.get("result") or "មិនអាចបើក Telegram Desktop បានទេ — សូមពិនិត្យថាបាន Login រួច")}

    # Resolve message text (literal OR single-pass Gemini Khmer draft, grounded in attachments if provided!)
    msg_text = str(intent.get("message_text") or "").strip()
    if intent.get("needs_draft") or not msg_text or attachments:
        _emit(progress_fn, "✍️ កំពុងព្រាងសារជាភាសាខ្មែរ...")
        ok_d, drafted, err_d = draft_telegram_reply_kh(
            instruction=prompt,
            recipient=intent.get("recipient") or "",
            gemini_caller=gemini_caller,
            attachments=attachments,
        )
        if not ok_d or not drafted:
            _emit_log(False, 0)
            return {"ok": False, "result": f"មិនអាចព្រាងសារបានទេ៖ {err_d}"}
        msg_text = drafted

    chat_title = ""
    if mode_tag == "new_chat":
        recipient = str(intent["recipient"]).strip()
        _emit(progress_fn, f"🔍 កំពុងស្វែងរកឆាត «{recipient}»...")
        gui.hotkey("ctrl", "f")
        _ha.interruptible_sleep(0.25, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        gui.hotkey("ctrl", "a")
        gui.press("backspace")
        _ha.type_human_unicode(
            recipient,
            press_enter=False,
            stop_event=stop_event,
            abort_check_fn=abort_check_fn,
            pyperclip_mod=clip,
            pyautogui_mod=gui,
            sleep_fn=sleep_fn,
        )
        _ha.interruptible_sleep(0.85, stop_event, abort_check_fn, sleep_fn=sleep_fn)

        v_fn = vision_fn or verify_search_results_with_vision
        match_res = v_fn(recipient, gemini_caller=gemini_caller)
        match_conf = float(match_res.get("confidence") or 0.0)
        if not match_res.get("ok"):
            _emit_log(False, len(msg_text))
            return {
                "ok": False,
                "ambiguous": match_res.get("status") in ("ambiguous", "not_found"),
                "result": str(match_res.get("reason_kh") or "⚠️ រកឃើញឆាតស្រដៀងគ្នាច្រើន/មិនច្បាស់ — សូមចុចជ្រើសឆាតត្រូវលើ Telegram រួចចុចវាយបន្ត"),
            }

        chat_title = str(match_res.get("chat_title") or recipient).strip()
        try:
            _ha.move_and_click_human(int(match_res["x"]), int(match_res["y"]), pyautogui_mod=gui, stop_event=stop_event)
        except Exception:
            gui.click(int(match_res["x"]), int(match_res["y"]))
        _ha.interruptible_sleep(0.4, stop_event, abort_check_fn, sleep_fn=sleep_fn)
        _record_tg_chat_in_session(chat_title, session_state_path=session_state_path)
    else:
        try:
            prev = _da.load_session_state(state_path=session_state_path) or {}
            chat_title = str(prev.get("last_tg_chat_title") or "ឆាតបច្ចុប្បន្ន")
        except Exception:
            chat_title = "ឆាតបច្ចុប្បន្ន"

    # Type message safely using Shift+Enter for newlines!
    _emit(progress_fn, f"⌨️ កំពុងវាយសារចូលឆាត «{chat_title}»...")
    type_telegram_message_human(
        msg_text,
        stop_event=stop_event,
        abort_check_fn=abort_check_fn,
        pyautogui_mod=gui,
        pyperclip_mod=clip,
        sleep_fn=sleep_fn,
    )

    if use_auto_send and match_conf >= MATCH_CONFIDENCE_MIN:
        gui.press("enter")
        _emit_log(True, len(msg_text))
        return {
            "ok": True,
            "sent": True,
            "needs_send_confirm": False,
            "chat_title": chat_title,
            "draft_len": len(msg_text),
            "result": f"✅ បានផ្ញើសារទៅ «{chat_title}» រួចរាល់!",
        }

    _emit_log(True, len(msg_text))
    return {
        "ok": True,
        "sent": False,
        "needs_send_confirm": True,
        "chat_title": chat_title,
        "draft_len": len(msg_text),
        "result": f"✍️ បានវាយសារចូល «{chat_title}» រួច — សូមពិនិត្យ រួចចុច «✅ ផ្ញើសារឥឡូវ»",
    }

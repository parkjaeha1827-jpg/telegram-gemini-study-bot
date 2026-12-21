"""
pc_agent/pc_agent.py - Windows Desktop Vision Agent Daemon (/pc)
================================================================
Polls Vercel Bot queue via HMAC-SHA256 authenticated HTTPS with Smart Adaptive Polling
(5.0s Idle / 1.5s Active during & 90s after tasks / 60s Heartbeat) to stay well within
Upstash Redis Free Tier (500K commands/month) while reacting near-instantly during work.

Usage:
  python pc_agent.py            # Live desktop control
  python pc_agent.py --dry-run  # Capture + Gemini plan + red reticle preview ONLY (no clicks/keys)
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import socket
import sys
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

AGENT_DIR = str(Path(__file__).resolve().parent)
if AGENT_DIR not in sys.path:
    sys.path.insert(0, AGENT_DIR)

import desktop_agent as _da  # noqa: E402


IDLE_POLL_INTERVAL_SEC: float = 5.0
ACTIVE_POLL_INTERVAL_SEC: float = 1.5
ACTIVE_WINDOW_AFTER_TASK_SEC: float = 90.0
HEARTBEAT_INTERVAL_SEC: float = 60.0
CONFIRM_WAIT_TIMEOUT_SEC: float = 60.0
DEFAULT_MAX_STEPS: int = 20


def load_local_env(env_path: Optional[str] = None) -> None:
    """Loads `.env` strictly from `Path(__file__).resolve().parent / '.env'` (`override=True`)."""
    target_path = Path(env_path).resolve() if env_path else (Path(__file__).resolve().parent / ".env")
    if not target_path.is_file():
        return
    try:
        from dotenv import load_dotenv
        load_dotenv(target_path, override=True)
        return
    except Exception:
        pass
    try:
        with open(target_path, "r", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k:
                    os.environ[k] = v
    except Exception:
        pass


def compute_next_poll_interval(
    has_active_or_new_task: bool,
    last_task_activity_ts: float,
    now_ts: Optional[float] = None,
) -> float:
    """Smart Adaptive Polling: 1.5s when active or within 90s post-task, 5.0s when idle."""
    now = time.time() if now_ts is None else float(now_ts)
    if has_active_or_new_task:
        return ACTIVE_POLL_INTERVAL_SEC
    if last_task_activity_ts > 0.0 and (now - float(last_task_activity_ts)) <= ACTIVE_WINDOW_AFTER_TASK_SEC:
        return ACTIVE_POLL_INTERVAL_SEC
    return IDLE_POLL_INTERVAL_SEC


def build_signed_headers(
    method: str,
    path: str,
    body_bytes: bytes = b"",
    secret: Optional[str] = None,
    timestamp: Optional[int] = None,
    nonce: Optional[str] = None,
) -> Dict[str, str]:
    sec = (secret if secret is not None else (os.environ.get("PC_AGENT_SECRET") or "")).strip()
    ts_str = str(int(time.time()) if timestamp is None else int(timestamp))
    nonce_str = str(nonce or uuid.uuid4().hex)
    body_hash = hashlib.sha256(body_bytes or b"").hexdigest()
    clean_path = urllib.parse.urlparse(path).path or "/"
    canonical = f"{method.upper()}\n{clean_path}\n{ts_str}\n{nonce_str}\n{body_hash}"
    sig = hmac.new(sec.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "X-PC-Timestamp": ts_str,
        "X-PC-Nonce": nonce_str,
        "X-PC-Signature": sig,
        "Content-Type": "application/json; charset=utf-8",
    }


def _api_request(
    base_url: str,
    method: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    query: Optional[Dict[str, str]] = None,
    timeout: float = 10.0,
) -> Tuple[int, Dict[str, Any]]:
    import requests

    raw_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""
    headers = build_signed_headers(method, path, body_bytes=raw_bytes)
    url = base_url.rstrip("/") + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    resp = (
        requests.get(url, headers=headers, timeout=timeout)
        if method.upper() == "GET"
        else requests.post(url, headers=headers, data=raw_bytes, timeout=timeout)
    )
    try:
        data = resp.json()
        return resp.status_code, (data if isinstance(data, dict) else {"raw": data})
    except Exception:
        return resp.status_code, {"ok": False, "raw": (resp.text or "")[:200]}


def send_telegram_text(bot_token: str, chat_id: int, text: str, reply_markup: Optional[Dict[str, Any]] = None) -> None:
    if not bot_token or not chat_id:
        return
    import requests
    body: Dict[str, Any] = {"chat_id": chat_id, "text": text[:4000], "parse_mode": "HTML"}
    if reply_markup:
        body["reply_markup"] = reply_markup
    try:
        requests.post(f"https://api.telegram.org/bot{bot_token}/sendMessage", json=body, timeout=10.0)
    except Exception as exc:
        print(f"[Telegram sendMessage Warning] {exc}")


def send_telegram_photo(
    bot_token: str,
    chat_id: int,
    jpeg_bytes: bytes,
    caption: str = "",
    reply_markup: Optional[Dict[str, Any]] = None,
) -> None:
    if not bot_token or not chat_id or not jpeg_bytes:
        return
    import requests
    data: Dict[str, Any] = {"chat_id": str(chat_id)}
    if caption:
        data["caption"] = caption[:1000]
        data["parse_mode"] = "HTML"
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    try:
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendPhoto",
            data=data,
            files={"photo": ("desktop.jpg", jpeg_bytes, "image/jpeg")},
            timeout=15.0,
        )
    except Exception as exc:
        print(f"[Telegram sendPhoto Warning] {exc}")


def _request_and_wait_confirmation(
    base_url: str,
    bot_token: str,
    chat_id: int,
    task_id: str,
    action: str,
    reason: str,
    annotated_jpeg: bytes,
) -> bool:
    """Sends confirmation prompt + red-box screenshot to Telegram and waits <= 60s (Default = Deny)."""
    code, cfm_res = _api_request(
        base_url,
        "POST",
        "/api/pc/request_confirm",
        payload={"task_id": task_id, "action": action, "reason": reason, "ttl_sec": int(CONFIRM_WAIT_TIMEOUT_SEC)},
    )
    if code != 200 or not cfm_res.get("confirm_id"):
        return False

    confirm_id = str(cfm_res["confirm_id"])
    is_tg_send = (action == "telegram_send_message") or ("telegram" in (reason or "").lower())
    allow_lbl = "✅ អនុញ្ញាតផ្ញើសារ" if is_tg_send else "✅ អនុញ្ញាតជំហាននេះ"
    deny_lbl = "❌ បោះបង់" if is_tg_send else "❌ បោះបង់ការងារ"
    markup = {
        "inline_keyboard": [
            [
                {"text": allow_lbl, "callback_data": f"pc_act:allow:{confirm_id}"},
                {"text": deny_lbl, "callback_data": f"pc_act:deny:{confirm_id}"},
            ]
        ]
    }
    caption = (
        f"⚠️ <b>សូមបញ្ជាក់ជំហានហានិភ័យ (ផុតកំណត់ 60s)</b>\n"
        f"• សកម្មភាព៖ <code>{action}</code>\n"
        f"• មូលហេតុ៖ {reason[:220]}\n"
        "<i>បើមិនចុចក្នុង 60 វិនាទី ប្រព័ន្ធនឹងបោះបង់ដោយស្វ័យប្រវត្តិ (Default: Deny)</i>"
    )
    send_telegram_photo(bot_token, chat_id, annotated_jpeg, caption=caption, reply_markup=markup)

    deadline = time.monotonic() + CONFIRM_WAIT_TIMEOUT_SEC
    while time.monotonic() < deadline:
        time.sleep(ACTIVE_POLL_INTERVAL_SEC)
        st_code, st_res = _api_request(
            base_url,
            "GET",
            "/api/pc/task_state",
            query={"task_id": task_id, "confirm_id": confirm_id},
        )
        if st_code != 200:
            continue
        if st_res.get("abort"):
            return False
        status = str(st_res.get("confirm_status") or "")
        if status == "approved":
            return True
        if status in ("denied", "expired"):
            return False
    return False


def _send_heartbeat(
    base_url: str,
    dry_run: bool,
    active_task_id: str = "",
    current_step: int = 0,
    max_steps: int = DEFAULT_MAX_STEPS,
    step_summary: str = "",
) -> Dict[str, Any]:
    sw, sh = _da.get_screen_size()
    try:
        code, data = _api_request(
            base_url,
            "POST",
            "/api/pc/heartbeat",
            payload={
                "host": socket.gethostname(),
                "screen_w": sw,
                "screen_h": sh,
                "dry_run": dry_run,
                "active_task_id": active_task_id,
                "current_step": current_step,
                "max_steps": max_steps,
                "step_summary": step_summary,
            },
            timeout=6.0,
        )
        if code == 200 and isinstance(data, dict) and data.get("ok"):
            print("[PC Agent] Heartbeat OK (200)", flush=True)
        else:
            body_preview = json.dumps(data, ensure_ascii=False)[:240]
            print(f"[PC Agent] Heartbeat FAILED status={code} body={body_preview}", flush=True)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f"[PC Agent] Heartbeat FAILED status=ERR body={type(exc).__name__}: {str(exc)[:180]}", flush=True)
        return {}


def _check_abort(base_url: str, task_id: str) -> bool:
    code, res = _api_request(base_url, "GET", "/api/pc/task_state", query={"task_id": task_id}, timeout=5.0)
    return code == 200 and bool(res.get("abort"))


def run_single_task(
    task: Dict[str, Any],
    base_url: str,
    bot_token: str,
    owner_chat_id: int,
    dry_run: bool = False,
    max_steps: int = DEFAULT_MAX_STEPS,
) -> Tuple[str, str]:
    """Executes one quick action or multi-step desktop vision task cleanly."""
    task_id = str(task.get("task_id") or "")
    goal = str(task.get("goal") or task.get("heard_text") or "").strip()
    intent_type = str(task.get("intent_type") or "desktop_task")
    quick_action = str(task.get("quick_action") or "").strip()
    quick_params = task.get("quick_params") if isinstance(task.get("quick_params"), dict) else {}
    target_chat = int(task.get("chat_id") or owner_chat_id)

    allowed_dirs = _da.get_allowed_dirs()
    apps_allow = _da.load_apps_allowlist()

    # Fast path for single quick actions (/pc_screen, volume, system_info, open_app, open_url)
    if intent_type == "quick_action" and quick_action:
        if quick_action == "screenshot":
            jpeg, sw, sh = _da.capture_screen_jpeg()
            send_telegram_photo(bot_token, target_chat, jpeg, caption=f"📸 អេក្រង់បច្ចុប្បន្ន ({sw}x{sh})")
            _da.append_audit_log({"task_id": task_id, "step": 1, "action": "screenshot", "dry_run": dry_run, "status": "done"})
            return "done", "បានផ្ញើរូបថតអេក្រង់រួចរាល់"

        safety, reason = _da.evaluate_action_safety(
            quick_action,
            quick_params,
            step_plan={"risky": False},
            active_window_title=_da.get_active_window_title(),
            allowed_dirs=allowed_dirs,
        )
        if safety == "block":
            send_telegram_text(bot_token, target_chat, f"⛔ បានរារាំងសកម្មភាព៖ {reason}")
            return "failed", reason

        sw, sh = _da.get_screen_size()
        res = _da.execute_desktop_action(
            quick_action,
            quick_params,
            screen_w=sw,
            screen_h=sh,
            dry_run=dry_run,
            allowed_dirs=allowed_dirs,
            apps_allowlist=apps_allow,
        )
        _da.append_audit_log({"task_id": task_id, "step": 1, "action": quick_action, "dry_run": dry_run, "result": res.get("result")})
        send_telegram_text(bot_token, target_chat, f"✅ {res.get('result', 'រួចរាល់')}")
        return ("done" if res.get("ok") else "failed"), str(res.get("result") or "")

    # Multi-Step Autonomous Vision-Action Loop
    tracker = _da.RepeatActionTracker(max_repeats=3)
    history: List[Dict[str, Any]] = []
    send_telegram_text(bot_token, target_chat, f"🤖 ចាប់ផ្ដើមការងារ៖ <b>{goal}</b> ({'🧪 DRY-RUN' if dry_run else '🖥️ LIVE'})")

    last_jpeg = b""
    for step_idx in range(1, max_steps + 1):
        if _check_abort(base_url, task_id):
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": "abort", "status": "aborted"})
            send_telegram_text(bot_token, target_chat, "🛑 បានបញ្ឈប់ការងារភ្លាមៗតាម `/pc_stop`!")
            return "aborted", "បានបញ្ឈប់ដោយ /pc_stop"

        jpeg, sw, sh = _da.capture_screen_jpeg()
        last_jpeg = jpeg
        win_title = _da.get_active_window_title()

        ok_plan, plan, err_plan = _da.plan_next_step(
            goal=goal,
            screenshot_jpeg=jpeg,
            screen_w=sw,
            screen_h=sh,
            step_num=step_idx,
            max_steps=max_steps,
            history=history,
            active_window_title=win_title,
        )
        if not ok_plan:
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": "plan_error", "error": err_plan})
            send_telegram_photo(bot_token, target_chat, jpeg, caption=f"⚠️ Gemini Vision កំហុស៖ {err_plan[:300]}")
            return "failed", err_plan

        action = str(plan.get("action") or "").strip().lower()
        params = plan.get("params") if isinstance(plan.get("params"), dict) else {}
        summary_kh = str(plan.get("summary_khmer") or action).strip()

        _send_heartbeat(base_url, dry_run=dry_run, active_task_id=task_id, current_step=step_idx, max_steps=max_steps, step_summary=summary_kh)
        if step_idx in (1, 4, 8, 12, 16) or action in ("create_word_doc", "create_excel_workbook", "create_powerpoint_deck", "telegram_prepare_message"):
            send_telegram_text(bot_token, target_chat, f"⏳ <b>ជំហាន {step_idx}/{max_steps}៖</b> {summary_kh[:180]}")

        if tracker.record(action, params):
            msg = f"🛑 ផ្អាកដោយស្វ័យប្រវត្តិ (Anti-Stuck)៖ សកម្មភាព `{action}` កើតឡើងដដែលៗ ៣ ដងជាប់គ្នា!"
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": action, "status": "anti_stuck_abort"})
            send_telegram_photo(bot_token, target_chat, jpeg, caption=msg)
            return "failed", msg

        safety, reason = _da.evaluate_action_safety(
            action,
            params,
            step_plan=plan,
            active_window_title=win_title,
            allowed_dirs=allowed_dirs,
        )
        if safety == "block":
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": action, "status": "blocked", "reason": reason})
            send_telegram_photo(bot_token, target_chat, jpeg, caption=f"⛔ បានរារាំងជំហានគ្រោះថ្នាក់៖ {reason}")
            return "failed", reason

        tx = params.get("x", params.get("x1", 500))
        ty = params.get("y", params.get("y1", 500))
        preview_img = _da.draw_target_reticle(jpeg, tx, ty, label=action) if ("x" in params or "x1" in params or safety == "confirm") else jpeg

        if dry_run:
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": action, "params": params, "dry_run": True})
            send_telegram_photo(
                bot_token,
                target_chat,
                preview_img,
                caption=(
                    f"🧪 <b>DRY-RUN Preview (ជំហាន {step_idx})</b>\n"
                    f"• សកម្មភាព៖ <code>{action}</code> ({summary_kh})\n"
                    f"• Safety: <code>{safety}</code> {reason}"
                ),
            )
            return "done", f"[DRY-RUN] {summary_kh}"

        if safety == "confirm":
            approved = _request_and_wait_confirmation(
                base_url=base_url,
                bot_token=bot_token,
                chat_id=target_chat,
                task_id=task_id,
                action=action,
                reason=reason or summary_kh,
                annotated_jpeg=preview_img,
            )
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": action, "confirm": approved, "reason": reason})
            if not approved:
                return "aborted", "ម្ចាស់ម៉ាស៊ីនមិនបានអនុញ្ញាត (ឬផុតកំណត់ 60s)"

        exec_res = _da.execute_desktop_action(
            action,
            params,
            screen_w=sw,
            screen_h=sh,
            dry_run=False,
            allowed_dirs=allowed_dirs,
            apps_allowlist=apps_allow,
        )
        _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": action, "params": params, "result": exec_res.get("result")})
        history.append({"step": step_idx, "action": action, "params": params, "result": exec_res.get("result", "")})

        term = exec_res.get("terminal_state")
        if term == "done":
            final_jpeg, _, _ = _da.capture_screen_jpeg()
            send_telegram_photo(bot_token, target_chat, final_jpeg, caption=f"✅ <b>រួចរាល់!</b>\n{exec_res.get('result', '')}")
            return "done", str(exec_res.get("result") or "")
        if term == "need_help":
            final_jpeg, _, _ = _da.capture_screen_jpeg()
            send_telegram_photo(bot_token, target_chat, final_jpeg, caption=f"🆘 <b>ត្រូវការជំនួយ៖</b>\n{exec_res.get('result', '')}")
            return "need_help", str(exec_res.get("result") or "")
        time.sleep(0.45)

    final_jpeg = _da.capture_screen_jpeg()[0] if not dry_run else last_jpeg
    msg_limit = f"⏱️ បានឈប់បន្ទាប់ពីអស់កូតា {max_steps} ជំហាន"
    send_telegram_photo(bot_token, target_chat, final_jpeg, caption=msg_limit)
    return "done", msg_limit


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Windows Desktop Vision Agent (/pc)")
    parser.add_argument("--dry-run", action="store_true", help="Plan and draw red target preview only (no clicks/keys)")
    parser.add_argument("--once", action="store_true", help="Poll once and exit (debug)")
    args = parser.parse_args(argv)

    load_local_env()
    _da.init_dpi_awareness()
    try:
        import pyautogui
        pyautogui.FAILSAFE = True
    except Exception:
        pass

    base_url = (os.environ.get("BOT_BASE_URL") or "").strip().rstrip("/")
    secret = (os.environ.get("PC_AGENT_SECRET") or "").strip()
    bot_token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    owner_id_str = (os.environ.get("PC_OWNER_TELEGRAM_ID") or "").strip().split(",")[0].strip()
    max_steps = max(1, min(30, int(os.environ.get("MAX_STEPS") or DEFAULT_MAX_STEPS)))

    if not base_url or not secret:
        print("[ERROR] Missing BOT_BASE_URL or PC_AGENT_SECRET in pc_agent/.env")
        return 1
    owner_chat_id = int(owner_id_str) if owner_id_str.lstrip("-").isdigit() else 0

    print(f"[PC Agent] Started host={socket.gethostname()} dry_run={args.dry_run} poll_idle={IDLE_POLL_INTERVAL_SEC}s poll_active={ACTIVE_POLL_INTERVAL_SEC}s heartbeat={HEARTBEAT_INTERVAL_SEC}s", flush=True)
    print(f"[PC Agent] Gemini { _da.describe_loaded_gemini_keys() }", flush=True)

    last_hb_ts = 0.0
    last_task_activity_ts = 0.0

    while True:
        now = time.monotonic()
        if (now - last_hb_ts) >= HEARTBEAT_INTERVAL_SEC:
            _send_heartbeat(base_url, dry_run=bool(args.dry_run), max_steps=max_steps)
            last_hb_ts = now

        has_task = False
        try:
            code, poll_res = _api_request(base_url, "GET", "/api/pc/poll", timeout=8.0)
            if code != 200:
                print(f"[PC Agent] Poll FAILED status={code} body={json.dumps(poll_res, ensure_ascii=False)[:200]}", flush=True)
            if code == 200 and isinstance(poll_res, dict) and poll_res.get("task"):
                has_task = True
                last_task_activity_ts = time.time()
                task_obj = poll_res["task"]
                tid = str(task_obj.get("task_id") or "")
                try:
                    status, summary = run_single_task(
                        task=task_obj,
                        base_url=base_url,
                        bot_token=bot_token,
                        owner_chat_id=owner_chat_id,
                        dry_run=bool(args.dry_run),
                        max_steps=max_steps,
                    )
                except Exception as task_exc:
                    status, summary = "failed", f"{type(task_exc).__name__}: {str(task_exc)[:180]}"
                    if owner_chat_id:
                        send_telegram_text(bot_token, owner_chat_id, f"❌ <b>PC Agent Error:</b> {summary}")
                _api_request(base_url, "POST", "/api/pc/result", payload={"task_id": tid, "status": status, "summary": summary})
                last_task_activity_ts = time.time()
                last_hb_ts = 0.0  # Immediate idle state sync after completion
        except Exception as loop_exc:
            print(f"[PC Agent Poll Warning] {loop_exc}")

        if args.once:
            break
        sleep_sec = compute_next_poll_interval(has_task, last_task_activity_ts)
        time.sleep(sleep_sec)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

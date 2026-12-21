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
import ctypes
import hashlib
import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import signal
import socket
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

AGENT_DIR = str(Path(__file__).resolve().parent)
if AGENT_DIR not in sys.path:
    sys.path.insert(0, AGENT_DIR)

import desktop_agent as _da  # noqa: E402
import tray_manager as _tm  # noqa: E402


IDLE_POLL_INTERVAL_SEC: float = 1.5
ACTIVE_POLL_INTERVAL_SEC: float = 0.5
ACTIVE_WINDOW_AFTER_TASK_SEC: float = 90.0
HEARTBEAT_INTERVAL_SEC: float = 60.0
CONFIRM_WAIT_TIMEOUT_SEC: float = 60.0
DEFAULT_MAX_STEPS: int = 25
CONTINUATION_EXTRA_STEPS: int = 15

LOG_FILE_PATH: str = os.path.join(AGENT_DIR, "pc_agent.log")
LOCK_FILE_PATH: str = os.path.join(AGENT_DIR, ".pc_agent.lock")
_MUTEX_NAME: str = "Global\\DARA_PC_Agent_SingleInstance"

_LOGGER = logging.getLogger("dara.pc_agent")


class _NullSafeStreamWriter:
    """Replaces `None` stdout/stderr under `pythonw.exe` so `print()` writes safely to `pc_agent.log`."""

    encoding = "utf-8"

    def __init__(self, logger: logging.Logger, level: int = logging.INFO) -> None:
        self._logger = logger
        self._level = level
        self._buf = ""

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def write(self, data: str) -> int:
        txt = str(data or "")
        self._buf += txt
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            clean = line.rstrip("\r")
            if clean:
                self._logger.log(self._level, clean)
        return len(txt)

    def flush(self) -> None:
        if self._buf.strip():
            self._logger.log(self._level, self._buf.strip())
            self._buf = ""


def setup_pc_agent_logging(log_path: Optional[str] = None) -> logging.Logger:
    """Configures RotatingFileHandler (`2MB`, `backupCount=3`, UTF-8) and guards `pythonw.exe` None stdio."""
    target = os.path.abspath(log_path or LOG_FILE_PATH)
    os.makedirs(os.path.dirname(target), exist_ok=True)

    logger = _LOGGER
    logger.setLevel(logging.INFO)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    rfh = RotatingFileHandler(target, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    rfh.setFormatter(fmt)
    logger.addHandler(rfh)

    if sys.stdout is not None:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    else:
        sys.stdout = _NullSafeStreamWriter(logger, logging.INFO)  # type: ignore[assignment]

    if sys.stderr is None:
        sys.stderr = _NullSafeStreamWriter(logger, logging.ERROR)  # type: ignore[assignment]

    logger.propagate = False
    return logger


def agent_log(msg: str, level: str = "info") -> None:
    lvl = getattr(logging, (level or "info").upper(), logging.INFO)
    if _LOGGER.handlers:
        _LOGGER.log(lvl, str(msg))
    else:
        print(str(msg), flush=True)


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        import psutil
        return bool(psutil.pid_exists(pid))
    except Exception:
        try:
            os.kill(pid, 0)
            return True
        except Exception:
            return False


def acquire_single_instance_lock(
    lock_path: Optional[str] = None,
    mutex_name: Optional[str] = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Acquires Windows Named Mutex + PID lockfile to prevent duplicate background instances."""
    target_lock = os.path.abspath(lock_path or LOCK_FILE_PATH)
    m_name = mutex_name or _MUTEX_NAME
    mutex_handle = None

    if sys.platform == "win32":
        try:
            k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            mutex_handle = k32.CreateMutexW(None, False, m_name)
            last_err = k32.GetLastError()
            if last_err == 183:  # ERROR_ALREADY_EXISTS
                if mutex_handle:
                    k32.CloseHandle(mutex_handle)
                return False, f"PC Agent កំពុងរត់រួចហើយ (Mutex: {m_name})", None
        except Exception:
            mutex_handle = None

    if os.path.isfile(target_lock):
        try:
            with open(target_lock, "r", encoding="utf-8") as fh:
                existing = json.load(fh)
            old_pid = int(existing.get("pid") or 0)
            if old_pid > 0 and old_pid != os.getpid() and _is_pid_running(old_pid):
                if mutex_handle and sys.platform == "win32":
                    try:
                        ctypes.windll.kernel32.CloseHandle(mutex_handle)  # type: ignore[attr-defined]
                    except Exception:
                        pass
                return False, f"PC Agent កំពុងរត់រួចហើយ (PID: {old_pid})", None
        except Exception:
            pass

    os.makedirs(os.path.dirname(target_lock), exist_ok=True)
    with open(target_lock, "w", encoding="utf-8") as fh:
        json.dump({"pid": os.getpid(), "started_ts": time.time()}, fh)

    return True, "", {"mutex": mutex_handle, "lock_path": target_lock, "pid": os.getpid()}


def release_single_instance_lock(lock_info: Optional[Dict[str, Any]]) -> None:
    if not isinstance(lock_info, dict):
        return
    m_handle = lock_info.get("mutex")
    if m_handle and sys.platform == "win32":
        try:
            ctypes.windll.kernel32.CloseHandle(m_handle)  # type: ignore[attr-defined]
        except Exception:
            pass
    lpath = str(lock_info.get("lock_path") or "")
    if lpath and os.path.isfile(lpath):
        try:
            with open(lpath, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if int(data.get("pid") or 0) == os.getpid():
                os.remove(lpath)
        except Exception:
            try:
                os.remove(lpath)
            except Exception:
                pass


def _parse_bool_env(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def apply_keep_awake(enabled: bool) -> bool:
    """Sets `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` while running on Windows."""
    if sys.platform != "win32":
        return False
    es_continuous = 0x80000000
    es_system_required = 0x00000001
    flags = (es_continuous | es_system_required) if enabled else es_continuous
    try:
        res = ctypes.windll.kernel32.SetThreadExecutionState(flags)  # type: ignore[attr-defined]
        return bool(res)
    except Exception:
        return False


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


def _read_float_env(name: str, default: float, min_v: float = 0.2, max_v: float = 30.0) -> float:
    raw = os.environ.get(name)
    if not raw or not str(raw).strip():
        return default
    try:
        return max(min_v, min(max_v, float(raw)))
    except Exception:
        return default


def compute_next_poll_interval(
    has_active_or_new_task: bool,
    last_task_activity_ts: float,
    now_ts: Optional[float] = None,
) -> float:
    """Fast Adaptive Polling: `0.5s` (or `PC_POLL_ACTIVE_SEC`) when active/90s post-task, `1.5s` (or `PC_POLL_IDLE_SEC`) when idle."""
    now = time.time() if now_ts is None else float(now_ts)
    active_sec = _read_float_env("PC_POLL_ACTIVE_SEC", ACTIVE_POLL_INTERVAL_SEC)
    idle_sec = _read_float_env("PC_POLL_IDLE_SEC", IDLE_POLL_INTERVAL_SEC)
    if has_active_or_new_task:
        return active_sec
    if last_task_activity_ts > 0.0 and (now - float(last_task_activity_ts)) <= ACTIVE_WINDOW_AFTER_TASK_SEC:
        return active_sec
    return idle_sec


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
    set_paused: Optional[bool] = None,
) -> Dict[str, Any]:
    sw, sh = _da.get_screen_size()
    try:
        hb_payload: Dict[str, Any] = {
            "host": socket.gethostname(),
            "screen_w": sw,
            "screen_h": sh,
            "dry_run": dry_run,
            "active_task_id": active_task_id,
            "current_step": current_step,
            "max_steps": max_steps,
            "step_summary": step_summary,
        }
        if set_paused is not None:
            hb_payload["set_paused"] = bool(set_paused)
        code, data = _api_request(
            base_url,
            "POST",
            "/api/pc/heartbeat",
            payload=hb_payload,
            timeout=6.0,
        )
        if code == 200 and isinstance(data, dict) and data.get("ok"):
            agent_log("[PC Agent] Heartbeat OK (200)")
        else:
            body_preview = json.dumps(data, ensure_ascii=False)[:240]
            agent_log(f"[PC Agent] Heartbeat FAILED status={code} body={body_preview}", "warning")
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        agent_log(f"[PC Agent] Heartbeat FAILED status=ERR body={type(exc).__name__}: {str(exc)[:180]}", "warning")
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
    auto_send_telegram: Optional[bool] = None,
) -> Tuple[str, str]:
    """Executes quick action, Fast-Path direct Office generator, or multi-step desktop vision task."""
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
            auto_send_telegram=auto_send_telegram,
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

    cont_ctx = task.get("continuation_context") if isinstance(task.get("continuation_context"), dict) else {}

    # Fast-Path Direct Execution for Word / Excel / Illustrated PowerPoint (skips initial Vision loop -> 3x-5x faster)
    fast_kind = "" if (dry_run or cont_ctx) else _da.detect_fast_office_intent(goal)
    if fast_kind:
        send_telegram_text(
            bot_token,
            target_chat,
            f"⚡ <b>កំពុងបង្កើត ({fast_kind.upper()}) ដោយផ្ទាល់...</b>\n• គោលដៅ៖ {goal[:220]}",
        )
        fast_res = _da.execute_fast_office_task(
            goal=goal,
            kind=fast_kind,
            open_after=True,
            allowed_dirs=allowed_dirs,
        )
        _da.append_audit_log({
            "task_id": task_id,
            "step": 1,
            "action": f"fast_{fast_kind}",
            "filepath": fast_res.get("filepath", ""),
            "ok": bool(fast_res.get("ok")),
        })
        if fast_res.get("ok"):
            fpath = str(fast_res.get("filepath") or "")
            win_now = _da.get_active_window_title()
            _da.save_session_state({
                "last_task_id": task_id,
                "last_goal": goal,
                "last_steps_summary": [f"Fast-Path ({fast_kind}): {os.path.basename(fpath) or fast_kind}"],
                "last_created_files": [fpath] if fpath else [],
                "last_active_app": win_now,
                "last_status": "done",
            })
            final_jpeg, _, _ = _da.capture_screen_jpeg()
            fname_badge = f"\n📁 <b>ឯកសារ៖</b> <code>{os.path.basename(fpath)}</code>" if fpath else ""
            send_telegram_photo(
                bot_token,
                target_chat,
                final_jpeg,
                caption=f"✅ <b>រួចរាល់!</b>\n{fast_res.get('result', '')}{fname_badge}",
            )
            return "done", str(fast_res.get("result") or "")
        agent_log(f"[PC Agent Fast-Path Fallback] kind={fast_kind} err={fast_res.get('result')}", "warning")

    # Multi-Step Autonomous Vision-Action Loop + Working Session Continuation + Auto-Checkpoint
    effective_max_steps = max(1, min(30, int(task.get("max_steps_override") or max_steps)))
    local_sess = _da.load_session_state()

    merged_session: Dict[str, Any] = dict(local_sess) if isinstance(local_sess, dict) else {}
    if cont_ctx:
        merged_session = {
            "last_goal": goal or merged_session.get("last_goal", ""),
            "last_steps_summary": list(cont_ctx.get("history_summary") or merged_session.get("last_steps_summary") or []),
            "last_created_files": list(cont_ctx.get("created_files") or merged_session.get("last_created_files") or []),
            "last_active_app": str(cont_ctx.get("active_window") or merged_session.get("last_active_app") or ""),
            "last_status": "checkpoint",
            "updated_ts": time.time(),
        }

    created_files: List[str] = [
        str(f) for f in (merged_session.get("last_created_files") or []) if f
    ] if (cont_ctx or any(kw in goal.lower() for kw in ("បន្ត", "បន្ថែម", "ដូរ", "កែ", "continue", "resume", "update", "edit"))) else []
    steps_summary: List[str] = []

    tracker = _da.RepeatActionTracker(max_repeats=3)
    history: List[Dict[str, Any]] = []
    send_telegram_text(
        bot_token,
        target_chat,
        f"🤖 ចាប់ផ្ដើមការងារ៖ <b>{goal}</b> ({'🧪 DRY-RUN' if dry_run else '🖥️ LIVE'} • {effective_max_steps} ជំហាន)",
    )

    last_jpeg = b""
    last_win_title = ""
    for step_idx in range(1, effective_max_steps + 1):
        if _check_abort(base_url, task_id):
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": "abort", "status": "aborted"})
            _da.save_session_state({
                "last_task_id": task_id,
                "last_goal": goal,
                "last_steps_summary": steps_summary,
                "last_created_files": created_files,
                "last_active_app": last_win_title,
                "last_status": "aborted",
            })
            send_telegram_text(bot_token, target_chat, "🛑 បានបញ្ឈប់ការងារភ្លាមៗតាម `/pc_stop`!")
            return "aborted", "បានបញ្ឈប់ដោយ /pc_stop"

        jpeg, sw, sh = _da.capture_screen_jpeg()
        last_jpeg = jpeg
        win_title = _da.get_active_window_title()
        last_win_title = win_title

        ok_plan, plan, err_plan = _da.plan_next_step(
            goal=goal,
            screenshot_jpeg=jpeg,
            screen_w=sw,
            screen_h=sh,
            step_num=step_idx,
            max_steps=effective_max_steps,
            history=history,
            active_window_title=win_title,
            session_state=merged_session,
        )
        if not ok_plan:
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": "plan_error", "error": err_plan})
            send_telegram_photo(bot_token, target_chat, jpeg, caption=f"⚠️ Gemini Vision កំហុស៖ {err_plan[:300]}")
            return "failed", err_plan

        action = str(plan.get("action") or "").strip().lower()
        params = plan.get("params") if isinstance(plan.get("params"), dict) else {}
        summary_kh = str(plan.get("summary_khmer") or action).strip()

        _send_heartbeat(base_url, dry_run=dry_run, active_task_id=task_id, current_step=step_idx, max_steps=effective_max_steps, step_summary=summary_kh)
        if step_idx in (1, 4, 8, 12, 16, 20, 24) or action in ("create_word_doc", "append_word_doc", "create_excel_workbook", "update_excel_workbook", "create_powerpoint_deck", "append_powerpoint_slides", "telegram_prepare_message"):
            send_telegram_text(bot_token, target_chat, f"⏳ <b>ជំហាន {step_idx}/{effective_max_steps}៖</b> {summary_kh[:180]}")

        if tracker.record(action, params):
            msg = f"🛑 ផ្អាកដោយស្វ័យប្រវត្តិ (Anti-Stuck)៖ សកម្មភាព `{action}` កើតឡើងដដែលៗ ៣ ដងជាប់គ្នា!"
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": action, "status": "anti_stuck_abort"})
            _da.save_session_state({
                "last_task_id": task_id,
                "last_goal": goal,
                "last_steps_summary": steps_summary,
                "last_created_files": created_files,
                "last_active_app": win_title,
                "last_status": "failed",
            })
            send_telegram_photo(bot_token, target_chat, jpeg, caption=msg)
            return "failed", msg

        safety, reason = _da.evaluate_action_safety(
            action,
            params,
            step_plan=plan,
            active_window_title=win_title,
            allowed_dirs=allowed_dirs,
            auto_send_telegram=auto_send_telegram,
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
        steps_summary.append(f"ជំហាន {step_idx}: {summary_kh}")
        if exec_res.get("filepath"):
            fp_new = str(exec_res["filepath"])
            if fp_new not in created_files:
                created_files.append(fp_new)

        term = exec_res.get("terminal_state")
        if term == "done":
            _da.save_session_state({
                "last_task_id": task_id,
                "last_goal": goal,
                "last_steps_summary": steps_summary,
                "last_created_files": created_files,
                "last_active_app": win_title,
                "last_status": "done",
            })
            final_jpeg, _, _ = _da.capture_screen_jpeg()
            files_note = ("\n📁 <b>ឯកសារ៖</b>\n" + "\n".join(f"• <code>{os.path.basename(f)}</code>" for f in created_files[-3:])) if created_files else ""
            send_telegram_photo(bot_token, target_chat, final_jpeg, caption=f"✅ <b>រួចរាល់!</b>\n{exec_res.get('result', '')}{files_note}")
            return "done", str(exec_res.get("result") or "")
        if term == "need_help":
            _da.save_session_state({
                "last_task_id": task_id,
                "last_goal": goal,
                "last_steps_summary": steps_summary,
                "last_created_files": created_files,
                "last_active_app": win_title,
                "last_status": "need_help",
            })
            final_jpeg, _, _ = _da.capture_screen_jpeg()
            send_telegram_photo(bot_token, target_chat, final_jpeg, caption=f"🆘 <b>ត្រូវការជំនួយ៖</b>\n{exec_res.get('result', '')}")
            return "need_help", str(exec_res.get("result") or "")
        time.sleep(0.45)

    # Auto-Checkpoint at MAX_STEPS (preserve session + ask owner to Continue +15 or Stop)
    final_jpeg = _da.capture_screen_jpeg()[0] if not dry_run else last_jpeg
    _da.save_session_state({
        "last_task_id": task_id,
        "last_goal": goal,
        "last_steps_summary": steps_summary,
        "last_created_files": created_files,
        "last_active_app": last_win_title,
        "last_status": "checkpoint",
    })
    ckpt_id = "latest"
    try:
        res_code, res_data = _api_request(
            base_url,
            "POST",
            "/api/pc/result",
            payload={
                "task_id": task_id,
                "status": "checkpoint",
                "checkpoint": True,
                "goal": goal,
                "chat_id": target_chat,
                "user_id": int(task.get("user_id") or owner_chat_id),
                "steps_done": effective_max_steps,
                "history_summary": steps_summary[-10:],
                "created_files": created_files,
                "active_window": last_win_title,
                "summary": f"Checkpoint at step {effective_max_steps}",
            },
        )
        if res_code == 200 and isinstance(res_data, dict) and res_data.get("checkpoint_id"):
            ckpt_id = str(res_data["checkpoint_id"])
    except Exception as exc:
        agent_log(f"[PC Agent Checkpoint Warning] {exc}", "warning")

    ckpt_markup = {
        "inline_keyboard": [
            [
                {"text": f"▶️ បន្តធ្វើទៀត (+{CONTINUATION_EXTRA_STEPS} ជំហាន)", "callback_data": f"pc_act:continue:{ckpt_id}"},
                {"text": "⏹ បញ្ឈប់ត្រឹមនេះ", "callback_data": f"pc_act:stop_ckpt:{ckpt_id}"},
            ]
        ]
    }
    msg_limit = (
        f"⏸️ <b>បានឈប់សម្រាកបណ្ដោះអាសន្ន (Auto-Checkpoint ជំហាន {effective_max_steps}/{effective_max_steps})</b>\n"
        "ការងារត្រូវបានរក្សាទុកស្ថានភាពរួចរាល់ — ចុចប៊ូតុងខាងក្រោមដើម្បីបន្ត ឬវាយ <code>/pc_continue</code>។"
    )
    send_telegram_photo(bot_token, target_chat, final_jpeg, caption=msg_limit, reply_markup=ckpt_markup)
    return "checkpoint", msg_limit


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Windows Desktop Vision Agent (/pc)")
    parser.add_argument("--dry-run", action="store_true", help="Plan and draw red target preview only (no clicks/keys)")
    parser.add_argument("--once", action="store_true", help="Poll once and exit (debug)")
    parser.add_argument("--no-tray", action="store_true", help="Run silently without System Tray icon")
    args = parser.parse_args(argv)

    setup_pc_agent_logging()
    load_local_env()

    ok_lock, lock_reason, lock_info = acquire_single_instance_lock()
    if not ok_lock:
        agent_log(f"[PC Agent] {lock_reason} — exiting duplicate instance.", "warning")
        return 0

    keep_awake = _parse_bool_env("PC_KEEP_AWAKE", default=True)
    if keep_awake:
        apply_keep_awake(True)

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
        agent_log("[ERROR] Missing BOT_BASE_URL or PC_AGENT_SECRET in pc_agent/.env", "error")
        apply_keep_awake(False)
        release_single_instance_lock(lock_info)
        return 1
    owner_chat_id = int(owner_id_str) if owner_id_str.lstrip("-").isdigit() else 0

    stop_event = threading.Event()
    local_state: Dict[str, Any] = {"paused": False, "auto_send_telegram": None}

    def _on_tray_toggle_pause() -> bool:
        local_state["paused"] = not bool(local_state["paused"])
        _send_heartbeat(base_url, dry_run=bool(args.dry_run), max_steps=max_steps, set_paused=local_state["paused"])
        agent_log(f"[PC Agent Tray] Pause toggled -> {local_state['paused']}")
        return bool(local_state["paused"])

    def _on_tray_exit() -> None:
        agent_log("[PC Agent Tray] Exit requested by user.")
        stop_event.set()

    tray = _tm.SystemTrayController(
        log_path=LOG_FILE_PATH,
        on_toggle_pause=_on_tray_toggle_pause,
        on_exit=_on_tray_exit,
        initial_paused=False,
        enabled=(not args.once and not args.no_tray),
    )
    tray_started = tray.start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda _s, _f: stop_event.set())
        except Exception:
            pass

    agent_log(
        f"[PC Agent] Started host={socket.gethostname()} dry_run={args.dry_run} tray={tray_started} "
        f"keep_awake={keep_awake} max_steps={max_steps} poll_idle={IDLE_POLL_INTERVAL_SEC}s poll_active={ACTIVE_POLL_INTERVAL_SEC}s"
    )
    agent_log(f"[PC Agent] Gemini { _da.describe_loaded_gemini_keys() }")

    last_hb_ts = 0.0
    last_task_activity_ts = 0.0

    try:
        while not stop_event.is_set():
            now = time.monotonic()
            if (now - last_hb_ts) >= HEARTBEAT_INTERVAL_SEC:
                hb_res = _send_heartbeat(base_url, dry_run=bool(args.dry_run), max_steps=max_steps)
                if isinstance(hb_res, dict) and "paused" in hb_res:
                    local_state["paused"] = bool(hb_res["paused"])
                if isinstance(hb_res, dict) and "auto_send_telegram" in hb_res:
                    local_state["auto_send_telegram"] = hb_res["auto_send_telegram"]
                tray.set_status("paused" if local_state["paused"] else "online", paused=local_state["paused"])
                last_hb_ts = now

            has_task = False
            try:
                if not local_state["paused"]:
                    code, poll_res = _api_request(base_url, "GET", "/api/pc/poll", timeout=8.0)
                    if code != 200:
                        agent_log(f"[PC Agent] Poll FAILED status={code} body={json.dumps(poll_res, ensure_ascii=False)[:200]}", "warning")
                    if code == 200 and isinstance(poll_res, dict):
                        if "auto_send_telegram" in poll_res and poll_res["auto_send_telegram"] is not None:
                            local_state["auto_send_telegram"] = bool(poll_res["auto_send_telegram"])
                        if poll_res.get("paused"):
                            local_state["paused"] = True
                            tray.set_status("paused", paused=True)
                        elif poll_res.get("task"):
                            has_task = True
                            last_task_activity_ts = time.time()
                            task_obj = poll_res["task"]
                            tid = str(task_obj.get("task_id") or "")
                            tray.set_status("working", paused=False)
                            try:
                                status, summary = run_single_task(
                                    task=task_obj,
                                    base_url=base_url,
                                    bot_token=bot_token,
                                    owner_chat_id=owner_chat_id,
                                    dry_run=bool(args.dry_run),
                                    max_steps=max_steps,
                                    auto_send_telegram=local_state["auto_send_telegram"],
                                )
                            except Exception as task_exc:
                                status, summary = "failed", f"{type(task_exc).__name__}: {str(task_exc)[:180]}"
                                agent_log(f"[PC Agent Task Error] {summary}", "error")
                                if owner_chat_id:
                                    send_telegram_text(bot_token, owner_chat_id, f"❌ <b>PC Agent Error:</b> {summary}")
                            if status != "checkpoint":
                                _api_request(base_url, "POST", "/api/pc/result", payload={"task_id": tid, "status": status, "summary": summary})
                            last_task_activity_ts = time.time()
                            last_hb_ts = 0.0  # Immediate idle state sync after completion
                            tray.set_status("paused" if local_state["paused"] else "online", paused=local_state["paused"])
            except Exception as loop_exc:
                agent_log(f"[PC Agent Poll Warning] {loop_exc}", "warning")

            if args.once:
                break
            sleep_sec = compute_next_poll_interval(has_task, last_task_activity_ts)
            stop_event.wait(timeout=sleep_sec)
    finally:
        tray.stop()
        if keep_awake:
            apply_keep_awake(False)
        release_single_instance_lock(lock_info)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

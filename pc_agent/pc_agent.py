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
from contextlib import nullcontext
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
from typing import Any, Callable, Dict, List, Optional, Tuple

AGENT_DIR = str(Path(__file__).resolve().parent)
if AGENT_DIR not in sys.path:
    sys.path.insert(0, AGENT_DIR)

import app_catalog as _ac  # noqa: E402
import desktop_agent as _da  # noqa: E402
import human_actions as _ha  # noqa: E402
import live_office as _lo  # noqa: E402
import live_voice_chat as _lvc  # noqa: E402
import office_bridge as _ob  # noqa: E402
import office_copilot_ui as _ocu  # noqa: E402
import pc_universal_controller as _puc  # noqa: E402
import text_composer_ui as _tcu  # noqa: E402
import tray_manager as _tm  # noqa: E402
import voice_listener as _vl  # noqa: E402
import voice_speaker as _vs  # noqa: E402
import voice_widget as _vw  # noqa: E402

# Shared execution lock preventing concurrent Mouse/Keyboard overlap between Telegram /pc and Local Voice
EXECUTION_LOCK = threading.Lock()


IDLE_POLL_INTERVAL_SEC: float = 1.5
ACTIVE_POLL_INTERVAL_SEC: float = 0.5
ACTIVE_WINDOW_AFTER_TASK_SEC: float = 90.0
HEARTBEAT_INTERVAL_SEC: float = 60.0
CONFIRM_WAIT_TIMEOUT_SEC: float = 60.0
DEFAULT_MAX_STEPS: int = 25
CONTINUATION_EXTRA_STEPS: int = 15

LOG_FILE_PATH: str = os.path.join(AGENT_DIR, "pc_agent.log")
CRASH_LOG_PATH: str = os.path.join(AGENT_DIR, "crash.log")
LOCK_FILE_PATH: str = os.path.join(AGENT_DIR, ".pc_agent.lock")
_MUTEX_NAME: str = "Global\\DARA_PC_Agent_SingleInstance"
_CRASH_FH: Any = None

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


def _sanitize_log_text(text: str) -> str:
    """Strips likely API keys/secrets from exception tracebacks before logging."""
    import re as _re
    s = str(text or "")
    s = _re.sub(r"(AIza[0-9A-Za-z\-_]{10,})", "AIza***", s)
    s = _re.sub(r"(AQ\.[0-9A-Za-z\-_\.]{10,})", "AQ.***", s)
    s = _re.sub(r"\b\d{6,12}:[A-Za-z0-9\-_]{20,}\b", "***BOT_TOKEN***", s)
    return s


def install_crash_handlers(crash_log_path: Optional[str] = None) -> bool:
    """Enables `faulthandler` -> `pc_agent/crash.log` plus `sys`/`threading` excepthooks."""
    global _CRASH_FH
    import faulthandler
    import traceback as _tb

    target = os.path.abspath(crash_log_path or CRASH_LOG_PATH)
    fh_ok = False
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        _CRASH_FH = open(target, "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_CRASH_FH, all_threads=True)
        fh_ok = True
    except Exception:
        fh_ok = False

    def _sys_hook(exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        tb_txt = "".join(_tb.format_exception(exc_type, exc_val, exc_tb, limit=12))
        agent_log(f"[UnhandledException] {_sanitize_log_text(tb_txt)}", "error")

    def _thread_hook(args: Any) -> None:
        tname = getattr(getattr(args, "thread", None), "name", "unknown")
        tb_txt = "".join(_tb.format_exception(args.exc_type, args.exc_value, args.exc_traceback, limit=12))
        agent_log(f"[UnhandledThreadException thread={tname}] {_sanitize_log_text(tb_txt)}", "error")

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook
    return fh_ok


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
        resp.encoding = "utf-8"
    except Exception:
        pass
    try:
        raw_body = getattr(resp, "content", None)
        if isinstance(raw_body, (bytes, bytearray)) and raw_body:
            data = json.loads(raw_body.decode("utf-8", errors="replace"))
        else:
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
    include_apps: bool = True,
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
        if include_apps and current_step == 0:
            try:
                apps_sum = _ac.get_installed_apps_summary(max_apps=150)
                if apps_sum:
                    hb_payload["installed_apps_summary"] = apps_sum
            except Exception:
                pass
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
    confirm_fn: Optional[Callable[[str, str, bytes], bool]] = None,
    notify_text_fn: Optional[Callable[[str], None]] = None,
    notify_photo_fn: Optional[Callable[[bytes, str], None]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    acquire_exec_lock: bool = True,
) -> Tuple[str, str]:
    """Executes quick action, Fast-Path direct Office generator, or multi-step desktop vision task."""
    ctx = EXECUTION_LOCK if acquire_exec_lock else nullcontext()
    with ctx:
        return _run_single_task_locked(
            task=task,
            base_url=base_url,
            bot_token=bot_token,
            owner_chat_id=owner_chat_id,
            dry_run=dry_run,
            max_steps=max_steps,
            auto_send_telegram=auto_send_telegram,
            confirm_fn=confirm_fn,
            notify_text_fn=notify_text_fn,
            notify_photo_fn=notify_photo_fn,
            progress_fn=progress_fn,
            abort_check_fn=abort_check_fn,
        )


def _run_single_task_locked(
    task: Dict[str, Any],
    base_url: str,
    bot_token: str,
    owner_chat_id: int,
    dry_run: bool = False,
    max_steps: int = DEFAULT_MAX_STEPS,
    auto_send_telegram: Optional[bool] = None,
    confirm_fn: Optional[Callable[[str, str, bytes], bool]] = None,
    notify_text_fn: Optional[Callable[[str], None]] = None,
    notify_photo_fn: Optional[Callable[[bytes, str], None]] = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
) -> Tuple[str, str]:
    """Inner serialized task runner guarded by `EXECUTION_LOCK`."""
    task_id = str(task.get("task_id") or "")
    goal = str(task.get("goal") or task.get("heard_text") or "").strip()
    intent_type = str(task.get("intent_type") or "desktop_task")
    quick_action = str(task.get("quick_action") or "").strip()
    quick_params = task.get("quick_params") if isinstance(task.get("quick_params"), dict) else {}
    if quick_action or intent_type in ("quick_action", "clarify", "chat", "live_chat"):
        try:
            _norm_task = _da.normalize_voice_app_intent(
                transcript=str(task.get("heard_text") or goal),
                goal=goal,
                intent=intent_type,
                quick_action=quick_action,
                quick_params=quick_params,
            )
            intent_type = str(_norm_task.get("intent") or intent_type)
            goal = str(_norm_task.get("goal") or goal)
            quick_action = str(_norm_task.get("quick_action") or quick_action)
            quick_params = _norm_task.get("quick_params") if isinstance(_norm_task.get("quick_params"), dict) else quick_params
        except Exception:
            pass
    target_chat = int(task.get("chat_id") or owner_chat_id)
    is_local_voice = str(task.get("source") or "") == "local_voice"
    exec_mode = _ha.get_execution_mode(explicit_mode=task.get("execution_mode"), goal_text=goal)

    def _emit_text(msg: str) -> None:
        if notify_text_fn is not None:
            try:
                notify_text_fn(msg)
            except Exception:
                pass
        elif not is_local_voice:
            send_telegram_text(bot_token, target_chat, msg)

    def _emit_photo(jpeg: bytes, caption: str) -> None:
        if notify_photo_fn is not None:
            try:
                notify_photo_fn(jpeg, caption)
            except Exception:
                pass
        elif not is_local_voice:
            send_telegram_photo(bot_token, target_chat, jpeg, caption=caption)

    def _emit_progress(msg: str) -> None:
        if progress_fn is not None:
            try:
                progress_fn(msg)
            except Exception:
                pass

    def _is_aborted() -> bool:
        if abort_check_fn is not None:
            try:
                return bool(abort_check_fn())
            except Exception:
                return False
        if is_local_voice:
            return False
        return _check_abort(base_url, task_id)

    allowed_dirs = _da.get_allowed_dirs()
    apps_allow = _da.load_apps_allowlist()

    # Fast path for single quick actions (/pc_screen, volume, system_info, open_app, open_url)
    if intent_type == "quick_action" and quick_action:
        if quick_action == "screenshot":
            jpeg, sw, sh = _da.capture_screen_jpeg()
            _emit_photo(jpeg, f"📸 អេក្រង់បច្ចុប្បន្ន ({sw}x{sh})")
            _da.append_audit_log({"task_id": task_id, "step": 1, "action": "screenshot", "dry_run": dry_run, "status": "done"})
            return "done", "បានថតអេក្រង់រួចរាល់" if is_local_voice else "បានផ្ញើរូបថតអេក្រង់រួចរាល់"

        safety, reason = _da.evaluate_action_safety(
            quick_action,
            quick_params,
            step_plan={"risky": False},
            active_window_title=_da.get_active_window_title(),
            allowed_dirs=allowed_dirs,
            auto_send_telegram=auto_send_telegram,
        )
        if safety == "block":
            _emit_text(f"⛔ បានរារាំងសកម្មភាព៖ {reason}")
            return "failed", reason

        if safety == "confirm":
            if confirm_fn is not None:
                approved = bool(confirm_fn(quick_action, reason or quick_action, b""))
            elif not is_local_voice:
                preview_q = _da.capture_screen_jpeg()[0]
                approved = _request_and_wait_confirmation(
                    base_url=base_url,
                    bot_token=bot_token,
                    chat_id=target_chat,
                    task_id=task_id,
                    action=quick_action,
                    reason=reason or quick_action,
                    annotated_jpeg=preview_q,
                )
            else:
                approved = False
            if not approved:
                return "aborted", "ម្ចាស់ម៉ាស៊ីនមិនបានអនុញ្ញាត (ឬផុតកំណត់ 60s)"

        sw, sh = _da.get_screen_size()
        res = _da.execute_desktop_action(
            quick_action,
            quick_params,
            screen_w=sw,
            screen_h=sh,
            dry_run=dry_run,
            allowed_dirs=allowed_dirs,
            apps_allowlist=apps_allow,
            execution_mode=exec_mode,
            abort_check_fn=_is_aborted,
        )
        _da.append_audit_log({"task_id": task_id, "step": 1, "action": quick_action, "dry_run": dry_run, "result": res.get("result")})
        if res.get("aborted"):
            return "aborted", str(res.get("result") or "បានបញ្ឈប់ការងារ")
        _emit_text(f"✅ {res.get('result', 'រួចរាល់')}")
        return ("done" if res.get("ok") else "failed"), str(res.get("result") or "")

    cont_ctx = task.get("continuation_context") if isinstance(task.get("continuation_context"), dict) else {}
    perf_meta = task.get("_perf") if isinstance(task.get("_perf"), dict) else {}
    perf_meta.setdefault("route", "fast" if exec_mode == "fast" else "gui")
    perf_meta.setdefault("fallback_used", False)

    # Office Execution: Live Human-Step GUI (`live_office.py` + `human_actions.py`) when `exec_mode == "human"`;
    # `office_tools.py` Fast-Path ONLY when `exec_mode == "fast"` (or remote Telegram `/pc` without human override).
    fast_kind = "" if (dry_run or cont_ctx) else _da.detect_fast_office_intent(goal)
    if fast_kind:
        use_live_human_office = (is_local_voice or str(task.get("execution_mode") or "").lower() == "human") and exec_mode == "human"
        if use_live_human_office:
            _emit_progress(f"កំពុងបើក និងវាយ ({fast_kind.upper()}) តាមជំហានដូចមនុស្ស...")
            live_res = _lo.execute_live_office_task(
                goal=goal,
                kind=fast_kind,
                allowed_dirs=allowed_dirs,
                abort_check_fn=_is_aborted,
                progress_fn=_emit_progress,
            )
            if isinstance(live_res.get("perf"), dict):
                perf_meta.update(live_res["perf"])
            _da.append_audit_log({
                "task_id": task_id,
                "step": 1,
                "action": f"live_{fast_kind}",
                "mode": "human",
                "route": perf_meta.get("route", "gui"),
                "fallback_used": bool(perf_meta.get("fallback_used", False)),
                "ok": bool(live_res.get("ok")),
                "aborted": bool(live_res.get("aborted")),
            })
            if live_res.get("aborted"):
                return "aborted", str(live_res.get("result") or "បានបញ្ឈប់ការងារ")
            if live_res.get("ok"):
                win_now = _da.get_active_window_title()
                _da.save_session_state({
                    "last_task_id": task_id,
                    "last_goal": goal,
                    "last_steps_summary": [f"Human Live Office ({fast_kind})"],
                    "last_created_files": [],
                    "last_active_app": win_now,
                    "last_status": "done",
                })
                if not is_local_voice:
                    final_jpeg, _, _ = _da.capture_screen_jpeg()
                    _emit_photo(final_jpeg, f"✅ <b>រួចរាល់!</b>\n{live_res.get('result', '')}")
                return "done", str(live_res.get("result") or "")
            # Strict Human Mode: NEVER silent fallback to office_tools.py bulk generation!
            err_live = str(live_res.get("result") or f"មិនអាចដំណើរការ {fast_kind} លើអេក្រង់បានទេ")
            agent_log(f"[PC Agent LiveOffice Failed] kind={fast_kind} mode=human err={err_live}", "warning")
            _emit_text(f"⚠️ {err_live}")
            return "failed", err_live

        perf_meta["route"] = "fast"
        _emit_progress(f"កំពុងបង្កើត ({fast_kind.upper()}) ដោយផ្ទាល់...")
        _emit_text(f"⚡ <b>កំពុងបង្កើត ({fast_kind.upper()}) ដោយផ្ទាល់...</b>\n• គោលដៅ៖ {goal[:220]}")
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
            _emit_photo(final_jpeg, f"✅ <b>រួចរាល់!</b>\n{fast_res.get('result', '')}{fname_badge}")
            return "done", str(fast_res.get("result") or "")
        agent_log(f"[PC Agent Fast-Path Fallback] kind={fast_kind} err={fast_res.get('result')}", "warning")

    # Skip unnecessary Vision screenshot round-trips for clear Chrome / Notepad commands
    direct_route = None if (dry_run or cont_ctx) else _da.detect_direct_non_vision_route(goal)
    if isinstance(direct_route, dict):
        r_kind = direct_route.get("route")
        r_target = direct_route.get("target") or ""
        t_dir0 = time.monotonic()
        if r_kind == "chrome_open" and r_target:
            perf_meta["route"] = "gui"
            sw, sh = _da.get_screen_size()
            res_ch = _da.execute_desktop_action(
                "chrome_open",
                {"url_or_search": r_target},
                screen_w=sw,
                screen_h=sh,
                dry_run=False,
                allowed_dirs=allowed_dirs,
                apps_allowlist=apps_allow,
                execution_mode=exec_mode,
                abort_check_fn=_is_aborted,
            )
            perf_meta.setdefault("first_action_ms", int(round((time.monotonic() - t_dir0) * 1000)))
            _da.append_audit_log({"task_id": task_id, "step": 1, "action": "chrome_open_direct", "ok": bool(res_ch.get("ok"))})
            if res_ch.get("aborted"):
                return "aborted", str(res_ch.get("result") or "បានបញ្ឈប់ការងារ")
            return ("done" if res_ch.get("ok") else "failed"), str(res_ch.get("result") or "")
        if r_kind == "notepad_write" and r_target:
            res_np = _lo.execute_live_notepad_task(
                r_target,
                abort_check_fn=_is_aborted,
                progress_fn=_emit_progress,
            )
            if isinstance(res_np.get("perf"), dict):
                perf_meta.update(res_np["perf"])
            _da.append_audit_log({"task_id": task_id, "step": 1, "action": "notepad_write_direct", "ok": bool(res_np.get("ok"))})
            if res_np.get("aborted"):
                return "aborted", str(res_np.get("result") or "បានបញ្ឈប់ការងារ")
            return ("done" if res_np.get("ok") else "failed"), str(res_np.get("result") or "")

    perf_meta["route"] = "vision" if exec_mode == "human" else perf_meta.get("route", "fast")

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
    _emit_progress(f"កំពុងចាប់ផ្ដើម៖ {goal[:120]}")
    _emit_text(f"🤖 ចាប់ផ្ដើមការងារ៖ <b>{goal}</b> ({'🧪 DRY-RUN' if dry_run else '🖥️ LIVE'} • {effective_max_steps} ជំហាន)")

    last_jpeg = b""
    last_win_title = ""
    for step_idx in range(1, effective_max_steps + 1):
        if _is_aborted():
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": "abort", "status": "aborted"})
            _da.save_session_state({
                "last_task_id": task_id,
                "last_goal": goal,
                "last_steps_summary": steps_summary,
                "last_created_files": created_files,
                "last_active_app": last_win_title,
                "last_status": "aborted",
            })
            _emit_text("🛑 បានបញ្ឈប់ការងារភ្លាមៗ!")
            return "aborted", "បានបញ្ឈប់ការងារ"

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
            _emit_photo(jpeg, f"⚠️ Gemini Vision កំហុស៖ {err_plan[:300]}")
            return "failed", err_plan

        action = str(plan.get("action") or "").strip().lower()
        params = plan.get("params") if isinstance(plan.get("params"), dict) else {}
        summary_kh = str(plan.get("summary_khmer") or action).strip()

        _emit_progress(f"ជំហាន {step_idx}/{effective_max_steps}៖ {summary_kh[:140]}")
        if not is_local_voice:
            _send_heartbeat(base_url, dry_run=dry_run, active_task_id=task_id, current_step=step_idx, max_steps=effective_max_steps, step_summary=summary_kh)
            if step_idx in (1, 4, 8, 12, 16, 20, 24) or action in ("create_word_doc", "append_word_doc", "create_excel_workbook", "update_excel_workbook", "create_powerpoint_deck", "append_powerpoint_slides", "telegram_prepare_message"):
                _emit_text(f"⏳ <b>ជំហាន {step_idx}/{effective_max_steps}៖</b> {summary_kh[:180]}")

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
            _emit_photo(jpeg, msg)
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
            _emit_photo(jpeg, f"⛔ បានរារាំងជំហានគ្រោះថ្នាក់៖ {reason}")
            return "failed", reason

        tx = params.get("x", params.get("x1", 500))
        ty = params.get("y", params.get("y1", 500))
        preview_img = _da.draw_target_reticle(jpeg, tx, ty, label=action) if ("x" in params or "x1" in params or safety == "confirm") else jpeg

        if dry_run:
            _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": action, "params": params, "dry_run": True})
            _emit_photo(
                preview_img,
                (
                    f"🧪 <b>DRY-RUN Preview (ជំហាន {step_idx})</b>\n"
                    f"• សកម្មភាព៖ <code>{action}</code> ({summary_kh})\n"
                    f"• Safety: <code>{safety}</code> {reason}"
                ),
            )
            return "done", f"[DRY-RUN] {summary_kh}"

        if safety == "confirm":
            if confirm_fn is not None:
                approved = bool(confirm_fn(action, reason or summary_kh, preview_img))
            elif not is_local_voice:
                approved = _request_and_wait_confirmation(
                    base_url=base_url,
                    bot_token=bot_token,
                    chat_id=target_chat,
                    task_id=task_id,
                    action=action,
                    reason=reason or summary_kh,
                    annotated_jpeg=preview_img,
                )
            else:
                approved = False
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
            execution_mode=exec_mode,
            abort_check_fn=_is_aborted,
        )
        _da.append_audit_log({"task_id": task_id, "step": step_idx, "action": action, "params": params, "result": exec_res.get("result")})
        if exec_res.get("aborted"):
            return "aborted", str(exec_res.get("result") or "បានបញ្ឈប់ការងារ")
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
            _emit_photo(final_jpeg, f"✅ <b>រួចរាល់!</b>\n{exec_res.get('result', '')}{files_note}")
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
            _emit_photo(final_jpeg, f"🆘 <b>ត្រូវការជំនួយ៖</b>\n{exec_res.get('result', '')}")
            return "need_help", str(exec_res.get("result") or "")
        try:
            _ha.interruptible_sleep(_ha.get_step_delay() if exec_mode == "human" else 0.15, abort_check_fn=_is_aborted)
        except InterruptedError:
            return "aborted", "បានបញ្ឈប់ការងារ"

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
    if is_local_voice:
        msg_local = (
            f"⏸️ បានឈប់សម្រាកបណ្ដោះអាសន្ន (ជំហាន {effective_max_steps}/{effective_max_steps}) — "
            "និយាយ «បន្តធ្វើទៀត» ដើម្បីបន្ត ១៥ ជំហានបន្ថែម!"
        )
        _emit_text(msg_local)
        return "checkpoint", msg_local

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


class LocalVoiceOrchestrator:
    """
    Coordinates the Direct On-Screen Voice Assistant:
      - Floating `tkinter` VoiceOverlayWidget
      - Global Hotkey (`F9` / `PC_VOICE_HOTKEY`)
      - Mic capture with Auto-Silence Stop (`1.2s-1.5s`)
      - Optional Hands-Free RMS wake-word monitor (`PC_VOICE_HANDS_FREE`)
      - Direct Gemini Audio-to-Action JSON (Zero Vercel Roundtrip)
      - Shared `EXECUTION_LOCK` preventing mouse/keyboard overlap with Telegram `/pc`
    """

    def __init__(
        self,
        base_url: str,
        bot_token: str,
        owner_chat_id: int,
        stop_event: threading.Event,
        local_state: Dict[str, Any],
        dry_run: bool = False,
        max_steps: int = DEFAULT_MAX_STEPS,
        enable_widget: Optional[bool] = None,
        enable_hotkey: bool = True,
        recorder: Optional[_vl.LocalMicrophoneRecorder] = None,
        on_open_text_command: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.base_url = base_url
        self.bot_token = bot_token
        self.owner_chat_id = int(owner_chat_id)
        self.stop_event = stop_event
        self.local_state = local_state
        self.dry_run = bool(dry_run)
        self.max_steps = int(max_steps)

        self._widget_enabled = _parse_bool_env("PC_VOICE_WIDGET", default=True) if enable_widget is None else bool(enable_widget)
        self._hotkey_spec = (os.environ.get("PC_VOICE_HOTKEY") or "F9").strip() or "F9"
        self._hands_free_on = _parse_bool_env("PC_VOICE_HANDS_FREE", default=False)
        self._wake_phrases = _vl.parse_wake_phrases()
        self._sounds_on = _parse_bool_env("PC_VOICE_SOUNDS", default=True)
        self._live_chat_mode = _parse_bool_env("PC_LIVE_CHAT_MODE", default=False)
        self._execution_mode = _ha.get_execution_mode()
        self._direct_action_default = _parse_bool_env("PC_DIRECT_ACTION_DEFAULT", default=True)

        self._state_lock = threading.Lock()
        self._listening = False
        self._working = False
        self._tts_speaking = False
        self._manual_stop_event = threading.Event()
        self._cancel_listen_event = threading.Event()
        self._task_abort_event = threading.Event()

        self._tray: Optional[_tm.SystemTrayController] = None
        self.recorder = recorder or _vl.LocalMicrophoneRecorder()
        self.speaker = _vs.VoiceSpeaker(on_error=self._on_tts_error)
        self._tts_on = bool(self.speaker.enabled)
        self.widget = _vw.VoiceOverlayWidget(
            on_toggle_listen=self.toggle_listen,
            on_stop_task=self.stop_current,
            on_toggle_hands_free=self.toggle_hands_free,
            initial_hands_free=self._hands_free_on,
            hotkey_label=self._hotkey_spec,
            enabled=self._widget_enabled,
            on_toggle_live=self.toggle_live_chat,
            on_toggle_mode=self.toggle_execution_mode,
            on_toggle_tts=self.toggle_tts,
            initial_live_active=False,
            initial_exec_mode=self._execution_mode,
            initial_tts_enabled=self._tts_on,
            on_open_text_command=on_open_text_command,
        )
        self.live_chat = _lvc.LiveVoiceChatSession(
            recorder=self.recorder,
            speaker=self.speaker,
            widget=self.widget,
            execute_task_fn=self._execute_voice_task,
            stop_event=self.stop_event,
            on_log=agent_log,
            on_state_change=self._on_live_state_change,
            on_abort_active_task=lambda: self._task_abort_event.set(),
            sounds_enabled=self._sounds_on,
        )
        self.hands_free = _vl.HandsFreeMonitor(
            on_utterance=self._on_hands_free_utterance,
            is_busy_fn=self.is_busy,
            on_mic_error=self._on_mic_error,
        )
        self.hotkey = _vl.GlobalHotkeyManager(
            hotkey_spec=self._hotkey_spec,
            on_trigger=self.on_hotkey_pressed,
        ) if enable_hotkey else None

    def bind_tray(self, tray: Optional[_tm.SystemTrayController]) -> None:
        self._tray = tray

    def is_busy(self) -> bool:
        return bool(
            self._listening
            or self._working
            or self._tts_speaking
            or self.speaker.is_speaking
            or self.live_chat.active
            or EXECUTION_LOCK.locked()
        )

    def start(self) -> Dict[str, Any]:
        w_ok = False
        hk_ok = False
        hk_info = ""
        try:
            w_ok = self.widget.start()
        except Exception as exc:
            agent_log(f"[PC Voice Widget Warning] {exc}", "warning")
        if self.hotkey is not None:
            try:
                hk_ok, hk_info = self.hotkey.start()
                if not hk_ok:
                    agent_log(f"[PC Voice Hotkey Warning] {hk_info}", "warning")
            except Exception as exc:
                agent_log(f"[PC Voice Hotkey Warning] {exc}", "warning")
        if self._hands_free_on:
            self.hands_free.set_enabled(True)
        return {"widget": w_ok, "hotkey": hk_ok, "hotkey_spec": hk_info or self._hotkey_spec, "hands_free": self._hands_free_on}

    def stop(self) -> None:
        self._cancel_listen_event.set()
        self._manual_stop_event.set()
        self._task_abort_event.set()
        try:
            self.live_chat.stop("បានបិទ")
        except Exception:
            pass
        try:
            self.speaker.stop_speaking()
        except Exception:
            pass
        try:
            self.hands_free.stop()
        except Exception:
            pass
        if self.hotkey is not None:
            try:
                self.hotkey.stop()
            except Exception:
                pass
        try:
            self.widget.stop()
        except Exception:
            pass

    def _on_tts_error(self, err_kh: str) -> None:
        agent_log(f"[PC Voice TTS Warning] {err_kh}", "warning")
        self.widget.set_status("muted", err_kh, auto_hide=True)

    def _on_live_state_change(self, active: bool) -> None:
        if self._tray is not None:
            self._tray.set_status("working" if active else ("paused" if self.local_state.get("paused") else "online"))

    def toggle_live_chat(self) -> bool:
        if not self.widget.visible and self.widget.active:
            self.widget.show()
        if not self.live_chat.active and (self._listening or self._working):
            self.stop_current()
        res = self.live_chat.toggle()
        self._live_chat_mode = bool(res)
        if self._tray is not None:
            self._tray.set_live_state(res)
        agent_log(f"[PC LiveChat] Active -> {res}")
        return res

    def toggle_execution_mode(self) -> str:
        mode = "fast" if self._execution_mode == "human" else "human"
        self._execution_mode = mode
        self.live_chat.execution_mode = mode
        self.widget.set_execution_mode(mode)
        lbl = "🚶 Human Live Mode" if mode == "human" else "⚡ Fast Mode"
        self.widget.set_status("ready", lbl, auto_hide=True)
        agent_log(f"[PC Voice Mode] -> {mode}")
        return mode

    def toggle_tts(self) -> bool:
        on = self.speaker.toggle_enabled()
        self._tts_on = bool(on)
        self.widget.set_tts_enabled(on)
        if self._tray is not None:
            self._tray.set_tts_state(on)
        self.widget.set_status("ready", "🔊 បើកសំឡេង AI" if on else "🔇 បិទសំឡេង AI", auto_hide=True)
        agent_log(f"[PC Voice TTS] -> {on}")
        return on

    def _execute_voice_task(
        self,
        task_obj: Dict[str, Any],
        progress_cb: Optional[Callable[[str], None]] = None,
    ) -> Tuple[str, str]:
        self._task_abort_event.clear()
        if EXECUTION_LOCK.locked():
            self.widget.set_status("working", "🟡 កំពុងរង់ចាំការងារមុនចប់...", auto_hide=False)
        return run_single_task(
            task=task_obj,
            base_url=self.base_url,
            bot_token=self.bot_token,
            owner_chat_id=self.owner_chat_id,
            dry_run=self.dry_run,
            max_steps=self.max_steps,
            auto_send_telegram=self.local_state.get("auto_send_telegram"),
            confirm_fn=self._on_local_confirm,
            notify_text_fn=(lambda txt: progress_cb(txt)) if progress_cb else None,
            notify_photo_fn=(lambda _jpg, cap: progress_cb(cap)) if progress_cb else None,
            progress_fn=progress_cb,
            abort_check_fn=lambda: self._task_abort_event.is_set() or self.stop_event.is_set(),
            acquire_exec_lock=True,
        )

    def toggle_widget_visibility(self) -> bool:
        vis = self.widget.toggle_visible()
        agent_log(f"[PC Voice] Widget visibility -> {vis}")
        return vis

    def toggle_hands_free(self) -> bool:
        self._hands_free_on = not self._hands_free_on
        self.hands_free.set_enabled(self._hands_free_on)
        self.widget.set_hands_free(self._hands_free_on)
        if self._tray is not None:
            self._tray.set_hands_free_state(self._hands_free_on)
        state_lbl = "បើក Auto (Hands-Free)" if self._hands_free_on else "បិទ Auto (Hands-Free)"
        self.widget.set_status("ready", state_lbl, auto_hide=True)
        agent_log(f"[PC Voice] Hands-Free toggled -> {self._hands_free_on}")
        return self._hands_free_on

    def on_hotkey_pressed(self) -> None:
        if not self.widget.visible and self.widget.active:
            self.widget.show()
        if self._live_chat_mode or self.live_chat.active:
            if not self.live_chat.active:
                self.live_chat.start()
            else:
                self.live_chat.barge_in_or_stop_capture()
            return
        self.toggle_listen()

    def stop_current(self) -> None:
        was_active = bool(
            self._listening or self._working or self.live_chat.active or self.speaker.is_speaking or EXECUTION_LOCK.locked()
        )
        self._cancel_listen_event.set()
        self._manual_stop_event.set()
        self._task_abort_event.set()
        self.speaker.stop_speaking()
        if self.live_chat.active:
            self.live_chat.stop("⏹ បានបញ្ឈប់ Live Chat & ការងារ")
        if was_active:
            _vl.play_sound_chime("stop", enabled=self._sounds_on)
            self.widget.set_status("muted", "⏹ បានបញ្ឈប់ការងារភ្លាមៗ", auto_hide=True)
            agent_log("[PC Voice] Stop requested by user.")
        else:
            self.widget.set_status("ready", "", auto_hide=True)

    def toggle_listen(self) -> None:
        if self.live_chat.active:
            self.live_chat.barge_in_or_stop_capture()
            return
        if self.speaker.is_speaking:
            self.speaker.stop_speaking()
        with self._state_lock:
            if self._listening:
                # Second press while listening: stop capture & analyze immediately if spoken
                self._manual_stop_event.set()
                return
            if self._working:
                self.widget.set_status("working", "⏳ កំពុងដំណើរការការងារ... ចុច ⏹ ដើម្បីបញ្ឈប់", auto_hide=False)
                return
            self._listening = True
            self._manual_stop_event.clear()
            self._cancel_listen_event.clear()

        if not self.widget.visible and self.widget.active:
            self.widget.show()

        threading.Thread(target=self._capture_and_run, name="dara_voice_capture", daemon=True).start()

    def _on_mic_error(self, err_kh: str) -> None:
        _vl.play_sound_chime("error", enabled=self._sounds_on)
        self.widget.set_status("muted", err_kh or "⚠️ មីក្រូហ្វូនមានបញ្ហា", auto_hide=True)
        if self._tray is not None:
            self._tray.set_hands_free_state(False)
        self.widget.set_hands_free(False)
        agent_log(f"[PC Voice Mic Error] {err_kh}", "warning")

    def _capture_and_run(self) -> None:
        try:
            self.widget.set_status("listening", f"🔴 សូមនិយាយ... ({self._hotkey_spec} ដើម្បីបញ្ឈប់)", auto_hide=False)
            _vl.play_sound_chime("start", enabled=self._sounds_on, async_play=False)
            ok, wav_bytes, reason, err_kh = self.recorder.record_until_silence(
                manual_stop_event=self._manual_stop_event,
                cancel_event=self._cancel_listen_event,
            )
        finally:
            with self._state_lock:
                self._listening = False
            self.hands_free.trigger_cooldown()

        if not ok:
            if reason == "cancelled":
                self.widget.set_status("ready", "បានបោះបង់ការស្ដាប់", auto_hide=True)
                return
            self._on_mic_error(err_kh)
            return

        if not wav_bytes or reason == "no_speech":
            self.widget.set_status("ready", "មិនឮសំឡេងនិយាយទេ", auto_hide=True)
            return

        self.process_wav_command(wav_bytes, from_hands_free=False)

    def _on_hands_free_utterance(self, wav_bytes: bytes) -> None:
        if self.is_busy() or not self._hands_free_on:
            return
        threading.Thread(
            target=self.process_wav_command,
            args=(wav_bytes, True),
            name="dara_hf_utterance",
            daemon=True,
        ).start()

    def _on_local_confirm(self, action: str, reason: str, _preview: bytes = b"") -> bool:
        if not self.widget.active:
            agent_log(f"[PC Voice Confirm Denied] Headless mode cannot prompt for {action}", "warning")
            return False
        if not self.widget.visible:
            self.widget.show()
        return self.widget.request_confirmation(
            action=action,
            reason=reason,
            timeout_sec=CONFIRM_WAIT_TIMEOUT_SEC,
            abort_check=lambda: self._task_abort_event.is_set() or self.stop_event.is_set(),
        )

    def process_wav_command(
        self,
        wav_bytes: bytes,
        from_hands_free: bool = False,
        session_state: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, str]:
        with self._state_lock:
            if self._working:
                return "busy", "កំពុងរវល់"
            self._working = True

        try:
            t_cmd0 = time.monotonic()
            if not from_hands_free:
                self.widget.set_status("working", "🟡 កំពុងវិភាគសំឡេង...", auto_hide=False)

            # Trim dead leading/trailing silence before uploading WAV (cuts payload & STT latency!)
            trimmed_wav = _vl.trim_wav_silence(wav_bytes)
            sess = session_state if session_state is not None else _da.load_session_state()

            # FAST-PATH: Single-Pass Audio-to-Action when an Office window is actively open (1 Gemini call!)
            if not from_hands_free and not self.dry_run:
                t_com0 = time.monotonic()
                office_ctx: Dict[str, Any] = {"ok": False}
                try:
                    tracker = _ob.OfficeWindowTracker()
                    win_info = tracker.poll()
                    fg_kind = str(win_info.get("kind") or "")
                    if fg_kind in ("word", "excel", "powerpoint") and win_info.get("focused"):
                        office_ctx = _ob.read_office_context(fg_kind)
                except Exception:
                    office_ctx = {"ok": False}
                com_ms_sp = int(round((time.monotonic() - t_com0) * 1000))
                if office_ctx.get("ok"):
                    t_sp0 = time.monotonic()
                    ok_sp, sp_res, _sp_err = _da.parse_audio_and_plan_office_single_pass(
                        trimmed_wav,
                        office_context=office_ctx,
                        session_state=sess,
                    )
                    sp_ms = int(round((time.monotonic() - t_sp0) * 1000))
                    if ok_sp and isinstance(sp_res, dict):
                        sp_intent = str(sp_res.get("intent_type") or "").strip().lower()
                        sp_action = str(sp_res.get("action") or "answer").strip().lower()
                        sp_tr = str(sp_res.get("transcript_kh") or "").strip()
                        sp_reply = str(sp_res.get("reply_kh") or "").strip()
                        sp_model = str(sp_res.get("model") or _da.get_last_used_model() or "")
                        sp_kind = str(office_ctx.get("kind") or "word")
                        if sp_intent == "stop":
                            self._task_abort_event.set()
                            _vl.play_sound_chime("stop", enabled=self._sounds_on)
                            self.widget.set_chat_subtitle("muted", user_text=sp_tr, ai_text="⏹ បានបញ្ឈប់តាមសំឡេង", auto_hide=True)
                            return "aborted", "stopped"
                        if sp_intent == "noise":
                            self.widget.set_status("ready", "ស្ដាប់មិនច្បាស់ — សូមសាកម្ដងទៀត", auto_hide=True)
                            return "ignored", "noise"
                        if sp_intent == "answer" or sp_action == "answer":
                            if sp_intent != "fallback_gui":
                                tot_ms = int(round((time.monotonic() - t_cmd0) * 1000))
                                agent_log(
                                    f"[Perf] trigger=voice app={sp_kind} mode=edit speed={self._execution_mode} "
                                    f"model={sp_model} stt_ms=0 plan_ms={sp_ms} com_ms={com_ms_sp} exec_ms=0 total_ms={tot_ms} calls=1 ok=true"
                                )
                                _vl.play_sound_chime("done", enabled=self._sounds_on)
                                self.widget.set_chat_subtitle("ready", user_text=sp_tr, ai_text=f"✅ {sp_reply[:190] or 'រួចរាល់'}", auto_hide=True)
                                return "done", sp_reply or "រួចរាល់"
                        elif sp_intent == "office_edit" and sp_action in _ob.ALLOWED_ACTIONS:
                            allowed, guard_confirm, guard_reason = _ob.check_action_safety(sp_action, sp_res.get("params") or {}, context=office_ctx)
                            if allowed:
                                need_cfm = bool(sp_res.get("needs_confirm")) or guard_confirm
                                if need_cfm:
                                    cfm_txt = guard_reason or str(sp_res.get("confirm_summary_kh") or sp_reply or "យល់ព្រមអនុវត្ត?")
                                    if not self._on_local_confirm(sp_action, cfm_txt):
                                        self.widget.set_chat_subtitle("ready", user_text=sp_tr, ai_text="✋ បានបោះបង់", auto_hide=True)
                                        return "aborted", "cancelled"
                                self._task_abort_event.clear()
                                self.widget.set_chat_subtitle("working", user_text=sp_tr, ai_text=f"⌨️ កំពុងអនុវត្តក្នុង {office_ctx.get('doc_name') or sp_kind}...", auto_hide=False)
                                t_ex0 = time.monotonic()
                                if EXECUTION_LOCK.acquire(timeout=1.5):
                                    try:
                                        exec_r = _ob.execute_office_action(
                                            kind=sp_kind,
                                            action=sp_action,
                                            params=sp_res.get("params") or {},
                                            mode=self._execution_mode,
                                            stop_event=self._task_abort_event,
                                            doc_name=str(office_ctx.get("doc_name") or ""),
                                        )
                                    finally:
                                        EXECUTION_LOCK.release()
                                    ex_ms = int(round((time.monotonic() - t_ex0) * 1000))
                                    tot_ms = int(round((time.monotonic() - t_cmd0) * 1000))
                                    ok_ex = bool(exec_r.get("ok"))
                                    agent_log(
                                        f"[Perf] trigger=voice app={sp_kind} mode=edit speed={self._execution_mode} "
                                        f"model={sp_model} stt_ms=0 plan_ms={sp_ms} com_ms={com_ms_sp} exec_ms={ex_ms} "
                                        f"total_ms={tot_ms} calls=1 ok={str(ok_ex).lower()}"
                                    )
                                    print(
                                        f"[Perf] trigger=voice app={sp_kind} mode=edit speed={self._execution_mode} "
                                        f"model={sp_model} stt_ms=0 plan_ms={sp_ms} com_ms={com_ms_sp} exec_ms={ex_ms} "
                                        f"total_ms={tot_ms} calls=1 ok={str(ok_ex).lower()}",
                                        flush=True,
                                    )
                                    if ok_ex:
                                        done_msg = sp_reply or str(exec_r.get("summary") or "រួចរាល់")
                                        _vl.play_sound_chime("done", enabled=self._sounds_on)
                                        self.widget.set_chat_subtitle("ready", user_text=sp_tr, ai_text=f"✅ {done_msg[:190]}", auto_hide=True)
                                        return "done", done_msg
                                    err_ex = str(exec_r.get("error") or "Office edit failed")
                                    _vl.play_sound_chime("error", enabled=self._sounds_on)
                                    self.widget.set_chat_subtitle("ready", user_text=sp_tr, ai_text=f"⚠️ {err_ex[:180]}", auto_hide=True)
                                    return "failed", err_ex

            t_stt0 = time.monotonic()
            ok_parse, parsed, err_parse = _da.parse_audio_command_to_goal(trimmed_wav, session_state=sess)
            stt_ms = int(round((time.monotonic() - t_stt0) * 1000))
            if not ok_parse:
                if not from_hands_free:
                    _vl.play_sound_chime("error", enabled=self._sounds_on)
                    self.widget.set_status("muted", f"⚠️ {err_parse[:160]}", auto_hide=True)
                agent_log(f"[PC Voice Parse Error] {err_parse}", "warning")
                return "failed", err_parse

            heard_text = str(parsed.get("heard_text") or "").strip()
            intent_type = str(parsed.get("intent_type") or "desktop_task").strip().lower()
            goal = str(parsed.get("goal") or heard_text).strip()
            quick_action = str(parsed.get("quick_action") or "").strip()
            quick_params = parsed.get("quick_params") if isinstance(parsed.get("quick_params"), dict) else {}

            if intent_type == "noise" or (not goal and not quick_action):
                if not from_hands_free:
                    self.widget.set_status("ready", "⚠️ ស្ដាប់មិនច្បាស់ — សូមនិយាយម្ដងទៀត", auto_hide=True)
                return "ignored", "noise"

            agent_log(
                f"[VoiceRoute] transcript={heard_text!r} intent={intent_type} "
                f"quick_action={quick_action!r} extracted_app={parsed.get('extracted_app', '')!r} "
                f"resolved={parsed.get('resolved_app', '')!r}"
            )
            agent_log(
                f"[DirectVoice] transcript={heard_text!r} mode={self._execution_mode} "
                f"action={(quick_action or intent_type)!r} resolved={parsed.get('resolved_app', '')!r}"
            )
            if intent_type == "clarify":
                clar_msg = f"ស្ដាប់មិនទាន់ច្បាស់ («{heard_text[:60]}») — ចុច {self._hotkey_spec} និយាយម្ដងទៀត"
                self.widget.set_chat_subtitle("ready", user_text=heard_text, ai_text=clar_msg, auto_hide=True)
                return "clarify", clar_msg

            if from_hands_free:
                matched, stripped_cmd = _vl.matches_wake_phrase(heard_text, self._wake_phrases)
                if not matched:
                    agent_log(f"[PC Voice HandsFree Ignored] No wake phrase in: {heard_text[:80]}")
                    return "ignored", "no_wake_phrase"
                if not stripped_cmd:
                    agent_log(f"[PC Voice HandsFree Wake] Matched wake phrase alone: {heard_text}")
                    with self._state_lock:
                        self._working = False
                    self.toggle_listen()
                    return "wake", heard_text
                goal = stripped_cmd
                if intent_type == "quick_action" and quick_action == "focus_or_launch_app" and not _ac.extract_app_param(quick_params):
                    intent_type = "desktop_task"

            if intent_type == "stop":
                self._task_abort_event.set()
                _vl.play_sound_chime("stop", enabled=self._sounds_on)
                self.widget.set_chat_subtitle("muted", user_text=heard_text, ai_text="⏹ បានបញ្ឈប់តាមសំឡេង", auto_hide=True)
                return "aborted", "stopped"

            # Strict `open_app` guard for voice: NEVER type text when user just says "បើកកម្មវិធី Word"!
            try:
                import deep_writer as _dw_v
                _dw_cls = _dw_v.classify_word_or_app_intent(heard_text, app_sel="auto")
                if _dw_cls.get("intent") == "open_app" and not self.dry_run:
                    tgt_app = str(_dw_cls.get("app") or "word")
                    res_open = _al.focus_or_launch_app(tgt_app)
                    ok_open = bool(res_open.get("ok"))
                    open_msg = (
                        f"✅ បានបើកកម្មវិធី {tgt_app.capitalize()} រួចរាល់ (មិនបានវាយអត្ថបទ)"
                        if ok_open
                        else f"❌ មិនអាចបើកកម្មវិធី {tgt_app.capitalize()} បានទេ"
                    )
                    _vl.play_sound_chime("done" if ok_open else "error", enabled=self._sounds_on)
                    self.widget.set_chat_subtitle("ready", user_text=heard_text, ai_text=open_msg, auto_hide=True)
                    return ("done" if ok_open else "failed"), open_msg
            except Exception:
                pass

            # Universal PC Tier 2 fast-path for spoken OS/Window/URL/File/System commands
            if not from_hands_free and not self.dry_run and intent_type != "quick_action" and _puc.infer_is_pc_command(heard_text):
                pc_spec = _puc.classify_pc_command(heard_text)
                if pc_spec.get("tier") == 2 and pc_spec.get("action") not in ("open_app",):
                    if pc_spec.get("blocked"):
                        msg_blk = str(pc_spec.get("reason_kh") or "Blocked")
                        self.widget.set_chat_subtitle("muted", user_text=heard_text, ai_text=msg_blk[:180], auto_hide=True)
                        return "failed", msg_blk
                    confirmed_pc = False
                    if pc_spec.get("needs_confirm"):
                        confirmed_pc = self._on_local_confirm(str(pc_spec.get("action")), str(pc_spec.get("confirm_summary_kh") or "យល់ព្រម?"))
                        if not confirmed_pc:
                            self.widget.set_chat_subtitle("ready", user_text=heard_text, ai_text="✋ បានបោះបង់", auto_hide=True)
                            return "aborted", "cancelled"
                    t_pc0 = time.monotonic()
                    if EXECUTION_LOCK.acquire(timeout=1.5):
                        try:
                            pc_r = _puc.run_pc_command(heard_text, confirmed=confirmed_pc, stop_event=self._task_abort_event, log_fn=agent_log)
                        finally:
                            EXECUTION_LOCK.release()
                        pc_ms = int(round((time.monotonic() - t_pc0) * 1000))
                        tot_ms = int(round((time.monotonic() - t_cmd0) * 1000))
                        ok_pc = bool(pc_r.get("ok"))
                        agent_log(f"[Perf] trigger=voice app=pc mode=tier2 speed={self._execution_mode} stt_ms={stt_ms} plan_ms=0 com_ms=0 exec_ms={pc_ms} total_ms={tot_ms} calls=1 ok={str(ok_pc).lower()}")
                        out_txt = str(pc_r.get("summary") or pc_r.get("error") or "រួចរាល់")
                        _vl.play_sound_chime("done" if ok_pc else "error", enabled=self._sounds_on)
                        self.widget.set_chat_subtitle("ready", user_text=heard_text, ai_text=out_txt[:190], auto_hide=True)
                        return ("done" if ok_pc else "failed"), out_txt

            agent_log(f"[PC Voice] Heard={heard_text!r} Intent={intent_type} Goal={goal!r} Mode={self._execution_mode}")
            self._task_abort_event.clear()
            if EXECUTION_LOCK.locked():
                self.widget.set_chat_subtitle("working", user_text=heard_text, ai_text="កំពុងរង់ចាំការងារមុនចប់...", auto_hide=False)
            else:
                self.widget.set_chat_subtitle("working", user_text=heard_text, ai_text=f"កំពុងអនុវត្ត៖ {goal[:80]}", auto_hide=False)

            if self._tray is not None:
                self._tray.set_status("working", paused=bool(self.local_state.get("paused")))

            perf_meta: Dict[str, Any] = {
                "route": "quick" if intent_type == "quick_action" else self._execution_mode,
                "fallback_used": False,
                "first_action_ms": None,
                "first_char_ms": None,
            }
            task_obj = {
                "task_id": f"voice_{int(time.time() * 1000)}",
                "source": "local_voice",
                "goal": goal,
                "heard_text": heard_text,
                "intent_type": intent_type,
                "quick_action": quick_action,
                "quick_params": quick_params,
                "execution_mode": self._execution_mode,
                "chat_id": self.owner_chat_id,
                "_perf": perf_meta,
            }

            status, summary = run_single_task(
                task=task_obj,
                base_url=self.base_url,
                bot_token=self.bot_token,
                owner_chat_id=self.owner_chat_id,
                dry_run=self.dry_run,
                max_steps=self.max_steps,
                auto_send_telegram=self.local_state.get("auto_send_telegram"),
                confirm_fn=self._on_local_confirm,
                notify_text_fn=lambda txt: self.widget.set_chat_subtitle("working", user_text=heard_text, ai_text=txt, auto_hide=False),
                notify_photo_fn=lambda _jpg, cap: self.widget.set_chat_subtitle("working", user_text=heard_text, ai_text=cap, auto_hide=False),
                progress_fn=lambda msg: self.widget.set_chat_subtitle("working", user_text=heard_text, ai_text=msg, auto_hide=False),
                abort_check_fn=lambda: self._task_abort_event.is_set() or self.stop_event.is_set(),
                acquire_exec_lock=True,
            )

            total_ms = int(round((time.monotonic() - t_cmd0) * 1000))
            fa_ms = perf_meta.get("first_action_ms")
            fc_ms = perf_meta.get("first_char_ms")
            perf_calls = 1 if intent_type == "quick_action" else 2
            perf_line = (
                f"[Perf] trigger=voice app={perf_meta.get('route', 'gui')} mode={self._execution_mode} "
                f"speed={self._execution_mode} model={_da.get_last_used_model()} "
                f"fallback_used={str(bool(perf_meta.get('fallback_used', False))).lower()} "
                f"stt_ms={stt_ms} plan_ms={max(0, (fc_ms or 0) - stt_ms) if fc_ms else 0} "
                f"com_ms={fa_ms if fa_ms is not None else 0} exec_ms={max(0, total_ms - stt_ms)} "
                f"first_action_ms={fa_ms if fa_ms is not None else -1} "
                f"first_char_ms={fc_ms if fc_ms is not None else -1} "
                f"total_ms={total_ms} calls={perf_calls} ok={str(status == 'done').lower()}"
            )
            agent_log(perf_line)
            print(perf_line, flush=True)

            clean_sum = str(summary or "").replace("<b>", "").replace("</b>", "").replace("<code>", "").replace("</code>", "")
            if status == "done":
                _vl.play_sound_chime("done", enabled=self._sounds_on)
                self.widget.set_chat_subtitle("ready", user_text=heard_text, ai_text=f"✅ {clean_sum[:190] or 'រួចរាល់'}", auto_hide=True)
                if self._tts_on:
                    _vl.speak_khmer_tts(
                        clean_sum,
                        enabled=True,
                        on_start=lambda: setattr(self, "_tts_speaking", True),
                        on_end=lambda: (setattr(self, "_tts_speaking", False), self.hands_free.trigger_cooldown(2.0)),
                    )
            elif status == "aborted":
                _vl.play_sound_chime("stop", enabled=self._sounds_on)
                self.widget.set_chat_subtitle("ready", user_text=heard_text, ai_text=f"⏹ {clean_sum[:180]}", auto_hide=True)
            else:
                _vl.play_sound_chime("error", enabled=self._sounds_on)
                self.widget.set_chat_subtitle("ready", user_text=heard_text, ai_text=f"⚠️ {clean_sum[:180]}", auto_hide=True)

            return status, summary
        except Exception as exc:
            err_txt = f"{type(exc).__name__}: {str(exc)[:140]}"
            agent_log(f"[PC Voice Task Error] {err_txt}", "error")
            _vl.play_sound_chime("error", enabled=self._sounds_on)
            self.widget.set_status("muted", f"❌ {err_txt}", auto_hide=True)
            return "failed", err_txt
        finally:
            with self._state_lock:
                self._working = False
            if self._tray is not None:
                self._tray.set_status("paused" if self.local_state.get("paused") else "online", paused=bool(self.local_state.get("paused")))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Windows Desktop Vision Agent (/pc)")
    parser.add_argument("--dry-run", action="store_true", help="Plan and draw red target preview only (no clicks/keys)")
    parser.add_argument("--once", action="store_true", help="Poll once and exit (debug)")
    parser.add_argument("--no-tray", action="store_true", help="Run silently without System Tray icon")
    parser.add_argument("--no-widget", action="store_true", help="Disable floating on-screen voice widget")
    args = parser.parse_args(argv)

    setup_pc_agent_logging()
    install_crash_handlers()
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

    text_cmd_hk = (os.environ.get("PC_TEXT_COMMAND_HOTKEY") or "<ctrl>+<alt>+k").strip()
    _voice_orch_ref: Dict[str, Any] = {"obj": None}

    def _on_text_drawer_status(level: str, msg: str) -> None:
        vo = _voice_orch_ref.get("obj")
        if vo is None or getattr(vo, "widget", None) is None:
            return
        w_status = {"working": "working", "error": "muted", "ready": "ready"}.get(level, "ready")
        try:
            vo.widget.set_status(w_status, str(msg)[:180], auto_hide=(level == "ready"))
        except Exception:
            pass

    def _on_text_drawer_vis(is_vis: bool) -> None:
        vo = _voice_orch_ref.get("obj")
        if vo is None or getattr(vo, "widget", None) is None:
            return
        try:
            vo.widget.set_drawer_visible(is_vis)
        except Exception:
            pass

    text_drawer = _tcu.StandaloneTextCommandDrawer(
        exec_lock=EXECUTION_LOCK,
        enabled=(not args.once),
        hotkey_spec=text_cmd_hk,
        initial_speed_mode=(os.environ.get("PC_EXECUTION_MODE") or "human").strip().lower(),
        on_log=lambda m: agent_log(m, "info"),
        on_status_change=_on_text_drawer_status,
        on_visibility_change=_on_text_drawer_vis,
    )

    voice_orch = LocalVoiceOrchestrator(
        base_url=base_url,
        bot_token=bot_token,
        owner_chat_id=owner_chat_id,
        stop_event=stop_event,
        local_state=local_state,
        dry_run=bool(args.dry_run),
        max_steps=max_steps,
        enable_widget=(not args.once and not args.no_widget and _parse_bool_env("PC_VOICE_WIDGET", default=True)),
        enable_hotkey=(not args.once),
        on_open_text_command=text_drawer.open_and_focus,
    )
    _voice_orch_ref["obj"] = voice_orch

    def _on_tray_toggle_pause() -> bool:
        local_state["paused"] = not bool(local_state["paused"])
        _send_heartbeat(base_url, dry_run=bool(args.dry_run), max_steps=max_steps, set_paused=local_state["paused"])
        agent_log(f"[PC Agent Tray] Pause toggled -> {local_state['paused']}")
        return bool(local_state["paused"])

    def _on_tray_exit() -> None:
        agent_log("[PC Agent Tray] Exit requested by user.")
        stop_event.set()

    def _on_rescan_apps() -> None:
        try:
            res_scan = _ac.scan_installed_apps(include_system_scans=True)
            cnt = int(res_scan.get("count") or 0)
            agent_log(f"[PC Agent] Rescanned installed Windows apps: {cnt} app(s)")
            voice_orch.widget.set_status("ready", f"✅ បានស្កេនកម្មវិធីលើម៉ាស៊ីន ({cnt})", auto_hide=True)
            _send_heartbeat(base_url, dry_run=bool(args.dry_run), max_steps=max_steps, include_apps=True)
        except Exception as exc:
            agent_log(f"[PC Agent] Rescan Apps Error: {exc}", "warning")

    office_sidebar_enabled = (not args.once and _parse_bool_env("PC_OFFICE_COPILOT", default=False))
    office_sidebar_hk = (os.environ.get("PC_OFFICE_COPILOT_HOTKEY") or "<ctrl>+<alt>+space").strip()
    try:
        office_sidebar_w = int((os.environ.get("PC_OFFICE_SIDEBAR_WIDTH") or "370").strip())
    except Exception:
        office_sidebar_w = 370
    office_sidebar = _ocu.OfficeCopilotSidebar(
        exec_lock=EXECUTION_LOCK,
        enabled=office_sidebar_enabled,
        sidebar_width=office_sidebar_w,
        hotkey_spec=office_sidebar_hk,
        initial_mode=(os.environ.get("PC_EXECUTION_MODE") or "human").strip().lower(),
        on_log=lambda m: agent_log(m, "warning"),
    )

    def _on_tray_toggle_office_sidebar() -> bool:
        if not office_sidebar._enabled:
            office_sidebar._enabled = True
            office_sidebar.start()
        return bool(office_sidebar.toggle_visible_and_focus())

    tray = _tm.SystemTrayController(
        log_path=LOG_FILE_PATH,
        on_toggle_pause=_on_tray_toggle_pause,
        on_exit=_on_tray_exit,
        initial_paused=False,
        enabled=(not args.once and not args.no_tray),
        on_toggle_widget=voice_orch.toggle_widget_visibility,
        on_toggle_hands_free=voice_orch.toggle_hands_free,
        initial_hands_free=voice_orch._hands_free_on,
        on_rescan_apps=_on_rescan_apps,
        on_toggle_live=voice_orch.toggle_live_chat,
        initial_live_active=voice_orch._live_chat_mode,
        on_toggle_tts=voice_orch.toggle_tts,
        initial_tts_enabled=voice_orch._tts_on,
        on_toggle_office_sidebar=_on_tray_toggle_office_sidebar,
        initial_office_sidebar_enabled=office_sidebar_enabled,
        on_open_text_command=text_drawer.open_and_focus,
    )
    tray_started = tray.start()
    voice_orch.bind_tray(tray)
    voice_info = voice_orch.start() if not args.once else {"widget": False, "hotkey": False, "hands_free": False}
    text_drawer_info = text_drawer.start() if not args.once else {"ui": False, "hotkey": False, "hotkey_spec": text_cmd_hk}
    office_info = office_sidebar.start() if office_sidebar_enabled else {"ui": False, "hotkey": False, "hotkey_spec": office_sidebar_hk}

    if not args.once:
        def _bg_initial_app_scan() -> None:
            try:
                res_scan = _ac.scan_installed_apps(include_system_scans=True)
                agent_log(f"[PC Agent] Indexed {res_scan.get('count', 0)} installed Windows apps.")
                _send_heartbeat(base_url, dry_run=bool(args.dry_run), max_steps=max_steps, include_apps=True)
            except Exception as exc:
                agent_log(f"[PC Agent] Initial app scan warning: {exc}", "warning")

        threading.Thread(target=_bg_initial_app_scan, name="dara_bg_app_scan", daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda _s, _f: stop_event.set())
        except Exception:
            pass

    agent_log(
        f"[PC Agent] Started host={socket.gethostname()} dry_run={args.dry_run} tray={tray_started} "
        f"voice_widget={voice_info.get('widget')} hotkey={voice_info.get('hotkey')}({voice_info.get('hotkey_spec', '')}) "
        f"text_drawer={text_drawer_info.get('ui')}({text_drawer_info.get('hotkey_spec', '')}) "
        f"office_sidebar={office_info.get('ui')}({office_info.get('hotkey_spec', '')}) "
        f"hands_free={voice_info.get('hands_free')} keep_awake={keep_awake} max_steps={max_steps} "
        f"poll_idle={IDLE_POLL_INTERVAL_SEC}s poll_active={ACTIVE_POLL_INTERVAL_SEC}s"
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
        text_drawer.stop()
        office_sidebar.stop()
        voice_orch.stop()
        tray.stop()
        if keep_awake:
            apply_keep_awake(False)
        release_single_instance_lock(lock_info)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

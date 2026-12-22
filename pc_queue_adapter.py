"""
pc_queue_adapter.py - Persistent Queue, HMAC-SHA256 Auth & Adaptive Polling State for /pc
========================================================================================
Pure Python stdlib + lazy `requests` only (no heavy libraries, zero Vercel `/tmp` reliance).

Supports `PC_QUEUE_BACKEND`:
- `upstash`       : Vercel KV / Upstash Redis REST API (uses batched `MGET` / `/pipeline` to stay well inside 500K/month Free Tier)
- `cloudflare_kv` : Cloudflare Workers KV REST API
- `firestore`     : Google Cloud Firestore REST API (`pc_control_kv` collection)
- `memory`        : Thread-safe in-memory store (for local development & offline unit tests)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Smart Adaptive Polling & Heartbeat Constants (Upstash Free-Tier Optimized)
# ---------------------------------------------------------------------------

IDLE_POLL_INTERVAL_SEC: float = 1.5
ACTIVE_POLL_INTERVAL_SEC: float = 0.5
ACTIVE_WINDOW_AFTER_TASK_SEC: float = 90.0
HEARTBEAT_INTERVAL_SEC: float = 60.0
ONLINE_HEARTBEAT_TTL_SEC: float = 150.0

HMAC_MAX_SKEW_SEC: float = 30.0
NONCE_TTL_SEC: int = 90
CONFIRM_TTL_SEC: int = 60
TASK_TTL_SEC: int = 3600
MAX_PENDING_QUEUE: int = 20

_KEY_PENDING = "pc:pending_tasks"
_KEY_STATE = "pc:state"
_KEY_PREFIX_TASK = "pc:task:"
_KEY_PREFIX_CONFIRM = "pc:confirm:"
_KEY_PREFIX_NONCE = "pc:nonce:"
_KEY_PREFIX_CKPT = "pc:ckpt:"
_KEY_PREFIX_PC_MODE = "pc_mode:"

CONTINUATION_EXTRA_STEPS: int = 15

_MEM_LOCK = threading.RLock()
_MEM_STORE: Dict[str, Tuple[Any, Optional[float]]] = {}


def _now() -> float:
    return time.time()


def resolve_queue_backend() -> str:
    explicit = (os.environ.get("PC_QUEUE_BACKEND") or "").strip().lower()
    if explicit in ("upstash", "cloudflare_kv", "firestore", "memory"):
        return explicit
    kv_url = (os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL") or "").strip()
    kv_tok = (os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN") or "").strip()
    if kv_url and kv_tok:
        return "upstash"
    cf_tok = (os.environ.get("CLOUDFLARE_API_TOKEN") or "").strip()
    cf_acct = (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    cf_ns = (os.environ.get("CLOUDFLARE_KV_NAMESPACE_ID") or "").strip()
    if cf_tok and cf_acct and cf_ns:
        return "cloudflare_kv"
    fb_proj = (os.environ.get("FIREBASE_PROJECT_ID") or os.environ.get("FIRESTORE_PROJECT_ID") or "").strip()
    if fb_proj:
        return "firestore"
    return "memory"


def reset_memory_store() -> None:
    """Clears local memory backend state (intended for unit tests)."""
    with _MEM_LOCK:
        _MEM_STORE.clear()


# ---------------------------------------------------------------------------
# HMAC-SHA256 Signing & Replay-Protected Verification
# ---------------------------------------------------------------------------

def get_pc_agent_secret() -> str:
    return (os.environ.get("PC_AGENT_SECRET") or "").strip()


def build_hmac_headers(
    method: str,
    path: str,
    body_bytes: bytes = b"",
    secret: Optional[str] = None,
    timestamp: Optional[int] = None,
    nonce: Optional[str] = None,
) -> Dict[str, str]:
    """Builds canonical `X-PC-Timestamp`, `X-PC-Nonce`, and `X-PC-Signature` headers."""
    sec = (secret if secret is not None else get_pc_agent_secret()).strip()
    ts_str = str(int(_now()) if timestamp is None else int(timestamp))
    nonce_str = str(nonce or uuid.uuid4().hex)
    body_hash = hashlib.sha256(body_bytes or b"").hexdigest()
    clean_path = urllib.parse.urlparse(path).path or "/"
    canonical = f"{method.upper()}\n{clean_path}\n{ts_str}\n{nonce_str}\n{body_hash}"
    sig = hmac.new(sec.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "X-PC-Timestamp": ts_str,
        "X-PC-Nonce": nonce_str,
        "X-PC-Signature": sig,
    }


def _header_get(headers: Any, name: str) -> str:
    if not headers:
        return ""
    if hasattr(headers, "get"):
        val = headers.get(name)
        if val:
            return str(val).strip()
        val = headers.get(name.lower())
        if val:
            return str(val).strip()
    try:
        for k, v in dict(headers).items():
            if str(k).lower() == name.lower():
                return str(v or "").strip()
    except Exception:
        pass
    return ""


def verify_hmac_request(
    headers: Any,
    method: str,
    path: str,
    body_bytes: bytes = b"",
    secret: Optional[str] = None,
    max_skew_sec: float = HMAC_MAX_SKEW_SEC,
) -> Tuple[bool, str]:
    """
    Verifies HMAC-SHA256 signature, strict `<= 30s` timestamp skew, and atomic single-use `X-PC-Nonce`.
    Returns `(ok, reason)`.
    """
    sec = (secret if secret is not None else get_pc_agent_secret()).strip()
    if not sec:
        return False, "PC_AGENT_SECRET is not configured"

    ts_raw = _header_get(headers, "X-PC-Timestamp")
    nonce = _header_get(headers, "X-PC-Nonce")
    sig = _header_get(headers, "X-PC-Signature").lower()

    if not ts_raw or not nonce or not sig:
        return False, "Missing HMAC authentication headers"
    if len(nonce) < 8 or len(nonce) > 128:
        return False, "Invalid nonce format"

    try:
        ts_val = float(ts_raw)
    except (TypeError, ValueError):
        return False, "Invalid timestamp"

    if abs(_now() - ts_val) > float(max_skew_sec):
        return False, "Timestamp expired (> 30s skew)"

    clean_path = urllib.parse.urlparse(path).path or "/"
    body_hash = hashlib.sha256(body_bytes or b"").hexdigest()
    canonical = f"{method.upper()}\n{clean_path}\n{ts_raw}\n{nonce}\n{body_hash}"
    expected = hmac.new(sec.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected, sig):
        return False, "Invalid HMAC signature"

    if not _kv_set_nx(f"{_KEY_PREFIX_NONCE}{nonce}", {"used": 1}, ttl_sec=NONCE_TTL_SEC):
        return False, "Replay nonce detected"

    return True, "ok"


# ---------------------------------------------------------------------------
# Backend Storage Primitives (Upstash / Cloudflare KV / Firestore / Memory)
# ---------------------------------------------------------------------------

def _upstash_cfg() -> Tuple[str, str]:
    url = (os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL") or "").strip().rstrip("/")
    tok = (os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN") or "").strip()
    return url, tok


def _upstash_pipeline(commands: List[List[Any]], timeout: float = 3.5) -> Optional[List[Any]]:
    url, tok = _upstash_cfg()
    if not (url and tok):
        return None
    import requests
    resp = requests.post(
        f"{url}/pipeline",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        json=commands,
        timeout=timeout,
    )
    if resp.status_code != 200:
        return None
    data = resp.json()
    if not isinstance(data, list):
        return None
    return [item.get("result") if isinstance(item, dict) else None for item in data]


def _cloudflare_kv_req(method: str, key: str, value: Optional[str] = None, ttl_sec: Optional[int] = None) -> Tuple[int, Optional[str]]:
    import requests
    tok = (os.environ.get("CLOUDFLARE_API_TOKEN") or "").strip()
    acct = (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    ns = (os.environ.get("CLOUDFLARE_KV_NAMESPACE_ID") or "").strip()
    safe_key = urllib.parse.quote(key, safe="")
    url = f"https://api.cloudflare.com/client/v4/accounts/{acct}/storage/kv/namespaces/{ns}/values/{safe_key}"
    headers = {"Authorization": f"Bearer {tok}"}
    if method == "PUT":
        params = {"expiration_ttl": str(max(60, int(ttl_sec)))} if ttl_sec else None
        r = requests.put(url, headers=headers, params=params, data=(value or "").encode("utf-8"), timeout=4.0)
        return r.status_code, r.text
    if method == "DELETE":
        r = requests.delete(url, headers=headers, timeout=4.0)
        return r.status_code, r.text
    r = requests.get(url, headers=headers, timeout=4.0)
    return r.status_code, (r.text if r.status_code == 200 else None)


def _firestore_doc_url(key: str) -> Tuple[str, Dict[str, str]]:
    proj = (os.environ.get("FIREBASE_PROJECT_ID") or os.environ.get("FIRESTORE_PROJECT_ID") or "").strip()
    fb_key = (os.environ.get("FIREBASE_API_KEY") or "").strip()
    doc_id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    url = f"https://firestore.googleapis.com/v1/projects/{proj}/databases/(default)/documents/pc_control_kv/{doc_id}"
    params: Dict[str, str] = {}
    if fb_key:
        params["key"] = fb_key
    return url, params


def _mem_purge_expired_locked() -> None:
    now = _now()
    expired = [k for k, (_v, exp) in _MEM_STORE.items() if exp is not None and exp <= now]
    for k in expired:
        _MEM_STORE.pop(k, None)


def _kv_mget_json(keys: List[str]) -> Dict[str, Optional[Dict[str, Any]]]:
    backend = resolve_queue_backend()
    out: Dict[str, Optional[Dict[str, Any]]] = {k: None for k in keys}
    if not keys:
        return out

    if backend == "memory":
        with _MEM_LOCK:
            _mem_purge_expired_locked()
            for k in keys:
                entry = _MEM_STORE.get(k)
                if entry is not None and isinstance(entry[0], dict):
                    out[k] = json.loads(json.dumps(entry[0]))
        return out

    if backend == "upstash":
        try:
            res = _upstash_pipeline([["MGET", *keys]])
            raw_list = res[0] if (res and isinstance(res[0], list)) else []
            for k, raw in zip(keys, raw_list):
                if isinstance(raw, str) and raw:
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            out[k] = parsed
                    except Exception:
                        pass
            return out
        except Exception as e:
            print(f"[PCQueue Upstash MGET Warning] {e}")
            return out

    for k in keys:
        out[k] = _kv_get_json(k)
    return out


def _kv_get_json(key: str) -> Optional[Dict[str, Any]]:
    backend = resolve_queue_backend()
    if backend == "memory":
        with _MEM_LOCK:
            _mem_purge_expired_locked()
            entry = _MEM_STORE.get(key)
            if entry is not None and isinstance(entry[0], dict):
                return json.loads(json.dumps(entry[0]))
            return None

    if backend == "upstash":
        try:
            res = _upstash_pipeline([["GET", key]])
            raw = res[0] if res else None
            if isinstance(raw, str) and raw:
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, dict) else None
        except Exception as e:
            print(f"[PCQueue Upstash GET Warning] {e}")
        return None

    if backend == "cloudflare_kv":
        try:
            code, body = _cloudflare_kv_req("GET", key)
            if code == 200 and body:
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    exp = parsed.get("_exp")
                    if exp and _now() > float(exp):
                        return None
                    return parsed
        except Exception as e:
            print(f"[PCQueue Cloudflare GET Warning] {e}")
        return None

    if backend == "firestore":
        try:
            import requests
            url, params = _firestore_doc_url(key)
            resp = requests.get(url, params=params, timeout=4.0)
            if resp.status_code == 200:
                fields = (resp.json() or {}).get("fields") or {}
                raw_json = ((fields.get("json_val") or {}).get("stringValue") or "").strip()
                if raw_json:
                    parsed = json.loads(raw_json)
                    if isinstance(parsed, dict):
                        exp = parsed.get("_exp")
                        if exp and _now() > float(exp):
                            return None
                        return parsed
        except Exception as e:
            print(f"[PCQueue Firestore GET Warning] {e}")
        return None

    return None


def _kv_set_json(key: str, val: Dict[str, Any], ttl_sec: Optional[int] = None) -> bool:
    backend = resolve_queue_backend()
    payload = dict(val)
    if ttl_sec is not None:
        payload["_exp"] = _now() + float(ttl_sec)
    raw = json.dumps(payload, ensure_ascii=False)

    if backend == "memory":
        with _MEM_LOCK:
            _mem_purge_expired_locked()
            exp = (_now() + float(ttl_sec)) if ttl_sec is not None else None
            _MEM_STORE[key] = (json.loads(raw), exp)
        return True

    if backend == "upstash":
        try:
            cmd: List[Any] = ["SET", key, raw]
            if ttl_sec is not None:
                cmd.extend(["EX", max(1, int(ttl_sec))])
            res = _upstash_pipeline([cmd])
            return bool(res and res[0] in ("OK", True))
        except Exception as e:
            print(f"[PCQueue Upstash SET Warning] {e}")
            return False

    if backend == "cloudflare_kv":
        try:
            code, _ = _cloudflare_kv_req("PUT", key, value=raw, ttl_sec=ttl_sec)
            return code == 200
        except Exception as e:
            print(f"[PCQueue Cloudflare PUT Warning] {e}")
            return False

    if backend == "firestore":
        try:
            import requests
            url, params = _firestore_doc_url(key)
            resp = requests.patch(
                url,
                params=params,
                json={"fields": {"json_val": {"stringValue": raw}}},
                timeout=4.0,
            )
            return resp.status_code == 200
        except Exception as e:
            print(f"[PCQueue Firestore PATCH Warning] {e}")
            return False

    return False


def _kv_set_nx(key: str, val: Dict[str, Any], ttl_sec: int = NONCE_TTL_SEC) -> bool:
    backend = resolve_queue_backend()
    payload = dict(val)
    payload["_exp"] = _now() + float(ttl_sec)
    raw = json.dumps(payload, ensure_ascii=False)

    if backend == "memory":
        with _MEM_LOCK:
            _mem_purge_expired_locked()
            if key in _MEM_STORE:
                return False
            _MEM_STORE[key] = (json.loads(raw), _now() + float(ttl_sec))
            return True

    if backend == "upstash":
        try:
            res = _upstash_pipeline([["SET", key, raw, "EX", max(1, int(ttl_sec)), "NX"]])
            return bool(res and res[0] == "OK")
        except Exception as e:
            print(f"[PCQueue Upstash SETNX Warning] {e}")
            return False

    # Best-effort non-atomic check for Cloudflare KV / Firestore
    if _kv_get_json(key) is not None:
        return False
    return _kv_set_json(key, payload, ttl_sec=ttl_sec)


def _kv_delete(key: str) -> bool:
    """Deletes a key cleanly across memory, Upstash Redis, Cloudflare KV, or Firestore."""
    backend = resolve_queue_backend()
    if backend == "memory":
        with _MEM_LOCK:
            _MEM_STORE.pop(key, None)
        return True

    if backend == "upstash":
        try:
            res = _upstash_pipeline([["DEL", key]])
            return res is not None
        except Exception as e:
            print(f"[PCQueue Upstash DEL Warning] {e}")
            return False

    if backend == "cloudflare_kv":
        try:
            code, _ = _cloudflare_kv_req("DELETE", key)
            return code in (200, 404)
        except Exception as e:
            print(f"[PCQueue Cloudflare DELETE Warning] {e}")
            return False

    if backend == "firestore":
        try:
            import requests
            url, params = _firestore_doc_url(key)
            resp = requests.delete(url, params=params, timeout=4.0)
            return resp.status_code in (200, 404)
        except Exception as e:
            print(f"[PCQueue Firestore DELETE Warning] {e}")
            return False

    return False


# ---------------------------------------------------------------------------
# High-Level PC State, Queue, Confirmation & Smart Adaptive Poll Helpers
# ---------------------------------------------------------------------------

def _default_pc_state() -> Dict[str, Any]:
    return {
        "paused": False,
        "abort_task_id": "",
        "abort_all_before_ts": 0.0,
        "active_task_id": "",
        "current_step": 0,
        "max_steps": 15,
        "step_summary": "",
        "last_heartbeat_ts": 0.0,
        "last_task_activity_ts": 0.0,
        "host": "",
        "screen_w": 0,
        "screen_h": 0,
        "dry_run": False,
        "last_checkpoint_id": "",
        "auto_send_telegram": None,
        "installed_apps_summary": [],
    }


def _normalize_state(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    st = _default_pc_state()
    if isinstance(raw, dict):
        for k in st:
            if k in raw and raw[k] is not None:
                st[k] = raw[k]
    return st


def get_recommended_poll_interval(state: Dict[str, Any], has_active_or_new_task: bool = False) -> float:
    """
    Smart Adaptive Polling for Upstash Free Tier preservation:
    - Returns `1.5s` when executing a task OR within `90s` of recent task activity.
    - Returns `5.0s` when idle so continuous polling stays well under 500K commands/month.
    """
    if has_active_or_new_task or state.get("active_task_id"):
        return ACTIVE_POLL_INTERVAL_SEC
    last_act = float(state.get("last_task_activity_ts") or 0.0)
    if last_act > 0.0 and (_now() - last_act) <= ACTIVE_WINDOW_AFTER_TASK_SEC:
        return ACTIVE_POLL_INTERVAL_SEC
    return IDLE_POLL_INTERVAL_SEC


def is_pc_online(state: Dict[str, Any]) -> bool:
    hb_ts = float(state.get("last_heartbeat_ts") or 0.0)
    return hb_ts > 0.0 and (_now() - hb_ts) < ONLINE_HEARTBEAT_TTL_SEC


def is_task_aborted(task_id: str, state: Dict[str, Any], task_obj: Optional[Dict[str, Any]] = None) -> bool:
    if task_obj and (task_obj.get("abort_requested") or task_obj.get("status") == "aborted"):
        return True
    if task_id and state.get("abort_task_id") == task_id:
        return True
    abort_before = float(state.get("abort_all_before_ts") or 0.0)
    created_ts = float((task_obj or {}).get("created_ts") or _now())
    if abort_before > 0.0 and created_ts <= abort_before and state.get("abort_task_id") in ("*", task_id):
        return True
    return False


def get_status_snapshot() -> Dict[str, Any]:
    bundle = _kv_mget_json([_KEY_PENDING, _KEY_STATE])
    state = _normalize_state(bundle.get(_KEY_STATE))
    pending_list = ((bundle.get(_KEY_PENDING) or {}).get("items") or [])
    hb_ts = float(state.get("last_heartbeat_ts") or 0.0)
    age_sec = int(max(0, round(_now() - hb_ts))) if hb_ts > 0 else None
    return {
        "online": is_pc_online(state),
        "heartbeat_age_sec": age_sec,
        "paused": bool(state.get("paused")),
        "active_task_id": str(state.get("active_task_id") or ""),
        "current_step": int(state.get("current_step") or 0),
        "max_steps": int(state.get("max_steps") or 15),
        "step_summary": str(state.get("step_summary") or ""),
        "pending_count": len(pending_list),
        "host": str(state.get("host") or ""),
        "screen_w": int(state.get("screen_w") or 0),
        "screen_h": int(state.get("screen_h") or 0),
        "dry_run": bool(state.get("dry_run")),
        "auto_send_telegram": state.get("auto_send_telegram"),
        "installed_apps_summary": list(state.get("installed_apps_summary") or []),
        "installed_apps_count": len(state.get("installed_apps_summary") or []),
        "recommended_poll_sec": get_recommended_poll_interval(state),
        "backend": resolve_queue_backend(),
    }


def enqueue_pc_task(
    goal: str,
    chat_id: int,
    user_id: Optional[int] = None,
    heard_text: str = "",
    intent_type: str = "desktop_task",
    quick_action: str = "",
    quick_params: Optional[Dict[str, Any]] = None,
    max_steps_override: Optional[int] = None,
    continuation_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Enqueues a task for the Windows PC Agent and wakes Active Polling telemetry."""
    bundle = _kv_mget_json([_KEY_PENDING, _KEY_STATE])
    state = _normalize_state(bundle.get(_KEY_STATE))
    if state.get("paused"):
        return {"ok": False, "paused": True, "error": "PC Agent ត្រូវបានផ្អាក (/pc_pause)"}

    now = _now()
    task_id = f"pc_{uuid.uuid4().hex[:10]}"
    task_obj: Dict[str, Any] = {
        "task_id": task_id,
        "goal": str(goal or "").strip()[:1200],
        "heard_text": str(heard_text or goal or "").strip()[:800],
        "intent_type": "quick_action" if intent_type == "quick_action" else "desktop_task",
        "quick_action": str(quick_action or "").strip(),
        "quick_params": dict(quick_params or {}),
        "chat_id": int(chat_id),
        "user_id": int(user_id if user_id is not None else chat_id),
        "status": "pending",
        "abort_requested": False,
        "created_ts": now,
    }
    if max_steps_override is not None:
        task_obj["max_steps_override"] = max(1, min(30, int(max_steps_override)))
    if isinstance(continuation_context, dict) and continuation_context:
        task_obj["continuation_context"] = dict(continuation_context)

    pending_items: List[Dict[str, Any]] = list(((bundle.get(_KEY_PENDING) or {}).get("items") or []))
    pending_items.append(task_obj)
    if len(pending_items) > MAX_PENDING_QUEUE:
        pending_items = pending_items[-MAX_PENDING_QUEUE:]

    state["last_task_activity_ts"] = now
    if state.get("abort_task_id") == "*":
        state["abort_task_id"] = ""

    _kv_set_json(f"{_KEY_PREFIX_TASK}{task_id}", task_obj, ttl_sec=TASK_TTL_SEC)
    _kv_set_json(_KEY_PENDING, {"items": pending_items}, ttl_sec=TASK_TTL_SEC)
    _kv_set_json(_KEY_STATE, state, ttl_sec=None)

    return {
        "ok": True,
        "task_id": task_id,
        "task": task_obj,
        "online": is_pc_online(state),
        "pending_count": len(pending_items),
    }


def poll_next_task() -> Dict[str, Any]:
    """
    Called by `GET /api/pc/poll`:
    Uses batched `MGET` (`_kv_mget_json([_KEY_PENDING, _KEY_STATE])`) so idle polls cost
    a single Redis command and respect Upstash Free Tier 500K/month limits.
    """
    bundle = _kv_mget_json([_KEY_PENDING, _KEY_STATE])
    state = _normalize_state(bundle.get(_KEY_STATE))
    pending_items: List[Dict[str, Any]] = list(((bundle.get(_KEY_PENDING) or {}).get("items") or []))

    if state.get("paused"):
        return {
            "ok": True,
            "task": None,
            "paused": True,
            "abort": bool(state.get("abort_task_id")),
            "active_task_id": str(state.get("active_task_id") or ""),
            "recommended_poll_sec": IDLE_POLL_INTERVAL_SEC,
        }

    while pending_items:
        candidate = pending_items.pop(0)
        tid = str((candidate or {}).get("task_id") or "")
        if not tid or is_task_aborted(tid, state, candidate):
            continue
        candidate["status"] = "running"
        candidate["started_ts"] = _now()
        state["active_task_id"] = tid
        state["current_step"] = 0
        state["step_summary"] = "កំពុងចាប់ផ្ដើម..."
        state["last_task_activity_ts"] = _now()

        _kv_set_json(_KEY_PENDING, {"items": pending_items}, ttl_sec=TASK_TTL_SEC)
        _kv_set_json(f"{_KEY_PREFIX_TASK}{tid}", candidate, ttl_sec=TASK_TTL_SEC)
        _kv_set_json(_KEY_STATE, state, ttl_sec=None)
        return {
            "ok": True,
            "task": candidate,
            "paused": False,
            "abort": False,
            "active_task_id": tid,
            "recommended_poll_sec": ACTIVE_POLL_INTERVAL_SEC,
        }

    return {
        "ok": True,
        "task": None,
        "paused": False,
        "abort": bool(state.get("abort_task_id") and state.get("abort_task_id") == state.get("active_task_id")),
        "active_task_id": str(state.get("active_task_id") or ""),
        "auto_send_telegram": state.get("auto_send_telegram"),
        "recommended_poll_sec": get_recommended_poll_interval(state),
    }


def record_heartbeat(payload: Dict[str, Any]) -> Dict[str, Any]:
    state = _normalize_state(_kv_get_json(_KEY_STATE))
    now = _now()
    state["last_heartbeat_ts"] = now
    if payload.get("host"):
        state["host"] = str(payload.get("host"))[:80]
    if payload.get("screen_w"):
        state["screen_w"] = int(payload.get("screen_w") or 0)
    if payload.get("screen_h"):
        state["screen_h"] = int(payload.get("screen_h") or 0)
    if "dry_run" in payload:
        state["dry_run"] = bool(payload.get("dry_run"))
    if "set_paused" in payload and payload.get("set_paused") is not None:
        state["paused"] = bool(payload.get("set_paused"))
    if payload.get("active_task_id") is not None:
        state["active_task_id"] = str(payload.get("active_task_id") or "")
        if state["active_task_id"]:
            state["last_task_activity_ts"] = now
    if payload.get("current_step") is not None:
        state["current_step"] = int(payload.get("current_step") or 0)
    if payload.get("max_steps") is not None:
        state["max_steps"] = int(payload.get("max_steps") or 15)
    if payload.get("step_summary") is not None:
        state["step_summary"] = str(payload.get("step_summary") or "")[:240]
    if isinstance(payload.get("installed_apps_summary"), list):
        clean_apps = [
            str(a).strip()[:64]
            for a in payload["installed_apps_summary"]
            if str(a or "").strip()
        ][:150]
        state["installed_apps_summary"] = clean_apps

    _kv_set_json(_KEY_STATE, state, ttl_sec=None)
    return {
        "ok": True,
        "paused": bool(state.get("paused")),
        "abort": bool(
            state.get("abort_task_id") in ("*", state.get("active_task_id"))
            and (state.get("active_task_id") or state.get("abort_task_id") == "*")
        ),
        "active_task_id": str(state.get("active_task_id") or ""),
        "auto_send_telegram": state.get("auto_send_telegram"),
        "recommended_poll_sec": get_recommended_poll_interval(state),
    }


def record_task_result(payload: Dict[str, Any]) -> Dict[str, Any]:
    task_id = str(payload.get("task_id") or "").strip()
    status = str(payload.get("status") or "done").strip().lower()
    if status not in ("done", "failed", "aborted", "need_help", "checkpoint"):
        status = "done"

    now = _now()
    task_obj: Dict[str, Any] = {}
    if task_id:
        task_obj = _kv_get_json(f"{_KEY_PREFIX_TASK}{task_id}") or {"task_id": task_id}
        task_obj["status"] = status
        task_obj["result_summary"] = str(payload.get("summary") or "")[:1200]
        task_obj["finished_ts"] = now
        _kv_set_json(f"{_KEY_PREFIX_TASK}{task_id}", task_obj, ttl_sec=TASK_TTL_SEC)

    state = _normalize_state(_kv_get_json(_KEY_STATE))
    if not task_id or state.get("active_task_id") == task_id:
        state["active_task_id"] = ""
        state["current_step"] = 0
        state["step_summary"] = ""
    if state.get("abort_task_id") == task_id:
        state["abort_task_id"] = ""

    checkpoint_id = ""
    if status == "checkpoint" or bool(payload.get("checkpoint")):
        checkpoint_id = f"ckpt_{uuid.uuid4().hex[:10]}"
        ckpt_rec = {
            "checkpoint_id": checkpoint_id,
            "task_id": task_id,
            "goal": str(payload.get("goal") or task_obj.get("goal") or "").strip()[:1200],
            "chat_id": int(payload.get("chat_id") or task_obj.get("chat_id") or 0),
            "user_id": int(payload.get("user_id") or task_obj.get("user_id") or 0),
            "steps_done": int(payload.get("steps_done") or 0),
            "history_summary": list(payload.get("history_summary") or [])[-12:],
            "created_files": list(payload.get("created_files") or [])[-10:],
            "active_window": str(payload.get("active_window") or "")[:180],
            "status": "pending",
            "created_ts": now,
        }
        _kv_set_json(f"{_KEY_PREFIX_CKPT}{checkpoint_id}", ckpt_rec, ttl_sec=TASK_TTL_SEC)
        state["last_checkpoint_id"] = checkpoint_id

    state["last_task_activity_ts"] = now
    _kv_set_json(_KEY_STATE, state, ttl_sec=None)
    return {
        "ok": True,
        "task_id": task_id,
        "status": status,
        "checkpoint_id": checkpoint_id,
        "recommended_poll_sec": ACTIVE_POLL_INTERVAL_SEC,
    }


def enqueue_checkpoint_continuation(
    ckpt_id: str = "",
    extra_steps: int = CONTINUATION_EXTRA_STEPS,
    requester_chat_id: Optional[int] = None,
    requester_user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Enqueues a continuation task from a saved Auto-Checkpoint (`+15 steps`)."""
    state = _normalize_state(_kv_get_json(_KEY_STATE))
    cid = str(ckpt_id or "").strip()
    if not cid or cid == "latest":
        cid = str(state.get("last_checkpoint_id") or "").strip()
    if not cid:
        return {"ok": False, "error": "គ្មាន Checkpoint ថ្មីៗសម្រាប់បន្តទេ"}

    ckpt = _kv_get_json(f"{_KEY_PREFIX_CKPT}{cid}")
    if not ckpt:
        return {"ok": False, "error": "Checkpoint នេះផុតកំណត់ហើយ"}
    if ckpt.get("status") == "stopped":
        return {"ok": False, "error": "ការងារនេះត្រូវបានបញ្ឈប់រួចហើយ"}

    goal = str(ckpt.get("goal") or "បន្តធ្វើការងារមុន").strip()
    chat_id = int(requester_chat_id or ckpt.get("chat_id") or 0)
    user_id = int(requester_user_id or ckpt.get("user_id") or chat_id)
    enq = enqueue_pc_task(
        goal=goal,
        chat_id=chat_id,
        user_id=user_id,
        heard_text=f"បន្តការងារ ({cid})",
        intent_type="desktop_task",
        max_steps_override=max(1, min(30, int(extra_steps or CONTINUATION_EXTRA_STEPS))),
        continuation_context={
            "checkpoint_id": cid,
            "prior_steps": int(ckpt.get("steps_done") or 0),
            "history_summary": list(ckpt.get("history_summary") or []),
            "created_files": list(ckpt.get("created_files") or []),
            "active_window": str(ckpt.get("active_window") or ""),
        },
    )
    if not enq.get("ok"):
        return enq

    ckpt["status"] = "resumed"
    ckpt["resumed_ts"] = _now()
    _kv_set_json(f"{_KEY_PREFIX_CKPT}{cid}", ckpt, ttl_sec=TASK_TTL_SEC)
    return {
        "ok": True,
        "checkpoint_id": cid,
        "task_id": enq["task_id"],
        "goal": goal,
        "extra_steps": int(extra_steps or CONTINUATION_EXTRA_STEPS),
        "online": enq.get("online", False),
    }


def stop_checkpoint(ckpt_id: str = "") -> Dict[str, Any]:
    """Marks a saved checkpoint as stopped when the user clicks `⏹ បញ្ឈប់ត្រឹមនេះ`."""
    state = _normalize_state(_kv_get_json(_KEY_STATE))
    cid = str(ckpt_id or state.get("last_checkpoint_id") or "").strip()
    if cid:
        ckpt = _kv_get_json(f"{_KEY_PREFIX_CKPT}{cid}")
        if isinstance(ckpt, dict):
            ckpt["status"] = "stopped"
            ckpt["stopped_ts"] = _now()
            _kv_set_json(f"{_KEY_PREFIX_CKPT}{cid}", ckpt, ttl_sec=600)
        if state.get("last_checkpoint_id") == cid:
            state["last_checkpoint_id"] = ""
            _kv_set_json(_KEY_STATE, state, ttl_sec=None)
    return {"ok": True, "checkpoint_id": cid}


def trigger_emergency_abort() -> Dict[str, Any]:
    """Sets immediate abort flag (`/pc_stop`) across running and queued tasks."""
    bundle = _kv_mget_json([_KEY_PENDING, _KEY_STATE])
    state = _normalize_state(bundle.get(_KEY_STATE))
    now = _now()
    active_tid = str(state.get("active_task_id") or "")
    state["abort_task_id"] = active_tid or "*"
    state["abort_all_before_ts"] = now
    state["last_task_activity_ts"] = now

    pending_items: List[Dict[str, Any]] = list(((bundle.get(_KEY_PENDING) or {}).get("items") or []))
    cleared_count = len(pending_items)
    _kv_set_json(_KEY_PENDING, {"items": []}, ttl_sec=TASK_TTL_SEC)
    if active_tid:
        active_task = _kv_get_json(f"{_KEY_PREFIX_TASK}{active_tid}") or {"task_id": active_tid}
        active_task["abort_requested"] = True
        active_task["status"] = "aborted"
        _kv_set_json(f"{_KEY_PREFIX_TASK}{active_tid}", active_task, ttl_sec=TASK_TTL_SEC)

    _kv_set_json(_KEY_STATE, state, ttl_sec=None)
    return {
        "ok": True,
        "aborted_task_id": active_tid,
        "cleared_pending": cleared_count,
    }


def set_pc_paused(paused: bool) -> Dict[str, Any]:
    state = _normalize_state(_kv_get_json(_KEY_STATE))
    state["paused"] = bool(paused)
    _kv_set_json(_KEY_STATE, state, ttl_sec=None)
    return {"ok": True, "paused": bool(paused)}


def set_pc_auto_send(enabled: bool) -> Dict[str, Any]:
    """Toggles Telegram Desktop auto-send without confirmation (`PC_AUTO_SEND_TELEGRAM`)."""
    state = _normalize_state(_kv_get_json(_KEY_STATE))
    state["auto_send_telegram"] = bool(enabled)
    _kv_set_json(_KEY_STATE, state, ttl_sec=None)
    return {"ok": True, "auto_send_telegram": bool(enabled)}


def get_pc_mode(user_id: Any) -> Dict[str, Any]:
    """Reads persistent Sticky PC Mode (`pc_mode:{user_id}`) from Upstash Redis / KV (default disabled)."""
    clean_uid = str(user_id or "").strip()
    if not clean_uid:
        return {"user_id": "", "enabled": False, "enabled_at": 0.0, "updated_at": 0.0}
    rec = _kv_get_json(f"{_KEY_PREFIX_PC_MODE}{clean_uid}")
    if not isinstance(rec, dict):
        return {"user_id": clean_uid, "enabled": False, "enabled_at": 0.0, "updated_at": 0.0}
    return {
        "user_id": str(rec.get("user_id") or clean_uid),
        "enabled": bool(rec.get("enabled", False)),
        "enabled_at": float(rec.get("enabled_at") or 0.0),
        "updated_at": float(rec.get("updated_at") or 0.0),
        "meta": rec.get("meta") if isinstance(rec.get("meta"), dict) else {},
    }


def set_pc_mode(user_id: Any, enabled: bool, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Persists Sticky PC Mode (`pc_mode:{user_id}`) in Upstash Redis / KV with NO short TTL."""
    clean_uid = str(user_id or "").strip()
    if not clean_uid:
        return {"user_id": "", "enabled": False, "enabled_at": 0.0, "updated_at": 0.0}
    now = _now()
    existing = _kv_get_json(f"{_KEY_PREFIX_PC_MODE}{clean_uid}") or {}
    merged_meta: Dict[str, Any] = {}
    if isinstance(existing.get("meta"), dict):
        merged_meta.update(existing["meta"])
    if isinstance(meta, dict):
        merged_meta.update(meta)

    prev_enabled_at = float(existing.get("enabled_at") or 0.0)
    enabled_at = (prev_enabled_at if (existing.get("enabled") and prev_enabled_at > 0.0) else now) if enabled else 0.0
    rec: Dict[str, Any] = {
        "user_id": clean_uid,
        "enabled": bool(enabled),
        "enabled_at": enabled_at,
        "updated_at": now,
        "meta": merged_meta,
    }
    _kv_set_json(f"{_KEY_PREFIX_PC_MODE}{clean_uid}", rec, ttl_sec=None)
    return rec


def create_confirmation_request(
    task_id: str,
    action: str,
    reason: str = "",
    ttl_sec: int = CONFIRM_TTL_SEC,
) -> Dict[str, Any]:
    confirm_id = f"cfm_{uuid.uuid4().hex[:10]}"
    now = _now()
    expires_at = now + float(max(5, int(ttl_sec)))
    rec = {
        "confirm_id": confirm_id,
        "task_id": str(task_id or "").strip(),
        "action": str(action or "").strip(),
        "reason": str(reason or "").strip()[:300],
        "status": "pending",
        "created_ts": now,
        "expires_at": expires_at,
    }
    _kv_set_json(f"{_KEY_PREFIX_CONFIRM}{confirm_id}", rec, ttl_sec=max(30, int(ttl_sec) + 30))
    return {"ok": True, "confirm_id": confirm_id, "expires_at": expires_at}


def resolve_confirmation(confirm_id: str, allow: bool) -> Dict[str, Any]:
    cid = str(confirm_id or "").strip()
    if not cid:
        return {"ok": False, "status": "invalid", "error": "Missing confirm_id"}
    rec = _kv_get_json(f"{_KEY_PREFIX_CONFIRM}{cid}")
    if not rec:
        return {"ok": False, "status": "expired", "error": "សំណើសុំបញ្ជាក់ផុតកំណត់ហើយ (Default: Deny)"}
    if _now() > float(rec.get("expires_at") or 0.0):
        rec["status"] = "denied"
        _kv_set_json(f"{_KEY_PREFIX_CONFIRM}{cid}", rec, ttl_sec=60)
        return {"ok": False, "status": "expired", "error": "ផុតកំណត់ 60 វិនាទីហើយ (Default: Deny)"}

    rec["status"] = "approved" if allow else "denied"
    rec["resolved_ts"] = _now()
    _kv_set_json(f"{_KEY_PREFIX_CONFIRM}{cid}", rec, ttl_sec=120)

    if not allow and rec.get("task_id"):
        task_obj = _kv_get_json(f"{_KEY_PREFIX_TASK}{rec['task_id']}") or {"task_id": rec["task_id"]}
        task_obj["abort_requested"] = True
        task_obj["status"] = "aborted"
        _kv_set_json(f"{_KEY_PREFIX_TASK}{rec['task_id']}", task_obj, ttl_sec=TASK_TTL_SEC)
        state = _normalize_state(_kv_get_json(_KEY_STATE))
        state["abort_task_id"] = rec["task_id"]
        _kv_set_json(_KEY_STATE, state, ttl_sec=None)

    return {"ok": True, "confirm_id": cid, "status": rec["status"], "task_id": rec.get("task_id", "")}


def claim_telegram_update_once(update_id: Any, ttl_sec: int = 300) -> bool:
    """
    Atomically claims a Telegram `update_id` (`SET tg_update:{update_id} 1 EX ttl NX`)
    to prevent duplicate replies on Telegram webhook retries.
    Returns True if this invocation should process the update, False if already claimed.
    Fails open (returns True) if `update_id` is None/empty or Upstash is unreachable.
    """
    if update_id is None or isinstance(update_id, bool):
        return True
    uid_str = str(update_id).strip()
    if not uid_str:
        return True
    key = f"tg_update:{uid_str}"
    ttl = max(10, int(ttl_sec))
    backend = resolve_queue_backend()
    if backend == "memory":
        return _kv_set_nx(key, {"claimed": 1}, ttl_sec=ttl)
    if backend == "upstash":
        try:
            res = _upstash_pipeline([["SET", key, "1", "EX", ttl, "NX"]])
            if res is None:
                return True
            return res[0] == "OK"
        except Exception as e:
            print(f"[TGUpdate Dedup Warning] {e}")
            return True
    return True


def get_task_and_confirm_state(task_id: str = "", confirm_id: str = "") -> Dict[str, Any]:
    keys = [_KEY_STATE]
    tid = str(task_id or "").strip()
    cid = str(confirm_id or "").strip()
    if tid:
        keys.append(f"{_KEY_PREFIX_TASK}{tid}")
    if cid:
        keys.append(f"{_KEY_PREFIX_CONFIRM}{cid}")

    bundle = _kv_mget_json(keys)
    state = _normalize_state(bundle.get(_KEY_STATE))
    task_obj = bundle.get(f"{_KEY_PREFIX_TASK}{tid}") if tid else None
    cfm_obj = bundle.get(f"{_KEY_PREFIX_CONFIRM}{cid}") if cid else None

    aborted = bool(is_task_aborted(tid, state, task_obj)) if tid else bool(state.get("abort_task_id") == "*")
    confirm_status = "none"
    if cid:
        if not cfm_obj:
            confirm_status = "expired"
        elif cfm_obj.get("status") == "pending" and _now() > float(cfm_obj.get("expires_at") or 0.0):
            confirm_status = "denied"
        else:
            confirm_status = str(cfm_obj.get("status") or "denied")

    return {
        "ok": True,
        "paused": bool(state.get("paused")),
        "auto_send_telegram": state.get("auto_send_telegram"),
        "abort": aborted,
        "task_status": str((task_obj or {}).get("status") or ("aborted" if aborted else "unknown")),
        "confirm_status": confirm_status,
        "recommended_poll_sec": ACTIVE_POLL_INTERVAL_SEC if (tid or cid) else get_recommended_poll_interval(state),
    }

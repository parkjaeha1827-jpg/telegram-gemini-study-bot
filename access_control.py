"""
access_control.py - 2-Step Passcode & Owner Approval Access Gate
==================================================================
Protects Bot features (`photo`, `document`, `voice`, `audio`, `video`, slash commands)
from unauthorized non-owner users while allowing plain casual conversation (`text`).

Security Guarantees:
- Never hardcodes any passcode in source; reads `BOT_ACCESS_PASSCODE` from env and compares
  using constant-time `hmac.compare_digest` (fail-closed when unset or empty).
- Never logs or prints raw passcodes.
- Always identifies callers strictly by Telegram `from.id` (`sender_id`), never `chat.id`.
- Owner identity (`PC_OWNER_TELEGRAM_ID`) alone retains access to `/pc`, `/pc_*`,
  Sticky PC Mode, `/approved_users`, and `/revoke` — approving a user unlocks standard
  Bot capabilities only, NEVER PC Control or Admin commands.
- Persists state in Upstash Redis via `pc_queue_adapter` (with thread-safe in-memory
  fallback for offline unit tests).
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import html as _html
import json
import os
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import pc_queue_adapter as _pqa


BOT_CAPABILITIES = [
    {
        "category": "system",
        "command": "/unlock",
        "aliases": [],
        "short_desc": "វាយលេខកូដស្នើសុំដោះសោមុខងារ Bot ទាំងអស់ (ត្រូវរង់ចាំម្ចាស់យល់ព្រម)",
        "usage": "/unlock <លេខកូដ>",
        "example": "/unlock <passcode>",
        "menu_visible": True,
        "priority": 90,
    },
]

_INDEX_LOCK = threading.RLock()

_KEY_APPROVED_PREFIX = "bot_access:approved:"
_KEY_APPROVED_INDEX = "bot_access:approved_index"
_KEY_PENDING_PREFIX = "bot_access:pending:"
_KEY_ATTEMPTS_PREFIX = "bot_access:attempts:"

_ALLOWED_LOCKED_COMMANDS = frozenset({"/start", "/help", "/unlock"})
_ALLOWED_LOCKED_CALLBACK_PREFIXES = ("help_cat:",)
_ICT_TZ = datetime.timezone(datetime.timedelta(hours=7))


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except (TypeError, ValueError):
        return default


def is_access_lock_enabled() -> bool:
    """Returns True by default; disabled ONLY when `BOT_ACCESS_LOCK_ENABLED=false|0|off|no`."""
    raw = (os.environ.get("BOT_ACCESS_LOCK_ENABLED") or "true").strip().lower()
    return raw not in ("false", "0", "off", "no")


def get_max_attempts() -> int:
    return _env_int("BOT_ACCESS_MAX_ATTEMPTS", 5, minimum=1)


def get_lockout_seconds() -> int:
    return _env_int("BOT_ACCESS_LOCKOUT_SECONDS", 900, minimum=10)


def get_pending_cooldown_seconds() -> int:
    return _env_int("BOT_ACCESS_PENDING_COOLDOWN", 600, minimum=10)


def get_pending_ttl_seconds() -> int:
    return _env_int("BOT_ACCESS_PENDING_TTL", 86400, minimum=60)


def get_owner_ids() -> List[str]:
    """Reads `PC_OWNER_TELEGRAM_ID` (fail-closed empty list if unset), stripping whitespace and quotes."""
    raw = (os.environ.get("PC_OWNER_TELEGRAM_ID") or "").strip()
    if not raw:
        return []
    out: List[str] = []
    for tok in raw.split(","):
        clean = tok.strip().strip('"').strip("'").strip()
        if clean:
            out.append(clean)
    return out


def _norm_uid(user_id: Any) -> str:
    if user_id is None or isinstance(user_id, bool):
        return ""
    s = str(user_id).strip()
    if not s or s.lower() == "none":
        return ""
    return s


def _live_signing_secret(bot_token: Optional[str] = None) -> str:
    tok = (bot_token if bot_token is not None else os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    return tok


def sign_live_access_params(
    user_id: Any,
    bot_token: Optional[str] = None,
    ttl_seconds: int = 86400,
) -> Dict[str, str]:
    """Builds HMAC-SHA256 signed query parameters (`u`, `exp`, `sig`) for `/live` Mini App URLs."""
    uid = _norm_uid(user_id)
    secret = _live_signing_secret(bot_token)
    if not uid or not secret:
        return {}
    exp = str(int(time.time()) + max(60, int(ttl_seconds)))
    msg = f"live:{uid}:{exp}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]
    return {"u": uid, "exp": exp, "sig": sig}


def verify_live_access_params(
    user_id: Any,
    exp: Any,
    sig: Any,
    bot_token: Optional[str] = None,
) -> str:
    """Verifies signed `/live` URL params (`u`, `exp`, `sig`) using constant-time HMAC comparison."""
    uid = _norm_uid(user_id)
    exp_s = str(exp or "").strip()
    sig_s = str(sig or "").strip().lower()
    secret = _live_signing_secret(bot_token)
    if not uid or not exp_s or not sig_s or not secret:
        return ""
    try:
        if int(exp_s) < int(time.time()):
            return ""
    except (TypeError, ValueError):
        return ""
    expected = hmac.new(secret.encode("utf-8"), f"live:{uid}:{exp_s}".encode("utf-8"), hashlib.sha256).hexdigest()[:32].lower()
    if hmac.compare_digest(sig_s, expected):
        return uid
    return ""


def verify_telegram_webapp_init_data(
    init_data: str,
    bot_token: Optional[str] = None,
    max_age_sec: int = 86400,
) -> str:
    """Verifies Telegram WebApp `initData` via official HMAC-SHA256 (`WebAppData`) and returns `user.id`."""
    raw = str(init_data or "").strip()
    secret = _live_signing_secret(bot_token)
    if not raw or not secret:
        return ""
    try:
        parsed = dict(urllib.parse.parse_qsl(raw, keep_blank_values=True))
    except Exception:
        return ""
    got_hash = str(parsed.pop("hash", "") or "").strip().lower()
    if not got_hash:
        return ""
    try:
        auth_date = int(str(parsed.get("auth_date") or "0").strip())
        if auth_date <= 0 or (int(time.time()) - auth_date) > max_age_sec:
            return ""
    except (TypeError, ValueError):
        return ""
    data_check = "\n".join(f"{k}={parsed[k]}" for k in sorted(parsed.keys()))
    secret_key = hmac.new(b"WebAppData", secret.encode("utf-8"), hashlib.sha256).digest()
    calc_hash = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest().lower()
    if not hmac.compare_digest(got_hash, calc_hash):
        return ""
    try:
        user_obj = json.loads(parsed.get("user") or "{}")
        return _norm_uid(user_obj.get("id"))
    except Exception:
        return ""


def authorize_live_request(
    headers: Optional[Any] = None,
    query_params: Optional[Dict[str, List[str]]] = None,
    bot_token: Optional[str] = None,
) -> Tuple[bool, str, str]:
    """
    Fail-closed access gate for `/live` and `/api/live-*` endpoints:
    - Allows ONLY Owner (`PC_OWNER_TELEGRAM_ID`) and Approved users (`is_user_approved`).
    - When `BOT_ACCESS_LOCK_ENABLED=false` or `PC_OWNER_TELEGRAM_ID` is unset (unconfigured local tests),
      returns `(True, ..., "")`.
    """
    if not is_access_lock_enabled():
        return True, "lock_disabled", ""
    if not get_owner_ids():
        return True, "owner_unconfigured", ""

    hdrs = headers or {}
    qp = query_params or {}

    def _get_hdr(name: str) -> str:
        if hasattr(hdrs, "get"):
            v = hdrs.get(name) or hdrs.get(name.lower())
            if v:
                return str(v).strip()
        for k, v in getattr(hdrs, "items", lambda: [])():
            if str(k).lower() == name.lower():
                return str(v).strip()
        return ""

    def _get_qp(name: str) -> str:
        vals = qp.get(name) or []
        return str(vals[0]).strip() if vals else ""

    init_data = _get_hdr("X-Telegram-Init-Data") or _get_qp("init_data")
    verified_uid = verify_telegram_webapp_init_data(init_data, bot_token=bot_token) if init_data else ""
    if not verified_uid:
        u_val = _get_hdr("X-Live-Auth-U") or _get_qp("u")
        exp_val = _get_hdr("X-Live-Auth-Exp") or _get_qp("exp")
        sig_val = _get_hdr("X-Live-Auth-Sig") or _get_qp("sig")
        if u_val and exp_val and sig_val:
            verified_uid = verify_live_access_params(u_val, exp_val, sig_val, bot_token=bot_token)

    if not verified_uid:
        return False, "missing_or_invalid_auth", ""
    if is_owner(verified_uid) or is_user_approved(verified_uid):
        return True, "authorized", verified_uid
    return False, "not_approved", verified_uid


def is_owner(user_id: Any) -> bool:
    """Checks strict Telegram `from.id` membership in `PC_OWNER_TELEGRAM_ID` (fail-closed)."""
    uid = _norm_uid(user_id)
    if not uid:
        return False
    owners = get_owner_ids()
    if not owners:
        return False
    return uid in owners


def is_passcode_configured() -> bool:
    """Returns True only when non-empty `BOT_ACCESS_PASSCODE` env var is configured."""
    return bool((os.environ.get("BOT_ACCESS_PASSCODE") or "").strip())


def verify_passcode(input_text: str) -> bool:
    """
    Constant-time verification against `BOT_ACCESS_PASSCODE`.
    Fail-closed: returns False if `BOT_ACCESS_PASSCODE` is unset or empty.
    """
    secret = (os.environ.get("BOT_ACCESS_PASSCODE") or "").strip()
    candidate = (input_text or "").strip()
    if not secret or not candidate:
        return False
    try:
        return hmac.compare_digest(candidate.encode("utf-8"), secret.encode("utf-8"))
    except Exception:
        return False


def _now_ict_str() -> str:
    return datetime.datetime.now(tz=_ICT_TZ).strftime("%Y-%m-%d %H:%M:%S ICT")


def is_user_approved(user_id: Any) -> bool:
    """Returns True if `user_id` has an active approval record in Redis/store."""
    uid = _norm_uid(user_id)
    if not uid:
        return False
    rec = _pqa._kv_get_json(f"{_KEY_APPROVED_PREFIX}{uid}")
    return bool(isinstance(rec, dict) and rec.get("approved") is True)


def _get_attempts_record(uid: str) -> Dict[str, Any]:
    raw = _pqa._kv_get_json(f"{_KEY_ATTEMPTS_PREFIX}{uid}")
    return raw if isinstance(raw, dict) else {}


def get_lockout_remaining_seconds(user_id: Any) -> int:
    uid = _norm_uid(user_id)
    if not uid:
        return 0
    rec = _get_attempts_record(uid)
    now = _pqa._now()
    locked_until = float(rec.get("locked_until") or 0.0)
    if locked_until > now:
        return int(round(locked_until - now))
    if int(rec.get("count") or 0) >= get_max_attempts():
        updated_ts = float(rec.get("updated_ts") or 0.0)
        rem = (updated_ts + float(get_lockout_seconds())) - now
        if rem > 0:
            return int(round(rem))
    return 0


def is_locked_out(user_id: Any) -> bool:
    return get_lockout_remaining_seconds(user_id) > 0


def record_failed_attempt(user_id: Any) -> Dict[str, Any]:
    """Increments failed passcode attempts for `user_id` with lockout TTL (`900s` default)."""
    uid = _norm_uid(user_id)
    max_att = get_max_attempts()
    lock_sec = get_lockout_seconds()
    if not uid:
        return {"count": 1, "remaining": max(0, max_att - 1), "locked": False, "lockout_seconds": lock_sec}

    now = _pqa._now()
    rec = _get_attempts_record(uid)
    prev_locked = float(rec.get("locked_until") or 0.0)
    if prev_locked > now:
        return {
            "count": int(rec.get("count") or max_att),
            "remaining": 0,
            "locked": True,
            "lockout_seconds": max(1, int(round(prev_locked - now))),
        }

    count = int(rec.get("count") or 0) + 1
    locked = count >= max_att
    locked_until = (now + float(lock_sec)) if locked else 0.0
    _pqa._kv_set_json(
        f"{_KEY_ATTEMPTS_PREFIX}{uid}",
        {
            "user_id": uid,
            "count": count,
            "locked_until": locked_until,
            "updated_ts": now,
        },
        ttl_sec=lock_sec,
    )
    return {
        "count": count,
        "remaining": max(0, max_att - count),
        "locked": locked,
        "lockout_seconds": lock_sec,
    }


def create_pending_request(
    user_id: Any,
    chat_id: Any = None,
    full_name: str = "",
    username: str = "",
) -> Dict[str, Any]:
    """
    Records a pending approval request for `user_id` (`TTL = 86400s`), enforcing a
    `BOT_ACCESS_PENDING_COOLDOWN` (600s default) so repeated valid entries do not spam Owner.
    """
    uid = _norm_uid(user_id)
    if not uid:
        return {"created": False, "reason": "invalid_user", "record": {}}

    now = _pqa._now()
    cooldown = get_pending_cooldown_seconds()
    key = f"{_KEY_PENDING_PREFIX}{uid}"
    existing = _pqa._kv_get_json(key)
    if isinstance(existing, dict):
        req_ts = float(existing.get("requested_ts") or 0.0)
        if req_ts > 0 and (now - req_ts) < float(cooldown):
            return {"created": False, "reason": "cooldown", "record": existing}

    clean_uname = (username or "").lstrip("@").strip()
    record = {
        "user_id": uid,
        "chat_id": str(chat_id).strip() if chat_id is not None else uid,
        "full_name": (full_name or "").strip(),
        "username": clean_uname,
        "requested_at": _now_ict_str(),
        "requested_ts": now,
    }
    _pqa._kv_set_json(key, record, ttl_sec=get_pending_ttl_seconds())
    return {"created": True, "reason": "ok", "record": record}


def _update_approved_index(uid: str, add: bool) -> None:
    with _INDEX_LOCK:
        idx_raw = _pqa._kv_get_json(_KEY_APPROVED_INDEX)
        ids = list(idx_raw.get("user_ids") or []) if isinstance(idx_raw, dict) else []
        clean_ids = [str(x).strip() for x in ids if str(x).strip()]
        if add:
            if uid not in clean_ids:
                clean_ids.append(uid)
        else:
            clean_ids = [x for x in clean_ids if x != uid]
        _pqa._kv_set_json(_KEY_APPROVED_INDEX, {"user_ids": clean_ids}, ttl_sec=None)


def approve_user(
    user_id: Any,
    full_name: str = "",
    username: str = "",
) -> Dict[str, Any]:
    """Marks `user_id` approved (persisted without short TTL), updates index, and clears pending/attempts."""
    uid = _norm_uid(user_id)
    if not uid:
        return {"ok": False, "user_id": ""}

    pending = _pqa._kv_get_json(f"{_KEY_PENDING_PREFIX}{uid}") or {}
    existing = _pqa._kv_get_json(f"{_KEY_APPROVED_PREFIX}{uid}") or {}
    eff_name = (full_name or pending.get("full_name") or existing.get("full_name") or "").strip()
    eff_uname = (username or pending.get("username") or existing.get("username") or "").lstrip("@").strip()
    target_chat = pending.get("chat_id") or uid

    rec = {
        "approved": True,
        "user_id": uid,
        "chat_id": str(target_chat).strip(),
        "full_name": eff_name,
        "username": eff_uname,
        "approved_at": _now_ict_str(),
    }
    ok = _pqa._kv_set_json(f"{_KEY_APPROVED_PREFIX}{uid}", rec, ttl_sec=None)
    _update_approved_index(uid, add=True)
    _pqa._kv_delete(f"{_KEY_PENDING_PREFIX}{uid}")
    _pqa._kv_delete(f"{_KEY_ATTEMPTS_PREFIX}{uid}")
    return {"ok": bool(ok), **rec}


def deny_user(user_id: Any) -> Dict[str, Any]:
    """Deletes pending approval request for `user_id` and returns removed user metadata."""
    uid = _norm_uid(user_id)
    if not uid:
        return {"ok": False, "user_id": ""}
    pending = _pqa._kv_get_json(f"{_KEY_PENDING_PREFIX}{uid}") or {}
    _pqa._kv_delete(f"{_KEY_PENDING_PREFIX}{uid}")
    return {
        "ok": True,
        "user_id": uid,
        "chat_id": str(pending.get("chat_id") or uid).strip(),
        "full_name": str(pending.get("full_name") or "").strip(),
        "username": str(pending.get("username") or "").lstrip("@").strip(),
    }


def revoke_user(user_id: Any) -> Dict[str, Any]:
    """Revokes approved status for `user_id`, updates `bot_access:approved_index`, and clears pending."""
    uid = _norm_uid(user_id)
    if not uid:
        return {"ok": False, "user_id": ""}
    existing = _pqa._kv_get_json(f"{_KEY_APPROVED_PREFIX}{uid}") or {}
    _pqa._kv_delete(f"{_KEY_APPROVED_PREFIX}{uid}")
    _pqa._kv_delete(f"{_KEY_PENDING_PREFIX}{uid}")
    _update_approved_index(uid, add=False)
    return {
        "ok": True,
        "was_approved": bool(isinstance(existing, dict) and existing.get("approved")),
        "user_id": uid,
        "chat_id": str(existing.get("chat_id") or uid).strip(),
        "full_name": str(existing.get("full_name") or "").strip(),
        "username": str(existing.get("username") or "").lstrip("@").strip(),
    }


def list_approved_users() -> List[Dict[str, Any]]:
    """Returns all currently approved users from `bot_access:approved_index` via batched `MGET`."""
    idx_raw = _pqa._kv_get_json(_KEY_APPROVED_INDEX)
    ids = [str(x).strip() for x in (idx_raw.get("user_ids") or []) if str(x).strip()] if isinstance(idx_raw, dict) else []
    if not ids:
        return []
    keys = [f"{_KEY_APPROVED_PREFIX}{uid}" for uid in ids]
    fetched = _pqa._kv_mget_json(keys)
    approved_list: List[Dict[str, Any]] = []
    stale_ids: List[str] = []
    for uid in ids:
        rec = fetched.get(f"{_KEY_APPROVED_PREFIX}{uid}")
        if isinstance(rec, dict) and rec.get("approved") is True:
            approved_list.append(rec)
        else:
            stale_ids.append(uid)
    for stale in stale_ids:
        _update_approved_index(stale, add=False)
    return approved_list


# ---------------------------------------------------------------------------
# Telegram Policy Helpers & Message/Callback Handlers
# ---------------------------------------------------------------------------

def is_command_allowed_while_locked(lower_cmd: str) -> bool:
    cmd = (lower_cmd or "").split("@", 1)[0].strip().lower()
    return cmd in _ALLOWED_LOCKED_COMMANDS


def is_callback_allowed_while_locked(data: str) -> bool:
    raw = (data or "").strip()
    return raw.startswith(_ALLOWED_LOCKED_CALLBACK_PREFIXES)


def _format_user_label_html(full_name: str, username: str, user_id: str) -> str:
    safe_name = _html.escape(full_name or "អ្នកប្រើប្រាស់")
    clean_u = (username or "").lstrip("@").strip()
    u_part = f" (@{_html.escape(clean_u)})" if clean_u else ""
    return f"<b>{safe_name}</b>{u_part} [<code>{_html.escape(str(user_id))}</code>]"


def _safe_dm_user(bot: Any, target_id: Any, text: str) -> bool:
    try:
        cid = int(str(target_id).strip())
    except (TypeError, ValueError):
        return False
    try:
        return bool(bot.send_message(cid, text, parse_mode="HTML"))
    except Exception:
        return False


def send_locked_feature_notice(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    feature_label: str = "",
) -> None:
    lbl = f" ({_html.escape(feature_label)})" if feature_label else ""
    msg = (
        f"🔒 <b>មុខងារនេះ{lbl}ត្រូវបានចាក់សោបណ្ដោះអាសន្ន</b>\n\n"
        "• អ្នកអាច<b>ជជែកលេងធម្មតា</b>ជាអក្សរបានជាធម្មតា។\n"
        "• ដើម្បីប្រើមុខងារផ្សេងៗ សូមវាយ <code>/unlock &lt;លេខកូដ&gt;</code> ហើយរង់ចាំម្ចាស់ Bot ចុចយល់ព្រម។"
    )
    bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")


def send_locked_start_or_help_notice(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    is_help: bool = False,
) -> None:
    title = "📖 <b>ជំនួយ Telegram Study Bot (របៀបជជែកធម្មតា)</b>" if is_help else "👋 <b>សួស្ដី! ស្វាគមន៍មកកាន់ Telegram Study Bot</b>"
    msg = (
        f"{title}\n\n"
        "💬 បច្ចុប្បន្នគណនីរបស់អ្នកអាចប្រើបានតែការ<b>តបឆាតជជែកលេងធម្មតា</b>ជាអក្សរប៉ុណ្ណោះ។\n"
        "🔑 ដើម្បីដោះសោមុខងារផ្សេងៗ (រូបភាព, លំហាត់ KaTeX, កូដ, PowerPoint, Word/PDF, សំឡេង...) "
        "សូមវាយ៖\n<code>/unlock &lt;លេខកូដសម្ងាត់&gt;</code>\n"
        "រួចរង់ចាំម្ចាស់ Bot ចុចយល់ព្រម។"
    )
    bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")


def _notify_owners_of_pending_request(bot: Any, record: Dict[str, Any]) -> int:
    owners = get_owner_ids()
    if not owners:
        return 0
    uid = str(record.get("user_id") or "")
    full_name = str(record.get("full_name") or "").strip() or "មិនមានឈ្មោះ"
    uname = str(record.get("username") or "").lstrip("@").strip()
    uname_disp = f"@{_html.escape(uname)}" if uname else "គ្មាន"
    req_time = _html.escape(str(record.get("requested_at") or _now_ict_str()))

    owner_msg = (
        "🔔 <b>មានសំណើសុំដោះសោ Bot ថ្មី!</b>\n\n"
        f"👤 <b>ឈ្មោះពេញ៖</b> {_html.escape(full_name)}\n"
        f"🔗 <b>Username៖</b> {uname_disp}\n"
        f"🆔 <b>User ID៖</b> <code>{_html.escape(uid)}</code>\n"
        f"🕒 <b>ម៉ោង៖</b> <code>{req_time}</code>\n\n"
        "សូមចុចប៊ូតុងខាងក្រោមដើម្បីអនុញ្ញាត ឬបដិសេធ "
        f"(ឬវាយ <code>/approve {_html.escape(uid)}</code> | <code>/deny {_html.escape(uid)}</code>)៖"
    )
    markup = {
        "inline_keyboard": [
            [
                {"text": "✅ យល់ព្រម", "callback_data": f"access_approve:{uid}"},
                {"text": "❌ បដិសេធ", "callback_data": f"access_deny:{uid}"},
            ]
        ]
    }
    sent_count = 0
    for oid in owners:
        try:
            target_cid = int(oid)
        except (TypeError, ValueError):
            continue
        try:
            if bot.send_message(target_cid, owner_msg, reply_markup=markup, parse_mode="HTML"):
                sent_count += 1
        except Exception as e:
            print(f"[AccessControl Owner Notify Error] owner={oid}: {e}")
    return sent_count


def _try_delete_passcode_message(bot: Any, chat_id: int, message_id: Optional[int]) -> None:
    if not message_id:
        return
    if hasattr(bot, "delete_message"):
        try:
            bot.delete_message(chat_id, int(message_id))
        except Exception:
            pass


def handle_unlock_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    user_id: Any = None,
    full_name: str = "",
    username: str = "",
    direct_passcode: bool = False,
) -> bool:
    """
    Processes `/unlock <passcode>` or direct passcode message using `from.id` (`user_id`).
    Never leaks or logs the passcode value.
    """
    uid = _norm_uid(user_id)
    if is_owner(uid):
        bot.send_message(
            chat_id,
            "👑 អ្នកជាម្ចាស់ Bot (Owner) ដែលអាចប្រើបានគ្រប់មុខងារទាំងអស់ស្រាប់ហើយ។",
            reply_to_message_id=message_id,
        )
        return True

    if is_user_approved(uid):
        bot.send_message(
            chat_id,
            "✅ គណនីរបស់អ្នកត្រូវបានដោះសោរួចហើយ! អ្នកអាចប្រើមុខងារ Bot ទាំងអស់បានជាធម្មតា។",
            reply_to_message_id=message_id,
        )
        return True

    if direct_passcode:
        candidate = (raw_text or "").strip()
    else:
        parts = (raw_text or "").strip().split(None, 1)
        candidate = parts[1].strip() if len(parts) > 1 else ""

    if not is_passcode_configured():
        bot.send_message(
            chat_id,
            "⚠️ មុខងារដោះសោមិនទាន់ត្រូវបានបើកដំណើរការនៅលើ Server នៅឡើយទេ (មិនទាន់កំណត់លេខកូដ)។",
            reply_to_message_id=message_id,
        )
        return True

    if not candidate:
        bot.send_message(
            chat_id,
            "🔑 សូមវាយលេខកូដតាមទម្រង់៖ <code>/unlock &lt;លេខកូដ&gt;</code>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    # Delete user's message containing a passcode attempt when possible (protects group screens)
    _try_delete_passcode_message(bot, chat_id, message_id)
    reply_target = None  # Original message may be deleted; send standalone reply cleanly

    if is_locked_out(uid):
        rem_sec = get_lockout_remaining_seconds(uid)
        rem_min = max(1, (rem_sec + 59) // 60)
        bot.send_message(
            chat_id,
            f"⏳ អ្នកបានវាយលេខកូដខុសច្រើនដងពេក! សូមរង់ចាំប្រហែល <b>{rem_min} នាទី</b> (15 នាទី) មុនពេលសាកល្បងម្ដងទៀត។",
            parse_mode="HTML",
        )
        return True

    if not verify_passcode(candidate):
        attempt_info = record_failed_attempt(uid)
        if attempt_info.get("locked"):
            bot.send_message(
                chat_id,
                "❌ លេខកូដមិនត្រឹមត្រូវទេ! អ្នកបានវាយខុស ៥ ដងជាប់គ្នា — សូមរង់ចាំ ១៥ នាទីទើបអាចសាកល្បងម្ដងទៀតបាន។",
            )
        else:
            rem = int(attempt_info.get("remaining") or 0)
            bot.send_message(
                chat_id,
                f"❌ លេខកូដមិនត្រឹមត្រូវទេ (នៅសល់ឱកាស {rem} ដងទៀត)។",
            )
        return True

    req = create_pending_request(uid, chat_id=chat_id, full_name=full_name, username=username)
    if not req.get("created") and req.get("reason") == "cooldown":
        bot.send_message(
            chat_id,
            "⏳ សំណើរបស់អ្នកកំពុងរង់ចាំម្ចាស់ Bot ពិនិត្យ និងចុចយល់ព្រមនៅឡើយ — សូមរង់ចាំបន្តិចសិន។",
        )
        return True

    _notify_owners_of_pending_request(bot, req.get("record") or {})
    bot.send_message(
        chat_id,
        "⏳ លេខកូដត្រឹមត្រូវ! សំណើត្រូវបានផ្ញើទៅម្ចាស់ Bot ហើយ — សូមរង់ចាំម្ចាស់ចុចយល់ព្រម។",
        reply_to_message_id=reply_target,
    )
    return True


def _safe_answer_callback(bot: Any, cq_id: str, text: str = "", show_alert: bool = False) -> bool:
    if not cq_id or not hasattr(bot, "answer_callback_query"):
        return False
    try:
        res = bot.answer_callback_query(cq_id, text=text, show_alert=show_alert)
        return True if res is None else bool(res)
    except Exception as exc:
        print(f"[AccessCallback Answer Error] {exc}", flush=True)
        return False


def _edit_or_send_owner_confirmation(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    html_text: str,
    plain_text: str,
    reply_markup: Optional[Dict[str, Any]] = None,
) -> bool:
    """Updates owner confirmation message via HTML edit, plain-text edit fallback, or standalone send_message."""
    if message_id and hasattr(bot, "edit_message_text"):
        try:
            ok_edit = bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=html_text,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
            if ok_edit:
                return True
        except Exception as exc:
            print(f"[AccessCallback HTML Edit Fallback] {exc}")
        try:
            ok_plain = bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=plain_text,
                reply_markup=reply_markup,
                parse_mode=None,
            )
            if ok_plain:
                return True
        except Exception as exc:
            print(f"[AccessCallback Plain Edit Fallback] {exc}")

    try:
        if bot.send_message(chat_id, html_text, reply_markup=reply_markup, parse_mode="HTML"):
            return True
    except Exception as exc:
        print(f"[AccessCallback HTML Send Fallback] {exc}")
    try:
        return bool(bot.send_message(chat_id, plain_text, reply_markup=reply_markup, parse_mode=None))
    except Exception as exc:
        print(f"[AccessCallback Plain Send Fallback] {exc}")
        return False


def handle_access_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
    user_id: Any = None,
) -> bool:
    """Handles `access_approve:{uid}`, `access_deny:{uid}`, `access_revoke:{uid}` (Owner-Only)."""
    raw = (data or "").strip()
    if not raw.startswith(("access_approve:", "access_deny:", "access_revoke:")):
        return False

    actor_str = _norm_uid(user_id)
    action, target_raw = raw.split(":", 1)
    target_uid = _norm_uid(target_raw)

    if not is_owner(user_id):
        a_ok = _safe_answer_callback(
            bot,
            cq_id,
            text="⛔ បដិសេធសិទ្ធិ៖ មានតែម្ចាស់ Bot ម្នាក់គត់ទើបអាចចុចប៊ូតុងនេះបាន!",
            show_alert=True,
        )
        print(
            f"[AccessCallback] action={action} target={target_uid} redis_ok=False ans_ok={a_ok} edit_ok=False dm_ok=False err=not_owner",
            flush=True,
        )
        return True

    if not target_uid:
        a_ok = _safe_answer_callback(bot, cq_id, text="⚠️ User ID មិនត្រឹមត្រូវទេ", show_alert=True)
        print(
            f"[AccessCallback] action={action} target= redis_ok=False ans_ok={a_ok} edit_ok=False dm_ok=False err=invalid_target",
            flush=True,
        )
        return True

    try:
        if action == "access_approve":
            info = approve_user(target_uid)
            r_ok = bool(info.get("ok"))
            if not r_ok:
                a_ok = _safe_answer_callback(bot, cq_id, text="⚠️ មិនអាចរក្សាទុកការយល់ព្រមក្នុង Redis បានទេ!", show_alert=True)
                print(
                    f"[AccessCallback] action={action} target={target_uid} redis_ok=False ans_ok={a_ok} edit_ok=False dm_ok=False err=store_write_failed",
                    flush=True,
                )
                return True
            a_ok = _safe_answer_callback(bot, cq_id, text="✅ បានយល់ព្រមរួចរាល់!")
            full_name = str(info.get("full_name", "") or "").strip()
            uname = str(info.get("username", "") or "").lstrip("@").strip()
            lbl = _format_user_label_html(full_name, uname, target_uid)
            plain_lbl = f"{full_name or 'អ្នកប្រើប្រាស់'}" + (f" (@{uname})" if uname else "") + f" [{target_uid}]"
            approved_at = str(info.get("approved_at") or _now_ict_str())
            html_txt = (
                f"✅ <b>បានយល់ព្រម</b>\n\n"
                f"👤 អ្នកប្រើ៖ {lbl}\n"
                f"🕒 ម៉ោង៖ <code>{_html.escape(approved_at)}</code>\n"
                "🔓 អនុញ្ញាតឱ្យប្រើមុខងារ Bot ទាំងអស់ (លើកលែង /pc)។"
            )
            plain_txt = (
                f"✅ បានយល់ព្រម\n\n"
                f"👤 អ្នកប្រើ៖ {plain_lbl}\n"
                f"🕒 ម៉ោង៖ {approved_at}\n"
                "🔓 អនុញ្ញាតឱ្យប្រើមុខងារ Bot ទាំងអស់ (លើកលែង /pc)។"
            )
            e_ok = _edit_or_send_owner_confirmation(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                html_text=html_txt,
                plain_text=plain_txt,
                reply_markup={"inline_keyboard": [[{"text": "🔒 ចាក់សោវិញ", "callback_data": f"access_revoke:{target_uid}"}]]},
            )
            d_ok = _safe_dm_user(
                bot,
                target_uid,
                "🎉 <b>ម្ចាស់ Bot បានយល់ព្រមលើសំណើរបស់អ្នកហើយ!</b>\n"
                "ឥឡូវនេះអ្នកអាចប្រើសមត្ថភាព Bot ទាំងអស់ (រូបភាព, លំហាត់ KaTeX, កូដ, PowerPoint, Word/PDF, /live...) បានជាធម្មតា។",
            )
            print(
                f"[AccessCallback] action={action} target={target_uid} redis_ok={r_ok} ans_ok={a_ok} edit_ok={e_ok} dm_ok={d_ok} err=",
                flush=True,
            )
            return True

        if action == "access_deny":
            info = deny_user(target_uid)
            r_ok = bool(info.get("ok"))
            a_ok = _safe_answer_callback(bot, cq_id, text="❌ បានបដិសេធសំណើ")
            full_name = str(info.get("full_name", "") or "").strip()
            uname = str(info.get("username", "") or "").lstrip("@").strip()
            lbl = _format_user_label_html(full_name, uname, target_uid)
            plain_lbl = f"{full_name or 'អ្នកប្រើប្រាស់'}" + (f" (@{uname})" if uname else "") + f" [{target_uid}]"
            e_ok = _edit_or_send_owner_confirmation(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                html_text=f"❌ <b>បានបដិសេធ</b>\n\n👤 សំណើរបស់៖ {lbl}",
                plain_text=f"❌ បានបដិសេធ\n\n👤 សំណើរបស់៖ {plain_lbl}",
                reply_markup={"inline_keyboard": []},
            )
            d_ok = _safe_dm_user(
                bot,
                target_uid,
                "❌ សុំទោស សំណើដោះសោរបស់អ្នកត្រូវបានម្ចាស់ Bot បដិសេធ។ អ្នកនៅតែអាចតបឆាតជជែកលេងធម្មតាបាន។",
            )
            print(
                f"[AccessCallback] action={action} target={target_uid} redis_ok={r_ok} ans_ok={a_ok} edit_ok={e_ok} dm_ok={d_ok} err=",
                flush=True,
            )
            return True

        if action == "access_revoke":
            info = revoke_user(target_uid)
            r_ok = bool(info.get("ok"))
            a_ok = _safe_answer_callback(bot, cq_id, text="🔒 បានចាក់សោវិញរួចរាល់!")
            full_name = str(info.get("full_name", "") or "").strip()
            uname = str(info.get("username", "") or "").lstrip("@").strip()
            lbl = _format_user_label_html(full_name, uname, target_uid)
            plain_lbl = f"{full_name or 'អ្នកប្រើប្រាស់'}" + (f" (@{uname})" if uname else "") + f" [{target_uid}]"
            e_ok = _edit_or_send_owner_confirmation(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                html_text=f"🔒 <b>បានចាក់សោវិញ</b>\n\n👤 អ្នកប្រើ៖ {lbl} ត្រូវបានដកសិទ្ធិប្រើមុខងារ Bot ហើយ។",
                plain_text=f"🔒 បានចាក់សោវិញ\n\n👤 អ្នកប្រើ៖ {plain_lbl} ត្រូវបានដកសិទ្ធិប្រើមុខងារ Bot ហើយ។",
                reply_markup={"inline_keyboard": []},
            )
            d_ok = _safe_dm_user(
                bot,
                target_uid,
                "🔒 សិទ្ធិប្រើប្រាស់មុខងារពិសេសរបស់អ្នកត្រូវបានចាក់សោវិញ — គណនីរបស់អ្នកត្រឡប់មករបៀបជជែកធម្មតាវិញហើយ។",
            )
            print(
                f"[AccessCallback] action={action} target={target_uid} redis_ok={r_ok} ans_ok={a_ok} edit_ok={e_ok} dm_ok={d_ok} err=",
                flush=True,
            )
            return True
    except Exception as exc:
        a_ok = _safe_answer_callback(bot, cq_id, text=f"⚠️ មានបញ្ហា៖ {type(exc).__name__}", show_alert=True)
        print(
            f"[AccessCallback] action={action} target={target_uid} redis_ok=False ans_ok={a_ok} edit_ok=False dm_ok=False err={type(exc).__name__}:{exc}",
            flush=True,
        )
        return True

    return False


def handle_approved_users_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    user_id: Any = None,
) -> bool:
    """Owner-only `/approved_users` (and `/access_list`): lists approved users with revoke buttons."""
    if not is_owner(user_id):
        bot.send_message(
            chat_id,
            "⛔ <b>បដិសេធសិទ្ធិ៖</b> មុខងារ <code>/approved_users</code> សម្រាប់តែម្ចាស់ Bot ម្នាក់គត់!",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    users = list_approved_users()
    if not users:
        bot.send_message(
            chat_id,
            "📋 <b>បញ្ជីអ្នកប្រើដែលបានអនុញ្ញាត</b>\n\nមិនទាន់មានអ្នកប្រើណាម្នាក់ត្រូវបានដោះសោនៅឡើយទេ។",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    lines = [f"📋 <b>បញ្ជីអ្នកប្រើដែលបានអនុញ្ញាត ({len(users)} នាក់)៖</b>\n"]
    kb_rows: List[List[Dict[str, str]]] = []
    for idx, u in enumerate(users, 1):
        uid = str(u.get("user_id") or "")
        fname = str(u.get("full_name") or "").strip() or "អ្នកប្រើប្រាស់"
        uname = str(u.get("username") or "").lstrip("@").strip()
        lbl = _format_user_label_html(fname, uname, uid)
        lines.append(f"{idx}. {lbl}")
        if len(users) < 10 and uid:
            btn_name = (f"@{uname}" if uname else fname)[:18]
            kb_rows.append([{"text": f"🔒 ចាក់សោវិញ {btn_name} ({uid})", "callback_data": f"access_revoke:{uid}"}])

    lines.append("\n💡 គ្រប់គ្រងតាមពាក្យបញ្ជា៖ <code>/approve USER_ID</code> | <code>/deny USER_ID</code> | <code>/revoke USER_ID</code>")
    markup = {"inline_keyboard": kb_rows} if kb_rows else None
    bot.send_message(
        chat_id,
        "\n".join(lines),
        reply_to_message_id=message_id,
        reply_markup=markup,
        parse_mode="HTML",
    )
    return True


def handle_revoke_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    user_id: Any = None,
) -> bool:
    """Owner-only `/revoke <user_id>`: immediately revokes user access."""
    if not is_owner(user_id):
        bot.send_message(
            chat_id,
            "⛔ <b>បដិសេធសិទ្ធិ៖</b> មុខងារ <code>/revoke</code> សម្រាប់តែម្ចាស់ Bot ម្នាក់គត់!",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    parts = (raw_text or "").strip().split()
    target_uid = _norm_uid(parts[1]) if len(parts) >= 2 else ""
    if not target_uid:
        bot.send_message(
            chat_id,
            "ℹ️ សូមបញ្ជាក់ User ID៖ <code>/revoke &lt;USER_ID&gt;</code>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    info = revoke_user(target_uid)
    lbl = _format_user_label_html(info.get("full_name", ""), info.get("username", ""), target_uid)
    bot.send_message(
        chat_id,
        f"🔒 <b>បានចាក់សោអ្នកប្រើវិញរួចរាល់៖</b> {lbl}",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )
    _safe_dm_user(
        bot,
        target_uid,
        "🔒 សិទ្ធិប្រើប្រាស់មុខងារពិសេសរបស់អ្នកត្រូវបានចាក់សោវិញ — គណនីរបស់អ្នកត្រឡប់មករបៀបជជែកធម្មតាវិញហើយ។",
    )
    return True


def handle_approve_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    user_id: Any = None,
) -> bool:
    """Owner-only `/approve <user_id>`: text fallback approving a user cleanly."""
    if not is_owner(user_id):
        bot.send_message(
            chat_id,
            "⛔ <b>បដិសេធសិទ្ធិ៖</b> មុខងារ <code>/approve</code> សម្រាប់តែម្ចាស់ Bot ម្នាក់គត់!",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    parts = (raw_text or "").strip().split()
    target_uid = _norm_uid(parts[1]) if len(parts) >= 2 else ""
    if not target_uid:
        bot.send_message(
            chat_id,
            "ℹ️ សូមបញ្ជាក់ User ID៖ <code>/approve &lt;USER_ID&gt;</code>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    info = approve_user(target_uid)
    r_ok = bool(info.get("ok"))
    if not r_ok:
        bot.send_message(
            chat_id,
            "⚠️ មិនអាចរក្សាទុកការយល់ព្រមក្នុង Redis បានទេ។ សូមព្យាយាមម្ដងទៀត។",
            reply_to_message_id=message_id,
        )
        print(f"[AccessCmd] action=/approve target={target_uid} redis_ok=False dm_ok=False", flush=True)
        return True

    lbl = _format_user_label_html(info.get("full_name", ""), info.get("username", ""), target_uid)
    bot.send_message(
        chat_id,
        (
            f"✅ <b>បានយល់ព្រម (តាមពាក្យបញ្ជា)</b>\n\n"
            f"👤 អ្នកប្រើ៖ {lbl}\n"
            "🔓 អនុញ្ញាតឱ្យប្រើមុខងារ Bot ទាំងអស់ (លើកលែង /pc)។"
        ),
        reply_to_message_id=message_id,
        reply_markup={"inline_keyboard": [[{"text": "🔒 ចាក់សោវិញ", "callback_data": f"access_revoke:{target_uid}"}]]},
        parse_mode="HTML",
    )
    d_ok = _safe_dm_user(
        bot,
        target_uid,
        "🎉 <b>ម្ចាស់ Bot បានយល់ព្រមលើសំណើរបស់អ្នកហើយ!</b>\n"
        "ឥឡូវនេះអ្នកអាចប្រើសមត្ថភាព Bot ទាំងអស់ (រូបភាព, លំហាត់ KaTeX, កូដ, PowerPoint, Word/PDF, /live...) បានជាធម្មតា។",
    )
    print(f"[AccessCmd] action=/approve target={target_uid} redis_ok=True dm_ok={d_ok}", flush=True)
    return True


def handle_deny_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    user_id: Any = None,
) -> bool:
    """Owner-only `/deny <user_id>`: text fallback rejecting a pending access request."""
    if not is_owner(user_id):
        bot.send_message(
            chat_id,
            "⛔ <b>បដិសេធសិទ្ធិ៖</b> មុខងារ <code>/deny</code> សម្រាប់តែម្ចាស់ Bot ម្នាក់គត់!",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    parts = (raw_text or "").strip().split()
    target_uid = _norm_uid(parts[1]) if len(parts) >= 2 else ""
    if not target_uid:
        bot.send_message(
            chat_id,
            "ℹ️ សូមបញ្ជាក់ User ID៖ <code>/deny &lt;USER_ID&gt;</code>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    info = deny_user(target_uid)
    lbl = _format_user_label_html(info.get("full_name", ""), info.get("username", ""), target_uid)
    bot.send_message(
        chat_id,
        f"❌ <b>បានបដិសេធសំណើ៖</b> {lbl}",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )
    d_ok = _safe_dm_user(
        bot,
        target_uid,
        "❌ សុំទោស សំណើដោះសោរបស់អ្នកត្រូវបានម្ចាស់ Bot បដិសេធ។ អ្នកនៅតែអាចតបឆាតជជែកលេងធម្មតាបាន។",
    )
    print(f"[AccessCmd] action=/deny target={target_uid} redis_ok=True dm_ok={d_ok}", flush=True)
    return True

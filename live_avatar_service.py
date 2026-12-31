"""
live_avatar_service.py - Hands-Free Live AI Call (Human Portraits + D-ID Talking-Head + Groq Backup)
====================================================================================================
Standalone, fast-cold-start module for the daily Vercel Telegram Bot (`C:\\Users\\PC\\DARA`).
Follows AGENTS.md strictly:
- Pure Python stdlib at top-level; lazy imports of `gemini_key_manager`, `http_client`,
  `model_config`, `access_control`, `talking_head`, and `edge_tts` inside handlers.
- Strict Telegram WebApp `initData` HMAC-SHA256 verification on `/api/live/turn`, `/api/live/reply`,
  `/api/live/tts`, `/api/live/chat`, and `/api/live/diag`.
- Default Front-Facing Studio Human Portraits (`assets/avatars/avatar_male.jpg` & `avatar_female.jpg`)
  served cleanly via `GET /api/live/avatar-image?gender=male|female` (ready for D-ID Talking-Head
  out of the box!) + smooth 2.5D Living Portrait animation & equalizer bar (NO ugly primitive Three.js
  spheres!). Three.js `GLTFLoader` is used ONLY when user uploads a real `.glb` 3D avatar.
- Honest 429 Classification (`daily_quota` vs `rpm`, retry_after=15s) + Full Groq Free Backup
  (`GROQ_API_KEY`: `whisper-large-v3-turbo` `language="km"` + `llama-3.3-70b-versatile` ->
  `llama-3.1-8b-instant`, also supports `LIVE_LLM_PRIORITY=groq`).
- Default Voice Mode = `⚡ រហ័ស` (`edge-tts` MP3, 0 Gemini TTS quota); `🎙️ ធម្មជាតិ` silently falls
  back to `edge-tts` MP3 on any Gemini TTS 429/403/timeout. D-ID 429/402/timeout (>9s) silently falls
  back to 2.5D Living Portrait + MP3 audio (NEVER fails the turn!).
- Clean single-place countdown UI + `🩺` Status Diagnostics button (`GET /api/live/diag`) + Hybrid
  Browser `SpeechRecognition` (`km-KH`) + 100% isolated `live_avatar_male` / `live_avatar_female`
  storage + zero `innerHTML` (100% `textContent`).
"""

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import io
import json
import os
import re
import threading
import time
import urllib.parse
import uuid
import wave
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Auto-Discovery Metadata (`help_registry.py`) & Constants
# ---------------------------------------------------------------------------

BOT_CAPABILITIES = [
    {
        "category": "ai",
        "command": "/avatar",
        "aliases": [],
        "short_desc": "បើកផ្ទាំង Live AI Avatar Call (រូបមនុស្សស្អាតប្រុស/ស្រី + Upload រូប/.glb + សំឡេងរហ័ស)",
        "usage": "/live ឬ /avatar",
        "example": "/live",
        "menu_visible": False,
        "priority": 22,
    },
]

_ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
_AVATAR_ASSET_DIR = os.path.join(_ROOT_DIR, "assets", "avatars")
_AVATAR_BYTES_CACHE: Dict[str, bytes] = {}

MAX_AUDIO_BYTES = int(2.5 * 1024 * 1024)  # 2.5 MB
MAX_HISTORY_TURNS = 4
LIVE_TURN_MAX_OUTPUT_TOKENS = 512
LIVE_MAX_OUTPUT_TOKENS = 1024  # Backward-compatible default for /api/live/reply
LIVE_LLM_BUDGET_SEC = 18.0
GEMINI_TTS_TIMEOUT_SEC = 4.5
DID_TURN_TIMEOUT_SEC = 9.0
TTS_TIMEOUT_SEC = 7.5
LIVE_REDIS_COOLDOWN_SEC = 65
LIVE_MODEL_404_COOLDOWN_SEC = 86400  # 1 day for missing model
LIVE_KEY_403_COOLDOWN_SEC = 1800     # 30 min for invalid/forbidden key
EDGE_TTS_RATE = "+6%"

ALLOWED_AUDIO_MIMES = frozenset({
    "audio/webm",
    "audio/mp4",
    "audio/ogg",
    "audio/wav",
    "audio/mpeg",
})

GEMINI_NATIVE_VOICES: Dict[str, Tuple[str, ...]] = {
    "male": ("Charon", "Orus", "Puck"),
    "female": ("Aoede", "Kore", "Zephyr"),
}

DEFAULT_GEMINI_VOICE: Dict[str, str] = {
    "male": "Charon",
    "female": "Aoede",
}

EDGE_FALLBACK_VOICES: Dict[str, str] = {
    "male": "km-KH-PisethNeural",
    "female": "km-KH-SreymomNeural",
}

# Backward-compatible alias
KHMER_NEURAL_VOICES: Dict[str, str] = dict(EDGE_FALLBACK_VOICES)

GEMINI_TTS_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash-preview-tts",
)

# Full Live Chat Model Fallback Chain (fast + stable, separate from Poetry Engine!)
LIVE_AVATAR_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
)

GROQ_CHAT_MODELS: Tuple[str, ...] = (
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
)

VALID_EMOTIONS = frozenset({"happy", "thinking", "calm", "explaining"})

_LOCALHOST_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})

_NATURAL_LIVE_TRIGGERS: Tuple[str, ...] = (
    "live chat",
    "live avatar",
    "និយាយផ្ទាល់",
    "បើក avatar",
    "បើក live",
    "បើកlive",
)

_EMOJI_STRIP_RE = re.compile(
    "["
    "\U0001F300-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\u2600-\u27BF"
    "\uFE0F\u200D"
    "]+",
    flags=re.UNICODE,
)
_MD_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```", flags=re.MULTILINE)
_MD_INLINE_CODE_RE = re.compile(r"`([^`]*)`")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_SYMBOLS_RE = re.compile(r"[*_#~>|]+")
_PCM_RATE_RE = re.compile(r"rate\s*=\s*(\d{4,6})", flags=re.IGNORECASE)


# ---------------------------------------------------------------------------
# Default Clean Human Portrait Asset Serving (`assets/avatars/avatar_{gender}.jpg`)
# ---------------------------------------------------------------------------

def get_default_avatar_image_bytes(gender: str = "female") -> Tuple[bytes, str]:
    """
    Loads the default clean front-facing studio human portrait (`avatar_male.jpg` or
    `avatar_female.jpg`) from `assets/avatars/` with in-memory caching.
    Returns `(image_bytes, mime_type)`.
    """
    g = "male" if str(gender or "").strip().lower() == "male" else "female"
    cached = _AVATAR_BYTES_CACHE.get(g)
    if cached:
        return cached, "image/jpeg"

    fname = "avatar_male.jpg" if g == "male" else "avatar_female.jpg"
    fpath = os.path.join(_AVATAR_ASSET_DIR, fname)
    if os.path.isfile(fpath):
        try:
            with open(fpath, "rb") as fh:
                raw = fh.read()
            if raw:
                _AVATAR_BYTES_CACHE[g] = raw
                return raw, "image/jpeg"
        except Exception:
            pass
    return b"", "image/jpeg"


# ---------------------------------------------------------------------------
# Safe Runtime Diagnostics & Shared Upstash Redis Key Rotation / Cooldown
# ---------------------------------------------------------------------------

_LIVE_ROT_LOCK = threading.Lock()
_LIVE_MEM_RR: int = 0
_LIVE_MEM_CD: Dict[str, float] = {}
_LIVE_DIAG_STATE: Dict[str, Any] = {
    "last_error_source": "none",
    "last_error_kind": "",
    "last_model_used": "",
    "last_status": "OK",
    "last_turn_ts": 0,
}


def reset_live_rotation_state() -> None:
    """Clears local in-memory rotation, cooldown & diagnostic state (for deterministic unit tests)."""
    global _LIVE_MEM_RR
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_RR = 0
        _LIVE_MEM_CD.clear()
        _LIVE_DIAG_STATE["last_error_source"] = "none"
        _LIVE_DIAG_STATE["last_error_kind"] = ""
        _LIVE_DIAG_STATE["last_model_used"] = ""
        _LIVE_DIAG_STATE["last_status"] = "OK"
        _LIVE_DIAG_STATE["last_turn_ts"] = 0


def _record_diag(
    error_source: Optional[str] = None,
    error_kind: Optional[str] = None,
    model_used: Optional[str] = None,
    status_label: Optional[str] = None,
) -> None:
    with _LIVE_ROT_LOCK:
        if error_source is not None:
            _LIVE_DIAG_STATE["last_error_source"] = str(error_source)[:32]
        if error_kind is not None:
            _LIVE_DIAG_STATE["last_error_kind"] = str(error_kind)[:32]
        if model_used is not None:
            _LIVE_DIAG_STATE["last_model_used"] = str(model_used)[:48]
        if status_label is not None:
            _LIVE_DIAG_STATE["last_status"] = str(status_label)[:48]
        _LIVE_DIAG_STATE["last_turn_ts"] = int(time.time())


def _get_upstash_redis_config() -> Tuple[str, str]:
    url = (
        os.environ.get("UPSTASH_REDIS_REST_URL")
        or os.environ.get("KV_REST_API_URL")
        or ""
    ).strip().rstrip("/")
    tok = (
        os.environ.get("UPSTASH_REDIS_REST_TOKEN")
        or os.environ.get("KV_REST_API_TOKEN")
        or ""
    ).strip()
    return url, tok


def _upstash_pipeline(commands: List[List[Any]], timeout_sec: float = 1.5) -> Optional[List[Any]]:
    """Executes a single batched Upstash Redis REST `/pipeline` request (fails open to None)."""
    url, tok = _get_upstash_redis_config()
    if not url or not tok or not commands:
        return None
    import http_client as _hc

    try:
        resp = _hc.http_post(
            f"{url}/pipeline",
            headers={
                "Authorization": f"Bearer {tok}",
                "Content-Type": "application/json",
            },
            json=commands,
            timeout=(1.0, float(timeout_sec)),
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list):
                return [item.get("result") if isinstance(item, dict) else None for item in data]
    except Exception:
        pass
    return None


def get_live_gemini_keys() -> List[str]:
    """Collects & deduplicates ALL configured Gemini API keys preserving order."""
    import gemini_key_manager as _gkm

    raw_keys = _gkm.get_ordered_keys() or []
    deduped: List[str] = []
    seen: set = set()
    for k in raw_keys:
        clean = str(k or "").strip().strip('"').strip("'").strip()
        if clean and clean not in seen:
            seen.add(clean)
            deduped.append(clean)
    return deduped


def get_live_rotation_and_cooldowns(
    num_keys: int,
    models: Tuple[str, ...],
) -> Tuple[int, set]:
    """Returns `(start_offset, cooled_down_set)` via batched Upstash Redis `/pipeline` + memory fallback."""
    global _LIVE_MEM_RR
    if num_keys <= 0:
        return 0, set()

    cd_keys: List[Tuple[int, str, str]] = []
    for m in models:
        for idx in range(num_keys):
            cd_keys.append((idx, m, f"live:cd:{idx}:{m}"))

    cooled: set = set()
    now_ts = time.time()

    with _LIVE_ROT_LOCK:
        _LIVE_MEM_RR += 1
        mem_rr = _LIVE_MEM_RR
        expired_k = [k for k, exp in _LIVE_MEM_CD.items() if exp <= now_ts]
        for ek in expired_k:
            _LIVE_MEM_CD.pop(ek, None)
        for idx, m, rk in cd_keys:
            if rk in _LIVE_MEM_CD:
                cooled.add((idx, m))

    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        cmds: List[List[Any]] = [["INCR", "live:key_rr"]]
        if cd_keys:
            cmds.append(["MGET"] + [rk for _i, _m, rk in cd_keys])
        res = _upstash_pipeline(cmds)
        if res and len(res) >= 1:
            try:
                rr_val = int(res[0])
            except Exception:
                rr_val = mem_rr
            if len(res) >= 2 and isinstance(res[1], list):
                for (idx, m, _rk), val in zip(cd_keys, res[1]):
                    if val is not None and str(val).strip() != "":
                        cooled.add((idx, m))
            return (rr_val - 1) % num_keys, cooled

    return (mem_rr - 1) % num_keys, cooled


def mark_live_key_model_cooldown(
    key_idx: int,
    model: str,
    ttl_sec: int = LIVE_REDIS_COOLDOWN_SEC,
    reason: str = "429",
) -> None:
    """Marks `(key_idx, model)` cooled down in both memory and Upstash Redis (`live:cd:{idx}:{model}`)."""
    ttl = max(15, int(ttl_sec or LIVE_REDIS_COOLDOWN_SEC))
    rk = f"live:cd:{key_idx}:{model}"
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_CD[rk] = time.time() + float(ttl)

    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        _upstash_pipeline([["SET", rk, str(reason or "429")[:24], "EX", ttl]], timeout_sec=1.0)


def _classify_429_kind(resp_text: str) -> Tuple[str, int]:
    """
    Distinguishes daily quota exhaustion (`daily_quota`, retry_after=60s) from per-minute limits
    (`rpm`, retry_after=15s) by inspecting Gemini's 429 error body honestly.
    """
    low = (resp_text or "").lower()
    if any(tok in low for tok in (
        "perday",
        "per day",
        "per_day",
        "daily",
        "limit: 0",
        "generaterequestsperday",
        "free_tier_requests",
    )):
        return "daily_quota", 60
    return "rpm", 15


def _build_gemini_urls_for_key(model: str, api_key: str) -> List[str]:
    ai_studio = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    if api_key.startswith("AQ."):
        vertex = f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent?key={api_key}"
        return [vertex, ai_studio]
    return [ai_studio]


# ---------------------------------------------------------------------------
# WebApp HTTPS Base URL Resolution & Single-Button `/live` Command
# ---------------------------------------------------------------------------

def resolve_webapp_base_url() -> str:
    for env_name in (
        "WEBAPP_BASE_URL",
        "VERCEL_PROJECT_PRODUCTION_URL",
        "VERCEL_URL",
        "VERCEL_HOST",
        "PUBLIC_BASE_URL",
    ):
        raw = (os.environ.get(env_name) or "").strip().rstrip("/")
        if not raw:
            continue
        low = raw.lower()
        if low.startswith("http://"):
            continue
        if low.startswith("https://"):
            return raw
        if "." in raw and " " not in raw and "/" not in raw:
            return f"https://{raw}"
    return ""


def is_live_avatar_natural_trigger(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or raw.startswith("/") or len(raw) > 80:
        return False
    low = raw.lower()
    if any(q in low for q in ("ជាអ្វី", "យ៉ាងម៉េច", "how to", "what is")):
        return False
    return any(trig in low for trig in _NATURAL_LIVE_TRIGGERS)


def dispatch_live_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
) -> bool:
    """Sends HTML message with **EXACTLY 1** `web_app` button (`🎙️ ចាប់ផ្ដើម Live AI Call`)."""
    base_url = resolve_webapp_base_url()
    if not base_url:
        msg = (
            "⚠️ <b>មិនទាន់កំណត់តំណ HTTPS សម្រាប់ Live AI Call ទេ</b>\n\n"
            "Telegram Mini App តម្រូវឱ្យមានតំណ <code>https://</code> ដាច់ខាត។ "
            "សូមបន្ថែម Environment Variable <code>WEBAPP_BASE_URL</code> "
            "(ឧ. <code>https://your-app.vercel.app</code>) នៅក្នុង Vercel Settings រួច Redeploy!"
        )
        bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")
        return True

    avatar_url = f"{base_url}/live?mode=avatar"
    try:
        import access_control as _ac_live
        sig_params = _ac_live.sign_live_access_params(chat_id)
        if sig_params:
            avatar_url += f"&u={sig_params['u']}&exp={sig_params['exp']}&sig={sig_params['sig']}"
    except Exception:
        pass

    reply_markup = {
        "inline_keyboard": [
            [{"text": "🎙️ ចាប់ផ្ដើម Live AI Call", "web_app": {"url": avatar_url}}],
        ]
    }
    msg_text = (
        "📞 <b>Live AI Call • Human Avatar & Hands-Free Voice</b>\n\n"
        "✨ <b>សមត្ថភាពថ្មី៖</b>\n"
        "• 🧑‍💼 <b>រូប Avatar មនុស្សស្អាតប្រុស/ស្រី៖</b> គាំទ្រ D-ID Talking-Head ភ្លាមៗ + 2.5D Living Portrait & Upload រូប/`.glb`\n"
        "• ⚡ <b>Hybrid STT + Gemini/Groq Failover៖</b> ឆ្លើយរហ័ស សន្សំ Quota 10x និងការពារជាប់ `429`\n"
        "• 🩺 <b>ប៊ូតុងឆែកស្ថានភាព & Echo-Lock៖</b> ចុចហៅម្ដង និយាយឆ្លងឆ្លើយរលូនឥតដាច់\n\n"
        "👇 <i>ចុចប៊ូតុងខាងក្រោមដើម្បីចាប់ផ្ដើមការហៅផ្ទាល់៖</i>"
    )
    bot.send_message(
        chat_id,
        msg_text,
        reply_to_message_id=message_id,
        reply_markup=reply_markup,
        parse_mode="HTML",
    )
    return True


def try_dispatch_natural_live(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    text: str,
) -> bool:
    if not is_live_avatar_natural_trigger(text):
        return False
    return dispatch_live_command(bot, chat_id=chat_id, message_id=message_id, raw_text=text)


# ---------------------------------------------------------------------------
# Telegram WebApp `initData` HMAC-SHA256 Security Verification
# ---------------------------------------------------------------------------

def _header_get(headers: Any, name: str) -> str:
    if not headers:
        return ""
    if hasattr(headers, "get"):
        val = headers.get(name)
        if val is not None:
            return str(val).strip()
        val_low = headers.get(name.lower())
        if val_low is not None:
            return str(val_low).strip()
    if isinstance(headers, dict):
        target = name.lower()
        for k, v in headers.items():
            if str(k).lower() == target:
                return str(v).strip()
    return ""


def _is_localhost_request(headers: Any, remote_host: str = "") -> bool:
    host_hdr = _header_get(headers, "Host").lower()
    if ":" in host_hdr and not host_hdr.startswith("["):
        host_only = host_hdr.split(":", 1)[0]
    elif host_hdr.startswith("[::1]"):
        host_only = "[::1]"
    else:
        host_only = host_hdr
    fwd_host = _header_get(headers, "X-Forwarded-Host").lower()
    if fwd_host:
        return False
    rem = (remote_host or "").strip().lower()
    if host_only and host_only not in _LOCALHOST_HOSTS:
        return False
    if rem and rem not in _LOCALHOST_HOSTS:
        return False
    return bool(host_only in _LOCALHOST_HOSTS or rem in _LOCALHOST_HOSTS)


def verify_webapp_init_data(
    init_data: str,
    bot_token: Optional[str] = None,
    max_age_sec: int = 86400,
    now_ts: Optional[int] = None,
) -> Tuple[bool, Optional[str], str]:
    raw = (init_data or "").strip()
    if not raw:
        return False, None, "missing_init_data"

    tok = (bot_token if bot_token is not None else os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not tok:
        return False, None, "missing_bot_token"

    pairs = urllib.parse.parse_qsl(raw, keep_blank_values=True)
    if not pairs:
        return False, None, "malformed_init_data"

    kv: Dict[str, str] = {}
    for k, v in pairs:
        kv[k] = v

    recv_hash = (kv.pop("hash", "") or "").strip().lower()
    if not recv_hash or len(recv_hash) != 64:
        return False, None, "missing_hash"

    auth_date_raw = (kv.get("auth_date") or "").strip()
    if not auth_date_raw.isdigit():
        return False, None, "invalid_auth_date"
    auth_date = int(auth_date_raw)
    cur = int(time.time()) if now_ts is None else int(now_ts)
    if cur - auth_date > int(max_age_sec) or auth_date - cur > 300:
        return False, None, "expired_auth_date"

    data_check_string = "\n".join(f"{k}={kv[k]}" for k in sorted(kv.keys()))
    secret_key = hmac.new(b"WebAppData", tok.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hash, recv_hash):
        return False, None, "hash_mismatch"

    user_id_str: Optional[str] = None
    user_raw = kv.get("user")
    if user_raw:
        try:
            u_obj = json.loads(user_raw)
            if isinstance(u_obj, dict) and u_obj.get("id") is not None:
                user_id_str = str(u_obj["id"]).strip()
        except Exception:
            user_id_str = None

    return True, user_id_str, "ok"


def authorize_live_chat_request(
    headers: Any,
    remote_host: str = "",
    bot_token: Optional[str] = None,
) -> Tuple[bool, int, Optional[str], str]:
    init_data = _header_get(headers, "X-Telegram-Init-Data")
    if not init_data:
        dev_bypass = (os.environ.get("LIVE_DEV_BYPASS") or "").strip().lower() in ("1", "true", "yes")
        if dev_bypass and _is_localhost_request(headers, remote_host=remote_host):
            return True, 200, "dev_local", "dev_bypass_localhost"
        return False, 401, None, "missing_init_data"

    ok_sig, user_id, reason = verify_webapp_init_data(init_data, bot_token=bot_token)
    if not ok_sig:
        return False, 401, None, reason

    try:
        import access_control as _ac
        if _ac.is_access_lock_enabled() and _ac.get_owner_ids():
            if not user_id or not user_id.lstrip("-").isdigit():
                return False, 403, user_id, "missing_user_id"
            if not (_ac.is_owner(user_id) or _ac.is_user_approved(user_id)):
                return False, 403, user_id, "not_approved"
    except Exception:
        pass

    return True, 200, user_id, "ok"


# ---------------------------------------------------------------------------
# Request Parsing, Audio Guards, Text Normalization & Gender Enforcement
# ---------------------------------------------------------------------------

def normalize_audio_mime(raw_mime: str) -> str:
    base = (raw_mime or "").strip().lower().split(";", 1)[0].strip()
    if base == "audio/x-wav":
        base = "audio/wav"
    elif base == "audio/mp3":
        base = "audio/mpeg"
    elif base == "audio/x-m4a" or base == "audio/m4a":
        base = "audio/mp4"
    return base


def validate_audio_payload(audio_b64: str, audio_mime: str) -> Tuple[bool, int, str, str]:
    norm_mime = normalize_audio_mime(audio_mime)
    if norm_mime not in ALLOWED_AUDIO_MIMES:
        return False, 400, f"Unsupported audio MIME type: {norm_mime or 'empty'}", ""

    clean_b64 = (audio_b64 or "").strip()
    if "," in clean_b64 and clean_b64.lower().startswith("data:"):
        clean_b64 = clean_b64.split(",", 1)[1].strip()
    if not clean_b64:
        return False, 400, "Empty audio payload", ""

    est_bytes = (len(clean_b64) * 3) // 4
    if est_bytes > MAX_AUDIO_BYTES + 4096:
        return False, 413, "Audio payload exceeds 2.5 MB limit", ""

    try:
        raw = base64.b64decode(clean_b64, validate=True)
    except Exception:
        return False, 400, "Invalid base64 audio payload", ""

    if len(raw) > MAX_AUDIO_BYTES:
        return False, 413, "Audio payload exceeds 2.5 MB limit", ""
    if len(raw) < 16:
        return False, 400, "Audio clip is too short", ""

    return True, 200, "", norm_mime


def parse_live_chat_payload(content_type: str, raw_body: bytes) -> Dict[str, Any]:
    ct = (content_type or "").lower()
    if "multipart/form-data" in ct and "boundary=" in ct:
        import email.parser
        import email.policy

        header_blob = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore")
        msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(header_blob + (raw_body or b""))
        out: Dict[str, Any] = {}
        if msg.is_multipart():
            for part in msg.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if not name:
                    continue
                payload = part.get_payload(decode=True) or b""
                if name == "audio":
                    out["audio_base64"] = base64.b64encode(payload).decode("ascii")
                    out["audio_mime"] = part.get_content_type() or "audio/webm"
                elif name == "custom_photo":
                    out["custom_photo_base64"] = base64.b64encode(payload).decode("ascii")
                    out["custom_photo_mime"] = part.get_content_type() or "image/jpeg"
                elif name == "history":
                    try:
                        out["history"] = json.loads(payload.decode("utf-8", errors="ignore"))
                    except Exception:
                        out["history"] = []
                else:
                    out[name] = payload.decode("utf-8", errors="ignore").strip()
        return out

    if not raw_body:
        return {}
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def strip_markdown_for_speech(text: str) -> str:
    s = str(text or "")
    s = _MD_CODE_FENCE_RE.sub(" ", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _MD_INLINE_CODE_RE.sub(r"\1", s)
    s = _MD_SYMBOLS_RE.sub("", s)
    s = re.sub(r"(?m)^\s*[-•*+]\s+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def clean_text_for_tts(text: str) -> str:
    s = strip_markdown_for_speech(text)
    s = _EMOJI_STRIP_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:900]


def normalize_gender_and_voice(gender: str, voice: str = "") -> Tuple[str, str]:
    g = (gender or "female").strip().lower()
    if g not in ("male", "female"):
        g = "female"
    allowed = GEMINI_NATIVE_VOICES[g]
    v_clean = (voice or "").strip()
    for cand in allowed:
        if cand.lower() == v_clean.lower():
            return g, cand
    return g, DEFAULT_GEMINI_VOICE[g]


def select_khmer_voice(gender: str) -> Tuple[str, str]:
    g = (gender or "female").strip().lower()
    if g not in ("male", "female"):
        g = "female"
    return g, EDGE_FALLBACK_VOICES[g]


def trim_incomplete_sentence(text: str, was_max_tokens: bool = False) -> Tuple[str, bool]:
    s = strip_markdown_for_speech(text)
    if not s:
        return "", False
    if not was_max_tokens:
        return s, False
    if s[-1] in ("។", "៕", "?", "!", "？", "！", "."):
        return s, False
    last_end = -1
    for ch in ("។", "៕", "?", "!", "？", "！", "."):
        pos = s.rfind(ch)
        if pos > last_end:
            last_end = pos
    if last_end >= 8:
        return s[:last_end + 1].strip(), True
    if " " in s:
        head = s.rsplit(" ", 1)[0].strip()
        if len(head) >= 8:
            return head + "។", True
    return s + "។", True


def split_spoken_sentences(text: str, max_chunks: int = 4) -> List[str]:
    s = strip_markdown_for_speech(text)
    if not s:
        return []
    raw_parts = re.split(r"(?<=[។៕?!？！.])\s*", s)
    cleaned = [p.strip() for p in raw_parts if p and p.strip()]
    if not cleaned:
        return [s]
    merged: List[str] = []
    for part in cleaned:
        if merged and (len(part) < 8 or len(merged[-1]) < 10):
            merged[-1] = f"{merged[-1]} {part}".strip()
        else:
            merged.append(part)
    if len(merged) > max_chunks:
        merged = merged[:max_chunks - 1] + [" ".join(merged[max_chunks - 1:]).strip()]
    return merged


def enforce_gender_pronouns(text: str, gender: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    if gender == "male":
        s = re.sub(r"ស្រីមុំ|Sreymom", "ខ្ញុំ", s, flags=re.IGNORECASE)
        s = re.sub(r"នាងខ្ញុំ", "ខ្ញុំបាទ", s)
        s = re.sub(r"(^|[\s,។!])ចាស(?=[\s,។!បងអូនអ្នក]|$)", r"\1បាទ", s)
    else:
        s = re.sub(r"ពិសិដ្ឋ|Piseth", "នាងខ្ញុំ", s, flags=re.IGNORECASE)
        s = re.sub(r"ខ្ញុំបាទ", "នាងខ្ញុំ", s)
        s = re.sub(r"(^|[\s,។!])បាទ(?=[\s,។!បងអូនអ្នក]|$)", r"\1ចាស", s)
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------------------
# Fast Gemini Spoken Reply + Full Groq Free Backup (`LIVE_LLM_PRIORITY=groq` supported!)
# ---------------------------------------------------------------------------

def _build_live_avatar_system_prompt(gender: str, has_audio: bool, concise_turn: bool = True) -> str:
    if gender == "male":
        persona = (
            "អ្នកជាជំនួយការ AI ភេទប្រុសដែលរួសរាយ សុភាព និងឆ្លាតវៃ។ "
            "ត្រូវប្រើពាក្យ «បាទ», «ខ្ញុំ» ឬ «ខ្ញុំបាទ» ជានិច្ច។ "
            "ដាច់ខាតហាមប្រើពាក្យ «ចាស», «នាងខ្ញុំ», ឬឈ្មោះ «ស្រីមុំ»!"
        )
    else:
        persona = (
            "អ្នកជាជំនួយការ AI ភេទស្រីដែលរួសរាយ សុភាព និងឆ្លាតវៃ។ "
            "ត្រូវប្រើពាក្យ «ចាស» ឬ «នាងខ្ញុំ» ជានិច្ច។ "
            "ដាច់ខាតហាមប្រើពាក្យ «បាទ» ឬ «ខ្ញុំបាទ»!"
        )

    sentence_rule = "១ ទៅ ២ ប្រយោគពេញលេញ (ខ្លី រហ័ស ធម្មជាតិ)" if concise_turn else "២ ទៅ ៣ ប្រយោគពេញលេញ"
    fmt_block = (
        "ឆ្លើយតាមទម្រង់នេះគត់ (គ្មាន Markdown)៖\n"
        "[[EMOTION]] happy|thinking|calm|explaining\n"
    )
    if has_audio:
        fmt_block += (
            "[[USER]]\n<ពាក្យខ្លីៗដែលអ្នកប្រើបាននិយាយ>\n"
            f"[[REPLY]]\n<ចម្លើយនិយាយ {sentence_rule} ចប់ដោយសញ្ញា «។»>"
        )
    else:
        fmt_block += (
            f"[[REPLY]]\n<ចម្លើយនិយាយ {sentence_rule} ចប់ដោយសញ្ញា «។»>"
        )

    return (
        f"{persona}\n"
        "ច្បាប់សន្ទនាសំឡេងផ្ទាល់ (Live Call Spoken Rules)៖\n"
        f"1. ឆ្លើយជាភាសាខ្មែរធម្មជាតិ ច្បាស់ ងាយស្ដាប់ ត្រឹម {sentence_rule} ចប់សព្វគ្រប់ដោយសញ្ញា «។» (ហាមដាច់ពាក្យកណ្ដាលទី!)។\n"
        "2. ហាមដាច់ខាតប្រើ Markdown ដូច **, *, #, `, ```, bullet points ឬ code blocks។\n"
        "3. ប្រើតែអក្សរខ្មែរ Unicode សុទ្ធ (ហាមលាយអក្សរថៃ ឡាវ ឬភូមា)។\n"
        "4. រើសអារម្មណ៍ [[EMOTION]] មួយក្នុងចំណោម happy, thinking, calm, explaining។\n\n"
        f"{fmt_block}"
    )


def _parse_structured_live_reply(raw_text: str, default_user: str = "") -> Tuple[str, str, str]:
    txt = str(raw_text or "").strip()
    emotion = "calm"
    m_emo = re.search(r"\[\[EMOTION\]\]\s*([a-zA-Z]+)", txt, flags=re.IGNORECASE)
    if m_emo:
        cand_emo = m_emo.group(1).strip().lower()
        if cand_emo in VALID_EMOTIONS:
            emotion = cand_emo
        txt = re.sub(r"\[\[EMOTION\]\]\s*[a-zA-Z]+\s*", "", txt, count=1, flags=re.IGNORECASE).strip()

    user_tr = default_user
    reply = txt
    if "[[REPLY]]" in txt:
        before, after = txt.split("[[REPLY]]", 1)
        if "[[USER]]" in before:
            u_part = before.split("[[USER]]", 1)[1].strip()
            if u_part:
                user_tr = u_part
        reply = after.strip()
    elif "[[USER]]" in txt:
        reply = txt.replace("[[USER]]", "").strip()

    return strip_markdown_for_speech(user_tr), strip_markdown_for_speech(reply), emotion


def _call_groq_live_backup(
    gender: str,
    text: str = "",
    audio_b64: str = "",
    audio_mime: str = "",
    history: Optional[List[Dict[str, Any]]] = None,
    timeout_sec: float = 9.0,
) -> Optional[Tuple[str, str, str, str]]:
    """
    Groq Free Ultra-Fast Backup (`GROQ_API_KEY`):
    1) Audio -> `whisper-large-v3-turbo` (`language="km"`, ~0.4s)
    2) Chat -> `llama-3.3-70b-versatile` (fallback `llama-3.1-8b-instant`) strictly honoring gender!
    Returns `(user_transcript, reply_text, emotion, model_name)` or `None`.
    """
    groq_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if not groq_key:
        return None

    import http_client as _hc

    user_text = (text or "").strip()
    if not user_text and audio_b64:
        try:
            raw_aud = base64.b64decode(audio_b64)
            boundary = f"----GroqWhisp{uuid.uuid4().hex}"
            ext = "webm" if "webm" in (audio_mime or "") else ("mp4" if "mp4" in (audio_mime or "") else "ogg")
            body = b"".join([
                f"--{boundary}\r\n".encode("ascii"),
                f'Content-Disposition: form-data; name="file"; filename="clip.{ext}"\r\n'.encode("utf-8"),
                f"Content-Type: {audio_mime or 'audio/webm'}\r\n\r\n".encode("ascii"),
                raw_aud,
                f"\r\n--{boundary}\r\n".encode("ascii"),
                b'Content-Disposition: form-data; name="model"\r\n\r\nwhisper-large-v3-turbo\r\n',
                f"--{boundary}\r\n".encode("ascii"),
                b'Content-Disposition: form-data; name="language"\r\n\r\nkm\r\n',
                f"--{boundary}--\r\n".encode("ascii"),
            ])
            w_resp = _hc.http_post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={
                    "Authorization": f"Bearer {groq_key}",
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                },
                data=body,
                timeout=(3.0, min(6.0, float(timeout_sec))),
            )
            if w_resp.status_code == 200:
                wj = w_resp.json() or {}
                user_text = str(wj.get("text") or "").strip()
        except Exception:
            return None

    if not user_text:
        return None

    sys_prompt = _build_live_avatar_system_prompt(gender, has_audio=False, concise_turn=True)
    msgs: List[Dict[str, str]] = [{"role": "system", "content": sys_prompt}]
    for turn in (history or [])[-MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict):
            continue
        r = "assistant" if str(turn.get("role") or "").lower() in ("model", "assistant", "ai") else "user"
        c = str(turn.get("text") or turn.get("content") or "").strip()[:360]
        if c:
            msgs.append({"role": r, "content": c})
    msgs.append({"role": "user", "content": user_text[:900]})

    for g_model in GROQ_CHAT_MODELS:
        try:
            c_resp = _hc.http_post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {groq_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": g_model,
                    "messages": msgs,
                    "temperature": 0.55,
                    "max_tokens": LIVE_TURN_MAX_OUTPUT_TOKENS,
                },
                timeout=(3.0, float(timeout_sec)),
            )
            if c_resp.status_code == 200:
                cj = c_resp.json() or {}
                choices = cj.get("choices") or []
                if choices:
                    raw_txt = str(((choices[0].get("message") or {}).get("content")) or "").strip()
                    if raw_txt:
                        _u, rep, emo = _parse_structured_live_reply(raw_txt, default_user=user_text)
                        return user_text, rep, emo, f"groq:{g_model}"
        except Exception:
            continue
    return None


def _call_gemini_live_reply_detailed(
    gender: str,
    text: str = "",
    audio_b64: str = "",
    audio_mime: str = "",
    history: Optional[List[Dict[str, Any]]] = None,
    max_output_tokens: int = LIVE_MAX_OUTPUT_TOKENS,
    concise_turn: bool = True,
    budget_sec: float = LIVE_LLM_BUDGET_SEC,
) -> Dict[str, Any]:
    """
    Runs Live LLM with optional `LIVE_LLM_PRIORITY=groq` priority, full 4-model Gemini failover
    (`2.5-flash` -> `2.5-flash-lite` -> `2.0-flash` -> `2.0-flash-lite`) with Redis key rotation,
    automatic `GROQ_API_KEY` free backup on 429/403, and honest `daily_quota` vs `rpm` reporting!
    """
    import gemini_key_manager as _gkm
    import http_client as _hc
    import model_config as _mc

    # Optional Groq-first priority when `LIVE_LLM_PRIORITY=groq` AND `GROQ_API_KEY` is configured!
    llm_priority = (os.environ.get("LIVE_LLM_PRIORITY") or "gemini").strip().lower()
    groq_tried = False
    if llm_priority == "groq" and (os.environ.get("GROQ_API_KEY") or "").strip():
        groq_tried = True
        groq_first = _call_groq_live_backup(
            gender=gender,
            text=text,
            audio_b64=audio_b64,
            audio_mime=audio_mime,
            history=history,
        )
        if groq_first:
            g_user, g_reply, g_emo, g_model = groq_first
            _record_diag(error_source="none", error_kind="", model_used=g_model, status_label="OK")
            return {
                "ok": True,
                "user_transcript": g_user,
                "reply_text": g_reply,
                "emotion": g_emo,
                "was_max_tokens": False,
                "model_used": g_model,
                "error_source": "none",
                "error_kind": "",
                "error_code": "",
                "retry_after_sec": 0,
            }

    keys = get_live_gemini_keys()
    if not keys:
        if not groq_tried:
            groq_fb = _call_groq_live_backup(gender=gender, text=text, audio_b64=audio_b64, audio_mime=audio_mime, history=history)
            if groq_fb:
                g_user, g_reply, g_emo, g_model = groq_fb
                _record_diag(error_source="none", error_kind="", model_used=g_model, status_label="OK")
                return {
                    "ok": True,
                    "user_transcript": g_user,
                    "reply_text": g_reply,
                    "emotion": g_emo,
                    "was_max_tokens": False,
                    "model_used": g_model,
                    "error_source": "none",
                    "error_kind": "",
                    "error_code": "",
                    "retry_after_sec": 0,
                }
        _record_diag(error_source="gemini_llm", error_kind="no_key", status_label="NoGeminiKey")
        return {
            "ok": False,
            "user_transcript": "",
            "reply_text": "",
            "emotion": "calm",
            "was_max_tokens": False,
            "model_used": "",
            "error_source": "gemini_llm",
            "error_kind": "no_key",
            "error_code": "NoGeminiKey",
            "retry_after_sec": 15,
        }

    num_keys = len(keys)
    start_idx, cooled_set = get_live_rotation_and_cooldowns(num_keys, LIVE_AVATAR_MODELS)
    rotated_indices = [(start_idx + offset) % num_keys for offset in range(num_keys)]

    has_audio = bool(audio_b64)
    sys_prompt = _build_live_avatar_system_prompt(gender, has_audio=has_audio, concise_turn=concise_turn)

    contents: List[Dict[str, Any]] = []
    for turn in (history or [])[-MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict):
            continue
        role = "model" if str(turn.get("role") or "").lower() in ("model", "assistant", "ai") else "user"
        t_txt = str(turn.get("text") or turn.get("content") or "").strip()[:400]
        if t_txt:
            contents.append({"role": role, "parts": [{"text": t_txt}]})

    cur_parts: List[Dict[str, Any]] = []
    if has_audio:
        cur_parts.append({"inlineData": {"mimeType": audio_mime, "data": audio_b64}})
        prompt_hint = text.strip() if text else "សូមស្ដាប់សំឡេងនេះ រួចឆ្លើយខ្លីៗ ១-២ ប្រយោគតាមទម្រង់ [[EMOTION]] / [[USER]] / [[REPLY]] ជាភាសាខ្មែរពេញលេញ។"
        cur_parts.append({"text": prompt_hint})
    else:
        cur_parts.append({"text": text.strip()[:1000]})
    contents.append({"role": "user", "parts": cur_parts})

    deadline = time.monotonic() + max(4.0, float(budget_sec))
    dead_keys: set = set()
    last_err = "busy"
    saw_429 = False
    saw_daily_quota = False
    saw_timeout = False

    for model in LIVE_AVATAR_MODELS:
        if time.monotonic() >= deadline - 0.8:
            saw_timeout = True
            break

        is_lite = _mc.is_lite_model(model) or ("gemini-2.0" in model.lower())
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.55,
            "maxOutputTokens": int(max_output_tokens),
        }
        if not is_lite and "2.5" in model:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        candidate_indices = [
            idx for idx in rotated_indices
            if keys[idx] not in dead_keys
            and (idx, model) not in cooled_set
            and not _gkm.is_model_key_in_cooldown(model, keys[idx])
        ]
        if not candidate_indices:
            saw_429 = True
            last_err = "429 RPM"
            continue

        model_not_found = False
        for key_idx in candidate_indices:
            if model_not_found or time.monotonic() >= deadline - 0.8:
                break
            k = keys[key_idx]
            urls = _build_gemini_urls_for_key(model, k)

            for url_idx, url in enumerate(urls):
                rem = max(1.5, deadline - time.monotonic())
                payload = {
                    "systemInstruction": {"parts": [{"text": sys_prompt}]},
                    "contents": contents,
                    "generationConfig": dict(gen_cfg),
                }
                try:
                    resp = _hc.http_post(
                        url,
                        headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                        json=payload,
                        timeout=(min(3.0, rem), min(9.0, rem)),
                    )
                    if resp.status_code == 400 and "thinkingConfig" in payload.get("generationConfig", {}):
                        payload["generationConfig"].pop("thinkingConfig", None)
                        resp = _hc.http_post(
                            url,
                            headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                            json=payload,
                            timeout=(min(3.0, rem), min(9.0, rem)),
                        )
                    if resp.status_code != 200:
                        sc = resp.status_code
                        body_txt = str(getattr(resp, "text", "") or "")[:400]
                        if not body_txt:
                            try:
                                body_txt = json.dumps(resp.json() or {})[:400]
                            except Exception:
                                body_txt = ""

                        if url_idx + 1 < len(urls) and sc in (400, 401, 403, 404):
                            continue

                        if sc in (401, 403):
                            dead_keys.add(k)
                            _gkm.mark_key_cooldown(k, seconds=float(LIVE_KEY_403_COOLDOWN_SEC), reason=f"HTTP{sc}")
                            mark_live_key_model_cooldown(key_idx, model, ttl_sec=LIVE_KEY_403_COOLDOWN_SEC, reason=f"HTTP{sc}")
                            last_err = f"HTTP{sc}"
                            break
                        if sc == 404:
                            for all_i in range(num_keys):
                                _gkm.report_model_key_error(model, keys[all_i], status_code=404, cooldown_sec=float(LIVE_MODEL_404_COOLDOWN_SEC))
                                mark_live_key_model_cooldown(all_i, model, ttl_sec=LIVE_MODEL_404_COOLDOWN_SEC, reason="404")
                            model_not_found = True
                            last_err = "HTTP404"
                            break
                        if sc == 429:
                            saw_429 = True
                            kind_429, _ra = _classify_429_kind(body_txt)
                            if kind_429 == "daily_quota":
                                saw_daily_quota = True
                            _gkm.report_model_key_error(model, k, status_code=429, cooldown_sec=float(LIVE_REDIS_COOLDOWN_SEC))
                            mark_live_key_model_cooldown(key_idx, model, ttl_sec=LIVE_REDIS_COOLDOWN_SEC, reason=kind_429)
                            last_err = "429 daily_quota" if saw_daily_quota else "429 rpm"
                            break

                        _gkm.report_model_key_error(model, k, status_code=sc, cooldown_sec=30.0)
                        mark_live_key_model_cooldown(key_idx, model, ttl_sec=30, reason=f"HTTP{sc}")
                        last_err = f"HTTP{sc}"
                        break

                    data = resp.json() or {}
                    cands = data.get("candidates") or []
                    finish_reason = str((cands[0] if cands and isinstance(cands[0], dict) else {}).get("finishReason") or "").upper()
                    parts = [
                        str(p["text"])
                        for c in cands
                        for p in ((c.get("content") or {}).get("parts") or [])
                        if isinstance(p, dict) and p.get("text") and not p.get("thought")
                    ]
                    raw_out = "\n".join(parts).strip()
                    if raw_out:
                        user_tr, reply_txt, emo = _parse_structured_live_reply(raw_out, default_user=text.strip())
                        _record_diag(error_source="none", error_kind="", model_used=model, status_label="OK")
                        return {
                            "ok": True,
                            "user_transcript": user_tr,
                            "reply_text": reply_txt,
                            "emotion": emo,
                            "was_max_tokens": finish_reason == "MAX_TOKENS",
                            "model_used": model,
                            "error_source": "none",
                            "error_kind": "",
                            "error_code": "",
                            "retry_after_sec": 0,
                        }
                    last_err = "EmptyText"
                except Exception as exc:
                    ename = type(exc).__name__
                    if "Timeout" in ename or "timeout" in ename.lower():
                        saw_timeout = True
                        last_err = "timeout"
                    else:
                        last_err = ename[:24]
                    continue

    # Automatic Groq Free Ultra-Fast Fallback when all Gemini keys/models fail!
    if not groq_tried:
        groq_res = _call_groq_live_backup(
            gender=gender,
            text=text,
            audio_b64=audio_b64,
            audio_mime=audio_mime,
            history=history,
        )
        if groq_res:
            g_user, g_reply, g_emo, g_model = groq_res
            _record_diag(error_source="none", error_kind="", model_used=g_model, status_label="OK")
            return {
                "ok": True,
                "user_transcript": g_user,
                "reply_text": g_reply,
                "emotion": g_emo,
                "was_max_tokens": False,
                "model_used": g_model,
                "error_source": "none",
                "error_kind": "",
                "error_code": "",
                "retry_after_sec": 0,
            }

    if saw_429:
        err_kind = "daily_quota" if saw_daily_quota else "rpm"
        retry_after = 60 if saw_daily_quota else 15
        err_code = "429 daily_quota" if saw_daily_quota else "429 rpm"
    elif saw_timeout:
        err_kind = "timeout"
        retry_after = 12
        err_code = "timeout"
    else:
        err_kind = "upstream"
        retry_after = 15
        err_code = last_err

    _record_diag(error_source="gemini_llm", error_kind=err_kind, status_label=err_code)
    return {
        "ok": False,
        "user_transcript": "",
        "reply_text": "",
        "emotion": "calm",
        "was_max_tokens": False,
        "model_used": "",
        "error_source": "gemini_llm",
        "error_kind": err_kind,
        "error_code": err_code,
        "retry_after_sec": retry_after,
    }


def _call_gemini_live_reply(
    gender: str,
    text: str = "",
    audio_b64: str = "",
    audio_mime: str = "",
    history: Optional[List[Dict[str, Any]]] = None,
    max_output_tokens: int = LIVE_MAX_OUTPUT_TOKENS,
    concise_turn: bool = True,
) -> Tuple[bool, str, str, str, bool, str]:
    res = _call_gemini_live_reply_detailed(
        gender=gender,
        text=text,
        audio_b64=audio_b64,
        audio_mime=audio_mime,
        history=history,
        max_output_tokens=max_output_tokens,
        concise_turn=concise_turn,
    )
    return (
        bool(res["ok"]),
        str(res["user_transcript"]),
        str(res["reply_text"]),
        str(res["emotion"]),
        bool(res["was_max_tokens"]),
        str(res["error_code"]),
    )


def _call_gemini_live_avatar(
    gender: str,
    text: str = "",
    audio_b64: str = "",
    audio_mime: str = "",
    history: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bool, str, str, str]:
    ok, user_tr, reply_txt, _emo, was_max, err = _call_gemini_live_reply(
        gender=gender, text=text, audio_b64=audio_b64, audio_mime=audio_mime, history=history
    )
    if ok and was_max:
        reply_txt, _ = trim_incomplete_sentence(reply_txt, was_max_tokens=True)
    return ok, user_tr, reply_txt, err


# ---------------------------------------------------------------------------
# Single-Call Human-Like TTS: Fast Edge-TTS (`+6%`) or Gemini Native TTS (4.5s + Silent Fallback)
# ---------------------------------------------------------------------------

def wrap_pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate or 24000))
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def parse_pcm_sample_rate(mime_type: str, default: int = 24000) -> int:
    m = _PCM_RATE_RE.search(str(mime_type or ""))
    if m:
        try:
            r = int(m.group(1))
            if 8000 <= r <= 96000:
                return r
        except ValueError:
            pass
    return default


def synthesize_elevenlabs_tts(text: str, gender: str, timeout_sec: float = 5.5) -> Optional[Tuple[str, str, str]]:
    api_key = (os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    if not api_key:
        return None
    clean_txt = clean_text_for_tts(text)
    if not clean_txt:
        return None

    import http_client as _hc

    default_vid = "pNInz6obpgDQGcFmaJgB" if gender == "male" else "EXAVITQu4vr4xnSDxMaL"
    voice_id = (
        (os.environ.get("ELEVENLABS_VOICE_MALE") if gender == "male" else os.environ.get("ELEVENLABS_VOICE_FEMALE"))
        or default_vid
    ).strip()
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    try:
        resp = _hc.http_post(
            url,
            headers={
                "xi-api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg",
            },
            json={
                "text": clean_txt,
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {"stability": 0.45, "similarity_boost": 0.78},
            },
            timeout=(2.5, float(timeout_sec)),
        )
        if resp.status_code == 200 and getattr(resp, "content", None) and len(resp.content) > 256:
            return base64.b64encode(resp.content).decode("ascii"), "audio/mpeg", f"elevenlabs:{voice_id[:8]}"
    except Exception as exc:
        print(f"[LiveAvatar ElevenLabs Fallback] err={type(exc).__name__}")
    return None


def synthesize_gemini_native_tts(
    text: str,
    gender: str = "female",
    voice_name: str = "",
    timeout_sec: float = GEMINI_TTS_TIMEOUT_SEC,
) -> Optional[Tuple[str, str, str]]:
    clean_txt = clean_text_for_tts(text)
    if not clean_txt:
        return None

    import gemini_key_manager as _gkm
    import http_client as _hc

    keys = get_live_gemini_keys()
    if not keys:
        return None

    num_keys = len(keys)
    start_idx, cooled_set = get_live_rotation_and_cooldowns(num_keys, GEMINI_TTS_MODELS)
    rotated_indices = [(start_idx + offset) % num_keys for offset in range(num_keys)]

    _norm_g, target_voice = normalize_gender_and_voice(gender, voice_name)
    spoken_prompt = (
        f"សូមអានប្រយោគខាងក្រោមជាភាសាខ្មែរធម្មជាតិ ស្មោះត្រង់ និងច្បាស់ដូចមនុស្សពិត "
        f"(គ្រាន់តែអានអត្ថបទនេះ)៖\n{clean_txt}"
    )

    deadline = time.monotonic() + float(timeout_sec)
    dead_keys: set = set()

    for model in GEMINI_TTS_MODELS:
        for key_idx in rotated_indices:
            if time.monotonic() >= deadline:
                _record_diag(error_source="gemini_tts", error_kind="timeout")
                return None
            k = keys[key_idx]
            if k in dead_keys or (key_idx, model) in cooled_set or _gkm.is_model_key_in_cooldown(model, k):
                continue
            urls = _build_gemini_urls_for_key(model, k)

            for url_idx, url in enumerate(urls):
                rem = max(1.2, deadline - time.monotonic())
                payload = {
                    "contents": [{"role": "user", "parts": [{"text": spoken_prompt}]}],
                    "generationConfig": {
                        "responseModalities": ["AUDIO"],
                        "speechConfig": {
                            "voiceConfig": {
                                "prebuiltVoiceConfig": {
                                    "voiceName": target_voice,
                                }
                            }
                        },
                    },
                }
                try:
                    resp = _hc.http_post(
                        url,
                        headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                        json=payload,
                        timeout=(min(2.0, rem), rem),
                    )
                    if resp.status_code != 200:
                        sc = resp.status_code
                        if url_idx + 1 < len(urls) and sc in (400, 401, 403, 404):
                            continue
                        if sc in (401, 403):
                            dead_keys.add(k)
                            _gkm.mark_key_cooldown(k, seconds=float(LIVE_KEY_403_COOLDOWN_SEC), reason=f"TTS_HTTP{sc}")
                            mark_live_key_model_cooldown(key_idx, model, ttl_sec=600, reason=f"TTS{sc}")
                            break
                        _gkm.report_model_key_error(model, k, status_code=sc, cooldown_sec=float(LIVE_REDIS_COOLDOWN_SEC))
                        mark_live_key_model_cooldown(key_idx, model, ttl_sec=LIVE_REDIS_COOLDOWN_SEC, reason=f"TTS{sc}")
                        _record_diag(error_source="gemini_tts", error_kind="rpm" if sc == 429 else f"HTTP{sc}")
                        break

                    data = resp.json() or {}
                    for cand in (data.get("candidates") or []):
                        for part in ((cand.get("content") or {}).get("parts") or []):
                            inline = part.get("inlineData") or part.get("inline_data")
                            if not isinstance(inline, dict):
                                continue
                            b64_raw = str(inline.get("data") or "").strip()
                            in_mime = str(inline.get("mimeType") or inline.get("mime_type") or "audio/L16;codec=pcm;rate=24000")
                            if not b64_raw:
                                continue
                            raw_bytes = base64.b64decode(b64_raw)
                            if len(raw_bytes) < 64:
                                continue
                            if raw_bytes[:4] == b"RIFF":
                                return base64.b64encode(raw_bytes).decode("ascii"), "audio/wav", target_voice
                            if "mpeg" in in_mime.lower() or "mp3" in in_mime.lower():
                                return base64.b64encode(raw_bytes).decode("ascii"), "audio/mpeg", target_voice
                            sample_rate = parse_pcm_sample_rate(in_mime, default=24000)
                            wav_bytes = wrap_pcm16_to_wav_bytes(raw_bytes, sample_rate=sample_rate, channels=1)
                            return base64.b64encode(wav_bytes).decode("ascii"), "audio/wav", target_voice
                except Exception as exc:
                    print(f"[LiveAvatar GeminiTTS Error] voice={target_voice} err={type(exc).__name__}")
                    _record_diag(error_source="gemini_tts", error_kind=type(exc).__name__)
                    continue

    return None


def synthesize_khmer_edge_tts(
    text: str,
    voice: str,
    timeout_sec: float = TTS_TIMEOUT_SEC,
    rate: str = EDGE_TTS_RATE,
) -> Optional[str]:
    clean_txt = clean_text_for_tts(text)
    if not clean_txt:
        return None

    def _run_edge() -> Optional[bytes]:
        import edge_tts

        async def _stream() -> bytes:
            try:
                comm = edge_tts.Communicate(clean_txt, voice, rate=rate)
            except TypeError:
                comm = edge_tts.Communicate(clean_txt, voice)
            buf = bytearray()
            async for chunk in comm.stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    buf.extend(chunk["data"])
            return bytes(buf)

        return asyncio.run(asyncio.wait_for(_stream(), timeout=min(7.5, float(timeout_sec))))

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(_run_edge)
        raw_mp3 = fut.result(timeout=min(7.5, float(timeout_sec)) + 0.5)
        if raw_mp3 and len(raw_mp3) > 128:
            return base64.b64encode(raw_mp3).decode("ascii")
        return None
    except Exception as exc:
        print(f"[LiveAvatar EdgeTTS Fallback] voice={voice} err={type(exc).__name__}")
        return None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def synthesize_human_tts(
    text: str,
    gender: str = "female",
    voice_name: str = "",
    voice_mode: str = "fast",
    gemini_tts_fn: Optional[Any] = None,
    edge_tts_fn: Optional[Any] = None,
) -> Tuple[Optional[str], Optional[str], str, str]:
    norm_gender, target_voice = normalize_gender_and_voice(gender, voice_name)
    mode = (voice_mode or "fast").strip().lower()
    if mode not in ("fast", "natural"):
        mode = "fast"

    clean_txt = clean_text_for_tts(text)
    if not clean_txt:
        return None, None, target_voice, "none"

    edge_voice = EDGE_FALLBACK_VOICES[norm_gender]
    e_caller = edge_tts_fn or synthesize_khmer_edge_tts

    if mode == "fast":
        try:
            mp3_b64 = e_caller(clean_txt, edge_voice)
            if mp3_b64:
                return mp3_b64, "audio/mpeg", edge_voice, "edge-tts"
        except Exception as exc:
            print(f"[LiveAvatar FastEdgeTTS Exception] {type(exc).__name__}")
        return None, None, edge_voice, "none"

    if gemini_tts_fn is None and (os.environ.get("ELEVENLABS_API_KEY") or "").strip():
        el_res = synthesize_elevenlabs_tts(clean_txt, norm_gender)
        if el_res:
            return el_res[0], el_res[1], el_res[2], "elevenlabs"

    g_caller = gemini_tts_fn or synthesize_gemini_native_tts
    try:
        g_res = g_caller(clean_txt, norm_gender, target_voice)
        if g_res and g_res[0]:
            return g_res[0], g_res[1], g_res[2], "gemini-tts"
    except Exception as exc:
        print(f"[LiveAvatar GeminiTTS Exception] {type(exc).__name__}")
        _record_diag(error_source="gemini_tts", error_kind=type(exc).__name__)

    # Silent auto-fallback to edge-tts MP3 (NEVER fails the user turn!)
    try:
        mp3_b64 = e_caller(clean_txt, edge_voice)
        if mp3_b64:
            return mp3_b64, "audio/mpeg", edge_voice, "edge-tts"
    except Exception as exc:
        print(f"[LiveAvatar EdgeTTS Exception] {type(exc).__name__}")

    return None, None, edge_voice, "none"


# ---------------------------------------------------------------------------
# Diagnostic Endpoint (`GET /api/live/diag`) — Protected, ZERO Secret Leak!
# ---------------------------------------------------------------------------

def handle_live_avatar_diag(
    headers: Any,
    remote_host: str = "",
    bot_token: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    cron_secret = (os.environ.get("CRON_SECRET") or "").strip()
    req_cron = _header_get(headers, "X-Cron-Secret")
    authorized = False
    auth_status = 401
    auth_reason = "missing_init_data"

    if cron_secret and req_cron and hmac.compare_digest(cron_secret, req_cron):
        authorized = True
        auth_status = 200
    else:
        authorized, auth_status, _uid, auth_reason = authorize_live_chat_request(
            headers, remote_host=remote_host, bot_token=bot_token
        )

    if not authorized:
        return auth_status, {"ok": False, "error": "Unauthorized", "reason": auth_reason}

    keys = get_live_gemini_keys()
    r_url, r_tok = _get_upstash_redis_config()
    import talking_head as _th

    with _LIVE_ROT_LOCK:
        diag_snap = dict(_LIVE_DIAG_STATE)

    return 200, {
        "ok": True,
        "keys_count": len(keys),
        "live_model_chain": list(LIVE_AVATAR_MODELS),
        "llm_priority": (os.environ.get("LIVE_LLM_PRIORITY") or "gemini").strip().lower(),
        "redis_enabled": bool(r_url and r_tok),
        "d_id_enabled": bool(_th.get_did_api_key()),
        "simli_enabled": bool(_th.get_simli_api_key()),
        "groq_enabled": bool((os.environ.get("GROQ_API_KEY") or "").strip()),
        "last_status": diag_snap.get("last_status", "OK"),
        "last_error_source": diag_snap.get("last_error_source", "none"),
        "last_error_kind": diag_snap.get("last_error_kind", ""),
        "last_model_used": diag_snap.get("last_model_used", ""),
    }


# ---------------------------------------------------------------------------
# Single Combined Anti-Stutter Endpoint (`POST /api/live/turn`) + Backward-Compat Endpoints
# ---------------------------------------------------------------------------

def handle_live_avatar_turn(
    headers: Any,
    raw_body: bytes,
    content_type: str = "application/json",
    remote_host: str = "",
    bot_token: Optional[str] = None,
    llm_fn: Optional[Any] = None,
    gemini_tts_fn: Optional[Any] = None,
    edge_tts_fn: Optional[Any] = None,
    talking_head_fn: Optional[Any] = None,
) -> Tuple[int, Dict[str, Any]]:
    t0 = time.monotonic()
    ok_auth, auth_status, _uid, auth_reason = authorize_live_chat_request(
        headers, remote_host=remote_host, bot_token=bot_token
    )
    if not ok_auth:
        return auth_status, {"ok": False, "error": "Unauthorized Telegram WebApp session", "reason": auth_reason}

    req = parse_live_chat_payload(content_type, raw_body)
    gender, voice_name = normalize_gender_and_voice(
        str(req.get("gender") or "female"),
        str(req.get("voice_name") or req.get("voice") or ""),
    )
    voice_mode = str(req.get("voice_mode") or "fast").strip().lower()
    if voice_mode not in ("fast", "natural"):
        voice_mode = "fast"

    text_in = str(req.get("text") or "").strip()
    audio_b64_in = str(req.get("audio_base64") or "").strip()
    audio_mime_in = str(req.get("audio_mime") or "").strip()
    history_in = req.get("history") if isinstance(req.get("history"), list) else []
    custom_photo_b64 = str(req.get("custom_photo_base64") or "").strip()
    custom_photo_mime = str(req.get("custom_photo_mime") or "image/jpeg").strip()
    use_default_portrait_did = bool(req.get("use_default_portrait_did", False))

    if audio_b64_in:
        ok_aud, aud_status, aud_err, norm_mime = validate_audio_payload(audio_b64_in, audio_mime_in)
        if not ok_aud:
            return aud_status, {"ok": False, "error": aud_err}
        if "," in audio_b64_in and audio_b64_in.lower().startswith("data:"):
            audio_b64_in = audio_b64_in.split(",", 1)[1].strip()
        audio_mime_in = norm_mime
    elif not text_in:
        return 400, {"ok": False, "error": "Missing text or audio_base64"}

    # 1) Single LLM call (Gemini 4-model + Redis rotation + Groq free backup / priority)
    if llm_fn is not None:
        res_tuple = llm_fn(
            gender=gender,
            text=text_in,
            audio_b64=audio_b64_in,
            audio_mime=audio_mime_in,
            history=history_in[-MAX_HISTORY_TURNS:],
        )
        if isinstance(res_tuple, dict):
            llm_res = res_tuple
        elif len(res_tuple) == 6:
            ok_ai, u_tr, r_txt, emo, w_max, a_err = res_tuple
            llm_res = {
                "ok": ok_ai,
                "user_transcript": u_tr,
                "reply_text": r_txt,
                "emotion": emo,
                "was_max_tokens": w_max,
                "model_used": "mock",
                "error_source": "none" if ok_ai else "gemini_llm",
                "error_kind": "daily_quota" if "daily" in str(a_err).lower() else ("rpm" if "429" in str(a_err) else "upstream"),
                "error_code": str(a_err or ""),
                "retry_after_sec": 60 if "daily" in str(a_err).lower() else 15,
            }
        else:
            ok_ai, u_tr, r_txt, a_err = res_tuple
            llm_res = {
                "ok": ok_ai,
                "user_transcript": u_tr,
                "reply_text": r_txt,
                "emotion": "calm",
                "was_max_tokens": False,
                "model_used": "mock",
                "error_source": "none" if ok_ai else "gemini_llm",
                "error_kind": "rpm" if "429" in str(a_err) else "upstream",
                "error_code": str(a_err or ""),
                "retry_after_sec": 15,
            }
    else:
        llm_res = _call_gemini_live_reply_detailed(
            gender=gender,
            text=text_in,
            audio_b64=audio_b64_in,
            audio_mime=audio_mime_in,
            history=history_in[-MAX_HISTORY_TURNS:],
            max_output_tokens=LIVE_TURN_MAX_OUTPUT_TOKENS,
            concise_turn=True,
        )

    if not llm_res.get("ok") or not llm_res.get("reply_text"):
        err_source = str(llm_res.get("error_source") or "gemini_llm")
        err_kind = str(llm_res.get("error_kind") or "rpm")
        err_code = str(llm_res.get("error_code") or "429 rpm")[:40]
        retry_after = max(10, int(llm_res.get("retry_after_sec") or (60 if err_kind == "daily_quota" else 15)))
        http_status = 429 if err_kind in ("rpm", "daily_quota") else 503
        if err_kind == "daily_quota":
            msg_kh = (
                "⚠️ កូតា Gemini ប្រចាំថ្ងៃអស់ហើយ — សូមបន្ថែម GROQ_API_KEY (ឥតគិតថ្លៃ) ក្នុង Vercel "
                "ដើម្បីនិយាយបន្តបានរាប់ពាន់ដង/ថ្ងៃ!"
            )
        else:
            msg_kh = "កូតា API កំពុងមមាញឹក — សូមរង់ចាំបន្តិចរួចសាកម្ដងទៀត។"
        return http_status, {
            "ok": False,
            "error": msg_kh,
            "error_source": err_source,
            "error_kind": err_kind,
            "error_code": err_code,
            "retry_after_sec": retry_after,
        }

    clean_reply = enforce_gender_pronouns(strip_markdown_for_speech(llm_res["reply_text"]), gender)
    clean_reply, was_trimmed = trim_incomplete_sentence(clean_reply, was_max_tokens=bool(llm_res.get("was_max_tokens")))
    norm_emo = llm_res.get("emotion") if llm_res.get("emotion") in VALID_EMOTIONS else "calm"

    # 2) Single TTS call (`edge-tts` in fast mode; Gemini TTS 4.5s + silent fallback in natural mode)
    audio_b64_out, audio_mime_out, voice_used, tts_provider = synthesize_human_tts(
        clean_reply,
        gender=gender,
        voice_name=voice_name,
        voice_mode=voice_mode,
        gemini_tts_fn=gemini_tts_fn,
        edge_tts_fn=edge_tts_fn,
    )

    # 3) Optional Real Human Photo Talking-Head Video (`D_ID_API_KEY`, max 9s; works on BOTH uploaded
    #    photo AND default front-facing studio portrait! NEVER fails the turn on 429/402/timeout!)
    import talking_head as _th

    th_enabled = _th.is_talking_head_enabled()
    video_url: Optional[str] = None
    d_id_fallback = False

    did_photo_b64 = custom_photo_b64
    did_photo_mime = custom_photo_mime
    if not did_photo_b64 and use_default_portrait_did and (talking_head_fn is not None or _th.get_did_api_key()):
        def_bytes, def_mime = get_default_avatar_image_bytes(gender)
        if def_bytes:
            did_photo_b64 = base64.b64encode(def_bytes).decode("ascii")
            did_photo_mime = def_mime

    if did_photo_b64 and audio_b64_out and (talking_head_fn is not None or _th.get_did_api_key()):
        th_caller = talking_head_fn or _th.create_did_talk_from_media
        try:
            try:
                ok_vid, vid_payload = th_caller(
                    image_b64=did_photo_b64,
                    image_mime=did_photo_mime,
                    audio_b64=audio_b64_out,
                    audio_mime=audio_mime_out or "audio/mpeg",
                    timeout_sec=DID_TURN_TIMEOUT_SEC,
                )
            except TypeError:
                ok_vid, vid_payload = th_caller(
                    image_b64=did_photo_b64,
                    image_mime=did_photo_mime,
                    audio_b64=audio_b64_out,
                    audio_mime=audio_mime_out or "audio/mpeg",
                )
            if ok_vid and isinstance(vid_payload, dict) and str(vid_payload.get("video_url") or "").startswith("https://"):
                video_url = str(vid_payload["video_url"])
            else:
                d_id_fallback = True
                _record_diag(
                    error_source="d_id",
                    error_kind=str((vid_payload or {}).get("error") or "d_id_unavailable")[:32],
                )
        except Exception as exc:
            d_id_fallback = True
            _record_diag(error_source="d_id", error_kind=type(exc).__name__)
            print(f"[LiveAvatar TalkingHead Fallback] err={type(exc).__name__}")

    latency_ms = int((time.monotonic() - t0) * 1000)
    return 200, {
        "ok": True,
        "user_transcript": strip_markdown_for_speech(llm_res.get("user_transcript") or text_in),
        "reply_text": clean_reply,
        "emotion": norm_emo,
        "gender": gender,
        "voice_mode": voice_mode,
        "model_used": str(llm_res.get("model_used") or ""),
        "audio_base64": audio_b64_out,
        "audio_mime": audio_mime_out,
        "voice_used": voice_used,
        "tts_provider_used": tts_provider,
        "video_url": video_url,
        "d_id_fallback": d_id_fallback,
        "talking_head_enabled": th_enabled,
        "truncated_trimmed": was_trimmed,
        "latency_ms": latency_ms,
    }


def handle_live_avatar_reply(
    headers: Any,
    raw_body: bytes,
    content_type: str = "application/json",
    remote_host: str = "",
    bot_token: Optional[str] = None,
    llm_fn: Optional[Any] = None,
) -> Tuple[int, Dict[str, Any]]:
    ok_auth, auth_status, _uid, auth_reason = authorize_live_chat_request(
        headers, remote_host=remote_host, bot_token=bot_token
    )
    if not ok_auth:
        return auth_status, {"ok": False, "error": "Unauthorized Telegram WebApp session", "reason": auth_reason}

    req = parse_live_chat_payload(content_type, raw_body)
    gender, voice_name = normalize_gender_and_voice(
        str(req.get("gender") or "female"),
        str(req.get("voice") or ""),
    )
    text_in = str(req.get("text") or "").strip()
    audio_b64 = str(req.get("audio_base64") or "").strip()
    audio_mime = str(req.get("audio_mime") or "").strip()
    history = req.get("history") if isinstance(req.get("history"), list) else []

    if audio_b64:
        ok_aud, aud_status, aud_err, norm_mime = validate_audio_payload(audio_b64, audio_mime)
        if not ok_aud:
            return aud_status, {"ok": False, "error": aud_err}
        if "," in audio_b64 and audio_b64.lower().startswith("data:"):
            audio_b64 = audio_b64.split(",", 1)[1].strip()
        audio_mime = norm_mime
    elif not text_in:
        return 400, {"ok": False, "error": "Missing text or audio_base64"}

    llm_caller = llm_fn or _call_gemini_live_reply
    res_tuple = llm_caller(
        gender=gender,
        text=text_in,
        audio_b64=audio_b64,
        audio_mime=audio_mime,
        history=history,
    )
    if len(res_tuple) == 6:
        ok_ai, user_tr, raw_reply, emo, was_max, ai_err = res_tuple
    else:
        ok_ai, user_tr, raw_reply, ai_err = res_tuple
        emo, was_max = "calm", False

    if not ok_ai or not raw_reply:
        err_code = str(ai_err or "busy")[:40]
        return 503, {
            "ok": False,
            "error": f"AI កំពុងជាប់រវល់ ({err_code}) — សូមសាកម្ដងទៀត។",
            "error_source": "gemini_llm",
            "error_kind": "rpm" if "429" in err_code else "upstream",
            "error_code": err_code,
            "retry_after_sec": 15,
        }

    clean_reply = enforce_gender_pronouns(strip_markdown_for_speech(raw_reply), gender)
    clean_reply, was_trimmed = trim_incomplete_sentence(clean_reply, was_max_tokens=was_max)
    sentences = split_spoken_sentences(clean_reply)
    norm_emo = emo if emo in VALID_EMOTIONS else "calm"

    return 200, {
        "ok": True,
        "user_transcript": strip_markdown_for_speech(user_tr or text_in),
        "reply_text": clean_reply,
        "sentences": sentences,
        "emotion": norm_emo,
        "gender": gender,
        "voice": voice_name,
        "truncated_trimmed": was_trimmed,
    }


def handle_live_avatar_tts(
    headers: Any,
    raw_body: bytes,
    content_type: str = "application/json",
    remote_host: str = "",
    bot_token: Optional[str] = None,
    gemini_tts_fn: Optional[Any] = None,
    edge_tts_fn: Optional[Any] = None,
) -> Tuple[int, Dict[str, Any]]:
    ok_auth, auth_status, _uid, auth_reason = authorize_live_chat_request(
        headers, remote_host=remote_host, bot_token=bot_token
    )
    if not ok_auth:
        return auth_status, {"ok": False, "error": "Unauthorized Telegram WebApp session", "reason": auth_reason}

    req = parse_live_chat_payload(content_type, raw_body)
    text_in = str(req.get("text") or "").strip()
    if not text_in:
        return 400, {"ok": False, "error": "Missing text"}

    gender, target_voice = normalize_gender_and_voice(str(req.get("gender") or "female"), str(req.get("voice") or ""))
    voice_mode = str(req.get("voice_mode") or "natural").strip().lower()
    audio_b64, audio_mime, voice_used, provider = synthesize_human_tts(
        text_in,
        gender=gender,
        voice_name=target_voice,
        voice_mode=voice_mode,
        gemini_tts_fn=gemini_tts_fn,
        edge_tts_fn=edge_tts_fn,
    )
    return 200, {
        "ok": True,
        "audio_base64": audio_b64,
        "audio_mime": audio_mime,
        "voice_used": voice_used,
        "provider": provider,
    }


def handle_live_avatar_chat(
    headers: Any,
    raw_body: bytes,
    content_type: str = "application/json",
    remote_host: str = "",
    bot_token: Optional[str] = None,
    llm_fn: Optional[Any] = None,
    tts_fn: Optional[Any] = None,
    gemini_tts_fn: Optional[Any] = None,
) -> Tuple[int, Dict[str, Any]]:
    st_rep, rep = handle_live_avatar_reply(
        headers=headers,
        raw_body=raw_body,
        content_type=content_type,
        remote_host=remote_host,
        bot_token=bot_token,
        llm_fn=llm_fn,
    )
    if st_rep != 200 or not rep.get("ok"):
        return st_rep, rep

    gender = str(rep.get("gender") or "female")
    voice_pref = str(rep.get("voice") or DEFAULT_GEMINI_VOICE[gender])
    clean_reply = str(rep.get("reply_text") or "")

    if tts_fn is not None:
        edge_v = EDGE_FALLBACK_VOICES[gender]
        try:
            mp3_b64 = tts_fn(clean_text_for_tts(clean_reply), edge_v)
        except Exception:
            mp3_b64 = None
        return 200, {
            "ok": True,
            "user_transcript": rep.get("user_transcript", ""),
            "reply_text": clean_reply,
            "sentences": rep.get("sentences", []),
            "emotion": rep.get("emotion", "calm"),
            "audio_base64": mp3_b64 if mp3_b64 else None,
            "audio_mime": "audio/mpeg" if mp3_b64 else None,
            "voice_used": edge_v,
            "provider": "edge-tts" if mp3_b64 else "none",
        }

    audio_b64, audio_mime, voice_used, provider = synthesize_human_tts(
        clean_reply,
        gender=gender,
        voice_name=voice_pref,
        voice_mode="natural",
        gemini_tts_fn=gemini_tts_fn,
    )
    return 200, {
        "ok": True,
        "user_transcript": rep.get("user_transcript", ""),
        "reply_text": clean_reply,
        "sentences": rep.get("sentences", []),
        "emotion": rep.get("emotion", "calm"),
        "audio_base64": audio_b64,
        "audio_mime": audio_mime,
        "voice_used": voice_used,
        "provider": provider,
    }


# ---------------------------------------------------------------------------
# Self-Contained Human Portrait Living Avatar & Clean Live Call Mini App (`GET /live?mode=avatar`)
# ---------------------------------------------------------------------------

def get_live_avatar_html() -> str:
    """
    Returns self-contained Human Portrait Living Avatar Mini App:
    - ZERO primitive Three.js sphere head! Default portraits are clean front-facing studio human
      portraits (`/api/live/avatar-image?gender=male|female`) ready for D-ID Talking-Head out of the
      box + smooth 2.5D Living Portrait animation & sleek equalizer visualizer bar!
    - Three.js WebGL `GLTFLoader` is reserved EXCLUSIVELY for real `.glb` 3D avatar uploads!
    - Single-place countdown UI (no duplicated countdown text/buttons!) + `🩺` Diagnostics icon button
      calling `GET /api/live/diag` (ZERO secrets!).
    - Strict `isRequestInFlight` lock, Hybrid `SpeechRecognition` (`km-KH`) -> `MediaRecorder` (`16kbps`),
      Echo-Lock (`450ms`), 100% isolated `live_avatar_male` / `live_avatar_female`, zero `innerHTML`.
    """
    try:
        import talking_head as _th
        th_status = _th.get_talking_head_status()
    except Exception:
        th_status = {"enabled": False, "provider": "none", "supports_photo_video": False, "supports_simli": False}

    cfg_json = json.dumps({
        "talkingHeadEnabled": bool(th_status.get("supports_photo_video")),
        "talkingHeadProvider": str(th_status.get("provider") or "none"),
    }, separators=(",", ":"))

    html_tpl = r"""<!DOCTYPE html>
<html lang="km">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>Live AI Call</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Battambang:wght@400;700&family=Noto+Sans+Khmer:wght@400;500;600;700&display=swap" rel="stylesheet">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<script src="https://cdn.jsdelivr.net/npm/three@0.147.0/build/three.min.js" defer></script>
<script src="https://cdn.jsdelivr.net/npm/three@0.147.0/examples/js/loaders/GLTFLoader.js" defer></script>
<style>
  :root {
    --bg1: #2b103f;
    --bg2: #0a0819;
    --accent: #ec4899;
    --accent2: #a855f7;
    --glow: rgba(236, 72, 153, 0.46);
    --surface: rgba(255, 255, 255, 0.08);
    --border: rgba(255, 255, 255, 0.14);
    --text: #f8fafc;
    --muted: #94a3b8;
  }
  body[data-gender="male"] {
    --bg1: #0c2142;
    --bg2: #050a16;
    --accent: #38bdf8;
    --accent2: #6366f1;
    --glow: rgba(56, 189, 248, 0.46);
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body, button, div, span, pre {
    font-family: "Noto Sans Khmer", "Battambang", "Khmer OS Battambang", sans-serif;
    letter-spacing: 0;
  }
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden;
    background: radial-gradient(circle at 50% 28%, var(--bg1) 0%, var(--bg2) 66%, #03050b 100%);
    color: var(--text);
    transition: background 0.35s ease;
  }
  .shell {
    position: relative; display: flex; flex-direction: column; justify-content: space-between;
    height: 100dvh; max-width: 480px; margin: 0 auto;
    padding: max(10px, env(safe-area-inset-top)) 14px max(14px, env(safe-area-inset-bottom));
    gap: 6px;
  }
  .top-header { display: flex; flex-direction: column; gap: 6px; flex-shrink: 0; }
  .top-row { display: flex; align-items: center; gap: 6px; }
  .pill-switch {
    display: grid; grid-template-columns: 1fr 1fr; flex: 1;
    background: var(--surface); border: 1px solid var(--border); border-radius: 999px; padding: 3px;
  }
  .pill-btn {
    border: 0; background: transparent; color: var(--muted); border-radius: 999px;
    padding: 7px 10px; font-size: 13px; font-weight: 700; cursor: pointer;
    transition: all 0.2s ease; line-height: 1.3;
  }
  .pill-btn.active {
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    color: #fff; box-shadow: 0 3px 12px var(--glow);
  }
  .icon-btn {
    border: 1px solid var(--border); background: var(--surface); color: var(--text);
    border-radius: 999px; width: 37px; height: 37px; font-size: 15px; cursor: pointer;
    display: flex; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .mode-row { display: flex; align-items: center; justify-content: center; gap: 6px; flex-wrap: wrap; }
  .mode-switch {
    display: inline-flex; background: rgba(255,255,255,0.06);
    border: 1px solid var(--border); border-radius: 999px; padding: 2px; gap: 2px;
  }
  .mode-chip {
    border: 0; background: transparent; color: var(--muted); border-radius: 999px;
    padding: 4px 10px; font-size: 11.5px; font-weight: 700; cursor: pointer; transition: all 0.2s ease;
  }
  .mode-chip.active { background: rgba(255,255,255,0.16); color: #fff; }
  .voice-chips { display: flex; align-items: center; justify-content: center; gap: 5px; }
  .voice-chips.hidden { display: none; }
  .v-chip {
    border: 1px solid var(--border); background: rgba(255,255,255,0.05); color: var(--muted);
    border-radius: 999px; padding: 3px 10px; font-size: 11px; font-weight: 600; cursor: pointer;
  }
  .v-chip.active { border-color: var(--accent); color: #fff; background: rgba(255,255,255,0.15); }

  .stage {
    flex: 1; min-height: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 10px; position: relative;
  }
  .avatar-wrap {
    position: relative; width: min(63vw, 250px); height: min(63vw, 250px);
    display: flex; align-items: center; justify-content: center;
    cursor: pointer; user-select: none; perspective: 720px;
  }
  .halo {
    position: absolute; inset: -14px; border-radius: 50%;
    background: radial-gradient(circle, var(--glow) 0%, transparent 72%);
    opacity: 0.44; transition: transform 0.08s linear, opacity 0.25s ease;
    pointer-events: none;
  }
  .halo-ring {
    position: absolute; inset: -5px; border-radius: 50%;
    border: 2.5px solid var(--accent); opacity: 0.34;
    transition: transform 0.08s linear, opacity 0.2s ease, border-color 0.25s ease;
    pointer-events: none;
  }
  .avatar-frame {
    position: relative; width: 100%; height: 100%; border-radius: 50%; overflow: hidden;
    border: 3px solid rgba(255, 255, 255, 0.3);
    background: radial-gradient(circle at 50% 24%, rgba(255,255,255,0.14), rgba(10,16,34,0.96));
    box-shadow: 0 22px 54px rgba(0, 0, 0, 0.62), inset 0 0 24px rgba(255,255,255,0.08);
    transform-style: preserve-3d;
    transition: transform 0.14s ease-out;
  }
  #portraitImg, #talkingHeadVideo, #glbCanvas3d {
    position: absolute; inset: 0; width: 100%; height: 100%; display: block;
  }
  #portraitImg, #talkingHeadVideo { object-fit: cover; object-position: center 20%; }
  #talkingHeadVideo, #glbCanvas3d { display: none; }

  .viz-bar {
    position: absolute; bottom: 10px; left: 50%; transform: translateX(-50%);
    display: flex; align-items: flex-end; justify-content: center; gap: 3px;
    height: 20px; padding: 3px 10px; border-radius: 999px;
    background: rgba(8, 12, 24, 0.68); border: 1px solid rgba(255,255,255,0.18);
    backdrop-filter: blur(6px); pointer-events: none;
  }
  .viz-stick {
    width: 3px; height: 4px; border-radius: 3px;
    background: linear-gradient(to top, var(--accent), #fff);
    transition: height 0.06s linear;
  }

  .status-row { display: flex; align-items: center; justify-content: center; gap: 6px; flex-wrap: wrap; }
  .status-pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 5px 13px;
    border-radius: 999px; background: var(--surface); border: 1px solid var(--border);
    font-size: 12px; font-weight: 600; color: #e2e8f0;
  }
  .latency-badge {
    display: none; padding: 4px 9px; border-radius: 999px;
    background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(16, 185, 129, 0.34);
    color: #a7f3d0; font-size: 11px; font-weight: 700;
  }
  .latency-badge.visible { display: inline-flex; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: #22c55e; box-shadow: 0 0 8px #22c55e; }
  .status-pill[data-state="listening"] .dot { background: #ef4444; box-shadow: 0 0 10px #ef4444; }
  .status-pill[data-state="thinking"] .dot { background: #f59e0b; box-shadow: 0 0 10px #f59e0b; }
  .status-pill[data-state="speaking"] .dot { background: var(--accent); box-shadow: 0 0 12px var(--accent); }
  .status-pill[data-state="cooldown"] .dot, .status-pill[data-state="error"] .dot { background: #f97316; box-shadow: 0 0 10px #f97316; }

  .subtitle-box {
    width: 100%; min-height: 50px; max-height: 76px; padding: 8px 13px;
    border-radius: 16px; background: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(255, 255, 255, 0.1);
    text-align: center; font-size: 13px; line-height: 1.5; color: #f8fafc;
    overflow: hidden; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical;
  }
  .retry-bar { display: none; align-items: center; justify-content: center; width: 100%; }
  .retry-bar.visible { display: flex; }
  .retry-btn {
    border: 1px solid rgba(251, 146, 60, 0.6); background: rgba(251, 146, 60, 0.2);
    color: #fed7aa; border-radius: 999px; padding: 6px 16px; font-size: 12.5px; font-weight: 700; cursor: pointer;
  }
  .notice-banner {
    display: none; width: 100%; padding: 6px 11px; border-radius: 11px;
    background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.3);
    color: #bae6fd; font-size: 11px; line-height: 1.45; text-align: center;
  }
  .notice-banner.visible { display: block; }

  .controls { display: flex; flex-direction: column; align-items: center; gap: 6px; flex-shrink: 0; }
  .call-btn {
    width: 100%; border: 0; border-radius: 999px; padding: 13px 20px;
    font-size: 15px; font-weight: 700; color: #fff; cursor: pointer;
    background: linear-gradient(135deg, #10b981, #059669);
    box-shadow: 0 10px 26px rgba(16, 185, 129, 0.38);
    transition: transform 0.14s ease, background 0.25s ease;
  }
  .call-btn:active { transform: scale(0.98); }
  .call-btn.active-call {
    background: linear-gradient(135deg, #ef4444, #dc2626);
    box-shadow: 0 10px 26px rgba(239, 68, 68, 0.44);
  }
  .sub-actions { display: flex; align-items: center; justify-content: center; gap: 8px; width: 100%; }
  .mini-btn {
    border: 1px solid var(--border); background: var(--surface); color: #e2e8f0;
    border-radius: 999px; padding: 6px 12px; font-size: 12px; font-weight: 600; cursor: pointer;
  }
  .hint-line { font-size: 11px; color: var(--muted); text-align: center; }

  .drawer-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.58); display: none; z-index: 40; }
  .drawer-backdrop.open { display: block; }
  .history-drawer {
    position: fixed; left: 50%; bottom: 0; transform: translate(-50%, 102%);
    width: min(100%, 480px); max-height: 66dvh; z-index: 50;
    background: #0f172a; border-top: 1px solid var(--border);
    border-radius: 20px 20px 0 0; display: flex; flex-direction: column;
    transition: transform 0.24s ease; padding: 12px 14px max(14px, env(safe-area-inset-bottom));
  }
  .history-drawer.open { transform: translate(-50%, 0); }
  .drawer-head {
    display: flex; align-items: center; justify-content: space-between;
    padding-bottom: 8px; border-bottom: 1px solid var(--border); font-weight: 700; font-size: 14px;
  }
  .drawer-list { flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; padding: 10px 0; }
  .msg-row {
    max-width: 88%; padding: 8px 12px; border-radius: 14px; font-size: 13px;
    line-height: 1.5; white-space: pre-wrap; word-break: break-word;
  }
  .msg-row.user { align-self: flex-end; background: linear-gradient(135deg, #2563eb, #4f46e5); color: #fff; }
  .msg-row.ai { align-self: flex-start; background: rgba(255,255,255,0.09); border: 1px solid var(--border); color: #f8fafc; }
  .drawer-input-row { display: flex; gap: 7px; padding-top: 6px; border-top: 1px solid var(--border); }
  .drawer-input {
    flex: 1; border: 1px solid var(--border); background: rgba(255,255,255,0.07); color: #fff;
    border-radius: 999px; padding: 9px 14px; font-size: 13px; outline: none;
  }
  .drawer-send {
    border: 0; border-radius: 999px; padding: 0 16px; font-weight: 700; font-size: 13px;
    background: linear-gradient(135deg, var(--accent), var(--accent2)); color: #fff; cursor: pointer;
  }

  .diag-modal {
    position: fixed; left: 50%; top: 50%; transform: translate(-50%, -50%) scale(0.94);
    width: min(92vw, 390px); z-index: 60; display: none;
    background: #0f172a; border: 1px solid rgba(255,255,255,0.2);
    border-radius: 18px; padding: 14px 16px; box-shadow: 0 24px 60px rgba(0,0,0,0.7);
  }
  .diag-modal.open { display: block; transform: translate(-50%, -50%) scale(1); }
  .diag-pre {
    margin: 10px 0 0; padding: 10px 12px; border-radius: 12px;
    background: rgba(255,255,255,0.06); border: 1px solid var(--border);
    font-size: 12.5px; line-height: 1.65; color: #e2e8f0; white-space: pre-wrap; word-break: break-word;
  }
</style>
</head>
<body data-gender="female">
<div class="shell">
  <div class="top-header">
    <div class="top-row">
      <div class="pill-switch" role="tablist">
        <button id="btnMale" class="pill-btn" type="button">👨 ប្រុស</button>
        <button id="btnFemale" class="pill-btn active" type="button">👩 ស្រី</button>
      </div>
      <button id="btnDiag" class="icon-btn" type="button" title="ឆែកស្ថានភាពប្រព័ន្ធ">🩺</button>
      <button id="btnDrawer" class="icon-btn" type="button" title="ប្រវត្តិសន្ទនា & វាយអក្សរ">💬</button>
    </div>

    <div class="mode-row">
      <div class="mode-switch" role="group" aria-label="Voice speed mode">
        <button id="btnModeFast" class="mode-chip active" type="button">⚡ រហ័ស</button>
        <button id="btnModeNatural" class="mode-chip" type="button">🎙️ ធម្មជាតិ</button>
      </div>
      <div id="voiceChips" class="voice-chips hidden"></div>
    </div>
  </div>

  <div class="stage">
    <div id="avatarWrap" class="avatar-wrap" title="ចុចដើម្បីនិយាយកាត់ AI">
      <div id="halo" class="halo"></div>
      <div id="haloRing" class="halo-ring"></div>
      <div id="avatarFrame" class="avatar-frame">
        <img id="portraitImg" alt="AI Portrait" src="/api/live/avatar-image?gender=female">
        <video id="talkingHeadVideo" playsinline></video>
        <canvas id="glbCanvas3d"></canvas>
        <div id="vizBar" class="viz-bar" aria-hidden="true">
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
        </div>
      </div>
    </div>

    <div class="status-row">
      <div id="statusPill" class="status-pill" data-state="idle">
        <span class="dot"></span>
        <span id="statusText">រួចរាល់ — ចុចចាប់ផ្ដើមនិយាយផ្ទាល់</span>
      </div>
      <div id="latencyBadge" class="latency-badge"></div>
    </div>

    <div id="subtitleBox" class="subtitle-box">ចុច «📞 ចាប់ផ្ដើមនិយាយផ្ទាល់» ដើម្បីនិយាយឆ្លើយឆ្លងស្វ័យប្រវត្តិជាមួយ AI Avatar!</div>
    <div id="retryBar" class="retry-bar">
      <button id="btnManualRetry" class="retry-btn" type="button">🔄 សាកម្ដងទៀត</button>
    </div>
    <div id="noticeBanner" class="notice-banner"></div>
  </div>

  <div class="controls">
    <button id="btnCall" class="call-btn" type="button">📞 ចាប់ផ្ដើមនិយាយផ្ទាល់</button>
    <div class="sub-actions">
      <button id="btnUpload" class="mini-btn" type="button">🖼️ ប្ដូររូប / 3D .glb</button>
      <button id="btnResetPhoto" class="mini-btn" type="button">↺ រូបដើម</button>
      <input id="avatarFile" type="file" accept="image/jpeg,image/png,image/webp,.glb,model/gltf-binary" hidden>
    </div>
    <div class="hint-line">ចុចលើរូប AI ពេលកំពុងនិយាយ ដើម្បីកាត់សម្ដីភ្លាម • ការពារ Echo ស្វ័យប្រវត្តិ</div>
  </div>
</div>

<div id="drawerBackdrop" class="drawer-backdrop"></div>
<div id="historyDrawer" class="history-drawer">
  <div class="drawer-head">
    <span>💬 ប្រវត្តិសន្ទនា</span>
    <button id="btnCloseDrawer" class="mini-btn" type="button">✕ បិទ</button>
  </div>
  <div id="drawerList" class="drawer-list"></div>
  <div class="drawer-input-row">
    <input id="drawerInput" class="drawer-input" type="text" placeholder="វាយសំណួរ..." autocomplete="off">
    <button id="drawerSend" class="drawer-send" type="button">ផ្ញើ</button>
  </div>
</div>

<div id="diagModal" class="diag-modal" role="dialog" aria-label="System Diagnostics">
  <div class="drawer-head">
    <span>🩺 ស្ថានភាពប្រព័ន្ធ Live AI</span>
    <button id="btnCloseDiag" class="mini-btn" type="button">✕ បិទ</button>
  </div>
  <pre id="diagText" class="diag-pre">កំពុងពិនិត្យស្ថានភាព...</pre>
</div>

<script>
window.__LIVE_CFG__ = __LIVE_CFG_JSON__;
(function () {
  "use strict";
  const tg = (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : null;
  if (tg) { try { tg.ready(); tg.expand(); } catch (_) {} }

  const LIVE_CFG = window.__LIVE_CFG__ || { talkingHeadEnabled: false, talkingHeadProvider: "none" };
  const VOICE_CATALOG = {
    male: ["Charon", "Orus", "Puck"],
    female: ["Aoede", "Kore", "Zephyr"],
  };
  const DEFAULT_PORTRAIT_URLS = {
    male: "/api/live/avatar-image?gender=male",
    female: "/api/live/avatar-image?gender=female",
  };
  // 100% isolated per-gender avatar storage (`live_avatar_male` vs `live_avatar_female`)
  const AVATAR_STORAGE_KEYS = {
    male: "live_avatar_male",
    female: "live_avatar_female",
  };
  const LEGACY_PHOTO_KEYS = {
    male: "avatar_custom_male",
    female: "avatar_custom_female",
  };
  const PREF_KEY = "live_avatar_prefs_v5";
  const MIN_SPEECH_MS = 450;
  const SILENCE_SEND_MS = 1050;
  const MAX_UTTERANCE_MS = 11000;
  const NOISE_CALIB_MS = 500;
  const ECHO_COOLDOWN_MS = 450;

  let gender = "female";
  let voiceMode = "fast";
  let selectedVoice = { male: "Charon", female: "Aoede" };
  let history = [];
  let inCall = false;
  let state = "idle";
  let activeAvatarKind = "portrait"; // "portrait" | "glb"

  // Strict single-flight lock & single-place countdown guard (ZERO retry storm!)
  let isRequestInFlight = false;
  let echoLocked = false;
  let cooldownUntilMs = 0;
  let cooldownInterval = null;
  let lastFailedPayload = null;
  let activeTurnId = 0;

  // Hybrid Browser SpeechRecognition (`km-KH`) -> MediaRecorder fallback
  const SpeechRecCtor = window.SpeechRecognition || window.webkitSpeechRecognition || null;
  let speechRec = null;
  let browserSttFailed = false;

  let micStream = null;
  let vadAudioCtx = null;
  let vadAnalyser = null;
  let mediaRecorder = null;
  let recChunks = [];
  let recMime = "audio/webm";
  let vadRaf = 0;
  let speechDetected = false;
  let speechStartAt = 0;
  let speechDurationMs = 0;
  let peakRms = 0;
  let noiseFloor = 0.015;
  let noiseSamples = [];
  let listenStartedAt = 0;
  let lastVoiceAt = 0;
  let recordStartedAt = 0;

  // Audio playback & Living Portrait visualizer state
  let playAudioCtx = null;
  let playAnalyser = null;
  let playFreqData = null;
  let currentAudioEl = null;
  let currentObjUrl = null;
  let currentVideoEl = null;
  let playLevel = 0;
  let lipJaw = 0;
  let lipRound = 0;
  let blinkVal = 0;
  let nextBlinkAt = performance.now() + 2600;
  let blinkPhase = 0;

  // Three.js WebGL used EXCLUSIVELY when user uploads a real `.glb` 3D avatar!
  let threeRenderer = null;
  let threeScene = null;
  let threeCamera = null;
  let activeGlbRoot = null;
  let customGlbByGender = { male: null, female: null };
  let customGlbMorphsByGender = { male: [], female: [] };

  // DOM refs
  const btnMale = document.getElementById("btnMale");
  const btnFemale = document.getElementById("btnFemale");
  const btnDiag = document.getElementById("btnDiag");
  const btnDrawer = document.getElementById("btnDrawer");
  const btnModeFast = document.getElementById("btnModeFast");
  const btnModeNatural = document.getElementById("btnModeNatural");
  const voiceChips = document.getElementById("voiceChips");
  const avatarWrap = document.getElementById("avatarWrap");
  const avatarFrame = document.getElementById("avatarFrame");
  const portraitImg = document.getElementById("portraitImg");
  const talkingHeadVideo = document.getElementById("talkingHeadVideo");
  const glbCanvas3d = document.getElementById("glbCanvas3d");
  const vizSticks = Array.from(document.querySelectorAll("#vizBar .viz-stick"));
  const halo = document.getElementById("halo");
  const haloRing = document.getElementById("haloRing");
  const statusPill = document.getElementById("statusPill");
  const statusText = document.getElementById("statusText");
  const latencyBadge = document.getElementById("latencyBadge");
  const subtitleBox = document.getElementById("subtitleBox");
  const retryBar = document.getElementById("retryBar");
  const btnManualRetry = document.getElementById("btnManualRetry");
  const noticeBanner = document.getElementById("noticeBanner");
  const btnCall = document.getElementById("btnCall");
  const btnUpload = document.getElementById("btnUpload");
  const btnResetPhoto = document.getElementById("btnResetPhoto");
  const avatarFile = document.getElementById("avatarFile");
  const btnCloseDrawer = document.getElementById("btnCloseDrawer");
  const drawerBackdrop = document.getElementById("drawerBackdrop");
  const historyDrawer = document.getElementById("historyDrawer");
  const drawerList = document.getElementById("drawerList");
  const drawerInput = document.getElementById("drawerInput");
  const drawerSend = document.getElementById("drawerSend");
  const diagModal = document.getElementById("diagModal");
  const diagText = document.getElementById("diagText");
  const btnCloseDiag = document.getElementById("btnCloseDiag");

  // -------------------------------------------------------------------------
  // On-Demand Three.js GLB Loader (ONLY for uploaded `.glb` 3D files!)
  // -------------------------------------------------------------------------
  function ensureGlbThreeRenderer() {
    if (threeRenderer) return true;
    if (!window.THREE || !window.THREE.GLTFLoader || !glbCanvas3d) return false;
    try {
      const T = window.THREE;
      threeRenderer = new T.WebGLRenderer({ canvas: glbCanvas3d, antialias: true, alpha: true, powerPreference: "high-performance" });
      threeRenderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      const rect = avatarFrame.getBoundingClientRect();
      const sz = Math.max(220, Math.round(rect.width || 250));
      threeRenderer.setSize(sz, sz, false);

      threeScene = new T.Scene();
      threeCamera = new T.PerspectiveCamera(34, 1, 0.1, 30);
      threeCamera.position.set(0, 0.04, 3.15);
      threeScene.add(new T.HemisphereLight(0xf8fafc, 0x1e293b, 1.0));
      const key = new T.DirectionalLight(0xfff5eb, 1.05);
      key.position.set(2.2, 2.8, 3.2);
      threeScene.add(key);
      return true;
    } catch (_) {
      threeRenderer = null;
      return false;
    }
  }

  function loadCustomGlbFile(file) {
    if (!ensureGlbThreeRenderer()) {
      showNotice("ឧបករណ៍នេះមិនគាំទ្រ WebGL 3D .glb ទេ — សូមប្រើរូបភាព JPG/PNG ឬរូបមនុស្សដើម!");
      return;
    }
    const targetG = gender;
    const url = URL.createObjectURL(file);
    const loader = new window.THREE.GLTFLoader();
    loader.load(
      url,
      function (gltf) {
        URL.revokeObjectURL(url);
        const root = gltf.scene;
        const morphs = [];
        const T = window.THREE;
        const box = new T.Box3().setFromObject(root);
        const size = new T.Vector3();
        const center = new T.Vector3();
        box.getSize(size);
        box.getCenter(center);
        const maxDim = Math.max(size.x, size.y, size.z) || 1;
        const scale = 2.0 / maxDim;
        root.scale.setScalar(scale);
        root.position.set(-center.x * scale, -center.y * scale - (size.y > size.x * 1.6 ? 0.52 : 0.05), -center.z * scale);
        root.traverse(function (obj) {
          if (obj.isMesh && obj.morphTargetDictionary && obj.morphTargetInfluences) {
            morphs.push(obj);
          }
        });
        customGlbByGender[targetG] = root;
        customGlbMorphsByGender[targetG] = morphs;
        try {
          localStorage.removeItem(AVATAR_STORAGE_KEYS[targetG]);
          localStorage.removeItem(LEGACY_PHOTO_KEYS[targetG]);
        } catch (_) {}
        if (gender === targetG) {
          applyAvatarDisplay();
          showNotice("បានដាក់ 3D Human Avatar (.glb) សម្រាប់ភេទ" + (targetG === "male" ? "ប្រុស" : "ស្រី") + "រួចរាល់!");
        }
      },
      undefined,
      function () {
        URL.revokeObjectURL(url);
        showNotice("មិនអាចអានឯកសារ .glb នេះបានទេ — សូមពិនិត្យឯកសារ 3D ឡើងវិញ។");
      }
    );
  }

  function applyGlbMorph(names, value) {
    const meshes = customGlbMorphsByGender[gender] || [];
    for (let i = 0; i < meshes.length; i++) {
      const dict = meshes[i].morphTargetDictionary;
      const inf = meshes[i].morphTargetInfluences;
      for (let j = 0; j < names.length; j++) {
        const idx = dict[names[j]];
        if (typeof idx === "number") inf[idx] = value;
      }
    }
  }

  // -------------------------------------------------------------------------
  // Preferences, Isolated Per-Gender Portraits & Safe DOM (`textContent` ONLY!)
  // -------------------------------------------------------------------------
  function getSavedPhotoForGender(g) {
    try {
      const raw = localStorage.getItem(AVATAR_STORAGE_KEYS[g]);
      if (raw && raw.startsWith("data:image/")) return raw;
    } catch (_) {}
    return "";
  }

  function loadPrefs() {
    try {
      const saved = JSON.parse(localStorage.getItem(PREF_KEY) || "{}");
      if (saved.gender === "male" || saved.gender === "female") gender = saved.gender;
      if (saved.voiceMode === "fast" || saved.voiceMode === "natural") voiceMode = saved.voiceMode;
      if (saved.selectedVoice && typeof saved.selectedVoice === "object") {
        if (VOICE_CATALOG.male.includes(saved.selectedVoice.male)) selectedVoice.male = saved.selectedVoice.male;
        if (VOICE_CATALOG.female.includes(saved.selectedVoice.female)) selectedVoice.female = saved.selectedVoice.female;
      }
    } catch (_) {}
  }

  function savePrefs() {
    try {
      localStorage.setItem(PREF_KEY, JSON.stringify({
        gender: gender,
        voiceMode: voiceMode,
        selectedVoice: selectedVoice,
      }));
    } catch (_) {}
  }

  function showNotice(msg) {
    if (!msg) {
      noticeBanner.classList.remove("visible");
      noticeBanner.textContent = "";
      return;
    }
    noticeBanner.textContent = msg;
    noticeBanner.classList.add("visible");
  }

  function setStatus(newState, label) {
    state = newState;
    statusPill.setAttribute("data-state", newState);
    statusText.textContent = label;
  }

  function setSubtitle(text) {
    subtitleBox.textContent = text || "";
  }

  function setLatencyBadge(latencyMs, provider) {
    if (!latencyMs) {
      latencyBadge.classList.remove("visible");
      latencyBadge.textContent = "";
      return;
    }
    const secStr = (latencyMs / 1000).toFixed(1) + "s";
    const provShort = provider === "gemini-tts" ? "gemini" : (provider === "elevenlabs" ? "11labs" : "edge");
    latencyBadge.textContent = secStr + " • " + provShort;
    latencyBadge.classList.add("visible");
  }

  function appendDrawerMessage(role, text) {
    const clean = String(text || "").trim();
    if (!clean) return;
    const div = document.createElement("div");
    div.className = "msg-row " + (role === "user" ? "user" : "ai");
    div.textContent = clean;
    drawerList.appendChild(div);
    drawerList.scrollTop = drawerList.scrollHeight;
  }

  function renderVoiceChips() {
    while (voiceChips.firstChild) voiceChips.removeChild(voiceChips.firstChild);
    if (voiceMode !== "natural") {
      voiceChips.classList.add("hidden");
      return;
    }
    voiceChips.classList.remove("hidden");
    const list = VOICE_CATALOG[gender] || [];
    const cur = selectedVoice[gender] || list[0];
    list.forEach(function (vName) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "v-chip" + (vName === cur ? " active" : "");
      b.textContent = vName;
      b.addEventListener("click", function () {
        selectedVoice[gender] = vName;
        savePrefs();
        renderVoiceChips();
      });
      voiceChips.appendChild(b);
    });
  }

  function applyVoiceModeUI() {
    btnModeFast.classList.toggle("active", voiceMode === "fast");
    btnModeNatural.classList.toggle("active", voiceMode === "natural");
    renderVoiceChips();
  }

  function applyAvatarDisplay() {
    talkingHeadVideo.style.display = "none";
    const genderGlb = customGlbByGender[gender];

    if (threeScene && activeGlbRoot) {
      threeScene.remove(activeGlbRoot);
      activeGlbRoot = null;
    }

    if (genderGlb && threeScene && threeRenderer) {
      activeAvatarKind = "glb";
      activeGlbRoot = genderGlb;
      threeScene.add(activeGlbRoot);
      portraitImg.style.display = "none";
      glbCanvas3d.style.display = "block";
      return;
    }

    activeAvatarKind = "portrait";
    glbCanvas3d.style.display = "none";
    const savedPhoto = getSavedPhotoForGender(gender);
    portraitImg.src = savedPhoto || DEFAULT_PORTRAIT_URLS[gender];
    portraitImg.style.display = "block";
  }

  function switchGender(newGender) {
    if (newGender !== "male" && newGender !== "female") return;
    const changed = (newGender !== gender);
    gender = newGender;
    document.body.setAttribute("data-gender", gender);
    btnMale.classList.toggle("active", gender === "male");
    btnFemale.classList.toggle("active", gender === "female");
    if (changed) {
      history = [];
      clearCooldown();
      interruptPlayback();
      while (drawerList.firstChild) drawerList.removeChild(drawerList.firstChild);
      setSubtitle(gender === "male" ? "បាទ! បានប្ដូរទៅ AI ភេទប្រុសរួចរាល់។" : "ចាស! បានប្ដូរទៅ AI ភេទស្រីរួចរាល់។");
    }
    savePrefs();
    renderVoiceChips();
    applyAvatarDisplay();
  }

  function getInitDataHeader() {
    if (tg && tg.initData) return tg.initData;
    return "";
  }

  // -------------------------------------------------------------------------
  // Clean Single-Place Countdown & Diagnostics Popup (`🩺` -> `GET /api/live/diag`)
  // -------------------------------------------------------------------------
  function clearCooldown() {
    cooldownUntilMs = 0;
    if (cooldownInterval) { clearInterval(cooldownInterval); cooldownInterval = null; }
    retryBar.classList.remove("visible");
  }

  function startSingleCountdown(seconds, reasonMsg, errorKind, failedPayload) {
    stopListeningQuietly();
    clearCooldown();
    lastFailedPayload = failedPayload || null;

    // Show clean reason in subtitle ONCE (zero duplicated countdown numbers!)
    setSubtitle(reasonMsg);

    if (errorKind === "daily_quota") {
      setStatus("error", "អស់កូតា Gemini ប្រចាំថ្ងៃ");
      retryBar.classList.add("visible");
      return;
    }

    const waitSec = Math.max(5, Math.round(seconds || 15));
    cooldownUntilMs = Date.now() + waitSec * 1000;
    // Keep retry button hidden during countdown so countdown appears in ONLY ONE place (status pill)!
    retryBar.classList.remove("visible");

    function tick() {
      const rem = Math.max(0, Math.ceil((cooldownUntilMs - Date.now()) / 1000));
      if (rem > 0) {
        setStatus("cooldown", "⏳ រង់ចាំ " + rem + " វិនាទី...");
      } else {
        if (cooldownInterval) { clearInterval(cooldownInterval); cooldownInterval = null; }
        cooldownUntilMs = 0;
        setStatus("idle", "អាចនិយាយ ឬសាកម្ដងទៀតបានហើយ");
        retryBar.classList.add("visible");
      }
    }
    tick();
    cooldownInterval = setInterval(tick, 1000);
  }

  async function openDiagModal() {
    drawerBackdrop.classList.add("open");
    diagModal.classList.add("open");
    diagText.textContent = "កំពុងពិនិត្យស្ថានភាពប្រព័ន្ធ...";
    try {
      const resp = await fetch("/api/live/diag", {
        method: "GET",
        headers: { "X-Telegram-Init-Data": getInitDataHeader() },
      });
      const d = await resp.json().catch(function () { return {}; });
      if (!resp.ok || !d.ok) {
        diagText.textContent = "⚠️ មិនអាចទាញស្ថានភាពបានទេ (HTTP " + resp.status + ")";
        return;
      }
      const lastLabel = d.last_status || (d.last_error_kind ? ("429 " + d.last_error_kind) : "OK");
      const ttsLabel = voiceMode === "fast" ? "fast (edge-tts)" : "natural (gemini -> edge fallback)";
      const lines = [
        "Gemini keys: " + String(d.keys_count || 0) + " (last: " + lastLabel + ")",
        "Groq backup: " + (d.groq_enabled ? "ACTIVE" : "NOT SET"),
        "TTS mode: " + ttsLabel,
        "D-ID Talking-Head: " + (d.d_id_enabled ? "ACTIVE" : "NOT SET"),
        "Redis rotation: " + (d.redis_enabled ? "ACTIVE" : "MEMORY"),
      ];
      diagText.textContent = lines.join("\n");
    } catch (_) {
      diagText.textContent = "⚠️ មិនអាចភ្ជាប់ទៅ /api/live/diag បានទេ";
    }
  }

  function closeAllOverlays() {
    drawerBackdrop.classList.remove("open");
    historyDrawer.classList.remove("open");
    diagModal.classList.remove("open");
  }

  // -------------------------------------------------------------------------
  // Audio + Talking-Head Playback & 2.5D Living Portrait Animation Loop
  // -------------------------------------------------------------------------
  function ensurePlayAudioCtx() {
    if (!playAudioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) {
        playAudioCtx = new AC();
        playAnalyser = playAudioCtx.createAnalyser();
        playAnalyser.fftSize = 256;
        playAnalyser.smoothingTimeConstant = 0.55;
        playFreqData = new Uint8Array(playAnalyser.frequencyBinCount);
      }
    }
    if (playAudioCtx && playAudioCtx.state === "suspended") {
      try { playAudioCtx.resume(); } catch (_) {}
    }
  }

  function interruptPlayback() {
    activeTurnId += 1;
    isRequestInFlight = false;
    if (currentAudioEl) {
      try { currentAudioEl.pause(); currentAudioEl.src = ""; } catch (_) {}
      currentAudioEl = null;
    }
    if (currentVideoEl) {
      try { currentVideoEl.pause(); currentVideoEl.src = ""; } catch (_) {}
      talkingHeadVideo.style.display = "none";
      if (activeAvatarKind === "portrait") portraitImg.style.display = "block";
      currentVideoEl = null;
    }
    if (currentObjUrl) {
      try { URL.revokeObjectURL(currentObjUrl); } catch (_) {}
      currentObjUrl = null;
    }
    playLevel = 0;
    lipJaw = 0;
    lipRound = 0;
    echoLocked = false;
  }

  function finishSpeakingCycle(turnId) {
    if (turnId !== activeTurnId) return;
    playLevel = 0;
    lipJaw = 0;
    lipRound = 0;
    setTimeout(function () {
      if (turnId !== activeTurnId) return;
      echoLocked = false;
      if (inCall && Date.now() >= cooldownUntilMs && !isRequestInFlight) {
        startListeningCycle();
      } else if (!inCall) {
        setStatus("idle", "រួចរាល់ — ចុចចាប់ផ្ដើមនិយាយផ្ទាល់");
      }
    }, ECHO_COOLDOWN_MS);
  }

  function playSingleTurnMedia(audioB64, audioMime, videoUrl, turnId) {
    echoLocked = true;
    stopListeningQuietly();

    if (videoUrl && activeAvatarKind === "portrait") {
      setStatus("speaking", "កំពុងនិយាយ (Talking-Head)...");
      portraitImg.style.display = "none";
      talkingHeadVideo.style.display = "block";
      talkingHeadVideo.src = videoUrl;
      currentVideoEl = talkingHeadVideo;
      talkingHeadVideo.onended = function () {
        talkingHeadVideo.style.display = "none";
        portraitImg.style.display = "block";
        currentVideoEl = null;
        finishSpeakingCycle(turnId);
      };
      talkingHeadVideo.onerror = function () {
        talkingHeadVideo.style.display = "none";
        portraitImg.style.display = "block";
        currentVideoEl = null;
        if (audioB64) playSingleTurnAudio(audioB64, audioMime, turnId);
        else finishSpeakingCycle(turnId);
      };
      talkingHeadVideo.play().catch(function () {
        if (audioB64) playSingleTurnAudio(audioB64, audioMime, turnId);
        else finishSpeakingCycle(turnId);
      });
      return;
    }

    if (audioB64) playSingleTurnAudio(audioB64, audioMime, turnId);
    else finishSpeakingCycle(turnId);
  }

  function playSingleTurnAudio(audioB64, audioMime, turnId) {
    try {
      ensurePlayAudioCtx();
      const binStr = atob(audioB64);
      const bytes = new Uint8Array(binStr.length);
      for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
      const blob = new Blob([bytes], { type: audioMime || "audio/mpeg" });
      if (currentObjUrl) { try { URL.revokeObjectURL(currentObjUrl); } catch (_) {} }
      currentObjUrl = URL.createObjectURL(blob);

      const audio = new Audio(currentObjUrl);
      audio.crossOrigin = "anonymous";
      currentAudioEl = audio;
      if (playAudioCtx && playAnalyser) {
        try {
          const src = playAudioCtx.createMediaElementSource(audio);
          src.connect(playAnalyser);
          playAnalyser.connect(playAudioCtx.destination);
        } catch (_) {}
      }
      setStatus("speaking", "កំពុងនិយាយ...");
      audio.onended = function () { currentAudioEl = null; finishSpeakingCycle(turnId); };
      audio.onerror = function () { currentAudioEl = null; finishSpeakingCycle(turnId); };
      audio.play().catch(function () { currentAudioEl = null; finishSpeakingCycle(turnId); });
    } catch (_) {
      finishSpeakingCycle(turnId);
    }
  }

  // Smooth 60fps 2.5D Living Portrait + Equalizer Visualizer (and GLB when uploaded)
  function animateAvatar(now) {
    if (now >= nextBlinkAt && blinkPhase === 0) blinkPhase = 1;
    if (blinkPhase === 1) {
      blinkVal += 0.22;
      if (blinkVal >= 1) { blinkVal = 1; blinkPhase = 2; }
    } else if (blinkPhase === 2) {
      blinkVal -= 0.16;
      if (blinkVal <= 0) {
        blinkVal = 0;
        blinkPhase = 0;
        nextBlinkAt = now + 2400 + Math.random() * 2600;
      }
    }

    let targetJaw = 0;
    let targetRound = 0;
    const bandHeights = [4, 4, 4, 4, 4, 4, 4];

    if (state === "speaking" && playAnalyser && playFreqData && currentAudioEl && !currentAudioEl.paused) {
      playAnalyser.getByteFrequencyData(playFreqData);
      let lowSum = 0, midSum = 0, highSum = 0;
      for (let i = 1; i < 8; i++) lowSum += playFreqData[i];
      for (let i = 8; i < 24; i++) midSum += playFreqData[i];
      for (let i = 24; i < 48; i++) highSum += playFreqData[i];
      const low = (lowSum / 7) / 255;
      const mid = (midSum / 16) / 255;
      const high = (highSum / 24) / 255;
      playLevel = Math.min(1, low * 0.45 + mid * 0.45 + high * 0.25);
      targetJaw = Math.min(1, Math.max(0, (mid * 1.15 + low * 0.55 - 0.08) * 1.35));
      targetRound = Math.min(1, Math.max(0, (low - high * 0.65) * 1.25));
      for (let b = 0; b < 7; b++) {
        const binVal = (playFreqData[2 + b * 4] || 0) / 255;
        bandHeights[b] = Math.round(4 + binVal * 14);
      }
    } else if (state === "listening") {
      playLevel *= 0.85;
      for (let b = 0; b < 7; b++) {
        bandHeights[b] = Math.round(4 + (Math.sin(now * 0.006 + b * 0.8) * 0.5 + 0.5) * 5);
      }
    } else {
      playLevel *= 0.84;
    }

    lipJaw += (targetJaw - lipJaw) * 0.36;
    lipRound += (targetRound - lipRound) * 0.3;

    for (let s = 0; s < vizSticks.length; s++) {
      vizSticks[s].style.height = bandHeights[s] + "px";
    }

    const pulse = 1 + playLevel * 0.18 + (state === "listening" ? 0.04 : 0);
    halo.style.transform = "scale(" + pulse.toFixed(3) + ")";
    halo.style.opacity = (0.38 + playLevel * 0.56).toFixed(2);
    haloRing.style.transform = "scale(" + (1 + playLevel * 0.075).toFixed(3) + ")";
    haloRing.style.opacity = (0.3 + playLevel * 0.65).toFixed(2);

    // 2.5D Living Portrait breathing + gentle head tilt/nod
    if (activeAvatarKind === "portrait" && talkingHeadVideo.style.display !== "block") {
      const breathScale = 1.02 + Math.sin(now * 0.0021) * 0.012 + playLevel * 0.036;
      const tiltY = Math.sin(now * 0.0014) * (state === "speaking" ? 3.8 : 1.5);
      const tiltX = Math.cos(now * 0.0019) * (state === "speaking" ? 2.2 : 0.9) - playLevel * 1.9;
      avatarFrame.style.transform = "rotateY(" + tiltY.toFixed(2) + "deg) rotateX(" + tiltX.toFixed(2) + "deg) scale(" + breathScale.toFixed(3) + ")";
    } else {
      avatarFrame.style.transform = "";
    }

    // Uploaded `.glb` 3D avatar rendering ONLY when user uploaded a `.glb`
    if (activeAvatarKind === "glb" && activeGlbRoot && threeRenderer && threeScene && threeCamera) {
      const headYaw = Math.sin(now * 0.0013) * (state === "speaking" ? 0.12 : 0.05);
      const headPitch = Math.sin(now * 0.0026) * (playLevel * 0.07);
      const headRoll = Math.sin(now * 0.0011) * 0.035;
      activeGlbRoot.rotation.set(headPitch, headYaw, headRoll);
      applyGlbMorph(["jawOpen", "mouthOpen", "viseme_aa"], lipJaw * 0.85);
      applyGlbMorph(["mouthFunnel", "viseme_O", "viseme_U"], lipRound * 0.7);
      applyGlbMorph(["eyeBlinkLeft", "eyeBlinkRight", "eyesClosed"], blinkVal);
      threeRenderer.render(threeScene, threeCamera);
    }

    requestAnimationFrame(animateAvatar);
  }

  // -------------------------------------------------------------------------
  // Hybrid Voice Input: Browser SpeechRecognition (`km-KH`) -> MediaRecorder Fallback
  // -------------------------------------------------------------------------
  function stopListeningQuietly() {
    if (vadRaf) { cancelAnimationFrame(vadRaf); vadRaf = 0; }
    if (speechRec) {
      try { speechRec.onend = null; speechRec.onerror = null; speechRec.onresult = null; speechRec.abort(); } catch (_) {}
      speechRec = null;
    }
    if (mediaRecorder && mediaRecorder.state === "recording") {
      try { mediaRecorder.onstop = null; mediaRecorder.stop(); } catch (_) {}
    }
    mediaRecorder = null;
    recChunks = [];
  }

  async function startCall() {
    ensurePlayAudioCtx();
    showNotice("");
    clearCooldown();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showNotice("Browser នេះមិនគាំទ្រមីក្រូហ្វូនទេ — សូមប្រើប្រអប់ 💬 ដើម្បីវាយអក្សរជំនួស។");
      return;
    }
    try {
      micStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      const AC = window.AudioContext || window.webkitAudioContext;
      vadAudioCtx = new AC();
      const src = vadAudioCtx.createMediaStreamSource(micStream);
      vadAnalyser = vadAudioCtx.createAnalyser();
      vadAnalyser.fftSize = 1024;
      src.connect(vadAnalyser);
    } catch (_) {
      showNotice("មិនអាចបើកមីក្រូហ្វូនបានទេ — សូមអនុញ្ញាត Microphone ឬប្រើប្រអប់ 💬។");
      return;
    }

    inCall = true;
    echoLocked = false;
    btnCall.classList.add("active-call");
    btnCall.textContent = "🔴 បញ្ចប់ការហៅ";
    startListeningCycle();
  }

  function endCall() {
    inCall = false;
    clearCooldown();
    interruptPlayback();
    stopListeningQuietly();
    if (micStream) {
      try { micStream.getTracks().forEach(function (t) { t.stop(); }); } catch (_) {}
      micStream = null;
    }
    if (vadAudioCtx) {
      try { vadAudioCtx.close(); } catch (_) {}
      vadAudioCtx = null;
      vadAnalyser = null;
    }
    btnCall.classList.remove("active-call");
    btnCall.textContent = "📞 ចាប់ផ្ដើមនិយាយផ្ទាល់";
    setStatus("idle", "បានបញ្ចប់ការហៅ");
  }

  function startBrowserSttCycle() {
    if (!SpeechRecCtor || browserSttFailed) return false;
    try {
      const rec = new SpeechRecCtor();
      rec.lang = "km-KH";
      rec.interimResults = true;
      rec.continuous = false;
      rec.maxAlternatives = 1;
      let finalTranscript = "";

      rec.onresult = function (ev) {
        let interim = "";
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          const t = String(ev.results[i][0].transcript || "").trim();
          if (ev.results[i].isFinal) finalTranscript = (finalTranscript + " " + t).trim();
          else interim = (interim + " " + t).trim();
        }
        if (interim || finalTranscript) setSubtitle("🎙️ " + (finalTranscript || interim));
      };

      rec.onerror = function (ev) {
        const errName = String((ev && ev.error) || "");
        speechRec = null;
        if (errName === "no-speech") {
          if (inCall && !echoLocked && !isRequestInFlight && Date.now() >= cooldownUntilMs) {
            setTimeout(startListeningCycle, 200);
          }
          return;
        }
        browserSttFailed = true;
        if (inCall && !echoLocked && !isRequestInFlight && Date.now() >= cooldownUntilMs) {
          startMediaRecorderCycle();
        }
      };

      rec.onend = function () {
        speechRec = null;
        if (!inCall || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
        const spoken = finalTranscript.trim();
        if (spoken.length >= 2) executeSingleTurn({ text: spoken });
        else setTimeout(startListeningCycle, 220);
      };

      speechRec = rec;
      rec.start();
      setStatus("listening", "កំពុងស្ដាប់ (STT រហ័ស)...");
      return true;
    } catch (_) {
      browserSttFailed = true;
      return false;
    }
  }

  function startListeningCycle() {
    if (!inCall || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
    stopListeningQuietly();
    if (voiceMode === "fast" && SpeechRecCtor && !browserSttFailed) {
      if (startBrowserSttCycle()) return;
    }
    startMediaRecorderCycle();
  }

  function startMediaRecorderCycle() {
    if (!inCall || !micStream || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
    stopListeningQuietly();

    const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
    recMime = "audio/webm";
    for (let i = 0; i < candidates.length; i++) {
      if (window.MediaRecorder && MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(candidates[i])) {
        recMime = candidates[i];
        break;
      }
    }
    recChunks = [];
    speechDetected = false;
    speechStartAt = 0;
    speechDurationMs = 0;
    peakRms = 0;
    noiseSamples = [];
    noiseFloor = 0.014;
    listenStartedAt = performance.now();
    lastVoiceAt = listenStartedAt;
    recordStartedAt = listenStartedAt;

    try {
      mediaRecorder = new MediaRecorder(micStream, { mimeType: recMime, audioBitsPerSecond: 16000 });
    } catch (_) {
      mediaRecorder = new MediaRecorder(micStream);
    }
    mediaRecorder.ondataavailable = function (ev) {
      if (ev.data && ev.data.size > 0) recChunks.push(ev.data);
    };
    mediaRecorder.onstop = function () {
      const chunks = recChunks.slice();
      recChunks = [];
      const dur = speechDurationMs;
      const pk = peakRms;
      const dynThresh = Math.max(0.022, noiseFloor * 2.2);
      if (!inCall || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
      if (!speechDetected || dur < MIN_SPEECH_MS || pk < dynThresh) {
        startListeningCycle();
        return;
      }
      const blob = new Blob(chunks, { type: recMime });
      if (blob.size < 450) { startListeningCycle(); return; }
      sendAudioTurn(blob, recMime);
    };

    mediaRecorder.start(220);
    setStatus("listening", "កំពុងស្ដាប់អ្នកនិយាយ...");
    runVadLoop();
  }

  function runVadLoop() {
    if (!inCall || !vadAnalyser || !mediaRecorder || mediaRecorder.state !== "recording" || echoLocked || isRequestInFlight) return;
    const buf = new Float32Array(vadAnalyser.fftSize);
    vadAnalyser.getFloatTimeDomainData(buf);
    let sumSq = 0;
    for (let i = 0; i < buf.length; i++) sumSq += buf[i] * buf[i];
    const rms = Math.sqrt(sumSq / buf.length);
    const now = performance.now();

    if (now - listenStartedAt < NOISE_CALIB_MS && !speechDetected) {
      noiseSamples.push(rms);
      let s = 0;
      for (let j = 0; j < noiseSamples.length; j++) s += noiseSamples[j];
      noiseFloor = Math.min(0.045, Math.max(0.008, (s / noiseSamples.length) * 1.15));
    }

    const threshold = Math.max(0.022, noiseFloor * 2.2);
    if (rms > threshold) {
      if (!speechDetected) { speechDetected = true; speechStartAt = now; }
      if (rms > peakRms) peakRms = rms;
      speechDurationMs = now - speechStartAt;
      lastVoiceAt = now;
    }

    const silenceFor = now - lastVoiceAt;
    const totalFor = now - recordStartedAt;
    if ((speechDetected && silenceFor >= SILENCE_SEND_MS) || totalFor >= MAX_UTTERANCE_MS) {
      if (mediaRecorder && mediaRecorder.state === "recording") {
        try { mediaRecorder.stop(); } catch (_) {}
      }
      return;
    }
    vadRaf = requestAnimationFrame(runVadLoop);
  }

  function sendAudioTurn(blob, mime) {
    const reader = new FileReader();
    reader.onloadend = function () {
      const dataUrl = String(reader.result || "");
      const b64 = dataUrl.includes(",") ? dataUrl.split(",")[1] : dataUrl;
      if (!b64) { if (inCall) startListeningCycle(); return; }
      executeSingleTurn({ audio_base64: b64, audio_mime: mime });
    };
    reader.readAsDataURL(blob);
  }

  async function executeSingleTurn(payloadPart) {
    if (isRequestInFlight) return;
    if (Date.now() < cooldownUntilMs) return;

    isRequestInFlight = true;
    const turnId = ++activeTurnId;
    echoLocked = true;
    clearCooldown();
    stopListeningQuietly();
    setStatus("thinking", "កំពុងគិត...");

    const bodyObj = Object.assign({
      gender: gender,
      voice_mode: voiceMode,
      voice_name: selectedVoice[gender] || "",
      history: history.slice(-4),
    }, payloadPart);

    // Send uploaded photo OR enable default front-facing portrait for D-ID Talking-Head!
    if (activeAvatarKind === "portrait" && LIVE_CFG.talkingHeadEnabled) {
      const savedPhoto = getSavedPhotoForGender(gender);
      if (savedPhoto) {
        bodyObj.custom_photo_base64 = savedPhoto;
        bodyObj.custom_photo_mime = "image/jpeg";
      } else {
        bodyObj.use_default_portrait_did = true;
      }
    }

    try {
      const resp = await fetch("/api/live/turn", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Telegram-Init-Data": getInitDataHeader(),
        },
        body: JSON.stringify(bodyObj),
      });
      const data = await resp.json().catch(function () { return {}; });
      if (turnId !== activeTurnId) return;
      isRequestInFlight = false;

      if (!resp.ok || !data.ok) {
        const errKind = String(data.error_kind || (resp.status === 429 ? "rpm" : "upstream"));
        const retrySec = Math.max(10, parseInt(data.retry_after_sec || (errKind === "daily_quota" ? 60 : 15), 10) || 15);
        const errMsg = data.error || "កូតា API កំពុងមមាញឹក — សូមរង់ចាំបន្តិចរួចសាកម្ដងទៀត។";
        echoLocked = false;
        startSingleCountdown(retrySec, errMsg, errKind, payloadPart);
        return;
      }

      lastFailedPayload = null;
      if (data.user_transcript) {
        history.push({ role: "user", text: data.user_transcript });
        appendDrawerMessage("user", data.user_transcript);
      }
      if (data.reply_text) {
        history.push({ role: "model", text: data.reply_text });
        appendDrawerMessage("ai", data.reply_text);
        setSubtitle(data.reply_text);
      }
      if (history.length > 8) history = history.slice(-8);

      setLatencyBadge(data.latency_ms || 0, data.tts_provider_used || "edge-tts");
      playSingleTurnMedia(data.audio_base64, data.audio_mime, data.video_url, turnId);
    } catch (_) {
      if (turnId !== activeTurnId) return;
      isRequestInFlight = false;
      echoLocked = false;
      startSingleCountdown(12, "មិនអាចភ្ជាប់ទៅម៉ាស៊ីនមេបានទេ — សូមពិនិត្យអ៊ីនធឺណិត។", "network", payloadPart);
    }
  }

  // -------------------------------------------------------------------------
  // Upload Photo (JPG/PNG) or Real 3D `.glb` — Strictly Isolated Per Gender!
  // -------------------------------------------------------------------------
  function handleFileUpload(file) {
    if (!file) return;
    const fname = (file.name || "").toLowerCase();
    if (fname.endsWith(".glb") || file.type === "model/gltf-binary") {
      loadCustomGlbFile(file);
      return;
    }
    if (!file.type || !file.type.startsWith("image/")) {
      showNotice("សូមជ្រើសឯកសាររូបភាព JPG/PNG ឬ 3D .glb ប៉ុណ្ណោះ។");
      return;
    }
    const targetG = gender;
    const reader = new FileReader();
    reader.onload = function (ev) {
      const img = new Image();
      img.onload = function () {
        const maxSide = 512;
        const scale = Math.min(1, maxSide / Math.max(img.width || 1, img.height || 1));
        const cw = Math.max(64, Math.round(img.width * scale));
        const ch = Math.max(64, Math.round(img.height * scale));
        const c = document.createElement("canvas");
        c.width = cw; c.height = ch;
        c.getContext("2d").drawImage(img, 0, 0, cw, ch);
        const compressed = c.toDataURL("image/jpeg", 0.85);
        try { localStorage.setItem(AVATAR_STORAGE_KEYS[targetG], compressed); } catch (_) {}
        customGlbByGender[targetG] = null;
        customGlbMorphsByGender[targetG] = [];
        if (gender === targetG) applyAvatarDisplay();
      };
      img.src = String(ev.target.result || "");
    };
    reader.readAsDataURL(file);
  }

  // -------------------------------------------------------------------------
  // Event Wiring
  // -------------------------------------------------------------------------
  btnMale.addEventListener("click", function () { switchGender("male"); });
  btnFemale.addEventListener("click", function () { switchGender("female"); });
  btnDiag.addEventListener("click", openDiagModal);
  btnCloseDiag.addEventListener("click", closeAllOverlays);

  btnModeFast.addEventListener("click", function () {
    voiceMode = "fast";
    savePrefs();
    applyVoiceModeUI();
  });
  btnModeNatural.addEventListener("click", function () {
    voiceMode = "natural";
    savePrefs();
    applyVoiceModeUI();
  });

  btnCall.addEventListener("click", function () {
    if (inCall) endCall(); else startCall();
  });

  btnManualRetry.addEventListener("click", function () {
    if (Date.now() < cooldownUntilMs || isRequestInFlight) return;
    clearCooldown();
    if (lastFailedPayload) {
      const retryPayload = lastFailedPayload;
      lastFailedPayload = null;
      executeSingleTurn(retryPayload);
    } else if (inCall) {
      startListeningCycle();
    }
  });

  avatarWrap.addEventListener("click", function () {
    if (state === "speaking" || state === "thinking") {
      interruptPlayback();
      if (inCall && Date.now() >= cooldownUntilMs) startListeningCycle();
      else setStatus("idle", "បានផ្អាក — រួចរាល់");
    }
  });

  btnUpload.addEventListener("click", function () { avatarFile.click(); });
  avatarFile.addEventListener("change", function (e) {
    const f = e.target.files && e.target.files[0];
    avatarFile.value = "";
    handleFileUpload(f);
  });

  btnResetPhoto.addEventListener("click", function () {
    try {
      localStorage.removeItem(AVATAR_STORAGE_KEYS[gender]);
      localStorage.removeItem(LEGACY_PHOTO_KEYS[gender]);
    } catch (_) {}
    customGlbByGender[gender] = null;
    customGlbMorphsByGender[gender] = [];
    applyAvatarDisplay();
    showNotice("");
  });

  btnDrawer.addEventListener("click", function () {
    diagModal.classList.remove("open");
    drawerBackdrop.classList.add("open");
    historyDrawer.classList.add("open");
  });
  btnCloseDrawer.addEventListener("click", closeAllOverlays);
  drawerBackdrop.addEventListener("click", closeAllOverlays);

  function submitDrawerText() {
    const txt = (drawerInput.value || "").trim();
    if (!txt || isRequestInFlight || Date.now() < cooldownUntilMs) return;
    drawerInput.value = "";
    closeAllOverlays();
    ensurePlayAudioCtx();
    interruptPlayback();
    executeSingleTurn({ text: txt });
  }
  drawerSend.addEventListener("click", submitDrawerText);
  drawerInput.addEventListener("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); submitDrawerText(); }
  });

  // Boot Human Living Portrait immediately (zero WebGL sphere flicker!)
  loadPrefs();
  document.body.setAttribute("data-gender", gender);
  btnMale.classList.toggle("active", gender === "male");
  btnFemale.classList.toggle("active", gender === "female");
  applyVoiceModeUI();
  applyAvatarDisplay();
  requestAnimationFrame(animateAvatar);
})();
</script>
</body>
</html>"""
    return html_tpl.replace("__LIVE_CFG_JSON__", cfg_json)

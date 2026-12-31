"""
live_avatar_service.py - Hands-Free Live AI Call (3D Human Avatar + Talking-Head + Anti-429 Rotation)
=====================================================================================================
Standalone, fast-cold-start module for the daily Vercel Telegram Bot (`C:\\Users\\PC\\DARA`).
Follows AGENTS.md strictly:
- Pure Python stdlib at top-level; lazy imports of `gemini_key_manager`, `http_client`,
  `model_config`, `access_control`, `talking_head`, and `edge_tts` inside handlers.
- Strict Telegram WebApp `initData` HMAC-SHA256 verification on `/api/live/turn`, `/api/live/reply`,
  `/api/live/tts`, and `/api/live/chat` (dev bypass strictly localhost-only when `LIVE_DEV_BYPASS=true`).
- Shared Upstash Redis Key Rotation (`live:key_rr`) & Per-(key_idx, model) Cooldown
  (`live:cd:{key_idx}:{model}`, TTL 65s) with thread-safe in-memory fallback so all 4 API keys
  share load evenly across Vercel serverless containers.
- Live Chat Model Fallback Chain (strictly separate from Poetry Engine):
  `gemini-2.5-flash` (`thinkingBudget: 0`) -> `gemini-2.5-flash-lite` -> `gemini-2.0-flash`.
- Single Combined Anti-Stutter Endpoint `POST /api/live/turn`:
    * 1 LLM call (`maxOutputTokens: 512`, `thinkingBudget: 0`, 1-2 natural complete sentences)
    * 1 TTS call (`voice_mode="fast"` -> direct `edge-tts` MP3 `rate="+6%"`; `voice_mode="natural"`
      -> optional ElevenLabs / `gemini-2.5-flash-preview-tts` with 4.5s timeout + silent auto-fallback
      to `edge-tts` MP3 on 429/403/timeout!)
    * Optional real human photo Talking-Head clip (`D_ID_API_KEY`) returning `video_url`
- Self-Contained 3D Interactive Human Avatar Mini App (`GET /live?mode=avatar` / `GET /live-avatar`):
    * 3D Human Head & Shoulders (Three.js + WebGL, 100% free) with 60fps real-time facial animation
      (`jawOpen`, `lipRound`, `smile`, blinking, eye gaze, head nod/tilt) + Canvas 2.5D fallback
    * `.glb` 3D Human Avatar upload (Ready Player Me / ARKit blendshapes) + Real photo upload
    * Strict Echo-Lock (mic paused during thinking/speaking + 450ms post-speech cooldown) &
      Smart Auto-VAD (>= 450ms speech + auto-calibrated noise floor)
    * Zero `innerHTML` (100% `textContent`), zero raw secrets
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
        "short_desc": "បើកផ្ទាំង Live AI Avatar Call (3D ប្រុស/ស្រី + Upload រូប/GLB + សំឡេងរហ័ស)",
        "usage": "/live ឬ /avatar",
        "example": "/live",
        "menu_visible": False,
        "priority": 22,
    },
]

MAX_AUDIO_BYTES = int(2.5 * 1024 * 1024)  # 2.5 MB
MAX_HISTORY_TURNS = 4
LIVE_TURN_MAX_OUTPUT_TOKENS = 512
LIVE_MAX_OUTPUT_TOKENS = 1024  # Backward-compatible default for /api/live/reply
GEMINI_TTS_TIMEOUT_SEC = 4.5
TTS_TIMEOUT_SEC = 7.5
LIVE_REDIS_COOLDOWN_SEC = 65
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

# Live Chat Model Fallback Chain (fast + stable, separate from Poetry Engine!)
LIVE_AVATAR_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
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
# Shared Upstash Redis Key Rotation (`live:key_rr`) & Cooldown (`live:cd:{idx}:{model}`)
# ---------------------------------------------------------------------------

_LIVE_ROT_LOCK = threading.Lock()
_LIVE_MEM_RR: int = 0
_LIVE_MEM_CD: Dict[str, float] = {}


def reset_live_rotation_state() -> None:
    """Clears local in-memory rotation & cooldown state (for deterministic unit tests)."""
    global _LIVE_MEM_RR
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_RR = 0
        _LIVE_MEM_CD.clear()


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


def get_live_rotation_and_cooldowns(
    num_keys: int,
    models: Tuple[str, ...],
) -> Tuple[int, set]:
    """
    Returns `(start_offset, cooled_down_set)` where `cooled_down_set` holds `(key_idx, model)` tuples.
    Uses a single batched Upstash Redis `/pipeline` (`INCR live:key_rr` + `MGET live:cd:...`) when
    Upstash credentials are present, with seamless thread-safe in-memory fallback!
    """
    global _LIVE_MEM_RR
    if num_keys <= 0:
        return 0, set()

    cd_keys: List[Tuple[int, str, str]] = []
    for m in models:
        for idx in range(num_keys):
            cd_keys.append((idx, m, f"live:cd:{idx}:{m}"))

    cooled: set = set()
    now_ts = time.time()

    # Always merge local memory cooldowns first
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_RR += 1
        mem_rr = _LIVE_MEM_RR
        expired_k = [k for k, exp in _LIVE_MEM_CD.items() if exp <= now_ts]
        for ek in expired_k:
            _LIVE_MEM_CD.pop(ek, None)
        for idx, m, rk in cd_keys:
            if rk in _LIVE_MEM_CD:
                cooled.add((idx, m))

    # Overlay shared Upstash Redis state if configured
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
    """Marks `(key_idx, model)` cooled down in both in-memory store and Upstash Redis (`live:cd:{idx}:{model}`)."""
    ttl = max(15, int(ttl_sec or LIVE_REDIS_COOLDOWN_SEC))
    rk = f"live:cd:{key_idx}:{model}"
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_CD[rk] = time.time() + float(ttl)

    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        _upstash_pipeline([["SET", rk, str(reason or "429")[:24], "EX", ttl]], timeout_sec=1.0)


# ---------------------------------------------------------------------------
# WebApp HTTPS Base URL Resolution & Single-Button `/live` Command
# ---------------------------------------------------------------------------

def resolve_webapp_base_url() -> str:
    """
    Resolves an `https://` base URL for Telegram WebApp buttons:
    1) `WEBAPP_BASE_URL`
    2) `VERCEL_PROJECT_PRODUCTION_URL`
    3) `VERCEL_URL`
    4) `VERCEL_HOST` / `PUBLIC_BASE_URL`
    Returns `""` if none is configured with a valid `https://` origin.
    """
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
    """Matches explicit natural triggers (`live chat`, `និយាយផ្ទាល់`, `បើក avatar`, `live avatar`)."""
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
    """
    Handles `/live` (and natural triggers `live chat`, `និយាយផ្ទាល់`, `បើក avatar`):
    Sends an HTML message with **EXACTLY 1** `web_app` inline keyboard button
    (`🎙️ ចាប់ផ្ដើម Live AI Call`) opening `{base_url}/live?mode=avatar` (+ signed access params).
    """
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
        "📞 <b>Live AI Call • 3D Human Avatar & Hands-Free Voice</b>\n\n"
        "✨ <b>សមត្ថភាពថ្មី៖</b>\n"
        "• 🧊 <b>3D Human Avatar ប្រុស/ស្រី៖</b> កម្រើកមាត់ ភ្នែក និងក្បាល 60fps តាមសំឡេង + អាច Upload `.glb` ឬរូបមនុស្សពិត\n"
        "• ⚡ <b>រហ័ស & ឆាតបានយូរមិនជាប់ Error៖</b> រើសបានទាំង ⚡ រហ័ស (គ្មានដែនកំណត់) និង 🎙️ ធម្មជាតិ Gemini\n"
        "• 🔁 <b>Echo-Lock + Auto-VAD ឆ្លាតវៃ៖</b> ចុចហៅម្ដង និយាយឆ្លងឆ្លើយរលូនឥតដាច់\n\n"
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
    """
    Officially verifies Telegram Mini App `initData` using HMAC-SHA256:
      secret_key = HMAC_SHA256(key=b"WebAppData", msg=BOT_TOKEN)
      expected   = HMAC_SHA256(key=secret_key, msg=data_check_string).hexdigest()
    Returns `(is_valid, user_id_str_or_None, reason)`.
    """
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
    """
    Enforces Telegram WebApp `initData` HMAC-SHA256 verification on `/api/live/*`:
    - Missing / tampered / expired `X-Telegram-Init-Data` -> `(False, 401, None, reason)`.
    - Local dev bypass ONLY when `LIVE_DEV_BYPASS=true` AND request is strictly localhost.
    - Respects existing `BOT_ACCESS_LOCK_ENABLED` approval gate (`403` if unapproved).
    """
    init_data = _header_get(headers, "X-Telegram-Init-Data")
    if not init_data:
        dev_bypass = (os.environ.get("LIVE_DEV_BYPASS") or "").strip().lower() in ("1", "true", "yes")
        if dev_bypass and _is_localhost_request(headers, remote_host=remote_host):
            return True, 200, "dev_local", "dev_bypass_localhost"
        return False, 401, None, "missing_init_data"

    ok_sig, user_id, reason = verify_webapp_init_data(init_data, bot_token=bot_token)
    if not ok_sig:
        return False, 401, None, reason

    # Respect existing owner/approved access gate when BOT_ACCESS_LOCK_ENABLED is active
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
    """
    Validates uploaded voice clip:
    - MIME must be in `ALLOWED_AUDIO_MIMES` (else 400).
    - Decoded byte size must be <= `MAX_AUDIO_BYTES` (2.5 MB, else 413).
    """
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
    """Parses either `application/json` or `multipart/form-data` payload safely using stdlib."""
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
    """Strips Markdown formatting so spoken replies & TTS sound completely natural."""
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
    """
    Validates gender (`male` | `female`) and selects an allowed Gemini Native voice:
    - `male`: `Charon` (default), `Orus`, `Puck`
    - `female`: `Aoede` (default), `Kore`, `Zephyr`
    """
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
    """Returns `(gender, edge_fallback_voice)` for backward-compatible callers."""
    g = (gender or "female").strip().lower()
    if g not in ("male", "female"):
        g = "female"
    return g, EDGE_FALLBACK_VOICES[g]


def trim_incomplete_sentence(text: str, was_max_tokens: bool = False) -> Tuple[str, bool]:
    """
    Prevents mid-word truncation (e.g. `...សម្រាប់កសិ`) when `finishReason == MAX_TOKENS`
    by trimming cleanly back to the last complete sentence boundary (`។`, `៕`, `?`, `!`, `.`).
    """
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
    """Splits spoken text into clean sentence chunks (retained for backward-compatible `/api/live/reply`)."""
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
    """Safety net ensuring male replies never leak `ចាស`/`ស្រីមុំ` and female replies never leak `បាទ`/`ខ្ញុំបាទ`."""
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
# Fast Gemini Spoken Reply (Redis Key Rotation + 3-Model Fallback + thinkingBudget=0)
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
    """Parses `[[EMOTION]]`, `[[USER]]`, and `[[REPLY]]` cleanly."""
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


def _call_gemini_live_reply(
    gender: str,
    text: str = "",
    audio_b64: str = "",
    audio_mime: str = "",
    history: Optional[List[Dict[str, Any]]] = None,
    max_output_tokens: int = LIVE_MAX_OUTPUT_TOKENS,
    concise_turn: bool = True,
) -> Tuple[bool, str, str, str, bool, str]:
    """
    Calls fast Live Chat models (`gemini-2.5-flash` with `thinkingBudget: 0` -> `gemini-2.5-flash-lite`
    -> `gemini-2.0-flash`) using Upstash Redis round-robin key rotation (`live:key_rr`) and
    per-(key_idx, model) 65s cooldown (`live:cd:{key_idx}:{model}`) with memory fallback.
    Returns `(ok, user_transcript, reply_text, emotion, was_max_tokens, error_code)`.
    """
    import gemini_key_manager as _gkm
    import http_client as _hc
    import model_config as _mc

    keys = _gkm.get_ordered_keys()
    if not keys:
        return False, "", "", "calm", False, "NoGeminiKey"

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

    dead_keys: set = set()
    last_err = "busy"
    saw_429 = False
    saw_timeout = False

    for model in LIVE_AVATAR_MODELS:
        is_lite = _mc.is_lite_model(model) or ("gemini-2.0" in model.lower())
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.55,
            "maxOutputTokens": int(max_output_tokens),
        }
        if not is_lite and "2.5" in model:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        # Try non-cooled keys first; if all keys are cooled for this model, skip immediately to next model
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

        for key_idx in candidate_indices:
            k = keys[key_idx]
            urls = [f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"]
            if k.startswith("AQ."):
                urls.append(f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent?key={k}")

            for url_idx, url in enumerate(urls):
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
                        timeout=(3.5, 11.0),
                    )
                    if resp.status_code == 400 and "thinkingConfig" in payload.get("generationConfig", {}):
                        payload["generationConfig"].pop("thinkingConfig", None)
                        resp = _hc.http_post(
                            url,
                            headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                            json=payload,
                            timeout=(3.5, 11.0),
                        )
                    if resp.status_code != 200:
                        sc = resp.status_code
                        if sc in (401, 403):
                            if url_idx + 1 >= len(urls):
                                dead_keys.add(k)
                                _gkm.mark_key_cooldown(k, seconds=1800.0, reason=f"HTTP{sc}")
                                mark_live_key_model_cooldown(key_idx, model, ttl_sec=600, reason=f"HTTP{sc}")
                            last_err = f"HTTP{sc}"
                            continue
                        if sc == 429:
                            saw_429 = True
                            _gkm.report_model_key_error(model, k, status_code=429, cooldown_sec=LIVE_REDIS_COOLDOWN_SEC)
                            mark_live_key_model_cooldown(key_idx, model, ttl_sec=LIVE_REDIS_COOLDOWN_SEC, reason="429")
                            last_err = "429 RPM"
                            break  # Try next key immediately
                        if sc == 404:
                            _gkm.report_model_key_error(model, k, status_code=404, cooldown_sec=180.0)
                            mark_live_key_model_cooldown(key_idx, model, ttl_sec=180, reason="404")
                            last_err = "HTTP404"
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
                        return True, user_tr, reply_txt, emo, (finish_reason == "MAX_TOKENS"), ""
                    last_err = "EmptyText"
                except Exception as exc:
                    ename = type(exc).__name__
                    if "Timeout" in ename or "timeout" in ename.lower():
                        saw_timeout = True
                        last_err = "timeout"
                    else:
                        last_err = ename[:24]
                    continue

    final_err = "429 RPM" if saw_429 else ("timeout" if saw_timeout else last_err)
    return False, "", "", "calm", False, final_err


# Backward-compatible wrapper signature used by older mocks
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
    """Wraps raw 16-bit signed little-endian PCM into a valid `RIFF...WAVE` WAV container via stdlib `wave`."""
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
    """Optional ElevenLabs provider active ONLY when `ELEVENLABS_API_KEY` is configured."""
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
    """
    Human-Like Neural TTS using `gemini-2.5-flash-preview-tts` (`responseModalities: ["AUDIO"]`),
    strict short timeout (`4.5s`), and Redis/memory key rotation + 429/403 skip.
    On any failure returns `None` immediately so caller silently falls back to `edge-tts` MP3!
    """
    clean_txt = clean_text_for_tts(text)
    if not clean_txt:
        return None

    import gemini_key_manager as _gkm
    import http_client as _hc

    keys = _gkm.get_ordered_keys()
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
                return None
            k = keys[key_idx]
            if k in dead_keys or (key_idx, model) in cooled_set or _gkm.is_model_key_in_cooldown(model, k):
                continue
            urls = [f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"]
            if k.startswith("AQ."):
                urls.append(f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent?key={k}")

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
                        if sc in (401, 403):
                            if url_idx + 1 >= len(urls):
                                dead_keys.add(k)
                                _gkm.mark_key_cooldown(k, seconds=1800.0, reason=f"TTS_HTTP{sc}")
                                mark_live_key_model_cooldown(key_idx, model, ttl_sec=600, reason=f"TTS{sc}")
                            continue
                        _gkm.report_model_key_error(model, k, status_code=sc, cooldown_sec=LIVE_REDIS_COOLDOWN_SEC)
                        mark_live_key_model_cooldown(key_idx, model, ttl_sec=LIVE_REDIS_COOLDOWN_SEC, reason=f"TTS{sc}")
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
                    continue

    return None


def synthesize_khmer_edge_tts(
    text: str,
    voice: str,
    timeout_sec: float = TTS_TIMEOUT_SEC,
    rate: str = EDGE_TTS_RATE,
) -> Optional[str]:
    """
    Fast unlimited Khmer MP3 TTS via `edge-tts` (`rate="+6%"` for natural smooth pacing).
    Returns base64 MP3 string on success, or `None` on timeout/failure.
    """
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
    voice_mode: str = "natural",
    gemini_tts_fn: Optional[Any] = None,
    edge_tts_fn: Optional[Any] = None,
) -> Tuple[Optional[str], Optional[str], str, str]:
    """
    Unified Single-Call TTS Engine:
    - `voice_mode == "fast"` (`⚡ រហ័ស - គ្មានដែនកំណត់`): direct `edge-tts` MP3 (`rate="+6%"`, ~0.6s, unlimited quota).
    - `voice_mode == "natural"` (`🎙️ ធម្មជាតិ`):
        1) Optional ElevenLabs (`ELEVENLABS_API_KEY` if set)
        2) Gemini Native Neural TTS (`Charon/Orus/Puck` or `Aoede/Kore/Zephyr`, 4.5s timeout -> WAV)
        3) Silent auto-fallback to `edge-tts` MP3 (`rate="+6%"`) on any 429/403/timeout/error!
    Returns `(audio_base64_or_None, audio_mime_or_None, voice_used, provider_name)`.
    """
    norm_gender, target_voice = normalize_gender_and_voice(gender, voice_name)
    mode = (voice_mode or "natural").strip().lower()
    if mode not in ("fast", "natural"):
        mode = "natural"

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

    # Natural mode: optional ElevenLabs -> Gemini Native TTS (4.5s) -> silent edge-tts fallback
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

    # Silent auto-fallback to edge-tts MP3 (never raises error banner to user!)
    try:
        mp3_b64 = e_caller(clean_txt, edge_voice)
        if mp3_b64:
            return mp3_b64, "audio/mpeg", edge_voice, "edge-tts"
    except Exception as exc:
        print(f"[LiveAvatar EdgeTTS Exception] {type(exc).__name__}")

    return None, None, edge_voice, "none"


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
    """
    Single Combined Endpoint (`POST /api/live/turn`) — 1 LLM call + 1 TTS call per turn:
    - Enforces Telegram WebApp `initData` HMAC-SHA256 (`401`/`403`).
    - Runs fast Gemini reply (`maxOutputTokens=512`, `thinkingBudget=0`, 1-2 complete sentences).
    - Synthesizes ONE complete audio buffer (`voice_mode`: `"fast"` -> edge-tts MP3, `"natural"` ->
      Gemini Native TTS 4.5s + silent fallback to edge-tts MP3).
    - Optionally invokes `talking_head.create_did_talk_from_media` when user uploaded a real photo AND
      `D_ID_API_KEY` is configured in Vercel, returning `video_url`.
    """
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

    if audio_b64_in:
        ok_aud, aud_status, aud_err, norm_mime = validate_audio_payload(audio_b64_in, audio_mime_in)
        if not ok_aud:
            return aud_status, {"ok": False, "error": aud_err}
        if "," in audio_b64_in and audio_b64_in.lower().startswith("data:"):
            audio_b64_in = audio_b64_in.split(",", 1)[1].strip()
        audio_mime_in = norm_mime
    elif not text_in:
        return 400, {"ok": False, "error": "Missing text or audio_base64"}

    # 1) Single LLM call (`maxOutputTokens=512`, `thinkingBudget=0`)
    if llm_fn is not None:
        res_tuple = llm_fn(
            gender=gender,
            text=text_in,
            audio_b64=audio_b64_in,
            audio_mime=audio_mime_in,
            history=history_in[-MAX_HISTORY_TURNS:],
        )
    else:
        res_tuple = _call_gemini_live_reply(
            gender=gender,
            text=text_in,
            audio_b64=audio_b64_in,
            audio_mime=audio_mime_in,
            history=history_in[-MAX_HISTORY_TURNS:],
            max_output_tokens=LIVE_TURN_MAX_OUTPUT_TOKENS,
            concise_turn=True,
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
            "error": f"AI កំពុងជាប់រវល់ ({err_code}) — កំពុងសាកម្ដងទៀត...",
            "error_code": err_code,
            "retry_after_sec": 3,
        }

    clean_reply = enforce_gender_pronouns(strip_markdown_for_speech(raw_reply), gender)
    clean_reply, was_trimmed = trim_incomplete_sentence(clean_reply, was_max_tokens=was_max)
    norm_emo = emo if emo in VALID_EMOTIONS else "calm"

    # 2) Single TTS call (silent fallback on Gemini 429/403/timeout -> edge-tts MP3!)
    audio_b64_out, audio_mime_out, voice_used, tts_provider = synthesize_human_tts(
        clean_reply,
        gender=gender,
        voice_name=voice_name,
        voice_mode=voice_mode,
        gemini_tts_fn=gemini_tts_fn,
        edge_tts_fn=edge_tts_fn,
    )

    # 3) Optional Real Human Photo Talking-Head Video (`D_ID_API_KEY`)
    import talking_head as _th

    th_enabled = _th.is_talking_head_enabled()
    video_url: Optional[str] = None
    if custom_photo_b64 and audio_b64_out and (talking_head_fn is not None or _th.get_did_api_key()):
        th_caller = talking_head_fn or _th.create_did_talk_from_media
        try:
            ok_vid, vid_payload = th_caller(
                image_b64=custom_photo_b64,
                image_mime=custom_photo_mime,
                audio_b64=audio_b64_out,
                audio_mime=audio_mime_out or "audio/mpeg",
            )
            if ok_vid and isinstance(vid_payload, dict) and str(vid_payload.get("video_url") or "").startswith("https://"):
                video_url = str(vid_payload["video_url"])
        except Exception as exc:
            print(f"[LiveAvatar TalkingHead Fallback] err={type(exc).__name__}")

    latency_ms = int((time.monotonic() - t0) * 1000)
    return 200, {
        "ok": True,
        "user_transcript": strip_markdown_for_speech(user_tr or text_in),
        "reply_text": clean_reply,
        "emotion": norm_emo,
        "gender": gender,
        "voice_mode": voice_mode,
        "audio_base64": audio_b64_out,
        "audio_mime": audio_mime_out,
        "voice_used": voice_used,
        "tts_provider_used": tts_provider,
        "video_url": video_url,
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
    """Backward-compatible Step-1 Reply Endpoint (`POST /api/live/reply`)."""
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
            "error_code": err_code,
            "retry_after_sec": 3,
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
    """Backward-compatible TTS Endpoint (`POST /api/live/tts`)."""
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
    """Backward-compatible Combined Endpoint (`POST /api/live/chat`)."""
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
# Self-Contained 3D Human Avatar & Hands-Free Live Call Mini App (`GET /live?mode=avatar`)
# ---------------------------------------------------------------------------

def get_live_avatar_html() -> str:
    """
    Returns self-contained 3D Interactive Human Avatar + Hands-Free Live Call Mini App:
    - 3D Human Head & Shoulders Renderer (`Three.js` + WebGL, 100% free) with distinct Male & Female
      sculpted 3D characters, studio 3-point lighting, real-time 60fps AnalyserNode facial animation
      (`jawOpen`, `lipRound`, `smile`, blinking, eye gaze, head nod/tilt), `.glb` 3D avatar upload
      (Ready Player Me / ARKit blendshapes), and automatic Canvas 2.5D shading fallback if WebGL unavailable!
    - Real Human Photo Upload (`JPG/PNG`): plays real talking-head `<video>` when `D_ID_API_KEY` is set,
      or renders 2.5D Living Portrait + honest Khmer guide notice below `🖼️ ប្ដូររូប`.
    - Single combined `POST /api/live/turn` call (`16kbps` opus audio, `⚡ រហ័ស` | `🎙️ ធម្មជាតិ`),
      Strict Echo-Lock (mic paused while AI thinks/speaks + `450ms` cooldown), Smart Auto-VAD
      (`>= 450ms` speech duration + auto-calibrated 500ms noise floor), auto-retry on 429 after 3s,
      latency badge (`1.2s • edge`), and 100% XSS-safe `textContent` (ZERO `innerHTML`).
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
<title>Live AI Call • 3D Avatar</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Battambang:wght@400;700&family=Noto+Sans+Khmer:wght@400;500;600;700&display=swap" rel="stylesheet">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<script src="https://cdn.jsdelivr.net/npm/three@0.147.0/build/three.min.js" defer></script>
<script src="https://cdn.jsdelivr.net/npm/three@0.147.0/examples/js/loaders/GLTFLoader.js" defer></script>
<style>
  :root {
    --bg1: #1e123c;
    --bg2: #080b18;
    --accent: #ec4899;
    --accent2: #8b5cf6;
    --glow: rgba(236, 72, 153, 0.44);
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
  html, body, button, div, span {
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
  .top-row { display: flex; align-items: center; gap: 7px; }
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
    border-radius: 999px; width: 38px; height: 38px; font-size: 16px; cursor: pointer;
    display: flex; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .mode-row {
    display: flex; align-items: center; justify-content: center; gap: 6px; flex-wrap: wrap;
  }
  .mode-switch {
    display: inline-flex; background: rgba(255,255,255,0.06);
    border: 1px solid var(--border); border-radius: 999px; padding: 2px; gap: 2px;
  }
  .mode-chip {
    border: 0; background: transparent; color: var(--muted); border-radius: 999px;
    padding: 4px 10px; font-size: 11.5px; font-weight: 700; cursor: pointer; transition: all 0.2s ease;
  }
  .mode-chip.active {
    background: rgba(255,255,255,0.16); color: #fff;
  }
  .voice-chips {
    display: flex; align-items: center; justify-content: center; gap: 5px;
  }
  .voice-chips.hidden { display: none; }
  .v-chip {
    border: 1px solid var(--border); background: rgba(255,255,255,0.05); color: var(--muted);
    border-radius: 999px; padding: 3px 10px; font-size: 11px; font-weight: 600; cursor: pointer;
  }
  .v-chip.active {
    border-color: var(--accent); color: #fff; background: rgba(255,255,255,0.15);
  }

  .stage {
    flex: 1; min-height: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 10px; position: relative;
  }
  .avatar-wrap {
    position: relative; width: min(64vw, 252px); height: min(64vw, 252px);
    display: flex; align-items: center; justify-content: center;
    cursor: pointer; user-select: none; perspective: 680px;
  }
  .halo {
    position: absolute; inset: -13px; border-radius: 50%;
    background: radial-gradient(circle, var(--glow) 0%, transparent 72%);
    opacity: 0.42; transition: transform 0.08s linear, opacity 0.25s ease;
    pointer-events: none;
  }
  .halo-ring {
    position: absolute; inset: -5px; border-radius: 50%;
    border: 2.5px solid var(--accent); opacity: 0.3;
    transition: transform 0.08s linear, opacity 0.2s ease, border-color 0.25s ease;
    pointer-events: none;
  }
  .avatar-frame {
    position: relative; width: 100%; height: 100%; border-radius: 50%; overflow: hidden;
    border: 3px solid rgba(255, 255, 255, 0.28);
    background: radial-gradient(circle at 50% 24%, rgba(255,255,255,0.16), rgba(10,16,34,0.95));
    box-shadow: 0 22px 54px rgba(0, 0, 0, 0.62), inset 0 0 28px rgba(255,255,255,0.08);
    transform-style: preserve-3d;
    transition: transform 0.14s ease-out;
  }
  #avatarCanvas3d, #avatarCanvas2d, #customPhotoImg, #talkingHeadVideo {
    position: absolute; inset: 0; width: 100%; height: 100%; display: block;
  }
  #customPhotoImg, #talkingHeadVideo { object-fit: cover; display: none; }
  #avatarCanvas2d { display: none; }
  .avatar-badge {
    position: absolute; bottom: 8px; left: 50%; transform: translateX(-50%);
    background: rgba(8, 12, 24, 0.72); border: 1px solid rgba(255,255,255,0.2);
    color: #e2e8f0; font-size: 10.5px; font-weight: 700; padding: 2px 9px;
    border-radius: 999px; pointer-events: none; backdrop-filter: blur(6px);
    white-space: nowrap;
  }

  .status-row {
    display: flex; align-items: center; justify-content: center; gap: 6px; flex-wrap: wrap;
  }
  .status-pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 4px 12px;
    border-radius: 999px; background: var(--surface); border: 1px solid var(--border);
    font-size: 12px; font-weight: 600; color: #e2e8f0;
  }
  .latency-badge {
    display: none; padding: 4px 9px; border-radius: 999px;
    background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(16, 185, 129, 0.34);
    color: #a7f3d0; font-size: 11px; font-weight: 700;
  }
  .latency-badge.visible { display: inline-flex; }
  .dot {
    width: 8px; height: 8px; border-radius: 50%; background: #22c55e;
    box-shadow: 0 0 8px #22c55e;
  }
  .status-pill[data-state="listening"] .dot { background: #ef4444; box-shadow: 0 0 10px #ef4444; }
  .status-pill[data-state="thinking"] .dot { background: #f59e0b; box-shadow: 0 0 10px #f59e0b; }
  .status-pill[data-state="speaking"] .dot { background: var(--accent); box-shadow: 0 0 12px var(--accent); }
  .status-pill[data-state="error"] .dot { background: #f97316; box-shadow: 0 0 10px #f97316; }

  .subtitle-box {
    width: 100%; min-height: 52px; max-height: 68px; padding: 9px 14px;
    border-radius: 16px; background: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(255, 255, 255, 0.1);
    text-align: center; font-size: 13.5px; line-height: 1.5; color: #f8fafc;
    overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  }
  .notice-banner {
    display: none; width: 100%; padding: 6px 11px; border-radius: 11px;
    background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.3);
    color: #bae6fd; font-size: 11px; line-height: 1.45; text-align: center;
  }
  .notice-banner.visible { display: block; }

  .controls {
    display: flex; flex-direction: column; align-items: center; gap: 7px; flex-shrink: 0;
  }
  .call-btn {
    width: 100%; border: 0; border-radius: 999px; padding: 14px 20px;
    font-size: 15.5px; font-weight: 700; color: #fff; cursor: pointer;
    background: linear-gradient(135deg, #10b981, #059669);
    box-shadow: 0 10px 26px rgba(16, 185, 129, 0.38);
    transition: transform 0.14s ease, background 0.25s ease;
  }
  .call-btn:active { transform: scale(0.98); }
  .call-btn.active-call {
    background: linear-gradient(135deg, #ef4444, #dc2626);
    box-shadow: 0 10px 26px rgba(239, 68, 68, 0.44);
  }
  .sub-actions {
    display: flex; align-items: center; justify-content: center; gap: 8px; width: 100%;
  }
  .mini-btn {
    border: 1px solid var(--border); background: var(--surface); color: #e2e8f0;
    border-radius: 999px; padding: 6px 12px; font-size: 12px; font-weight: 600; cursor: pointer;
  }
  .photo-guide-inline {
    display: none; width: 100%; padding: 6px 10px; border-radius: 10px;
    background: rgba(245, 158, 11, 0.12); border: 1px solid rgba(245, 158, 11, 0.34);
    color: #fde68a; font-size: 11px; line-height: 1.42; text-align: center;
  }
  .photo-guide-inline.visible { display: block; }
  .hint-line { font-size: 11px; color: var(--muted); text-align: center; }

  .drawer-backdrop {
    position: fixed; inset: 0; background: rgba(0,0,0,0.55); display: none; z-index: 40;
  }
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
  .drawer-list {
    flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; padding: 10px 0;
  }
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
        <canvas id="avatarCanvas3d"></canvas>
        <canvas id="avatarCanvas2d"></canvas>
        <img id="customPhotoImg" alt="Custom Avatar">
        <video id="talkingHeadVideo" playsinline></video>
        <div id="avatarBadge" class="avatar-badge">3D Avatar</div>
      </div>
    </div>

    <div class="status-row">
      <div id="statusPill" class="status-pill" data-state="idle">
        <span class="dot"></span>
        <span id="statusText">រួចរាល់ — ចុចចាប់ផ្ដើមនិយាយផ្ទាល់</span>
      </div>
      <div id="latencyBadge" class="latency-badge"></div>
    </div>

    <div id="subtitleBox" class="subtitle-box">ចុច «📞 ចាប់ផ្ដើមនិយាយផ្ទាល់» ដើម្បីនិយាយឆ្លើយឆ្លងស្វ័យប្រវត្តិជាមួយ 3D AI Avatar!</div>
    <div id="noticeBanner" class="notice-banner"></div>
  </div>

  <div class="controls">
    <button id="btnCall" class="call-btn" type="button">📞 ចាប់ផ្ដើមនិយាយផ្ទាល់</button>
    <div class="sub-actions">
      <button id="btnUpload" class="mini-btn" type="button">🖼️ ប្ដូររូប / 3D .glb</button>
      <button id="btnResetPhoto" class="mini-btn" type="button">↺ រូបដើម</button>
      <input id="avatarFile" type="file" accept="image/jpeg,image/png,image/webp,.glb,model/gltf-binary" hidden>
    </div>
    <div id="photoGuideInline" class="photo-guide-inline">ដើម្បីឱ្យរូបថតមនុស្សពិតកម្រើកមាត់និងទឹកមុខជាវីដេអូ សូមបន្ថែម D_ID_API_KEY ក្នុង Vercel ឬប្រើរូប 3D Avatar ដើម</div>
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
  const PHOTO_KEYS = {
    male: "avatar_custom_male",
    female: "avatar_custom_female",
  };
  const PREF_KEY = "live_avatar_prefs_v3";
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
  let currentEmotion = "calm";
  let customPhotoActive = false;
  let customGlbActive = false;
  let echoLocked = false;
  let activeTurnId = 0;
  let retryTimer = null;

  // Audio / VAD / Analyser state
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

  // Playback state (single complete audio buffer -> zero stutter!)
  let playAudioCtx = null;
  let playAnalyser = null;
  let playFreqData = null;
  let currentAudioEl = null;
  let currentObjUrl = null;
  let currentVideoEl = null;
  let playLevel = 0;
  let lipJaw = 0;
  let lipRound = 0;
  let lipSmile = 0.12;
  let blinkVal = 0;
  let nextBlinkAt = performance.now() + 2600;
  let blinkPhase = 0;

  // DOM refs
  const btnMale = document.getElementById("btnMale");
  const btnFemale = document.getElementById("btnFemale");
  const btnModeFast = document.getElementById("btnModeFast");
  const btnModeNatural = document.getElementById("btnModeNatural");
  const voiceChips = document.getElementById("voiceChips");
  const avatarWrap = document.getElementById("avatarWrap");
  const avatarFrame = document.getElementById("avatarFrame");
  const canvas3d = document.getElementById("avatarCanvas3d");
  const canvas2d = document.getElementById("avatarCanvas2d");
  const customPhotoImg = document.getElementById("customPhotoImg");
  const talkingHeadVideo = document.getElementById("talkingHeadVideo");
  const avatarBadge = document.getElementById("avatarBadge");
  const halo = document.getElementById("halo");
  const haloRing = document.getElementById("haloRing");
  const statusPill = document.getElementById("statusPill");
  const statusText = document.getElementById("statusText");
  const latencyBadge = document.getElementById("latencyBadge");
  const subtitleBox = document.getElementById("subtitleBox");
  const noticeBanner = document.getElementById("noticeBanner");
  const photoGuideInline = document.getElementById("photoGuideInline");
  const btnCall = document.getElementById("btnCall");
  const btnUpload = document.getElementById("btnUpload");
  const btnResetPhoto = document.getElementById("btnResetPhoto");
  const avatarFile = document.getElementById("avatarFile");
  const btnDrawer = document.getElementById("btnDrawer");
  const btnCloseDrawer = document.getElementById("btnCloseDrawer");
  const drawerBackdrop = document.getElementById("drawerBackdrop");
  const historyDrawer = document.getElementById("historyDrawer");
  const drawerList = document.getElementById("drawerList");
  const drawerInput = document.getElementById("drawerInput");
  const drawerSend = document.getElementById("drawerSend");

  // -------------------------------------------------------------------------
  // 3D Interactive Human Avatar Engine (Three.js WebGL + .glb + Canvas 2.5D Fallback)
  // -------------------------------------------------------------------------
  let useThree = false;
  let threeRenderer = null;
  let threeScene = null;
  let threeCamera = null;
  let rigRoot = null;
  let glbRoot = null;
  let glbMorphMeshes = [];
  let headParts = null;
  let ctx2d = null;

  function buildProceduralHuman3D(targetGender) {
    const T = window.THREE;
    const root = new T.Group();
    const isMale = targetGender === "male";

    const skinColor = isMale ? 0xd9a782 : 0xe9be9e;
    const hairColor = isMale ? 0x1a1c26 : 0x221721;
    const shirtColor = isMale ? 0x1e3a8a : 0x9d174d;
    const lipColor = isMale ? 0xb86d60 : 0xc9566e;

    const skinMat = new T.MeshStandardMaterial({ color: skinColor, roughness: 0.56, metalness: 0.04 });
    const hairMat = new T.MeshStandardMaterial({ color: hairColor, roughness: 0.42, metalness: 0.12 });
    const shirtMat = new T.MeshStandardMaterial({ color: shirtColor, roughness: 0.6, metalness: 0.08 });
    const lipMat = new T.MeshStandardMaterial({ color: lipColor, roughness: 0.36, metalness: 0.06 });
    const scleraMat = new T.MeshStandardMaterial({ color: 0xf8fafc, roughness: 0.2, metalness: 0.05 });
    const irisMat = new T.MeshStandardMaterial({ color: isMale ? 0x2d4a7a : 0x4a2f26, roughness: 0.18, metalness: 0.15 });
    const pupilMat = new T.MeshStandardMaterial({ color: 0x090b10, roughness: 0.1 });
    const catchMat = new T.MeshBasicMaterial({ color: 0xffffff });
    const cavityMat = new T.MeshBasicMaterial({ color: 0x3b121b });
    const teethMat = new T.MeshStandardMaterial({ color: 0xf8fafc, roughness: 0.3 });

    // Torso / Shoulders (breathing rig)
    const torsoGroup = new T.Group();
    torsoGroup.position.set(0, -1.08, -0.04);
    const shoulders = new T.Mesh(new T.SphereGeometry(isMale ? 1.02 : 0.9, 28, 20), shirtMat);
    shoulders.scale.set(1.18, 0.58, 0.64);
    torsoGroup.add(shoulders);

    const collar = new T.Mesh(new T.TorusGeometry(0.32, 0.06, 12, 24), new T.MeshStandardMaterial({ color: 0xe2e8f0, roughness: 0.5 }));
    collar.rotation.x = Math.PI / 2;
    collar.position.set(0, 0.34, 0.04);
    torsoGroup.add(collar);

    const neck = new T.Mesh(new T.CylinderGeometry(isMale ? 0.25 : 0.21, isMale ? 0.29 : 0.24, 0.52, 20), skinMat);
    neck.position.set(0, 0.45, 0.0);
    torsoGroup.add(neck);
    root.add(torsoGroup);

    // Head group (nods/tilts smoothly)
    const headGroup = new T.Group();
    headGroup.position.set(0, 0.04, 0);

    // Cranium + sculpted cheeks + jaw
    const cranium = new T.Mesh(new T.SphereGeometry(0.76, 36, 32), skinMat);
    cranium.scale.set(isMale ? 0.93 : 0.89, 1.08, 0.96);
    headGroup.add(cranium);

    const cheekL = new T.Mesh(new T.SphereGeometry(0.24, 18, 16), skinMat);
    cheekL.position.set(-0.34, -0.08, 0.52);
    cheekL.scale.set(1.0, 0.85, 0.72);
    headGroup.add(cheekL);

    const cheekR = cheekL.clone();
    cheekR.position.x = 0.34;
    headGroup.add(cheekR);

    // Ears
    const earGeo = new T.SphereGeometry(0.14, 14, 12);
    const earL = new T.Mesh(earGeo, skinMat);
    earL.position.set(isMale ? -0.71 : -0.68, -0.02, -0.02);
    earL.scale.set(0.45, 1.15, 0.65);
    headGroup.add(earL);
    const earR = earL.clone();
    earR.position.x = -earL.position.x;
    headGroup.add(earR);

    // Articulated Jaw / Chin
    const jawGroup = new T.Group();
    jawGroup.position.set(0, -0.26, 0.06);
    const chin = new T.Mesh(new T.SphereGeometry(0.44, 24, 20), skinMat);
    chin.position.set(0, -0.22, 0.2);
    chin.scale.set(isMale ? 0.98 : 0.86, 0.82, 0.95);
    jawGroup.add(chin);

    const lowerLip = new T.Mesh(new T.SphereGeometry(0.14, 18, 12), lipMat);
    lowerLip.position.set(0, -0.06, 0.6);
    lowerLip.scale.set(1.38, 0.42, 0.58);
    jawGroup.add(lowerLip);
    headGroup.add(jawGroup);

    // Upper lip + mouth cavity + subtle teeth
    const mouthCavity = new T.Mesh(new T.SphereGeometry(0.14, 16, 12), cavityMat);
    mouthCavity.position.set(0, -0.27, 0.61);
    mouthCavity.scale.set(1.1, 0.28, 0.4);
    headGroup.add(mouthCavity);

    const teeth = new T.Mesh(new T.BoxGeometry(0.22, 0.045, 0.04), teethMat);
    teeth.position.set(0, -0.23, 0.65);
    headGroup.add(teeth);

    const upperLip = new T.Mesh(new T.SphereGeometry(0.13, 18, 12), lipMat);
    upperLip.position.set(0, -0.22, 0.66);
    upperLip.scale.set(1.42, 0.36, 0.55);
    headGroup.add(upperLip);

    // Sculpted Nose
    const noseBridge = new T.Mesh(new T.CylinderGeometry(0.042, 0.068, 0.28, 14), skinMat);
    noseBridge.position.set(0, 0.02, 0.72);
    noseBridge.rotation.x = -0.26;
    headGroup.add(noseBridge);
    const noseTip = new T.Mesh(new T.SphereGeometry(0.068, 16, 14), skinMat);
    noseTip.position.set(0, -0.09, 0.76);
    noseTip.scale.set(1.12, 0.85, 0.9);
    headGroup.add(noseTip);

    // Eyes (sclera + iris + pupil + specular catchlight + animated upper eyelids)
    function makeEye(sideSign) {
      const eyeGroup = new T.Group();
      eyeGroup.position.set(sideSign * 0.26, 0.14, 0.61);
      const sclera = new T.Mesh(new T.SphereGeometry(0.125, 20, 16), scleraMat);
      sclera.scale.set(1.08, 0.88, 0.82);
      eyeGroup.add(sclera);

      const gazeGroup = new T.Group();
      const iris = new T.Mesh(new T.SphereGeometry(0.064, 18, 14), irisMat);
      iris.position.set(0, 0, 0.088);
      iris.scale.set(1.0, 1.0, 0.45);
      gazeGroup.add(iris);

      const pupil = new T.Mesh(new T.SphereGeometry(0.036, 14, 12), pupilMat);
      pupil.position.set(0, 0, 0.108);
      pupil.scale.set(1.0, 1.0, 0.35);
      gazeGroup.add(pupil);

      const catchlight = new T.Mesh(new T.SphereGeometry(0.015, 10, 8), catchMat);
      catchlight.position.set(0.022, 0.024, 0.12);
      gazeGroup.add(catchlight);
      eyeGroup.add(gazeGroup);

      const lid = new T.Mesh(
        new T.SphereGeometry(0.132, 20, 14, 0, Math.PI * 2, 0, Math.PI * 0.56),
        skinMat
      );
      lid.scale.set(1.1, 0.92, 0.88);
      lid.rotation.x = -0.58;
      eyeGroup.add(lid);

      return { eyeGroup: eyeGroup, gazeGroup: gazeGroup, lid: lid };
    }
    const eyeL = makeEye(-1);
    const eyeR = makeEye(1);
    headGroup.add(eyeL.eyeGroup);
    headGroup.add(eyeR.eyeGroup);

    // Eyebrows
    const browGeo = new T.BoxGeometry(0.24, isMale ? 0.048 : 0.034, 0.05);
    const browL = new T.Mesh(browGeo, hairMat);
    browL.position.set(-0.26, 0.30, 0.67);
    browL.rotation.z = 0.08;
    headGroup.add(browL);
    const browR = new T.Mesh(browGeo, hairMat);
    browR.position.set(0.26, 0.30, 0.67);
    browR.rotation.z = -0.08;
    headGroup.add(browR);

    // Hair (modern sculpted 3D hair for Male vs Female)
    const hairCrown = new T.Mesh(new T.SphereGeometry(0.79, 32, 24, 0, Math.PI * 2, 0, Math.PI * 0.58), hairMat);
    hairCrown.position.set(0, 0.12, -0.04);
    hairCrown.scale.set(isMale ? 0.96 : 0.95, 1.06, 1.0);
    headGroup.add(hairCrown);

    if (isMale) {
      const quiff = new T.Mesh(new T.SphereGeometry(0.42, 20, 16), hairMat);
      quiff.position.set(0.06, 0.68, 0.32);
      quiff.scale.set(1.32, 0.54, 0.82);
      quiff.rotation.z = -0.14;
      headGroup.add(quiff);
    } else {
      const sideL = new T.Mesh(new T.SphereGeometry(0.36, 20, 18), hairMat);
      sideL.position.set(-0.62, -0.18, -0.12);
      sideL.scale.set(0.58, 1.95, 0.9);
      headGroup.add(sideL);
      const sideR = sideL.clone();
      sideR.position.x = 0.62;
      headGroup.add(sideR);
      const backHair = new T.Mesh(new T.SphereGeometry(0.76, 24, 20), hairMat);
      backHair.position.set(0, -0.25, -0.34);
      backHair.scale.set(1.06, 1.38, 0.72);
      headGroup.add(backHair);
      const bangs = new T.Mesh(new T.SphereGeometry(0.44, 20, 14), hairMat);
      bangs.position.set(-0.14, 0.62, 0.34);
      bangs.scale.set(1.36, 0.42, 0.72);
      bangs.rotation.z = 0.16;
      headGroup.add(bangs);
    }

    root.add(headGroup);
    return {
      root: root,
      headGroup: headGroup,
      torsoGroup: torsoGroup,
      jawGroup: jawGroup,
      upperLip: upperLip,
      lowerLip: lowerLip,
      mouthCavity: mouthCavity,
      teeth: teeth,
      eyeL: eyeL,
      eyeR: eyeR,
      browL: browL,
      browR: browR,
    };
  }

  function initThreeEngine() {
    if (!window.THREE || !canvas3d) return false;
    try {
      const T = window.THREE;
      threeRenderer = new T.WebGLRenderer({ canvas: canvas3d, antialias: true, alpha: true, powerPreference: "high-performance" });
      threeRenderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      const rect = avatarFrame.getBoundingClientRect();
      const sz = Math.max(220, Math.round(rect.width || 252));
      threeRenderer.setSize(sz, sz, false);

      threeScene = new T.Scene();
      threeCamera = new T.PerspectiveCamera(34, 1, 0.1, 30);
      threeCamera.position.set(0, 0.04, 3.25);

      const hemi = new T.HemisphereLight(0xf8fafc, 0x1e293b, 0.95);
      threeScene.add(hemi);

      const keyLight = new T.DirectionalLight(0xfff1e6, 1.05);
      keyLight.position.set(2.2, 2.8, 3.2);
      threeScene.add(keyLight);

      const rimLight = new T.DirectionalLight(0x60a5fa, 0.72);
      rimLight.position.set(-2.4, 1.6, -2.0);
      threeScene.add(rimLight);

      rebuildProceduralAvatar();
      useThree = true;
      canvas3d.style.display = "block";
      canvas2d.style.display = "none";
      return true;
    } catch (_) {
      useThree = false;
      canvas3d.style.display = "none";
      canvas2d.style.display = "block";
      ctx2d = canvas2d.getContext("2d");
      return false;
    }
  }

  function rebuildProceduralAvatar() {
    if (!threeScene || !window.THREE) return;
    if (rigRoot) { threeScene.remove(rigRoot); rigRoot = null; }
    if (!customGlbActive) {
      headParts = buildProceduralHuman3D(gender);
      rigRoot = headParts.root;
      threeScene.add(rigRoot);
    }
  }

  function loadCustomGlbFile(file) {
    if (!useThree || !window.THREE || !window.THREE.GLTFLoader) {
      showNotice("ឧបករណ៍នេះមិនគាំទ្រ WebGL 3D .glb ទេ — កំពុងប្រើ 2.5D Avatar ជំនួស។");
      return;
    }
    const url = URL.createObjectURL(file);
    const loader = new window.THREE.GLTFLoader();
    loader.load(
      url,
      function (gltf) {
        URL.revokeObjectURL(url);
        if (glbRoot) { threeScene.remove(glbRoot); glbRoot = null; }
        if (rigRoot) { threeScene.remove(rigRoot); rigRoot = null; }
        glbMorphMeshes = [];
        glbRoot = gltf.scene;

        const T = window.THREE;
        const box = new T.Box3().setFromObject(glbRoot);
        const size = new T.Vector3();
        const center = new T.Vector3();
        box.getSize(size);
        box.getCenter(center);
        const maxDim = Math.max(size.x, size.y, size.z) || 1;
        const scale = 2.0 / maxDim;
        glbRoot.scale.setScalar(scale);
        glbRoot.position.set(-center.x * scale, -center.y * scale - (size.y > size.x * 1.6 ? 0.52 : 0.05), -center.z * scale);

        glbRoot.traverse(function (obj) {
          if (obj.isMesh && obj.morphTargetDictionary && obj.morphTargetInfluences) {
            glbMorphMeshes.push(obj);
          }
        });
        threeScene.add(glbRoot);
        customGlbActive = true;
        customPhotoActive = false;
        customPhotoImg.style.display = "none";
        talkingHeadVideo.style.display = "none";
        canvas3d.style.display = "block";
        avatarBadge.textContent = "3D GLB";
        photoGuideInline.classList.remove("visible");
        showNotice("បានដាក់ 3D Human Avatar (.glb) រួចរាល់!");
      },
      undefined,
      function () {
        URL.revokeObjectURL(url);
        showNotice("មិនអាចអានឯកសារ .glb នេះបានទេ — សូមពិនិត្យឯកសារ 3D ឡើងវិញ។");
      }
    );
  }

  function applyGlbMorph(names, value) {
    for (let i = 0; i < glbMorphMeshes.length; i++) {
      const mesh = glbMorphMeshes[i];
      const dict = mesh.morphTargetDictionary;
      const inf = mesh.morphTargetInfluences;
      for (let j = 0; j < names.length; j++) {
        const idx = dict[names[j]];
        if (typeof idx === "number") {
          inf[idx] = value;
        }
      }
    }
  }

  // Automatic Canvas 2.5D Photoreal-Shaded Fallback (if WebGL/Three.js unavailable)
  function drawCanvas2DFallback(now) {
    if (!ctx2d || !canvas2d) return;
    const w = canvas2d.width || 280;
    const h = canvas2d.height || 280;
    if (canvas2d.width !== 280) { canvas2d.width = 280; canvas2d.height = 280; }
    ctx2d.clearRect(0, 0, w, h);

    const isMale = gender === "male";
    const bgGrad = ctx2d.createRadialGradient(w * 0.5, h * 0.35, 18, w * 0.5, h * 0.5, w * 0.56);
    bgGrad.addColorStop(0, isMale ? "#1e3a8a" : "#4c1d95");
    bgGrad.addColorStop(1, "#090f22");
    ctx2d.fillStyle = bgGrad;
    ctx2d.fillRect(0, 0, w, h);

    const breath = Math.sin(now * 0.0023) * 2.2;
    const tilt = Math.sin(now * 0.0014) * (state === "speaking" ? 0.045 : 0.02);
    ctx2d.save();
    ctx2d.translate(w / 2, h / 2 + breath);
    ctx2d.rotate(tilt);

    // Shoulders
    ctx2d.fillStyle = isMale ? "#1d4ed8" : "#be185d";
    ctx2d.beginPath();
    ctx2d.ellipse(0, 108, 86, 46, 0, Math.PI, 0);
    ctx2d.fill();

    // Neck
    ctx2d.fillStyle = isMale ? "#cfa07e" : "#e3b695";
    ctx2d.fillRect(-18, 42, 36, 40);

    // Hair back (female)
    if (!isMale) {
      ctx2d.fillStyle = "#221721";
      ctx2d.beginPath();
      ctx2d.ellipse(0, 4, 72, 84, 0, 0, Math.PI * 2);
      ctx2d.fill();
    }

    // Shaded head oval
    const faceGrad = ctx2d.createRadialGradient(-16, -24, 12, 0, 0, 74);
    faceGrad.addColorStop(0, isMale ? "#ecc09d" : "#f7d4b8");
    faceGrad.addColorStop(1, isMale ? "#bf8a66" : "#d39e7c");
    ctx2d.fillStyle = faceGrad;
    ctx2d.beginPath();
    ctx2d.ellipse(0, -4, 54, 66, 0, 0, Math.PI * 2);
    ctx2d.fill();

    // Hair crown
    ctx2d.fillStyle = isMale ? "#1a1c26" : "#221721";
    ctx2d.beginPath();
    ctx2d.arc(0, -20, 56, Math.PI * 1.05, Math.PI * 1.95);
    ctx2d.fill();

    // Eyes with blinking
    const eyeH = Math.max(1.2, 8.5 * (1 - blinkVal));
    [-20, 20].forEach(function (ex) {
      ctx2d.fillStyle = "#f8fafc";
      ctx2d.beginPath();
      ctx2d.ellipse(ex, -10, 10, eyeH, 0, 0, Math.PI * 2);
      ctx2d.fill();
      if (eyeH > 2.5) {
        ctx2d.fillStyle = isMale ? "#2d4a7a" : "#4a2f26";
        ctx2d.beginPath();
        ctx2d.arc(ex, -10, Math.min(5.2, eyeH), 0, Math.PI * 2);
        ctx2d.fill();
        ctx2d.fillStyle = "#090b10";
        ctx2d.beginPath();
        ctx2d.arc(ex, -10, Math.min(2.8, eyeH * 0.6), 0, Math.PI * 2);
        ctx2d.fill();
      }
    });

    // Nose hint
    ctx2d.strokeStyle = "rgba(120,70,50,0.35)";
    ctx2d.lineWidth = 2;
    ctx2d.beginPath();
    ctx2d.moveTo(0, -4);
    ctx2d.lineTo(-3, 12);
    ctx2d.lineTo(3, 13);
    ctx2d.stroke();

    // Animated Mouth (jawOpen + smile)
    const openH = 2.5 + lipJaw * 15;
    const mouthW = 16 + lipSmile * 8 - lipRound * 5;
    ctx2d.fillStyle = openH > 4 ? "#4c1422" : (isMale ? "#b86d60" : "#c9566e");
    ctx2d.beginPath();
    ctx2d.ellipse(0, 30, mouthW, openH, 0, 0, Math.PI * 2);
    ctx2d.fill();

    ctx2d.restore();
  }

  // -------------------------------------------------------------------------
  // Preferences, UI Helpers & Safe DOM (`textContent` ONLY!)
  // -------------------------------------------------------------------------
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
    const savedPhoto = localStorage.getItem(PHOTO_KEYS[gender]);
    if (customGlbActive && useThree) {
      customPhotoActive = false;
      customPhotoImg.style.display = "none";
      talkingHeadVideo.style.display = "none";
      canvas3d.style.display = "block";
      canvas2d.style.display = "none";
      avatarBadge.textContent = "3D GLB";
      photoGuideInline.classList.remove("visible");
      return;
    }
    if (savedPhoto && savedPhoto.startsWith("data:image/")) {
      customPhotoActive = true;
      customPhotoImg.src = savedPhoto;
      customPhotoImg.style.display = "block";
      talkingHeadVideo.style.display = "none";
      canvas3d.style.display = "none";
      canvas2d.style.display = "none";
      avatarBadge.textContent = LIVE_CFG.talkingHeadEnabled ? "Real Talking-Head" : "2.5D Photo";
      if (!LIVE_CFG.talkingHeadEnabled) {
        photoGuideInline.classList.add("visible");
      } else {
        photoGuideInline.classList.remove("visible");
      }
    } else {
      customPhotoActive = false;
      customPhotoImg.style.display = "none";
      talkingHeadVideo.style.display = "none";
      photoGuideInline.classList.remove("visible");
      if (useThree) {
        canvas3d.style.display = "block";
        canvas2d.style.display = "none";
        avatarBadge.textContent = gender === "male" ? "3D ប្រុស" : "3D ស្រី";
      } else {
        canvas3d.style.display = "none";
        canvas2d.style.display = "block";
        avatarBadge.textContent = "2.5D Avatar";
      }
    }
  }

  function switchGender(newGender) {
    if (newGender !== "male" && newGender !== "female") return;
    const changed = (newGender !== gender);
    gender = newGender;
    document.body.setAttribute("data-gender", gender);
    btnMale.classList.toggle("active", gender === "male");
    btnFemale.classList.toggle("active", gender === "female");
    if (changed) {
      // Strictly clear conversation history on gender switch so persona never leaks!
      history = [];
      interruptPlayback();
      while (drawerList.firstChild) drawerList.removeChild(drawerList.firstChild);
      setSubtitle(gender === "male" ? "បាទ! បានប្ដូរទៅ 3D AI ភេទប្រុសរួចរាល់។" : "ចាស! បានប្ដូរទៅ 3D AI ភេទស្រីរួចរាល់។");
    }
    savePrefs();
    renderVoiceChips();
    rebuildProceduralAvatar();
    applyAvatarDisplay();
  }

  function getInitDataHeader() {
    if (tg && tg.initData) return tg.initData;
    return "";
  }

  // -------------------------------------------------------------------------
  // Single-Buffer Audio + Talking-Head Video Playback & 60fps 3D Animation Loop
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
    if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
    if (currentAudioEl) {
      try { currentAudioEl.pause(); currentAudioEl.src = ""; } catch (_) {}
      currentAudioEl = null;
    }
    if (currentVideoEl) {
      try { currentVideoEl.pause(); currentVideoEl.src = ""; } catch (_) {}
      talkingHeadVideo.style.display = "none";
      if (customPhotoActive) customPhotoImg.style.display = "block";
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
    // Strict Echo-Lock: wait 450ms cooldown after AI audio finishes before re-opening mic!
    setTimeout(function () {
      if (turnId !== activeTurnId) return;
      echoLocked = false;
      if (inCall) {
        startListeningCycle();
      } else {
        setStatus("idle", "រួចរាល់ — ចុចចាប់ផ្ដើមនិយាយផ្ទាល់");
      }
    }, ECHO_COOLDOWN_MS);
  }

  function playSingleTurnMedia(audioB64, audioMime, videoUrl, turnId) {
    echoLocked = true;
    stopRecorderQuietly();

    // If real D-ID Talking-Head video URL is available for custom photo -> play `<video>` directly!
    if (videoUrl && customPhotoActive) {
      setStatus("speaking", "កំពុងនិយាយ (Talking-Head)...");
      customPhotoImg.style.display = "none";
      talkingHeadVideo.style.display = "block";
      talkingHeadVideo.src = videoUrl;
      currentVideoEl = talkingHeadVideo;
      talkingHeadVideo.onended = function () {
        talkingHeadVideo.style.display = "none";
        customPhotoImg.style.display = "block";
        currentVideoEl = null;
        finishSpeakingCycle(turnId);
      };
      talkingHeadVideo.onerror = function () {
        talkingHeadVideo.style.display = "none";
        customPhotoImg.style.display = "block";
        currentVideoEl = null;
        if (audioB64) {
          playSingleTurnAudio(audioB64, audioMime, turnId);
        } else {
          finishSpeakingCycle(turnId);
        }
      };
      talkingHeadVideo.play().catch(function () {
        if (audioB64) playSingleTurnAudio(audioB64, audioMime, turnId);
        else finishSpeakingCycle(turnId);
      });
      return;
    }

    if (audioB64) {
      playSingleTurnAudio(audioB64, audioMime, turnId);
    } else {
      finishSpeakingCycle(turnId);
    }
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
      audio.onended = function () {
        currentAudioEl = null;
        finishSpeakingCycle(turnId);
      };
      audio.onerror = function () {
        currentAudioEl = null;
        finishSpeakingCycle(turnId);
      };
      audio.play().catch(function () {
        currentAudioEl = null;
        finishSpeakingCycle(turnId);
      });
    } catch (_) {
      finishSpeakingCycle(turnId);
    }
  }

  // Unified 60fps Animation Loop (3D Three.js + GLB + Canvas 2.5D Fallback + 2.5D Photo)
  function animateAvatar(now) {
    // 1) Update natural eye blinking
    if (now >= nextBlinkAt && blinkPhase === 0) {
      blinkPhase = 1;
    }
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

    // 2) Compute live frequency bands for lip-sync
    let targetJaw = 0;
    let targetRound = 0;
    let targetSmile = currentEmotion === "happy" ? 0.55 : (currentEmotion === "explaining" ? 0.24 : 0.14);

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
      targetSmile = Math.min(0.85, targetSmile + high * 0.45);
    } else {
      playLevel *= 0.84;
    }

    lipJaw += (targetJaw - lipJaw) * 0.38;
    lipRound += (targetRound - lipRound) * 0.3;
    lipSmile += (targetSmile - lipSmile) * 0.14;

    // 3) Halo & Ring pulse
    const pulse = 1 + playLevel * 0.18 + (state === "listening" ? 0.04 : 0);
    halo.style.transform = "scale(" + pulse.toFixed(3) + ")";
    halo.style.opacity = (0.36 + playLevel * 0.56).toFixed(2);
    haloRing.style.transform = "scale(" + (1 + playLevel * 0.08).toFixed(3) + ")";
    haloRing.style.opacity = (0.28 + playLevel * 0.65).toFixed(2);

    // 4) Custom Photo 2.5D Living Portrait motion
    if (customPhotoActive && talkingHeadVideo.style.display !== "block") {
      const tiltY = Math.sin(now * 0.0016) * (state === "speaking" ? 4.2 : 1.8);
      const tiltX = Math.cos(now * 0.0021) * (state === "speaking" ? 2.5 : 1.1) - (playLevel * 2.2);
      const sc = 1.03 + playLevel * 0.045;
      avatarFrame.style.transform = "rotateY(" + tiltY.toFixed(2) + "deg) rotateX(" + tiltX.toFixed(2) + "deg) scale(" + sc.toFixed(3) + ")";
    } else {
      avatarFrame.style.transform = "";
    }

    // 5) 3D Three.js Avatar update (or Canvas 2.5D Fallback)
    if (useThree && threeRenderer && threeScene && threeCamera && !customPhotoActive) {
      const breath = Math.sin(now * 0.0022) * 0.025;
      const gazeX = Math.sin(now * 0.0009) * 0.024;
      const gazeY = Math.cos(now * 0.0012) * 0.014;
      const headYaw = Math.sin(now * 0.0013) * (state === "speaking" ? 0.12 : (state === "thinking" ? 0.16 : 0.05));
      const headPitch = (state === "listening" ? -0.05 : (state === "thinking" ? -0.09 : 0.02)) + Math.sin(now * 0.0028) * (playLevel * 0.07);
      const headRoll = Math.sin(now * 0.0011) * (state === "listening" ? 0.07 : 0.035);

      if (customGlbActive && glbRoot) {
        glbRoot.rotation.y = headYaw;
        glbRoot.rotation.x = headPitch;
        glbRoot.rotation.z = headRoll;
        applyGlbMorph(["jawOpen", "mouthOpen", "viseme_aa"], lipJaw * 0.85);
        applyGlbMorph(["mouthFunnel", "viseme_O", "viseme_U"], lipRound * 0.7);
        applyGlbMorph(["mouthSmileLeft", "mouthSmileRight", "mouthSmile"], lipSmile * 0.75);
        applyGlbMorph(["eyeBlinkLeft", "eyeBlinkRight", "eyesClosed"], blinkVal);
      } else if (headParts) {
        headParts.torsoGroup.position.y = -1.08 + breath;
        headParts.headGroup.position.y = 0.04 + breath * 0.7;
        headParts.headGroup.rotation.set(headPitch, headYaw, headRoll);

        // Articulated jaw & lips
        headParts.jawGroup.position.y = -0.26 - lipJaw * 0.11;
        headParts.jawGroup.rotation.x = lipJaw * 0.24;
        headParts.mouthCavity.scale.set(1.05 - lipRound * 0.28 + lipSmile * 0.2, 0.22 + lipJaw * 0.95, 0.4);
        headParts.upperLip.scale.set(1.42 + lipSmile * 0.22 - lipRound * 0.24, 0.36, 0.55);
        headParts.lowerLip.scale.set(1.38 + lipSmile * 0.18 - lipRound * 0.24, 0.42 + lipJaw * 0.15, 0.58);
        headParts.teeth.visible = lipJaw > 0.14;

        // Eye gaze & blinking lids
        headParts.eyeL.gazeGroup.position.set(gazeX, gazeY, 0);
        headParts.eyeR.gazeGroup.position.set(gazeX, gazeY, 0);
        const lidAngle = -0.58 + blinkVal * 0.95;
        headParts.eyeL.lid.rotation.x = lidAngle;
        headParts.eyeR.lid.rotation.x = lidAngle;

        // Expressive eyebrows
        const browLift = currentEmotion === "happy" ? 0.04 : (currentEmotion === "explaining" ? 0.03 : (state === "thinking" ? -0.025 : 0));
        headParts.browL.position.y = 0.30 + browLift;
        headParts.browR.position.y = 0.30 + browLift;
      }
      threeRenderer.render(threeScene, threeCamera);
    } else if (!useThree && !customPhotoActive) {
      drawCanvas2DFallback(now);
    }

    requestAnimationFrame(animateAvatar);
  }

  // -------------------------------------------------------------------------
  // Strict Echo-Lock + Auto-Calibrated Smart Auto-VAD + Single `/api/live/turn`
  // -------------------------------------------------------------------------
  function stopRecorderQuietly() {
    if (vadRaf) { cancelAnimationFrame(vadRaf); vadRaf = 0; }
    if (mediaRecorder && mediaRecorder.state === "recording") {
      try { mediaRecorder.onstop = null; mediaRecorder.stop(); } catch (_) {}
    }
    mediaRecorder = null;
    recChunks = [];
  }

  async function startCall() {
    ensurePlayAudioCtx();
    showNotice("");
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
    interruptPlayback();
    stopRecorderQuietly();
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

  function startListeningCycle() {
    if (!inCall || !micStream || echoLocked) return;
    stopRecorderQuietly();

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
      if (!inCall || echoLocked) return;
      // Strict client-side gate: discard short/quiet noise locally without wasting API quota!
      if (!speechDetected || dur < MIN_SPEECH_MS || pk < dynThresh) {
        startListeningCycle();
        return;
      }
      const blob = new Blob(chunks, { type: recMime });
      if (blob.size < 450) {
        startListeningCycle();
        return;
      }
      sendAudioTurn(blob, recMime);
    };

    mediaRecorder.start(220);
    setStatus("listening", "កំពុងស្ដាប់អ្នកនិយាយ...");
    runVadLoop();
  }

  function runVadLoop() {
    if (!inCall || !vadAnalyser || !mediaRecorder || mediaRecorder.state !== "recording" || echoLocked) return;
    const buf = new Float32Array(vadAnalyser.fftSize);
    vadAnalyser.getFloatTimeDomainData(buf);
    let sumSq = 0;
    for (let i = 0; i < buf.length; i++) sumSq += buf[i] * buf[i];
    const rms = Math.sqrt(sumSq / buf.length);
    const now = performance.now();

    // Auto-calibrate ambient noise floor over the first 500ms
    if (now - listenStartedAt < NOISE_CALIB_MS && !speechDetected) {
      noiseSamples.push(rms);
      let s = 0;
      for (let j = 0; j < noiseSamples.length; j++) s += noiseSamples[j];
      noiseFloor = Math.min(0.045, Math.max(0.008, (s / noiseSamples.length) * 1.15));
    }

    const threshold = Math.max(0.022, noiseFloor * 2.2);
    if (rms > threshold) {
      if (!speechDetected) {
        speechDetected = true;
        speechStartAt = now;
      }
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
      executeSingleTurn({ audio_base64: b64, audio_mime: mime }, false);
    };
    reader.readAsDataURL(blob);
  }

  async function executeSingleTurn(payloadPart, isRetry) {
    const turnId = ++activeTurnId;
    echoLocked = true;
    stopRecorderQuietly();
    setStatus("thinking", isRetry ? "កំពុងសាកម្ដងទៀត..." : "កំពុងគិត...");

    const bodyObj = Object.assign({
      gender: gender,
      voice_mode: voiceMode,
      voice_name: selectedVoice[gender] || "",
      history: history.slice(-4),
    }, payloadPart);

    // Attach custom photo ONLY when Talking-Head API (`D_ID_API_KEY`) is enabled on Vercel
    if (customPhotoActive && LIVE_CFG.talkingHeadEnabled) {
      const savedPhoto = localStorage.getItem(PHOTO_KEYS[gender]);
      if (savedPhoto && savedPhoto.startsWith("data:image/")) {
        bodyObj.custom_photo_base64 = savedPhoto;
        bodyObj.custom_photo_mime = "image/jpeg";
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

      if (!resp.ok || !data.ok) {
        const errCode = data.error_code || ("HTTP" + resp.status);
        setStatus("error", "រវល់បណ្ដោះអាសន្ន (" + errCode + ")");
        setSubtitle("⚠️ " + (data.error || ("AI កំពុងជាប់រវល់ (" + errCode + ")")));
        // Auto-retry once after 3s on 429/503 instead of getting permanently stuck!
        if (!isRetry && (resp.status === 429 || resp.status === 503)) {
          retryTimer = setTimeout(function () {
            if (turnId === activeTurnId) {
              executeSingleTurn(payloadPart, true);
            }
          }, 3000);
          return;
        }
        echoLocked = false;
        if (inCall) setTimeout(startListeningCycle, 1200);
        return;
      }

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

      currentEmotion = data.emotion || "calm";
      setLatencyBadge(data.latency_ms || 0, data.tts_provider_used || "edge-tts");
      playSingleTurnMedia(data.audio_base64, data.audio_mime, data.video_url, turnId);
    } catch (_) {
      if (turnId !== activeTurnId) return;
      setStatus("error", "ដាច់បណ្ដាញ (timeout)");
      setSubtitle("⚠️ មិនអាចភ្ជាប់ទៅម៉ាស៊ីនមេបានទេ — កំពុងសាកម្ដងទៀត...");
      if (!isRetry) {
        retryTimer = setTimeout(function () {
          if (turnId === activeTurnId) executeSingleTurn(payloadPart, true);
        }, 3000);
        return;
      }
      echoLocked = false;
      if (inCall) setTimeout(startListeningCycle, 1200);
    }
  }

  // -------------------------------------------------------------------------
  // Upload Photo (JPG/PNG) or 3D Human Avatar (.glb)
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
        try { localStorage.setItem(PHOTO_KEYS[gender], compressed); } catch (_) {}
        customGlbActive = false;
        applyAvatarDisplay();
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

  // Tap-to-Interrupt directly on Avatar
  avatarWrap.addEventListener("click", function () {
    if (state === "speaking" || state === "thinking") {
      interruptPlayback();
      if (inCall) startListeningCycle();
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
    try { localStorage.removeItem(PHOTO_KEYS[gender]); } catch (_) {}
    if (glbRoot && threeScene) { threeScene.remove(glbRoot); glbRoot = null; }
    customGlbActive = false;
    customPhotoActive = false;
    rebuildProceduralAvatar();
    applyAvatarDisplay();
    showNotice("");
  });

  function toggleDrawer(open) {
    drawerBackdrop.classList.toggle("open", open);
    historyDrawer.classList.toggle("open", open);
  }
  btnDrawer.addEventListener("click", function () { toggleDrawer(true); });
  btnCloseDrawer.addEventListener("click", function () { toggleDrawer(false); });
  drawerBackdrop.addEventListener("click", function () { toggleDrawer(false); });

  function submitDrawerText() {
    const txt = (drawerInput.value || "").trim();
    if (!txt) return;
    drawerInput.value = "";
    toggleDrawer(false);
    ensurePlayAudioCtx();
    interruptPlayback();
    executeSingleTurn({ text: txt }, false);
  }
  drawerSend.addEventListener("click", submitDrawerText);
  drawerInput.addEventListener("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); submitDrawerText(); }
  });

  // Boot 3D Avatar once Three.js deferred script finishes (with instant 2.5D fallback)
  loadPrefs();
  document.body.setAttribute("data-gender", gender);
  btnMale.classList.toggle("active", gender === "male");
  btnFemale.classList.toggle("active", gender === "female");
  applyVoiceModeUI();

  function bootRenderer() {
    if (!initThreeEngine()) {
      canvas3d.style.display = "none";
      canvas2d.style.display = "block";
      ctx2d = canvas2d.getContext("2d");
    }
    applyAvatarDisplay();
    requestAnimationFrame(animateAvatar);
  }

  if (document.readyState === "complete") {
    bootRenderer();
  } else {
    window.addEventListener("load", bootRenderer, { once: true });
  }
})();
</script>
</body>
</html>"""
    return html_tpl.replace("__LIVE_CFG_JSON__", cfg_json)

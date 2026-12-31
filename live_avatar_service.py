"""
live_avatar_service.py - Hands-Free Live AI Avatar Call (Telegram Mini App + Gemini Native TTS)
================================================================================================
Standalone, fast-cold-start module for the daily Vercel Telegram Bot (`C:\\Users\\PC\\DARA`).
Follows AGENTS.md strictly:
- Pure Python stdlib at top-level; lazy imports of `gemini_key_manager`, `http_client`,
  `model_config`, `access_control`, `talking_head_provider`, and `edge_tts` inside handlers.
- Strict Telegram WebApp `initData` HMAC-SHA256 verification on `/api/live/reply`, `/api/live/tts`,
  and `/api/live/chat` (allows local dev bypass ONLY when `LIVE_DEV_BYPASS=true` on localhost).
- Audio upload safety: max 2.5 MB decoded bytes (`413`) & strict MIME allowlist (`400`).
- Fast Gemini Live Spoken Reply (`POST /api/live/reply`):
    * `gemini-2.5-flash` with `thinkingConfig: {"thinkingBudget": 0}` and `maxOutputTokens: 1024`
    * Strict Male/Female Khmer persona enforcement (zero gender pronoun leakage!)
    * `MAX_TOKENS` complete-sentence trimmer + sentence splitter for pipelined TTS
    * Emotion extraction (`happy` | `thinking` | `calm` | `explaining`)
- Human-Like Neural TTS (`POST /api/live/tts`):
    * Optional ElevenLabs (`ELEVENLABS_API_KEY` if set, `eleven_multilingual_v2`)
    * Primary: Gemini Native Neural TTS (`gemini-2.5-flash-preview-tts`, `responseModalities: ["AUDIO"]`)
      - Male voices: `Charon` (default), `Orus`, `Puck`
      - Female voices: `Aoede` (default), `Kore`, `Zephyr`
      - Wraps 24kHz 16-bit mono PCM into valid `RIFF...WAVE` WAV bytes via stdlib `wave` (zero ffmpeg!)
    * Last-resort fallback: `edge-tts` (`km-KH-PisethNeural` / `km-KH-SreymomNeural`) ONLY when
      Gemini TTS fails with 429/403/timeout/error.
- Self-contained Hands-Free Video-Call Mini App (`GET /live?mode=avatar` / `GET /live-avatar`):
    * Single big call button (`📞 ចាប់ផ្ដើមនិយាយផ្ទាល់` ↔ `🔴 បញ្ចប់ការហៅ`) + Auto-VAD silence loop
    * Tap-to-Interrupt on Avatar + Gapless Sentence-Pipelined Audio Queue
    * Expressive 2D SVG Avatar Rig with emotions + 60fps 5-Viseme Lip-Sync (`closed/aa/ee/oo/smile`)
    * Per-gender Custom Photo Upload (2.5D Living Portrait + honest talking-head note)
    * XSS-safe `textContent` subtitles & collapsible `💬` history drawer (zero `innerHTML`)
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
        "short_desc": "បើកផ្ទាំង Live AI Avatar Call (ប្រុស/ស្រី + Upload រូប + សំឡេងធម្មជាតិ)",
        "usage": "/live ឬ /avatar",
        "example": "/live",
        "menu_visible": False,
        "priority": 22,
    },
]

MAX_AUDIO_BYTES = int(2.5 * 1024 * 1024)  # 2.5 MB
MAX_HISTORY_TURNS = 6
LIVE_MAX_OUTPUT_TOKENS = 1024
TTS_TIMEOUT_SEC = 7.5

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

LIVE_AVATAR_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-3-flash-preview",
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
        "📞 <b>Live AI Call • និយាយផ្ទាល់ស្វ័យប្រវត្តិ (Hands-Free)</b>\n\n"
        "✨ <b>សមត្ថភាពថ្មី៖</b>\n"
        "• 🎙️ <b>សំឡេងធម្មជាតិ Gemini Neural៖</b> ប្រុស (Charon/Orus/Puck) និងស្រី (Aoede/Kore/Zephyr)\n"
        "• 🔁 <b>និយាយទៅមកស្វ័យប្រវត្តិ៖</b> ចុចហៅម្ដង និយាយឆ្លើយឆ្លងឥតឈប់ ហើយចុចលើរូប AI ដើម្បីនិយាយកាត់បានភ្លាម\n"
        "• 🎭 <b>Avatar មានទឹកមុខ និងមាត់កម្រើកតាមសំឡេង៖</b> ព្រមទាំងអាច Upload ប្ដូររូបផ្ទាល់ខ្លួនដាច់ដោយឡែកប្រុស/ស្រី\n\n"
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
# Strict Telegram WebApp `initData` HMAC-SHA256 Authentication
# ---------------------------------------------------------------------------

def _get_bot_token(explicit_token: Optional[str] = None) -> str:
    if explicit_token is not None:
        return str(explicit_token).strip()
    return (os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("BOT_TOKEN") or "").strip()


def _extract_header(headers: Any, name: str) -> str:
    if not headers:
        return ""
    if hasattr(headers, "get"):
        val = headers.get(name) or headers.get(name.lower())
        if val:
            return str(val).strip()
    for k, v in getattr(headers, "items", lambda: [])():
        if str(k).lower() == name.lower():
            return str(v).strip()
    return ""


def _is_localhost_request(headers: Any, remote_host: str = "") -> bool:
    host_hdr = _extract_header(headers, "Host").lower().strip()
    host_only = host_hdr
    if host_only.startswith("["):
        host_only = host_only.split("]", 1)[0] + "]"
    elif ":" in host_only:
        host_only = host_only.split(":", 1)[0]
    if host_only and host_only not in _LOCALHOST_HOSTS:
        return False
    if remote_host:
        rh = str(remote_host).strip().lower()
        if rh not in _LOCALHOST_HOSTS:
            return False
    return bool(host_only in _LOCALHOST_HOSTS or str(remote_host).strip().lower() in _LOCALHOST_HOSTS)


def verify_webapp_init_data(
    init_data: str,
    bot_token: Optional[str] = None,
    max_age_sec: int = 86400,
) -> Tuple[bool, str, str]:
    """
    Verifies Telegram WebApp `initData` via official HMAC-SHA256 (`WebAppData` + bot_token).
    Returns `(is_valid, user_id_str, reason)`.
    """
    raw = str(init_data or "").strip()
    secret = _get_bot_token(bot_token)
    if not raw:
        return False, "", "missing_init_data"
    if not secret:
        return False, "", "bot_token_unconfigured"
    try:
        parsed = dict(urllib.parse.parse_qsl(raw, keep_blank_values=True))
    except Exception:
        return False, "", "malformed_init_data"

    got_hash = str(parsed.pop("hash", "") or "").strip().lower()
    if not got_hash or not re.fullmatch(r"[0-9a-f]{64}", got_hash):
        return False, "", "invalid_hash_format"

    try:
        auth_date = int(str(parsed.get("auth_date") or "0").strip())
        now_ts = int(time.time())
        if auth_date <= 0 or (now_ts - auth_date) > max_age_sec or (auth_date - now_ts) > 300:
            return False, "", "expired_auth_date"
    except (TypeError, ValueError):
        return False, "", "invalid_auth_date"

    data_check_string = "\n".join(f"{k}={parsed[k]}" for k in sorted(parsed.keys()))
    secret_key = hmac.new(b"WebAppData", secret.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest().lower()
    if not hmac.compare_digest(got_hash, expected_hash):
        return False, "", "hash_mismatch"

    uid = ""
    try:
        user_obj = json.loads(parsed.get("user") or "{}")
        if isinstance(user_obj, dict) and user_obj.get("id") is not None:
            uid = str(user_obj["id"]).strip()
    except Exception:
        uid = ""
    return True, uid, "ok"


def authorize_live_chat_request(
    headers: Any,
    remote_host: str = "",
    bot_token: Optional[str] = None,
) -> Tuple[bool, int, str, str]:
    """
    Authorizes `/api/live/reply`, `/api/live/tts`, and `/api/live/chat`:
    - Allows local dev bypass ONLY when `LIVE_DEV_BYPASS=true` AND request is strictly on localhost.
    - Otherwise strictly verifies `X-Telegram-Init-Data` HMAC-SHA256 (`401` if missing/tampered/expired).
    - Also enforces `access_control` owner/approved lock when `BOT_ACCESS_LOCK_ENABLED=true` & owner configured (`403`).
    """
    dev_bypass = (os.environ.get("LIVE_DEV_BYPASS") or "").strip().lower() in ("1", "true", "yes")
    if dev_bypass and _is_localhost_request(headers, remote_host=remote_host):
        return True, 200, "local_dev", "dev_bypass"

    init_data = _extract_header(headers, "X-Telegram-Init-Data")
    if not init_data:
        return False, 401, "", "missing_init_data"

    ok_sig, uid, reason = verify_webapp_init_data(init_data, bot_token=bot_token)
    if not ok_sig:
        return False, 401, "", reason

    try:
        import access_control as _ac
        if _ac.is_access_lock_enabled() and _ac.get_owner_ids():
            if not uid or not (_ac.is_owner(uid) or _ac.is_user_approved(uid)):
                return False, 403, uid, "not_approved"
    except Exception:
        pass

    return True, 200, uid, "ok"


# ---------------------------------------------------------------------------
# Request Parsing, Text/Sentence Processing & Voice Selection
# ---------------------------------------------------------------------------

def normalize_audio_mime(raw_mime: str) -> str:
    base = (raw_mime or "").split(";", 1)[0].strip().lower()
    if base in ("audio/x-wav", "audio/wave"):
        return "audio/wav"
    if base in ("audio/mp3",):
        return "audio/mpeg"
    if base in ("audio/m4a", "audio/x-m4a", "audio/aac"):
        return "audio/mp4"
    return base


def _parse_multipart_body(content_type: str, raw_body: bytes) -> Dict[str, Any]:
    from email.parser import BytesParser
    from email.policy import default as _email_default

    if not raw_body or "boundary=" not in content_type.lower():
        return {}
    header_blob = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
    msg = BytesParser(policy=_email_default).parsebytes(header_blob + raw_body)
    out: Dict[str, Any] = {}
    if not msg.is_multipart():
        return out
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        filename = part.get_filename()
        if filename or name in ("audio", "audio_file", "file"):
            out["audio_bytes"] = payload
            out["audio_mime"] = str(part.get_content_type() or "audio/webm")
        else:
            val = payload.decode("utf-8", errors="replace").strip()
            if name == "history":
                try:
                    out["history"] = json.loads(val)
                except Exception:
                    out["history"] = []
            else:
                out[name] = val
    return out


def parse_live_chat_payload(content_type: str, raw_body: bytes) -> Dict[str, Any]:
    ct_low = (content_type or "").lower()
    if "multipart/form-data" in ct_low:
        return _parse_multipart_body(content_type, raw_body)
    if not raw_body:
        return {}
    try:
        obj = json.loads(raw_body.decode("utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def strip_markdown_for_speech(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    s = _MD_CODE_FENCE_RE.sub(" ", s)
    s = _MD_INLINE_CODE_RE.sub(r"\1", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _MD_SYMBOLS_RE.sub("", s)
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
    Returns `(trimmed_text, was_trimmed)`.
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
    # No earlier sentence punctuation: drop trailing partial token safely and close cleanly
    if " " in s:
        head = s.rsplit(" ", 1)[0].strip()
        if len(head) >= 8:
            return head + "។", True
    return s + "។", True


def split_spoken_sentences(text: str, max_chunks: int = 4) -> List[str]:
    """
    Splits a Khmer/multilingual spoken reply into natural complete sentences for
    parallel sentence-pipelined TTS playback (`sentences[0]` plays immediately while
    `sentences[1..N]` prefetch into the gapless queue).
    """
    s = strip_markdown_for_speech(text)
    if not s:
        return []
    raw_parts = re.split(r"(?<=[។៕?!？！.])\s*", s)
    cleaned = [p.strip() for p in raw_parts if p and p.strip()]
    if not cleaned:
        return [s]
    # Merge ultra-short trailing/leading fragments (< 6 chars) so TTS sounds natural
    merged: List[str] = []
    for part in cleaned:
        if merged and len(part) < 8:
            merged[-1] = f"{merged[-1]} {part}".strip()
        elif merged and len(merged[-1]) < 10:
            merged[-1] = f"{merged[-1]} {part}".strip()
        else:
            merged.append(part)
    if len(merged) > max_chunks:
        head = merged[:max_chunks - 1]
        tail = " ".join(merged[max_chunks - 1:]).strip()
        merged = head + [tail]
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
# Gemini Fast Spoken Reply (`POST /api/live/reply`)
# ---------------------------------------------------------------------------

def _build_live_avatar_system_prompt(gender: str, has_audio: bool) -> str:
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

    fmt_block = (
        "ឆ្លើយតាមទម្រង់នេះគត់ (គ្មាន Markdown)៖\n"
        "[[EMOTION]] happy|thinking|calm|explaining\n"
    )
    if has_audio:
        fmt_block += (
            "[[USER]]\n<ពាក្យខ្លីៗដែលអ្នកប្រើបាននិយាយ>\n"
            "[[REPLY]]\n<ចម្លើយនិយាយ ២–៤ ប្រយោគពេញលេញ ចប់ដោយសញ្ញា «។»>"
        )
    else:
        fmt_block += (
            "[[REPLY]]\n<ចម្លើយនិយាយ ២–៤ ប្រយោគពេញលេញ ចប់ដោយសញ្ញា «។»>"
        )

    return (
        f"{persona}\n"
        "ច្បាប់សន្ទនាសំឡេងផ្ទាល់ (Live Call Spoken Rules)៖\n"
        "1. ឆ្លើយជាភាសាខ្មែរធម្មជាតិ ច្បាស់ ងាយស្ដាប់ ប្រមាណ ២ ទៅ ៤ ប្រយោគពេញលេញ ចប់សព្វគ្រប់ដោយសញ្ញា «។» (ហាមដាច់ពាក្យកណ្ដាលទី!)។\n"
        "2. ហាមដាច់ខាតប្រើ Markdown ដូច **, *, #, `, ```, bullet points, ឬ code blocks ព្រោះអត្ថបទនឹងត្រូវអានជាសំឡេងផ្ទាល់។\n"
        "3. ប្រើតែអក្សរខ្មែរ Unicode សុទ្ធ (ហាមលាយអក្សរថៃ ឡាវ ឬភូមា)។\n"
        "4. រើសអារម្មណ៍ [[EMOTION]] មួយក្នុងចំណោម happy, thinking, calm, explaining ឱ្យស៊ីនឹងចម្លើយ។\n\n"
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
) -> Tuple[bool, str, str, str, bool, str]:
    """
    Calls fast Gemini models (`gemini-2.5-flash` with `thinkingBudget: 0` and `maxOutputTokens: 1024`)
    using shared `gemini_key_manager` multi-key rotation & 403/429 skip.
    Returns `(ok, user_transcript, reply_text, emotion, was_max_tokens, error_code)`.
    """
    import gemini_key_manager as _gkm
    import http_client as _hc
    import model_config as _mc

    keys = _gkm.get_ordered_keys()
    if not keys:
        return False, "", "", "calm", False, "NoGeminiKey"

    has_audio = bool(audio_b64)
    sys_prompt = _build_live_avatar_system_prompt(gender, has_audio=has_audio)

    contents: List[Dict[str, Any]] = []
    for turn in (history or [])[-MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict):
            continue
        role = "model" if str(turn.get("role") or "").lower() in ("model", "assistant", "ai") else "user"
        t_txt = str(turn.get("text") or turn.get("content") or "").strip()[:500]
        if t_txt:
            contents.append({"role": role, "parts": [{"text": t_txt}]})

    cur_parts: List[Dict[str, Any]] = []
    if has_audio:
        cur_parts.append({"inlineData": {"mimeType": audio_mime, "data": audio_b64}})
        prompt_hint = text.strip() if text else "សូមស្ដាប់សំឡេងនេះ រួចឆ្លើយតាមទម្រង់ [[EMOTION]] / [[USER]] / [[REPLY]] ជាភាសាខ្មែរពេញលេញ។"
        cur_parts.append({"text": prompt_hint})
    else:
        cur_parts.append({"text": text.strip()[:1200]})
    contents.append({"role": "user", "parts": cur_parts})

    dead_keys: set = set()
    last_err = "GeminiUnavailable"

    for model in LIVE_AVATAR_MODELS:
        is_lite = _mc.is_lite_model(model) or ("gemini-2.0" in model.lower())
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.55,
            "maxOutputTokens": LIVE_MAX_OUTPUT_TOKENS,
        }
        if not is_lite and "2.5" in model:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        for k in keys:
            if k in dead_keys or _gkm.is_model_key_in_cooldown(model, k):
                continue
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
                        timeout=(4.0, 14.0),
                    )
                    if resp.status_code == 400 and "thinkingConfig" in payload.get("generationConfig", {}):
                        payload["generationConfig"].pop("thinkingConfig", None)
                        resp = _hc.http_post(
                            url,
                            headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                            json=payload,
                            timeout=(4.0, 14.0),
                        )
                    if resp.status_code != 200:
                        sc = resp.status_code
                        if sc in (401, 403):
                            if url_idx + 1 >= len(urls):
                                dead_keys.add(k)
                                _gkm.mark_key_cooldown(k, seconds=1800.0, reason=f"HTTP{sc}")
                            last_err = f"{model}:HTTP{sc}"
                            continue
                        if sc == 404:
                            _gkm.report_model_key_error(model, k, status_code=sc, cooldown_sec=180.0)
                            last_err = f"{model}:HTTP404"
                            break
                        _gkm.report_model_key_error(model, k, status_code=sc, cooldown_sec=60.0)
                        last_err = f"{model}:HTTP{sc}"
                        continue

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
                    last_err = f"{model}:EmptyText"
                except Exception as exc:
                    last_err = f"{model}:{type(exc).__name__}"
                    continue

    return False, "", "", "calm", False, last_err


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
# Human-Like Neural TTS: Optional ElevenLabs -> Gemini Native TTS (WAV) -> Edge-TTS Fallback
# ---------------------------------------------------------------------------

def wrap_pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1) -> bytes:
    """Wraps raw 16-bit signed little-endian PCM into a valid `RIFF...WAVE` WAV container via stdlib `wave`."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)  # 16-bit PCM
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


def synthesize_elevenlabs_tts(text: str, gender: str, timeout_sec: float = 8.0) -> Optional[Tuple[str, str, str]]:
    """
    Optional ElevenLabs provider (`eleven_multilingual_v2`) active ONLY when `ELEVENLABS_API_KEY`
    is present in environment variables. Returns `(audio_b64, 'audio/mpeg', voice_id)` or `None`.
    """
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
            timeout=(3.0, float(timeout_sec)),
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
    timeout_sec: float = 10.0,
) -> Optional[Tuple[str, str, str]]:
    """
    Primary Human-Like Neural TTS using `gemini-2.5-flash-preview-tts` (`responseModalities: ["AUDIO"]`)
    and `GEMINI_API_KEYS` multi-key rotation + 403/429 skip.
    Converts 24kHz 16-bit mono PCM into a standard WAV (`RIFF...WAVE`) via stdlib `wave`.
    Returns `(wav_base64, "audio/wav", voice_name)` or `None` on failure.
    """
    clean_txt = clean_text_for_tts(text)
    if not clean_txt:
        return None

    import gemini_key_manager as _gkm
    import http_client as _hc

    keys = _gkm.get_ordered_keys()
    if not keys:
        return None

    norm_gender, target_voice = normalize_gender_and_voice(gender, voice_name)
    spoken_prompt = (
        f"សូមអានប្រយោគខាងក្រោមជាភាសាខ្មែរធម្មជាតិ ស្មោះត្រង់ និងច្បាស់ដូចមនុស្សពិត "
        f"(កុំបន្ថែមពាក្យផ្សេង គ្រាន់តែអានអត្ថបទនេះ)៖\n{clean_txt}"
    )

    dead_keys: set = set()
    for model in GEMINI_TTS_MODELS:
        for k in keys:
            if k in dead_keys or _gkm.is_model_key_in_cooldown(model, k):
                continue
            urls = [f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"]
            if k.startswith("AQ."):
                urls.append(f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent?key={k}")

            for url_idx, url in enumerate(urls):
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
                        timeout=(3.5, float(timeout_sec)),
                    )
                    if resp.status_code != 200:
                        sc = resp.status_code
                        if sc in (401, 403):
                            if url_idx + 1 >= len(urls):
                                dead_keys.add(k)
                                _gkm.mark_key_cooldown(k, seconds=1800.0, reason=f"TTS_HTTP{sc}")
                            continue
                        _gkm.report_model_key_error(model, k, status_code=sc, cooldown_sec=60.0)
                        continue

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
) -> Optional[str]:
    """
    Last-resort Khmer TTS fallback via `edge-tts` within `timeout_sec <= 8s`.
    Returns base64 MP3 string on success, or `None` on timeout/failure.
    """
    clean_txt = clean_text_for_tts(text)
    if not clean_txt:
        return None

    def _run_edge() -> Optional[bytes]:
        import edge_tts

        async def _stream() -> bytes:
            comm = edge_tts.Communicate(clean_txt, voice)
            buf = bytearray()
            async for chunk in comm.stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    buf.extend(chunk["data"])
            return bytes(buf)

        return asyncio.run(asyncio.wait_for(_stream(), timeout=min(8.0, float(timeout_sec))))

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(_run_edge)
        raw_mp3 = fut.result(timeout=min(8.0, float(timeout_sec)) + 0.5)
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
    gemini_tts_fn: Optional[Any] = None,
    edge_tts_fn: Optional[Any] = None,
) -> Tuple[Optional[str], Optional[str], str, str]:
    """
    Unified Human-Like TTS Chain:
    1) Optional ElevenLabs (`ELEVENLABS_API_KEY` if configured)
    2) Primary: Gemini Native Neural TTS (`Charon/Orus/Puck` for male; `Aoede/Kore/Zephyr` for female -> WAV)
    3) Last-resort Fallback: `edge-tts` (`km-KH-PisethNeural` / `km-KH-SreymomNeural` -> MP3)
    Returns `(audio_base64_or_None, audio_mime_or_None, voice_used, provider_name)`.
    """
    norm_gender, target_voice = normalize_gender_and_voice(gender, voice_name)
    clean_txt = clean_text_for_tts(text)
    if not clean_txt:
        return None, None, target_voice, "none"

    # 1) Optional ElevenLabs when key is explicitly provided
    if gemini_tts_fn is None and (os.environ.get("ELEVENLABS_API_KEY") or "").strip():
        el_res = synthesize_elevenlabs_tts(clean_txt, norm_gender)
        if el_res:
            return el_res[0], el_res[1], el_res[2], "elevenlabs"

    # 2) Primary: Gemini Native Neural TTS
    g_caller = gemini_tts_fn or synthesize_gemini_native_tts
    try:
        g_res = g_caller(clean_txt, norm_gender, target_voice)
        if g_res and g_res[0]:
            return g_res[0], g_res[1], g_res[2], "gemini-tts"
    except Exception as exc:
        print(f"[LiveAvatar GeminiTTS Exception] {type(exc).__name__}")

    # 3) Last-resort fallback: edge-tts
    edge_voice = EDGE_FALLBACK_VOICES[norm_gender]
    e_caller = edge_tts_fn or synthesize_khmer_edge_tts
    try:
        e_b64 = e_caller(clean_txt, edge_voice)
        if e_b64:
            return e_b64, "audio/mpeg", edge_voice, "edge-tts"
    except Exception as exc:
        print(f"[LiveAvatar EdgeTTS Exception] {type(exc).__name__}")

    return None, None, target_voice, "none"


# ---------------------------------------------------------------------------
# API Handlers: `POST /api/live/reply`, `POST /api/live/tts`, `POST /api/live/chat`
# ---------------------------------------------------------------------------

def _extract_and_validate_audio(req: Dict[str, Any]) -> Tuple[Optional[Tuple[int, Dict[str, Any]]], str, str]:
    """Validates optional audio payload (`<= 2.5MB` -> 413, MIME allowlist -> 400)."""
    raw_audio_bytes = req.get("audio_bytes")
    raw_audio_b64 = str(req.get("audio_base64") or "").strip()
    if raw_audio_bytes is not None:
        if len(raw_audio_bytes) > MAX_AUDIO_BYTES:
            return (413, {"ok": False, "error": "Audio exceeds 2.5MB limit"}), "", ""
        norm_mime = normalize_audio_mime(str(req.get("audio_mime") or ""))
        if norm_mime not in ALLOWED_AUDIO_MIMES:
            return (400, {"ok": False, "error": f"Unsupported audio MIME type: {norm_mime or 'empty'}"}), "", ""
        return None, base64.b64encode(raw_audio_bytes).decode("ascii"), norm_mime

    if raw_audio_b64:
        if raw_audio_b64.startswith("data:") and "," in raw_audio_b64:
            head_mime, raw_audio_b64 = raw_audio_b64.split(",", 1)
            if not req.get("audio_mime"):
                req["audio_mime"] = head_mime[5:].split(";", 1)[0]
        if len(raw_audio_b64) > int(MAX_AUDIO_BYTES * 1.45):
            return (413, {"ok": False, "error": "Audio exceeds 2.5MB limit"}), "", ""
        try:
            decoded = base64.b64decode(raw_audio_b64, validate=False)
        except Exception:
            return (400, {"ok": False, "error": "Invalid audio_base64 payload"}), "", ""
        if len(decoded) > MAX_AUDIO_BYTES:
            return (413, {"ok": False, "error": "Audio exceeds 2.5MB limit"}), "", ""
        norm_mime = normalize_audio_mime(str(req.get("audio_mime") or ""))
        if norm_mime not in ALLOWED_AUDIO_MIMES:
            return (400, {"ok": False, "error": f"Unsupported audio MIME type: {norm_mime or 'empty'}"}), "", ""
        return None, base64.b64encode(decoded).decode("ascii"), norm_mime

    return None, "", ""


def handle_live_avatar_reply(
    headers: Any,
    raw_body: bytes,
    content_type: str = "application/json",
    remote_host: str = "",
    bot_token: Optional[str] = None,
    llm_fn: Optional[Any] = None,
) -> Tuple[int, Dict[str, Any]]:
    """
    Fast Step-1 Endpoint (`POST /api/live/reply`):
    - Verifies `X-Telegram-Init-Data` HMAC-SHA256 (`401`/`403`).
    - Calls fast `gemini-2.5-flash` (`thinkingBudget: 0`, `maxOutputTokens: 1024`) with strict male/female persona.
    - Trims incomplete trailing sentence on `MAX_TOKENS`, splits into complete `sentences`, and returns `emotion`.
    """
    ok_auth, auth_status, _uid, auth_reason = authorize_live_chat_request(
        headers, remote_host=remote_host, bot_token=bot_token
    )
    if not ok_auth:
        return auth_status, {"ok": False, "error": "Unauthorized Telegram WebApp session", "reason": auth_reason}

    req = parse_live_chat_payload(content_type, raw_body)
    gender, voice_name = normalize_gender_and_voice(str(req.get("gender") or "female"), str(req.get("voice") or ""))
    text_in = str(req.get("text") or "").strip()
    history_raw = req.get("history")
    history = history_raw if isinstance(history_raw, list) else []

    err_resp, audio_b64, audio_mime = _extract_and_validate_audio(req)
    if err_resp is not None:
        return err_resp
    if not text_in and not audio_b64:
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
        return 503, {
            "ok": False,
            "error": "សេវា AI កំពុងមមាញឹកបណ្ដោះអាសន្ន សូមសាកម្ដងទៀត។",
            "detail": str(ai_err or "ai_error")[:80],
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
    """
    Fast Step-2 Pipelined TTS Endpoint (`POST /api/live/tts`):
    - Verifies `X-Telegram-Init-Data` HMAC-SHA256 (`401`/`403`).
    - Synthesizes human-like voice via Gemini Native TTS (`Charon/Orus/Puck` or `Aoede/Kore/Zephyr` -> WAV),
      with optional ElevenLabs and last-resort `edge-tts` fallback.
    """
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
    audio_b64, audio_mime, voice_used, provider = synthesize_human_tts(
        text_in,
        gender=gender,
        voice_name=target_voice,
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
    """
    Combined Endpoint (`POST /api/live/chat`) preserved for full backward compatibility:
    - Runs `handle_live_avatar_reply` + `synthesize_human_tts` (or custom `tts_fn` in unit tests).
    """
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
# Self-Contained Hands-Free Live AI Call Mini App (`GET /live?mode=avatar`)
# ---------------------------------------------------------------------------

def get_live_avatar_html() -> str:
    """
    Returns self-contained Hands-Free Video-Call Telegram Mini App HTML/CSS/JS:
    - Clean gender selector (`👨 ប្រុស` | `👩 ស្រី`) + Gemini Native voice chips (`Charon/Orus/Puck`, `Aoede/Kore/Zephyr`)
      with NO hardcoded `(Piseth)` / `(Sreymom)` labels! Switching gender immediately clears `history`.
    - Expressive Animated 2D SVG Avatar Rig (Male + Female):
      * Real emotion expressions (`happy`, `listening`, `thinking`, `explaining`, `calm`)
      * 60fps Multi-Viseme Lip-Sync (`closed`, `aa`, `ee`, `oo`, `smile`) from AnalyserNode frequency bands
      * Natural eye blinking + gentle head/shoulder breathing
    - Custom Photo Upload (`🖼️ ប្ដូររូប` + `↺ រូបដើម`, `avatar_custom_male` / `avatar_custom_female`):
      * 2.5D Living Portrait (perspective tilt/nod, breathing, emotion halo, waveform) + honest talking-head note
    - Single Hands-Free Call Control (`📞 ចាប់ផ្ដើមនិយាយផ្ទាល់` ↔ `🔴 បញ្ចប់ការហៅ`):
      * Auto-VAD silence detection (`~1.1s`) -> `POST /api/live/reply` -> Sentence-Pipelined `POST /api/live/tts`
      * Gapless Audio Queue -> auto-resumes listening after last sentence
      * Tap-to-Interrupt directly on Avatar
    - 2-line Live Subtitle + collapsible `💬` History Drawer (100% XSS-safe `textContent`, ZERO `innerHTML`)
    """
    return r"""<!DOCTYPE html>
<html lang="km">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>Live AI Call</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Battambang:wght@400;700&family=Noto+Sans+Khmer:wght@400;500;600;700&display=swap" rel="stylesheet">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  :root {
    --bg1: #1a1038;
    --bg2: #070a16;
    --accent: #ec4899;
    --accent2: #8b5cf6;
    --glow: rgba(236, 72, 153, 0.44);
    --surface: rgba(255, 255, 255, 0.08);
    --border: rgba(255, 255, 255, 0.14);
    --text: #f8fafc;
    --muted: #94a3b8;
  }
  body[data-gender="male"] {
    --bg1: #0c1f3f;
    --bg2: #050a15;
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
    padding: max(12px, env(safe-area-inset-top)) 16px max(18px, env(safe-area-inset-bottom));
    gap: 8px;
  }
  .top-header { display: flex; flex-direction: column; gap: 7px; flex-shrink: 0; }
  .top-row { display: flex; align-items: center; gap: 8px; }
  .gender-switch {
    display: grid; grid-template-columns: 1fr 1fr; flex: 1;
    background: var(--surface); border: 1px solid var(--border); border-radius: 999px; padding: 3px;
  }
  .g-btn {
    border: 0; background: transparent; color: var(--muted); border-radius: 999px;
    padding: 7px 12px; font-size: 14px; font-weight: 600; cursor: pointer; transition: all 0.2s ease;
  }
  .g-btn.active {
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    color: #fff; box-shadow: 0 3px 14px var(--glow);
  }
  .icon-btn {
    width: 38px; height: 38px; border-radius: 50%; border: 1px solid var(--border);
    background: var(--surface); color: var(--text); font-size: 16px; cursor: pointer;
    display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .icon-btn:active { transform: scale(0.92); }
  .voice-row {
    display: flex; align-items: center; justify-content: center; gap: 6px; flex-wrap: wrap;
  }
  .v-chip {
    border: 1px solid var(--border); background: rgba(255,255,255,0.06); color: var(--muted);
    border-radius: 999px; padding: 3px 11px; font-size: 12px; font-weight: 600; cursor: pointer;
    transition: all 0.18s ease;
  }
  .v-chip.active {
    background: rgba(255,255,255,0.18); border-color: var(--accent); color: #fff;
  }

  .stage {
    flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center;
    gap: 12px; min-height: 0;
  }
  .avatar-wrap {
    position: relative; width: 244px; height: 244px; display: flex; align-items: center; justify-content: center;
    cursor: pointer; user-select: none; perspective: 620px;
  }
  .halo-ring {
    position: absolute; inset: -14px; border-radius: 50%;
    background: conic-gradient(from 0deg, var(--accent), var(--accent2), transparent, var(--accent));
    opacity: 0.28; filter: blur(14px); transition: opacity 0.25s ease, transform 0.08s linear;
  }
  .stage[data-state="listening"] .halo-ring {
    background: conic-gradient(from 0deg, #22d3ee, #3b82f6, transparent, #22d3ee);
    opacity: 0.72; animation: pulseHalo 1.2s ease-in-out infinite;
  }
  .stage[data-state="thinking"] .halo-ring {
    background: conic-gradient(from 0deg, #fbbf24, #a855f7, transparent, #fbbf24);
    opacity: 0.76; animation: spinHalo 1.6s linear infinite;
  }
  .stage[data-state="speaking"] .halo-ring {
    opacity: 0.92; animation: spinHalo 3.0s linear infinite;
  }
  @keyframes spinHalo { to { transform: rotate(360deg); } }
  @keyframes pulseHalo { 0%, 100% { transform: scale(0.96); } 50% { transform: scale(1.07); } }

  .avatar-circle {
    position: relative; width: 220px; height: 220px; border-radius: 50%; overflow: hidden;
    border: 3px solid rgba(255,255,255,0.24);
    background: radial-gradient(circle at 50% 30%, rgba(255,255,255,0.14), rgba(15,23,42,0.92));
    box-shadow: 0 14px 40px rgba(0,0,0,0.52), 0 0 32px var(--glow);
    display: flex; align-items: center; justify-content: center;
    animation: idleBreathe 3.8s ease-in-out infinite;
    transition: transform 0.08s linear, border-color 0.25s ease;
    transform-style: preserve-3d;
  }
  .stage[data-state="listening"] .avatar-circle { border-color: #22d3ee; }
  .stage[data-state="thinking"] .avatar-circle { border-color: #fbbf24; }
  .stage[data-state="speaking"] .avatar-circle { border-color: var(--accent); animation: none; }
  @keyframes idleBreathe {
    0%, 100% { transform: translateY(0px) scale(1); }
    50% { transform: translateY(-4px) scale(1.015); }
  }
  .avatar-svg { width: 100%; height: 100%; display: block; transition: transform 0.16s ease; }
  .head-rig { transform-origin: 100px 104px; transition: transform 0.18s ease; }
  .stage[data-state="listening"] .head-rig { transform: rotate(-2.5deg) translateY(1px); }
  .stage[data-emotion="thinking"] .head-rig { transform: rotate(3deg) translateY(-2px); }
  .stage[data-emotion="happy"] .head-rig { transform: translateY(-2px) scale(1.015); }
  .eyebrows-group { transition: transform 0.16s ease; }
  .stage[data-emotion="thinking"] .eyebrows-group { transform: translateY(-3.5px); }
  .stage[data-emotion="explaining"] .eyebrows-group { transform: translateY(-2px); }
  .pupils-group { transition: transform 0.18s ease; }
  .stage[data-emotion="thinking"] .pupils-group { transform: translate(2.5px, -3px); }

  .custom-photo {
    width: 100%; height: 100%; object-fit: cover; display: none; border-radius: 50%;
    transition: transform 0.08s linear;
  }
  .eq-overlay {
    position: absolute; bottom: 12px; left: 50%; transform: translateX(-50%);
    display: flex; align-items: flex-end; gap: 4px; height: 24px; padding: 3px 10px;
    border-radius: 999px; background: rgba(5, 8, 20, 0.74); border: 1px solid rgba(255,255,255,0.16);
    opacity: 0; transition: opacity 0.2s ease; pointer-events: none;
  }
  .stage[data-state="speaking"] .eq-overlay,
  .stage[data-state="listening"] .eq-overlay { opacity: 1; }
  .eq-bar { width: 4px; height: 4px; border-radius: 3px; background: var(--accent); transition: height 0.06s linear; }
  .stage[data-state="listening"] .eq-bar { background: #22d3ee; }

  .tools-row { display: flex; align-items: center; justify-content: center; gap: 8px; flex-wrap: wrap; }
  .status-pill {
    font-size: 13px; font-weight: 600; padding: 5px 13px; border-radius: 999px;
    background: var(--surface); border: 1px solid var(--border); color: #f1f5f9;
  }
  .mini-btn {
    font-size: 12px; font-weight: 500; padding: 5px 11px; border-radius: 999px;
    border: 1px solid var(--border); background: rgba(255,255,255,0.09); color: #f1f5f9; cursor: pointer;
  }
  .mini-btn:active { transform: scale(0.95); }
  .mini-btn.hidden { display: none; }
  .photo-note {
    font-size: 11.5px; line-height: 1.5; color: #cbd5e1; text-align: center; max-width: 340px;
    padding: 4px 10px; border-radius: 10px; background: rgba(15,23,42,0.52); border: 1px solid rgba(255,255,255,0.09);
  }
  .photo-note.hidden { display: none; }

  .live-subtitle {
    width: 100%; min-height: 54px; max-height: 62px; padding: 8px 14px; border-radius: 14px;
    background: rgba(15,23,42,0.58); border: 1px solid rgba(255,255,255,0.1);
    text-align: center; font-size: 14.5px; line-height: 1.6; color: #f1f5f9;
    overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  }
  .live-subtitle.muted-txt { color: var(--muted); font-size: 13.5px; }

  .call-dock { display: flex; flex-direction: column; align-items: center; gap: 6px; flex-shrink: 0; width: 100%; }
  .call-btn {
    width: 100%; max-width: 340px; padding: 14px 20px; border-radius: 999px; border: 0; cursor: pointer;
    background: linear-gradient(135deg, #10b981, #06b6d4);
    color: #fff; font-size: 16px; font-weight: 700;
    box-shadow: 0 8px 24px rgba(16, 185, 129, 0.38);
    transition: transform 0.12s ease, background 0.25s ease;
  }
  .call-btn:active { transform: scale(0.96); }
  .call-btn.active-call {
    background: linear-gradient(135deg, #ef4444, #dc2626);
    box-shadow: 0 8px 24px rgba(239, 68, 68, 0.45);
  }
  .call-hint { font-size: 11.5px; color: var(--muted); text-align: center; min-height: 16px; }

  /* Collapsible Chat History Drawer */
  .drawer {
    position: absolute; inset: 0; z-index: 20; display: none; flex-direction: column;
    background: rgba(6, 10, 22, 0.96); backdrop-filter: blur(12px);
    padding: max(14px, env(safe-area-inset-top)) 16px max(16px, env(safe-area-inset-bottom));
    gap: 10px;
  }
  .drawer.open { display: flex; }
  .drawer-head { display: flex; align-items: center; justify-content: space-between; font-size: 15px; font-weight: 700; }
  .drawer-list {
    flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; padding: 4px 0;
  }
  .hist-item {
    max-width: 90%; padding: 8px 12px; border-radius: 13px; font-size: 13.5px; line-height: 1.6; word-break: break-word;
  }
  .hist-item.user { align-self: flex-end; background: rgba(56,189,248,0.22); border: 1px solid rgba(56,189,248,0.36); color: #e0f2fe; }
  .hist-item.ai { align-self: flex-start; background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.14); color: #f8fafc; }
  .hist-item.sys { align-self: center; color: var(--muted); font-size: 12.5px; }
</style>
</head>
<body data-gender="female">
<div class="shell">
  <div class="top-header">
    <div class="top-row">
      <div class="gender-switch" role="tablist" aria-label="AI Gender">
        <button id="btn-male" class="g-btn" type="button" role="tab">👨 ប្រុស</button>
        <button id="btn-female" class="g-btn active" type="button" role="tab">👩 ស្រី</button>
      </div>
      <button id="btn-history" class="icon-btn" type="button" aria-label="Chat History">💬</button>
      <button id="btn-mute" class="icon-btn" type="button" aria-label="Mute">🔊</button>
    </div>
    <div id="voice-row" class="voice-row" aria-label="Voice Picker"></div>
  </div>

  <div id="stage" class="stage" data-state="idle" data-emotion="calm">
    <div id="avatar-wrap" class="avatar-wrap" role="button" aria-label="Tap to interrupt AI">
      <div id="halo-ring" class="halo-ring"></div>
      <div id="avatar-circle" class="avatar-circle">
        <!-- Expressive 2D Male SVG Rig -->
        <svg id="svg-male" class="avatar-svg" viewBox="0 0 200 200" style="display:none;" aria-label="Male AI Avatar">
          <defs>
            <linearGradient id="mBg" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stop-color="#1e3a8a"/><stop offset="100%" stop-color="#0b132b"/>
            </linearGradient>
            <linearGradient id="mCoat" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#38bdf8"/><stop offset="100%" stop-color="#1d4ed8"/>
            </linearGradient>
          </defs>
          <rect width="200" height="200" fill="url(#mBg)"/>
          <path d="M36 200 C42 152 70 140 100 140 C130 140 158 152 164 200 Z" fill="url(#mCoat)"/>
          <path d="M84 142 L100 162 L116 142 Z" fill="#e0f2fe" opacity="0.9"/>
          <g class="head-rig">
            <rect x="86" y="122" width="28" height="26" rx="12" fill="#e5ae87"/>
            <ellipse cx="58" cy="95" rx="6" ry="11" fill="#eab58f"/>
            <ellipse cx="142" cy="95" rx="6" ry="11" fill="#eab58f"/>
            <ellipse cx="100" cy="93" rx="42" ry="47" fill="#f3c19d"/>
            <path d="M56 84 C55 44 76 32 102 32 C128 32 146 46 144 84 C138 62 124 56 100 56 C78 56 64 62 56 84 Z" fill="#1e293b"/>
            <g class="eyebrows-group">
              <path d="M73 78 Q83 74 91 78" stroke="#1e293b" stroke-width="3" fill="none" stroke-linecap="round"/>
              <path d="M109 78 Q117 74 127 78" stroke="#1e293b" stroke-width="3" fill="none" stroke-linecap="round"/>
            </g>
            <g class="eyes-open">
              <ellipse cx="83" cy="90" rx="6" ry="6.2" fill="#fff"/>
              <ellipse cx="117" cy="90" rx="6" ry="6.2" fill="#fff"/>
              <g class="pupils-group">
                <circle cx="83" cy="90" r="3.8" fill="#0f172a"/><circle cx="84.6" cy="88.4" r="1.4" fill="#fff"/>
                <circle cx="117" cy="90" r="3.8" fill="#0f172a"/><circle cx="118.6" cy="88.4" r="1.4" fill="#fff"/>
              </g>
            </g>
            <g class="eyes-happy" style="display:none;">
              <path d="M76 91 Q83 84 90 91" stroke="#0f172a" stroke-width="3" fill="none" stroke-linecap="round"/>
              <path d="M110 91 Q117 84 124 91" stroke="#0f172a" stroke-width="3" fill="none" stroke-linecap="round"/>
            </g>
            <g class="eyes-closed" style="display:none;">
              <path d="M76 90 Q83 94 90 90" stroke="#0f172a" stroke-width="2.8" fill="none" stroke-linecap="round"/>
              <path d="M110 90 Q117 94 124 90" stroke="#0f172a" stroke-width="2.8" fill="none" stroke-linecap="round"/>
            </g>
            <path d="M97 96 Q100 105 103 103" stroke="#d49a74" stroke-width="2.2" fill="none" stroke-linecap="round"/>
            <g class="mouth-group">
              <path class="v-closed" d="M88 117 Q100 122 112 117" stroke="#7c2d12" stroke-width="3" fill="none" stroke-linecap="round"/>
              <path class="v-smile" d="M85 115 Q100 127 115 115" stroke="#7c2d12" stroke-width="3.2" fill="#fda4af" fill-opacity="0.35" stroke-linecap="round" style="display:none;"/>
              <ellipse class="v-aa" cx="100" cy="119" rx="12" ry="10.5" fill="#7c2d12" style="display:none;"/>
              <ellipse class="v-ee" cx="100" cy="118" rx="14" ry="4.5" fill="#7c2d12" style="display:none;"/>
              <ellipse class="v-oo" cx="100" cy="119" rx="6.8" ry="8.5" fill="#7c2d12" style="display:none;"/>
            </g>
          </g>
        </svg>

        <!-- Expressive 2D Female SVG Rig -->
        <svg id="svg-female" class="avatar-svg" viewBox="0 0 200 200" aria-label="Female AI Avatar">
          <defs>
            <linearGradient id="fBg" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stop-color="#581c87"/><stop offset="100%" stop-color="#171238"/>
            </linearGradient>
            <linearGradient id="fDress" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#f472b6"/><stop offset="100%" stop-color="#9333ea"/>
            </linearGradient>
          </defs>
          <rect width="200" height="200" fill="url(#fBg)"/>
          <path d="M44 96 C42 40 70 26 100 26 C130 26 158 40 156 96 L160 172 L40 172 Z" fill="#1f1633"/>
          <path d="M42 200 C48 154 74 142 100 142 C126 142 152 154 158 200 Z" fill="url(#fDress)"/>
          <g class="head-rig">
            <rect x="88" y="121" width="24" height="26" rx="11" fill="#f3c3a0"/>
            <ellipse cx="100" cy="92" rx="40" ry="46" fill="#fbd2b4"/>
            <path d="M58 83 C60 46 80 36 100 36 C122 36 140 46 142 83 C132 62 118 55 100 57 C82 55 68 64 58 83 Z" fill="#1f1633"/>
            <ellipse cx="75" cy="103" rx="7.5" ry="4.2" fill="#f472b6" opacity="0.30"/>
            <ellipse cx="125" cy="103" rx="7.5" ry="4.2" fill="#f472b6" opacity="0.30"/>
            <g class="eyebrows-group">
              <path d="M74 78 Q83 74 91 78" stroke="#3b1d45" stroke-width="2.4" fill="none" stroke-linecap="round"/>
              <path d="M109 78 Q117 74 126 78" stroke="#3b1d45" stroke-width="2.4" fill="none" stroke-linecap="round"/>
            </g>
            <g class="eyes-open">
              <ellipse cx="83" cy="89" rx="6" ry="6.4" fill="#fff"/>
              <ellipse cx="117" cy="89" rx="6" ry="6.4" fill="#fff"/>
              <g class="pupils-group">
                <circle cx="83" cy="89" r="3.9" fill="#1e1b4b"/><circle cx="84.8" cy="87.2" r="1.5" fill="#fff"/>
                <circle cx="117" cy="89" r="3.9" fill="#1e1b4b"/><circle cx="118.8" cy="87.2" r="1.5" fill="#fff"/>
              </g>
            </g>
            <g class="eyes-happy" style="display:none;">
              <path d="M76 90 Q83 83 90 90" stroke="#1e1b4b" stroke-width="2.8" fill="none" stroke-linecap="round"/>
              <path d="M110 90 Q117 83 124 90" stroke="#1e1b4b" stroke-width="2.8" fill="none" stroke-linecap="round"/>
            </g>
            <g class="eyes-closed" style="display:none;">
              <path d="M76 89 Q83 93 90 89" stroke="#1e1b4b" stroke-width="2.6" fill="none" stroke-linecap="round"/>
              <path d="M110 89 Q117 93 124 89" stroke="#1e1b4b" stroke-width="2.6" fill="none" stroke-linecap="round"/>
            </g>
            <path d="M98 95 Q100 103 102 101" stroke="#dba280" stroke-width="2" fill="none" stroke-linecap="round"/>
            <g class="mouth-group">
              <path class="v-closed" d="M89 116 Q100 122 111 116" stroke="#be185d" stroke-width="3" fill="none" stroke-linecap="round"/>
              <path class="v-smile" d="M86 114 Q100 126 114 114" stroke="#be185d" stroke-width="3" fill="#fb7185" fill-opacity="0.35" stroke-linecap="round" style="display:none;"/>
              <ellipse class="v-aa" cx="100" cy="118" rx="11.5" ry="10" fill="#9d174d" style="display:none;"/>
              <ellipse class="v-ee" cx="100" cy="117" rx="13.5" ry="4.4" fill="#be185d" style="display:none;"/>
              <ellipse class="v-oo" cx="100" cy="118" rx="6.4" ry="8.2" fill="#9d174d" style="display:none;"/>
            </g>
          </g>
        </svg>

        <img id="custom-photo" class="custom-photo" alt="Custom AI Avatar">
        <div id="eq-overlay" class="eq-overlay" aria-hidden="true">
          <div class="eq-bar"></div><div class="eq-bar"></div><div class="eq-bar"></div>
          <div class="eq-bar"></div><div class="eq-bar"></div>
        </div>
      </div>
    </div>

    <div class="tools-row">
      <span id="status-pill" class="status-pill">✨ រួចរាល់</span>
      <button id="btn-upload" class="mini-btn" type="button">🖼️ ប្ដូររូប</button>
      <button id="btn-reset-photo" class="mini-btn hidden" type="button">↺ រូបដើម</button>
      <input id="photo-input" type="file" accept="image/*" style="display:none;">
    </div>

    <div id="photo-note" class="photo-note hidden">រូបថតផ្ទាល់ខ្លួនមានចលនាស៊ុមរស់រវើក; ចង់ឱ្យមាត់និងទឹកមុខកម្រើកពេញលេញ សូមប្រើរូប AI ដើម ឬភ្ជាប់ D-ID/HeyGen API</div>

    <div id="live-subtitle" class="live-subtitle muted-txt" aria-live="polite">ចុចប៊ូតុងខាងក្រោមដើម្បីចាប់ផ្ដើមនិយាយផ្ទាល់</div>
  </div>

  <div class="call-dock">
    <button id="btn-call" class="call-btn" type="button">📞 ចាប់ផ្ដើមនិយាយផ្ទាល់</button>
    <div id="call-hint" class="call-hint">ចុចលើរូប AI ពេលកំពុងនិយាយ ដើម្បីនិយាយកាត់ភ្លាមៗ</div>
  </div>

  <div id="drawer" class="drawer" aria-hidden="true">
    <div class="drawer-head">
      <span>💬 ប្រវត្តិសន្ទនា</span>
      <button id="btn-close-drawer" class="icon-btn" type="button" aria-label="Close">✕</button>
    </div>
    <div id="drawer-list" class="drawer-list"></div>
  </div>
</div>

<audio id="ai-audio" playsinline preload="auto" style="display:none;"></audio>

<script>
(function() {
  "use strict";

  const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  if (tg) {
    try { tg.ready(); tg.expand(); } catch (e) {}
  }

  const VOICES_BY_GENDER = {
    male: ["Charon", "Orus", "Puck"],
    female: ["Aoede", "Kore", "Zephyr"]
  };
  const CUSTOM_KEYS = {
    male: "avatar_custom_male",
    female: "avatar_custom_female"
  };

  const SPEECH_THRESHOLD = 0.026;
  const SILENCE_MS = 1100;
  const MIN_SPEECH_MS = 300;
  const MAX_TURN_MS = 18000;

  const els = {
    btnMale: document.getElementById("btn-male"),
    btnFemale: document.getElementById("btn-female"),
    btnHistory: document.getElementById("btn-history"),
    btnMute: document.getElementById("btn-mute"),
    voiceRow: document.getElementById("voice-row"),
    stage: document.getElementById("stage"),
    avatarWrap: document.getElementById("avatar-wrap"),
    avatarCircle: document.getElementById("avatar-circle"),
    svgMale: document.getElementById("svg-male"),
    svgFemale: document.getElementById("svg-female"),
    customPhoto: document.getElementById("custom-photo"),
    eqBars: Array.from(document.querySelectorAll("#eq-overlay .eq-bar")),
    statusPill: document.getElementById("status-pill"),
    btnUpload: document.getElementById("btn-upload"),
    btnResetPhoto: document.getElementById("btn-reset-photo"),
    photoInput: document.getElementById("photo-input"),
    photoNote: document.getElementById("photo-note"),
    liveSubtitle: document.getElementById("live-subtitle"),
    btnCall: document.getElementById("btn-call"),
    callHint: document.getElementById("call-hint"),
    drawer: document.getElementById("drawer"),
    drawerList: document.getElementById("drawer-list"),
    btnCloseDrawer: document.getElementById("btn-close-drawer"),
    audio: document.getElementById("ai-audio")
  };

  let gender = (localStorage.getItem("live_avatar_gender") === "male") ? "male" : "female";
  let selectedVoice = localStorage.getItem("live_avatar_voice_" + gender) || VOICES_BY_GENDER[gender][0];
  let muted = false;
  let history = [];
  let callActive = false;
  let currentState = "idle";
  let sessionGeneration = 0;

  let audioCtx = null;
  let ttsAnalyser = null;
  let ttsSourceNode = null;
  let micStream = null;
  let micAnalyser = null;
  let micSourceNode = null;
  let mediaRecorder = null;
  let recChunks = [];
  let vadRafId = null;
  let lipRafId = null;
  let speechDetected = false;
  let speechStartTs = 0;
  let lastLoudTs = 0;
  let turnStartTs = 0;
  let activeFetchCtrl = null;
  let currentObjectUrl = null;
  let fallbackMouthTimer = null;

  function authHeaders() {
    const h = { "Content-Type": "application/json" };
    if (tg && tg.initData) h["X-Telegram-Init-Data"] = tg.initData;
    return h;
  }

  function setState(st, labelText) {
    currentState = st;
    els.stage.setAttribute("data-state", st);
    if (labelText) els.statusPill.textContent = labelText;
  }

  function setEmotion(emo) {
    const valid = ["happy", "thinking", "calm", "explaining"].indexOf(emo) >= 0 ? emo : "calm";
    els.stage.setAttribute("data-emotion", valid);
    const svg = activeSvg();
    if (!svg) return;
    const openE = svg.querySelector(".eyes-open");
    const happyE = svg.querySelector(".eyes-happy");
    if (openE && happyE) {
      if (valid === "happy") {
        openE.style.display = "none";
        happyE.style.display = "";
      } else {
        openE.style.display = "";
        happyE.style.display = "none";
      }
    }
  }

  function setSubtitle(text, isMuted) {
    els.liveSubtitle.textContent = text || "";
    els.liveSubtitle.classList.toggle("muted-txt", !!isMuted);
  }

  function pushHistoryItem(kind, text) {
    if (!text) return;
    const el = document.createElement("div");
    el.className = "hist-item " + kind;
    el.textContent = text;
    els.drawerList.appendChild(el);
    while (els.drawerList.children.length > 30) {
      els.drawerList.removeChild(els.drawerList.firstChild);
    }
    els.drawerList.scrollTop = els.drawerList.scrollHeight;
  }

  function activeSvg() {
    return gender === "male" ? els.svgMale : els.svgFemale;
  }

  function setViseme(visemeName) {
    const svg = activeSvg();
    if (!svg) return;
    const map = {
      closed: ".v-closed",
      smile: ".v-smile",
      aa: ".v-aa",
      ee: ".v-ee",
      oo: ".v-oo"
    };
    Object.keys(map).forEach(function(k) {
      const node = svg.querySelector(map[k]);
      if (node) node.style.display = (k === visemeName) ? "" : "none";
    });
  }

  function renderVoiceChips() {
    while (els.voiceRow.firstChild) els.voiceRow.removeChild(els.voiceRow.firstChild);
    const list = VOICES_BY_GENDER[gender];
    if (list.indexOf(selectedVoice) < 0) selectedVoice = list[0];
    list.forEach(function(vName) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "v-chip" + (vName === selectedVoice ? " active" : "");
      b.textContent = vName;
      b.addEventListener("click", function() {
        selectedVoice = vName;
        localStorage.setItem("live_avatar_voice_" + gender, vName);
        renderVoiceChips();
      });
      els.voiceRow.appendChild(b);
    });
  }

  function renderAvatarVisual() {
    document.body.setAttribute("data-gender", gender);
    els.btnMale.classList.toggle("active", gender === "male");
    els.btnFemale.classList.toggle("active", gender === "female");
    renderVoiceChips();

    const customData = localStorage.getItem(CUSTOM_KEYS[gender]);
    if (customData) {
      els.customPhoto.src = customData;
      els.customPhoto.style.display = "block";
      els.svgMale.style.display = "none";
      els.svgFemale.style.display = "none";
      els.btnResetPhoto.classList.remove("hidden");
      els.photoNote.classList.remove("hidden");
    } else {
      els.customPhoto.style.display = "none";
      els.customPhoto.removeAttribute("src");
      els.svgMale.style.display = (gender === "male") ? "block" : "none";
      els.svgFemale.style.display = (gender === "female") ? "block" : "none";
      els.btnResetPhoto.classList.add("hidden");
      els.photoNote.classList.add("hidden");
      setViseme("closed");
    }
  }

  function scheduleBlink() {
    const delay = 3000 + Math.floor(Math.random() * 2000);
    window.setTimeout(function() {
      const svg = activeSvg();
      if (svg && svg.style.display !== "none" && els.stage.getAttribute("data-emotion") !== "happy") {
        const openG = svg.querySelector(".eyes-open");
        const closedG = svg.querySelector(".eyes-closed");
        if (openG && closedG) {
          openG.style.display = "none";
          closedG.style.display = "";
          window.setTimeout(function() {
            if (els.stage.getAttribute("data-emotion") !== "happy") {
              openG.style.display = "";
            }
            closedG.style.display = "none";
          }, 135);
        }
      }
      scheduleBlink();
    }, delay);
  }

  function ensureAudioUnlocked() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!audioCtx) audioCtx = new AC();
      if (audioCtx.state === "suspended") {
        audioCtx.resume().catch(function() {});
      }
      if (!ttsSourceNode && audioCtx) {
        ttsSourceNode = audioCtx.createMediaElementSource(els.audio);
        ttsAnalyser = audioCtx.createAnalyser();
        ttsAnalyser.fftSize = 256;
        ttsSourceNode.connect(ttsAnalyser);
        ttsAnalyser.connect(audioCtx.destination);
      }
    } catch (e) {}
  }

  function stopVisualLoops() {
    if (lipRafId) { cancelAnimationFrame(lipRafId); lipRafId = null; }
    if (fallbackMouthTimer) { clearInterval(fallbackMouthTimer); fallbackMouthTimer = null; }
    setViseme("closed");
    els.avatarCircle.style.transform = "";
    els.customPhoto.style.transform = "";
    els.eqBars.forEach(function(b) { b.style.height = "4px"; });
  }

  function startMultiVisemeLipSync(targetAnalyser) {
    stopVisualLoops();
    if (!targetAnalyser) return;
    const freqData = new Uint8Array(targetAnalyser.frequencyBinCount);
    const timeData = new Uint8Array(targetAnalyser.fftSize);

    function bandAvg(lo, hi) {
      let sum = 0;
      const end = Math.min(hi, freqData.length);
      for (let i = lo; i < end; i++) sum += freqData[i];
      return end > lo ? (sum / (end - lo)) / 255 : 0;
    }

    function tick() {
      targetAnalyser.getByteFrequencyData(freqData);
      targetAnalyser.getByteTimeDomainData(timeData);
      let sq = 0;
      for (let i = 0; i < timeData.length; i++) {
        const v = (timeData[i] - 128) / 128;
        sq += v * v;
      }
      const rms = Math.sqrt(sq / timeData.length);
      const low = bandAvg(1, 7);
      const mid = bandAvg(7, 22);
      const high = bandAvg(22, 48);

      let vis = "closed";
      if (rms > 0.035) {
        if (rms > 0.16 || (mid > 0.36 && low > 0.25)) vis = "aa";
        else if (high > mid * 0.85 && high > 0.18) vis = "ee";
        else if (low > mid * 1.15 && low > 0.22) vis = "oo";
        else vis = "smile";
      }
      setViseme(vis);

      const tilt = Math.sin(Date.now() * 0.008) * Math.min(3.5, rms * 18);
      const nod = Math.min(4.0, rms * 16);
      const sc = 1.0 + Math.min(0.05, rms * 0.22);
      if (els.customPhoto.style.display === "block") {
        els.customPhoto.style.transform = "scale(" + sc.toFixed(3) + ") rotate(" + (tilt * 0.6).toFixed(2) + "deg)";
        els.avatarCircle.style.transform = "rotateY(" + tilt.toFixed(2) + "deg) translateY(" + (-nod * 0.4).toFixed(1) + "px)";
      } else {
        els.avatarCircle.style.transform = "translateY(" + (-nod * 0.35).toFixed(1) + "px) scale(" + (1.0 + Math.min(0.025, rms * 0.1)).toFixed(3) + ")";
      }

      els.eqBars.forEach(function(bar, idx) {
        const e = idx < 2 ? low : (idx < 4 ? mid : high);
        bar.style.height = Math.round(4 + Math.min(18, (e * 32) + (rms * 38))) + "px";
      });
      lipRafId = requestAnimationFrame(tick);
    }
    lipRafId = requestAnimationFrame(tick);
  }

  function stopPlaybackOnly() {
    try { els.audio.pause(); els.audio.currentTime = 0; } catch (e) {}
    if (window.speechSynthesis) {
      try { window.speechSynthesis.cancel(); } catch (e) {}
    }
    stopVisualLoops();
  }

  function stopVadLoop() {
    if (vadRafId) { cancelAnimationFrame(vadRafId); vadRafId = null; }
    speechDetected = false;
    if (mediaRecorder && mediaRecorder.state === "recording") {
      try { mediaRecorder.onstop = null; mediaRecorder.stop(); } catch (e) {}
    }
    mediaRecorder = null;
    recChunks = [];
  }

  function pickRecorderMime() {
    if (!window.MediaRecorder || !MediaRecorder.isTypeSupported) return "";
    const list = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"];
    for (let i = 0; i < list.length; i++) {
      if (MediaRecorder.isTypeSupported(list[i])) return list[i];
    }
    return "";
  }

  function startAutoVadListening(myGen) {
    if (!callActive || myGen !== sessionGeneration || !micStream) return;
    stopPlaybackOnly();
    stopVadLoop();
    setState("listening", "👂 កំពុងស្ដាប់...");
    setEmotion("calm");

    const mime = pickRecorderMime();
    recChunks = [];
    try {
      const opts = mime ? { mimeType: mime, audioBitsPerSecond: 24000 } : { audioBitsPerSecond: 24000 };
      mediaRecorder = new MediaRecorder(micStream, opts);
    } catch (e) {
      mediaRecorder = new MediaRecorder(micStream);
    }

    mediaRecorder.ondataavailable = function(ev) {
      if (ev.data && ev.data.size > 0) recChunks.push(ev.data);
    };
    mediaRecorder.onstop = function() {
      if (!callActive || myGen !== sessionGeneration) return;
      const finalMime = (mediaRecorder && mediaRecorder.mimeType) || mime || "audio/webm";
      const blob = new Blob(recChunks, { type: finalMime });
      recChunks = [];
      if (!speechDetected || !blob || blob.size < 450) {
        startAutoVadListening(myGen);
        return;
      }
      const reader = new FileReader();
      reader.onloadend = function() {
        if (!callActive || myGen !== sessionGeneration) return;
        const resStr = String(reader.result || "");
        const b64 = resStr.indexOf(",") >= 0 ? resStr.split(",")[1] : resStr;
        if (b64) {
          processVoiceTurn(b64, finalMime, myGen);
        } else {
          startAutoVadListening(myGen);
        }
      };
      reader.readAsDataURL(blob);
    };

    speechDetected = false;
    speechStartTs = 0;
    lastLoudTs = 0;
    turnStartTs = Date.now();
    try { mediaRecorder.start(250); } catch (e) { mediaRecorder.start(); }

    const timeData = micAnalyser ? new Uint8Array(micAnalyser.fftSize) : null;
    function vadTick() {
      if (!callActive || myGen !== sessionGeneration || currentState !== "listening") return;
      const now = Date.now();
      let rms = 0;
      if (micAnalyser && timeData) {
        micAnalyser.getByteTimeDomainData(timeData);
        let sq = 0;
        for (let i = 0; i < timeData.length; i++) {
          const v = (timeData[i] - 128) / 128;
          sq += v * v;
        }
        rms = Math.sqrt(sq / timeData.length);
      }
      els.eqBars.forEach(function(bar, idx) {
        const w = 0.65 + 0.35 * Math.sin(now * 0.015 + idx);
        bar.style.height = Math.round(4 + Math.min(18, rms * 110 * w)) + "px";
      });

      if (rms > SPEECH_THRESHOLD) {
        if (!speechDetected) {
          speechDetected = true;
          speechStartTs = now;
        }
        lastLoudTs = now;
      }
      const spokeEnough = speechDetected && (now - speechStartTs >= MIN_SPEECH_MS);
      const silenceDone = spokeEnough && (now - lastLoudTs >= SILENCE_MS);
      const hitMax = speechDetected && (now - turnStartTs >= MAX_TURN_MS);

      if (silenceDone || hitMax) {
        if (mediaRecorder && mediaRecorder.state === "recording") {
          try { mediaRecorder.stop(); } catch (e) {}
        }
        return;
      }
      vadRafId = requestAnimationFrame(vadTick);
    }
    vadRafId = requestAnimationFrame(vadTick);
  }

  function playSingleAudioClip(b64, mime, fallbackText, myGen) {
    return new Promise(function(resolve) {
      if (!callActive || myGen !== sessionGeneration) return resolve();
      if (muted) return resolve();
      if (!b64) {
        if (window.speechSynthesis && fallbackText) {
          try {
            const u = new SpeechSynthesisUtterance(fallbackText);
            u.lang = "km-KH";
            const visSeq = ["smile", "aa", "ee", "oo"];
            let idx = 0;
            u.onstart = function() {
              fallbackMouthTimer = setInterval(function() { setViseme(visSeq[(idx++) % visSeq.length]); }, 125);
            };
            u.onend = function() { stopVisualLoops(); resolve(); };
            u.onerror = function() { stopVisualLoops(); resolve(); };
            window.speechSynthesis.speak(u);
            return;
          } catch (e) {}
        }
        return resolve();
      }
      ensureAudioUnlocked();
      try {
        const bin = atob(b64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const blob = new Blob([bytes], { type: mime || "audio/wav" });
        if (currentObjectUrl) URL.revokeObjectURL(currentObjectUrl);
        currentObjectUrl = URL.createObjectURL(blob);
        els.audio.src = currentObjectUrl;
        els.audio.onplay = function() {
          if (ttsAnalyser) startMultiVisemeLipSync(ttsAnalyser);
        };
        els.audio.onended = function() { stopVisualLoops(); resolve(); };
        els.audio.onerror = function() { stopVisualLoops(); resolve(); };
        const p = els.audio.play();
        if (p && p.catch) p.catch(function() { stopVisualLoops(); resolve(); });
      } catch (e) {
        stopVisualLoops();
        resolve();
      }
    });
  }

  async function fetchSentenceTts(sentence, myGen, signal) {
    if (!callActive || myGen !== sessionGeneration || muted) return null;
    try {
      const resp = await fetch("/api/live/tts", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ text: sentence, gender: gender, voice: selectedVoice }),
        signal: signal
      });
      const data = await resp.json().catch(function() { return null; });
      if (resp.ok && data && data.ok) return data;
    } catch (e) {}
    return null;
  }

  async function playSentencePipeline(sentences, emotion, myGen, signal) {
    if (!callActive || myGen !== sessionGeneration) return;
    setState("speaking", "🗣️ កំពុងនិយាយ...");
    setEmotion(emotion || "explaining");

    const list = (Array.isArray(sentences) && sentences.length) ? sentences : [];
    const prefetched = list.map(function(sent) {
      return fetchSentenceTts(sent, myGen, signal);
    });

    for (let i = 0; i < list.length; i++) {
      if (!callActive || myGen !== sessionGeneration) return;
      const sentText = list[i];
      setSubtitle(sentText, false);
      const ttsData = await prefetched[i];
      if (!callActive || myGen !== sessionGeneration) return;
      await playSingleAudioClip(
        ttsData ? ttsData.audio_base64 : null,
        ttsData ? ttsData.audio_mime : null,
        sentText,
        myGen
      );
    }
  }

  async function processVoiceTurn(audioB64, audioMime, myGen) {
    if (!callActive || myGen !== sessionGeneration) return;
    setState("thinking", "💭 កំពុងគិត...");
    setEmotion("thinking");

    if (activeFetchCtrl) { try { activeFetchCtrl.abort(); } catch (e) {} }
    activeFetchCtrl = new AbortController();

    try {
      const resp = await fetch("/api/live/reply", {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({
          gender: gender,
          voice: selectedVoice,
          audio_base64: audioB64,
          audio_mime: audioMime,
          history: history.slice(-6)
        }),
        signal: activeFetchCtrl.signal
      });
      const data = await resp.json().catch(function() { return { ok: false, error: "Invalid JSON" }; });
      if (!callActive || myGen !== sessionGeneration) return;
      if (!resp.ok || !data.ok) {
        setSubtitle("⚠️ " + (data.error || ("HTTP " + resp.status)), false);
        pushHistoryItem("sys", "⚠️ " + (data.error || ("HTTP " + resp.status)));
        window.setTimeout(function() { startAutoVadListening(myGen); }, 900);
        return;
      }

      if (data.user_transcript) {
        pushHistoryItem("user", "🎙️ " + data.user_transcript);
        history.push({ role: "user", text: data.user_transcript });
      }
      if (data.reply_text) {
        pushHistoryItem("ai", data.reply_text);
        history.push({ role: "model", text: data.reply_text });
      }
      if (history.length > 12) history = history.slice(-12);

      const sents = (Array.isArray(data.sentences) && data.sentences.length) ? data.sentences : [data.reply_text];
      await playSentencePipeline(sents, data.emotion, myGen, activeFetchCtrl.signal);
      if (callActive && myGen === sessionGeneration) {
        startAutoVadListening(myGen);
      }
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (callActive && myGen === sessionGeneration) {
        setSubtitle("⚠️ ដាច់ការតភ្ជាប់ — កំពុងស្ដាប់ម្ដងទៀត...", true);
        window.setTimeout(function() { startAutoVadListening(myGen); }, 1000);
      }
    }
  }

  async function startLiveCall() {
    ensureAudioUnlocked();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setSubtitle("⚠️ ឧបករណ៍នេះមិនគាំទ្រ Microphone ទេ។", false);
      return;
    }
    try {
      micStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }
      });
    } catch (err) {
      setSubtitle("⚠️ សូមផ្ដល់សិទ្ធិ Microphone ក្នុង Telegram / Browser ជាមុនសិន។", false);
      return;
    }

    if (audioCtx) {
      try {
        micSourceNode = audioCtx.createMediaStreamSource(micStream);
        micAnalyser = audioCtx.createAnalyser();
        micAnalyser.fftSize = 256;
        micSourceNode.connect(micAnalyser);
      } catch (e) {}
    }

    callActive = true;
    sessionGeneration++;
    els.btnCall.classList.add("active-call");
    els.btnCall.textContent = "🔴 បញ្ចប់ការហៅ";
    setSubtitle("និយាយមកកាន់ AI ផ្ទាល់បានឥឡូវនេះ...", true);
    startAutoVadListening(sessionGeneration);
  }

  function endLiveCall() {
    callActive = false;
    sessionGeneration++;
    if (activeFetchCtrl) { try { activeFetchCtrl.abort(); } catch (e) {} activeFetchCtrl = null; }
    stopVadLoop();
    stopPlaybackOnly();
    if (micStream) {
      micStream.getTracks().forEach(function(t) { try { t.stop(); } catch (e) {} });
      micStream = null;
    }
    micSourceNode = null;
    micAnalyser = null;
    els.btnCall.classList.remove("active-call");
    els.btnCall.textContent = "📞 ចាប់ផ្ដើមនិយាយផ្ទាល់";
    setState("idle", "✨ រួចរាល់");
    setEmotion("calm");
    setSubtitle("ចុចប៊ូតុងខាងក្រោមដើម្បីចាប់ផ្ដើមនិយាយផ្ទាល់", true);
  }

  function switchGender(newGender) {
    if (gender === newGender) return;
    ensureAudioUnlocked();
    gender = newGender;
    localStorage.setItem("live_avatar_gender", gender);
    selectedVoice = localStorage.getItem("live_avatar_voice_" + gender) || VOICES_BY_GENDER[gender][0];
    // Reset conversation history immediately so old male/female pronouns NEVER leak!
    history = [];
    renderAvatarVisual();
    pushHistoryItem("sys", gender === "male" ? "🔄 ប្ដូរទៅ AI ប្រុស (សម្អាតប្រវត្តិ)" : "🔄 ប្ដូរទៅ AI ស្រី (សម្អាតប្រវត្តិ)");
    if (callActive && currentState === "speaking") {
      sessionGeneration++;
      if (activeFetchCtrl) { try { activeFetchCtrl.abort(); } catch (e) {} }
      stopPlaybackOnly();
      startAutoVadListening(sessionGeneration);
    }
  }

  function handlePhotoUpload(file) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = function(ev) {
      const img = new Image();
      img.onload = function() {
        const size = 512;
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        const side = Math.min(img.width, img.height);
        const sx = Math.floor((img.width - side) / 2);
        const sy = Math.floor((img.height - side) / 2);
        ctx.drawImage(img, sx, sy, side, side, 0, 0, size, size);
        let quality = 0.82;
        let outUrl = canvas.toDataURL("image/jpeg", quality);
        while (outUrl.length > 240000 && quality > 0.45) {
          quality -= 0.1;
          outUrl = canvas.toDataURL("image/jpeg", quality);
        }
        try {
          localStorage.setItem(CUSTOM_KEYS[gender], outUrl);
          renderAvatarVisual();
        } catch (e) {
          setSubtitle("⚠️ មិនអាចរក្សាទុករូបបានទេ (Storage ពេញ)។", false);
        }
      };
      img.src = String(ev.target.result || "");
    };
    reader.readAsDataURL(file);
  }

  els.btnMale.addEventListener("click", function() { switchGender("male"); });
  els.btnFemale.addEventListener("click", function() { switchGender("female"); });
  els.btnMute.addEventListener("click", function() {
    muted = !muted;
    els.btnMute.textContent = muted ? "🔇" : "🔊";
    if (muted) stopPlaybackOnly();
  });
  els.btnHistory.addEventListener("click", function() {
    els.drawer.classList.add("open");
    els.drawer.setAttribute("aria-hidden", "false");
  });
  els.btnCloseDrawer.addEventListener("click", function() {
    els.drawer.classList.remove("open");
    els.drawer.setAttribute("aria-hidden", "true");
  });
  els.btnUpload.addEventListener("click", function() {
    els.photoInput.value = "";
    els.photoInput.click();
  });
  els.photoInput.addEventListener("change", function(ev) {
    const f = ev.target.files && ev.target.files[0];
    if (f) handlePhotoUpload(f);
  });
  els.btnResetPhoto.addEventListener("click", function() {
    localStorage.removeItem(CUSTOM_KEYS[gender]);
    renderAvatarVisual();
  });
  els.btnCall.addEventListener("click", function() {
    if (callActive) endLiveCall();
    else startLiveCall();
  });
  // Tap-to-Interrupt: tapping Avatar while AI speaks cuts audio & immediately listens again!
  els.avatarWrap.addEventListener("click", function() {
    if (callActive && (currentState === "speaking" || currentState === "thinking")) {
      sessionGeneration++;
      if (activeFetchCtrl) { try { activeFetchCtrl.abort(); } catch (e) {} }
      stopPlaybackOnly();
      startAutoVadListening(sessionGeneration);
    }
  });

  renderAvatarVisual();
  scheduleBlink();
})();
</script>
</body>
</html>
"""

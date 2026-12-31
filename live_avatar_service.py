"""
live_avatar_service.py - Live AI Avatar (Telegram Mini App + Multimodal Voice & Khmer Neural TTS)
=================================================================================================
Standalone, fast-cold-start module for the daily Vercel Telegram Bot (`C:\\Users\\PC\\DARA`).
Follows AGENTS.md strictly:
- Pure Python stdlib at top-level; lazy imports of `gemini_key_manager`, `http_client`,
  `model_config`, `access_control`, and `edge_tts` inside request handlers.
- Strict Telegram WebApp `initData` HMAC-SHA256 verification on `POST /api/live/chat`
  (allows local dev bypass ONLY when `LIVE_DEV_BYPASS=true` on localhost).
- Audio upload safety: max 2.5 MB decoded bytes (`413`) & strict MIME allowlist (`400`).
- Fast Gemini Live Spoken responses (`gemini-2.5-flash` with `thinkingBudget: 0`, multi-key
  rotation + 403/429 skip, NEVER sending `thinkingConfig` to `*-lite` models).
- Free Khmer Neural TTS via `edge-tts`:
    * `male`   -> `km-KH-PisethNeural`
    * `female` -> `km-KH-SreymomNeural`
  Graceful fallback (`ok: true, audio_base64: null`) on TTS timeout/error.
- Self-contained Telegram Mini App (`GET /live?mode=avatar` / `GET /live-avatar`) with:
    * Male/Female segmented toggle + persistent localStorage selection
    * 2 animated 2D SVG Avatars (blinking, idle breathing, 60fps 4-stage Web Audio Lip-Sync)
    * Custom per-gender Photo Upload (`512x512` canvas crop/resize `<= 180KB`, breathing/halo)
    * Mobile iOS/Android `AudioContext` unlock on first user gesture
    * Voice `MediaRecorder` (auto-stop 20s) + Text input + XSS-safe `textContent` subtitles
"""

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import html as _html
import json
import os
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Auto-Discovery Metadata (`help_registry.py`) & Constants
# ---------------------------------------------------------------------------

BOT_CAPABILITIES = [
    {
        "category": "ai",
        "command": "/avatar",
        "aliases": [],
        "short_desc": "បើកផ្ទាំង Live AI Avatar (ប្រុស/ស្រី + Upload រូប + សំឡេងខ្មែរ)",
        "usage": "/live ឬ /avatar",
        "example": "/live",
        "menu_visible": False,
        "priority": 22,
    },
]

MAX_AUDIO_BYTES = int(2.5 * 1024 * 1024)  # 2.5 MB
MAX_HISTORY_TURNS = 6
TTS_TIMEOUT_SEC = 7.5

ALLOWED_AUDIO_MIMES = frozenset({
    "audio/webm",
    "audio/mp4",
    "audio/ogg",
    "audio/wav",
    "audio/mpeg",
})

KHMER_NEURAL_VOICES: Dict[str, str] = {
    "male": "km-KH-PisethNeural",
    "female": "km-KH-SreymomNeural",
}

LIVE_AVATAR_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-3-flash-preview",
)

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


# ---------------------------------------------------------------------------
# WebApp HTTPS Base URL Resolution & Bot Command / Natural Trigger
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
            # Telegram WebApp strictly requires HTTPS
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
    for trig in _NATURAL_LIVE_TRIGGERS:
        if trig in low:
            return True
    return False


def dispatch_live_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
) -> bool:
    """
    Handles `/live` (and natural triggers `live chat`, `និយាយផ្ទាល់`, `បើក avatar`):
    Sends an HTML message with a `web_app` inline keyboard button (`🎙️ បើក Live AI Avatar`)
    opening `{base_url}/live?mode=avatar` (+ optional signed access parameters), plus a secondary
    button to open the direct Gemini Live Voice mode (`/live?v=live130`).
    If no `https://` base URL can be detected, sends a clear Khmer configuration hint without crashing.
    """
    base_url = resolve_webapp_base_url()
    if not base_url:
        msg = (
            "⚠️ <b>មិនទាន់កំណត់តំណ HTTPS សម្រាប់ Live AI Avatar ទេ</b>\n\n"
            "Telegram Mini App តម្រូវឱ្យមានតំណ <code>https://</code> ដាច់ខាត។ "
            "សូមបន្ថែម Environment Variable <code>WEBAPP_BASE_URL</code> "
            "(ឧ. <code>https://your-app.vercel.app</code>) នៅក្នុង Vercel Settings រួច Redeploy!"
        )
        bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")
        return True

    avatar_url = f"{base_url}/live?mode=avatar"
    voice_url = f"{base_url}/live?v=live130"
    try:
        import access_control as _ac_live
        sig_params = _ac_live.sign_live_access_params(chat_id)
        if sig_params:
            qs_sig = f"&u={sig_params['u']}&exp={sig_params['exp']}&sig={sig_params['sig']}"
            avatar_url += qs_sig
            voice_url += qs_sig
    except Exception:
        pass

    reply_markup = {
        "inline_keyboard": [
            [{"text": "🎙️ បើក Live AI Avatar", "web_app": {"url": avatar_url}}],
            [{"text": "⚡ Gemini Live Voice (Direct)", "web_app": {"url": voice_url}}],
        ]
    }
    msg_text = (
        "🎭 <b>Live AI Avatar • សន្ទនាផ្ទាល់ដោយសំឡេងខ្មែរពិត</b>\n\n"
        "✨ <b>មុខងារពិសេស៖</b>\n"
        "• 👨👩 <b>រើសភេទ AI ប្រុស/ស្រី៖</b> Piseth (សំឡេងប្រុស) ឬ Sreymom (សំឡេងស្រី)\n"
        "• 🖼️ <b>Upload ប្ដូររូប AI ខ្លួនឯង៖</b> រក្សាទុករូបដាច់ដោយឡែកសម្រាប់ប្រុស និងស្រី\n"
        "• 🗣️ <b>និយាយ ឬវាយអក្សរឆ្លងឆ្លើយ៖</b> ឮសំឡេងខ្មែរ Neural ពិត ព្រមទាំងឃើញ Avatar កម្រើកមាត់តាមចង្វាក់សំឡេង\n\n"
        "👇 <i>ចុចប៊ូតុងខាងក្រោមដើម្បីបើកផ្ទាំង Live AI Avatar៖</i>"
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
    """Returns True ONLY when the HTTP Host header (and remote host if given) is strictly localhost."""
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
    Authorizes `POST /api/live/chat`:
    - Allows local dev bypass ONLY when `LIVE_DEV_BYPASS=true` AND request is strictly on localhost.
    - Otherwise strictly verifies `X-Telegram-Init-Data` HMAC-SHA256 (`401` if missing/tampered/expired).
    - Also enforces `access_control` owner/approved lock when `BOT_ACCESS_LOCK_ENABLED=true` & owner configured (`403`).
    Returns `(allowed, http_status, user_id, reason)`.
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
# Request Parsing (JSON & multipart/form-data) + Audio Validation
# ---------------------------------------------------------------------------

def normalize_audio_mime(raw_mime: str) -> str:
    """Strips codec parameters (e.g. `audio/webm;codecs=opus` -> `audio/webm`) and normalizes aliases."""
    base = (raw_mime or "").split(";", 1)[0].strip().lower()
    if base in ("audio/x-wav", "audio/wave"):
        return "audio/wav"
    if base in ("audio/mp3",):
        return "audio/mpeg"
    if base in ("audio/m4a", "audio/x-m4a", "audio/aac"):
        return "audio/mp4"
    return base


def _parse_multipart_body(content_type: str, raw_body: bytes) -> Dict[str, Any]:
    """Stdlib-only multipart/form-data parser (no deprecated `cgi`, zero heavy deps)."""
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


# ---------------------------------------------------------------------------
# Spoken Text Cleaning, Gemini Fast Live Call & Khmer Neural TTS (`edge-tts`)
# ---------------------------------------------------------------------------

def strip_markdown_for_speech(text: str) -> str:
    """Removes Markdown formatting (`**`, `#`, `*`, code blocks, links) for clean spoken Khmer."""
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
    """Strips Markdown, emojis, and non-spoken symbols before sending text to `edge-tts`."""
    s = strip_markdown_for_speech(text)
    s = _EMOJI_STRIP_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:900]


def select_khmer_voice(gender: str) -> Tuple[str, str]:
    g = (gender or "female").strip().lower()
    if g not in ("male", "female"):
        g = "female"
    return g, KHMER_NEURAL_VOICES[g]


def _build_live_avatar_system_prompt(gender: str, has_audio: bool) -> str:
    if gender == "male":
        persona = (
            "អ្នកជាជំនួយការ AI ភេទប្រុសឈ្មោះ «ពិសិដ្ឋ (Piseth)» ដែលរួសរាយ សុភាព និងឆ្លាតវៃ។ "
            "ប្រើសំនួននិយាយសុភាពបែបប្រុសខ្មែរធម្មជាតិ (ឧ. «បាទ», «ខ្ញុំបាទ»)។"
        )
    else:
        persona = (
            "អ្នកជាជំនួយការ AI ភេទស្រីឈ្មោះ «ស្រីមុំ (Sreymom)» ដែលរួសរាយ សុភាព និងឆ្លាតវៃ។ "
            "ប្រើសំនួននិយាយសុភាពបែបស្រីខ្មែរធម្មជាតិ (ឧ. «ចាស», «នាងខ្ញុំ»)។"
        )

    base = (
        f"{persona}\n"
        "ច្បាប់សន្ទនាសំឡេងផ្ទាល់ (Live Spoken Rules)៖\n"
        "1. ឆ្លើយជាភាសាខ្មែរធម្មជាតិ ខ្លី ច្បាស់ និងងាយស្ដាប់ (ត្រឹម ១ ទៅ ៣ ប្រយោគខ្លីៗ លើកលែងតែអ្នកប្រើសុំលម្អិត)។\n"
        "2. ហាមដាច់ខាតប្រើ Markdown ដូច **, *, #, `, ```, bullet points, ឬ code blocks ព្រោះអត្ថបទនឹងត្រូវអានជាសំឡេងផ្ទាល់។\n"
        "3. ប្រើតែអក្សរខ្មែរ Unicode សុទ្ធ (ហាមលាយអក្សរថៃ ឡាវ ឬភូមា)។\n"
        "4. បើអ្នកប្រើនិយាយភាសាអង់គ្លេសសុទ្ធ អាចឆ្លើយលាយខ្មែរ ឬភាសាដែលគេសួរបានយ៉ាងធម្មជាតិ។"
    )
    if has_audio:
        base += (
            "\n\nដោយសារអ្នកប្រើផ្ញើសំឡេងផ្ទាល់ សូមស្ដាប់សំឡេងឱ្យច្បាស់ ហើយឆ្លើយតាមទម្រង់នេះគត់ (គ្មាន Markdown)៖\n"
            "[[USER]]\n<ពាក្យខ្លីៗដែលអ្នកប្រើបាននិយាយ>\n"
            "[[REPLY]]\n<ចម្លើយនិយាយ ១–៣ ប្រយោគខ្លីៗ ធម្មជាតិ>"
        )
    return base


def _parse_audio_turn_output(raw_text: str) -> Tuple[str, str]:
    txt = str(raw_text or "").strip()
    if "[[REPLY]]" in txt:
        before, after = txt.split("[[REPLY]]", 1)
        user_tr = before.replace("[[USER]]", "").strip()
        reply = after.strip()
        return strip_markdown_for_speech(user_tr), strip_markdown_for_speech(reply)
    return "", strip_markdown_for_speech(txt)


def _call_gemini_live_avatar(
    gender: str,
    text: str = "",
    audio_b64: str = "",
    audio_mime: str = "",
    history: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bool, str, str, str]:
    """
    Calls fast Gemini models (`gemini-2.5-flash` with `thinkingBudget: 0` first) using
    shared `gemini_key_manager` multi-key rotation & 403/429 skip.
    NEVER sends `thinkingConfig` to `*-lite` or `gemini-2.0-*` models!
    Returns `(ok, user_transcript, reply_text, error_code)`.
    """
    import gemini_key_manager as _gkm
    import http_client as _hc
    import model_config as _mc

    keys = _gkm.get_ordered_keys()
    if not keys:
        return False, "", "", "NoGeminiKey"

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
        prompt_hint = text.strip() if text else "សូមស្ដាប់សំឡេងនេះ រួចស្រង់ [[USER]] និងឆ្លើយតប [[REPLY]] ជាភាសាខ្មែរខ្លីៗធម្មជាតិ។"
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
            "maxOutputTokens": 450,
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
                    parts = [
                        str(p["text"])
                        for c in (data.get("candidates") or [])
                        for p in ((c.get("content") or {}).get("parts") or [])
                        if isinstance(p, dict) and p.get("text") and not p.get("thought")
                    ]
                    raw_out = "\n".join(parts).strip()
                    if raw_out:
                        if has_audio:
                            user_tr, reply_txt = _parse_audio_turn_output(raw_out)
                            return True, user_tr, reply_txt or strip_markdown_for_speech(raw_out), ""
                        return True, text.strip(), strip_markdown_for_speech(raw_out), ""
                    last_err = f"{model}:EmptyText"
                except Exception as exc:
                    last_err = f"{model}:{type(exc).__name__}"
                    continue

    return False, "", "", last_err


def synthesize_khmer_edge_tts(
    text: str,
    voice: str,
    timeout_sec: float = TTS_TIMEOUT_SEC,
) -> Optional[str]:
    """
    Synthesizes clean Khmer speech to MP3 base64 via `edge-tts` within `timeout_sec <= 8s`.
    Returns base64 MP3 string on success, or `None` on timeout/failure (graceful fallback!).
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
        print(f"[LiveAvatar TTS Fallback] voice={voice} err={type(exc).__name__}")
        return None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


# ---------------------------------------------------------------------------
# Main API Handler (`POST /api/live/chat`)
# ---------------------------------------------------------------------------

def handle_live_avatar_chat(
    headers: Any,
    raw_body: bytes,
    content_type: str = "application/json",
    remote_host: str = "",
    bot_token: Optional[str] = None,
    llm_fn: Optional[Any] = None,
    tts_fn: Optional[Any] = None,
) -> Tuple[int, Dict[str, Any]]:
    """
    Handles `POST /api/live/chat`:
    1) Strict `initData` HMAC-SHA256 verification (`401`/`403` on missing/tampered/unapproved).
    2) Parses JSON or multipart payload (`gender`, `text`, `audio_base64`/`audio_mime`, `history`).
    3) Enforces audio size `<= 2.5MB` (`413`) and MIME allowlist (`400`).
    4) Generates fast spoken Khmer reply via Gemini and Khmer Neural MP3 via `edge-tts`
       (graceful fallback `audio_base64: None` if TTS fails/times out).
    """
    ok_auth, auth_status, _uid, auth_reason = authorize_live_chat_request(
        headers,
        remote_host=remote_host,
        bot_token=bot_token,
    )
    if not ok_auth:
        return auth_status, {
            "ok": False,
            "error": "Unauthorized Telegram WebApp session",
            "reason": auth_reason,
        }

    req = parse_live_chat_payload(content_type, raw_body)
    gender, voice_used = select_khmer_voice(str(req.get("gender") or "female"))
    text_in = str(req.get("text") or "").strip()
    history_raw = req.get("history")
    history = history_raw if isinstance(history_raw, list) else []

    audio_b64 = ""
    audio_mime = ""

    raw_audio_bytes = req.get("audio_bytes")
    raw_audio_b64 = str(req.get("audio_base64") or "").strip()
    if raw_audio_bytes is not None:
        if len(raw_audio_bytes) > MAX_AUDIO_BYTES:
            return 413, {"ok": False, "error": "Audio exceeds 2.5MB limit"}
        norm_mime = normalize_audio_mime(str(req.get("audio_mime") or ""))
        if norm_mime not in ALLOWED_AUDIO_MIMES:
            return 400, {"ok": False, "error": f"Unsupported audio MIME type: {norm_mime or 'empty'}"}
        audio_b64 = base64.b64encode(raw_audio_bytes).decode("ascii")
        audio_mime = norm_mime
    elif raw_audio_b64:
        # Strip optional data URL prefix
        if raw_audio_b64.startswith("data:") and "," in raw_audio_b64:
            head_mime, raw_audio_b64 = raw_audio_b64.split(",", 1)
            if not req.get("audio_mime"):
                req["audio_mime"] = head_mime[5:].split(";", 1)[0]
        # Quick encoded length pre-check before decoding
        if len(raw_audio_b64) > int(MAX_AUDIO_BYTES * 1.45):
            return 413, {"ok": False, "error": "Audio exceeds 2.5MB limit"}
        try:
            decoded = base64.b64decode(raw_audio_b64, validate=False)
        except Exception:
            return 400, {"ok": False, "error": "Invalid audio_base64 payload"}
        if len(decoded) > MAX_AUDIO_BYTES:
            return 413, {"ok": False, "error": "Audio exceeds 2.5MB limit"}
        norm_mime = normalize_audio_mime(str(req.get("audio_mime") or ""))
        if norm_mime not in ALLOWED_AUDIO_MIMES:
            return 400, {"ok": False, "error": f"Unsupported audio MIME type: {norm_mime or 'empty'}"}
        audio_b64 = base64.b64encode(decoded).decode("ascii")
        audio_mime = norm_mime

    if not text_in and not audio_b64:
        return 400, {"ok": False, "error": "Missing text or audio_base64"}

    llm_caller = llm_fn or _call_gemini_live_avatar
    ok_ai, user_transcript, reply_text, ai_err = llm_caller(
        gender=gender,
        text=text_in,
        audio_b64=audio_b64,
        audio_mime=audio_mime,
        history=history,
    )
    if not ok_ai or not reply_text:
        return 503, {
            "ok": False,
            "error": "សេវា AI កំពុងមមាញឹកបណ្ដោះអាសន្ន សូមសាកម្ដងទៀត។",
            "detail": str(ai_err or "ai_error")[:80],
        }

    clean_reply = strip_markdown_for_speech(reply_text)
    tts_input = clean_text_for_tts(clean_reply)
    tts_caller = tts_fn or synthesize_khmer_edge_tts
    mp3_b64: Optional[str] = None
    try:
        mp3_b64 = tts_caller(tts_input, voice_used)
    except Exception as tts_exc:
        print(f"[LiveAvatar TTS Exception] {type(tts_exc).__name__}")
        mp3_b64 = None

    return 200, {
        "ok": True,
        "user_transcript": strip_markdown_for_speech(user_transcript or text_in),
        "reply_text": clean_reply,
        "audio_base64": mp3_b64 if mp3_b64 else None,
        "audio_mime": "audio/mpeg" if mp3_b64 else None,
        "voice_used": voice_used,
    }


# ---------------------------------------------------------------------------
# Self-Contained Telegram Mini App HTML (`GET /live?mode=avatar` & `/live-avatar`)
# ---------------------------------------------------------------------------

def get_live_avatar_html() -> str:
    """
    Returns self-contained Telegram Mini App HTML/CSS/JS for Live AI Avatar:
    - Khmer Google Fonts (`Noto Sans Khmer` + `Battambang`)
    - Telegram WebApp SDK (`ready()`, `expand()`, `X-Telegram-Init-Data`)
    - Mobile/iOS AudioContext unlock on first user gesture
    - Gender segmented switch (`👨 ប្រុស (Piseth)` | `👩 ស្រី (Sreymom)`)
    - 2 Built-in Animated 2D SVG Avatars (natural blink + idle breathing + 60fps 4-stage Lip-Sync)
    - Per-gender Custom Photo Upload (`512x512` JPEG/WebP `<= 180KB` in `localStorage`) + Reset
    - Voice `MediaRecorder` (`audio/webm;codecs=opus -> audio/webm -> audio/mp4`, auto-stop 20s)
    - Text input, Stop Speaking button, Mute toggle, and XSS-safe `textContent` subtitles
    """
    return r"""<!DOCTYPE html>
<html lang="km">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>Live AI Avatar</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Battambang:wght@400;700&family=Noto+Sans+Khmer:wght@400;500;600;700&display=swap" rel="stylesheet">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  :root {
    --bg1: #161133;
    --bg2: #080b18;
    --accent: #ec4899;
    --accent2: #a855f7;
    --glow: rgba(236, 72, 153, 0.42);
    --surface: rgba(255, 255, 255, 0.08);
    --border: rgba(255, 255, 255, 0.14);
    --text: #f8fafc;
    --muted: #94a3b8;
  }
  body[data-gender="male"] {
    --bg1: #0e1f3d;
    --bg2: #060b16;
    --accent: #38bdf8;
    --accent2: #6366f1;
    --glow: rgba(56, 189, 248, 0.45);
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body, button, input {
    font-family: "Noto Sans Khmer", "Battambang", "Khmer OS Battambang", sans-serif;
    letter-spacing: 0;
  }
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden;
    background: radial-gradient(circle at 50% 24%, var(--bg1) 0%, var(--bg2) 66%, #03050c 100%);
    color: var(--text);
    transition: background 0.35s ease;
  }
  .shell {
    display: flex; flex-direction: column; height: 100dvh; max-width: 520px; margin: 0 auto;
    padding: max(12px, env(safe-area-inset-top)) 14px max(12px, env(safe-area-inset-bottom));
    gap: 10px;
  }
  .top-row {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: nowrap;
  }
  .gender-switch {
    display: grid; grid-template-columns: 1fr 1fr; flex: 1;
    background: var(--surface); border: 1px solid var(--border); border-radius: 999px; padding: 3px;
  }
  .g-btn {
    border: 0; background: transparent; color: var(--muted); border-radius: 999px;
    padding: 7px 10px; font-size: 13px; font-weight: 600; cursor: pointer; transition: all 0.2s ease;
    white-space: nowrap;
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

  .avatar-stage {
    position: relative; display: flex; flex-direction: column; align-items: center; justify-content: center;
    padding: 8px 0 4px; gap: 8px; flex-shrink: 0;
  }
  .avatar-frame-wrap {
    position: relative; width: 196px; height: 196px; display: flex; align-items: center; justify-content: center;
  }
  .halo-ring {
    position: absolute; inset: -10px; border-radius: 50%;
    background: conic-gradient(from 0deg, var(--accent), var(--accent2), transparent, var(--accent));
    opacity: 0.28; filter: blur(12px); transition: opacity 0.2s ease, transform 0.08s linear;
  }
  .avatar-stage[data-state="speaking"] .halo-ring {
    opacity: 0.85; animation: spinHalo 3.2s linear infinite;
  }
  .avatar-stage[data-state="listening"] .halo-ring {
    opacity: 0.72; animation: pulseHalo 1.1s ease-in-out infinite;
  }
  .avatar-stage[data-state="thinking"] .halo-ring {
    opacity: 0.65; animation: spinHalo 1.8s linear infinite;
  }
  @keyframes spinHalo { to { transform: rotate(360deg); } }
  @keyframes pulseHalo { 0%, 100% { transform: scale(0.96); } 50% { transform: scale(1.06); } }

  .avatar-circle {
    position: relative; width: 176px; height: 176px; border-radius: 50%; overflow: hidden;
    border: 2.5px solid rgba(255,255,255,0.22);
    background: radial-gradient(circle at 50% 30%, rgba(255,255,255,0.14), rgba(15,23,42,0.88));
    box-shadow: 0 10px 32px rgba(0,0,0,0.45), 0 0 26px var(--glow);
    display: flex; align-items: center; justify-content: center;
    animation: idleBreathe 3.8s ease-in-out infinite;
    transition: transform 0.07s linear, border-color 0.25s ease;
  }
  .avatar-stage[data-state="speaking"] .avatar-circle {
    border-color: var(--accent);
    animation: none;
  }
  @keyframes idleBreathe {
    0%, 100% { transform: translateY(0px) scale(1); }
    50% { transform: translateY(-3px) scale(1.015); }
  }
  .avatar-svg { width: 100%; height: 100%; display: block; }
  .custom-photo {
    width: 100%; height: 100%; object-fit: cover; display: none; border-radius: 50%;
    transition: transform 0.07s linear;
  }
  .eq-overlay {
    position: absolute; bottom: 10px; left: 50%; transform: translateX(-50%);
    display: flex; align-items: flex-end; gap: 4px; height: 22px; padding: 3px 9px;
    border-radius: 999px; background: rgba(6, 10, 22, 0.72); border: 1px solid rgba(255,255,255,0.15);
    opacity: 0; transition: opacity 0.2s ease; pointer-events: none;
  }
  .avatar-stage[data-state="speaking"] .eq-overlay,
  .avatar-stage[data-state="listening"] .eq-overlay { opacity: 1; }
  .eq-bar {
    width: 4px; height: 4px; border-radius: 3px; background: var(--accent);
    transition: height 0.06s linear;
  }

  .avatar-tools {
    display: flex; align-items: center; justify-content: center; gap: 8px; flex-wrap: wrap;
  }
  .status-pill {
    font-size: 13px; font-weight: 600; padding: 4px 12px; border-radius: 999px;
    background: var(--surface); border: 1px solid var(--border); color: #e2e8f0;
  }
  .mini-pill-btn {
    font-size: 12px; font-weight: 500; padding: 5px 11px; border-radius: 999px;
    border: 1px solid var(--border); background: rgba(255,255,255,0.09); color: #f1f5f9; cursor: pointer;
  }
  .mini-pill-btn:active { transform: scale(0.95); }
  .mini-pill-btn.hidden { display: none; }

  .subtitle-box {
    flex: 1; min-height: 84px; overflow-y: auto; padding: 10px 12px; border-radius: 16px;
    background: rgba(15, 23, 42, 0.56); border: 1px solid var(--border);
    display: flex; flex-direction: column; gap: 8px;
  }
  .msg-row {
    max-width: 92%; padding: 8px 12px; border-radius: 14px; font-size: 14px; line-height: 1.65;
    word-break: break-word;
  }
  .msg-row.user {
    align-self: flex-end; background: rgba(56, 189, 248, 0.2); border: 1px solid rgba(56, 189, 248, 0.35);
    color: #e0f2fe;
  }
  .msg-row.ai {
    align-self: flex-start; background: rgba(255, 255, 255, 0.08); border: 1px solid rgba(255, 255, 255, 0.14);
    color: #f8fafc;
  }
  .msg-row.sys {
    align-self: center; background: transparent; color: var(--muted); font-size: 13px; text-align: center;
  }

  .controls-dock {
    display: flex; flex-direction: column; gap: 8px; flex-shrink: 0;
  }
  .voice-row {
    display: flex; align-items: center; justify-content: center; gap: 10px;
  }
  .mic-big-btn {
    flex: 1; padding: 12px 16px; border-radius: 999px; border: 0; cursor: pointer;
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    color: #fff; font-size: 15px; font-weight: 700; box-shadow: 0 6px 20px var(--glow);
    transition: transform 0.12s ease, opacity 0.2s ease;
  }
  .mic-big-btn:active { transform: scale(0.97); }
  .mic-big-btn.recording {
    background: linear-gradient(135deg, #ef4444, #f97316);
    box-shadow: 0 6px 22px rgba(239, 68, 68, 0.5);
  }
  .stop-btn {
    padding: 12px 14px; border-radius: 999px; border: 1px solid rgba(248, 113, 113, 0.45);
    background: rgba(239, 68, 68, 0.22); color: #fecaca; font-size: 13px; font-weight: 600;
    cursor: pointer; white-space: nowrap;
  }
  .stop-btn.hidden { display: none; }

  .text-row {
    display: flex; align-items: center; gap: 8px;
  }
  .text-input {
    flex: 1; padding: 10px 14px; border-radius: 999px; border: 1px solid var(--border);
    background: rgba(15, 23, 42, 0.72); color: var(--text); font-size: 14px; outline: none;
  }
  .text-input:focus { border-color: var(--accent); }
  .send-btn {
    padding: 10px 16px; border-radius: 999px; border: 1px solid var(--border);
    background: var(--surface); color: var(--text); font-size: 14px; font-weight: 600; cursor: pointer;
  }
  .send-btn:active { transform: scale(0.95); }
</style>
</head>
<body data-gender="female">
<div class="shell">
  <div class="top-row">
    <div class="gender-switch" role="tablist" aria-label="AI Gender">
      <button id="btn-male" class="g-btn" type="button" role="tab">👨 ប្រុស (Piseth)</button>
      <button id="btn-female" class="g-btn active" type="button" role="tab">👩 ស្រី (Sreymom)</button>
    </div>
    <button id="btn-mute" class="icon-btn" type="button" aria-label="Toggle Sound">🔊</button>
  </div>

  <div id="avatar-stage" class="avatar-stage" data-state="idle">
    <div class="avatar-frame-wrap">
      <div id="halo-ring" class="halo-ring"></div>
      <div id="avatar-circle" class="avatar-circle">
        <!-- Built-in 2D Animated Male SVG Avatar -->
        <svg id="svg-male" class="avatar-svg" viewBox="0 0 200 200" style="display:none;" aria-label="Male AI Avatar">
          <defs>
            <linearGradient id="mBg" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stop-color="#1e3a8a"/>
              <stop offset="100%" stop-color="#0f172a"/>
            </linearGradient>
            <linearGradient id="mShirt" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#38bdf8"/>
              <stop offset="100%" stop-color="#2563eb"/>
            </linearGradient>
          </defs>
          <rect width="200" height="200" fill="url(#mBg)"/>
          <path d="M40 200 C46 154 72 142 100 142 C128 142 154 154 160 200 Z" fill="url(#mShirt)"/>
          <rect x="86" y="122" width="28" height="28" rx="12" fill="#eab38f"/>
          <ellipse cx="100" cy="94" rx="42" ry="48" fill="#f3c19d"/>
          <path d="M56 84 C56 46 76 34 102 34 C128 34 146 48 144 84 C138 64 124 58 100 58 C78 58 64 64 56 84 Z" fill="#1e293b"/>
          <path d="M74 79 Q83 75 91 79" stroke="#1e293b" stroke-width="3" fill="none" stroke-linecap="round"/>
          <path d="M109 79 Q117 75 126 79" stroke="#1e293b" stroke-width="3" fill="none" stroke-linecap="round"/>
          <g class="eyes-open">
            <ellipse cx="83" cy="90" rx="5.5" ry="6" fill="#0f172a"/>
            <circle cx="85" cy="88" r="1.8" fill="#fff"/>
            <ellipse cx="117" cy="90" rx="5.5" ry="6" fill="#0f172a"/>
            <circle cx="119" cy="88" r="1.8" fill="#fff"/>
          </g>
          <g class="eyes-closed" style="display:none;">
            <path d="M76 90 Q83 94 90 90" stroke="#0f172a" stroke-width="2.8" fill="none" stroke-linecap="round"/>
            <path d="M110 90 Q117 94 124 90" stroke="#0f172a" stroke-width="2.8" fill="none" stroke-linecap="round"/>
          </g>
          <path d="M97 96 Q100 105 103 103" stroke="#d49a74" stroke-width="2.2" fill="none" stroke-linecap="round"/>
          <g class="mouth-group">
            <path class="m-closed" d="M88 117 Q100 123 112 117" stroke="#7c2d12" stroke-width="3" fill="none" stroke-linecap="round"/>
            <ellipse class="m-small" cx="100" cy="118" rx="8" ry="3.8" fill="#7c2d12" style="display:none;"/>
            <ellipse class="m-medium" cx="100" cy="119" rx="11" ry="7.2" fill="#7c2d12" style="display:none;"/>
            <ellipse class="m-wide" cx="100" cy="120" rx="13" ry="11" fill="#7c2d12" style="display:none;"/>
          </g>
        </svg>

        <!-- Built-in 2D Animated Female SVG Avatar -->
        <svg id="svg-female" class="avatar-svg" viewBox="0 0 200 200" aria-label="Female AI Avatar">
          <defs>
            <linearGradient id="fBg" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stop-color="#581c87"/>
              <stop offset="100%" stop-color="#1e1b4b"/>
            </linearGradient>
            <linearGradient id="fDress" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#f472b6"/>
              <stop offset="100%" stop-color="#a855f7"/>
            </linearGradient>
          </defs>
          <rect width="200" height="200" fill="url(#fBg)"/>
          <path d="M46 96 C44 42 70 28 100 28 C130 28 156 42 154 96 L158 168 L42 168 Z" fill="#1f1633"/>
          <path d="M44 200 C50 156 74 144 100 144 C126 144 150 156 156 200 Z" fill="url(#fDress)"/>
          <rect x="88" y="122" width="24" height="26" rx="11" fill="#f5c6a5"/>
          <ellipse cx="100" cy="93" rx="40" ry="46" fill="#fbd2b4"/>
          <path d="M58 84 C60 48 80 38 100 38 C122 38 140 48 142 84 C132 64 118 56 100 58 C82 56 68 66 58 84 Z" fill="#1f1633"/>
          <ellipse cx="75" cy="104" rx="7" ry="4" fill="#f472b6" opacity="0.28"/>
          <ellipse cx="125" cy="104" rx="7" ry="4" fill="#f472b6" opacity="0.28"/>
          <path d="M75 79 Q83 75 91 79" stroke="#3b1d45" stroke-width="2.4" fill="none" stroke-linecap="round"/>
          <path d="M109 79 Q117 75 125 79" stroke="#3b1d45" stroke-width="2.4" fill="none" stroke-linecap="round"/>
          <g class="eyes-open">
            <ellipse cx="83" cy="90" rx="5.5" ry="6.2" fill="#1e1b4b"/>
            <circle cx="85" cy="88" r="2" fill="#fff"/>
            <ellipse cx="117" cy="90" rx="5.5" ry="6.2" fill="#1e1b4b"/>
            <circle cx="119" cy="88" r="2" fill="#fff"/>
          </g>
          <g class="eyes-closed" style="display:none;">
            <path d="M76 90 Q83 94 90 90" stroke="#1e1b4b" stroke-width="2.6" fill="none" stroke-linecap="round"/>
            <path d="M110 90 Q117 94 124 90" stroke="#1e1b4b" stroke-width="2.6" fill="none" stroke-linecap="round"/>
          </g>
          <path d="M98 96 Q100 103 102 102" stroke="#dba280" stroke-width="2" fill="none" stroke-linecap="round"/>
          <g class="mouth-group">
            <path class="m-closed" d="M89 116 Q100 123 111 116" stroke="#be185d" stroke-width="3" fill="none" stroke-linecap="round"/>
            <ellipse class="m-small" cx="100" cy="117" rx="7.5" ry="3.6" fill="#be185d" style="display:none;"/>
            <ellipse class="m-medium" cx="100" cy="118" rx="10.5" ry="7" fill="#be185d" style="display:none;"/>
            <ellipse class="m-wide" cx="100" cy="119" rx="12.5" ry="10.5" fill="#9d174d" style="display:none;"/>
          </g>
        </svg>

        <img id="custom-photo" class="custom-photo" alt="Custom AI Avatar">
        <div id="eq-overlay" class="eq-overlay" aria-hidden="true">
          <div class="eq-bar"></div><div class="eq-bar"></div><div class="eq-bar"></div>
          <div class="eq-bar"></div><div class="eq-bar"></div>
        </div>
      </div>
    </div>

    <div class="avatar-tools">
      <span id="status-pill" class="status-pill">✨ រួចរាល់</span>
      <button id="btn-upload" class="mini-pill-btn" type="button">🖼️ ប្ដូររូប</button>
      <button id="btn-reset-photo" class="mini-pill-btn hidden" type="button">↺ រូបដើម</button>
      <input id="photo-input" type="file" accept="image/*" style="display:none;">
    </div>
  </div>

  <div id="subtitle-box" class="subtitle-box" aria-live="polite">
    <div class="msg-row sys">សួស្ដី! ចុចប៊ូតុងមីក្រូហ្វូនដើម្បីនិយាយ ឬវាយអក្សរខាងក្រោម។</div>
  </div>

  <div class="controls-dock">
    <div class="voice-row">
      <button id="btn-mic" class="mic-big-btn" type="button">🎙️ ចុចដើម្បីនិយាយ</button>
      <button id="btn-stop" class="stop-btn hidden" type="button">⏹️ ឈប់និយាយ</button>
    </div>
    <div class="text-row">
      <input id="text-input" class="text-input" type="text" placeholder="💬 វាយសារ..." autocomplete="off">
      <button id="btn-send" class="send-btn" type="button">ផ្ញើ ➤</button>
    </div>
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

  const STORAGE_GENDER_KEY = "live_avatar_gender";
  const CUSTOM_KEYS = {
    male: "avatar_custom_male",
    female: "avatar_custom_female"
  };

  const els = {
    btnMale: document.getElementById("btn-male"),
    btnFemale: document.getElementById("btn-female"),
    btnMute: document.getElementById("btn-mute"),
    stage: document.getElementById("avatar-stage"),
    avatarCircle: document.getElementById("avatar-circle"),
    haloRing: document.getElementById("halo-ring"),
    svgMale: document.getElementById("svg-male"),
    svgFemale: document.getElementById("svg-female"),
    customPhoto: document.getElementById("custom-photo"),
    eqBars: Array.from(document.querySelectorAll("#eq-overlay .eq-bar")),
    statusPill: document.getElementById("status-pill"),
    btnUpload: document.getElementById("btn-upload"),
    btnResetPhoto: document.getElementById("btn-reset-photo"),
    photoInput: document.getElementById("photo-input"),
    subtitleBox: document.getElementById("subtitle-box"),
    btnMic: document.getElementById("btn-mic"),
    btnStop: document.getElementById("btn-stop"),
    textInput: document.getElementById("text-input"),
    btnSend: document.getElementById("btn-send"),
    audio: document.getElementById("ai-audio")
  };

  let gender = (localStorage.getItem(STORAGE_GENDER_KEY) === "male") ? "male" : "female";
  let muted = false;
  let history = [];
  let isRecording = false;
  let isBusy = false;
  let mediaRecorder = null;
  let recChunks = [];
  let recStream = null;
  let recTimeoutId = null;
  let audioCtx = null;
  let analyser = null;
  let mediaSourceNode = null;
  let micAnalyser = null;
  let rafId = null;
  let currentObjectUrl = null;
  let activeFetchCtrl = null;
  let fallbackMouthTimer = null;

  function setState(stateName, labelText) {
    els.stage.setAttribute("data-state", stateName);
    if (labelText) {
      els.statusPill.textContent = labelText;
    }
    if (stateName === "speaking") {
      els.btnStop.classList.remove("hidden");
    } else {
      els.btnStop.classList.add("hidden");
    }
  }

  function appendSubtitle(kind, text) {
    if (!text) return;
    const row = document.createElement("div");
    row.className = "msg-row " + kind;
    row.textContent = text;
    els.subtitleBox.appendChild(row);
    while (els.subtitleBox.children.length > 24) {
      els.subtitleBox.removeChild(els.subtitleBox.firstChild);
    }
    els.subtitleBox.scrollTop = els.subtitleBox.scrollHeight;
  }

  function activeSvg() {
    return gender === "male" ? els.svgMale : els.svgFemale;
  }

  function setMouthStage(stageName) {
    const svg = activeSvg();
    if (!svg) return;
    const map = {
      closed: ".m-closed",
      small: ".m-small",
      medium: ".m-medium",
      wide: ".m-wide"
    };
    Object.keys(map).forEach(function(key) {
      const node = svg.querySelector(map[key]);
      if (node) node.style.display = (key === stageName) ? "" : "none";
    });
  }

  function renderAvatarVisual() {
    document.body.setAttribute("data-gender", gender);
    els.btnMale.classList.toggle("active", gender === "male");
    els.btnFemale.classList.toggle("active", gender === "female");

    const customData = localStorage.getItem(CUSTOM_KEYS[gender]);
    if (customData) {
      els.customPhoto.src = customData;
      els.customPhoto.style.display = "block";
      els.svgMale.style.display = "none";
      els.svgFemale.style.display = "none";
      els.btnResetPhoto.classList.remove("hidden");
    } else {
      els.customPhoto.style.display = "none";
      els.customPhoto.removeAttribute("src");
      els.svgMale.style.display = (gender === "male") ? "block" : "none";
      els.svgFemale.style.display = (gender === "female") ? "block" : "none";
      els.btnResetPhoto.classList.add("hidden");
      setMouthStage("closed");
    }
  }

  function scheduleBlink() {
    const delay = 3000 + Math.floor(Math.random() * 2000);
    window.setTimeout(function() {
      const svg = activeSvg();
      if (svg && svg.style.display !== "none") {
        const openG = svg.querySelector(".eyes-open");
        const closedG = svg.querySelector(".eyes-closed");
        if (openG && closedG) {
          openG.style.display = "none";
          closedG.style.display = "";
          window.setTimeout(function() {
            openG.style.display = "";
            closedG.style.display = "none";
          }, 140);
        }
      }
      scheduleBlink();
    }, delay);
  }

  function ensureAudioUnlocked() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!audioCtx) {
        audioCtx = new AC();
      }
      if (audioCtx.state === "suspended") {
        audioCtx.resume().catch(function() {});
      }
      if (!mediaSourceNode && audioCtx) {
        mediaSourceNode = audioCtx.createMediaElementSource(els.audio);
        analyser = audioCtx.createAnalyser();
        analyser.fftSize = 256;
        mediaSourceNode.connect(analyser);
        analyser.connect(audioCtx.destination);
      }
    } catch (e) {}
  }

  function resetVisualAnimation() {
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    if (fallbackMouthTimer) {
      clearInterval(fallbackMouthTimer);
      fallbackMouthTimer = null;
    }
    setMouthStage("closed");
    els.avatarCircle.style.transform = "";
    els.customPhoto.style.transform = "";
    els.haloRing.style.transform = "";
    els.eqBars.forEach(function(b) { b.style.height = "4px"; });
  }

  function updateVisualFromRms(rms) {
    const clamped = Math.min(1, Math.max(0, rms));
    let stage = "closed";
    if (clamped > 0.22) stage = "wide";
    else if (clamped > 0.12) stage = "medium";
    else if (clamped > 0.045) stage = "small";
    setMouthStage(stage);

    const scale = 1.0 + Math.min(0.05, clamped * 0.22);
    if (els.customPhoto.style.display === "block") {
      els.customPhoto.style.transform = "scale(" + scale.toFixed(3) + ")";
      els.avatarCircle.style.transform = "scale(" + (1.0 + Math.min(0.04, clamped * 0.15)).toFixed(3) + ")";
    } else {
      els.avatarCircle.style.transform = "scale(" + (1.0 + Math.min(0.03, clamped * 0.12)).toFixed(3) + ")";
    }

    els.eqBars.forEach(function(bar, idx) {
      const wave = Math.sin(Date.now() * 0.014 + idx * 1.1) * 0.35 + 0.65;
      const h = Math.round(4 + Math.min(18, clamped * 68 * wave));
      bar.style.height = h + "px";
    });
  }

  function startLipSyncLoop(targetAnalyser) {
    resetVisualAnimation();
    if (!targetAnalyser) return;
    const data = new Uint8Array(targetAnalyser.fftSize);
    function tick() {
      targetAnalyser.getByteTimeDomainData(data);
      let sum = 0;
      for (let i = 0; i < data.length; i++) {
        const v = (data[i] - 128) / 128;
        sum += v * v;
      }
      const rms = Math.sqrt(sum / data.length);
      updateVisualFromRms(rms);
      rafId = requestAnimationFrame(tick);
    }
    rafId = requestAnimationFrame(tick);
  }

  function stopSpeaking() {
    try {
      els.audio.pause();
      els.audio.currentTime = 0;
    } catch (e) {}
    if (window.speechSynthesis) {
      try { window.speechSynthesis.cancel(); } catch (e) {}
    }
    resetVisualAnimation();
    if (!isRecording && !isBusy) {
      setState("idle", "✨ រួចរាល់");
    }
  }

  function playBase64Audio(b64, mime, replyText) {
    stopSpeaking();
    if (muted) {
      setState("idle", "🔇 បានបិទសំឡេង");
      return;
    }
    if (!b64) {
      if (window.speechSynthesis && replyText) {
        try {
          const u = new SpeechSynthesisUtterance(replyText);
          u.lang = "km-KH";
          u.onstart = function() {
            setState("speaking", "🗣️ កំពុងនិយាយ...");
            const stages = ["small", "medium", "wide", "medium"];
            let idx = 0;
            fallbackMouthTimer = setInterval(function() {
              updateVisualFromRms(0.08 + (idx % 3) * 0.08);
              setMouthStage(stages[idx % stages.length]);
              idx++;
            }, 130);
          };
          u.onend = function() {
            resetVisualAnimation();
            setState("idle", "✨ រួចរាល់");
          };
          u.onerror = function() {
            resetVisualAnimation();
            setState("idle", "✨ រួចរាល់");
          };
          window.speechSynthesis.speak(u);
          return;
        } catch (e) {}
      }
      setState("idle", "✨ រួចរាល់");
      return;
    }

    ensureAudioUnlocked();
    try {
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const blob = new Blob([bytes], { type: mime || "audio/mpeg" });
      if (currentObjectUrl) URL.revokeObjectURL(currentObjectUrl);
      currentObjectUrl = URL.createObjectURL(blob);
      els.audio.src = currentObjectUrl;
      setState("speaking", "🗣️ កំពុងនិយាយ...");
      els.audio.onplay = function() {
        if (analyser) {
          startLipSyncLoop(analyser);
        } else {
          let i = 0;
          fallbackMouthTimer = setInterval(function() {
            updateVisualFromRms(0.1 + ((i++) % 3) * 0.07);
          }, 120);
        }
      };
      els.audio.onended = function() {
        resetVisualAnimation();
        setState("idle", "✨ រួចរាល់");
      };
      els.audio.onerror = function() {
        resetVisualAnimation();
        setState("idle", "✨ រួចរាល់");
      };
      const playPromise = els.audio.play();
      if (playPromise && playPromise.catch) {
        playPromise.catch(function() {
          resetVisualAnimation();
          setState("idle", "⚠️ ចុចម្តងទៀតដើម្បីបើកសំឡេង");
        });
      }
    } catch (e) {
      resetVisualAnimation();
      setState("idle", "✨ រួចរាល់");
    }
  }

  async function sendTurn(payload) {
    if (isBusy) return;
    isBusy = true;
    stopSpeaking();
    setState("thinking", "💭 កំពុងគិត...");

    if (activeFetchCtrl) {
      try { activeFetchCtrl.abort(); } catch (e) {}
    }
    activeFetchCtrl = new AbortController();

    const headers = { "Content-Type": "application/json" };
    if (tg && tg.initData) {
      headers["X-Telegram-Init-Data"] = tg.initData;
    }

    try {
      const resp = await fetch("/api/live/chat", {
        method: "POST",
        headers: headers,
        body: JSON.stringify(Object.assign({ gender: gender, history: history.slice(-6) }, payload)),
        signal: activeFetchCtrl.signal
      });
      const data = await resp.json().catch(function() { return { ok: false, error: "Invalid JSON" }; });
      if (!resp.ok || !data.ok) {
        appendSubtitle("sys", "⚠️ " + (data.error || ("HTTP " + resp.status)));
        setState("idle", "⚠️ មានបញ្ហា");
        return;
      }

      if (payload.audio_base64 && data.user_transcript) {
        appendSubtitle("user", "🎙️ " + data.user_transcript);
      }
      const userEntryText = data.user_transcript || payload.text || "";
      if (userEntryText) history.push({ role: "user", text: userEntryText });
      if (data.reply_text) {
        appendSubtitle("ai", data.reply_text);
        history.push({ role: "model", text: data.reply_text });
      }
      if (history.length > 12) history = history.slice(-12);
      playBase64Audio(data.audio_base64, data.audio_mime, data.reply_text);
    } catch (err) {
      if (err && err.name !== "AbortError") {
        appendSubtitle("sys", "⚠️ មិនអាចភ្ជាប់ទៅម៉ាស៊ីនមេបានទេ សូមសាកម្ដងទៀត។");
        setState("idle", "⚠️ ដាច់ការតភ្ជាប់");
      }
    } finally {
      isBusy = false;
    }
  }

  function pickRecorderMime() {
    if (!window.MediaRecorder || !MediaRecorder.isTypeSupported) return "";
    const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"];
    for (let i = 0; i < candidates.length; i++) {
      if (MediaRecorder.isTypeSupported(candidates[i])) return candidates[i];
    }
    return "";
  }

  function cleanupRecorder() {
    isRecording = false;
    if (recTimeoutId) {
      clearTimeout(recTimeoutId);
      recTimeoutId = null;
    }
    els.btnMic.classList.remove("recording");
    els.btnMic.textContent = "🎙️ ចុចដើម្បីនិយាយ";
    if (recStream) {
      recStream.getTracks().forEach(function(t) { try { t.stop(); } catch (e) {} });
      recStream = null;
    }
    micAnalyser = null;
    resetVisualAnimation();
  }

  async function startRecording() {
    ensureAudioUnlocked();
    stopSpeaking();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      appendSubtitle("sys", "⚠️ ឧបករណ៍នេះមិនគាំទ្រការថតសំឡេងទេ — សូមវាយអក្សរខាងក្រោម។");
      return;
    }
    try {
      recStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      appendSubtitle("sys", "⚠️ សូមផ្ដល់សិទ្ធិ Microphone ក្នុង Telegram / Browser ជាមុនសិន។");
      setState("idle", "⚠️ គ្មានសិទ្ធិ Mic");
      return;
    }

    const mime = pickRecorderMime();
    recChunks = [];
    try {
      mediaRecorder = mime ? new MediaRecorder(recStream, { mimeType: mime }) : new MediaRecorder(recStream);
    } catch (e) {
      mediaRecorder = new MediaRecorder(recStream);
    }

    mediaRecorder.ondataavailable = function(ev) {
      if (ev.data && ev.data.size > 0) recChunks.push(ev.data);
    };
    mediaRecorder.onstop = function() {
      const finalMime = (mediaRecorder && mediaRecorder.mimeType) || mime || "audio/webm";
      const blob = new Blob(recChunks, { type: finalMime });
      cleanupRecorder();
      if (!blob || blob.size < 400) {
        setState("idle", "✨ រួចរាល់");
        return;
      }
      const reader = new FileReader();
      reader.onloadend = function() {
        const resStr = String(reader.result || "");
        const b64 = resStr.indexOf(",") >= 0 ? resStr.split(",")[1] : resStr;
        if (b64) {
          sendTurn({ audio_base64: b64, audio_mime: finalMime });
        }
      };
      reader.readAsDataURL(blob);
    };

    isRecording = true;
    els.btnMic.classList.add("recording");
    els.btnMic.textContent = "⏹️ ផ្ញើសំឡេង";
    setState("listening", "👂 កំពុងស្ដាប់...");

    try {
      if (audioCtx) {
        const src = audioCtx.createMediaStreamSource(recStream);
        micAnalyser = audioCtx.createAnalyser();
        micAnalyser.fftSize = 256;
        src.connect(micAnalyser);
        startLipSyncLoop(micAnalyser);
      }
    } catch (e) {}

    mediaRecorder.start();
    recTimeoutId = setTimeout(function() {
      if (isRecording && mediaRecorder && mediaRecorder.state === "recording") {
        mediaRecorder.stop();
      }
    }, 20000);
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
          appendSubtitle("sys", "✅ បានប្ដូររូប AI រួចរាល់!");
        } catch (e) {
          appendSubtitle("sys", "⚠️ មិនអាចរក្សាទុករូបក្នុងឧបករណ៍បានទេ (Storage ពេញ)។");
        }
      };
      img.src = String(ev.target.result || "");
    };
    reader.readAsDataURL(file);
  }

  els.btnMale.addEventListener("click", function() {
    ensureAudioUnlocked();
    gender = "male";
    localStorage.setItem(STORAGE_GENDER_KEY, "male");
    renderAvatarVisual();
  });

  els.btnFemale.addEventListener("click", function() {
    ensureAudioUnlocked();
    gender = "female";
    localStorage.setItem(STORAGE_GENDER_KEY, "female");
    renderAvatarVisual();
  });

  els.btnMute.addEventListener("click", function() {
    muted = !muted;
    els.btnMute.textContent = muted ? "🔇" : "🔊";
    if (muted) stopSpeaking();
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
    appendSubtitle("sys", "↺ បានត្រឡប់មករូប Avatar ដើមវិញ។");
  });

  els.btnMic.addEventListener("click", function() {
    ensureAudioUnlocked();
    if (isRecording) {
      if (mediaRecorder && mediaRecorder.state === "recording") {
        mediaRecorder.stop();
      } else {
        cleanupRecorder();
      }
      return;
    }
    startRecording();
  });

  els.btnStop.addEventListener("click", function() {
    stopSpeaking();
  });

  function sendTextMessage() {
    ensureAudioUnlocked();
    const txt = (els.textInput.value || "").trim();
    if (!txt || isBusy) return;
    els.textInput.value = "";
    appendSubtitle("user", txt);
    sendTurn({ text: txt });
  }

  els.btnSend.addEventListener("click", sendTextMessage);
  els.textInput.addEventListener("keydown", function(ev) {
    if (ev.key === "Enter") {
      ev.preventDefault();
      sendTextMessage();
    }
  });

  renderAvatarVisual();
  scheduleBlink();
})();
</script>
</body>
</html>
"""

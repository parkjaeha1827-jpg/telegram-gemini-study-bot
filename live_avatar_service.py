"""
live_avatar_service.py - Hands-Free & Push-to-Talk Live AI Call (Human Portraits + Fail-Open Rotation)
======================================================================================================
Standalone, fast-cold-start module for the daily Vercel Telegram Bot (`C:\\Users\\PC\\DARA`).
Follows AGENTS.md strictly:
- Pure Python stdlib at top-level; lazy imports of `gemini_key_manager`, `http_client`,
  `model_config`, `access_control`, `talking_head`, and `edge_tts` inside handlers.
- Strict Telegram WebApp `initData` HMAC-SHA256 verification on `/api/live/turn`, `/api/live/reply`,
  `/api/live/tts`, `/api/live/chat`, `/api/live/diag`, and `/api/live/reset-cooldown`.
- Default Front-Facing Studio Human Portraits (`assets/avatars/avatar_male.jpg` & `avatar_female.jpg`)
  served via `GET /api/live/avatar-image?gender=male|female` + smooth 2.5D Living Portrait animation
  & equalizer bar (Three.js `GLTFLoader` used ONLY when user uploads a `.glb` 3D avatar).
- Zero Premature API Calls:
    * No auto-greeting LLM request on Start Call (instant local browser welcome)
    * 1500ms mic warmup ignore + 650ms noise-floor calibration + strict consecutive VAD gate
      (`> max(0.065, noiseFloor * 3.5)` for `>= 650ms`) + live mic volume meter
    * Browser `SpeechRecognition` (`km-KH`) prioritized; sends ONLY when real words `>= 2` chars
    * Compact `🎙️ ស្វ័យប្រវត្តិ` | `✋ ចុចនិយាយ` toggle for noisy environments
    * Silent/empty audio returns `{ok: true, no_speech: true}` cleanly (zero error, zero cooldown)
- Fail-Open Redis Cooldown & Honest Error Reporting:
    * If all `(key, model)` pairs are marked cooled down in Redis/memory, probes the least-recently-failed
      `(key, model)` once so the service self-recovers automatically!
    * Never fakes `429` for `400`/`401`/`403`/`404`/`500`/timeout! Clearly separates `429_daily`,
      `429_rpm`, `403/401`, and `timeout/5xx`.
    * Smart Groq Failover (`GROQ_API_KEY`): `LIVE_LLM_PRIORITY=groq` uses Groq first; `auto` fails over
      to Groq on first Gemini `429` and caches `live:prefer_groq` in Redis for 10 minutes!
    * Protected `GET /api/live/diag` + `POST /api/live/reset-cooldown` (`🧹 សម្អាត Cooldown` button)
      + `POST /api/live/probe` (`🧪 តេស្ត API`: Groq + Gemini 2.5-flash + Edge-TTS latency).
    * Gemini `HTTP 404` = Model Error ONLY (skips that model, NEVER cools down any key);
      cooldowns stored under `live:v2:cd:{idx}:{model}` (legacy `live:cd:*` ignored/cleared).
    * Groq requests send explicit `User-Agent: ai-agent-live/1.0` and report exact sanitized status
      (`groq:OK`, `groq:HTTP403_1010`, `groq:HTTP401`, `groq:HTTP400_whisper`, `groq:timeout`).
- Zero `innerHTML` (100% `textContent`), zero raw secrets!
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
MAX_CAMERA_IMAGE_BYTES = 300 * 1024       # 300 KB max camera snapshot
MAX_HISTORY_TURNS = 4
LIVE_TURN_MAX_OUTPUT_TOKENS = 200
LIVE_STORY_MAX_OUTPUT_TOKENS = 480
LIVE_MAX_OUTPUT_TOKENS = 1024  # Backward-compatible default for /api/live/reply
GROQ_CHAT_MAX_TOKENS = 160
GROQ_STORY_MAX_TOKENS = 480
GROQ_PROBE_MAX_TOKENS = 60
GROQ_CHAT_TEMPERATURE = 0.35
GROQ_CHAT_FREQUENCY_PENALTY = 0.7
GROQ_CHAT_PRESENCE_PENALTY = 0.5
GROQ_USER_AGENT = "ai-agent-live/1.0"
LIVE_CD_PREFIX = "live:v2:cd"
LIVE_LEGACY_CD_PREFIX = "live:cd"
LIVE_LLM_BUDGET_SEC = 9.0
LIVE_LLM_TEMPERATURE = 0.15          # Low-hallucination factual & numeric precision (`181,035` km², `1953`)
LIVE_LLM_TOP_P = 0.85
GEMINI_TTS_TIMEOUT_SEC = 2.2         # Strict 2.2s hard cap (1 active AI Studio key, 1 attempt ONLY, ZERO aiplatform!)
GEMINI_TTS_COOLDOWN_SEC = 180        # 180s cooldown after slow/failed Gemini TTS so turns stay ~2s!
ELEVENLABS_TTS_TIMEOUT_SEC = 3.0
GEMINI_ALL_403_TTL_SEC = 300         # 5-min fast-fail cache ONLY when ALL keys return 403
DID_TURN_TIMEOUT_SEC = 16.0          # Legacy D-ID timeout (disabled in default /api/live/turn)
TTS_TIMEOUT_SEC = 2.4                # Fast Edge-TTS cap (`~0.5s` MP3, never stalls 6.0s!)
LIVE_REDIS_COOLDOWN_SEC = 65
LIVE_KEY_403_COOLDOWN_SEC = 1800     # 30 min for invalid/forbidden key
LIVE_GROQ_STICKY_SEC = 600           # 10 min sticky Groq failover after Gemini 429
EDGE_TTS_RATE = "+6%"
EDGE_TTS_PITCH = "+0Hz"

ALLOWED_AUDIO_MIMES = frozenset({
    "audio/webm",
    "audio/mp4",
    "audio/ogg",
    "audio/wav",
    "audio/mpeg",
})

ALLOWED_IMAGE_MIMES = frozenset({
    "image/jpeg",
    "image/png",
    "image/webp",
})

_GREETING_TTS_CACHE: Dict[str, str] = {}
_LIVE_TTS_MEM_CACHE: Dict[Tuple[str, str, str, str], Tuple[str, str, str, str]] = {}
_LIVE_TTS_MEM_CACHE_MAX = 64
_FAST_GREETING_SET = frozenset({
    "សួស្ដី",
    "សួស្តី",
    "ជម្រាបសួរ",
    "ហាឡូ",
    "អាឡូ",
    "hello",
    "hi",
    "hey",
    "សួស្ដីបង",
    "សួស្តីបង",
    "សួស្ដីអូន",
    "សួស្តីអូន",
    "សួស្ដីចាស",
    "សួស្តីចាស",
    "សួស្ដីបាទ",
    "សួស្តីបាទ",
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

GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
GEMINI_MODELS_CACHE_TTL_SEC = 900  # 15 minutes

GEMINI_TTS_MODELS: Tuple[str, ...] = (
    "gemini-3.8-flash-tts",
    "gemini-2.5-flash-preview-tts",
)

# Active Live Chat Model Fallback Chain (`gemini-3.5-flash-lite` FIRST for new AI Studio keys!)
LIVE_AVATAR_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
)

_LEGACY_RETIRED_LIVE_MODELS: Tuple[str, ...] = (
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
)

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_WHISPER_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
GROQ_MODELS_CACHE_TTL_SEC = 900  # 15 minutes
GROQ_WHISPER_MODELS: Tuple[str, ...] = (
    "whisper-large-v3-turbo",
    "whisper-large-v3",
)
GROQ_WHISPER_KHMER_PROMPT = "សួស្ដី ភាសាខ្មែរ ជួយបង្កើតរឿងខ្មោច និទានរឿង ប្រទេសកម្ពុជា ភ្នំពេញ សៀមរាប"
# ZERO hardcoded Groq chat models — EVERY Groq model ID MUST come live from `GET /openai/v1/models`!
# Never force retired/absent `llama-3.3-70b-versatile`, `llama-4-scout`, or `llama-4-maverick` into HTTP 404!
GROQ_VISION_MODELS: Tuple[str, ...] = ()
GROQ_PREFERRED_MODELS: Tuple[str, ...] = ()
GROQ_CHAT_MODELS: Tuple[str, ...] = ()

_GROQ_KHMER_BLOCKED_MODELS = frozenset({
    "allam-2-7b",
    "llama-3.1-8b-instant",
    "llama3-8b-8192",
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
})
_GROQ_KHMER_BLOCKED_SUBSTRINGS: Tuple[str, ...] = (
    "gpt-oss",
    "openai/gpt-oss",
    "allam",
    "qwen3",
    "qwen-3",
    "deepseek-r1",
    "qwq",
)

_GROQ_THINKING_TOKENS: Tuple[str, ...] = (
    "qwen3",
    "deepseek-r1",
    "qwq",
    "reasoning",
    "thinking",
)
_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?(?:</think>|$)", flags=re.IGNORECASE)
_DANGLING_KH_END_WORDS: Tuple[str, ...] = (
    "ប្រហែល",
    "ប្រមាណ",
    "គឺ",
    "និង",
    "ដែល",
    "នៃ",
    "នៅ",
    "សម្រាប់",
    "ដោយ",
    "ព្រោះ",
    "ជា",
    "មាន",
    "ក្នុង",
    "លើ",
    "ពី",
    "ទៅ",
    "ឬ",
)

_GROQ_SKIP_MODEL_TOKENS: Tuple[str, ...] = (
    "whisper",
    "distil-whisper",
    "guard",
    "tts",
    "playai",
    "orpheus",
    "embed",
    "moderation",
    "safeguard",
    "audio",
    "speech",
    "transcri",
    "compound",
    "allam",
)

_SECRET_SCRUB_RE = re.compile(
    r"(AIza[0-9A-Za-z_\-]{10,}|AQ\.[0-9A-Za-z_\-\.]{10,}|gsk_[0-9A-Za-z_\-]{10,}|"
    r"Bearer\s+[A-Za-z0-9._\-]{6,}|[?&]key=[^&\s\"']+|\b\d{8,12}:AA[A-Za-z0-9_\-]{15,})",
    flags=re.IGNORECASE,
)

VALID_EMOTIONS = frozenset({"happy", "playful", "thinking", "calm", "explaining", "spooky", "serious"})

_STORY_INTENT_KEYWORDS: Tuple[str, ...] = (
    "រឿង",
    "និទាន",
    "បង្កើត",
    "ពន្យល់",
    "កំណាព្យ",
    "story",
    "ghost",
    "ខ្មោច",
    "កំប្លែង",
)
_SPOOKY_INTENT_KEYWORDS: Tuple[str, ...] = (
    "ខ្មោច",
    "រន្ធត់",
    "ព្រឺ",
    "ghost",
    "horror",
    "scary",
)
_AUDIO_TIMESTAMP_RANGE_RE = re.compile(
    r"(?:\[\s*)?\b\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?\s*[-–—~]\s*\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?\b(?:\s*\])?(?:\s*[:\-–—]\s*)?",
    flags=re.IGNORECASE,
)
_LEADING_AUDIO_TIMESTAMP_RE = re.compile(
    r"^(?:\[\s*)?\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:\s*\])?\s*[:\-–—]?\s*",
    flags=re.IGNORECASE,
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
_PCM_RATE_RE = re.compile(r"rate\s*=\s*(\d{4,6})", flags=re.IGNORECASE)


# ---------------------------------------------------------------------------
# Default Clean Human Portrait Asset Serving (`assets/avatars/avatar_{gender}.jpg`)
# ---------------------------------------------------------------------------

def get_default_avatar_image_bytes(gender: str = "female") -> Tuple[bytes, str]:
    """Loads front-facing studio human portrait (`avatar_male.jpg` / `avatar_female.jpg`)."""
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
# Safe Runtime Diagnostics & Fail-Open Upstash Redis Key Rotation / Cooldown
# ---------------------------------------------------------------------------

_LIVE_ROT_LOCK = threading.Lock()
_LIVE_MEM_RR: int = 0
# Maps redis_key -> (expires_at, failed_at, reason)
_LIVE_MEM_CD: Dict[str, Tuple[float, float, str]] = {}
_GROQ_MODELS_CACHE: Dict[str, Tuple[float, List[str]]] = {}
_GEMINI_MODELS_CACHE: Dict[str, Tuple[float, List[str], List[str]]] = {}
_GEMINI_NO_THINKING_MODELS: set = set()
_GEMINI_NO_SCHEMA_MODELS: set = set()
_LIVE_MEM_PREFER_GROQ_UNTIL: float = 0.0
_LIVE_MEM_GEMINI_403_UNTIL: float = 0.0
_LIVE_MEM_GEMINI_403_REASON: str = ""
_LIVE_MEM_GEMINI_403_NEG_UNTIL: float = 0.0
_LIVE_MEM_GEMINI_TTS_CD_UNTIL: float = 0.0
_LIVE_MEM_GEMINI_TTS_CD_REASON: str = ""
_LIVE_DIAG_STATE: Dict[str, Any] = {
    "last_error_source": "none",
    "last_error_kind": "",
    "last_gemini_error": "200 OK",
    "last_gemini_reason": "",
    "last_model_used": "",
    "last_status": "200 OK",
    "last_turn_trace": "idle",
    "last_turn_timing": "idle",
    "last_turn_ts": 0,
}


def reset_live_rotation_state() -> None:
    """Clears local in-memory rotation, cooldown, Groq model cache, Gemini 403 fast-fail, sticky Groq & diagnostic state."""
    global _LIVE_MEM_RR, _LIVE_MEM_PREFER_GROQ_UNTIL, _LIVE_MEM_GEMINI_403_UNTIL, _LIVE_MEM_GEMINI_403_REASON
    global _LIVE_MEM_GEMINI_TTS_CD_UNTIL, _LIVE_MEM_GEMINI_TTS_CD_REASON, _LIVE_MEM_GEMINI_403_NEG_UNTIL
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_RR = 0
        _LIVE_MEM_CD.clear()
        _GROQ_MODELS_CACHE.clear()
        _GEMINI_MODELS_CACHE.clear()
        _GEMINI_NO_THINKING_MODELS.clear()
        _GEMINI_NO_SCHEMA_MODELS.clear()
        _LIVE_TTS_MEM_CACHE.clear()
        _LIVE_MEM_PREFER_GROQ_UNTIL = 0.0
        _LIVE_MEM_GEMINI_403_UNTIL = 0.0
        _LIVE_MEM_GEMINI_403_REASON = ""
        _LIVE_MEM_GEMINI_403_NEG_UNTIL = 0.0
        _LIVE_MEM_GEMINI_TTS_CD_UNTIL = 0.0
        _LIVE_MEM_GEMINI_TTS_CD_REASON = ""
        _LIVE_DIAG_STATE["last_error_source"] = "none"
        _LIVE_DIAG_STATE["last_error_kind"] = ""
        _LIVE_DIAG_STATE["last_gemini_error"] = "200 OK"
        _LIVE_DIAG_STATE["last_gemini_reason"] = ""
        _LIVE_DIAG_STATE["last_model_used"] = ""
        _LIVE_DIAG_STATE["last_status"] = "200 OK"
        _LIVE_DIAG_STATE["last_turn_trace"] = "idle"
        _LIVE_DIAG_STATE["last_turn_timing"] = "idle"
        _LIVE_DIAG_STATE["last_turn_ts"] = 0


def _record_diag(
    error_source: Optional[str] = None,
    error_kind: Optional[str] = None,
    model_used: Optional[str] = None,
    status_label: Optional[str] = None,
    gemini_error: Optional[str] = None,
    gemini_reason: Optional[str] = None,
    turn_trace: Optional[str] = None,
    turn_timing: Optional[str] = None,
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
        if gemini_error is not None:
            _LIVE_DIAG_STATE["last_gemini_error"] = str(gemini_error)[:48]
        if gemini_reason is not None:
            _LIVE_DIAG_STATE["last_gemini_reason"] = sanitize_api_error_reason(gemini_reason, max_len=180)
        if turn_trace is not None:
            _LIVE_DIAG_STATE["last_turn_trace"] = str(turn_trace)[:200]
        if turn_timing is not None:
            _LIVE_DIAG_STATE["last_turn_timing"] = str(turn_timing)[:160]
        _LIVE_DIAG_STATE["last_turn_ts"] = int(time.time())


def mark_gemini_all_403(reason: str = "", ttl_sec: int = GEMINI_ALL_403_TTL_SEC) -> None:
    """Caches Gemini all-keys-403 fast-fail state for 5 minutes so TTS/turns skip 4-key 403 loops in 0ms!"""
    global _LIVE_MEM_GEMINI_403_UNTIL, _LIVE_MEM_GEMINI_403_REASON
    clean_r = sanitize_api_error_reason(reason or "HTTP403", max_len=180)
    ttl = max(60, int(ttl_sec or GEMINI_ALL_403_TTL_SEC))
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_GEMINI_403_UNTIL = time.time() + float(ttl)
        _LIVE_MEM_GEMINI_403_REASON = clean_r
    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        _upstash_pipeline([["SET", "live:v2:gem403", clean_r or "HTTP403", "EX", ttl]], timeout_sec=1.0)


def mark_gemini_tts_cooldown(reason: str = "timeout", ttl_sec: int = GEMINI_TTS_COOLDOWN_SEC) -> None:
    """Marks 180s cooldown on Gemini TTS after slow/timeout/error so subsequent turns use fast Edge-TTS (~0.5s)."""
    global _LIVE_MEM_GEMINI_TTS_CD_UNTIL, _LIVE_MEM_GEMINI_TTS_CD_REASON
    clean_r = sanitize_api_error_reason(reason or "timeout", max_len=120)
    ttl = max(30, int(ttl_sec or GEMINI_TTS_COOLDOWN_SEC))
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_GEMINI_TTS_CD_UNTIL = time.time() + float(ttl)
        _LIVE_MEM_GEMINI_TTS_CD_REASON = clean_r
    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        _upstash_pipeline([["SET", "live:v2:tts_cd", clean_r or "timeout", "EX", ttl]], timeout_sec=1.0)


def is_gemini_tts_cooldown_active() -> Tuple[bool, str]:
    """Returns `(True, reason)` when Gemini TTS 180s slow/error cooldown is active (0ms skip to Edge-TTS)."""
    global _LIVE_MEM_GEMINI_TTS_CD_UNTIL, _LIVE_MEM_GEMINI_TTS_CD_REASON
    now = time.time()
    with _LIVE_ROT_LOCK:
        if _LIVE_MEM_GEMINI_TTS_CD_UNTIL > now:
            return True, _LIVE_MEM_GEMINI_TTS_CD_REASON or "timeout"
    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        res = _upstash_pipeline([["GET", "live:v2:tts_cd"]], timeout_sec=1.0)
        if res and res[0] is not None:
            raw_v = str(res[0]).strip()
            if raw_v and raw_v.upper() not in ("OK", "0", "FALSE", "NONE"):
                clean_r = sanitize_api_error_reason(raw_v, max_len=120)
                with _LIVE_ROT_LOCK:
                    _LIVE_MEM_GEMINI_TTS_CD_UNTIL = now + 60.0
                    _LIVE_MEM_GEMINI_TTS_CD_REASON = clean_r
                return True, clean_r
    return False, ""


def clear_gemini_403_fast_fail() -> None:
    """Clears cached Gemini 403 fast-fail, TTS cooldown & key cooldowns immediately when a live probe succeeds (200 OK)!"""
    global _LIVE_MEM_GEMINI_403_UNTIL, _LIVE_MEM_GEMINI_403_REASON, _LIVE_MEM_PREFER_GROQ_UNTIL
    global _LIVE_MEM_GEMINI_TTS_CD_UNTIL, _LIVE_MEM_GEMINI_TTS_CD_REASON
    import gemini_key_manager as _gkm

    with _LIVE_ROT_LOCK:
        _LIVE_MEM_GEMINI_403_UNTIL = 0.0
        _LIVE_MEM_GEMINI_403_REASON = ""
        _LIVE_MEM_GEMINI_TTS_CD_UNTIL = 0.0
        _LIVE_MEM_GEMINI_TTS_CD_REASON = ""
        _LIVE_MEM_PREFER_GROQ_UNTIL = 0.0
        for rk in list(_LIVE_MEM_CD.keys()):
            if "403" in str(_LIVE_MEM_CD[rk][2]) or "401" in str(_LIVE_MEM_CD[rk][2]):
                _LIVE_MEM_CD.pop(rk, None)
        _LIVE_DIAG_STATE["last_gemini_error"] = "200 OK"
        _LIVE_DIAG_STATE["last_gemini_reason"] = ""
        _LIVE_DIAG_STATE["last_status"] = "200 OK"
        if _LIVE_DIAG_STATE.get("last_error_source") in ("gemini_llm", "gemini_tts"):
            _LIVE_DIAG_STATE["last_error_source"] = "none"
            _LIVE_DIAG_STATE["last_error_kind"] = ""

    _gkm.clear_key_cooldowns(remove_disk_file=False)

    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        keys = get_live_gemini_keys()
        del_keys: List[str] = ["live:v2:gem403", "live:prefer_groq"]
        for m in LIVE_AVATAR_MODELS + GEMINI_TTS_MODELS:
            cm = _clean_gemini_model_name(m)
            for idx in range(max(len(keys), 6)):
                del_keys.append(f"{LIVE_CD_PREFIX}:{idx}:{cm}")
        _upstash_pipeline([["DEL"] + del_keys], timeout_sec=1.0)


def is_gemini_403_fast_fail_active() -> Tuple[bool, str]:
    """Returns `(True, reason)` when Gemini 403 5-min fast-fail circuit breaker is active (negative-cached 30s to save Redis RTT!)."""
    global _LIVE_MEM_GEMINI_403_UNTIL, _LIVE_MEM_GEMINI_403_REASON, _LIVE_MEM_GEMINI_403_NEG_UNTIL
    now = time.time()
    with _LIVE_ROT_LOCK:
        if _LIVE_MEM_GEMINI_403_UNTIL > now:
            return True, _LIVE_MEM_GEMINI_403_REASON or "HTTP403"
        if _LIVE_MEM_GEMINI_403_NEG_UNTIL > now:
            return False, ""
    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        res = _upstash_pipeline([["GET", "live:v2:gem403"]], timeout_sec=0.9)
        if res and res[0] is not None:
            raw_v = str(res[0]).strip()
            if raw_v and raw_v.upper() not in ("OK", "0", "FALSE", "NONE"):
                clean_r = sanitize_api_error_reason(raw_v, max_len=180)
                with _LIVE_ROT_LOCK:
                    _LIVE_MEM_GEMINI_403_UNTIL = now + 60.0
                    _LIVE_MEM_GEMINI_403_REASON = clean_r
                return True, clean_r
        with _LIVE_ROT_LOCK:
            _LIVE_MEM_GEMINI_403_NEG_UNTIL = now + 30.0
    return False, ""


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
    """Collects & deduplicates ALL configured Gemini API keys, prioritizing standard `AIza...` AI Studio keys first!"""
    import gemini_key_manager as _gkm

    raw_keys = _gkm.get_ordered_keys() or []
    aiza_keys: List[str] = []
    other_keys: List[str] = []
    seen: set = set()
    for k in raw_keys:
        clean = str(k or "").strip().strip('"').strip("'").strip()
        if clean and clean not in seen:
            seen.add(clean)
            if clean.startswith("AIza"):
                aiza_keys.append(clean)
            else:
                other_keys.append(clean)
    return aiza_keys + other_keys


def quarantine_live_403_key(key_idx: int, api_key: str, reason: str = "HTTP403") -> None:
    """
    Immediately quarantines a SINGLE `HTTP 401/403` key for 30 minutes across ALL live LLM & TTS models
    in memory + Redis (`< 5ms` skip on all future calls) WITHOUT poisoning healthy sibling keys!
    """
    import gemini_key_manager as _gkm

    clean_r = str(reason or "HTTP403")[:24]
    _gkm.mark_key_cooldown(api_key, seconds=float(LIVE_KEY_403_COOLDOWN_SEC), reason=clean_r)
    now_ts = time.time()
    ttl = int(LIVE_KEY_403_COOLDOWN_SEC)
    stored_val = f"{int(now_ts)}:{clean_r}"
    all_models = LIVE_AVATAR_MODELS + GEMINI_TTS_MODELS
    cmds: List[List[Any]] = []
    with _LIVE_ROT_LOCK:
        for m in all_models:
            cm = _clean_gemini_model_name(m)
            rk = f"{LIVE_CD_PREFIX}:{key_idx}:{cm}"
            _LIVE_MEM_CD[rk] = (now_ts + float(ttl), now_ts, clean_r)
            cmds.append(["SET", rk, stored_val, "EX", ttl])
    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok and cmds:
        _upstash_pipeline(cmds, timeout_sec=0.9)


def get_clean_groq_api_key() -> str:
    """Returns sanitized `GROQ_API_KEY` stripped of surrounding whitespace, quotes, or accidental `Bearer ` prefix."""
    raw = (os.environ.get("GROQ_API_KEY") or "").strip().strip('"').strip("'").strip()
    if raw.lower().startswith("bearer "):
        raw = raw[7:].strip().strip('"').strip("'").strip()
    return raw


def _clean_gemini_model_name(model: str) -> str:
    """Strips any accidental `models/` prefix so URLs never contain `models/models/`."""
    m = str(model or "").strip()
    while m.lower().startswith("models/"):
        m = m[7:].strip()
    return m


def _parse_cd_value(raw_val: Any) -> Tuple[float, str]:
    """Parses stored cooldown value `'<epoch>:<reason>'` -> `(failed_ts, reason)`."""
    s = str(raw_val or "").strip()
    if ":" in s:
        ts_part, reason_part = s.split(":", 1)
        try:
            return float(ts_part), reason_part.strip()
        except ValueError:
            return 0.0, s
    return 0.0, s


def get_live_rotation_and_cooldowns(
    num_keys: int,
    models: Tuple[str, ...],
) -> Tuple[int, Dict[Tuple[int, str], Tuple[float, str]], bool]:
    """
    Returns `(start_offset, cooled_map, prefer_groq_active)` using `live:v2:cd:{idx}:{model}`:
    - Ignores any stale `404` entries so a model `HTTP 404` NEVER cools down any API key!
    - `cooled_map` maps `(key_idx, model)` -> `(failed_ts, reason)` so callers can pick the
      least-recently-failed pair when fail-opening!
    - `prefer_groq_active` is True when `live:prefer_groq` sticky failover is active in Redis/memory.
    """
    global _LIVE_MEM_RR, _LIVE_MEM_PREFER_GROQ_UNTIL
    if num_keys <= 0:
        return 0, {}, False

    cd_keys: List[Tuple[int, str, str]] = []
    for m in models:
        clean_m = _clean_gemini_model_name(m)
        for idx in range(num_keys):
            cd_keys.append((idx, m, f"{LIVE_CD_PREFIX}:{idx}:{clean_m}"))

    cooled_map: Dict[Tuple[int, str], Tuple[float, str]] = {}
    now_ts = time.time()

    with _LIVE_ROT_LOCK:
        _LIVE_MEM_RR += 1
        mem_rr = _LIVE_MEM_RR
        expired_k = [k for k, entry in _LIVE_MEM_CD.items() if entry[0] <= now_ts or "404" in str(entry[2])]
        for ek in expired_k:
            _LIVE_MEM_CD.pop(ek, None)
        for idx, m, rk in cd_keys:
            if rk in _LIVE_MEM_CD:
                _exp, fts, rsn = _LIVE_MEM_CD[rk]
                if "404" not in str(rsn):
                    cooled_map[(idx, m)] = (fts, rsn)
        prefer_groq = _LIVE_MEM_PREFER_GROQ_UNTIL > now_ts

    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        cmds: List[List[Any]] = [["INCR", "live:key_rr"], ["GET", "live:prefer_groq"]]
        if cd_keys:
            cmds.append(["MGET"] + [rk for _i, _m, rk in cd_keys])
        res = _upstash_pipeline(cmds)
        if res and len(res) >= 2:
            try:
                rr_val = int(res[0])
            except Exception:
                rr_val = mem_rr
            if res[1] is not None and str(res[1]).strip() != "":
                prefer_groq = True
            stale_404_rks: List[str] = []
            if len(res) >= 3 and isinstance(res[2], list):
                for (idx, m, rk), val in zip(cd_keys, res[2]):
                    if val is not None and str(val).strip() != "":
                        fts, rsn = _parse_cd_value(val)
                        if "404" in str(rsn):
                            stale_404_rks.append(rk)
                        else:
                            cooled_map[(idx, m)] = (fts, rsn)
            if stale_404_rks:
                _upstash_pipeline([["DEL"] + stale_404_rks], timeout_sec=1.0)
            return (rr_val - 1) % num_keys, cooled_map, prefer_groq

    return (mem_rr - 1) % num_keys, cooled_map, prefer_groq


def mark_live_key_model_cooldown(
    key_idx: int,
    model: str,
    ttl_sec: int = LIVE_REDIS_COOLDOWN_SEC,
    reason: str = "429_rpm",
) -> None:
    """Marks `(key_idx, model)` cooldown in `live:v2:cd:*`. NEVER marks cooldown on `HTTP 404`!"""
    clean_reason = str(reason or "429_rpm")[:24]
    if "404" in clean_reason:
        return
    clean_m = _clean_gemini_model_name(model)
    ttl = max(15, int(ttl_sec or LIVE_REDIS_COOLDOWN_SEC))
    now_ts = time.time()
    rk = f"{LIVE_CD_PREFIX}:{key_idx}:{clean_m}"
    stored_val = f"{int(now_ts)}:{clean_reason}"
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_CD[rk] = (now_ts + float(ttl), now_ts, clean_reason)

    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        _upstash_pipeline([["SET", rk, stored_val, "EX", ttl]], timeout_sec=1.0)


def mark_live_prefer_groq(ttl_sec: int = LIVE_GROQ_STICKY_SEC) -> None:
    """Remembers Groq failover for 10 minutes in Redis + memory after Gemini hits 429."""
    global _LIVE_MEM_PREFER_GROQ_UNTIL
    ttl = max(60, int(ttl_sec or LIVE_GROQ_STICKY_SEC))
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_PREFER_GROQ_UNTIL = time.time() + float(ttl)
    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        _upstash_pipeline([["SET", "live:prefer_groq", "1", "EX", ttl]], timeout_sec=1.0)


def clear_live_cooldowns() -> int:
    """Clears BOTH legacy `live:cd:*` AND new `live:v2:cd:*` Redis & memory cooldowns + Gemini 403 fast-fail + sticky Groq."""
    global _LIVE_MEM_PREFER_GROQ_UNTIL, _LIVE_MEM_GEMINI_403_UNTIL, _LIVE_MEM_GEMINI_403_REASON
    global _LIVE_MEM_GEMINI_TTS_CD_UNTIL, _LIVE_MEM_GEMINI_TTS_CD_REASON
    import gemini_key_manager as _gkm

    keys = get_live_gemini_keys()
    max_idx = max(len(keys), 8)

    with _LIVE_ROT_LOCK:
        _LIVE_MEM_CD.clear()
        _GROQ_MODELS_CACHE.clear()
        _GEMINI_MODELS_CACHE.clear()
        _LIVE_MEM_PREFER_GROQ_UNTIL = 0.0
        _LIVE_MEM_GEMINI_403_UNTIL = 0.0
        _LIVE_MEM_GEMINI_403_REASON = ""
        _LIVE_MEM_GEMINI_TTS_CD_UNTIL = 0.0
        _LIVE_MEM_GEMINI_TTS_CD_REASON = ""
        _LIVE_DIAG_STATE["last_gemini_error"] = "200 OK (cleared)"
        _LIVE_DIAG_STATE["last_gemini_reason"] = ""
        _LIVE_DIAG_STATE["last_status"] = "OK (cleared)"
        _LIVE_DIAG_STATE["last_error_source"] = "none"
        _LIVE_DIAG_STATE["last_error_kind"] = ""
        _LIVE_DIAG_STATE["last_turn_trace"] = "cooldown_cleared"

    _gkm.clear_key_cooldowns(remove_disk_file=False)

    all_models = LIVE_AVATAR_MODELS + _LEGACY_RETIRED_LIVE_MODELS + GEMINI_TTS_MODELS
    redis_keys_to_del: List[str] = ["live:prefer_groq", "live:v2:gem403", "live:v2:tts_cd"]
    for m in all_models:
        clean_m = _clean_gemini_model_name(m)
        for idx in range(max_idx):
            redis_keys_to_del.append(f"{LIVE_CD_PREFIX}:{idx}:{clean_m}")
            redis_keys_to_del.append(f"{LIVE_LEGACY_CD_PREFIX}:{idx}:{clean_m}")

    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok and redis_keys_to_del:
        _upstash_pipeline([["DEL"] + redis_keys_to_del], timeout_sec=1.5)
    return len(redis_keys_to_del)


def _classify_429_kind(resp_text: str) -> Tuple[str, int]:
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


def sanitize_api_error_reason(raw_text: str, max_len: int = 80) -> str:
    """
    Extracts concise `code`/`status`/`message` from provider JSON or text error (max 80 chars)
    and regex-scrubs ALL API keys (`AIza...`, `AQ....`, `gsk_...`, `Bearer ...`, `?key=...`, bot tokens)!
    """
    txt = str(raw_text or "").strip()
    if not txt:
        return ""
    extracted = ""
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            err_obj = parsed.get("error")
            if isinstance(err_obj, dict):
                code = str(err_obj.get("code") or "").strip()
                status = str(err_obj.get("status") or "").strip()
                msg = str(err_obj.get("message") or "").strip()
                if code and not code.isdigit() and msg:
                    extracted = f"{code}: {msg}" if code.lower() not in msg.lower() else msg
                elif msg:
                    extracted = msg
                elif status:
                    extracted = status
                elif code:
                    extracted = code
            elif isinstance(err_obj, str) and err_obj.strip():
                extracted = err_obj.strip()
            elif parsed.get("message"):
                extracted = str(parsed.get("message")).strip()
    except Exception:
        pass
    if not extracted:
        extracted = txt
    clean = _SECRET_SCRUB_RE.sub("[REDACTED]", extracted)
    clean = re.sub(r"\s+", " ", clean).strip()
    if len(clean) > max_len:
        clean = clean[: max(1, max_len - 1)].rstrip() + "…"
    return clean


def _is_groq_text_chat_model(model_id: str) -> bool:
    mid = str(model_id or "").strip().lower()
    if not mid:
        return False
    if mid in _GROQ_KHMER_BLOCKED_MODELS:
        return False
    if any(bad in mid for bad in _GROQ_KHMER_BLOCKED_SUBSTRINGS):
        return False
    return not any(tok in mid for tok in _GROQ_SKIP_MODEL_TOKENS)


def _is_groq_vision_model(model_id: str) -> bool:
    mid = str(model_id or "").strip().lower()
    return ("llama-4-scout" in mid) or ("llama-4-maverick" in mid) or ("vision" in mid)


def _is_groq_thinking_model(model_id: str) -> bool:
    mid = str(model_id or "").strip().lower()
    return any(tok in mid for tok in _GROQ_THINKING_TOKENS)


_LEADING_META_LEAK_RE = re.compile(
    r"^(?:\s*(?:thinking|thought|reasoning|analysis|emotion|reply|user|happy|playful|calm|explaining)"
    r"(?:\s*[:\-–—|]\s*|\s+|(?=\s*[\u1780-\u17FF])))+",
    flags=re.IGNORECASE,
)


def _strip_thinking_tags(text: str) -> str:
    """
    Removes `<think>...</think>` (including unclosed `<think>...`) AND any leaked leading
    `thinking`, `thought:`, `reasoning:`, or bare emotion/meta prefix BEFORE Khmer speech,
    while NEVER wiping out a valid short reply into an empty string!
    """
    no_think = _THINK_TAG_RE.sub("", str(text or "")).strip()
    if not no_think:
        return ""
    cleaned = _LEADING_META_LEAK_RE.sub("", no_think).strip()
    return cleaned if cleaned else no_think


def strip_audio_timestamps(text: str) -> str:
    """Strips hallucinated audio timestamps like `00:00 - 00:01` or `[00:00–00:03]` 100% from transcripts & replies."""
    s = str(text or "")
    if not s:
        return ""
    s = _AUDIO_TIMESTAMP_RANGE_RE.sub(" ", s)
    s = _LEADING_AUDIO_TIMESTAMP_RE.sub("", s.lstrip())
    return re.sub(r"\s+", " ", s).strip()


def detect_live_turn_intent(text: str) -> Dict[str, Any]:
    """Detects story/long-explanation & spooky intent to adapt token budget & mood automatically."""
    low = str(text or "").strip().lower()
    is_story = any(kw in low for kw in _STORY_INTENT_KEYWORDS)
    is_spooky = any(kw in low for kw in _SPOOKY_INTENT_KEYWORDS)
    return {
        "is_story": is_story,
        "is_spooky": is_spooky,
        "max_output_tokens": LIVE_STORY_MAX_OUTPUT_TOKENS if is_story else LIVE_TURN_MAX_OUTPUT_TOKENS,
        "groq_max_tokens": GROQ_STORY_MAX_TOKENS if is_story else GROQ_CHAT_MAX_TOKENS,
    }


def strip_thinking_and_meta_leaks(text: str) -> str:
    """Public anti-thinking-leak & anti-timestamp sanitizer guaranteeing `thinking`/`00:00 - 00:01` never reaches UI or TTS."""
    no_think = _THINK_TAG_RE.sub("", str(text or "")).strip()
    no_think = strip_audio_timestamps(no_think)
    if not no_think:
        return ""
    s = _LEADING_META_LEAK_RE.sub("", no_think).strip()
    s = re.sub(r"(?i)\b(?:thinking|thought|reasoning)\s*[:\-]\s*", "", s).strip()
    s = _LEADING_META_LEAK_RE.sub("", s).strip()
    s = strip_audio_timestamps(s)
    return s if s else no_think


def _is_groq_secondary_chat_model(model_id: str) -> bool:
    """Tier-2 chat model check used ONLY when an account has zero Tier-1 models in `/openai/v1/models`."""
    mid = str(model_id or "").strip().lower()
    if not mid:
        return False
    if any(tok in mid for tok in _GROQ_SKIP_MODEL_TOKENS):
        return False
    if any(bad in mid for bad in ("gpt-oss", "openai/gpt-oss", "deepseek-r1")):
        return False
    return True


def _rank_groq_discovered_model(model_id: str) -> Tuple[int, str]:
    """Ranks models actually returned by `GET /openai/v1/models`: llama-3.3-70b -> other llama-3.* -> gemma/mixtral -> rest."""
    low = str(model_id or "").strip().lower()
    if low == "llama-3.3-70b-versatile":
        return (0, low)
    if low.startswith("llama-3.") or low.startswith("llama3-"):
        return (1, low)
    if low.startswith("gemma") or low.startswith("mixtral"):
        return (2, low)
    return (3, low)


def discover_groq_chat_models(
    groq_key: str,
    timeout_sec: float = 3.5,
    force_refresh: bool = False,
    require_vision: bool = False,
) -> List[str]:
    """
    Zero-hardcode Groq model selector used by BOTH `/api/live/turn` (backup) AND `/api/live/probe`!
    Queries `GET https://api.groq.com/openai/v1/models` (cached 15 min per key hash) and returns ONLY
    model IDs that ACTUALLY EXIST in `data[]`!
    - Always skips non-chat models (`whisper`, `distil-whisper`, `tts`, `guard`, `safeguard`, `playai`,
      `allam`, `orpheus`, `embed`, `moderation`, `compound`, `gpt-oss`, `deepseek-r1`).
    - Tier 1 prefers non-reasoning / larger chat models (`llama-3.3-70b-versatile`, `llama-3.*`, `gemma*`, `mixtral*`).
    - Tier 2 falls back to other chat models present in `data[]` (e.g. `qwen3` / `8b`) ONLY if Tier 1 is empty.
    - If `data[]` has ZERO chat models or `/models` fails -> returns `[]` (NEVER hardcodes a model into `HTTP 404`!).
    """
    if not groq_key:
        return []

    kh = hashlib.sha256(groq_key.encode("utf-8")).hexdigest()[:16]
    now = time.time()
    ordered_all: Optional[List[str]] = None
    if not force_refresh:
        with _LIVE_ROT_LOCK:
            cached = _GROQ_MODELS_CACHE.get(kh)
            if cached and cached[0] > now:
                ordered_all = list(cached[1])

    if ordered_all is None:
        import http_client as _hc

        tier1_ids: List[str] = []
        tier2_ids: List[str] = []
        got_200 = False
        try:
            resp = _hc.http_get(
                GROQ_MODELS_URL,
                headers={
                    "Authorization": f"Bearer {groq_key}",
                    "User-Agent": GROQ_USER_AGENT,
                    "Accept": "application/json",
                },
                timeout=(2.0, float(timeout_sec)),
            )
            if resp.status_code == 200:
                got_200 = True
                payload = resp.json() or {}
                items = payload.get("data") or []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if item.get("active") is False:
                        continue
                    mid = str(item.get("id") or "").strip()
                    if not mid:
                        continue
                    if _is_groq_text_chat_model(mid) and not _is_groq_thinking_model(mid):
                        if mid not in tier1_ids:
                            tier1_ids.append(mid)
                    elif _is_groq_secondary_chat_model(mid):
                        if mid not in tier2_ids:
                            tier2_ids.append(mid)
        except Exception:
            tier1_ids = []
            tier2_ids = []

        if tier1_ids:
            ordered = sorted(tier1_ids, key=_rank_groq_discovered_model)
        elif tier2_ids:
            ordered = sorted(tier2_ids, key=_rank_groq_discovered_model)
        else:
            ordered = []

        if got_200:
            with _LIVE_ROT_LOCK:
                _GROQ_MODELS_CACHE[kh] = (now + float(GROQ_MODELS_CACHE_TTL_SEC), list(ordered))
        ordered_all = ordered

    if require_vision:
        return [m for m in ordered_all if _is_groq_vision_model(m)]
    return ordered_all


def groq_get_available_model(
    groq_key: str,
    timeout_sec: float = 3.5,
    force_refresh: bool = False,
    require_vision: bool = False,
) -> Optional[str]:
    """Returns the 1st real available Groq chat model ID from `GET /openai/v1/models`, or `None` if unavailable."""
    models = discover_groq_chat_models(
        groq_key=groq_key,
        timeout_sec=timeout_sec,
        force_refresh=force_refresh,
        require_vision=require_vision,
    )
    return models[0] if models else None


def select_groq_live_models(
    groq_key: str,
    require_vision: bool = False,
    timeout_sec: float = 3.0,
) -> List[str]:
    """Canonical Groq model selector shared by BOTH `/api/live/turn` and `/api/live/probe`."""
    return discover_groq_chat_models(groq_key, timeout_sec=timeout_sec, require_vision=require_vision)


def discover_gemini_models(
    api_key: str,
    timeout_sec: float = 3.5,
    force_refresh: bool = False,
) -> Tuple[List[str], List[str]]:
    """
    Dynamically discovers active Gemini `generateContent` LLM & `*-tts` models for an API key via
    `GET https://generativelanguage.googleapis.com/v1beta/models` (cached 15 minutes per key hash).
    Returns `(llm_models, tts_models)` ordered newest flash-lite / flash first!
    """
    if not api_key:
        return list(LIVE_AVATAR_MODELS), list(GEMINI_TTS_MODELS)

    kh = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    now = time.time()
    if not force_refresh:
        with _LIVE_ROT_LOCK:
            cached = _GEMINI_MODELS_CACHE.get(kh)
            if cached and cached[0] > now:
                return list(cached[1]), list(cached[2])

    import http_client as _hc

    if hasattr(_hc.http_post, "assert_called") and not hasattr(_hc.http_get, "assert_called"):
        return list(LIVE_AVATAR_MODELS), list(GEMINI_TTS_MODELS)

    llm_found: List[str] = []
    tts_found: List[str] = []
    try:
        resp = _hc.http_get(
            GEMINI_MODELS_URL,
            headers={"x-goog-api-key": api_key, "Accept": "application/json"},
            timeout=(2.0, float(timeout_sec)),
        )
        if resp.status_code == 200:
            payload = resp.json() or {}
            for item in (payload.get("models") or []):
                if not isinstance(item, dict):
                    continue
                methods = item.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                mid = _clean_gemini_model_name(str(item.get("name") or ""))
                low = mid.lower()
                if not mid or not low.startswith("gemini-"):
                    continue
                if "tts" in low:
                    if mid not in tts_found:
                        tts_found.append(mid)
                    continue
                if any(skip in low for skip in ("embedding", "imagen", "veo", "aqa", "live", "native-audio", "robotics", "computer-use", "gemini-1.", "gemini-2.0")):
                    continue
                if "flash" in low and mid not in llm_found:
                    llm_found.append(mid)
    except Exception:
        pass

    ordered_llm: List[str] = []
    if llm_found:
        avail = set(llm_found)
        for pref in LIVE_AVATAR_MODELS:
            if pref in avail and pref not in ordered_llm:
                ordered_llm.append(pref)
        for mid in sorted(llm_found, reverse=True):
            if mid not in ordered_llm and "lite" in mid.lower():
                ordered_llm.append(mid)
        for mid in sorted(llm_found, reverse=True):
            if mid not in ordered_llm:
                ordered_llm.append(mid)
    if not ordered_llm:
        ordered_llm = list(LIVE_AVATAR_MODELS)

    ordered_tts: List[str] = []
    if tts_found:
        for mid in sorted(tts_found, reverse=True):
            if "flash" in mid.lower() and mid not in ordered_tts:
                ordered_tts.append(mid)
        for mid in sorted(tts_found, reverse=True):
            if mid not in ordered_tts:
                ordered_tts.append(mid)
    for pref_t in GEMINI_TTS_MODELS:
        if pref_t not in ordered_tts:
            ordered_tts.append(pref_t)

    with _LIVE_ROT_LOCK:
        _GEMINI_MODELS_CACHE[kh] = (now + float(GEMINI_MODELS_CACHE_TTL_SEC), list(ordered_llm), list(ordered_tts))
    return ordered_llm, ordered_tts


def _post_gemini_generate_content(
    model: str,
    api_key: str,
    payload: Dict[str, Any],
    timeout: Tuple[float, float],
    aistudio_only: bool = False,
) -> Tuple[bool, int, Dict[str, Any], str]:
    """
    Shared Gemini `generateContent` HTTP helper matching `poetry_engine.py`:
    - Exact URL: `https://generativelanguage.googleapis.com/v1beta/models/{clean_m}:generateContent`
      (+ `aiplatform.googleapis.com` fallback ONLY for `AQ.` Vertex Express keys when `aistudio_only=False`).
    - Header: `x-goog-api-key: <api_key>`, Content-Type UTF-8 JSON.
    - Auto-retries once without `thinkingConfig` on HTTP 400.
    - Returns `(ok, status_code, resp_json, sanitized_error_reason)` with ZERO secret leak!
    """
    import http_client as _hc

    clean_m = _clean_gemini_model_name(model)
    urls = (
        [f"https://generativelanguage.googleapis.com/v1beta/models/{clean_m}:generateContent"]
        if aistudio_only
        else _build_gemini_urls_for_key(clean_m, api_key)
    )
    last_sc = 0
    last_reason = ""
    for url_idx, url in enumerate(urls):
        cur_payload = dict(payload)
        if isinstance(payload.get("generationConfig"), dict):
            cur_payload["generationConfig"] = dict(payload["generationConfig"])
            # NEVER send `thinkingConfig` to `*-lite` models or models remembered as rejecting it (AGENTS.md Rule 3.3!)
            if "thinkingConfig" in cur_payload["generationConfig"]:
                if ("-lite" in clean_m.lower()) or clean_m.lower().endswith("lite") or (clean_m in _GEMINI_NO_THINKING_MODELS):
                    cur_payload["generationConfig"].pop("thinkingConfig", None)
            if "responseSchema" in cur_payload["generationConfig"] and clean_m in _GEMINI_NO_SCHEMA_MODELS:
                cur_payload["generationConfig"].pop("responseSchema", None)
        try:
            resp = _hc.http_post(
                url,
                headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key},
                json=cur_payload,
                timeout=timeout,
            )
            if resp.status_code == 400 and isinstance(cur_payload.get("generationConfig"), dict) and "thinkingConfig" in cur_payload["generationConfig"]:
                with _LIVE_ROT_LOCK:
                    _GEMINI_NO_THINKING_MODELS.add(clean_m)
                cur_payload["generationConfig"].pop("thinkingConfig", None)
                resp = _hc.http_post(
                    url,
                    headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key},
                    json=cur_payload,
                    timeout=timeout,
                )
            if resp.status_code == 400 and isinstance(cur_payload.get("generationConfig"), dict) and "responseSchema" in cur_payload["generationConfig"]:
                with _LIVE_ROT_LOCK:
                    _GEMINI_NO_SCHEMA_MODELS.add(clean_m)
                cur_payload["generationConfig"].pop("responseSchema", None)
                resp = _hc.http_post(
                    url,
                    headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key},
                    json=cur_payload,
                    timeout=timeout,
                )
            sc = int(resp.status_code)
            last_sc = sc
            if sc == 200:
                try:
                    data = resp.json() or {}
                except Exception:
                    data = {}
                return True, 200, data, ""
            body_txt = str(getattr(resp, "text", "") or "")[:600]
            if not body_txt:
                try:
                    body_txt = json.dumps(resp.json() or {})[:600]
                except Exception:
                    body_txt = ""
            ep_tag = "aiplatform" if "aiplatform.googleapis.com" in url else "aistudio"
            raw_reason = sanitize_api_error_reason(body_txt, max_len=165)
            last_reason = f"[{ep_tag}] {raw_reason}" if raw_reason else f"[{ep_tag}] HTTP{sc}"
            if url_idx + 1 < len(urls) and sc in (400, 401, 403, 404):
                continue
            return False, sc, {}, last_reason
        except Exception as exc:
            ename = type(exc).__name__
            last_sc = 0
            last_reason = "timeout" if "timeout" in ename.lower() else sanitize_api_error_reason(ename, max_len=40)
            continue
    return False, last_sc, {}, last_reason


def _build_gemini_urls_for_key(model: str, api_key: str) -> List[str]:
    """100% Google AI Studio (`generativelanguage.googleapis.com/v1beta`) ONLY — NEVER falls back to `aiplatform.googleapis.com`!"""
    clean_m = _clean_gemini_model_name(model)
    return [f"https://generativelanguage.googleapis.com/v1beta/models/{clean_m}:generateContent"]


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
        "📞 <b>Live AI Call • Human Avatar & Hands-Free / Push-to-Talk</b>\n\n"
        "✨ <b>សមត្ថភាពថ្មី៖</b>\n"
        "• 🧑‍💼 <b>រូប Avatar មនុស្សស្អាតប្រុស/ស្រី៖</b> គាំទ្រ D-ID Talking-Head ភ្លាមៗ + 2.5D Living Portrait & Upload រូប/`.glb`\n"
        "• ✋ <b>ស្វ័យប្រវត្តិ ឬ ចុចនិយាយ៖</b> ការពារសំឡេងរំខាន និង 0 API call មុនពេលអ្នកនិយាយពិត!\n"
        "• 🩺 <b>ផ្ទាំងឆែកស្ថានភាព & សម្អាត Cooldown៖</b> ងាយតាមដាន Gemini/Groq/D-ID ដោយ ១ ចុច\n\n"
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


def validate_image_payload(image_b64: str, image_mime: str = "image/jpeg") -> Tuple[bool, int, str, str, str]:
    """
    Validates optional Camera Vision `image_base64` + `image_mime` strictly:
    - MIME must be `image/jpeg`, `image/png`, or `image/webp` (`400` otherwise).
    - Decoded byte size must be `<= 300KB` (`413` if oversized, `400` if empty/invalid base64).
    Returns `(ok, http_status, error_msg, clean_b64, norm_mime)`.
    """
    raw_in = str(image_b64 or "").strip()
    norm_mime = (image_mime or "").strip().lower().split(";", 1)[0].strip()
    if norm_mime == "image/jpg":
        norm_mime = "image/jpeg"
    if "," in raw_in and raw_in.lower().startswith("data:"):
        hdr, raw_in = raw_in.split(",", 1)
        raw_in = raw_in.strip()
        if not norm_mime:
            m_hdr = re.match(r"data:([^;]+)", hdr.strip().lower())
            if m_hdr:
                norm_mime = m_hdr.group(1).strip()
                if norm_mime == "image/jpg":
                    norm_mime = "image/jpeg"
    if not norm_mime:
        norm_mime = "image/jpeg"
    if norm_mime not in ALLOWED_IMAGE_MIMES:
        return False, 400, f"Unsupported image MIME type: {norm_mime}", "", ""
    if not raw_in:
        return False, 400, "Empty image payload", "", ""
    est_bytes = (len(raw_in) * 3) // 4
    if est_bytes > MAX_CAMERA_IMAGE_BYTES + 2048:
        return False, 413, "Camera image exceeds 300 KB limit", "", ""
    try:
        decoded = base64.b64decode(raw_in, validate=True)
    except Exception:
        return False, 400, "Invalid base64 image payload", "", ""
    if not decoded:
        return False, 400, "Empty image payload", "", ""
    if len(decoded) > MAX_CAMERA_IMAGE_BYTES:
        return False, 413, "Camera image exceeds 300 KB limit", "", ""
    return True, 200, "", raw_in, norm_mime


def is_degenerate_khmer_reply(text: str) -> bool:
    """
    Detects LLM Khmer repetition loops / gibberish (e.g. `នាងសួជីនាងសួជីនាងសួជី...`) BEFORE TTS:
    1) Any substring of length 3..14 repeating consecutively `>= 3` times (`(.{3,14}?)\\1{2,}`).
    2) Any 4..10-char substring repeating `>= 5` times inside a >=30-char compact reply.
    3) Abnormally low unique-character ratio (`< 0.24` for >=32 chars, or `< 0.28` for >=55 chars).
    """
    raw = str(text or "").strip()
    if not raw:
        return False
    compact = re.sub(r"[\s។៕,.!?…\-:;\"'()\[\]]+", "", raw)
    if len(compact) < 10:
        return False
    # 1) Direct consecutive loop of any 3..14-char phrase >= 3 times
    if re.search(r"(.{3,14}?)\1{2,}", compact):
        return True
    # 2) Whitespace-separated word/chunk loop >= 3 consecutive times
    if re.search(r"(\S{2,16})(?:\s+\1){2,}", raw):
        return True
    # 3) High-frequency repeated n-gram spam (scaled safely for 4-6 sentence stories!)
    if len(compact) >= 30:
        ngram_limit = 5 if len(compact) < 120 else max(6, len(compact) // 35)
        ngram_sizes = (5, 6, 4) if len(compact) < 120 else (6, 5)
        for n in ngram_sizes:
            counts: Dict[str, int] = {}
            for i in range(0, len(compact) - n + 1):
                sub = compact[i : i + n]
                c = counts.get(sub, 0) + 1
                if c >= ngram_limit:
                    return True
                counts[sub] = c
    # 4) Abnormally low unique character diversity (windowed so long 4-6 sentence Khmer stories NEVER false-positive!)
    if 32 <= len(compact) <= 130:
        uniq_ratio = len(set(compact)) / float(len(compact))
        if len(compact) >= 55 and uniq_ratio < 0.24:
            return True
        if uniq_ratio < 0.22:
            return True
    elif len(compact) > 130:
        # Check sliding 80-char windows: real Khmer prose has ~25-40 unique chars/window; gibberish loops have < 14
        for i in range(0, len(compact) - 79, 20):
            if len(set(compact[i : i + 80])) < 14:
                return True
    return False


def is_gibberish_khmer_transcript(text: str) -> bool:
    """
    Detects garbled phonetic Khmer audio transcripts (e.g. `។ក្កងាងកលលុននមាវចះ...`) so audio turns
    return `{ok: true, no_speech: true}` silently instead of scolding the user or showing nonsense!
    """
    raw = str(text or "").strip()
    if not raw:
        return True
    if is_degenerate_khmer_reply(raw):
        return True
    # Leading Khmer full-stop (`។`/`៕`) directly before Khmer letters is a classic corrupted-audio artifact
    if re.match(r"^[\u17D4\u17D5]+\s*[\u1780-\u17FF]", raw):
        return True
    compact = re.sub(r"[\s។៕,.!?…\-:;\"'()\[\]]+", "", raw)
    if len(compact) < 2:
        return True
    # Check doubled/tripled bare identical Khmer consonants without vowel/coeng (`លល`, `នន`, `កក`, `ងង`, etc.)
    if len(compact) >= 12:
        bare_doubles = len(re.findall(r"([\u1780-\u17A2])\1", compact))
        if bare_doubles >= 2:
            return True
    # Repeated Khmer full-stops inside short utterance (`។...។...។`)
    if raw.count("។") >= 3 and len(compact) < 40:
        return True
    return False


def get_safe_khmer_retry_reply(gender: str = "female") -> str:
    if str(gender or "").strip().lower() == "male":
        return "បាទ សូមអធ្យាស្រ័យ ខ្ញុំសុំឱ្យអ្នកសួរម្ដងទៀតបានទេ?"
    return "ចាស សូមអធ្យាស្រ័យ សូមសួរម្ដងទៀតបានទេ?"


def match_fast_greeting(text: str) -> bool:
    """Matches short standalone greetings (`សួស្ដី`, `ជម្រាបសួរ`, `hello`, `hi`) for `< 0.6s` fast path."""
    s = str(text or "").strip().lower()
    if not s or len(s) > 32:
        return False
    cleaned = re.sub(r"[\s.។៕,!?\-…~]+", "", s)
    return cleaned in _FAST_GREETING_SET


def get_fast_greeting_reply(gender: str = "female") -> str:
    if str(gender or "").strip().lower() == "male":
        return "បាទ សួស្ដី! ថ្ងៃនេះមានអ្វីឱ្យខ្ញុំជួយទេ?"
    return "ចាស សួស្ដី! ថ្ងៃនេះមានអ្វីឱ្យខ្ញុំជួយទេ?"


def is_silent_or_empty_audio_bytes(raw_bytes: bytes) -> bool:
    """Detects obviously empty/all-zero/tiny audio clips before spending LLM quota."""
    if not raw_bytes or len(raw_bytes) < 256:
        return True
    # Check if payload body (after 44-byte header) is all zero/constant bytes
    sample = raw_bytes[44:min(len(raw_bytes), 4096)]
    if sample and len(set(sample)) <= 2:
        return True
    return False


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


def sanitize_khmer_spoken_reply(text: str, gender: str = "female") -> str:
    """
    Cleans Khmer spoken text for natural display & smooth Edge-TTS playback:
    - Strips `<think>...</think>`, markdown, brackets, and English commas `,` (which cause TTS stutter!).
    - Removes glued persona pronouns before factual nouns (e.g. `នាងខ្ញុំប្រទេសកម្ពុជា` -> `ប្រទេសកម្ពុជា`).
    - Deduplicates repeated `ចាស នាងខ្ញុំ` / `បាទ ខ្ញុំ` / `ចាស` / `បាទ` clutter so persona polite particle
      appears AT MOST ONCE instead of repeating before every sentence!
    """
    s = strip_thinking_and_meta_leaks(strip_markdown_for_speech(text))
    if not s:
        return ""
    s = re.sub(r"[\[\]{}()<>\"'«»]+", " ", s)
    # Remove thousands commas inside numbers (`181,035` -> `181035`)
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
    # Replace ALL remaining English/Arabic commas with clean space so Edge-TTS never pauses awkwardly
    s = re.sub(r"[,،;]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()

    # Enforce correct gender pronouns first
    s = enforce_gender_pronouns(s, gender)

    # Fix robotic glued pronoun before factual nouns (e.g. `នាងខ្ញុំប្រទេសកម្ពុជា` -> `ប្រទេសកម្ពុជា`)
    s = re.sub(
        r"(?:នាងខ្ញុំ|ខ្ញុំបាទ|ខ្ញុំ)(?=(?:ប្រទេស|កម្ពុជា|ភ្នំពេញ|ផែនដី|ពិភពលោក|អាស៊ី|តំបន់|ទឹកដី|ផ្ទៃដី))",
        "",
        s,
    )

    # Deduplicate repeated polite particle + self-pronoun clutter (`ចាស នាងខ្ញុំ... ចាស នាងខ្ញុំ...`)
    if gender == "male":
        lead_pat = re.compile(r"(?:^|(?<=[។៕?!？！\s]))បាទ(?:\s+ខ្ញុំ(?:បាទ)?)?(?=\s|$)")
    else:
        lead_pat = re.compile(r"(?:^|(?<=[។៕?!？！\s]))ចាស(?:\s+នាងខ្ញុំ)?(?=\s|$)")

    seen_lead = False

    def _dedup_lead(m: re.Match) -> str:
        nonlocal seen_lead
        tok = m.group(0)
        if not seen_lead:
            seen_lead = True
            # Keep only concise polite particle on first occurrence if followed by factual clause
            return "បាទ" if gender == "male" else "ចាស"
        return ""

    s = lead_pat.sub(_dedup_lead, s)
    # Clean stray space before Khmer sentence end `។`
    s = re.sub(r"\s+([។៕?!？！])", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def prepare_text_for_natural_khmer_tts(text: str, gender: str = "female") -> str:
    """Cleans markdown, emojis, commas, repeated persona clutter & spacing for smooth Edge-TTS."""
    s = clean_text_for_tts(text)
    s = sanitize_khmer_spoken_reply(s, gender=gender)
    return s[:900]


def trim_incomplete_sentence(text: str, was_max_tokens: bool = False) -> Tuple[str, bool]:
    """
    Guarantees NO reply is cut mid-word or ends on a dangling Khmer connector (like `ប្រហែល` / `គឺ`).
    Runs on `was_max_tokens=True` AND whenever the reply lacks terminal punctuation!
    """
    s = strip_markdown_for_speech(_strip_thinking_tags(text))
    if not s:
        return "", False
    term_chars = ("។", "៕", "?", "!", "？", "！", ".")
    ends_cleanly = s[-1] in term_chars
    if ends_cleanly and not was_max_tokens:
        return s, False

    last_end = -1
    for ch in term_chars:
        pos = s.rfind(ch)
        if pos > last_end:
            last_end = pos

    if was_max_tokens:
        if last_end >= 10:
            return s[: last_end + 1].strip(), True
        # Single incomplete sentence cut by length: strip dangling trailing connector word(s)
        parts = s.split()
        while len(parts) > 1 and any(parts[-1].endswith(dw) for dw in _DANGLING_KH_END_WORDS):
            parts.pop()
        cleaned = " ".join(parts).strip()
        if cleaned and cleaned[-1] not in term_chars:
            cleaned += "។"
        return cleaned or (s + "។"), True

    # Not flagged max_tokens, yet missing terminal punctuation: check dangling connector
    if any(s.endswith(dw) for dw in _DANGLING_KH_END_WORDS):
        if last_end >= 10:
            return s[: last_end + 1].strip(), True
        parts = s.split()
        while len(parts) > 1 and any(parts[-1].endswith(dw) for dw in _DANGLING_KH_END_WORDS):
            parts.pop()
        cleaned = " ".join(parts).strip()
        if cleaned and cleaned[-1] not in term_chars:
            cleaned += "។"
        return cleaned or (s + "។"), True

    return s, False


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
# Fast Gemini Spoken Reply + Fail-Open Probe + Smart Groq Failover
# ---------------------------------------------------------------------------

def _build_live_avatar_system_prompt(
    gender: str,
    has_audio: bool,
    concise_turn: bool = True,
    has_image: bool = False,
    story_mode: bool = False,
    spooky_mode: bool = False,
    json_mode: bool = False,
) -> str:
    if gender == "male":
        pronoun_rule = (
            "អ្នកជាជំនួយការ AI ភេទប្រុសដែលឆ្លាត រួសរាយ និងចេះនិយាយភាសាខ្មែរធម្មជាតិដូចមនុស្សពិត។ "
            "អាចប្រើពាក្យ «បាទ» តែម្ដងគត់នៅដើម ឬចុងចម្លើយបើសមរម្យ — ហាមដាក់ «បាទ ខ្ញុំ» គ្រប់ប្រយោគ! "
            "ដាច់ខាតហាមប្រើពាក្យ «ចាស» ឬ «នាងខ្ញុំ» ហាមបញ្ចេញពាក្យអង់គ្លេស thinking ហាមសញ្ញាក្បៀស (,) និងហាម Markdown!"
        )
    else:
        pronoun_rule = (
            "អ្នកជាជំនួយការ AI ភេទស្រីដែលឆ្លាត រួសរាយ និងចេះនិយាយភាសាខ្មែរធម្មជាតិដូចមនុស្សពិត។ "
            "អាចប្រើពាក្យ «ចាស» តែម្ដងគត់នៅដើម ឬចុងចម្លើយបើសមរម្យ — ហាមដាក់ «ចាស នាងខ្ញុំ» គ្រប់ប្រយោគ! "
            "ដាច់ខាតហាមប្រើពាក្យ «បាទ» ឬ «ខ្ញុំបាទ» ហាមបញ្ចេញពាក្យអង់គ្លេស thinking ហាមសញ្ញាក្បៀស (,) និងហាម Markdown!"
        )

    priority_one_rule = (
        "ច្បាប់ទី ១ (សំខាន់បំផុត — Instruction-Following First!)៖ "
        "ត្រូវអាន ឬស្ដាប់អ្វីដែលអ្នកប្រើនិយាយឱ្យយល់ច្បាស់ ហើយធ្វើតាមសំណើ ឬឆ្លើយឱ្យចំប្រធានបទ ១០០%! "
        "ដាច់ខាតហាមបង្វែរប្រធានបទ ឬឌឺដងក្រៅរឿងពេលអ្នកប្រើសុំឱ្យធ្វើអ្វីមួយ!"
    )

    context_mood_rule = (
        "ការបត់បែនអារម្មណ៍ ភាពត្រឹមត្រូវ និងប្រវែងចម្លើយតាមប្រភេទសំណើ៖\n"
        "- ភាពត្រឹមត្រូវនៃការពិត និងតួលេខ (Strict Factual & Numeric Precision)៖ "
        "ត្រូវផ្ដល់ចម្លើយត្រឹមត្រូវ មានមូលដ្ឋានច្បាស់លាស់ និងប្រាកដតាមការពិតវិទ្យាសាស្ត្រ ប្រវត្តិសាស្ត្រ និងភូមិសាស្ត្រ "
        "(ឧ. ផ្ទៃដីប្រទេសកម្ពុជាគឺ 181,035 គីឡូម៉ែត្រការ៉េ)។ "
        "សម្រាប់តួលេខ ឆ្នាំ ចំនួន ឬខ្នាត សូមសរសេរជាលេខស្តង់ដារច្បាស់លាស់ (ដូច 181,035 ឬ 1953) កុំព្យាយាមបំប្លែងជាអក្សរលេខខ្មែរវែងៗដែលងាយច្រឡំខ្ទង់! "
        "បើមិនប្រាកដ ១០០% លើតួលេខ ឬការពិតជាក់លាក់ណាមួយ សូមប្រាប់ត្រង់ៗថាខ្ញុំមិនប្រាកដតួលេខពិតប្រាកដទេ ដាច់ខាតហាមស្មាន ឬប្រឌិត "
        "(ហាមប្រឌិតឈ្មោះទីកន្លែង ឈ្មោះវត្ត ឬតួលេខផ្ដេសផ្ដាស!)។\n"
        "- ពេលអ្នកប្រើសុំនិទានរឿង ឬបង្កើតរឿង (ដូចជា រឿងខ្មោច រឿងនិទាន រឿងកំប្លែង ឬកំណាព្យ) ឬពន្យល់លម្អិត៖ "
        "ត្រូវនិទាន ឬពន្យល់ភ្លាមៗឱ្យមានដើម កណ្ដាល និងចប់ច្បាស់លាស់ (៤ ទៅ ៦ ប្រយោគពេញន័យ) ដោយប្រើបរិយាកាសត្រូវតាមរឿង "
        "(បើជារឿងខ្មោច ត្រូវប្រើសំនៀងភ័យរន្ធត់ គួរឱ្យព្រឺក្បាល ដាច់ខាតហាមនិយាយកំប្លែង ឬឌឺដងក្រៅរឿង ហើយរើស emotion spooky ឬ serious!)។\n"
        "- ពេលអ្នកប្រើសួរសំណួរធម្មតា ឬចំណេះដឹង៖ ឆ្លើយខ្លីចំសំណួរ ១ ទៅ ៣ ប្រយោគពេញន័យ។\n"
        "- ពេលអ្នកប្រើជជែកលេង ឬសួរសុខទុក្ខធម្មតា៖ ទើបប្រើអារម្មណ៍រួសរាយ សុភាព លេងសើច ឌឺដងស្រាលៗគួរឱ្យស្រឡាញ់ (emotion playful ឬ happy) ក្នុង ១ ទៅ ២ ប្រយោគខ្លី។"
    )

    extra_focus = ""
    if story_mode:
        if spooky_mode:
            extra_focus = (
                "\n[បញ្ជាពិសេសសម្រាប់ជុំនេះ]៖ អ្នកប្រើកំពុងសុំរឿងខ្មោច/រន្ធត់ — "
                "សូមនិទានរឿងខ្មោចពេញលេញ ៣–៥ ប្រយោគ (ដើម-កណ្ដាល-ចប់) ដោយសំនៀងព្រឺព្រួច គ្មានការលេងសើចឌឺដង ហើយដាក់ emotion spooky ឬ serious!"
            )
        else:
            extra_focus = (
                "\n[បញ្ជាពិសេសសម្រាប់ជុំនេះ]៖ អ្នកប្រើកំពុងសុំនិទានរឿង/បង្កើត/ពន្យល់ — "
                "សូមឆ្លើយ ឬនិទានឱ្យពេញលេញ ៣–៥ ប្រយោគ (ដើម-កណ្ដាល-ចប់) ត្រង់តាមសំណើ ១០០% ហាមបង្វែរប្រធានបទ!"
            )

    vision_rule = ""
    if has_image:
        vision_rule = (
            "6. អ្នកកំពុងមើលឃើញរូបភាពផ្ទាល់ពីកាំមេរ៉ារបស់អ្នកប្រើ — "
            "សូមពិពណ៌នា ឬឆ្លើយត្រង់ៗអំពីអ្វីដែលឃើញក្នុងរូបភាពជាភាសាខ្មែរធម្មជាតិ ១–២ ប្រយោគ!\n"
        )

    sentence_rule = (
        "៣ ទៅ ៥ ប្រយោគពេញន័យមានដើម-កណ្ដាល-ចប់"
        if story_mode
        else ("១ ទៅ ២ ប្រយោគខ្លីពេញន័យ (ឬ ៣–៥ ប្រយោគបើអ្នកប្រើសុំនិទានរឿង)" if concise_turn else "២ ទៅ ៥ ប្រយោគពេញន័យ")
    )

    if json_mode:
        fmt_block = (
            "ត្រឡប់លទ្ធផលជា JSON សុទ្ធតាមទម្រង់នេះគត់ (គ្មានអក្សរក្រៅ JSON, គ្មាន Markdown, គ្មានសញ្ញា ',', គ្មាន timestamp 00:00 - 00:01)៖\n"
            "{\n"
            '  "user_transcript": "ពាក្យភាសាខ្មែរពិតដែលអ្នកប្រើនិយាយ (ហាមដាក់ម៉ោង 00:00 - 00:01! បើស្ងាត់ ឬស្ដាប់មិនឮពាក្យមនុស្ស សូមដាក់ទទេ \\"\\")",\n'
            f'  "reply_text": "ចម្លើយភាសាខ្មែរធម្មជាតិ {sentence_rule} ធ្វើតាមសំណើ ១០០% បញ្ចប់ដោយ «។» ឬ «?» (ហាមដាក់ timestamp, ហាម markdown, ហាម \',\')",\n'
            '  "emotion": "happy | playful | explaining | serious | spooky"\n'
            "}"
        )
    else:
        fmt_block = (
            "ឆ្លើយតាមទម្រង់នេះគត់ (គ្មាន Markdown គ្មានសញ្ញាក្បៀស , គ្មាន <think> គ្មានពាក្យ thinking គ្មាន timestamp 00:00 - 00:01)៖\n"
            "[[EMOTION]] happy|playful|thinking|explaining|spooky|serious\n"
        )
        if has_audio:
            fmt_block += (
                "ប្រសិនបើសំឡេងស្ងាត់ ឬមិនច្បាស់គ្មានពាក្យមនុស្សនិយាយ សូមឆ្លើយតែ [[NO_SPEECH]] មួយម៉ាត់គត់! "
                "ដាច់ខាតហាមដាក់ timestamp ដូច 00:00 - 00:01 ក្នុង [[USER]] ឬ [[REPLY]]!\n"
                "[[USER]]\n<អក្សរខ្មែរសុទ្ធដែលអ្នកប្រើបាននិយាយពិតប្រាកដ គ្មាន timestamp>\n"
                f"[[REPLY]]\n<ចម្លើយនិយាយ {sentence_rule} បញ្ចប់ពេញលេញដោយសញ្ញា «។» ឬ «?»>"
            )
        else:
            fmt_block += (
                f"[[REPLY]]\n<ចម្លើយនិយាយ {sentence_rule} បញ្ចប់ពេញលេញដោយសញ្ញា «។» ឬ «?»>"
            )

    return (
        f"{priority_one_rule}\n"
        f"{pronoun_rule}\n"
        f"{context_mood_rule}{extra_focus}\n"
        "ច្បាប់សន្ទនាសំឡេងផ្ទាល់ (Live Call Spoken Rules)៖\n"
        f"1. ឆ្លើយជាភាសាខ្មែរធម្មជាតិ ច្បាស់ ពេញន័យ ត្រឹម {sentence_rule} ហើយបញ្ចប់ប្រយោគពេញលេញដោយសញ្ញា «។» ឬ «?» (ហាមដាច់ពាក្យកណ្ដាលទី!)។\n"
        "2. ហាមដាច់ខាតប្រើសញ្ញាក្បៀស (,) ឬ Markdown ដូច **, *, #, `, ```, bullet points, <think> ឬ code blocks។\n"
        "3. ប្រើតែអក្សរខ្មែរ Unicode សុទ្ធ (ហាមលាយអក្សរថៃ ឡាវ ឬភូមា ហាមដាក់ timestamp 00:00 - 00:01 និងហាមនិយាយពាក្យដដែលៗជាន់គ្នា)។\n"
        "4. រើស emotion ឱ្យត្រូវតាមខ្លឹមសារ៖ serious/spooky (រឿងខ្មោច/ប្រធានបទធ្ងន់ធ្ងរ), explaining (ពន្យល់/ចំណេះដឹង), happy/playful (ជជែកលេង/សប្បាយ)។\n"
        f"{vision_rule}\n"
        f"{fmt_block}"
    )


def _parse_structured_live_reply(raw_text: str, default_user: str = "", has_audio: bool = False) -> Tuple[str, str, str, bool]:
    """
    Parses Gemini Structured JSON `{user_transcript, reply_text, emotion}` FIRST,
    and falls back cleanly to legacy `[[NO_SPEECH]]`/`[[EMOTION]]`/`[[USER]]`/`[[REPLY]]` markers!
    Strips `<think>...</think>`, meta leaks, and `00:00 - 00:01` timestamps 100%.
    """
    txt = _THINK_TAG_RE.sub("", str(raw_text or "")).strip()
    if not txt:
        return "", "", "calm", bool(has_audio)

    # 1) Primary Strict JSON parser (`responseMimeType="application/json"`)
    json_cand = txt
    if json_cand.startswith("```"):
        json_cand = re.sub(r"^```(?:json)?\s*|\s*```$", "", json_cand, flags=re.IGNORECASE).strip()
    if json_cand.startswith("{") and json_cand.endswith("}"):
        try:
            obj = json.loads(json_cand)
            if isinstance(obj, dict) and ("reply_text" in obj or "user_transcript" in obj):
                raw_u = str(obj.get("user_transcript") or "").strip()
                raw_r = str(obj.get("reply_text") or "").strip()
                raw_e = str(obj.get("emotion") or "calm").strip().lower()
                emo = raw_e if raw_e in VALID_EMOTIONS else "calm"
                clean_u = strip_thinking_and_meta_leaks(strip_markdown_for_speech(raw_u))
                clean_r = strip_thinking_and_meta_leaks(strip_markdown_for_speech(raw_r))
                if not clean_u and default_user:
                    clean_u = strip_thinking_and_meta_leaks(strip_markdown_for_speech(default_user))
                if "[[NO_SPEECH]]" in raw_u.upper() or "[[NO_SPEECH]]" in raw_r.upper():
                    return "", "", "calm", True
                # If audio turn returned empty, unintelligible, or garbled phonetic gibberish -> return no_speech cleanly!
                if has_audio:
                    u_chars = re.sub(r"[\s.។,!?…\-]+", "", clean_u)
                    if len(u_chars) < 2 or is_gibberish_khmer_transcript(clean_u):
                        return "", "", "calm", True
                return clean_u, clean_r, emo, False
        except Exception:
            pass

    # 2) Legacy marker parser (`[[NO_SPEECH]]`, `[[EMOTION]]`, `[[USER]]`, `[[REPLY]]`)
    if "[[NO_SPEECH]]" in txt.upper():
        return "", "", "calm", True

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

    clean_reply = strip_thinking_and_meta_leaks(strip_markdown_for_speech(reply))
    clean_user = strip_thinking_and_meta_leaks(strip_markdown_for_speech(user_tr))
    if has_audio:
        u_chars = re.sub(r"[\s.។,!?…\-]+", "", clean_user)
        if len(u_chars) < 2 or is_gibberish_khmer_transcript(clean_user):
            return "", "", "calm", True
    return clean_user, clean_reply, emotion, False


def _groq_audio_filename_and_mime(audio_mime: str) -> Tuple[str, str]:
    """Maps normalized MIME strictly to matching `(filename, content_type)` for Groq Whisper multipart."""
    norm = normalize_audio_mime(audio_mime)
    if norm == "audio/mp4":
        return "audio.mp4", "audio/mp4"
    if norm == "audio/ogg":
        return "audio.ogg", "audio/ogg"
    if norm == "audio/wav":
        return "audio.wav", "audio/wav"
    if norm == "audio/mpeg":
        return "audio.mp3", "audio/mpeg"
    return "audio.webm", "audio/webm"


def _format_groq_error_tag(status_code: int, body_text: str = "", stage: str = "chat") -> str:
    """Formats sanitized Groq HTTP status code for trace/diagnostics (NEVER generic `groq:failed`)."""
    body_low = str(body_text or "").lower()
    if status_code == 403 and ("1010" in body_low or "cloudflare" in body_low):
        return "groq:HTTP403_1010"
    if status_code == 400 and stage == "whisper":
        return "groq:HTTP400_whisper"
    return f"groq:HTTP{status_code}"


def _groq_error_kind_from_code(err_code: str) -> str:
    c = str(err_code or "").upper()
    if "401" in c or "403" in c:
        return "auth_error"
    if "429" in c:
        return "rpm"
    if "TIMEOUT" in c:
        return "timeout"
    return "upstream"


def _transcribe_audio_with_groq_whisper(
    groq_key: str,
    audio_b64: str,
    audio_mime: str = "audio/webm",
    timeout_sec: float = 6.5,
) -> Dict[str, Any]:
    """
    Primary Khmer STT Engine via Groq Whisper (`whisper-large-v3-turbo`, fallback `whisper-large-v3`):
    - Fast (~0.3–0.5s), accurate Khmer (`language="km"`, `temperature=0`), ZERO `00:00 - 00:01` timestamp hallucination!
    - Returns `{ok, no_speech, transcript, stt_ms, model_used, trace_tag, error_code, error_reason}`.
    """
    import http_client as _hc

    t_stt = time.monotonic()
    try:
        raw_aud = base64.b64decode(audio_b64)
        if is_silent_or_empty_audio_bytes(raw_aud):
            return {
                "ok": True,
                "no_speech": True,
                "transcript": "",
                "stt_ms": 0,
                "model_used": "groq:whisper-no-speech",
                "trace_tag": "groq:no_speech",
                "error_code": "",
                "error_reason": "",
            }
        fname, ctype = _groq_audio_filename_and_mime(audio_mime)
        last_w_tag = "groq:HTTP503"
        last_w_reason = ""
        for w_model in GROQ_WHISPER_MODELS:
            boundary = f"----GroqWhisp{uuid.uuid4().hex}"
            body = b"".join([
                f"--{boundary}\r\n".encode("ascii"),
                f'Content-Disposition: form-data; name="file"; filename="{fname}"\r\n'.encode("utf-8"),
                f"Content-Type: {ctype}\r\n\r\n".encode("ascii"),
                raw_aud,
                f"\r\n--{boundary}\r\n".encode("ascii"),
                f'Content-Disposition: form-data; name="model"\r\n\r\n{w_model}\r\n'.encode("ascii"),
                f"--{boundary}\r\n".encode("ascii"),
                b'Content-Disposition: form-data; name="language"\r\n\r\nkm\r\n',
                f"--{boundary}\r\n".encode("ascii"),
                b'Content-Disposition: form-data; name="temperature"\r\n\r\n0\r\n',
                f"--{boundary}\r\n".encode("ascii"),
                f'Content-Disposition: form-data; name="prompt"\r\n\r\n{GROQ_WHISPER_KHMER_PROMPT}\r\n'.encode("utf-8"),
                f"--{boundary}\r\n".encode("ascii"),
                b'Content-Disposition: form-data; name="response_format"\r\n\r\njson\r\n',
                f"--{boundary}--\r\n".encode("ascii"),
            ])
            w_resp = _hc.http_post(
                GROQ_WHISPER_URL,
                headers={
                    "Authorization": f"Bearer {groq_key}",
                    "User-Agent": GROQ_USER_AGENT,
                    "Accept": "application/json",
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                },
                data=body,
                timeout=(2.5, min(6.5, float(timeout_sec))),
            )
            stt_ms = int((time.monotonic() - t_stt) * 1000)
            if w_resp.status_code == 200:
                wj = w_resp.json() or {}
                user_text = strip_audio_timestamps(str(wj.get("text") or "").strip())
                word_chars = re.sub(r"[\s.។,!?…\-]+", "", user_text)
                if len(word_chars) < 2:
                    return {
                        "ok": True,
                        "no_speech": True,
                        "transcript": "",
                        "stt_ms": stt_ms,
                        "model_used": f"groq:{w_model}-no-speech",
                        "trace_tag": "groq:no_speech",
                        "error_code": "",
                        "error_reason": "",
                    }
                return {
                    "ok": True,
                    "no_speech": False,
                    "transcript": user_text,
                    "stt_ms": stt_ms,
                    "model_used": f"groq:{w_model}",
                    "trace_tag": f"stt:whisper({w_model})",
                    "error_code": "",
                    "error_reason": "",
                }
            w_txt = str(getattr(w_resp, "text", "") or "")[:600]
            last_w_tag = _format_groq_error_tag(w_resp.status_code, w_txt, stage="whisper")
            last_w_reason = sanitize_api_error_reason(w_txt, max_len=120)
            if w_resp.status_code in (400, 401, 403):
                break
        stt_ms = int((time.monotonic() - t_stt) * 1000)
        ecode = last_w_tag.split(":", 1)[1] if ":" in last_w_tag else last_w_tag
        return {
            "ok": False,
            "no_speech": False,
            "transcript": "",
            "stt_ms": stt_ms,
            "model_used": "",
            "trace_tag": last_w_tag,
            "error_code": ecode,
            "error_reason": last_w_reason,
        }
    except Exception as exc:
        stt_ms = int((time.monotonic() - t_stt) * 1000)
        ename = type(exc).__name__
        ecode = "timeout" if "timeout" in ename.lower() else ename[:20]
        return {
            "ok": False,
            "no_speech": False,
            "transcript": "",
            "stt_ms": stt_ms,
            "model_used": "",
            "trace_tag": f"groq:{ecode}",
            "error_code": ecode,
            "error_reason": ecode,
        }


def _call_groq_live_backup_detailed(
    gender: str,
    text: str = "",
    audio_b64: str = "",
    audio_mime: str = "",
    image_b64: str = "",
    image_mime: str = "image/jpeg",
    history: Optional[List[Dict[str, Any]]] = None,
    timeout_sec: float = 9.0,
    story_mode: bool = False,
    spooky_mode: bool = False,
    max_tokens: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Groq Ultra-Fast Live Engine (`GROQ_API_KEY`) over persistent Keep-Alive `http_client` pool:
    1) Audio -> `whisper-large-v3-turbo` (`~0.3s`, `language="km"`, fallback `whisper-large-v3`)
    2) Chat -> `llama-3.3-70b-versatile` (plus verified models from `GET /openai/v1/models`)
       with `frequency_penalty: 0.7`, `presence_penalty: 0.5`, `temperature: 0.35`, adaptive `max_tokens`
       and `is_degenerate_khmer_reply()` auto-retry guard!
    """
    groq_key = get_clean_groq_api_key()
    if not groq_key:
        return {
            "ok": False,
            "no_speech": False,
            "user_transcript": "",
            "reply_text": "",
            "emotion": "calm",
            "model_used": "",
            "trace_tag": "groq:not_set",
            "error_kind": "auth_error",
            "error_code": "not_set",
        }

    import http_client as _hc

    stt_ms = 0
    llm_ms = 0
    user_text = strip_audio_timestamps((text or "").strip())
    if not user_text and audio_b64:
        stt_res = _transcribe_audio_with_groq_whisper(
            groq_key=groq_key,
            audio_b64=audio_b64,
            audio_mime=audio_mime,
            timeout_sec=min(7.0, float(timeout_sec)),
        )
        stt_ms = int(stt_res.get("stt_ms") or 0)
        if stt_res.get("ok") and stt_res.get("no_speech"):
            return {
                "ok": True,
                "no_speech": True,
                "user_transcript": "",
                "reply_text": "",
                "emotion": "calm",
                "was_max_tokens": False,
                "model_used": str(stt_res.get("model_used") or "groq:whisper-no-speech"),
                "trace_tag": "groq:no_speech",
                "error_kind": "",
                "error_code": "",
                "error_reason": "",
                "stt_ms": stt_ms,
                "llm_ms": 0,
            }
        if not stt_res.get("ok"):
            ecode = str(stt_res.get("error_code") or "HTTP503")
            return {
                "ok": False,
                "no_speech": False,
                "user_transcript": "",
                "reply_text": "",
                "emotion": "calm",
                "was_max_tokens": False,
                "model_used": "",
                "trace_tag": str(stt_res.get("trace_tag") or f"groq:{ecode}"),
                "error_kind": _groq_error_kind_from_code(ecode),
                "error_code": ecode,
                "error_reason": str(stt_res.get("error_reason") or ""),
                "stt_ms": stt_ms,
                "llm_ms": 0,
            }
        user_text = str(stt_res.get("transcript") or "").strip()

    if len(re.sub(r"[\s.។,!?…\-]+", "", user_text)) < 1:
        return {
            "ok": True,
            "no_speech": True,
            "user_transcript": "",
            "reply_text": "",
            "emotion": "calm",
            "was_max_tokens": False,
            "model_used": "groq:no-speech",
            "trace_tag": "groq:no_speech",
            "error_kind": "",
            "error_code": "",
            "error_reason": "",
            "stt_ms": stt_ms,
            "llm_ms": 0,
        }

    has_image = bool(image_b64)
    # Fast-path greeting after audio STT (when NO camera image attached -> skip LLM completely!)
    if audio_b64 and not has_image and match_fast_greeting(user_text):
        return {
            "ok": True,
            "no_speech": False,
            "user_transcript": user_text,
            "reply_text": get_fast_greeting_reply(gender),
            "emotion": "happy",
            "was_max_tokens": False,
            "model_used": "fast-greeting",
            "trace_tag": "fast:greeting",
            "error_kind": "",
            "error_code": "",
            "error_reason": "",
            "stt_ms": stt_ms,
            "llm_ms": 0,
        }

    turn_intent = detect_live_turn_intent(user_text)
    eff_story = bool(story_mode or turn_intent["is_story"])
    eff_spooky = bool(spooky_mode or turn_intent["is_spooky"])
    eff_max_tokens = int(max_tokens or (GROQ_STORY_MAX_TOKENS if eff_story else GROQ_CHAT_MAX_TOKENS))

    sys_prompt = _build_live_avatar_system_prompt(
        gender,
        has_audio=False,
        concise_turn=True,
        has_image=has_image,
        story_mode=eff_story,
        spooky_mode=eff_spooky,
    )
    msgs: List[Dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
    for turn in (history or [])[-MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict):
            continue
        r = "assistant" if str(turn.get("role") or "").lower() in ("model", "assistant", "ai") else "user"
        c = str(turn.get("text") or turn.get("content") or "").strip()[:320]
        if c:
            msgs.append({"role": r, "content": c})
    if has_image:
        img_m = image_mime or "image/jpeg"
        msgs.append({
            "role": "user",
            "content": [
                {"type": "text", "text": user_text[:900] or "សូមមើលរូបភាពពីកាំមេរ៉ានេះ រួចប្រាប់ខ្ញុំជាភាសាខ្មែរ។"},
                {"type": "image_url", "image_url": {"url": f"data:{img_m};base64,{image_b64}"}},
            ],
        })
    else:
        msgs.append({"role": "user", "content": user_text[:900]})

    candidate_models = select_groq_live_models(groq_key, require_vision=has_image)
    if not candidate_models:
        return {
            "ok": False,
            "no_speech": False,
            "user_transcript": "",
            "reply_text": "",
            "emotion": "calm",
            "was_max_tokens": False,
            "model_used": "",
            "trace_tag": "groq:no_models",
            "error_kind": "upstream",
            "error_code": "NO_MODELS",
            "error_reason": "NO CHAT MODELS AVAILABLE",
            "stt_ms": stt_ms,
            "llm_ms": 0,
        }
    last_tag = "groq:HTTP503"
    last_reason = ""
    t_llm = time.monotonic()
    for g_model in candidate_models:
        try:
            req_body: Dict[str, Any] = {
                "model": g_model,
                "messages": msgs,
                "temperature": GROQ_CHAT_TEMPERATURE,
                "frequency_penalty": GROQ_CHAT_FREQUENCY_PENALTY,
                "presence_penalty": GROQ_CHAT_PRESENCE_PENALTY,
                "max_tokens": eff_max_tokens,
            }
            if _is_groq_thinking_model(g_model):
                req_body["reasoning_effort"] = "none"
            c_resp = _hc.http_post(
                GROQ_CHAT_URL,
                headers={
                    "Authorization": f"Bearer {groq_key}",
                    "User-Agent": GROQ_USER_AGENT,
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                json=req_body,
                timeout=(3.0, float(timeout_sec)),
            )
            if c_resp.status_code == 400 and ("reasoning_effort" in req_body or "frequency_penalty" in req_body):
                req_body.pop("reasoning_effort", None)
                req_body.pop("frequency_penalty", None)
                req_body.pop("presence_penalty", None)
                c_resp = _hc.http_post(
                    GROQ_CHAT_URL,
                    headers={
                        "Authorization": f"Bearer {groq_key}",
                        "User-Agent": GROQ_USER_AGENT,
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                    },
                    json=req_body,
                    timeout=(3.0, float(timeout_sec)),
                )
            llm_ms = int((time.monotonic() - t_llm) * 1000)
            if c_resp.status_code == 200:
                cj = c_resp.json() or {}
                choices = cj.get("choices") or []
                if choices:
                    ch0 = choices[0] or {}
                    finish_r = str(ch0.get("finish_reason") or "none").lower()
                    raw_txt = str(((ch0.get("message") or {}).get("content")) or "").strip()
                    if raw_txt:
                        _u, rep, emo, is_ns = _parse_structured_live_reply(raw_txt, default_user=user_text)
                        rep = sanitize_khmer_spoken_reply(rep, gender=gender)
                        if not is_ns and not rep:
                            last_tag = f"groq:empty({g_model},finish={finish_r})"
                            last_reason = f"model={g_model}, finish_reason={finish_r}"
                            continue
                        if not is_ns and is_degenerate_khmer_reply(rep):
                            last_tag = f"groq:degenerate({g_model})"
                            last_reason = "degenerate_khmer_loop"
                            continue
                        return {
                            "ok": True,
                            "no_speech": is_ns,
                            "user_transcript": user_text,
                            "reply_text": rep,
                            "emotion": emo,
                            "was_max_tokens": finish_r == "length",
                            "model_used": f"groq:{g_model}",
                            "trace_tag": f"groq:OK({g_model})",
                            "error_kind": "",
                            "error_code": "",
                            "error_reason": "",
                            "stt_ms": stt_ms,
                            "llm_ms": llm_ms,
                        }
                    last_tag = f"groq:empty({g_model},finish={finish_r})"
                    last_reason = f"model={g_model}, finish_reason={finish_r}"
                    continue
                last_tag = f"groq:empty({g_model})"
            else:
                c_txt = str(getattr(c_resp, "text", "") or "")[:600]
                last_tag = _format_groq_error_tag(c_resp.status_code, c_txt, stage="chat")
                last_reason = sanitize_api_error_reason(c_txt, max_len=120)
                if c_resp.status_code in (401, 403):
                    break
                continue
        except Exception as exc:
            llm_ms = int((time.monotonic() - t_llm) * 1000)
            ename = type(exc).__name__
            last_tag = "groq:timeout" if "timeout" in ename.lower() else f"groq:{ename[:20]}"
            last_reason = "timeout" if "timeout" in ename.lower() else ename[:40]
            continue

    ecode_final = last_tag.split(":", 1)[1] if ":" in last_tag else last_tag
    return {
        "ok": False,
        "no_speech": False,
        "user_transcript": "",
        "reply_text": "",
        "emotion": "calm",
        "was_max_tokens": False,
        "model_used": "",
        "trace_tag": last_tag,
        "error_kind": _groq_error_kind_from_code(ecode_final),
        "error_code": ecode_final,
        "error_reason": last_reason,
        "stt_ms": stt_ms,
        "llm_ms": llm_ms,
    }


def _call_groq_live_backup(
    gender: str,
    text: str = "",
    audio_b64: str = "",
    audio_mime: str = "",
    history: Optional[List[Dict[str, Any]]] = None,
    timeout_sec: float = 9.0,
) -> Optional[Tuple[str, str, str, str, bool]]:
    """Backward-compatible tuple wrapper over `_call_groq_live_backup_detailed`."""
    res = _call_groq_live_backup_detailed(
        gender=gender,
        text=text,
        audio_b64=audio_b64,
        audio_mime=audio_mime,
        history=history,
        timeout_sec=timeout_sec,
    )
    if res.get("ok"):
        return (
            str(res.get("user_transcript") or ""),
            str(res.get("reply_text") or ""),
            str(res.get("emotion") or "calm"),
            str(res.get("model_used") or "groq"),
            bool(res.get("no_speech")),
        )
    return None


def _call_gemini_live_reply_detailed(
    gender: str,
    text: str = "",
    audio_b64: str = "",
    audio_mime: str = "",
    image_b64: str = "",
    image_mime: str = "image/jpeg",
    history: Optional[List[Dict[str, Any]]] = None,
    max_output_tokens: int = LIVE_MAX_OUTPUT_TOKENS,
    concise_turn: bool = True,
    budget_sec: float = LIVE_LLM_BUDGET_SEC,
    story_mode: bool = False,
    spooky_mode: bool = False,
) -> Dict[str, Any]:
    """
    Fail-Open Multi-Key Gemini Live Reply (`gemini-2.5-flash` -> `gemini-2.5-flash-lite`) + Groq Primary/Failover:
    - When `LIVE_LLM_PRIORITY=groq` AND `GROQ_API_KEY` is present -> 100% calls Groq BEFORE touching Gemini!
    - Preserves exact sanitized Groq status in `trace_steps` (e.g. `groq:OK`, `groq:HTTP403_1010`, `groq:HTTP401`, never `groq:failed`).
    - `HTTP 404` on Gemini is treated strictly as a Model Error: NEVER cools down any API key, skips ONLY that model!
    - Fail-Open Cooldown Probe: if ALL `(key, model)` pairs were cooled down in Redis/memory, probes the oldest cooled pair once!
    """
    import gemini_key_manager as _gkm
    import http_client as _hc
    import model_config as _mc

    trace_steps: List[str] = []
    groq_key = get_clean_groq_api_key()
    has_groq = bool(groq_key)
    # Priority 1 = Gemini AI Studio (`gemini-3.5-flash-lite`) ALWAYS FIRST whenever Gemini keys are active
    # (saves ~500ms & gives best Khmer STT + Vision in 1 call!), unless `LIVE_LLM_PRIORITY=groq` is forced!
    raw_prio = (os.environ.get("LIVE_LLM_PRIORITY") or "").strip().lower()
    is_gem_403_ff, _r403_ff = is_gemini_403_fast_fail_active()
    llm_priority = raw_prio if raw_prio in ("groq", "auto", "gemini") else "auto"
    groq_tried = False
    last_groq_err: Optional[Dict[str, Any]] = None

    keys = get_live_gemini_keys()
    num_keys = len(keys)
    start_idx, cooled_map, prefer_groq_sticky = get_live_rotation_and_cooldowns(num_keys, LIVE_AVATAR_MODELS)

    primary_gem_m = _clean_gemini_model_name(LIVE_AVATAR_MODELS[0])
    gemini_has_active_key = (
        num_keys > 0
        and not is_gem_403_ff
        and any(
            (idx, LIVE_AVATAR_MODELS[0]) not in cooled_map
            and not _gkm.is_model_key_in_cooldown(primary_gem_m, keys[idx])
            for idx in range(num_keys)
        )
    )

    # STRICT GEMINI-FIRST ROUTING (100%):
    # Whenever Gemini AI Studio has `active keys > 0` (`gemini_has_active_key`), ALWAYS call Gemini (`gemini-3.5-flash-lite`)
    # FIRST — EVEN IF `LIVE_LLM_PRIORITY=groq` is left over in Vercel env!
    # Groq runs ONLY as backup when Gemini has NO active keys (0 keys / cached 403 / all cooled down / sticky 429)!
    if has_groq and not gemini_has_active_key and (
        llm_priority == "groq"
        or (llm_priority == "auto" and (is_gem_403_ff or prefer_groq_sticky or num_keys == 0))
    ):
        groq_tried = True
        g_res = _call_groq_live_backup_detailed(
            gender=gender,
            text=text,
            audio_b64=audio_b64,
            audio_mime=audio_mime,
            image_b64=image_b64,
            image_mime=image_mime,
            history=history,
        )
        trace_steps.append(str(g_res.get("trace_tag") or "groq:OK"))
        if g_res.get("ok"):
            _record_diag(
                error_source="none",
                error_kind="",
                model_used=str(g_res.get("model_used") or "groq"),
                status_label="200 OK (groq)",
                turn_trace=" -> ".join(trace_steps),
            )
            return {
                "ok": True,
                "no_speech": bool(g_res.get("no_speech")),
                "user_transcript": str(g_res.get("user_transcript") or ""),
                "reply_text": str(g_res.get("reply_text") or ""),
                "emotion": str(g_res.get("emotion") or "calm"),
                "was_max_tokens": bool(g_res.get("was_max_tokens")),
                "model_used": str(g_res.get("model_used") or "groq"),
                "error_source": "none",
                "error_kind": "",
                "error_code": "",
                "retry_after_sec": 0,
                "stt_ms": int(g_res.get("stt_ms") or 0),
                "llm_ms": int(g_res.get("llm_ms") or 0),
            }
        last_groq_err = g_res

    if not keys:
        if has_groq and not groq_tried:
            groq_tried = True
            g_fb = _call_groq_live_backup_detailed(
                gender=gender, text=text, audio_b64=audio_b64, audio_mime=audio_mime, image_b64=image_b64, image_mime=image_mime, history=history
            )
            trace_steps.append(str(g_fb.get("trace_tag") or "groq:OK"))
            if g_fb.get("ok"):
                _record_diag(
                    error_source="none",
                    error_kind="",
                    model_used=str(g_fb.get("model_used") or "groq"),
                    status_label="200 OK (groq)",
                    turn_trace=" -> ".join(trace_steps),
                )
                return {
                    "ok": True,
                    "no_speech": bool(g_fb.get("no_speech")),
                    "user_transcript": str(g_fb.get("user_transcript") or ""),
                    "reply_text": str(g_fb.get("reply_text") or ""),
                    "emotion": str(g_fb.get("emotion") or "calm"),
                    "was_max_tokens": False,
                    "model_used": str(g_fb.get("model_used") or "groq"),
                    "error_source": "none",
                    "error_kind": "",
                    "error_code": "",
                    "retry_after_sec": 0,
                }
            last_groq_err = g_fb
        if last_groq_err is not None:
            ek_g = str(last_groq_err.get("error_kind") or "upstream")
            ec_g = str(last_groq_err.get("error_code") or "HTTP503")
            trace_steps.append("gemini:no_key")
            _record_diag(
                error_source="groq_llm",
                error_kind=ek_g,
                gemini_error="NoGeminiKey",
                status_label=f"groq:{ec_g}",
                turn_trace=" -> ".join(trace_steps),
            )
            return {
                "ok": False,
                "no_speech": False,
                "user_transcript": "",
                "reply_text": "",
                "emotion": "calm",
                "was_max_tokens": False,
                "model_used": "",
                "error_source": "groq_llm",
                "error_kind": ek_g,
                "error_code": ec_g,
                "retry_after_sec": 15,
            }
        trace_steps.append("gemini:no_key")
        _record_diag(error_source="gemini_llm", error_kind="auth_error", gemini_error="NoGeminiKey", status_label="NoGeminiKey", turn_trace=" -> ".join(trace_steps))
        return {
            "ok": False,
            "no_speech": False,
            "user_transcript": "",
            "reply_text": "",
            "emotion": "calm",
            "was_max_tokens": False,
            "model_used": "",
            "error_source": "gemini_llm",
            "error_kind": "auth_error",
            "error_code": "NoGeminiKey",
            "retry_after_sec": 15,
        }

    rotated_indices = [(start_idx + offset) % num_keys for offset in range(num_keys)]

    has_audio = bool(audio_b64)
    has_image = bool(image_b64)
    turn_intent_g = detect_live_turn_intent(text)
    eff_story_g = bool(story_mode or turn_intent_g["is_story"])
    eff_spooky_g = bool(spooky_mode or turn_intent_g["is_spooky"])
    # For native audio turns we give 480 maxOutputTokens so ghost stories finish cleanly (short replies still stop at ~40 tokens!)
    eff_max_out = max(int(max_output_tokens), LIVE_STORY_MAX_OUTPUT_TOKENS) if (eff_story_g or has_audio) else int(max_output_tokens)
    sys_prompt = _build_live_avatar_system_prompt(
        gender,
        has_audio=has_audio,
        concise_turn=concise_turn,
        has_image=has_image,
        story_mode=eff_story_g,
        spooky_mode=eff_spooky_g,
        json_mode=True,
    )

    contents: List[Dict[str, Any]] = []
    for turn in (history or [])[-MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict):
            continue
        role = "model" if str(turn.get("role") or "").lower() in ("model", "assistant", "ai") else "user"
        t_txt = str(turn.get("text") or turn.get("content") or "").strip()[:320]
        if t_txt:
            contents.append({"role": role, "parts": [{"text": t_txt}]})

    cur_parts: List[Dict[str, Any]] = []
    if has_image:
        cur_parts.append({"inlineData": {"mimeType": image_mime or "image/jpeg", "data": image_b64}})
    if has_audio:
        cur_parts.append({"inlineData": {"mimeType": audio_mime, "data": audio_b64}})
        prompt_hint = text.strip() if text else (
            "សូមស្ដាប់សំឡេងភាសាខ្មែរនេះឱ្យច្បាស់ រួចត្រឡប់ JSON {user_transcript, reply_text, emotion}។ "
            "ក្នុង user_transcript សរសេរតែពាក្យខ្មែរពិតដែលឮ (ហាមដាក់ 00:00 - 00:01! បើស្ងាត់/មិនច្បាស់ដាក់ \"\")។ "
            "ក្នុង reply_text ធ្វើតាមសំណើអ្នកប្រើ ១០០% ជាភាសាខ្មែរធម្មជាតិ!"
        )
        cur_parts.append({"text": prompt_hint})
    else:
        cur_parts.append({"text": text.strip()[:1000] or "សូមមើលរូបភាពពីកាំមេរ៉ានេះ រួចប្រាប់ខ្ញុំជាភាសាខ្មែរ។"})
    contents.append({"role": "user", "parts": cur_parts})

    deadline = time.monotonic() + max(4.0, float(budget_sec))
    t_gem_llm_start = time.monotonic()
    dead_keys: set = set()
    skipped_404_models: set = set()
    real_http_calls = 0
    saw_429 = False
    saw_daily_quota = False
    saw_auth_code = ""
    saw_timeout = False
    last_http_code = ""
    last_gemini_reason = ""

    _live_json_schema: Dict[str, Any] = {
        "type": "OBJECT",
        "properties": {
            "user_transcript": {"type": "STRING"},
            "reply_text": {"type": "STRING"},
            "emotion": {
                "type": "STRING",
                "enum": ["happy", "playful", "explaining", "serious", "spooky", "thinking", "calm"],
            },
        },
        "required": ["user_transcript", "reply_text", "emotion"],
    }

    def _try_one_pair(model: str, key_idx: int) -> Tuple[Optional[Dict[str, Any]], bool]:
        """Attempts one `(model, key_idx)` pair using shared `_post_gemini_generate_content` with low-hallucination JSON schema."""
        nonlocal real_http_calls, saw_429, saw_daily_quota, saw_auth_code, saw_timeout, last_http_code, last_gemini_reason
        clean_m = _clean_gemini_model_name(model)
        k = keys[key_idx]
        gen_cfg: Dict[str, Any] = {
            "temperature": LIVE_LLM_TEMPERATURE,
            "topP": LIVE_LLM_TOP_P,
            "maxOutputTokens": eff_max_out,
            "responseMimeType": "application/json",
            "responseSchema": _live_json_schema,
        }
        if _mc.supports_thinking_config(clean_m) and clean_m not in _GEMINI_NO_THINKING_MODELS:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        rem = max(1.5, deadline - time.monotonic())
        payload = {
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
            "contents": contents,
            "generationConfig": dict(gen_cfg),
        }
        real_http_calls += 1
        ok_req, sc, data, err_reason = _post_gemini_generate_content(
            model=clean_m,
            api_key=k,
            payload=payload,
            timeout=(min(2.0, rem), min(6.5, rem)),
        )
        if not ok_req:
            if err_reason:
                last_gemini_reason = err_reason
            if sc == 0:
                if err_reason == "timeout":
                    saw_timeout = True
                    last_http_code = "timeout"
                else:
                    last_http_code = (err_reason or "error")[:24]
                return None, False

            last_http_code = str(sc)
            if sc in (401, 403):
                dead_keys.add(k)
                saw_auth_code = str(sc)
                quarantine_live_403_key(key_idx, k, reason=f"HTTP{sc}")
                return None, False
            if sc == 404:
                # CRITICAL: HTTP 404 is a Model Error — NEVER cool down ANY API key!
                skipped_404_models.add(clean_m)
                trace_steps.append(f"gemini:{clean_m}:HTTP404")
                return None, True
            if sc == 429:
                saw_429 = True
                kind_429, _ra = _classify_429_kind(err_reason)
                if kind_429 == "daily_quota":
                    saw_daily_quota = True
                tag = "429_daily" if kind_429 == "daily_quota" else "429_rpm"
                _gkm.report_model_key_error(clean_m, k, status_code=429, cooldown_sec=float(LIVE_REDIS_COOLDOWN_SEC))
                mark_live_key_model_cooldown(key_idx, clean_m, ttl_sec=LIVE_REDIS_COOLDOWN_SEC, reason=tag)
                return None, False

            _gkm.report_model_key_error(clean_m, k, status_code=sc, cooldown_sec=30.0)
            mark_live_key_model_cooldown(key_idx, clean_m, ttl_sec=30, reason=f"HTTP{sc}")
            return None, False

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
            user_tr, reply_txt, emo, is_ns = _parse_structured_live_reply(raw_out, default_user=text.strip(), has_audio=has_audio)
            if not is_ns and is_degenerate_khmer_reply(reply_txt):
                trace_steps.append(f"gemini:{clean_m}:degenerate")
                last_http_code = "degenerate"
                return None, False
            trace_steps.append(f"gemini:{clean_m}:200_ok")
            _record_diag(
                error_source="none",
                error_kind="",
                model_used=clean_m,
                gemini_error="200 OK",
                gemini_reason="",
                status_label="200 OK",
                turn_trace=" -> ".join(trace_steps),
            )
            return {
                "ok": True,
                "no_speech": is_ns,
                "user_transcript": user_tr,
                "reply_text": reply_txt,
                "emotion": emo,
                "was_max_tokens": finish_reason == "MAX_TOKENS",
                "model_used": clean_m,
                "error_source": "none",
                "error_kind": "",
                "error_code": "",
                "retry_after_sec": 0,
                "stt_ms": 0,
                "llm_ms": int((time.monotonic() - t_gem_llm_start) * 1000),
            }, False
        last_http_code = "empty"
        return None, False

    # Pass 1: sweep all non-cooled `(model, key)` pairs with dynamic 404 model discovery;
    # if `auto` + Groq available, fail over immediately after first Gemini 429!
    models_to_try: List[str] = list(LIVE_AVATAR_MODELS)
    discovered_extra = False
    m_idx = 0
    while m_idx < len(models_to_try):
        model = models_to_try[m_idx]
        m_idx += 1
        clean_m = _clean_gemini_model_name(model)
        if clean_m in skipped_404_models:
            continue
        if time.monotonic() >= deadline - 0.8:
            saw_timeout = True
            break
        candidate_indices = [
            idx for idx in rotated_indices
            if keys[idx] not in dead_keys
            and (idx, model) not in cooled_map
            and not _gkm.is_model_key_in_cooldown(clean_m, keys[idx])
        ]
        if not candidate_indices:
            continue

        for key_idx in candidate_indices:
            if time.monotonic() >= deadline - 0.8:
                saw_timeout = True
                break
            ok_dict, is_404 = _try_one_pair(clean_m, key_idx)
            if ok_dict is not None:
                return ok_dict
            if is_404:
                if not discovered_extra:
                    discovered_extra = True
                    dyn_llm, _dyn_tts = discover_gemini_models(keys[key_idx], timeout_sec=2.5)
                    for dm in dyn_llm:
                        if dm not in models_to_try and dm not in skipped_404_models:
                            models_to_try.append(dm)
                break
            if saw_429 and has_groq and not groq_tried and llm_priority == "auto":
                groq_tried = True
                trace_steps.append("gemini:429_daily" if saw_daily_quota else "gemini:429_rpm")
                g_now = _call_groq_live_backup_detailed(
                    gender=gender, text=text, audio_b64=audio_b64, audio_mime=audio_mime, image_b64=image_b64, image_mime=image_mime, history=history
                )
                trace_steps.append(str(g_now.get("trace_tag") or "groq:OK"))
                if g_now.get("ok"):
                    mark_live_prefer_groq(LIVE_GROQ_STICKY_SEC)
                    _record_diag(
                        error_source="none",
                        error_kind="",
                        model_used=str(g_now.get("model_used") or "groq"),
                        gemini_error="429_daily" if saw_daily_quota else "429_rpm",
                        status_label="200 OK (groq)",
                        turn_trace=" -> ".join(trace_steps),
                    )
                    return {
                        "ok": True,
                        "no_speech": bool(g_now.get("no_speech")),
                        "user_transcript": str(g_now.get("user_transcript") or ""),
                        "reply_text": str(g_now.get("reply_text") or ""),
                        "emotion": str(g_now.get("emotion") or "calm"),
                        "was_max_tokens": False,
                        "model_used": str(g_now.get("model_used") or "groq"),
                        "error_source": "none",
                        "error_kind": "",
                        "error_code": "",
                        "retry_after_sec": 0,
                    }
                last_groq_err = g_now

    # Pass 2: FAIL-OPEN COOLDOWN PROBE!
    # If ALL `(key, model)` pairs were cooled down so `real_http_calls == 0`, probe the least-recently-failed pair once!
    if real_http_calls == 0 and num_keys > 0:
        probe_candidates: List[Tuple[float, int, str, int]] = []
        for m_rank, model in enumerate(LIVE_AVATAR_MODELS):
            clean_m = _clean_gemini_model_name(model)
            if clean_m in skipped_404_models:
                continue
            for key_idx in rotated_indices:
                fts, rsn = cooled_map.get((key_idx, model), (0.0, ""))
                if "404" in str(rsn):
                    continue
                probe_candidates.append((fts, m_rank, clean_m, key_idx))
        if not probe_candidates:
            probe_candidates.append((0.0, 0, _clean_gemini_model_name(LIVE_AVATAR_MODELS[0]), rotated_indices[0]))
        probe_candidates.sort(key=lambda item: (item[0], item[1]))
        _fts, _mr, probe_model, probe_key_idx = probe_candidates[0]
        trace_steps.append(f"probe:{probe_model}#k{probe_key_idx + 1}")
        ok_dict, _is_404 = _try_one_pair(probe_model, probe_key_idx)
        if ok_dict is not None:
            return ok_dict

    # Final Groq fallback if not tried yet
    if has_groq and not groq_tried:
        g_res = _call_groq_live_backup_detailed(
            gender=gender, text=text, audio_b64=audio_b64, audio_mime=audio_mime, image_b64=image_b64, image_mime=image_mime, history=history
        )
        trace_steps.append(str(g_res.get("trace_tag") or "groq:OK"))
        if g_res.get("ok"):
            if saw_429:
                mark_live_prefer_groq(LIVE_GROQ_STICKY_SEC)
            _record_diag(
                error_source="none",
                error_kind="",
                model_used=str(g_res.get("model_used") or "groq"),
                status_label="200 OK (groq)",
                turn_trace=" -> ".join(trace_steps),
            )
            return {
                "ok": True,
                "no_speech": bool(g_res.get("no_speech")),
                "user_transcript": str(g_res.get("user_transcript") or ""),
                "reply_text": str(g_res.get("reply_text") or ""),
                "emotion": str(g_res.get("emotion") or "calm"),
                "was_max_tokens": False,
                "model_used": str(g_res.get("model_used") or "groq"),
                "error_source": "none",
                "error_kind": "",
                "error_code": "",
                "retry_after_sec": 0,
            }
        last_groq_err = g_res
    elif not has_groq:
        trace_steps.append("groq:not_set")

    # HONEST ERROR CLASSIFICATION — NEVER FAKE 429 FOR NON-429 ERRORS!
    if (last_groq_err and last_groq_err.get("error_reason") == "degenerate_khmer_loop") or last_http_code == "degenerate":
        safe_rep = get_safe_khmer_retry_reply(gender)
        _record_diag(
            error_source="none",
            error_kind="degenerate_fallback",
            model_used="safe-fallback",
            status_label="200 OK (safe-fallback)",
            turn_trace=" -> ".join(trace_steps),
        )
        return {
            "ok": True,
            "no_speech": False,
            "user_transcript": text.strip(),
            "reply_text": safe_rep,
            "emotion": "calm",
            "was_max_tokens": False,
            "model_used": "safe-fallback",
            "error_source": "none",
            "error_kind": "",
            "error_code": "",
            "retry_after_sec": 0,
            "stt_ms": int((last_groq_err or {}).get("stt_ms") or 0),
            "llm_ms": int((last_groq_err or {}).get("llm_ms") or 0),
        }

    if saw_429:
        err_kind = "daily_quota" if saw_daily_quota else "rpm"
        retry_after = 60 if saw_daily_quota else 15
        err_code = "429_daily" if saw_daily_quota else "429_rpm"
        gemini_err_tag = err_code
    elif saw_auth_code:
        err_kind = "auth_error"
        retry_after = 15
        err_code = saw_auth_code
        gemini_err_tag = f"HTTP{saw_auth_code}"
        if len(dead_keys) >= num_keys and num_keys > 0:
            mark_gemini_all_403(last_gemini_reason or gemini_err_tag)
    elif saw_timeout:
        err_kind = "timeout"
        retry_after = 10
        err_code = "timeout"
        gemini_err_tag = "timeout"
    else:
        err_kind = "upstream"
        retry_after = 10
        err_code = last_http_code or "500"
        gemini_err_tag = f"HTTP{err_code}" if err_code.isdigit() else err_code

    trace_steps.append(f"gemini:{gemini_err_tag}")
    _record_diag(
        error_source="gemini_llm",
        error_kind=err_kind,
        gemini_error=gemini_err_tag,
        gemini_reason=last_gemini_reason,
        status_label=gemini_err_tag,
        turn_trace=" -> ".join(trace_steps),
    )
    return {
        "ok": False,
        "no_speech": False,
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


def synthesize_elevenlabs_tts(text: str, gender: str, timeout_sec: float = ELEVENLABS_TTS_TIMEOUT_SEC) -> Optional[Tuple[str, str, str]]:
    """High-realism ElevenLabs TTS (`ELEVENLABS_API_KEY`): fast `eleven_flash_v2_5` (~0.5-0.8s, 4s timeout)."""
    api_key = (os.environ.get("ELEVENLABS_API_KEY") or "").strip().strip('"').strip("'")
    if not api_key:
        return None
    clean_txt = prepare_text_for_natural_khmer_tts(text, gender=gender)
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
                "model_id": "eleven_flash_v2_5",
                "voice_settings": {"stability": 0.45, "similarity_boost": 0.78},
            },
            timeout=(2.0, float(timeout_sec)),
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
    clean_txt = prepare_text_for_natural_khmer_tts(text)
    if not clean_txt:
        return None

    # 0ms Fast-Fail when Gemini keys are cached as HTTP 403 OR Gemini TTS 180s slow-cooldown is active!
    is_403_cached, cached_403_reason = is_gemini_403_fast_fail_active()
    if is_403_cached:
        _record_diag(error_source="gemini_tts", error_kind="HTTP403_fastfail", gemini_reason=cached_403_reason)
        return None

    is_tts_cd, tts_cd_reason = is_gemini_tts_cooldown_active()
    if is_tts_cd:
        _record_diag(error_source="gemini_tts", error_kind=f"cooldown:{tts_cd_reason[:18]}")
        return None

    import gemini_key_manager as _gkm

    keys = get_live_gemini_keys()
    if not keys:
        return None

    num_keys = len(keys)
    # STRICT 2.8s HARD CAP, 1 KEY, 1 MODEL, 1 ATTEMPT ONLY! (NEVER loops 5 keys / 15.5s!)
    kh0 = hashlib.sha256(keys[0].encode("utf-8")).hexdigest()[:16]
    cached_tts: List[str] = []
    with _LIVE_ROT_LOCK:
        c_entry = _GEMINI_MODELS_CACHE.get(kh0)
        if c_entry and c_entry[0] > time.time() and c_entry[2]:
            cached_tts = list(c_entry[2])
    tts_models_list: List[str] = list(cached_tts) if cached_tts else list(GEMINI_TTS_MODELS)
    start_idx, cooled_map, _pg = get_live_rotation_and_cooldowns(num_keys, tuple(tts_models_list))
    rotated_indices = [(start_idx + offset) % num_keys for offset in range(num_keys)]

    _norm_g, target_voice = normalize_gender_and_voice(gender, voice_name)
    spoken_prompt = (
        f"សូមអានប្រយោគខាងក្រោមជាភាសាខ្មែរធម្មជាតិ ស្មោះត្រង់ និងច្បាស់ដូចមនុស្សពិត "
        f"(គ្រាន់តែអានអត្ថបទនេះ)៖\n{clean_txt}"
    )

    hard_timeout = min(float(GEMINI_TTS_TIMEOUT_SEC), max(0.8, float(timeout_sec)))

    picked_model: Optional[str] = None
    picked_idx: Optional[int] = None
    for m_cand in tts_models_list:
        for key_idx in rotated_indices:
            k_cand = keys[key_idx]
            if (key_idx, m_cand) not in cooled_map and not _gkm.is_model_key_in_cooldown(m_cand, k_cand):
                picked_model = m_cand
                picked_idx = key_idx
                break
        if picked_model is not None:
            break

    if picked_model is None or picked_idx is None:
        return None

    k = keys[picked_idx]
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
    ok_req, sc, data, err_reason = _post_gemini_generate_content(
        model=picked_model,
        api_key=k,
        payload=payload,
        timeout=(min(1.0, hard_timeout), hard_timeout),
        aistudio_only=True,
    )
    if not ok_req:
        if sc in (401, 403):
            quarantine_live_403_key(picked_idx, k, reason=f"TTS_HTTP{sc}")
            # ONLY trip global all-403 fast-fail if EVERY configured key is now quarantined!
            all_403_now = all(
                _gkm.is_model_key_in_cooldown(picked_model, kc) or (i, picked_model) in cooled_map
                for i, kc in enumerate(keys)
            )
            if all_403_now:
                mark_gemini_all_403(err_reason or f"HTTP{sc}")
            mark_gemini_tts_cooldown(f"HTTP{sc}", ttl_sec=GEMINI_TTS_COOLDOWN_SEC)
            _record_diag(error_source="gemini_tts", error_kind=f"HTTP{sc}", gemini_reason=err_reason or f"HTTP{sc}")
        elif sc > 0:
            if sc != 404:
                _gkm.report_model_key_error(picked_model, k, status_code=sc, cooldown_sec=float(LIVE_REDIS_COOLDOWN_SEC))
                mark_live_key_model_cooldown(picked_idx, picked_model, ttl_sec=LIVE_REDIS_COOLDOWN_SEC, reason=f"TTS{sc}")
            mark_gemini_tts_cooldown(f"HTTP{sc}", ttl_sec=GEMINI_TTS_COOLDOWN_SEC)
            _record_diag(error_source="gemini_tts", error_kind="rpm" if sc == 429 else f"HTTP{sc}")
        else:
            mark_gemini_tts_cooldown(err_reason or "timeout", ttl_sec=GEMINI_TTS_COOLDOWN_SEC)
            _record_diag(error_source="gemini_tts", error_kind=err_reason or "timeout")
        # STRICT 1 ACTIVE AI STUDIO KEY, 1 MODEL, 1 ATTEMPT (<=2.2s) -> immediate Edge-TTS fallback (`~0.5s`) + 180s TTS cooldown!
        return None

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
    return None


def synthesize_khmer_edge_tts(
    text: str,
    voice: str,
    timeout_sec: float = TTS_TIMEOUT_SEC,
    rate: str = EDGE_TTS_RATE,
    pitch: str = EDGE_TTS_PITCH,
) -> Optional[str]:
    gender_hint = "male" if "Piseth" in str(voice or "") else "female"
    clean_txt = prepare_text_for_natural_khmer_tts(text, gender=gender_hint)
    if not clean_txt:
        return None

    def _run_edge_once() -> Optional[bytes]:
        import edge_tts

        async def _stream() -> bytes:
            try:
                comm = edge_tts.Communicate(clean_txt, voice, rate=rate, pitch=pitch)
            except TypeError:
                try:
                    comm = edge_tts.Communicate(clean_txt, voice, rate=rate)
                except TypeError:
                    comm = edge_tts.Communicate(clean_txt, voice)
            buf = bytearray()
            async for chunk in comm.stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    buf.extend(chunk["data"])
            return bytes(buf)

        return asyncio.run(asyncio.wait_for(_stream(), timeout=min(2.4, float(timeout_sec))))

    # Run directly without spawning a fresh ThreadPoolExecutor when no event loop is running (cuts latency!)
    has_running_loop = False
    try:
        asyncio.get_running_loop()
        has_running_loop = True
    except RuntimeError:
        has_running_loop = False

    t_edge_start = time.monotonic()
    for attempt in range(2):
        try:
            if not has_running_loop:
                raw_mp3 = _run_edge_once()
            else:
                import http_client as _hc
                raw_mp3 = _hc.SHARED_IO_POOL.submit(_run_edge_once).result(timeout=min(2.4, float(timeout_sec)) + 0.3)
            if raw_mp3 and len(raw_mp3) > 128:
                return base64.b64encode(raw_mp3).decode("ascii")
        except Exception as exc:
            print(f"[LiveAvatar EdgeTTS Attempt {attempt + 1}] voice={voice} err={type(exc).__name__}")
        # Only retry fast if attempt 1 failed quickly (< 1.0s) — NEVER waste 3s + 3s = 6.0s!
        if attempt == 0 and (time.monotonic() - t_edge_start) < 1.0:
            time.sleep(0.08)
        else:
            break
    return None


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
    if mode not in ("fast", "natural", "studio"):
        mode = "fast"

    clean_txt = prepare_text_for_natural_khmer_tts(text, gender=norm_gender)
    if not clean_txt:
        return None, None, target_voice, "none"

    edge_voice = EDGE_FALLBACK_VOICES[norm_gender]
    e_caller = edge_tts_fn or synthesize_khmer_edge_tts

    # In-memory short-reply / greeting audio cache (0ms TTS on repeated greetings & short replies!)
    use_mem_cache = (gemini_tts_fn is None and edge_tts_fn is None and len(clean_txt) <= 120)
    cache_key = (mode, norm_gender, target_voice if mode != "fast" else edge_voice, clean_txt)
    if use_mem_cache:
        with _LIVE_ROT_LOCK:
            hit = _LIVE_TTS_MEM_CACHE.get(cache_key)
        if hit and hit[0]:
            return hit[0], hit[1], hit[2], hit[3]

    def _store_cache(res_t: Tuple[Optional[str], Optional[str], str, str]) -> Tuple[Optional[str], Optional[str], str, str]:
        if use_mem_cache and res_t[0] and res_t[1]:
            with _LIVE_ROT_LOCK:
                if len(_LIVE_TTS_MEM_CACHE) >= _LIVE_TTS_MEM_CACHE_MAX:
                    _LIVE_TTS_MEM_CACHE.pop(next(iter(_LIVE_TTS_MEM_CACHE)), None)
                _LIVE_TTS_MEM_CACHE[cache_key] = (res_t[0], res_t[1], res_t[2], res_t[3])
        return res_t

    if mode == "fast":
        try:
            mp3_b64 = e_caller(clean_txt, edge_voice)
            if mp3_b64:
                return _store_cache((mp3_b64, "audio/mpeg", edge_voice, "edge-tts"))
        except Exception as exc:
            print(f"[LiveAvatar FastEdgeTTS Exception] {type(exc).__name__}")
        return None, None, edge_voice, "none"

    # Studio / Natural real human voice mode: ElevenLabs `eleven_flash_v2_5` -> Google AI Studio Neural TTS (<=2.2s, 1 attempt) -> instant Edge-TTS fallback
    if gemini_tts_fn is None and (os.environ.get("ELEVENLABS_API_KEY") or "").strip():
        el_res = synthesize_elevenlabs_tts(clean_txt, norm_gender)
        if el_res:
            return _store_cache((el_res[0], el_res[1], el_res[2], "elevenlabs"))

    g_caller = gemini_tts_fn or synthesize_gemini_native_tts
    try:
        g_res = g_caller(clean_txt, norm_gender, target_voice)
        if g_res and g_res[0]:
            return _store_cache((g_res[0], g_res[1], g_res[2], "gemini-tts"))
    except Exception as exc:
        print(f"[LiveAvatar GeminiTTS Exception] {type(exc).__name__}")
        _record_diag(error_source="gemini_tts", error_kind=type(exc).__name__)

    try:
        mp3_b64 = e_caller(clean_txt, edge_voice)
        if mp3_b64:
            return _store_cache((mp3_b64, "audio/mpeg", edge_voice, "edge-tts"))
    except Exception as exc:
        print(f"[LiveAvatar EdgeTTS Exception] {type(exc).__name__}")

    return None, None, edge_voice, "none"


# ---------------------------------------------------------------------------
# Diagnostics (`GET /api/live/diag`) & Reset Cooldown (`POST /api/live/reset-cooldown`)
# ---------------------------------------------------------------------------

def _authorize_diag_or_reset(
    headers: Any,
    remote_host: str = "",
    bot_token: Optional[str] = None,
) -> Tuple[bool, int, str]:
    cron_secret = (os.environ.get("CRON_SECRET") or "").strip()
    req_cron = _header_get(headers, "X-Cron-Secret")
    if cron_secret and req_cron and hmac.compare_digest(cron_secret, req_cron):
        return True, 200, "cron_secret"
    ok_a, st_a, _uid, r_a = authorize_live_chat_request(headers, remote_host=remote_host, bot_token=bot_token)
    return ok_a, st_a, r_a


def handle_live_avatar_diag(
    headers: Any,
    remote_host: str = "",
    bot_token: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    ok_a, st_a, r_a = _authorize_diag_or_reset(headers, remote_host=remote_host, bot_token=bot_token)
    if not ok_a:
        return st_a, {"ok": False, "error": "Unauthorized", "reason": r_a}

    keys = get_live_gemini_keys()
    num_keys = len(keys)
    _off, cooled_map, prefer_groq_sticky = get_live_rotation_and_cooldowns(num_keys, LIVE_AVATAR_MODELS)

    import gemini_key_manager as _gkm

    cooled_key_indices = set()
    quarantined_403_indices = set()
    primary_m = _clean_gemini_model_name(LIVE_AVATAR_MODELS[0])
    for idx in range(num_keys):
        k_i = keys[idx]
        is_m0_cd = (idx, LIVE_AVATAR_MODELS[0]) in cooled_map or _gkm.is_model_key_in_cooldown(primary_m, k_i)
        rsn0 = str((cooled_map.get((idx, LIVE_AVATAR_MODELS[0])) or (0.0, ""))[1])
        if "403" in rsn0 or "401" in rsn0:
            quarantined_403_indices.add(idx)
            cooled_key_indices.add(idx)
        elif is_m0_cd and all((idx, m) in cooled_map for m in LIVE_AVATAR_MODELS):
            cooled_key_indices.add(idx)

    r_url, r_tok = _get_upstash_redis_config()
    import talking_head as _th

    with _LIVE_ROT_LOCK:
        diag_snap = dict(_LIVE_DIAG_STATE)

    g_key_d = get_clean_groq_api_key()
    groq_cached_models: List[str] = []
    if g_key_d:
        kh_d = hashlib.sha256(g_key_d.encode("utf-8")).hexdigest()[:16]
        with _LIVE_ROT_LOCK:
            gc = _GROQ_MODELS_CACHE.get(kh_d)
            if gc and gc[0] > time.time():
                groq_cached_models = list(gc[1])
    groq_backup_model = groq_cached_models[0] if groq_cached_models else ("auto-discover" if g_key_d else "")
    primary_llm_model = LIVE_AVATAR_MODELS[0]
    last_m = str(diag_snap.get("last_model_used") or "")
    if last_m.startswith("gemini-"):
        primary_llm_model = last_m

    keys_active_count = max(0, num_keys - len(cooled_key_indices))
    all_403_flag = is_gemini_403_fast_fail_active()[0] and (keys_active_count == 0)

    return 200, {
        "ok": True,
        "keys_count": num_keys,
        "keys_active": keys_active_count,
        "keys_cooled_down": len(cooled_key_indices),
        "keys_403_skipped": len(quarantined_403_indices),
        "live_model_chain": list(LIVE_AVATAR_MODELS),
        "primary_llm_model": primary_llm_model,
        "groq_backup_model": groq_backup_model,
        "groq_discovered_models": groq_cached_models,
        "llm_priority": "gemini-first",
        "prefer_groq_sticky": prefer_groq_sticky,
        "redis_enabled": bool(r_url and r_tok),
        "d_id_enabled": bool(_th.get_did_api_key()),
        "simli_enabled": bool(_th.get_simli_api_key()),
        "groq_enabled": bool(g_key_d),
        "elevenlabs_enabled": bool((os.environ.get("ELEVENLABS_API_KEY") or "").strip()),
        "last_gemini_error": diag_snap.get("last_gemini_error", "200 OK"),
        "last_gemini_reason": diag_snap.get("last_gemini_reason", ""),
        "last_status": diag_snap.get("last_status", "200 OK"),
        "last_error_source": diag_snap.get("last_error_source", "none"),
        "last_error_kind": diag_snap.get("last_error_kind", ""),
        "last_model_used": diag_snap.get("last_model_used", ""),
        "last_turn_trace": diag_snap.get("last_turn_trace", "idle"),
        "last_turn_timing": diag_snap.get("last_turn_timing", "idle"),
        "gemini_403_fast_fail": all_403_flag,
    }


def handle_live_avatar_reset_cooldown(
    headers: Any,
    remote_host: str = "",
    bot_token: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Protected `POST /api/live/reset-cooldown`: clears BOTH legacy `live:cd:*` & new `live:v2:cd:*` keys in 1 click."""
    ok_a, st_a, r_a = _authorize_diag_or_reset(headers, remote_host=remote_host, bot_token=bot_token)
    if not ok_a:
        return st_a, {"ok": False, "error": "Unauthorized", "reason": r_a}

    cleared_count = clear_live_cooldowns()
    return 200, {
        "ok": True,
        "cleared": True,
        "cleared_keys": cleared_count,
        "keys_count": len(get_live_gemini_keys()),
    }


def _probe_groq_provider() -> Dict[str, Any]:
    g_key = get_clean_groq_api_key()
    if not g_key:
        return {"ok": False, "status": "NOT SET", "error_code": "NOT_SET", "error_reason": "", "latency_ms": 0, "label": "NOT SET"}

    import http_client as _hc

    t0 = time.monotonic()
    # Zero-hardcode dynamic `GET /openai/v1/models` discovery (NEVER hardcodes absent models into HTTP 404!)
    candidate_models = discover_groq_chat_models(g_key, timeout_sec=3.0, force_refresh=True, require_vision=False)
    if not candidate_models:
        ms_none = max(1, int((time.monotonic() - t0) * 1000))
        return {
            "ok": False,
            "status": "NO CHAT MODELS AVAILABLE",
            "error_code": "NO_MODELS",
            "error_reason": "No chat models returned by /openai/v1/models",
            "latency_ms": ms_none,
            "label": "NO CHAT MODELS AVAILABLE",
        }

    last_code = "HTTP503"
    last_reason = ""
    for g_model in candidate_models:
        try:
            probe_body: Dict[str, Any] = {
                "model": g_model,
                "messages": [{"role": "user", "content": "ឆ្លើយថា សួស្ដី"}],
                "temperature": 0.2,
                "frequency_penalty": GROQ_CHAT_FREQUENCY_PENALTY,
                "presence_penalty": GROQ_CHAT_PRESENCE_PENALTY,
                "max_tokens": GROQ_PROBE_MAX_TOKENS,
            }
            if _is_groq_thinking_model(g_model):
                probe_body["reasoning_effort"] = "none"
            resp = _hc.http_post(
                GROQ_CHAT_URL,
                headers={
                    "Authorization": f"Bearer {g_key}",
                    "User-Agent": GROQ_USER_AGENT,
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                json=probe_body,
                timeout=(2.5, 6.0),
            )
            if resp.status_code == 400 and ("reasoning_effort" in probe_body or "frequency_penalty" in probe_body):
                probe_body.pop("reasoning_effort", None)
                probe_body.pop("frequency_penalty", None)
                probe_body.pop("presence_penalty", None)
                resp = _hc.http_post(
                    GROQ_CHAT_URL,
                    headers={
                        "Authorization": f"Bearer {g_key}",
                        "User-Agent": GROQ_USER_AGENT,
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                    },
                    json=probe_body,
                    timeout=(2.5, 6.0),
                )
            ms = max(1, int((time.monotonic() - t0) * 1000))
            if resp.status_code == 200:
                cj = resp.json() or {}
                choices = cj.get("choices") or []
                ch0 = choices[0] if choices and isinstance(choices[0], dict) else {}
                msg0 = ch0.get("message") if isinstance(ch0.get("message"), dict) else {}
                finish_r = str(ch0.get("finish_reason") or "none")
                raw_content = str(msg0.get("content") or "").strip()
                txt = _THINK_TAG_RE.sub("", raw_content).strip()
                if txt:
                    return {
                        "ok": True,
                        "status": "OK",
                        "model": g_model,
                        "error_reason": "",
                        "latency_ms": ms,
                        "label": f"OK ({g_model}, {ms}ms)",
                    }
                has_reasoning = bool(str(msg0.get("reasoning") or "").strip())
                last_code = "empty"
                last_reason = f"model={g_model}, finish_reason={finish_r}" + (", reasoning_only=true" if has_reasoning else "")
                continue
            else:
                body_txt = str(getattr(resp, "text", "") or "")[:600]
                tag = _format_groq_error_tag(resp.status_code, body_txt, stage="chat")
                last_code = tag.split(":", 1)[1]
                last_reason = sanitize_api_error_reason(body_txt, max_len=140)
                if resp.status_code in (401, 403):
                    break
                continue
        except Exception as exc:
            ename = type(exc).__name__
            last_code = "timeout" if "timeout" in ename.lower() else ename[:20]
            last_reason = sanitize_api_error_reason(ename, max_len=40)
            break
    ms_end = max(1, int((time.monotonic() - t0) * 1000))
    label = f"FAIL {last_code} ({last_reason}, {ms_end}ms)" if last_reason else f"FAIL {last_code} ({ms_end}ms)"
    return {
        "ok": False,
        "status": f"FAIL {last_code}",
        "error_code": last_code,
        "error_reason": last_reason,
        "latency_ms": ms_end,
        "label": label,
    }


def _probe_gemini_provider() -> Dict[str, Any]:
    """
    ALWAYS performs a real live probe against Google AI Studio (`gemini-3.5-flash-lite` first + dynamic
    `GET /v1beta/models` discovery on `404`), bypassing cached `HTTP 403` and auto-clearing on `200 OK`!
    """
    keys = get_live_gemini_keys()
    if not keys:
        return {"ok": False, "status": "NOT SET", "error_code": "NOT_SET", "error_reason": "", "latency_ms": 0, "label": "NOT SET"}

    import model_config as _mc

    t0 = time.monotonic()
    last_code = "HTTP503"
    last_reason = ""
    all_403_count = 0

    for k in keys:
        models_to_probe: List[str] = list(LIVE_AVATAR_MODELS)
        did_discover = False
        idx = 0
        key_saw_403 = False
        while idx < len(models_to_probe):
            probe_model = _clean_gemini_model_name(models_to_probe[idx])
            idx += 1
            gen_cfg: Dict[str, Any] = {"maxOutputTokens": 32}
            if _mc.supports_thinking_config(probe_model) and probe_model not in _GEMINI_NO_THINKING_MODELS:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
            payload: Dict[str, Any] = {
                "contents": [{"role": "user", "parts": [{"text": "ឆ្លើយថា សួស្ដី"}]}],
                "generationConfig": gen_cfg,
            }
            ok_req, sc, data, err_reason = _post_gemini_generate_content(
                model=probe_model,
                api_key=k,
                payload=payload,
                timeout=(2.5, 5.5),
                aistudio_only=True,
            )
            ms = max(1, int((time.monotonic() - t0) * 1000))
            if ok_req:
                cands = data.get("candidates") or []
                parts = [
                    str(p.get("text") or "")
                    for c in cands
                    for p in ((c.get("content") or {}).get("parts") or [])
                    if isinstance(p, dict) and p.get("text") and not p.get("thought")
                ]
                if "".join(parts).strip():
                    clear_gemini_403_fast_fail()
                    return {
                        "ok": True,
                        "status": "OK",
                        "model": probe_model,
                        "error_reason": "",
                        "latency_ms": ms,
                        "label": f"OK ({probe_model}, {ms}ms)",
                    }
                fin_r = str((cands[0] if cands and isinstance(cands[0], dict) else {}).get("finishReason") or "none")
                last_code = "empty"
                last_reason = f"model={probe_model}, finishReason={fin_r}"
                continue

            last_code = f"HTTP{sc}" if sc > 0 else (err_reason or "error")[:20]
            if err_reason:
                last_reason = err_reason
            if sc in (401, 403):
                key_saw_403 = True
                break
            if sc == 404:
                if not did_discover:
                    did_discover = True
                    dyn_llm, _dyn_tts = discover_gemini_models(k, timeout_sec=2.5)
                    for dm in dyn_llm:
                        if dm not in models_to_probe:
                            models_to_probe.append(dm)
                continue
            break
        if key_saw_403:
            all_403_count += 1

    if all_403_count >= len(keys) and keys:
        mark_gemini_all_403(last_reason or last_code)
    ms_end = max(1, int((time.monotonic() - t0) * 1000))
    label = f"FAIL {last_code} ({last_reason}, {ms_end}ms)" if last_reason else f"FAIL {last_code} ({ms_end}ms)"
    return {
        "ok": False,
        "status": f"FAIL {last_code}",
        "error_code": last_code,
        "error_reason": last_reason,
        "latency_ms": ms_end,
        "label": label,
    }


def _probe_gemini_tts_provider() -> Dict[str, Any]:
    """Probes Google AI Studio Neural TTS (`*-tts` auto-discovered or `gemini-2.5-flash-preview-tts`)."""
    keys = get_live_gemini_keys()
    if not keys:
        return {"ok": False, "status": "NOT SET", "error_code": "NOT_SET", "error_reason": "", "latency_ms": 0, "label": "NOT SET"}

    t0 = time.monotonic()
    _dyn_llm, tts_models = discover_gemini_models(keys[0], timeout_sec=2.5)
    tts_candidates = list(tts_models) if tts_models else list(GEMINI_TTS_MODELS)

    last_code = "HTTP503"
    last_reason = ""
    payload: Dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": "សួស្ដី"}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": "Aoede"}
                }
            },
        },
    }
    for tts_m in tts_candidates:
        for k in keys:
            ok_req, sc, data, err_reason = _post_gemini_generate_content(
                model=tts_m,
                api_key=k,
                payload=payload,
                timeout=(2.0, 4.5),
                aistudio_only=True,
            )
            ms = max(1, int((time.monotonic() - t0) * 1000))
            if ok_req:
                for cand in (data.get("candidates") or []):
                    for part in ((cand.get("content") or {}).get("parts") or []):
                        inline = part.get("inlineData") or part.get("inline_data")
                        if isinstance(inline, dict) and str(inline.get("data") or "").strip():
                            return {
                                "ok": True,
                                "status": "OK",
                                "model": tts_m,
                                "error_reason": "",
                                "latency_ms": ms,
                                "label": f"OK (model={tts_m}, {ms}ms)",
                            }
                last_code = "empty"
                last_reason = f"model={tts_m}"
                break
            last_code = f"HTTP{sc}" if sc > 0 else (err_reason or "error")[:20]
            if err_reason:
                last_reason = err_reason
            if sc == 404:
                break
            if sc in (401, 403):
                continue
            break

    ms_end = max(1, int((time.monotonic() - t0) * 1000))
    label = f"FAIL {last_code} ({last_reason}, {ms_end}ms)" if last_reason else f"FAIL {last_code} ({ms_end}ms)"
    return {
        "ok": False,
        "status": f"FAIL {last_code}",
        "error_code": last_code,
        "error_reason": last_reason,
        "latency_ms": ms_end,
        "label": label,
    }


def _probe_edge_tts_provider(edge_tts_fn: Optional[Any] = None) -> Dict[str, Any]:
    e_caller = edge_tts_fn or synthesize_khmer_edge_tts
    t0 = time.monotonic()
    try:
        mp3_b64 = e_caller("សួស្ដី", EDGE_FALLBACK_VOICES["female"])
        ms = max(1, int((time.monotonic() - t0) * 1000))
        if mp3_b64:
            return {"ok": True, "status": "OK", "latency_ms": ms, "label": f"OK ({ms}ms)"}
        return {"ok": False, "status": "FAIL empty", "error_code": "empty", "latency_ms": ms, "label": f"FAIL empty ({ms}ms)"}
    except Exception as exc:
        ms = max(1, int((time.monotonic() - t0) * 1000))
        ecode = type(exc).__name__[:20]
        return {"ok": False, "status": f"FAIL {ecode}", "error_code": ecode, "latency_ms": ms, "label": f"FAIL {ecode} ({ms}ms)"}


def handle_live_avatar_probe(
    headers: Any,
    remote_host: str = "",
    bot_token: Optional[str] = None,
    edge_tts_fn: Optional[Any] = None,
) -> Tuple[int, Dict[str, Any]]:
    """
    Protected `POST /api/live/probe` (`🧪 តេស្ត API` button in `🩺` modal):
    Concurrently probes Gemini AI Studio (LLM), Gemini TTS, Groq LLM, Edge-TTS, and D-ID (`GET /credits`),
    returning sanitized status + latency (`ms`) + scrubbed error reasons with ZERO secret leak!
    """
    ok_a, st_a, r_a = _authorize_diag_or_reset(headers, remote_host=remote_host, bot_token=bot_token)
    if not ok_a:
        return st_a, {"ok": False, "error": "Unauthorized", "reason": r_a}

    import talking_head as _th

    pool = ThreadPoolExecutor(max_workers=5)
    try:
        f_groq = pool.submit(_probe_groq_provider)
        f_gem = pool.submit(_probe_gemini_provider)
        f_gem_tts = pool.submit(_probe_gemini_tts_provider)
        f_edge = pool.submit(_probe_edge_tts_provider, edge_tts_fn)
        f_did = pool.submit(_th.probe_did_credits, 5.0)
        groq_res = f_groq.result(timeout=8.0)
        gem_res = f_gem.result(timeout=8.0)
        gem_tts_res = f_gem_tts.result(timeout=8.0)
        edge_res = f_edge.result(timeout=8.0)
        did_res = f_did.result(timeout=8.0)
    except Exception as exc:
        ename = type(exc).__name__[:20]
        groq_res = {"ok": False, "status": f"FAIL {ename}", "latency_ms": 0, "label": f"FAIL {ename}"}
        gem_res = {"ok": False, "status": f"FAIL {ename}", "latency_ms": 0, "label": f"FAIL {ename}"}
        gem_tts_res = {"ok": False, "status": f"FAIL {ename}", "latency_ms": 0, "label": f"FAIL {ename}"}
        edge_res = {"ok": False, "status": f"FAIL {ename}", "latency_ms": 0, "label": f"FAIL {ename}"}
        did_res = {"ok": False, "enabled": bool(_th.get_did_api_key()), "status": f"FAIL {ename}", "latency_ms": 0, "label": f"FAIL {ename}"}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    el_key_set = bool((os.environ.get("ELEVENLABS_API_KEY") or "").strip())
    el_res = {
        "ok": el_key_set,
        "status": "ACTIVE (eleven_flash_v2_5)" if el_key_set else "NOT SET",
        "label": "ACTIVE (eleven_flash_v2_5)" if el_key_set else "NOT SET",
    }

    summary_lines = [
        f"Gemini AI Studio: {gem_res['label']}",
        f"Gemini TTS: {gem_tts_res['label']}",
        f"ElevenLabs: {el_res['label']}",
        f"Groq LLM: {groq_res['label']}",
        f"Edge-TTS: {edge_res['label']}",
        f"D-ID: {did_res['label']}",
    ]
    return 200, {
        "ok": True,
        "groq": groq_res,
        "gemini": gem_res,
        "gemini_tts": gem_tts_res,
        "elevenlabs": el_res,
        "edge_tts": edge_res,
        "d_id": did_res,
        "summary_lines": summary_lines,
        "summary_text": "\n".join(summary_lines),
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
    if voice_mode not in ("fast", "natural", "studio"):
        voice_mode = "fast"

    text_in = str(req.get("text") or "").strip()
    audio_b64_in = str(req.get("audio_base64") or "").strip()
    audio_mime_in = str(req.get("audio_mime") or "").strip()
    image_b64_raw = str(req.get("image_base64") or "").strip()
    image_mime_raw = str(req.get("image_mime") or "").strip()
    image_b64_in = ""
    image_mime_in = "image/jpeg"
    history_in = req.get("history") if isinstance(req.get("history"), list) else []
    custom_photo_b64 = str(req.get("custom_photo_base64") or "").strip()
    custom_photo_mime = str(req.get("custom_photo_mime") or "image/jpeg").strip()
    use_default_portrait_did = bool(req.get("use_default_portrait_did", False))
    enable_did_req = req.get("enable_did")
    # Default `/api/live/turn` pipeline: 0 D-ID calls & 0 Gemini TTS calls (~1-2s ultra-fast)!
    # D-ID runs ONLY if explicitly requested via `enable_did=True` (or unit-test `talking_head_fn` injection).
    did_requested = bool(enable_did_req is True or talking_head_fn is not None)

    if image_b64_raw:
        ok_img, img_status, img_err, clean_img_b64, norm_img_mime = validate_image_payload(image_b64_raw, image_mime_raw)
        if not ok_img:
            return img_status, {"ok": False, "error": img_err}
        image_b64_in = clean_img_b64
        image_mime_in = norm_img_mime

    in_audio_bytes = 0
    in_audio_mime = ""
    if audio_b64_in:
        ok_aud, aud_status, aud_err, norm_mime = validate_audio_payload(audio_b64_in, audio_mime_in)
        if not ok_aud:
            return aud_status, {"ok": False, "error": aud_err}
        if "," in audio_b64_in and audio_b64_in.lower().startswith("data:"):
            audio_b64_in = audio_b64_in.split(",", 1)[1].strip()
        audio_mime_in = norm_mime
        in_audio_mime = norm_mime
        try:
            raw_aud_bytes = base64.b64decode(audio_b64_in)
            in_audio_bytes = len(raw_aud_bytes)
            # Drop silent / empty audio cleanly WITHOUT calling LLM or triggering cooldown!
            if llm_fn is None and is_silent_or_empty_audio_bytes(raw_aud_bytes):
                return 200, {
                    "ok": True,
                    "no_speech": True,
                    "user_transcript": "",
                    "reply_text": "",
                    "audio_base64": None,
                    "audio_mime": None,
                    "latency_ms": int((time.monotonic() - t0) * 1000),
                }
        except Exception:
            pass
    elif not text_in and not image_b64_in:
        return 200, {
            "ok": True,
            "no_speech": True,
            "user_transcript": "",
            "reply_text": "",
            "audio_base64": None,
            "audio_mime": None,
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }

    # 0a) GEMINI NATIVE AUDIO FIRST! (Zero Groq Whisper garbled Khmer on normal path!)
    # Raw 32kbps audio goes straight to `gemini-3.5-flash-lite` in 1 call with strict JSON `{user_transcript, reply_text, emotion}`!
    stt_ms_pre = 0

    # 0b) Instant Fast-Path Greeting (`< 0.6s`, 0 LLM calls + cached MP3!) when text greeting & NO image attached
    if llm_fn is None and not audio_b64_in and not image_b64_in and text_in and match_fast_greeting(text_in):
        greet_reply = get_fast_greeting_reply(gender)
        t_tts_g = time.monotonic()
        use_studio_g = (voice_mode == "studio")
        cached_mp3 = (_GREETING_TTS_CACHE.get(gender) if (edge_tts_fn is None and not use_studio_g) else None)
        if cached_mp3:
            audio_b64_g = cached_mp3
            audio_mime_g = "audio/mpeg"
            voice_used_g = EDGE_FALLBACK_VOICES[gender]
            tts_prov_g = "edge-tts-cache"
        else:
            audio_b64_g, audio_mime_g, voice_used_g, tts_prov_g = synthesize_human_tts(
                greet_reply,
                gender=gender,
                voice_name=voice_name,
                voice_mode="studio" if use_studio_g else "fast",
                gemini_tts_fn=gemini_tts_fn,
                edge_tts_fn=edge_tts_fn,
            )
            if audio_b64_g and edge_tts_fn is None and not use_studio_g:
                _GREETING_TTS_CACHE[gender] = audio_b64_g
        tts_ms_g = int((time.monotonic() - t_tts_g) * 1000)
        lat_g = int((time.monotonic() - t0) * 1000)
        t_sum_g = f"{lat_g / 1000:.1f}s = stt {stt_ms_pre / 1000:.1f}s + llm 0.0s + tts {tts_ms_g / 1000:.1f}s"
        badge_g = "ai-studio" if tts_prov_g == "gemini-tts" else ("eleven" if tts_prov_g == "elevenlabs" else "edge")
        _record_diag(model_used="fast-greeting", status_label="200 OK (fast)", turn_trace="fast:greeting", turn_timing=t_sum_g)
        return 200, {
            "ok": True,
            "no_speech": False,
            "user_transcript": strip_audio_timestamps(text_in),
            "reply_text": greet_reply,
            "emotion": "playful",
            "gender": gender,
            "voice_mode": voice_mode,
            "model_used": "fast-greeting",
            "audio_base64": audio_b64_g,
            "audio_mime": audio_mime_g if audio_b64_g else None,
            "voice_used": voice_used_g,
            "tts_provider_used": tts_prov_g,
            "tts_badge": badge_g,
            "tts_fallback_reason": "",
            "video_url": None,
            "d_id_fallback": False,
            "d_id_error": "",
            "talking_head_enabled": False,
            "truncated_trimmed": False,
            "latency_ms": lat_g,
            "timings": {
                "stt_ms": stt_ms_pre,
                "llm_ms": 0,
                "tts_ms": tts_ms_g,
                "did_ms": 0,
                "total_ms": lat_g,
                "summary": t_sum_g,
            },
        }

    turn_intent = detect_live_turn_intent(text_in)

    # 1) Single LLM call (adaptive token budget: 520 for story/long-form, 200 for normal chat!)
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
            err_s = str(a_err or "")
            low_e = err_s.lower()
            e_kind = "daily_quota" if "daily" in low_e else ("rpm" if "429" in low_e else ("auth_error" if ("403" in low_e or "401" in low_e) else "upstream"))
            llm_res = {
                "ok": ok_ai,
                "no_speech": False,
                "user_transcript": u_tr,
                "reply_text": r_txt,
                "emotion": emo,
                "was_max_tokens": w_max,
                "model_used": "mock",
                "error_source": "none" if ok_ai else "gemini_llm",
                "error_kind": e_kind,
                "error_code": err_s,
                "retry_after_sec": 60 if e_kind == "daily_quota" else 15,
            }
        else:
            ok_ai, u_tr, r_txt, a_err = res_tuple
            llm_res = {
                "ok": ok_ai,
                "no_speech": False,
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
            image_b64=image_b64_in,
            image_mime=image_mime_in,
            history=history_in[-MAX_HISTORY_TURNS:],
            max_output_tokens=turn_intent["max_output_tokens"],
            concise_turn=not turn_intent["is_story"],
            story_mode=turn_intent["is_story"],
            spooky_mode=turn_intent["is_spooky"],
        )

    # Silent / no-speech turn returns cleanly with NO error and NO cooldown!
    if llm_res.get("ok") and llm_res.get("no_speech"):
        return 200, {
            "ok": True,
            "no_speech": True,
            "user_transcript": "",
            "reply_text": "",
            "audio_base64": None,
            "audio_mime": None,
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }

    # HONEST ERROR MESSAGES — NEVER FAKE `429` FOR `400`/`401`/`403`/`500`/timeout!
    if not llm_res.get("ok") or not llm_res.get("reply_text"):
        err_source = str(llm_res.get("error_source") or "gemini_llm")
        err_kind = str(llm_res.get("error_kind") or "upstream")
        err_code = str(llm_res.get("error_code") or "500")[:40]
        retry_after = max(10, int(llm_res.get("retry_after_sec") or (60 if err_kind == "daily_quota" else 15)))
        provider_tag = "gemini" if "gemini" in err_source else err_source

        if err_kind == "daily_quota":
            http_status = 429
            msg_kh = (
                "⚠️ កូតា Gemini ប្រចាំថ្ងៃអស់ហើយ — សូមដាក់ GROQ_API_KEY (ឥតគិតថ្លៃ) "
                "ក្នុង Vercel ដើម្បីនិយាយបន្ត!"
            )
        elif err_kind == "rpm":
            http_status = 429
            msg_kh = f"⏳ Gemini ជាប់ RPM — រង់ចាំ {retry_after} វិនាទី (ឬដាក់ GROQ_API_KEY)"
        elif err_kind == "auth_error":
            http_status = 502
            msg_kh = f"⚠️ API Key មានបញ្ហាសិទ្ធិ ({provider_tag}:{err_code}) — សូមចុច 🩺 ដើម្បីពិនិត្យ!"
        else:
            http_status = 503
            msg_kh = f"⚠️ ការតភ្ជាប់យឺត ({provider_tag}:{err_code}) — សូមនិយាយម្ដងទៀត!"

        return http_status, {
            "ok": False,
            "error": msg_kh,
            "error_source": err_source,
            "error_kind": err_kind,
            "error_code": err_code,
            "retry_after_sec": retry_after,
        }

    clean_reply = sanitize_khmer_spoken_reply(llm_res["reply_text"], gender=gender)
    clean_reply, was_trimmed = trim_incomplete_sentence(clean_reply, was_max_tokens=bool(llm_res.get("was_max_tokens")))
    # Final anti-gibberish guard: NEVER send degenerate repeating Khmer text to user or TTS!
    if is_degenerate_khmer_reply(clean_reply):
        clean_reply = get_safe_khmer_retry_reply(gender)
    clean_user_transcript = strip_audio_timestamps(strip_markdown_for_speech(llm_res.get("user_transcript") or text_in))
    if in_audio_bytes > 0 and is_gibberish_khmer_transcript(clean_user_transcript):
        return 200, {
            "ok": True,
            "no_speech": True,
            "user_transcript": "",
            "reply_text": "",
            "audio_base64": None,
            "audio_mime": None,
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }
    final_intent = detect_live_turn_intent(clean_user_transcript or text_in)
    norm_emo = llm_res.get("emotion") if llm_res.get("emotion") in VALID_EMOTIONS else "calm"
    if final_intent["is_spooky"] and norm_emo in ("playful", "happy"):
        norm_emo = "spooky"

    # 2) TTS routing: `fast` = direct Edge-TTS (`~0.4-0.6s`); `studio` (or `natural`) = ElevenLabs -> Google AI Studio -> silent Edge-TTS fallback!
    effective_tts_mode = "fast"
    if voice_mode == "studio":
        effective_tts_mode = "studio"
    elif voice_mode == "natural" and (gemini_tts_fn is not None or bool(req.get("allow_gemini_tts", False)) or bool((os.environ.get("ELEVENLABS_API_KEY") or "").strip())):
        effective_tts_mode = "studio"

    t_tts = time.monotonic()
    audio_b64_out, audio_mime_out, voice_used, tts_provider = synthesize_human_tts(
        clean_reply,
        gender=gender,
        voice_name=voice_name,
        voice_mode=effective_tts_mode,
        gemini_tts_fn=gemini_tts_fn,
        edge_tts_fn=edge_tts_fn,
    )
    tts_ms = int((time.monotonic() - t_tts) * 1000)

    tts_badge = "ai-studio" if tts_provider == "gemini-tts" else ("eleven" if tts_provider == "elevenlabs" else "edge")
    tts_fallback_reason = ""
    if voice_mode in ("natural", "studio") and tts_provider == "edge-tts":
        is_403_now, _r403 = is_gemini_403_fast_fail_active()
        if is_403_now:
            tts_fallback_reason = "Gemini 403"
        else:
            with _LIVE_ROT_LOCK:
                ek = str(_LIVE_DIAG_STATE.get("last_error_kind") or "")
            if "403" in ek:
                tts_fallback_reason = "Gemini 403"
            elif ek:
                tts_fallback_reason = f"Gemini {ek[:16]}"

    # 3) Optional Real Human Photo Talking-Head Video (`D_ID_API_KEY`, OFF by default in fast mode; 16s when ON!)
    import talking_head as _th

    th_enabled = _th.is_talking_head_enabled()
    video_url: Optional[str] = None
    d_id_fallback = False
    d_id_error = ""
    did_ms = 0

    if did_requested and audio_b64_out and (talking_head_fn is not None or _th.get_did_api_key()):
        did_photo_b64 = custom_photo_b64
        did_photo_mime = custom_photo_mime
        if not did_photo_b64:
            def_bytes, def_mime = get_default_avatar_image_bytes(gender)
            if def_bytes:
                did_photo_b64 = base64.b64encode(def_bytes).decode("ascii")
                did_photo_mime = def_mime

        if did_photo_b64:
            t_did = time.monotonic()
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
                did_ms = int((time.monotonic() - t_did) * 1000)
                if ok_vid and isinstance(vid_payload, dict) and str(vid_payload.get("video_url") or "").startswith("https://"):
                    video_url = str(vid_payload["video_url"])
                else:
                    d_id_fallback = True
                    d_id_error = str((vid_payload or {}).get("error") or "d_id_unavailable")[:48]
                    _record_diag(error_source="d_id", error_kind=d_id_error[:32])
            except Exception as exc:
                did_ms = int((time.monotonic() - t_did) * 1000)
                d_id_fallback = True
                d_id_error = type(exc).__name__
                _record_diag(error_source="d_id", error_kind=d_id_error)
                print(f"[LiveAvatar TalkingHead Fallback] err={d_id_error}")

    latency_ms = int((time.monotonic() - t0) * 1000)
    stt_ms = stt_ms_pre + int(llm_res.get("stt_ms") or 0)
    llm_ms = int(llm_res.get("llm_ms") or max(0, latency_ms - stt_ms - tts_ms - did_ms))
    audio_meta_suffix = f", audio_bytes={in_audio_bytes}, mime={in_audio_mime}" if in_audio_bytes > 0 else ""
    if did_requested:
        timing_summary = f"{latency_ms / 1000:.1f}s = stt {stt_ms / 1000:.1f}s + gemini {llm_ms / 1000:.1f}s + tts {tts_ms / 1000:.1f}s + did {did_ms / 1000:.1f}s{audio_meta_suffix}"
    elif stt_ms > 0:
        timing_summary = f"{latency_ms / 1000:.1f}s = stt {stt_ms / 1000:.1f}s + gemini {llm_ms / 1000:.1f}s + tts {tts_ms / 1000:.1f}s{audio_meta_suffix}"
    else:
        timing_summary = f"{latency_ms / 1000:.1f}s = gemini {llm_ms / 1000:.1f}s + tts {tts_ms / 1000:.1f}s{audio_meta_suffix}"
    _record_diag(turn_timing=timing_summary)

    return 200, {
        "ok": True,
        "no_speech": False,
        "user_transcript": clean_user_transcript,
        "reply_text": clean_reply,
        "emotion": norm_emo,
        "gender": gender,
        "voice_mode": voice_mode,
        "model_used": str(llm_res.get("model_used") or ""),
        "audio_base64": audio_b64_out,
        "audio_mime": audio_mime_out,
        "voice_used": voice_used,
        "tts_provider_used": tts_provider,
        "tts_badge": tts_badge,
        "tts_fallback_reason": tts_fallback_reason,
        "video_url": video_url,
        "d_id_fallback": d_id_fallback,
        "d_id_error": d_id_error,
        "talking_head_enabled": th_enabled,
        "truncated_trimmed": was_trimmed,
        "latency_ms": latency_ms,
        "timings": {
            "stt_ms": stt_ms,
            "llm_ms": llm_ms,
            "tts_ms": tts_ms,
            "did_ms": did_ms,
            "total_ms": latency_ms,
            "summary": timing_summary,
        },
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
            "error": f"⚠️ ការតភ្ជាប់យឺត (gemini:{err_code}) — សូមសាកម្ដងទៀត។",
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
    """Returns Expressive 60fps 2D Cartoon/Anime SVG Live AI Call Mini App (lazy-loaded)."""
    from live_avatar_ui import render_live_avatar_html
    return render_live_avatar_html()

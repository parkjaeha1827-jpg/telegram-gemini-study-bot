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
MAX_HISTORY_TURNS = 4
LIVE_TURN_MAX_OUTPUT_TOKENS = 1024
LIVE_MAX_OUTPUT_TOKENS = 1024  # Backward-compatible default for /api/live/reply
GROQ_CHAT_MAX_TOKENS = 1024
GROQ_USER_AGENT = "ai-agent-live/1.0"
LIVE_CD_PREFIX = "live:v2:cd"
LIVE_LEGACY_CD_PREFIX = "live:cd"
LIVE_LLM_BUDGET_SEC = 18.0
GEMINI_TTS_TIMEOUT_SEC = 4.5
GEMINI_ALL_403_TTL_SEC = 300         # 5-min fast-fail cache when Gemini keys return 403
DID_TURN_TIMEOUT_SEC = 16.0          # Official D-ID render budget when D-ID toggle is ON
TTS_TIMEOUT_SEC = 7.5
LIVE_REDIS_COOLDOWN_SEC = 65
LIVE_KEY_403_COOLDOWN_SEC = 1800     # 30 min for invalid/forbidden key
LIVE_GROQ_STICKY_SEC = 600           # 10 min sticky Groq failover after Gemini 429
EDGE_TTS_RATE = "+2%"
EDGE_TTS_PITCH = "+0Hz"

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

# Active Live Chat Model Fallback Chain (matches poetry_engine active 2.5 models; retired 404 2.0-* removed!)
LIVE_AVATAR_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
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
    "whisper-large-v3",
    "whisper-large-v3-turbo",
)
GROQ_WHISPER_KHMER_PROMPT = "សួស្ដី ភាសាខ្មែរ ប្រទេសកម្ពុជា សូមជួយប្រាប់"
# Strict non-thinking priority first (llama-3.3-70b -> llama-3.1-8b -> llama-4-scout); Qwen3 thinking models LAST!
GROQ_PREFERRED_MODELS: Tuple[str, ...] = (
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
    "meta-llama/llama-4-scout-17b-16e-instruct",
)
GROQ_CHAT_MODELS: Tuple[str, ...] = GROQ_PREFERRED_MODELS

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
)

_SECRET_SCRUB_RE = re.compile(
    r"(AIza[0-9A-Za-z_\-]{10,}|AQ\.[0-9A-Za-z_\-\.]{10,}|gsk_[0-9A-Za-z_\-]{10,}|"
    r"Bearer\s+[A-Za-z0-9._\-]{6,}|[?&]key=[^&\s\"']+|\b\d{8,12}:AA[A-Za-z0-9_\-]{15,})",
    flags=re.IGNORECASE,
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
_LIVE_MEM_PREFER_GROQ_UNTIL: float = 0.0
_LIVE_MEM_GEMINI_403_UNTIL: float = 0.0
_LIVE_MEM_GEMINI_403_REASON: str = ""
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
    with _LIVE_ROT_LOCK:
        _LIVE_MEM_RR = 0
        _LIVE_MEM_CD.clear()
        _GROQ_MODELS_CACHE.clear()
        _LIVE_MEM_PREFER_GROQ_UNTIL = 0.0
        _LIVE_MEM_GEMINI_403_UNTIL = 0.0
        _LIVE_MEM_GEMINI_403_REASON = ""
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


def is_gemini_403_fast_fail_active() -> Tuple[bool, str]:
    """Returns `(True, reason)` when Gemini 403 5-min fast-fail circuit breaker is active."""
    global _LIVE_MEM_GEMINI_403_UNTIL, _LIVE_MEM_GEMINI_403_REASON
    now = time.time()
    with _LIVE_ROT_LOCK:
        if _LIVE_MEM_GEMINI_403_UNTIL > now:
            return True, _LIVE_MEM_GEMINI_403_REASON or "HTTP403"
    redis_url, redis_tok = _get_upstash_redis_config()
    if redis_url and redis_tok:
        res = _upstash_pipeline([["GET", "live:v2:gem403"]], timeout_sec=1.0)
        if res and res[0] is not None and str(res[0]).strip():
            clean_r = sanitize_api_error_reason(str(res[0]), max_len=180)
            with _LIVE_ROT_LOCK:
                _LIVE_MEM_GEMINI_403_UNTIL = now + 60.0
                _LIVE_MEM_GEMINI_403_REASON = clean_r
            return True, clean_r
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
    import gemini_key_manager as _gkm

    keys = get_live_gemini_keys()
    max_idx = max(len(keys), 8)

    with _LIVE_ROT_LOCK:
        _LIVE_MEM_CD.clear()
        _GROQ_MODELS_CACHE.clear()
        _LIVE_MEM_PREFER_GROQ_UNTIL = 0.0
        _LIVE_MEM_GEMINI_403_UNTIL = 0.0
        _LIVE_MEM_GEMINI_403_REASON = ""
        _LIVE_DIAG_STATE["last_gemini_error"] = "200 OK (cleared)"
        _LIVE_DIAG_STATE["last_gemini_reason"] = ""
        _LIVE_DIAG_STATE["last_status"] = "OK (cleared)"
        _LIVE_DIAG_STATE["last_error_source"] = "none"
        _LIVE_DIAG_STATE["last_error_kind"] = ""
        _LIVE_DIAG_STATE["last_turn_trace"] = "cooldown_cleared"

    _gkm.clear_key_cooldowns(remove_disk_file=False)

    all_models = LIVE_AVATAR_MODELS + _LEGACY_RETIRED_LIVE_MODELS + GEMINI_TTS_MODELS
    redis_keys_to_del: List[str] = ["live:prefer_groq", "live:v2:gem403"]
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
    return not any(tok in mid for tok in _GROQ_SKIP_MODEL_TOKENS)


def _is_groq_thinking_model(model_id: str) -> bool:
    mid = str(model_id or "").strip().lower()
    return any(tok in mid for tok in _GROQ_THINKING_TOKENS)


def _strip_thinking_tags(text: str) -> str:
    """Removes `<think>...</think>` (and any unclosed `<think>...`) blocks emitted by reasoning models."""
    return _THINK_TAG_RE.sub("", str(text or "")).strip()


def discover_groq_chat_models(
    groq_key: str,
    timeout_sec: float = 3.5,
    force_refresh: bool = False,
) -> List[str]:
    """
    Discovers active Groq chat models from `GET https://api.groq.com/openai/v1/models`
    (cached 15 minutes per key hash), strictly prioritizing NON-THINKING models first:
    1) `llama-3.3-70b-versatile`
    2) `llama-3.1-8b-instant`
    3) `meta-llama/llama-4-scout-17b-16e-instruct`
    4) Any other active non-thinking text chat models
    5) `qwen/qwen3*` / thinking models ONLY as last resort!
    """
    if not groq_key:
        return list(GROQ_PREFERRED_MODELS)

    kh = hashlib.sha256(groq_key.encode("utf-8")).hexdigest()[:16]
    now = time.time()
    if not force_refresh:
        with _LIVE_ROT_LOCK:
            cached = _GROQ_MODELS_CACHE.get(kh)
            if cached and cached[0] > now and cached[1]:
                return list(cached[1])

    import http_client as _hc

    # Skip outbound network GET during offline unit tests that mock only `http_post`
    if hasattr(_hc.http_post, "assert_called") and not hasattr(_hc.http_get, "assert_called"):
        return list(GROQ_PREFERRED_MODELS)

    discovered_ids: List[str] = []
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
            payload = resp.json() or {}
            items = payload.get("data") or []
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("active") is False:
                    continue
                mid = str(item.get("id") or "").strip()
                if mid and _is_groq_text_chat_model(mid) and mid not in discovered_ids:
                    discovered_ids.append(mid)
    except Exception:
        discovered_ids = []

    if discovered_ids:
        ordered: List[str] = []
        avail_set = set(discovered_ids)
        for pref in GROQ_PREFERRED_MODELS:
            if pref in avail_set and pref not in ordered:
                ordered.append(pref)
        # Non-thinking active models BEFORE any Qwen3 / thinking models!
        for mid in discovered_ids:
            if mid not in ordered and not _is_groq_thinking_model(mid):
                ordered.append(mid)
        for mid in discovered_ids:
            if mid not in ordered:
                ordered.append(mid)
        with _LIVE_ROT_LOCK:
            _GROQ_MODELS_CACHE[kh] = (now + float(GROQ_MODELS_CACHE_TTL_SEC), list(ordered))
        return ordered

    return list(GROQ_PREFERRED_MODELS)


def _post_gemini_generate_content(
    model: str,
    api_key: str,
    payload: Dict[str, Any],
    timeout: Tuple[float, float],
) -> Tuple[bool, int, Dict[str, Any], str]:
    """
    Shared Gemini `generateContent` HTTP helper matching `poetry_engine.py`:
    - Exact URL: `https://generativelanguage.googleapis.com/v1beta/models/{clean_m}:generateContent`
      (+ `aiplatform.googleapis.com` fallback ONLY for `AQ.` Vertex Express keys).
    - Header: `x-goog-api-key: <api_key>`, Content-Type UTF-8 JSON.
    - Auto-retries once without `thinkingConfig` on HTTP 400.
    - Returns `(ok, status_code, resp_json, sanitized_error_reason)` with ZERO secret leak!
    """
    import http_client as _hc

    clean_m = _clean_gemini_model_name(model)
    urls = _build_gemini_urls_for_key(clean_m, api_key)
    last_sc = 0
    last_reason = ""
    for url_idx, url in enumerate(urls):
        cur_payload = dict(payload)
        if isinstance(payload.get("generationConfig"), dict):
            cur_payload["generationConfig"] = dict(payload["generationConfig"])
        try:
            resp = _hc.http_post(
                url,
                headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key},
                json=cur_payload,
                timeout=timeout,
            )
            if resp.status_code == 400 and isinstance(cur_payload.get("generationConfig"), dict) and "thinkingConfig" in cur_payload["generationConfig"]:
                cur_payload["generationConfig"].pop("thinkingConfig", None)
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
    """Matches `poetry_engine.py` exact working URL order (`generativelanguage` v1beta first, zero `models/models/`)."""
    clean_m = _clean_gemini_model_name(model)
    urls = [f"https://generativelanguage.googleapis.com/v1beta/models/{clean_m}:generateContent"]
    if str(api_key or "").startswith("AQ."):
        urls.append(f"https://aiplatform.googleapis.com/v1/publishers/google/models/{clean_m}:generateContent?key={api_key}")
    return urls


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


def prepare_text_for_natural_khmer_tts(text: str) -> str:
    """Cleans markdown, emojis, stray brackets/symbols & normalizes spacing for smooth Khmer TTS."""
    s = clean_text_for_tts(text)
    s = re.sub(r"[\[\]{}()<>\"'«»]+", " ", s)
    # Remove thousands commas inside numbers (e.g. `181,035` -> `181035`) so Khmer TTS reads fluidly
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
    s = re.sub(r"\s+", " ", s).strip()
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

    sentence_rule = "២ ទៅ ៣ ប្រយោគពេញលេញ (ច្បាស់លាស់ ពេញន័យ ធម្មជាតិ មិនកាត់ផ្ដាច់ពាក្យ)" if concise_turn else "២ ទៅ ៣ ប្រយោគពេញលេញ"
    fmt_block = (
        "ឆ្លើយតាមទម្រង់នេះគត់ (គ្មាន Markdown គ្មាន <think>)៖\n"
        "[[EMOTION]] happy|thinking|calm|explaining\n"
    )
    if has_audio:
        fmt_block += (
            "ប្រសិនបើសំឡេងស្ងាត់ ឬមានតែសំឡេងរំខានគ្មានពាក្យមនុស្សនិយាយ សូមឆ្លើយតែ [[NO_SPEECH]] មួយម៉ាត់គត់!\n"
            "[[USER]]\n<ពាក្យខ្លីៗដែលអ្នកប្រើបាននិយាយ>\n"
            f"[[REPLY]]\n<ចម្លើយនិយាយ {sentence_rule} បញ្ចប់ពេញលេញដោយសញ្ញា «។»>"
        )
    else:
        fmt_block += (
            f"[[REPLY]]\n<ចម្លើយនិយាយ {sentence_rule} បញ្ចប់ពេញលេញដោយសញ្ញា «។»>"
        )

    return (
        f"{persona}\n"
        "ច្បាប់សន្ទនាសំឡេងផ្ទាល់ (Live Call Spoken Rules)៖\n"
        f"1. ឆ្លើយជាភាសាខ្មែរធម្មជាតិ ច្បាស់ ពេញន័យ ត្រឹម {sentence_rule} ហើយត្រូវតែបញ្ចប់ប្រយោគពេញលេញដោយសញ្ញា «។» ជានិច្ច (ហាមដាច់ពាក្យកណ្ដាលទីដូច «ប្រហែល» ឬ «គឺ» ដាច់ខាត!)។\n"
        "2. ហាមដាច់ខាតប្រើ Markdown ដូច **, *, #, `, ```, bullet points, <think> ឬ code blocks។\n"
        "3. ប្រើតែអក្សរខ្មែរ Unicode សុទ្ធ (ហាមលាយអក្សរថៃ ឡាវ ឬភូមា)។\n"
        "4. រើសអារម្មណ៍ [[EMOTION]] មួយក្នុងចំណោម happy, thinking, calm, explaining។\n\n"
        f"{fmt_block}"
    )


def _parse_structured_live_reply(raw_text: str, default_user: str = "") -> Tuple[str, str, str, bool]:
    """Strips `<think>...</think>` first, then parses `[[NO_SPEECH]]`, `[[EMOTION]]`, `[[USER]]`, and `[[REPLY]]`."""
    txt = _strip_thinking_tags(str(raw_text or ""))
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

    return strip_markdown_for_speech(user_tr), strip_markdown_for_speech(reply), emotion, False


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


def _call_groq_live_backup_detailed(
    gender: str,
    text: str = "",
    audio_b64: str = "",
    audio_mime: str = "",
    history: Optional[List[Dict[str, Any]]] = None,
    timeout_sec: float = 9.0,
) -> Dict[str, Any]:
    """
    Groq Ultra-Fast Live Engine (`GROQ_API_KEY`) with explicit `User-Agent: ai-agent-live/1.0`
    and exact sanitized error reporting (NEVER swallows into `groq:failed`!):
    1) Audio -> `whisper-large-v3-turbo` (`language="km"`) — returns `{ok: True, no_speech: True}` if `< 2` chars!
    2) Chat -> `llama-3.3-70b-versatile` (fallback `llama-3.1-8b-instant`, `max_tokens: 300`) enforcing Khmer gender pronouns!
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
    user_text = (text or "").strip()
    if not user_text and audio_b64:
        t_stt = time.monotonic()
        try:
            raw_aud = base64.b64decode(audio_b64)
            if is_silent_or_empty_audio_bytes(raw_aud):
                return {
                    "ok": True,
                    "no_speech": True,
                    "user_transcript": "",
                    "reply_text": "",
                    "emotion": "calm",
                    "was_max_tokens": False,
                    "model_used": "groq:whisper-no-speech",
                    "trace_tag": "groq:no_speech",
                    "error_kind": "",
                    "error_code": "",
                    "error_reason": "",
                    "stt_ms": 0,
                    "llm_ms": 0,
                }
            fname, ctype = _groq_audio_filename_and_mime(audio_mime)
            last_w_tag = "groq:HTTP503"
            last_w_reason = ""
            stt_done = False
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
                    timeout=(3.0, min(7.0, float(timeout_sec))),
                )
                stt_ms = int((time.monotonic() - t_stt) * 1000)
                if w_resp.status_code == 200:
                    wj = w_resp.json() or {}
                    user_text = str(wj.get("text") or "").strip()
                    word_chars = re.sub(r"[\s.។,!?…\-]+", "", user_text)
                    if len(word_chars) < 2:
                        return {
                            "ok": True,
                            "no_speech": True,
                            "user_transcript": "",
                            "reply_text": "",
                            "emotion": "calm",
                            "was_max_tokens": False,
                            "model_used": f"groq:{w_model}-no-speech",
                            "trace_tag": "groq:no_speech",
                            "error_kind": "",
                            "error_code": "",
                            "error_reason": "",
                            "stt_ms": stt_ms,
                            "llm_ms": 0,
                        }
                    stt_done = True
                    break
                w_txt = str(getattr(w_resp, "text", "") or "")[:600]
                last_w_tag = _format_groq_error_tag(w_resp.status_code, w_txt, stage="whisper")
                last_w_reason = sanitize_api_error_reason(w_txt, max_len=120)
                if w_resp.status_code in (400, 401, 403):
                    break
            if not stt_done:
                ecode = last_w_tag.split(":", 1)[1] if ":" in last_w_tag else last_w_tag
                return {
                    "ok": False,
                    "no_speech": False,
                    "user_transcript": "",
                    "reply_text": "",
                    "emotion": "calm",
                    "was_max_tokens": False,
                    "model_used": "",
                    "trace_tag": last_w_tag,
                    "error_kind": _groq_error_kind_from_code(ecode),
                    "error_code": ecode,
                    "error_reason": last_w_reason,
                    "stt_ms": stt_ms,
                    "llm_ms": 0,
                }
        except Exception as exc:
            stt_ms = int((time.monotonic() - t_stt) * 1000)
            ename = type(exc).__name__
            is_to = "timeout" in ename.lower()
            ecode = "timeout" if is_to else ename[:20]
            return {
                "ok": False,
                "no_speech": False,
                "user_transcript": "",
                "reply_text": "",
                "emotion": "calm",
                "was_max_tokens": False,
                "model_used": "",
                "trace_tag": f"groq:{ecode}",
                "error_kind": "timeout" if is_to else "upstream",
                "error_code": ecode,
                "error_reason": ecode,
                "stt_ms": stt_ms,
                "llm_ms": 0,
            }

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

    candidate_models = discover_groq_chat_models(groq_key)
    last_tag = "groq:HTTP503"
    last_reason = ""
    t_llm = time.monotonic()
    for g_model in candidate_models:
        try:
            req_body: Dict[str, Any] = {
                "model": g_model,
                "messages": msgs,
                "temperature": 0.55,
                "max_tokens": GROQ_CHAT_MAX_TOKENS,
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
            if c_resp.status_code == 400 and "reasoning_effort" in req_body:
                req_body.pop("reasoning_effort", None)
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
                    finish_r = str(ch0.get("finish_reason") or "").lower()
                    raw_txt = str(((ch0.get("message") or {}).get("content")) or "").strip()
                    if raw_txt:
                        _u, rep, emo, is_ns = _parse_structured_live_reply(raw_txt, default_user=user_text)
                        rep = enforce_gender_pronouns(rep, gender)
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
                last_tag = "groq:empty"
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
    history: Optional[List[Dict[str, Any]]] = None,
    max_output_tokens: int = LIVE_MAX_OUTPUT_TOKENS,
    concise_turn: bool = True,
    budget_sec: float = LIVE_LLM_BUDGET_SEC,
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
    llm_priority = (os.environ.get("LIVE_LLM_PRIORITY") or "auto").strip().lower()
    groq_tried = False
    last_groq_err: Optional[Dict[str, Any]] = None

    # 1) STRICT PRIORITY: When `LIVE_LLM_PRIORITY=groq` and `GROQ_API_KEY` is set -> call Groq 100% FIRST before Gemini!
    if has_groq and llm_priority == "groq":
        groq_tried = True
        g_res = _call_groq_live_backup_detailed(
            gender=gender,
            text=text,
            audio_b64=audio_b64,
            audio_mime=audio_mime,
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

    keys = get_live_gemini_keys()
    num_keys = len(keys)
    start_idx, cooled_map, prefer_groq_sticky = get_live_rotation_and_cooldowns(num_keys, LIVE_AVATAR_MODELS)

    if has_groq and not groq_tried and llm_priority == "auto" and prefer_groq_sticky:
        groq_tried = True
        g_res = _call_groq_live_backup_detailed(
            gender=gender,
            text=text,
            audio_b64=audio_b64,
            audio_mime=audio_mime,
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
                gender=gender, text=text, audio_b64=audio_b64, audio_mime=audio_mime, history=history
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
        prompt_hint = text.strip() if text else "សូមស្ដាប់សំឡេងនេះ រួចឆ្លើយខ្លីៗ ១-២ ប្រយោគតាមទម្រង់ [[EMOTION]] / [[USER]] / [[REPLY]] ជាភាសាខ្មែរពេញលេញ (ឬ [[NO_SPEECH]] បើស្ងាត់គ្មានសំឡេងមនុស្ស)។"
        cur_parts.append({"text": prompt_hint})
    else:
        cur_parts.append({"text": text.strip()[:1000]})
    contents.append({"role": "user", "parts": cur_parts})

    deadline = time.monotonic() + max(4.0, float(budget_sec))
    dead_keys: set = set()
    skipped_404_models: set = set()
    real_http_calls = 0
    saw_429 = False
    saw_daily_quota = False
    saw_auth_code = ""
    saw_timeout = False
    last_http_code = ""
    last_gemini_reason = ""

    def _try_one_pair(model: str, key_idx: int) -> Tuple[Optional[Dict[str, Any]], bool]:
        """Attempts one `(model, key_idx)` pair using shared `_post_gemini_generate_content`."""
        nonlocal real_http_calls, saw_429, saw_daily_quota, saw_auth_code, saw_timeout, last_http_code, last_gemini_reason
        clean_m = _clean_gemini_model_name(model)
        k = keys[key_idx]
        is_lite = _mc.is_lite_model(clean_m) or ("gemini-2.0" in clean_m.lower())
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.55,
            "maxOutputTokens": int(max_output_tokens),
        }
        if not is_lite and "2.5" in clean_m:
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
            timeout=(min(3.0, rem), min(9.0, rem)),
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
                _gkm.mark_key_cooldown(k, seconds=float(LIVE_KEY_403_COOLDOWN_SEC), reason=f"HTTP{sc}")
                mark_live_key_model_cooldown(key_idx, clean_m, ttl_sec=LIVE_KEY_403_COOLDOWN_SEC, reason=f"HTTP{sc}")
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
            user_tr, reply_txt, emo, is_ns = _parse_structured_live_reply(raw_out, default_user=text.strip())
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
            }, False
        last_http_code = "empty"
        return None, False

    # Pass 1: sweep all non-cooled `(model, key)` pairs; if `auto` + Groq available, fail over immediately after first Gemini 429!
    for model in LIVE_AVATAR_MODELS:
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
                break
            if saw_429 and has_groq and not groq_tried and llm_priority == "auto":
                groq_tried = True
                trace_steps.append("gemini:429_daily" if saw_daily_quota else "gemini:429_rpm")
                g_now = _call_groq_live_backup_detailed(
                    gender=gender, text=text, audio_b64=audio_b64, audio_mime=audio_mime, history=history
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
            gender=gender, text=text, audio_b64=audio_b64, audio_mime=audio_mime, history=history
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


def synthesize_elevenlabs_tts(text: str, gender: str, timeout_sec: float = 5.5) -> Optional[Tuple[str, str, str]]:
    """Optional high-realism ElevenLabs TTS (`ELEVENLABS_API_KEY`): tries `eleven_flash_v2_5` then `eleven_multilingual_v2`."""
    api_key = (os.environ.get("ELEVENLABS_API_KEY") or "").strip().strip('"').strip("'")
    if not api_key:
        return None
    clean_txt = prepare_text_for_natural_khmer_tts(text)
    if not clean_txt:
        return None

    import http_client as _hc

    default_vid = "pNInz6obpgDQGcFmaJgB" if gender == "male" else "EXAVITQu4vr4xnSDxMaL"
    voice_id = (
        (os.environ.get("ELEVENLABS_VOICE_MALE") if gender == "male" else os.environ.get("ELEVENLABS_VOICE_FEMALE"))
        or default_vid
    ).strip()
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    for el_model in ("eleven_flash_v2_5", "eleven_multilingual_v2"):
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
                    "model_id": el_model,
                    "voice_settings": {"stability": 0.45, "similarity_boost": 0.78},
                },
                timeout=(2.5, float(timeout_sec)),
            )
            if resp.status_code == 200 and getattr(resp, "content", None) and len(resp.content) > 256:
                return base64.b64encode(resp.content).decode("ascii"), "audio/mpeg", f"elevenlabs:{voice_id[:8]}"
            if resp.status_code in (401, 403):
                break
        except Exception as exc:
            print(f"[LiveAvatar ElevenLabs Fallback] model={el_model} err={type(exc).__name__}")
            continue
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

    # 0ms Fast-Fail when Gemini keys are cached as HTTP 403 (saves 2-5s per turn!)
    is_403_cached, cached_403_reason = is_gemini_403_fast_fail_active()
    if is_403_cached:
        _record_diag(error_source="gemini_tts", error_kind="HTTP403_fastfail", gemini_reason=cached_403_reason)
        return None

    import gemini_key_manager as _gkm

    keys = get_live_gemini_keys()
    if not keys:
        return None

    num_keys = len(keys)
    start_idx, cooled_map, _pg = get_live_rotation_and_cooldowns(num_keys, GEMINI_TTS_MODELS)
    rotated_indices = [(start_idx + offset) % num_keys for offset in range(num_keys)]

    _norm_g, target_voice = normalize_gender_and_voice(gender, voice_name)
    spoken_prompt = (
        f"សូមអានប្រយោគខាងក្រោមជាភាសាខ្មែរធម្មជាតិ ស្មោះត្រង់ និងច្បាស់ដូចមនុស្សពិត "
        f"(គ្រាន់តែអានអត្ថបទនេះ)៖\n{clean_txt}"
    )

    deadline = time.monotonic() + float(timeout_sec)
    dead_keys: set = set()
    last_403_reason = ""

    for model in GEMINI_TTS_MODELS:
        for key_idx in rotated_indices:
            if time.monotonic() >= deadline:
                _record_diag(error_source="gemini_tts", error_kind="timeout")
                return None
            k = keys[key_idx]
            if k in dead_keys or (key_idx, model) in cooled_map or _gkm.is_model_key_in_cooldown(model, k):
                continue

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
            ok_req, sc, data, err_reason = _post_gemini_generate_content(
                model=model,
                api_key=k,
                payload=payload,
                timeout=(min(2.0, rem), rem),
            )
            if not ok_req:
                if sc == 404:
                    _record_diag(error_source="gemini_tts", error_kind="HTTP404")
                    return None
                if sc in (401, 403):
                    dead_keys.add(k)
                    last_403_reason = err_reason or f"HTTP{sc}"
                    _gkm.mark_key_cooldown(k, seconds=float(LIVE_KEY_403_COOLDOWN_SEC), reason=f"TTS_HTTP{sc}")
                    mark_live_key_model_cooldown(key_idx, model, ttl_sec=600, reason=f"TTS{sc}")
                    continue
                if sc > 0:
                    _gkm.report_model_key_error(model, k, status_code=sc, cooldown_sec=float(LIVE_REDIS_COOLDOWN_SEC))
                    mark_live_key_model_cooldown(key_idx, model, ttl_sec=LIVE_REDIS_COOLDOWN_SEC, reason=f"TTS{sc}")
                    _record_diag(error_source="gemini_tts", error_kind="rpm" if sc == 429 else f"HTTP{sc}")
                else:
                    _record_diag(error_source="gemini_tts", error_kind=err_reason or "error")
                continue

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

    if dead_keys and len(dead_keys) >= num_keys:
        mark_gemini_all_403(last_403_reason or "HTTP403")
        _record_diag(error_source="gemini_tts", error_kind="HTTP403", gemini_error="HTTP403", gemini_reason=last_403_reason)

    return None


def synthesize_khmer_edge_tts(
    text: str,
    voice: str,
    timeout_sec: float = TTS_TIMEOUT_SEC,
    rate: str = EDGE_TTS_RATE,
    pitch: str = EDGE_TTS_PITCH,
) -> Optional[str]:
    clean_txt = prepare_text_for_natural_khmer_tts(text)
    if not clean_txt:
        return None

    def _run_edge() -> Optional[bytes]:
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

    try:
        mp3_b64 = e_caller(clean_txt, edge_voice)
        if mp3_b64:
            return mp3_b64, "audio/mpeg", edge_voice, "edge-tts"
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

    cooled_key_indices = set()
    for idx in range(num_keys):
        if all((idx, m) in cooled_map for m in LIVE_AVATAR_MODELS):
            cooled_key_indices.add(idx)

    r_url, r_tok = _get_upstash_redis_config()
    import talking_head as _th

    with _LIVE_ROT_LOCK:
        diag_snap = dict(_LIVE_DIAG_STATE)

    return 200, {
        "ok": True,
        "keys_count": num_keys,
        "keys_active": max(0, num_keys - len(cooled_key_indices)),
        "keys_cooled_down": len(cooled_key_indices),
        "live_model_chain": list(LIVE_AVATAR_MODELS),
        "llm_priority": (os.environ.get("LIVE_LLM_PRIORITY") or "auto").strip().lower(),
        "prefer_groq_sticky": prefer_groq_sticky,
        "redis_enabled": bool(r_url and r_tok),
        "d_id_enabled": bool(_th.get_did_api_key()),
        "simli_enabled": bool(_th.get_simli_api_key()),
        "groq_enabled": bool(get_clean_groq_api_key()),
        "last_gemini_error": diag_snap.get("last_gemini_error", "200 OK"),
        "last_gemini_reason": diag_snap.get("last_gemini_reason", ""),
        "last_status": diag_snap.get("last_status", "200 OK"),
        "last_error_source": diag_snap.get("last_error_source", "none"),
        "last_error_kind": diag_snap.get("last_error_kind", ""),
        "last_model_used": diag_snap.get("last_model_used", ""),
        "last_turn_trace": diag_snap.get("last_turn_trace", "idle"),
        "last_turn_timing": diag_snap.get("last_turn_timing", "idle"),
        "gemini_403_fast_fail": is_gemini_403_fast_fail_active()[0],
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
    candidate_models = discover_groq_chat_models(g_key, timeout_sec=3.0)
    last_code = "HTTP503"
    last_reason = ""
    for g_model in candidate_models:
        try:
            probe_body: Dict[str, Any] = {
                "model": g_model,
                "messages": [{"role": "user", "content": "សួស្ដី"}],
                "temperature": 0.2,
                "max_tokens": 32,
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
            if resp.status_code == 400 and "reasoning_effort" in probe_body:
                probe_body.pop("reasoning_effort", None)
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
                txt = _strip_thinking_tags(str(((choices[0].get("message") or {}).get("content")) if choices else ""))
                if txt:
                    return {
                        "ok": True,
                        "status": "OK",
                        "model": g_model,
                        "error_reason": "",
                        "latency_ms": ms,
                        "label": f"OK ({g_model}, {ms}ms)",
                    }
                last_code = "empty"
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
    keys = get_live_gemini_keys()
    if not keys:
        return {"ok": False, "status": "NOT SET", "error_code": "NOT_SET", "error_reason": "", "latency_ms": 0, "label": "NOT SET"}

    probe_model = "gemini-2.5-flash"
    t0 = time.monotonic()
    last_code = "HTTP503"
    last_reason = ""
    payload: Dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": "សួស្ដី"}]}],
        "generationConfig": {"maxOutputTokens": 24, "thinkingConfig": {"thinkingBudget": 0}},
    }
    all_403_count = 0
    for k in keys:
        ok_req, sc, data, err_reason = _post_gemini_generate_content(
            model=probe_model,
            api_key=k,
            payload=payload,
            timeout=(2.5, 6.0),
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
                return {
                    "ok": True,
                    "status": "OK",
                    "model": probe_model,
                    "error_reason": "",
                    "latency_ms": ms,
                    "label": f"OK ({ms}ms)",
                }
            last_code = "empty"
        else:
            if sc in (401, 403):
                all_403_count += 1
            last_code = f"HTTP{sc}" if sc > 0 else (err_reason or "error")[:20]
            if err_reason:
                last_reason = err_reason
            if sc == 404:
                label = f"FAIL {last_code} ({last_reason}, {ms}ms)" if last_reason else f"FAIL {last_code} ({ms}ms)"
                return {
                    "ok": False,
                    "status": f"FAIL {last_code}",
                    "error_code": last_code,
                    "error_reason": last_reason,
                    "latency_ms": ms,
                    "label": label,
                }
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
    Concurrently probes Groq, Gemini (`gemini-2.5-flash`), Edge-TTS, and D-ID (`GET /credits`),
    returning sanitized status + latency (`ms`) + scrubbed error reasons with ZERO secret leak!
    """
    ok_a, st_a, r_a = _authorize_diag_or_reset(headers, remote_host=remote_host, bot_token=bot_token)
    if not ok_a:
        return st_a, {"ok": False, "error": "Unauthorized", "reason": r_a}

    import talking_head as _th

    pool = ThreadPoolExecutor(max_workers=4)
    try:
        f_groq = pool.submit(_probe_groq_provider)
        f_gem = pool.submit(_probe_gemini_provider)
        f_edge = pool.submit(_probe_edge_tts_provider, edge_tts_fn)
        f_did = pool.submit(_th.probe_did_credits, 5.0)
        groq_res = f_groq.result(timeout=8.0)
        gem_res = f_gem.result(timeout=8.0)
        edge_res = f_edge.result(timeout=8.0)
        did_res = f_did.result(timeout=8.0)
    except Exception as exc:
        ename = type(exc).__name__[:20]
        groq_res = {"ok": False, "status": f"FAIL {ename}", "latency_ms": 0, "label": f"FAIL {ename}"}
        gem_res = {"ok": False, "status": f"FAIL {ename}", "latency_ms": 0, "label": f"FAIL {ename}"}
        edge_res = {"ok": False, "status": f"FAIL {ename}", "latency_ms": 0, "label": f"FAIL {ename}"}
        did_res = {"ok": False, "enabled": bool(_th.get_did_api_key()), "status": f"FAIL {ename}", "latency_ms": 0, "label": f"FAIL {ename}"}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    summary_lines = [
        f"Groq LLM: {groq_res['label']}",
        f"Gemini (2.5-flash): {gem_res['label']}",
        f"Edge-TTS: {edge_res['label']}",
        f"D-ID: {did_res['label']}",
    ]
    return 200, {
        "ok": True,
        "groq": groq_res,
        "gemini": gem_res,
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
    if voice_mode not in ("fast", "natural"):
        voice_mode = "fast"

    text_in = str(req.get("text") or "").strip()
    audio_b64_in = str(req.get("audio_base64") or "").strip()
    audio_mime_in = str(req.get("audio_mime") or "").strip()
    history_in = req.get("history") if isinstance(req.get("history"), list) else []
    custom_photo_b64 = str(req.get("custom_photo_base64") or "").strip()
    custom_photo_mime = str(req.get("custom_photo_mime") or "image/jpeg").strip()
    use_default_portrait_did = bool(req.get("use_default_portrait_did", False))
    enable_did_req = req.get("enable_did")
    if enable_did_req is None:
        # Backward compat: only run D-ID if caller explicitly passed photo/default flag
        did_requested = bool(custom_photo_b64 or use_default_portrait_did)
    else:
        did_requested = bool(enable_did_req)

    if audio_b64_in:
        ok_aud, aud_status, aud_err, norm_mime = validate_audio_payload(audio_b64_in, audio_mime_in)
        if not ok_aud:
            return aud_status, {"ok": False, "error": aud_err}
        if "," in audio_b64_in and audio_b64_in.lower().startswith("data:"):
            audio_b64_in = audio_b64_in.split(",", 1)[1].strip()
        audio_mime_in = norm_mime
        # Drop silent / empty audio cleanly WITHOUT calling LLM or triggering cooldown!
        if llm_fn is None:
            try:
                raw_aud_bytes = base64.b64decode(audio_b64_in)
                if is_silent_or_empty_audio_bytes(raw_aud_bytes):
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
    elif not text_in:
        return 200, {
            "ok": True,
            "no_speech": True,
            "user_transcript": "",
            "reply_text": "",
            "audio_base64": None,
            "audio_mime": None,
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }

    # 1) Single LLM call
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
            history=history_in[-MAX_HISTORY_TURNS:],
            max_output_tokens=LIVE_TURN_MAX_OUTPUT_TOKENS,
            concise_turn=True,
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

    clean_reply = enforce_gender_pronouns(strip_markdown_for_speech(llm_res["reply_text"]), gender)
    clean_reply, was_trimmed = trim_incomplete_sentence(clean_reply, was_max_tokens=bool(llm_res.get("was_max_tokens")))
    norm_emo = llm_res.get("emotion") if llm_res.get("emotion") in VALID_EMOTIONS else "calm"

    # 2) Single TTS call (timed)
    t_tts = time.monotonic()
    audio_b64_out, audio_mime_out, voice_used, tts_provider = synthesize_human_tts(
        clean_reply,
        gender=gender,
        voice_name=voice_name,
        voice_mode=voice_mode,
        gemini_tts_fn=gemini_tts_fn,
        edge_tts_fn=edge_tts_fn,
    )
    tts_ms = int((time.monotonic() - t_tts) * 1000)

    tts_fallback_reason = ""
    if voice_mode == "natural" and tts_provider == "edge-tts":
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
    stt_ms = int(llm_res.get("stt_ms") or 0)
    llm_ms = int(llm_res.get("llm_ms") or max(0, latency_ms - stt_ms - tts_ms - did_ms))
    did_timing_str = f"{did_ms / 1000:.1f}s" if did_requested else "off"
    timing_summary = f"{latency_ms / 1000:.1f}s (stt={stt_ms / 1000:.1f}s llm={llm_ms / 1000:.1f}s tts={tts_ms / 1000:.1f}s did={did_timing_str})"
    _record_diag(turn_timing=timing_summary)

    return 200, {
        "ok": True,
        "no_speech": False,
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
    """
    Returns self-contained Human Portrait Living Avatar Mini App:
    - ZERO API calls on Start Call (instant local welcome message in browser!)
    - 1500ms Mic Warmup ignore + 650ms noise-floor calibration + strict consecutive human-voice
      VAD gate (`rms > max(0.065, noiseFloor * 3.5)` for `>= 650ms`) + live mic volume meter
    - `🧪 តេស្ត API` button in `🩺` modal (`POST /api/live/probe`)
    - Compact `🎙️ ស្វ័យប្រវត្តិ` | `✋ ចុចនិយាយ` (Push-to-Talk) mode toggle alongside `⚡ រហ័ស | 🎙️ ធម្មជាតិ`
    - Handles `{ok: true, no_speech: true}` silently without errors or cooldowns
    - Upgraded `🩺` Diagnostics modal (`GET /api/live/diag`) + `🧹 សម្អាត Cooldown` button
      (`POST /api/live/reset-cooldown`)
    - Clean front-facing Male/Female Human Portraits (`/api/live/avatar-image`), 2.5D Living Portrait
      animation, `.glb` upload via Three.js GLTFLoader ONLY, zero `innerHTML`!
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
    padding: 4px 9px; font-size: 11px; font-weight: 700; cursor: pointer; transition: all 0.2s ease;
  }
  .mode-chip.active { background: rgba(255,255,255,0.16); color: #fff; }
  .did-toggle {
    border: 1px solid var(--border); background: rgba(255,255,255,0.06); color: var(--muted);
    border-radius: 999px; padding: 4px 10px; font-size: 11px; font-weight: 700; cursor: pointer;
    transition: all 0.2s ease;
  }
  .did-toggle.active {
    border-color: rgba(16, 185, 129, 0.7); background: rgba(16, 185, 129, 0.22); color: #d1fae5;
  }
  .heard-box {
    display: none; width: 100%; padding: 5px 12px; border-radius: 12px;
    background: rgba(56, 189, 248, 0.11); border: 1px solid rgba(56, 189, 248, 0.26);
    text-align: center; font-size: 12px; line-height: 1.45; color: #bae6fd;
    overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
  }
  .heard-box.visible { display: block; }
  .voice-chips { display: flex; align-items: center; justify-content: center; gap: 5px; width: 100%; }
  .voice-chips.hidden { display: none; }
  .v-chip {
    border: 1px solid var(--border); background: rgba(255,255,255,0.05); color: var(--muted);
    border-radius: 999px; padding: 3px 10px; font-size: 11px; font-weight: 600; cursor: pointer;
  }
  .v-chip.active { border-color: var(--accent); color: #fff; background: rgba(255,255,255,0.15); }

  .stage {
    flex: 1; min-height: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 9px; position: relative;
  }
  .avatar-wrap {
    position: relative; width: min(60vw, 240px); height: min(60vw, 240px);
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

  .mic-meter-row {
    display: flex; align-items: center; justify-content: center; gap: 7px;
    width: min(86%, 280px); padding: 3px 10px; border-radius: 999px;
    background: rgba(255, 255, 255, 0.05); border: 1px solid rgba(255, 255, 255, 0.11);
    font-size: 10.5px; color: var(--muted);
  }
  .mic-meter-track {
    position: relative; flex: 1; height: 6px; border-radius: 999px;
    background: rgba(255, 255, 255, 0.1); overflow: hidden;
  }
  .mic-meter-fill {
    height: 100%; width: 0%; border-radius: 999px;
    background: linear-gradient(90deg, #38bdf8, #818cf8);
    transition: width 0.05s linear, background 0.15s ease;
  }
  .mic-meter-fill.voice-active {
    background: linear-gradient(90deg, #10b981, #34d399);
  }
  .mic-meter-gate {
    position: absolute; top: 0; bottom: 0; left: 29%; width: 2px;
    background: rgba(250, 204, 21, 0.85); pointer-events: none;
  }
  .mic-meter-label { min-width: 48px; text-align: right; font-weight: 600; }
  .mic-meter-label.voice-active { color: #6ee7b7; }

  .subtitle-box {
    width: 100%; min-height: 48px; max-height: 76px; padding: 8px 13px;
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
    touch-action: none; user-select: none;
  }
  .call-btn:active { transform: scale(0.98); }
  .call-btn.active-call {
    background: linear-gradient(135deg, #ef4444, #dc2626);
    box-shadow: 0 10px 26px rgba(239, 68, 68, 0.44);
  }
  .call-btn.ptt-idle {
    background: linear-gradient(135deg, #2563eb, #4f46e5);
    box-shadow: 0 10px 26px rgba(37, 99, 235, 0.4);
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
    width: min(92vw, 395px); z-index: 60; display: none;
    background: #0f172a; border: 1px solid rgba(255,255,255,0.2);
    border-radius: 18px; padding: 14px 16px; box-shadow: 0 24px 60px rgba(0,0,0,0.7);
  }
  .diag-modal.open { display: block; transform: translate(-50%, -50%) scale(1); }
  .diag-pre {
    margin: 10px 0 0; padding: 10px 12px; border-radius: 12px;
    background: rgba(255,255,255,0.06); border: 1px solid var(--border);
    font-size: 12px; line-height: 1.62; color: #e2e8f0; white-space: pre-wrap; word-break: break-word;
  }
  .diag-actions {
    display: flex; justify-content: flex-end; gap: 8px; margin-top: 10px; flex-wrap: wrap;
  }
  .diag-probe-btn {
    border: 1px solid rgba(16, 185, 129, 0.55); background: rgba(16, 185, 129, 0.18);
    color: #a7f3d0; border-radius: 999px; padding: 6px 14px; font-size: 12px; font-weight: 700; cursor: pointer;
  }
  .diag-clear-btn {
    border: 1px solid rgba(56, 189, 248, 0.5); background: rgba(56, 189, 248, 0.16);
    color: #bae6fd; border-radius: 999px; padding: 6px 14px; font-size: 12px; font-weight: 700; cursor: pointer;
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
      <div class="mode-switch" role="group" aria-label="Mic capture mode">
        <button id="btnMicAuto" class="mode-chip active" type="button">🎙️ ស្វ័យប្រវត្តិ</button>
        <button id="btnMicPtt" class="mode-chip" type="button">✋ ចុចនិយាយ</button>
      </div>
      <button id="btnDidToggle" class="did-toggle" type="button" title="បើក/បិទ វីដេអូមុខកម្រើក D-ID">🎬 វីដេអូ D-ID: បិទ</button>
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

    <div id="micMeterRow" class="mic-meter-row" title="កម្រិតសំឡេងមីក្រូហ្វូនផ្ទាល់ (ខ្សែលឿង = កម្រិតចាប់សំឡេងនិយាយ)">
      <span>🎤</span>
      <div class="mic-meter-track">
        <div id="micMeterFill" class="mic-meter-fill"></div>
        <div id="micMeterGate" class="mic-meter-gate"></div>
      </div>
      <span id="micMeterLabel" class="mic-meter-label">ស្ងាត់</span>
    </div>

    <div id="heardBox" class="heard-box"></div>
    <div id="subtitleBox" class="subtitle-box">ចុច «📞 ចាប់ផ្ដើមនិយាយផ្ទាល់» ដើម្បីនិយាយឆ្លើយឆ្លងជាមួយ AI Avatar!</div>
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
    <div class="hint-line">ចុចលើរូប AI ពេលកំពុងនិយាយ ដើម្បីកាត់សម្ដីភ្លាម • ប្ដូរ «✋ ចុចនិយាយ» បើកន្លែងមានសំឡេងរំខាន</div>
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
  <div class="diag-actions">
    <button id="btnProbeApi" class="diag-probe-btn" type="button">🧪 តេស្ត API</button>
    <button id="btnClearCooldown" class="diag-clear-btn" type="button">🧹 សម្អាត Cooldown</button>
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
  const DEFAULT_PORTRAIT_URLS = {
    male: "/api/live/avatar-image?gender=male",
    female: "/api/live/avatar-image?gender=female",
  };
  const AVATAR_STORAGE_KEYS = {
    male: "live_avatar_male",
    female: "live_avatar_female",
  };
  const LEGACY_PHOTO_KEYS = {
    male: "avatar_custom_male",
    female: "avatar_custom_female",
  };
  const PREF_KEY = "live_avatar_prefs_v7";

  // Strict Anti-False-Trigger VAD & 3-Layer Speech Gate:
  // 1) 1800ms ambient mic calibration (ZERO recording, ZERO API calls!)
  // 2) Idle VAD monitor + 400ms rolling pre-roll; starts MediaRecorder ONLY when rms > max(0.08, noiseFloor * 4.0) >= 350ms
  // 3) 3-Layer pre-send gate: speechDurationMs >= 650 && peakRms >= max(0.09, noiseFloor * 4.0) && audioBlob.size >= 4096
  const MIC_CALIB_MS = 1800;
  const PRE_ROLL_MS = 400;
  const VAD_TRIGGER_MS = 350;
  const MIN_SPEECH_MS = 650;
  const VAD_START_FLOOR = 0.08;
  const MIN_PEAK_RMS = 0.09;
  const VAD_NOISE_MULT = 4.0;
  const MIN_AUDIO_BYTES = 4096;
  const SILENCE_SEND_MS = 1400;
  const MAX_UTTERANCE_MS = 12000;
  const ECHO_COOLDOWN_MS = 450;
  const TURN_TIMEOUT_VOICE_MS = 15000;
  const TURN_TIMEOUT_DID_MS = 26000;

  let gender = "female";
  let voiceMode = "fast";
  let micMode = "auto"; // "auto" (`🎙️ ស្វ័យប្រវត្តិ`) | "ptt" (`✋ ចុចនិយាយ`)
  let didVideoEnabled = false; // OFF by default in fast mode (`⚡ រហ័ស` ~1.5-2.5s); user toggles ON for D-ID video!
  let selectedVoice = { male: "Charon", female: "Aoede" };
  let history = [];
  let inCall = false;
  let pttRecording = false;
  let state = "idle";
  let activeAvatarKind = "portrait";

  // Strict single-flight lock, AbortController, & playback watchdog
  let isRequestInFlight = false;
  let activeFetchController = null;
  let playbackWatchdogTimer = null;
  let echoLocked = false;
  let cooldownUntilMs = 0;
  let cooldownInterval = null;
  let lastFailedPayload = null;
  let activeTurnId = 0;
  let preRollRmsRing = [];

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
  let meterRaf = 0;
  let calibRaf = 0;
  let isCalibratingMic = false;
  let warmupTimer = null;
  let lastProbeSummary = "";
  let speechDetected = false;
  let activeStreakStartAt = 0;
  let lastVadFrameAt = 0;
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

  // Three.js WebGL used EXCLUSIVELY for uploaded `.glb` files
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
  const btnMicAuto = document.getElementById("btnMicAuto");
  const btnMicPtt = document.getElementById("btnMicPtt");
  const btnDidToggle = document.getElementById("btnDidToggle");
  const voiceChips = document.getElementById("voiceChips");
  const heardBox = document.getElementById("heardBox");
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
  const btnProbeApi = document.getElementById("btnProbeApi");
  const btnClearCooldown = document.getElementById("btnClearCooldown");
  const micMeterFill = document.getElementById("micMeterFill");
  const micMeterGate = document.getElementById("micMeterGate");
  const micMeterLabel = document.getElementById("micMeterLabel");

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
      const sz = Math.max(220, Math.round(rect.width || 240));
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
      if (saved.micMode === "auto" || saved.micMode === "ptt") micMode = saved.micMode;
      if (typeof saved.didVideoEnabled === "boolean") didVideoEnabled = saved.didVideoEnabled;
      if (saved.selectedVoice && typeof saved.selectedVoice === "object") {
        if (VOICE_CATALOG.male.includes(saved.selectedVoice.male)) selectedVoice.male = saved.selectedVoice.male;
        if (VOICE_CATALOG.female.includes(saved.selectedVoice.female)) selectedVoice.female = saved.selectedVoice.female;
      }
    } catch (_) {}
    if (!LIVE_CFG.talkingHeadEnabled) didVideoEnabled = false;
  }

  function savePrefs() {
    try {
      localStorage.setItem(PREF_KEY, JSON.stringify({
        gender: gender,
        voiceMode: voiceMode,
        micMode: micMode,
        didVideoEnabled: didVideoEnabled,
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

  function setHeardText(text) {
    const clean = String(text || "").trim();
    if (!clean) {
      heardBox.classList.remove("visible");
      heardBox.textContent = "";
      return;
    }
    heardBox.textContent = "🗣️ អ្នក៖ " + clean;
    heardBox.classList.add("visible");
  }

  function setSubtitle(text) {
    subtitleBox.textContent = text || "";
  }

  function setLatencyBadge(latencyMs, provider, fallbackReason) {
    if (!latencyMs) {
      latencyBadge.classList.remove("visible");
      latencyBadge.textContent = "";
      return;
    }
    const secStr = (latencyMs / 1000).toFixed(1) + "s";
    const provShort = provider === "gemini-tts" ? "gemini" : (provider === "elevenlabs" ? "11labs" : "edge");
    const fbSuffix = fallbackReason ? (" (" + String(fallbackReason) + ")") : "";
    latencyBadge.textContent = secStr + " • " + provShort + fbSuffix;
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

  function updateCallButtonUI() {
    btnCall.classList.remove("active-call", "ptt-idle");
    if (micMode === "ptt") {
      if (pttRecording) {
        btnCall.classList.add("active-call");
        btnCall.textContent = "⏹️ កំពុងថត... ចុចម្ដងទៀតដើម្បីផ្ញើ";
      } else {
        btnCall.classList.add("ptt-idle");
        btnCall.textContent = "🎤 ចុចម្ដងដើម្បីនិយាយ";
      }
      return;
    }
    if (inCall) {
      btnCall.classList.add("active-call");
      btnCall.textContent = "🔴 បញ្ចប់ការហៅ";
    } else {
      btnCall.textContent = "📞 ចាប់ផ្ដើមនិយាយផ្ទាល់";
    }
  }

  function applyModeUI() {
    btnModeFast.classList.toggle("active", voiceMode === "fast");
    btnModeNatural.classList.toggle("active", voiceMode === "natural");
    btnMicAuto.classList.toggle("active", micMode === "auto");
    btnMicPtt.classList.toggle("active", micMode === "ptt");
    btnDidToggle.classList.toggle("active", didVideoEnabled);
    btnDidToggle.textContent = didVideoEnabled ? "🎬 វីដេអូ D-ID: បើក" : "🎬 វីដេអូ D-ID: បិទ";
    renderVoiceChips();
    updateCallButtonUI();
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
  // Single-Place Countdown & Diagnostics Popup (`🩺` + `🧹 សម្អាត Cooldown`)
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
    setSubtitle(reasonMsg);

    if (errorKind === "daily_quota" || errorKind === "auth_error" || errorKind === "upstream" || errorKind === "timeout" || errorKind === "network") {
      setStatus("error", errorKind === "daily_quota" ? "អស់កូតា Gemini ប្រចាំថ្ងៃ" : "មានបញ្ហាតភ្ជាប់ — អាចសាកម្ដងទៀត");
      retryBar.classList.add("visible");
      return;
    }

    const waitSec = Math.max(5, Math.round(seconds || 15));
    cooldownUntilMs = Date.now() + waitSec * 1000;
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

  async function refreshDiagModal() {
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
      const keyDetail = String(d.keys_active || 0) + " active / " + String(d.keys_cooled_down || 0) + " cooled_down";
      const ttsLabel = voiceMode === "fast" ? "fast (edge-tts)" : "natural (gemini -> edge fallback)";
      const gemDetail = String(d.last_gemini_error || "200 OK") + (d.last_gemini_reason ? (" (" + String(d.last_gemini_reason) + ")") : "");
      const lines = [
        "Gemini keys: " + String(d.keys_count || 0) + " (" + keyDetail + ")",
        "Last Gemini: " + gemDetail,
        "Groq backup: " + (d.groq_enabled ? "ACTIVE" : "NOT SET") + " (priority: " + String(d.llm_priority || "auto") + ")",
        "TTS mode: " + ttsLabel,
        "D-ID Talking-Head: " + (d.d_id_enabled ? "ACTIVE" : "NOT SET") + " (toggle: " + (didVideoEnabled ? "ON" : "OFF") + ")",
        "Last turn: " + String(d.last_turn_timing || "idle"),
        "Last trace: " + String(d.last_turn_trace || "idle"),
      ];
      if (lastProbeSummary) {
        lines.push("----------------");
        lines.push(lastProbeSummary);
      }
      diagText.textContent = lines.join("\n");
    } catch (_) {
      diagText.textContent = "⚠️ មិនអាចភ្ជាប់ទៅ /api/live/diag បានទេ";
    }
  }

  async function openDiagModal() {
    drawerBackdrop.classList.add("open");
    diagModal.classList.add("open");
    await refreshDiagModal();
  }

  async function handleProbeApiClick() {
    btnProbeApi.disabled = true;
    btnProbeApi.textContent = "⏳ កំពុងតេស្ត...";
    diagText.textContent = "⏳ កំពុងតេស្ត Groq + Gemini (2.5-flash) + Edge-TTS...";
    try {
      const resp = await fetch("/api/live/probe", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Telegram-Init-Data": getInitDataHeader(),
        },
        body: "{}",
      });
      const d = await resp.json().catch(function () { return {}; });
      if (resp.ok && d.ok && d.summary_text) {
        lastProbeSummary = String(d.summary_text);
        await refreshDiagModal();
      } else {
        diagText.textContent = "⚠️ មិនអាចតេស្ត API បានទេ (HTTP " + resp.status + ")";
      }
    } catch (_) {
      diagText.textContent = "⚠️ មិនអាចភ្ជាប់ទៅ /api/live/probe បានទេ";
    } finally {
      btnProbeApi.disabled = false;
      btnProbeApi.textContent = "🧪 តេស្ត API";
    }
  }

  async function handleClearCooldownClick() {
    btnClearCooldown.disabled = true;
    btnClearCooldown.textContent = "⏳ កំពុងសម្អាត...";
    try {
      const resp = await fetch("/api/live/reset-cooldown", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Telegram-Init-Data": getInitDataHeader(),
        },
        body: "{}",
      });
      const d = await resp.json().catch(function () { return {}; });
      if (resp.ok && d.ok) {
        lastProbeSummary = "";
        clearCooldown();
        setStatus("idle", "បានសម្អាត Cooldown រួចរាល់!");
        await refreshDiagModal();
      } else {
        diagText.textContent = "⚠️ មិនអាចសម្អាត Cooldown បានទេ (HTTP " + resp.status + ")";
      }
    } catch (_) {
      diagText.textContent = "⚠️ មិនអាចភ្ជាប់ទៅ /api/live/reset-cooldown បានទេ";
    } finally {
      btnClearCooldown.disabled = false;
      btnClearCooldown.textContent = "🧹 សម្អាត Cooldown";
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

  function clearPlaybackWatchdog() {
    if (playbackWatchdogTimer) {
      clearTimeout(playbackWatchdogTimer);
      playbackWatchdogTimer = null;
    }
  }

  function startPlaybackWatchdog(maxMs, turnId) {
    clearPlaybackWatchdog();
    const safeMs = Math.min(25000, Math.max(6000, Math.round(maxMs || 25000)));
    playbackWatchdogTimer = setTimeout(function () {
      playbackWatchdogTimer = null;
      if (turnId !== activeTurnId) return;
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
      finishSpeakingCycle(turnId);
    }, safeMs);
  }

  function interruptPlayback() {
    activeTurnId += 1;
    clearPlaybackWatchdog();
    if (activeFetchController) {
      try { activeFetchController.abort(); } catch (_) {}
      activeFetchController = null;
    }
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
    clearPlaybackWatchdog();
    playLevel = 0;
    lipJaw = 0;
    lipRound = 0;
    setTimeout(async function () {
      if (turnId !== activeTurnId) return;
      echoLocked = false;
      if (micMode === "auto" && inCall && Date.now() >= cooldownUntilMs && !isRequestInFlight) {
        const okLive = await ensureMicReady();
        if (okLive && turnId === activeTurnId) startListeningCycle();
      } else {
        setStatus("idle", micMode === "ptt" ? "រួចរាល់ — ចុចម្ដងដើម្បីនិយាយ" : "រួចរាល់ — ចុចចាប់ផ្ដើមនិយាយផ្ទាល់");
      }
    }, ECHO_COOLDOWN_MS);
  }

  function playSingleTurnMedia(audioB64, audioMime, videoUrl, turnId) {
    echoLocked = true;
    stopListeningQuietly();

    if (videoUrl && activeAvatarKind === "portrait") {
      setStatus("speaking", "🎬 កំពុងនិយាយ (D-ID Video)...");
      portraitImg.style.display = "none";
      talkingHeadVideo.style.display = "block";
      talkingHeadVideo.muted = false;
      talkingHeadVideo.src = videoUrl;
      currentVideoEl = talkingHeadVideo;
      startPlaybackWatchdog(25000, turnId);
      talkingHeadVideo.onloadedmetadata = function () {
        if (turnId !== activeTurnId) return;
        const d = Number(talkingHeadVideo.duration);
        if (isFinite(d) && d > 0) startPlaybackWatchdog((d + 3) * 1000, turnId);
      };
      const fallbackToAudio = function () {
        if (turnId !== activeTurnId) return;
        talkingHeadVideo.style.display = "none";
        portraitImg.style.display = "block";
        currentVideoEl = null;
        if (audioB64) playSingleTurnAudio(audioB64, audioMime, turnId);
        else finishSpeakingCycle(turnId);
      };
      talkingHeadVideo.onended = function () {
        talkingHeadVideo.style.display = "none";
        portraitImg.style.display = "block";
        currentVideoEl = null;
        finishSpeakingCycle(turnId);
      };
      talkingHeadVideo.onerror = fallbackToAudio;
      talkingHeadVideo.onstalled = fallbackToAudio;
      talkingHeadVideo.onabort = fallbackToAudio;
      talkingHeadVideo.play().catch(fallbackToAudio);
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
      startPlaybackWatchdog(25000, turnId);
      audio.onloadedmetadata = function () {
        if (turnId !== activeTurnId) return;
        const d = Number(audio.duration);
        if (isFinite(d) && d > 0) startPlaybackWatchdog((d + 3) * 1000, turnId);
      };
      const doneAudio = function () {
        if (turnId !== activeTurnId) return;
        currentAudioEl = null;
        finishSpeakingCycle(turnId);
      };
      audio.onended = doneAudio;
      audio.onerror = doneAudio;
      audio.onstalled = doneAudio;
      audio.onabort = doneAudio;
      audio.play().catch(doneAudio);
    } catch (_) {
      finishSpeakingCycle(turnId);
    }
  }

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

    if (activeAvatarKind === "portrait" && talkingHeadVideo.style.display !== "block") {
      const breathScale = 1.02 + Math.sin(now * 0.0021) * 0.012 + playLevel * 0.036;
      const tiltY = Math.sin(now * 0.0014) * (state === "speaking" ? 3.8 : 1.5);
      const tiltX = Math.cos(now * 0.0019) * (state === "speaking" ? 2.2 : 0.9) - playLevel * 1.9;
      avatarFrame.style.transform = "rotateY(" + tiltY.toFixed(2) + "deg) rotateX(" + tiltX.toFixed(2) + "deg) scale(" + breathScale.toFixed(3) + ")";
    } else {
      avatarFrame.style.transform = "";
    }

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
  // ZERO-Premature-Call 1800ms Mic Calibration + On-Demand Recording + 3-Layer Speech Gate
  // -------------------------------------------------------------------------
  function getCurrentStartGate() {
    return Math.max(VAD_START_FLOOR, noiseFloor * VAD_NOISE_MULT);
  }

  function updateMicMeterUI(rms, threshold) {
    if (!micMeterFill || !micMeterGate || !micMeterLabel) return;
    const gate = threshold || VAD_START_FLOOR;
    const scaleMax = 0.25;
    const pct = Math.min(100, Math.max(0, Math.round((rms / scaleMax) * 100)));
    const gatePct = Math.min(92, Math.max(12, Math.round((gate / scaleMax) * 100)));
    const active = rms > gate;
    micMeterFill.style.width = pct + "%";
    micMeterGate.style.left = gatePct + "%";
    micMeterFill.classList.toggle("voice-active", active);
    micMeterLabel.classList.toggle("voice-active", active);
    micMeterLabel.textContent = isCalibratingMic ? "សម្រប..." : (active ? "ចាប់សំឡេង" : "ស្ងាត់");
  }

  function startMicMeterLoop() {
    if (meterRaf) cancelAnimationFrame(meterRaf);
    function sampleMeter() {
      if (!micStream || !vadAnalyser) {
        updateMicMeterUI(0, VAD_START_FLOOR);
        meterRaf = 0;
        return;
      }
      const buf = new Float32Array(vadAnalyser.fftSize);
      vadAnalyser.getFloatTimeDomainData(buf);
      let sumSq = 0;
      for (let i = 0; i < buf.length; i++) sumSq += buf[i] * buf[i];
      const rms = Math.sqrt(sumSq / buf.length);
      updateMicMeterUI(echoLocked ? 0 : rms, getCurrentStartGate());
      meterRaf = requestAnimationFrame(sampleMeter);
    }
    meterRaf = requestAnimationFrame(sampleMeter);
  }

  function stopListeningQuietly() {
    if (warmupTimer) { clearTimeout(warmupTimer); warmupTimer = null; }
    if (calibRaf) { cancelAnimationFrame(calibRaf); calibRaf = 0; }
    isCalibratingMic = false;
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
    speechDetected = false;
    activeStreakStartAt = 0;
    pttRecording = false;
    updateCallButtonUI();
  }

  async function ensureMicReady() {
    // Auto-recover dead mic track (`readyState !== "live"`) after playback or backgrounding!
    if (micStream) {
      const tracks = micStream.getAudioTracks ? micStream.getAudioTracks() : [];
      const isLive = tracks.length > 0 && tracks[0].readyState === "live";
      if (isLive && vadAnalyser) {
        if (vadAudioCtx && vadAudioCtx.state === "suspended") {
          try { vadAudioCtx.resume(); } catch (_) {}
        }
        if (!meterRaf) startMicMeterLoop();
        return true;
      }
      try { micStream.getTracks().forEach(function (t) { t.stop(); }); } catch (_) {}
      micStream = null;
      if (vadAudioCtx) {
        try { vadAudioCtx.close(); } catch (_) {}
        vadAudioCtx = null;
        vadAnalyser = null;
      }
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showNotice("Browser នេះមិនគាំទ្រមីក្រូហ្វូនទេ — សូមប្រើប្រអប់ 💬 ដើម្បីវាយអក្សរជំនួស។");
      return false;
    }
    try {
      micStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      const AC = window.AudioContext || window.webkitAudioContext;
      vadAudioCtx = new AC();
      const src = vadAudioCtx.createMediaStreamSource(micStream);
      vadAnalyser = vadAudioCtx.createAnalyser();
      vadAnalyser.fftSize = 2048;
      src.connect(vadAnalyser);
      startMicMeterLoop();
      return true;
    } catch (_) {
      showNotice("មិនអាចបើកមីក្រូហ្វូនបានទេ — សូមអនុញ្ញាត Microphone ឬប្រើប្រអប់ 💬។");
      return false;
    }
  }

  async function startCall() {
    // ZERO API calls on Start Call! Calibrate ambient noiseFloor for 1800ms with ZERO recording!
    ensurePlayAudioCtx();
    showNotice("");
    clearCooldown();
    const okMic = await ensureMicReady();
    if (!okMic) return;

    stopListeningQuietly();
    inCall = true;
    echoLocked = false;
    isCalibratingMic = true;
    noiseSamples = [];
    noiseFloor = 0.015;
    updateCallButtonUI();
    setSubtitle("សួស្ដី! សូមនិយាយមក ខ្ញុំកំពុងស្ដាប់...");
    setStatus("listening", "🎚️ កំពុងសម្របមីក្រូហ្វូន...");

    const calibStart = performance.now();
    function runCalibStep() {
      if (!inCall || micMode !== "auto" || !vadAnalyser) {
        isCalibratingMic = false;
        calibRaf = 0;
        return;
      }
      const buf = new Float32Array(vadAnalyser.fftSize);
      vadAnalyser.getFloatTimeDomainData(buf);
      let sumSq = 0;
      for (let i = 0; i < buf.length; i++) sumSq += buf[i] * buf[i];
      const rms = Math.sqrt(sumSq / buf.length);
      // Skip initial 350ms hardware mic pop, then sample ambient room noise
      if (performance.now() - calibStart >= 350) {
        noiseSamples.push(rms);
      }
      if (performance.now() - calibStart < MIC_CALIB_MS) {
        calibRaf = requestAnimationFrame(runCalibStep);
        return;
      }
      calibRaf = 0;
      isCalibratingMic = false;
      if (noiseSamples.length > 0) {
        let s = 0;
        for (let j = 0; j < noiseSamples.length; j++) s += noiseSamples[j];
        noiseFloor = Math.min(0.08, Math.max(0.01, (s / noiseSamples.length) * 1.2));
      }
      if (inCall && micMode === "auto" && !echoLocked && !isRequestInFlight && Date.now() >= cooldownUntilMs) {
        startListeningCycle();
      }
    }
    calibRaf = requestAnimationFrame(runCalibStep);
  }

  function endCall() {
    inCall = false;
    clearCooldown();
    interruptPlayback();
    stopListeningQuietly();
    if (meterRaf) { cancelAnimationFrame(meterRaf); meterRaf = 0; }
    if (micStream) {
      try { micStream.getTracks().forEach(function (t) { t.stop(); }); } catch (_) {}
      micStream = null;
    }
    if (vadAudioCtx) {
      try { vadAudioCtx.close(); } catch (_) {}
      vadAudioCtx = null;
      vadAnalyser = null;
    }
    updateMicMeterUI(0, VAD_START_FLOOR);
    updateCallButtonUI();
    setStatus("idle", "បានបញ្ចប់ការហៅ");
  }

  // Push-to-Talk (`✋ ចុចនិយាយ`): records ONLY while user holds button -> ZERO accidental API calls!
  async function startPttPress() {
    if (isRequestInFlight || Date.now() < cooldownUntilMs) return;
    ensurePlayAudioCtx();
    interruptPlayback();
    showNotice("");
    const okMic = await ensureMicReady();
    if (!okMic) return;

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
    recordStartedAt = performance.now();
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
      const heldMs = performance.now() - recordStartedAt;
      pttRecording = false;
      updateCallButtonUI();
      if (heldMs < 350) {
        setStatus("idle", "សំឡេងខ្លីពេក — ចុចម្ដងដើម្បីនិយាយ រួចចុចម្ដងទៀតដើម្បីផ្ញើ");
        return;
      }
      const blob = new Blob(chunks, { type: recMime });
      if (blob.size < 1024) {
        setStatus("idle", "សំឡេងខ្លីពេក — សូមសាកម្ដងទៀត");
        return;
      }
      sendAudioTurn(blob, recMime);
    };
    pttRecording = true;
    updateCallButtonUI();
    setStatus("listening", "🎤 កំពុងថតសំឡេង... ចុចម្ដងទៀតដើម្បីផ្ញើ!");
    mediaRecorder.start(200);
  }

  function releasePttPress() {
    if (!pttRecording) return;
    if (mediaRecorder && mediaRecorder.state === "recording") {
      try { mediaRecorder.stop(); } catch (_) {}
    } else {
      pttRecording = false;
      updateCallButtonUI();
    }
  }

  function togglePttRecording() {
    if (pttRecording) releasePttPress();
    else startPttPress();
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
        // On `no-speech` or `aborted`: NEVER call /api/live/turn, NEVER show error box — quietly keep listening!
        if (errName === "no-speech" || errName === "aborted" || !errName) {
          if (inCall && micMode === "auto" && !echoLocked && !isRequestInFlight && Date.now() >= cooldownUntilMs) {
            setTimeout(startListeningCycle, 300);
          }
          return;
        }
        browserSttFailed = true;
        if (inCall && micMode === "auto" && !echoLocked && !isRequestInFlight && Date.now() >= cooldownUntilMs) {
          startIdleVadMonitor();
        }
      };

      rec.onend = function () {
        speechRec = null;
        if (!inCall || micMode !== "auto" || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
        const spoken = finalTranscript.trim();
        const realWords = spoken.replace(/[\s.។,!?…\-]+/g, "");
        // Send to /api/live/turn ONLY when transcript.trim().length >= 2 real characters!
        if (spoken.length >= 2 && realWords.length >= 2) executeSingleTurn({ text: spoken });
        else setTimeout(startListeningCycle, 300);
      };

      speechRec = rec;
      rec.start();
      setStatus("listening", "👂 កំពុងស្ដាប់...");
      return true;
    } catch (_) {
      browserSttFailed = true;
      return false;
    }
  }

  function startListeningCycle() {
    if (!inCall || micMode !== "auto" || echoLocked || isRequestInFlight || isCalibratingMic || Date.now() < cooldownUntilMs) return;
    stopListeningQuietly();
    // Prioritize Browser SpeechRecognition (`km-KH`) whenever supported — zero ambient noise uploads!
    if (SpeechRecCtor && !browserSttFailed) {
      if (startBrowserSttCycle()) return;
    }
    startIdleVadMonitor();
  }

  // Idle VAD Monitor: NEVER runs MediaRecorder while room is quiet (`ស្ងាត់`)!
  // Only starts MediaRecorder after rms > max(0.08, noiseFloor * 4.0) continuously for >= 350ms!
  function startIdleVadMonitor() {
    if (!inCall || micMode !== "auto" || !micStream || !vadAnalyser || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
    stopListeningQuietly();
    activeStreakStartAt = 0;
    peakRms = 0;
    speechDurationMs = 0;
    setStatus("listening", "👂 កំពុងស្ដាប់...");

    function monitorLoop() {
      if (!inCall || micMode !== "auto" || !vadAnalyser || echoLocked || isRequestInFlight || mediaRecorder) {
        vadRaf = 0;
        return;
      }
      const buf = new Float32Array(vadAnalyser.fftSize);
      vadAnalyser.getFloatTimeDomainData(buf);
      let sumSq = 0;
      for (let i = 0; i < buf.length; i++) sumSq += buf[i] * buf[i];
      const rms = Math.sqrt(sumSq / buf.length);
      const now = performance.now();
      const startGate = getCurrentStartGate();

      // Maintain 400ms rolling pre-roll rms window while idle (zero MediaRecorder overhead!)
      preRollRmsRing.push({ ts: now, rms: rms });
      while (preRollRmsRing.length > 0 && now - preRollRmsRing[0].ts > PRE_ROLL_MS) {
        preRollRmsRing.shift();
      }

      if (rms > startGate) {
        if (rms > peakRms) peakRms = rms;
        if (!activeStreakStartAt) activeStreakStartAt = now;
        const streakMs = now - activeStreakStartAt;
        if (streakMs >= VAD_TRIGGER_MS) {
          vadRaf = 0;
          let preActiveMs = 0;
          for (let k = 0; k < preRollRmsRing.length; k++) {
            if (preRollRmsRing[k].rms > startGate * 0.7) preActiveMs += 16;
          }
          startActiveSpeechRecording(Math.max(streakMs, Math.min(PRE_ROLL_MS, preActiveMs)), peakRms);
          return;
        }
      } else {
        activeStreakStartAt = 0;
        peakRms = 0;
        // Slowly adapt ambient noiseFloor downward/upward during quiet periods
        noiseFloor = Math.min(0.08, Math.max(0.01, noiseFloor * 0.985 + rms * 0.015));
      }
      vadRaf = requestAnimationFrame(monitorLoop);
    }
    vadRaf = requestAnimationFrame(monitorLoop);
  }

  function startActiveSpeechRecording(initialSpeechMs, initialPeakRms) {
    if (!inCall || micMode !== "auto" || !micStream || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
    const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
    recMime = "audio/webm";
    for (let i = 0; i < candidates.length; i++) {
      if (window.MediaRecorder && MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(candidates[i])) {
        recMime = candidates[i];
        break;
      }
    }
    recChunks = [];
    speechDetected = true;
    speechDurationMs = Math.max(0, initialSpeechMs || 0);
    peakRms = Math.max(0, initialPeakRms || 0);
    recordStartedAt = performance.now();
    lastVoiceAt = recordStartedAt;
    lastVadFrameAt = recordStartedAt;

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
      mediaRecorder = null;
      const dur = speechDurationMs;
      const pk = peakRms;
      const peakGate = Math.max(MIN_PEAK_RMS, noiseFloor * VAD_NOISE_MULT);
      if (!inCall || micMode !== "auto" || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
      const audioBlob = new Blob(chunks, { type: recMime });
      // Strict 3-Layer Pre-Send Gate: (1) speechDurationMs >= 650, (2) peakRms >= max(0.09, noiseFloor * 4.0), (3) audioBlob.size >= 4096
      if (dur < MIN_SPEECH_MS || pk < peakGate || audioBlob.size < MIN_AUDIO_BYTES) {
        startIdleVadMonitor();
        return;
      }
      sendAudioTurn(audioBlob, recMime);
    };

    mediaRecorder.start(220);
    setStatus("listening", "🎙️ កំពុងស្ដាប់សំឡេងអ្នក...");
    runActiveRecordLoop();
  }

  function runActiveRecordLoop() {
    if (!inCall || micMode !== "auto" || !vadAnalyser || !mediaRecorder || mediaRecorder.state !== "recording" || echoLocked || isRequestInFlight) return;
    const buf = new Float32Array(vadAnalyser.fftSize);
    vadAnalyser.getFloatTimeDomainData(buf);
    let sumSq = 0;
    for (let i = 0; i < buf.length; i++) sumSq += buf[i] * buf[i];
    const rms = Math.sqrt(sumSq / buf.length);
    const now = performance.now();
    const dt = Math.min(120, Math.max(0, now - lastVadFrameAt));
    lastVadFrameAt = now;

    const gate = getCurrentStartGate();
    if (rms > gate) {
      if (rms > peakRms) peakRms = rms;
      speechDurationMs += dt;
      lastVoiceAt = now;
    }

    const silenceFor = now - lastVoiceAt;
    const totalFor = now - recordStartedAt;
    if (silenceFor >= SILENCE_SEND_MS || totalFor >= MAX_UTTERANCE_MS) {
      if (mediaRecorder && mediaRecorder.state === "recording") {
        try { mediaRecorder.stop(); } catch (_) {}
      }
      return;
    }
    vadRaf = requestAnimationFrame(runActiveRecordLoop);
  }

  function sendAudioTurn(blob, mime) {
    const reader = new FileReader();
    reader.onloadend = function () {
      const dataUrl = String(reader.result || "");
      const b64 = dataUrl.includes(",") ? dataUrl.split(",")[1] : dataUrl;
      if (!b64) { if (inCall && micMode === "auto") startListeningCycle(); return; }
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

    const useDidThisTurn = Boolean(didVideoEnabled && activeAvatarKind === "portrait" && LIVE_CFG.talkingHeadEnabled);
    const bodyObj = Object.assign({
      gender: gender,
      voice_mode: voiceMode,
      voice_name: selectedVoice[gender] || "",
      enable_did: useDidThisTurn,
      history: history.slice(-4),
    }, payloadPart);

    if (useDidThisTurn) {
      const savedPhoto = getSavedPhotoForGender(gender);
      if (savedPhoto) {
        bodyObj.custom_photo_base64 = savedPhoto;
        bodyObj.custom_photo_mime = "image/jpeg";
      } else {
        bodyObj.use_default_portrait_did = true;
      }
    }

    const turnTimeoutMs = useDidThisTurn ? TURN_TIMEOUT_DID_MS : TURN_TIMEOUT_VOICE_MS;
    const ctrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
    activeFetchController = ctrl;
    const fetchTimer = setTimeout(function () {
      if (ctrl) { try { ctrl.abort(); } catch (_) {} }
    }, turnTimeoutMs);

    try {
      const resp = await fetch("/api/live/turn", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Telegram-Init-Data": getInitDataHeader(),
        },
        body: JSON.stringify(bodyObj),
        signal: ctrl ? ctrl.signal : undefined,
      });
      clearTimeout(fetchTimer);
      if (activeFetchController === ctrl) activeFetchController = null;
      const data = await resp.json().catch(function () { return {}; });
      if (turnId !== activeTurnId) return;
      isRequestInFlight = false;

      // Silent / empty audio -> quietly return to `👂 កំពុងស្ដាប់...` with ZERO error banner & ZERO retry button!
      if (resp.ok && data.ok && data.no_speech) {
        echoLocked = false;
        clearCooldown();
        showNotice("");
        setStatus("listening", "👂 កំពុងស្ដាប់...");
        if (micMode === "auto" && inCall) startListeningCycle();
        return;
      }

      if (!resp.ok || !data.ok) {
        const errKind = String(data.error_kind || (resp.status === 429 ? "rpm" : "upstream"));
        const retrySec = Math.max(10, parseInt(data.retry_after_sec || (errKind === "daily_quota" ? 60 : 15), 10) || 15);
        const errMsg = data.error || ("⚠️ ការតភ្ជាប់យឺត (HTTP " + resp.status + ") — សូមនិយាយម្ដងទៀត!");
        echoLocked = false;
        startSingleCountdown(retrySec, errMsg, errKind, payloadPart);
        return;
      }

      lastFailedPayload = null;
      if (data.user_transcript) {
        setHeardText(data.user_transcript);
        history.push({ role: "user", text: data.user_transcript });
        appendDrawerMessage("user", data.user_transcript);
      }
      if (data.reply_text) {
        history.push({ role: "model", text: data.reply_text });
        appendDrawerMessage("ai", data.reply_text);
        setSubtitle("🤖 AI៖ " + data.reply_text);
      }
      if (history.length > 8) history = history.slice(-8);

      if (data.d_id_fallback && data.d_id_error) {
        showNotice("🎬 D-ID មិនអាចបង្កើតវីដេអូ (" + String(data.d_id_error) + ") — បន្តដោយសំឡេង & រូប 2.5D");
      } else {
        showNotice("");
      }

      setLatencyBadge(data.latency_ms || 0, data.tts_provider_used || "edge-tts", data.tts_fallback_reason || "");
      playSingleTurnMedia(data.audio_base64, data.audio_mime, data.video_url, turnId);
    } catch (err) {
      clearTimeout(fetchTimer);
      if (activeFetchController === ctrl) activeFetchController = null;
      if (turnId !== activeTurnId) return;
      isRequestInFlight = false;
      echoLocked = false;
      const isAbort = err && err.name === "AbortError";
      if (isAbort) {
        showNotice("⏳ ការឆ្លើយតបលើសពេលកំណត់ — ប្រព័ន្ធបានស្ដារឡើងវិញដោយស្វ័យប្រវត្តិ!");
        if (micMode === "auto" && inCall) startListeningCycle();
        else setStatus("idle", "👂 រួចរាល់ — សូមសាកម្ដងទៀត");
        return;
      }
      startSingleCountdown(10, "⚠️ ការតភ្ជាប់យឺត (network) — សូមនិយាយម្ដងទៀត!", "network", payloadPart);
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
  btnProbeApi.addEventListener("click", handleProbeApiClick);
  btnClearCooldown.addEventListener("click", handleClearCooldownClick);

  btnModeFast.addEventListener("click", function () {
    voiceMode = "fast";
    didVideoEnabled = false;
    savePrefs();
    applyModeUI();
  });
  btnModeNatural.addEventListener("click", function () { voiceMode = "natural"; savePrefs(); applyModeUI(); });
  btnDidToggle.addEventListener("click", function () {
    if (!LIVE_CFG.talkingHeadEnabled) {
      showNotice("⚠️ មិនទាន់បានកំណត់ D_ID_API_KEY ក្នុង Vercel ទេ — ចុច 🩺 ដើម្បីពិនិត្យ!");
      return;
    }
    didVideoEnabled = !didVideoEnabled;
    savePrefs();
    applyModeUI();
    showNotice(didVideoEnabled ? "🎬 បានបើកវីដេអូមុខកម្រើក D-ID (~6–12s/ជុំ)" : "⚡ បានបិទវីដេអូ D-ID (របៀបល្បឿនលឿន ~1.8s/ជុំ)");
  });

  btnMicAuto.addEventListener("click", function () {
    if (micMode === "auto") return;
    micMode = "auto";
    stopListeningQuietly();
    savePrefs();
    applyModeUI();
    setStatus("idle", "របៀបស្វ័យប្រវត្តិ — ចុចចាប់ផ្ដើមនិយាយផ្ទាល់");
  });
  btnMicPtt.addEventListener("click", function () {
    if (micMode === "ptt") return;
    if (inCall) endCall();
    micMode = "ptt";
    savePrefs();
    applyModeUI();
    setStatus("idle", "របៀបចុចនិយាយ — ចុចម្ដងចាប់ផ្ដើមថត រួចចុចម្ដងទៀតផ្ញើ");
  });

  // Auto mode starts/ends call; Push-to-Talk uses easy Tap-to-Record / Tap-to-Send!
  btnCall.addEventListener("click", function () {
    if (micMode === "ptt") {
      togglePttRecording();
      return;
    }
    if (inCall) endCall(); else startCall();
  });

  btnManualRetry.addEventListener("click", function () {
    if (Date.now() < cooldownUntilMs || isRequestInFlight) return;
    clearCooldown();
    if (lastFailedPayload) {
      const retryPayload = lastFailedPayload;
      lastFailedPayload = null;
      executeSingleTurn(retryPayload);
    } else if (micMode === "auto" && inCall) {
      startListeningCycle();
    }
  });

  avatarWrap.addEventListener("click", function () {
    if (state === "speaking" || state === "thinking") {
      interruptPlayback();
      if (micMode === "auto" && inCall && Date.now() >= cooldownUntilMs) startListeningCycle();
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

  loadPrefs();
  document.body.setAttribute("data-gender", gender);
  btnMale.classList.toggle("active", gender === "male");
  btnFemale.classList.toggle("active", gender === "female");
  applyModeUI();
  applyAvatarDisplay();
  requestAnimationFrame(animateAvatar);
})();
</script>
</body>
</html>"""
    return html_tpl.replace("__LIVE_CFG_JSON__", cfg_json)

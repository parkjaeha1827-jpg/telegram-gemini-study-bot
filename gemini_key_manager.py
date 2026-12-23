"""
gemini_key_manager.py - Shared Multi-GEMINI_API_KEY Pool, Round-Robin Rotation & Cooldown Failover

Lightweight zero-dependency module (Python standard library ONLY) shared by:
  (a) Vercel Telegram Bot (gemini_solver.py, bot_core.py, torn_paper_reconstructor.py,
      voice_reader_service.py, live_service.py)
  (b) Render Telegram Userbot (personal_userbot.py)

Security & Compatibility Guarantees:
- 100% backward compatible with a single `GEMINI_API_KEY`.
- Automatically gathers & deduplicates keys from:
    1. `GEMINI_API_KEYS` (comma, semicolon, or newline separated)
    2. `GEMINI_API_KEY`
    3. `GEMINI_API_KEY_1` .. `GEMINI_API_KEY_10`
- Never hardcodes, logs, prints, or writes raw API keys to disk (disk cooldown state uses SHA-256 hashes).
- Thread-safe Round-Robin with random cold-start offset so serverless instances spread load evenly.
- Automatic cooldowns:
    * 429 / RESOURCE_EXHAUSTED / quota -> 90s
    * 403 / 401 / API_KEY_INVALID / PERMISSION_DENIED -> 1800s (30 min)
    * 503 transient overload -> 30s
  If every key is cooling down, picks the key closest to expiry so the service never hard-stalls.
"""

import hashlib
import json
import os
import random
import re
import tempfile
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

COOLDOWN_RATE_LIMIT_SECONDS = 90.0
COOLDOWN_AUTH_ERROR_SECONDS = 1800.0
COOLDOWN_TRANSIENT_SECONDS = 30.0

_KEY_SPLIT_RE = re.compile(r"[\s,;]+")
_LOCK = threading.Lock()
# Start at a random offset on cold start so parallel serverless containers don't all hit Key #1 together
_ROTATION_INDEX = random.randint(0, 999999)
# Maps key_hash -> {"until": epoch_float, "reason": str}
_COOLDOWNS: Dict[str, Dict[str, Any]] = {}
# Maps (model_name, key_hash) -> {"until": epoch_float, "reason": str}
_MODEL_KEY_COOLDOWNS: Dict[Tuple[str, str], Dict[str, Any]] = {}


def get_key_type(api_key: str) -> str:
    """Returns `'AQ'` for Vertex Express keys (`AQ.`), else `'AIza'`."""
    clean_k = _clean_single_key(api_key)
    return "AQ" if clean_k.startswith("AQ.") else "AIza"


def report_model_key_error(
    model_name: str,
    api_key: str,
    status_code: Optional[int] = None,
    error_text: str = "",
    cooldown_sec: Optional[float] = None,
) -> None:
    """Records a short cooldown strictly on `(model_name, key_hash)` so 403/404 on one model never burns the whole key."""
    clean_k = _clean_single_key(api_key)
    clean_m = (model_name or "").strip()
    if clean_m.startswith("models/"):
        clean_m = clean_m[len("models/"):]
    if not clean_k or not clean_m:
        return
    if cooldown_sec is not None:
        dur = max(15.0, float(cooldown_sec))
    elif status_code in (403, 404):
        dur = 180.0
    elif status_code == 429:
        dur = 90.0
    elif status_code == 503:
        dur = 30.0
    else:
        dur = 60.0
    kh = _key_hash(clean_k)
    now_epoch = time.time()
    with _LOCK:
        _MODEL_KEY_COOLDOWNS[(clean_m.lower(), kh)] = {
            "until": now_epoch + dur,
            "reason": f"HTTP{status_code}" if status_code else (error_text or "err")[:24],
        }


def is_model_key_in_cooldown(model_name: str, api_key: str) -> bool:
    clean_k = _clean_single_key(api_key)
    clean_m = (model_name or "").strip().lower()
    if clean_m.startswith("models/"):
        clean_m = clean_m[len("models/"):]
    if not clean_k or not clean_m:
        return False
    kh = _key_hash(clean_k)
    now_epoch = time.time()
    with _LOCK:
        entry = _MODEL_KEY_COOLDOWNS.get((clean_m, kh))
        if not entry:
            return False
        if now_epoch >= float(entry.get("until") or 0.0):
            _MODEL_KEY_COOLDOWNS.pop((clean_m, kh), None)
            return False
        return True


def clear_model_key_cooldowns() -> None:
    with _LOCK:
        _MODEL_KEY_COOLDOWNS.clear()


def _cooldown_file_path() -> str:
    if os.name != "nt" and os.path.isdir("/tmp"):
        return "/tmp/gemini_key_cooldowns.json"
    return os.path.join(tempfile.gettempdir(), "gemini_key_cooldowns.json")


def _key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:24]


def _clean_single_key(raw: str) -> str:
    cleaned = (raw or "").strip().strip('"').strip("'").strip()
    if not cleaned or cleaned.startswith("#"):
        return ""
    return cleaned


def _parse_key_tokens(value: Union[str, Iterable[str], None]) -> List[str]:
    if value is None:
        return []
    tokens: List[str] = []
    if isinstance(value, str):
        for part in _KEY_SPLIT_RE.split(value):
            k = _clean_single_key(part)
            if k:
                tokens.append(k)
    else:
        for item in value:
            if item is None:
                continue
            for part in _KEY_SPLIT_RE.split(str(item)):
                k = _clean_single_key(part)
                if k:
                    tokens.append(k)
    return tokens


def mask_api_key(api_key: str) -> str:
    """Masks an API key to show only first 4 and last 4 characters (e.g. AIza...9x2A)."""
    k = _clean_single_key(api_key)
    if not k:
        return "****"
    if len(k) <= 9:
        return k[:2] + "..." + k[-2:] if len(k) >= 4 else "****"
    return f"{k[:4]}...{k[-4:]}"


def _load_disk_cooldowns_locked(now_epoch: float) -> None:
    path = _cooldown_file_path()
    try:
        if not os.path.exists(path):
            return
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return
        for kh, entry in data.items():
            if not isinstance(kh, str) or not isinstance(entry, dict):
                continue
            until = float(entry.get("until") or 0.0)
            if until <= now_epoch:
                continue
            cur = _COOLDOWNS.get(kh)
            if cur is None or until > float(cur.get("until") or 0.0):
                _COOLDOWNS[kh] = {
                    "until": until,
                    "reason": str(entry.get("reason") or ""),
                }
    except Exception:
        pass


def _save_disk_cooldowns_locked(now_epoch: float) -> None:
    path = _cooldown_file_path()
    try:
        active = {
            kh: {"until": float(entry.get("until") or 0.0), "reason": str(entry.get("reason") or "")}
            for kh, entry in _COOLDOWNS.items()
            if float(entry.get("until") or 0.0) > now_epoch
        }
        tmp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(active, fh, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        pass


def _prune_expired_locked(now_epoch: float) -> None:
    expired = [kh for kh, entry in _COOLDOWNS.items() if float(entry.get("until") or 0.0) <= now_epoch]
    for kh in expired:
        _COOLDOWNS.pop(kh, None)


def get_all_gemini_keys(explicit: Union[str, Iterable[str], None] = None) -> List[str]:
    """
    Collects and deduplicates all configured Gemini API keys.
    If `explicit` is provided and non-empty, parses keys from `explicit`.
    Otherwise automatically collects from:
      1) `GEMINI_API_KEYS` (comma/semicolon/newline separated)
      2) `GEMINI_API_KEY` (legacy single key — 100% backward compatible)
      3) `GEMINI_API_KEY_1` through `GEMINI_API_KEY_10`
    """
    collected: List[str] = []
    if explicit is not None:
        explicit_tokens = _parse_key_tokens(explicit)
        if explicit_tokens:
            return list(dict.fromkeys(explicit_tokens))

    env_multi = os.environ.get("GEMINI_API_KEYS", "")
    if env_multi:
        collected.extend(_parse_key_tokens(env_multi))

    env_single = os.environ.get("GEMINI_API_KEY", "")
    if env_single:
        collected.extend(_parse_key_tokens(env_single))

    for idx in range(1, 11):
        val = os.environ.get(f"GEMINI_API_KEY_{idx}", "")
        if val:
            collected.extend(_parse_key_tokens(val))

    return list(dict.fromkeys(collected))


def mark_key_cooldown(
    api_key: str,
    seconds: float = COOLDOWN_RATE_LIMIT_SECONDS,
    reason: str = "",
) -> None:
    """Places a key into cooldown for `seconds` in memory and best-effort `/tmp/gemini_key_cooldowns.json`."""
    clean_k = _clean_single_key(api_key)
    if not clean_k:
        return
    kh = _key_hash(clean_k)
    now_epoch = time.time()
    until = now_epoch + max(1.0, float(seconds))
    with _LOCK:
        _load_disk_cooldowns_locked(now_epoch)
        _prune_expired_locked(now_epoch)
        existing = _COOLDOWNS.get(kh)
        if existing is None or until > float(existing.get("until") or 0.0):
            _COOLDOWNS[kh] = {"until": until, "reason": str(reason or "")[:60]}
        _save_disk_cooldowns_locked(now_epoch)


def classify_error_cooldown(
    status_code: Optional[int] = None,
    error_text: str = "",
) -> Tuple[float, str]:
    """
    Classifies a Gemini API error into (cooldown_seconds, short_reason):
    - 403 / 401 / API_KEY_INVALID / PERMISSION_DENIED -> 1800s (30 min)
    - 429 / RESOURCE_EXHAUSTED / quota / 1011 -> 90s
    - 503 / UNAVAILABLE / overloaded -> 30s
    - Otherwise -> (0.0, "")
    """
    low = (error_text or "").lower()
    if (
        status_code in (401, 403)
        or "api_key_invalid" in low
        or "api key not valid" in low
        or "permission_denied" in low
        or "permission denied" in low
        or "invalid api key" in low
    ):
        return COOLDOWN_AUTH_ERROR_SECONDS, f"HTTP {status_code or 403} Auth/Invalid"

    if (
        status_code in (429, 1011)
        or "resource_exhausted" in low
        or "quota" in low
        or "rate limit" in low
        or "rate_limit" in low
        or "too many requests" in low
    ):
        return COOLDOWN_RATE_LIMIT_SECONDS, f"HTTP {status_code or 429} Quota/RateLimit"

    if status_code == 503 or "overloaded" in low or "service unavailable" in low:
        return COOLDOWN_TRANSIENT_SECONDS, "HTTP 503 Busy"

    return 0.0, ""


def report_key_error(
    api_key: str,
    status_code: Optional[int] = None,
    error_text: str = "",
) -> float:
    """
    Inspects `status_code` and `error_text`; if key-related (429/quota/403/invalid/503),
    places `api_key` into the appropriate cooldown and returns the cooldown seconds applied.
    """
    secs, reason = classify_error_cooldown(status_code=status_code, error_text=error_text)
    if secs > 0:
        mark_key_cooldown(api_key, seconds=secs, reason=reason)
    return secs


def is_key_in_cooldown(api_key: str) -> bool:
    clean_k = _clean_single_key(api_key)
    if not clean_k:
        return False
    kh = _key_hash(clean_k)
    now_epoch = time.time()
    with _LOCK:
        _load_disk_cooldowns_locked(now_epoch)
        entry = _COOLDOWNS.get(kh)
        if not entry:
            return False
        if now_epoch >= float(entry.get("until") or 0.0):
            _COOLDOWNS.pop(kh, None)
            return False
        return True


def get_key_cooldown_remaining(api_key: str) -> float:
    clean_k = _clean_single_key(api_key)
    if not clean_k:
        return 0.0
    kh = _key_hash(clean_k)
    now_epoch = time.time()
    with _LOCK:
        _load_disk_cooldowns_locked(now_epoch)
        entry = _COOLDOWNS.get(kh)
        if not entry:
            return 0.0
        rem = float(entry.get("until") or 0.0) - now_epoch
        if rem <= 0.0:
            _COOLDOWNS.pop(kh, None)
            return 0.0
        return rem


def clear_key_cooldowns(remove_disk_file: bool = True) -> None:
    """Clears all recorded cooldowns (useful for unit tests)."""
    with _LOCK:
        _COOLDOWNS.clear()
        _MODEL_KEY_COOLDOWNS.clear()
        if remove_disk_file:
            try:
                p = _cooldown_file_path()
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


def filter_healthy_keys(keys: List[str], advance_rotation: bool = False) -> List[str]:
    """
    Orders `keys` with healthy (non-cooling) keys first (optionally Round-Robin rotated),
    followed by cooling keys sorted by earliest cooldown expiry so the system never hard-stalls.
    """
    global _ROTATION_INDEX
    clean_keys = list(dict.fromkeys(_clean_single_key(k) for k in keys if _clean_single_key(k)))
    if len(clean_keys) <= 1:
        return clean_keys

    now_epoch = time.time()
    healthy: List[str] = []
    cooling: List[Tuple[float, str]] = []

    with _LOCK:
        _load_disk_cooldowns_locked(now_epoch)
        _prune_expired_locked(now_epoch)
        for k in clean_keys:
            entry = _COOLDOWNS.get(_key_hash(k))
            until = float(entry.get("until") or 0.0) if entry else 0.0
            if until > now_epoch:
                cooling.append((until, k))
            else:
                healthy.append(k)

        if len(healthy) > 1:
            start = _ROTATION_INDEX % len(healthy)
            healthy = healthy[start:] + healthy[:start]
            if advance_rotation:
                _ROTATION_INDEX += 1

    cooling.sort(key=lambda item: item[0])
    return healthy + [k for _, k in cooling]


def get_ordered_keys(
    explicit: Union[str, Iterable[str], None] = None,
    advance_rotation: bool = True,
) -> List[str]:
    """Returns all configured Gemini API keys ordered for failover: Round-Robin healthy keys first, then earliest-expiring cooling keys."""
    keys = get_all_gemini_keys(explicit)
    return filter_healthy_keys(keys, advance_rotation=advance_rotation)


def get_next_key(explicit: Union[str, Iterable[str], None] = None) -> str:
    """Thread-safe Round-Robin selector returning the best healthy key (or soonest-expiring key if all are cooling)."""
    ordered = get_ordered_keys(explicit, advance_rotation=True)
    return ordered[0] if ordered else ""


def get_masked_key_status(explicit: Union[str, Iterable[str], None] = None) -> str:
    """
    Returns a human-readable Khmer status report of all configured Gemini API keys
    with keys masked to first 4 + last 4 chars (e.g. `AIza...9x2A`).
    Never exposes raw API keys.
    """
    keys = get_all_gemini_keys(explicit)
    if not keys:
        return (
            "🔑 **ស្ថានភាព Gemini API Keys**\n"
            "❌ មិនទាន់បានកំណត់ `GEMINI_API_KEY` ឬ `GEMINI_API_KEYS` ទេ។"
        )

    now_epoch = time.time()
    lines: List[str] = []
    healthy_count = 0

    with _LOCK:
        _load_disk_cooldowns_locked(now_epoch)
        _prune_expired_locked(now_epoch)
        for idx, k in enumerate(keys, start=1):
            masked = mask_api_key(k)
            entry = _COOLDOWNS.get(_key_hash(k))
            until = float(entry.get("until") or 0.0) if entry else 0.0
            if until > now_epoch:
                rem = int(round(until - now_epoch))
                reason = str(entry.get("reason") or "").strip()
                reason_tag = f" ({reason})" if reason else ""
                lines.append(f"{idx}. `{masked}` — ⏳ Cooldown នៅសល់ {rem}s{reason_tag}")
            else:
                healthy_count += 1
                lines.append(f"{idx}. `{masked}` — 🟢 ដំណើរការល្អ")

    header = (
        f"🔑 **ស្ថានភាព Gemini API Keys** ({healthy_count}/{len(keys)} ដំណើរការល្អ)\n"
        f"♻️ Rotation: Round-Robin + Auto-Failover (429: 90s | 403: 1800s)\n\n"
    )
    return header + "\n".join(lines)

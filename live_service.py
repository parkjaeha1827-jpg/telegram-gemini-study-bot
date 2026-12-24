"""
live_service.py - Clean Gemini Live-Style Multilingual Voice Chat (/live)
=========================================================================
Architecture:
1. Primary (`LIVE_NATIVE_WS_ENABLED=true`):
   - `POST /api/live/token` (alias `/api/live-token`) mints a short-lived Ephemeral Token
     via `v1beta/auth_tokens` ONLY. **NEVER returns raw GEMINI_API_KEY to the browser!**
   - Browser connects directly to Gemini Live WebSocket (`BidiGenerateContentConstrained`)
     with 16kHz mono PCM16 AudioWorklet capture (+ ScriptProcessor fallback) and immediate
     24kHz PCM streaming playback with true barge-in and auto-reconnect.
2. Clean Automatic Fallback (`authMode: "rest_fallback"`):
   - When the active key type (e.g. `AQ.` Vertex AI Express), env flag, or WebView cannot
     use ephemeral token WebSockets, the backend omits `token`/`wsUrl` cleanly and the
     client switches smoothly to `🔄 Fast` REST/SSE mode:
     cross-platform recorder (`audio/webm;codecs=opus` -> `audio/webm` -> `audio/mp4` -> 16kHz WAV),
     single-pass multilingual Gemini Flash SSE, sentence-by-sentence TTS with strict BCP-47
     voice selection (NEVER `th-TH` for Khmer!).
3. Adaptive Deep Reasoning (`POST /api/live/think`):
   - AST-safe local math verification + bounded deep reasoning via `gemini_key_manager`.
4. Strict Pure Cambodian Khmer Guard:
   - `contains_thai_script()` + `apply_live_khmer_guard()` logs `[LiveKhmerGuard] thai_detected=true`
     and regenerates/sanitizes 1× whenever Thai leaks into non-Thai responses.
"""

from __future__ import annotations

import ast
import base64
import datetime
import json
import math
import operator
import os
import re
import threading
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple
import requests

try:
    from model_config import (
        LIVE_WS_MODELS as _MC_LIVE_WS_MODELS,
        SMART_MODELS as _MC_SMART_MODELS,
        get_live_ws_models as _mc_get_live_ws_models,
        get_smart_models as _mc_get_smart_models,
        is_lite_model as _mc_is_lite_model,
    )
except ImportError:
    _MC_LIVE_WS_MODELS = (
        "gemini-2.5-flash-native-audio-preview-12-2025",
        "gemini-3.1-flash-live-preview",
        "gemini-4-live",
        "gemini-3.8-live",
    )
    _MC_SMART_MODELS = (
        "gemini-3.5-flash",
        "gemini-3.6-flash",
        "gemini-3.7-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-flash-latest",
    )

    def _mc_get_live_ws_models() -> Tuple[str, ...]:
        return _MC_LIVE_WS_MODELS

    def _mc_get_smart_models() -> Tuple[str, ...]:
        return _MC_SMART_MODELS

    def _mc_is_lite_model(model_name: str) -> bool:
        low = (model_name or "").strip().lower()
        return ("-lite" in low) or low.endswith("lite")


GEMINI_API_BASE_V1BETA = "https://generativelanguage.googleapis.com/v1beta"
LIVE_FALLBACK_MODELS = list(_MC_LIVE_WS_MODELS)
DEFAULT_LIVE_MODEL = LIVE_FALLBACK_MODELS[0]

# Thread-local keep-alive HTTP session (reuses TLS connections on Vercel warm instances)
_HTTP_LOCAL = threading.local()
_ORIG_REQUESTS_POST = requests.post


def _post_with_keepalive(url: str, **kwargs):
    """Uses thread-local requests.Session() in production, respects mocks on live_service.requests.post."""
    if requests.post is not _ORIG_REQUESTS_POST:
        return requests.post(url, **kwargs)
    sess = getattr(_HTTP_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        _HTTP_LOCAL.session = sess
    return sess.post(url, **kwargs)


def is_live_native_ws_enabled() -> bool:
    """Feature flag: LIVE_NATIVE_WS_ENABLED (default true)."""
    raw = (os.environ.get("LIVE_NATIVE_WS_ENABLED") or "true").strip().lower()
    return raw not in ("false", "0", "off", "no")


LIVE_SYSTEM_INSTRUCTION_MULTILINGUAL = (
    "You are a warm, natural, human-like multilingual voice assistant in a real-time call.\n"
    "1. LANGUAGE MIRRORING: Automatically detect the language the user just spoke and reply in THAT EXACT language "
    "with natural native accent, rhythm, and phrasing (e.g., Khmer->Khmer, English->English, Chinese->Chinese, "
    "Japanese->Japanese, Korean->Korean, French->French, Vietnamese->Vietnamese, etc.). Switch immediately if the user switches.\n"
    "2. STRICT PURE CAMBODIAN KHMER: Whenever speaking Khmer (km-KH), you MUST use ONLY pure standard Cambodian Khmer "
    "(U+1780..U+17FF Khmer script only). NEVER use ANY Thai script (U+0E00..U+0E7F), Thai polite particles "
    "(ครับ, ค่ะ, นะ, จ้ะ, ខាប់, ខា, ណាខា, សាវ៉ាត់ឌី), Lao, Hindi, Malay, or Indonesian words "
    "(e.g. \"fasih\", \"kalau\", \"jadi\", \"dan\", \"yang\", \"bisa\", \"tidak\"). Use natural Cambodian polite particles (បាទ / ចាស). "
    "Exception: ONLY output Thai if the user explicitly asks you to speak or translate into Thai.\n"
    "3. ADAPTIVE CAREFUL THINKING: For simple greetings or casual chat, reply instantaneously. "
    "For complex math, logic, facts, or multi-step questions, never guess—give a brief polite acknowledgement first "
    "if needed, think carefully, verify numbers, then deliver a clear concise answer.\n"
    "4. HUMAN BACK-AND-FORTH: Speak in 1–3 short, natural spoken sentences (no Markdown *, #, `, no URLs, no emoji lists). "
    "When helpful, end with ONE short natural follow-up question to keep the conversation flowing."
)

# Kept for backward compatibility with existing checks
LIVE_SYSTEM_INSTRUCTION_KH = (
    "You MUST speak ONLY pure standard Cambodian Khmer (ភាសាខ្មែរកម្ពុជាសុទ្ធ, Khmer script only). "
    "NEVER use ANY Thai, Malay, Indonesian, Lao, or Latin/English words "
    "(strictly forbidden words like \"fasih\", \"kalau\", \"jadi\", \"dan\", \"yang\", \"bisa\", \"tidak\", \"ครับ\", \"ค่ะ\", \"ណាខា\", \"សាវ៉ាត់ឌី\", \"ok\"). "
    "Pronounce Khmer words clearly at a natural steady pace, and directly answer the user's question concisely (1–3 sentences unless asked for details or a long story). "
    "No Markdown symbols (*, #, `)."
)

_THAI_SCRIPT_RE = re.compile(r"[\u0E00-\u0E7F]")
_THAI_LAO_HINDI_RE = re.compile(r"[\u0E00-\u0E7F\u0E80-\u0EFF\u0900-\u097F]+")
_KHMER_SCRIPT_RE = re.compile(r"[\u1780-\u17FF]")
_KHMER_THAI_PARTICLE_RE = re.compile(
    r"(?:សាវ៉ាត(?:់)?ឌី(?:ខាប់|ខា)?|ខុបឃុន(?:ខាប់|ខា)?|ណា(?:ក់)?ខាប់|ណា(?:ក់)?ខា|"
    r"(?:^|(?<=[\s,។!?]))ខាប់(?=$|[\s,។!?])|(?<=[\s,])ខា(?=$|[\s។!?]))"
)
_EXPLICIT_THAI_REQUEST_RE = re.compile(
    r"(?:ភាសាថៃ|ជាថៃ|បកប្រែ.{0,12}ថៃ|និយាយថៃ|speak\s+thai|in\s+thai|to\s+thai|thai\s+language|ภาษาไทย|แปล.{0,10}ไทย)",
    re.IGNORECASE,
)

# Safe BCP-47 voice map for fallback TTS (NEVER maps Khmer to th-TH!)
_BCP47_TTS_MAP: Dict[str, Tuple[str, str, str]] = {
    "km": ("km-KH", "km-KH-SreymomNeural", "km-KH-PisethNeural"),
    "en": ("en-US", "en-US-AriaNeural", "en-US-GuyNeural"),
    "zh": ("zh-CN", "zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural"),
    "ja": ("ja-JP", "ja-JP-NanamiNeural", "ja-JP-KeitaNeural"),
    "ko": ("ko-KR", "ko-KR-SunHiNeural", "ko-KR-InJoonNeural"),
    "fr": ("fr-FR", "fr-FR-DeniseNeural", "fr-FR-HenriNeural"),
    "vi": ("vi-VN", "vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural"),
    "th": ("th-TH", "th-TH-PremwadeeNeural", "th-TH-NiwatNeural"),
    "es": ("es-ES", "es-ES-ElviraNeural", "es-ES-AlvaroNeural"),
    "de": ("de-DE", "de-DE-KatjaNeural", "de-DE-ConradNeural"),
}


def contains_thai_script(text: str) -> bool:
    """Returns True if text contains any Thai Unicode character (U+0E00..U+0E7F)."""
    return bool(text and _THAI_SCRIPT_RE.search(text))


def contains_thai_lao_hindi(text: str) -> bool:
    """Returns True if text contains Thai/Lao/Hindi Unicode chars or Khmer-transliterated Thai particles."""
    if not text:
        return False
    return bool(_THAI_LAO_HINDI_RE.search(text) or _KHMER_THAI_PARTICLE_RE.search(text))


def is_thai_request(user_text: str) -> bool:
    """Returns True ONLY when the user explicitly asked to speak/translate Thai."""
    return bool(user_text and _EXPLICIT_THAI_REQUEST_RE.search(user_text))


def detect_text_language(text: str, hint: str = "") -> str:
    """Lightweight Unicode script language detector returning BCP-47 tag."""
    s = (text or "").strip()
    h = (hint or "").strip().lower()
    if s and _KHMER_SCRIPT_RE.search(s):
        return "km-KH"
    if s and re.search(r"[\u3040-\u30FF]", s):
        return "ja-JP"
    if s and re.search(r"[\uAC00-\uD7AF\u1100-\u11FF]", s):
        return "ko-KR"
    if s and re.search(r"[\u4E00-\u9FFF]", s):
        return "zh-CN"
    if s and _THAI_SCRIPT_RE.search(s):
        return "th-TH"
    if s and re.search(r"[ăâđêôơưĂÂĐÊÔƠƯảãạắằẳẵặấầẩẫậẻẽẹếềểễệỉĩịỏõọốồổỗộớờởỡợủũụứừửữựỳỷỹỵ]", s):
        return "vi-VN"
    if h:
        base = h.split("-")[0].split("_")[0]
        if base in _BCP47_TTS_MAP:
            return _BCP47_TTS_MAP[base][0]
    if s and re.search(r"[A-Za-z]", s):
        if re.search(r"\b(?:bonjour|merci|comment|vous|suis|est|pour|avec|très|ça)\b", s, re.IGNORECASE):
            return "fr-FR"
        return "en-US"
    return "km-KH"


def select_bcp47_tts_voice(text: str, detected_lang: str = "", gender: str = "female") -> Dict[str, str]:
    """
    Selects BCP-47 locale, gTTS code, and Edge-TTS neural voice.
    HARD GUARANTEE: NEVER returns `th-TH` for Khmer (`km`) text or hint!
    """
    lang_hint = (detected_lang or "").strip().lower()
    if (text and _KHMER_SCRIPT_RE.search(text)) or lang_hint.startswith("km"):
        bcp47, female_v, male_v = _BCP47_TTS_MAP["km"]
        base = "km"
    else:
        bcp47 = detect_text_language(text, hint=lang_hint)
        base = bcp47.split("-")[0]
        if base not in _BCP47_TTS_MAP:
            base = "en"
        bcp47, female_v, male_v = _BCP47_TTS_MAP[base]
    is_female = (gender or "female").strip().lower() != "male"
    gtts_map = {"zh": "zh-CN"}
    return {
        "bcp47": bcp47,
        "base": base,
        "gtts_lang": gtts_map.get(base, base),
        "edge_voice": female_v if is_female else male_v,
    }


def enforce_pure_khmer(text: str) -> str:
    """
    Zero-Thai Guard: removes Thai (U+0E00-0E7F), Lao (U+0E80-0EFF), Hindi (U+0900-097F)
    script and replaces/strips Thai polite particles transliterated in Khmer ('សាវ៉ាត់ឌី',
    'ខុបឃុន', 'ណាខា', 'ណាខាប់', standalone 'ខាប់'/'ខា') while keeping real Khmer words intact.
    """
    if not text:
        return ""
    s = str(text)
    s = _THAI_LAO_HINDI_RE.sub("", s)
    s = re.sub(r"សាវ៉ាត(?:់)?ឌី(?:ខាប់|ខា)?", "សួស្ដី", s)
    s = re.sub(r"ខុបឃុន(?:ខាប់|ខា)?", "អរគុណ", s)
    s = re.sub(r"ណា(?:ក់)?ខាប់", "បាទ", s)
    s = re.sub(r"ណា(?:ក់)?ខា", "ចាស", s)
    s = re.sub(r"(?:^|(?<=[\s,។!?]))ខាប់(?=$|[\s,។!?])", "បាទ", s)
    s = re.sub(r"(?<=[\s,])ខា(?=$|[\s។!?])", "", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\s+([។!?,\.])", r"\1", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _rewrite_to_pure_khmer_fast(text: str, api_keys: List[str]) -> Optional[str]:
    """Fast lite rewrite if Gemini accidentally outputs Thai/Lao mixed words despite prompt rules."""
    if not text or not api_keys:
        return None
    rewrite_prompt = (
        "បកប្រែ និងកែសម្រួលអត្ថបទខាងក្រោមនេះឱ្យទៅជា ភាសាខ្មែរស្តង់ដារកម្ពុជាសុទ្ធ ១០០% (km-KH)៖\n"
        "- លុបចោល ឬបកប្រែរាល់ពាក្យថៃ ឡាវ ហិណ្ឌី ឬពាក្យបន្ទរថៃ (ครับ, ค่ะ, นะ, จ้ะ, ខាប់, ខា, ណាខា, សាវ៉ាត់ឌី) "
        "មកជាភាសាខ្មែរធម្មជាតិសុទ្ធ (បាទ/ចាស, សួស្ដី, អរគុណ)។\n"
        "- រក្សាអត្ថន័យដើមទាំងស្រុង កុំបន្ថែមអធិប្បាយ និងហាមប្រើអក្សរថៃដាច់ខាត។\n\n"
        f"អត្ថបទ៖\n{text[:1800]}"
    )
    for k in api_keys[:2]:
        try:
            r = _post_with_keepalive(
                f"{GEMINI_API_BASE_V1BETA}/models/gemini-3.1-flash-lite:generateContent?key={k}",
                headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                json={
                    "contents": [{"role": "user", "parts": [{"text": rewrite_prompt}]}],
                    "generationConfig": {"temperature": 0.1, "maxOutputTokens": 1024},
                },
                timeout=(3.0, 4.5),
            )
            if r.status_code == 200:
                raw_content = getattr(r, "content", None)
                data = json.loads(raw_content.decode("utf-8", errors="replace")) if isinstance(raw_content, (bytes, bytearray)) else (r.json() or {})
                parts = (((data or {}).get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                out = " ".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
                out = re.sub(r"\[\[(?:HEARD|REPLY|LANG)\]\]", "", out, flags=re.IGNORECASE).strip()
                if out:
                    return enforce_pure_khmer(out)
        except Exception:
            continue
    return None


def apply_live_khmer_guard(
    text: str,
    target_lang: str = "",
    user_text: str = "",
    api_keys: Optional[List[str]] = None,
) -> Tuple[str, bool]:
    """
    Checks assistant text for unwanted Thai script (or Thai particles in Khmer mode).
    Returns `(sanitized_text, guard_triggered)`.
    Allows Thai ONLY when the user explicitly asked for Thai.
    """
    s = (text or "").strip()
    if not s:
        return "", False
    t_lang = (target_lang or "").strip().lower()
    if is_thai_request(user_text) or (t_lang.startswith("th") and not _KHMER_SCRIPT_RE.search(user_text)):
        return s, False
    is_km_context = t_lang.startswith("km") or bool(_KHMER_SCRIPT_RE.search(s)) or bool(_KHMER_SCRIPT_RE.search(user_text))
    leaked_thai = contains_thai_script(s) or (is_km_context and contains_thai_lao_hindi(s))
    if not leaked_thai:
        return s, False
    print(f"[LiveKhmerGuard] thai_detected=true lang={t_lang or 'auto'}", flush=True)
    if is_km_context and api_keys:
        rewritten = _rewrite_to_pure_khmer_fast(s, api_keys)
        if rewritten and not contains_thai_script(rewritten):
            return rewritten, True
    if is_km_context:
        return enforce_pure_khmer(s), True
    cleaned = _THAI_SCRIPT_RE.sub("", s)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    return cleaned, True


def _log_live_voice(
    mode: str,
    model: str,
    first_audio_ms: int,
    lang: str,
    thai_guard: str,
    status: str,
) -> None:
    """Standardized safe log line (no secrets, no raw transcripts)."""
    print(
        f"[LiveVoice] mode={mode} model={model or 'none'} first_audio_ms={int(first_audio_ms)} "
        f"lang={lang or 'auto'} thai_guard={thai_guard} status={status}",
        flush=True,
    )


def get_configured_live_model() -> str:
    """Returns configured GEMINI_LIVE_MODEL or default Live WS model."""
    env_model = (os.environ.get("GEMINI_LIVE_MODEL") or "").strip()
    if env_model:
        if env_model.startswith("models/"):
            env_model = env_model[len("models/"):]
        return env_model
    return DEFAULT_LIVE_MODEL


def _build_rest_fallback_payload(
    primary_model: str,
    models_list: List[str],
    healthy_count: int,
    total_keys: int,
    reason: str,
) -> Dict[str, Any]:
    """
    SAFE rest_fallback response: NEVER includes raw GEMINI_API_KEY, `token`, or `wsUrl`!
    """
    return {
        "ok": True,
        "ephemeral": False,
        "authMode": "rest_fallback",
        "wsEnabled": False,
        "apiVersion": "v1beta",
        "model": primary_model,
        "fallbackModels": models_list,
        "systemInstruction": LIVE_SYSTEM_INSTRUCTION_MULTILINGUAL,
        "healthyCount": healthy_count,
        "totalKeys": total_keys,
        "reason": reason,
    }


def create_live_ephemeral_token(
    api_key: Optional[str] = None,
    failed_key: Optional[str] = None,
    fail_reason: str = "",
) -> Tuple[int, Dict[str, Any]]:
    """
    Mints a short-lived Ephemeral Token ONLY for direct Gemini Live WebSocket (`v1beta/auth_tokens`).
    CRITICAL SECURITY GUARANTEE: NEVER returns raw `GEMINI_API_KEY` or `?key=...` URLs to the browser!
    When `LIVE_NATIVE_WS_ENABLED=false` or ephemeral token minting fails (e.g. `AQ.` key / 403 / offline),
    returns HTTP 200 `{ok: True, ephemeral: False, authMode: "rest_fallback", wsEnabled: False}` so the
    frontend seamlessly uses the fast REST/SSE voice pipeline.
    """
    import gemini_key_manager as _gkm

    primary_model = get_configured_live_model()
    live_fallbacks = list(_mc_get_live_ws_models())
    models_list = list(dict.fromkeys([primary_model] + live_fallbacks))

    all_keys = _gkm.get_all_gemini_keys(api_key)
    if not all_keys:
        return 500, {
            "ok": False,
            "error": "មិនទាន់បានកំណត់ GEMINI_API_KEY ឬ GEMINI_API_KEYS នៅក្នុង Vercel Environment Variables ទេ។",
        }

    # Classify failed_key strictly: NEVER burn API keys on 1007/1008 or transient drops
    quota_or_auth_report = False
    if failed_key:
        fk_clean = str(failed_key).strip()
        low_reason = (fail_reason or "").lower()
        is_quota_err = any(w in low_reason for w in ("429", "quota", "resource_exhausted", "rate_limit", "rate limit", "exceeded"))
        is_auth_err = any(w in low_reason for w in ("403", "401", "invalid", "api_key_invalid", "permission"))
        is_model_or_arg_err = any(w in low_reason for w in ("1007", "1008", "not found", "unsupported", "invalid_argument", "bidigeneratecontent"))
        if (is_quota_err or is_auth_err) and not is_model_or_arg_err:
            quota_or_auth_report = True
            for k in all_keys:
                if k == fk_clean or _gkm._key_hash(k) == fk_clean:
                    _gkm.report_key_error(k, status_code=403 if is_auth_err else 429, error_text=fail_reason or "live_ws_quota")
                    break

    healthy_keys = [k for k in all_keys if not _gkm.is_key_in_cooldown(k)]
    if quota_or_auth_report and not healthy_keys:
        return 429, {
            "ok": False,
            "exhausted": True,
            "healthyCount": 0,
            "totalKeys": len(all_keys),
            "error": "គ្រប់ Gemini API Keys ទាំងអស់បានអស់កូតាបណ្ដោះអាសន្នហើយ! សូមរង់ចាំ ១–២ នាទី។",
        }

    # Respect feature flag
    if not is_live_native_ws_enabled():
        _log_live_voice("rest", primary_model, 0, "auto", "ok", "ws_flag_disabled")
        return 200, _build_rest_fallback_payload(
            primary_model=primary_model,
            models_list=models_list,
            healthy_count=len(healthy_keys),
            total_keys=len(all_keys),
            reason="ws_flag_disabled",
        )

    ordered_keys = _gkm.filter_healthy_keys(all_keys, advance_rotation=True)
    if failed_key and len(ordered_keys) > 1:
        fk_clean = str(failed_key).strip()
        ordered_keys = sorted(
            ordered_keys,
            key=lambda k: 1 if (k == fk_clean or _gkm._key_hash(k) == fk_clean) else 0,
        )

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    expire_time = (now_utc + datetime.timedelta(minutes=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_session_expire = (now_utc + datetime.timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Root-cause fix: verified live that `AQ.` keys CAN mint v1beta/auth_tokens (HTTP 200) on
    # generativelanguage.googleapis.com, so NEVER skip them (skipping forced robotic REST fallback).
    aiza_keys = list(ordered_keys)
    key = aiza_keys[0]

    # 1. Try google-genai SDK if installed
    try:
        from google import genai  # type: ignore
        client = genai.Client(api_key=key, http_options={"api_version": "v1beta"})
        tok_obj = client.auth_tokens.create(
            config={
                "uses": 8,
                "expire_time": expire_time,
                "new_session_expire_time": new_session_expire,
            }
        )
        tok_name = getattr(tok_obj, "name", None) or (tok_obj.get("name") if isinstance(tok_obj, dict) else None)
        if tok_name and str(tok_name) != key:
            _log_live_voice("ws", primary_model, 0, "auto", "ok", "ephemeral_sdk_ok")
            return 200, {
                "ok": True,
                "token": str(tok_name),
                "ephemeral": True,
                "authMode": "ephemeral",
                "wsEnabled": True,
                "apiVersion": "v1beta",
                "model": primary_model,
                "fallbackModels": models_list,
                "systemInstruction": LIVE_SYSTEM_INSTRUCTION_MULTILINGUAL,
                "expiresAt": expire_time,
                "keyHash": _gkm._key_hash(key),
                "keyMasked": _gkm.mask_api_key(key),
                "healthyCount": len(healthy_keys),
                "totalKeys": len(all_keys),
                "wsUrl": (
                    "wss://generativelanguage.googleapis.com/ws/"
                    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContentConstrained"
                    f"?access_token={tok_name}"
                ),
            }
    except Exception:
        pass

    # 2. Direct REST call to v1beta/auth_tokens with multi-key failover
    last_reason = "ephemeral_token_unavailable"
    for candidate_key in aiza_keys:
        try:
            resp = _post_with_keepalive(
                f"{GEMINI_API_BASE_V1BETA}/auth_tokens?key={candidate_key}",
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": candidate_key,
                },
                json={
                    "uses": 8,
                    "expireTime": expire_time,
                    "newSessionExpireTime": new_session_expire,
                },
                timeout=(3.0, 6.0),
            )
            if resp.status_code == 200:
                raw_content = getattr(resp, "content", None)
                data = json.loads(raw_content.decode("utf-8", errors="replace")) if isinstance(raw_content, (bytes, bytearray)) else (resp.json() or {})
                token_name = data.get("name") or data.get("token")
                if token_name and str(token_name) != candidate_key:
                    rem_healthy = sum(1 for k in all_keys if not _gkm.is_key_in_cooldown(k))
                    _log_live_voice("ws", primary_model, 0, "auto", "ok", "ephemeral_rest_ok")
                    return 200, {
                        "ok": True,
                        "token": str(token_name),
                        "ephemeral": True,
                        "authMode": "ephemeral",
                        "wsEnabled": True,
                        "apiVersion": "v1beta",
                        "model": primary_model,
                        "fallbackModels": models_list,
                        "systemInstruction": LIVE_SYSTEM_INSTRUCTION_MULTILINGUAL,
                        "expiresAt": expire_time,
                        "keyHash": _gkm._key_hash(candidate_key),
                        "keyMasked": _gkm.mask_api_key(candidate_key),
                        "healthyCount": rem_healthy,
                        "totalKeys": len(all_keys),
                        "wsUrl": (
                            "wss://generativelanguage.googleapis.com/ws/"
                            "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContentConstrained"
                            f"?access_token={token_name}"
                        ),
                    }
            last_reason = f"auth_tokens_http_{resp.status_code}"
            if resp.status_code in (401, 403, 429, 503):
                _gkm.report_key_error(candidate_key, status_code=resp.status_code, error_text=resp.text or "")
                continue
            break
        except Exception as e:
            last_reason = f"auth_tokens_{type(e).__name__}"
            break

    # 3. SAFE fallback — NEVER expose raw API keys! Tell frontend to use fast REST/SSE voice mode.
    rem_healthy_list = [k for k in all_keys if not _gkm.is_key_in_cooldown(k)]
    if quota_or_auth_report and not rem_healthy_list:
        return 429, {
            "ok": False,
            "exhausted": True,
            "healthyCount": 0,
            "totalKeys": len(all_keys),
            "error": "គ្រប់ Gemini API Keys ទាំងអស់បានអស់កូតាបណ្ដោះអាសន្នហើយ! សូមរង់ចាំ ១–២ នាទី។",
        }
    _log_live_voice("rest", primary_model, 0, "auto", "ok", last_reason)
    return 200, _build_rest_fallback_payload(
        primary_model=primary_model,
        models_list=models_list,
        healthy_count=len(rem_healthy_list),
        total_keys=len(all_keys),
        reason=last_reason,
    )


HD_KHMER_MODELS: Tuple[str, ...] = tuple(
    dict.fromkeys([
        "gemini-3-flash-preview",
        "gemini-3.5-flash",
        "gemini-3.6-flash",
        "gemini-3.7-flash",
        *(m for m in _MC_SMART_MODELS if not _mc_is_lite_model(m)),
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
        *(m for m in _MC_SMART_MODELS if _mc_is_lite_model(m)),
    ])
)

HD_UNCLEAR_REPLY_KH = "សូមអភ័យទោស ខ្ញុំស្ដាប់ដាច់ប្រធានបទដើម សូមជួយបញ្ជាក់ប្រធានបទម្ដងទៀតបានទេ?"

_HD_FEMALE_VOICES = {
    "Aoede", "Kore", "Leda", "Callirrhoe", "Autonoe", "Despina",
    "Erinome", "Gacrux", "Laomedeia", "Pulcherrima", "Sulafat", "Vindemiatrix", "Zephyr",
}

_HD_ROLE_GUIDES: Dict[str, str] = {
    "auto": "ដៃគូឆ្លាតវៃរួសរាយ យល់ចិត្ត វិភាគស៊ីជម្រៅ និងជួយឆ្លើយចំសំណួរ",
    "lover": "សង្សារ (ហៅខ្លួនឯង អូន/បង និងហៅអ្នកប្រើ បង/អូន តាមភេទ ផ្អែមល្ហែម យកចិត្តទុកដាក់)",
    "family": "គ្រួសារ (ស្និទ្ធស្នាល កក់ក្ដៅ បារម្ភសុខទុក្ខ)",
    "friend": "មិត្តជិតស្និទ្ធ (និយាយត្រង់ៗ រួសរាយ សប្បាយរីករាយ)",
    "teacher": "គ្រូបង្រៀន និងទីប្រឹក្សា (ពន្យល់ស៊ីជម្រៅ ច្បាស់លាស់ ងាយយល់ មានមេត្តា)",
    "doctor": "គ្រូពេទ្យពិគ្រោះសុខភាព (ស្ងប់ស្ងាត់ ច្បាស់លាស់ វិភាគហ្មត់ចត់ យកចិត្តទុកដាក់)",
    "fortune": "គ្រូទស្សន៍ទាយ (ទឹកដមអាថ៌កំបាំង គួរឱ្យចាប់អារម្មណ៍ លើកទឹកចិត្តវិជ្ជមាន)",
}


def _normalize_audio_mime_for_gemini(raw_mime: str) -> str:
    m = (raw_mime or "audio/webm").split(";")[0].strip().lower()
    if m in ("audio/webm", "audio/mp4", "audio/m4a", "audio/x-m4a", "audio/mpeg", "audio/mp3", "audio/ogg", "audio/wav", "audio/x-wav", "audio/wave", "audio/aac", "audio/flac", "audio/3gpp"):
        if m in ("audio/m4a", "audio/x-m4a"):
            return "audio/mp4"
        if m in ("audio/x-wav", "audio/wave"):
            return "audio/wav"
        return m
    return "audio/webm"


def _normalize_image_mime_for_gemini(raw_mime: str) -> str:
    m = (raw_mime or "image/jpeg").split(";")[0].strip().lower()
    if m in ("image/jpeg", "image/jpg", "image/png", "image/webp"):
        return "image/jpeg" if m == "image/jpg" else m
    return "image/jpeg"


def _parse_hd_delimiter_response(raw_text: str) -> Optional[Dict[str, str]]:
    """Parses `[[LANG]]` / `[[HEARD]]` / `[[REPLY]]`, JSON, or plain-text fallback."""
    txt = (raw_text or "").strip()
    if not txt:
        return None

    m_lang = re.search(r"\[\[LANG\]\]\s*([^\n\r\[]+)", txt, flags=re.IGNORECASE)
    m_heard = re.search(r"\[\[HEARD\]\]\s*(.*?)(?=\[\[REPLY\]\]|$)", txt, flags=re.DOTALL | re.IGNORECASE)
    m_reply = re.search(r"\[\[REPLY\]\]\s*([\s\S]*)$", txt, flags=re.IGNORECASE)
    if m_heard or m_reply or m_lang:
        lang_v = (m_lang.group(1) if m_lang else "").strip()
        heard_v = (m_heard.group(1) if m_heard else "").strip()
        reply_v = (m_reply.group(1) if m_reply else "").strip()
        if heard_v.upper() in ("UNCLEAR", "NONE", "EMPTY", '""'):
            heard_v = ""
        if heard_v or reply_v:
            return {"lang": lang_v, "heard_khmer": heard_v, "reply_khmer": reply_v}

    txt_clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.DOTALL).strip()
    m_obj = re.search(r"\{[\s\S]*\}", txt_clean)
    candidate = m_obj.group(0) if m_obj else txt_clean
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            h = str(parsed.get("heard_khmer") or parsed.get("heard") or "").strip()
            if h.upper() == "UNCLEAR":
                h = ""
            return {
                "lang": str(parsed.get("lang") or "").strip(),
                "heard_khmer": h,
                "reply_khmer": str(parsed.get("reply_khmer") or parsed.get("reply") or "").strip(),
            }
    except Exception:
        pass

    if len(txt_clean) >= 2:
        return {"lang": "", "heard_khmer": "", "reply_khmer": txt_clean}
    return None


def _clean_hd_spoken_reply(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"\[\d+(?:\s*,\s*\d+)*\]", "", t)
    t = re.sub(r"(?m)^#{1,6}\s+", "", t)
    t = t.replace("**", "").replace("*", "").replace("#", "").replace("`", "")
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t


_SIMPLE_GREETING_RE = re.compile(
    r"^(?:(?:សួស្ដី|សួស្តី|បាទ|ចាស|អរគុណ|សុខសប្បាយទេ|សុខសប្បាយ|តើសុខសប្បាយទេ|hi|hello|hey|ok|thanks|thank you)(?:[!?.។\s]+|$))+$",
    re.IGNORECASE,
)


def should_use_google_search(
    depth: str,
    text_prompt: str = "",
    force_search: Optional[bool] = None,
) -> bool:
    """Smart Conditional Google Search gating."""
    t = (text_prompt or "").strip()
    if t and _SIMPLE_GREETING_RE.fullmatch(t):
        return False
    if force_search is not None:
        return bool(force_search)
    return str(depth or "fast").strip().lower() == "deep"


# ---------------------------------------------------------------------------
# AST-Safe Math Evaluator for Adaptive Deep Thinking (/api/live/think)
# ---------------------------------------------------------------------------
_SAFE_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_SAFE_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_SAFE_MATH_FUNCS = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
}
_SAFE_MATH_CONSTS = {"pi": math.pi, "e": math.e}


def safe_eval_math_expr(expr: str) -> Optional[float]:
    """
    Strictly AST-safe arithmetic evaluator (NO eval/exec).
    Returns numeric result if `expr` is a clean math expression, else None.
    """
    s = (expr or "").strip()
    if not s or len(s) > 120:
        return None
    # Normalize common math glyphs & Khmer digits
    kh_digits = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
    s = s.translate(kh_digits)
    s = s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**").replace(",", "")
    if not re.fullmatch(r"[0-9+\-*/().%\sA-Za-z]+", s):
        return None

    def _eval_node(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval_node(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.Name) and node.id in _SAFE_MATH_CONSTS:
            return float(_SAFE_MATH_CONSTS[node.id])
        if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARY_OPS:
            return float(_SAFE_UNARY_OPS[type(node.op)](_eval_node(node.operand)))
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Pow):
                base = _eval_node(node.left)
                exp = _eval_node(node.right)
                if abs(exp) > 1000 or abs(base) > 1e9:
                    raise ValueError("exponent_too_large")
                return float(base ** exp)
            if type(node.op) in _SAFE_BIN_OPS:
                return float(_SAFE_BIN_OPS[type(node.op)](_eval_node(node.left), _eval_node(node.right)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAFE_MATH_FUNCS:
            args = [_eval_node(a) for a in node.args[:2]]
            return float(_SAFE_MATH_FUNCS[node.func.id](*args))
        raise ValueError("unsupported_ast")

    try:
        tree = ast.parse(s, mode="eval")
        val = _eval_node(tree)
        if not math.isfinite(val):
            return None
        return val
    except Exception:
        return None


def _extract_math_expr_from_text(text: str) -> Optional[str]:
    s = (text or "").strip().rstrip("?.!។")
    s_clean = re.sub(
        r"^(?:តើ|គណនា|calculate|compute|what\s+is|solve|evaluate)\s+",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s_clean = re.sub(r"\s*(?:ស្មើប៉ុន្មាន|ប៉ុន្មាន|equals\s+what)\s*$", "", s_clean, flags=re.IGNORECASE).strip()
    if re.search(r"[\d០-៩]", s_clean) and re.search(r"[+\-*/×÷^]|sqrt|sin|cos|tan|log", s_clean, re.IGNORECASE):
        if safe_eval_math_expr(s_clean) is not None:
            return s_clean
    return None


def _build_multilingual_turn_prompt(
    history: List[Dict[str, Any]],
    depth: str = "fast",
    text_prompt: str = "",
    has_audio: bool = True,
) -> str:
    hist_lines: List[str] = []
    for item in (history or [])[-6:]:
        if not isinstance(item, dict):
            continue
        u_txt = str(item.get("user") or "").strip()[:160]
        a_txt = str(item.get("ai") or "").strip()[:220]
        if u_txt or a_txt:
            hist_lines.append(f"- User: {u_txt or '...'} | Assistant: {a_txt or '...'}")
    hist_block = ("\n[Recent turns]\n" + "\n".join(hist_lines)) if hist_lines else ""

    length_rule = (
        "Answer in 1–3 short, natural spoken sentences (no Markdown **, #, `, no URLs, no emoji lists). "
        "Add ONE short natural follow-up question when helpful."
        if depth != "deep"
        else "Think carefully and verify facts/numbers first, then reply clearly in 2–4 natural spoken sentences (no Markdown, no URLs)."
    )

    rules = (
        "You are a natural real-time multilingual voice assistant.\n"
        "- Automatically detect the language the user spoke and reply in THAT EXACT language with native phrasing.\n"
        "- If the user spoke Khmer (km-KH), reply ONLY in pure standard Cambodian Khmer (Khmer script U+1780..U+17FF; "
        "NEVER use Thai script U+0E00..U+0E7F, Thai particles ครับ/ค่ะ/นะ/จ้ะ/ខាប់/ខា/ណាខា/សាវ៉ាត់ឌី, Lao, Malay, or Indonesian).\n"
        "- Do NOT output Thai unless the user explicitly asks you to speak or translate Thai.\n"
        f"- {length_rule}{hist_block}\n"
    )
    if not has_audio and text_prompt:
        return (
            f"{rules}\nUser message: \"{text_prompt}\"\n"
            "Output strictly in this format:\n"
            "[[LANG]]\n<BCP-47 tag e.g. km-KH, en-US, zh-CN, ja-JP, ko-KR, fr-FR, vi-VN>\n"
            "[[REPLY]]\n<natural spoken reply>"
        )
    return (
        f"{rules}\n"
        "Transcribe the user's speech accurately in its original language (never guess wrong scripts) and reply strictly as:\n"
        "[[LANG]]\n<BCP-47 tag e.g. km-KH, en-US, zh-CN, ja-JP, ko-KR, fr-FR, vi-VN>\n"
        "[[HEARD]]\n<exact user transcript, or UNCLEAR only if truly silent/no speech>\n"
        "[[REPLY]]\n<natural spoken reply in that exact language>"
    )


def _build_hd_khmer_turn_prompt(
    role: str,
    voice: str,
    history: List[Dict[str, Any]],
    depth: str = "fast",
    has_image: bool = False,
    text_prompt: str = "",
    has_audio: bool = True,
) -> str:
    role_key = role if role in _HD_ROLE_GUIDES else "auto"
    is_female = (voice or "Aoede").strip() in _HD_FEMALE_VOICES
    gender_tag = "ស្ត្រី (ប្រើ «ចាស»)" if is_female else "បុរស (ប្រើ «បាទ»)"
    hist_lines: List[str] = []
    for item in (history or [])[-8:]:
        if not isinstance(item, dict):
            continue
        u_txt = str(item.get("user") or "").strip()[:160]
        a_txt = str(item.get("ai") or "").strip()[:220]
        if u_txt or a_txt:
            hist_lines.append(f"- អ្នកប្រើ៖ {u_txt or '...'} | ចម្លើយមុន៖ {a_txt or '...'}")
    hist_block = ("\n[ប្រវត្តិសន្ទនា ៨ ជុំចុងក្រោយ]\n" + "\n".join(hist_lines)) if hist_lines else ""

    cam_note = (
        "\n- រូបភាពកាមេរ៉ាផ្ទាល់ត្រូវបានភ្ជាប់មកជាមួយ៖ ចូរពិនិត្យអក្សរ ឬវត្ថុក្នុងរូបភាពឱ្យច្បាស់ រួចយកមកឆ្លើយចំសំណួរ។"
        if has_image
        else ""
    )

    if depth == "short":
        depth_rule = "ឆ្លើយឱ្យចំសំណួរភ្លាមៗក្នុងប្រយោគទី ១ ខ្លីសង្ខេប ១–២ ប្រយោគ (គ្មាន Markdown **, # ឬ URL)។"
    elif depth == "deep":
        depth_rule = (
            "ឆ្លើយឱ្យចំប្រធានបទ ១០០% ដោយវិភាគស៊ីជម្រៅ ច្បាស់លាស់ និងលើកឧទាហរណ៍ជាក់ស្ដែង "
            "(គ្មាន Markdown **, # ឬ URL)។"
        )
    else:
        depth_rule = (
            "ឆ្លើយឱ្យចំសំណួរដែលអ្នកប្រើទើបសួរភ្លាមៗក្នុងប្រយោគទី ១ ខ្លីច្បាស់ ១–៣ ប្រយោគ "
            "(គ្មាន Markdown **, # ឬ URL, ហាមចាកប្រធានបទ ឬស្មានផ្ដេសផ្ដាស)។"
        )

    policy_block = (
        "ច្បាប់ភាសាដាច់ខាត៖ និយាយតែ ភាសាខ្មែរស្តង់ដារកម្ពុជាសុទ្ធ ១០០% (km-KH) ប៉ុណ្ណោះ។ "
        "ហាមដាច់ខាតពាក្យថៃ (ครับ, ค่ะ, นะ, ខាប់, ខា, ណាខា, សាវ៉ាត់ឌី), ម៉ាឡេ/ឥណ្ឌូនេស៊ី (fasih, kalau, jadi, dan, yang, bisa, tidak), ឡាវ ឬហិណ្ឌី ព្រមទាំងហាមអក្សរចិន/ជប៉ុន!\n"
        f"- តួនាទី៖ {_HD_ROLE_GUIDES[role_key]}\n"
        f"- ភេទសំឡេង៖ {gender_tag}{cam_note}{hist_block}\n"
        f"- ច្បាប់ចម្លើយ៖ {depth_rule}\n"
    )

    if not has_audio and text_prompt:
        return (
            f"{policy_block}"
            f"\nសំណួររបស់អ្នកប្រើ៖ \"{text_prompt}\"\n"
            "សូមឆ្លើយជាភាសាខ្មែរសុទ្ធដោយផ្ទាល់ភ្លាមៗ៖"
        )

    txt_note = f'\n- អត្ថបទបន្ថែម៖ "{text_prompt}"' if text_prompt else ""
    return (
        f"{policy_block}{txt_note}\n"
        "សំឡេងនេះគឺជាភាសាខ្មែរកម្ពុជា (km-KH)។ សូមឆ្លើយតាមទម្រង់ខាងក្រោមនេះគត់៖\n"
        "[[HEARD]]\n"
        "<អត្ថបទខ្មែរពិតដែលអ្នកប្រើទើបនិយាយ ឬ UNCLEAR តែបើស្ងាត់/រំខានគ្មានពាក្យមនុស្សសោះ>\n"
        "[[REPLY]]\n"
        "<ចម្លើយខ្មែរសុទ្ធចំសំណួរ ១–៣ ប្រយោគ>\n"
        f"បើ [[HEARD]] គឺ UNCLEAR ត្រូវសរសេរតែ៖ {HD_UNCLEAR_REPLY_KH}"
    )


LIVE_GEMINI_TTS_MODELS: Tuple[str, ...] = ("gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts")
_GEMINI_TTS_VOICES = {"female": "Aoede", "male": "Charon"}


def parse_pcm_rate_from_mime(mime: str, default: int = 24000) -> int:
    """Parses sample rate from e.g. `audio/L16;codec=pcm;rate=24000` (never hardcodes wrong rate)."""
    m = re.search(r"rate\s*=\s*(\d{4,6})", mime or "", flags=re.IGNORECASE)
    if m:
        try:
            val = int(m.group(1))
            if 8000 <= val <= 96000:
                return val
        except ValueError:
            pass
    return int(default)


def _pcm16_to_wav_bytes(pcm: bytes, rate: int) -> bytes:
    import struct
    data_len = len(pcm) - (len(pcm) % 2)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_len, b"WAVE", b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16, b"data", data_len,
    )
    return header + pcm[:data_len]


def _synthesize_gemini_native_tts(
    text: str,
    lang_bcp47: str,
    voice_gender: str,
    api_keys: List[str],
    deadline_sec: float = 6.5,
) -> Tuple[str, str, str, str, int]:
    """
    Natural human-like Gemini native audio output (`responseModalities: ["AUDIO"]`).
    Returns `(wav_b64, "audio/wav", engine, err, out_hz)`; empty b64 on failure.
    Never sends thinkingConfig; reports 403/404 into per-(model,key) cooldown.
    """
    import gemini_key_manager as _gkm

    clean = (text or "").strip()[:900]
    if not clean or not api_keys:
        return "", "", "", "no_text_or_key", 0
    voice_name = _GEMINI_TTS_VOICES.get((voice_gender or "female").strip().lower(), "Aoede")
    if (lang_bcp47 or "").lower().startswith("km"):
        spoken = (
            "Read the following aloud in warm, natural, conversational Cambodian Khmer (km-KH) "
            "with native Cambodian pronunciation (never a Thai accent):\n" + clean
        )
    else:
        spoken = "Read the following aloud naturally and warmly, like a friendly person talking:\n" + clean
    payload = {
        "contents": [{"role": "user", "parts": [{"text": spoken}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice_name}}},
        },
    }
    t_end = time.monotonic() + deadline_sec
    last_err = ""
    for model_name in LIVE_GEMINI_TTS_MODELS:
        for api_key in api_keys[:2]:
            if time.monotonic() >= t_end - 0.8:
                return "", "", "", last_err or "tts_deadline", 0
            if hasattr(_gkm, "is_model_key_in_cooldown") and _gkm.is_model_key_in_cooldown(model_name, api_key):
                last_err = f"{model_name}:CooldownSkip"
                continue
            url = f"{GEMINI_API_BASE_V1BETA}/models/{model_name}:generateContent?key={api_key.strip()}"
            try:
                rem = max(2.0, t_end - time.monotonic())
                resp = _post_with_keepalive(
                    url,
                    json=payload,
                    headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key},
                    timeout=(3.0, rem),
                )
                if resp.status_code != 200:
                    code = resp.status_code
                    last_err = f"{model_name}:HTTP{code}"
                    if code in (403, 404, 429) and hasattr(_gkm, "report_model_key_error"):
                        _gkm.report_model_key_error(model_name, api_key, status_code=code, error_text=(resp.text or "")[:100], cooldown_sec=300.0)
                    continue
                raw_content = getattr(resp, "content", None)
                data = json.loads(raw_content.decode("utf-8", errors="replace")) if isinstance(raw_content, (bytes, bytearray)) else (resp.json() or {})
                for cand in (data or {}).get("candidates") or []:
                    for part in ((cand.get("content") or {}).get("parts") or []):
                        inline = (part or {}).get("inlineData") or {}
                        b64 = inline.get("data") or ""
                        if not b64:
                            continue
                        pcm = base64.b64decode(b64)
                        if len(pcm) < 4800:
                            continue
                        rate = parse_pcm_rate_from_mime(str(inline.get("mimeType") or ""), 24000)
                        wav = _pcm16_to_wav_bytes(pcm, rate)
                        return base64.b64encode(wav).decode("ascii"), "audio/wav", f"gemini-tts:{model_name}:{voice_name}", "", rate
                last_err = f"{model_name}:NoAudio"
            except Exception as exc:
                last_err = f"{model_name}:{type(exc).__name__}"
    return "", "", "", last_err, 0


def _gtts_allowed_for(base_lang: str) -> bool:
    """gTTS sounds robotic; never used for Khmer unless explicitly re-enabled via env."""
    if base_lang != "km":
        return True
    return (os.environ.get("LIVE_ALLOW_GTTS_KHMER") or "").strip().lower() in ("1", "true", "yes")


def _synthesize_hd_tts_safe(reply_text: str, voice_gender: str, lang_hint: str = "km-KH") -> Tuple[str, str, str, str]:
    """
    Fast bounded multilingual neural TTS (defaults to Cambodian `km-KH-SreymomNeural` /
    `km-KH-PisethNeural`), falling back immediately to `gTTS` inside a 7.5s cap.
    HARD GUARANTEE: NEVER selects `th-TH` for Khmer text!
    """
    try:
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        import voice_reader_service as _vrs
        from khmer_tts_normalizer import normalize_khmer_for_tts

        voice_cfg = select_bcp47_tts_voice(reply_text, detected_lang=lang_hint, gender=voice_gender)
        base_lang = voice_cfg["base"]
        target_voice = voice_cfg["edge_voice"]
        gtts_lang = voice_cfg["gtts_lang"]

        safe_txt = enforce_pure_khmer(reply_text) if base_lang == "km" else _clean_hd_spoken_reply(reply_text)
        if base_lang == "km":
            safe_txt = normalize_khmer_for_tts(safe_txt) or safe_txt
        cleaned = _vrs.clean_text_for_tts(safe_txt)
        if not cleaned:
            return "", "", "", "empty_tts_text"

        # Priority 1: natural Gemini native audio voice (human-like, 24kHz PCM wrapped as WAV)
        if (os.environ.get("LIVE_GEMINI_TTS_ENABLED") or "true").strip().lower() not in ("false", "0", "off", "no"):
            try:
                import gemini_key_manager as _gkm_t
                t_keys = _gkm_t.filter_healthy_keys(_gkm_t.get_all_gemini_keys(), advance_rotation=False)
                g_b64, g_mime, g_eng, _g_err, _g_hz = _synthesize_gemini_native_tts(
                    (enforce_pure_khmer(reply_text) if base_lang == "km" else safe_txt),
                    voice_cfg["bcp47"],
                    voice_gender,
                    t_keys,
                )
                if g_b64:
                    return g_b64, g_mime, g_eng, ""
            except Exception:
                pass
        allow_gtts = _gtts_allowed_for(base_lang)

        chunks, _trunc = _vrs.split_text_for_voice_chunks(cleaned, max_chars=360, max_chunks=4)
        if not chunks:
            chunks = [cleaned[:360]]

        def _run():
            audio_parts: List[bytes] = []
            used_edge = False
            used_gtts = False
            last_err = ""

            async def _edge_one(txt_chunk: str, v_name: str, wait_sec: float) -> Tuple[Optional[bytes], str]:
                try:
                    import edge_tts

                    async def _stream_once() -> bytes:
                        comm = edge_tts.Communicate(txt_chunk, v_name)
                        buf = bytearray()
                        async for item in comm.stream():
                            if item.get("type") == "audio" and item.get("data"):
                                buf.extend(item["data"])
                        return bytes(buf)

                    raw = await asyncio.wait_for(_stream_once(), timeout=wait_sec)
                    if raw and len(raw) > 256:
                        return raw, ""
                    return None, "NoAudioReceived"
                except asyncio.TimeoutError:
                    return None, "edge_timeout"
                except Exception as exc:
                    return None, f"edge:{type(exc).__name__}"

            async def _synth_all() -> Dict[str, Any]:
                nonlocal used_edge, used_gtts, last_err
                edge_dead = False
                for ch in chunks:
                    part_b = None
                    if not edge_dead:
                        part_b, e_err = await _edge_one(ch, target_voice, 3.8)
                        if not part_b and base_lang == "km" and target_voice != "km-KH-SreymomNeural":
                            part_b, e_err = await _edge_one(ch, "km-KH-SreymomNeural", 2.8)
                        if part_b:
                            used_edge = True
                        else:
                            edge_dead = True
                            last_err = e_err
                    if not part_b and allow_gtts:
                        g_b, g_err = await asyncio.to_thread(_vrs._synthesize_gtts_chunk, ch, gtts_lang)
                        if g_b:
                            part_b = g_b
                            used_gtts = True
                        else:
                            last_err = f"{last_err}; {g_err}" if last_err else g_err
                    if part_b:
                        audio_parts.append(part_b)
                eng = "edge-tts+gtts" if (used_edge and used_gtts) else ("gtts" if used_gtts else f"edge-tts:{target_voice}")
                return {"ok": bool(audio_parts), "chunks_bytes": audio_parts, "engine": eng, "diag": last_err}

            return asyncio.run(_synth_all())

        pool = ThreadPoolExecutor(max_workers=1)
        try:
            fut = pool.submit(_run)
            tts_res = fut.result(timeout=7.5)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        if tts_res.get("ok") and tts_res.get("chunks_bytes"):
            raw_mp3 = b"".join(tts_res["chunks_bytes"])
            if raw_mp3:
                return (
                    base64.b64encode(raw_mp3).decode("ascii"),
                    "audio/mpeg",
                    str(tts_res.get("engine") or target_voice),
                    "",
                )
        return "", "", "", str(tts_res.get("diag") or tts_res.get("error") or "")[:80]
    except Exception as e:
        return "", "", "", f"{type(e).__name__}: {str(e)[:60]}"


def process_live_tts(req_data: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """
    Fast Lightweight Multilingual/Pure-Khmer TTS Endpoint (`POST /api/live-tts`):
    - Strictly enforces pure Cambodian Khmer when `lang` is `km` or text contains Khmer script.
    - Normalizes Khmer numbers/units via `khmer_tts_normalizer`.
    - Selects matching BCP-47 voice (NEVER `th-TH` for Khmer!).
    """
    from khmer_tts_normalizer import normalize_khmer_for_tts

    t0 = time.monotonic()
    text = str(req_data.get("text") or "").strip()[:1600]
    voice = str(req_data.get("voice") or "Aoede").strip()
    lang_hint = str(req_data.get("lang") or "").strip()
    if not text:
        return 200, {"ok": False, "audio_base64": "", "audio_mime": "", "tts_engine": "", "error": "empty text"}

    voice_cfg = select_bcp47_tts_voice(text, detected_lang=lang_hint, gender=("female" if voice in _HD_FEMALE_VOICES else "male"))
    if voice_cfg["base"] == "km":
        pure_text = _clean_hd_spoken_reply(enforce_pure_khmer(text))
        spoken_text = normalize_khmer_for_tts(pure_text) or pure_text
    else:
        spoken_text = _clean_hd_spoken_reply(text)

    voice_gender = "female" if voice in _HD_FEMALE_VOICES else "male"
    try:
        tts_b64, tts_mime, tts_engine, tts_err = _synthesize_hd_tts_safe(spoken_text, voice_gender, lang_hint=voice_cfg["bcp47"])
    except TypeError:
        # Backward compatibility if a unit test mocks `_synthesize_hd_tts_safe(text, gender)` with 2 args
        tts_b64, tts_mime, tts_engine, tts_err = _synthesize_hd_tts_safe(spoken_text, voice_gender)

    tts_ms = int(round((time.monotonic() - t0) * 1000))
    eng_low = str(tts_engine or "").lower()
    diag_mode = "gemini_audio" if eng_low.startswith("gemini-tts") else ("neural_tts" if eng_low.startswith("edge") else "fallback")
    try:
        mic_hz = int(req_data.get("mic_hz") or 0)
        underruns = int(req_data.get("underruns") or 0)
    except (TypeError, ValueError):
        mic_hz, underruns = 0, 0
    out_hz = 24000 if diag_mode == "gemini_audio" else (24000 if diag_mode == "neural_tts" else 0)
    safe_err = re.sub(r"(AIza|AQ\.)[A-Za-z0-9_\-\.]+", "***", str(tts_err or "none"))[:60].replace(" ", "_")
    print(
        f"[LiveDiag] mode={diag_mode} model={eng_low.split(':')[1] if eng_low.count(':') >= 1 else (eng_low or 'none')} "
        f"mic_hz={mic_hz} out_hz={out_hz} voice={(eng_low.split(':')[-1] if eng_low else 'none')} "
        f"first_audio_ms={tts_ms} underruns={underruns} thai_guard={'triggered' if contains_thai_script(text) else 'ok'} err={safe_err}",
        flush=True,
    )
    return 200, {
        "ok": bool(tts_b64),
        "mode": diag_mode,
        "audio_base64": tts_b64,
        "audio_mime": tts_mime,
        "tts_engine": tts_engine,
        "tts_error": tts_err,
        "tts_ms": tts_ms,
        "lang": voice_cfg["bcp47"],
        "normalized_text": spoken_text,
    }


def _prepare_live_khmer_turn_context(req_data: Dict[str, Any]) -> Dict[str, Any]:
    """Extracts validated inputs, prompt, multimodal parts, and ordered Flash model candidates."""
    audio_b64 = str(req_data.get("audio_base64") or "").strip()
    if audio_b64.startswith("data:") and "," in audio_b64:
        audio_b64 = audio_b64.split(",", 1)[1].strip()
    image_b64 = str(req_data.get("image_base64") or "").strip()
    if image_b64.startswith("data:") and "," in image_b64:
        image_b64 = image_b64.split(",", 1)[1].strip()
    text_prompt = str(req_data.get("text") or req_data.get("text_prompt") or "").strip()[:800]

    mime_type = _normalize_audio_mime_for_gemini(str(req_data.get("mime_type") or "audio/wav"))
    image_mime = _normalize_image_mime_for_gemini(str(req_data.get("image_mime") or "image/jpeg"))
    role = str(req_data.get("role") or "auto").strip().lower()
    voice = str(req_data.get("voice") or "Aoede").strip()
    raw_depth = str(req_data.get("depth") or "fast").strip().lower()
    depth = raw_depth if raw_depth in ("fast", "deep", "short") else "fast"
    skip_tts = bool(req_data.get("skip_tts", False))
    multilingual = bool(req_data.get("multilingual", False))
    history = req_data.get("history") if isinstance(req_data.get("history"), list) else []

    has_audio = len(audio_b64) >= 64
    has_image = len(image_b64) >= 64
    raw_audio_len = 0
    if has_audio:
        try:
            raw_audio_len = len(base64.b64decode(audio_b64, validate=False))
        except Exception:
            raw_audio_len = 0
    raw_img_len = 0
    if has_image:
        try:
            raw_img_len = len(base64.b64decode(image_b64, validate=False))
        except Exception:
            raw_img_len = 0
    silent_audio = bool(has_audio and raw_audio_len < 64 and not text_prompt)
    raw_search = req_data.get("search")
    force_search = bool(raw_search) if raw_search is not None else False
    use_search = should_use_google_search(depth, text_prompt=text_prompt, force_search=force_search)

    if multilingual:
        prompt = _build_multilingual_turn_prompt(
            history=history,
            depth=depth,
            text_prompt=text_prompt,
            has_audio=has_audio,
        )
    else:
        prompt = _build_hd_khmer_turn_prompt(
            role=role,
            voice=voice,
            history=history,
            depth=depth,
            has_image=has_image,
            text_prompt=text_prompt,
            has_audio=has_audio,
        )

    user_parts: List[Dict[str, Any]] = []
    if has_audio:
        user_parts.append({"inlineData": {"mimeType": mime_type, "data": audio_b64}})
    if has_image:
        user_parts.append({"inlineData": {"mimeType": image_mime, "data": image_b64}})
    user_parts.append({"text": prompt})

    raw_smart = _mc_get_smart_models() if (os.environ.get("GEMINI_SMART_MODELS") or "").strip() else HD_KHMER_MODELS
    hd_models = tuple(
        dict.fromkeys([
            *(m for m in HD_KHMER_MODELS if not _mc_is_lite_model(m)),
            *(m for m in raw_smart if not _mc_is_lite_model(m)),
            *(m for m in HD_KHMER_MODELS if _mc_is_lite_model(m)),
            *(m for m in raw_smart if _mc_is_lite_model(m)),
        ])
    )
    return {
        "has_audio": has_audio,
        "has_image": has_image,
        "silent_audio": silent_audio,
        "mime_type": mime_type,
        "audio_kb": round(raw_audio_len / 1024.0, 1),
        "img_kb": round(raw_img_len / 1024.0, 1),
        "text_prompt": text_prompt,
        "voice": voice,
        "depth": depth,
        "skip_tts": skip_tts,
        "multilingual": multilingual,
        "use_search": use_search,
        "user_parts": user_parts,
        "hd_models": hd_models,
        "max_tokens_cap": 240 if depth in ("fast", "short") else 1200,
    }


def _build_khmer_turn_payload(model_name: str, ctx: Dict[str, Any], thinking_budget: int = 0) -> Dict[str, Any]:
    """Builds REST generateContent / streamGenerateContent payload safely without thinkingConfig on *-lite."""
    is_lite = _mc_is_lite_model(model_name)
    gen_cfg: Dict[str, Any] = {
        "temperature": 0.25 if ctx.get("multilingual") else 0.2,
        "maxOutputTokens": ctx["max_tokens_cap"],
    }
    if not is_lite:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}
    payload: Dict[str, Any] = {
        "contents": [{"role": "user", "parts": ctx["user_parts"]}],
        "generationConfig": gen_cfg,
        "safetySettings": [
            {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
        ],
    }
    if ctx.get("use_search") and not is_lite:
        payload["tools"] = [{"google_search": {}}]
    return payload


def _finalize_turn_texts(
    raw_out: str,
    has_audio: bool,
    text_prompt: str,
    ordered_keys: List[str],
    multilingual: bool = False,
) -> Tuple[str, str, str, bool]:
    """Returns `(heard, reply, detected_bcp47, thai_guard_triggered)`."""
    parsed_obj = _parse_hd_delimiter_response(raw_out) or {}
    if not has_audio and text_prompt and "[[REPLY]]" not in raw_out.upper():
        heard = (text_prompt if multilingual else (enforce_pure_khmer(text_prompt) or text_prompt))
        reply_raw = _clean_hd_spoken_reply(raw_out)
        lang_hint = parsed_obj.get("lang") or ""
    else:
        heard_raw = (parsed_obj.get("heard_khmer") or "").strip()
        heard = heard_raw if multilingual else enforce_pure_khmer(heard_raw)
        heard = heard or text_prompt
        reply_raw = _clean_hd_spoken_reply(parsed_obj.get("reply_khmer") or "")
        lang_hint = parsed_obj.get("lang") or ""

    if multilingual:
        det_lang = detect_text_language(heard or reply_raw, hint=lang_hint)
        reply_txt, triggered = apply_live_khmer_guard(reply_raw, target_lang=det_lang, user_text=heard, api_keys=ordered_keys)
        if not heard and not text_prompt:
            reply_txt = HD_UNCLEAR_REPLY_KH
            det_lang = "km-KH"
        elif not reply_txt:
            reply_txt = HD_UNCLEAR_REPLY_KH if det_lang.startswith("km") else "Sorry, could you repeat that briefly?"
    else:
        det_lang = "km-KH"
        reply_txt, triggered = apply_live_khmer_guard(reply_raw, target_lang="km-KH", user_text=heard, api_keys=ordered_keys)
        if not heard and not text_prompt:
            reply_txt = HD_UNCLEAR_REPLY_KH
        elif not reply_txt:
            reply_txt = HD_UNCLEAR_REPLY_KH

    heard = unicodedata.normalize("NFC", heard) if heard else ""
    reply_txt = unicodedata.normalize("NFC", reply_txt) if reply_txt else HD_UNCLEAR_REPLY_KH
    return heard, reply_txt, det_lang, triggered


def _build_live_rest_urls(model_name: str, api_key: str, stream: bool = False) -> List[str]:
    clean_m = model_name[len("models/"):] if model_name.startswith("models/") else model_name
    clean_k = api_key.strip()
    op = "streamGenerateContent?alt=sse&" if stream else "generateContent?"
    urls = [f"{GEMINI_API_BASE_V1BETA}/models/{clean_m}:{op}key={clean_k}"]
    if clean_k.startswith("AQ."):
        urls.append(f"https://aiplatform.googleapis.com/v1/publishers/google/models/{clean_m}:{op}key={clean_k}")
    return urls


def _log_live_perf(
    model_used: str,
    key_type: str,
    ctx: Dict[str, Any],
    ai_ms: int,
    tts_ms: int,
    total_ms: int,
    status: str,
    lang: str = "km-KH",
    thai_guard: str = "ok",
) -> None:
    print(
        f"[LiveChatPerf] model={model_used or 'none'} key_type={key_type or 'none'} "
        f"mime={ctx.get('mime_type') or 'none'} audio_kb={ctx.get('audio_kb', 0)} "
        f"img_kb={ctx.get('img_kb', 0)} ai_ms={ai_ms} tts_ms={tts_ms} "
        f"total_ms={total_ms} status={status}",
        flush=True,
    )
    _log_live_voice("rest", model_used, ai_ms, lang, thai_guard, status)


def iter_live_khmer_turn_sse_events(req_data: Dict[str, Any]):
    """
    Real-Time SSE generator for `/api/live-khmer-turn` (`stream: true`):
    Streams Gemini Flash tokens immediately via `streamGenerateContent?alt=sse`
    with raw UTF-8 decoding (preventing Latin-1 mojibake on Khmer text).
    """
    import gemini_key_manager as _gkm

    def _sse(obj: Dict[str, Any]) -> bytes:
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode("utf-8")

    t_start = time.monotonic()
    ctx = _prepare_live_khmer_turn_context(req_data if isinstance(req_data, dict) else {})
    if (not ctx["has_audio"] and not ctx["text_prompt"]) or ctx.get("silent_audio"):
        _log_live_perf("", "", ctx, 0, 0, 0, "silent_skip")
        yield _sse({
            "type": "done",
            "ok": True,
            "heard_khmer": "",
            "reply_khmer": HD_UNCLEAR_REPLY_KH,
            "lang": "km-KH",
            "sources": [],
            "model_used": "",
            "llm_ttft_ms": 0,
            "llm_total_ms": 0,
            "turn_ms": 0,
        })
        return

    all_keys = _gkm.get_all_gemini_keys()
    if not all_keys:
        yield _sse({
            "type": "error",
            "ok": False,
            "heard_khmer": ctx["text_prompt"],
            "reply_khmer": "មិនទាន់បានកំណត់ GEMINI_API_KEY នៅក្នុង Server ទេ។",
            "error": "No GEMINI_API_KEY",
        })
        return

    ordered_keys = _gkm.filter_healthy_keys(all_keys, advance_rotation=True)
    if not ctx["has_audio"] and ctx["text_prompt"]:
        yield _sse({
            "type": "heard",
            "heard_khmer": ctx["text_prompt"] if ctx["multilingual"] else (enforce_pure_khmer(ctx["text_prompt"]) or ctx["text_prompt"]),
        })

    t_deadline = time.monotonic() + (16.0 if ctx["depth"] == "fast" else 22.0)
    errors: List[str] = []
    grounding_sources: List[str] = []
    streamed_ok = False
    used_model = ""
    raw_accum = ""
    llm_ttft_ms = 0

    for model_name in ctx["hd_models"]:
        if streamed_ok or time.monotonic() >= t_deadline - 1.5:
            break
        for api_key in ordered_keys[:2]:
            if streamed_ok or time.monotonic() >= t_deadline - 1.5:
                break
            if hasattr(_gkm, "is_model_key_in_cooldown") and _gkm.is_model_key_in_cooldown(model_name, api_key):
                errors.append(f"{model_name}:CooldownSkip")
                continue
            payload = _build_khmer_turn_payload(model_name, ctx, thinking_budget=0)
            headers = {"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key}
            ktype = _gkm.get_key_type(api_key) if hasattr(_gkm, "get_key_type") else "AIza"
            t_req = time.monotonic()
            for url in _build_live_rest_urls(model_name, api_key, stream=True):
                if streamed_ok or time.monotonic() >= t_deadline - 1.5:
                    break
                try:
                    rem = max(3.5, min(6.5 if ctx["depth"] == "fast" else 10.0, t_deadline - time.monotonic()))
                    resp = _post_with_keepalive(url, json=payload, headers=headers, stream=True, timeout=(3.0, rem))
                    for container_kind, cfg_key in (("root", "tools"), ("cfg", "thinkingConfig")):
                        if resp.status_code != 400:
                            break
                        snip = (resp.text or "")[:180].lower()
                        if "api key not valid" in snip or "api_key_invalid" in snip:
                            break
                        changed = False
                        if container_kind == "root" and cfg_key in payload:
                            payload.pop(cfg_key, None)
                            changed = True
                        elif container_kind == "cfg" and cfg_key in payload.get("generationConfig", {}):
                            payload["generationConfig"].pop(cfg_key, None)
                            changed = True
                        if changed:
                            t_req = time.monotonic()
                            resp = _post_with_keepalive(url, json=payload, headers=headers, stream=True, timeout=(3.0, max(3.0, rem - 1.0)))

                    if resp.status_code != 200:
                        code = resp.status_code
                        err_snip = (resp.text or "")[:120]
                        errors.append(f"{model_name}:HTTP{code}")
                        if code in (403, 404) and hasattr(_gkm, "report_model_key_error"):
                            _gkm.report_model_key_error(model_name, api_key, status_code=code, error_text=err_snip, cooldown_sec=180.0)
                            if "api_key_invalid" in err_snip.lower():
                                _gkm.report_key_error(api_key, status_code=code, error_text=err_snip)
                        elif code in (401, 429):
                            _gkm.report_key_error(api_key, status_code=code, error_text=err_snip)
                        if code not in (429, 400, 403, 404):
                            break
                        continue

                    raw_accum = ""
                    emitted_heard = (not ctx["has_audio"] and bool(ctx["text_prompt"]))
                    emitted_reply_len = 0
                    got_any_text = False

                    resp.encoding = "utf-8"
                    for raw_line in resp.iter_lines(decode_unicode=False):
                        if not raw_line:
                            continue
                        line_s = (
                            raw_line.decode("utf-8", errors="replace")
                            if isinstance(raw_line, (bytes, bytearray))
                            else str(raw_line)
                        ).strip()
                        if not line_s.startswith("data:"):
                            continue
                        data_s = line_s[5:].strip()
                        if not data_s or data_s == "[DONE]":
                            continue
                        try:
                            obj = json.loads(data_s)
                        except Exception:
                            continue

                        chunk_txt_parts: List[str] = []
                        for cand in obj.get("candidates") or []:
                            gm = cand.get("groundingMetadata") or {}
                            for gc in gm.get("groundingChunks") or []:
                                w_title = str(((gc or {}).get("web") or {}).get("title") or "").strip()
                                if w_title and w_title not in grounding_sources:
                                    grounding_sources.append(w_title)
                            for part in ((cand.get("content") or {}).get("parts") or []):
                                if isinstance(part, dict) and part.get("text") and not part.get("thought"):
                                    chunk_txt_parts.append(str(part["text"]))

                        chunk_txt = "".join(chunk_txt_parts)
                        if not chunk_txt:
                            continue
                        if not got_any_text:
                            got_any_text = True
                            llm_ttft_ms = int(round((time.monotonic() - t_req) * 1000))
                            used_model = model_name
                        raw_accum += chunk_txt

                        if not emitted_heard:
                            m_rep = re.search(r"\[\[REPLY\]\]\s*", raw_accum, flags=re.IGNORECASE)
                            if m_rep:
                                heard_sec = re.sub(r"\[\[LANG\]\]\s*[^\n\r\[]*", "", raw_accum[:m_rep.start()], flags=re.IGNORECASE)
                                heard_raw = re.sub(r"\[\[HEARD\]\]\s*", "", heard_sec, flags=re.IGNORECASE).strip()
                                if heard_raw.upper() in ("UNCLEAR", "NONE", "EMPTY", '""'):
                                    heard_raw = ""
                                h_out = heard_raw if ctx["multilingual"] else enforce_pure_khmer(heard_raw)
                                yield _sse({
                                    "type": "heard",
                                    "heard_khmer": unicodedata.normalize("NFC", h_out or ctx["text_prompt"]),
                                    "model_used": used_model,
                                })
                                emitted_heard = True
                                cur_reply_raw = raw_accum[m_rep.end():]
                            else:
                                continue
                        else:
                            m_rep = re.search(r"\[\[REPLY\]\]\s*", raw_accum, flags=re.IGNORECASE)
                            cur_reply_raw = raw_accum[m_rep.end():] if m_rep else raw_accum
                            if not ctx["multilingual"] and not ctx["has_audio"] and "[[REPLY]]" not in raw_accum.upper():
                                cur_reply_raw = raw_accum
                            elif ctx["multilingual"] and not ctx["has_audio"] and not m_rep:
                                continue

                        clean_so_far = _clean_hd_spoken_reply(cur_reply_raw)
                        if not ctx["multilingual"]:
                            clean_so_far = enforce_pure_khmer(clean_so_far)
                        elif not is_thai_request(ctx["text_prompt"]):
                            clean_so_far = _THAI_SCRIPT_RE.sub("", clean_so_far)
                        clean_so_far = unicodedata.normalize("NFC", clean_so_far)

                        if len(clean_so_far) > emitted_reply_len:
                            delta = clean_so_far[emitted_reply_len:]
                            emitted_reply_len = len(clean_so_far)
                            yield _sse({
                                "type": "delta",
                                "delta": delta,
                                "reply_khmer": clean_so_far,
                                "model_used": used_model,
                            })

                    if got_any_text:
                        streamed_ok = True
                        llm_total_ms = int(round((time.monotonic() - t_req) * 1000))
                        total_turn_ms = int(round((time.monotonic() - t_start) * 1000))
                        heard_txt, reply_txt, det_lang, guard_trig = _finalize_turn_texts(
                            raw_accum,
                            has_audio=ctx["has_audio"],
                            text_prompt=ctx["text_prompt"],
                            ordered_keys=ordered_keys,
                            multilingual=ctx["multilingual"],
                        )
                        _log_live_perf(
                            used_model, ktype, ctx, llm_total_ms, 0, total_turn_ms, "sse_ok",
                            lang=det_lang, thai_guard=("triggered" if guard_trig else "ok"),
                        )
                        yield _sse({
                            "type": "done",
                            "ok": True,
                            "heard_khmer": heard_txt,
                            "reply_khmer": reply_txt,
                            "lang": det_lang,
                            "thai_guard": "triggered" if guard_trig else "ok",
                            "sources": grounding_sources[:4],
                            "model_used": used_model,
                            "llm_ttft_ms": llm_ttft_ms,
                            "llm_total_ms": llm_total_ms,
                            "turn_ms": total_turn_ms,
                        })
                        return
                    errors.append(f"{model_name}:StreamEmpty")
                except Exception as exc:
                    errors.append(f"{model_name}:{type(exc).__name__}")

    _log_live_perf("", "", ctx, 0, 0, int(round((time.monotonic() - t_start) * 1000)), "sse_err")
    yield _sse({
        "type": "error",
        "ok": False,
        "heard_khmer": ctx["text_prompt"] or "",
        "reply_khmer": "ប្រព័ន្ធកំពុងមមាញឹកបន្តិច សូមចុចនិយាយម្ដងទៀតបានទេ?",
        "sources": [],
        "model_used": "",
        "turn_ms": int(round((time.monotonic() - t_start) * 1000)),
        "error": " | ".join(errors[:4]),
    })


def process_live_khmer_turn(req_data: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Fast Multimodal Khmer/Multilingual Voice/Text Turn (`POST /api/live-khmer-turn`)."""
    import gemini_key_manager as _gkm

    t_start = time.monotonic()
    ctx = _prepare_live_khmer_turn_context(req_data if isinstance(req_data, dict) else {})
    if (not ctx["has_audio"] and not ctx["text_prompt"]) or ctx.get("silent_audio"):
        _log_live_perf("", "", ctx, 0, 0, 0, "silent_skip")
        return 200, {
            "ok": True,
            "heard_khmer": "",
            "reply_khmer": HD_UNCLEAR_REPLY_KH,
            "lang": "km-KH",
            "audio_base64": "",
            "audio_mime": "",
            "sources": [],
            "model_used": "",
            "turn_ms": 0,
        }

    all_keys = _gkm.get_all_gemini_keys()
    if not all_keys:
        return 500, {
            "ok": False,
            "heard_khmer": "",
            "reply_khmer": "មិនទាន់បានកំណត់ GEMINI_API_KEY នៅក្នុង Server ទេ។",
            "audio_base64": "",
            "audio_mime": "",
            "sources": [],
            "error": "No GEMINI_API_KEY",
        }

    ordered_keys = _gkm.filter_healthy_keys(all_keys, advance_rotation=True)
    t_deadline = time.monotonic() + (16.0 if ctx["depth"] == "fast" else 22.0)
    raw_out: Optional[str] = None
    grounding_sources: List[str] = []
    used_model = ""
    used_ktype = ""
    ai_ms = 0
    errors: List[str] = []

    for model_name in ctx["hd_models"]:
        if raw_out is not None or time.monotonic() >= t_deadline - 1.5:
            break
        for api_key in ordered_keys[:2]:
            if raw_out is not None or time.monotonic() >= t_deadline - 1.5:
                break
            if hasattr(_gkm, "is_model_key_in_cooldown") and _gkm.is_model_key_in_cooldown(model_name, api_key):
                errors.append(f"{model_name}:CooldownSkip")
                continue
            payload = _build_khmer_turn_payload(model_name, ctx, thinking_budget=0)
            headers = {"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key}
            ktype = _gkm.get_key_type(api_key) if hasattr(_gkm, "get_key_type") else "AIza"
            for url in _build_live_rest_urls(model_name, api_key, stream=False):
                if raw_out is not None or time.monotonic() >= t_deadline - 1.5:
                    break
                t_req = time.monotonic()
                try:
                    rem = max(3.5, min(8.0 if ctx["depth"] == "fast" else 12.0, t_deadline - time.monotonic()))
                    resp = _post_with_keepalive(url, json=payload, headers=headers, timeout=(3.5, rem))
                    for container_kind, cfg_key in (("root", "tools"), ("cfg", "thinkingConfig")):
                        if resp.status_code != 400:
                            break
                        snip = (resp.text or "")[:180].lower()
                        if "api key not valid" in snip or "api_key_invalid" in snip:
                            break
                        changed = False
                        if container_kind == "root" and cfg_key in payload:
                            payload.pop(cfg_key, None)
                            changed = True
                        elif container_kind == "cfg" and cfg_key in payload.get("generationConfig", {}):
                            payload["generationConfig"].pop(cfg_key, None)
                            changed = True
                        if not changed:
                            continue
                        resp = _post_with_keepalive(url, json=payload, headers=headers, timeout=(3.5, max(3.0, rem - 1.5)))

                    if resp.status_code == 200:
                        raw_content = getattr(resp, "content", None)
                        data = json.loads(raw_content.decode("utf-8", errors="replace")) if isinstance(raw_content, (bytes, bytearray)) else (resp.json() or {})
                        text_parts: List[str] = []
                        for cand in (data or {}).get("candidates") or []:
                            gm = cand.get("groundingMetadata") or {}
                            for gc in gm.get("groundingChunks") or []:
                                w_title = str(((gc or {}).get("web") or {}).get("title") or "").strip()
                                if w_title and w_title not in grounding_sources:
                                    grounding_sources.append(w_title)
                            for part in ((cand.get("content") or {}).get("parts") or []):
                                if isinstance(part, dict) and part.get("text") and not part.get("thought"):
                                    text_parts.append(str(part["text"]))
                        cand_txt = "\n".join(text_parts).strip()
                        if cand_txt:
                            raw_out = cand_txt
                            used_model = model_name
                            used_ktype = ktype
                            ai_ms = int(round((time.monotonic() - t_req) * 1000))
                            break
                        errors.append(f"{model_name}:ParseEmpty")
                    else:
                        code = resp.status_code
                        err_snip = (resp.text or "")[:120]
                        errors.append(f"{model_name}:HTTP{code}")
                        if code in (403, 404) and hasattr(_gkm, "report_model_key_error"):
                            _gkm.report_model_key_error(model_name, api_key, status_code=code, error_text=err_snip, cooldown_sec=180.0)
                            if "api_key_invalid" in err_snip.lower():
                                _gkm.report_key_error(api_key, status_code=code, error_text=err_snip)
                        elif code in (401, 429):
                            _gkm.report_key_error(api_key, status_code=code, error_text=err_snip)
                        if code not in (429, 400, 403, 404):
                            break
                except Exception as exc:
                    errors.append(f"{model_name}:{type(exc).__name__}")

    if raw_out is None:
        turn_ms = int(round((time.monotonic() - t_start) * 1000))
        _log_live_perf("", "", ctx, ai_ms, 0, turn_ms, "err")
        return 200, {
            "ok": False,
            "heard_khmer": ctx["text_prompt"] or "",
            "reply_khmer": "ប្រព័ន្ធកំពុងមមាញឹកបន្តិច សូមចុចនិយាយម្ដងទៀតបានទេ?",
            "audio_base64": "",
            "audio_mime": "",
            "sources": [],
            "model_used": "",
            "turn_ms": turn_ms,
            "error": " | ".join(errors[:4]),
        }

    heard_txt, reply_txt, det_lang, guard_trig = _finalize_turn_texts(
        raw_out,
        has_audio=ctx["has_audio"],
        text_prompt=ctx["text_prompt"],
        ordered_keys=ordered_keys,
        multilingual=ctx["multilingual"],
    )
    tts_b64, tts_mime, tts_engine, tts_err = ("", "", "", "")
    tts_ms = 0
    if not ctx["skip_tts"]:
        t_tts = time.monotonic()
        voice_gender = "female" if ctx["voice"] in _HD_FEMALE_VOICES else "male"
        try:
            tts_b64, tts_mime, tts_engine, tts_err = _synthesize_hd_tts_safe(reply_txt, voice_gender, lang_hint=det_lang)
        except TypeError:
            tts_b64, tts_mime, tts_engine, tts_err = _synthesize_hd_tts_safe(reply_txt, voice_gender)
        tts_ms = int(round((time.monotonic() - t_tts) * 1000))

    turn_ms = int(round((time.monotonic() - t_start) * 1000))
    _log_live_perf(
        used_model, used_ktype, ctx, ai_ms, tts_ms, turn_ms, "ok",
        lang=det_lang, thai_guard=("triggered" if guard_trig else "ok"),
    )

    return 200, {
        "ok": True,
        "heard_khmer": heard_txt,
        "reply_khmer": reply_txt,
        "lang": det_lang,
        "thai_guard": "triggered" if guard_trig else "ok",
        "audio_base64": tts_b64,
        "audio_mime": tts_mime,
        "tts_engine": tts_engine,
        "tts_error": tts_err,
        "sources": grounding_sources[:4],
        "model_used": used_model,
        "turn_ms": turn_ms,
    }


def process_live_think(req_data: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """
    Adaptive Deep Reasoning & AST-Safe Math Verification Endpoint (`POST /api/live/think`).
    Used when a spoken question is complex (math, logic, comparison, multi-step analysis).
    """
    import gemini_key_manager as _gkm

    t0 = time.monotonic()
    question = str(req_data.get("question") or req_data.get("text") or "").strip()[:1200]
    lang_hint = str(req_data.get("lang") or "").strip()
    if not question:
        return 400, {"ok": False, "error": "Missing question"}

    det_lang = detect_text_language(question, hint=lang_hint)
    math_expr = _extract_math_expr_from_text(question)
    if math_expr is not None:
        val = safe_eval_math_expr(math_expr)
        if val is not None:
            formatted = str(int(val)) if abs(val - round(val)) < 1e-10 else f"{val:.6f}".rstrip("0").rstrip(".")
            if det_lang.startswith("km"):
                reply = f"ខ្ញុំបានគណនាផ្ទៀងផ្ទាត់រួចហើយ។ {math_expr} ស្មើនឹង {formatted}។ តើអ្នកចង់ឱ្យខ្ញុំពន្យល់ជំហានបន្ថែមទេ?"
            else:
                reply = f"I checked that carefully: {math_expr} equals {formatted}. Would you like me to explain the steps?"
            elapsed = int(round((time.monotonic() - t0) * 1000))
            _log_live_voice("rest", "ast-math", elapsed, det_lang, "ok", "math_ok")
            return 200, {
                "ok": True,
                "reply": reply,
                "lang": det_lang,
                "verified_math": True,
                "math_result": formatted,
                "model_used": "ast-math",
                "elapsed_ms": elapsed,
            }

    all_keys = _gkm.get_all_gemini_keys()
    if not all_keys:
        return 500, {"ok": False, "error": "No GEMINI_API_KEY"}
    ordered_keys = _gkm.filter_healthy_keys(all_keys, advance_rotation=True)

    sys_prompt = (
        "You are a careful analytical voice assistant.\n"
        f"- Reply in the user's exact language ({det_lang}).\n"
        "- If speaking Khmer, use ONLY pure Cambodian Khmer (U+1780..U+17FF; ZERO Thai script/particles).\n"
        "- Verify facts, numbers, and logic step-by-step internally, then deliver a crisp, accurate spoken answer "
        "in 2–4 plain sentences (no Markdown, no URLs). End with 1 brief follow-up question when helpful.\n\n"
        f"Question: {question}"
    )

    think_models = tuple(
        dict.fromkeys([
            *(m for m in _MC_SMART_MODELS if not _mc_is_lite_model(m)),
            *(m for m in HD_KHMER_MODELS if not _mc_is_lite_model(m)),
            *(m for m in _MC_SMART_MODELS if _mc_is_lite_model(m)),
        ])
    )
    t_deadline = time.monotonic() + 20.0
    for model_name in think_models:
        if time.monotonic() >= t_deadline - 2.0:
            break
        is_lite = _mc_is_lite_model(model_name)
        for api_key in ordered_keys[:2]:
            if hasattr(_gkm, "is_model_key_in_cooldown") and _gkm.is_model_key_in_cooldown(model_name, api_key):
                continue
            gen_cfg: Dict[str, Any] = {"temperature": 0.2, "maxOutputTokens": 900}
            if not is_lite:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 1024}
            payload = {
                "contents": [{"role": "user", "parts": [{"text": sys_prompt}]}],
                "generationConfig": gen_cfg,
            }
            headers = {"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key}
            for url in _build_live_rest_urls(model_name, api_key, stream=False):
                try:
                    rem = max(4.0, min(11.0, t_deadline - time.monotonic()))
                    resp = _post_with_keepalive(url, json=payload, headers=headers, timeout=(3.5, rem))
                    if resp.status_code == 400 and "thinkingConfig" in payload.get("generationConfig", {}):
                        payload["generationConfig"].pop("thinkingConfig", None)
                        resp = _post_with_keepalive(url, json=payload, headers=headers, timeout=(3.5, max(3.5, rem - 1.5)))
                    if resp.status_code == 200:
                        raw_content = getattr(resp, "content", None)
                        data = json.loads(raw_content.decode("utf-8", errors="replace")) if isinstance(raw_content, (bytes, bytearray)) else (resp.json() or {})
                        parts_txt: List[str] = []
                        for cand in (data or {}).get("candidates") or []:
                            for p in ((cand.get("content") or {}).get("parts") or []):
                                if isinstance(p, dict) and p.get("text") and not p.get("thought"):
                                    parts_txt.append(str(p["text"]))
                        out = _clean_hd_spoken_reply(" ".join(parts_txt).strip())
                        if out:
                            out, trig = apply_live_khmer_guard(out, target_lang=det_lang, user_text=question, api_keys=ordered_keys)
                            elapsed = int(round((time.monotonic() - t0) * 1000))
                            _log_live_voice("rest", model_name, elapsed, det_lang, ("triggered" if trig else "ok"), "think_ok")
                            return 200, {
                                "ok": True,
                                "reply": unicodedata.normalize("NFC", out),
                                "lang": det_lang,
                                "thai_guard": "triggered" if trig else "ok",
                                "verified_math": False,
                                "model_used": model_name,
                                "elapsed_ms": elapsed,
                            }
                    elif resp.status_code in (403, 404) and hasattr(_gkm, "report_model_key_error"):
                        _gkm.report_model_key_error(model_name, api_key, status_code=resp.status_code, error_text=(resp.text or "")[:100])
                except Exception:
                    continue

    elapsed = int(round((time.monotonic() - t0) * 1000))
    _log_live_voice("rest", "none", elapsed, det_lang, "ok", "think_err")
    return 200, {
        "ok": False,
        "reply": (
            "សូមអភ័យទោស ខ្ញុំមិនអាចពិនិត្យលម្អិតបានភ្លាមៗទេ សូមសួរម្ដងទៀតបានទេ?"
            if det_lang.startswith("km")
            else "Sorry, I couldn't complete the careful check right now. Could you ask again?"
        ),
        "lang": det_lang,
        "elapsed_ms": elapsed,
    }


def get_gemini_live_html() -> str:
    """
    Clean Gemini Live-style Multilingual Voice Chat Mini App (/live).
    - Khmer-safe typography: Kantumruy Pro + Noto Sans Khmer (400/500/600/700), letter-spacing 0,
      font-synthesis none, weight 600 (no fake bold breaking ើ / ្ប / ្ដ).
    - Mic: AudioWorklet (ScriptProcessor fallback) reads the REAL AudioContext sampleRate and
      resamples (stateful box filter) to exact 16kHz mono Int16LE in 40ms chunks.
    - Adaptive VAD: 350ms pre-roll, ambient calibration, 1.1s hangover, 250ms min speech,
      half-duplex echo guard (unless 🎧 headphones mode).
    - Playback: gapless scheduled AudioBufferSourceNodes with 100ms jitter pre-buffer, sample
      rate parsed from mimeType, instant stop on barge-in / end.
    - Voices: ⚡ Native WS (Gemini Live native audio) -> 🎙 Neural Audio (Gemini TTS / neural)
      -> ⚠️ Fallback (browser speechSynthesis, last resort, clearly labelled).
    - SECURITY: ZERO raw Gemini API keys embedded or returned!
    """
    return r"""<!DOCTYPE html>
<html lang="km">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>Live Voice Chat</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Kantumruy+Pro:wght@400;500;600;700&family=Noto+Sans+Khmer:wght@400;500;600;700&display=swap" rel="stylesheet">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  :root {
    --surface: rgba(255,255,255,0.07);
    --border: rgba(255,255,255,0.12);
    --text: #f3f6ff;
    --muted: #9aa7c7;
    --green: #34d399;
    --cyan: #22d3ee;
    --amber: #fbbf24;
    --red: #ef4444;
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body, button, input, div, span, label {
    font-family: "Kantumruy Pro", "Noto Sans Khmer", "Khmer OS Battambang", "Leelawadee UI", sans-serif;
    letter-spacing: 0 !important;
    font-synthesis: none;
    text-rendering: optimizeLegibility;
    -webkit-font-smoothing: antialiased;
  }
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden;
    background: radial-gradient(circle at 50% 42%, #111b3b 0%, #070b18 52%, #04060c 100%);
    color: var(--text);
  }
  .app {
    display: flex; flex-direction: column; justify-content: space-between; align-items: center;
    height: 100dvh; width: 100%;
    padding: max(18px, env(safe-area-inset-top)) 20px max(26px, env(safe-area-inset-bottom));
  }
  .top-bar { display: flex; align-items: center; gap: 10px; justify-content: center; flex-wrap: wrap; min-height: 36px; position: relative; width: 100%; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 6px 13px; border-radius: 999px;
    background: var(--surface); border: 1px solid var(--border);
    font-size: 13px; font-weight: 500; color: #dbeafe; line-height: 1.5;
  }
  .pill-lang { color: #a5f3fc; }
  .pill-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--muted); }
  .pill-dot.ws { background: var(--cyan); box-shadow: 0 0 10px var(--cyan); }
  .pill-dot.neural { background: var(--green); box-shadow: 0 0 8px var(--green); }
  .pill-dot.fallback { background: var(--amber); box-shadow: 0 0 8px var(--amber); }
  .menu-btn {
    position: absolute; right: 0; top: 0; width: 36px; height: 36px; border-radius: 50%;
    border: 1px solid var(--border); background: var(--surface); color: var(--text); font-size: 18px; cursor: pointer;
  }
  .menu-pop {
    display: none; position: absolute; right: 0; top: 44px; z-index: 5; padding: 12px 14px; border-radius: 14px;
    background: rgba(15,23,42,0.96); border: 1px solid var(--border); font-size: 14px; line-height: 1.7; font-weight: 400;
  }
  .menu-pop.show { display: block; }
  .menu-pop label { display: flex; align-items: center; gap: 8px; cursor: pointer; }

  .stage { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; width: 100%; max-width: 440px; gap: 26px; }
  .orb-wrap { position: relative; width: 210px; height: 210px; display: flex; align-items: center; justify-content: center; cursor: pointer; user-select: none; }
  .orb-halo {
    position: absolute; inset: -18px; border-radius: 50%;
    background: radial-gradient(circle, rgba(79,140,255,0.28) 0%, rgba(139,92,246,0.12) 45%, transparent 72%);
    filter: blur(18px); transition: transform 0.08s linear;
  }
  .orb {
    position: relative; width: 158px; height: 158px; border-radius: 50%;
    background: radial-gradient(circle at 34% 30%, #93c5fd 0%, #4f8cff 34%, #6366f1 68%, #1e1b4b 100%);
    box-shadow: 0 0 42px rgba(79,140,255,0.45), inset 0 0 28px rgba(255,255,255,0.22);
    transition: transform 0.08s linear, background 0.4s ease, box-shadow 0.4s ease;
  }
  .stage[data-state="listening"] .orb { background: radial-gradient(circle at 34% 30%, #a5f3fc 0%, #22d3ee 36%, #3b82f6 72%, #172554 100%); }
  .stage[data-state="thinking"] .orb { background: radial-gradient(circle at 34% 30%, #fde68a 0%, #a78bfa 40%, #6366f1 75%, #1e1b4b 100%); animation: pulseThink 1.3s ease-in-out infinite; }
  .stage[data-state="speaking"] .orb { background: radial-gradient(circle at 34% 30%, #a7f3d0 0%, #34d399 36%, #3b82f6 74%, #0f172a 100%); }
  .stage[data-state="muted"] .orb { background: radial-gradient(circle at 34% 30%, #64748b 0%, #334155 58%, #0f172a 100%); }
  @keyframes pulseThink { 0%, 100% { transform: scale(0.95); } 50% { transform: scale(1.06); } }

  .state-label { font-size: 19px; font-weight: 600; line-height: 1.8; color: #f8fafc; text-align: center; min-height: 34px; padding: 2px 6px; }
  .caption-box {
    width: 100%; min-height: 56px; max-height: 76px; padding: 10px 16px; border-radius: 16px;
    background: rgba(15,23,42,0.52); border: 1px solid rgba(255,255,255,0.08);
    text-align: center; font-size: 15px; font-weight: 400; line-height: 1.75; color: #e2e8f0; overflow: hidden;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; transition: opacity 0.25s ease;
  }
  .caption-box.hidden { opacity: 0; visibility: hidden; }
  .caption-box.empty { color: var(--muted); font-size: 14px; }

  .controls-wrap { display: flex; flex-direction: column; align-items: center; gap: 14px; width: 100%; }
  .btn-browser-fallback {
    display: none; align-items: center; gap: 8px; padding: 10px 20px; border-radius: 999px;
    border: 1px solid rgba(56,189,248,0.45); background: rgba(14,116,144,0.35); color: #e0f2fe; font-size: 14px; font-weight: 500; cursor: pointer;
  }
  .btn-browser-fallback.show { display: inline-flex; }
  .controls { display: flex; align-items: flex-start; justify-content: center; gap: 22px; }
  .ctrl-col { display: flex; flex-direction: column; align-items: center; padding: 0 4px; }
  .ctrl-btn {
    width: 68px; height: 68px; border-radius: 50%; border: 1px solid var(--border); background: rgba(255,255,255,0.09);
    color: var(--text); display: flex; align-items: center; justify-content: center; font-size: 24px; font-weight: 600; cursor: pointer;
    transition: transform 0.12s ease, background 0.2s ease;
  }
  .ctrl-btn:active { transform: scale(0.92); }
  .ctrl-btn.active { background: rgba(52,211,153,0.22); border-color: rgba(52,211,153,0.65); }
  .ctrl-btn.muted { background: rgba(251,191,36,0.2); border-color: rgba(251,191,36,0.6); }
  .ctrl-btn.cc-btn { font-size: 17px; }
  .ctrl-btn.cc-btn.off { opacity: 0.55; }
  .ctrl-btn.end-btn { background: rgba(239,68,68,0.88); border-color: rgba(248,113,113,0.9); color: #fff; }
  .ctrl-label { font-size: 13px; font-weight: 500; line-height: 1.7; color: var(--muted); text-align: center; margin-top: 6px; padding: 0 6px; }
</style>
</head>
<body>
<div class="app">
  <div class="top-bar">
    <div id="mode-pill" class="pill"><span id="mode-dot" class="pill-dot"></span><span id="mode-text">Live Voice</span></div>
    <div id="lang-pill" class="pill pill-lang">Auto</div>
    <button id="btn-menu" class="menu-btn" type="button" aria-label="Menu">⋮</button>
    <div id="menu-pop" class="menu-pop">
      <label><input id="chk-headphones" type="checkbox"> 🎧 របៀបកាស (និយាយកាត់បានគ្រប់ពេល)</label>
    </div>
  </div>

  <div id="stage" class="stage" data-state="idle">
    <div id="orb-wrap" class="orb-wrap" role="button" aria-label="Start or interrupt voice">
      <div id="orb-halo" class="orb-halo"></div>
      <div id="orb" class="orb"></div>
    </div>
    <div id="state-label" class="state-label">ចុចដើម្បីចាប់ផ្ដើម</div>
    <div id="caption-box" class="caption-box empty">និយាយភាសាណាក៏បាន — ឆ្លើយតបភ្លាមៗ</div>
  </div>

  <div class="controls-wrap">
    <button id="btn-open-browser" class="btn-browser-fallback" type="button">🌐 បើកក្នុង Browser</button>
    <div class="controls">
      <div class="ctrl-col">
        <button id="btn-mic" class="ctrl-btn" type="button" aria-label="Mic / Mute">🎤</button>
        <div id="lbl-mic" class="ctrl-label">និយាយ</div>
      </div>
      <div class="ctrl-col">
        <button id="btn-cc" class="ctrl-btn cc-btn active" type="button" aria-label="Captions">CC</button>
        <div class="ctrl-label">អក្សររត់</div>
      </div>
      <div class="ctrl-col">
        <button id="btn-end" class="ctrl-btn end-btn" type="button" aria-label="End">✕</button>
        <div class="ctrl-label">បិទ</div>
      </div>
    </div>
  </div>
</div>

<audio id="tts-audio" playsinline preload="auto" style="display:none;"></audio>

<script>
(() => {
  'use strict';

  const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  if (tg) { try { tg.ready(); tg.expand(); } catch (_) {} }

  const $ = (id) => document.getElementById(id);
  const stageEl = $('stage'), orbEl = $('orb'), orbHaloEl = $('orb-halo'), orbWrapEl = $('orb-wrap');
  const stateLabelEl = $('state-label'), captionEl = $('caption-box');
  const modeDotEl = $('mode-dot'), modeTextEl = $('mode-text'), langPillEl = $('lang-pill');
  const btnMic = $('btn-mic'), lblMic = $('lbl-mic'), btnCc = $('btn-cc'), btnEnd = $('btn-end');
  const btnBrowser = $('btn-open-browser'), ttsAudio = $('tts-audio');
  const btnMenu = $('btn-menu'), menuPop = $('menu-pop'), chkHeadphones = $('chk-headphones');

  const STATE_TEXT = {
    idle: 'ចុចដើម្បីចាប់ផ្ដើម',
    connecting: 'កំពុងភ្ជាប់...',
    listening: 'កំពុងស្ដាប់...',
    thinking: 'កំពុងគិត...',
    speaking: 'កំពុងនិយាយ...',
    muted: 'បានបិទមីក្រូ',
  };
  const LANG_LABELS = { km: 'ភាសាខ្មែរ', en: 'English', zh: '中文', ja: '日本語', ko: '한국어', fr: 'Français', vi: 'Tiếng Việt', th: 'ไทย', es: 'Español', de: 'Deutsch' };

  const THAI_SCRIPT_RE = /[\u0E00-\u0E7F]/g;
  const KHMER_SCRIPT_RE = /[\u1780-\u17FF]/;
  const COMPLEX_QUERY_RE = /(?:\d+\s*[+\-*/×÷^]\s*\d+|sqrt|calculate|គណនា|វិភាគ|ប្រៀបធៀប|ហេតុអ្វីបានជា|ពន្យល់លម្អិត|why\s+does|compare|explain\s+in\s+detail|step\s+by\s+step|proof|derive)/i;

  // Audio pipeline constants
  const TARGET_MIC_HZ = 16000;
  const CHUNK_16K = 640;               // 40ms @ 16kHz
  const CHUNK_MS = 40;
  const PREROLL_MS = 350;
  const CALIBRATION_MS = 400;
  const HANGOVER_MS = 1100;
  const MIN_SPEECH_MS = 250;
  const MAX_UTTER_MS = 15000;
  const BARGE_SUSTAIN_MS = 240;
  const PLAYBACK_PREBUFFER_SEC = 0.10;

  let activeMode = 'idle';
  let sessionActive = false, isMuted = false, ccEnabled = true;
  let currentLang = 'km-KH', historyTurns = [], activeSessionId = 0, curVisualState = 'idle';
  let headphonesMode = false;
  try { headphonesMode = localStorage.getItem('live_headphones') === '1'; } catch (_) {}
  chkHeadphones.checked = headphonesMode;

  // Single shared AudioContext (iOS/Android stability). Do NOT force sampleRate: read the real one.
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  let audioCtx = null, micStream = null, micSource = null, workletNode = null, scriptNode = null, silentGain = null;
  let micHz = 0, pcmPipelineOk = false;

  // Gapless playback state
  let activeSources = [], nextPlayTime = 0, underruns = 0, firstAudioTs = 0, turnStartTs = 0;

  // VAD state
  let noiseFloor = 0.006, calibStartTs = 0, calibSum = 0, calibCount = 0;
  let preRoll = [], utterChunks = [], isRecordingUtterance = false, recStartTs = 0, lastSpeechTs = 0;
  let speechMs = 0, onsetMs = 0, bargeMs = 0, isProcessingTurn = false;

  // WS state
  let ws = null, wsModels = [], wsModelIdx = 0, wsUrlCurrent = null, wsSystemInstruction = '';
  let wsResumeHandle = null, wsReconnectTimer = null, wsReady = false, wsCaptionBuf = '';

  // REST state
  let activeAbortCtrl = null, ttsQueue = [], ttsPlaying = false, ttsAborted = false, ttsGen = 0;

  function buildAuthHeaders(extra) {
    const h = Object.assign({ 'Content-Type': 'application/json' }, extra || {});
    if (tg && tg.initData) h['X-Telegram-Init-Data'] = tg.initData;
    return h;
  }
  function withQueryAuth(path) {
    const q = window.location.search || '';
    return q ? path + (path.indexOf('?') >= 0 ? '&' : '?') + q.slice(1) : path;
  }

  function setState(st, customLabel) {
    curVisualState = st;
    stageEl.setAttribute('data-state', st);
    stateLabelEl.textContent = (customLabel || STATE_TEXT[st] || '').normalize('NFC');
  }
  // Honest mode badge: never claims Native WS while in fallback.
  function setModeBadge(mode) {
    activeMode = mode;
    const map = {
      ws: ['ws', '⚡ Native WS'],
      neural: ['neural', '🎙 Neural Audio'],
      fallback: ['fallback', '⚠️ Fallback'],
      idle: ['', 'Live Voice'],
    };
    const v = map[mode] || map.idle;
    modeDotEl.className = 'pill-dot' + (v[0] ? ' ' + v[0] : '');
    modeTextEl.textContent = v[1];
  }
  function isRestMode() { return activeMode === 'neural' || activeMode === 'fallback'; }
  function setLangBadge(bcp47) {
    if (!bcp47) return;
    currentLang = bcp47;
    const base = bcp47.split('-')[0].toLowerCase();
    langPillEl.textContent = LANG_LABELS[base] || bcp47;
  }
  function sanitizeCaption(txt) {
    let s = String(txt || '').replace(/\*\*|\*|#|`/g, '').replace(/\s+/g, ' ').trim();
    if (!currentLang.toLowerCase().startsWith('th')) s = s.replace(THAI_SCRIPT_RE, '');
    return s.trim().normalize('NFC');
  }
  function setCaption(txt, isPlaceholder) {
    const clean = isPlaceholder ? String(txt || '').normalize('NFC') : sanitizeCaption(txt);
    captionEl.textContent = clean;
    captionEl.classList.toggle('empty', Boolean(isPlaceholder || !clean));
  }
  function pulseOrb(rms) {
    const amp = Math.min(1, Math.max(0, rms * 6.0));
    orbEl.style.transform = 'scale(' + (1 + amp * 0.24).toFixed(3) + ')';
    orbHaloEl.style.transform = 'scale(' + (1 + amp * 0.38).toFixed(3) + ')';
  }

  function ensureAudioCtx() {
    if (!audioCtx && AudioContextClass) audioCtx = new AudioContextClass({ latencyHint: 'interactive' });
    if (audioCtx && audioCtx.state === 'suspended') { try { audioCtx.resume().catch(() => {}); } catch (_) {} }
    return audioCtx;
  }
  function unlockMediaElements() {
    ensureAudioCtx();
    try {
      if (ttsAudio && !ttsAudio.src) {
        ttsAudio.muted = true;
        const p = ttsAudio.play();
        if (p && p.then) p.then(() => { ttsAudio.pause(); ttsAudio.muted = false; }).catch(() => { ttsAudio.muted = false; });
      }
    } catch (_) {}
  }

  // Stateful box-filter resampler: any input rate (44100/48000/...) -> exact outRate Int16LE.
  function createPcm16Resampler(inRate, outRate) {
    const ratio = inRate / outRate;
    let carry = new Float32Array(0);
    let pos = 0;
    return function (chunk) {
      const merged = new Float32Array(carry.length + chunk.length);
      merged.set(carry, 0);
      merged.set(chunk, carry.length);
      const outLen = Math.max(0, Math.floor((merged.length - pos) / ratio));
      const out = new Int16Array(outLen);
      for (let i = 0; i < outLen; i++) {
        const s = Math.floor(pos);
        const e = Math.max(s + 1, Math.min(merged.length, Math.floor(pos + ratio)));
        let sum = 0;
        for (let j = s; j < e; j++) sum += merged[j];
        let v = sum / (e - s);
        v = v > 1 ? 1 : (v < -1 ? -1 : v);
        out[i] = v < 0 ? v * 0x8000 : v * 0x7FFF;
        pos += ratio;
      }
      const consumed = Math.min(merged.length, Math.floor(pos));
      carry = merged.slice(consumed);
      pos -= consumed;
      return out;
    };
  }

  // Legacy one-shot helper (kept for compatibility/tests).
  function downsampleFloat32ToInt16(float32Buf, inRate, outRate) {
    if (!float32Buf || !float32Buf.length) return new Int16Array(0);
    return createPcm16Resampler(inRate, outRate)(float32Buf);
  }

  function parsePcmRateFromMime(mime, fallback) {
    const m = /rate\s*=\s*(\d{4,6})/i.exec(String(mime || ''));
    const v = m ? parseInt(m[1], 10) : 0;
    return (v >= 8000 && v <= 96000) ? v : (fallback || 24000);
  }
  function decodePcm16LeToFloat32(bytes) {
    const len = Math.floor(bytes.byteLength / 2);
    const dv = new DataView(bytes.buffer, bytes.byteOffset, len * 2);
    const out = new Float32Array(len);
    for (let i = 0; i < len; i++) out[i] = dv.getInt16(i * 2, true) / 32768.0;
    return out;
  }

  function bytesToBase64(bytes) {
    let bin = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    return btoa(bin);
  }
  function base64ToUint8(b64) {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }
  function int16RmsLevel(int16) {
    let s = 0;
    for (let i = 0; i < int16.length; i++) { const f = int16[i] / 32768; s += f * f; }
    return Math.sqrt(s / Math.max(1, int16.length));
  }

  function encodeWav16k(int16Chunks) {
    let total = 0;
    for (const c of int16Chunks) total += c.length;
    const buf = new ArrayBuffer(44 + total * 2);
    const v = new DataView(buf);
    const ws_ = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
    ws_(0, 'RIFF'); v.setUint32(4, 36 + total * 2, true); ws_(8, 'WAVE'); ws_(12, 'fmt ');
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
    ws_(36, 'data'); v.setUint32(40, total * 2, true);
    let off = 44;
    for (const c of int16Chunks) for (let i = 0; i < c.length; i++) { v.setInt16(off, c[i], true); off += 2; }
    return new Uint8Array(buf);
  }

  // Diagnostic only (primary capture is exact 16kHz PCM -> WAV, which keeps the pre-roll).
  function pickRecorderMime() {
    if (typeof MediaRecorder === 'undefined' || !MediaRecorder.isTypeSupported) return '';
    for (const m of ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4']) {
      try { if (MediaRecorder.isTypeSupported(m)) return m; } catch (_) {}
    }
    return '';
  }

  // ---------- Gapless playback ----------
  function scheduleAudioBuffer(audioBuf) {
    const ctx = ensureAudioCtx();
    const src = ctx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(ctx.destination);
    if (nextPlayTime < ctx.currentTime) {
      if (activeSources.length > 0) underruns++;
      nextPlayTime = ctx.currentTime + PLAYBACK_PREBUFFER_SEC;
    }
    src.start(nextPlayTime);
    nextPlayTime += audioBuf.duration;
    activeSources.push(src);
    if (!firstAudioTs && turnStartTs) firstAudioTs = Date.now();
    src.onended = () => {
      activeSources = activeSources.filter(s => s !== src);
      try { src.disconnect(); } catch (_) {}
      if (activeSources.length === 0 && sessionActive && !isMuted && !ttsPlaying && !isProcessingTurn) setState('listening');
    };
  }
  function schedulePcmBase64(b64, mime) {
    const ctx = ensureAudioCtx();
    if (!ctx) return;
    const floats = decodePcm16LeToFloat32(base64ToUint8(b64));
    if (!floats.length) return;
    const rate = parsePcmRateFromMime(mime, 24000);
    const buf = ctx.createBuffer(1, floats.length, rate);
    buf.copyToChannel(floats, 0);
    scheduleAudioBuffer(buf);
  }
  function isAiAudioActive() {
    return ttsPlaying || activeSources.length > 0 || Boolean(audioCtx && nextPlayTime > audioCtx.currentTime + 0.02);
  }
  function stopAiAudioPlayback() {
    ttsAborted = true;
    ttsGen++;
    ttsQueue = [];
    ttsPlaying = false;
    try { if (ttsAudio) { ttsAudio.pause(); ttsAudio.currentTime = 0; } } catch (_) {}
    try { if (window.speechSynthesis) window.speechSynthesis.cancel(); } catch (_) {}
    for (const src of activeSources) { try { src.stop(0); src.disconnect(); } catch (_) {} }
    activeSources = [];
    nextPlayTime = 0;
  }

  function cleanupSession() {
    activeSessionId++;
    sessionActive = false;
    wsReady = false;
    if (wsReconnectTimer) { clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }
    if (activeAbortCtrl) { try { activeAbortCtrl.abort(); } catch (_) {} activeAbortCtrl = null; }
    stopAiAudioPlayback();
    if (ws) { try { ws.onopen = ws.onmessage = ws.onerror = ws.onclose = null; ws.close(); } catch (_) {} ws = null; }
    if (workletNode) { try { workletNode.port.onmessage = null; workletNode.disconnect(); } catch (_) {} workletNode = null; }
    if (scriptNode) { try { scriptNode.onaudioprocess = null; scriptNode.disconnect(); } catch (_) {} scriptNode = null; }
    if (micSource) { try { micSource.disconnect(); } catch (_) {} micSource = null; }
    if (silentGain) { try { silentGain.disconnect(); } catch (_) {} silentGain = null; }
    if (micStream) { try { micStream.getTracks().forEach(t => t.stop()); } catch (_) {} micStream = null; }
    pulseOrb(0);
    preRoll = []; utterChunks = [];
    isRecordingUtterance = false; isProcessingTurn = false;
  }

  function showBrowserFallbackButton() {
    btnBrowser.classList.add('show');
    btnBrowser.onclick = () => {
      const url = window.location.href;
      if (tg && typeof tg.openLink === 'function') tg.openLink(url); else window.open(url, '_blank');
    };
  }

  async function openMicrophone() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showBrowserFallbackButton();
      setCaption('មីក្រូហ្វូនមិនគាំទ្រក្នុង WebView នេះទេ — សូមបើកក្នុង Browser', true);
      throw new Error('no_getUserMedia');
    }
    try {
      micStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
        video: false,
      });
    } catch (err) {
      const name = err && err.name;
      if (name === 'NotAllowedError' || name === 'SecurityError') {
        showBrowserFallbackButton();
        setCaption('សូមអនុញ្ញាតមីក្រូហ្វូន ឬចុច «បើកក្នុង Browser»', true);
        throw err;
      }
      try {
        micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      } catch (err2) {
        showBrowserFallbackButton();
        setCaption('សូមអនុញ្ញាតមីក្រូហ្វូន ឬចុច «បើកក្នុង Browser»', true);
        throw err2;
      }
    }
    btnBrowser.classList.remove('show');
    return micStream;
  }

  async function attachMicPipeline(onChunk16k) {
    const ctx = ensureAudioCtx();
    micHz = ctx.sampleRate;
    micSource = ctx.createMediaStreamSource(micStream);
    silentGain = ctx.createGain();
    silentGain.gain.value = 0.00001;
    silentGain.connect(ctx.destination);

    if (ctx.audioWorklet && typeof AudioWorkletNode !== 'undefined') {
      try {
        const workletCode = createPcm16Resampler.toString() + `
class LiveMicProc extends AudioWorkletProcessor {
  constructor() { super(); this.rs = createPcm16Resampler(sampleRate, 16000); this.acc = []; this.accLen = 0; }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch && ch.length) {
      const o = this.rs(ch);
      if (o.length) {
        this.acc.push(o); this.accLen += o.length;
        if (this.accLen >= 640) {
          const m = new Int16Array(this.accLen); let off = 0;
          for (const a of this.acc) { m.set(a, off); off += a.length; }
          this.acc = []; this.accLen = 0;
          this.port.postMessage(m, [m.buffer]);
        }
      }
    }
    return true;
  }
}
registerProcessor('live-mic-proc', LiveMicProc);`;
        const blobUrl = URL.createObjectURL(new Blob([workletCode], { type: 'application/javascript' }));
        await ctx.audioWorklet.addModule(blobUrl);
        URL.revokeObjectURL(blobUrl);
        workletNode = new AudioWorkletNode(ctx, 'live-mic-proc');
        workletNode.port.onmessage = (ev) => { if (ev.data && ev.data.length) onChunk16k(ev.data); };
        micSource.connect(workletNode);
        workletNode.connect(silentGain);
        pcmPipelineOk = true;
        return;
      } catch (_) { workletNode = null; }
    }
    if (ctx.createScriptProcessor) {
      const rs = createPcm16Resampler(ctx.sampleRate, TARGET_MIC_HZ);
      let acc = [], accLen = 0;
      scriptNode = ctx.createScriptProcessor(2048, 1, 1);
      scriptNode.onaudioprocess = (ev) => {
        const o = rs(ev.inputBuffer.getChannelData(0));
        if (!o.length) return;
        acc.push(o); accLen += o.length;
        if (accLen >= CHUNK_16K) {
          const m = new Int16Array(accLen); let off = 0;
          for (const a of acc) { m.set(a, off); off += a.length; }
          acc = []; accLen = 0;
          onChunk16k(m);
        }
      };
      micSource.connect(scriptNode);
      scriptNode.connect(silentGain);
      pcmPipelineOk = true;
    }
  }

  // ---------- Adaptive VAD + half-duplex echo guard ----------
  function handleMicChunk(int16) {
    if (!sessionActive || isMuted) { pulseOrb(0); return; }
    const rms = int16RmsLevel(int16);
    pulseOrb(rms);
    const now = Date.now();
    const chunkMs = (int16.length / TARGET_MIC_HZ) * 1000 || CHUNK_MS;

    if (calibStartTs && now - calibStartTs < CALIBRATION_MS) {
      calibSum += rms; calibCount++;
      if (activeMode !== 'ws') { preRoll.push(int16); trimPreRoll(); return; }
    } else if (calibStartTs) {
      if (calibCount > 0) noiseFloor = Math.min(0.03, Math.max(0.002, calibSum / calibCount));
      calibStartTs = 0;
    }
    const speechThr = Math.max(0.012, noiseFloor * 2.8);
    const aiActive = isAiAudioActive();

    // Echo guard: while AI speaks (speakers), require a much louder sustained voice to barge in.
    if (aiActive) {
      const bargeThr = headphonesMode ? speechThr : Math.max(0.05, speechThr * 3.2);
      if (rms > bargeThr) bargeMs += chunkMs; else bargeMs = 0;
      if (bargeMs >= BARGE_SUSTAIN_MS) {
        bargeMs = 0;
        bargeInInterrupt();
      } else if (!headphonesMode) {
        return; // half-duplex: do not feed speaker echo into the model / VAD
      }
    }

    if (activeMode === 'ws' && ws && ws.readyState === WebSocket.OPEN && wsReady) {
      if (ws.bufferedAmount < 65536) {
        const b64 = bytesToBase64(new Uint8Array(int16.buffer, int16.byteOffset, int16.byteLength));
        try { ws.send(JSON.stringify({ realtimeInput: { audio: { mimeType: 'audio/pcm;rate=16000', data: b64 } } })); } catch (_) {}
      }
      return;
    }

    if (!isRestMode() || isProcessingTurn) return;

    if (!isRecordingUtterance) {
      preRoll.push(int16); trimPreRoll();
      if (rms > speechThr) {
        onsetMs += chunkMs;
        if (onsetMs >= 80) startUtterance(now);
      } else {
        onsetMs = 0;
        noiseFloor = Math.min(0.03, noiseFloor * 0.97 + rms * 0.03);
      }
      return;
    }

    utterChunks.push(int16);
    if (rms > speechThr * 0.7) { lastSpeechTs = now; speechMs += chunkMs; }
    const quiet = now - lastSpeechTs;
    const dur = now - recStartTs;
    if (dur >= MAX_UTTER_MS || (quiet >= HANGOVER_MS && speechMs >= MIN_SPEECH_MS)) {
      finishUtterance(true);
    } else if (quiet >= HANGOVER_MS) {
      finishUtterance(false);
    }
  }
  function trimPreRoll() {
    const maxChunks = Math.ceil(PREROLL_MS / CHUNK_MS);
    while (preRoll.length > maxChunks) preRoll.shift();
  }
  function startUtterance(now) {
    isRecordingUtterance = true;
    recStartTs = now; lastSpeechTs = now;
    speechMs = onsetMs; onsetMs = 0;
    utterChunks = preRoll.slice();   // keep first syllable (pre-roll ~350ms)
    preRoll = [];
    setState('listening');
  }
  function finishUtterance(shouldSend) {
    isRecordingUtterance = false;
    const chunks = utterChunks;
    utterChunks = [];
    speechMs = 0;
    if (!shouldSend) return;
    const wavBytes = encodeWav16k(chunks);
    if (wavBytes.length > 6400) sendUtteranceBytes(wavBytes, 'audio/wav');
  }

  function bargeInInterrupt() {
    if (activeAbortCtrl) { try { activeAbortCtrl.abort(); } catch (_) {} activeAbortCtrl = null; }
    stopAiAudioPlayback();
    isProcessingTurn = false;
    if (sessionActive && !isMuted) setState('listening');
  }

  // ---------- REST (Neural Audio) turn ----------
  async function sendUtteranceBytes(bytes, mime) {
    if (!sessionActive || isProcessingTurn) return;
    const mySess = activeSessionId;
    isProcessingTurn = true;
    ttsAborted = false;
    turnStartTs = Date.now(); firstAudioTs = 0;
    setState('thinking');
    activeAbortCtrl = new AbortController();
    let fullReply = '', heardTxt = '', sentLen = 0, replyLang = currentLang;

    try {
      const resp = await fetch(withQueryAuth('/api/live-khmer-turn'), {
        method: 'POST',
        headers: buildAuthHeaders(),
        signal: activeAbortCtrl.signal,
        body: JSON.stringify({
          audio_base64: bytesToBase64(bytes), mime_type: mime, stream: true, multilingual: true,
          skip_tts: true, depth: 'fast', history: historyTurns.slice(-6),
        }),
      });
      if (!resp.ok || !resp.body) throw new Error('HTTP ' + resp.status);
      const reader = resp.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let sseBuf = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done || mySess !== activeSessionId) break;
        sseBuf += decoder.decode(value, { stream: true });
        const lines = sseBuf.split(/\r?\n/);
        sseBuf = lines.pop() || '';
        for (const ln of lines) {
          if (!ln.startsWith('data:')) continue;
          const raw = ln.slice(5).trim();
          if (!raw || raw === '[DONE]') continue;
          let evt = null;
          try { evt = JSON.parse(raw); } catch (_) { continue; }
          if (!evt) continue;
          if (evt.type === 'heard' && evt.heard_khmer) {
            heardTxt = evt.heard_khmer;
            if (COMPLEX_QUERY_RE.test(heardTxt)) {
              try { activeAbortCtrl.abort(); } catch (_) {}
              activeAbortCtrl = null;
              const isKmQ = KHMER_SCRIPT_RE.test(heardTxt);
              const ack = isKmQ ? 'សូមរង់ចាំបន្តិច ខ្ញុំកំពុងពិនិត្យឱ្យច្បាស់។' : 'Let me check that carefully.';
              setCaption(ack);
              enqueueTtsSentence(ack, isKmQ ? 'km-KH' : 'en-US');
              await runAdaptiveThink(heardTxt, mySess);
              return;
            }
          } else if (evt.type === 'delta' && evt.reply_khmer) {
            fullReply = evt.reply_khmer;
            setCaption(fullReply);
            // Sentence-chunked streaming: start speaking sentence 1 immediately.
            let slice = fullReply.slice(sentLen);
            let m = slice.match(/^([\s\S]*?[។!?\.])\s+/);
            while (m && m[1].trim().length >= 6) {
              enqueueTtsSentence(m[1].trim(), evt.lang || replyLang);
              sentLen += m[0].length;
              slice = fullReply.slice(sentLen);
              m = slice.match(/^([\s\S]*?[។!?\.])\s+/);
            }
          } else if (evt.type === 'done') {
            fullReply = evt.reply_khmer || fullReply;
            heardTxt = evt.heard_khmer || heardTxt;
            if (evt.lang) { replyLang = evt.lang; setLangBadge(replyLang); }
            setCaption(fullReply);
            const tail = fullReply.slice(sentLen).trim();
            if (tail) enqueueTtsSentence(tail, replyLang);
            if (heardTxt || fullReply) {
              historyTurns.push({ user: heardTxt, ai: fullReply });
              if (historyTurns.length > 8) historyTurns = historyTurns.slice(-8);
            }
          } else if (evt.type === 'error') {
            setCaption(evt.reply_khmer || 'សូមសាកល្បងម្ដងទៀត');
          }
        }
      }
    } catch (err) {
      if (err && err.name !== 'AbortError' && mySess === activeSessionId) setCaption('បណ្ដាញរអាក់រអួល — សូមនិយាយម្ដងទៀត', true);
    } finally {
      if (mySess === activeSessionId) {
        activeAbortCtrl = null;
        isProcessingTurn = false;
        if (!isAiAudioActive() && ttsQueue.length === 0 && !isMuted) setState('listening');
      }
    }
  }

  async function runAdaptiveThink(question, mySess) {
    try {
      const resp = await fetch(withQueryAuth('/api/live/think'), {
        method: 'POST', headers: buildAuthHeaders(), body: JSON.stringify({ question, lang: currentLang }),
      });
      if (!resp.ok || mySess !== activeSessionId) return;
      const data = await resp.json();
      if (data && data.reply && mySess === activeSessionId) {
        if (data.lang) setLangBadge(data.lang);
        setCaption(data.reply);
        enqueueTtsSentence(data.reply, data.lang || currentLang);
        historyTurns.push({ user: question, ai: data.reply });
        if (historyTurns.length > 8) historyTurns = historyTurns.slice(-8);
      }
    } catch (_) {}
  }

  // Prefetch TTS for every sentence immediately; play them back-to-back gaplessly.
  function fetchTts(text, lang) {
    return fetch(withQueryAuth('/api/live-tts'), {
      method: 'POST', headers: buildAuthHeaders(),
      body: JSON.stringify({ text, lang, voice: 'Aoede', mic_hz: micHz, underruns }),
    }).then(r => (r.ok ? r.json() : null)).catch(() => null);
  }
  function enqueueTtsSentence(text, lang) {
    const clean = sanitizeCaption(text);
    if (!clean) return;
    ttsAborted = false;
    ttsQueue.push({ text: clean, lang: lang || currentLang, promise: fetchTts(clean, lang || currentLang) });
    pumpTtsQueue();
  }
  async function pumpTtsQueue() {
    if (ttsPlaying || ttsQueue.length === 0 || !sessionActive) return;
    ttsPlaying = true;
    const myGen = ttsGen;
    setState('speaking');
    while (ttsQueue.length > 0 && myGen === ttsGen && sessionActive) {
      const item = ttsQueue.shift();
      const data = await item.promise;
      if (myGen !== ttsGen) break;
      let played = false;
      if (data && data.ok && data.audio_base64) {
        played = await scheduleEncodedAudio(data.audio_base64, data.audio_mime || 'audio/mpeg');
        if (played && activeMode === 'fallback') setModeBadge('neural');
      }
      if (!played && myGen === ttsGen) {
        await waitPlaybackDrain(myGen);
        await playWebSpeechBackup(item.text, item.lang);
      }
    }
    await waitPlaybackDrain(myGen);
    if (myGen === ttsGen) {
      ttsPlaying = false;
      if (sessionActive && !isMuted && !isProcessingTurn) setState('listening');
    }
  }
  async function scheduleEncodedAudio(b64, mime) {
    const ctx = ensureAudioCtx();
    if (!ctx) return false;
    try {
      if (/pcm|L16/i.test(mime)) { schedulePcmBase64(b64, mime); return true; }
      const u8 = base64ToUint8(b64);
      const ab = u8.buffer.slice(u8.byteOffset, u8.byteOffset + u8.byteLength);
      const audioBuf = await new Promise((res, rej) => {
        const p = ctx.decodeAudioData(ab, res, rej);
        if (p && p.then) p.then(res, rej);
      });
      scheduleAudioBuffer(audioBuf);
      return true;
    } catch (_) { return false; }
  }
  function waitPlaybackDrain(myGen) {
    return new Promise((resolve) => {
      const tick = () => {
        if (myGen !== ttsGen || !audioCtx || audioCtx.currentTime >= nextPlayTime - 0.01) return resolve();
        setTimeout(tick, 60);
      };
      tick();
    });
  }
  // Last-resort emergency voice (clearly labelled ⚠️ Fallback). Never uses a Thai voice for Khmer.
  function playWebSpeechBackup(text, bcp47) {
    return new Promise((resolve) => {
      if (!window.speechSynthesis) return resolve();
      try {
        const isKm = KHMER_SCRIPT_RE.test(text) || String(bcp47).startsWith('km');
        const target = isKm ? 'km-KH' : (bcp47 || 'en-US');
        const voices = window.speechSynthesis.getVoices() || [];
        const match = voices.find(v => v.lang && v.lang.toLowerCase().startsWith(target.split('-')[0].toLowerCase()) && !v.lang.toLowerCase().startsWith('th'));
        if (isKm && !match) return resolve(); // no real Khmer voice: captions only, never a foreign accent
        setModeBadge('fallback');
        const u = new SpeechSynthesisUtterance(text);
        u.lang = target;
        if (match) u.voice = match;
        u.onend = () => resolve();
        u.onerror = () => resolve();
        window.speechSynthesis.speak(u);
      } catch (_) { resolve(); }
    });
  }

  // ---------- Native Live WebSocket ----------
  function connectLiveWebSocket(mySess) {
    if (!wsUrlCurrent || mySess !== activeSessionId) { switchToRestFallback(); return; }
    const modelName = wsModels[wsModelIdx] || wsModels[0] || 'gemini-2.5-flash-native-audio-preview-12-2025';
    setState('connecting');
    try { ws = new WebSocket(wsUrlCurrent); } catch (_) { switchToRestFallback(); return; }
    const openTimer = setTimeout(() => {
      if (!wsReady && mySess === activeSessionId) { try { if (ws) ws.close(); } catch (_) {} switchToRestFallback(); }
    }, 6000);

    ws.onopen = () => {
      if (mySess !== activeSessionId) return;
      const setupPayload = {
        setup: {
          model: 'models/' + modelName,
          generationConfig: {
            responseModalities: ['AUDIO'],
            speechConfig: { voiceConfig: { prebuiltVoiceConfig: { voiceName: 'Aoede' } } },
          },
          systemInstruction: { parts: [{ text: wsSystemInstruction }] },
          realtimeInputConfig: {
            automaticActivityDetection: { prefixPaddingMs: 300, silenceDurationMs: 900 },
          },
          inputAudioTranscription: {},
          outputAudioTranscription: {},
        },
      };
      if (wsResumeHandle) setupPayload.setup.sessionResumption = { handle: wsResumeHandle };
      try { ws.send(JSON.stringify(setupPayload)); } catch (_) {}
    };

    ws.onmessage = async (ev) => {
      if (mySess !== activeSessionId) return;
      let raw = ev.data;
      if (raw instanceof Blob) raw = await raw.text();
      let msg = null;
      try { msg = JSON.parse(raw); } catch (_) { return; }
      if (msg.setupComplete) {
        clearTimeout(openTimer);
        wsReady = true;
        setModeBadge('ws');   // only claim Native WS once the server confirmed setup
        setState(isMuted ? 'muted' : 'listening');
        return;
      }
      if (msg.sessionResumptionUpdate && msg.sessionResumptionUpdate.newHandle) wsResumeHandle = msg.sessionResumptionUpdate.newHandle;
      if (msg.goAway) {
        wsReconnectTimer = setTimeout(() => { if (sessionActive && mySess === activeSessionId) connectLiveWebSocket(mySess); }, 250);
        return;
      }
      const sc = msg.serverContent;
      if (!sc) return;
      if (sc.interrupted) { stopAiAudioPlayback(); wsCaptionBuf = ''; setState(isMuted ? 'muted' : 'listening'); return; }
      if (sc.inputTranscription && sc.inputTranscription.text) {
        const uTxt = sc.inputTranscription.text;
        if (KHMER_SCRIPT_RE.test(uTxt)) setLangBadge('km-KH');
        else if (/[\u3040-\u30FF]/.test(uTxt)) setLangBadge('ja-JP');
        else if (/[\uAC00-\uD7AF]/.test(uTxt)) setLangBadge('ko-KR');
        else if (/[\u4E00-\u9FFF]/.test(uTxt)) setLangBadge('zh-CN');
        else if (/[A-Za-z]{3,}/.test(uTxt)) setLangBadge('en-US');
      }
      if (sc.outputTranscription && sc.outputTranscription.text) { wsCaptionBuf += sc.outputTranscription.text; setCaption(wsCaptionBuf); }
      if (sc.modelTurn && Array.isArray(sc.modelTurn.parts)) {
        for (const p of sc.modelTurn.parts) {
          if (p.thought === true) continue;
          if (p.inlineData && p.inlineData.data) {
            if (curVisualState !== 'speaking') setState('speaking');
            schedulePcmBase64(p.inlineData.data, p.inlineData.mimeType || 'audio/pcm;rate=24000');
          }
        }
      }
      if (sc.turnComplete) wsCaptionBuf = '';
    };
    ws.onerror = () => { clearTimeout(openTimer); };
    ws.onclose = (ev) => {
      clearTimeout(openTimer);
      if (mySess !== activeSessionId || !sessionActive) return;
      wsReady = false;
      if (wsModelIdx + 1 < wsModels.length && ev && (ev.code === 1007 || ev.code === 1008)) {
        wsModelIdx++;
        connectLiveWebSocket(mySess);
        return;
      }
      switchToRestFallback();
    };
  }

  function switchToRestFallback() {
    if (ws) { try { ws.onclose = null; ws.close(); } catch (_) {} ws = null; }
    wsReady = false;
    pickRecorderMime();
    setModeBadge('neural');
    if (sessionActive) setState(isMuted ? 'muted' : 'listening');
  }

  async function startSession() {
    if (sessionActive) return;
    unlockMediaElements();
    const mySess = ++activeSessionId;
    sessionActive = true; isMuted = false;
    btnMic.classList.add('active'); btnMic.classList.remove('muted');
    btnMic.textContent = '🎤'; lblMic.textContent = 'បិទមីក្រូ';
    setState('connecting');
    setCaption('កំពុងតភ្ជាប់...', true);
    try {
      await openMicrophone();
      if (mySess !== activeSessionId) return;
      calibStartTs = Date.now(); calibSum = 0; calibCount = 0;
      await attachMicPipeline(handleMicChunk);
      if (mySess !== activeSessionId) return;
      const tokResp = await fetch(withQueryAuth('/api/live/token'), { method: 'POST', headers: buildAuthHeaders(), body: JSON.stringify({}) });
      if (!tokResp.ok) {
        setCaption('សូមដោះសោ Live Chat ជាមុន', true);
        cleanupSession(); setState('idle');
        return;
      }
      const tokData = await tokResp.json();
      if (mySess !== activeSessionId) return;
      wsSystemInstruction = tokData.systemInstruction || '';
      wsModels = Array.isArray(tokData.fallbackModels) ? tokData.fallbackModels : [];
      wsModelIdx = 0;
      if (tokData.ephemeral === true && tokData.wsEnabled === true && tokData.wsUrl) {
        wsUrlCurrent = tokData.wsUrl;
        connectLiveWebSocket(mySess);
      } else {
        switchToRestFallback();
      }
      setCaption('និយាយភាសាណាក៏បាន — ឆ្លើយតបភ្លាមៗ', true);
    } catch (_) {
      if (mySess === activeSessionId) { cleanupSession(); setState('idle'); }
    }
  }

  function toggleMic() {
    if (!sessionActive) { startSession(); return; }
    isMuted = !isMuted;
    btnMic.classList.toggle('muted', isMuted);
    btnMic.classList.toggle('active', !isMuted);
    btnMic.textContent = isMuted ? '🔇' : '🎤';
    lblMic.textContent = isMuted ? 'បើកមីក្រូ' : 'បិទមីក្រូ';
    if (isMuted) { if (isRecordingUtterance) finishUtterance(false); setState('muted'); } else setState('listening');
  }

  btnMic.addEventListener('click', toggleMic);
  orbWrapEl.addEventListener('click', () => {
    if (!sessionActive) startSession();
    else if (isAiAudioActive()) bargeInInterrupt();
    else toggleMic();
  });
  btnCc.addEventListener('click', () => {
    ccEnabled = !ccEnabled;
    btnCc.classList.toggle('off', !ccEnabled);
    btnCc.classList.toggle('active', ccEnabled);
    captionEl.classList.toggle('hidden', !ccEnabled);
  });
  btnMenu.addEventListener('click', () => menuPop.classList.toggle('show'));
  chkHeadphones.addEventListener('change', () => {
    headphonesMode = chkHeadphones.checked;
    try { localStorage.setItem('live_headphones', headphonesMode ? '1' : '0'); } catch (_) {}
  });
  btnEnd.addEventListener('click', () => {
    cleanupSession();
    btnMic.classList.remove('active', 'muted');
    btnMic.textContent = '🎤'; lblMic.textContent = 'និយាយ';
    setModeBadge('idle'); setState('idle');
    setCaption('បានបិទការសន្ទនា', true);
    if (tg && typeof tg.close === 'function') { try { tg.close(); } catch (_) {} }
  });
})();
</script>
</body>
</html>"""


def iter_web_chat_sse_events(prompt: str, chat_id: Optional[int] = None):
    """
    Real-Time Server-Sent Events (SSE) generator for Web App / Mini App text chat (/api/chat-stream).
    """
    from gemini_solver import GeminiSolver, clean_unwanted_thai, is_intentionally_thai

    solver = GeminiSolver()
    chunks_buffer = []
    last_len = [0]

    def _on_chunk(partial_text: str) -> None:
        new_part = partial_text[last_len[0]:]
        if new_part:
            last_len[0] = len(partial_text)
            chunks_buffer.append(new_part)

    ok, final_text = solver.generateContentStream(
        prompt=prompt or "",
        chat_id=chat_id,
        on_chunk=_on_chunk,
    )

    if chunks_buffer:
        for delta in chunks_buffer:
            evt = json.dumps({"chunk": delta, "model": solver.last_model_used}, ensure_ascii=False)
            yield f"data: {evt}\n\n".encode("utf-8")
    elif final_text:
        allow_th = is_intentionally_thai(prompt or "")
        safe = clean_unwanted_thai(final_text, allow_thai=allow_th)
        evt = json.dumps({"chunk": safe, "model": solver.last_model_used}, ensure_ascii=False)
        yield f"data: {evt}\n\n".encode("utf-8")

    done_evt = json.dumps(
        {"done": True, "ok": ok, "model": solver.last_model_used, "full_text": final_text},
        ensure_ascii=False,
    )
    yield f"data: {done_evt}\n\n".encode("utf-8")
    yield b"data: [DONE]\n\n"

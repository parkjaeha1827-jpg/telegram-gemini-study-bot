"""
live_service.py - Google Gemini Live Mini App (/live) & Ephemeral Token Service (/api/live-token)

Features:
1. /api/live-token Backend Endpoint:
   - Generates short-lived Ephemeral Tokens via v1beta/auth_tokens (with v1beta BidiGenerateContent fallback)
     so the browser/Telegram Mini App connects directly to Gemini Live WebSocket.
   - Auto-fallback live model chain:
     1) models/gemini-4-live
     2) models/gemini-3.8-live
     3) models/gemini-3.1-flash-live-preview
     4) models/gemini-2.5-flash-native-audio-preview-12-2025
2. /live Frontend Mini App:
   - Dedicated 16kHz AudioWorkletNode Mic Capture (40ms = 640 samples / 1280 bytes PCM)
     with echoCancellation, noiseSuppression, autoGainControl & WebSocket >32KB backpressure drop.
   - Dedicated 24kHz Gapless Circular Ring-Buffer AudioWorkletNode Player (70ms initial pre-buffer,
     <10ms instant clear on Barge-in / serverContent.interrupted, smooth GainNode ducking).
   - Local RMS VAD echo-loop protection (>180ms sustained human voice triggers ducking/stop).
   - Tuned Native-Audio Setup (responseModalities: ["AUDIO"], START/END_SENSITIVITY_HIGH,
     prefixPaddingMs: 100, silenceDurationMs: 450, START_OF_ACTIVITY_INTERRUPTS,
     contextWindowCompression slidingWindow, sessionResumption + GoAway Auto-Reconnect).
   - Optional Live Camera (max 512px JPEG quality 0.6 at max 1 FPS, strictly off when disabled).
   - True TTFA (Time-To-First-Audio) latency badge, active model display & manual/auto reconnect.
"""

import os
import re
import time
import json
import base64
import datetime
import unicodedata
from typing import Dict, Any, Optional, Tuple, List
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

LIVE_SYSTEM_INSTRUCTION_KH = (
    "You MUST speak ONLY pure standard Cambodian Khmer (ភាសាខ្មែរកម្ពុជាសុទ្ធ, Khmer script only). "
    "NEVER use ANY Thai, Malay, Indonesian, Lao, or Latin/English words "
    "(strictly forbidden words like \"fasih\", \"kalau\", \"jadi\", \"dan\", \"yang\", \"bisa\", \"tidak\", \"ครับ\", \"ค่ะ\", \"ណាខា\", \"សាវ៉ាត់ឌី\", \"ok\"). "
    "Pronounce Khmer words clearly at a natural steady pace, and directly answer the user's question concisely (1–3 sentences unless asked for details or a long story). "
    "Mention camera visuals only when the user shows or asks about them. No Markdown symbols (*, #, `)."
)


_THAI_LAO_HINDI_RE = re.compile(r"[\u0E00-\u0E7F\u0E80-\u0EFF\u0900-\u097F]+")
_KHMER_THAI_PARTICLE_RE = re.compile(
    r"(?:សាវ៉ាត(?:់)?ឌី(?:ខាប់|ខា)?|ខុបឃុន(?:ខាប់|ខា)?|ណា(?:ក់)?ខាប់|ណា(?:ក់)?ខា|"
    r"(?:^|(?<=[\s,។!?]))ខាប់(?=$|[\s,។!?])|(?<=[\s,])ខា(?=$|[\s។!?]))"
)


def contains_thai_lao_hindi(text: str) -> bool:
    """Returns True if text contains Thai/Lao/Hindi Unicode chars or Khmer-transliterated Thai particles."""
    if not text:
        return False
    return bool(_THAI_LAO_HINDI_RE.search(text) or _KHMER_THAI_PARTICLE_RE.search(text))


def enforce_pure_khmer(text: str) -> str:
    """
    Zero-Thai Guard: removes Thai (U+0E00-0E7F), Lao (U+0E80-0EFF), Hindi (U+0900-097F)
    script and replaces/strips Thai polite particles transliterated in Khmer ('សាវ៉ាត់ឌី',
    'ខុបឃុន', 'ណាខា', 'ណាខាប់', standalone 'ខាប់'/'ខា') while keeping pure Khmer intact.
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
        "- លុបចោល ឬបកប្រែរាល់ពាក្យថៃ ឡាវ ហិណ្ឌី ឬពាក្យបន្ទរថៃ (ครับ, ค่ะ, นะ, ខាប់, ខា, ណាខា, សាវ៉ាត់ឌី) "
        "មកជាភាសាខ្មែរធម្មជាតិសុទ្ធ (បាទ/ចាស, សួស្ដី, អរគុណ)។\n"
        "- រក្សាអត្ថន័យដើមទាំងស្រុង កុំបន្ថែមអធិប្បាយ និងហាមប្រើអក្សរថៃដាច់ខាត។\n\n"
        f"អត្ថបទ៖\n{text[:1800]}"
    )
    for k in api_keys[:2]:
        try:
            r = requests.post(
                f"{GEMINI_API_BASE_V1BETA}/models/gemini-3.1-flash-lite:generateContent?key={k}",
                headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                json={
                    "contents": [{"role": "user", "parts": [{"text": rewrite_prompt}]}],
                    "generationConfig": {"temperature": 0.1, "maxOutputTokens": 1024},
                },
                timeout=(3.0, 4.5),
            )
            if r.status_code == 200:
                parts = (((r.json() or {}).get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                out = " ".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
                out = re.sub(r"\[\[(?:HEARD|REPLY)\]\]", "", out).strip()
                if out:
                    return enforce_pure_khmer(out)
        except Exception:
            continue
    return None


def get_configured_live_model() -> str:
    """Returns configured GEMINI_LIVE_MODEL or default Gemini 4 Live model."""
    env_model = (os.environ.get("GEMINI_LIVE_MODEL") or "").strip()
    if env_model:
        if env_model.startswith("models/"):
            env_model = env_model[len("models/"):]
        return env_model
    return DEFAULT_LIVE_MODEL


def create_live_ephemeral_token(
    api_key: Optional[str] = None,
    failed_key: Optional[str] = None,
    fail_reason: str = "",
) -> Tuple[int, Dict[str, Any]]:
    """
    Creates a short-lived Ephemeral Token for Gemini Live API WebSocket (v1beta)
    via `POST /v1beta/auth_tokens` (or Python `google-genai` SDK if available),
    falling back gracefully to direct v1beta `BidiGenerateContent` WebSocket URL.
    Supports multi-key rotation & quota handover via `gemini_key_manager`:
    - Accepts optional `failed_key` (key hash or raw key) + `fail_reason` to mark an
      exhausted/failed key into cooldown before issuing the next healthy key.
    - Returns HTTP 429 with `exhausted: true` if every configured key is cooling down.
    """
    import gemini_key_manager as _gkm

    all_keys = _gkm.get_all_gemini_keys(api_key)
    if not all_keys:
        return 500, {
            "ok": False,
            "error": "មិនទាន់បានកំណត់ GEMINI_API_KEY ឬ GEMINI_API_KEYS នៅក្នុង Vercel Environment Variables ទេ។",
        }

    # Classify failed_key strictly: NEVER burn API keys on 1007 (invalid arg), 1008 (model not found), or transient network drops
    quota_or_auth_report = False
    if failed_key:
        fk_clean = str(failed_key).strip()
        low_reason = (fail_reason or "").lower()
        is_quota_err = any(w in low_reason for w in ("429", "quota", "resource_exhausted", "rate_limit", "rate limit", "exceeded"))
        is_auth_err = any(w in low_reason for w in ("403", "401", "invalid", "api_key_invalid", "permission"))
        is_model_or_arg_err = any(w in low_reason for w in ("1007", "1008", "not found", "unsupported", "invalid_argument", "bidigeneratecontent"))
        if (is_quota_err or is_auth_err) and not is_model_or_arg_err:
            quota_or_auth_report = True
            matched_key = None
            for k in all_keys:
                if k == fk_clean or _gkm._key_hash(k) == fk_clean:
                    matched_key = k
                    break
            if matched_key:
                err_code = 403 if is_auth_err else 429
                _gkm.report_key_error(matched_key, status_code=err_code, error_text=fail_reason or "live_ws_quota")

    healthy_keys = [k for k in all_keys if not _gkm.is_key_in_cooldown(k)]
    if quota_or_auth_report and not healthy_keys:
        return 429, {
            "ok": False,
            "exhausted": True,
            "healthyCount": 0,
            "totalKeys": len(all_keys),
            "error": "គ្រប់ Gemini API Keys ទាំងអស់បានអស់កូតាបណ្ដោះអាសន្នហើយ! សូមប្ដូរទៅរបៀប «ស្ដាប់ខ្មែរច្បាស់ (HD)» ឬរង់ចាំ ១–២ នាទី។",
        }

    ordered_keys = _gkm.filter_healthy_keys(all_keys, advance_rotation=True)
    if failed_key and len(ordered_keys) > 1:
        fk_clean = str(failed_key).strip()
        ordered_keys = sorted(
            ordered_keys,
            key=lambda k: 1 if (k == fk_clean or _gkm._key_hash(k) == fk_clean) else 0,
        )
    key = ordered_keys[0]

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    expire_time = (now_utc + datetime.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_session_expire = (now_utc + datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    primary_model = get_configured_live_model()
    live_fallbacks = list(_mc_get_live_ws_models())
    models_list = list(dict.fromkeys([primary_model] + live_fallbacks))

    # 1. Try Python google-genai SDK (v1beta auth_tokens.create) if installed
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
        if tok_name:
            return 200, {
                "ok": True,
                "token": str(tok_name),
                "ephemeral": True,
                "authMode": "ephemeral",
                "apiVersion": "v1beta",
                "model": primary_model,
                "fallbackModels": models_list,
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
    for candidate_key in ordered_keys:
        try:
            resp = requests.post(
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
                timeout=10.0,
            )
            if resp.status_code == 200:
                data = resp.json()
                token_name = data.get("name") or data.get("token")
                if token_name:
                    rem_healthy = sum(1 for k in all_keys if not _gkm.is_key_in_cooldown(k))
                    return 200, {
                        "ok": True,
                        "token": str(token_name),
                        "ephemeral": True,
                        "authMode": "ephemeral",
                        "apiVersion": "v1beta",
                        "model": primary_model,
                        "fallbackModels": models_list,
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
            if resp.status_code in (401, 403, 429, 503):
                _gkm.report_key_error(candidate_key, status_code=resp.status_code, error_text=resp.text or "")
                continue
            break
        except Exception as e:
            print(f"[live_service] v1beta/auth_tokens warning: {e}")
            break

    # 3. Direct v1beta BidiGenerateContent fallback using healthiest remaining key
    rem_healthy_list = [k for k in all_keys if not _gkm.is_key_in_cooldown(k)]
    if quota_or_auth_report and not rem_healthy_list:
        return 429, {
            "ok": False,
            "exhausted": True,
            "healthyCount": 0,
            "totalKeys": len(all_keys),
            "error": "គ្រប់ Gemini API Keys ទាំងអស់បានអស់កូតាបណ្ដោះអាសន្នហើយ! សូមប្ដូរទៅរបៀប «ស្ដាប់ខ្មែរច្បាស់ (HD)» ឬរង់ចាំ ១–២ នាទី។",
        }

    healthy_fallback_key = ordered_keys[0]
    direct_ws_url = (
        "wss://generativelanguage.googleapis.com/ws/"
        "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
        f"?key={healthy_fallback_key}"
    )
    return 200, {
        "ok": True,
        "token": healthy_fallback_key,
        "ephemeral": False,
        "authMode": "direct_v1beta",
        "apiVersion": "v1beta",
        "model": primary_model,
        "fallbackModels": models_list,
        "expiresAt": expire_time,
        "keyHash": _gkm._key_hash(healthy_fallback_key),
        "keyMasked": _gkm.mask_api_key(healthy_fallback_key),
        "healthyCount": len(rem_healthy_list),
        "totalKeys": len(all_keys),
        "wsUrl": direct_ws_url,
    }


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
    """
    Error-proof parser supporting `[[HEARD]]` / `[[REPLY]]` delimiter format (compatible
    with live Google Search grounding) as well as JSON and clean prose fallbacks.
    """
    txt = (raw_text or "").strip()
    if not txt:
        return None

    m_heard = re.search(r"\[\[HEARD\]\]\s*(.*?)(?=\[\[REPLY\]\]|$)", txt, flags=re.DOTALL | re.IGNORECASE)
    m_reply = re.search(r"\[\[REPLY\]\]\s*([\s\S]*)$", txt, flags=re.IGNORECASE)
    if m_heard or m_reply:
        heard_v = (m_heard.group(1) if m_heard else "").strip()
        reply_v = (m_reply.group(1) if m_reply else "").strip()
        if heard_v.upper() in ("UNCLEAR", "NONE", "EMPTY", '""'):
            heard_v = ""
        if heard_v or reply_v:
            return {"heard_khmer": heard_v, "reply_khmer": reply_v}

    # JSON fallback
    txt_clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.DOTALL).strip()
    m_obj = re.search(r"\{[\s\S]*\}", txt_clean)
    candidate = m_obj.group(0) if m_obj else txt_clean
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            h = str(parsed.get("heard_khmer") or "").strip()
            if h.upper() == "UNCLEAR":
                h = ""
            return {
                "heard_khmer": h,
                "reply_khmer": str(parsed.get("reply_khmer") or "").strip(),
            }
    except Exception:
        pass

    m_jh = re.search(r'"heard_khmer"\s*:\s*"((?:[^"\\]|\\.)*)"', txt_clean)
    m_jr = re.search(r'"reply_khmer"\s*:\s*"((?:[^"\\]|\\.)*)"', txt_clean)
    if m_jr:
        try:
            heard_val = json.loads(f'"{m_jh.group(1)}"') if m_jh else ""
        except Exception:
            heard_val = (m_jh.group(1) if m_jh else "")
        try:
            reply_val = json.loads(f'"{m_jr.group(1)}"')
        except Exception:
            reply_val = m_jr.group(1)
        if str(heard_val).strip().upper() == "UNCLEAR":
            heard_val = ""
        return {"heard_khmer": str(heard_val).strip(), "reply_khmer": str(reply_val).strip()}

    # Plain-text prose fallback so valid Gemini answers are never dropped as InvalidJSON
    if len(txt_clean) >= 6:
        return {"heard_khmer": "", "reply_khmer": txt_clean}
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
    """
    Smart Conditional Google Search:
    - Disabled completely in `fast` / `short` mode unless user explicitly enables `search`.
    - Enabled in `deep` mode (or when `force_search=True`) for non-trivial queries.
    """
    t = (text_prompt or "").strip()
    if t and _SIMPLE_GREETING_RE.fullmatch(t):
        return False
    if force_search is not None:
        return bool(force_search)
    return str(depth or "fast").strip().lower() == "deep"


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


def _synthesize_hd_tts_safe(reply_kh: str, voice_gender: str) -> Tuple[str, str, str, str]:
    """
    Fast bounded Pure-Khmer TTS via Cambodian neural voices (`km-KH-SreymomNeural` /
    `km-KH-PisethNeural`), falling back immediately to `gTTS` inside a 7.5s cap so TTS1
    never stalls 10s+ when Edge-TTS times out.
    """
    try:
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        import voice_reader_service as _vrs
        from khmer_tts_normalizer import normalize_khmer_for_tts

        pure_txt = normalize_khmer_for_tts(enforce_pure_khmer(reply_kh))
        cleaned = _vrs.clean_text_for_tts(pure_txt)
        if not cleaned:
            return "", "", "", "empty_tts_text"

        is_female = (voice_gender or "female").strip().lower() == "female"
        kh_voice = "km-KH-SreymomNeural" if is_female else "km-KH-PisethNeural"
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
                        part_b, e_err = await _edge_one(ch, kh_voice, 3.8)
                        if not part_b and kh_voice != "km-KH-SreymomNeural":
                            part_b, e_err = await _edge_one(ch, "km-KH-SreymomNeural", 2.8)
                        if part_b:
                            used_edge = True
                        else:
                            edge_dead = True
                            last_err = e_err
                    if not part_b:
                        g_b, g_err = await asyncio.to_thread(_vrs._synthesize_gtts_chunk, ch, "km")
                        if g_b:
                            part_b = g_b
                            used_gtts = True
                        else:
                            last_err = f"{last_err}; {g_err}" if last_err else g_err
                    if part_b:
                        audio_parts.append(part_b)
                eng = "edge-tts+gtts" if (used_edge and used_gtts) else ("gtts" if used_gtts else f"edge-tts:{kh_voice}")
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
                    str(tts_res.get("engine") or kh_voice),
                    "",
                )
        return "", "", "", str(tts_res.get("diag") or tts_res.get("error") or "")[:80]
    except Exception as e:
        return "", "", "", f"{type(e).__name__}: {str(e)[:60]}"


def process_live_tts(req_data: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """
    Fast Lightweight Pure-Khmer TTS Endpoint (`POST /api/live-tts`) for 2-Step Async HD Mode:
    Normalizes Khmer numbers/units into spoken Cambodian words via `khmer_tts_normalizer`
    and synthesizes Cambodian `km-KH-SreymomNeural` / `km-KH-PisethNeural` MP3.
    """
    from khmer_tts_normalizer import normalize_khmer_for_tts

    t0 = time.monotonic()
    text = str(req_data.get("text") or "").strip()[:1600]
    voice = str(req_data.get("voice") or "Aoede").strip()
    if not text:
        return 200, {"ok": False, "audio_base64": "", "audio_mime": "", "tts_engine": "", "error": "empty text"}
    pure_text = _clean_hd_spoken_reply(enforce_pure_khmer(text))
    spoken_text = normalize_khmer_for_tts(pure_text) or pure_text
    voice_gender = "female" if voice in _HD_FEMALE_VOICES else "male"
    tts_b64, tts_mime, tts_engine, tts_err = _synthesize_hd_tts_safe(spoken_text, voice_gender)
    tts_ms = int(round((time.monotonic() - t0) * 1000))
    return 200, {
        "ok": bool(tts_b64),
        "audio_base64": tts_b64,
        "audio_mime": tts_mime,
        "tts_engine": tts_engine,
        "tts_error": tts_err,
        "tts_ms": tts_ms,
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
    # Prioritize full non-lite Flash (gemini-3-flash-preview #1) ahead of *-lite so audio ASR never starts on lite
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
        "use_search": use_search,
        "user_parts": user_parts,
        "hd_models": hd_models,
        "max_tokens_cap": 220 if depth in ("fast", "short") else 1400,
    }


def _build_khmer_turn_payload(model_name: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Builds REST generateContent / streamGenerateContent payload safely without thinkingConfig on *-lite."""
    is_lite = _mc_is_lite_model(model_name)
    gen_cfg: Dict[str, Any] = {
        "temperature": 0.2,
        "maxOutputTokens": ctx["max_tokens_cap"],
    }
    if not is_lite:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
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
    if ctx["use_search"] and not is_lite:
        payload["tools"] = [{"google_search": {}}]
    return payload


def _finalize_khmer_turn_texts(
    raw_out: str,
    has_audio: bool,
    text_prompt: str,
    ordered_keys: List[str],
) -> Tuple[str, str]:
    """Normalizes parsed [[HEARD]] / [[REPLY]] or direct text into pure Cambodian Khmer."""
    if not has_audio and text_prompt and "[[REPLY]]" not in raw_out.upper():
        heard_kh = enforce_pure_khmer(text_prompt) or text_prompt
        reply_kh = _clean_hd_spoken_reply(raw_out)
    else:
        parsed_obj = _parse_hd_delimiter_response(raw_out) or {}
        heard_kh = enforce_pure_khmer((parsed_obj.get("heard_khmer") or "").strip()) or text_prompt
        reply_kh = _clean_hd_spoken_reply(parsed_obj.get("reply_khmer") or "")
    if contains_thai_lao_hindi(reply_kh):
        rewritten = _rewrite_to_pure_khmer_fast(reply_kh, ordered_keys)
        reply_kh = rewritten if rewritten else enforce_pure_khmer(reply_kh)
    else:
        reply_kh = enforce_pure_khmer(reply_kh)
    if not heard_kh and not text_prompt:
        reply_kh = HD_UNCLEAR_REPLY_KH
    elif not reply_kh:
        reply_kh = HD_UNCLEAR_REPLY_KH
    heard_kh = unicodedata.normalize("NFC", heard_kh) if heard_kh else ""
    reply_kh = unicodedata.normalize("NFC", reply_kh) if reply_kh else HD_UNCLEAR_REPLY_KH
    return heard_kh, reply_kh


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
) -> None:
    print(
        f"[LiveChatPerf] model={model_used or 'none'} key_type={key_type or 'none'} "
        f"mime={ctx.get('mime_type') or 'none'} audio_kb={ctx.get('audio_kb', 0)} "
        f"img_kb={ctx.get('img_kb', 0)} ai_ms={ai_ms} tts_ms={tts_ms} "
        f"total_ms={total_ms} status={status}",
        flush=True,
    )


def iter_live_khmer_turn_sse_events(req_data: Dict[str, Any]):
    """
    Real-Time SSE generator for Fast-KH `/api/live-khmer-turn` (`stream: true`):
    - Streams Gemini Flash tokens immediately via `streamGenerateContent?alt=sse`
      so frontend triggers Sentence-1 TTS as soon as the first sentence ends!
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
        yield _sse({"type": "heard", "heard_khmer": enforce_pure_khmer(ctx["text_prompt"]) or ctx["text_prompt"]})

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
            payload = _build_khmer_turn_payload(model_name, ctx)
            headers = {"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key}
            ktype = _gkm.get_key_type(api_key) if hasattr(_gkm, "get_key_type") else "AIza"
            t_req = time.monotonic()
            for url in _build_live_rest_urls(model_name, api_key, stream=True):
                if streamed_ok or time.monotonic() >= t_deadline - 1.5:
                    break
                try:
                    rem = max(3.5, min(6.5 if ctx["depth"] == "fast" else 10.0, t_deadline - time.monotonic()))
                    resp = requests.post(url, json=payload, headers=headers, stream=True, timeout=(3.0, rem))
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
                            resp = requests.post(url, json=payload, headers=headers, stream=True, timeout=(3.0, max(3.0, rem - 1.0)))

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
                                heard_raw = re.sub(r"^\s*\[\[HEARD\]\]\s*", "", raw_accum[:m_rep.start()], flags=re.IGNORECASE).strip()
                                if heard_raw.upper() in ("UNCLEAR", "NONE", "EMPTY", '""'):
                                    heard_raw = ""
                                yield _sse({
                                    "type": "heard",
                                    "heard_khmer": unicodedata.normalize("NFC", enforce_pure_khmer(heard_raw) or ctx["text_prompt"]),
                                    "model_used": used_model,
                                })
                                emitted_heard = True
                                cur_reply_raw = raw_accum[m_rep.end():]
                            else:
                                continue
                        else:
                            if ctx["has_audio"]:
                                m_rep = re.search(r"\[\[REPLY\]\]\s*", raw_accum, flags=re.IGNORECASE)
                                cur_reply_raw = raw_accum[m_rep.end():] if m_rep else raw_accum
                            else:
                                cur_reply_raw = raw_accum

                        clean_so_far = unicodedata.normalize("NFC", enforce_pure_khmer(_clean_hd_spoken_reply(cur_reply_raw)))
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
                        heard_kh, reply_kh = _finalize_khmer_turn_texts(
                            raw_accum,
                            has_audio=ctx["has_audio"],
                            text_prompt=ctx["text_prompt"],
                            ordered_keys=ordered_keys,
                        )
                        _log_live_perf(used_model, ktype, ctx, llm_total_ms, 0, total_turn_ms, "sse_ok")
                        yield _sse({
                            "type": "done",
                            "ok": True,
                            "heard_khmer": heard_kh,
                            "reply_khmer": reply_kh,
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
    """
    Fast Multimodal Khmer Voice/Text Turn (`POST /api/live-khmer-turn`):
    - Accepts `text` / `text_prompt`, `audio_base64` + `mime_type`, `image_base64`, `history`, `search`
    - Uses full multimodal Flash (`gemini-3-flash-preview` #1) with `thinkingBudget: 0` (fallback if 400; never on `*-lite`)
    - Google Search disabled by default (`search` / `deep` only)
    - When `skip_tts=True`, returns text immediately (~0.8-1.8s) for async/pipelined `/api/live-tts`!
    """
    import gemini_key_manager as _gkm

    t_start = time.monotonic()
    ctx = _prepare_live_khmer_turn_context(req_data if isinstance(req_data, dict) else {})
    if (not ctx["has_audio"] and not ctx["text_prompt"]) or ctx.get("silent_audio"):
        _log_live_perf("", "", ctx, 0, 0, 0, "silent_skip")
        return 200, {
            "ok": True,
            "heard_khmer": "",
            "reply_khmer": HD_UNCLEAR_REPLY_KH,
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
            payload = _build_khmer_turn_payload(model_name, ctx)
            headers = {"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key}
            ktype = _gkm.get_key_type(api_key) if hasattr(_gkm, "get_key_type") else "AIza"
            for url in _build_live_rest_urls(model_name, api_key, stream=False):
                if raw_out is not None or time.monotonic() >= t_deadline - 1.5:
                    break
                t_req = time.monotonic()
                try:
                    rem = max(3.5, min(8.0 if ctx["depth"] == "fast" else 12.0, t_deadline - time.monotonic()))
                    resp = requests.post(url, json=payload, headers=headers, timeout=(3.5, rem))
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
                        resp = requests.post(url, json=payload, headers=headers, timeout=(3.5, max(3.0, rem - 1.5)))

                    if resp.status_code == 200:
                        data = resp.json() or {}
                        text_parts: List[str] = []
                        for cand in data.get("candidates") or []:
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

    heard_kh, reply_kh = _finalize_khmer_turn_texts(
        raw_out,
        has_audio=ctx["has_audio"],
        text_prompt=ctx["text_prompt"],
        ordered_keys=ordered_keys,
    )
    tts_b64, tts_mime, tts_engine, tts_err = ("", "", "", "")
    tts_ms = 0
    if not ctx["skip_tts"]:
        t_tts = time.monotonic()
        voice_gender = "female" if ctx["voice"] in _HD_FEMALE_VOICES else "male"
        tts_b64, tts_mime, tts_engine, tts_err = _synthesize_hd_tts_safe(reply_kh, voice_gender)
        tts_ms = int(round((time.monotonic() - t_tts) * 1000))

    turn_ms = int(round((time.monotonic() - t_start) * 1000))
    _log_live_perf(used_model, used_ktype, ctx, ai_ms, tts_ms, turn_ms, "ok")

    return 200, {
        "ok": True,
        "heard_khmer": heard_kh,
        "reply_khmer": reply_kh,
        "audio_base64": tts_b64,
        "audio_mime": tts_mime,
        "tts_engine": tts_engine,
        "tts_error": tts_err,
        "sources": grounding_sources[:4],
        "model_used": used_model,
        "turn_ms": turn_ms,
    }


def get_gemini_live_html() -> str:
    """
    Returns the upgraded low-latency dark-mode Google Gemini Live Mini App HTML page (/live).
    Architecture:
    - Dedicated 16kHz AudioWorkletNode Mic Capture (40ms = 640 samples / 1280 bytes PCM) + >32KB backpressure drop
    - Dedicated 24kHz Circular Ring-Buffer AudioWorkletNode Player (70ms pre-buffer, <10ms instant clear)
    - Instant Server & Local RMS VAD Barge-in (>180ms sustained human voice ducking/stop, echo protection)
    - v1beta BidiGenerateContent with Auto-Fallback Chain (gemini-4-live -> 3.8-live -> 3.1-flash-live-preview -> 2.5)
    - Tuned VAD (START/END_SENSITIVITY_HIGH, 100ms prefix, 450ms silence, START_OF_ACTIVITY_INTERRUPTS)
    - Context Window Compression + Session Resumption + Auto-Reconnect + True TTFA Latency Badge
    - Optional 1 FPS Camera streaming (max 512px JPEG quality 0.6, strictly off when disabled)
    """
    sys_prompt_json = json.dumps(LIVE_SYSTEM_INSTRUCTION_KH, ensure_ascii=False)
    default_models_json = json.dumps(LIVE_FALLBACK_MODELS, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="km">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>Gemini Live • សន្ទនាផ្ទាល់</title>
  <script>
    // Lazy token prefetch only when user opens WebSocket Tab 2
    window.__LIVE_TOKEN_PROMISE__ = null;
  </script>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Kantumruy+Pro:wght@400;500;600;700&display=swap" rel="stylesheet">
  <style>
    :root {{
      --bg-dark: #060812;
      --bg-card: rgba(18, 23, 42, 0.78);
      --text-main: #f3f6ff;
      --text-sub: #9aa7c7;
      --accent-blue: #4facfe;
      --accent-cyan: #00f2fe;
      --accent-purple: #a855f7;
      --accent-pink: #ec4899;
      --ok-green: #22c55e;
      --warn-amber: #f59e0b;
      --danger: #ef4444;
    }}
    * {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
      -webkit-tap-highlight-color: transparent;
    }}
    body {{
      font-family: 'Kantumruy Pro', -apple-system, BlinkMacSystemFont, sans-serif;
      background: radial-gradient(circle at 50% 35%, #111833 0%, #060812 72%);
      color: var(--text-main);
      height: var(--tg-viewport-stable-height, 100dvh);
      max-height: var(--tg-viewport-stable-height, 100dvh);
      display: flex;
      flex-direction: column;
      overflow: hidden;
      user-select: none;
    }}
    .top-header {{
      flex-shrink: 0;
      position: relative;
      z-index: 30;
      background: rgba(6, 8, 18, 0.88);
      backdrop-filter: blur(12px);
      border-bottom: 1px solid rgba(255, 255, 255, 0.08);
    }}
    .top-bar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      padding: 8px 10px 6px;
    }}
    .engine-switch {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      background: rgba(255, 255, 255, 0.06);
      border: 1px solid rgba(255, 255, 255, 0.12);
      padding: 3px;
      border-radius: 999px;
      min-width: 0;
    }}
    .engine-pill {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 5px 9px;
      border-radius: 999px;
      border: none;
      background: transparent;
      color: var(--text-sub);
      font-family: inherit;
      font-size: 11px;
      font-weight: 700;
      cursor: pointer;
      white-space: nowrap;
      touch-action: manipulation;
    }}
    .engine-pill.active {{
      background: linear-gradient(135deg, rgba(59, 130, 246, 0.45), rgba(16, 185, 129, 0.35));
      color: #f8fafc;
      box-shadow: 0 2px 10px rgba(56, 189, 248, 0.25);
    }}
    .top-actions {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      flex-shrink: 0;
    }}
    .header-icon-btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 4px;
      min-height: 34px;
      padding: 4px 10px;
      border-radius: 999px;
      border: 1px solid rgba(255, 255, 255, 0.15);
      background: rgba(255, 255, 255, 0.08);
      color: #f3f6ff;
      font-family: inherit;
      font-size: 11.5px;
      font-weight: 600;
      cursor: pointer;
      touch-action: manipulation;
    }}
    .header-icon-btn.close-x {{
      min-width: 34px;
      padding: 4px;
      font-size: 15px;
      background: rgba(239, 68, 68, 0.18);
      border-color: rgba(239, 68, 68, 0.45);
      color: #fecaca;
    }}
    .settings-drawer {{
      display: none;
      flex-direction: column;
      gap: 8px;
      padding: 8px 12px 10px;
      border-top: 1px solid rgba(255, 255, 255, 0.08);
      background: rgba(15, 23, 42, 0.94);
    }}
    .settings-drawer.open {{
      display: flex;
    }}
    .top-selectors {{
      display: flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
      justify-content: center;
    }}
    .brand-badge {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: rgba(255, 255, 255, 0.07);
      border: 1px solid rgba(255, 255, 255, 0.12);
      padding: 7px 13px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 600;
      letter-spacing: 0.2px;
      backdrop-filter: blur(12px);
    }}
    .live-dot {{
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--warn-amber);
      box-shadow: 0 0 10px var(--warn-amber);
      animation: blink 1.6s infinite ease-in-out;
    }}
    .live-dot.connected {{
      background: var(--ok-green);
      box-shadow: 0 0 10px var(--ok-green);
    }}
    .live-dot.disconnected {{
      background: var(--danger);
      box-shadow: 0 0 10px var(--danger);
      animation: none;
    }}
    @keyframes blink {{
      0%, 100% {{ opacity: 1; }}
      50% {{ opacity: 0.35; }}
    }}
    .voice-pill {{
      background: rgba(255, 255, 255, 0.08);
      border: 1px solid rgba(255, 255, 255, 0.14);
      color: var(--text-main);
      padding: 6px 10px;
      border-radius: 999px;
      font-family: inherit;
      font-size: 11.5px;
      font-weight: 600;
      cursor: pointer;
      outline: none;
      max-width: 46vw;
      backdrop-filter: blur(12px);
    }}
    .persona-pill {{
      background: rgba(168, 85, 247, 0.16);
      border: 1px solid rgba(192, 132, 252, 0.38);
      color: #f3e8ff;
      padding: 6px 10px;
      border-radius: 999px;
      font-family: inherit;
      font-size: 11.5px;
      font-weight: 600;
      cursor: pointer;
      outline: none;
      max-width: 52vw;
      backdrop-filter: blur(12px);
    }}
    .voice-pill option, .persona-pill option {{
      background: #0f1428;
      color: #fff;
    }}
    .telemetry-bar {{
      display: flex;
      align-items: center;
      justify-content: center;
      flex-wrap: wrap;
      gap: 8px;
      padding: 0 16px 4px;
      z-index: 10;
    }}
    .latency-badge {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 12px;
      border-radius: 999px;
      background: rgba(16, 185, 129, 0.12);
      border: 1px solid rgba(16, 185, 129, 0.35);
      color: #6ee7b7;
      font-size: 11px;
      font-weight: 600;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      letter-spacing: 0.15px;
    }}
    .latency-badge.warn {{
      background: rgba(245, 158, 11, 0.14);
      border-color: rgba(245, 158, 11, 0.45);
      color: #fcd34d;
    }}
    .latency-badge.slow {{
      background: rgba(239, 68, 68, 0.14);
      border-color: rgba(239, 68, 68, 0.45);
      color: #fca5a5;
    }}
    .model-badge {{
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 4px 10px;
      border-radius: 999px;
      background: rgba(59, 130, 246, 0.14);
      border: 1px solid rgba(96, 165, 250, 0.35);
      color: #93c5fd;
      font-size: 11px;
      font-weight: 600;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}
    .reconnect-pill {{
      display: none;
      align-items: center;
      gap: 5px;
      padding: 4px 11px;
      border-radius: 999px;
      background: rgba(245, 158, 11, 0.2);
      border: 1px solid rgba(251, 191, 36, 0.55);
      color: #fde68a;
      font-family: inherit;
      font-size: 11.5px;
      font-weight: 600;
      cursor: pointer;
    }}
    .reconnect-pill.visible {{
      display: inline-flex;
    }}
    .cam-stream-badge {{
      display: none;
      align-items: center;
      gap: 5px;
      padding: 4px 11px;
      border-radius: 999px;
      background: rgba(14, 165, 233, 0.16);
      border: 1px solid rgba(56, 189, 248, 0.45);
      color: #7dd3fc;
      font-size: 11px;
      font-weight: 600;
    }}
    .cam-stream-badge.visible {{
      display: inline-flex;
    }}
    .cam-stream-badge.streaming {{
      background: rgba(34, 197, 94, 0.16);
      border-color: rgba(74, 222, 128, 0.5);
      color: #86efac;
    }}
    .timer-badge {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 4px 10px;
      border-radius: 999px;
      background: rgba(148, 163, 184, 0.14);
      border: 1px solid rgba(148, 163, 184, 0.35);
      color: #e2e8f0;
      font-size: 11px;
      font-weight: 600;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}
    .soft-reconnect-badge {{
      display: none;
      align-items: center;
      gap: 5px;
      padding: 4px 11px;
      border-radius: 999px;
      background: rgba(99, 102, 241, 0.2);
      border: 1px solid rgba(129, 140, 248, 0.5);
      color: #c7d2fe;
      font-size: 11px;
      font-weight: 600;
    }}
    .soft-reconnect-badge.visible {{
      display: inline-flex;
    }}

    /* Center Scrollable Stage & Animated Glowing Orb */
    .stage {{
      flex: 1;
      min-height: 0;
      overflow-y: auto;
      -webkit-overflow-scrolling: touch;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: flex-start;
      position: relative;
      padding: 12px 14px 12px;
      gap: 10px;
    }}
    .orb-wrapper {{
      position: relative;
      width: 148px;
      height: 156px;
      padding-top: 12px;
      box-sizing: border-box;
      flex-shrink: 0;
      display: flex;
      align-items: center;
      justify-content: center;
      pointer-events: none;
    }}
    .orb-halo, .orb-ring, .orb-core, #camera-canvas {{
      position: absolute;
      border-radius: 50%;
      pointer-events: none;
      transition: transform 0.06s ease-out, background 0.3s ease, box-shadow 0.3s ease;
    }}
    .orb-halo {{
      width: 148px;
      height: 148px;
      background: radial-gradient(circle, rgba(79,172,254,0.28) 0%, rgba(168,85,247,0.08) 60%, transparent 75%);
      filter: blur(14px);
      animation: pulseHalo 3.2s infinite ease-in-out;
    }}
    .orb-ring {{
      width: 118px;
      height: 118px;
      background: conic-gradient(from 0deg, #4facfe, #00f2fe, #a855f7, #ec4899, #4facfe);
      filter: blur(10px);
      opacity: 0.72;
      animation: spinOrb 8s linear infinite;
    }}
    .orb-core {{
      width: 96px;
      height: 96px;
      background: radial-gradient(circle at 35% 30%, #7dd3fc 0%, #3b82f6 42%, #6d28d9 85%, #1e1b4b 100%);
      box-shadow:
        0 0 28px rgba(59, 130, 246, 0.65),
        inset 0 0 20px rgba(255, 255, 255, 0.35);
    }}
    body.state-speaking .orb-core {{
      background: radial-gradient(circle at 35% 30%, #f9a8d4 0%, #c084fc 42%, #7e22ce 85%, #2e1065 100%);
      box-shadow:
        0 0 52px rgba(192, 132, 252, 0.85),
        inset 0 0 32px rgba(255, 255, 255, 0.45);
    }}
    body.state-muted .orb-core {{
      background: radial-gradient(circle at 35% 30%, #64748b 0%, #334155 55%, #0f172a 100%);
      box-shadow: 0 0 20px rgba(100, 116, 139, 0.35);
    }}
    @keyframes spinOrb {{
      0% {{ transform: rotate(0deg); }}
      100% {{ transform: rotate(360deg); }}
    }}
    @keyframes pulseHalo {{
      0%, 100% {{ transform: scale(0.95); opacity: 0.75; }}
      50% {{ transform: scale(1.08); opacity: 1; }}
    }}

    /* Centered Mobile Live Camera Preview (replaces Orb when open) */
    .camera-box {{
      position: relative;
      width: 100%;
      max-width: 320px;
      height: 210px;
      border-radius: 16px;
      overflow: hidden;
      background: #000;
      border: 1.5px solid rgba(56, 189, 248, 0.55);
      box-shadow: 0 10px 28px rgba(0, 0, 0, 0.65);
      display: none;
      margin: 2px auto 0;
      flex-shrink: 0;
      z-index: 20;
    }}
    .camera-box.active {{
      display: block;
    }}
    .camera-box video {{
      width: 100%;
      height: 100%;
      display: block;
      object-fit: cover;
      background: #000;
    }}
    .camera-box video.mirrored {{
      transform: scaleX(-1);
    }}
    .camera-box video.fit-contain {{
      object-fit: contain;
    }}
    .cam-device-select {{
      position: absolute;
      bottom: 8px;
      right: 8px;
      max-width: 145px;
      height: 24px;
      border-radius: 999px;
      border: 1px solid rgba(255, 255, 255, 0.28);
      background: rgba(15, 23, 42, 0.84);
      color: #e2e8f0;
      font-family: inherit;
      font-size: 10px;
      padding: 0 8px;
      z-index: 26;
      display: none;
    }}
    .cam-fit-btn {{
      position: absolute;
      top: 8px;
      left: 8px;
      padding: 4px 8px;
      height: 26px;
      border-radius: 999px;
      border: 1px solid rgba(255, 255, 255, 0.28);
      background: rgba(15, 23, 42, 0.78);
      color: #e2e8f0;
      font-family: inherit;
      font-size: 10px;
      font-weight: 700;
      cursor: pointer;
      z-index: 25;
      backdrop-filter: blur(8px);
    }}
    .cam-switch-btn {{
      position: absolute;
      top: 8px;
      right: 8px;
      padding: 5px 10px;
      height: 30px;
      border-radius: 999px;
      border: 1px solid rgba(255, 255, 255, 0.32);
      background: rgba(15, 23, 42, 0.78);
      color: #fff;
      font-family: inherit;
      font-size: 11px;
      font-weight: 700;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 4px;
      cursor: pointer;
      touch-action: manipulation;
      z-index: 25;
      backdrop-filter: blur(8px);
    }}
    .cam-switch-btn:active {{
      transform: scale(0.92);
    }}
    .cam-tag {{
      position: absolute;
      bottom: 8px;
      left: 8px;
      right: 8px;
      text-align: center;
      font-size: 10.5px;
      font-weight: 600;
      background: rgba(6, 12, 24, 0.8);
      color: #86efac;
      padding: 4px 8px;
      border-radius: 999px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      pointer-events: none;
    }}

    /* Status Area */
    .status-area {{
      margin-top: 4px;
      text-align: center;
      width: 100%;
      max-width: 96%;
    }}
    .status-title {{
      font-size: 18px;
      font-weight: 700;
      letter-spacing: 0.2px;
      margin-bottom: 4px;
      background: linear-gradient(90deg, #e0f2fe, #c4b5fd, #fbcfe8);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }}
    .status-sub {{
      font-size: 12.5px;
      color: var(--text-sub);
      line-height: 1.45;
      min-height: 20px;
    }}

    /* Permission / Error Alert Banner */
    .alert-box {{
      display: none;
      margin: 8px 18px 0;
      padding: 10px 14px;
      border-radius: 14px;
      background: rgba(239, 68, 68, 0.16);
      border: 1px solid rgba(239, 68, 68, 0.45);
      color: #fecaca;
      font-size: 12.5px;
      line-height: 1.5;
      text-align: center;
    }}
    .alert-box.visible {{
      display: block;
    }}
    .alert-fallback-btn {{
      display: inline-block;
      margin-top: 8px;
      padding: 8px 14px;
      border-radius: 999px;
      border: 1px solid rgba(52, 211, 153, 0.7);
      background: linear-gradient(135deg, rgba(16, 185, 129, 0.35), rgba(14, 165, 233, 0.35));
      color: #ecfdf5;
      font-family: inherit;
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
    }}

    /* Live Mic Meter & Compact Subtitles Card */
    .mic-meter-wrap {{
      margin: 6px auto 0;
      width: 180px;
      height: 5px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.10);
      overflow: hidden;
    }}
    .mic-level-fill {{
      width: 0%;
      height: 100%;
      border-radius: 999px;
      background: rgba(148, 163, 184, 0.55);
      transition: width 0.08s linear, background 0.12s ease;
    }}
    .mic-level-fill.gate-open {{
      background: linear-gradient(90deg, #22c55e, #4ade80);
      box-shadow: 0 0 8px rgba(34, 197, 94, 0.72);
    }}
    .mic-level-fill.gate-zero {{
      background: linear-gradient(90deg, rgba(148, 163, 184, 0.72), rgba(125, 211, 252, 0.82));
      box-shadow: none;
    }}
    .ws-talk-mode-row {{
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      margin: 6px auto 2px;
    }}
    .mic-silent-hint {{
      display: none;
      margin-top: 4px;
      font-size: 11px;
      color: #fde68a;
    }}
    .mic-silent-hint.visible {{
      display: block;
    }}
    .subtitles-card {{
      width: 100%;
      margin: 2px 0 4px;
      padding: 8px 12px;
      border-radius: 12px;
      background: rgba(15, 23, 42, 0.78);
      border: 1px solid rgba(56, 189, 248, 0.25);
      backdrop-filter: blur(8px);
      z-index: 9;
    }}
    .subtitles-card.expanded {{
      position: fixed;
      inset: 10px;
      z-index: 10000;
      display: flex;
      flex-direction: column;
      margin: 0;
      padding: 14px;
      background: rgba(8, 12, 26, 0.98);
      border: 1px solid rgba(96, 165, 250, 0.5);
    }}
    .subtitles-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      font-size: 10.5px;
      color: #7dd3fc;
      margin-bottom: 5px;
    }}
    .sub-head-actions {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }}
    .sub-toggle-btn {{
      background: rgba(255, 255, 255, 0.09);
      border: 1px solid rgba(255, 255, 255, 0.16);
      color: #e2e8f0;
      border-radius: 999px;
      padding: 2px 8px;
      font-size: 10px;
      font-family: inherit;
      cursor: pointer;
      touch-action: manipulation;
    }}
    .subtitles-body {{
      display: flex;
      flex-direction: column;
      gap: 6px;
      font-size: 12.5px;
      line-height: 1.55;
      max-height: 220px;
      overflow-y: auto;
      -webkit-overflow-scrolling: touch;
      user-select: text;
    }}
    .subtitles-card.expanded .subtitles-body {{
      flex: 1;
      max-height: none;
      font-size: 14px;
    }}
    .subtitles-body.hidden {{
      display: none;
    }}
    .sub-line {{
      color: #e2e8f0;
      white-space: pre-wrap;
      word-break: break-word;
    }}
    .sub-line.ai {{
      color: #ddd6fe;
    }}
    .sub-sources {{
      font-size: 10.5px;
      color: #86efac;
      margin-top: 2px;
    }}
    .quick-text-bar {{
      width: 100%;
      display: flex;
      align-items: center;
      gap: 6px;
    }}
    .quick-text-input {{
      flex: 1;
      min-width: 0;
      background: rgba(15, 23, 42, 0.78);
      border: 1px solid rgba(255, 255, 255, 0.16);
      border-radius: 999px;
      padding: 7px 12px;
      color: #f8fafc;
      font-family: inherit;
      font-size: 12px;
      outline: none;
    }}
    .quick-text-send {{
      flex-shrink: 0;
      border-radius: 999px;
      border: 1px solid rgba(56, 189, 248, 0.5);
      background: rgba(37, 99, 235, 0.35);
      color: #e0f2fe;
      padding: 7px 12px;
      font-family: inherit;
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
      touch-action: manipulation;
    }}
    .drawer-toggle-row {{
      display: flex;
      align-items: center;
      justify-content: center;
      flex-wrap: wrap;
      gap: 10px;
      font-size: 11.5px;
      color: #cbd5e1;
    }}
    .hd-talk-btn {{
      min-height: 52px;
      min-width: 128px;
      padding: 0 14px;
      border-radius: 999px;
      border: 1.5px solid rgba(56, 189, 248, 0.65);
      background: linear-gradient(135deg, #0284c7, #2563eb);
      color: #fff;
      font-family: inherit;
      font-size: 13px;
      font-weight: 700;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      cursor: pointer;
      touch-action: manipulation;
      box-shadow: 0 6px 20px rgba(37, 99, 235, 0.48);
    }}

    /* Audio Listening Mode & Manual Interrupt Row */
    .mode-bar {{
      display: flex;
      align-items: center;
      justify-content: center;
      flex-wrap: wrap;
      gap: 8px;
      margin: 0 14px 6px;
      z-index: 10;
    }}
    .mode-pill {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 6px 11px;
      border-radius: 999px;
      border: 1px solid rgba(255, 255, 255, 0.14);
      background: rgba(255, 255, 255, 0.06);
      color: var(--text-sub);
      font-family: inherit;
      font-size: 11.5px;
      font-weight: 600;
      cursor: pointer;
      transition: all 0.16s ease;
      backdrop-filter: blur(10px);
    }}
    .mode-pill.active {{
      background: rgba(59, 130, 246, 0.25);
      border-color: #60a5fa;
      color: #e0f2fe;
      box-shadow: 0 0 12px rgba(59, 130, 246, 0.35);
    }}
    .interrupt-btn {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 6px 13px;
      border-radius: 999px;
      border: 1px solid rgba(245, 158, 11, 0.45);
      background: rgba(245, 158, 11, 0.16);
      color: #fde68a;
      font-family: inherit;
      font-size: 11.5px;
      font-weight: 700;
      cursor: pointer;
      opacity: 0.5;
      transition: all 0.15s ease;
    }}
    .interrupt-btn.speaking {{
      opacity: 1;
      background: rgba(245, 158, 11, 0.32);
      border-color: #fbbf24;
      box-shadow: 0 0 14px rgba(245, 158, 11, 0.45);
    }}
    .interrupt-btn:active {{
      transform: scale(0.94);
    }}
    .mic-diag-line {{
      margin: 4px 16px 2px;
      padding: 5px 10px;
      border-radius: 10px;
      background: rgba(15, 23, 42, 0.72);
      border: 1px solid rgba(148, 163, 184, 0.22);
      color: #93c5fd;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 10.5px;
      text-align: center;
      word-break: break-word;
    }}

    /* Volume Boost Control Bar (100% - 300%) */
    .volume-bar {{
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 10px;
      margin: 0 18px 2px;
      padding: 7px 14px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.06);
      border: 1px solid rgba(255, 255, 255, 0.12);
      backdrop-filter: blur(12px);
      z-index: 10;
    }}
    .volume-label {{
      font-size: 12px;
      font-weight: 600;
      color: var(--text-main);
      white-space: nowrap;
    }}
    .volume-slider {{
      flex: 1;
      max-width: 190px;
      accent-color: var(--accent-blue);
      cursor: pointer;
      height: 6px;
    }}
    .volume-value {{
      min-width: 44px;
      text-align: right;
      font-size: 12px;
      font-weight: 700;
      color: #7dd3fc;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}

    /* Bottom Call Controls (Always Fixed Above Mobile Navigation & Safe Area) */
    .bottom-controls {{
      flex-shrink: 0;
      position: relative;
      z-index: 9999;
      padding: 8px 12px calc(12px + env(safe-area-inset-bottom));
      background: linear-gradient(180deg, rgba(6, 8, 18, 0.12) 0%, rgba(6, 8, 18, 0.98) 28%);
      border-top: 1px solid rgba(255, 255, 255, 0.08);
      pointer-events: auto;
    }}
    .controls-dock {{
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      flex-wrap: wrap;
      pointer-events: auto;
    }}
    .hd-talk-btn {{
      min-height: 56px;
      min-width: 156px;
      padding: 0 20px;
      border-radius: 999px;
      border: 1.5px solid rgba(56, 189, 248, 0.65);
      background: linear-gradient(135deg, #0284c7, #2563eb);
      color: #fff;
      font-family: inherit;
      font-size: 14px;
      font-weight: 700;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      cursor: pointer;
      touch-action: manipulation;
      box-shadow: 0 6px 20px rgba(37, 99, 235, 0.48);
    }}
    .hd-talk-btn.recording {{
      background: linear-gradient(135deg, #f59e0b, #ea580c);
      border-color: #fde68a;
      box-shadow: 0 0 22px rgba(245, 158, 11, 0.6);
    }}
    .hd-talk-btn.thinking {{
      opacity: 0.72;
      background: linear-gradient(135deg, #475569, #334155);
      border-color: rgba(148, 163, 184, 0.45);
    }}
    .ended-btn {{
      min-height: 50px;
      padding: 0 18px;
      border-radius: 999px;
      border: 1px solid rgba(255, 255, 255, 0.2);
      background: rgba(34, 197, 94, 0.24);
      color: #ecfdf5;
      font-family: inherit;
      font-size: 13px;
      font-weight: 700;
      cursor: pointer;
      touch-action: manipulation;
    }}
    .ended-btn.close {{
      background: rgba(239, 68, 68, 0.24);
      border-color: rgba(239, 68, 68, 0.55);
      color: #fee2e2;
    }}
    .ctrl-btn {{
      min-width: 48px;
      min-height: 48px;
      width: 48px;
      height: 48px;
      border-radius: 50%;
      border: 1px solid rgba(255, 255, 255, 0.15);
      background: rgba(255, 255, 255, 0.08);
      color: #fff;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      font-size: 19px;
      cursor: pointer;
      touch-action: manipulation;
      transition: transform 0.15s ease, background 0.2s ease, border-color 0.2s ease;
      backdrop-filter: blur(12px);
    }}
    .ctrl-btn:active {{
      transform: scale(0.92);
    }}
    .ctrl-btn.active-toggle {{
      background: rgba(59, 130, 246, 0.28);
      border-color: #60a5fa;
      box-shadow: 0 0 18px rgba(59, 130, 246, 0.4);
    }}
    .ctrl-btn.muted {{
      background: rgba(245, 158, 11, 0.25);
      border-color: #fbbf24;
    }}
    .ctrl-btn.end-call {{
      min-width: 56px;
      min-height: 56px;
      width: 56px;
      height: 56px;
      background: linear-gradient(135deg, #ef4444, #dc2626);
      border-color: rgba(255, 255, 255, 0.28);
      box-shadow: 0 6px 22px rgba(239, 68, 68, 0.58);
      pointer-events: auto;
      position: relative;
      z-index: 9999;
    }}
    .ctrl-label {{
      font-size: 10px;
      color: var(--text-sub);
      margin-top: 4px;
      text-align: center;
    }}
    .ctrl-col {{
      display: flex;
      flex-direction: column;
      align-items: center;
    }}
  </style>
</head>
<body>
  <!-- Tier 1: Compact Top Header + Collapsible Settings Drawer -->
  <div class="top-header">
    <div class="top-bar">
      <div class="engine-switch" role="tablist" aria-label="របៀបសន្ទនា">
        <button type="button" id="btn-engine-hd" class="engine-pill active" title="ស្ដាប់ខ្មែរច្បាស់ និងអានលេខខ្មែរត្រឹមត្រូវ ១០០%">🎯 ខ្មែរច្បាស់ (ណែនាំ)</button>
        <button type="button" id="btn-engine-ws" class="engine-pill" title="សន្ទនាផ្ទាល់ WebSocket (Beta)">⚡ Live WS (Beta)</button>
      </div>
      <div class="top-actions">
        <span class="live-dot" id="conn-dot" title="ស្ថានភាពតភ្ជាប់"></span>
        <button type="button" id="btn-toggle-settings" class="header-icon-btn" title="ការកំណត់">⚙️ ការកំណត់</button>
        <button type="button" id="btn-top-close" class="header-icon-btn close-x" title="បិទផ្ទាំង">✕</button>
      </div>
    </div>

    <div class="settings-drawer" id="settings-drawer">
      <div class="top-selectors">
        <select id="persona-select" class="persona-pill" title="🎭 ជ្រើសរើសតួនាទីសន្ទនា" aria-label="🎭 តួនាទី">
          <option value="auto">🎭 ✨ ដៃគូឆ្លាតវៃ (គ្រប់តួនាទី)</option>
          <option value="lover">🎭 ❤️ សង្សារ</option>
          <option value="family">🎭 🏡 គ្រួសារ (ឪពុកម្ដាយ/បងប្អូន)</option>
          <option value="friend">🎭 🤝 មិត្តជិតស្និទ្ធ</option>
          <option value="teacher">🎭 👨‍🏫 គ្រូបង្រៀន &amp; ទីប្រឹក្សា</option>
          <option value="doctor">🎭 🩺 គ្រូពេទ្យពិគ្រោះសុខភាព</option>
          <option value="fortune">🎭 🔮 គ្រូទស្សន៍ទាយ</option>
        </select>
        <select id="voice-select" class="voice-pill" title="ប្ដូរសំឡេង AI" aria-label="ប្ដូរសំឡេង AI">
          <option value="Aoede">👩 សំឡេងស្រី (Aoede)</option>
          <option value="Kore">👩 សំឡេងស្រី (Kore)</option>
          <option value="Puck">👨 សំឡេងប្រុស (Puck)</option>
          <option value="Charon">👨 សំឡេងប្រុស (Charon)</option>
          <option value="Fenrir">👨 សំឡេងប្រុស (Fenrir)</option>
        </select>
        <select id="depth-select" class="persona-pill" title="កម្រិតចម្លើយ" aria-label="កម្រិតចម្លើយ">
          <option value="fast" selected>⚡ លឿន &amp; ច្បាស់ (២វិនាទី)</option>
          <option value="deep">🧠 ស៊ីជម្រៅ (៣–៥ ប្រយោគ)</option>
          <option value="short">✨ ឆ្លើយខ្លីសង្ខេប</option>
        </select>
        <select id="mic-device-select" class="persona-pill" title="🎙️ ជ្រើសមីក្រូហ្វូន (Mic Device)" aria-label="🎙️ ជ្រើសមីក្រូហ្វូន">
          <option value="">🎙️ មីក្រូហ្វូនលំនាំដើម (Default)</option>
        </select>
        <select id="noise-gate-select" class="persona-pill" title="🫧 កម្រិត Noise Gate" aria-label="កម្រិត Noise Gate">
          <option value="off" selected>🟢 Noise Gate: បិទ (Direct Clean)</option>
          <option value="gentle">🫧 Noise Gate: ស្រាល</option>
          <option value="strong">🔇 Noise Gate: ខ្លាំង (កន្លែងអ៊ូអរ)</option>
        </select>
      </div>
      <div class="volume-bar" aria-label="កម្រិតស្រូបមីក្រូហ្វូន">
        <span class="volume-label">🎚️ ស្រូបមីក្រូ</span>
        <input id="mic-gain-slider" class="volume-slider" type="range" min="0.8" max="3.0" step="0.1" value="1.0" />
        <span id="mic-gain-value" class="volume-value">1.0x</span>
      </div>
      <div class="drawer-toggle-row" style="gap:10px;flex-wrap:wrap;justify-content:center;">
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
          <input type="checkbox" id="chk-noise-suppression" checked />
          <span>🔇 Noise Suppression</span>
        </label>
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
          <input type="checkbox" id="chk-auto-listen" checked />
          <span>🔄 សន្ទនាបន្តស្វ័យប្រវត្តិ (Auto-Listen)</span>
        </label>
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
          <input type="checkbox" id="chk-web-search" />
          <span>🔎 Google Search (បិទលំនាំដើម)</span>
        </label>
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
          <input type="checkbox" id="chk-headphones-mode" />
          <span>🎧 កាស (Headphones)</span>
        </label>
      </div>
      <div class="volume-bar" aria-label="កម្រិតសំឡេងបំពង">
        <span class="volume-label">🔊 កម្រិតសំឡេង</span>
        <input id="volume-slider" class="volume-slider" type="range" min="100" max="200" step="10" value="100" />
        <span id="volume-value" class="volume-value">100%</span>
      </div>
      <div style="display:flex;justify-content:center;gap:6px;flex-wrap:wrap;margin:4px 14px 2px;">
        <button type="button" id="btn-mic-loopback-test" class="mode-pill" title="ថតសំឡេង 2 វិនាទីឆ្លងកាត់ PCM16 រួចចាក់ស្ដាប់ខ្លួនឯងវិញ">🔊 តេស្តសំឡេងមីក្រូ (2 វិនាទី)</button>
        <button type="button" id="btn-recalibrate-noise" class="mode-pill" title="វាស់កម្រិតសំឡេងស្ងាត់ក្នុងបន្ទប់ឡើងវិញក្នុង 0.5 វិនាទី">🔇 តម្រូវសំឡេងបន្ទប់</button>
      </div>
      <div id="mic-diag-line" class="mic-diag-line">v13.0 | Mode: FastKH | Input: MediaRec | Model: gemini-3-flash-preview | Think0: ON | STT/Up: 0ms | LLM1: ---ms | TTS1: ---ms | Total: ---ms</div>
    </div>

    <div class="telemetry-bar">
      <div class="model-badge" id="model-badge">🎯 v13.0 PureKhmer-Num</div>
      <button type="button" id="depth-pill" class="mode-pill active" style="padding:3px 9px;font-size:10.5px;" title="ប្ដូរកម្រិតវិភាគ">⚡ លឿន &amp; ច្បាស់</button>
      <button type="button" id="btn-hd-autolisten-pill" class="mode-pill active" style="display:inline-flex;padding:3px 9px;font-size:10.5px;" title="បើក/បិទការស្ដាប់បន្តស្វ័យប្រវត្តិ">🔄 ស្ដាប់បន្តស្វ័យប្រវត្តិ</button>
      <div class="timer-badge" id="session-timer-badge">⏱ 00:00:00</div>
      <div class="latency-badge" id="latency-badge">⚡ Total: --- ms</div>
      <div class="cam-stream-badge" id="cam-stream-badge">🟢 AI កំពុងមើលឃើញកាមេរ៉ា</div>
      <button class="reconnect-pill" id="btn-reconnect" type="button">🔄 ភ្ជាប់ឡើងវិញ</button>
    </div>
  </div>

  <!-- Tier 2: Scrollable Middle Stage -->
  <div class="stage" id="stage-scroll">
    <div id="perm-alert" class="alert-box"></div>

    <div id="camera-box" class="camera-box">
      <video id="liveCameraVideo" autoplay playsinline webkit-playsinline muted></video>
      <button type="button" id="btn-cam-fit" class="cam-fit-btn" title="ប្ដូរទម្រង់បង្ហាញរូប (Cover/Contain)">⤢ ពេញ</button>
      <button type="button" id="btn-switch-cam" class="cam-switch-btn" title="ប្ដូរកាមេរ៉ា (មុខ/ក្រោយ)">🔄 ប្ដូរកាមេរ៉ា (មុខ/ក្រោយ)</button>
      <select id="cam-device-select" class="cam-device-select" title="ជ្រើសរើស Webcam"></select>
      <div class="cam-tag" id="cam-tag">🟢 AI កំពុងមើលឃើញកាមេរ៉ា</div>
    </div>
    <input type="file" id="cam-file-fallback" accept="image/*" capture="environment" style="display:none;" />
    <canvas id="camera-canvas" width="1280" height="720" style="display:none;"></canvas>

    <div class="orb-wrapper" id="live-orb">
      <div class="orb-halo" id="orb-halo"></div>
      <div class="orb-ring" id="orb-ring"></div>
      <div class="orb-core" id="orb-core"></div>
    </div>

    <div class="status-area">
      <div class="status-title" id="status-text">🎯 ខ្មែរច្បាស់ (v13.0 PureKhmer-Num)</div>
      <div class="status-sub" id="status-sub">ចុច «🎙️ ចុចនិយាយ» ដើម្បីចាប់ផ្ដើម — រួចសន្ទនាបន្តស្វ័យប្រវត្តិ (Hands-Free)...</div>
      <div class="ws-talk-mode-row" id="ws-talk-mode-bar" style="display:none;" aria-label="របៀបនិយាយ Live">
        <button type="button" id="btn-ws-handsfree" class="mode-pill active" title="និយាយដោយសេរី + 85Hz HPF &amp; 3-Level Noise Gate">🟢 និយាយផ្ទាល់</button>
        <button type="button" id="btn-ws-ptt" class="mode-pill" title="ចុច/សង្កត់និយាយ (Zero-Flush PTT ឆ្លើយតប < 1.2s)">🎙️ ចុចនិយាយ</button>
      </div>
      <div id="live-ws-khmer-notice" style="display:none;margin-top:6px;padding:6px 10px;border-radius:10px;border:1px solid rgba(56,189,248,0.4);background:rgba(2,132,199,0.16);color:#bae6fd;font-size:11px;line-height:1.45;text-align:center;">
        💡 សម្រាប់ការអានពាក្យ និងលេខខ្មែរត្រឹមត្រូវ ១០០% សូមប្រើ Tab <button type="button" id="btn-ws-notice-switch-hd" style="border:none;background:rgba(56,189,248,0.28);color:#fff;border-radius:999px;padding:2px 8px;font:inherit;font-weight:700;cursor:pointer;">🎯 ខ្មែរច្បាស់</button>
      </div>
      <div class="mic-meter-wrap" title="កម្រិតសំឡេងមីក្រូហ្វូនផ្ទាល់">
        <div class="mic-level-fill gate-zero" id="mic-level-fill"></div>
      </div>
      <div class="mic-silent-hint" id="mic-silent-hint">⚠️ មីក្រូហ្វូនស្ងាត់ — ចុច «⚙️ ការកំណត់» ជ្រើសមីក្រូផ្សេង ឬពិនិត្យ Mute</div>
    </div>

    <div class="subtitles-card" id="subtitles-card">
      <div class="subtitles-head">
        <span>💬 អក្សររត់ការសន្ទនាពេញលេញ (Subtitles)</span>
        <div class="sub-head-actions">
          <button type="button" id="btn-expand-subtitles" class="sub-toggle-btn">⤢ ពង្រីកអានពេញ</button>
          <button type="button" id="btn-toggle-subtitles" class="sub-toggle-btn">បិទ</button>
        </div>
      </div>
      <div class="subtitles-body" id="subtitles-body">
        <div class="sub-line" id="sub-user" style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;"><span id="sub-user-text">🎤 អ្នកសួរ៖ ...</span><button type="button" id="btn-edit-heard" class="sub-toggle-btn" style="display:none;">✏️ កែពាក្យ</button></div>
        <div class="sub-line ai" id="sub-ai">🤖 ចម្លើយ៖ ...</div>
        <div class="sub-sources" id="sub-sources"></div>
        <button type="button" id="btn-switch-hd-hint" style="display:none;margin-top:6px;padding:6px 10px;border-radius:10px;border:1px solid rgba(56,189,248,0.5);background:rgba(2,132,199,0.22);color:#e0f2fe;font-family:inherit;font-size:11.5px;font-weight:700;cursor:pointer;width:100%;">🎯 ប្ដូរទៅ «ស្ដាប់ខ្មែរច្បាស់» សម្រាប់ភាសាខ្មែរត្រឹមត្រូវជាង</button>
      </div>
    </div>
    <div id="fastkh-diag-line" class="mic-diag-line" style="width:100%;margin:0;">v13.0 | Mode: FastKH | Input: MediaRec | Model: gemini-3-flash-preview | Think0: ON | STT/Up: 0ms | LLM1: ---ms | TTS1: ---ms | Total: ---ms</div>

    <div class="quick-text-bar" id="hd-quick-text-bar">
      <input type="text" id="hd-text-input" class="quick-text-input" placeholder="✍️ ឬវាយសំណួរទីនេះបើនៅកន្លែងអ៊ូអរ..." />
      <button type="button" id="btn-hd-send-text" class="quick-text-send">ផ្ញើ</button>
    </div>
  </div>

  <!-- Tier 3: Sticky Safe-Area Bottom Call Controls (Always Clickable z-index: 9999) -->
  <div class="bottom-controls" id="bottom-controls">
    <!-- Active Fast-KH Mode Controls (Default v11.0 Fast-KH) -->
    <div class="controls-dock" id="hd-controls-row" style="gap:8px;display:flex;">
      <div class="ctrl-col">
        <button type="button" class="ctrl-btn" id="btn-hd-camera" title="បើក/បិទកាមេរ៉ា">📷</button>
        <span class="ctrl-label" id="lbl-hd-camera">កាមេរ៉ា</span>
      </div>
      <div class="ctrl-col">
        <button type="button" class="hd-talk-btn" id="btn-hd-talk" title="ចុចដើម្បីនិយាយ ឬផ្ញើសំណួរ">🎙️ ចុចនិយាយ</button>
      </div>
      <div class="ctrl-col">
        <button type="button" class="ctrl-btn" id="btn-hd-stop-audio" title="ផ្អាកសំឡេង AI">🔇</button>
        <span class="ctrl-label">ផ្អាកសំឡេង</span>
      </div>
      <div class="ctrl-col">
        <button type="button" class="ctrl-btn end-call" id="btn-end" title="បិទខល">📞</button>
        <span class="ctrl-label">បិទខល</span>
      </div>
    </div>

      <div class="controls-dock" id="ws-controls-row" style="display:none;">
      <div class="ctrl-col">
        <button type="button" class="ctrl-btn" id="btn-mute" title="បិទ/បើកមីក្រូហ្វូន">🎙️</button>
        <span class="ctrl-label" id="lbl-mute">មីក្រូ</span>
      </div>
      <div class="ctrl-col">
        <button type="button" class="ctrl-btn" id="btn-camera" title="បើកកាមេរ៉ាបង្ហាញផ្ទាល់">📷</button>
        <span class="ctrl-label" id="lbl-camera">កាមេរ៉ា</span>
      </div>
      <div class="ctrl-col" id="ws-ptt-col" style="display:none;">
        <button type="button" id="btn-ws-ptt-hold" class="hd-talk-btn" style="min-height:52px;min-width:152px;padding:0 18px;font-size:13.5px;margin:0 auto;" title="ចុច ឬសង្កត់ដើម្បីនិយាយ">🎙️ ចុចនិយាយ</button>
      </div>
      <div class="ctrl-col">
        <button type="button" id="btn-interrupt" class="interrupt-btn" title="ផ្ដាច់សំឡេង AI ភ្លាមៗ">✋ កាត់</button>
      </div>
      <div class="ctrl-col" style="display:none;">
        <button type="button" class="ctrl-btn" id="btn-voice" title="ប្ដូរសំឡេង AI">🗣️</button>
      </div>
      <div class="ctrl-col">
        <button type="button" class="ctrl-btn" id="btn-reconnect-dock" title="ភ្ជាប់ឡើងវិញ">🔄</button>
        <span class="ctrl-label">ថ្មី</span>
      </div>
      <div class="ctrl-col">
        <button type="button" class="ctrl-btn end-call" id="btn-end-ws" title="បិទខល">📞</button>
        <span class="ctrl-label">បិទខល</span>
      </div>
    </div>

    <!-- Ended Call State Recovery Row -->
    <div class="controls-dock" id="ended-controls-row" style="display:none;">
      <button type="button" id="btn-reopen-call" class="ended-btn">📞 តេម្ដងទៀត</button>
      <button type="button" id="btn-close-webapp" class="ended-btn close">✕ បិទផ្ទាំង</button>
    </div>
  </div>

  <script>
    (function() {{
      const tg = (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : null;
      function syncTgViewportHeight() {{
        try {{
          if (tg && tg.viewportStableHeight) {{
            document.documentElement.style.setProperty('--tg-viewport-stable-height', tg.viewportStableHeight + 'px');
          }} else if (window.innerHeight) {{
            document.documentElement.style.setProperty('--tg-viewport-stable-height', window.innerHeight + 'px');
          }}
        }} catch (e) {{}}
      }}
      try {{
        if (tg) {{
          tg.ready();
          tg.expand();
          syncTgViewportHeight();
          if (typeof tg.onEvent === 'function') {{
            tg.onEvent('viewportChanged', syncTgViewportHeight);
          }}
        }} else {{
          syncTgViewportHeight();
        }}
        window.addEventListener('resize', syncTgViewportHeight);
      }} catch (e) {{}}

      const SYSTEM_INSTRUCTION = {sys_prompt_json};
      const DEFAULT_MODEL_CHAIN = {default_models_json};
      const PRIMARY_LIVE_MODEL = (DEFAULT_MODEL_CHAIN && DEFAULT_MODEL_CHAIN[0]) || 'gemini-2.5-flash-native-audio-preview-12-2025';
      const PERSONA_STORAGE_KEY = 'gemini_live_persona_id';
      const FEMALE_VOICES = {{ Aoede: true, Kore: true, Leda: true, Callirrhoe: true, Autonoe: true, Despina: true, Erinome: true, Gacrux: true, Laomedeia: true, Pulcherrima: true, Sulafat: true, Vindemiatrix: true, Zephyr: true }};
      const MALE_VOICES = {{ Puck: true, Charon: true, Fenrir: true, Orus: true, Achird: true, Algenib: true, Algieba: true, Alnilam: true, Enceladus: true, Iapetus: true, Rasalgethi: true, Sadachbia: true, Sadaltager: true, Schedar: true, Umbriel: true, Zubenelgenubi: true }};
      const PERSONA_LABELS = {{
        auto: '✨ ដៃគូឆ្លាតវៃ (គ្រប់តួនាទី)',
        lover: '❤️ សង្សារ',
        family: '🏡 គ្រួសារ (ឪពុកម្ដាយ/បងប្អូន)',
        friend: '🤝 មិត្តជិតស្និទ្ធ',
        teacher: '👨‍🏫 គ្រូបង្រៀន & ទីប្រឹក្សា',
        doctor: '🩺 គ្រូពេទ្យពិគ្រោះសុខភាព',
        fortune: '🔮 គ្រូទស្សន៍ទាយ'
      }};

      function getVoiceGender(voiceName) {{
        const v = String(voiceName || 'Aoede').trim();
        if (FEMALE_VOICES[v]) return 'female';
        if (MALE_VOICES[v]) return 'male';
        return 'female';
      }}

      // Strict On-Topic Pure-Khmer System Instruction (< 100 words, Zero Thai/Lao/Malay/Indonesian)
      function buildSystemInstruction(personaId, voiceName) {{
        const pid = PERSONA_LABELS[personaId] ? personaId : 'auto';
        const isFemale = (getVoiceGender(voiceName) === 'female');
        const baseRule = 'និយាយតែភាសាខ្មែរកម្ពុជាសុទ្ធ។ ហាមលាយពាក្យថៃ/ម៉ាឡេ/បរទេស។ អាន និងសរសេរចំនួនធំៗជាពាក្យខ្មែរ។ ឆ្លើយចំសំណួរឱ្យខ្លីច្បាស់ ១–២ ប្រយោគភ្លាមៗ (លើកលែងតែអ្នកប្រើសុំលម្អិត)។';
        const depthMode = (typeof depthSelect !== 'undefined' && depthSelect) ? depthSelect.value : 'fast';
        const depthHint = (depthMode === 'short')
          ? 'ឆ្លើយ ១ ប្រយោគខ្លី។'
          : (depthMode === 'deep' ? 'ឆ្លើយ ៣–៥ ប្រយោគច្បាស់លាស់។' : '');
        let roleHint = '';
        if (pid === 'lover') roleHint = isFemale ? 'តួនាទីសង្សារ (អូន/បង)។' : 'តួនាទីសង្សារ (បង/អូន)។';
        else if (pid === 'family') roleHint = 'តួនាទីគ្រួសារកក់ក្ដៅ។';
        else if (pid === 'friend') roleHint = 'តួនាទីមិត្តជិតស្និទ្ធ។';
        else if (pid === 'teacher') roleHint = 'តួនាទីគ្រូបង្រៀន។';
        else if (pid === 'doctor') roleHint = 'តួនាទីគ្រូពេទ្យ។';
        else if (pid === 'fortune') roleHint = 'តួនាទីគ្រូទស្សន៍ទាយ។';
        if (typeof wsCarryoverSummary === 'string' && wsCarryoverSummary.trim()) {{
          roleHint = [roleHint, 'សង្ខេបបរិបទមុន៖ ' + wsCarryoverSummary.trim()].filter(Boolean).join(' ');
        }}
        return [baseRule, isFemale ? 'ប្រើពាក្យ ចាស។' : 'ប្រើពាក្យ បាទ។', depthHint, roleHint].filter(Boolean).join(' ');
      }}

      // v13.0 PureKhmer-Num: Khmer Number TTS Normalizer + Hands-Free Fast-KH Default + Locked Think0 Deep Live WS
      const LIVE_TAB_STORAGE_KEY = 'live_tab_v13';
      const NOISE_GATE_STORAGE_KEY = 'gemini_live_noise_gate_v121';
      const CONNECT_TIMEOUT_MS = 4000;                // Hard 4s timeout before key rotation
      const MAX_CONNECT_KEYS = 3;                     // Max 3 distinct API keys per connect cycle
      const WORKLET_WATCHDOG_MS = 500;                // 500ms fallback to ScriptProcessorNode(2048)
      const WS_BACKPRESSURE_LIMIT_BYTES = 32768;      // Drop stale packets if WS buffered >= 32KB
      const CAM_WS_BACKPRESSURE_LIMIT_BYTES = 32768;  // Send camera frames ONLY when bufferedAmount < 32768
      const CAM_MAX_DIM = 512;                        // Max 512px JPEG frame for WS 32KB backpressure
      const CAM_JPEG_QUALITY = 0.65;
      const HD_CAM_MAX_DIM = 1024;                    // Sharp HD max 1024-1280px JPEG frame for /api/live-khmer-turn
      const HD_CAM_JPEG_QUALITY = 0.84;
      const CAM_WS_INTERVAL_MS = 2000;                // 2.0s interval
      const DEFAULT_PLAYBACK_GAIN = 1.0;              // 100% clean volume -> hardware AEC cancels echo 100%
      const MIN_PLAYBACK_GAIN = 1.0;
      const MAX_PLAYBACK_GAIN = 2.0;
      const DEFAULT_MANUAL_MIC_GAIN = 1.0;            // 1.0x clean default
      const MIN_MANUAL_MIC_GAIN = 0.8;
      const MAX_MANUAL_MIC_GAIN = 3.0;
      const VOICE_CALIBRATION_MS = 400;               // 400ms initial room calibration (frozen after!)
      const MAX_NOISE_FLOOR_CEILING = 0.012;          // Hard ceiling prevents Turn-2 lockup!
      const NOISE_GATE_PRE_ROLL_MS = 250;             // 250ms ring buffer protects Khmer syllable onset
      const NOISE_GATE_GENTLE_PRE_ROLL_MS = 250;
      const PEAK_RELEASE_MIN_SPEECH_MS = 250;
      const PEAK_RELEASE_QUIET_MS = 300;
      const NOISE_GATE_GENTLE_HANGOVER_MS = 300;
      const GATE_GENTLE_FADEOUT_SAMPLES = 240;        // 15ms @ 16kHz soft fade-out
      const NOISE_GATE_STRONG_PRE_ROLL_MS = 250;
      const NOISE_GATE_STRONG_HANGOVER_MS = 300;
      const GATE_STRONG_FADEOUT_SAMPLES = 240;
      const MIC_CHUNK_SAMPLES = 1280;                 // 80ms @ 16kHz
      const DEFAULT_PLAYBACK_JITTER_BUFFER_SEC = 0.12;// 120ms monotonic pre-buffer
      const MAX_PLAYBACK_JITTER_BUFFER_SEC = 0.24;
      const ADAPTIVE_PREBUFFER_STEP_SEC = 0.04;
      const PCM_COALESCE_MIN_SAMPLES = 1440;          // 60ms @ 24kHz
      const PCM_FLUSH_MAX_MS = 60;
      const MAX_COALESCE_BACKLOG_SAMPLES = 72000;     // Max 3s buffered PCM cap
      const MAX_SUBTITLE_TURNS = 8;                   // Bounded subtitle history (zero DOM/GC bloat)
      const WS_ROTATE_INTERVAL_MS = 150000;           // Proactive 150s (2.5m) WS rotation while idle
      const WS_ROTATE_MAX_TURNS = 6;                  // Or every 6 completed turns while idle
      const MIN_USER_SPEECH_FOR_WAIT_MS = 250;        // Measure Wait only after real >=250ms user speech
      const MAX_VALID_TTFA_MS = 15000;
      const MAX_VALID_TURN_MS = 45000;

      const statusTextEl = document.getElementById('status-text');
      const statusSubEl = document.getElementById('status-sub');
      const alertBoxEl = document.getElementById('perm-alert');
      const connDotEl = document.getElementById('conn-dot');
      const modelBadgeEl = document.getElementById('model-badge');
      const sessionTimerBadgeEl = document.getElementById('session-timer-badge');
      const latencyBadgeEl = document.getElementById('latency-badge');
      const camStreamBadgeEl = document.getElementById('cam-stream-badge');
      const btnReconnectPill = document.getElementById('btn-reconnect');
      const btnReconnectDock = document.getElementById('btn-reconnect-dock');
      const liveOrbEl = document.getElementById('live-orb');
      const orbCore = document.getElementById('orb-core');
      const orbHalo = document.getElementById('orb-halo');
      const btnMute = document.getElementById('btn-mute');
      const lblMute = document.getElementById('lbl-mute');
      const btnCamera = document.getElementById('btn-camera');
      const lblCamera = document.getElementById('lbl-camera');
      const btnHdCamera = document.getElementById('btn-hd-camera');
      const lblHdCamera = document.getElementById('lbl-hd-camera');
      const btnSwitchCam = document.getElementById('btn-switch-cam');
      const btnCamFit = document.getElementById('btn-cam-fit');
      const camDeviceSelect = document.getElementById('cam-device-select');
      const camFileFallback = document.getElementById('cam-file-fallback');
      const chkHeadphonesMode = document.getElementById('chk-headphones-mode');
      const camTagEl = document.getElementById('cam-tag');
      const btnVoice = document.getElementById('btn-voice');
      const personaSelect = document.getElementById('persona-select');
      const voiceSelect = document.getElementById('voice-select');
      const depthSelect = document.getElementById('depth-select');
      const micDeviceSelect = document.getElementById('mic-device-select');
      const noiseGateSelect = document.getElementById('noise-gate-select');
      const micGainSlider = document.getElementById('mic-gain-slider');
      const micGainValueEl = document.getElementById('mic-gain-value');
      const wsTalkModeBar = document.getElementById('ws-talk-mode-bar');
      const btnWsHandsfree = document.getElementById('btn-ws-handsfree');
      const btnWsPtt = document.getElementById('btn-ws-ptt');
      const wsPttCol = document.getElementById('ws-ptt-col');
      const btnWsPttHold = document.getElementById('btn-ws-ptt-hold');
      const depthPill = document.getElementById('depth-pill');
      const chkAutoListen = document.getElementById('chk-auto-listen');
      const chkWebSearch = document.getElementById('chk-web-search');
      const liveWsKhmerNotice = document.getElementById('live-ws-khmer-notice');
      const btnWsNoticeSwitchHd = document.getElementById('btn-ws-notice-switch-hd');
      const chkNoiseSuppression = document.getElementById('chk-noise-suppression');
      const btnMicLoopbackTest = document.getElementById('btn-mic-loopback-test');
      const btnRecalibrateNoise = document.getElementById('btn-recalibrate-noise');
      const btnSwitchHdHint = document.getElementById('btn-switch-hd-hint');
      const btnHdAutoListenPill = document.getElementById('btn-hd-autolisten-pill');
      const micDiagLineEl = document.getElementById('mic-diag-line');
      const subSourcesEl = document.getElementById('sub-sources');
      const subtitlesCardEl = document.getElementById('subtitles-card');
      const btnExpandSubtitles = document.getElementById('btn-expand-subtitles');
      const hdQuickTextBar = document.getElementById('hd-quick-text-bar');
      const hdTextInput = document.getElementById('hd-text-input');
      const btnHdSendText = document.getElementById('btn-hd-send-text');
      const btnEnd = document.getElementById('btn-end');
      const btnEndWs = document.getElementById('btn-end-ws');
      const btnTopClose = document.getElementById('btn-top-close');
      const btnToggleSettings = document.getElementById('btn-toggle-settings');
      const settingsDrawer = document.getElementById('settings-drawer');
      const btnEngineHd = document.getElementById('btn-engine-hd');
      const btnEngineWs = document.getElementById('btn-engine-ws');
      const hdControlsRow = document.getElementById('hd-controls-row');
      const wsControlsRow = document.getElementById('ws-controls-row');
      const endedControlsRow = document.getElementById('ended-controls-row');
      const btnHdTalk = document.getElementById('btn-hd-talk');
      const btnHdStopAudio = document.getElementById('btn-hd-stop-audio');
      const btnReopenCall = document.getElementById('btn-reopen-call');
      const btnCloseWebapp = document.getElementById('btn-close-webapp');
      const cameraBox = document.getElementById('camera-box');
      const cameraVideo = document.getElementById('liveCameraVideo');
      const cameraCanvas = document.getElementById('camera-canvas');
      const btnInterrupt = document.getElementById('btn-interrupt');
      const volumeSlider = document.getElementById('volume-slider');
      const volumeValueEl = document.getElementById('volume-value');
      const micLevelFillEl = document.getElementById('mic-level-fill');
      const micSilentHintEl = document.getElementById('mic-silent-hint');
      const subUserEl = document.getElementById('sub-user');
      const subUserTextEl = document.getElementById('sub-user-text');
      const btnEditHeard = document.getElementById('btn-edit-heard');
      const fastkhDiagLineEl = document.getElementById('fastkh-diag-line');
      const subAiEl = document.getElementById('sub-ai');
      const subBodyEl = document.getElementById('subtitles-body');
      const btnToggleSubtitles = document.getElementById('btn-toggle-subtitles');

      let callEngineMode = 'hd'; // 'hd' (🎯 ស្ដាប់ខ្មែរច្បាស់ Fast-KH default) | 'ws' (⚡ Live ផ្ទាល់)
      let isCallActive = true;
      let isMuted = false;
      let isCameraOn = false;
      let isEnded = false;
      let isAiSpeaking = false;
      let isSetupComplete = false;
      let allowThinkingConfig = true; // Set false on first 1007 & remembered for session
      let allowRealtimeInputConfig = true; // Auto-fallback off ONLY if close 1007 rejects it
      let allowCompressionConfig = true; // contextWindowCompression slidingWindow auto-fallback on 1007
      let last1007Reason = 'none';
      let lastEndTapTs = 0;

      // Single Native Hardware AudioContext Architecture (NEVER create 2 AudioContexts on mobile WebView!)
      let sharedAudioCtx = null;
      let micStream = null;
      let micSource = null;
      let highpassFilter = null;
      let lowpassFilter = null;
      let voiceBandFilter = null;
      let vadAnalyser = null;
      let vadTimeDomainBuf = null;
      let micCaptureNode = null;
      let silentSinkGain = null;
      let scriptCaptureProcessor = null;
      let playbackGain = null;
      let playbackCompressor = null;
      let isLoopbackTesting = false;
      let noiseSuppressionEnabled = true;
      let selectedMicDeviceId = '';
      let selectedCamDeviceId = '';
      let camFitContain = false;
      let forceWavFallback = false;
      let corruptMediaRecCount = 0;
      let hdAdaptiveFloor = 0.004;
      let hdWavPreRoll = [];
      let hdWavPreRollSamples = 0;
      let activeMicLabel = 'Default';
      let manualMicGain = DEFAULT_MANUAL_MIC_GAIN;
      let noiseGateLevel = 'off'; // 'off' (Default Direct Clean) | 'gentle' | 'strong'
      let wsTalkMode = 'handsfree'; // 'handsfree' | 'ptt'
      let wsPttActive = false;
      let wsPttDownTs = 0;
      let micEngineLabel = 'init';
      let micSampleRateHz = 0;
      let micLastRms = 0;
      let lastVoiceEnergy = 0;
      let voiceNoiseFloor = 0.004;
      let calibratingUntilTs = 0;
      let calibrationSamples = [];
      let ttfaVoiceDropTs = 0;
      let micSentChunks = 0;
      let lastMicDiagRenderTs = 0;
      let lastNonZeroMicTs = performance.now();
      let setupCompleteEpochMs = 0;
      let workletWatchdogTimer = null;
      let workletFramesSeen = 0;
      let userVolumeGain = DEFAULT_PLAYBACK_GAIN;
      let gateState = 'DIRECT'; // 'OPEN' | 'ZERO' | 'DIRECT'
      let lastGateSpeechMs = 0;
      let turnPeakEnergy = 0;
      let turnSpeechStartMs = 0;
      let userSpeechConfirmed = false;
      let quietSinceMs = 0;
      let tLastSpeechMs = 0;
      let tGateZeroMs = 0;
      let tFirstAudioMs = 0;
      let lastGateHoldMs = 0;
      let lastSrvMs = 0;
      let lastWaitMs = 0;
      let preRollRing = [];
      let preRollTotalMs = 0;
      const zeroPcmB64Cache = {{}};

      // Strict Single-Voice Session Mutex & WS state
      let activeSessionId = 0;
      let activeWsCount = 0;
      let ws = null;
      let wsGeneration = 0;
      let connectTimeoutTimer = null;
      let tokenInfo = null;
      let activeModelName = PRIMARY_LIVE_MODEL;
      let pendingPersonaNotice = '';
      let wsSessionConnectedAtMs = 0;
      let wsCompletedTurns = 0;
      let wsCarryoverSummary = '';
      let wsIsRotating = false;
      let wsSubtitleTurns = [];
      let hdActiveAbortCtrl = null;
      let isFastKhTtsPlaying = false;

      // HD Controller state
      let hdMediaRecorder = null;
      let hdMediaStream = null;
      let hdAudioChunks = [];
      let hdMonitorInterval = null;
      let hdIsRecording = false;
      let hdIsThinking = false;
      let hdTurnSeq = 0;
      let hdAudioPlayer = null;
      let hdTurns = [];
      let hdDetectedSpeech = false;
      let hdRecordStartTs = 0;
      let hdLastSpeechTs = 0;
      let hdSpeechStartTs = 0;
      let hdMaxRmsInTurn = 0;
      let hdSilenceSkips = 0;
      let hdWavSource = null;
      let hdWavProcessor = null;
      let hdWavBuffers = [];
      let hdUsingWavFallback = false;
      const SpeechRecClass = window.SpeechRecognition || window.webkitSpeechRecognition || null;
      let fastKhSpeechRec = null;
      let fastKhSilenceSubmitTimer = null;
      let speechRecSessionFailed = false;
      let webSpeechBroken = false;
      let fastKhInputModeLabel = SpeechRecClass ? 'WebSpeech' : 'MediaRec';
      let lastEditableHeardText = '';
      let fastKhDiagModel = 'gemini-3-flash-preview';
      let fastKhSttMs = 0;
      let fastKhLlmTtftMs = 0;
      let fastKhLlmMs = 0;
      let fastKhTts1Ms = 0;
      let fastKhTotalMs = 0;

      // Camera state
      let camStream = null;
      let camInterval = null;
      let currentFacing = 'environment';
      let isCameraBusy = false;
      let isEncodingCamFrame = false;
      let lastCamFrameSentTs = 0;
      let camFramesSent = 0;

      // Timer & WakeLock state (Timer stays 00:00:00 until setupComplete!)
      let sessionTimerInterval = null;
      let sessionStartEpochMs = 0;
      let wakeLockSentinel = null;

      // Subtitles & True TTFA state
      let subtitlesEnabled = true;
      let usedOutputTranscriptionThisTurn = false;
      let curTurnUserText = '';
      let curTurnAiText = '';
      let userSpeaking = false;
      let speechStartTs = 0;
      let lastSpeechMs = 0;
      let speechEndTs = 0;
      let curTurnEndSpeechTs = 0;
      let lastMeasuredTtfaMs = 0;
      let lastMeasuredTurnMs = 0;
      let awaitingFirstAudioChunk = false;
      let turnTtfaRecorded = false;

      if (btnToggleSubtitles && subBodyEl) {{
        btnToggleSubtitles.addEventListener('click', function() {{
          subtitlesEnabled = !subtitlesEnabled;
          subBodyEl.classList.toggle('hidden', !subtitlesEnabled);
          btnToggleSubtitles.textContent = subtitlesEnabled ? 'បិទ' : 'បើក';
        }});
      }}

      if (personaSelect) {{
        try {{
          const savedPersona = localStorage.getItem(PERSONA_STORAGE_KEY);
          if (savedPersona && PERSONA_LABELS[savedPersona]) {{
            personaSelect.value = savedPersona;
          }}
        }} catch (e) {{}}
      }}
      try {{
        selectedMicDeviceId = String(localStorage.getItem('gemini_live_mic_device_id') || '').trim();
        const savedGain = parseFloat(localStorage.getItem('gemini_live_mic_gain_v10') || '1.0');
        if (!isNaN(savedGain)) {{
          manualMicGain = Math.min(MAX_MANUAL_MIC_GAIN, Math.max(MIN_MANUAL_MIC_GAIN, savedGain));
        }}
        const savedGate = String(localStorage.getItem(NOISE_GATE_STORAGE_KEY) || 'off').trim();
        if (savedGate === 'off' || savedGate === 'gentle' || savedGate === 'strong') {{
          noiseGateLevel = savedGate;
        }}
        gateState = (noiseGateLevel === 'off') ? 'DIRECT' : 'ZERO';
      }} catch (e) {{}}
      if (micGainSlider) micGainSlider.value = manualMicGain.toFixed(1);
      if (micGainValueEl) micGainValueEl.textContent = manualMicGain.toFixed(1) + 'x';
      if (noiseGateSelect) noiseGateSelect.value = noiseGateLevel;

      function formatDurationHMS(totalSec) {{
        const s = Math.max(0, Math.floor(totalSec));
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        const rem = s % 60;
        const pad = function(n) {{ return n < 10 ? ('0' + n) : String(n); }};
        return pad(h) + ':' + pad(m) + ':' + pad(rem);
      }}

      function startSessionDurationTimer() {{
        stopSessionDurationTimer(false);
        sessionStartEpochMs = Date.now();
        if (sessionTimerBadgeEl) sessionTimerBadgeEl.textContent = '⏱ 00:00:00';
        sessionTimerInterval = setInterval(function() {{
          if (isEnded || !isSetupComplete || !sessionStartEpochMs || !sessionTimerBadgeEl) return;
          sessionTimerBadgeEl.textContent = '⏱ ' + formatDurationHMS((Date.now() - sessionStartEpochMs) / 1000);
          if (callEngineMode === 'ws' && typeof maybeRotateWsSessionIfIdle === 'function') {{
            maybeRotateWsSessionIfIdle();
          }}
        }}, 1000);
      }}

      function stopSessionDurationTimer(resetDisplay) {{
        if (sessionTimerInterval) {{
          clearInterval(sessionTimerInterval);
          sessionTimerInterval = null;
        }}
        if (resetDisplay) {{
          sessionStartEpochMs = 0;
          if (sessionTimerBadgeEl) sessionTimerBadgeEl.textContent = '⏱ 00:00:00';
        }}
      }}

      async function acquireWakeLock() {{
        if (isEnded) return;
        try {{
          if (navigator.wakeLock && typeof navigator.wakeLock.request === 'function') {{
            if (wakeLockSentinel && !wakeLockSentinel.released) return;
            wakeLockSentinel = await navigator.wakeLock.request('screen');
            wakeLockSentinel.addEventListener('release', function() {{
              wakeLockSentinel = null;
            }});
          }}
        }} catch (e) {{}}
      }}

      async function releaseWakeLock() {{
        try {{
          if (wakeLockSentinel) await wakeLockSentinel.release();
        }} catch (e) {{}}
        wakeLockSentinel = null;
      }}

      document.addEventListener('visibilitychange', function() {{
        if (document.visibilityState === 'visible' && !isEnded) {{
          acquireWakeLock();
          resumeAudioContexts();
        }}
      }});

      function getSharedAudioCtx() {{
        const AudioContextClass = window.AudioContext || window.webkitAudioContext;
        if (!sharedAudioCtx || sharedAudioCtx.state === 'closed') {{
          sharedAudioCtx = new AudioContextClass({{ latencyHint: 'interactive' }});
        }}
        if (sharedAudioCtx && sharedAudioCtx.state === 'suspended') {{
          sharedAudioCtx.resume().catch(function() {{}});
        }}
        return sharedAudioCtx;
      }}

      function setConnectionDot(state) {{
        if (!connDotEl) return;
        connDotEl.classList.remove('connected', 'disconnected');
        if (state === 'connected') connDotEl.classList.add('connected');
        else if (state === 'disconnected') connDotEl.classList.add('disconnected');
      }}

      function updateModelBadge(name) {{
        activeModelName = (name || PRIMARY_LIVE_MODEL).replace(/^models\\//, '');
        if (modelBadgeEl) {{
          modelBadgeEl.textContent = '🤖 v13.0 PureKhmer-Num • ' + activeModelName;
        }}
      }}

      function updateLatencyBadge(waitMs, turnMs, gateHoldMs, srvMs) {{
        if (!latencyBadgeEl) return;
        latencyBadgeEl.classList.remove('warn', 'slow');
        const hasWait = (typeof waitMs === 'number' && waitMs > 0 && waitMs < MAX_VALID_TTFA_MS);
        const hasTurn = (typeof turnMs === 'number' && turnMs > 0 && turnMs < MAX_VALID_TURN_MS);
        if (hasWait) {{
          const ghPart = (typeof gateHoldMs === 'number' && gateHoldMs >= 0) ? (' | Gate: ' + gateHoldMs + 'ms') : '';
          const srvPart = (typeof srvMs === 'number' && srvMs > 0) ? (' | Srv: ' + srvMs + 'ms') : '';
          const turnPart = hasTurn ? (' | Turn: ' + turnMs + 'ms') : '';
          latencyBadgeEl.textContent = '⚡ Wait: ' + waitMs + 'ms' + ghPart + srvPart + turnPart;
          if (waitMs > 2500) latencyBadgeEl.classList.add('slow');
          else if (waitMs > 1200) latencyBadgeEl.classList.add('warn');
        }} else if (hasTurn) {{
          latencyBadgeEl.textContent = '⚡ Turn: ' + turnMs + ' ms';
        }} else {{
          latencyBadgeEl.textContent = '⚡ Wait: --- ms';
        }}
      }}

      function setReconnectVisible(show) {{
        if (!btnReconnectPill) return;
        if (show) btnReconnectPill.classList.add('visible');
        else btnReconnectPill.classList.remove('visible');
      }}

      function setStatus(title, sub, mode) {{
        statusTextEl.textContent = title;
        if (sub !== undefined) statusSubEl.textContent = sub;
        document.body.classList.remove('state-speaking', 'state-listening', 'state-muted');
        if (mode) document.body.classList.add(mode);
      }}

      function stripThaiLaoHindiJs(txt) {{
        return String(txt || '')
          .replace(/[\\u0E00-\\u0E7F\\u0E80-\\u0EFF\\u0900-\\u097F]+/g, '')
          .replace(/សាវ៉ាត(?:់)?ឌី(?:ខាប់|ខា)?/g, 'សួស្ដី')
          .replace(/ខុបឃុន(?:ខាប់|ខា)?/g, 'អរគុណ')
          .replace(/ណា(?:ក់)?ខាប់/g, 'បាទ')
          .replace(/ណា(?:ក់)?ខា/g, 'ចាស')
          .replace(/[ \\t]{{2,}}/g, ' ')
          .trim();
      }}

      function cleanSubtitleTextJs(txt) {{
        let s = String(txt || '');
        s = s.replace(/<\\s*\\/?\\s*noise\\s*>/gi, ' ').replace(/\\[\\s*noise\\s*\\]/gi, ' ');
        s = s.replace(/\\*\\*[A-Za-z0-9\\s,'".:;!?()-]{{2,140}}\\*\\*/g, ' ');
        return stripThaiLaoHindiJs(s).replace(/[ \\t]{{2,}}/g, ' ').trim();
      }}

      function buildLiveAuthHeaders(extraHeaders) {{
        const hdrs = Object.assign({{}}, extraHeaders || {{}});
        try {{
          const tgInit = (window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData) ? String(window.Telegram.WebApp.initData) : '';
          if (tgInit) hdrs['X-Telegram-Init-Data'] = tgInit;
        }} catch (e) {{}}
        try {{
          const sp = new URLSearchParams(window.location.search || '');
          const u = sp.get('u') || '';
          const exp = sp.get('exp') || '';
          const sig = sp.get('sig') || '';
          if (u && exp && sig) {{
            hdrs['X-Live-Auth-U'] = u;
            hdrs['X-Live-Auth-Exp'] = exp;
            hdrs['X-Live-Auth-Sig'] = sig;
          }}
        }} catch (e) {{}}
        return hdrs;
      }}

      function openLiveInExternalBrowser() {{
        const curUrl = window.location.href;
        try {{
          if (window.Telegram && window.Telegram.WebApp && typeof window.Telegram.WebApp.openLink === 'function') {{
            window.Telegram.WebApp.openLink(curUrl);
            return;
          }}
        }} catch (e) {{}}
        try {{ window.open(curUrl, '_blank', 'noopener'); }} catch (e) {{}}
      }}

      function showAlert(msg, withFallbackBtn, withCameraFallbacks) {{
        alertBoxEl.textContent = msg;
        if (withFallbackBtn) {{
          const btnWrap = document.createElement('div');
          const fbBtn = document.createElement('button');
          fbBtn.type = 'button';
          fbBtn.id = 'btn-fallback-hd-now';
          fbBtn.className = 'alert-fallback-btn';
          fbBtn.textContent = '🎯 ប្ដូរទៅរបៀប «សំឡេងខ្មែរច្បាស់ (HD)»';
          fbBtn.addEventListener('click', function() {{
            switchEngineMode('hd', true);
          }});
          btnWrap.appendChild(fbBtn);
          alertBoxEl.appendChild(btnWrap);
        }}
        if (withCameraFallbacks) {{
          const cWrap = document.createElement('div');
          cWrap.style.marginTop = '8px';
          cWrap.style.display = 'flex';
          cWrap.style.gap = '6px';
          cWrap.style.justifyContent = 'center';
          cWrap.style.flexWrap = 'wrap';
          const openBtn = document.createElement('button');
          openBtn.type = 'button';
          openBtn.className = 'alert-fallback-btn';
          openBtn.textContent = '🌐 បើកក្នុង Browser';
          openBtn.addEventListener('click', openLiveInExternalBrowser);
          cWrap.appendChild(openBtn);
          if (camFileFallback) {{
            const snapBtn = document.createElement('button');
            snapBtn.type = 'button';
            snapBtn.className = 'alert-fallback-btn';
            snapBtn.textContent = '📷 ថតរូបផ្ញើសួរ';
            snapBtn.addEventListener('click', function() {{ camFileFallback.click(); }});
            cWrap.appendChild(snapBtn);
          }}
          alertBoxEl.appendChild(cWrap);
        }}
        alertBoxEl.classList.add('visible');
      }}

      function hideAlert() {{
        alertBoxEl.classList.remove('visible');
      }}

      function animateOrbLevel(level) {{
        const clamped = Math.min(1, Math.max(0, level));
        const coreScale = (1 + clamped * 0.38).toFixed(3);
        const haloScale = (1 + clamped * 0.65).toFixed(3);
        orbCore.style.transform = 'scale(' + coreScale + ')';
        orbHalo.style.transform = 'scale(' + haloScale + ')';
      }}

      function resumeAudioContexts() {{
        try {{
          if (sharedAudioCtx && sharedAudioCtx.state === 'suspended') {{
            sharedAudioCtx.resume().catch(function() {{}});
          }}
        }} catch (e) {{}}
      }}

      function unlockMobileAudioGestureSync() {{
        try {{
          getSharedAudioCtx();
        }} catch (e) {{
          resumeAudioContexts();
        }}
        try {{
          if (!hdAudioPlayer) {{
            hdAudioPlayer = new Audio();
            hdAudioPlayer.setAttribute('playsinline', 'true');
          }}
        }} catch (e) {{}}
      }}

      function applyPlaybackGain(targetVal) {{
        if (!playbackGain || !sharedAudioCtx) return;
        const now = sharedAudioCtx.currentTime;
        try {{
          playbackGain.gain.cancelScheduledValues(now);
          playbackGain.gain.setTargetAtTime(targetVal, now, 0.02);
        }} catch (e) {{
          playbackGain.gain.value = targetVal;
        }}
      }}

      function setUserVolumePercent(pct) {{
        const clampedPct = Math.min(200, Math.max(100, Math.round(Number(pct) || 100)));
        userVolumeGain = Math.min(MAX_PLAYBACK_GAIN, Math.max(MIN_PLAYBACK_GAIN, clampedPct / 100));
        if (volumeSlider && String(volumeSlider.value) !== String(clampedPct)) {{
          volumeSlider.value = String(clampedPct);
        }}
        if (volumeValueEl) {{
          volumeValueEl.textContent = clampedPct + '%';
        }}
        resumeAudioContexts();
        applyPlaybackGain(userVolumeGain);
      }}

      function updateInterruptButtonUI() {{
        if (!btnInterrupt) return;
        if (isAiSpeaking) btnInterrupt.classList.add('speaking');
        else btnInterrupt.classList.remove('speaking');
      }}

      if (btnInterrupt) {{
        btnInterrupt.addEventListener('click', function() {{
          resumeAudioContexts();
          stopAiPlayback(true);
        }});
      }}

      if (volumeSlider) {{
        volumeSlider.addEventListener('input', function() {{
          setUserVolumePercent(volumeSlider.value);
        }});
        volumeSlider.addEventListener('change', function() {{
          setUserVolumePercent(volumeSlider.value);
        }});
      }}

      // Unlock mobile WebView AudioContext on first user interaction
      ['touchstart', 'pointerdown', 'click'].forEach(function(evtName) {{
        document.addEventListener(evtName, resumeAudioContexts, {{ passive: true }});
      }});

      function finishAiSpeaking() {{
        isAiSpeaking = false;
        updateInterruptButtonUI();
        animateOrbLevel(0.04);
        if (!isMuted && !isEnded && isSetupComplete && callEngineMode === 'ws') {{
          setStatus('កំពុងស្ដាប់...', '🎙️ សន្ទនាផ្ទាល់ Full-Duplex — និយាយបន្ត ឬនិយាយកាត់បានគ្រប់ពេល', 'state-listening');
          if (typeof maybeRotateWsSessionIfIdle === 'function') {{
            maybeRotateWsSessionIfIdle();
          }}
        }}
      }}

      // Adaptive Jitter-Buffered Single-AudioContext 24kHz Playback (1440-sample coalesce + 110ms->260ms Pre-Buffer)
      let nextPlayTime = 0;
      let adaptivePreBufferSec = DEFAULT_PLAYBACK_JITTER_BUFFER_SEC;
      let underrunCount = 0;
      let turnAudioScheduled = false;
      let turnServerComplete = false;
      const activePlaybackSources = new Set();
      let pcmCoalesceChunks = [];
      let pcmCoalesceSamples = 0;
      let pcmFlushTimer = null;

      // Strict Single-Session Cleanup: cancels every socket, WebAudio source, <audio>, SpeechSynthesis & Fast-KH fetch
      function cleanupAllAudioAndSockets(closeReason) {{
        LiveWsController.clearConnectTimeout();
        isSetupComplete = false;
        setupCompleteEpochMs = 0;
        if (ws) {{
          try {{
            ws.onopen = null;
            ws.onmessage = null;
            ws.onerror = null;
            ws.onclose = null;
            ws.close(1000, closeReason || 'SessionCleanup');
          }} catch (e) {{}}
          ws = null;
        }}
        activeWsCount = 0;
        if (hdActiveAbortCtrl) {{
          try {{ hdActiveAbortCtrl.abort(); }} catch (e) {{}}
          hdActiveAbortCtrl = null;
        }}
        try {{
          if (typeof stopFastKhSpeechRecognition === 'function') stopFastKhSpeechRecognition(false);
        }} catch (e) {{}}
        try {{
          if (typeof stopHdPlayback === 'function') stopHdPlayback();
        }} catch (e) {{}}
        try {{
          if (window.speechSynthesis) window.speechSynthesis.cancel();
        }} catch (e) {{}}
        isFastKhTtsPlaying = false;
        stopAiPlayback(false);
      }}

      // Clean Instant Stop on serverContent.interrupted or manual ✋ កាត់
      function stopAiPlayback(isManualInterrupt) {{
        nextPlayTime = 0;
        turnAudioScheduled = false;
        turnServerComplete = false;
        speechStartTs = 0;
        speechEndTs = 0;
        ttfaVoiceDropTs = 0;
        lastSpeechMs = 0;
        curTurnEndSpeechTs = 0;
        tLastSpeechMs = 0;
        tGateZeroMs = 0;
        tFirstAudioMs = 0;
        turnPeakEnergy = 0;
        turnSpeechStartMs = 0;
        userSpeechConfirmed = false;
        quietSinceMs = 0;
        gateState = (noiseGateLevel === 'off') ? 'DIRECT' : 'ZERO';
        userSpeaking = false;
        preRollRing = [];
        preRollTotalMs = 0;
        awaitingFirstAudioChunk = false;
        turnTtfaRecorded = false;
        if (pcmFlushTimer) {{
          clearTimeout(pcmFlushTimer);
          pcmFlushTimer = null;
        }}
        pcmCoalesceChunks = [];
        pcmCoalesceSamples = 0;
        activePlaybackSources.forEach(function(srcNode) {{
          try {{
            srcNode.onended = null;
            srcNode.stop(0);
            srcNode.disconnect();
          }} catch (e) {{}}
        }});
        activePlaybackSources.clear();
        if (sharedAudioCtx && sharedAudioCtx.state === 'suspended') {{
          sharedAudioCtx.resume().catch(function() {{}});
        }}
        if (isAiSpeaking || isManualInterrupt) {{
          isAiSpeaking = false;
          updateInterruptButtonUI();
          if (!isMuted && !isEnded && isSetupComplete && callEngineMode === 'ws') {{
            setStatus('កំពុងស្ដាប់...', '🎙️ សន្ទនាផ្ទាល់ Full-Duplex — និយាយបន្តបានភ្លាមៗ', 'state-listening');
          }}
        }}
        animateOrbLevel(0.04);
      }}

      // Exact Box-Average Downsampler -> Float32Array @ 16kHz (shared by Worklet fallback & Digital-Zero Gate)
      function downsampleTo16kFloat32(float32Buffer, inputSampleRate) {{
        const srcLen = (float32Buffer && float32Buffer.length) ? float32Buffer.length : 0;
        const inRate = (inputSampleRate && inputSampleRate > 0) ? inputSampleRate : 48000;
        if (!srcLen) return new Float32Array(0);
        if (Math.abs(inRate - 16000) < 1) {{
          return new Float32Array(float32Buffer);
        }}
        const ratio = inRate / 16000;
        const outLength = Math.floor(srcLen / ratio);
        if (outLength <= 0) return new Float32Array(0);
        const outF32 = new Float32Array(outLength);
        for (let i = 0; i < outLength; i++) {{
          const start = Math.floor(i * ratio);
          const end = Math.min(srcLen, Math.floor((i + 1) * ratio));
          let sum = 0;
          let count = 0;
          for (let j = start; j < end; j++) {{
            sum += (float32Buffer[j] || 0);
            count++;
          }}
          outF32[i] = count > 0 ? (sum / count) : (float32Buffer[Math.min(srcLen - 1, start)] || 0);
        }}
        return outF32;
      }}

      // Manual Fixed Mic Gain (1.0x - 3.0x, Default 1.5x) + Clean Soft Limiter [-0.95, 0.95] (NO Auto-AGC)
      function applyManualMicGain(float32Chunk, gainVal) {{
        const g = Math.min(MAX_MANUAL_MIC_GAIN, Math.max(MIN_MANUAL_MIC_GAIN, Number(gainVal) || DEFAULT_MANUAL_MIC_GAIN));
        const len = (float32Chunk && float32Chunk.length) ? float32Chunk.length : 0;
        const out = new Float32Array(len);
        let sumSq = 0;
        for (let i = 0; i < len; i++) {{
          let v = (float32Chunk[i] || 0) * g;
          if (v > 0.95) v = 0.95;
          else if (v < -0.95) v = -0.95;
          out[i] = v;
          sumSq += v * v;
        }}
        return {{
          samples: out,
          rms: len > 0 ? Math.sqrt(sumSq / len) : 0
        }};
      }}

      function encode16kFloatToInt16LeBase64(float3216k) {{
        const len = float3216k ? float3216k.length : 0;
        if (!len) return '';
        const outBuf = new ArrayBuffer(len * 2);
        const view = new DataView(outBuf);
        for (let i = 0; i < len; i++) {{
          const s = Math.max(-1, Math.min(1, float3216k[i] || 0));
          view.setInt16(i * 2, s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7FFF), true);
        }}
        return arrayBufferToBase64(outBuf);
      }}

      function makeDigitalZeroB64(sampleCount) {{
        const n = Math.max(160, Math.round(Number(sampleCount) || MIC_CHUNK_SAMPLES));
        if (!zeroPcmB64Cache[n]) {{
          zeroPcmB64Cache[n] = arrayBufferToBase64(new ArrayBuffer(n * 2));
        }}
        return zeroPcmB64Cache[n];
      }}

      // Exact Box-Average Downsampler -> Signed 16-bit Little-Endian PCM ArrayBuffer (0% Distortion)
      function downsampleBufferTo16kPcm16(float32Buffer, inputSampleRate) {{
        const srcLen = (float32Buffer && float32Buffer.length) ? float32Buffer.length : 0;
        const inRate = (inputSampleRate && inputSampleRate > 0) ? inputSampleRate : 48000;
        if (!srcLen) return new ArrayBuffer(0);
        if (Math.abs(inRate - 16000) < 1) {{
          const outBuf = new ArrayBuffer(srcLen * 2);
          const view = new DataView(outBuf);
          for (let i = 0; i < srcLen; i++) {{
            const s = Math.max(-1, Math.min(1, float32Buffer[i] || 0));
            view.setInt16(i * 2, s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7FFF), true);
          }}
          return outBuf;
        }}
        const ratio = inRate / 16000;
        const outLength = Math.floor(srcLen / ratio);
        if (outLength <= 0) return new ArrayBuffer(0);
        const outBuf = new ArrayBuffer(outLength * 2);
        const view = new DataView(outBuf);
        for (let i = 0; i < outLength; i++) {{
          const start = Math.floor(i * ratio);
          const end = Math.min(srcLen, Math.floor((i + 1) * ratio));
          let sum = 0;
          let count = 0;
          for (let j = start; j < end; j++) {{
            sum += (float32Buffer[j] || 0);
            count++;
          }}
          const avg = count > 0 ? (sum / count) : (float32Buffer[Math.min(srcLen - 1, start)] || 0);
          const clamped = Math.max(-1, Math.min(1, avg));
          view.setInt16(i * 2, clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7FFF), true);
        }}
        return outBuf;
      }}

      // Clean Byte-by-Byte Uint8Array -> Base64 encoder
      function arrayBufferToBase64(buffer) {{
        const bytes = new Uint8Array(buffer);
        const len = bytes.byteLength;
        let binary = '';
        for (let i = 0; i < len; i++) {{
          binary += String.fromCharCode(bytes[i]);
        }}
        return btoa(binary);
      }}

      function flushPlaybackCoalesceBuffer(isTurnEnd, expectedSid) {{
        if (typeof expectedSid === 'number' && expectedSid !== activeSessionId) {{
          pcmCoalesceChunks = [];
          pcmCoalesceSamples = 0;
          return;
        }}
        if (pcmFlushTimer) {{
          clearTimeout(pcmFlushTimer);
          pcmFlushTimer = null;
        }}
        if (!sharedAudioCtx || !playbackCompressor || isEnded) {{
          pcmCoalesceChunks = [];
          pcmCoalesceSamples = 0;
          return;
        }}
        if (pcmCoalesceSamples <= 0) {{
          // NEVER reset nextPlayTime = 0 while activePlaybackSources.size > 0!
          if (isTurnEnd && activePlaybackSources.size === 0) {{
            nextPlayTime = 0;
            turnAudioScheduled = false;
            if (isAiSpeaking) finishAiSpeaking();
          }}
          return;
        }}

        const merged = new Float32Array(pcmCoalesceSamples);
        let writeOff = 0;
        let sumSq = 0;
        for (let c = 0; c < pcmCoalesceChunks.length; c++) {{
          const ch = pcmCoalesceChunks[c];
          merged.set(ch, writeOff);
          writeOff += ch.length;
          for (let k = 0; k < ch.length; k++) sumSq += ch[k] * ch[k];
        }}
        pcmCoalesceChunks = [];
        pcmCoalesceSamples = 0;

        const nowCtx = sharedAudioCtx.currentTime;
        const hasActive = (activePlaybackSources.size > 0);
        // Strictly monotonic: NEVER jump nextPlayTime backward while activePlaybackSources.size > 0!
        const idleClockStale = (!hasActive && nextPlayTime > 0 && (nextPlayTime < (nowCtx - 0.05) || nextPlayTime > (nowCtx + 10.0)));
        const isMidTurnUnderrun = (turnAudioScheduled && !turnServerComplete && (!hasActive || nextPlayTime < nowCtx + 0.01));
        const needsPrime = (!turnAudioScheduled || !hasActive || nextPlayTime < nowCtx + 0.01 || idleClockStale);
        if (isMidTurnUnderrun && hasActive) {{
          underrunCount++;
          adaptivePreBufferSec = Math.min(
            MAX_PLAYBACK_JITTER_BUFFER_SEC,
            Math.round((adaptivePreBufferSec + ADAPTIVE_PREBUFFER_STEP_SEC) * 100) / 100
          );
          updateMicDiagUI(false);
        }}
        if (needsPrime) {{
          if (!turnAudioScheduled) {{
            underrunCount = 0;
            turnAudioScheduled = true;
            turnServerComplete = false;
          }}
          if (!hasActive || nextPlayTime < nowCtx + 0.01) {{
            nextPlayTime = nowCtx + adaptivePreBufferSec;
          }}
          const fadeN = Math.min(24, merged.length);
          for (let f = 0; f < fadeN; f++) merged[f] *= (f / fadeN);
          updateMicDiagUI(false);
        }}

        const audioBuf = sharedAudioCtx.createBuffer(1, merged.length, 24000);
        audioBuf.getChannelData(0).set(merged);

        const src = sharedAudioCtx.createBufferSource();
        src.buffer = audioBuf;
        src.connect(playbackCompressor);
        activePlaybackSources.add(src);
        const schedSid = activeSessionId;
        src.onended = function() {{
          activePlaybackSources.delete(src);
          try {{ src.disconnect(); }} catch (e) {{}}
          if (schedSid !== activeSessionId) return;
          if (activePlaybackSources.size === 0 && pcmCoalesceSamples === 0) {{
            nextPlayTime = 0;
            if (turnServerComplete) {{
              turnAudioScheduled = false;
              if (isAiSpeaking) {{
                finishAiSpeaking();
              }}
            }}
          }}
        }};
        const startAt = (nextPlayTime > nowCtx) ? nextPlayTime : (nowCtx + adaptivePreBufferSec);
        src.start(startAt);
        nextPlayTime = startAt + audioBuf.duration;

        const chunkRms = Math.sqrt(sumSq / Math.max(1, merged.length));
        animateOrbLevel(Math.min(1, chunkRms * 4.2));
      }}

      // Decode Base64 24kHz 16-bit LE Mono PCM -> coalesce >=1440 samples (60ms) & schedule monotonically (120ms-240ms Pre-Buffer)
      function enqueuePcm24k(base64Pcm, expectedSid) {{
        if (typeof expectedSid === 'number' && expectedSid !== activeSessionId) return;
        const ctx = getSharedAudioCtx();
        if (!ctx || !playbackCompressor || isEnded) return;

        const nowMs = Date.now();

        // Honest Latency: measure Wait ONLY after real confirmed user speech (>= 250ms) or PTT release!
        if (!turnTtfaRecorded) {{
          const refSpeechMs = userSpeechConfirmed
            ? (tLastSpeechMs > 0 ? tLastSpeechMs : (speechEndTs > 0 ? speechEndTs : 0))
            : 0;
          if (refSpeechMs > 0) {{
            tFirstAudioMs = nowMs;
            curTurnEndSpeechTs = refSpeechMs;
            const waitMs = Math.max(1, Math.round(nowMs - refSpeechMs));
            const gateHoldMs = (tGateZeroMs > 0 && tGateZeroMs >= refSpeechMs) ? Math.round(tGateZeroMs - refSpeechMs) : 0;
            const srvMs = (tGateZeroMs > 0 && nowMs >= tGateZeroMs) ? Math.round(nowMs - tGateZeroMs) : waitMs;
            if (waitMs > 0 && waitMs < MAX_VALID_TTFA_MS) {{
              lastWaitMs = waitMs;
              lastGateHoldMs = gateHoldMs;
              lastSrvMs = srvMs;
              lastMeasuredTtfaMs = waitMs;
              updateLatencyBadge(lastWaitMs, 0, lastGateHoldMs, lastSrvMs);
            }}
          }}
          turnTtfaRecorded = true;
          awaitingFirstAudioChunk = false;
          speechEndTs = 0;
          ttfaVoiceDropTs = 0;
          lastSpeechMs = 0;
          tLastSpeechMs = 0;
          tGateZeroMs = 0;
          turnPeakEnergy = 0;
          turnSpeechStartMs = 0;
          userSpeechConfirmed = false;
          quietSinceMs = 0;
          userSpeaking = false;
          updateMicDiagUI(true);
        }}

        const binary = atob(base64Pcm);
        const byteLen = binary.length;
        const sampleCount = Math.floor(byteLen / 2);
        if (sampleCount <= 0) return;

        const rawBytes = new Uint8Array(sampleCount * 2);
        for (let i = 0; i < sampleCount * 2; i++) {{
          rawBytes[i] = binary.charCodeAt(i);
        }}
        const view = new DataView(rawBytes.buffer);
        const float32 = new Float32Array(sampleCount);
        for (let i = 0; i < sampleCount; i++) {{
          float32[i] = view.getInt16(i * 2, true) / 32768.0;
        }}

        pcmCoalesceChunks.push(float32);
        pcmCoalesceSamples += float32.length;
        while (pcmCoalesceSamples > MAX_COALESCE_BACKLOG_SAMPLES && pcmCoalesceChunks.length > 1) {{
          const droppedChunk = pcmCoalesceChunks.shift();
          pcmCoalesceSamples -= droppedChunk.length;
        }}

        const flushSid = activeSessionId;
        if (pcmCoalesceSamples >= PCM_COALESCE_MIN_SAMPLES) {{
          flushPlaybackCoalesceBuffer(false, flushSid);
        }} else if (!pcmFlushTimer) {{
          pcmFlushTimer = setTimeout(function() {{
            if (flushSid !== activeSessionId) return;
            flushPlaybackCoalesceBuffer(false, flushSid);
          }}, PCM_FLUSH_MAX_MS);
        }}

        if (!isAiSpeaking) {{
          isAiSpeaking = true;
          updateInterruptButtonUI();
          setStatus('កំពុងនិយាយ...', '🔊 Full-Duplex Active — និយាយកាត់ ឬចុច «✋ កាត់» បានគ្រប់ពេល', 'state-speaking');
        }}
      }}

      // Setup Playback Graph on Single sharedAudioCtx: DynamicsCompressorNode -> playbackGain (1.0) -> destination
      async function initPlaybackEngine() {{
        const ctx = getSharedAudioCtx();
        if (!ctx) return false;
        if (!playbackCompressor || !playbackGain) {{
          playbackGain = ctx.createGain();
          playbackGain.gain.value = userVolumeGain;
          playbackCompressor = ctx.createDynamicsCompressor();
          try {{
            const t0 = ctx.currentTime;
            playbackCompressor.threshold.setValueAtTime(-6, t0);
            playbackCompressor.knee.setValueAtTime(12, t0);
            playbackCompressor.ratio.setValueAtTime(12, t0);
            playbackCompressor.attack.setValueAtTime(0.003, t0);
            playbackCompressor.release.setValueAtTime(0.15, t0);
          }} catch (e) {{
            playbackCompressor.threshold.value = -6;
            playbackCompressor.knee.value = 12;
            playbackCompressor.ratio.value = 12;
            playbackCompressor.attack.value = 0.003;
            playbackCompressor.release.value = 0.15;
          }}
          playbackCompressor.connect(playbackGain);
          playbackGain.connect(ctx.destination);
        }}
        return true;
      }}

      function computeLogDbPercent(rms) {{
        if (!rms || rms <= 1e-6) return 0;
        const db = 20 * Math.log10(rms);
        return Math.min(100, Math.max(0, Math.round(((db + 55) / 50) * 100)));
      }}

      function measureVoiceBandEnergy(fallbackRms) {{
        if (!vadAnalyser || !vadTimeDomainBuf) {{
          return fallbackRms || 0;
        }}
        try {{
          vadAnalyser.getFloatTimeDomainData(vadTimeDomainBuf);
          let sumSq = 0;
          const len = vadTimeDomainBuf.length;
          for (let i = 0; i < len; i++) {{
            const v = vadTimeDomainBuf[i] || 0;
            sumSq += v * v;
          }}
          const rawVoiceRms = len > 0 ? Math.sqrt(sumSq / len) : 0;
          return rawVoiceRms * Math.min(2.0, Math.max(0.8, manualMicGain || 1.0));
        }} catch (e) {{
          return fallbackRms || 0;
        }}
      }}

      // Smooth linear fade-out (20ms/320 samples gentle or 15ms/240 samples strong) before Digital-Zero transition
      function applyFadeOutSamples(float32Chunk, fadeSamples) {{
        const len = float32Chunk ? float32Chunk.length : 0;
        if (!len) return float32Chunk;
        const out = new Float32Array(float32Chunk);
        const fadeN = Math.min(len, Math.max(1, Number(fadeSamples) || GATE_GENTLE_FADEOUT_SAMPLES));
        const startIdx = len - fadeN;
        for (let i = 0; i < fadeN; i++) {{
          const gain = 1.0 - ((i + 1) / fadeN);
          out[startIdx + i] = out[startIdx + i] * gain;
        }}
        return out;
      }}

      function applyFadeOut15ms(float32Chunk) {{
        return applyFadeOutSamples(float32Chunk, GATE_STRONG_FADEOUT_SAMPLES);
      }}

      function recalibrateRoomNoise() {{
        calibratingUntilTs = performance.now() + VOICE_CALIBRATION_MS;
        calibrationSamples = [];
        gateState = (noiseGateLevel === 'off') ? 'DIRECT' : 'ZERO';
        preRollRing = [];
        preRollTotalMs = 0;
        if (btnRecalibrateNoise) {{
          btnRecalibrateNoise.disabled = true;
          btnRecalibrateNoise.textContent = '🔇 កំពុងវាស់ (0.5s)...';
          setTimeout(function() {{
            if (btnRecalibrateNoise) {{
              btnRecalibrateNoise.disabled = false;
              btnRecalibrateNoise.textContent = '🔇 តម្រូវសំឡេងបន្ទប់';
            }}
            updateMicDiagUI(true);
          }}, VOICE_CALIBRATION_MS + 60);
        }}
        updateMicDiagUI(true);
      }}

      function buildUnifiedDiagString() {{
        const modeTxt = (callEngineMode === 'hd') ? 'FastKH' : 'Live';
        const inputTxt = (callEngineMode === 'hd') ? (fastKhInputModeLabel || 'MediaRec') : (micEngineLabel || 'Worklet');
        const modelTxt = (callEngineMode === 'hd') ? (fastKhDiagModel || 'gemini-3-flash-preview') : (activeModelName || PRIMARY_LIVE_MODEL);
        const thinkTxt = (callEngineMode === 'hd' || allowThinkingConfig) ? 'ON' : 'OFF';
        const sttUpTxt = (callEngineMode === 'hd')
          ? (fastKhSttMs + 'ms')
          : ((typeof lastGateHoldMs === 'number' && lastGateHoldMs >= 0 ? lastGateHoldMs : 0) + 'ms');
        const llm1Txt = (callEngineMode === 'hd')
          ? (fastKhLlmTtftMs > 0 ? (fastKhLlmTtftMs + 'ms') : (fastKhLlmMs > 0 ? (fastKhLlmMs + 'ms') : '---ms'))
          : (lastWaitMs > 0 ? (lastWaitMs + 'ms') : '---ms');
        const tts1Txt = (callEngineMode === 'hd')
          ? (fastKhTts1Ms > 0 ? (fastKhTts1Ms + 'ms') : '---ms')
          : (lastSrvMs > 0 ? (lastSrvMs + 'ms') : '---ms');
        const totalTxt = (callEngineMode === 'hd')
          ? (fastKhTotalMs > 0 ? (fastKhTotalMs + 'ms') : '---ms')
          : (lastMeasuredTurnMs > 0 ? (lastMeasuredTurnMs + 'ms') : '---ms');
        return (
          'v13.0' +
          ' | Mode: ' + modeTxt +
          ' | Input: ' + inputTxt +
          ' | Model: ' + modelTxt +
          ' | Think0: ' + thinkTxt +
          ' | STT/Up: ' + sttUpTxt +
          ' | LLM1: ' + llm1Txt +
          ' | TTS1: ' + tts1Txt +
          ' | Total: ' + totalTxt
        );
      }}

      function updateFastKhDiagUI() {{
        if (fastkhDiagLineEl) fastkhDiagLineEl.textContent = buildUnifiedDiagString();
        if (callEngineMode === 'hd') updateMicDiagUI(true);
      }}

      function setUserSubtitleText(txt, allowEdit) {{
        const clean = String(txt || '').trim();
        if (subUserTextEl) {{
          subUserTextEl.textContent = '🎤 អ្នកសួរ៖ ' + (clean || '...');
        }} else if (subUserEl) {{
          subUserEl.textContent = '🎤 អ្នកសួរ៖ ' + (clean || '...');
        }}
        if (allowEdit && clean && clean !== '(ស្ដាប់មិនច្បាស់)' && clean !== '(ស្ដាប់ច្រឡំភាសា)') {{
          lastEditableHeardText = clean;
          if (btnEditHeard) btnEditHeard.style.display = 'inline-block';
        }} else if (!allowEdit && btnEditHeard) {{
          btnEditHeard.style.display = 'none';
        }}
      }}

      function updateMicDiagUI(forceUpdate) {{
        if (!micDiagLineEl) return;
        const nowPerf = performance.now();
        if (!forceUpdate && (nowPerf - lastMicDiagRenderTs) < 200) return;
        lastMicDiagRenderTs = nowPerf;
        const diagText = buildUnifiedDiagString();
        micDiagLineEl.textContent = diagText;
        if (fastkhDiagLineEl) fastkhDiagLineEl.textContent = diagText;
      }}

      function buildMicAudioConstraints(deviceIdOverride) {{
        const devId = (deviceIdOverride !== undefined) ? deviceIdOverride : selectedMicDeviceId;
        const cfg = {{
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: !!noiseSuppressionEnabled,
          autoGainControl: true
        }};
        if (devId) {{
          cfg.deviceId = {{ ideal: devId }};
        }}
        return {{ audio: cfg }};
      }}

      async function refreshMicDeviceList() {{
        if (!micDeviceSelect || !navigator.mediaDevices || typeof navigator.mediaDevices.enumerateDevices !== 'function') return;
        try {{
          const devices = await navigator.mediaDevices.enumerateDevices();
          const audioInputs = devices.filter(function(d) {{ return d && d.kind === 'audioinput'; }});
          const curVal = selectedMicDeviceId || micDeviceSelect.value || '';
          while (micDeviceSelect.options.length > 0) micDeviceSelect.remove(0);
          const defOpt = document.createElement('option');
          defOpt.value = '';
          defOpt.textContent = '🎙️ មីក្រូហ្វូនលំនាំដើម (Default)';
          micDeviceSelect.appendChild(defOpt);
          let matchedSaved = false;
          audioInputs.forEach(function(dev, idx) {{
            const opt = document.createElement('option');
            opt.value = dev.deviceId || '';
            opt.textContent = '🎙️ ' + (dev.label || ('Microphone ' + (idx + 1)));
            micDeviceSelect.appendChild(opt);
            if (curVal && opt.value === curVal) matchedSaved = true;
          }});
          micDeviceSelect.value = matchedSaved ? curVal : '';
          if (micStream) {{
            const tr = micStream.getAudioTracks()[0];
            if (tr && tr.label) activeMicLabel = tr.label;
          }}
          updateMicDiagUI(true);
        }} catch (e) {{}}
      }}

      // 2-Second Self-Test Loopback: uses selected mic + manual gain -> 16kHz Int16 PCM & plays back cleanly
      async function runMicLoopbackTest() {{
        if (isLoopbackTesting) return;
        const ctx = getSharedAudioCtx();
        if (!ctx) return;
        isLoopbackTesting = true;
        if (btnMicLoopbackTest) {{
          btnMicLoopbackTest.disabled = true;
          btnMicLoopbackTest.textContent = '🎙️ កំពុងថតតេស្ត (2s)...';
        }}
        let testStream = null;
        let testSrc = null;
        let testProc = null;
        let testSink = null;
        const encodedB64Chunks = [];
        try {{
          testStream = await navigator.mediaDevices.getUserMedia(buildMicAudioConstraints());
          if (ctx.state === 'suspended') {{
            await ctx.resume().catch(function() {{}});
          }}
          const actualRate = ctx.sampleRate || 48000;
          testSrc = ctx.createMediaStreamSource(testStream);
          testProc = ctx.createScriptProcessor(2048, 1, 1);
          testSink = ctx.createGain();
          testSink.gain.value = 0.00001;
          testProc.onaudioprocess = function(ev) {{
            if (!isLoopbackTesting) return;
            const ch = ev.inputBuffer.getChannelData(0);
            const gained = applyManualMicGain(ch, manualMicGain);
            if (micLevelFillEl) {{
              micLevelFillEl.style.width = computeLogDbPercent(gained.rms) + '%';
              micLevelFillEl.classList.add('gate-open');
              micLevelFillEl.classList.remove('gate-zero');
            }}
            const pcmBuf = downsampleBufferTo16kPcm16(gained.samples, actualRate);
            if (pcmBuf.byteLength > 0) {{
              encodedB64Chunks.push(arrayBufferToBase64(pcmBuf));
            }}
          }};
          testSrc.connect(testProc);
          testProc.connect(testSink);
          testSink.connect(ctx.destination);

          await new Promise(function(resolve) {{ setTimeout(resolve, 2000); }});
          isLoopbackTesting = false;
          try {{ testProc.disconnect(); testProc.onaudioprocess = null; }} catch (e) {{}}
          try {{ testSrc.disconnect(); }} catch (e) {{}}
          try {{ testSink.disconnect(); }} catch (e) {{}}
          try {{ testStream.getTracks().forEach(function(t) {{ t.stop(); }}); }} catch (e) {{}}

          // Decode all Base64 PCM16 chunks back to 16kHz AudioBuffer & play back
          let totalSamples = 0;
          const decodedArrays = [];
          let maxPeak = 0;
          for (let c = 0; c < encodedB64Chunks.length; c++) {{
            const bin = atob(encodedB64Chunks[c]);
            const sc = Math.floor(bin.length / 2);
            if (sc <= 0) continue;
            const rawB = new Uint8Array(sc * 2);
            for (let k = 0; k < sc * 2; k++) rawB[k] = bin.charCodeAt(k);
            const dv = new DataView(rawB.buffer);
            const f32 = new Float32Array(sc);
            for (let s = 0; s < sc; s++) {{
              const val = dv.getInt16(s * 2, true) / 32768.0;
              f32[s] = val;
              const absV = Math.abs(val);
              if (absV > maxPeak) maxPeak = absV;
            }}
            decodedArrays.push(f32);
            totalSamples += sc;
          }}
          if (micDiagLineEl) {{
            micDiagLineEl.textContent = 'Loopback: ' + totalSamples + ' samples @ 16kHz | Gain: ' + manualMicGain.toFixed(1) + 'x | Peak: ' + maxPeak.toFixed(3);
          }}
          if (totalSamples > 0) {{
            if (btnMicLoopbackTest) btnMicLoopbackTest.textContent = '🔊 កំពុងចាក់សំឡេងតេស្ត...';
            await initPlaybackEngine();
            const playBuf = ctx.createBuffer(1, totalSamples, 16000);
            const chOut = playBuf.getChannelData(0);
            let off = 0;
            for (let d = 0; d < decodedArrays.length; d++) {{
              chOut.set(decodedArrays[d], off);
              off += decodedArrays[d].length;
            }}
            const srcNode = ctx.createBufferSource();
            srcNode.buffer = playBuf;
            srcNode.connect(playbackCompressor || ctx.destination);
            srcNode.start(0);
            await new Promise(function(resolve) {{
              srcNode.onended = resolve;
              setTimeout(resolve, 2500);
            }});
          }}
        }} catch (lbErr) {{
          showAlert('⚠️ តេស្តមីក្រូមិនបានជោគជ័យ៖ ' + (lbErr && lbErr.message ? lbErr.message : lbErr));
        }} finally {{
          isLoopbackTesting = false;
          try {{ if (testProc) {{ testProc.disconnect(); testProc.onaudioprocess = null; }} }} catch (e) {{}}
          try {{ if (testSrc) testSrc.disconnect(); }} catch (e) {{}}
          try {{ if (testSink) testSink.disconnect(); }} catch (e) {{}}
          try {{ if (testStream) testStream.getTracks().forEach(function(t) {{ t.stop(); }}); }} catch (e) {{}}
          if (btnMicLoopbackTest) {{
            btnMicLoopbackTest.disabled = false;
            btnMicLoopbackTest.textContent = '🔊 តេស្តសំឡេងមីក្រូ (2 វិនាទី)';
          }}
        }}
      }}

      function sendWsAudioB64(b64Audio) {{
        if (!b64Audio || !LiveWsController.isReady()) return false;
        if (ws.bufferedAmount >= WS_BACKPRESSURE_LIMIT_BYTES) return false;
        try {{
          ws.send(JSON.stringify({{
            realtimeInput: {{
              audio: {{ mimeType: 'audio/pcm;rate=16000', data: b64Audio }}
            }}
          }}));
          micSentChunks++;
          return true;
        }} catch (e) {{
          return false;
        }}
      }}

      // v11.1 Fast-Turn Mic Pipeline: 85Hz HPF + Peak-Relative End-of-Turn Gate (300ms release, 250ms Pre-Roll, 15ms Fade-Out)
      function handleCaptured16kFloatChunk(raw16kFloat32) {{
        if (isEnded || isLoopbackTesting || !raw16kFloat32 || !raw16kFloat32.length) return;
        const nowMs = Date.now();
        const gained = applyManualMicGain(raw16kFloat32, manualMicGain);
        const pcmF32 = gained.samples;
        const curRms = gained.rms || 0;
        const voiceEnergy = measureVoiceBandEnergy(curRms);
        const chunkMs = (pcmF32.length / 16000) * 1000;
        micLastRms = curRms;
        lastVoiceEnergy = voiceEnergy;

        const isStrongGate = (noiseGateLevel === 'strong');
        const isOffGate = (noiseGateLevel === 'off');
        const vadEnergy = isStrongGate ? voiceEnergy : Math.max(voiceEnergy, curRms);

        // 400ms Room Calibration window (initial connect or manual recalibrate), then FROZEN <= MAX_NOISE_FLOOR_CEILING (0.012)
        if (calibratingUntilTs > 0) {{
          if (performance.now() <= calibratingUntilTs) {{
            calibrationSamples.push(vadEnergy);
          }} else {{
            if (calibrationSamples.length > 0) {{
              calibrationSamples.sort(function(a, b) {{ return a - b; }});
              const cutIdx = Math.max(1, Math.floor(calibrationSamples.length * 0.7));
              let sum = 0;
              for (let c = 0; c < cutIdx; c++) sum += calibrationSamples[c];
              voiceNoiseFloor = Math.min(MAX_NOISE_FLOOR_CEILING, Math.max(0.001, sum / cutIdx));
            }} else {{
              voiceNoiseFloor = Math.min(MAX_NOISE_FLOOR_CEILING, Math.max(0.001, voiceNoiseFloor || 0.004));
            }}
            calibratingUntilTs = 0;
            calibrationSamples = [];
            updateMicDiagUI(true);
          }}
        }} else {{
          voiceNoiseFloor = Math.min(MAX_NOISE_FLOOR_CEILING, Math.max(0.001, voiceNoiseFloor || 0.004));
        }}

        // Failsafe: if Turn-1 playback finished without clearing isAiSpeaking, unlock immediately
        if (isAiSpeaking && turnServerComplete && activePlaybackSources.size === 0 && pcmCoalesceSamples === 0) {{
          finishAiSpeaking();
        }}

        const openThreshold = isStrongGate
          ? Math.max(0.015, voiceNoiseFloor * 2.6)
          : (isOffGate ? Math.max(0.009, voiceNoiseFloor * 1.9) : Math.max(0.008, voiceNoiseFloor * 1.8));
        const holdThreshold = isStrongGate
          ? Math.max(0.008, voiceNoiseFloor * 1.5)
          : (isOffGate ? Math.max(0.005, voiceNoiseFloor * 1.3) : Math.max(0.005, voiceNoiseFloor * 1.3));
        const activePreRollMs = NOISE_GATE_PRE_ROLL_MS;
        const activeFadeSamples = GATE_STRONG_FADEOUT_SAMPLES;

        if (curRms >= 0.0005 || isMuted || !setupCompleteEpochMs) {{
          lastNonZeroMicTs = performance.now();
          if (micSilentHintEl) micSilentHintEl.classList.remove('visible');
        }} else if (!isMuted && setupCompleteEpochMs > 0 && (performance.now() - lastNonZeroMicTs) >= 2000) {{
          if (micSilentHintEl) micSilentHintEl.classList.add('visible');
        }}

        if (isMuted) {{
          gateState = 'ZERO';
          preRollRing = [];
          preRollTotalMs = 0;
          ttfaVoiceDropTs = 0;
          speechStartTs = 0;
          speechEndTs = 0;
          tLastSpeechMs = 0;
          tGateZeroMs = 0;
          turnPeakEnergy = 0;
          turnSpeechStartMs = 0;
          quietSinceMs = 0;
          if (micLevelFillEl) {{
            micLevelFillEl.style.width = '0%';
            micLevelFillEl.classList.remove('gate-open');
            micLevelFillEl.classList.add('gate-zero');
          }}
          updateMicDiagUI(false);
          return;
        }}

        let shouldSendRealAudio = false;
        let flushRingNow = false;
        let sendChunkF32 = pcmF32;

        if (wsTalkMode === 'ptt') {{
          preRollRing = [];
          preRollTotalMs = 0;
          shouldSendRealAudio = !!wsPttActive;
          gateState = shouldSendRealAudio ? 'OPEN' : 'ZERO';
          if (shouldSendRealAudio && !isAiSpeaking) {{
            if (turnSpeechStartMs === 0) turnSpeechStartMs = nowMs;
            userSpeechConfirmed = true;
            tLastSpeechMs = nowMs;
            tGateZeroMs = 0;
            turnTtfaRecorded = false;
          }}
        }} else if (isOffGate) {{
          // Direct Clean mode: continuous clean PCM16 with peak-relative marker tracking (no zero-cut)
          preRollRing = [];
          preRollTotalMs = 0;
          gateState = 'DIRECT';
          shouldSendRealAudio = true;
          if (vadEnergy > openThreshold && !isAiSpeaking) {{
            if (!userSpeaking) {{
              turnSpeechStartMs = nowMs;
              userSpeechConfirmed = false;
              turnPeakEnergy = vadEnergy;
              tGateZeroMs = 0;
              tFirstAudioMs = 0;
              turnTtfaRecorded = false;
            }}
            userSpeaking = true;
            if (turnSpeechStartMs > 0 && (nowMs - turnSpeechStartMs) >= MIN_USER_SPEECH_FOR_WAIT_MS) {{
              userSpeechConfirmed = true;
            }}
            turnPeakEnergy = Math.max(turnPeakEnergy, vadEnergy);
            tLastSpeechMs = nowMs;
            lastSpeechMs = nowMs;
            lastGateSpeechMs = nowMs;
            quietSinceMs = 0;
            speechEndTs = 0;
            awaitingFirstAudioChunk = false;
          }} else if (userSpeaking && !isAiSpeaking) {{
            turnPeakEnergy = Math.max(turnPeakEnergy, vadEnergy);
            const spokeMsOff = (turnSpeechStartMs > 0) ? (nowMs - turnSpeechStartMs) : 0;
            if (spokeMsOff >= MIN_USER_SPEECH_FOR_WAIT_MS) userSpeechConfirmed = true;
            const releaseThrOff = (spokeMsOff > PEAK_RELEASE_MIN_SPEECH_MS)
              ? Math.max(holdThreshold, voiceNoiseFloor * 1.6, turnPeakEnergy * 0.22)
              : holdThreshold;
            if (vadEnergy < releaseThrOff) {{
              if (quietSinceMs === 0) quietSinceMs = nowMs;
              if ((nowMs - quietSinceMs) >= PEAK_RELEASE_QUIET_MS) {{
                if (userSpeechConfirmed) {{
                  tGateZeroMs = nowMs;
                  speechEndTs = tLastSpeechMs || nowMs;
                  awaitingFirstAudioChunk = true;
                }} else {{
                  tLastSpeechMs = 0;
                  tGateZeroMs = 0;
                  speechEndTs = 0;
                  awaitingFirstAudioChunk = false;
                }}
                userSpeaking = false;
                turnPeakEnergy = 0;
                turnSpeechStartMs = 0;
                quietSinceMs = 0;
              }}
            }} else {{
              tLastSpeechMs = nowMs;
              lastSpeechMs = nowMs;
              lastGateSpeechMs = nowMs;
              quietSinceMs = 0;
            }}
          }}
        }} else if (calibratingUntilTs > 0) {{
          gateState = 'ZERO';
          shouldSendRealAudio = false;
        }} else if (gateState === 'ZERO' || gateState === 'DIRECT') {{
          gateState = 'ZERO';
          if (vadEnergy > openThreshold) {{
            gateState = 'OPEN';
            flushRingNow = true;
            turnSpeechStartMs = nowMs;
            userSpeechConfirmed = false;
            turnPeakEnergy = vadEnergy;
            quietSinceMs = 0;
            tLastSpeechMs = nowMs;
            tGateZeroMs = 0;
            tFirstAudioMs = 0;
            lastGateSpeechMs = nowMs;
            lastSpeechMs = nowMs;
            speechStartTs = nowMs;
            ttfaVoiceDropTs = 0;
            speechEndTs = 0;
            awaitingFirstAudioChunk = false;
            turnTtfaRecorded = false;
            userSpeaking = true;
            shouldSendRealAudio = true;
          }} else {{
            shouldSendRealAudio = false;
            preRollRing.push({{ pcm: pcmF32, ms: chunkMs }});
            preRollTotalMs += chunkMs;
            while (preRollTotalMs > (activePreRollMs + 15) && preRollRing.length > 1) {{
              const dropped = preRollRing.shift();
              preRollTotalMs -= (dropped ? dropped.ms : 0);
            }}
          }}
        }} else {{
          // gateState === 'OPEN' -> Peak-Relative End-of-Turn Release after 300ms quiet (no 5s room-noise hold!)
          turnPeakEnergy = Math.max(turnPeakEnergy, vadEnergy);
          if (turnSpeechStartMs === 0) turnSpeechStartMs = nowMs;
          const spokeMs = nowMs - turnSpeechStartMs;
          if (spokeMs >= MIN_USER_SPEECH_FOR_WAIT_MS) userSpeechConfirmed = true;
          const peakDropThreshold = (spokeMs > PEAK_RELEASE_MIN_SPEECH_MS)
            ? Math.max(holdThreshold, voiceNoiseFloor * 1.6, turnPeakEnergy * 0.22)
            : holdThreshold;
          if (vadEnergy >= peakDropThreshold) {{
            tLastSpeechMs = nowMs;
            lastGateSpeechMs = nowMs;
            lastSpeechMs = nowMs;
            quietSinceMs = 0;
            ttfaVoiceDropTs = 0;
            speechEndTs = 0;
            awaitingFirstAudioChunk = false;
            shouldSendRealAudio = true;
          }} else {{
            if (quietSinceMs === 0) {{
              quietSinceMs = nowMs;
            }}
            if ((nowMs - quietSinceMs) < PEAK_RELEASE_QUIET_MS) {{
              shouldSendRealAudio = true;
            }} else {{
              // 300ms Peak-Relative quiet reached -> 15ms soft fade-out & Digital-Zero (0) immediately!
              sendChunkF32 = applyFadeOutSamples(pcmF32, activeFadeSamples);
              shouldSendRealAudio = true;
              gateState = 'ZERO';
              if (userSpeechConfirmed) {{
                tGateZeroMs = nowMs;
                speechEndTs = tLastSpeechMs || nowMs;
                awaitingFirstAudioChunk = true;
              }} else {{
                tLastSpeechMs = 0;
                tGateZeroMs = 0;
                speechEndTs = 0;
                awaitingFirstAudioChunk = false;
              }}
              userSpeaking = false;
              turnPeakEnergy = 0;
              turnSpeechStartMs = 0;
              quietSinceMs = 0;
            }}
          }}
        }}

        // True Raw Mic Level bar: light gray/soft blue before Gate opens -> bright green when transmitting speech
        const gateActiveGreen = isOffGate
          ? (vadEnergy > openThreshold || userSpeaking)
          : (gateState === 'OPEN' || shouldSendRealAudio);
        if (micLevelFillEl) {{
          const barPct = computeLogDbPercent(Math.max(curRms, voiceEnergy));
          micLevelFillEl.style.width = barPct + '%';
          micLevelFillEl.classList.toggle('gate-open', gateActiveGreen);
          micLevelFillEl.classList.toggle('gate-zero', !gateActiveGreen);
        }}
        if (!isAiSpeaking) {{
          animateOrbLevel(gateActiveGreen ? Math.min(1, Math.max(voiceEnergy, curRms) * 5.0) : Math.min(0.18, curRms * 2.5));
        }}

        if (LiveWsController.isReady()) {{
          if (flushRingNow && preRollRing.length > 0) {{
            for (let p = 0; p < preRollRing.length; p++) {{
              sendWsAudioB64(encode16kFloatToInt16LeBase64(preRollRing[p].pcm));
            }}
            preRollRing = [];
            preRollTotalMs = 0;
          }}
          const outB64 = shouldSendRealAudio
            ? encode16kFloatToInt16LeBase64(sendChunkF32)
            : makeDigitalZeroB64(pcmF32.length);
          sendWsAudioB64(outB64);
        }} else if (flushRingNow) {{
          preRollRing = [];
          preRollTotalMs = 0;
        }}
        updateMicDiagUI(false);
      }}

      function disconnectMicNodesOnly() {{
        if (workletWatchdogTimer) {{
          clearTimeout(workletWatchdogTimer);
          workletWatchdogTimer = null;
        }}
        if (micCaptureNode) {{
          try {{ micCaptureNode.disconnect(); }} catch (e) {{}}
          try {{ if (micCaptureNode.port) micCaptureNode.port.onmessage = null; }} catch (e) {{}}
          micCaptureNode = null;
        }}
        if (scriptCaptureProcessor) {{
          try {{ scriptCaptureProcessor.disconnect(); scriptCaptureProcessor.onaudioprocess = null; }} catch (e) {{}}
          scriptCaptureProcessor = null;
        }}
        if (highpassFilter) {{
          try {{ highpassFilter.disconnect(); }} catch (e) {{}}
          highpassFilter = null;
        }}
        if (lowpassFilter) {{
          try {{ lowpassFilter.disconnect(); }} catch (e) {{}}
          lowpassFilter = null;
        }}
        if (voiceBandFilter) {{
          try {{ voiceBandFilter.disconnect(); }} catch (e) {{}}
          voiceBandFilter = null;
        }}
        if (vadAnalyser) {{
          try {{ vadAnalyser.disconnect(); }} catch (e) {{}}
          vadAnalyser = null;
        }}
        vadTimeDomainBuf = null;
        if (micSource) {{
          try {{ micSource.disconnect(); }} catch (e) {{}}
          micSource = null;
        }}
        if (silentSinkGain) {{
          try {{ silentSinkGain.disconnect(); }} catch (e) {{}}
          silentSinkGain = null;
        }}
      }}

      function attachScriptProcessorFallback(ctx, actualRate) {{
        if (!ctx || !lowpassFilter || !silentSinkGain || typeof ctx.createScriptProcessor !== 'function') return false;
        if (scriptCaptureProcessor) return true;
        micEngineLabel = 'ScriptProcessor';
        updateMicDiagUI(true);
        scriptCaptureProcessor = ctx.createScriptProcessor(2048, 1, 1);
        scriptCaptureProcessor.onaudioprocess = function(ev) {{
          if (isEnded || !isCallActive || callEngineMode !== 'ws') return;
          const ch = ev.inputBuffer.getChannelData(0);
          const f32 = downsampleTo16kFloat32(ch, actualRate);
          if (f32.length > 0) {{
            handleCaptured16kFloatChunk(f32);
          }}
        }};
        lowpassFilter.connect(scriptCaptureProcessor);
        scriptCaptureProcessor.connect(silentSinkGain);
        silentSinkGain.connect(ctx.destination);
        return true;
      }}

      // Setup Unclipped Full-Duplex 16kHz Mic Capture (80ms Worklet + 500ms Watchdog -> ScriptProcessor)
      async function initCaptureEngine(forceReattach) {{
        const ctx = getSharedAudioCtx();
        if (!ctx) return false;

        if (!forceReattach && micStream && (micCaptureNode || scriptCaptureProcessor)) {{
          const curTracks = micStream.getAudioTracks();
          if (curTracks && curTracks.length > 0 && curTracks[0].readyState === 'live' && curTracks[0].enabled) {{
            lastNonZeroMicTs = performance.now();
            return true;
          }}
        }}

        disconnectMicNodesOnly();
        if (micStream) {{
          try {{ micStream.getTracks().forEach(function(t) {{ t.stop(); }}); }} catch (e) {{}}
          micStream = null;
        }}

        try {{
          try {{
            micStream = await navigator.mediaDevices.getUserMedia(buildMicAudioConstraints());
          }} catch (devErr) {{
            if (selectedMicDeviceId && devErr && (devErr.name === 'OverconstrainedError' || devErr.name === 'NotFoundError')) {{
              micStream = await navigator.mediaDevices.getUserMedia(buildMicAudioConstraints(''));
            }} else {{
              throw devErr;
            }}
          }}
          const aTracks = micStream.getAudioTracks();
          if (!aTracks || aTracks.length === 0 || aTracks[0].readyState !== 'live' || !aTracks[0].enabled) {{
            throw new Error('MicTrackNotLive');
          }}
          if (aTracks[0].muted) {{
            await new Promise(function(r) {{ setTimeout(r, 250); }});
            if (aTracks[0].muted) {{
              try {{ aTracks.forEach(function(t) {{ t.stop(); }}); }} catch (e) {{}}
              micStream = null;
              showAlert('⚠️ មីក្រូហ្វូនត្រូវបានបិទដោយប្រព័ន្ធ! សូមបើក Microphone Permission ក្នុង Telegram Settings ឬប្ដូរទៅ 🎯 សំឡេងខ្មែរច្បាស់ (HD)។', true);
              return false;
            }}
          }}
          activeMicLabel = aTracks[0].label || 'Default';
          refreshMicDeviceList();
          hideAlert();
          lastNonZeroMicTs = performance.now();
        }} catch (err) {{
          setConnectionDot('disconnected');
          setStatus('មិនទាន់អនុញ្ញាតមីក្រូហ្វូន', 'សូមបើកសិទ្ធិមីក្រូហ្វូនក្នុង Telegram Settings ដើម្បីនិយាយ។');
          showAlert('⚠️ មីក្រូហ្វូនមិនទាន់មានសិទ្ធិ៖ សូមអនុញ្ញាត Microphone រួចចុច «🔄 ភ្ជាប់ឡើងវិញ»!', true);
          setReconnectVisible(true);
          return false;
        }}

        if (ctx.state === 'suspended') {{
          await ctx.resume().catch(function() {{}});
        }}
        const actualRate = ctx.sampleRate || 48000;
        micSampleRateHz = actualRate;
        workletFramesSeen = 0;

        micSource = ctx.createMediaStreamSource(micStream);
        highpassFilter = ctx.createBiquadFilter();
        highpassFilter.type = 'highpass';
        highpassFilter.frequency.value = 85;
        highpassFilter.Q.value = 0.707;
        lowpassFilter = ctx.createBiquadFilter();
        lowpassFilter.type = 'lowpass';
        lowpassFilter.frequency.value = Math.min(7200, Math.floor(actualRate * 0.45));
        lowpassFilter.Q.value = 0.707;
        micSource.connect(highpassFilter);
        highpassFilter.connect(lowpassFilter);

        // Separate Wider Voice-Band VAD Analysis Branch (preserves soft Khmer consonants + warm low vowels)
        voiceBandFilter = ctx.createBiquadFilter();
        voiceBandFilter.type = 'bandpass';
        voiceBandFilter.frequency.value = 1200;
        voiceBandFilter.Q.value = 0.55;
        vadAnalyser = ctx.createAnalyser();
        vadAnalyser.fftSize = 512;
        vadTimeDomainBuf = new Float32Array(vadAnalyser.fftSize);
        micSource.connect(voiceBandFilter);
        voiceBandFilter.connect(vadAnalyser);

        silentSinkGain = ctx.createGain();
        silentSinkGain.gain.value = 0.00001;
        recalibrateRoomNoise();

        let workletReady = false;
        if (ctx.audioWorklet && typeof ctx.audioWorklet.addModule === 'function') {{
          const captureWorkletCode = `
            class PcmCaptureProcessor extends AudioWorkletProcessor {{
              constructor(options) {{
                super();
                this.inputRate = (options && options.processorOptions && options.processorOptions.actualSampleRate) || sampleRate || 48000;
                this.targetRate = 16000;
                this.inChunkLen = Math.max(1024, Math.round(this.inputRate * 0.08)); // 80ms = 1280 samples @ 16kHz
                this.inBuf = new Float32Array(this.inChunkLen);
                this.inPos = 0;
              }}
              process(inputs) {{
                const input = inputs[0];
                if (!input || !input[0] || input[0].length === 0) return true;
                const ch = input[0];
                let idx = 0;
                while (idx < ch.length) {{
                  const take = Math.min(ch.length - idx, this.inChunkLen - this.inPos);
                  this.inBuf.set(ch.subarray(idx, idx + take), this.inPos);
                  this.inPos += take;
                  idx += take;
                  if (this.inPos >= this.inChunkLen) {{
                    const srcLen = this.inChunkLen;
                    const ratio = this.inputRate / this.targetRate;
                    const outLength = Math.floor(srcLen / ratio);
                    const outF32 = new Float32Array(outLength);
                    for (let i = 0; i < outLength; i++) {{
                      const start = Math.floor(i * ratio);
                      const end = Math.min(srcLen, Math.floor((i + 1) * ratio));
                      let sum = 0;
                      let count = 0;
                      for (let j = start; j < end; j++) {{
                        sum += (this.inBuf[j] || 0);
                        count++;
                      }}
                      outF32[i] = count > 0 ? (sum / count) : (this.inBuf[Math.min(srcLen - 1, start)] || 0);
                    }}
                    this.port.postMessage({{ pcm16k: outF32 }}, [outF32.buffer]);
                    this.inPos = 0;
                  }}
                }}
                return true;
              }}
            }}
            registerProcessor('pcm-capture-processor', PcmCaptureProcessor);
          `;
          const blob = new Blob([captureWorkletCode], {{ type: 'application/javascript' }});
          const url = URL.createObjectURL(blob);
          try {{
            await ctx.audioWorklet.addModule(url);
            micCaptureNode = new AudioWorkletNode(ctx, 'pcm-capture-processor', {{
              numberOfInputs: 1,
              numberOfOutputs: 1,
              outputChannelCount: [1],
              processorOptions: {{ actualSampleRate: actualRate }}
            }});
            lowpassFilter.connect(micCaptureNode);
            micCaptureNode.connect(silentSinkGain);
            silentSinkGain.connect(ctx.destination);
            micEngineLabel = 'Worklet';
            updateMicDiagUI(true);
            micCaptureNode.port.onmessage = function(ev) {{
              workletFramesSeen++;
              if (ev && ev.data && ev.data.pcm16k) {{
                handleCaptured16kFloatChunk(ev.data.pcm16k);
              }}
            }};
            workletReady = true;

            // 500ms Worklet Watchdog -> fallback to ScriptProcessorNode(2048) if WebView stalls
            workletWatchdogTimer = setTimeout(function() {{
              workletWatchdogTimer = null;
              if (isEnded || !isCallActive || callEngineMode !== 'ws') return;
              if (workletFramesSeen === 0) {{
                if (micCaptureNode) {{
                  try {{ micCaptureNode.disconnect(); }} catch (e) {{}}
                  try {{ if (micCaptureNode.port) micCaptureNode.port.onmessage = null; }} catch (e) {{}}
                  micCaptureNode = null;
                }}
                attachScriptProcessorFallback(ctx, actualRate);
              }}
            }}, WORKLET_WATCHDOG_MS);
          }} catch (wkErr) {{
            micCaptureNode = null;
            workletReady = false;
          }} finally {{
            URL.revokeObjectURL(url);
          }}
        }}

        if (!workletReady) {{
          attachScriptProcessorFallback(ctx, actualRate);
        }}

        return true;
      }}

      async function fetchLiveToken(forceRefresh, failedKeyHash, failReason) {{
        if (!forceRefresh && !failedKeyHash && window.__LIVE_TOKEN_PROMISE__) {{
          const prefetched = await window.__LIVE_TOKEN_PROMISE__;
          window.__LIVE_TOKEN_PROMISE__ = null;
          if (prefetched && prefetched.ok && prefetched.data && prefetched.data.ok) {{
            return prefetched.data;
          }}
        }}
        const fetchOpts = {{
          method: 'POST',
          cache: 'no-store',
          headers: buildLiveAuthHeaders({{ 'Content-Type': 'application/json' }})
        }};
        if (failedKeyHash) {{
          fetchOpts.body = JSON.stringify({{
            failed_key: failedKeyHash,
            reason: failReason || 'ws_error'
          }});
        }}
        const resp = await fetch('/api/live-token', fetchOpts);
        const data = await resp.json();
        if (!resp.ok || !data.ok) {{
          const err = new Error(data.error || 'មិនអាចបង្កើត Live Token បានទេ');
          if (data && data.exhausted) err.exhausted = true;
          throw err;
        }}
        return data;
      }}

      function updateSubtitleDisplay(role, txt) {{
        const rawStr = String(txt || '');
        const hasForeignHallucination = /[\\u4E00-\\u9FFF\\u3040-\\u30FF\\u0900-\\u097F\\u0E00-\\u0E7F]/.test(rawStr);
        if (role === 'user' && btnSwitchHdHint) {{
          btnSwitchHdHint.style.display = hasForeignHallucination ? 'block' : 'none';
        }}
        const cleanRaw = cleanSubtitleTextJs(rawStr);
        const clean = (cleanRaw.length > 600) ? ('…' + cleanRaw.slice(-600)) : cleanRaw;
        if (role === 'user') {{
          setUserSubtitleText(clean || (hasForeignHallucination ? '(ស្ដាប់ច្រឡំភាសា)' : '...'), false);
        }} else if (role === 'ai' && subAiEl) {{
          if (!clean) return;
          subAiEl.textContent = '🤖 ចម្លើយ៖ ' + clean;
        }}
        if (subBodyEl) {{
          subBodyEl.scrollTop = subBodyEl.scrollHeight;
        }}
      }}

      function handleLiveServerMessage(msg) {{
        const sc = msg.serverContent;
        if (!sc) return;

        const inTr = sc.inputTranscription || msg.inputTranscription;
        if (inTr && inTr.text) {{
          curTurnUserText = (curTurnUserText + ' ' + inTr.text).trim();
          updateSubtitleDisplay('user', curTurnUserText);
        }}
        const outTr = sc.outputTranscription || msg.outputTranscription;
        if (outTr && outTr.text) {{
          if (!usedOutputTranscriptionThisTurn) {{
            usedOutputTranscriptionThisTurn = true;
            curTurnAiText = '';
          }}
          curTurnAiText = (curTurnAiText + ' ' + outTr.text).trim();
          updateSubtitleDisplay('ai', curTurnAiText);
        }}

        // Instant Barge-in / Interrupt: stop all active playback & reset nextPlayTime = 0
        if (sc.interrupted === true) {{
          stopAiPlayback(false);
          return;
        }}

        if (sc.modelTurn && Array.isArray(sc.modelTurn.parts)) {{
          for (const part of sc.modelTurn.parts) {{
            if (part.thought === true) {{
              continue;
            }}
            if (part.inlineData && part.inlineData.data) {{
              const mt = (part.inlineData.mimeType || '').toLowerCase();
              if (!mt || mt.startsWith('audio/pcm') || mt.startsWith('audio/')) {{
                enqueuePcm24k(part.inlineData.data, activeSessionId);
              }}
            }} else if (part.text && !outTr && !usedOutputTranscriptionThisTurn) {{
              const pTxt = String(part.text).trim();
              if (pTxt && !/^\\*\\*[A-Za-z]/.test(pTxt)) {{
                curTurnAiText = (curTurnAiText + ' ' + pTxt).trim();
                updateSubtitleDisplay('ai', curTurnAiText);
              }}
            }}
          }}
        }}

        if (sc.turnComplete === true) {{
          if (curTurnEndSpeechTs > 0) {{
            const tMs = Math.round(Date.now() - curTurnEndSpeechTs);
            if (tMs > 0 && tMs < MAX_VALID_TURN_MS) {{
              lastMeasuredTurnMs = tMs;
              updateLatencyBadge(lastWaitMs, lastMeasuredTurnMs, lastGateHoldMs, lastSrvMs);
            }}
          }}
          wsCompletedTurns++;
          const uTurnClean = cleanSubtitleTextJs(curTurnUserText).slice(-140);
          const aTurnClean = cleanSubtitleTextJs(curTurnAiText).slice(-160);
          if (uTurnClean || aTurnClean) {{
            wsSubtitleTurns.push({{ user: uTurnClean, ai: aTurnClean }});
            while (wsSubtitleTurns.length > MAX_SUBTITLE_TURNS) {{
              wsSubtitleTurns.shift();
            }}
            const recentSlices = wsSubtitleTurns.slice(-2).map(function(t) {{
              return (t.user ? ('Q: ' + t.user + ' ') : '') + (t.ai ? ('A: ' + t.ai) : '');
            }});
            wsCarryoverSummary = recentSlices.join(' | ').trim().slice(-220);
          }}
          usedOutputTranscriptionThisTurn = false;
          turnServerComplete = true;
          speechStartTs = 0;
          speechEndTs = 0;
          ttfaVoiceDropTs = 0;
          lastSpeechMs = 0;
          curTurnEndSpeechTs = 0;
          tLastSpeechMs = 0;
          tGateZeroMs = 0;
          tFirstAudioMs = 0;
          turnPeakEnergy = 0;
          turnSpeechStartMs = 0;
          quietSinceMs = 0;
          gateState = (noiseGateLevel === 'off') ? 'DIRECT' : 'ZERO';
          userSpeaking = false;
          preRollRing = [];
          preRollTotalMs = 0;
          awaitingFirstAudioChunk = false;
          turnTtfaRecorded = false;
          curTurnUserText = '';
          curTurnAiText = '';
          if (sharedAudioCtx && sharedAudioCtx.state === 'suspended') {{
            sharedAudioCtx.resume().catch(function() {{}});
          }}
          flushPlaybackCoalesceBuffer(true, activeSessionId);
          updateMicDiagUI(true);
          if (activePlaybackSources.size === 0 && pcmCoalesceSamples === 0) {{
            maybeRotateWsSessionIfIdle();
          }}
        }}
      }}

      const LiveWsController = {{
        isReady: function() {{
          return !isEnded && isCallActive && callEngineMode === 'ws' && isSetupComplete && !isMuted && !!ws && ws.readyState === WebSocket.OPEN;
        }},
        clearConnectTimeout: function() {{
          if (connectTimeoutTimer) {{
            clearTimeout(connectTimeoutTimer);
            connectTimeoutTimer = null;
          }}
        }},
        closeSocketOnly: function(code, reason) {{
          LiveWsController.clearConnectTimeout();
          isSetupComplete = false;
          setupCompleteEpochMs = 0;
          if (ws) {{
            try {{
              ws.onopen = null;
              ws.onmessage = null;
              ws.onerror = null;
              ws.onclose = null;
              ws.close(code || 1000, reason || 'CloseWs');
            }} catch (e) {{}}
            ws = null;
          }}
          activeWsCount = 0;
        }},
        stop: function() {{
          activeSessionId++;
          wsGeneration++;
          wsPttActive = false;
          gateState = (noiseGateLevel === 'off') ? 'DIRECT' : 'ZERO';
          preRollRing = [];
          preRollTotalMs = 0;
          cleanupAllAudioAndSockets('LiveWsStop');
          stopSessionDurationTimer(false);
          turnOffCamera();
          disconnectMicNodesOnly();
          if (micStream) {{
            try {{ micStream.getTracks().forEach(function(t) {{ t.stop(); }}); }} catch (e) {{}}
            micStream = null;
          }}
          updateMicDiagUI(true);
        }},
        failAndStop: function(errLabel) {{
          LiveWsController.closeSocketOnly(1000, 'StoppedOnError');
          stopSessionDurationTimer(false);
          setConnectionDot('disconnected');
          setReconnectVisible(true);
          setStatus(
            'តភ្ជាប់ Live មិនបាន (' + errLabel + ')',
            'ចុច «🔄 ភ្ជាប់ឡើងវិញ» ឬប្ដូរទៅ «🎯 សំឡេងខ្មែរច្បាស់ (HD)»',
            'state-muted'
          );
          showAlert('⚠️ ' + errLabel + ' — មិនអាចតភ្ជាប់ Live WebSocket បានទេ។ សូមសាក «🎯 សំឡេងខ្មែរច្បាស់ (HD)» ឬចុចភ្ជាប់ឡើងវិញ។', true);
        }},
        buildSetupPayload: function(fullModel, selectedVoice, instructionText) {{
          const genCfg = {{
            responseModalities: ['AUDIO'],
            speechConfig: {{
              voiceConfig: {{
                prebuiltVoiceConfig: {{
                  voiceName: selectedVoice
                }}
              }}
            }}
          }};
          if (allowThinkingConfig) {{
            genCfg.thinkingConfig = {{ thinkingBudget: 0 }};
          }}
          const setupObj = {{
            model: fullModel,
            generationConfig: genCfg,
            systemInstruction: {{
              parts: [{{ text: instructionText }}]
            }},
            inputAudioTranscription: {{}},
            outputAudioTranscription: {{}}
          }};
          if (allowCompressionConfig) {{
            setupObj.contextWindowCompression = {{ slidingWindow: {{}} }};
          }}
          if (allowRealtimeInputConfig) {{
            setupObj.realtimeInputConfig = {{
              automaticActivityDetection: {{
                disabled: false,
                startOfSpeechSensitivity: 'START_SENSITIVITY_HIGH',
                endOfSpeechSensitivity: 'END_SENSITIVITY_HIGH',
                prefixPaddingMs: 180,
                silenceDurationMs: 300
              }}
            }};
          }}
          return JSON.stringify({{ setup: setupObj }});
        }},
        connectAttempt: async function(attemptIdx, failedKeyHash, failReason, retried1007) {{
          if (isEnded || !isCallActive || callEngineMode !== 'ws') return;
          const mySid = ++activeSessionId;
          cleanupAllAudioAndSockets('NewConnectAttempt');
          wsGeneration++;
          const myGen = wsGeneration;

          stopSessionDurationTimer(!wsIsRotating);
          setReconnectVisible(false);
          setConnectionDot('connecting');
          setStatus(
            'កំពុងភ្ជាប់...',
            attemptIdx > 0
              ? ('កំពុងសាក API Key ទី ' + (attemptIdx + 1) + '/' + MAX_CONNECT_KEYS + ' (< 4s)...')
              : 'កំពុងភ្ជាប់ផ្ទាល់ទៅ Gemini Live (< 1.5s)...'
          );

          let micOk = false;
          try {{
            const reuseSameKey = !!retried1007 && !!tokenInfo;
            const forceNewTok = (attemptIdx > 0 || !!failedKeyHash);
            const results = await Promise.all([
              initCaptureEngine(false),
              initPlaybackEngine(),
              reuseSameKey
                ? Promise.resolve(tokenInfo)
                : fetchLiveToken(forceNewTok, failedKeyHash || '', failReason || '')
            ]);
            micOk = results[0] && results[1];
            tokenInfo = results[2];
          }} catch (err) {{
            if (mySid !== activeSessionId || myGen !== wsGeneration || isEnded || callEngineMode !== 'ws') return;
            LiveWsController.failAndStop((err && err.exhausted) ? 'WS 429 (Quota Exhausted)' : ((err && err.message) ? err.message : 'Token Error'));
            return;
          }}
          if (mySid !== activeSessionId || myGen !== wsGeneration || isEnded || callEngineMode !== 'ws' || !micOk || !tokenInfo || !tokenInfo.wsUrl) return;

          const chosenModel = (tokenInfo.model || PRIMARY_LIVE_MODEL).replace(/^models\\//, '');
          const fullModel = 'models/' + chosenModel;
          const selectedVoice = (voiceSelect && voiceSelect.value) ? voiceSelect.value : 'Aoede';
          const selectedPersona = (personaSelect && personaSelect.value) ? personaSelect.value : 'auto';
          const instructionText = buildSystemInstruction(selectedPersona, selectedVoice);
          const curKeyHash = tokenInfo.keyHash || '';
          updateModelBadge(chosenModel);

          let socket = null;
          try {{
            socket = new WebSocket(tokenInfo.wsUrl);
            activeWsCount = 1;
          }} catch (err) {{
            activeWsCount = 0;
            LiveWsController.failAndStop('WS Init Error');
            return;
          }}
          ws = socket;

          // Hard 4-second connect timeout -> rotate to next API key (max 3 keys)
          connectTimeoutTimer = setTimeout(function() {{
            if (mySid !== activeSessionId || ws !== socket || wsGeneration !== myGen || isSetupComplete || isEnded || callEngineMode !== 'ws') return;
            LiveWsController.closeSocketOnly(4000, 'Timeout4s');
            if ((attemptIdx + 1) < MAX_CONNECT_KEYS) {{
              LiveWsController.connectAttempt(attemptIdx + 1, curKeyHash, 'handshake_timeout_4s', false);
            }} else {{
              LiveWsController.failAndStop('Timeout 4s (WS)');
            }}
          }}, CONNECT_TIMEOUT_MS);

          socket.onopen = function() {{
            if (mySid !== activeSessionId || ws !== socket || wsGeneration !== myGen || isEnded || callEngineMode !== 'ws') return;
            hideAlert();
            try {{
              socket.send(LiveWsController.buildSetupPayload(fullModel, selectedVoice, instructionText));
            }} catch (e) {{
              LiveWsController.closeSocketOnly(1006, 'SetupSendFailed');
              if ((attemptIdx + 1) < MAX_CONNECT_KEYS) {{
                LiveWsController.connectAttempt(attemptIdx + 1, curKeyHash, 'setup_send_failed', false);
              }} else {{
                LiveWsController.failAndStop('WS 1006 Setup Failed');
              }}
            }}
          }};

          socket.onmessage = async function(event) {{
            if (mySid !== activeSessionId || ws !== socket || wsGeneration !== myGen || isEnded || callEngineMode !== 'ws') return;
            try {{
              let rawText = event.data;
              if (rawText instanceof Blob) {{
                rawText = await rawText.text();
              }} else if (rawText instanceof ArrayBuffer) {{
                rawText = new TextDecoder('utf-8').decode(rawText);
              }}
              if (mySid !== activeSessionId || ws !== socket || wsGeneration !== myGen) return;
              const msg = JSON.parse(rawText);

              if (msg.setupComplete) {{
                LiveWsController.clearConnectTimeout();
                isSetupComplete = true;
                setupCompleteEpochMs = Date.now();
                lastNonZeroMicTs = performance.now();
                wsSessionConnectedAtMs = Date.now();
                const rotatedCleanly = !!wsIsRotating;
                wsIsRotating = false;
                if (rotatedCleanly) {{
                  wsCompletedTurns = 0;
                }}
                speechStartTs = 0;
                speechEndTs = 0;
                ttfaVoiceDropTs = 0;
                lastSpeechMs = 0;
                curTurnEndSpeechTs = 0;
                tLastSpeechMs = 0;
                tGateZeroMs = 0;
                tFirstAudioMs = 0;
                turnPeakEnergy = 0;
                turnSpeechStartMs = 0;
                userSpeechConfirmed = false;
                quietSinceMs = 0;
                gateState = (noiseGateLevel === 'off') ? 'DIRECT' : 'ZERO';
                userSpeaking = false;
                preRollRing = [];
                preRollTotalMs = 0;
                awaitingFirstAudioChunk = false;
                turnTtfaRecorded = false;
                turnAudioScheduled = false;
                turnServerComplete = false;
                underrunCount = 0;
                adaptivePreBufferSec = DEFAULT_PLAYBACK_JITTER_BUFFER_SEC;
                setConnectionDot('connected');
                setReconnectVisible(false);
                updateModelBadge(chosenModel);
                if (!rotatedCleanly || !sessionStartEpochMs) {{
                  startSessionDurationTimer();
                }}
                acquireWakeLock();
                if (!isMuted) {{
                  if (pendingPersonaNotice) {{
                    const switchedName = pendingPersonaNotice;
                    pendingPersonaNotice = '';
                    setStatus('បានប្ដូរតួនាទីរួចរាល់', '🎭 ' + switchedName + ' — និយាយមកបានភ្លាមៗ!', 'state-listening');
                  }} else if (rotatedCleanly) {{
                    setStatus('កំពុងស្ដាប់...', '♻️ កែសម្រួលការតភ្ជាប់ឱ្យរហ័ស — និយាយបន្តបានភ្លាមៗ', 'state-listening');
                  }} else if (wsTalkMode === 'ptt') {{
                    setStatus('🎙️ ចុចនិយាយ (Fast-Turn)', 'ចុច ឬសង្កត់ «🎙️ ចុចនិយាយ» ដើម្បីនិយាយ រួចលែងដើម្បីឱ្យ AI តបភ្លាមៗ', 'state-listening');
                  }} else {{
                    setStatus('កំពុងស្ដាប់...', '🟢 v13.0 PureKhmer-Num (Live WS Think0 ON) — និយាយជាខ្មែរបានភ្លាមៗ', 'state-listening');
                  }}
                }}
                updateMicDiagUI(true);
                if (isCameraOn) {{
                  sendCameraFrame(true);
                }}
                return;
              }}

              handleLiveServerMessage(msg);
            }} catch (e) {{}}
          }};

          socket.onerror = function() {{}};

          socket.onclose = function(ev) {{
            if (mySid !== activeSessionId || ws !== socket || wsGeneration !== myGen || isEnded || callEngineMode !== 'ws') return;
            LiveWsController.clearConnectTimeout();
            const wasReady = isSetupComplete;
            isSetupComplete = false;
            setupCompleteEpochMs = 0;
            ws = null;
            activeWsCount = 0;
            stopAiPlayback(false);
            if (isCameraOn) updateCameraBadgeUI(false);

            const closeCode = (ev && typeof ev.code === 'number') ? ev.code : 1006;
            const closeReason = String((ev && ev.reason) || '');
            if (closeCode === 1000) return;

            // Auto-Fallback on Close 1007: transparently record reason & strip offending setup field cleanly
            if (!wasReady && closeCode === 1007) {{
              last1007Reason = closeReason ? closeReason.replace(/\\s+/g, ' ').trim().slice(0, 48) : '1007_rejected';
              const low1007 = last1007Reason.toLowerCase();
              if (allowCompressionConfig && (low1007.indexOf('compression') !== -1 || low1007.indexOf('sliding') !== -1)) {{
                allowCompressionConfig = false;
                updateMicDiagUI(true);
                LiveWsController.connectAttempt(attemptIdx, '', '1007_strip_compression', true);
                return;
              }}
              if (allowThinkingConfig && low1007.indexOf('thinking') !== -1) {{
                allowThinkingConfig = false;
                updateMicDiagUI(true);
                LiveWsController.connectAttempt(attemptIdx, '', '1007_strip_thinking', true);
                return;
              }}
              if (allowRealtimeInputConfig) {{
                allowRealtimeInputConfig = false;
                updateMicDiagUI(true);
                LiveWsController.connectAttempt(attemptIdx, '', '1007_strip_vad', true);
                return;
              }}
              if (allowCompressionConfig) {{
                allowCompressionConfig = false;
                updateMicDiagUI(true);
                LiveWsController.connectAttempt(attemptIdx, '', '1007_strip_compression', true);
                return;
              }}
              if (allowThinkingConfig) {{
                allowThinkingConfig = false;
                updateMicDiagUI(true);
                LiveWsController.connectAttempt(attemptIdx, '', '1007_strip_thinking', true);
                return;
              }}
            }}

            if (!wasReady) {{
              if ((attemptIdx + 1) < MAX_CONNECT_KEYS) {{
                const errHint = closeReason || ('WS_' + closeCode);
                LiveWsController.connectAttempt(attemptIdx + 1, curKeyHash, errHint, false);
              }} else {{
                LiveWsController.failAndStop('WS ' + closeCode + (closeReason ? (' (' + closeReason.slice(0, 48) + ')') : ''));
              }}
              return;
            }}

            // Mid-session unexpected close -> try fresh connect cleanly
            stopSessionDurationTimer(false);
            LiveWsController.connectAttempt(0, curKeyHash, 'WS_' + closeCode + '_' + closeReason, false);
          }};
        }},
        start: function() {{
          wsSessionConnectedAtMs = 0;
          wsCompletedTurns = 0;
          wsIsRotating = false;
          LiveWsController.connectAttempt(0, '', '', false);
        }}
      }};

      function rotateWsSessionCleanly() {{
        if (isEnded || !isCallActive || callEngineMode !== 'ws' || wsIsRotating) return;
        wsIsRotating = true;
        setStatus('♻️ កែសម្រួលការតភ្ជាប់...', '♻️ កែសម្រួលការតភ្ជាប់ឱ្យរហ័ស', 'state-connecting');
        stopAiPlayback(false);
        LiveWsController.closeSocketOnly(1000, 'ProactiveRotate');
        LiveWsController.connectAttempt(0, '', 'proactive_rotate', true);
      }}

      function maybeRotateWsSessionIfIdle() {{
        if (isEnded || !isCallActive || callEngineMode !== 'ws' || !isSetupComplete || wsIsRotating) return;
        if (isAiSpeaking || userSpeaking || wsPttActive) return;
        if (activePlaybackSources.size > 0 || pcmCoalesceSamples > 0) return;
        if (!wsSessionConnectedAtMs) return;
        const ageMs = Date.now() - wsSessionConnectedAtMs;
        if (ageMs >= WS_ROTATE_INTERVAL_MS || wsCompletedTurns >= WS_ROTATE_MAX_TURNS) {{
          rotateWsSessionCleanly();
        }}
      }}

      function manualReconnect() {{
        unlockMobileAudioGestureSync();
        isCallActive = true;
        isEnded = false;
        callEngineMode = 'ws';
        syncBottomControlsVisibility();
        activeSessionId++;
        cleanupAllAudioAndSockets('ManualReconnect');
        const prevKeyHash = (tokenInfo && tokenInfo.keyHash) ? tokenInfo.keyHash : '';
        LiveWsController.connectAttempt(0, prevKeyHash, 'manual_reconnect', false);
      }}

      btnReconnectPill.addEventListener('click', manualReconnect);
      btnReconnectDock.addEventListener('click', manualReconnect);

      // 1. Mute / Unmute Microphone
      btnMute.addEventListener('click', function() {{
        resumeAudioContexts();
        if (isEnded) {{
          manualReconnect();
          return;
        }}
        isMuted = !isMuted;
        if (isMuted) {{
          userSpeaking = false;
          wsPttActive = false;
          gateState = 'ZERO';
          preRollRing = [];
          preRollTotalMs = 0;
          speechEndTs = 0;
          awaitingFirstAudioChunk = false;
          syncWsTalkModeUI();
          btnMute.classList.add('muted');
          btnMute.textContent = '🔇';
          lblMute.textContent = 'បានបិទមីក្រូ';
          setStatus('បានបិទមីក្រូហ្វូន', 'ចុចប៊ូតុងមីក្រូហ្វូនដើម្បីបន្តនិយាយ', 'state-muted');
        }} else {{
          btnMute.classList.remove('muted');
          btnMute.textContent = '🎙️';
          lblMute.textContent = 'មីក្រូហ្វូន';
          if (isSetupComplete) {{
            setStatus('កំពុងស្ដាប់...', 'និយាយមកកាន់ Gemini Live បានគ្រប់ពេល', 'state-listening');
          }}
        }}
      }});

      // 2. Live Camera (iOS/Android Telegram WebView safe, separate stream from Mic, 1 FPS JPEG -> Gemini Live)
      function updateCameraBadgeUI(streamingNow) {{
        if (!camStreamBadgeEl) return;
        if (!isCameraOn) {{
          camStreamBadgeEl.classList.remove('visible', 'streaming');
          return;
        }}
        camStreamBadgeEl.classList.add('visible');
        if (streamingNow) {{
          camStreamBadgeEl.classList.add('streaming');
          camStreamBadgeEl.textContent = '📷 កំពុងបញ្ជូនរូបភាពទៅ AI';
        }} else {{
          camStreamBadgeEl.classList.remove('streaming');
          camStreamBadgeEl.textContent = '📷 កាមេរ៉ាបើក (កំពុងភ្ជាប់ AI...)';
        }}
      }}

      function stopCameraFrameLoop() {{
        if (camInterval) {{
          clearInterval(camInterval);
          camInterval = null;
        }}
      }}

      function stopCameraTracks() {{
        if (camStream) {{
          try {{
            camStream.getTracks().forEach(function(t) {{
              try {{ t.stop(); }} catch (e) {{}}
            }});
          }} catch (e) {{}}
          camStream = null;
        }}
        try {{
          cameraVideo.pause();
        }} catch (e) {{}}
        cameraVideo.srcObject = null;
      }}

      function turnOffCamera() {{
        isCameraOn = false;
        isEncodingCamFrame = false;
        lastCamFrameSentTs = 0;
        camFramesSent = 0;
        stopCameraFrameLoop();
        stopCameraTracks();
        if (btnCamera) btnCamera.classList.remove('active-toggle');
        if (lblCamera) lblCamera.textContent = 'កាមេរ៉ា';
        if (btnHdCamera) btnHdCamera.classList.remove('active-toggle');
        if (lblHdCamera) lblHdCamera.textContent = 'កាមេរ៉ា';
        cameraBox.classList.remove('active');
        cameraVideo.classList.remove('mirrored');
        if (liveOrbEl) liveOrbEl.style.display = 'flex';
        updateCameraBadgeUI(false);
      }}

      function captureCameraJpegBase64(maxWidth, quality) {{
        return new Promise(function(resolve) {{
          if (!isCameraOn || !cameraVideo || cameraVideo.readyState < 2 || !cameraVideo.videoWidth || !cameraVideo.videoHeight) {{
            resolve('');
            return;
          }}
          try {{
            const mw = maxWidth || 640;
            const q = quality || 0.78;
            const vw = cameraVideo.videoWidth;
            const vh = cameraVideo.videoHeight;
            const scale = Math.min(1, mw / Math.max(vw, vh));
            const tw = Math.max(1, Math.round(vw * scale));
            const th = Math.max(1, Math.round(vh * scale));
            if (cameraCanvas.width !== tw || cameraCanvas.height !== th) {{
              cameraCanvas.width = tw;
              cameraCanvas.height = th;
            }}
            const ctx = cameraCanvas.getContext('2d');
            if (!ctx) {{
              resolve('');
              return;
            }}
            ctx.drawImage(cameraVideo, 0, 0, tw, th);
            if (typeof cameraCanvas.toBlob === 'function') {{
              cameraCanvas.toBlob(function(blob) {{
                if (!blob) {{
                  resolve('');
                  return;
                }}
                blobToBase64(blob).then(function(b64) {{ resolve(b64 || ''); }}).catch(function() {{ resolve(''); }});
              }}, 'image/jpeg', q);
            }} else {{
              const dataUrl = cameraCanvas.toDataURL('image/jpeg', q);
              resolve(dataUrl.replace(/^data:image\\/jpeg;base64,/, ''));
            }}
          }} catch (e) {{
            resolve('');
          }}
        }});
      }}

      // WS Camera Stream Sender (512px JPEG quality 0.65 every 1.2s via mediaChunks)
      function sendCameraFrame(forceImmediate) {{
        if (!isCameraOn || isEnded || !isCallActive || callEngineMode !== 'ws' || isEncodingCamFrame) return;
        if (!isSetupComplete || !ws || ws.readyState !== WebSocket.OPEN) {{
          updateCameraBadgeUI(false);
          return;
        }}
        if (ws.bufferedAmount > CAM_WS_BACKPRESSURE_LIMIT_BYTES) return;
        const nowPerf = performance.now();
        if (!forceImmediate && (nowPerf - lastCamFrameSentTs) < CAM_WS_INTERVAL_MS) return;
        if (!cameraVideo || cameraVideo.readyState < 2 || !cameraVideo.videoWidth || !cameraVideo.videoHeight) return;

        isEncodingCamFrame = true;
        captureCameraJpegBase64(CAM_MAX_DIM, CAM_JPEG_QUALITY).then(function(b64) {{
          isEncodingCamFrame = false;
          if (!b64 || b64.length <= 32) return;
          if (!isCameraOn || isEnded || !isCallActive || callEngineMode !== 'ws' || !isSetupComplete || !ws || ws.readyState !== WebSocket.OPEN) return;
          if (ws.bufferedAmount > CAM_WS_BACKPRESSURE_LIMIT_BYTES) return;
          try {{
            ws.send(JSON.stringify({{
              realtimeInput: {{
                mediaChunks: [{{
                  mimeType: 'image/jpeg',
                  data: b64
                }}]
              }}
            }}));
            lastCamFrameSentTs = performance.now();
            camFramesSent++;
            updateCameraBadgeUI(true);
          }} catch (e) {{}}
        }}).catch(function() {{
          isEncodingCamFrame = false;
        }});
      }}

      async function refreshCameraDeviceList() {{
        if (!camDeviceSelect || !navigator.mediaDevices || typeof navigator.mediaDevices.enumerateDevices !== 'function') return;
        try {{
          const devices = await navigator.mediaDevices.enumerateDevices();
          const cams = devices.filter(function(d) {{ return d && d.kind === 'videoinput'; }});
          if (cams.length <= 1) {{
            camDeviceSelect.style.display = 'none';
            return;
          }}
          const curVal = selectedCamDeviceId || camDeviceSelect.value || '';
          while (camDeviceSelect.options.length > 0) camDeviceSelect.remove(0);
          cams.forEach(function(dev, idx) {{
            const opt = document.createElement('option');
            opt.value = dev.deviceId || '';
            opt.textContent = dev.label || ('Camera ' + (idx + 1));
            camDeviceSelect.appendChild(opt);
          }});
          camDeviceSelect.value = curVal || cams[0].deviceId || '';
          camDeviceSelect.style.display = 'block';
        }} catch (e) {{}}
      }}

      async function openCameraWithFacing(facingMode, isSwitching, deviceIdOverride) {{
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {{
          showAlert('⚠️ កម្មវិធី WebView/Browser នេះមិនគាំទ្រការបើកកាមេរ៉ាផ្ទាល់ (getUserMedia) ទេ។', false, true);
          return false;
        }}

        // ALWAYS stop any existing video tracks first to prevent hardware lock on Android/PC
        stopCameraFrameLoop();
        stopCameraTracks();
        if (isSwitching) {{
          await new Promise(function(resolve) {{ setTimeout(resolve, 140); }});
        }}

        const devId = (deviceIdOverride !== undefined) ? deviceIdOverride : selectedCamDeviceId;
        const primaryVideo = devId
          ? {{ deviceId: {{ ideal: devId }}, width: {{ ideal: 1280 }}, height: {{ ideal: 720 }}, frameRate: {{ ideal: 30, max: 30 }} }}
          : {{ facingMode: {{ ideal: facingMode }}, width: {{ ideal: 1280 }}, height: {{ ideal: 720 }}, frameRate: {{ ideal: 30, max: 30 }} }};
        const fallbackVideo = devId
          ? {{ deviceId: {{ ideal: devId }}, width: {{ ideal: 640 }}, height: {{ ideal: 480 }} }}
          : {{ facingMode: {{ ideal: facingMode }}, width: {{ ideal: 640 }}, height: {{ ideal: 480 }} }};

        let stream = null;
        try {{
          stream = await navigator.mediaDevices.getUserMedia({{ video: primaryVideo, audio: false }});
        }} catch (err1) {{
          if (err1 && (err1.name === 'NotAllowedError' || err1.name === 'PermissionDeniedError')) {{
            throw err1;
          }}
          try {{
            stream = await navigator.mediaDevices.getUserMedia({{ video: fallbackVideo, audio: false }});
          }} catch (err2) {{
            if (err2 && (err2.name === 'NotAllowedError' || err2.name === 'PermissionDeniedError')) {{
              throw err2;
            }}
            stream = await navigator.mediaDevices.getUserMedia({{ video: true, audio: false }});
          }}
        }}

        camStream = stream;
        isCameraOn = true;
        camFramesSent = 0;
        hideAlert();

        // Hide Orb and show centered Mobile Camera Preview BEFORE play()
        if (liveOrbEl) liveOrbEl.style.display = 'none';
        cameraBox.classList.add('active');
        cameraVideo.muted = true;
        cameraVideo.playsInline = true;
        cameraVideo.setAttribute('autoplay', '');
        cameraVideo.setAttribute('playsinline', '');
        cameraVideo.setAttribute('webkit-playsinline', '');
        cameraVideo.setAttribute('muted', '');
        cameraVideo.classList.toggle('mirrored', facingMode === 'user');
        cameraVideo.srcObject = camStream;

        // Wait cleanly for video metadata & videoWidth > 0 before starting frame capture
        await new Promise(function(resolve) {{
          let done = false;
          const finish = function() {{
            if (done) return;
            done = true;
            resolve();
          }};
          cameraVideo.onloadedmetadata = function() {{
            cameraVideo.play().then(finish).catch(finish);
          }};
          cameraVideo.play().then(finish).catch(function() {{}});
          setTimeout(finish, 900);
        }});
        for (let waitIdx = 0; waitIdx < 10; waitIdx++) {{
          if (cameraVideo.videoWidth > 0 && cameraVideo.videoHeight > 0) break;
          await new Promise(function(r) {{ setTimeout(r, 60); }});
        }}
        if (!cameraVideo.videoWidth || !cameraVideo.videoHeight) {{
          throw new Error('CameraVideoZeroWidth');
        }}

        if (btnCamera) btnCamera.classList.add('active-toggle');
        if (lblCamera) lblCamera.textContent = 'បិទកាមេរ៉ា';
        if (btnHdCamera) btnHdCamera.classList.add('active-toggle');
        if (lblHdCamera) lblHdCamera.textContent = 'បិទកាមេរ៉ា';
        if (camTagEl) {{
          camTagEl.textContent = '🟢 AI កំពុងមើលឃើញកាមេរ៉ា (' + (facingMode === 'user' ? 'មុខ' : 'ក្រោយ') + ')';
        }}
        updateCameraBadgeUI(true);
        refreshCameraDeviceList();

        if (callEngineMode === 'ws') {{
          lastCamFrameSentTs = 0;
          setTimeout(function() {{ sendCameraFrame(true); }}, 180);
          camInterval = setInterval(function() {{ sendCameraFrame(false); }}, CAM_WS_INTERVAL_MS);
        }}
        return true;
      }}

      function formatCameraErrorKhmer(err) {{
        const name = (err && err.name) ? String(err.name) : '';
        if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {{
          return '⚠️ ទូរសព្ទបានបដិសេធសិទ្ធិកាមេរ៉ា (NotAllowedError)៖ សូមអនុញ្ញាត Camera Permission ឱ្យ Telegram ក្នុង Settings ទូរសព្ទ រួចសាកម្ដងទៀត។';
        }}
        if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {{
          return '⚠️ រកមិនឃើញកាមេរ៉ាលើឧបករណ៍នេះទេ (NotFoundError)។';
        }}
        if (name === 'NotReadableError' || name === 'TrackStartError') {{
          return '⚠️ កាមេរ៉ាកំពុងជាប់ប្រើដោយកម្មវិធីផ្សេង ឬជាប់ Lock (NotReadableError) — សូមបិទកម្មវិធីផ្សេង រួចសាកម្ដងទៀត។';
        }}
        if (name === 'OverconstrainedError' || name === 'ConstraintNotSatisfiedError') {{
          return '⚠️ កាមេរ៉ាទូរសព្ទមិនគាំទ្រទំហំដែលបានស្នើសុំ (OverconstrainedError)។';
        }}
        return '⚠️ មិនអាចបើកកាមេរ៉ាបានទេ (' + (name || 'CameraError') + ')៖ សូមពិនិត្យសិទ្ធិកាមេរ៉ាលើទូរសព្ទ រួចសាកម្ដងទៀត។';
      }}

      function blobToBase64(blob) {{
        if (blob && typeof blob.arrayBuffer === 'function') {{
          return blob.arrayBuffer().then(function(buf) {{
            return arrayBufferToBase64(buf);
          }});
        }}
        return new Promise(function(resolve, reject) {{
          const reader = new FileReader();
          reader.onloadend = function() {{
            const res = String(reader.result || '');
            resolve(res.replace(/^data:image\\/jpeg;base64,/, ''));
          }};
          reader.onerror = reject;
          reader.readAsDataURL(blob);
        }});
      }}

      async function toggleCamera() {{
        resumeAudioContexts();
        if (isCameraBusy) return;
        if (isCameraOn) {{
          turnOffCamera();
          return;
        }}
        isCameraBusy = true;
        try {{
          await openCameraWithFacing(currentFacing, false);
        }} catch (err) {{
          turnOffCamera();
          showAlert(formatCameraErrorKhmer(err), false, true);
        }} finally {{
          isCameraBusy = false;
        }}
      }}

      async function switchCameraFacing(ev) {{
        if (ev) ev.stopPropagation();
        resumeAudioContexts();
        if (isCameraBusy || !isCameraOn) return;
        isCameraBusy = true;
        selectedCamDeviceId = '';
        const nextFacing = (currentFacing === 'environment') ? 'user' : 'environment';
        try {{
          currentFacing = nextFacing;
          await openCameraWithFacing(currentFacing, true, '');
        }} catch (err) {{
          // Revert facing mode if switching failed
          currentFacing = (nextFacing === 'environment') ? 'user' : 'environment';
          turnOffCamera();
          showAlert(formatCameraErrorKhmer(err), false, true);
        }} finally {{
          isCameraBusy = false;
        }}
      }}

      btnCamera.addEventListener('click', toggleCamera);
      if (btnSwitchCam) {{
        btnSwitchCam.addEventListener('click', switchCameraFacing);
      }}
      if (btnCamFit) {{
        btnCamFit.addEventListener('click', function() {{
          camFitContain = !camFitContain;
          cameraVideo.classList.toggle('fit-contain', camFitContain);
          btnCamFit.textContent = camFitContain ? '⤢ តូច' : '⤢ ពេញ';
        }});
      }}
      if (camDeviceSelect) {{
        camDeviceSelect.addEventListener('change', async function() {{
          selectedCamDeviceId = camDeviceSelect.value || '';
          if (isCameraOn && !isCameraBusy) {{
            isCameraBusy = true;
            try {{
              await openCameraWithFacing(currentFacing, true, selectedCamDeviceId);
            }} catch (err) {{
              turnOffCamera();
              showAlert(formatCameraErrorKhmer(err), false, true);
            }} finally {{
              isCameraBusy = false;
            }}
          }}
        }});
      }}
      if (camFileFallback) {{
        camFileFallback.addEventListener('change', function() {{
          const f = (camFileFallback.files && camFileFallback.files[0]) ? camFileFallback.files[0] : null;
          camFileFallback.value = '';
          if (!f) return;
          const reader = new FileReader();
          reader.onload = function() {{
            const rawUrl = String(reader.result || '');
            const b64 = rawUrl.indexOf(',') !== -1 ? rawUrl.split(',')[1] : '';
            if (b64) {{
              submitHdAudioBlob(null, 'image/jpeg', 'សូមពិនិត្យ និងពន្យល់រូបភាពនេះជាភាសាខ្មែរច្បាស់លាស់។', 0, 'Photo', b64);
            }}
          }};
          reader.readAsDataURL(f);
        }});
      }}

      // 3. AI Voice Switcher (Aoede / Kore / Puck / Charon / Fenrir)
      btnVoice.addEventListener('click', function() {{
        resumeAudioContexts();
        const nextIdx = (voiceSelect.selectedIndex + 1) % voiceSelect.options.length;
        voiceSelect.selectedIndex = nextIdx;
        voiceSelect.dispatchEvent(new Event('change'));
      }});

      voiceSelect.addEventListener('change', function() {{
        resumeAudioContexts();
        stopAiPlayback(false);
        stopHdPlayback();
        if (callEngineMode === 'ws' && isCallActive && !isEnded) {{
          LiveWsController.connectAttempt(0, '', 'voice_switch', false);
        }}
      }});

      // 3b. Persona Selector Hot-Switch
      if (personaSelect) {{
        personaSelect.addEventListener('change', function() {{
          resumeAudioContexts();
          const newPersona = personaSelect.value || 'auto';
          try {{
            localStorage.setItem(PERSONA_STORAGE_KEY, newPersona);
          }} catch (e) {{}}
          const label = PERSONA_LABELS[newPersona] || PERSONA_LABELS.auto;
          if (!isEnded && isCallActive) {{
            if (callEngineMode === 'ws') {{
              pendingPersonaNotice = label;
              stopAiPlayback(false);
              setStatus('កំពុងប្ដូរតួនាទី...', '🎭 កំពុងប្ដូរទៅ ' + label + '...');
              LiveWsController.connectAttempt(0, '', 'persona_switch', false);
            }} else {{
              setStatus('ស្ដាប់ខ្មែរច្បាស់ 100%', '🎭 តួនាទី៖ ' + label + ' — ចុច «🎙️ ចុចនិយាយ» ដើម្បីសួរ');
            }}
          }}
        }});
      }}

      // =========================================================================
      // 4. KHMER HD ACCURATE TURN ENGINE + SETTINGS DRAWER + INSTANT HANGUP
      // =========================================================================
      function syncBottomControlsVisibility() {{
        if (!isCallActive || isEnded) {{
          if (hdControlsRow) hdControlsRow.style.display = 'none';
          if (wsControlsRow) wsControlsRow.style.display = 'none';
          if (endedControlsRow) endedControlsRow.style.display = 'flex';
          return;
        }}
        if (endedControlsRow) endedControlsRow.style.display = 'none';
        if (callEngineMode === 'hd') {{
          if (hdControlsRow) hdControlsRow.style.display = 'flex';
          if (wsControlsRow) wsControlsRow.style.display = 'none';
          if (btnEngineHd) btnEngineHd.classList.add('active');
          if (btnEngineWs) btnEngineWs.classList.remove('active');
        }} else {{
          if (hdControlsRow) hdControlsRow.style.display = 'none';
          if (wsControlsRow) wsControlsRow.style.display = 'flex';
          if (btnEngineHd) btnEngineHd.classList.remove('active');
          if (btnEngineWs) btnEngineWs.classList.add('active');
        }}
      }}

      let hdPlaybackSeq = 0;
      let hdGainNode = null;

      function stopHdPlayback() {{
        hdPlaybackSeq++;
        isFastKhTtsPlaying = false;
        try {{
          if (hdAudioPlayer) {{
            hdAudioPlayer.onended = null;
            hdAudioPlayer.onerror = null;
            hdAudioPlayer.pause();
            hdAudioPlayer.currentTime = 0;
            hdAudioPlayer.removeAttribute('src');
          }}
        }} catch (e) {{}}
        try {{
          if (window.speechSynthesis) {{
            window.speechSynthesis.cancel();
          }}
        }} catch (e) {{}}
        animateOrbLevel(0.04);
      }}

      function cleanupHdRecorderHardware() {{
        if (hdMonitorInterval) {{
          clearInterval(hdMonitorInterval);
          hdMonitorInterval = null;
        }}
        if (hdWavProcessor) {{
          try {{ hdWavProcessor.disconnect(); }} catch (e) {{}}
          hdWavProcessor.onaudioprocess = null;
          hdWavProcessor = null;
        }}
        if (hdGainNode) {{
          try {{ hdGainNode.disconnect(); }} catch (e) {{}}
          hdGainNode = null;
        }}
        if (hdWavSource) {{
          try {{ hdWavSource.disconnect(); }} catch (e) {{}}
          hdWavSource = null;
        }}
        hdWavBuffers = [];
        hdUsingWavFallback = false;
        try {{
          if (hdMediaStream) {{
            hdMediaStream.getTracks().forEach(function(t) {{ try {{ t.stop(); }} catch (e) {{}} }});
          }}
        }} catch (e) {{}}
        hdMediaStream = null;
        if (micLevelFillEl) micLevelFillEl.style.width = '0%';
        if (micSilentHintEl) micSilentHintEl.classList.remove('visible');
      }}

      function analyzePcmStats(floatChunks, inputRate) {{
        let totalSamples = 0;
        let maxPeak = 0;
        for (let i = 0; i < floatChunks.length; i++) {{
          const ch = floatChunks[i];
          totalSamples += ch.length;
          for (let j = 0; j < ch.length; j++) {{
            const a = Math.abs(ch[j] || 0);
            if (a > maxPeak) maxPeak = a;
          }}
        }}
        const sr = inputRate || 16000;
        return {{
          totalSamples: totalSamples,
          durationSec: totalSamples / sr,
          maxPeak: maxPeak
        }};
      }}

      function encodeNormalized16kWav(floatChunks, inputRate) {{
        const inRate = inputRate || 16000;
        const outRate = 16000;
        let totalIn = 0;
        let maxPeak = 0;
        for (let i = 0; i < floatChunks.length; i++) {{
          const ch = floatChunks[i];
          totalIn += ch.length;
          for (let j = 0; j < ch.length; j++) {{
            const a = Math.abs(ch[j] || 0);
            if (a > maxPeak) maxPeak = a;
          }}
        }}
        // Flatten & normalize quiet mobile microphones (target peak 0.85, max gain 12x)
        const flat = new Float32Array(totalIn);
        let pos = 0;
        const normGain = (maxPeak > 0.002 && maxPeak < 0.85) ? Math.min(12.0, 0.85 / maxPeak) : 1.0;
        for (let i = 0; i < floatChunks.length; i++) {{
          const ch = floatChunks[i];
          for (let j = 0; j < ch.length; j++) {{
            let s = (ch[j] || 0) * normGain;
            if (s > 0.98) s = 0.98;
            else if (s < -0.98) s = -0.98;
            flat[pos++] = s;
          }}
        }}
        let resampled = flat;
        if (inRate !== outRate && totalIn > 1) {{
          const ratio = inRate / outRate;
          const outLen = Math.max(1, Math.floor(totalIn / ratio));
          resampled = new Float32Array(outLen);
          for (let k = 0; k < outLen; k++) {{
            const srcIdx = k * ratio;
            const i0 = Math.floor(srcIdx);
            const i1 = Math.min(totalIn - 1, i0 + 1);
            const frac = srcIdx - i0;
            resampled[k] = flat[i0] * (1 - frac) + flat[i1] * frac;
          }}
        }}
        const totalLen = resampled.length;
        const buffer = new ArrayBuffer(44 + totalLen * 2);
        const view = new DataView(buffer);
        const writeStr = function(off, str) {{
          for (let j = 0; j < str.length; j++) view.setUint8(off + j, str.charCodeAt(j));
        }};
        writeStr(0, 'RIFF');
        view.setUint32(4, 36 + totalLen * 2, true);
        writeStr(8, 'WAVE');
        writeStr(12, 'fmt ');
        view.setUint32(16, 16, true);
        view.setUint16(20, 1, true);
        view.setUint16(22, 1, true);
        view.setUint32(24, outRate, true);
        view.setUint32(28, outRate * 2, true);
        view.setUint16(32, 2, true);
        view.setUint16(34, 16, true);
        writeStr(36, 'data');
        view.setUint32(40, totalLen * 2, true);
        let offset = 44;
        for (let k = 0; k < totalLen; k++) {{
          const s = Math.max(-1, Math.min(1, resampled[k] || 0));
          view.setInt16(offset, s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7FFF), true);
          offset += 2;
        }}
        return new Blob([buffer], {{ type: 'audio/wav' }});
      }}

      function stopHdRecording(submitAudio) {{
        const hadSpeechRec = !!fastKhSpeechRec;
        if (hadSpeechRec) {{
          hdIsRecording = false;
          if (btnHdTalk) {{
            btnHdTalk.classList.remove('recording');
            btnHdTalk.textContent = '🎙️ ចុចនិយាយ';
          }}
          stopFastKhSpeechRecognition(!!submitAudio);
          if (!submitAudio) {{
            hdTurnSeq++;
            cleanupHdRecorderHardware();
          }}
          return;
        }}
        const wasWav = hdUsingWavFallback;
        const wavRate = (sharedAudioCtx && sharedAudioCtx.sampleRate) ? sharedAudioCtx.sampleRate : 16000;
        const wavChunksCopy = wasWav ? hdWavBuffers.slice() : [];
        hdIsRecording = false;
        if (btnHdTalk) {{
          btnHdTalk.classList.remove('recording');
          btnHdTalk.textContent = '🎙️ ចុចនិយាយ';
        }}
        if (!submitAudio) {{
          hdTurnSeq++;
          try {{
            if (hdMediaRecorder && hdMediaRecorder.state !== 'inactive') {{
              hdMediaRecorder.onstop = null;
              hdMediaRecorder.stop();
            }}
          }} catch (e) {{}}
          hdMediaRecorder = null;
          hdAudioChunks = [];
          cleanupHdRecorderHardware();
          return;
        }}
        if (wasWav) {{
          cleanupHdRecorderHardware();
          if (!isCallActive || isEnded || callEngineMode !== 'hd' || wavChunksCopy.length === 0) return;
          const stats = analyzePcmStats(wavChunksCopy, wavRate);
          // 0ms Local Silence Guard: skip short (<0.35s) or quiet (rms<0.008) audio cleanly and resume auto-listen
          if (stats.durationSec < 0.35 || stats.maxPeak < 0.008) {{
            if (btnHdTalk) btnHdTalk.textContent = '🎙️ ចុចនិយាយ';
            if (chkAutoListen && chkAutoListen.checked && hdSilenceSkips < 12) {{
              hdSilenceSkips++;
              setStatus('កំពុងស្ដាប់...', '🔄 បន្តស្ដាប់សំណួរខ្មែរ...', 'state-listening');
              setTimeout(function() {{
                if (isCallActive && !isEnded && callEngineMode === 'hd' && !hdIsRecording && !hdIsThinking && !isFastKhTtsPlaying) {{
                  startHdRecording();
                }}
              }}, 300);
            }} else {{
              setStatus('🎯 ខ្មែរច្បាស់ (v13.0 PureKhmer-Num)', '⚠️ សំឡេងខ្លី ឬខ្សោយពេក — សូមចុច «🎙️ ចុចនិយាយ» និយាយឱ្យច្បាស់បន្តិច', 'state-listening');
            }}
            return;
          }}
          const wavBlob = encodeNormalized16kWav(wavChunksCopy, wavRate);
          if (wavBlob.size < 1600) {{
            setStatus('ស្ដាប់ខ្មែរច្បាស់ 100%', '⚠️ សំឡេងខ្លីពេក — សូមចុច «🎙️ ចុចនិយាយ» និយាយម្ដងទៀត', 'state-listening');
            if (btnHdTalk) btnHdTalk.textContent = '🎙️ ចុចនិយាយ';
            return;
          }}
          submitHdAudioBlob(wavBlob, 'audio/wav');
          return;
        }}
        try {{
          if (hdMediaRecorder && hdMediaRecorder.state !== 'inactive') {{
            hdMediaRecorder.stop();
          }} else {{
            cleanupHdRecorderHardware();
          }}
        }} catch (e) {{
          cleanupHdRecorderHardware();
        }}
      }}

      function unlockHdAudioOnGesture() {{
        try {{
          if (!hdAudioPlayer) {{
            hdAudioPlayer = new Audio();
            hdAudioPlayer.setAttribute('playsinline', 'true');
          }}
          hdAudioPlayer.volume = Math.min(1.0, Math.max(0.2, userVolumeGain / 2.0));
        }} catch (e) {{}}
      }}

      function speakFallbackKhmer(text) {{
        try {{
          if (!window.speechSynthesis || !text) return;
          window.speechSynthesis.cancel();
          const u = new SpeechSynthesisUtterance(text);
          u.lang = 'km-KH';
          u.rate = 0.98;
          window.speechSynthesis.speak(u);
        }} catch (e) {{}}
      }}

      function splitKhmerTextForTts(fullText) {{
        const txt = String(fullText || '').trim();
        if (!txt) return [];
        if (txt.length <= 160) return [txt];
        const chunks = [];
        let rest = txt;
        while (rest.length > 0) {{
          // Sentence Pipelining: Sentence 1 stays compact (<=180 chars, or first '។' >=30 chars) so audio starts in ~0.7-1.2s
          const isFirst = (chunks.length === 0);
          const maxLen = isFirst ? 180 : 380;
          if (rest.length <= maxLen) {{
            chunks.push(rest);
            break;
          }}
          let cut = -1;
          const slice = rest.slice(0, maxLen);
          const sentenceMarks = ['។', '!', '?', '\\n'];
          if (isFirst) {{
            for (let sIdx = 30; sIdx < slice.length; sIdx++) {{
              if (sentenceMarks.indexOf(slice.charAt(sIdx)) !== -1) {{
                cut = sIdx + 1;
                break;
              }}
            }}
          }}
          if (cut <= 0) {{
            const marks = ['។', '!', '?', '\\n', ' ', '៖'];
            for (let m = 0; m < marks.length; m++) {{
              const idx = slice.lastIndexOf(marks[m]);
              if (idx >= Math.floor(maxLen * 0.40)) {{
                cut = idx + 1;
                break;
              }}
            }}
          }}
          if (cut <= 0) cut = maxLen;
          chunks.push(rest.slice(0, cut).trim());
          rest = rest.slice(cut).trim();
        }}
        return chunks.filter(Boolean);
      }}

      async function fetchHdTtsAudio(chunkText, voiceName, sessionAbortSignal) {{
        let timerId = null;
        try {{
          const ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
          if (ctrl && sessionAbortSignal) {{
            if (sessionAbortSignal.aborted) return null;
            sessionAbortSignal.addEventListener('abort', function() {{ try {{ ctrl.abort(); }} catch (e) {{}} }}, {{ once: true }});
          }}
          if (ctrl) {{
            timerId = setTimeout(function() {{ try {{ ctrl.abort(); }} catch (e) {{}} }}, 5000);
          }}
          const resp = await fetch('/api/live-tts', {{
            method: 'POST',
            headers: buildLiveAuthHeaders({{ 'Content-Type': 'application/json' }}),
            body: JSON.stringify({{ text: chunkText, voice: voiceName || 'Aoede' }}),
            signal: ctrl ? ctrl.signal : undefined
          }});
          if (!resp.ok) return null;
          return await resp.json();
        }} catch (e) {{
          return null;
        }} finally {{
          if (timerId) clearTimeout(timerId);
        }}
      }}

      function extractNextTtsSentence(buf) {{
        const txt = String(buf || '');
        if (!txt.trim()) return null;
        const marks = ['។', '?', '!', '\\n'];
        for (let i = 6; i < txt.length; i++) {{
          if (marks.indexOf(txt.charAt(i)) !== -1) {{
            const head = txt.slice(0, i + 1).trim();
            const tail = txt.slice(i + 1);
            if (head) return {{ chunk: head, rest: tail }};
          }}
        }}
        if (txt.length >= 45) {{
          const slice = txt.slice(0, 140);
          let cut = -1;
          for (const sp of [' ', '៖', ',']) {{
            let searchFrom = slice.length;
            while (searchFrom >= 24) {{
              const idx = slice.lastIndexOf(sp, searchFrom);
              if (idx < 24) break;
              if (sp === ',') {{
                const prevCh = slice.charAt(idx - 1);
                const nextCh = slice.charAt(idx + 1);
                if (/[0-9\\u17E0-\\u17E9]/.test(prevCh) && /[0-9\\u17E0-\\u17E9]/.test(nextCh)) {{
                  searchFrom = idx - 1;
                  continue;
                }}
              }}
              cut = idx + 1;
              break;
            }}
            if (cut > 0) break;
          }}
          if (cut <= 0) cut = Math.min(72, txt.length);
          const head = txt.slice(0, cut).trim();
          const tail = txt.slice(cut);
          if (head) return {{ chunk: head, rest: tail }};
        }}
        return null;
      }}

      function stopFastKhSpeechRecognition(submitNow) {{
        if (fastKhSilenceSubmitTimer) {{
          clearTimeout(fastKhSilenceSubmitTimer);
          fastKhSilenceSubmitTimer = null;
        }}
        const rec = fastKhSpeechRec;
        fastKhSpeechRec = null;
        if (!rec) return;
        try {{ rec._manualCancel = !submitNow; }} catch (e) {{}}
        try {{ rec.stop(); }} catch (e) {{}}
      }}

      async function submitHdAudioBlob(blob, mimeType, optionalText, optionalSttMs, optionalInputLabel, optionalImageB64) {{
        if (!isCallActive || isEnded || callEngineMode !== 'hd') return;
        const mySid = activeSessionId;
        const mySeq = ++hdTurnSeq;
        const myPlaySeq = ++hdPlaybackSeq;
        if (hdActiveAbortCtrl) {{
          try {{ hdActiveAbortCtrl.abort(); }} catch (e) {{}}
        }}
        hdActiveAbortCtrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
        const turnSignal = hdActiveAbortCtrl ? hdActiveAbortCtrl.signal : undefined;
        // Strict Anti-Echo: stop any open SpeechRecognition or MediaRecorder before AI thinks/speaks
        stopFastKhSpeechRecognition(false);
        stopHdRecording(false);
        hdTurnSeq = mySeq;
        stopHdPlayback();
        hdPlaybackSeq = myPlaySeq;

        hdSilenceSkips = 0;
        hdIsThinking = true;
        if (btnHdTalk) {{
          btnHdTalk.classList.add('thinking');
          btnHdTalk.textContent = '⏳ កំពុងឆ្លើយ...';
        }}
        const curDepth = (depthSelect && depthSelect.value) ? depthSelect.value : 'fast';
        const useSearchNow = !!(chkWebSearch && chkWebSearch.checked);
        fastKhInputModeLabel = optionalInputLabel || (blob ? 'MediaRec' : (optionalText ? 'WebSpeech' : 'Text'));
        fastKhSttMs = Number(optionalSttMs || 0);
        fastKhLlmTtftMs = 0;
        fastKhLlmMs = 0;
        fastKhTts1Ms = 0;
        fastKhTotalMs = 0;
        updateFastKhDiagUI();

        setStatus(
          useSearchNow ? 'កំពុងវិភាគ & ស្រាវជ្រាវ...' : 'កំពុងឆ្លើយភ្លាមៗ (Fast-KH)...',
          useSearchNow ? '🔎 Google Search (Manual)...' : '⚡ ប្រើ SSE Stream + Sentence-1 Khmer TTS...',
          'state-listening'
        );

        const turnStartPerf = performance.now();
        try {{
          const audioB64 = blob ? await blobToBase64(blob) : '';
          const imageB64 = optionalImageB64 || (isCameraOn ? await captureCameraJpegBase64(HD_CAM_MAX_DIM, HD_CAM_JPEG_QUALITY) : '');
          if (mySid !== activeSessionId || mySeq !== hdTurnSeq || !isCallActive || isEnded || callEngineMode !== 'hd') return;

          const cleanMime = String(mimeType || 'audio/webm').split(';')[0].trim() || 'audio/webm';
          const selectedVoice = (voiceSelect && voiceSelect.value) ? voiceSelect.value : 'Aoede';
          const reqBody = {{
            audio_base64: audioB64,
            mime_type: cleanMime,
            image_base64: imageB64,
            image_mime: imageB64 ? 'image/jpeg' : '',
            text: optionalText || '',
            text_prompt: optionalText || '',
            depth: curDepth,
            search: useSearchNow,
            role: (personaSelect && personaSelect.value) ? personaSelect.value : 'auto',
            voice: selectedVoice,
            skip_tts: true,
            stream: true,
            history: hdTurns.slice(-8)
          }};

          if (optionalText) {{
            setUserSubtitleText(optionalText, true);
          }}

          const reqFetchPerf = performance.now();
          const resp = await fetch('/api/live-khmer-turn', {{
            method: 'POST',
            headers: buildLiveAuthHeaders({{ 'Content-Type': 'application/json' }}),
            body: JSON.stringify(reqBody),
            signal: turnSignal
          }});
          if (blob && !optionalSttMs) {{
            fastKhSttMs = Math.round(performance.now() - reqFetchPerf);
          }}
          if (mySid !== activeSessionId || mySeq !== hdTurnSeq || !isCallActive || isEnded || callEngineMode !== 'hd') return;

          // Pipelined Sentence-1 TTS Queue (starts Sentence-1 TTS while Sentence 2-3 still stream!)
          const ttsJobs = [];
          let ttsPendingBuf = '';
          let ttsStreamDone = false;
          let ttsPlaying = false;
          let ttsIndex = 0;
          let firstTtsReqStarted = false;
          let firstTtsPerf = 0;
          let tts1AudioStarted = false;

          const onFinishAudio = function() {{
            isFastKhTtsPlaying = false;
            if (mySid !== activeSessionId || myPlaySeq !== hdPlaybackSeq) return;
            animateOrbLevel(0.04);
            // Anti-Echo Auto-Listen: only start next listening turn 300ms AFTER all TTS completes
            if (isCallActive && !isEnded && callEngineMode === 'hd' && !hdIsRecording && !hdIsThinking) {{
              if (chkAutoListen && chkAutoListen.checked) {{
                setStatus('កំពុងបើកមីក្រូបន្ត...', '🔄 និយាយសំណួរបន្ទាប់បានភ្លាមៗ...', 'state-listening');
                setTimeout(function() {{
                  if (mySid === activeSessionId && myPlaySeq === hdPlaybackSeq && isCallActive && !isEnded && callEngineMode === 'hd' && !hdIsRecording && !hdIsThinking) {{
                    startHdRecording();
                  }}
                }}, 300);
              }} else {{
                setStatus('🎯 ខ្មែរច្បាស់ (v13.0 PureKhmer-Num)', 'ចុចប៊ូតុង «🎙️ ចុចនិយាយ» ដើម្បីសួរសំណួរបន្ទាប់', 'state-listening');
              }}
            }}
          }};

          async function pumpTtsQueue() {{
            if (ttsPlaying) return;
            ttsPlaying = true;
            try {{
              while (mySid === activeSessionId && myPlaySeq === hdPlaybackSeq && mySeq === hdTurnSeq && isCallActive && !isEnded && callEngineMode === 'hd') {{
                if (ttsIndex >= ttsJobs.length) {{
                  if (ttsStreamDone) {{
                    onFinishAudio();
                    return;
                  }}
                  await new Promise(function(r) {{ setTimeout(r, 40); }});
                  continue;
                }}
                const curJob = ttsJobs[ttsIndex++];
                const ttsData = await curJob.promise;
                if (mySid !== activeSessionId || myPlaySeq !== hdPlaybackSeq || mySeq !== hdTurnSeq || !isCallActive || isEnded || callEngineMode !== 'hd') return;
                if (!tts1AudioStarted) {{
                  tts1AudioStarted = true;
                  fastKhTts1Ms = Math.round(performance.now() - (curJob.startedPerf || turnStartPerf));
                  fastKhTotalMs = Math.round(performance.now() - turnStartPerf);
                  if (latencyBadgeEl) latencyBadgeEl.textContent = '⚡ Total: ' + fastKhTotalMs + ' ms';
                  updateFastKhDiagUI();
                }}
                // Strict Anti-Echo: guarantee mic capture is closed before speaking
                stopFastKhSpeechRecognition(false);
                cleanupHdRecorderHardware();
                hdIsRecording = false;
                if (ttsData && ttsData.audio_base64) {{
                  try {{
                    unlockHdAudioOnGesture();
                    isFastKhTtsPlaying = true;
                    updateFastKhDiagUI();
                    setStatus('កំពុងឆ្លើយតប...', '🔊 ចុច «🔇 ផ្អាកសំឡេង» បើចង់ឈប់ស្ដាប់មុនចប់', 'state-speaking');
                    const watchdogMs = Math.max(4500, Math.min(18000, ((curJob.text || '').length * 160) + 2500));
                    await new Promise(function(resolvePlay) {{
                      let settled = false;
                      let wdTimer = null;
                      const finishPlay = function() {{
                        if (settled) return;
                        settled = true;
                        isFastKhTtsPlaying = false;
                        if (wdTimer) {{ clearTimeout(wdTimer); wdTimer = null; }}
                        if (hdAudioPlayer) {{
                          hdAudioPlayer.onended = null;
                          hdAudioPlayer.onerror = null;
                        }}
                        resolvePlay();
                      }};
                      wdTimer = setTimeout(finishPlay, watchdogMs);
                      hdAudioPlayer.src = 'data:' + (ttsData.audio_mime || 'audio/mpeg') + ';base64,' + ttsData.audio_base64;
                      hdAudioPlayer.onended = finishPlay;
                      hdAudioPlayer.onerror = finishPlay;
                      const p = hdAudioPlayer.play();
                      if (p && typeof p.catch === 'function') p.catch(finishPlay);
                    }});
                    continue;
                  }} catch (playErr) {{ isFastKhTtsPlaying = false; }}
                }}
                if (mySid !== activeSessionId || myPlaySeq !== hdPlaybackSeq || callEngineMode !== 'hd') return;
                isFastKhTtsPlaying = true;
                speakFallbackKhmer(curJob.text);
                await new Promise(function(r) {{
                  setTimeout(r, Math.min(4500, Math.max(900, curJob.text.length * 65)));
                }});
                isFastKhTtsPlaying = false;
              }}
            }} finally {{
              ttsPlaying = false;
              isFastKhTtsPlaying = false;
            }}
          }}

          function pushPipelinedTtsChunk(chunkStr) {{
            const cleanChunk = stripThaiLaoHindiJs(cleanSubtitleTextJs(chunkStr));
            if (!cleanChunk) return;
            const startedPerf = performance.now();
            if (!firstTtsReqStarted) {{
              firstTtsReqStarted = true;
              firstTtsPerf = startedPerf;
            }}
            const promise = fetchHdTtsAudio(cleanChunk, selectedVoice, turnSignal);
            ttsJobs.push({{ text: cleanChunk, promise: promise, startedPerf: startedPerf }});
            pumpTtsQueue();
          }}

          function drainReadySentences(flushAll) {{
            let safety = 0;
            while (safety++ < 16) {{
              const hit = extractNextTtsSentence(ttsPendingBuf);
              if (!hit) break;
              ttsPendingBuf = hit.rest;
              pushPipelinedTtsChunk(hit.chunk);
            }}
            if (flushAll && ttsPendingBuf.trim()) {{
              pushPipelinedTtsChunk(ttsPendingBuf.trim());
              ttsPendingBuf = '';
            }}
          }}

          let finalHeard = optionalText || '';
          let finalReply = '';
          let finalSources = [];
          let emittedReplyLen = 0;
          const contentType = String(resp.headers.get('content-type') || '').toLowerCase();

          if (contentType.indexOf('text/event-stream') !== -1 && resp.body && typeof resp.body.getReader === 'function') {{
            const reader = resp.body.getReader();
            const decoder = new TextDecoder('utf-8');
            let sseBuf = '';
            while (true) {{
              const chunk = await reader.read();
              if (mySid !== activeSessionId || mySeq !== hdTurnSeq || !isCallActive || isEnded || callEngineMode !== 'hd') return;
              if (chunk.done) break;
              sseBuf += decoder.decode(chunk.value, {{ stream: true }});
              const frames = sseBuf.split('\\n\\n');
              sseBuf = frames.pop() || '';
              for (let f = 0; f < frames.length; f++) {{
                const lines = frames[f].split('\\n');
                for (let ln = 0; ln < lines.length; ln++) {{
                  const s = lines[ln].trim();
                  if (!s.startsWith('data:')) continue;
                  const payloadTxt = s.slice(5).trim();
                  if (!payloadTxt || payloadTxt === '[DONE]') continue;
                  let evt = null;
                  try {{ evt = JSON.parse(payloadTxt); }} catch (e) {{ continue; }}
                  if (evt.model_used) {{
                    fastKhDiagModel = evt.model_used;
                    if (modelBadgeEl) modelBadgeEl.textContent = '🎯 v13.0 PureKhmer-Num • ' + evt.model_used;
                  }}
                  if (evt.type === 'heard' && evt.heard_khmer) {{
                    finalHeard = stripThaiLaoHindiJs(cleanSubtitleTextJs(evt.heard_khmer));
                    setUserSubtitleText(finalHeard || '(ស្ដាប់មិនច្បាស់)', true);
                  }} else if (evt.type === 'delta' && evt.reply_khmer) {{
                    if (!fastKhLlmTtftMs) {{
                      fastKhLlmTtftMs = Math.round(performance.now() - reqFetchPerf);
                      updateFastKhDiagUI();
                    }}
                    const cleanSoFar = stripThaiLaoHindiJs(cleanSubtitleTextJs(evt.reply_khmer));
                    if (cleanSoFar.length > emittedReplyLen) {{
                      const newDelta = cleanSoFar.slice(emittedReplyLen);
                      emittedReplyLen = cleanSoFar.length;
                      finalReply = cleanSoFar;
                      if (subAiEl) subAiEl.textContent = '🤖 ចម្លើយ៖ ' + cleanSoFar;
                      if (subBodyEl) subBodyEl.scrollTop = subBodyEl.scrollHeight;
                      ttsPendingBuf += newDelta;
                      drainReadySentences(false);
                    }}
                  }} else if (evt.type === 'done' || evt.type === 'error') {{
                    if (evt.heard_khmer) finalHeard = stripThaiLaoHindiJs(cleanSubtitleTextJs(evt.heard_khmer));
                    if (evt.reply_khmer) finalReply = stripThaiLaoHindiJs(cleanSubtitleTextJs(evt.reply_khmer));
                    if (Array.isArray(evt.sources)) finalSources = evt.sources;
                    if (evt.llm_ttft_ms) fastKhLlmTtftMs = Number(evt.llm_ttft_ms);
                    fastKhLlmMs = Number(evt.llm_total_ms || evt.turn_ms || Math.round(performance.now() - turnStartPerf));
                    if (finalReply.length > emittedReplyLen) {{
                      ttsPendingBuf += finalReply.slice(emittedReplyLen);
                      emittedReplyLen = finalReply.length;
                    }}
                    if (subAiEl && finalReply) subAiEl.textContent = '🤖 ចម្លើយ៖ ' + finalReply;
                  }}
                }}
              }}
            }}
          }} else {{
            const data = await resp.json();
            if (mySid !== activeSessionId || mySeq !== hdTurnSeq || !isCallActive || isEnded || callEngineMode !== 'hd') return;
            if (data && data.model_used) {{
              fastKhDiagModel = data.model_used;
              if (modelBadgeEl) modelBadgeEl.textContent = '🎯 v13.0 PureKhmer-Num • ' + data.model_used;
            }}
            finalHeard = stripThaiLaoHindiJs(cleanSubtitleTextJs(String((data && data.heard_khmer) || optionalText || '').trim()));
            finalReply = stripThaiLaoHindiJs(cleanSubtitleTextJs(String((data && data.reply_khmer) || '').trim()));
            finalSources = (data && Array.isArray(data.sources)) ? data.sources : [];
            fastKhLlmMs = Number((data && data.turn_ms) || Math.round(performance.now() - turnStartPerf));
            ttsPendingBuf = finalReply;
          }}

          if (!finalReply) {{
            finalReply = 'សូមអភ័យទោស ខ្ញុំស្ដាប់មិនទាន់ច្បាស់ សូមជួយនិយាយម្ដងទៀតបានទេ?';
            ttsPendingBuf = finalReply;
          }}
          setUserSubtitleText(finalHeard || '(ស្ដាប់មិនច្បាស់)', true);
          if (subAiEl) subAiEl.textContent = '🤖 ចម្លើយ៖ ' + finalReply;
          if (subSourcesEl) {{
            subSourcesEl.textContent = finalSources.length ? ('🔎 ប្រភព Google Search៖ ' + finalSources.join(' • ')) : '';
          }}
          if (subBodyEl) subBodyEl.scrollTop = subBodyEl.scrollHeight;
          updateFastKhDiagUI();

          if (finalHeard && finalHeard !== '(ស្ដាប់មិនច្បាស់)') {{
            hdTurns.push({{ user: finalHeard.slice(-200), ai: finalReply.slice(-320) }});
            while (hdTurns.length > 6) hdTurns.shift();
          }}

          hdIsThinking = false;
          if (btnHdTalk) {{
            btnHdTalk.classList.remove('thinking');
            btnHdTalk.textContent = '🎙️ ចុចនិយាយ';
          }}

          drainReadySentences(true);
          ttsStreamDone = true;
          if (ttsJobs.length === 0) {{
            onFinishAudio();
          }} else {{
            pumpTtsQueue();
          }}
        }} catch (err) {{
          if (mySeq === hdTurnSeq && isCallActive && !isEnded) {{
            setStatus('មានបញ្ហាបណ្ដោះអាសន្ន', 'សូមចុច «🎙️ ចុចនិយាយ» ម្ដងទៀត');
          }}
        }} finally {{
          if (mySeq === hdTurnSeq) {{
            hdIsThinking = false;
            if (btnHdTalk) {{
              btnHdTalk.classList.remove('thinking');
              btnHdTalk.textContent = '🎙️ ចុចនិយាយ';
            }}
          }}
        }}
      }}

      async function startHdMediaRecorderCapture() {{
        fastKhInputModeLabel = 'MediaRec';
        updateFastKhDiagUI();
        let hdCtx = null;
        try {{
          hdCtx = getSharedAudioCtx();
        }} catch (e) {{}}

        try {{
          if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {{
            throw new Error('NoMediaDevices');
          }}
          try {{
            hdMediaStream = await navigator.mediaDevices.getUserMedia(buildMicAudioConstraints());
          }} catch (mcErr) {{
            if (mcErr && (mcErr.name === 'NotAllowedError' || mcErr.name === 'PermissionDeniedError')) {{
              throw mcErr;
            }}
            hdMediaStream = await navigator.mediaDevices.getUserMedia({{ audio: true }});
          }}
          const aTracks = hdMediaStream.getAudioTracks();
          if (!aTracks || aTracks.length === 0 || aTracks[0].readyState !== 'live' || !aTracks[0].enabled) {{
            throw new Error('MicTrackNotLive');
          }}
          if (aTracks[0].muted) {{
            await new Promise(function(r) {{ setTimeout(r, 250); }});
            if (aTracks[0].muted) {{
              cleanupHdRecorderHardware();
              showAlert('⚠️ មីក្រូហ្វូនត្រូវបានបិទដោយទូរសព្ទ! សូមបើកសិទ្ធិ Microphone ក្នុង Telegram App Settings > Permissions ឬវាយសំណួរនៅប្រអប់ខាងលើ។');
              return;
            }}
          }}
        }} catch (err) {{
          cleanupHdRecorderHardware();
          showAlert('⚠️ មីក្រូហ្វូនមិនទាន់មានសិទ្ធិ៖ សូមចូល Telegram Settings > Privacy / Permissions > Microphone > Allow រួចចុច «🎙️ ចុចនិយាយ» ម្ដងទៀត!');
          return;
        }}
        if (!isCallActive || isEnded || callEngineMode !== 'hd') {{
          cleanupHdRecorderHardware();
          return;
        }}

        let chosenMime = '';
        let mediaRecorderOk = false;
        hdMediaRecorder = null;
        if (!forceWavFallback && window.MediaRecorder) {{
          try {{
            if (typeof MediaRecorder.isTypeSupported === 'function') {{
              const candidates = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus', 'audio/aac'];
              for (let i = 0; i < candidates.length; i++) {{
                if (MediaRecorder.isTypeSupported(candidates[i])) {{
                  chosenMime = candidates[i];
                  break;
                }}
              }}
            }}
            hdAudioChunks = [];
            hdMediaRecorder = chosenMime
              ? new MediaRecorder(hdMediaStream, {{ mimeType: chosenMime }})
              : new MediaRecorder(hdMediaStream);
            mediaRecorderOk = true;
          }} catch (mrErr) {{
            hdMediaRecorder = null;
            mediaRecorderOk = false;
          }}
        }}

        let wavRecorderReady = false;
        let lastHdRawRms = 0;
        if (mediaRecorderOk && hdMediaRecorder) {{
          hdUsingWavFallback = false;
          micEngineLabel = 'MediaRec';
          micSampleRateHz = (hdCtx && hdCtx.sampleRate) ? hdCtx.sampleRate : 48000;
          updateFastKhDiagUI();
          const actualMime = String(hdMediaRecorder.mimeType || chosenMime || 'audio/webm').split(';')[0].trim() || 'audio/webm';
          hdMediaRecorder.ondataavailable = function(ev) {{
            if (ev.data && ev.data.size > 0) {{
              hdAudioChunks.push(ev.data);
            }}
          }};
          hdMediaRecorder.onstop = function() {{
            const blobs = hdAudioChunks.slice();
            const recDurMs = Math.max(0, performance.now() - hdRecordStartTs);
            const hadSpeech = hdDetectedSpeech;
            const maxRms = hdMaxRmsInTurn;
            hdAudioChunks = [];
            cleanupHdRecorderHardware();
            if (!isCallActive || isEnded || callEngineMode !== 'hd' || blobs.length === 0) return;
            const fullBlob = new Blob(blobs, {{ type: actualMime }});
            if (hadSpeech && fullBlob.size < 400) {{
              corruptMediaRecCount++;
              if (corruptMediaRecCount >= 2) {{
                forceWavFallback = true;
              }}
            }} else if (fullBlob.size >= 400) {{
              corruptMediaRecCount = 0;
            }}
            if (recDurMs < 350 || (!hadSpeech && maxRms < 0.008) || maxRms < 0.008 || fullBlob.size < 400) {{
              if (chkAutoListen && chkAutoListen.checked && hdSilenceSkips < 12) {{
                hdSilenceSkips++;
                setStatus('កំពុងស្ដាប់...', '🔄 រំលងសំឡេងស្ងាត់ — បន្តស្ដាប់ខ្មែរ...', 'state-listening');
                setTimeout(function() {{
                  if (isCallActive && !isEnded && callEngineMode === 'hd' && !hdIsRecording && !hdIsThinking && !isFastKhTtsPlaying) {{
                    startHdRecording();
                  }}
                }}, 300);
              }} else {{
                setStatus('🎯 ខ្មែរច្បាស់ (v13.0 PureKhmer-Num)', 'សំឡេងខ្លី ឬស្ងាត់ពេក — សូមចុច «🎙️ ចុចនិយាយ» និយាយម្ដងទៀត');
              }}
              return;
            }}
            submitHdAudioBlob(fullBlob, actualMime, '', 0, 'MediaRec');
          }};
        }} else if (hdCtx && typeof hdCtx.createScriptProcessor === 'function') {{
          try {{
            hdUsingWavFallback = true;
            hdWavBuffers = [];
            hdWavPreRoll = [];
            hdWavPreRollSamples = 0;
            hdAdaptiveFloor = 0.004;
            if (hdCtx.state === 'suspended') {{
              await hdCtx.resume().catch(function() {{}});
            }}
            micEngineLabel = 'HD-WAV';
            micSampleRateHz = hdCtx.sampleRate || 48000;
            hdWavSource = hdCtx.createMediaStreamSource(hdMediaStream);
            hdGainNode = hdCtx.createBiquadFilter();
            hdGainNode.type = 'lowpass';
            hdGainNode.frequency.value = Math.min(7200, Math.floor((hdCtx.sampleRate || 48000) * 0.45));
            hdGainNode.Q.value = 0.707;
            hdWavProcessor = hdCtx.createScriptProcessor(2048, 1, 1);
            const silentNode = hdCtx.createGain();
            silentNode.gain.value = 0.00001;
            hdWavProcessor.onaudioprocess = function(ev) {{
              if (!hdIsRecording || isEnded || !isCallActive) return;
              // Echo Guard: ignore auto-VAD trigger while AI TTS is playing unless Headphones Mode is enabled
              if (isFastKhTtsPlaying && !(chkHeadphonesMode && chkHeadphonesMode.checked)) return;
              const chData = ev.inputBuffer.getChannelData(0);
              let sumSq = 0;
              const copy = new Float32Array(chData.length);
              for (let i = 0; i < chData.length; i++) {{
                const clamped = Math.max(-1, Math.min(1, chData[i] || 0));
                copy[i] = clamped;
                sumSq += clamped * clamped;
              }}
              const curRms = Math.sqrt(sumSq / Math.max(1, chData.length));
              const wavRateNow = (hdCtx && hdCtx.sampleRate) ? hdCtx.sampleRate : 48000;
              const adaptiveThresh = Math.max(0.010, Math.min(0.032, hdAdaptiveFloor * 2.6));
              if (!hdDetectedSpeech) {{
                if (curRms < adaptiveThresh) {{
                  hdAdaptiveFloor = hdAdaptiveFloor * 0.92 + curRms * 0.08;
                }}
                // Keep ~0.3s pre-roll ring buffer so Khmer opening syllables are never clipped
                hdWavPreRoll.push(copy);
                hdWavPreRollSamples += copy.length;
                const maxPreSamples = Math.round(wavRateNow * 0.30);
                while (hdWavPreRollSamples > maxPreSamples && hdWavPreRoll.length > 1) {{
                  hdWavPreRollSamples -= hdWavPreRoll.shift().length;
                }}
              }} else {{
                hdWavBuffers.push(copy);
              }}
              lastHdRawRms = curRms;
              micLastRms = curRms;
              if (curRms > hdMaxRmsInTurn) hdMaxRmsInTurn = curRms;
              if (micLevelFillEl) micLevelFillEl.style.width = computeLogDbPercent(curRms) + '%';
              animateOrbLevel(Math.min(1, curRms * 5.0));
              const nowCb = performance.now();
              if (curRms > 0.001) {{
                hdRecordLastNonZeroTs = nowCb;
                if (micSilentHintEl) micSilentHintEl.classList.remove('visible');
              }}
              if (curRms >= adaptiveThresh) {{
                if (!hdDetectedSpeech) {{
                  hdSpeechStartTs = nowCb;
                  hdWavBuffers = hdWavPreRoll.concat([copy]);
                  hdWavPreRoll = [];
                  hdWavPreRollSamples = 0;
                }}
                hdDetectedSpeech = true;
                hdLastSpeechTs = nowCb;
              }}
            }};
            hdWavSource.connect(hdGainNode);
            hdGainNode.connect(hdWavProcessor);
            hdWavProcessor.connect(silentNode);
            silentNode.connect(hdCtx.destination);
            wavRecorderReady = true;
          }} catch (wavErr) {{
            hdUsingWavFallback = false;
          }}
        }}

        if (!mediaRecorderOk && !wavRecorderReady) {{
          cleanupHdRecorderHardware();
          showAlert('⚠️ WebView នេះមិនគាំទ្រការថតសំឡេងផ្ទាល់ទេ សូមប្រើប្រអប់វាយសំណួរខាងលើ។');
          return;
        }}

        hdIsRecording = true;
        hdDetectedSpeech = false;
        hdSpeechStartTs = 0;
        hdMaxRmsInTurn = 0;
        hdRecordStartTs = performance.now();
        hdLastSpeechTs = hdRecordStartTs;
        let hdRecordLastNonZeroTs = hdRecordStartTs;
        if (btnHdTalk) {{
          btnHdTalk.classList.add('recording');
          btnHdTalk.textContent = '📤 ផ្ញើភ្លាម';
        }}
        setStatus('🎙️ MediaRecorder កំពុងស្ដាប់...', 'និយាយខ្មែរច្បាស់ — ឈប់ 1.0s ផ្ញើស្វ័យប្រវត្តិ (ឬចុច «📤 ផ្ញើភ្លាម»)', 'state-listening');

        try {{
          let hdAnalyser = null;
          let hdAnalyserBuf = null;
          if (!hdUsingWavFallback && hdCtx) {{
            if (hdCtx.state === 'suspended') hdCtx.resume().catch(function() {{}});
            const fallbackSrc = hdCtx.createMediaStreamSource(hdMediaStream);
            hdAnalyser = hdCtx.createAnalyser();
            hdAnalyser.fftSize = 512;
            fallbackSrc.connect(hdAnalyser);
            hdAnalyserBuf = new Float32Array(hdAnalyser.fftSize);
          }}
          hdMonitorInterval = setInterval(function() {{
            if (!hdIsRecording || isEnded || !isCallActive) return;
            const nowP = performance.now();
            let curRms = lastHdRawRms;
            if (hdAnalyser && hdAnalyserBuf) {{
              hdAnalyser.getFloatTimeDomainData(hdAnalyserBuf);
              let sum = 0;
              for (let i = 0; i < hdAnalyserBuf.length; i++) sum += hdAnalyserBuf[i] * hdAnalyserBuf[i];
              curRms = Math.sqrt(sum / hdAnalyserBuf.length);
              if (micLevelFillEl) micLevelFillEl.style.width = computeLogDbPercent(curRms) + '%';
              animateOrbLevel(Math.min(1, curRms * 5.0));
              if (curRms > hdMaxRmsInTurn) hdMaxRmsInTurn = curRms;
              if (curRms > 0.002) {{
                hdRecordLastNonZeroTs = nowP;
                if (micSilentHintEl) micSilentHintEl.classList.remove('visible');
              }}
              if (curRms >= 0.012) {{
                if (!hdDetectedSpeech) hdSpeechStartTs = nowP;
                hdDetectedSpeech = true;
                hdLastSpeechTs = nowP;
              }}
            }}
            if (isFastKhTtsPlaying && !(chkHeadphonesMode && chkHeadphonesMode.checked)) return;
            if ((nowP - hdRecordLastNonZeroTs) >= 4000) {{
              if (micSilentHintEl) micSilentHintEl.classList.add('visible');
            }}
            if (hdDetectedSpeech && hdSpeechStartTs > 0 && (nowP - hdSpeechStartTs) >= 350 && (nowP - hdLastSpeechTs) >= 1000 && (nowP - hdRecordStartTs) >= 350) {{
              stopHdRecording(true);
            }} else if ((nowP - hdRecordStartTs) >= 28000) {{
              stopHdRecording(true);
            }}
          }}, 100);
        }} catch (e) {{}}

        if (!hdUsingWavFallback && hdMediaRecorder) {{
          hdMediaRecorder.start(250);
        }}
      }}

      function startFastKhSpeechRecognition() {{
        fastKhInputModeLabel = 'WebSpeech';
        updateFastKhDiagUI();
        let rec = null;
        try {{
          rec = new SpeechRecClass();
          rec.lang = 'km-KH';
          rec.interimResults = true;
          rec.continuous = false;
        }} catch (e) {{
          speechRecSessionFailed = true;
          webSpeechBroken = true;
          startHdMediaRecorderCapture();
          return;
        }}

        fastKhSpeechRec = rec;
        hdIsRecording = true;
        const speechStartPerf = performance.now();
        let finalTranscript = '';
        let latestTranscript = '';
        let submittedFlag = false;
        rec._manualCancel = false;

        if (btnHdTalk) {{
          btnHdTalk.classList.add('recording');
          btnHdTalk.textContent = '📤 ផ្ញើភ្លាម';
        }}
        setStatus('🎙️ កំពុងស្ដាប់ខ្មែរផ្ទាល់...', 'និយាយខ្មែរ (ឈប់ 1.0s ផ្ញើស្វ័យប្រវត្តិ • ឬចុច «📤 ផ្ញើភ្លាម»)', 'state-listening');

        rec.onresult = function(ev) {{
          if (!ev || !ev.results) return;
          let fin = '';
          let interim = '';
          for (let i = 0; i < ev.results.length; i++) {{
            const seg = ev.results[i][0] ? String(ev.results[i][0].transcript || '') : '';
            if (ev.results[i].isFinal) fin += seg + ' ';
            else interim += seg + ' ';
          }}
          finalTranscript = fin.trim();
          latestTranscript = (fin + ' ' + interim).trim();
          if (latestTranscript) {{
            hdSilenceSkips = 0;
            setUserSubtitleText(latestTranscript + (interim ? ' ...' : ''), true);
            if (micLevelFillEl) {{
              micLevelFillEl.style.width = '68%';
              micLevelFillEl.classList.add('gate-open');
              micLevelFillEl.classList.remove('gate-zero');
            }}
            animateOrbLevel(0.45);
            if (fastKhSilenceSubmitTimer) clearTimeout(fastKhSilenceSubmitTimer);
            fastKhSilenceSubmitTimer = setTimeout(function() {{
              fastKhSilenceSubmitTimer = null;
              if (hdIsRecording && fastKhSpeechRec === rec && latestTranscript) {{
                stopFastKhSpeechRecognition(true);
              }}
            }}, 1000);
          }}
        }};

        rec.onerror = function(ev) {{
          const errCode = String((ev && ev.error) || '');
          if (fastKhSilenceSubmitTimer) {{
            clearTimeout(fastKhSilenceSubmitTimer);
            fastKhSilenceSubmitTimer = null;
          }}
          hdIsRecording = false;
          if (btnHdTalk) {{
            btnHdTalk.classList.remove('recording');
            btnHdTalk.textContent = '🎙️ ចុចនិយាយ';
          }}
          fastKhSpeechRec = null;
          if (errCode === 'aborted' || rec._manualCancel) return;
          if (errCode === 'no-speech') {{
            if (chkAutoListen && chkAutoListen.checked && isCallActive && !isEnded && callEngineMode === 'hd' && !hdIsThinking && hdSilenceSkips < 12) {{
              hdSilenceSkips++;
              setStatus('កំពុងស្ដាប់...', '🔄 រង់ចាំសំឡេងខ្មែរ (Auto-Listen)...', 'state-listening');
              setTimeout(function() {{
                if (isCallActive && !isEnded && callEngineMode === 'hd' && !hdIsRecording && !hdIsThinking && !isFastKhTtsPlaying) {{
                  startHdRecording();
                }}
              }}, 250);
            }} else {{
              setStatus('🎯 ខ្មែរច្បាស់ (v13.0 PureKhmer-Num)', 'មិនទាន់ឮសំឡេង — ចុច «🎙️ ចុចនិយាយ» ម្ដងទៀត', 'state-listening');
            }}
            return;
          }}
          // Automatic fallback to Path 2 (MediaRecorder) when WebSpeech unavailable/blocked on Desktop/WebView
          speechRecSessionFailed = true;
          webSpeechBroken = true;
          startHdMediaRecorderCapture();
        }};

        rec.onend = function() {{
          if (fastKhSilenceSubmitTimer) {{
            clearTimeout(fastKhSilenceSubmitTimer);
            fastKhSilenceSubmitTimer = null;
          }}
          if (fastKhSpeechRec === rec) fastKhSpeechRec = null;
          hdIsRecording = false;
          if (btnHdTalk) {{
            btnHdTalk.classList.remove('recording');
            btnHdTalk.textContent = '🎙️ ចុចនិយាយ';
          }}
          if (micLevelFillEl) {{
            micLevelFillEl.style.width = '0%';
            micLevelFillEl.classList.remove('gate-open');
          }}
          animateOrbLevel(0.04);
          if (rec._manualCancel || submittedFlag || !isCallActive || isEnded || callEngineMode !== 'hd') return;
          const cleanOut = String(finalTranscript || latestTranscript || '').trim();
          if (cleanOut) {{
            submittedFlag = true;
            const sttElapsed = Math.round(performance.now() - speechStartPerf);
            submitHdAudioBlob(null, '', cleanOut, sttElapsed, 'WebSpeech');
          }} else if (chkAutoListen && chkAutoListen.checked && !hdIsThinking && !isFastKhTtsPlaying && hdSilenceSkips < 12) {{
            hdSilenceSkips++;
            setTimeout(function() {{
              if (isCallActive && !isEnded && callEngineMode === 'hd' && !hdIsRecording && !hdIsThinking && !isFastKhTtsPlaying) {{
                startHdRecording();
              }}
            }}, 250);
          }}
        }};

        try {{
          rec.start();
        }} catch (startErr) {{
          hdIsRecording = false;
          fastKhSpeechRec = null;
          speechRecSessionFailed = true;
          webSpeechBroken = true;
          startHdMediaRecorderCapture();
        }}
      }}

      async function startHdRecording() {{
        if (!isCallActive || isEnded || hdIsRecording || hdIsThinking) return;
        unlockMobileAudioGestureSync();
        unlockHdAudioOnGesture();
        stopHdPlayback(); // 0% Echo: immediately stop any AI audio before mic opens
        hideAlert();
        if (micSilentHintEl) micSilentHintEl.classList.remove('visible');

        if (SpeechRecClass && !webSpeechBroken && !speechRecSessionFailed) {{
          startFastKhSpeechRecognition();
          return;
        }}
        await startHdMediaRecorderCapture();
      }}

      function syncAutoListenUI() {{
        const isOn = !!(chkAutoListen && chkAutoListen.checked);
        if (btnHdAutoListenPill) {{
          btnHdAutoListenPill.classList.toggle('active', isOn);
          btnHdAutoListenPill.textContent = isOn ? '🔄 ស្ដាប់បន្តស្វ័យប្រវត្តិ: ON' : '🔄 ស្ដាប់បន្តស្វ័យប្រវត្តិ: OFF';
        }}
      }}

      const KhmerHdController = {{
        start: function() {{
          setConnectionDot('connected');
          setReconnectVisible(false);
          if (wsTalkModeBar) wsTalkModeBar.style.display = 'none';
          if (liveWsKhmerNotice) liveWsKhmerNotice.style.display = 'none';
          if (hdQuickTextBar) hdQuickTextBar.style.display = 'flex';
          if (fastkhDiagLineEl) fastkhDiagLineEl.style.display = 'block';
          if (btnHdAutoListenPill) {{
            btnHdAutoListenPill.style.display = 'inline-flex';
            if (chkAutoListen) {{
              try {{
                chkAutoListen.checked = (localStorage.getItem('gemini_live_auto_listen') !== '0');
              }} catch (e) {{
                chkAutoListen.checked = true;
              }}
            }}
            syncAutoListenUI();
          }}
          if (btnSwitchHdHint) btnSwitchHdHint.style.display = 'none';
          if (modelBadgeEl) modelBadgeEl.textContent = '🎯 v13.0 PureKhmer-Num • ' + fastKhDiagModel;
          if (latencyBadgeEl) latencyBadgeEl.textContent = '⚡ Total: --- ms';
          setStatus('🎯 ខ្មែរច្បាស់ (v13.0 PureKhmer-Num)', 'ចុច «🎙️ ចុចនិយាយ» ដើម្បីចាប់ផ្ដើម — រួចសន្ទនាបន្តស្វ័យប្រវត្តិ (Hands-Free)', 'state-listening');
          updateFastKhDiagUI();
          syncBottomControlsVisibility();
        }},
        stop: function() {{
          hdTurnSeq++;
          stopFastKhSpeechRecognition(false);
          stopHdRecording(false);
          stopHdPlayback();
        }}
      }};

      function syncWsTalkModeUI() {{
        const isPtt = (wsTalkMode === 'ptt');
        if (btnWsHandsfree) btnWsHandsfree.classList.toggle('active', !isPtt);
        if (btnWsPtt) btnWsPtt.classList.toggle('active', isPtt);
        if (wsPttCol) wsPttCol.style.display = isPtt ? 'flex' : 'none';
        if (btnWsPttHold) {{
          btnWsPttHold.classList.toggle('recording', isPtt && wsPttActive);
          btnWsPttHold.textContent = wsPttActive ? '🎙️ កំពុងនិយាយ...' : '🎙️ ចុច/សង្កត់និយាយ';
        }}
      }}

      function setWsTalkMode(mode) {{
        wsTalkMode = (mode === 'ptt') ? 'ptt' : 'handsfree';
        wsPttActive = false;
        gateState = 'ZERO';
        preRollRing = [];
        preRollTotalMs = 0;
        syncWsTalkModeUI();
        updateMicDiagUI(true);
        if (callEngineMode === 'ws' && isSetupComplete && !isMuted && !isEnded) {{
          if (wsTalkMode === 'ptt') {{
            setStatus('🎙️ ចុចនិយាយ (Fast-Turn)', 'ចុច ឬសង្កត់ «🎙️ ចុចនិយាយ» ដើម្បីនិយាយ រួចលែងដើម្បីឱ្យ AI តបភ្លាមៗ', 'state-listening');
          }} else {{
            setStatus('កំពុងស្ដាប់...', '🟢 85Hz HPF + PeakGate 300ms + PreBuf 110ms — និយាយជាខ្មែរបានភ្លាមៗ', 'state-listening');
          }}
        }}
      }}

      function startWsPttRecording() {{
        if (!isCallActive || isEnded || callEngineMode !== 'ws') return;
        unlockMobileAudioGestureSync();
        if (isMuted) {{
          isMuted = false;
          btnMute.classList.remove('muted');
          btnMute.textContent = '🎙️';
          lblMute.textContent = 'មីក្រូ';
        }}
        stopAiPlayback(false);
        wsPttActive = true;
        gateState = 'OPEN';
        const nowMs = Date.now();
        turnSpeechStartMs = nowMs;
        tLastSpeechMs = nowMs;
        tGateZeroMs = 0;
        tFirstAudioMs = 0;
        turnPeakEnergy = 0;
        quietSinceMs = 0;
        speechStartTs = nowMs;
        speechEndTs = 0;
        ttfaVoiceDropTs = 0;
        awaitingFirstAudioChunk = false;
        turnTtfaRecorded = false;
        syncWsTalkModeUI();
        updateMicDiagUI(true);
        setStatus('🎙️ កំពុងនិយាយ...', 'កំពុងបញ្ជូនសំឡេង 16kHz PCM — លែងដៃ ឬចុចម្ដងទៀតដើម្បីឱ្យ AI តបភ្លាមៗ', 'state-listening');
      }}

      function stopWsPttAndTriggerReply() {{
        if (!wsPttActive) return;
        const nowMs = Date.now();
        wsPttActive = false;
        gateState = 'ZERO';
        preRollRing = [];
        preRollTotalMs = 0;
        userSpeechConfirmed = true;
        tLastSpeechMs = nowMs;
        tGateZeroMs = nowMs;
        tFirstAudioMs = 0;
        turnPeakEnergy = 0;
        turnSpeechStartMs = 0;
        quietSinceMs = 0;
        speechEndTs = nowMs;
        awaitingFirstAudioChunk = true;
        turnTtfaRecorded = false;
        syncWsTalkModeUI();
        if (btnWsPttHold) {{
          btnWsPttHold.textContent = '📤 ឱ្យ AI តបភ្លាម';
          setTimeout(function() {{
            if (!wsPttActive && btnWsPttHold) syncWsTalkModeUI();
          }}, 850);
        }}
        if (micLevelFillEl) {{
          micLevelFillEl.classList.remove('gate-open');
          micLevelFillEl.classList.add('gate-zero');
        }}
        updateMicDiagUI(true);
        // Zero-Hangover Instant PTT (0ms hangover): cut to Digital-Zero (0) immediately!
        sendWsAudioB64(makeDigitalZeroB64(MIC_CHUNK_SAMPLES));
        if (callEngineMode === 'ws' && isSetupComplete && !isEnded) {{
          setStatus('⏳ កំពុងឆ្លើយតបភ្លាមៗ...', '📤 Instant PTT (0ms Hangover) -> AI កំពុងឆ្លើយ', 'state-listening');
        }}
      }}

      function switchEngineMode(nextMode, forceInit) {{
        const targetMode = (nextMode === 'ws') ? 'ws' : 'hd';
        if (!forceInit && targetMode === callEngineMode && isCallActive && !isEnded) return;
        activeSessionId++;
        cleanupAllAudioAndSockets('ModeSwitch');
        callEngineMode = targetMode;
        if (!forceInit) {{
          try {{ localStorage.setItem(LIVE_TAB_STORAGE_KEY, (targetMode === 'ws') ? 'ws_live' : 'fast_kh'); }} catch (e) {{}}
        }}
        isCallActive = true;
        isEnded = false;
        hideAlert();
        if (targetMode === 'hd') {{
          LiveWsController.stop();
          KhmerHdController.start();
        }} else {{
          KhmerHdController.stop();
          if (fastkhDiagLineEl) fastkhDiagLineEl.style.display = 'none';
          if (wsTalkModeBar) wsTalkModeBar.style.display = 'flex';
          if (liveWsKhmerNotice) liveWsKhmerNotice.style.display = 'block';
          syncWsTalkModeUI();
          if (hdQuickTextBar) hdQuickTextBar.style.display = 'none';
          if (btnHdAutoListenPill) btnHdAutoListenPill.style.display = 'none';
          if (btnSwitchHdHint) btnSwitchHdHint.style.display = 'none';
          if (modelBadgeEl) modelBadgeEl.textContent = '🤖 v13.0 PureKhmer-Num • ' + PRIMARY_LIVE_MODEL;
          if (latencyBadgeEl) latencyBadgeEl.textContent = '⚡ Wait: --- ms';
          updateMicDiagUI(true);
          syncBottomControlsVisibility();
          LiveWsController.start();
        }}
      }}

      // Instant 0ms Force-Hangup Handler (Zero async wait, 300ms double-tap debounce)
      function forceHangupCall(closeMiniApp) {{
        const nowTap = performance.now();
        if (!closeMiniApp && (nowTap - lastEndTapTs) < 300) return;
        lastEndTapTs = nowTap;

        isCallActive = false;
        isEnded = true;
        activeSessionId++;
        cleanupAllAudioAndSockets('ForceHangup');
        releaseWakeLock();
        LiveWsController.stop();
        KhmerHdController.stop();
        setConnectionDot('disconnected');
        setReconnectVisible(false);

        playbackGain = null;
        playbackCompressor = null;
        if (sharedAudioCtx) {{ try {{ sharedAudioCtx.close(); }} catch (e) {{}} sharedAudioCtx = null; }}

        syncBottomControlsVisibility();
        setStatus('បានបិទខលរួចរាល់', 'ចុច «📞 តេម្ដងទៀត» ដើម្បីចាប់ផ្ដើម ឬ «✕ បិទផ្ទាំង»');
        if (closeMiniApp) {{
          try {{
            if (window.Telegram && window.Telegram.WebApp) {{
              window.Telegram.WebApp.close();
            }}
          }} catch (e) {{}}
        }}
      }}

      function bindInstantHangup(btnEl, closeMiniApp) {{
        if (!btnEl) return;
        btnEl.addEventListener('pointerup', function(ev) {{
          ev.preventDefault();
          forceHangupCall(closeMiniApp);
        }});
        btnEl.addEventListener('click', function(ev) {{
          ev.preventDefault();
          forceHangupCall(closeMiniApp);
        }});
      }}

      bindInstantHangup(btnEnd, false);
      bindInstantHangup(btnEndWs, false);
      bindInstantHangup(btnTopClose, true);
      bindInstantHangup(btnCloseWebapp, true);

      if (btnToggleSettings && settingsDrawer) {{
        btnToggleSettings.addEventListener('click', function() {{
          const opened = settingsDrawer.classList.toggle('open');
          if (opened) refreshMicDeviceList();
        }});
      }}
      if (btnWsHandsfree) {{
        btnWsHandsfree.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          setWsTalkMode('handsfree');
        }});
      }}
      if (btnWsPtt) {{
        btnWsPtt.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          setWsTalkMode('ptt');
        }});
      }}
      if (btnWsPttHold) {{
        btnWsPttHold.addEventListener('pointerdown', function(ev) {{
          if (ev) ev.preventDefault();
          wsPttDownTs = performance.now();
          if (!wsPttActive) {{
            startWsPttRecording();
          }} else {{
            stopWsPttAndTriggerReply();
            wsPttDownTs = 0;
          }}
        }});
        ['pointerup', 'pointercancel'].forEach(function(evtName) {{
          btnWsPttHold.addEventListener(evtName, function(ev) {{
            if (ev) ev.preventDefault();
            if (wsPttActive && wsPttDownTs > 0 && (performance.now() - wsPttDownTs) >= 260) {{
              stopWsPttAndTriggerReply();
            }}
            wsPttDownTs = 0;
          }});
        }});
      }}
      if (micDeviceSelect) {{
        micDeviceSelect.addEventListener('change', function() {{
          selectedMicDeviceId = String(micDeviceSelect.value || '').trim();
          try {{ localStorage.setItem('gemini_live_mic_device_id', selectedMicDeviceId); }} catch (e) {{}}
          if (callEngineMode === 'ws' && isCallActive && !isEnded) {{
            initCaptureEngine(true);
          }}
        }});
      }}
      if (noiseGateSelect) {{
        noiseGateSelect.addEventListener('change', function() {{
          const v = String(noiseGateSelect.value || 'off').trim();
          noiseGateLevel = (v === 'gentle' || v === 'strong') ? v : 'off';
          gateState = (noiseGateLevel === 'off') ? 'DIRECT' : 'ZERO';
          preRollRing = [];
          preRollTotalMs = 0;
          try {{ localStorage.setItem(NOISE_GATE_STORAGE_KEY, noiseGateLevel); }} catch (e) {{}}
          updateMicDiagUI(true);
        }});
      }}
      if (navigator.mediaDevices && typeof navigator.mediaDevices.addEventListener === 'function') {{
        navigator.mediaDevices.addEventListener('devicechange', refreshMicDeviceList);
      }}
      if (micGainSlider) {{
        micGainSlider.addEventListener('input', function() {{
          const g = Math.min(MAX_MANUAL_MIC_GAIN, Math.max(MIN_MANUAL_MIC_GAIN, parseFloat(micGainSlider.value) || DEFAULT_MANUAL_MIC_GAIN));
          manualMicGain = Math.round(g * 10) / 10;
          if (micGainValueEl) micGainValueEl.textContent = manualMicGain.toFixed(1) + 'x';
          try {{ localStorage.setItem('gemini_live_mic_gain_v10', manualMicGain.toFixed(1)); }} catch (e) {{}}
        }});
      }}
      if (btnRecalibrateNoise) {{
        btnRecalibrateNoise.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          recalibrateRoomNoise();
        }});
      }}
      if (btnEngineHd) {{
        btnEngineHd.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          switchEngineMode('hd');
        }});
      }}
      if (btnEngineWs) {{
        btnEngineWs.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          switchEngineMode('ws');
        }});
      }}
      if (chkAutoListen) {{
        try {{
          chkAutoListen.checked = (localStorage.getItem('gemini_live_auto_listen') !== '0');
        }} catch (e) {{
          chkAutoListen.checked = true;
        }}
        syncAutoListenUI();
        chkAutoListen.addEventListener('change', function() {{
          try {{ localStorage.setItem('gemini_live_auto_listen', chkAutoListen.checked ? '1' : '0'); }} catch (e) {{}}
          syncAutoListenUI();
        }});
      }}
      if (btnMicLoopbackTest) {{
        btnMicLoopbackTest.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          runMicLoopbackTest();
        }});
      }}
      if (btnSwitchHdHint) {{
        btnSwitchHdHint.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          btnSwitchHdHint.style.display = 'none';
          switchEngineMode('hd');
        }});
      }}
      if (btnWsNoticeSwitchHd) {{
        btnWsNoticeSwitchHd.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          switchEngineMode('hd');
        }});
      }}
      if (chkNoiseSuppression) {{
        try {{
          noiseSuppressionEnabled = (localStorage.getItem('gemini_live_noise_suppression') !== '0');
          chkNoiseSuppression.checked = noiseSuppressionEnabled;
        }} catch (e) {{
          noiseSuppressionEnabled = true;
        }}
        chkNoiseSuppression.addEventListener('change', function() {{
          noiseSuppressionEnabled = !!chkNoiseSuppression.checked;
          try {{ localStorage.setItem('gemini_live_noise_suppression', noiseSuppressionEnabled ? '1' : '0'); }} catch (e) {{}}
          if (callEngineMode === 'ws' && isCallActive && !isEnded) {{
            initCaptureEngine(true);
          }}
        }});
      }}
      if (btnHdAutoListenPill && chkAutoListen) {{
        btnHdAutoListenPill.addEventListener('click', function() {{
          chkAutoListen.checked = !chkAutoListen.checked;
          try {{ localStorage.setItem('gemini_live_auto_listen', chkAutoListen.checked ? '1' : '0'); }} catch (e) {{}}
          syncAutoListenUI();
        }});
      }}
      if (btnHdTalk) {{
        btnHdTalk.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          if (!isCallActive || isEnded) return;
          if (hdIsThinking) return;
          if (hdIsRecording) {{
            stopHdRecording(true);
          }} else {{
            startHdRecording();
          }}
        }});
      }}
      if (btnHdStopAudio) {{
        btnHdStopAudio.addEventListener('click', function() {{
          stopHdPlayback();
          if (isCallActive && !isEnded && callEngineMode === 'hd' && !hdIsRecording && !hdIsThinking) {{
            setStatus('ស្ដាប់ខ្មែរច្បាស់ 100%', 'ចុចប៊ូតុង «🎙️ ចុចនិយាយ» ដើម្បីសួរជាភាសាខ្មែរ', 'state-listening');
          }}
        }});
      }}
      if (btnReopenCall) {{
        btnReopenCall.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          switchEngineMode(callEngineMode);
        }});
      }}

      if (btnHdCamera) {{
        btnHdCamera.addEventListener('click', toggleCamera);
      }}
      function syncDepthUI(val) {{
        const modeVal = (val === 'deep' || val === 'short') ? val : 'fast';
        if (depthSelect) depthSelect.value = modeVal;
        if (depthPill) {{
          if (modeVal === 'deep') {{
            depthPill.textContent = '🧠 ស៊ីជម្រៅ';
          }} else if (modeVal === 'short') {{
            depthPill.textContent = '⚡ ខ្លីសង្ខេប';
          }} else {{
            depthPill.textContent = '⚡ លឿន & ច្បាស់';
          }}
          depthPill.classList.toggle('active', modeVal === 'deep');
        }}
      }}
      if (depthSelect) {{
        depthSelect.addEventListener('change', function() {{
          syncDepthUI(depthSelect.value);
          if (callEngineMode === 'ws' && isCallActive && !isEnded) {{
            LiveWsController.connectAttempt(0, '', 'depth_switch', false);
          }}
        }});
      }}
      if (depthPill) {{
        depthPill.addEventListener('click', function() {{
          const curV = depthSelect ? depthSelect.value : 'fast';
          const nextV = (curV === 'deep') ? 'fast' : 'deep';
          syncDepthUI(nextV);
          if (callEngineMode === 'ws' && isCallActive && !isEnded) {{
            LiveWsController.connectAttempt(0, '', 'depth_switch', false);
          }}
        }});
      }}
      if (btnExpandSubtitles && subtitlesCardEl) {{
        btnExpandSubtitles.addEventListener('click', function() {{
          const expanded = subtitlesCardEl.classList.toggle('expanded');
          btnExpandSubtitles.textContent = expanded ? '⤡ បង្រួមវិញ' : '⤢ ពង្រីកអានពេញ';
        }});
      }}
      function sendHdQuickText() {{
        if (!hdTextInput || !isCallActive || isEnded || hdIsThinking) return;
        const txt = String(hdTextInput.value || '').trim();
        if (!txt) return;
        hdTextInput.value = '';
        unlockHdAudioOnGesture();
        stopHdPlayback();
        submitHdAudioBlob(null, '', txt, 0, 'Text');
      }}
      if (btnEditHeard && hdTextInput) {{
        btnEditHeard.addEventListener('click', function() {{
          if (!lastEditableHeardText) return;
          hdTextInput.value = lastEditableHeardText;
          try {{ hdTextInput.focus(); }} catch (e) {{}}
        }});
      }}
      if (btnHdSendText) {{
        btnHdSendText.addEventListener('click', sendHdQuickText);
      }}
      if (hdTextInput) {{
        hdTextInput.addEventListener('keydown', function(ev) {{
          if (ev.key === 'Enter') {{
            ev.preventDefault();
            sendHdQuickText();
          }}
        }});
      }}

      // Boot cleanly using live_tab_v13 (strict default 'fast_kh' -> 🎯 ខ្មែរច្បាស់; 1-click Tab 2 for ⚡ Live WS)
      let bootEngineMode = 'hd';
      try {{
        localStorage.removeItem('gemini_live_engine_mode');
        localStorage.removeItem('gemini_live_mode');
        localStorage.removeItem('live_tab_v121');
        localStorage.setItem('gemini_live_ui_version', 'v13.0');
        const savedTab = localStorage.getItem(LIVE_TAB_STORAGE_KEY);
        if (savedTab === 'ws_live') {{
          bootEngineMode = 'ws';
        }} else {{
          localStorage.setItem(LIVE_TAB_STORAGE_KEY, 'fast_kh');
        }}
      }} catch (e) {{}}
      syncDepthUI((depthSelect && depthSelect.value) || 'fast');
      switchEngineMode(bootEngineMode, true);
    }})();
  </script>
</body>
</html>"""


def iter_web_chat_sse_events(prompt: str, chat_id: Optional[int] = None):
    """
    Real-Time Server-Sent Events (SSE) generator for Web App / Mini App text chat (/api/chat-stream).
    Yields UTF-8 encoded `data: {...}\\n\\n` bytes chunks as soon as Gemini emits tokens (<1s TTFT)
    instead of waiting for a full buffered JSON payload.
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

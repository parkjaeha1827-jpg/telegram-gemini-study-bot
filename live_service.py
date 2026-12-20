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
    "(strictly forbidden words like \"fasih\", \"ครับ\", \"ค่ะ\", \"ណាខា\", \"សាវ៉ាត់ឌី\", \"ok\"). "
    "Pronounce Khmer words clearly at a natural steady pace, and directly answer the user's question concisely (2–4 sentences unless asked for details). "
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

    healthy_fallback_key = _gkm.filter_healthy_keys(all_keys, advance_rotation=True)[0]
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
        "gemini-2.5-flash",
        "gemini-3.5-flash",
        "gemini-3.6-flash",
        "gemini-3.7-flash",
        *(m for m in _MC_SMART_MODELS if not _mc_is_lite_model(m)),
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


def should_use_google_search(depth: str, text_prompt: str = "") -> bool:
    """
    Smart Conditional Google Search:
    - Disabled completely in `fast` / `short` mode so normal turns finish in ~1.8-3.0s.
    - Enabled only in `deep` mode when query isn't a trivial short greeting.
    """
    if str(depth or "fast").strip().lower() != "deep":
        return False
    t = (text_prompt or "").strip()
    if t and _SIMPLE_GREETING_RE.fullmatch(t):
        return False
    return True


def _build_hd_khmer_turn_prompt(
    role: str,
    voice: str,
    history: List[Dict[str, Any]],
    depth: str = "fast",
    has_image: bool = False,
    text_prompt: str = "",
) -> str:
    role_key = role if role in _HD_ROLE_GUIDES else "auto"
    is_female = (voice or "Aoede").strip() in _HD_FEMALE_VOICES
    gender_tag = "ស្ត្រី (ប្រើ «ចាស»)" if is_female else "បុរស (ប្រើ «បាទ»)"
    hist_lines: List[str] = []
    for item in (history or [])[-8:]:
        if not isinstance(item, dict):
            continue
        u_txt = str(item.get("user") or "").strip()[:180]
        a_txt = str(item.get("ai") or "").strip()[:260]
        if u_txt or a_txt:
            hist_lines.append(f"- អ្នកប្រើ៖ {u_txt or '...'} | ចម្លើយមុន៖ {a_txt or '...'}")
    hist_block = ("\n[ប្រវត្តិសន្ទនា ៨ ជុំចុងក្រោយ ដើម្បីភ្ជាប់បរិបទ]\n" + "\n".join(hist_lines)) if hist_lines else ""

    cam_note = (
        "\n- រូបភាពកាមេរ៉ាផ្ទាល់ត្រូវបានភ្ជាប់មកជាមួយ៖ ចូរពិនិត្យអក្សរ សៀវភៅ រូបមន្ត ឬវត្ថុក្នុងរូបភាពឱ្យច្បាស់ ១០០% រួចយកមកវិភាគឆ្លើយសំណួរអ្នកប្រើ។"
        if has_image
        else ""
    )
    txt_note = f'\n- សារអក្សរពីអ្នកប្រើ៖ "{text_prompt}"' if text_prompt else ""

    if depth == "short":
        depth_rule = (
            "   - ត្រូវឆ្លើយឱ្យចំសំណួរ ១០០% ជាភាសាខ្មែរធម្មជាតិ ខ្លីសង្ខេបច្បាស់ ១ ទៅ ៣ ប្រយោគ "
            "(ហាមចាកប្រធានបទ ហាមប្រើ Markdown ** ឬ #)។"
        )
    elif depth == "deep":
        depth_rule = (
            "   - ត្រូវឆ្លើយឱ្យ **ចំប្រធានបទ ១០០% ប្រកបដោយការវិភាគស៊ីជម្រៅ ក្បោះក្បាយ និងមានរចនាសម្ព័ន្ធច្បាស់លាស់**៖ "
            "ពន្យល់មូលហេតុ (ហេតុអ្វី), យន្តការឬដំណើរការ (យ៉ាងដូចម្ដេច), និងលើកទិន្នន័យ/ឧទាហរណ៍ជាក់ស្ដែងពី Google Search បើពាក់ព័ន្ធ។ "
            "ប្រសិនបើអ្នកប្រើសុំប៉ុន្មានចំណុច (ឧ. ៥ ចំណុច) ត្រូវរៀបរាប់ពន្យល់ឱ្យគ្រប់ទាំងអស់ជាភាសាខ្មែរធម្មជាតិងាយស្ដាប់ "
            "(ហាមប្រើ Markdown ** ឬ # ឬ URL តំណភ្ជាប់ក្នុងខ្លឹមសារ ដើម្បីឱ្យសំឡេងអានរលូន)។"
        )
    else:
        depth_rule = (
            "   - ត្រូវឆ្លើយឱ្យ **ចំសំណួរ ១០០% រហ័ស ច្បាស់ និងងាយស្ដាប់ (៣ ទៅ ៥ ប្រយោគជាភាសាខ្មែរធម្មជាតិ)** "
            "ព្រមទាំងហាមប្រើ Markdown **, #, ឬ URL តំណភ្ជាប់ ដើម្បីឱ្យសំឡេងអានរលូនទាន់ចិត្ត។"
        )

    return (
        "ច្បាប់ភាសាដាច់ខាត (ZERO-THAI PURE CAMBODIAN KHMER POLICY):\n"
        "- ត្រូវស្ដាប់ និងឆ្លើយតបជា ភាសាខ្មែរស្តង់ដារកម្ពុជាសុទ្ធ ១០០% (Pure Cambodian Khmer, km-KH) តែប៉ុណ្ណោះ។\n"
        "- ហាមដាច់ខាត ០%៖ ហាមប្រើពាក្យថៃ, អក្សរថៃ, ពាក្យបន្ទរថៃ (ដូចជា ครับ, ค่ะ, คะ, นะ, นะครับ, นะคะ, ขอบคุณ, สวัสดี, เข้าใจ, โอเค, ខាប់, ខា, ណាខា, ណាខាប់, សាវ៉ាត់ឌី), ភាសាឡាវ, ឬហិណ្ឌី លាយឡំជាមួយភាសាខ្មែរដាច់ខាត!\n"
        "- ទោះបី Google Search រកឃើញប្រភពជាភាសាថៃ ឬអង់គ្លេស ក៏ត្រូវបកប្រែខ្លឹមសារទាំងស្រុងមកជា ភាសាខ្មែរសុទ្ធត្រឹមត្រូវតាមវចនានុក្រមខ្មែរ មុនឆ្លើយ។ ប្រើតែពាក្យគួរសមខ្មែរពិត (បាទ, ចាស, សួស្ដី, អរគុណ)។\n\n"
        "សំឡេងនេះគឺជា **ភាសាខ្មែរកម្ពុជា (Cambodian Khmer, km-KH)** ១០០%។ "
        "ហាមដាច់ខាតបម្លែងជាអក្សរចិន ជប៉ុន ហិណ្ឌី ឬថៃ! "
        "សូមសរសេរឡើងវិញឱ្យត្រឹមត្រូវនូវសំណួរភាសាខ្មែរក្នុង [[HEARD]] "
        "ហើយឆ្លើយឱ្យចំសំណួរជាភាសាខ្មែរសុទ្ធ ២–៤ ប្រយោគធម្មជាតិក្នុង [[REPLY]]។\n\n"
        "អ្នកគឺជាជំនួយការ AI ភាសាខ្មែរដ៏ឆ្លាតវៃ ដែលស្ដាប់សំឡេងខ្មែរ មើលកាមេរ៉ា និងឆ្លើយសំណួរបានលឿនច្បាស់។\n"
        f"- តួនាទី៖ {_HD_ROLE_GUIDES[role_key]}\n"
        f"- ភេទសំឡេង៖ {gender_tag}{cam_note}{txt_note}{hist_block}\n\n"
        "សូមឆ្លើយតបតែតាមទម្រង់ Delimiter ខាងក្រោមនេះគត់៖\n"
        "[[HEARD]]\n"
        "<អត្ថបទភាសាខ្មែរពិតដែលអ្នកប្រើទើបនិយាយ ឬពាក្យ UNCLEAR តែបើគ្មានសម្ដីមនុស្សសោះ>\n"
        "[[REPLY]]\n"
        "<ចម្លើយភាសាខ្មែរសុទ្ធ ចំប្រធានបទ ១០០%>\n\n"
        "ច្បាប់ស្ដាប់ និងឆ្លើយ (High-Accuracy Khmer ASR)៖\n"
        "1) ជំហានទី ១ ([[HEARD]])៖ ត្រូវព្យាយាមស្ដាប់ និងយល់ចេតនាភាសាខ្មែររបស់អ្នកប្រើឱ្យអស់ពីសមត្ថភាព ទោះនិយាយលឿន ឬមានសំឡេងរំខានតិចតួចក្ដី។ "
        "ដាក់ UNCLEAR តែពេលសំឡេងពិតជាស្ងាត់ឈឹង ឬគ្មានពាក្យមនុស្សនិយាយសោះប៉ុណ្ណោះ — ហាមដាក់ UNCLEAR ពេលស្ដាប់យល់ ៧០%–១០០% ឡើយ!\n"
        "2) ជំហានទី ២ ([[REPLY]])៖\n"
        f"   - បើ [[HEARD]] គឺ UNCLEAR ត្រូវសរសេរតែ៖ {HD_UNCLEAR_REPLY_KH}\n"
        f"{depth_rule}"
    )


def _synthesize_hd_tts_safe(reply_kh: str, voice_gender: str) -> Tuple[str, str, str, str]:
    """Synthesizes long/multi-sentence Pure Khmer replies strictly via Cambodian `km-KH` neural voice inside a 10s safety cap."""
    try:
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        import voice_reader_service as _vrs

        pure_txt = enforce_pure_khmer(reply_kh)
        cleaned = _vrs.clean_text_for_tts(pure_txt)
        if not cleaned:
            return "", "", "", "empty_tts_text"

        is_female = (voice_gender or "female").strip().lower() == "female"
        kh_voice = "km-KH-SreymomNeural" if is_female else "km-KH-PisethNeural"
        chunks, _trunc = _vrs.split_text_for_voice_chunks(cleaned, max_chars=360, max_chunks=4)
        if not chunks:
            chunks = [cleaned[:360]]

        def _run():
            try:
                mp3_list, eng, diag = asyncio.run(
                    _vrs._synthesize_chunks_async(chunks, kh_voice, lang_code="km")
                )
                return {"ok": bool(mp3_list), "chunks_bytes": mp3_list, "engine": f"{eng}:{kh_voice}", "diag": diag}
            except Exception:
                return _vrs.synthesize_voice_chunks(cleaned, gender=voice_gender, max_chars=360, max_chunks=4)

        pool = ThreadPoolExecutor(max_workers=1)
        try:
            fut = pool.submit(_run)
            tts_res = fut.result(timeout=10.0)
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
    Synthesizes Cambodian `km-KH-SreymomNeural` / `km-KH-PisethNeural` MP3 right after text arrives.
    """
    t0 = time.monotonic()
    text = str(req_data.get("text") or "").strip()[:1600]
    voice = str(req_data.get("voice") or "Aoede").strip()
    if not text:
        return 200, {"ok": False, "audio_base64": "", "audio_mime": "", "tts_engine": "", "error": "empty text"}
    pure_text = _clean_hd_spoken_reply(enforce_pure_khmer(text))
    voice_gender = "female" if voice in _HD_FEMALE_VOICES else "male"
    tts_b64, tts_mime, tts_engine, tts_err = _synthesize_hd_tts_safe(pure_text, voice_gender)
    tts_ms = int(round((time.monotonic() - t0) * 1000))
    return 200, {
        "ok": bool(tts_b64),
        "audio_base64": tts_b64,
        "audio_mime": tts_mime,
        "tts_engine": tts_engine,
        "tts_error": tts_err,
        "tts_ms": tts_ms,
    }


def process_live_khmer_turn(req_data: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """
    Fast Multimodal Khmer HD Voice Turn (`POST /api/live-khmer-turn`):
    - Accepts audio_base64 (`audio/wav` 16kHz normalized PCM or mobile m4a/webm) + camera image + depth
    - Uses full multimodal Flash models with `thinkingBudget: 0` + Conditional Google Search (`deep` only)
    - When `skip_tts=True` (2-Step Fast Pipeline), returns text immediately (~1.8-3s) so frontend renders
      subtitles at once and fetches `/api/live-tts` asynchronously!
    """
    import gemini_key_manager as _gkm

    t_start = time.monotonic()
    audio_b64 = str(req_data.get("audio_base64") or "").strip()
    if audio_b64.startswith("data:") and "," in audio_b64:
        audio_b64 = audio_b64.split(",", 1)[1].strip()
    image_b64 = str(req_data.get("image_base64") or "").strip()
    if image_b64.startswith("data:") and "," in image_b64:
        image_b64 = image_b64.split(",", 1)[1].strip()
    text_prompt = str(req_data.get("text_prompt") or "").strip()[:800]

    mime_type = _normalize_audio_mime_for_gemini(str(req_data.get("mime_type") or "audio/wav"))
    image_mime = _normalize_image_mime_for_gemini(str(req_data.get("image_mime") or "image/jpeg"))
    role = str(req_data.get("role") or "auto").strip().lower()
    voice = str(req_data.get("voice") or "Aoede").strip()
    raw_depth = str(req_data.get("depth") or "fast").strip().lower()
    depth = raw_depth if raw_depth in ("fast", "deep", "short") else "fast"
    skip_tts = bool(req_data.get("skip_tts", False))
    history = req_data.get("history") if isinstance(req_data.get("history"), list) else []

    if len(audio_b64) < 64 and not text_prompt:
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
    has_image = len(image_b64) >= 64
    use_search = should_use_google_search(depth, text_prompt=text_prompt)
    prompt = _build_hd_khmer_turn_prompt(
        role=role,
        voice=voice,
        history=history,
        depth=depth,
        has_image=has_image,
        text_prompt=text_prompt,
    )
    safety_settings = [
        {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
        {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
        {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
        {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
    ]

    user_parts: List[Dict[str, Any]] = []
    if len(audio_b64) >= 64:
        user_parts.append({"inlineData": {"mimeType": mime_type, "data": audio_b64}})
    if has_image:
        user_parts.append({"inlineData": {"mimeType": image_mime, "data": image_b64}})
    user_parts.append({"text": prompt})

    t_deadline = time.monotonic() + (16.0 if depth == "fast" else 22.0)
    parsed_result: Optional[Dict[str, str]] = None
    grounding_sources: List[str] = []
    used_model = ""
    errors: List[str] = []

    raw_smart = _mc_get_smart_models() if (os.environ.get("GEMINI_SMART_MODELS") or "").strip() else HD_KHMER_MODELS
    # Always prioritize full Multimodal Flash models (2.5-flash -> 3.5-flash -> 3.6-flash) before *-lite for Khmer ASR accuracy
    hd_models = tuple(
        dict.fromkeys([
            *(m for m in HD_KHMER_MODELS if not _mc_is_lite_model(m)),
            *(m for m in raw_smart if not _mc_is_lite_model(m)),
            *(m for m in raw_smart if _mc_is_lite_model(m)),
        ])
    )
    max_tokens_cap = 900 if depth == "fast" else (600 if depth == "short" else 1800)

    for model_name in hd_models:
        if parsed_result or time.monotonic() >= t_deadline - 1.5:
            break
        is_lite = _mc_is_lite_model(model_name)
        for api_key in ordered_keys[:2]:
            if parsed_result or time.monotonic() >= t_deadline - 1.5:
                break
            gen_cfg: Dict[str, Any] = {
                "temperature": 0.2,
                "maxOutputTokens": max_tokens_cap,
            }
            if not is_lite:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

            payload: Dict[str, Any] = {
                "contents": [{"role": "user", "parts": user_parts}],
                "generationConfig": gen_cfg,
                "safetySettings": safety_settings,
            }
            if use_search and not is_lite:
                payload["tools"] = [{"google_search": {}}]

            url = f"{GEMINI_API_BASE_V1BETA}/models/{model_name}:generateContent?key={api_key}"
            headers = {"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key}
            try:
                rem = max(3.5, min(10.0 if depth == "fast" else 12.0, t_deadline - time.monotonic()))
                resp = requests.post(url, json=payload, headers=headers, timeout=(3.5, rem))
                # Auto-Healing HTTP 400 Retries (strip `tools`, then `thinkingConfig` if unsupported)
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
                    raw_out = "\n".join(text_parts).strip()
                    parsed_obj = _parse_hd_delimiter_response(raw_out)
                    if parsed_obj and (parsed_obj.get("reply_khmer") or parsed_obj.get("heard_khmer") is not None):
                        parsed_result = parsed_obj
                        used_model = model_name
                        break
                    errors.append(f"{model_name}:ParseEmpty")
                else:
                    code = resp.status_code
                    err_snip = (resp.text or "")[:120]
                    errors.append(f"{model_name}:HTTP{code}")
                    _gkm.report_key_error(api_key, status_code=code, error_text=err_snip)
                    if code not in (429, 400, 403):
                        break
            except Exception as exc:
                errors.append(f"{model_name}:{type(exc).__name__}")

    turn_ms = int(round((time.monotonic() - t_start) * 1000))
    if not parsed_result:
        return 200, {
            "ok": False,
            "heard_khmer": text_prompt or "",
            "reply_khmer": "ប្រព័ន្ធកំពុងមមាញឹកបន្តិច សូមចុចនិយាយម្ដងទៀតបានទេ?",
            "audio_base64": "",
            "audio_mime": "",
            "sources": [],
            "model_used": "",
            "turn_ms": turn_ms,
            "error": " | ".join(errors[:4]),
        }

    heard_kh = enforce_pure_khmer((parsed_result.get("heard_khmer") or "").strip()) or text_prompt
    reply_kh = _clean_hd_spoken_reply(parsed_result.get("reply_khmer") or "")
    if contains_thai_lao_hindi(reply_kh):
        rewritten = _rewrite_to_pure_khmer_fast(reply_kh, ordered_keys)
        reply_kh = rewritten if rewritten else enforce_pure_khmer(reply_kh)
    else:
        reply_kh = enforce_pure_khmer(reply_kh)
    if not heard_kh and not text_prompt:
        reply_kh = HD_UNCLEAR_REPLY_KH
    elif not reply_kh:
        reply_kh = HD_UNCLEAR_REPLY_KH

    tts_b64, tts_mime, tts_engine, tts_err = ("", "", "", "")
    if not skip_tts:
        voice_gender = "female" if (voice or "Aoede").strip() in _HD_FEMALE_VOICES else "male"
        tts_b64, tts_mime, tts_engine, tts_err = _synthesize_hd_tts_safe(reply_kh, voice_gender)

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
    // Pre-fetch Live Token immediately during HTML parse for fastest possible WebSocket connect
    window.__LIVE_TOKEN_PROMISE__ = fetch('/api/live-token', {{ method: 'POST', cache: 'no-store' }})
      .then(function(r) {{ return r.json().then(function(d) {{ return {{ ok: r.ok, data: d }}; }}); }})
      .catch(function() {{ return null; }});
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
      background: linear-gradient(90deg, #38bdf8, #34d399, #fbbf24);
      transition: width 0.08s linear;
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
    .send-now-btn {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 6px 12px;
      border-radius: 999px;
      border: 1px solid rgba(16, 185, 129, 0.55);
      background: rgba(16, 185, 129, 0.22);
      color: #6ee7b7;
      font-family: inherit;
      font-size: 11.5px;
      font-weight: 700;
      cursor: pointer;
      transition: all 0.15s ease;
    }}
    .send-now-btn:active {{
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
        <button type="button" id="btn-engine-ws" class="engine-pill active" title="សន្ទនាផ្ទាល់ WebSocket (~1s Real-Time)">⚡ Live ផ្ទាល់</button>
        <button type="button" id="btn-engine-hd" class="engine-pill" title="សំឡេងខ្មែរច្បាស់ 100% (km-KH Neural)">🎯 សំឡេងខ្មែរច្បាស់ (HD)</button>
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
          <option value="deep">🧠 វិភាគស៊ីជម្រៅ (លម្អិត)</option>
          <option value="short">✨ ឆ្លើយខ្លីសង្ខេប</option>
        </select>
      </div>
      <div class="drawer-toggle-row" style="gap:10px;flex-wrap:wrap;justify-content:center;">
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
          <input type="checkbox" id="chk-noise-suppression" checked />
          <span>🔇 Noise Suppression</span>
        </label>
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
          <input type="checkbox" id="chk-auto-listen" checked />
          <span>🔄 ស្ដាប់បន្តស្វ័យប្រវត្តិ (HD)</span>
        </label>
      </div>
      <div class="mode-bar" aria-label="របៀបស្ដាប់ និងនិយាយកាត់">
        <button type="button" id="btn-mode-speaker" class="mode-pill active" title="ផ្អាកមីក្រូពេល AI និយាយ ដើម្បីការពារបន្ទរ">🔊 របៀប Speaker</button>
        <button type="button" id="btn-mode-headset" class="mode-pill" title="បើកមីក្រូជាប់រហូតសម្រាប់អ្នកពាក់កាស (Full-Duplex)">🎧 របៀបកាស</button>
      </div>
      <div class="volume-bar" aria-label="កម្រិតសំឡេងបំពង">
        <span class="volume-label">🔊 កម្រិតសំឡេង</span>
        <input id="volume-slider" class="volume-slider" type="range" min="100" max="200" step="10" value="100" />
        <span id="volume-value" class="volume-value">100%</span>
      </div>
      <div style="display:flex;justify-content:center;margin:4px 14px 2px;">
        <button type="button" id="btn-mic-loopback-test" class="mode-pill" title="ថតសំឡេង 2 វិនាទីឆ្លងកាត់ PCM16 រួចចាក់ស្ដាប់ខ្លួនឯងវិញ">🔊 តេស្តសំឡេងមីក្រូ (2 វិនាទី)</button>
      </div>
      <div id="mic-diag-line" class="mic-diag-line">Mic: init | --Hz | RMS: 0.000 | Gain: 1.0x | Sent: 0</div>
    </div>

    <div class="telemetry-bar">
      <div class="model-badge" id="model-badge">🤖 v8.0 CleanAudio</div>
      <button type="button" id="depth-pill" class="mode-pill active" style="padding:3px 9px;font-size:10.5px;" title="ប្ដូរកម្រិតវិភាគ">⚡ លឿន &amp; ច្បាស់</button>
      <button type="button" id="btn-hd-autolisten-pill" class="mode-pill active" style="display:none;padding:3px 9px;font-size:10.5px;" title="បើក/បិទការស្ដាប់បន្តស្វ័យប្រវត្តិ">🔄 ស្ដាប់បន្តស្វ័យប្រវត្តិ</button>
      <div class="timer-badge" id="session-timer-badge">⏱ 00:00:00</div>
      <div class="latency-badge" id="latency-badge">⚡ TTFA: --- ms</div>
      <div class="cam-stream-badge" id="cam-stream-badge">🟢 AI កំពុងមើលឃើញកាមេរ៉ា</div>
      <div class="soft-reconnect-badge" id="soft-reconnect-badge">🔄 កំពុងធ្វើឱ្យការតភ្ជាប់ស្រស់ស្អាត...</div>
      <button class="reconnect-pill" id="btn-reconnect" type="button">🔄 ភ្ជាប់ឡើងវិញ</button>
    </div>
  </div>

  <!-- Tier 2: Scrollable Middle Stage -->
  <div class="stage" id="stage-scroll">
    <div id="perm-alert" class="alert-box"></div>

    <div id="camera-box" class="camera-box">
      <video id="liveCameraVideo" autoplay playsinline webkit-playsinline muted></video>
      <button type="button" id="btn-switch-cam" class="cam-switch-btn" title="ប្ដូរកាមេរ៉ា (មុខ/ក្រោយ)">🔄 ប្ដូរកាមេរ៉ា (មុខ/ក្រោយ)</button>
      <div class="cam-tag" id="cam-tag">🟢 AI កំពុងមើលឃើញកាមេរ៉ា</div>
    </div>
    <canvas id="camera-canvas" width="640" height="480" style="display:none;"></canvas>

    <div class="orb-wrapper" id="live-orb">
      <div class="orb-halo" id="orb-halo"></div>
      <div class="orb-ring" id="orb-ring"></div>
      <div class="orb-core" id="orb-core"></div>
    </div>

    <div class="status-area">
      <div class="status-title" id="status-text">⚡ Live ផ្ទាល់ (v8.0 CleanAudio)</div>
      <div class="status-sub" id="status-sub">កំពុងភ្ជាប់សំឡេងខ្មែររលូន (~1s Real-Time)...</div>
      <div class="mic-meter-wrap" title="កម្រិតសំឡេងមីក្រូហ្វូនផ្ទាល់">
        <div class="mic-level-fill" id="mic-level-fill"></div>
      </div>
      <div class="mic-silent-hint" id="mic-silent-hint">⚠️ មីក្រូហ្វូនមិនទាន់ចាប់សំឡេង</div>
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
        <div class="sub-line" id="sub-user">🎤 អ្នកសួរ៖ ...</div>
        <div class="sub-line ai" id="sub-ai">🤖 ចម្លើយ៖ ...</div>
        <div class="sub-sources" id="sub-sources"></div>
        <button type="button" id="btn-switch-hd-hint" style="display:none;margin-top:6px;padding:6px 10px;border-radius:10px;border:1px solid rgba(56,189,248,0.5);background:rgba(2,132,199,0.22);color:#e0f2fe;font-family:inherit;font-size:11.5px;font-weight:700;cursor:pointer;width:100%;">🎯 ប្ដូរទៅ «សំឡេងខ្មែរច្បាស់ (HD)» ដើម្បីស្ដាប់ខ្មែរត្រូវ ១០០%</button>
      </div>
    </div>

    <div class="quick-text-bar" id="hd-quick-text-bar">
      <input type="text" id="hd-text-input" class="quick-text-input" placeholder="✍️ ឬវាយសំណួរទីនេះបើនៅកន្លែងអ៊ូអរ..." />
      <button type="button" id="btn-hd-send-text" class="quick-text-send">ផ្ញើ</button>
    </div>
  </div>

  <!-- Tier 3: Sticky Safe-Area Bottom Call Controls (Always Clickable z-index: 9999) -->
  <div class="bottom-controls" id="bottom-controls">
    <!-- Active HD Mode Controls (Optional Text/Noisy Environment Mode) -->
    <div class="controls-dock" id="hd-controls-row" style="gap:8px;display:none;">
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

      <div class="controls-dock" id="ws-controls-row" style="display:flex;">
      <div class="ctrl-col">
        <button type="button" class="ctrl-btn" id="btn-mute" title="បិទ/បើកមីក្រូហ្វូន">🎙️</button>
        <span class="ctrl-label" id="lbl-mute">មីក្រូ</span>
      </div>
      <div class="ctrl-col">
        <button type="button" class="ctrl-btn" id="btn-camera" title="បើកកាមេរ៉ាបង្ហាញផ្ទាល់">📷</button>
        <span class="ctrl-label" id="lbl-camera">កាមេរ៉ា</span>
      </div>
      <div class="ctrl-col">
        <button type="button" id="btn-interrupt" class="interrupt-btn" title="ផ្ដាច់សំឡេង AI ភ្លាមៗ">✋ កាត់</button>
      </div>
      <div class="ctrl-col">
        <button type="button" id="btn-send-now" class="send-now-btn" title="ប្រាប់ AI ឱ្យឆ្លើយភ្លាមៗក្រោយនិយាយចប់">📤 ផ្ញើភ្លាម</button>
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

      // Concise Pure-Khmer System Instruction (<120 words for sub-second Live Native Audio)
      function buildSystemInstruction(personaId, voiceName, includeRollingContext) {{
        const pid = PERSONA_LABELS[personaId] ? personaId : 'auto';
        const gender = getVoiceGender(voiceName);
        const isFemale = (gender === 'female');
        const voiceRule = isFemale
          ? 'ប្រើពាក្យ «ចាស» តាមសំឡេងស្រី។'
          : 'ប្រើពាក្យ «បាទ» តាមសំឡេងប្រុស។';

        const depthMode = (typeof depthSelect !== 'undefined' && depthSelect) ? depthSelect.value : 'fast';
        const lengthRule = (depthMode === 'short')
          ? 'ឆ្លើយ ១–២ ប្រយោគខ្លីច្បាស់។'
          : (depthMode === 'deep')
            ? 'ឆ្លើយវិភាគស៊ីជម្រៅ ៤–៦ ប្រយោគច្បាស់ៗ។'
            : 'ឆ្លើយធម្មជាតិ ២–៤ ប្រយោគចំប្រធានបទ។';

        let roleHint = '';
        if (pid === 'lover') {{
          roleHint = isFemale ? 'តួនាទី៖ សង្សារ (ហៅខ្លួនឯង អូន, ហៅអ្នកប្រើ បង, ផ្អែមល្ហែម)។' : 'តួនាទី៖ សង្សារ (ហៅខ្លួនឯង បង, ហៅអ្នកប្រើ អូន, ផ្អែមល្ហែម)។';
        }} else if (pid === 'family') {{
          roleHint = 'តួនាទី៖ គ្រួសារកក់ក្ដៅ និងបារម្ភសុខទុក្ខ។';
        }} else if (pid === 'friend') {{
          roleHint = 'តួនាទី៖ មិត្តជិតស្និទ្ធ រួសរាយ និយាយត្រង់ៗ។';
        }} else if (pid === 'teacher') {{
          roleHint = 'តួនាទី៖ គ្រូបង្រៀន ពន្យល់ងាយយល់។';
        }} else if (pid === 'doctor') {{
          roleHint = 'តួនាទី៖ គ្រូពេទ្យ ស្ងប់ស្ងាត់ ណែនាំសុខភាព។';
        }} else if (pid === 'fortune') {{
          roleHint = 'តួនាទី៖ គ្រូទស្សន៍ទាយ គួរឱ្យចាប់អារម្មណ៍។';
        }} else {{
          roleHint = 'តួនាទី៖ ដៃគូសន្ទនាឆ្លាតវៃ និងរួសរាយ។';
        }}

        let contextBlock = '';
        if (includeRollingContext && typeof conversationTurns !== 'undefined' && conversationTurns.length > 0) {{
          contextBlock =
            '\\nបរិបទមុន៖ ' +
            conversationTurns.slice(-3).map(function(t) {{
              return (t.user || '...') + ' -> ' + (t.ai || '...');
            }}).join(' | ');
        }}

        return SYSTEM_INSTRUCTION + '\\n' + voiceRule + ' ' + lengthRule + ' ' + roleHint + contextBlock;
      }}

      // Tuned Audio, Anti-Echo & Non-Blocking Camera Constants (v6.0 Stable-Live)
      const WS_BACKPRESSURE_LIMIT_BYTES = 65536;     // 64KB max bufferedAmount
      const CAM_WS_BACKPRESSURE_LIMIT_BYTES = 65536; // Only send camera frame when ws.bufferedAmount < 64KB
      const CAM_MAX_DIM = 640;                       // Crisp 640px JPEG for Live WS Vision
      const CAM_JPEG_QUALITY = 0.72;                 // Sharp readability (0.72)
      const CAM_WS_INTERVAL_MS = 1500;               // 1.5s interval so audio packets always flow first
      const CAM_SPEECH_INTERVAL_MS = 1500;
      const DEFAULT_PLAYBACK_GAIN = 1.0;             // 100% clean unclipped loudness through DynamicsCompressorNode
      const MIN_PLAYBACK_GAIN = 1.0;                 // 100%
      const MAX_PLAYBACK_GAIN = 2.0;                 // 200%
      const MIC_CHUNK_MS = 100;                      // 100ms @ 16kHz = 1600 samples / 3200 bytes Int16 LE PCM
      const MIC_CHUNK_SAMPLES = 1600;                // Exact 1600 samples per 16kHz PCM packet
      const PLAYBACK_JITTER_BUFFER_SEC = 0.22;       // 220ms Jitter Pre-Buffer for 0% stutter playback
      const PCM_COALESCE_MIN_SAMPLES = 3200;         // Coalesce chunks >=3200 samples (~133ms @ 24kHz) before creating AudioBuffer
      const SPEAKER_ECHO_GUARD_SEC = 0.05;           // Instant resume after activePlaybackSources + nextPlayTime drain
      const WATCHDOG_NO_RX_MS = 1800;
      const IDLE_SPEECH_RMS = 0.010;
      const BARGE_IN_RMS = 0.058;
      const BARGE_IN_DUCK_MS = 100;
      const BARGE_IN_STOP_MS = 200;
      const MAX_VALID_TTFA_MS = 15000;
      const SOFT_REFRESH_INTERVAL_MS = 360000;
      const HANDOVER_SILENCE_MS = 600;
      const HANDOVER_MAX_WAIT_MS = 45000;
      const HANDSHAKE_TIMEOUT_MS = 5000;
      const SHORT_LIVED_SESSION_MS = 3000;
      const RECONNECT_BACKOFF_MS = [500, 1000, 1500, 2000, 3000, 5000, 5000, 5000];
      const HEALTH_CHECK_INTERVAL_MS = 1000;         // 1s Auto-Heal Watchdog for AudioContext resume & mic track recovery
      const MAX_DIAG_LOG_LINES = 20;

      const statusTextEl = document.getElementById('status-text');
      const statusSubEl = document.getElementById('status-sub');
      const alertBoxEl = document.getElementById('perm-alert');
      const connDotEl = document.getElementById('conn-dot');
      const modelBadgeEl = document.getElementById('model-badge');
      const sessionTimerBadgeEl = document.getElementById('session-timer-badge');
      const latencyBadgeEl = document.getElementById('latency-badge');
      const camStreamBadgeEl = document.getElementById('cam-stream-badge');
      const softReconnectBadgeEl = document.getElementById('soft-reconnect-badge');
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
      const camTagEl = document.getElementById('cam-tag');
      const btnVoice = document.getElementById('btn-voice');
      const personaSelect = document.getElementById('persona-select');
      const voiceSelect = document.getElementById('voice-select');
      const depthSelect = document.getElementById('depth-select');
      const depthPill = document.getElementById('depth-pill');
      const chkAutoListen = document.getElementById('chk-auto-listen');
      const chkNoiseSuppression = document.getElementById('chk-noise-suppression');
      const btnMicLoopbackTest = document.getElementById('btn-mic-loopback-test');
      const btnSwitchHdHint = document.getElementById('btn-switch-hd-hint');
      const btnHdAutoListenPill = document.getElementById('btn-hd-autolisten-pill');
      const btnSendNow = document.getElementById('btn-send-now');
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
      const btnModeSpeaker = document.getElementById('btn-mode-speaker');
      const btnModeHeadset = document.getElementById('btn-mode-headset');
      const btnInterrupt = document.getElementById('btn-interrupt');
      const volumeSlider = document.getElementById('volume-slider');
      const volumeValueEl = document.getElementById('volume-value');

      let callEngineMode = 'ws'; // 'ws' (default ~1s Live WebSocket) | 'hd' (100% Pure Khmer km-KH Neural)
      let isCallActive = true;
      let lastEndTapTs = 0;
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
      let hdWavSource = null;
      let hdWavProcessor = null;
      let hdWavBuffers = [];
      let hdUsingWavFallback = false;
      let wsTriedModelsThisCycle = 0;
      let autoFallbackHdTimer = null;
      let ws = null;
      let wsGeneration = 0;
      let standbyWs = null;
      let standbyWsGen = 0;
      let standbyReady = false;
      let standbyTokenInfo = null;
      let standbyModelName = '';
      let standbyHandshakeTimer = null;
      let standbyForceSwapTimer = null;
      let swapOnPlaybackEnd = false;
      let handshakeTimer = null;
      let activeWsConnectedAtTs = 0;
      let aiStoppedSpeakingAtTs = 0;
      let consecutiveModelErrors = 0;
      // Single Native Hardware AudioContext Architecture (NEVER create 2 AudioContexts on mobile WebView!)
      let sharedAudioCtx = null;
      let micStream = null;
      let micSource = null;
      let lowpassFilter = null;
      let micCaptureNode = null;
      let silentSinkGain = null;
      let scriptCaptureProcessor = null;
      let playbackGain = null;
      let playbackCompressor = null;
      let isAutoHealingMic = false;
      let isLoopbackTesting = false;
      let healthCheckTick = 0;
      let noiseSuppressionEnabled = true;
      let micEngineLabel = 'init';
      let micSampleRateHz = 0;
      let micLastRms = 0;
      let micCurrentGain = 1.0;
      let micSentChunks = 0;
      let lastMicDiagRenderTs = 0;
      let workletWatchdogTimer = null;
      let workletFramesSeen = 0;
      let userVolumeGain = DEFAULT_PLAYBACK_GAIN;
      let listeningMode = 'speaker'; // 'speaker' (echo-protected default) | 'headset' (full-duplex)
      let speakerCooldownUntilTs = 0;
      let noiseGateOpenUntilTs = 0;
      let camStream = null;
      let camInterval = null;
      let currentFacing = 'environment';
      let isCameraBusy = false;
      let isEncodingCamFrame = false;
      let lastCamFrameSentTs = 0;
      let camFramesSent = 0;
      let reconnectTimer = null;
      let softRefreshTimer = null;
      let healthCheckInterval = null;
      let sessionTimerInterval = null;
      let sessionStartEpochMs = 0;
      let wakeLockSentinel = null;
      const micLevelFillEl = document.getElementById('mic-level-fill');
      const micSilentHintEl = document.getElementById('mic-silent-hint');
      const subUserEl = document.getElementById('sub-user');
      const subAiEl = document.getElementById('sub-ai');
      const subBodyEl = document.getElementById('subtitles-body');
      const btnToggleSubtitles = document.getElementById('btn-toggle-subtitles');
      let subtitlesEnabled = true;

      if (btnToggleSubtitles && subBodyEl) {{
        btnToggleSubtitles.addEventListener('click', function() {{
          subtitlesEnabled = !subtitlesEnabled;
          subBodyEl.classList.toggle('hidden', !subtitlesEnabled);
          btnToggleSubtitles.textContent = subtitlesEnabled ? 'បិទ' : 'បើក';
        }});
      }}

      let compressionMode = 'target'; // 'target' (targetTokens=6000) -> 'bare' (empty slidingWindow) -> 'off'
      let enableSessionResumption = true;
      let setupSchemaFlags = {{ thinkingZero: true, temperature: true, transcriptions: true, vadConfig: true, vadSensitivity: true, googleSearch: false }};
      let usedOutputTranscriptionThisTurn = false;
      let noiseFloorRms = 0.004;
      let lastNonZeroMicTs = performance.now();
      let speakerBargeInMs = 0;
      const preRollRingBuffer = [];
      const conversationTurns = [];
      let curTurnUserText = '';
      let curTurnAiText = '';
      let pendingSoftReconnect = false;
      let isSoftReconnecting = false;
      let allKeysExhausted = false;
      let lastUserVoicePerfTs = 0;
      let lastServerAudioRxTs = 0;
      let playbackEmptySinceTs = 0;
      let speakerWatchdogInterval = null;
      const liveLogRing = [];

      function pushLiveDiag(msg) {{
        if (!msg) return;
        liveLogRing.push(String(msg).slice(0, 120));
        while (liveLogRing.length > MAX_DIAG_LOG_LINES) {{
          liveLogRing.shift();
        }}
      }}

      function setSoftReconnectBadge(visible) {{
        if (!softReconnectBadgeEl) return;
        if (visible) softReconnectBadgeEl.classList.add('visible');
        else softReconnectBadgeEl.classList.remove('visible');
      }}

      function formatDurationHMS(totalSec) {{
        const s = Math.max(0, Math.floor(totalSec));
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        const rem = s % 60;
        const pad = function(n) {{ return n < 10 ? ('0' + n) : String(n); }};
        return pad(h) + ':' + pad(m) + ':' + pad(rem);
      }}

      function startSessionDurationTimer() {{
        if (!sessionStartEpochMs) {{
          sessionStartEpochMs = Date.now();
        }}
        if (sessionTimerInterval) return;
        sessionTimerInterval = setInterval(function() {{
          if (isEnded || !sessionStartEpochMs || !sessionTimerBadgeEl) return;
          sessionTimerBadgeEl.textContent = '⏱ ' + formatDurationHMS((Date.now() - sessionStartEpochMs) / 1000);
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

      function clearHandshakeTimer() {{
        if (handshakeTimer) {{
          clearTimeout(handshakeTimer);
          handshakeTimer = null;
        }}
      }}

      function clearStandbyTimers() {{
        if (standbyHandshakeTimer) {{
          clearTimeout(standbyHandshakeTimer);
          standbyHandshakeTimer = null;
        }}
        if (standbyForceSwapTimer) {{
          clearTimeout(standbyForceSwapTimer);
          standbyForceSwapTimer = null;
        }}
      }}

      function abortStandbyWs() {{
        clearStandbyTimers();
        standbyWsGen++;
        standbyReady = false;
        standbyTokenInfo = null;
        standbyModelName = '';
        swapOnPlaybackEnd = false;
        if (standbyWs) {{
          try {{
            standbyWs.onopen = null;
            standbyWs.onmessage = null;
            standbyWs.onerror = null;
            standbyWs.onclose = null;
            standbyWs.close(1000, 'StandbyAborted');
          }} catch (e) {{}}
          standbyWs = null;
        }}
      }}

      function clearSoftRefreshTimer() {{
        if (softRefreshTimer) {{
          clearTimeout(softRefreshTimer);
          softRefreshTimer = null;
        }}
      }}

      function scheduleProactiveSoftRefresh() {{
        clearSoftRefreshTimer();
        if (isEnded || allKeysExhausted) return;
        softRefreshTimer = setTimeout(function() {{
          if (isEnded || allKeysExhausted) return;
          pendingSoftReconnect = true;
          pushLiveDiag('Proactive 360s Make-Before-Break armed');
          startStandbyHandover('proactive_360s', false);
        }}, SOFT_REFRESH_INTERVAL_MS);
      }}

      // Screen Wake Lock API: keeps mobile screen awake & prevents WebView background throttling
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
          if (wakeLockSentinel) {{
            await wakeLockSentinel.release();
          }}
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
          // Single Native Hardware AudioContext (NO forced sampleRate; prevents mobile WebView suspension)
          sharedAudioCtx = new AudioContextClass({{ latencyHint: 'interactive' }});
        }}
        if (sharedAudioCtx && sharedAudioCtx.state === 'suspended') {{
          sharedAudioCtx.resume().catch(function() {{}});
        }}
        return sharedAudioCtx;
      }}

      function stopHealthWatchdog() {{
        if (healthCheckInterval) {{
          clearInterval(healthCheckInterval);
          healthCheckInterval = null;
        }}
      }}

      function startHealthWatchdog() {{
        stopHealthWatchdog();
        healthCheckTick = 0;
        healthCheckInterval = setInterval(function() {{
          if (isEnded || allKeysExhausted) return;
          healthCheckTick++;

          // 1-Second Auto-Heal: keep single AudioContext awake & auto-recover ended mobile mic track
          if (sharedAudioCtx && sharedAudioCtx.state === 'suspended') {{
            sharedAudioCtx.resume().catch(function() {{}});
          }}
          if (callEngineMode === 'ws' && isCallActive && !isAutoHealingMic) {{
            const tracks = micStream ? micStream.getAudioTracks() : [];
            const trackDead = (!tracks || tracks.length === 0 || tracks[0].readyState === 'ended');
            if (trackDead) {{
              isAutoHealingMic = true;
              pushLiveDiag('1s Watchdog -> mic track ended; auto-reattaching mic graph');
              initCaptureEngine().finally(function() {{
                isAutoHealingMic = false;
              }});
            }}
          }}

          if (healthCheckTick % 15 === 0) {{
            if (standbyReady) {{
              maybeCommitStandbySwap('watchdog');
            }} else if (pendingSoftReconnect && !standbyWs) {{
              startStandbyHandover('watchdog_retry', false);
            }}
            if (callEngineMode === 'ws' && !reconnectTimer && !handshakeTimer && (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING)) {{
              pushLiveDiag('HealthCheck WS closed -> smart reconnect');
              scheduleSmartReconnect({{
                code: 1006,
                reason: 'watchdog_ws_closed',
                wasReady: false,
                durationMs: 0
              }});
            }}
          }}
        }}, HEALTH_CHECK_INTERVAL_MS);
      }}

      function maybeTriggerSoftReconnect() {{
        if (isEnded || allKeysExhausted) return;
        if (standbyReady) {{
          maybeCommitStandbySwap('silence');
          return;
        }}
        if (pendingSoftReconnect && !standbyWs && !isSoftReconnecting) {{
          startStandbyHandover('idle_arm', false);
        }}
      }}

      let isMuted = false;
      let isCameraOn = false;
      let isEnded = false;
      let isAiSpeaking = false;
      let isSetupComplete = false;
      let tokenInfo = null;
      let modelIdx = 0;
      let activeModelName = DEFAULT_MODEL_CHAIN[0];
      let sessionResumptionHandle = null;
      let reconnectAttempts = 0;
      let tokenRefreshedOnce = false;
      let pendingPersonaNotice = '';

      // Restore saved persona from localStorage
      if (personaSelect) {{
        try {{
          const savedPersona = localStorage.getItem(PERSONA_STORAGE_KEY);
          if (savedPersona && PERSONA_LABELS[savedPersona]) {{
            personaSelect.value = savedPersona;
          }}
        }} catch (e) {{}}
      }}

      // True TTFA & Local VAD State
      let userSpeaking = false;
      let lastSpeechActiveTs = 0;
      let speechEndTs = 0;
      let awaitingFirstAudioChunk = false;
      let bargeInSpeechMs = 0;
      let isDucked = false;

      function setConnectionDot(state) {{
        if (!connDotEl) return;
        connDotEl.classList.remove('connected', 'disconnected');
        if (state === 'connected') connDotEl.classList.add('connected');
        else if (state === 'disconnected') connDotEl.classList.add('disconnected');
      }}

      function updateModelBadge(name) {{
        activeModelName = (name || DEFAULT_MODEL_CHAIN[0]).replace(/^models\\//, '');
        if (modelBadgeEl) {{
          modelBadgeEl.textContent = '🤖 v8.0 CleanAudio • ' + activeModelName;
        }}
      }}

      function updateLatencyBadge(ms) {{
        if (!latencyBadgeEl) return;
        latencyBadgeEl.classList.remove('warn', 'slow');
        if (typeof ms === 'number' && ms > 0 && ms < MAX_VALID_TTFA_MS) {{
          latencyBadgeEl.textContent = '⚡ TTFA: ' + ms + ' ms';
          if (ms > 2000) latencyBadgeEl.classList.add('slow');
          else if (ms > 1000) latencyBadgeEl.classList.add('warn');
        }} else {{
          latencyBadgeEl.textContent = '⚡ TTFA: --- ms';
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

      function clearAutoFallbackHdTimer() {{
        if (autoFallbackHdTimer) {{
          clearTimeout(autoFallbackHdTimer);
          autoFallbackHdTimer = null;
        }}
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
        // Remove leaked English Chain-of-Thought blocks such as **Crafting a warm Khmer greeting**
        s = s.replace(/\\*\\*[A-Za-z0-9\\s,'".:;!?()-]{{2,140}}\\*\\*/g, ' ');
        return stripThaiLaoHindiJs(s).replace(/[ \\t]{{2,}}/g, ' ').trim();
      }}

      function showAlert(msg, withFallbackBtn) {{
        alertBoxEl.textContent = msg;
        if (withFallbackBtn) {{
          const btnWrap = document.createElement('div');
          const fbBtn = document.createElement('button');
          fbBtn.type = 'button';
          fbBtn.id = 'btn-fallback-hd-now';
          fbBtn.className = 'alert-fallback-btn';
          fbBtn.textContent = '🎯 ប្ដូរទៅរបៀប «ស្ដាប់ខ្មែរច្បាស់ (HD)» ភ្លាម';
          fbBtn.addEventListener('click', function() {{
            clearAutoFallbackHdTimer();
            switchEngineMode('hd', true);
          }});
          btnWrap.appendChild(fbBtn);
          alertBoxEl.appendChild(btnWrap);
        }}
        alertBoxEl.classList.add('visible');
      }}

      function triggerWsAutoFallbackToHd(reasonMsg) {{
        clearReconnectTimer();
        clearHandshakeTimer();
        clearSoftRefreshTimer();
        abortStandbyWs();
        stopHealthWatchdog();
        clearAutoFallbackHdTimer();
        setSoftReconnectBadge(false);
        setConnectionDot('disconnected');
        setReconnectVisible(true);
        const msg = (reasonMsg || 'Live WebSocket មិនអាចតភ្ជាប់បានទេ') + ' — កំពុងប្ដូរទៅរបៀប «🎯 ស្ដាប់ខ្មែរច្បាស់ (HD)» ក្នុង 1.5s...';
        setStatus('ប្ដូរទៅរបៀប «ស្ដាប់ខ្មែរច្បាស់ (HD)»', msg);
        showAlert('⚠️ ' + msg, true);
        autoFallbackHdTimer = setTimeout(function() {{
          autoFallbackHdTimer = null;
          if (!isEnded && callEngineMode === 'ws') {{
            switchEngineMode('hd', true);
          }}
        }}, 1500);
      }}

      function hideAlert() {{
        clearAutoFallbackHdTimer();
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

      function setPlaybackDucking(duck) {{
        if (!playbackGain || !sharedAudioCtx) return;
        if (duck === isDucked) return;
        isDucked = duck;
        const target = duck ? Math.min(0.25, userVolumeGain * 0.12) : userVolumeGain;
        applyPlaybackGain(target);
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
        if (!isDucked) {{
          applyPlaybackGain(userVolumeGain);
        }}
      }}

      function updateInterruptButtonUI() {{
        if (!btnInterrupt) return;
        if (isAiSpeaking) btnInterrupt.classList.add('speaking');
        else btnInterrupt.classList.remove('speaking');
      }}

      function setListeningMode(mode) {{
        listeningMode = (mode === 'headset') ? 'headset' : 'speaker';
        if (btnModeSpeaker) btnModeSpeaker.classList.toggle('active', listeningMode === 'speaker');
        if (btnModeHeadset) btnModeHeadset.classList.toggle('active', listeningMode === 'headset');
        if (listeningMode === 'headset') {{
          speakerCooldownUntilTs = 0;
        }}
        resumeAudioContexts();
        if (!isMuted && !isEnded && isSetupComplete && !isAiSpeaking) {{
          setStatus(
            'កំពុងស្ដាប់...',
            listeningMode === 'speaker'
              ? '🔊 របៀប Speaker (ការពារបន្ទរ) — និយាយជាភាសាខ្មែរច្បាស់ៗ'
              : '🎧 របៀបកាស (Full-Duplex) — អាចនិយាយកាត់បានគ្រប់ពេល',
            'state-listening'
          );
        }}
      }}

      if (btnModeSpeaker) {{
        btnModeSpeaker.addEventListener('click', function() {{ setListeningMode('speaker'); }});
      }}
      if (btnModeHeadset) {{
        btnModeHeadset.addEventListener('click', function() {{ setListeningMode('headset'); }});
      }}
      if (btnInterrupt) {{
        btnInterrupt.addEventListener('click', function() {{
          resumeAudioContexts();
          speakerCooldownUntilTs = 0;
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

      function finishAiSpeaking(applyCooldown) {{
        isAiSpeaking = false;
        bargeInSpeechMs = 0;
        lastServerAudioRxTs = 0;
        updateInterruptButtonUI();
        setPlaybackDucking(false);
        animateOrbLevel(0.04);
        if (!isMuted && !isEnded && isSetupComplete) {{
          setStatus(
            'កំពុងស្ដាប់...',
            listeningMode === 'speaker'
              ? '🔊 របៀប Speaker — និយាយសំណួរបន្ទាប់ជាភាសាខ្មែរបានភ្លាមៗ'
              : '🎧 របៀបកាស — និយាយចប់ភ្លាម ឆ្លើយតបភ្លាម (~1s)',
            'state-listening'
          );
        }}
        aiStoppedSpeakingAtTs = performance.now();
        if (standbyReady && swapOnPlaybackEnd) {{
          commitStandbySwap('turnComplete_drained');
        }} else if (standbyReady || pendingSoftReconnect) {{
          setTimeout(maybeTriggerSoftReconnect, HANDOVER_SILENCE_MS);
        }}
      }}

      // Single AudioContext Smooth Jitter-Buffered Playback Engine (133ms Coalescing + 220ms Pre-Buffer)
      let nextPlayTime = 0;
      const activePlaybackSources = new Set();
      let pcmCoalesceChunks = [];
      let pcmCoalesceSamples = 0;
      let pcmFlushTimer = null;
      let serverTurnEnded = false;
      let resamplerPhaseOffset = 0;
      let resamplerLastSample = 0;
      let resamplerHasLast = false;

      function isAiAudioActivelyPlaying() {{
        if (activePlaybackSources.size > 0) return true;
        if (sharedAudioCtx && nextPlayTime > (sharedAudioCtx.currentTime + SPEAKER_ECHO_GUARD_SEC)) return true;
        if (pcmCoalesceSamples > 0) return true;
        return false;
      }}

      // Auto-Unlock Watchdog: keeps Turn-2..N ready + 2s Failsafe Unlock so Echo Gate NEVER locks Mic
      function startSpeakerWatchdog() {{
        if (speakerWatchdogInterval) return;
        speakerWatchdogInterval = setInterval(function() {{
          if (!isAiSpeaking || isEnded) return;
          const nowPerf = performance.now();
          const noRxOver2s = (lastServerAudioRxTs === 0) || ((nowPerf - lastServerAudioRxTs) >= 2000);
          const audioFinishedInCtx = sharedAudioCtx
            ? (sharedAudioCtx.currentTime >= (nextPlayTime + 0.08) && activePlaybackSources.size === 0 && pcmCoalesceSamples === 0)
            : true;
          if ((audioFinishedInCtx && (serverTurnEnded || noRxOver2s)) || (noRxOver2s && activePlaybackSources.size === 0 && pcmCoalesceSamples === 0)) {{
            flushPlaybackCoalesceBuffer(true);
            if (activePlaybackSources.size === 0 && pcmCoalesceSamples === 0) {{
              nextPlayTime = 0;
              finishAiSpeaking(false);
            }}
          }}
        }}, 150);
      }}

      function stopSpeakerWatchdog() {{
        if (speakerWatchdogInterval) {{
          clearInterval(speakerWatchdogInterval);
          speakerWatchdogInterval = null;
        }}
      }}

      // Instant Barge-in / Interruption: stops every active AudioBufferSourceNode & clears coalescing queue in 0ms
      function stopAiPlayback(isManualInterrupt) {{
        bargeInSpeechMs = 0;
        lastServerAudioRxTs = 0;
        serverTurnEnded = false;
        nextPlayTime = 0;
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
        setPlaybackDucking(false);
        if (isAiSpeaking || isManualInterrupt) {{
          isAiSpeaking = false;
          aiStoppedSpeakingAtTs = performance.now();
          updateInterruptButtonUI();
          if (!isMuted && !isEnded && isSetupComplete) {{
            setStatus(
              'កំពុងស្ដាប់...',
              listeningMode === 'speaker'
                ? 'សូមនិយាយបន្តមកកាន់ Gemini Live បានភ្លាមៗ'
                : 'និយាយមកកាន់ Gemini Live បានគ្រប់ពេល (អាចនិយាយកាត់បាន)',
              'state-listening'
            );
          }}
        }}
        animateOrbLevel(0.04);
      }}

      // Exact Box-Average Downsampler -> Signed 16-bit Little-Endian PCM ArrayBuffer (0% Distortion / 0% Alien Noise)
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

      // Clean Byte-by-Byte Uint8Array -> Base64 encoder (0% Int16 endianness or apply() corruption)
      function arrayBufferToBase64(buffer) {{
        const bytes = new Uint8Array(buffer);
        const len = bytes.byteLength;
        let binary = '';
        for (let i = 0; i < len; i++) {{
          binary += String.fromCharCode(bytes[i]);
        }}
        return btoa(binary);
      }}

      // Pre-encoded 100ms Zero-Filled 16kHz PCM Silence (1600 samples = 3200 bytes Int16 LE)
      // Keeps Gemini Server VAD continuously alive during Speaker AI playback so Turn 2..N ALWAYS respond!
      const SILENT_PCM_100MS_B64 = arrayBufferToBase64(new Int16Array(1600).buffer);

      function flushPlaybackCoalesceBuffer(isTurnEnd) {{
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
          if (isTurnEnd && activePlaybackSources.size === 0 && isAiSpeaking) {{
            nextPlayTime = 0;
            finishAiSpeaking(false);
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
        const needsPrime = (activePlaybackSources.size === 0 || nextPlayTime < nowCtx + 0.01);
        if (needsPrime) {{
          // 220ms Jitter Pre-Buffer guarantees smooth playback on mobile WebViews & 4G
          nextPlayTime = nowCtx + PLAYBACK_JITTER_BUFFER_SEC;
          const fadeN = Math.min(24, merged.length);
          for (let f = 0; f < fadeN; f++) merged[f] *= (f / fadeN);
        }}

        // Native Web Audio 24kHz -> hardware sample rate resampling
        const audioBuf = sharedAudioCtx.createBuffer(1, merged.length, 24000);
        audioBuf.getChannelData(0).set(merged);

        const src = sharedAudioCtx.createBufferSource();
        src.buffer = audioBuf;
        src.connect(playbackCompressor);
        activePlaybackSources.add(src);
        src.onended = function() {{
          activePlaybackSources.delete(src);
          try {{ src.disconnect(); }} catch (e) {{}}
          if (activePlaybackSources.size === 0 && pcmCoalesceSamples === 0) {{
            nextPlayTime = 0;
            if (isAiSpeaking) {{
              finishAiSpeaking(false);
            }}
          }}
        }};
        src.start(nextPlayTime);
        nextPlayTime += audioBuf.duration;

        const chunkRms = Math.sqrt(sumSq / Math.max(1, merged.length));
        animateOrbLevel(Math.min(1, chunkRms * 4.2));
      }}

      // Decode Base64 24kHz 16-bit LE Mono PCM -> coalesce >=3200 samples (~133ms) & schedule with 220ms Pre-Buffer
      function enqueuePcm24k(base64Pcm) {{
        const ctx = getSharedAudioCtx();
        if (!ctx || !playbackCompressor || isEnded) return;

        const nowPerf = performance.now();
        lastServerAudioRxTs = nowPerf;
        serverTurnEnded = false;

        // Measure True TTFA: from User End-of-Speech to First Incoming AI Audio Chunk
        if (!isAiSpeaking) {{
          const refEndTs = (awaitingFirstAudioChunk && speechEndTs > 0)
            ? speechEndTs
            : (lastSpeechActiveTs > 0 ? lastSpeechActiveTs : 0);
          if (refEndTs > 0) {{
            const elapsed = Math.round(nowPerf - refEndTs);
            if (elapsed > 0 && elapsed < MAX_VALID_TTFA_MS) {{
              updateLatencyBadge(elapsed);
            }}
          }}
          awaitingFirstAudioChunk = false;
          speechEndTs = 0;
          lastSpeechActiveTs = 0;
          userSpeaking = false;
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

        setPlaybackDucking(false);
        pcmCoalesceChunks.push(float32);
        pcmCoalesceSamples += float32.length;

        if (pcmCoalesceSamples >= PCM_COALESCE_MIN_SAMPLES) {{
          flushPlaybackCoalesceBuffer(false);
        }} else if (!pcmFlushTimer) {{
          pcmFlushTimer = setTimeout(function() {{
            flushPlaybackCoalesceBuffer(false);
          }}, 140);
        }}

        if (!isAiSpeaking) {{
          isAiSpeaking = true;
          updateInterruptButtonUI();
          setStatus(
            'កំពុងនិយាយ...',
            listeningMode === 'speaker'
              ? '🔊 របៀប Speaker (ការពារបន្ទរ • ចុច ✋ កាត់ បើចង់និយាយកាត់)'
              : '🎧 កំពុងឆ្លើយតបផ្ទាល់ (និយាយកាត់បានគ្រប់ពេល)',
            'state-speaking'
          );
        }}
      }}

      // 1. Setup Playback Graph on Single sharedAudioCtx: DynamicsCompressorNode -> playbackGain (1.0) -> destination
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
        startSpeakerWatchdog();
        return true;
      }}

      function computeLogDbPercent(rms) {{
        if (!rms || rms <= 1e-6) return 0;
        const db = 20 * Math.log10(rms);
        return Math.min(100, Math.max(0, Math.round(((db + 55) / 50) * 100)));
      }}

      function updateMicDiagUI(forceUpdate) {{
        if (!micDiagLineEl) return;
        const nowPerf = performance.now();
        if (!forceUpdate && (nowPerf - lastMicDiagRenderTs) < 220) return;
        lastMicDiagRenderTs = nowPerf;
        micDiagLineEl.textContent =
          'Mic: ' + micEngineLabel +
          ' | ' + (micSampleRateHz || 0) + 'Hz' +
          ' | RMS: ' + Number(micLastRms || 0).toFixed(3) +
          ' | Gain: ' + Number(micCurrentGain || 1).toFixed(1) + 'x' +
          ' | Sent: ' + micSentChunks;
      }}

      // Manual End-of-Turn Signal (only triggered when user taps "📤 ផ្ញើភ្លាម" button)
      function sendAudioStreamEndNow(isManual) {{
        if (isEnded || !isCallActive || callEngineMode !== 'ws' || !isSetupComplete || !ws || ws.readyState !== WebSocket.OPEN) return;
        const nowPerf = performance.now();
        try {{
          ws.send(JSON.stringify({{
            realtimeInput: {{ audioStreamEnd: true }}
          }}));
          userSpeaking = false;
          speechEndTs = nowPerf;
          awaitingFirstAudioChunk = true;
          if (!isAiSpeaking && isManual) {{
            setStatus('⏳ កំពុងឆ្លើយតបភ្លាមៗ...', '📤 បានបញ្ជូនសំណួរទៅ AI ភ្លាមៗ', 'state-listening');
          }}
        }} catch (e) {{}}
      }}

      // 2-Second Self-Test Loopback: encodes through exact downsampleBufferTo16kPcm16 + arrayBufferToBase64 & plays back @ 16kHz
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
          testStream = await navigator.mediaDevices.getUserMedia({{
            audio: {{
              channelCount: 1,
              echoCancellation: true,
              noiseSuppression: !!noiseSuppressionEnabled,
              autoGainControl: true
            }}
          }});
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
            let sum = 0;
            for (let i = 0; i < ch.length; i++) sum += ch[i] * ch[i];
            const rms = Math.sqrt(sum / Math.max(1, ch.length));
            if (micLevelFillEl) micLevelFillEl.style.width = computeLogDbPercent(rms) + '%';
            const pcmBuf = downsampleBufferTo16kPcm16(ch, actualRate);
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
            micDiagLineEl.textContent = 'Loopback: ' + totalSamples + ' samples @ 16kHz | Peak: ' + maxPeak.toFixed(3);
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

      // Shared Mic Stream Handler: Clean Pure-Hardware 16kHz PCM16 (gain=1.0, NO 6x AGC, Server VAD controls turn end)
      function handleCapturedMicChunk(pcmBuf, rms) {{
        if (isEnded || isLoopbackTesting) return;
        const nowPerf = performance.now();
        const curRms = rms || 0;
        micLastRms = curRms;
        micCurrentGain = 1.0;

        if (micLevelFillEl) {{
          micLevelFillEl.style.width = (isMuted ? 0 : computeLogDbPercent(curRms)) + '%';
        }}
        if (curRms > 0.001 || isMuted) {{
          lastNonZeroMicTs = nowPerf;
          if (micSilentHintEl) micSilentHintEl.classList.remove('visible');
        }} else if (!isMuted && (nowPerf - lastNonZeroMicTs) >= 6000) {{
          if (micSilentHintEl) micSilentHintEl.classList.add('visible');
        }}
        updateMicDiagUI(false);

        if (isEnded || !isCallActive || callEngineMode !== 'ws' || isMuted || !isSetupComplete || !ws || ws.readyState !== WebSocket.OPEN) return;

        // Immediate Echo Guard release once activePlaybackSources is empty & nextPlayTime drains
        const aiActivelyPlaying = isAiAudioActivelyPlaying();
        if (listeningMode === 'speaker' && aiActivelyPlaying) {{
          if (ws.bufferedAmount <= WS_BACKPRESSURE_LIMIT_BYTES) {{
            try {{
              ws.send(JSON.stringify({{
                realtimeInput: {{
                  audio: {{ mimeType: 'audio/pcm;rate=16000', data: SILENT_PCM_100MS_B64 }}
                }}
              }}));
              micSentChunks++;
            }} catch (e) {{}}
          }}
          return;
        }}

        // Optional Headset Full-Duplex Barge-in & True TTFA Speech End Markers (NO auto audioStreamEnd!)
        if (isAiSpeaking && aiActivelyPlaying) {{
          if (curRms > BARGE_IN_RMS) {{
            bargeInSpeechMs += MIC_CHUNK_MS;
            if (bargeInSpeechMs >= BARGE_IN_DUCK_MS && bargeInSpeechMs < BARGE_IN_STOP_MS) {{
              setPlaybackDucking(true);
            }}
            if (bargeInSpeechMs >= BARGE_IN_STOP_MS) {{
              stopAiPlayback(false);
              userSpeaking = true;
              lastSpeechActiveTs = nowPerf;
              speechEndTs = 0;
              awaitingFirstAudioChunk = false;
              if (isCameraOn) sendCameraFrame(false);
            }}
          }} else {{
            bargeInSpeechMs = 0;
            if (isDucked) setPlaybackDucking(false);
          }}
        }} else {{
          bargeInSpeechMs = 0;
          if (curRms >= IDLE_SPEECH_RMS) {{
            const justStartedSpeaking = !userSpeaking;
            userSpeaking = true;
            lastSpeechActiveTs = nowPerf;
            lastUserVoicePerfTs = nowPerf;
            speechEndTs = 0;
            awaitingFirstAudioChunk = false;
            if (isCameraOn && (justStartedSpeaking || (nowPerf - lastCamFrameSentTs) >= CAM_SPEECH_INTERVAL_MS)) {{
              sendCameraFrame(justStartedSpeaking);
            }}
          }} else if (userSpeaking) {{
            if (speechEndTs === 0) {{
              speechEndTs = nowPerf;
              awaitingFirstAudioChunk = true;
            }}
            if ((nowPerf - lastSpeechActiveTs) >= 350) {{
              userSpeaking = false;
            }}
          }} else if (standbyReady || pendingSoftReconnect) {{
            maybeTriggerSoftReconnect();
          }}
          animateOrbLevel(Math.min(1, curRms * 5.0));
        }}

        if (ws.bufferedAmount > WS_BACKPRESSURE_LIMIT_BYTES) {{
          return;
        }}

        const b64 = arrayBufferToBase64(pcmBuf);
        try {{
          ws.send(JSON.stringify({{
            realtimeInput: {{
              audio: {{ mimeType: 'audio/pcm;rate=16000', data: b64 }}
            }}
          }}));
          micSentChunks++;
          updateMicDiagUI(false);
        }} catch (e) {{}}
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
        if (lowpassFilter) {{
          try {{ lowpassFilter.disconnect(); }} catch (e) {{}}
          lowpassFilter = null;
        }}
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
          let sum = 0;
          for (let i = 0; i < ch.length; i++) sum += (ch[i] || 0) * (ch[i] || 0);
          const rms = Math.sqrt(sum / Math.max(1, ch.length));
          const pcmBuf = downsampleBufferTo16kPcm16(ch, actualRate);
          if (pcmBuf.byteLength > 0) {{
            handleCapturedMicChunk(pcmBuf, rms);
          }}
        }};
        lowpassFilter.connect(scriptCaptureProcessor);
        scriptCaptureProcessor.connect(silentSinkGain);
        silentSinkGain.connect(ctx.destination);
        return true;
      }}

      // 2. Setup Unclipped Pure-Hardware 16kHz Box-Average Mic Capture (Worklet + 600ms Watchdog Fallback to ScriptProcessor)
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
          micStream = await navigator.mediaDevices.getUserMedia({{
            audio: {{
              channelCount: 1,
              echoCancellation: true,
              noiseSuppression: !!noiseSuppressionEnabled,
              autoGainControl: true
            }}
          }});
          const aTracks = micStream.getAudioTracks();
          if (!aTracks || aTracks.length === 0 || aTracks[0].readyState !== 'live' || !aTracks[0].enabled) {{
            throw new Error('MicTrackNotLive');
          }}
          if (aTracks[0].muted) {{
            await new Promise(function(r) {{ setTimeout(r, 250); }});
            if (aTracks[0].muted) {{
              try {{ aTracks.forEach(function(t) {{ t.stop(); }}); }} catch (e) {{}}
              micStream = null;
              showAlert('⚠️ មីក្រូហ្វូនត្រូវបានបិទដោយប្រព័ន្ធ! សូមបើកសិទ្ធិ Microphone ក្នុង Telegram App Settings > Permissions ឬប្ដូរទៅរបៀប 🎯 សំឡេងខ្មែរច្បាស់ (HD)។', true);
              return false;
            }}
          }}
          hideAlert();
          lastNonZeroMicTs = performance.now();
        }} catch (err) {{
          setConnectionDot('disconnected');
          setStatus('មិនទាន់អនុញ្ញាតមីក្រូហ្វូន', 'សូមបើកសិទ្ធិមីក្រូហ្វូនក្នុង Telegram App Settings ដើម្បីនិយាយ។');
          showAlert('⚠️ មីក្រូហ្វូនមិនទាន់មានសិទ្ធិ៖ សូមចូល Telegram Settings > Permissions / Privacy > Microphone > Allow រួចចុច «🔄 ភ្ជាប់ឡើងវិញ»!', true);
          setReconnectVisible(true);
          return false;
        }}

        if (ctx.state === 'suspended') {{
          await ctx.resume().catch(function() {{}});
        }}
        const actualRate = ctx.sampleRate || 48000;
        micSampleRateHz = actualRate;
        workletFramesSeen = 0;

        // Global Anti-GC + Anti-Prune Audio Graph (-100dB 0.00001 sink gain; hardware DSP gain=1.0 only)
        micSource = ctx.createMediaStreamSource(micStream);
        lowpassFilter = ctx.createBiquadFilter();
        lowpassFilter.type = 'lowpass';
        lowpassFilter.frequency.value = Math.min(7200, Math.floor(actualRate * 0.45));
        lowpassFilter.Q.value = 0.707;
        silentSinkGain = ctx.createGain();
        silentSinkGain.gain.value = 0.00001;

        let workletReady = false;
        if (ctx.audioWorklet && typeof ctx.audioWorklet.addModule === 'function') {{
          const captureWorkletCode = `
            class PcmCaptureProcessor extends AudioWorkletProcessor {{
              constructor(options) {{
                super();
                this.inputRate = (options && options.processorOptions && options.processorOptions.actualSampleRate) || sampleRate || 48000;
                this.targetRate = 16000;
                this.inChunkLen = Math.max(1600, Math.round(this.inputRate * 0.1)); // 100ms exact input window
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
                    const outBuf = new ArrayBuffer(outLength * 2);
                    const view = new DataView(outBuf);
                    let sumSq = 0;
                    for (let k = 0; k < srcLen; k++) {{
                      const v = this.inBuf[k] || 0;
                      sumSq += v * v;
                    }}
                    const rms = Math.sqrt(sumSq / srcLen);
                    for (let i = 0; i < outLength; i++) {{
                      const start = Math.floor(i * ratio);
                      const end = Math.min(srcLen, Math.floor((i + 1) * ratio));
                      let sum = 0;
                      let count = 0;
                      for (let j = start; j < end; j++) {{
                        sum += (this.inBuf[j] || 0);
                        count++;
                      }}
                      const avg = count > 0 ? (sum / count) : (this.inBuf[Math.min(srcLen - 1, start)] || 0);
                      const clamped = Math.max(-1, Math.min(1, avg));
                      view.setInt16(i * 2, clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7FFF), true);
                    }}
                    this.port.postMessage({{ pcm: outBuf, rms: rms }}, [outBuf]);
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
            micSource.connect(lowpassFilter);
            lowpassFilter.connect(micCaptureNode);
            micCaptureNode.connect(silentSinkGain);
            silentSinkGain.connect(ctx.destination);
            micEngineLabel = 'Worklet';
            updateMicDiagUI(true);
            micCaptureNode.port.onmessage = function(ev) {{
              workletFramesSeen++;
              if (ev && ev.data) {{
                handleCapturedMicChunk(ev.data.pcm, ev.data.rms || 0);
              }}
            }};
            workletReady = true;

            // 600ms Worklet Watchdog: if Android Telegram WebView drops Blob AudioWorklet frames, auto-fallback to ScriptProcessorNode!
            workletWatchdogTimer = setTimeout(function() {{
              workletWatchdogTimer = null;
              if (isEnded || !isCallActive || callEngineMode !== 'ws') return;
              if (workletFramesSeen === 0) {{
                pushLiveDiag('AudioWorklet stalled (0 frames in 600ms) -> instant ScriptProcessorNode fallback');
                if (micCaptureNode) {{
                  try {{ micCaptureNode.disconnect(); }} catch (e) {{}}
                  try {{ if (micCaptureNode.port) micCaptureNode.port.onmessage = null; }} catch (e) {{}}
                  micCaptureNode = null;
                }}
                attachScriptProcessorFallback(ctx, actualRate);
              }}
            }}, 600);
          }} catch (wkErr) {{
            micCaptureNode = null;
            workletReady = false;
          }} finally {{
            URL.revokeObjectURL(url);
          }}
        }}

        if (!workletReady) {{
          micSource.connect(lowpassFilter);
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
          headers: {{ 'Content-Type': 'application/json' }}
        }};
        if (failedKeyHash) {{
          fetchOpts.body = JSON.stringify({{
            failed_key: failedKeyHash,
            reason: failReason || 'ws_quota_or_error'
          }});
        }}
        const resp = await fetch('/api/live-token', fetchOpts);
        const data = await resp.json();
        if (!resp.ok || !data.ok) {{
          const err = new Error(data.error || 'មិនអាចបង្កើត Live Token បានទេ');
          if (data && data.exhausted) {{
            err.exhausted = true;
          }}
          throw err;
        }}
        return data;
      }}

      function clearReconnectTimer() {{
        if (reconnectTimer) {{
          clearTimeout(reconnectTimer);
          reconnectTimer = null;
        }}
      }}

      function buildLiveSetupMessage(fullModel, selectedVoice, activeSystemInstruction, useHandle) {{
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
        if (setupSchemaFlags.temperature) {{
          genCfg.temperature = 0.3;
        }}
        if (setupSchemaFlags.thinkingZero) {{
          if (String(fullModel || '').indexOf('gemini-4-live') !== -1) {{
            genCfg.thinkingConfig = {{ thinkingLevel: 'MINIMAL' }};
          }} else {{
            genCfg.thinkingConfig = {{ thinkingBudget: 0 }};
          }}
        }}
        const setupObj = {{
          model: fullModel,
          generationConfig: genCfg,
          systemInstruction: {{
            parts: [{{ text: activeSystemInstruction }}]
          }}
        }};
        if (setupSchemaFlags.vadConfig) {{
          const aad = {{
            disabled: false,
            prefixPaddingMs: 300,
            silenceDurationMs: 650
          }};
          if (setupSchemaFlags.vadSensitivity) {{
            aad.startOfSpeechSensitivity = 'START_SENSITIVITY_MEDIUM';
            aad.endOfSpeechSensitivity = 'END_SENSITIVITY_HIGH';
          }}
          setupObj.realtimeInputConfig = {{
            automaticActivityDetection: aad,
            activityHandling: 'START_OF_ACTIVITY_INTERRUPTS'
          }};
        }}
        // Notice: Never enable tools:[{{googleSearch:{{}}}}] in Live WS setup (adds 3-5s latency per turn)
        if (setupSchemaFlags.transcriptions) {{
          setupObj.inputAudioTranscription = {{}};
          setupObj.outputAudioTranscription = {{}};
        }}
        if (enableSessionResumption) {{
          setupObj.sessionResumption = (useHandle && sessionResumptionHandle)
            ? {{ handle: sessionResumptionHandle }}
            : {{}};
        }}
        if (compressionMode === 'target') {{
          setupObj.contextWindowCompression = {{
            slidingWindow: {{ targetTokens: 6000 }}
          }};
        }} else if (compressionMode === 'bare') {{
          setupObj.contextWindowCompression = {{
            slidingWindow: {{}}
          }};
        }}
        return JSON.stringify({{ setup: setupObj }});
      }}

      function updateSubtitleDisplay(role, txt) {{
        const rawStr = String(txt || '');
        const hasForeignHallucination = /[\\u4E00-\\u9FFF\\u3040-\\u30FF\\u0900-\\u097F\\u0E00-\\u0E7F]/.test(rawStr);
        if (role === 'user' && btnSwitchHdHint) {{
          btnSwitchHdHint.style.display = hasForeignHallucination ? 'block' : 'none';
        }}
        const clean = cleanSubtitleTextJs(rawStr);
        if (role === 'user' && subUserEl) {{
          subUserEl.textContent = '🎤 អ្នកសួរ៖ ' + (clean || (hasForeignHallucination ? '(ស្ដាប់ច្រឡំភាសា)' : '...'));
        }} else if (role === 'ai' && subAiEl) {{
          if (!clean) return;
          subAiEl.textContent = '🤖 ចម្លើយ៖ ' + clean;
        }}
        if (subBodyEl) {{
          subBodyEl.scrollTop = subBodyEl.scrollHeight;
        }}
      }}

      function handleLiveServerMessage(msg, chosenModel, isSoft) {{
        // Save session resumption handle from top-level or serverContent for seamless multi-hour continuity
        if (msg.sessionResumptionUpdate && msg.sessionResumptionUpdate.newHandle) {{
          sessionResumptionHandle = msg.sessionResumptionUpdate.newHandle;
        }}
        if (msg.serverContent && msg.serverContent.sessionResumptionUpdate && msg.serverContent.sessionResumptionUpdate.newHandle) {{
          sessionResumptionHandle = msg.serverContent.sessionResumptionUpdate.newHandle;
        }}

        // Graceful GoAway handling: start silent Make-Before-Break standbyWs immediately (keep activeWs live!)
        if (msg.goAway) {{
          pendingSoftReconnect = true;
          pushLiveDiag('Received server goAway -> starting Make-Before-Break standbyWs');
          startStandbyHandover('server_goAway', false);
          return;
        }}

        const sc = msg.serverContent;
        if (!sc) return;

        // Capture Input & Output Audio Transcriptions for Live Subtitles & 6-turn Rolling Memory
        const inTr = sc.inputTranscription || msg.inputTranscription;
        if (inTr && inTr.text) {{
          curTurnUserText = (curTurnUserText + ' ' + inTr.text).trim();
          updateSubtitleDisplay('user', curTurnUserText);
        }}
        const outTr = sc.outputTranscription || msg.outputTranscription;
        if (outTr && outTr.text) {{
          if (!usedOutputTranscriptionThisTurn) {{
            // Discard any internal thought text that arrived prior to true outputTranscription
            usedOutputTranscriptionThisTurn = true;
            curTurnAiText = '';
          }}
          curTurnAiText = (curTurnAiText + ' ' + outTr.text).trim();
          updateSubtitleDisplay('ai', curTurnAiText);
        }}

        // Instant Server Barge-in -> Clear 24kHz Ring Buffer in <10ms
        if (sc.interrupted === true) {{
          stopAiPlayback();
          return;
        }}

        if (sc.modelTurn && Array.isArray(sc.modelTurn.parts)) {{
          for (const part of sc.modelTurn.parts) {{
            if (part.thought === true) {{
              continue; // Strictly skip internal chain-of-thought text chunks
            }}
            if (part.inlineData && part.inlineData.data) {{
              const mt = (part.inlineData.mimeType || '').toLowerCase();
              if (!mt || mt.startsWith('audio/pcm') || mt.startsWith('audio/')) {{
                enqueuePcm24k(part.inlineData.data);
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
          usedOutputTranscriptionThisTurn = false;
          const cleanU = cleanSubtitleTextJs(curTurnUserText);
          const cleanA = cleanSubtitleTextJs(curTurnAiText);
          if (cleanU || cleanA) {{
            conversationTurns.push({{
              user: cleanU.slice(-180),
              ai: cleanA.slice(-220)
            }});
            while (conversationTurns.length > 6) {{
              conversationTurns.shift();
            }}
            curTurnUserText = '';
            curTurnAiText = '';
          }}
          serverTurnEnded = true;
          flushPlaybackCoalesceBuffer(true);
          if (standbyReady) {{
            if (!isAiSpeaking) {{
              commitStandbySwap('turnComplete');
            }} else {{
              swapOnPlaybackEnd = true;
            }}
          }}
        }}
      }}

      function attachActiveWsHandlers(currentWs, gen, chosenModel, isSoft) {{
        currentWs.onmessage = async function(event) {{
          if (ws !== currentWs || wsGeneration !== gen || isEnded) return;
          try {{
            let rawText = event.data;
            if (rawText instanceof Blob) {{
              rawText = await rawText.text();
            }} else if (rawText instanceof ArrayBuffer) {{
              rawText = new TextDecoder('utf-8').decode(rawText);
            }}
            const msg = JSON.parse(rawText);

            if (msg.setupComplete) {{
              clearHandshakeTimer();
              clearAutoFallbackHdTimer();
              isSetupComplete = true;
              activeWsConnectedAtTs = performance.now();
              isSoftReconnecting = false;
              pendingSoftReconnect = false;
              reconnectAttempts = 0;
              wsTriedModelsThisCycle = 0;
              consecutiveModelErrors = 0;
              tokenRefreshedOnce = false;
              setSoftReconnectBadge(false);
              setConnectionDot('connected');
              setReconnectVisible(false);
              updateModelBadge(chosenModel);
              startSessionDurationTimer();
              scheduleProactiveSoftRefresh();
              startHealthWatchdog();
              acquireWakeLock();
              if (!isMuted) {{
                if (pendingPersonaNotice) {{
                  const switchedName = pendingPersonaNotice;
                  pendingPersonaNotice = '';
                  setStatus('បានប្ដូរតួនាទីរួចរាល់', '🎭 ' + switchedName + ' — និយាយមកបានភ្លាមៗ!', 'state-listening');
                }} else if (!isSoft) {{
                  setStatus('កំពុងស្ដាប់...', 'ភ្ជាប់ជោគជ័យ! និយាយចប់ភ្លាម ឆ្លើយតបភ្លាម (< 1s)', 'state-listening');
                }}
              }}
              if (isCameraOn) {{
                sendCameraFrame(true);
              }}
              return;
            }}

            handleLiveServerMessage(msg, chosenModel, isSoft);
          }} catch (e) {{
            pushLiveDiag('WS parse warn: ' + (e && e.message ? e.message : e));
          }}
        }};

        currentWs.onerror = function() {{
          if (ws !== currentWs || wsGeneration !== gen || isEnded) return;
          pushLiveDiag('WS error on ' + chosenModel);
        }};

        currentWs.onclose = function(ev) {{
          if (ws !== currentWs || wsGeneration !== gen || isEnded) return;
          clearHandshakeTimer();
          const wasReady = isSetupComplete;
          const durationMs = activeWsConnectedAtTs > 0 ? (performance.now() - activeWsConnectedAtTs) : 0;
          isSetupComplete = false;
          activeWsConnectedAtTs = 0;
          isSoftReconnecting = false;
          ws = null;
          setSoftReconnectBadge(false);
          stopAiPlayback();
          if (isCameraOn) {{
            updateCameraBadgeUI(false);
          }}

          const closeCode = (ev && typeof ev.code === 'number') ? ev.code : 1006;
          const closeReason = String((ev && ev.reason) || '');

          // If a ready standbyWs is already waiting in the background, swap to it INSTANTLY with zero downtime!
          if (standbyReady && standbyWs && standbyWs.readyState === WebSocket.OPEN && closeCode !== 1000) {{
            commitStandbySwap('active_closed_instant_failover');
            return;
          }}

          if (closeCode === 1000) return;

          scheduleSmartReconnect({{
            code: closeCode,
            reason: closeReason,
            wasReady: wasReady,
            durationMs: durationMs
          }});
        }};
      }}

      function maybeCommitStandbySwap(trigger) {{
        if (!standbyReady || !standbyWs || standbyWs.readyState !== WebSocket.OPEN || isEnded) return;
        if (trigger === 'max_wait_45s') {{
          commitStandbySwap(trigger);
          return;
        }}
        if (isAiSpeaking || userSpeaking) {{
          if (trigger === 'turnComplete') {{
            swapOnPlaybackEnd = true;
          }}
          return;
        }}
        const nowPerf = performance.now();
        const quietMs = aiStoppedSpeakingAtTs > 0 ? (nowPerf - aiStoppedSpeakingAtTs) : HANDOVER_SILENCE_MS;
        if (trigger === 'turnComplete' || quietMs >= HANDOVER_SILENCE_MS) {{
          commitStandbySwap(trigger);
        }}
      }}

      function commitStandbySwap(trigger) {{
        if (!standbyWs || standbyWs.readyState !== WebSocket.OPEN || isEnded) {{
          abortStandbyWs();
          return;
        }}
        const oldWs = ws;
        const newWs = standbyWs;
        const newTok = standbyTokenInfo || tokenInfo;
        const newModel = standbyModelName || activeModelName;

        // Clear standby state BEFORE promoting so no stale callback can fire
        clearStandbyTimers();
        standbyWs = null;
        standbyReady = false;
        standbyTokenInfo = null;
        standbyModelName = '';
        swapOnPlaybackEnd = false;
        pendingSoftReconnect = false;
        isSoftReconnecting = false;
        setSoftReconnectBadge(false);

        // Detach ALL handlers from oldWs FIRST so oldWs.close() can NEVER trigger a Reconnect Loop!
        if (oldWs) {{
          try {{
            oldWs.onopen = null;
            oldWs.onmessage = null;
            oldWs.onerror = null;
            oldWs.onclose = null;
          }} catch (e) {{}}
        }}

        // Atomic generation bump & promotion (micStream, camStream & AudioContexts stay 100% untouched!)
        wsGeneration++;
        const promotedGen = wsGeneration;
        ws = newWs;
        tokenInfo = newTok;
        isSetupComplete = true;
        activeWsConnectedAtTs = performance.now();
        reconnectAttempts = 0;
        consecutiveModelErrors = 0;
        updateModelBadge(newModel);
        setConnectionDot('connected');
        setReconnectVisible(false);
        attachActiveWsHandlers(newWs, promotedGen, newModel, true);

        // Close oldWs silently in background after swap is complete
        if (oldWs) {{
          try {{
            oldWs.close(1000, 'MakeBeforeBreakSwap');
          }} catch (e) {{}}
        }}

        pushLiveDiag('Make-Before-Break swap complete (' + trigger + ')');
        scheduleProactiveSoftRefresh();
      }}

      async function startStandbyHandover(reason, forceFreshHandle) {{
        if (isEnded || allKeysExhausted || standbyWs) return;
        const myStandbyGen = ++standbyWsGen;
        standbyReady = false;
        swapOnPlaybackEnd = false;
        clearStandbyTimers();
        pushLiveDiag('Opening standbyWs (' + reason + ', freshHandle=' + (!!forceFreshHandle) + ')');

        let nextTok = tokenInfo;
        try {{
          nextTok = await fetchLiveToken(true, '', '');
        }} catch (err) {{
          if (err && err.exhausted) {{
            // Keep activeWs alive as long as possible; do not abort current speech
            pushLiveDiag('Standby token exhausted; keeping activeWs');
            return;
          }}
          nextTok = tokenInfo;
        }}
        if (isEnded || myStandbyGen !== standbyWsGen || !nextTok || !nextTok.wsUrl) return;

        const models = (nextTok.fallbackModels && nextTok.fallbackModels.length)
          ? nextTok.fallbackModels
          : DEFAULT_MODEL_CHAIN;
        const chosenModel = models[Math.min(modelIdx, models.length - 1)];
        const fullModel = chosenModel.startsWith('models/') ? chosenModel : ('models/' + chosenModel);
        const selectedVoice = voiceSelect.value || 'Aoede';
        const selectedPersona = (personaSelect && personaSelect.value) ? personaSelect.value : 'auto';
        const activeSystemInstruction = buildSystemInstruction(selectedPersona, selectedVoice, !!forceFreshHandle);

        let bgWs = null;
        try {{
          bgWs = new WebSocket(nextTok.wsUrl);
        }} catch (err) {{
          pushLiveDiag('Standby WS create fail: ' + (err && err.message ? err.message : err));
          return;
        }}

        standbyWs = bgWs;
        standbyTokenInfo = nextTok;
        standbyModelName = chosenModel;

        // 5-second handshake timeout on standbyWs
        standbyHandshakeTimer = setTimeout(function() {{
          if (standbyWs !== bgWs || standbyWsGen !== myStandbyGen || standbyReady || isEnded) return;
          pushLiveDiag('Standby WS 5s handshake timeout');
          abortStandbyWs();
          if (!forceFreshHandle) {{
            // Retry standby once with fresh session (no poisoned resumptionHandle)
            startStandbyHandover('standby_timeout_fresh', true);
          }}
        }}, HANDSHAKE_TIMEOUT_MS);

        bgWs.onopen = function() {{
          if (standbyWs !== bgWs || standbyWsGen !== myStandbyGen || isEnded) return;
          try {{
            bgWs.send(buildLiveSetupMessage(fullModel, selectedVoice, activeSystemInstruction, !forceFreshHandle));
          }} catch (e) {{
            abortStandbyWs();
          }}
        }};

        bgWs.onmessage = async function(event) {{
          if (standbyWs !== bgWs || standbyWsGen !== myStandbyGen || isEnded) return;
          try {{
            let rawText = event.data;
            if (rawText instanceof Blob) {{
              rawText = await rawText.text();
            }} else if (rawText instanceof ArrayBuffer) {{
              rawText = new TextDecoder('utf-8').decode(rawText);
            }}
            const msg = JSON.parse(rawText);
            if (msg.setupComplete) {{
              if (standbyHandshakeTimer) {{
                clearTimeout(standbyHandshakeTimer);
                standbyHandshakeTimer = null;
              }}
              standbyReady = true;
              pushLiveDiag('standbyWs setupComplete -> awaiting quiet/turnComplete (max 45s)');
              standbyForceSwapTimer = setTimeout(function() {{
                if (standbyReady && standbyWs === bgWs && !isEnded) {{
                  commitStandbySwap('max_wait_45s');
                }}
              }}, HANDOVER_MAX_WAIT_MS);
              maybeCommitStandbySwap('ready');
              return;
            }}
            if (msg.sessionResumptionUpdate && msg.sessionResumptionUpdate.newHandle) {{
              sessionResumptionHandle = msg.sessionResumptionUpdate.newHandle;
            }}
          }} catch (e) {{}}
        }};

        bgWs.onerror = function() {{
          if (standbyWs !== bgWs || standbyWsGen !== myStandbyGen) return;
          pushLiveDiag('Standby WS error');
        }};

        bgWs.onclose = function(ev) {{
          if (standbyWs !== bgWs || standbyWsGen !== myStandbyGen) return;
          const wasStandbyReady = standbyReady;
          abortStandbyWs();
          if (!wasStandbyReady && !forceFreshHandle && !isEnded) {{
            // Retry once cleanly without resumptionHandle in background
            startStandbyHandover('standby_close_fresh', true);
          }}
        }};
      }}

      function scheduleSmartReconnect(info) {{
        if (isEnded || allKeysExhausted) return;
        clearReconnectTimer();
        clearHandshakeTimer();

        const code = (info && typeof info.code === 'number') ? info.code : 1006;
        const reason = String((info && info.reason) || '');
        const wasReady = !!(info && info.wasReady);
        const durationMs = (info && typeof info.durationMs === 'number') ? info.durationMs : 0;
        const modelsList = (tokenInfo && tokenInfo.fallbackModels && tokenInfo.fallbackModels.length)
          ? tokenInfo.fallbackModels
          : DEFAULT_MODEL_CHAIN;

        // Short-lived drop (<3s) with 1007/1008/1011 -> poisoned setup or expired resumptionHandle -> wipe handle immediately!
        const isSetupOrHandleError = (code === 1007 || code === 1008 || code === 1011);
        if ((!wasReady || durationMs < SHORT_LIVED_SESSION_MS) && isSetupOrHandleError) {{
          sessionResumptionHandle = null;
          pushLiveDiag('Short-lived ' + code + ' (' + Math.round(durationMs) + 'ms) -> cleared resumptionHandle');
        }}

        // 1) Close 1007 (Invalid Argument — unsupported field): strip optional fields on SAME API key & SAME model
        const isInvalidArg = (code === 1007 || /invalid.?argument|unsupported.*tool|unknown name/i.test(reason));
        if (!wasReady && isInvalidArg) {{
          if (setupSchemaFlags.thinkingZero) {{
            setupSchemaFlags.thinkingZero = false;
            pushLiveDiag('1007 -> retry same key without thinkingConfig');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
          if (setupSchemaFlags.googleSearch) {{
            setupSchemaFlags.googleSearch = false;
            pushLiveDiag('1007 -> retry same key without tools.googleSearch');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
          if (setupSchemaFlags.vadSensitivity) {{
            setupSchemaFlags.vadSensitivity = false;
            pushLiveDiag('1007 -> retry same key without VAD sensitivity enum');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
          if (setupSchemaFlags.vadConfig) {{
            setupSchemaFlags.vadConfig = false;
            pushLiveDiag('1007 -> retry same key without realtimeInputConfig');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
          if (setupSchemaFlags.transcriptions) {{
            setupSchemaFlags.transcriptions = false;
            pushLiveDiag('1007 -> retry same key without audioTranscription');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
          if (setupSchemaFlags.temperature) {{
            setupSchemaFlags.temperature = false;
            pushLiveDiag('1007 -> retry same key without generationConfig.temperature');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
          if (compressionMode === 'target') {{
            compressionMode = 'bare';
            pushLiveDiag('1007 -> retry compression bare slidingWindow');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
          if (compressionMode === 'bare') {{
            compressionMode = 'off';
            pushLiveDiag('1007 -> retry without contextWindowCompression');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
          if (enableSessionResumption) {{
            enableSessionResumption = false;
            sessionResumptionHandle = null;
            pushLiveDiag('1007 -> retry without sessionResumption');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
        }}

        // 2) Classify Close Code: ONLY true Quota / 429 / Auth errors rotate API keys!
        const isQuotaOrAuthErr = (
          /429|resource_exhausted|quota|rate.?limit|exceeded|api.?key|permission|403|401/i.test(reason)
        );
        const isModelNotFoundErr = (
          !isQuotaOrAuthErr && (
            code === 1008 ||
            isInvalidArg ||
            /not.?found|not supported for bidi|unsupported|404/i.test(reason)
          )
        );

        // 1008 / Model Not Found -> switch immediately to next Live model on SAME API key (NEVER burn key!)
        if (isModelNotFoundErr && modelsList.length > 1) {{
          wsTriedModelsThisCycle++;
          if (wsTriedModelsThisCycle >= modelsList.length) {{
            triggerWsAutoFallbackToHd('ម៉ូដែល Live WebSocket ទាំងអស់មិនគាំទ្របណ្ដោះអាសន្ន');
            return;
          }}
          modelIdx = (modelIdx + 1) % modelsList.length;
          consecutiveModelErrors = 0;
          compressionMode = 'target';
          enableSessionResumption = true;
          setupSchemaFlags = {{ thinkingZero: true, temperature: true, transcriptions: true, vadConfig: true, vadSensitivity: true, googleSearch: false }};
          sessionResumptionHandle = null;
          updateModelBadge(modelsList[modelIdx]);
          pushLiveDiag('1008/ModelErr -> switched immediately to ' + modelsList[modelIdx] + ' (same key)');
          setConnectionDot('connecting');
          setSoftReconnectBadge(true);
          reconnectTimer = setTimeout(function() {{
            reconnectTimer = null;
            connectLiveSession({{ refreshToken: false, failedKeyHash: '', soft: true }});
          }}, 220);
          return;
        }}

        if (isQuotaOrAuthErr) {{
          consecutiveModelErrors++;
        }}

        if (reconnectAttempts >= 8) {{
          triggerWsAutoFallbackToHd('មិនអាចភ្ជាប់ ⚡ Live ផ្ទាល់បានទេ');
          return;
        }}

        reconnectAttempts++;
        const delayMs = RECONNECT_BACKOFF_MS[Math.min(reconnectAttempts - 1, RECONNECT_BACKOFF_MS.length - 1)];

        // Only pass `failedKeyHash` to mark key cooldown on genuine Quota / 429 / Auth failures!
        let shouldRefreshToken = false;
        let failedKeyToReport = '';
        if (isQuotaOrAuthErr) {{
          sessionResumptionHandle = null;
          shouldRefreshToken = true;
          if (tokenInfo && tokenInfo.keyHash) {{
            failedKeyToReport = tokenInfo.keyHash;
          }}
        }} else if (reconnectAttempts >= 2) {{
          // On transient network drop (1006 / 4008), fetch a fresh healthy session token WITHOUT blacklisting key
          sessionResumptionHandle = null;
          shouldRefreshToken = true;
        }}
        if (reconnectAttempts >= 3 && consecutiveModelErrors >= 2 && modelsList.length > 1) {{
          wsTriedModelsThisCycle++;
          if (wsTriedModelsThisCycle >= modelsList.length) {{
            triggerWsAutoFallbackToHd('អស់កូតា Live WebSocket បណ្ដោះអាសន្ន');
            return;
          }}
          modelIdx = (modelIdx + 1) % modelsList.length;
          consecutiveModelErrors = 0;
          compressionMode = 'target';
          enableSessionResumption = true;
          setupSchemaFlags = {{ thinkingZero: true, temperature: true, transcriptions: true, vadConfig: true, vadSensitivity: true, googleSearch: false }};
          sessionResumptionHandle = null;
          updateModelBadge(modelsList[modelIdx]);
          pushLiveDiag('Escalation -> switched Live model to ' + modelsList[modelIdx]);
        }}

        setConnectionDot('connecting');
        setReconnectVisible(true);
        setSoftReconnectBadge(true);
        setStatus(
          'កំពុងភ្ជាប់ឡើងវិញ...',
          'ខ្សែភ្ជាប់ដាច់បណ្ដោះអាសន្ន កំពុងភ្ជាប់ស្វ័យប្រវត្តិ (' + reconnectAttempts + '/8)...'
        );

        reconnectTimer = setTimeout(function() {{
          reconnectTimer = null;
          connectLiveSession({{
            refreshToken: shouldRefreshToken,
            failedKeyHash: failedKeyToReport,
            failReason: reason || ('WS_' + code + '_attempt_' + reconnectAttempts),
            soft: true
          }});
        }}, delayMs);
      }}

      async function connectLiveSession(options) {{
        const opts = options || {{}};
        const isSoft = !!opts.soft;
        if (isEnded || !isCallActive || callEngineMode !== 'ws' || allKeysExhausted) return;
        clearReconnectTimer();
        clearHandshakeTimer();
        clearSoftRefreshTimer();
        abortStandbyWs();

        wsGeneration++;
        const myGen = wsGeneration;

        if (!isSoft) {{
          setReconnectVisible(false);
          setConnectionDot('connecting');
          setStatus('កំពុងភ្ជាប់...', 'កំពុងភ្ជាប់ទៅកាន់ប្រព័ន្ធ Google Gemini Live...');
        }} else {{
          setSoftReconnectBadge(true);
        }}

        let micOk = false;
        try {{
          const needNewToken = !!opts.refreshToken || !!opts.failedKeyHash || !tokenInfo;
          const results = await Promise.all([
            initCaptureEngine(),
            initPlaybackEngine(),
            needNewToken ? fetchLiveToken(true, opts.failedKeyHash || '', opts.failReason || '') : Promise.resolve(tokenInfo)
          ]);
          micOk = results[0] && results[1];
          tokenInfo = results[2];
        }} catch (err) {{
          if (myGen !== wsGeneration || isEnded) return;
          isSoftReconnecting = false;
          setSoftReconnectBadge(false);
          if (err && err.exhausted) {{
            allKeysExhausted = true;
            triggerWsAutoFallbackToHd(err.message);
            return;
          }}
          if (reconnectAttempts > 0 && reconnectAttempts < 8) {{
            scheduleSmartReconnect({{
              code: 4001,
              reason: (err && err.message) ? err.message : 'token_fetch_error',
              wasReady: false,
              durationMs: 0
            }});
            return;
          }}
          setConnectionDot('disconnected');
          setStatus('ភ្ជាប់មិនបានជោគជ័យ', err.message);
          showAlert('❌ ' + err.message);
          setReconnectVisible(true);
          return;
        }}
        if (myGen !== wsGeneration || isEnded || !micOk || !tokenInfo) return;

        const models = (tokenInfo.fallbackModels && tokenInfo.fallbackModels.length)
          ? tokenInfo.fallbackModels
          : DEFAULT_MODEL_CHAIN;
        const chosenModel = models[Math.min(modelIdx, models.length - 1)];
        const fullModel = chosenModel.startsWith('models/') ? chosenModel : ('models/' + chosenModel);
        const selectedVoice = voiceSelect.value || 'Aoede';
        const selectedPersona = (personaSelect && personaSelect.value) ? personaSelect.value : 'auto';
        const activeSystemInstruction = buildSystemInstruction(selectedPersona, selectedVoice, !sessionResumptionHandle);
        updateModelBadge(chosenModel);

        if (ws) {{
          try {{
            ws.onopen = null;
            ws.onclose = null;
            ws.onerror = null;
            ws.onmessage = null;
            ws.close(1000, isSoft ? 'SoftRollingReconnect' : 'Reconnecting');
          }} catch (e) {{}}
          ws = null;
        }}

        try {{
          ws = new WebSocket(tokenInfo.wsUrl);
        }} catch (err) {{
          isSoftReconnecting = false;
          setSoftReconnectBadge(false);
          setConnectionDot('disconnected');
          setStatus('កំហុស WebSocket', err.message);
          setReconnectVisible(true);
          return;
        }}

        const currentWs = ws;
        isSetupComplete = false;
        activeWsConnectedAtTs = 0;

        // Mandatory 5,000 ms Handshake Timeout so (1/8)... can NEVER freeze indefinitely
        handshakeTimer = setTimeout(function() {{
          if (ws !== currentWs || wsGeneration !== myGen || isSetupComplete || isEnded) return;
          pushLiveDiag('WS 5000ms handshake timeout on ' + chosenModel + ' -> closing & escalating');
          try {{
            currentWs.onopen = null;
            currentWs.onmessage = null;
            currentWs.onerror = null;
            currentWs.onclose = null;
            currentWs.close(4008, 'HandshakeTimeout5s');
          }} catch (e) {{}}
          ws = null;
          scheduleSmartReconnect({{
            code: 4008,
            reason: 'handshake_timeout_5s',
            wasReady: false,
            durationMs: 0
          }});
        }}, HANDSHAKE_TIMEOUT_MS);

        currentWs.onopen = function() {{
          if (ws !== currentWs || wsGeneration !== myGen || isEnded) return;
          hideAlert();
          try {{
            currentWs.send(buildLiveSetupMessage(fullModel, selectedVoice, activeSystemInstruction, true));
          }} catch (e) {{
            clearHandshakeTimer();
            scheduleSmartReconnect({{
              code: 1006,
              reason: 'setup_send_failed',
              wasReady: false,
              durationMs: 0
            }});
          }}
        }};

        attachActiveWsHandlers(currentWs, myGen, chosenModel, isSoft);
      }}

      function manualReconnect() {{
        unlockMobileAudioGestureSync();
        clearAutoFallbackHdTimer();
        clearReconnectTimer();
        clearHandshakeTimer();
        clearSoftRefreshTimer();
        abortStandbyWs();
        isCallActive = true;
        isEnded = false;
        callEngineMode = 'ws';
        syncBottomControlsVisibility();
        allKeysExhausted = false;
        pendingSoftReconnect = false;
        isSoftReconnecting = false;
        swapOnPlaybackEnd = false;
        modelIdx = 0;
        wsTriedModelsThisCycle = 0;
        consecutiveModelErrors = 0;
        compressionMode = 'target';
        enableSessionResumption = true;
        sessionResumptionHandle = null;
        reconnectAttempts = 0;
        tokenRefreshedOnce = false;
        setSoftReconnectBadge(false);
        stopAiPlayback(false);
        const prevKeyHash = (tokenInfo && tokenInfo.keyHash) ? tokenInfo.keyHash : '';
        connectLiveSession({{
          refreshToken: true,
          failedKeyHash: prevKeyHash,
          failReason: 'manual_reconnect_fresh_key',
          soft: false
        }});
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
          speechEndTs = 0;
          awaitingFirstAudioChunk = false;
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

      async function openCameraWithFacing(facingMode, isSwitching) {{
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {{
          showAlert('⚠️ កម្មវិធី WebView/Browser នេះមិនគាំទ្រការបើកកាមេរ៉ាផ្ទាល់ (getUserMedia) ទេ។');
          return false;
        }}

        // ALWAYS stop any existing video tracks first to prevent Android WebView hardware lock
        stopCameraFrameLoop();
        stopCameraTracks();
        if (isSwitching) {{
          await new Promise(function(resolve) {{ setTimeout(resolve, 140); }});
        }}

        let stream = null;
        try {{
          stream = await navigator.mediaDevices.getUserMedia({{
            video: {{
              facingMode: {{ ideal: facingMode }},
              width: {{ ideal: 640 }},
              height: {{ ideal: 480 }}
            }},
            audio: false
          }});
        }} catch (primaryErr) {{
          if (primaryErr && (primaryErr.name === 'NotAllowedError' || primaryErr.name === 'PermissionDeniedError')) {{
            throw primaryErr;
          }}
          // Fallback constraint if ideal facingMode/640x480 is rejected on mobile device
          stream = await navigator.mediaDevices.getUserMedia({{
            video: true,
            audio: false
          }});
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
          showAlert(formatCameraErrorKhmer(err));
        }} finally {{
          isCameraBusy = false;
        }}
      }}

      async function switchCameraFacing(ev) {{
        if (ev) ev.stopPropagation();
        resumeAudioContexts();
        if (isCameraBusy || !isCameraOn) return;
        isCameraBusy = true;
        const nextFacing = (currentFacing === 'environment') ? 'user' : 'environment';
        try {{
          currentFacing = nextFacing;
          await openCameraWithFacing(currentFacing, true);
        }} catch (err) {{
          // Revert facing mode if switching failed
          currentFacing = (nextFacing === 'environment') ? 'user' : 'environment';
          turnOffCamera();
          showAlert(formatCameraErrorKhmer(err));
        }} finally {{
          isCameraBusy = false;
        }}
      }}

      btnCamera.addEventListener('click', toggleCamera);
      if (btnSwitchCam) {{
        btnSwitchCam.addEventListener('click', switchCameraFacing);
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
        stopAiPlayback();
        stopHdPlayback();
        sessionResumptionHandle = null; // Fresh voice config requires new session setup
        if (callEngineMode === 'ws' && isCallActive && !isEnded) {{
          connectLiveSession();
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
              sessionResumptionHandle = null;
              setStatus('កំពុងប្ដូរតួនាទី...', '🎭 កំពុងប្ដូរទៅ ' + label + ' (រក្សាកាមេរ៉ា និងមីក្រូហ្វូន)...');
              connectLiveSession();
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
        const wasWav = hdUsingWavFallback;
        const wavRate = (sharedAudioCtx && sharedAudioCtx.sampleRate) ? sharedAudioCtx.sampleRate : 16000;
        const wavChunksCopy = wasWav ? hdWavBuffers.slice() : [];
        hdIsRecording = false;
        if (btnHdTalk) {{
          btnHdTalk.classList.remove('recording');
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
          // 0ms Local Silence Guard: avoid wasteful 3-8s network calls on empty/too-short clicks
          if (stats.durationSec < 0.35 || stats.maxPeak < 0.008) {{
            setStatus('ស្ដាប់ខ្មែរច្បាស់ 100%', '⚠️ សំឡេងខ្លី ឬខ្សោយពេក — សូមចុច «🎙️ ចុចនិយាយ» និយាយឱ្យច្បាស់ជិតមីក្រូហ្វូនបន្តិច', 'state-listening');
            if (btnHdTalk) btnHdTalk.textContent = '🎙️ ចុចនិយាយ';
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

      async function fetchHdTtsAudio(chunkText, voiceName) {{
        try {{
          const resp = await fetch('/api/live-tts', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ text: chunkText, voice: voiceName || 'Aoede' }})
          }});
          return await resp.json();
        }} catch (e) {{
          return null;
        }}
      }}

      async function submitHdAudioBlob(blob, mimeType, optionalText) {{
        if (!isCallActive || isEnded || callEngineMode !== 'hd') return;
        const mySeq = ++hdTurnSeq;
        const myPlaySeq = ++hdPlaybackSeq;
        hdIsThinking = true;
        if (btnHdTalk) {{
          btnHdTalk.classList.add('thinking');
          btnHdTalk.textContent = '⏳ កំពុងវិភាគ...';
        }}
        const curDepth = (depthSelect && depthSelect.value) ? depthSelect.value : 'fast';
        setStatus(
          curDepth === 'deep' ? 'កំពុងស្ដាប់ និងស្រាវជ្រាវ...' : 'កំពុងស្ដាប់ និងឆ្លើយភ្លាមៗ...',
          curDepth === 'deep' ? '🧠 កំពុងវិភាគសំណួរខ្មែរ + កាមេរ៉ា + Google Search...' : '⚡ កំពុងស្ដាប់សំឡេងខ្មែរ 16kHz + បង្ហាញចម្លើយរហ័ស...',
          'state-listening'
        );

        try {{
          const audioB64 = blob ? await blobToBase64(blob) : '';
          const imageB64 = isCameraOn ? await captureCameraJpegBase64(720, 0.82) : '';
          if (mySeq !== hdTurnSeq || !isCallActive || isEnded || callEngineMode !== 'hd') return;
          const t0 = performance.now();
          const cleanMime = String(mimeType || 'audio/wav').split(';')[0].trim() || 'audio/wav';
          const selectedVoice = (voiceSelect && voiceSelect.value) ? voiceSelect.value : 'Aoede';
          const resp = await fetch('/api/live-khmer-turn', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{
              audio_base64: audioB64,
              mime_type: cleanMime,
              image_base64: imageB64,
              image_mime: imageB64 ? 'image/jpeg' : '',
              text_prompt: optionalText || '',
              depth: curDepth,
              role: (personaSelect && personaSelect.value) ? personaSelect.value : 'auto',
              voice: selectedVoice,
              skip_tts: true,
              history: hdTurns.slice(-8)
            }})
          }});
          const data = await resp.json();
          if (mySeq !== hdTurnSeq || !isCallActive || isEnded || callEngineMode !== 'hd') return;

          const elapsedMs = Math.round(performance.now() - t0);
          if (latencyBadgeEl) latencyBadgeEl.textContent = '⚡ Turn: ' + elapsedMs + ' ms';
          if (data && data.model_used && modelBadgeEl) {{
            modelBadgeEl.textContent = '🎯 ' + data.model_used;
          }}

          const heard = stripThaiLaoHindiJs(cleanSubtitleTextJs(String((data && data.heard_khmer) || optionalText || '').trim()));
          const reply = stripThaiLaoHindiJs(cleanSubtitleTextJs(String((data && data.reply_khmer) || '').trim())) || 'សូមអភ័យទោស ខ្ញុំស្ដាប់មិនទាន់ច្បាស់ សូមជួយនិយាយម្ដងទៀតបានទេ?';
          if (subUserEl) subUserEl.textContent = '🎤 អ្នកសួរ៖ ' + (heard || '(ស្ដាប់មិនច្បាស់)');
          if (subAiEl) subAiEl.textContent = '🤖 ចម្លើយ៖ ' + reply;
          if (subSourcesEl) {{
            const srcs = (data && Array.isArray(data.sources)) ? data.sources : [];
            subSourcesEl.textContent = srcs.length ? ('🔎 ប្រភព Google Search៖ ' + srcs.join(' • ')) : '';
          }}
          if (subBodyEl) subBodyEl.scrollTop = subBodyEl.scrollHeight;

          if (heard && heard !== '(ស្ដាប់មិនច្បាស់)') {{
            hdTurns.push({{ user: heard.slice(-200), ai: reply.slice(-320) }});
            while (hdTurns.length > 8) hdTurns.shift();
          }}

          // Clear thinking lock immediately once text appears so user can barge in anytime
          hdIsThinking = false;
          if (btnHdTalk) {{
            btnHdTalk.classList.remove('thinking');
            btnHdTalk.textContent = '🎙️ ចុចនិយាយ';
          }}

          const onFinishAudio = function() {{
            if (myPlaySeq !== hdPlaybackSeq) return;
            animateOrbLevel(0.04);
            if (isCallActive && !isEnded && callEngineMode === 'hd' && !hdIsRecording && !hdIsThinking) {{
              if (chkAutoListen && chkAutoListen.checked) {{
                setStatus('កំពុងបើកមីក្រូបន្ត...', '🔄 និយាយសំណួរបន្ទាប់បានភ្លាមៗ...', 'state-listening');
                setTimeout(function() {{
                  if (myPlaySeq === hdPlaybackSeq && isCallActive && !isEnded && callEngineMode === 'hd' && !hdIsRecording && !hdIsThinking) {{
                    startHdRecording();
                  }}
                }}, 250);
              }} else {{
                setStatus('សំឡេងខ្មែរច្បាស់ 100% (v8.0 CleanAudio)', 'ចុចប៊ូតុង «🎙️ ចុចនិយាយ» ដើម្បីសួរសំណួរបន្ទាប់', 'state-listening');
              }}
            }}
          }};

          // Step 2: Fetch Cambodian TTS asynchronously by chunks (Chunk 1 starts fast while pre-fetching the rest)
          const ttsChunks = splitKhmerTextForTts(reply);
          if (ttsChunks.length === 0) {{
            onFinishAudio();
            return;
          }}
          setStatus('កំពុងបង្កើតសំឡេង...', '🔊 អត្ថបទរួចរាល់ (' + elapsedMs + ' ms) — កំពុងផ្ទុកសំឡេងខ្មែរ...', 'state-speaking');
          const chunkPromises = ttsChunks.map(function(cText) {{
            return fetchHdTtsAudio(cText, selectedVoice);
          }});

          async function playChunkAt(idx) {{
            if (myPlaySeq !== hdPlaybackSeq || mySeq !== hdTurnSeq || !isCallActive || isEnded || callEngineMode !== 'hd') return;
            if (idx >= ttsChunks.length) {{
              onFinishAudio();
              return;
            }}
            const ttsData = await chunkPromises[idx];
            if (myPlaySeq !== hdPlaybackSeq || mySeq !== hdTurnSeq || !isCallActive || isEnded || callEngineMode !== 'hd') return;
            if (ttsData && ttsData.audio_base64) {{
              try {{
                unlockHdAudioOnGesture();
                setStatus('កំពុងឆ្លើយតប...', '🔊 ចុច «🔇 ផ្អាកសំឡេង» បើចង់ឈប់ស្ដាប់មុនចប់', 'state-speaking');
                hdAudioPlayer.src = 'data:' + (ttsData.audio_mime || 'audio/mpeg') + ';base64,' + ttsData.audio_base64;
                hdAudioPlayer.onended = function() {{ playChunkAt(idx + 1); }};
                hdAudioPlayer.onerror = function() {{ playChunkAt(idx + 1); }};
                await hdAudioPlayer.play();
                return;
              }} catch (playErr) {{}}
            }}
            speakFallbackKhmer(ttsChunks[idx]);
            playChunkAt(idx + 1);
          }}
          await playChunkAt(0);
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

      async function startHdRecording() {{
        if (!isCallActive || isEnded || hdIsRecording || hdIsThinking) return;
        unlockMobileAudioGestureSync();
        unlockHdAudioOnGesture();
        stopHdPlayback(); // 0% Echo: immediately stop any AI audio before mic opens
        hideAlert();
        if (micSilentHintEl) micSilentHintEl.classList.remove('visible');

        // Use Single sharedAudioCtx inside user gesture (NEVER create a second AudioContext!)
        let hdCtx = null;
        try {{
          hdCtx = getSharedAudioCtx();
        }} catch (e) {{}}

        try {{
          if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {{
            throw new Error('NoMediaDevices');
          }}
          hdMediaStream = await navigator.mediaDevices.getUserMedia({{
            audio: {{
              channelCount: 1,
              echoCancellation: true,
              noiseSuppression: !!noiseSuppressionEnabled,
              autoGainControl: true
            }}
          }});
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

        // Primary Path: Native MediaRecorder (Opus/AAC hardware encoder captures Cambodian voice crisply on Android/iOS)
        let chosenMime = '';
        let mediaRecorderOk = false;
        hdMediaRecorder = null;
        if (window.MediaRecorder) {{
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
          micEngineLabel = 'HD-MediaRecorder';
          micSampleRateHz = (hdCtx && hdCtx.sampleRate) ? hdCtx.sampleRate : 48000;
          updateMicDiagUI(true);
          const actualMime = String(hdMediaRecorder.mimeType || chosenMime || 'audio/webm').split(';')[0].trim() || 'audio/webm';
          hdMediaRecorder.ondataavailable = function(ev) {{
            if (ev.data && ev.data.size > 0) {{
              hdAudioChunks.push(ev.data);
            }}
          }};
          hdMediaRecorder.onstop = function() {{
            const blobs = hdAudioChunks.slice();
            hdAudioChunks = [];
            cleanupHdRecorderHardware();
            if (!isCallActive || isEnded || callEngineMode !== 'hd' || blobs.length === 0) return;
            const fullBlob = new Blob(blobs, {{ type: actualMime }});
            if (fullBlob.size < 400) {{
              setStatus('សំឡេងខ្មែរច្បាស់ 100% (HD)', 'សំឡេងខ្លីពេក — សូមចុច «🎙️ ចុចនិយាយ» និយាយឱ្យច្បាស់បន្តិច');
              return;
            }}
            submitHdAudioBlob(fullBlob, actualMime);
          }};
        }} else if (hdCtx && typeof hdCtx.createScriptProcessor === 'function') {{
          // Universal Clean 16kHz WAV Fallback ONLY when WebView lacks MediaRecorder (gain = 1.0, anti-prune 0.00001)
          try {{
            hdUsingWavFallback = true;
            hdWavBuffers = [];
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
              const chData = ev.inputBuffer.getChannelData(0);
              let sumSq = 0;
              const copy = new Float32Array(chData.length);
              for (let i = 0; i < chData.length; i++) {{
                const clamped = Math.max(-1, Math.min(1, chData[i] || 0));
                copy[i] = clamped;
                sumSq += clamped * clamped;
              }}
              hdWavBuffers.push(copy);
              const curRms = Math.sqrt(sumSq / Math.max(1, chData.length));
              lastHdRawRms = curRms;
              micLastRms = curRms;
              micCurrentGain = 1.0;
              micSentChunks++;
              updateMicDiagUI(false);
              if (micLevelFillEl) micLevelFillEl.style.width = computeLogDbPercent(curRms) + '%';
              animateOrbLevel(Math.min(1, curRms * 5.0));
              const nowCb = performance.now();
              if (curRms > 0.001) {{
                hdRecordLastNonZeroTs = nowCb;
                if (micSilentHintEl) micSilentHintEl.classList.remove('visible');
              }}
              if (curRms >= 0.012) {{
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
        hdRecordStartTs = performance.now();
        hdLastSpeechTs = hdRecordStartTs;
        let hdRecordLastNonZeroTs = hdRecordStartTs;
        if (btnHdTalk) {{
          btnHdTalk.classList.add('recording');
          btnHdTalk.textContent = '⏹️ ផ្ញើសំណួរ';
        }}
        setStatus('កំពុងថតសំឡេងខ្មែរ...', '🎙️ និយាយឱ្យច្បាស់ រួចចុច «⏹️ ផ្ញើសំណួរ» (ឬឈប់និយាយ 1.8s ផ្ញើស្វ័យប្រវត្តិ)', 'state-listening');

        // Live Log dB meter + 1.8s post-speech auto-stop watcher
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
              if (curRms > 0.002) {{
                hdRecordLastNonZeroTs = nowP;
                if (micSilentHintEl) micSilentHintEl.classList.remove('visible');
              }}
              if (curRms >= 0.012) {{
                hdDetectedSpeech = true;
                hdLastSpeechTs = nowP;
              }}
            }}
            if ((nowP - hdRecordLastNonZeroTs) >= 4000) {{
              if (micSilentHintEl) micSilentHintEl.classList.add('visible');
            }}
            if (hdDetectedSpeech && (nowP - hdLastSpeechTs) >= 1800 && (nowP - hdRecordStartTs) >= 700) {{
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

      function closeWsQuietly() {{
        clearReconnectTimer();
        clearHandshakeTimer();
        clearSoftRefreshTimer();
        abortStandbyWs();
        stopHealthWatchdog();
        stopSessionDurationTimer(false);
        stopSpeakerWatchdog();
        stopAiPlayback(false);
        turnOffCamera();
        isSetupComplete = false;
        disconnectMicNodesOnly();
        if (micStream) {{
          try {{ micStream.getTracks().forEach(function(t) {{ t.stop(); }}); }} catch (e) {{}}
          micStream = null;
        }}
        if (ws) {{
          try {{
            ws.onopen = null;
            ws.onmessage = null;
            ws.onerror = null;
            ws.onclose = null;
            ws.close(1000, 'SwitchedMode');
          }} catch (e) {{}}
          ws = null;
        }}
      }}

      function syncAutoListenUI() {{
        const isOn = !!(chkAutoListen && chkAutoListen.checked);
        if (btnHdAutoListenPill) {{
          btnHdAutoListenPill.classList.toggle('active', isOn);
          btnHdAutoListenPill.textContent = isOn ? '🔄 ស្ដាប់បន្តស្វ័យប្រវត្តិ: ON' : '🔄 ស្ដាប់បន្តស្វ័យប្រវត្តិ: OFF';
        }}
      }}

      function switchEngineMode(nextMode, forceInit) {{
        const targetMode = (nextMode === 'ws') ? 'ws' : 'hd';
        if (!forceInit && targetMode === callEngineMode && isCallActive && !isEnded) return;
        clearAutoFallbackHdTimer();
        callEngineMode = targetMode;
        isCallActive = true;
        isEnded = false;
        hideAlert();
        if (targetMode === 'hd') {{
          closeWsQuietly();
          setConnectionDot('connected');
          setReconnectVisible(false);
          if (hdQuickTextBar) hdQuickTextBar.style.display = 'flex';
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
          if (modelBadgeEl) modelBadgeEl.textContent = '🎯 v8.0 CleanAudio • សំឡេងខ្មែរច្បាស់ (HD)';
          if (latencyBadgeEl) latencyBadgeEl.textContent = '⚡ Turn: --- ms';
          setStatus('សំឡេងខ្មែរច្បាស់ 100% (km-KH HD)', 'ចុច «🎙️ ចុចនិយាយ» ដើម្បីនិយាយជាបន្តបន្ទាប់ ឬវាយសំណួរខាងក្រោម', 'state-listening');
          syncBottomControlsVisibility();
        }} else {{
          stopHdRecording(false);
          stopHdPlayback();
          allKeysExhausted = false;
          wsTriedModelsThisCycle = 0;
          reconnectAttempts = 0;
          consecutiveModelErrors = 0;
          if (hdQuickTextBar) hdQuickTextBar.style.display = 'none';
          if (btnHdAutoListenPill) btnHdAutoListenPill.style.display = 'none';
          if (btnSwitchHdHint) btnSwitchHdHint.style.display = 'none';
          const firstWsM = (tokenInfo && tokenInfo.fallbackModels && tokenInfo.fallbackModels[0]) ? tokenInfo.fallbackModels[0] : (DEFAULT_MODEL_CHAIN[0] || 'gemini-2.5-flash-native-audio-preview-12-2025');
          if (modelBadgeEl) modelBadgeEl.textContent = '🤖 v8.0 CleanAudio (' + String(firstWsM).replace(/^models\\//, '') + ')';
          if (latencyBadgeEl) latencyBadgeEl.textContent = '⚡ TTFA: --- ms';
          syncBottomControlsVisibility();
          connectLiveSession();
        }}
      }}

      // Instant 0ms Force-Hangup Handler (Zero async wait, 300ms double-tap debounce)
      function forceHangupCall(closeMiniApp) {{
        const nowTap = performance.now();
        if (!closeMiniApp && (nowTap - lastEndTapTs) < 300) return;
        lastEndTapTs = nowTap;

        isCallActive = false;
        isEnded = true;
        pendingSoftReconnect = false;
        isSoftReconnecting = false;
        hdTurnSeq++;

        clearReconnectTimer();
        clearHandshakeTimer();
        clearSoftRefreshTimer();
        abortStandbyWs();
        stopHealthWatchdog();
        stopSessionDurationTimer(true);
        stopSpeakerWatchdog();
        releaseWakeLock();
        stopHdRecording(false);
        stopHdPlayback();
        setSoftReconnectBadge(false);
        stopAiPlayback(false);
        setConnectionDot('disconnected');
        setReconnectVisible(false);
        turnOffCamera();

        disconnectMicNodesOnly();
        if (micStream) {{
          try {{ micStream.getTracks().forEach(function(t) {{ t.stop(); }}); }} catch (e) {{}}
          micStream = null;
        }}
        playbackGain = null;
        playbackCompressor = null;
        if (sharedAudioCtx) {{ try {{ sharedAudioCtx.close(); }} catch (e) {{}} sharedAudioCtx = null; }}
        if (ws) {{
          try {{
            ws.onopen = null;
            ws.onmessage = null;
            ws.onerror = null;
            ws.onclose = null;
            ws.close(1000, 'User ended call');
          }} catch (e) {{}}
          ws = null;
        }}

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
          settingsDrawer.classList.toggle('open');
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
      if (btnSendNow) {{
        btnSendNow.addEventListener('click', function() {{
          unlockMobileAudioGestureSync();
          sendAudioStreamEndNow(true);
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
            sessionResumptionHandle = null;
            connectLiveSession();
          }}
        }});
      }}
      if (depthPill) {{
        depthPill.addEventListener('click', function() {{
          const curV = depthSelect ? depthSelect.value : 'fast';
          const nextV = (curV === 'deep') ? 'fast' : 'deep';
          syncDepthUI(nextV);
          if (callEngineMode === 'ws' && isCallActive && !isEnded) {{
            sessionResumptionHandle = null;
            connectLiveSession();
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
        submitHdAudioBlob(null, '', txt);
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

      // Boot cleanly into ⚡ Live ផ្ទាល់ (Real-Time WebSocket) v8.0 CleanAudio by default
      try {{ localStorage.removeItem('gemini_live_engine_mode'); }} catch (e) {{}}
      syncDepthUI((depthSelect && depthSelect.value) || 'fast');
      switchEngineMode('ws', true);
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

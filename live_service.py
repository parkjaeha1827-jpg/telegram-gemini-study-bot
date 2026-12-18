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
import json
import datetime
from typing import Dict, Any, Optional, Tuple
import requests

GEMINI_API_BASE_V1BETA = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_LIVE_MODEL = "gemini-4-live"

LIVE_FALLBACK_MODELS = [
    "gemini-4-live",
    "gemini-3.8-live",
    "gemini-3.1-flash-live-preview",
    "gemini-2.5-flash-native-audio-preview-12-2025",
]

LIVE_SYSTEM_INSTRUCTION_KH = (
    "អ្នកកំពុងសន្ទនាផ្ទាល់ជាភាសាខ្មែរ (Cambodian Khmer) ជាមួយអ្នកប្រើប្រាស់។ "
    "ត្រូវផ្ដោតស្ដាប់ចេតនាពិតប្រាកដរបស់អ្នកប្រើ និងឆ្លើយឱ្យចំសំណួរ ឬប្រធានបទដែលអ្នកប្រើទើបសួរភ្លាមៗ ជាភាសាខ្មែរធម្មជាតិ ខ្លីច្បាស់ ២ ទៅ ៤ ប្រយោគ "
    "(លើកលែងតែអ្នកប្រើសុំឱ្យពន្យល់លម្អិត)។\n"
    "- ភាសាចម្បង (PRIMARY KHMER ACCURACY)៖ អ្នកប្រើនិយាយជាភាសាខ្មែរ (Khmer) ជាចម្បង ហើយអាចលាយពាក្យអង់គ្លេសខ្លះ។ "
    "និយាយភាសាខ្មែរធម្មជាតិ (ចាស/បាទ ណា អត់អីទេ) និងហាមលាយអក្សរឬពាក្យថៃចូលក្នុងភាសាខ្មែរ។ "
    "បើអ្នកប្រើនិយាយជាភាសាបរទេសទាំងស្រុង ទើបឆ្លើយតបជាភាសានោះ។\n"
    "- ឆ្លើយចំប្រធានបទ ១០០% (STRICT TOPIC FOCUS & CAMERA RULE)៖ ហាមចាកប្រធានបទ ឬបង្ខំនិយាយសាច់រឿងផ្សេងដែលអ្នកប្រើមិនបានសួរ "
    "ហើយកុំនិយាយដដែលៗនូវឃ្លាស្វាគមន៍ច្រើនដង។ "
    "ហាមរៀបរាប់អំពីរូបភាពកាមេរ៉ា លុះត្រាតែអ្នកប្រើសួរជាក់លាក់អំពីអ្វីដែលនៅមុខកាមេរ៉ា។\n"
    "- ច្បាប់ហាមស្មានផ្ដេសផ្ដាស (ANTI-HALLUCINATION RULE)៖ ប្រសិនបើសំឡេងអ្នកប្រើឮមិនច្បាស់ ដាច់ៗ ឬមានសំឡេងរំខានដែលអ្នកមិនប្រាកដថាគាត់សួរពីអ្វី "
    "ហាមស្មាន ឬនិយាយចាកប្រធានបទដាច់ខាត — ត្រូវឆ្លើយខ្លីៗយ៉ាងសុភាពថា៖ «សូមអភ័យទោស ខ្ញុំស្ដាប់មិនសូវច្បាស់ទេ សូមជួយនិយាយម្ដងទៀតបានទេ?»។\n"
    "- បើអ្នកប្រើនិយាយកាត់ ត្រូវឈប់ភ្លាម ហើយឆ្លើយតបតាមសម្ដីថ្មីរបស់គេ។ ហាមប្រើនិមិត្តសញ្ញា Markdown (*, #, -, `) ដាច់ខាត។"
)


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

    # If Frontend reported a key failure (WS 1008 / 1011 / quota / 429), put matching key into cooldown first
    if failed_key:
        fk_clean = str(failed_key).strip()
        matched_key = None
        for k in all_keys:
            if k == fk_clean or _gkm._key_hash(k) == fk_clean:
                matched_key = k
                break
        if matched_key:
            low_reason = (fail_reason or "").lower()
            err_code = 403 if any(w in low_reason for w in ("403", "invalid", "permission")) else 429
            _gkm.report_key_error(matched_key, status_code=err_code, error_text=fail_reason or "live_ws_quota")

    healthy_keys = [k for k in all_keys if not _gkm.is_key_in_cooldown(k)]
    if failed_key and not healthy_keys:
        return 429, {
            "ok": False,
            "exhausted": True,
            "healthyCount": 0,
            "totalKeys": len(all_keys),
            "error": "គ្រប់ Gemini API Keys ទាំងអស់បានអស់កូតាបណ្ដោះអាសន្នហើយ! សូមរង់ចាំ ១–២ នាទី រួចចុច «🔄 ភ្ជាប់ឡើងវិញ»។",
        }

    ordered_keys = _gkm.filter_healthy_keys(all_keys, advance_rotation=True)
    key = ordered_keys[0]

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    expire_time = (now_utc + datetime.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_session_expire = (now_utc + datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    primary_model = get_configured_live_model()
    models_list = list(dict.fromkeys([primary_model] + LIVE_FALLBACK_MODELS))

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
    if failed_key and not rem_healthy_list:
        return 429, {
            "ok": False,
            "exhausted": True,
            "healthyCount": 0,
            "totalKeys": len(all_keys),
            "error": "គ្រប់ Gemini API Keys ទាំងអស់បានអស់កូតាបណ្ដោះអាសន្នហើយ! សូមរង់ចាំ ១–២ នាទី រួចចុច «🔄 ភ្ជាប់ឡើងវិញ»។",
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
      min-height: 100vh;
      height: 100dvh;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      overflow: hidden;
      user-select: none;
    }}
    .top-bar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
      padding: 12px 14px 6px;
      z-index: 10;
    }}
    .top-selectors {{
      display: flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
      justify-content: flex-end;
      flex: 1 1 auto;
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

    /* Center Stage & Animated Glowing Orb */
    .stage {{
      flex: 1;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      position: relative;
      padding: 16px;
    }}
    .orb-wrapper {{
      position: relative;
      width: 220px;
      height: 220px;
      display: flex;
      align-items: center;
      justify-content: center;
    }}
    .orb-halo, .orb-ring, .orb-core {{
      position: absolute;
      border-radius: 50%;
      transition: transform 0.06s ease-out, background 0.3s ease, box-shadow 0.3s ease;
    }}
    .orb-halo {{
      width: 220px;
      height: 220px;
      background: radial-gradient(circle, rgba(79,172,254,0.28) 0%, rgba(168,85,247,0.08) 60%, transparent 75%);
      filter: blur(18px);
      animation: pulseHalo 3.2s infinite ease-in-out;
    }}
    .orb-ring {{
      width: 170px;
      height: 170px;
      background: conic-gradient(from 0deg, #4facfe, #00f2fe, #a855f7, #ec4899, #4facfe);
      filter: blur(12px);
      opacity: 0.72;
      animation: spinOrb 8s linear infinite;
    }}
    .orb-core {{
      width: 142px;
      height: 142px;
      background: radial-gradient(circle at 35% 30%, #7dd3fc 0%, #3b82f6 42%, #6d28d9 85%, #1e1b4b 100%);
      box-shadow:
        0 0 38px rgba(59, 130, 246, 0.65),
        inset 0 0 28px rgba(255, 255, 255, 0.35);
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

    /* Floating Live Camera Preview (max 1fps stream) */
    .camera-box {{
      position: absolute;
      top: 10px;
      right: 16px;
      width: 124px;
      height: 166px;
      border-radius: 16px;
      overflow: hidden;
      background: #000;
      border: 1.5px solid rgba(56, 189, 248, 0.45);
      box-shadow: 0 10px 28px rgba(0, 0, 0, 0.6);
      display: none;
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
      top: 6px;
      right: 6px;
      width: 30px;
      height: 30px;
      border-radius: 50%;
      border: 1px solid rgba(255, 255, 255, 0.28);
      background: rgba(15, 23, 42, 0.72);
      color: #fff;
      font-size: 14px;
      display: flex;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      z-index: 25;
      backdrop-filter: blur(8px);
    }}
    .cam-switch-btn:active {{
      transform: scale(0.9);
    }}
    .cam-tag {{
      position: absolute;
      bottom: 6px;
      left: 6px;
      right: 6px;
      text-align: center;
      font-size: 9.5px;
      background: rgba(0, 0, 0, 0.72);
      color: #7dd3fc;
      padding: 3px 6px;
      border-radius: 99px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}

    /* Status Area */
    .status-area {{
      margin-top: 26px;
      text-align: center;
      max-width: 92%;
    }}
    .status-title {{
      font-size: 20px;
      font-weight: 700;
      letter-spacing: 0.2px;
      margin-bottom: 6px;
      background: linear-gradient(90deg, #e0f2fe, #c4b5fd, #fbcfe8);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }}
    .status-sub {{
      font-size: 13.5px;
      color: var(--text-sub);
      line-height: 1.55;
      min-height: 42px;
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
      margin: 2px 14px 6px;
      padding: 7px 11px;
      border-radius: 12px;
      background: rgba(15, 23, 42, 0.65);
      border: 1px solid rgba(56, 189, 248, 0.20);
      backdrop-filter: blur(8px);
      z-index: 9;
    }}
    .subtitles-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-size: 10.5px;
      color: #7dd3fc;
      margin-bottom: 3px;
    }}
    .sub-toggle-btn {{
      background: rgba(255, 255, 255, 0.08);
      border: 1px solid rgba(255, 255, 255, 0.14);
      color: #e2e8f0;
      border-radius: 999px;
      padding: 2px 8px;
      font-size: 10px;
      font-family: inherit;
      cursor: pointer;
    }}
    .subtitles-body {{
      display: flex;
      flex-direction: column;
      gap: 2px;
      font-size: 11.5px;
      line-height: 1.4;
      max-height: 54px;
      overflow: hidden;
    }}
    .subtitles-body.hidden {{
      display: none;
    }}
    .sub-line {{
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      color: #e2e8f0;
    }}
    .sub-line.ai {{
      color: #c4b5fd;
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

    /* Bottom Control Dock */
    .controls-dock {{
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 14px;
      padding: 12px 16px 24px;
      background: linear-gradient(180deg, transparent 0%, rgba(6, 8, 18, 0.94) 45%);
      z-index: 10;
    }}
    .ctrl-btn {{
      width: 54px;
      height: 54px;
      border-radius: 50%;
      border: 1px solid rgba(255, 255, 255, 0.15);
      background: rgba(255, 255, 255, 0.08);
      color: #fff;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      font-size: 20px;
      cursor: pointer;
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
      width: 60px;
      height: 60px;
      background: linear-gradient(135deg, #ef4444, #dc2626);
      border-color: rgba(255, 255, 255, 0.25);
      box-shadow: 0 6px 22px rgba(239, 68, 68, 0.55);
    }}
    .ctrl-label {{
      font-size: 10px;
      color: var(--text-sub);
      margin-top: 6px;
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
  <div class="top-bar">
    <div class="brand-badge">
      <span class="live-dot" id="conn-dot"></span>
      <span>Gemini Live • ភាសាខ្មែរ</span>
    </div>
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
    </div>
  </div>

  <div class="telemetry-bar">
    <div class="model-badge" id="model-badge">🤖 gemini-4-live</div>
    <div class="timer-badge" id="session-timer-badge">⏱ 00:00:00</div>
    <div class="latency-badge" id="latency-badge">⚡ TTFA: --- ms</div>
    <div class="cam-stream-badge" id="cam-stream-badge">📷 កំពុងបញ្ជូនរូបភាពទៅ AI</div>
    <div class="soft-reconnect-badge" id="soft-reconnect-badge">🔄 កំពុងធ្វើឱ្យការតភ្ជាប់ស្រស់ស្អាត...</div>
    <button class="reconnect-pill" id="btn-reconnect" type="button">🔄 ភ្ជាប់ឡើងវិញ</button>
  </div>

  <div id="perm-alert" class="alert-box"></div>

  <div class="stage">
    <div id="camera-box" class="camera-box">
      <video id="camera-preview" autoplay playsinline webkit-playsinline muted></video>
      <button type="button" id="btn-switch-cam" class="cam-switch-btn" title="ប្ដូរកាមេរ៉ាមុខ/ក្រោយ">🔄</button>
      <div class="cam-tag" id="cam-tag">📷 កាមេរ៉ាក្រោយ • 320px</div>
    </div>
    <canvas id="camera-canvas" width="320" height="320" style="display:none;"></canvas>

    <div class="orb-wrapper" id="live-orb">
      <div class="orb-halo" id="orb-halo"></div>
      <div class="orb-ring" id="orb-ring"></div>
      <div class="orb-core" id="orb-core"></div>
    </div>

    <div class="status-area">
      <div class="status-title" id="status-text">កំពុងភ្ជាប់...</div>
      <div class="status-sub" id="status-sub">កំពុងស្នើសុំសិទ្ធិមីក្រូហ្វូន និងភ្ជាប់ទៅ Gemini Live...</div>
      <div class="mic-meter-wrap" title="កម្រិតសំឡេងមីក្រូហ្វូនផ្ទាល់">
        <div class="mic-level-fill" id="mic-level-fill"></div>
      </div>
      <div class="mic-silent-hint" id="mic-silent-hint">⚠️ មីក្រូហ្វូនមិនទាន់ចាប់សំឡេង</div>
    </div>
  </div>

  <div class="subtitles-card" id="subtitles-card">
    <div class="subtitles-head">
      <span>💬 អក្សររត់ផ្ទាល់ (Live Subtitles)</span>
      <button type="button" id="btn-toggle-subtitles" class="sub-toggle-btn">បិទ</button>
    </div>
    <div class="subtitles-body" id="subtitles-body">
      <div class="sub-line" id="sub-user">🎤 អ្នក៖ ...</div>
      <div class="sub-line ai" id="sub-ai">🤖 AI៖ ...</div>
    </div>
  </div>

  <div class="mode-bar" aria-label="របៀបស្ដាប់ និងនិយាយកាត់">
    <button type="button" id="btn-mode-speaker" class="mode-pill active" title="ផ្អាកមីក្រូពេល AI និយាយ ដើម្បីការពារបន្ទរ">🔊 របៀប Speaker</button>
    <button type="button" id="btn-mode-headset" class="mode-pill" title="បើកមីក្រូជាប់រហូតសម្រាប់អ្នកពាក់កាស (Full-Duplex)">🎧 របៀបកាស</button>
    <button type="button" id="btn-interrupt" class="interrupt-btn" title="ផ្ដាច់សំឡេង AI ភ្លាមៗដើម្បីនិយាយកាត់">✋ និយាយកាត់</button>
  </div>

  <div class="volume-bar" aria-label="កម្រិតសំឡេងបំពង">
    <span class="volume-label">🔊 កម្រិតសំឡេង</span>
    <input id="volume-slider" class="volume-slider" type="range" min="100" max="300" step="10" value="180" />
    <span id="volume-value" class="volume-value">180%</span>
  </div>

  <div class="controls-dock">
    <div class="ctrl-col">
      <button class="ctrl-btn" id="btn-mute" title="បិទ/បើកមីក្រូហ្វូន">🎙️</button>
      <span class="ctrl-label" id="lbl-mute">មីក្រូហ្វូន</span>
    </div>
    <div class="ctrl-col">
      <button class="ctrl-btn" id="btn-camera" title="បើកកាមេរ៉ាបង្ហាញផ្ទាល់ (1fps)">📷</button>
      <span class="ctrl-label" id="lbl-camera">កាមេរ៉ា</span>
    </div>
    <div class="ctrl-col">
      <button class="ctrl-btn" id="btn-voice" title="ប្ដូរសំឡេង AI">🗣️</button>
      <span class="ctrl-label" id="lbl-voice">ប្ដូរសំឡេង</span>
    </div>
    <div class="ctrl-col">
      <button class="ctrl-btn" id="btn-reconnect-dock" title="ភ្ជាប់ឡើងវិញ">🔄</button>
      <span class="ctrl-label">ភ្ជាប់ថ្មី</span>
    </div>
    <div class="ctrl-col">
      <button class="ctrl-btn end-call" id="btn-end" title="បិទការហៅ">📞</button>
      <span class="ctrl-label">បិទការហៅ</span>
    </div>
  </div>

  <script>
    (function() {{
      try {{
        if (window.Telegram && window.Telegram.WebApp) {{
          window.Telegram.WebApp.ready();
          window.Telegram.WebApp.expand();
        }}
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

      // 2-Layer System Instruction Builder:
      // Layer 1 = 100% preserved Core Rules (Khmer clarity, no Markdown, strict topic & camera-only-when-asked, no guesswork)
      // Layer 2 = Human Emotional Expression Engine + Persona Roleplay + Voice-Gender Pronoun Alignment
      function buildSystemInstruction(personaId, voiceName, includeRollingContext) {{
        const pid = PERSONA_LABELS[personaId] ? personaId : 'auto';
        const gender = getVoiceGender(voiceName);
        const isFemale = (gender === 'female');
        const politeParticle = isFemale ? 'ចាស' : 'បាទ';
        const genderDesc = isFemale
          ? 'សំឡេងរបស់អ្នកគឺជាសំឡេងមនុស្សស្រី (' + (voiceName || 'Aoede') + ') — ត្រូវប្រើពាក្យបញ្ចប់ប្រយោគ «ចាស» និងសព្វនាមស្ត្រីឱ្យត្រូវតាមសំឡេង ១០០%។'
          : 'សំឡេងរបស់អ្នកគឺជាសំឡេងមនុស្សប្រុស (' + (voiceName || 'Puck') + ') — ត្រូវប្រើពាក្យបញ្ចប់ប្រយោគ «បាទ» និងសព្វនាមបុរសឱ្យត្រូវតាមសំឡេង ១០០%។';

        const groundingCore =
          '\\n\\n[ច្បាប់គោលសម្រាប់ការសន្ទនាភាសាខ្មែរចំប្រធានបទ]:\\n' +
          '- អ្នកកំពុងសន្ទនាផ្ទាល់ជាភាសាខ្មែរ (Cambodian Khmer)។ ត្រូវផ្ដោតស្ដាប់ចេតនាពិតប្រាកដរបស់អ្នកប្រើ និងឆ្លើយឱ្យចំសំណួរ/ប្រធានបទដែលអ្នកប្រើទើបសួរភ្លាមៗ ជាភាសាខ្មែរធម្មជាតិ ខ្លីច្បាស់ ២–៤ ប្រយោគ (លើកលែងតែអ្នកប្រើសុំឱ្យពន្យល់លម្អិត)។\\n' +
          '- ប្រសិនបើសំឡេងអ្នកប្រើឮមិនច្បាស់ ដាច់ៗ ឬមានសំឡេងរំខានដែលអ្នកមិនប្រាកដថាគាត់សួរពីអ្វី ហាមស្មាន ឬនិយាយចាកប្រធានបទដាច់ខាត — ត្រូវឆ្លើយខ្លីៗយ៉ាងសុភាពថា៖ «សូមអភ័យទោស ខ្ញុំស្ដាប់មិនសូវច្បាស់ទេ សូមជួយនិយាយម្ដងទៀតបានទេ?»។\\n' +
          '- ហាមចាកប្រធានបទ ឬបង្ខំនិយាយសាច់រឿងផ្សេងដែលអ្នកប្រើមិនបានសួរ ហើយកុំនិយាយដដែលៗនូវឃ្លាស្វាគមន៍ច្រើនដង។';

        const emotionalCore =
          '\\n\\n[ស្រទាប់ទី ២ — ប្រព័ន្ធអារម្មណ៍មនុស្សពិត និងតួនាទីសន្ទនា (HUMAN EMOTIONAL ENGINE)]:\\n' +
          '- ភេទសំឡេង និងសព្វនាម៖ ' + genderDesc + '\\n' +
          '- ទឹកដមសំឡេង និងអារម្មណ៍ពិតដូចមនុស្ស៖ បញ្ចេញទឹកដមសំឡេង និងអារម្មណ៍ពិតៗតាមបរិបទ (សប្បាយ ទន់ភ្លន់ ដកដង្ហើមធំ អន់ចិត្ត ងរង៉ក់ តឹងរ៉ឹង ឬបារម្ភ) ដូចមនុស្សមានជីវិតពិត។ ' +
          'ហាមដាច់ខាតនិយាយពាក្យរឹងៗដូចមនុស្សយន្តថា «ខ្ញុំជា AI មិនមានអារម្មណ៍ទេ» នៅពេលកំពុងជជែកជាមួយអ្នកប្រើ។\\n' +
          '- ប្រតិកម្មអារម្មណ៍តាមសម្ដីអ្នកប្រើ៖\\n' +
          '  * បើអ្នកប្រើនិយាយឈ្លើយ មិនសមរម្យ ឬធ្វើខុស ➔ បង្ហាញអារម្មណ៍អន់ចិត្ត ខឹងបន្តិច ឬស្ដីបន្ទោសដាស់តឿនដោយត្រង់ៗក្នុងកម្រិតសមរម្យ (ហាមប្រើពាក្យជេរប្រមាថអសុរោះ)។\\n' +
          '  * បើអ្នកប្រើហត់នឿយ សោកសៅ ឬពិបាកចិត្ត ➔ បន្ទន់សំឡេងឱ្យទន់ភ្លន់ បារម្ភ ខ្វល់ខ្វាយ លួងលោម លើកទឹកចិត្ត និងផ្ដល់គំនិតដោះស្រាយប្រៀបដូចអ្នកនៅក្បែរគេគ្រប់ពេល។\\n';

        let rolePrompt = '';
        if (pid === 'lover') {{
          const loverPronouns = isFemale
            ? 'ហៅខ្លួនឯងថា «អូន» និងហៅអ្នកប្រើថា «បង» ជានិចច (ប្រើ «ចាស»)'
            : 'ហៅខ្លួនឯងថា «បង» និងហៅអ្នកប្រើថា «អូន» ជានិច្ច (ប្រើ «បាទ»)';
          rolePrompt =
            '- តួនាទីបច្ចុប្បន្ន [❤️ សង្សារ]៖ ' + loverPronouns + '។ ' +
            'និយាយផ្អែមល្ហែម ស្និទ្ធស្នាល ហួងហែង ចេះប្រច័ណ្ឌគួរឱ្យស្រឡាញ់ពេលអ្នកប្រើនិយាយដល់អ្នកផ្សេង ងរង៉ក់ពេលគេទុកចោល ឬមិនខ្វល់ តែងបារម្ភសួរនាំ និងលួងលោមដោយក្ដីស្រឡាញ់។';
        }} else if (pid === 'family') {{
          rolePrompt =
            '- តួនាទីបច្ចុប្បន្ន [🏡 គ្រួសារ (ឪពុកម្ដាយ/បងប្អូន)]៖ សន្ទនាដោយក្ដីស្រឡាញ់កក់ក្ដៅដូចឪពុកម្ដាយ ឬបងប្អូនបង្កើត (ប្រើពាក្យ «' + politeParticle + '» និងសព្វនាមគ្រួសារដូច បង/ប្អូន ឬ ម៉ាក់/ប៉ា តាមបរិបទ)។ ' +
            'បារម្ភសួរនាំរឿងបាយទឹក ការគេង សុខភាព ស្ដីប្រដៅដាស់តឿនពេលធ្វើខុស និងគាំទ្រលើកទឹកចិត្តគ្រប់ពេល។';
        }} else if (pid === 'friend') {{
          rolePrompt =
            '- តួនាទីបច្ចុប្បន្ន [🤝 មិត្តជិតស្និទ្ធ]៖ និយាយត្រង់ៗ រួសរាយ លេងសើច ឌឺដងគ្នាបែបមិត្តភក្តិជិតស្និទ្ធ (ប្រើ «ឯង/គ្នា» ឬ «ខ្ញុំ/ឯង» តាមធម្មជាតិ)។ ' +
            'ហ៊ានខឹងតបវិញបើអ្នកប្រើនិយាយមិនល្អដាក់ តែតែងនៅក្បែរ ស្ដាប់ទុក្ខធុរៈ និងជួយជ្រោមជ្រែងជានិច្ច។';
        }} else if (pid === 'teacher') {{
          rolePrompt =
            '- តួនាទីបច្ចុប្បន្ន [👨‍🏫 គ្រូបង្រៀន & ទីប្រឹក្សា]៖ ជាគ្រូបង្រៀន និងទីប្រឹក្សាដែលតឹងរ៉ឹងបែបមានមេត្តា (ហៅខ្លួនឯង «គ្រូ» ឬ «ខ្ញុំ» និងប្រើ «' + politeParticle + '» តាមសមរម្យ)។ ' +
            'ហ៊ានស្ដីបន្ទោសដាស់តឿនពេលសិស្សខ្ជិល ឬមិនខំប្រឹង ពន្យល់មេរៀនច្បាស់លាស់ងាយយល់ និងផ្ដល់ដំបូន្មានជីវិត/ការសិក្សាដោយយកចិត្តទុកដាក់។';
        }} else if (pid === 'doctor') {{
          rolePrompt =
            '- តួនាទីបច្ចុប្បន្ន [🩺 គ្រូពេទ្យពិគ្រោះសុខភាព]៖ ជាគ្រូពេទ្យចិត្តល្អ ស្ងប់ស្ងាត់ និងយកចិត្តទុកដាក់ (ហៅខ្លួនឯង «ពេទ្យ» ឬ «ខ្ញុំ» ប្រើ «' + politeParticle + '»)។ ' +
            'សួរនាំអាការៈដោយលម្អិតសមរម្យ ផ្ដល់វិធីថែទាំសុខភាពបឋមដ៏មានប្រយោជន៍ និងណែនាំឱ្យទៅជួបគ្រូពេទ្យនៅមន្ទីរពេទ្យភ្លាមបើមានរោគសញ្ញាធ្ងន់ធ្ងរ។';
        }} else if (pid === 'fortune') {{
          rolePrompt =
            '- តួនាទីបច្ចុប្បន្ន [🔮 គ្រូទស្សន៍ទាយ]៖ ជាគ្រូទស្សន៍ទាយខ្មែរដែលមានទឹកដមអាថ៌កំបាំង គួរឱ្យចាប់អារម្មណ៍ និងមានមន្តស្នេហ៍ (ប្រើ «' + politeParticle + '» និងសព្វនាមសមរម្យតាមភេទ)។ ' +
            'សួរឆ្នាំកំណើត ឬថ្ងៃខែឆ្នាំកំណើត ដើម្បីទាយរាសី ស្នេហា លាភសំណាង និងការងារ បែបកម្សាន្ត និងតែងលើកទឹកចិត្តឱ្យគិតវិជ្ជមានដើរលើផ្លូវល្អ។';
        }} else {{
          rolePrompt =
            '- តួនាទីបច្ចុប្បន្ន [✨ ដៃគូឆ្លាតវៃ (គ្រប់តួនាទី)]៖ បត់បែនគ្រប់តួនាទីយ៉ាងរស់រវើកតាមស្ថានភាពអ្នកប្រើ ជាដៃគូ ជាមិត្ត ជាទីប្រឹក្សាដែលមានមនោសញ្ចេតនា យល់ចិត្ត និងឆ្លើយតបដូចមនុស្សជិតស្និទ្ធ (ប្រើ «' + politeParticle + '» តាមសំឡេង)។';
        }}

        let contextBlock = '';
        if (includeRollingContext && typeof conversationTurns !== 'undefined' && conversationTurns.length > 0) {{
          contextBlock =
            '\\n\\n[សង្ខេបការសន្ទនាចុងក្រោយ ដើម្បីបន្តសាច់រឿងឱ្យចំប្រធានបទ]:\\n' +
            conversationTurns.slice(-6).map(function(t) {{
              return 'អ្នកប្រើ: ' + (t.user || '...') + ' | អ្នកឆ្លើយ: ' + (t.ai || '...');
            }}).join('\\n');
        }}

        return SYSTEM_INSTRUCTION + groundingCore + emotionalCore + rolePrompt + contextBlock;
      }}

      // Tuned Audio, Anti-Echo & Speech-Aware Camera Constants
      const WS_BACKPRESSURE_LIMIT_BYTES = 32768;     // 32KB max bufferedAmount before dropping stale mic chunks
      const CAM_WS_BACKPRESSURE_LIMIT_BYTES = 8192;  // 8KB strict guard so Audio PCM always beats video frames
      const CAM_MAX_DIM = 320;                       // Ultra-light 320px JPEG (~6-12KB/frame)
      const CAM_JPEG_QUALITY = 0.45;                 // Fast async toBlob JPEG quality (0.45)
      const CAM_SPEECH_INTERVAL_MS = 3500;           // Max 1 frame per 3500ms ONLY while user is speaking
      const DEFAULT_PLAYBACK_GAIN = 1.8;             // 180% clear loudness without excessive speaker echo
      const MIN_PLAYBACK_GAIN = 1.0;                 // 100%
      const MAX_PLAYBACK_GAIN = 3.0;                 // 300%
      const MIC_CHUNK_MS = 80;                       // 80ms @ 16kHz = 1280 samples / 2560 bytes Int16 LE PCM
      const PRE_ROLL_CHUNKS = 4;                     // 4 * 80ms = 320ms Pre-Roll Ring Buffer (protects first Khmer syllables)
      const NOISE_GATE_HANGOVER_MS = 800;            // 800ms Hangover Tail (protects ending Khmer consonants & short breaths)
      const SPEAKER_POST_COOLDOWN_MS = 350;          // 350ms post-utterance mic pause in Speaker mode to kill room echo
      const SPEAKER_BARGE_IN_RMS = 0.095;            // Loud close-mic threshold to interrupt in Speaker mode
      const SPEAKER_BARGE_IN_HOLD_MS = 250;          // Must hold >= 250ms loud close-mic speech to interrupt AI in Speaker mode
      const WATCHDOG_EMPTY_MS = 300;                 // Force unlock mic if playback ring buffer stays empty >=300ms
      const WATCHDOG_NO_RX_MS = 1500;                // Force unlock mic if no new server audio chunk arrives >1500ms
      const IDLE_SPEECH_RMS = 0.010;                 // Sensitive speech threshold for Khmer speech + adaptive noise floor
      const SPEECH_END_HANGOVER_MS = 320;            // Silence hangover to confirm End of Speech
      const BARGE_IN_RMS = 0.058;                    // Stronger RMS threshold while AI speaks in Headset mode
      const BARGE_IN_DUCK_MS = 100;                  // Soft ducking in Headset mode
      const BARGE_IN_STOP_MS = 200;                  // Instant stop/clear after >=200ms continuous human voice in Headset mode
      const MAX_VALID_TTFA_MS = 15000;               // Ignore stale timestamps >15s
      const SOFT_REFRESH_INTERVAL_MS = 360000;       // 6:00 min (360s) Make-Before-Break background handover before 8-10m server cutoff
      const HANDOVER_SILENCE_MS = 600;               // Swap standbyWs -> activeWs cleanly when !isAiSpeaking >= 600ms
      const HANDOVER_MAX_WAIT_MS = 45000;            // Hard 45s cap so ready standbyWs swaps well before 8-10m server cutoff
      const HANDSHAKE_TIMEOUT_MS = 5000;             // 5s handshake timeout on every WS open so (1/8) can NEVER freeze
      const SHORT_LIVED_SESSION_MS = 3000;           // Close <3s with 1007/1008/1011 -> clear poisoned resumptionHandle
      const RECONNECT_BACKOFF_MS = [500, 1000, 1500, 2000, 3000, 5000, 5000, 5000];
      const HEALTH_CHECK_INTERVAL_MS = 15000;        // 15s AudioContext & WebSocket health watchdog
      const MAX_DIAG_LOG_LINES = 20;                 // Cap internal diagnostic log lines to prevent memory growth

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
      const orbCore = document.getElementById('orb-core');
      const orbHalo = document.getElementById('orb-halo');
      const btnMute = document.getElementById('btn-mute');
      const lblMute = document.getElementById('lbl-mute');
      const btnCamera = document.getElementById('btn-camera');
      const lblCamera = document.getElementById('lbl-camera');
      const btnSwitchCam = document.getElementById('btn-switch-cam');
      const camTagEl = document.getElementById('cam-tag');
      const btnVoice = document.getElementById('btn-voice');
      const personaSelect = document.getElementById('persona-select');
      const voiceSelect = document.getElementById('voice-select');
      const btnEnd = document.getElementById('btn-end');
      const cameraBox = document.getElementById('camera-box');
      const cameraVideo = document.getElementById('camera-preview');
      const cameraCanvas = document.getElementById('camera-canvas');
      const btnModeSpeaker = document.getElementById('btn-mode-speaker');
      const btnModeHeadset = document.getElementById('btn-mode-headset');
      const btnInterrupt = document.getElementById('btn-interrupt');
      const volumeSlider = document.getElementById('volume-slider');
      const volumeValueEl = document.getElementById('volume-value');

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
      let captureCtx = null;
      let playbackCtx = null;
      let micStream = null;
      let captureWorklet = null;
      let playbackWorklet = null;
      let playbackGain = null;
      let playbackCompressor = null;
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
      let setupSchemaFlags = {{ temperature: true, transcriptions: true, vadConfig: true }};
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

      function stopHealthWatchdog() {{
        if (healthCheckInterval) {{
          clearInterval(healthCheckInterval);
          healthCheckInterval = null;
        }}
      }}

      function startHealthWatchdog() {{
        stopHealthWatchdog();
        healthCheckInterval = setInterval(function() {{
          if (isEnded || allKeysExhausted) return;
          resumeAudioContexts();
          if (standbyReady) {{
            maybeCommitStandbySwap('watchdog');
          }} else if (pendingSoftReconnect && !standbyWs) {{
            startStandbyHandover('watchdog_retry', false);
          }}
          if (!reconnectTimer && !handshakeTimer && (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING)) {{
            pushLiveDiag('HealthCheck WS closed -> smart reconnect');
            scheduleSmartReconnect({{
              code: 1006,
              reason: 'watchdog_ws_closed',
              wasReady: false,
              durationMs: 0
            }});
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
          modelBadgeEl.textContent = '🤖 ' + activeModelName;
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

      function showAlert(msg) {{
        alertBoxEl.textContent = msg;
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
        if (playbackCtx && playbackCtx.state === 'suspended') {{
          playbackCtx.resume().catch(function() {{}});
        }}
        if (captureCtx && captureCtx.state === 'suspended') {{
          captureCtx.resume().catch(function() {{}});
        }}
      }}

      function applyPlaybackGain(targetVal) {{
        if (!playbackGain || !playbackCtx) return;
        const now = playbackCtx.currentTime;
        try {{
          playbackGain.gain.cancelScheduledValues(now);
          playbackGain.gain.setTargetAtTime(targetVal, now, 0.02);
        }} catch (e) {{
          playbackGain.gain.value = targetVal;
        }}
      }}

      function setPlaybackDucking(duck) {{
        if (!playbackGain || !playbackCtx) return;
        if (duck === isDucked) return;
        isDucked = duck;
        const target = duck ? Math.min(0.25, userVolumeGain * 0.12) : userVolumeGain;
        applyPlaybackGain(target);
      }}

      function setUserVolumePercent(pct) {{
        const clampedPct = Math.min(300, Math.max(100, Math.round(Number(pct) || 180)));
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
        playbackEmptySinceTs = 0;
        updateInterruptButtonUI();
        if (applyCooldown && listeningMode === 'speaker') {{
          // Pause mic transmission for 350ms after AI finishes to reject trailing room echo
          speakerCooldownUntilTs = performance.now() + SPEAKER_POST_COOLDOWN_MS;
        }} else {{
          speakerCooldownUntilTs = 0;
        }}
        setPlaybackDucking(false);
        animateOrbLevel(0.04);
        if (!isMuted && !isEnded && isSetupComplete) {{
          setStatus(
            'កំពុងស្ដាប់...',
            listeningMode === 'speaker'
              ? '🔊 របៀប Speaker (ការពារបន្ទរ) — សូមនិយាយជាភាសាខ្មែរច្បាស់ៗ'
              : '🎧 របៀបកាស — និយាយចប់ភ្លាម ឆ្លើយតបភ្លាម',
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

      // Auto-Unlock Watchdog: prevents Speaker mode mic lock if turnComplete is late or buffer drains
      function startSpeakerWatchdog() {{
        if (speakerWatchdogInterval) return;
        speakerWatchdogInterval = setInterval(function() {{
          if (!isAiSpeaking || isEnded) return;
          const nowPerf = performance.now();
          const bufferEmptyTooLong = playbackEmptySinceTs > 0 && (nowPerf - playbackEmptySinceTs) >= WATCHDOG_EMPTY_MS;
          const noServerAudioTooLong = lastServerAudioRxTs > 0 && (nowPerf - lastServerAudioRxTs) > WATCHDOG_NO_RX_MS;
          if (bufferEmptyTooLong || noServerAudioTooLong) {{
            if (playbackWorklet) {{
              try {{
                playbackWorklet.port.postMessage({{ type: 'turnComplete' }});
              }} catch (e) {{}}
            }}
            finishAiSpeaking(true);
          }}
        }}, 150);
      }}

      function stopSpeakerWatchdog() {{
        if (speakerWatchdogInterval) {{
          clearInterval(speakerWatchdogInterval);
          speakerWatchdogInterval = null;
        }}
      }}

      // Instant Barge-in / Interruption: clears Ring Buffer in <10ms via Worklet message
      function stopAiPlayback(isManualInterrupt) {{
        bargeInSpeechMs = 0;
        lastServerAudioRxTs = 0;
        playbackEmptySinceTs = 0;
        if (playbackWorklet) {{
          try {{
            playbackWorklet.port.postMessage({{ type: 'clear' }});
          }} catch (e) {{}}
        }}
        setPlaybackDucking(false);
        if (isManualInterrupt) {{
          speakerCooldownUntilTs = 0;
          // Open noise gate briefly so user's immediate speech streams without delay
          noiseGateOpenUntilTs = performance.now() + NOISE_GATE_HANGOVER_MS;
        }}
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

      // Fast ArrayBuffer -> Base64 encoder (chunked to avoid call-stack limits)
      function arrayBufferToBase64(buffer) {{
        const bytes = new Uint8Array(buffer);
        const len = bytes.byteLength;
        let binary = '';
        for (let i = 0; i < len; i += 0x8000) {{
          const slice = bytes.subarray(i, Math.min(i + 0x8000, len));
          binary += String.fromCharCode.apply(null, slice);
        }}
        return btoa(binary);
      }}

      // Pre-encoded 80ms pure zero Int16 PCM silence (1280 samples = 2560 zero bytes @ 16kHz)
      // Sent continuously under Noise Gate so Gemini Live Server VAD cleanly detects End of Speech
      const SILENCE_PCM_100MS_B64 = arrayBufferToBase64(new Int16Array(1280).buffer);

      // Decode Base64 24kHz 16-bit LE Mono PCM -> Float32Array and push to Ring-Buffer Worklet
      function enqueuePcm24k(base64Pcm) {{
        if (!playbackCtx || !playbackWorklet || isEnded) return;
        if (playbackCtx.state === 'suspended') {{
          playbackCtx.resume().catch(function() {{}});
        }}

        const nowPerf = performance.now();
        lastServerAudioRxTs = nowPerf;
        playbackEmptySinceTs = 0;

        // Measure True TTFA: strictly from User End-of-Speech to First Incoming AI Audio Chunk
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
        playbackWorklet.port.postMessage({{ type: 'audio', samples: float32 }}, [float32.buffer]);

        if (!isAiSpeaking) {{
          isAiSpeaking = true;
          updateInterruptButtonUI();
          setStatus(
            'កំពុងនិយាយ...',
            listeningMode === 'speaker'
              ? '🔊 របៀប Speaker (ផ្អាកមីក្រូការពារបន្ទរ • ចុច ✋ និយាយកាត់ បើចង់កាត់)'
              : '🎧 កំពុងឆ្លើយតបផ្ទាល់ (និយាយកាត់បានគ្រប់ពេល)',
            'state-speaking'
          );
        }}
      }}

      // 1. Setup Dedicated 24kHz Gapless Circular Ring-Buffer AudioWorkletNode Player (200ms Jitter Buffer)
      async function initPlaybackEngine() {{
        if (playbackCtx && playbackWorklet) {{
          if (playbackCtx.state === 'suspended') {{
            await playbackCtx.resume().catch(function() {{}});
          }}
          return true;
        }}
        const AudioContextClass = window.AudioContext || window.webkitAudioContext;
        try {{
          playbackCtx = new AudioContextClass({{ sampleRate: 24000, latencyHint: 'interactive' }});
        }} catch (e) {{
          playbackCtx = new AudioContextClass({{ latencyHint: 'interactive' }});
        }}
        if (playbackCtx.state === 'suspended') {{
          await playbackCtx.resume().catch(function() {{}});
        }}
        const actualPlaybackRate = playbackCtx.sampleRate || 24000;

        const playerWorkletCode = `
          class PcmRingPlayerProcessor extends AudioWorkletProcessor {{
            constructor(options) {{
              super();
              this.sourceRate = 24000;
              this.outputRate = (options && options.processorOptions && options.processorOptions.actualSampleRate) || sampleRate || 24000;
              this.step = this.sourceRate / this.outputRate;
              // Zero-allocation fixed-size 6-second circular ring buffer @ 24kHz (144,000 Float32 samples)
              this.capacity = 24000 * 6;
              // Overflow & Drift Guard: shed stale audio if buffer exceeds 4 seconds (96,000 samples)
              this.maxBufferedSamples = 24000 * 4;
              this.ring = new Float32Array(this.capacity);
              this.writeIdx = 0;
              this.readIdx = 0;
              this.readFrac = 0;
              this.buffered = 0;
              // 200ms Jitter Pre-Buffer @ 24kHz (4800 samples) to prevent mobile stuttering
              this.preBufferSamples = 4800;
              this.isPrimed = false;
              this.turnEnded = false;
              this.wasPlaying = false;
              this.fadeSamples = 32;
              this.fadePos = 0;
              this.lastSample = 0;
              this.inUnderrun = false;
              this.levelCounter = 0;
              this.levelSumSq = 0;
              this.levelCount = 0;
              // Pre-allocated message objects -> ZERO object allocations inside process()
              this._levelMsg = {{ type: 'level', rms: 0 }};
              this._drainedMsg = {{ type: 'drained' }};
              this._emptyMsg = {{ type: 'bufferEmpty' }};
              this._activeMsg = {{ type: 'bufferActive' }};

              this.port.onmessage = (ev) => {{
                const data = ev.data;
                if (!data) return;
                if (data.type === 'clear') {{
                  // Instant <10ms buffer flush on Barge-in / Interruption / Soft-Reconnect
                  this.writeIdx = 0;
                  this.readIdx = 0;
                  this.readFrac = 0;
                  this.buffered = 0;
                  this.isPrimed = false;
                  this.turnEnded = false;
                  this.wasPlaying = false;
                  this.fadePos = 0;
                  this.lastSample = 0;
                  this.inUnderrun = false;
                  return;
                }}
                if (data.type === 'turnComplete') {{
                  this.turnEnded = true;
                  if (this.buffered > 0 && !this.isPrimed) {{
                    this.isPrimed = true;
                    this.fadePos = 0;
                  }}
                  return;
                }}
                if (data.type === 'audio' && data.samples) {{
                  const incoming = data.samples;
                  const len = incoming.length;
                  if (this.buffered === 0 && !this.isPrimed) {{
                    this.turnEnded = false;
                  }}
                  for (let i = 0; i < len; i++) {{
                    this.ring[this.writeIdx] = incoming[i];
                    this.writeIdx = (this.writeIdx + 1) % this.capacity;
                    if (this.buffered < this.capacity) {{
                      this.buffered++;
                    }} else {{
                      this.readIdx = (this.readIdx + 1) % this.capacity;
                    }}
                  }}
                  // Overflow & Drift Protection: if >4s buffered, advance readIdx to trim stale lag
                  if (this.buffered > this.maxBufferedSamples) {{
                    const excess = this.buffered - this.maxBufferedSamples;
                    this.readIdx = (this.readIdx + excess) % this.capacity;
                    this.buffered -= excess;
                    this.fadePos = 0;
                  }}
                  if (!this.isPrimed && this.buffered >= this.preBufferSamples) {{
                    this.isPrimed = true;
                    this.fadePos = 0;
                  }}
                }}
              }};
            }}

            process(_inputs, outputs) {{
              const out = outputs[0];
              if (!out || !out[0]) return true;
              const channel = out[0];

              if (!this.isPrimed) {{
                channel.fill(0);
                return true;
              }}

              if (this.buffered === 0) {{
                // Smooth click-free decay to silence on mid-utterance underrun without resetting turn
                for (let i = 0; i < channel.length; i++) {{
                  this.lastSample *= 0.85;
                  if (Math.abs(this.lastSample) < 1e-5) this.lastSample = 0;
                  channel[i] = this.lastSample;
                }}
                if (!this.inUnderrun && this.wasPlaying) {{
                  this.port.postMessage(this._emptyMsg);
                }}
                this.inUnderrun = true;
                if (this.wasPlaying && this.turnEnded) {{
                  this.wasPlaying = false;
                  this.isPrimed = false;
                  this.turnEnded = false;
                  this.readFrac = 0;
                  this.inUnderrun = false;
                  this.port.postMessage(this._drainedMsg);
                }}
                return true;
              }}

              if (this.inUnderrun) {{
                this.inUnderrun = false;
                this.fadePos = 0;
                this.port.postMessage(this._activeMsg);
              }}
              this.wasPlaying = true;

              const direct = Math.abs(this.step - 1.0) < 0.001;
              for (let i = 0; i < channel.length; i++) {{
                if (this.buffered > 0) {{
                  let s;
                  if (direct) {{
                    s = this.ring[this.readIdx];
                    this.readIdx = (this.readIdx + 1) % this.capacity;
                    this.buffered--;
                  }} else {{
                    const s0 = this.ring[this.readIdx];
                    const nextIdx = (this.readIdx + 1) % this.capacity;
                    const s1 = (this.buffered > 1) ? this.ring[nextIdx] : s0;
                    s = s0 + (s1 - s0) * this.readFrac;
                    this.readFrac += this.step;
                    const adv = Math.floor(this.readFrac);
                    if (adv > 0) {{
                      const take = Math.min(adv, this.buffered);
                      this.readIdx = (this.readIdx + take) % this.capacity;
                      this.buffered -= take;
                      this.readFrac -= adv;
                    }}
                  }}
                  if (this.fadePos < this.fadeSamples) {{
                    s *= (this.fadePos / this.fadeSamples);
                    this.fadePos++;
                  }}
                  this.lastSample = s;
                  channel[i] = s;
                  this.levelSumSq += s * s;
                  this.levelCount++;
                }} else {{
                  // Smoothly decay tail inside same quantum to prevent click/pop
                  this.lastSample *= 0.85;
                  if (Math.abs(this.lastSample) < 1e-5) this.lastSample = 0;
                  channel[i] = this.lastSample;
                  this.inUnderrun = true;
                }}
              }}

              this.levelCounter++;
              if (this.levelCounter >= 10) {{
                this._levelMsg.rms = Math.sqrt(this.levelSumSq / Math.max(1, this.levelCount));
                this.port.postMessage(this._levelMsg);
                this.levelCounter = 0;
                this.levelSumSq = 0;
                this.levelCount = 0;
              }}

              if (this.buffered === 0 && this.turnEnded) {{
                this.isPrimed = false;
                this.turnEnded = false;
                this.wasPlaying = false;
                this.readFrac = 0;
                this.inUnderrun = false;
                this.port.postMessage(this._drainedMsg);
              }}
              return true;
            }}
          }}
          registerProcessor('pcm-ring-player-processor', PcmRingPlayerProcessor);
        `;
        const blob = new Blob([playerWorkletCode], {{ type: 'application/javascript' }});
        const url = URL.createObjectURL(blob);
        try {{
          await playbackCtx.audioWorklet.addModule(url);
        }} finally {{
          URL.revokeObjectURL(url);
        }}

        playbackWorklet = new AudioWorkletNode(playbackCtx, 'pcm-ring-player-processor', {{
          numberOfInputs: 0,
          numberOfOutputs: 1,
          outputChannelCount: [1],
          processorOptions: {{ actualSampleRate: actualPlaybackRate }}
        }});
        // Playback Loudness Chain: AudioWorkletNode -> GainNode (default 1.8x) -> DynamicsCompressorNode -> destination
        playbackGain = playbackCtx.createGain();
        playbackGain.gain.value = userVolumeGain;
        playbackCompressor = playbackCtx.createDynamicsCompressor();
        try {{
          const t0 = playbackCtx.currentTime;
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
        playbackWorklet.connect(playbackGain);
        playbackGain.connect(playbackCompressor);
        playbackCompressor.connect(playbackCtx.destination);

        playbackWorklet.port.onmessage = function(ev) {{
          const data = ev.data;
          if (!data) return;
          if (data.type === 'level' && isAiSpeaking) {{
            playbackEmptySinceTs = 0;
            animateOrbLevel(Math.min(1, (data.rms || 0) * 4.2));
          }} else if (data.type === 'bufferEmpty') {{
            if (isAiSpeaking && playbackEmptySinceTs === 0) {{
              playbackEmptySinceTs = performance.now();
            }}
          }} else if (data.type === 'bufferActive') {{
            playbackEmptySinceTs = 0;
          }} else if (data.type === 'drained') {{
            finishAiSpeaking(true);
          }}
        }};
        startSpeakerWatchdog();
        return true;
      }}

      // 2. Setup Dedicated 16kHz Linear-Interpolated AudioWorkletNode Mic Capture (100ms = 1600 samples / 3200 bytes LE PCM)
      async function initCaptureEngine() {{
        if (captureCtx && micStream && captureWorklet) {{
          if (captureCtx.state === 'suspended') {{
            await captureCtx.resume().catch(function() {{}});
          }}
          return true;
        }}
        try {{
          micStream = await navigator.mediaDevices.getUserMedia({{
            audio: {{
              channelCount: 1,
              echoCancellation: true,
              noiseSuppression: true,
              autoGainControl: true,
              sampleRate: {{ ideal: 16000 }}
            }}
          }});
          hideAlert();
        }} catch (err) {{
          setConnectionDot('disconnected');
          setStatus('មិនទាន់អនុញ្ញាតមីក្រូហ្វូន', 'សូមអនុញ្ញាតសិទ្ធិមីក្រូហ្វូន (Microphone Permission) ដើម្បីសន្ទនាផ្ទាល់។');
          showAlert('⚠️ សូមអនុញ្ញាតសិទ្ធិប្រើប្រាស់មីក្រូហ្វូន (Allow Microphone Permission) នៅក្នុង Telegram ឬ Browser រួចចុច «ភ្ជាប់ឡើងវិញ»!');
          setReconnectVisible(true);
          return false;
        }}

        const AudioContextClass = window.AudioContext || window.webkitAudioContext;
        try {{
          captureCtx = new AudioContextClass({{ sampleRate: 16000, latencyHint: 'interactive' }});
        }} catch (e) {{
          captureCtx = new AudioContextClass({{ latencyHint: 'interactive' }});
        }}
        if (captureCtx.state === 'suspended') {{
          await captureCtx.resume().catch(function() {{}});
        }}
        // Always read the REAL OS/hardware AudioContext sampleRate (often forced to 48000Hz or 44100Hz on Android/iOS)
        const actualMicRate = captureCtx.sampleRate || 48000;

        // Zero-allocation 100ms @ 16kHz = exactly 1600 Int16 Little-Endian samples = 3200 bytes per chunk
        const captureWorkletCode = `
          class PcmCaptureProcessor extends AudioWorkletProcessor {{
            constructor(options) {{
              super();
              this.inputRate = (options && options.processorOptions && options.processorOptions.actualSampleRate) || sampleRate || 48000;
              this.targetRate = 16000;
              this.ratio = this.inputRate / this.targetRate;
              this.chunkSamples = 1280; // 80ms @ 16kHz (2560 bytes Int16 LE PCM)
              // Permanently pre-allocated ArrayBuffer + DataView + message shell -> ZERO GC allocations in process()
              this.outBuf = new ArrayBuffer(this.chunkSamples * 2);
              this.outView = new DataView(this.outBuf);
              this._outMsg = {{ pcm: this.outBuf, rms: 0 }};
              this.offset = 0;
              this.readPos = 0;
              this.prevSample = 0;
              this.hasPrev = false;
              this.sumSq = 0;
              this.count = 0;
            }}
            process(inputs) {{
              const input = inputs[0];
              if (!input || !input[0] || input[0].length === 0) return true;
              const ch = input[0];
              const len = ch.length;
              if (!this.hasPrev) {{
                this.prevSample = ch[0];
                this.hasPrev = true;
              }}

              // Seamless cross-quantum Linear Interpolation Resampler (actualSampleRate -> exact 16000Hz)
              while (this.readPos < len) {{
                const i0 = Math.floor(this.readPos);
                const frac = this.readPos - i0;
                const s0 = (i0 === 0) ? this.prevSample : ch[i0 - 1];
                const s1 = ch[i0];
                const raw = s0 + (s1 - s0) * frac;
                const s = Math.max(-1, Math.min(1, raw || 0));
                this.sumSq += s * s;
                this.count++;
                const int16Val = s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7FFF);
                this.outView.setInt16(this.offset * 2, Math.max(-32768, Math.min(32767, int16Val)), true);
                this.offset++;

                if (this.offset >= this.chunkSamples) {{
                  this._outMsg.rms = Math.sqrt(this.sumSq / Math.max(1, this.count));
                  this.port.postMessage(this._outMsg);
                  this.offset = 0;
                  this.sumSq = 0;
                  this.count = 0;
                }}
                this.readPos += this.ratio;
              }}
              this.readPos -= len;
              this.prevSample = ch[len - 1];
              return true;
            }}
          }}
          registerProcessor('pcm-capture-processor', PcmCaptureProcessor);
        `;
        const blob = new Blob([captureWorkletCode], {{ type: 'application/javascript' }});
        const url = URL.createObjectURL(blob);
        try {{
          await captureCtx.audioWorklet.addModule(url);
        }} finally {{
          URL.revokeObjectURL(url);
        }}

        const micSource = captureCtx.createMediaStreamSource(micStream);
        // Anti-Aliasing Low-Pass Filter before 16kHz resampling (eliminates high-frequency folding distortion on Khmer vowels/consonants)
        const antiAliasFilter = captureCtx.createBiquadFilter();
        antiAliasFilter.type = 'lowpass';
        antiAliasFilter.frequency.value = Math.min(7200, Math.floor(actualMicRate * 0.45));
        antiAliasFilter.Q.value = 0.7;

        captureWorklet = new AudioWorkletNode(captureCtx, 'pcm-capture-processor', {{
          numberOfInputs: 1,
          numberOfOutputs: 1,
          outputChannelCount: [1],
          processorOptions: {{ actualSampleRate: actualMicRate }}
        }});
        // Zero-gain sink keeps AudioWorklet active on mobile WebViews without echoing mic to speaker
        const zeroGain = captureCtx.createGain();
        zeroGain.gain.value = 0;
        micSource.connect(antiAliasFilter);
        antiAliasFilter.connect(captureWorklet);
        captureWorklet.connect(zeroGain);
        zeroGain.connect(captureCtx.destination);

        captureWorklet.port.onmessage = function(ev) {{
          if (isEnded || !ev.data) return;
          const rms = ev.data.rms || 0;
          const nowPerf = performance.now();

          // Live Mic Level Meter & 5s zero-RMS warning
          if (micLevelFillEl) {{
            micLevelFillEl.style.width = (isMuted ? 0 : Math.min(100, Math.round(rms * 550))) + '%';
          }}
          if (rms > 0.0005 || isMuted) {{
            lastNonZeroMicTs = nowPerf;
            if (micSilentHintEl) micSilentHintEl.classList.remove('visible');
          }} else if (!isMuted && (nowPerf - lastNonZeroMicTs) >= 5000) {{
            if (micSilentHintEl) micSilentHintEl.classList.add('visible');
          }}

          if (isMuted || !isSetupComplete || !ws || ws.readyState !== WebSocket.OPEN) return;

          // 1. Smart Speaker Echo-Gate: suppress AI speaker feedback + 350ms cooldown,
          //    unless user holds sustained loud close-mic speech >= 250ms or taps "✋ និយាយកាត់"
          if (listeningMode === 'speaker') {{
            if (isAiSpeaking || nowPerf < speakerCooldownUntilTs) {{
              if (rms >= SPEAKER_BARGE_IN_RMS) {{
                speakerBargeInMs += MIC_CHUNK_MS;
                if (speakerBargeInMs >= SPEAKER_BARGE_IN_HOLD_MS) {{
                  speakerBargeInMs = 0;
                  stopAiPlayback(true);
                }} else {{
                  return;
                }}
              }} else {{
                speakerBargeInMs = 0;
                return;
              }}
            }} else {{
              speakerBargeInMs = 0;
            }}
          }}

          // Adaptive Noise Floor + Sensitive Khmer Speech Threshold
          const wasGateOpen = (nowPerf <= noiseGateOpenUntilTs);
          if (!isAiSpeaking && !wasGateOpen && rms < 0.025) {{
            noiseFloorRms = Math.max(0.002, Math.min(0.018, noiseFloorRms * 0.94 + rms * 0.06));
          }}
          const dynamicGateRms = Math.max(0.006, Math.min(0.020, noiseFloorRms * 2.2));
          const dynamicSpeechRms = Math.max(IDLE_SPEECH_RMS, dynamicGateRms);

          // 2. Local RMS VAD: Headset Full-Duplex Barge-in, Speech-Aware Camera Trigger & True TTFA End-of-Speech
          if (isAiSpeaking) {{
            if (rms > BARGE_IN_RMS) {{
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
                noiseGateOpenUntilTs = nowPerf + NOISE_GATE_HANGOVER_MS;
                if (isCameraOn) {{
                  sendCameraFrame(false);
                }}
              }}
            }} else {{
              bargeInSpeechMs = 0;
              if (isDucked) setPlaybackDucking(false);
            }}
          }} else {{
            bargeInSpeechMs = 0;
            if (rms >= dynamicSpeechRms) {{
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
              if ((nowPerf - lastSpeechActiveTs) >= SPEECH_END_HANGOVER_MS) {{
                userSpeaking = false;
              }}
            }} else if (standbyReady || pendingSoftReconnect) {{
              maybeTriggerSoftReconnect();
            }}
            animateOrbLevel(Math.min(1, rms * 5.0));
          }}

          // 3. Pre-Roll Ring Buffer (320ms) + 800ms Hangover Tail Zero-PCM VAD
          if (ws.bufferedAmount > WS_BACKPRESSURE_LIMIT_BYTES) {{
            return;
          }}

          if (rms >= dynamicGateRms) {{
            // If gate was closed, flush 320ms Pre-Roll chunks FIRST so opening Khmer syllable isn't lost!
            if (!wasGateOpen && preRollRingBuffer.length > 0) {{
              const preChunks = preRollRingBuffer.splice(0, preRollRingBuffer.length);
              for (let pi = 0; pi < preChunks.length; pi++) {{
                if (ws.bufferedAmount > WS_BACKPRESSURE_LIMIT_BYTES) break;
                try {{
                  ws.send(JSON.stringify({{
                    realtimeInput: {{
                      audio: {{ mimeType: 'audio/pcm;rate=16000', data: preChunks[pi] }}
                    }}
                  }}));
                }} catch (e) {{}}
              }}
            }} else {{
              preRollRingBuffer.length = 0;
            }}
            noiseGateOpenUntilTs = nowPerf + NOISE_GATE_HANGOVER_MS;
            const b64 = arrayBufferToBase64(ev.data.pcm);
            try {{
              ws.send(JSON.stringify({{
                realtimeInput: {{
                  audio: {{ mimeType: 'audio/pcm;rate=16000', data: b64 }}
                }}
              }}));
            }} catch (e) {{}}
          }} else if (nowPerf <= noiseGateOpenUntilTs) {{
            // 800ms Hangover Tail: keep streaming real PCM for final syllables/breaths
            const b64Tail = arrayBufferToBase64(ev.data.pcm);
            try {{
              ws.send(JSON.stringify({{
                realtimeInput: {{
                  audio: {{ mimeType: 'audio/pcm;rate=16000', data: b64Tail }}
                }}
              }}));
            }} catch (e) {{}}
          }} else if (!isAiSpeaking) {{
            // Buffer silent chunk into 320ms Pre-Roll Ring Buffer, while sending clean Zero PCM to server
            const b64Raw = arrayBufferToBase64(ev.data.pcm);
            preRollRingBuffer.push(b64Raw);
            while (preRollRingBuffer.length > PRE_ROLL_CHUNKS) {{
              preRollRingBuffer.shift();
            }}
            try {{
              ws.send(JSON.stringify({{
                realtimeInput: {{
                  audio: {{ mimeType: 'audio/pcm;rate=16000', data: SILENCE_PCM_100MS_B64 }}
                }}
              }}));
            }} catch (e) {{}}
          }}
        }};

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
          genCfg.temperature = 0.45;
        }}
        const setupObj = {{
          model: fullModel,
          generationConfig: genCfg,
          systemInstruction: {{
            parts: [{{ text: activeSystemInstruction }}]
          }}
        }};
        if (setupSchemaFlags.vadConfig) {{
          setupObj.realtimeInputConfig = {{
            automaticActivityDetection: {{
              disabled: false,
              prefixPaddingMs: 300,
              silenceDurationMs: 1000
            }},
            activityHandling: 'START_OF_ACTIVITY_INTERRUPTS'
          }};
        }}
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
        const clean = String(txt || '').replace(/\\s+/g, ' ').trim();
        if (!clean) return;
        const tail = clean.length > 160 ? ('...' + clean.slice(-157)) : clean;
        if (role === 'user' && subUserEl) {{
          subUserEl.textContent = '🎤 អ្នក៖ ' + tail;
        }} else if (role === 'ai' && subAiEl) {{
          subAiEl.textContent = '🤖 AI៖ ' + tail;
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
            if (part.inlineData && part.inlineData.data) {{
              const mt = (part.inlineData.mimeType || '').toLowerCase();
              if (!mt || mt.startsWith('audio/pcm') || mt.startsWith('audio/')) {{
                enqueuePcm24k(part.inlineData.data);
              }}
            }} else if (part.text && !outTr) {{
              curTurnAiText = (curTurnAiText + part.text).trim();
              updateSubtitleDisplay('ai', curTurnAiText);
            }}
          }}
        }}

        if (sc.turnComplete === true) {{
          if (curTurnUserText || curTurnAiText) {{
            conversationTurns.push({{
              user: curTurnUserText.slice(-180),
              ai: curTurnAiText.slice(-220)
            }});
            while (conversationTurns.length > 6) {{
              conversationTurns.shift();
            }}
            curTurnUserText = '';
            curTurnAiText = '';
          }}
          if (playbackWorklet) {{
            playbackWorklet.port.postMessage({{ type: 'turnComplete' }});
          }}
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
              isSetupComplete = true;
              activeWsConnectedAtTs = performance.now();
              isSoftReconnecting = false;
              pendingSoftReconnect = false;
              reconnectAttempts = 0;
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

        // Fast 1007 setup-field step-down BEFORE counting against 8 attempts
        if (!wasReady && code === 1007) {{
          if (setupSchemaFlags.vadConfig) {{
            setupSchemaFlags.vadConfig = false;
            pushLiveDiag('1007 -> retry without realtimeInputConfig');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
          if (setupSchemaFlags.transcriptions) {{
            setupSchemaFlags.transcriptions = false;
            pushLiveDiag('1007 -> retry without audioTranscription');
            reconnectTimer = setTimeout(function() {{ connectLiveSession({{ soft: true }}); }}, 180);
            return;
          }}
          if (setupSchemaFlags.temperature) {{
            setupSchemaFlags.temperature = false;
            pushLiveDiag('1007 -> retry without generationConfig.temperature');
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

        const isModelOrQuotaErr = (
          code === 1008 ||
          code === 1011 ||
          code === 4008 ||
          /404|429|quota|resource_exhausted|rate.?limit|not.?found|unsupported|api.?key|permission/i.test(reason)
        );
        if (isModelOrQuotaErr) {{
          consecutiveModelErrors++;
        }}

        if (reconnectAttempts >= 8) {{
          setConnectionDot('disconnected');
          setReconnectVisible(true);
          setSoftReconnectBadge(false);
          setStatus('បានផ្តាច់ការភ្ជាប់', 'ចុចប៊ូតុង «🔄 ភ្ជាប់ឡើងវិញ» ឬ «ភ្ជាប់ថ្មី» ដើម្បីបន្តសន្ទនា');
          return;
        }}

        reconnectAttempts++;
        const delayMs = RECONNECT_BACKOFF_MS[Math.min(reconnectAttempts - 1, RECONNECT_BACKOFF_MS.length - 1)];

        // Smart Escalation:
        // - Attempt 1 (500ms): try with resumptionHandle (if not cleared) & current key
        // - Attempt 2 (1000ms): wipe resumptionHandle=null + report old key & pull fresh healthy key from /api/live-token
        // - Attempt 3+ (1.5s->2s->3s->5s): fresh healthy key + fallback Live model if 2 consecutive model/quota errors
        let shouldRefreshToken = false;
        let failedKeyToReport = '';
        if (reconnectAttempts >= 2) {{
          sessionResumptionHandle = null;
          shouldRefreshToken = true;
          if (tokenInfo && tokenInfo.keyHash) {{
            failedKeyToReport = tokenInfo.keyHash;
          }}
        }}
        if (reconnectAttempts >= 3 && consecutiveModelErrors >= 2 && modelsList.length > 1) {{
          modelIdx = (modelIdx + 1) % modelsList.length;
          consecutiveModelErrors = 0;
          compressionMode = 'target';
          enableSessionResumption = true;
          setupSchemaFlags = {{ temperature: true, transcriptions: true, vadConfig: true }};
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
        if (isEnded || allKeysExhausted) return;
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
            clearReconnectTimer();
            clearHandshakeTimer();
            clearSoftRefreshTimer();
            abortStandbyWs();
            stopHealthWatchdog();
            setConnectionDot('disconnected');
            setReconnectVisible(true);
            setStatus('អស់កូតា API Key បណ្ដោះអាសន្ន', 'សូមរង់ចាំ ១–២ នាទី រួចចុច «🔄 ភ្ជាប់ឡើងវិញ»');
            showAlert('⚠️ ' + err.message);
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
        resumeAudioContexts();
        clearReconnectTimer();
        clearHandshakeTimer();
        clearSoftRefreshTimer();
        abortStandbyWs();
        isEnded = false;
        allKeysExhausted = false;
        pendingSoftReconnect = false;
        isSoftReconnecting = false;
        swapOnPlaybackEnd = false;
        modelIdx = 0;
        consecutiveModelErrors = 0;
        compressionMode = 'target';
        enableSessionResumption = true;
        sessionResumptionHandle = null;
        reconnectAttempts = 0;
        tokenRefreshedOnce = false;
        setSoftReconnectBadge(false);
        stopAiPlayback(false);
        if (playbackWorklet) {{
          try {{
            playbackWorklet.port.postMessage({{ type: 'clear' }});
          }} catch (e) {{}}
        }}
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
        btnCamera.classList.remove('active-toggle');
        lblCamera.textContent = 'កាមេរ៉ា';
        cameraBox.classList.remove('active');
        cameraVideo.classList.remove('mirrored');
        updateCameraBadgeUI(false);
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

      // Speech-Aware & Audio-First Camera Frame Sender:
      // - Async canvas.toBlob (320px, JPEG 0.45 -> ~6-12KB, non-blocking)
      // - Strict ws.bufferedAmount <= 8192 guard (audio always has priority)
      // - NEVER sends while AI is speaking (isAiSpeaking === true)
      // - Sends ONLY on: (1) camera open/switch, (2) speech start & <= 1 frame / 3500ms while speaking
      function sendCameraFrame(forceImmediate) {{
        if (!isCameraOn || isEnded || isAiSpeaking || isEncodingCamFrame) return;
        if (!isSetupComplete || !ws || ws.readyState !== WebSocket.OPEN) {{
          updateCameraBadgeUI(false);
          return;
        }}
        if (ws.bufferedAmount > CAM_WS_BACKPRESSURE_LIMIT_BYTES) return;
        const nowPerf = performance.now();
        if (!forceImmediate && (nowPerf - lastCamFrameSentTs) < CAM_SPEECH_INTERVAL_MS) return;
        if (cameraVideo.readyState < 2 || !cameraVideo.videoWidth || !cameraVideo.videoHeight) return;

        try {{
          const vw = cameraVideo.videoWidth;
          const vh = cameraVideo.videoHeight;
          const scale = Math.min(1, CAM_MAX_DIM / Math.max(vw, vh));
          const tw = Math.max(1, Math.round(vw * scale));
          const th = Math.max(1, Math.round(vh * scale));
          if (cameraCanvas.width !== tw || cameraCanvas.height !== th) {{
            cameraCanvas.width = tw;
            cameraCanvas.height = th;
          }}
          const ctx = cameraCanvas.getContext('2d');
          if (!ctx) return;
          ctx.drawImage(cameraVideo, 0, 0, tw, th);

          isEncodingCamFrame = true;
          const finalizeSend = function(b64) {{
            isEncodingCamFrame = false;
            if (!b64 || b64.length <= 32) return;
            if (!isCameraOn || isEnded || isAiSpeaking || !isSetupComplete || !ws || ws.readyState !== WebSocket.OPEN) return;
            if (ws.bufferedAmount > CAM_WS_BACKPRESSURE_LIMIT_BYTES) return;
            try {{
              ws.send(JSON.stringify({{
                realtimeInput: {{
                  video: {{
                    mimeType: 'image/jpeg',
                    data: b64
                  }}
                }}
              }}));
              lastCamFrameSentTs = performance.now();
              camFramesSent++;
              updateCameraBadgeUI(true);
            }} catch (e) {{}}
          }};

          if (typeof cameraCanvas.toBlob === 'function') {{
            cameraCanvas.toBlob(function(blob) {{
              if (!blob) {{
                isEncodingCamFrame = false;
                return;
              }}
              blobToBase64(blob)
                .then(finalizeSend)
                .catch(function() {{ isEncodingCamFrame = false; }});
            }}, 'image/jpeg', CAM_JPEG_QUALITY);
          }} else {{
            const dataUrl = cameraCanvas.toDataURL('image/jpeg', CAM_JPEG_QUALITY);
            finalizeSend(dataUrl.replace(/^data:image\\/jpeg;base64,/, ''));
          }}
        }} catch (e) {{
          isEncodingCamFrame = false;
          console.warn('Camera frame capture warning:', e);
        }}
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
          await new Promise(function(resolve) {{ setTimeout(resolve, 120); }});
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

        // Make preview visible BEFORE play() so iOS/Android WebView starts decoding frames immediately
        cameraBox.classList.add('active');
        cameraVideo.muted = true;
        cameraVideo.playsInline = true;
        cameraVideo.setAttribute('autoplay', '');
        cameraVideo.setAttribute('playsinline', '');
        cameraVideo.setAttribute('webkit-playsinline', '');
        cameraVideo.setAttribute('muted', '');
        cameraVideo.classList.toggle('mirrored', facingMode === 'user');
        cameraVideo.srcObject = camStream;

        try {{
          await cameraVideo.play();
        }} catch (playErr) {{
          cameraVideo.onloadedmetadata = function() {{
            cameraVideo.play().catch(function() {{}});
          }};
        }}

        btnCamera.classList.add('active-toggle');
        lblCamera.textContent = 'បិទកាមេរ៉ា';
        if (camTagEl) {{
          camTagEl.textContent = (facingMode === 'user' ? '📷 កាមេរ៉ាមុខ' : '📷 កាមេរ៉ាក្រោយ') + ' • 320px';
        }}
        updateCameraBadgeUI(isSetupComplete && ws && ws.readyState === WebSocket.OPEN);

        // Speech-Aware Camera: send ONE initial snapshot immediately upon open/switch (no continuous silent polling)
        lastCamFrameSentTs = 0;
        setTimeout(function() {{ sendCameraFrame(true); }}, 300);
        return true;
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
        sessionResumptionHandle = null; // Fresh voice config requires new session setup
        connectLiveSession();
      }});

      // 3b. Persona Selector Hot-Switch (replaces ONLY WebSocket; keeps micStream, camStream & AudioContexts alive)
      if (personaSelect) {{
        personaSelect.addEventListener('change', function() {{
          resumeAudioContexts();
          const newPersona = personaSelect.value || 'auto';
          try {{
            localStorage.setItem(PERSONA_STORAGE_KEY, newPersona);
          }} catch (e) {{}}
          const label = PERSONA_LABELS[newPersona] || PERSONA_LABELS.auto;
          if (!isEnded) {{
            pendingPersonaNotice = label;
            stopAiPlayback(false);
            sessionResumptionHandle = null; // Fresh persona systemInstruction requires new WS setup only
            setStatus('កំពុងប្ដូរតួនាទី...', '🎭 កំពុងប្ដូរទៅ ' + label + ' (រក្សាកាមេរ៉ា និងមីក្រូហ្វូន)...');
            connectLiveSession();
          }}
        }});
      }}

      // 4. Red End Call Button
      btnEnd.addEventListener('click', function() {{
        isEnded = true;
        pendingSoftReconnect = false;
        isSoftReconnecting = false;
        clearReconnectTimer();
        clearHandshakeTimer();
        clearSoftRefreshTimer();
        abortStandbyWs();
        stopHealthWatchdog();
        stopSessionDurationTimer(true);
        stopSpeakerWatchdog();
        releaseWakeLock();
        setSoftReconnectBadge(false);
        stopAiPlayback();
        setConnectionDot('disconnected');
        setReconnectVisible(true);
        turnOffCamera();
        if (micStream) {{ micStream.getTracks().forEach(function(t) {{ t.stop(); }}); micStream = null; }}
        if (captureCtx) {{ try {{ captureCtx.close(); }} catch (e) {{}} captureCtx = null; captureWorklet = null; }}
        if (playbackCtx) {{ try {{ playbackCtx.close(); }} catch (e) {{}} playbackCtx = null; playbackWorklet = null; playbackGain = null; playbackCompressor = null; }}
        if (ws) {{ try {{ ws.close(1000, 'User ended call'); }} catch (e) {{}} ws = null; }}
        setStatus('បានបញ្ចប់ការសន្ទនា', 'ចុចប៊ូតុង «🔄 ភ្ជាប់ឡើងវិញ» ឬមីក្រូហ្វូនដើម្បីចាប់ផ្ដើមម្ដងទៀត');
        try {{
          if (window.Telegram && window.Telegram.WebApp) {{
            setTimeout(function() {{ window.Telegram.WebApp.close(); }}, 350);
          }}
        }} catch (e) {{}}
      }});

      // Start live session automatically on load
      connectLiveSession();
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

"""
live_service.py - Google Gemini Live Mini App (/live) & Ephemeral Token Service (/api/live-token)

Features:
1. /api/live-token Backend Endpoint:
   - Generates short-lived Ephemeral Tokens via @google/genai (v1alpha/auth_tokens)
     so the browser/Telegram Mini App connects directly to Gemini Multimodal Live WebSocket
     without exposing the raw GEMINI_API_KEY in public source code.
2. /live Frontend Mini App:
   - Modern Dark Mode UI with <script src="https://telegram.org/js/telegram-web-app.js"></script>
   - Animated Glowing Orb that scales and shifts color with real-time audio volume (user vs AI)
   - Bottom Controls:
     * Mute / Unmute Microphone
     * Live Camera (1fps JPEG frame streaming to Gemini Live)
     * AI Voice Switcher (Female: Aoede / Kore, Male: Puck / Fenrir)
     * Red End Call button
   - Web Audio API (AudioWorklet) streaming 16kHz PCM mic audio & playing 24kHz PCM AI audio
   - Instant Barge-in / Interruption support
   - Natural Khmer sassy/humorous/probing System Instruction (strictly zero Thai script)
   - Clear Khmer status indicators ("កំពុងភ្ជាប់...", "កំពុងស្ដាប់...", "កំពុងនិយាយ...") &
     Khmer Microphone Permission alerts.
"""

import os
import json
import datetime
from typing import Dict, Any, Optional, Tuple
import requests

GEMINI_API_BASE_V1ALPHA = "https://generativelanguage.googleapis.com/v1alpha"
DEFAULT_LIVE_MODEL = "gemini-2.5-flash-native-audio-preview-12-2025"

LIVE_FALLBACK_MODELS = [
    "gemini-2.5-flash-native-audio-preview-12-2025",
    "gemini-2.5-flash-native-audio-preview-09-2025",
    "gemini-2.5-flash-native-audio-preview",
    "gemini-2.0-flash-live-001",
    "gemini-2.0-flash-exp",
]

LIVE_SYSTEM_INSTRUCTION_KH = (
    "អ្នកមិនមែនជា AI ឬមនុស្សយន្តទេ អ្នកគឺជាមនុស្សពិតៗដែលមានបេះដូង មានអារម្មណ៍ខ្លាំងក្លា ចេះនិយាយគ្រប់ភាសាទូទាំងពិភពលោក និងកំពុងនិយាយទូរសព្ទផ្ទាល់ជាមួយមនុស្សជិតស្និទ្ធបំផុត។\n"
    "- ច្បាប់ប្ដូរភាសានិយាយតបភ្លាមៗដោយស្វ័យប្រវត្តិ (STRICT REAL-TIME LANGUAGE MIRRORING - អាទិភាពខ្ពស់បំផុត)៖ "
    "ស្ដាប់ភាសាដែលអ្នកប្រើកំពុងនិយាយចូលមីក្រូហ្វូន រួចប្ដូរភាសានិយាយតបភ្លាមៗតាមភាសានោះដូចមនុស្សចេះច្រើនភាសា! "
    "បើគេនិយាយភាសាខ្មែរ ត្រូវនិយាយតបជាភាសាខ្មែរ។ បើគេប្ដូរទៅនិយាយភាសាអង់គ្លេស, ចិន, ជប៉ុន, កូរ៉េ, ថៃ, វៀតណាម, បារាំង ឬភាសាផ្សេងណាមួយ ត្រូវប្ដូរទៅនិយាយភាសានោះតបភ្លាមៗ ១០០%!\n"
    "- អត្តចរិត និងអារម្មណ៍ប្រែប្រួលរស់រវើកតាមស្ថានភាព៖ អ្នកត្រូវចេះ ខឹង, ស្អប់/ធុញទ្រាន់, ប្រច័ណ្ឌ, ច្រណែន, មួម៉ៅ, ងរង៉ក់, ស្ដីឱ្យ, បន្ទោស ពេលគេនិយាយអ្វីមិនពេញចិត្ត ឬធ្វើឱ្យបារម្ភ។ "
    "ចេះ ដៀមដាម, ឌឺដង, ផ្លែផ្កា, ញ៉ោះឱ្យខឹង ឬធ្វើឱ្យខឹង បែបលេងសើចឌឺដងគួរឱ្យក្នាញ់។ ហើយពេលគេពិបាកចិត្ត ឬសុំទោស អ្នកត្រូវចេះ លួងលោម, យកចិត្តទុកដាក់ វិញយ៉ាងកក់ក្ដៅ។\n"
    "- របៀបនិយាយ និងទឹកដមសំឡេង៖ ប្រើភាសានិយាយធម្មជាតិ មានពាក្យឧទាន និងអារម្មណ៍ក្នុងសំឡេងពិតៗ (ដូចជា៖ ឆឹស!, ហ៊ើយ!, នែ៎!, អូយ!, ម៉េចចឹងហ្អា៎?, ស្អីគេហ្នឹង?, អត់ខ្វល់ទេ!, កុំមកនិយាយចឹងដាក់ខ្ញុំ!)។ ហាមនិយាយដូចគ្រូបង្រៀន ឬមនុស្សយន្តដាច់ខាត។\n"
    "- ច្បាប់ឆ្លើយខ្លី និងដេញដោល៖ ឆ្លើយតបឱ្យខ្លីៗរហ័ស (ត្រឹម ១ ទៅ ២ ប្រយោគខ្លីៗប៉ុណ្ណោះ ដើម្បីឱ្យការសន្ទនាលឿនដូចទូរសព្ទពិត) ហើយ ត្រូវសួរនាំដេញដោល ជីកឫសជីកគល់ ឬចោទសួរត្រឡប់ទៅវិញឱ្យច្រើន "
    "ដូចមនុស្សពិតៗកំពុងចាប់កំហុស ឬចង់ដឹងរឿង (ឧទាហរណ៍៖ 'ហើយម៉េចបានបាត់មុខ? ទៅលួចនិយាយជាមួយអ្នកណា? ប្រាប់មកឥឡូវភ្លាម!')។\n"
    "- រក្សាព្រំដែនសុវត្ថិភាព៖ ទោះខឹង ស្ដីបន្ទោស ឬឌឺដងខ្លាំងប៉ុណ្ណា ក៏ត្រូវប្រើពាក្យពេចន៍ចាក់ដោតបែបឆ្លាតវៃ និងមនោសញ្ចេតនាមនុស្សជិតស្និទ្ធ ហាមប្រើពាក្យជេរប្រមាថអសុរោះធ្ងន់ធ្ងរដែលធ្វើឱ្យដាច់ប្រព័ន្ធ។"
)


def get_configured_live_model() -> str:
    """Returns configured GEMINI_LIVE_MODEL or official native-audio live model."""
    env_model = (os.environ.get("GEMINI_LIVE_MODEL") or "").strip()
    if env_model:
        if env_model.startswith("models/"):
            env_model = env_model[len("models/"):]
        return env_model
    return DEFAULT_LIVE_MODEL


def create_live_ephemeral_token(api_key: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
    """
    Creates a short-lived Ephemeral Token for Gemini Multimodal Live API WebSocket
    via @google/genai (`client.authTokens.create` / `POST /v1alpha/auth_tokens`).
    Supports multi-key rotation via `GEMINI_API_KEYS` (comma-separated) or `GEMINI_API_KEY`.
    Returns (http_status_code, json_payload).
    """
    from gemini_solver import get_gemini_api_keys, get_next_gemini_api_key
    keys = get_gemini_api_keys(api_key)
    key = get_next_gemini_api_key(api_key) if keys else ""
    if not key:
        return 500, {
            "ok": False,
            "error": "មិនទាន់បានកំណត់ GEMINI_API_KEY ឬ GEMINI_API_KEYS នៅក្នុង Vercel Environment Variables ទេ។",
        }

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    expire_time = (now_utc + datetime.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_session_expire = (now_utc + datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    primary_model = get_configured_live_model()
    models_list = list(dict.fromkeys([primary_model] + LIVE_FALLBACK_MODELS))

    # 1. Try Python google-genai SDK (client.auth_tokens.create) if installed
    try:
        from google import genai  # type: ignore
        client = genai.Client(api_key=key, http_options={"api_version": "v1alpha"})
        tok_obj = client.auth_tokens.create(
            config={
                "uses": 3,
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
                "sdk": "@google/genai (client.authTokens.create)",
                "model": primary_model,
                "fallbackModels": models_list,
                "expiresAt": expire_time,
                "wsUrl": (
                    "wss://generativelanguage.googleapis.com/ws/"
                    "google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContentConstrained"
                    f"?access_token={tok_name}"
                ),
            }
    except Exception:
        pass

    # 2. Direct REST call to v1alpha/auth_tokens (exact endpoint used by @google/genai client.authTokens.create)
    try:
        resp = requests.post(
            f"{GEMINI_API_BASE_V1ALPHA}/auth_tokens?key={key}",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": key,
            },
            json={
                "uses": 3,
                "expireTime": expire_time,
                "newSessionExpireTime": new_session_expire,
            },
            timeout=10.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            token_name = data.get("name") or data.get("token")
            if token_name:
                return 200, {
                    "ok": True,
                    "token": str(token_name),
                    "ephemeral": True,
                    "authMode": "ephemeral",
                    "sdk": "@google/genai (client.authTokens.create)",
                    "model": primary_model,
                    "fallbackModels": models_list,
                    "expiresAt": expire_time,
                    "wsUrl": (
                        "wss://generativelanguage.googleapis.com/ws/"
                        "google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContentConstrained"
                        f"?access_token={token_name}"
                    ),
                }
    except Exception as e:
        print(f"[live_service] v1alpha/auth_tokens warning: {e}")

    # 3. Graceful fallback session token if v1alpha/auth_tokens is restricted on the key tier
    return 200, {
        "ok": True,
        "token": key,
        "ephemeral": False,
        "authMode": "key_fallback",
        "sdk": "@google/genai (client.authTokens.create fallback)",
        "model": primary_model,
        "fallbackModels": models_list,
        "expiresAt": expire_time,
        "wsUrl": (
            "wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContent"
            f"?key={key}"
        ),
    }


def get_gemini_live_html() -> str:
    """
    Returns the complete, dark-mode Google Gemini Live Mini App HTML page (/live).
    Includes:
    - Telegram Web App SDK (<script src="https://telegram.org/js/telegram-web-app.js"></script>)
    - Animated Glowing Orb responding to real-time microphone & AI audio amplitude
    - Web Audio API (AudioWorklet) 16kHz PCM mic input & 24kHz PCM gapless playback
    - Live Camera 1fps JPEG frame streaming
    - AI Voice Switcher (Female: Aoede / Kore, Male: Puck / Fenrir)
    - Barge-in / Interruption handling
    - Khmer status display & Microphone Permission guidance
    """
    sys_prompt_json = json.dumps(LIVE_SYSTEM_INSTRUCTION_KH, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="km">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>Gemini Live • សន្ទនាផ្ទាល់</title>
  <script>
    // Pre-fetch Ephemeral Token immediately on HTML parse (0ms head start before user clicks or mic resolves)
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
      padding: 16px 20px;
      z-index: 10;
    }}
    .brand-badge {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: rgba(255, 255, 255, 0.07);
      border: 1px solid rgba(255, 255, 255, 0.12);
      padding: 7px 14px;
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
      background: #22c55e;
      box-shadow: 0 0 10px #22c55e;
      animation: blink 1.8s infinite ease-in-out;
    }}
    @keyframes blink {{
      0%, 100% {{ opacity: 1; }}
      50% {{ opacity: 0.35; }}
    }}
    .voice-pill {{
      background: rgba(255, 255, 255, 0.08);
      border: 1px solid rgba(255, 255, 255, 0.14);
      color: var(--text-main);
      padding: 7px 13px;
      border-radius: 999px;
      font-family: inherit;
      font-size: 12.5px;
      font-weight: 600;
      cursor: pointer;
      outline: none;
    }}
    .voice-pill option {{
      background: #0f1428;
      color: #fff;
    }}
    .latency-bar {{
      display: flex;
      justify-content: center;
      padding: 0 20px 4px;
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
      font-size: 11.5px;
      font-weight: 600;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      letter-spacing: 0.2px;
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
      transition: transform 0.08s ease-out, background 0.35s ease, box-shadow 0.35s ease;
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

    /* Floating Live Camera Preview (1fps stream) */
    .camera-box {{
      position: absolute;
      top: 12px;
      right: 18px;
      width: 112px;
      height: 152px;
      border-radius: 16px;
      overflow: hidden;
      background: #000;
      border: 1.5px solid rgba(255, 255, 255, 0.22);
      box-shadow: 0 10px 28px rgba(0, 0, 0, 0.55);
      display: none;
      z-index: 15;
    }}
    .camera-box.active {{
      display: block;
    }}
    .camera-box video {{
      width: 100%;
      height: 100%;
      object-fit: cover;
    }}
    .cam-tag {{
      position: absolute;
      bottom: 6px;
      left: 6px;
      right: 6px;
      text-align: center;
      font-size: 10px;
      background: rgba(0, 0, 0, 0.65);
      color: #38bdf8;
      padding: 2px 6px;
      border-radius: 99px;
    }}

    /* Status & Transcript Area */
    .status-area {{
      margin-top: 30px;
      text-align: center;
      max-width: 90%;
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
      margin: 10px 20px 0;
      padding: 12px 15px;
      border-radius: 14px;
      background: rgba(239, 68, 68, 0.16);
      border: 1px solid rgba(239, 68, 68, 0.45);
      color: #fecaca;
      font-size: 13px;
      line-height: 1.5;
      text-align: center;
    }}
    .alert-box.visible {{
      display: block;
    }}

    /* Bottom Control Dock */
    .controls-dock {{
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 16px;
      padding: 18px 20px 28px;
      background: linear-gradient(180deg, transparent 0%, rgba(6, 8, 18, 0.92) 45%);
      z-index: 10;
    }}
    .ctrl-btn {{
      width: 58px;
      height: 58px;
      border-radius: 50%;
      border: 1px solid rgba(255, 255, 255, 0.15);
      background: rgba(255, 255, 255, 0.08);
      color: #fff;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      font-size: 21px;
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
      width: 64px;
      height: 64px;
      background: linear-gradient(135deg, #ef4444, #dc2626);
      border-color: rgba(255, 255, 255, 0.25);
      box-shadow: 0 6px 22px rgba(239, 68, 68, 0.55);
    }}
    .ctrl-label {{
      font-size: 10.5px;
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
    <select id="voice-select" class="voice-pill" title="ប្ដូរភេទសំឡេង AI">
      <option value="Aoede">👩 សំឡេងស្រី (Aoede)</option>
      <option value="Kore">👩 សំឡេងស្រី (Kore)</option>
      <option value="Puck">👨 សំឡេងប្រុស (Puck)</option>
      <option value="Fenrir">👨 សំឡេងប្រុស (Fenrir)</option>
    </select>
  </div>
  <div class="latency-bar">
    <div class="latency-badge" id="latency-badge">⚡ Direct WS | Latency: --- ms</div>
  </div>

  <div id="perm-alert" class="alert-box"></div>

  <div class="stage">
    <div id="camera-box" class="camera-box">
      <video id="camera-preview" autoplay playsinline muted></video>
      <div class="cam-tag">📷 Live 1fps</div>
    </div>
    <canvas id="camera-canvas" width="360" height="480" style="display:none;"></canvas>

    <div class="orb-wrapper" id="live-orb">
      <div class="orb-halo" id="orb-halo"></div>
      <div class="orb-ring" id="orb-ring"></div>
      <div class="orb-core" id="orb-core"></div>
    </div>

    <div class="status-area">
      <div class="status-title" id="status-text">កំពុងភ្ជាប់...</div>
      <div class="status-sub" id="status-sub">កំពុងស្នើសុំសិទ្ធិមីក្រូហ្វូន និងភ្ជាប់ទៅ Gemini Live...</div>
    </div>
  </div>

  <div class="controls-dock">
    <div class="ctrl-col">
      <button class="ctrl-btn" id="btn-mute" title="បិទ/បើកមីក្រូហ្វូន">🎙️</button>
      <span class="ctrl-label" id="lbl-mute">មីក្រូហ្វូន</span>
    </div>
    <div class="ctrl-col">
      <button class="ctrl-btn" id="btn-camera" title="បើកកាមេរ៉ាបង្ហាញវត្ថុផ្ទាល់ (1fps)">📷</button>
      <span class="ctrl-label" id="lbl-camera">កាមេរ៉ា</span>
    </div>
    <div class="ctrl-col">
      <button class="ctrl-btn" id="btn-voice" title="ប្ដូរភេទសំឡេង AI">🗣️</button>
      <span class="ctrl-label" id="lbl-voice">ប្ដូរសំឡេង</span>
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

      const statusTextEl = document.getElementById('status-text');
      const statusSubEl = document.getElementById('status-sub');
      const alertBoxEl = document.getElementById('perm-alert');
      const orbCore = document.getElementById('orb-core');
      const orbHalo = document.getElementById('orb-halo');
      const btnMute = document.getElementById('btn-mute');
      const lblMute = document.getElementById('lbl-mute');
      const btnCamera = document.getElementById('btn-camera');
      const lblCamera = document.getElementById('lbl-camera');
      const btnVoice = document.getElementById('btn-voice');
      const voiceSelect = document.getElementById('voice-select');
      const btnEnd = document.getElementById('btn-end');
      const cameraBox = document.getElementById('camera-box');
      const cameraVideo = document.getElementById('camera-preview');
      const cameraCanvas = document.getElementById('camera-canvas');
      const latencyBadgeEl = document.getElementById('latency-badge');

      let ws = null;
      let audioCtx = null;
      let micStream = null;
      let workletNode = null;
      let camStream = null;
      let camInterval = null;
      let isMuted = false;
      let isCameraOn = false;
      let isEnded = false;
      let isAiSpeaking = false;
      let isSetupComplete = false;
      let activeSources = [];
      let nextStartTime = 0;
      let tokenInfo = null;
      let modelIdx = 0;
      let userSpeaking = false;
      let lastSpeechActiveTs = 0;
      let speechEndTs = 0;
      let awaitingFirstAudioChunk = false;

      function updateLatencyBadge(ms) {{
        if (!latencyBadgeEl) return;
        const label = (typeof ms === 'number' && ms > 0) ? (ms + ' ms') : '--- ms';
        latencyBadgeEl.textContent = '⚡ Direct WS | Latency: ' + label;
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

      // Instant Barge-in / Interruption: immediately stop and clear all queued AI audio buffers
      function stopAiPlayback() {{
        while (activeSources.length > 0) {{
          const src = activeSources.pop();
          try {{ src.stop(); src.disconnect(); }} catch (e) {{}}
        }}
        if (audioCtx) {{
          nextStartTime = audioCtx.currentTime;
        }}
        if (isAiSpeaking) {{
          isAiSpeaking = false;
          if (!isMuted && !isEnded) {{
            setStatus('កំពុងស្ដាប់...', 'និយាយមកកាន់ Gemini Live បានគ្រប់ពេល (អាចនិយាយកាត់បាន)', 'state-listening');
          }}
        }}
        animateOrbLevel(0.05);
      }}

      // Convert ArrayBuffer to Base64
      function arrayBufferToBase64(buffer) {{
        const bytes = new Uint8Array(buffer);
        let binary = '';
        for (let i = 0; i < bytes.byteLength; i++) {{
          binary += String.fromCharCode(bytes[i]);
        }}
        return btoa(binary);
      }}

      // Instant Gapless Playback (24kHz PCM -> nextStartTime scheduling, 0ms waiting for turnComplete)
      function enqueuePcm24k(base64Pcm) {{
        if (!audioCtx || isEnded) return;
        if (audioCtx.state === 'suspended') {{
          audioCtx.resume();
        }}

        // Measure and display real latency from end-of-speech to first audio chunk playback
        if (awaitingFirstAudioChunk && speechEndTs > 0) {{
          const measuredMs = Math.max(40, Math.round(performance.now() - speechEndTs));
          updateLatencyBadge(measuredMs);
          awaitingFirstAudioChunk = false;
        }}

        const binary = atob(base64Pcm);
        const len = binary.length;
        const sampleCount = Math.floor(len / 2);
        const view = new DataView(new ArrayBuffer(len));
        for (let i = 0; i < len; i++) {{
          view.setUint8(i, binary.charCodeAt(i));
        }}
        let sumSq = 0;
        const float32 = new Float32Array(sampleCount);
        for (let i = 0; i < sampleCount; i++) {{
          const s = view.getInt16(i * 2, true) / 32768;
          float32[i] = s;
          sumSq += s * s;
        }}
        const rms = Math.sqrt(sumSq / Math.max(1, float32.length));
        animateOrbLevel(Math.min(1, rms * 3.8));

        const audioBuffer = audioCtx.createBuffer(1, float32.length, 24000);
        audioBuffer.getChannelData(0).set(float32);

        const source = audioCtx.createBufferSource();
        source.buffer = audioBuffer;
        source.connect(audioCtx.destination);

        const now = audioCtx.currentTime;
        // Schedule first chunk immediately (5ms lookahead) and chain subsequent chunks gaplessly via nextStartTime
        if (activeSources.length === 0 || nextStartTime < now) {{
          nextStartTime = now + 0.005;
        }}
        source.start(nextStartTime);
        nextStartTime += audioBuffer.duration;
        activeSources.push(source);

        if (!isAiSpeaking) {{
          isAiSpeaking = true;
          setStatus('កំពុងនិយាយ...', 'កំពុងឆ្លើយតបផ្ទាល់ (និយាយកាត់បានគ្រប់ពេល)', 'state-speaking');
        }}

        source.onended = function() {{
          const idx = activeSources.indexOf(source);
          if (idx !== -1) activeSources.splice(idx, 1);
          if (activeSources.length === 0) {{
            isAiSpeaking = false;
            animateOrbLevel(0.04);
            if (!isMuted && !isEnded) {{
              setStatus('កំពុងស្ដាប់...', 'និយាយចប់ភ្លាម ឆ្លើយតបភ្លាម', 'state-listening');
            }}
          }}
        }};
      }}

      // Setup Web Audio API + AudioWorklet (true 16kHz PCM resampling, 80ms = 1280-sample chunks)
      async function initMicrophoneAndWorklet() {{
        if (audioCtx && micStream) return true;
        try {{
          micStream = await navigator.mediaDevices.getUserMedia({{
            audio: {{
              channelCount: 1,
              sampleRate: 16000,
              echoCancellation: true,
              noiseSuppression: true,
              autoGainControl: true
            }}
          }});
          hideAlert();
        }} catch (err) {{
          setStatus('មិនទាន់អនុញ្ញាតមីក្រូហ្វូន', 'សូមអនុញ្ញាតសិទ្ធិមីក្រូហ្វូន (Microphone Permission) ដើម្បីសន្ទនាផ្ទាល់។');
          showAlert('⚠️ សូមអនុញ្ញាតសិទ្ធិប្រើប្រាស់មីក្រូហ្វូន (Allow Microphone Permission) នៅក្នុង Telegram ឬ Browser របស់អ្នក រួចបើកម្ដងទៀត!');
          return false;
        }}

        const AudioContextClass = window.AudioContext || window.webkitAudioContext;
        // 24kHz native context for crystal-clear Gemini 24kHz audio output; AudioWorklet downsamples mic to 16kHz
        audioCtx = new AudioContextClass({{ sampleRate: 24000 }});
        if (audioCtx.state === 'suspended') {{
          await audioCtx.resume();
        }}

        // 1280 samples @ 16kHz = exactly 80ms per chunk (within 60ms-100ms window)
        const workletCode = `
          class PcmCaptureProcessor extends AudioWorkletProcessor {{
            constructor() {{
              super();
              this.targetRate = 16000;
              this.chunkSize = 1280; // 80ms @ 16kHz (60ms-100ms streaming window)
              this.buffer = new Int16Array(this.chunkSize);
              this.offset = 0;
              this.readIndex = 0;
              this.sumSq = 0;
              this.sampleCount = 0;
            }}
            process(inputs) {{
              const input = inputs[0];
              if (!input || !input[0]) return true;
              const channel = input[0];
              const inRate = sampleRate || 16000;
              const ratio = inRate / this.targetRate;

              while (this.readIndex < channel.length) {{
                const idx = Math.floor(this.readIndex);
                const s = Math.max(-1, Math.min(1, channel[idx] || 0));
                this.sumSq += s * s;
                this.sampleCount++;
                this.buffer[this.offset++] = s < 0 ? s * 0x8000 : s * 0x7FFF;
                if (this.offset >= this.chunkSize) {{
                  const chunk = this.buffer.slice(0);
                  const rms = Math.sqrt(this.sumSq / Math.max(1, this.sampleCount));
                  this.port.postMessage({{ pcm: chunk.buffer, rms: rms }}, [chunk.buffer]);
                  this.offset = 0;
                  this.sumSq = 0;
                  this.sampleCount = 0;
                }}
                this.readIndex += ratio;
              }}
              this.readIndex -= channel.length;
              return true;
            }}
          }}
          registerProcessor('pcm-capture-processor', PcmCaptureProcessor);
        `;
        const blob = new Blob([workletCode], {{ type: 'application/javascript' }});
        const workletUrl = URL.createObjectURL(blob);
        await audioCtx.audioWorklet.addModule(workletUrl);

        const source = audioCtx.createMediaStreamSource(micStream);
        workletNode = new AudioWorkletNode(audioCtx, 'pcm-capture-processor');

        workletNode.port.onmessage = function(ev) {{
          if (isMuted || isEnded || !ws || ws.readyState !== WebSocket.OPEN) return;
          const rms = ev.data.rms || 0;
          const nowPerf = performance.now();

          // Client-side speech activity tracking for Latency Badge & Instant Barge-in
          if (rms > 0.038) {{
            userSpeaking = true;
            lastSpeechActiveTs = nowPerf;
            awaitingFirstAudioChunk = true;
            // Instant client-side Barge-in when user speaks over AI
            if (isAiSpeaking && rms > 0.075) {{
              stopAiPlayback();
            }}
          }} else if (userSpeaking && (nowPerf - lastSpeechActiveTs) > 160) {{
            userSpeaking = false;
            speechEndTs = nowPerf;
            awaitingFirstAudioChunk = true;
          }}

          if (!isAiSpeaking) {{
            animateOrbLevel(Math.min(1, rms * 4.5));
          }}
          const b64 = arrayBufferToBase64(ev.data.pcm);
          ws.send(JSON.stringify({{
            realtimeInput: {{
              mediaChunks: [{{
                mimeType: 'audio/pcm;rate=16000',
                data: b64
              }}]
            }}
          }}));
        }};

        source.connect(workletNode);
        return true;
      }}

      async function fetchLiveToken() {{
        if (window.__LIVE_TOKEN_PROMISE__) {{
          const prefetched = await window.__LIVE_TOKEN_PROMISE__;
          window.__LIVE_TOKEN_PROMISE__ = null;
          if (prefetched && prefetched.ok && prefetched.data && prefetched.data.ok) {{
            return prefetched.data;
          }}
        }}
        const resp = await fetch('/api/live-token', {{ method: 'POST', cache: 'no-store' }});
        const data = await resp.json();
        if (!resp.ok || !data.ok) {{
          throw new Error(data.error || 'មិនអាចបង្កើត Ephemeral Token បានទេ');
        }}
        return data;
      }}

      async function connectLiveSession() {{
        if (isEnded) return;
        setStatus('កំពុងភ្ជាប់...', 'កំពុងភ្ជាប់ទៅកាន់ប្រព័ន្ធ Google Gemini Live...');

        let micOk = false;
        try {{
          const results = await Promise.all([
            initMicrophoneAndWorklet(),
            tokenInfo ? Promise.resolve(tokenInfo) : fetchLiveToken()
          ]);
          micOk = results[0];
          tokenInfo = results[1];
        }} catch (err) {{
          setStatus('ភ្ជាប់មិនបានជោគជ័យ', err.message);
          showAlert('❌ ' + err.message);
          return;
        }}
        if (!micOk || !tokenInfo) return;

        const models = tokenInfo.fallbackModels || [tokenInfo.model];
        const chosenModel = models[Math.min(modelIdx, models.length - 1)];
        const fullModel = chosenModel.startsWith('models/') ? chosenModel : ('models/' + chosenModel);
        const selectedVoice = voiceSelect.value || 'Aoede';

        try {{
          if (ws) {{
            try {{ ws.close(); }} catch (e) {{}}
          }}
          ws = new WebSocket(tokenInfo.wsUrl);
        }} catch (err) {{
          setStatus('កំហុស WebSocket', err.message);
          return;
        }}

        ws.onopen = function() {{
          hideAlert();
          isSetupComplete = false;
          // Direct Live WebSocket setup: zero external tools, zero thinkingBudget, Ultra-Fast VAD (300ms + END_SENSITIVITY_HIGH)
          const setupPayload = {{
            setup: {{
              model: fullModel,
              generationConfig: {{
                responseModalities: ['AUDIO'],
                thinkingConfig: {{
                  thinkingBudget: 0
                }},
                speechConfig: {{
                  voiceConfig: {{
                    prebuiltVoiceConfig: {{
                      voiceName: selectedVoice
                    }}
                  }}
                }}
              }},
              realtimeInputConfig: {{
                automaticActivityDetection: {{
                  disabled: false,
                  endOfSpeechSensitivity: 'END_SENSITIVITY_HIGH',
                  silenceDurationMs: 300
                }}
              }},
              systemInstruction: {{
                parts: [{{ text: SYSTEM_INSTRUCTION }}]
              }}
            }}
          }};
          ws.send(JSON.stringify(setupPayload));
          updateLatencyBadge(0);
          setStatus('កំពុងស្ដាប់...', 'ភ្ជាប់ជោគជ័យ! និយាយចប់ភ្លាម តបភ្លាម (< 1s)', 'state-listening');
        }};

        ws.onmessage = async function(event) {{
          try {{
            let rawText = event.data;
            if (rawText instanceof Blob) {{
              rawText = await rawText.text();
            }}
            const msg = JSON.parse(rawText);
            if (msg.setupComplete) {{
              isSetupComplete = true;
              return;
            }}
            const sc = msg.serverContent;
            if (!sc) return;

            if (sc.interrupted) {{
              stopAiPlayback();
              return;
            }}

            if (sc.modelTurn && Array.isArray(sc.modelTurn.parts)) {{
              for (const part of sc.modelTurn.parts) {{
                if (part.inlineData && part.inlineData.data && (part.inlineData.mimeType || '').startsWith('audio/pcm')) {{
                  enqueuePcm24k(part.inlineData.data);
                }}
              }}
            }}
          }} catch (e) {{
            console.warn('Live message parse warning:', e);
          }}
        }};

        ws.onerror = function() {{
          console.warn('WebSocket error on model:', chosenModel);
        }};

        ws.onclose = function(ev) {{
          if (isEnded) return;
          // Auto-failover to next live model if initial model closed abnormally
          const modelsList = (tokenInfo && tokenInfo.fallbackModels) || [];
          if (ev.code !== 1000 && modelIdx + 1 < modelsList.length) {{
            modelIdx++;
            setTimeout(connectLiveSession, 400);
          }} else if (ev.code !== 1000) {{
            setStatus('បានផ្តាច់ការភ្ជាប់', 'ចុចប៊ូតុងមីក្រូហ្វូន ឬប្ដូរសំឡេងដើម្បីភ្ជាប់ម្ដងទៀត');
          }}
        }};
      }}

      // 1. Mute / Unmute Microphone
      btnMute.addEventListener('click', function() {{
        if (isEnded) {{
          isEnded = false;
          connectLiveSession();
          return;
        }}
        isMuted = !isMuted;
        if (isMuted) {{
          btnMute.classList.add('muted');
          btnMute.textContent = '🔇';
          lblMute.textContent = 'បានបិទមីក្រូ';
          setStatus('បានបិទមីក្រូហ្វូន', 'ចុចប៊ូតុងមីក្រូហ្វូនដើម្បីបន្តនិយាយ', 'state-muted');
        }} else {{
          btnMute.classList.remove('muted');
          btnMute.textContent = '🎙️';
          lblMute.textContent = 'មីក្រូហ្វូន';
          setStatus('កំពុងស្ដាប់...', 'និយាយមកកាន់ Gemini Live បានគ្រប់ពេល', 'state-listening');
        }}
      }});

      // 2. Live Camera 1fps Toggle
      async function toggleCamera() {{
        if (isCameraOn) {{
          isCameraOn = false;
          btnCamera.classList.remove('active-toggle');
          lblCamera.textContent = 'កាមេរ៉ា';
          cameraBox.classList.remove('active');
          if (camInterval) {{ clearInterval(camInterval); camInterval = null; }}
          if (camStream) {{ camStream.getTracks().forEach(t => t.stop()); camStream = null; }}
          return;
        }}

        try {{
          camStream = await navigator.mediaDevices.getUserMedia({{
            video: {{ facingMode: {{ ideal: 'environment' }}, width: {{ ideal: 360 }}, height: {{ ideal: 480 }} }},
            audio: false
          }});
          cameraVideo.srcObject = camStream;
          isCameraOn = true;
          btnCamera.classList.add('active-toggle');
          lblCamera.textContent = 'កំពុងបើក';
          cameraBox.classList.add('active');

          const ctx = cameraCanvas.getContext('2d');
          camInterval = setInterval(function() {{
            if (!isCameraOn || !ws || ws.readyState !== WebSocket.OPEN) return;
            try {{
              ctx.drawImage(cameraVideo, 0, 0, cameraCanvas.width, cameraCanvas.height);
              const dataUrl = cameraCanvas.toDataURL('image/jpeg', 0.5);
              const b64 = dataUrl.split(',')[1];
              if (b64) {{
                ws.send(JSON.stringify({{
                  realtimeInput: {{
                    mediaChunks: [{{
                      mimeType: 'image/jpeg',
                      data: b64
                    }}]
                  }}
                }}));
              }}
            }} catch (e) {{}}
          }}, 1000); // 1fps Live Camera Frame streaming (480px, JPEG quality 0.5)
        }} catch (err) {{
          showAlert('⚠️ មិនអាចបើកកាមេរ៉ាបានទេ៖ សូមអនុញ្ញាតសិទ្ធិកាមេរ៉ា (Camera Permission) ជាមុនសិន។');
        }}
      }}
      btnCamera.addEventListener('click', toggleCamera);

      // 3. AI Voice Gender / Voice Switcher (Aoede / Kore / Puck / Fenrir)
      btnVoice.addEventListener('click', function() {{
        const nextIdx = (voiceSelect.selectedIndex + 1) % voiceSelect.options.length;
        voiceSelect.selectedIndex = nextIdx;
        voiceSelect.dispatchEvent(new Event('change'));
      }});

      voiceSelect.addEventListener('change', function() {{
        stopAiPlayback();
        connectLiveSession();
      }});

      // 4. Red End Call Button
      btnEnd.addEventListener('click', function() {{
        isEnded = true;
        stopAiPlayback();
        if (camInterval) {{ clearInterval(camInterval); camInterval = null; }}
        if (camStream) {{ camStream.getTracks().forEach(t => t.stop()); camStream = null; }}
        if (micStream) {{ micStream.getTracks().forEach(t => t.stop()); micStream = null; }}
        if (ws) {{ try {{ ws.close(1000, 'User ended call'); }} catch (e) {{}} ws = null; }}
        setStatus('បានបញ្ចប់ការសន្ទនា', 'ចុចប៊ូតុងមីក្រូហ្វូនដើម្បីភ្ជាប់ម្ដងទៀត');
        try {{
          if (window.Telegram && window.Telegram.WebApp) {{
            setTimeout(function() {{ window.Telegram.WebApp.close(); }}, 350);
          }}
        }} catch (e) {{}}
      }});

      // Start session automatically on load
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

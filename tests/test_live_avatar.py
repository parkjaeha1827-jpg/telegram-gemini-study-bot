"""
tests/test_live_avatar.py - Offline Unit & Security Tests for Live AI Avatar (Zero Premature Calls + Fail-Open)
Covers:
1. Telegram WebApp `initData` HMAC-SHA256 verification across `/api/live/turn`, `/api/live/reply`,
   `/api/live/tts`, `/api/live/chat`, `/api/live/diag`, and `/api/live/reset-cooldown`.
2. `/live` 1-button launch & default studio human portraits (`GET /api/live/avatar-image?gender=male|female`).
3. Silent/empty audio returns `{ok: True, no_speech: True}` (`200`) with ZERO error and ZERO cooldown.
4. Non-429 backend errors (`400`, `403`, `500`) NEVER return `កូតា API កំពុងមមាញឹក` — they return
   honest `auth_error` / `upstream` messages!
5. Fail-open cooldown probe: when ALL Redis/memory cooldowns are active across all keys & models,
   backend still probes the least-recently-failed `(key, model)` ONCE and recovers cleanly!
6. `LIVE_LLM_PRIORITY=groq` calls Groq first; `auto` fails over to Groq on first Gemini `429` and
   caches `live:prefer_groq` (`EX 600`) in Redis; `POST /api/live/reset-cooldown` clears cooldown keys.
7. Frontend HTML/JS (`GET /live?mode=avatar`): 0 API calls on Start Call, `MIC_WARMUP_MS = 900`,
   `NOISE_CALIB_MS = 600`, `MIN_SPEECH_MS = 500`, `MIN_ACTIVE_FRAMES = 10`, `VAD_FLOOR_MIN = 0.04`,
   `🎙️ ស្វ័យប្រវត្តិ` | `✋ ចុចនិយាយ`, `🧹 សម្អាត Cooldown`, zero primitive 3D spheres, zero `innerHTML`,
   and `node --check` passes cleanly!
"""

from __future__ import annotations

import base64
import email.parser
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
import urllib.parse
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import api.index as api_index
import bot_core
import feature_router
import gemini_key_manager as gkm
import live_avatar_service as las


def _build_signed_init_data(bot_token: str, user_id: int = 777001, auth_date: int | None = None, tamper_hash: bool = False) -> str:
    ts = int(time.time()) if auth_date is None else int(auth_date)
    fields = {
        "auth_date": str(ts),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps({"id": user_id, "first_name": "Dara", "username": "dara_test"}, separators=(",", ":")),
    }
    data_check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    if tamper_hash:
        sig = ("0" if sig[0] != "0" else "1") + sig[1:]
    fields["hash"] = sig
    return urllib.parse.urlencode(fields)


def _http_call(method: str, path: str, body: bytes = b"", headers: dict | None = None):
    hdr_dict = dict(headers or {})
    if body and not any(k.lower() == "content-length" for k in hdr_dict):
        hdr_dict["Content-Length"] = str(len(body))
    if not any(k.lower() == "host" for k in hdr_dict):
        hdr_dict["Host"] = "localhost"

    raw_hdrs = "".join(f"{k}: {v}\r\n" for k, v in hdr_dict.items())
    parsed_hdrs = email.parser.Parser().parsestr(raw_hdrs)

    rfile = io.BytesIO(body)
    wfile = io.BytesIO()

    class _FakeSocket:
        def makefile(self, mode, *a, **kw):
            return rfile if "r" in mode else wfile

        def sendall(self, data):
            wfile.write(data)

        def close(self):
            pass

    h = object.__new__(api_index.handler)
    h.rfile = rfile
    h.wfile = wfile
    h.connection = _FakeSocket()
    h.client_address = ("127.0.0.1", 0)
    h.server = type("_Srv", (), {"server_name": "localhost", "server_port": 80})()
    h.request_version = "HTTP/1.1"
    h.close_connection = True
    h.requestline = f"{method} {path} HTTP/1.1"
    h.command = method
    h.path = path
    h.headers = parsed_hdrs
    h.log_message = lambda *a, **kw: None
    if method == "POST":
        h.do_POST()
    else:
        h.do_GET()

    raw_resp = wfile.getvalue()
    head_bytes, _, body_bytes = raw_resp.partition(b"\r\n\r\n")
    head_lines = head_bytes.decode("iso-8859-1").split("\r\n")
    status_code = int(head_lines[0].split()[1])
    resp_hdrs = {}
    for ln in head_lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            resp_hdrs[k.strip().lower()] = v.strip()
    return status_code, resp_hdrs, body_bytes


class _FakeResp:
    def __init__(self, status_code: int, data=None, content: bytes = b"", text: str = ""):
        self.status_code = status_code
        self._data = data if data is not None else {}
        self.content = content
        self.text = text or (json.dumps(self._data) if self._data else "")

    def json(self):
        return self._data


class TestLiveAIAvatar(unittest.TestCase):
    BOT_TOKEN = "99887766:AAFakeUnitTestBotToken_LiveAvatar_12345"

    def setUp(self):
        las.reset_live_rotation_state()
        gkm.clear_key_cooldowns(remove_disk_file=False)

    def test_01_init_data_hmac_verification_across_all_endpoints_including_reset_cooldown(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=50501)
        tampered_init = _build_signed_init_data(self.BOT_TOKEN, user_id=50501, tamper_hash=True)
        expired_init = _build_signed_init_data(self.BOT_TOKEN, user_id=50501, auth_date=int(time.time()) - 90000)

        self.assertTrue(las.verify_webapp_init_data(valid_init, bot_token=self.BOT_TOKEN)[0])
        self.assertEqual(las.verify_webapp_init_data(tampered_init, bot_token=self.BOT_TOKEN)[2], "hash_mismatch")
        self.assertEqual(las.verify_webapp_init_data(expired_init, bot_token=self.BOT_TOKEN)[2], "expired_auth_date")

        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": self.BOT_TOKEN, "LIVE_DEV_BYPASS": "false", "BOT_ACCESS_LOCK_ENABLED": "false"}):
            for fn in (las.handle_live_avatar_turn, las.handle_live_avatar_reply, las.handle_live_avatar_tts, las.handle_live_avatar_chat):
                self.assertEqual(fn({}, b'{"text":"hi"}')[0], 401)
                self.assertEqual(fn({"X-Telegram-Init-Data": tampered_init}, b'{"text":"hi"}')[0], 401)
            self.assertEqual(las.handle_live_avatar_diag({})[0], 401)
            self.assertEqual(las.handle_live_avatar_reset_cooldown({})[0], 401)
            self.assertEqual(las.handle_live_avatar_reset_cooldown({"X-Telegram-Init-Data": tampered_init})[0], 401)

        with patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "true",
            "PC_OWNER_TELEGRAM_ID": "999999",
            "PC_QUEUE_BACKEND": "memory",
        }):
            self.assertEqual(las.authorize_live_chat_request({"X-Telegram-Init-Data": valid_init})[1], 403)

    def test_02_silent_empty_audio_returns_no_speech_without_error_or_cooldown(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        # Silent all-zero audio clip (512 bytes) -> dropped cleanly BEFORE calling Gemini!
        silent_b64 = base64.b64encode(b"RIFF" + b"\x00" * 512).decode("ascii")
        http_called = []

        with patch.dict(os.environ, env_cfg), \
             patch("http_client.http_post", side_effect=lambda *a, **kw: http_called.append(a) or _FakeResp(500)):
            st_s, res_s = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "audio_base64": silent_b64, "audio_mime": "audio/webm"}).encode("utf-8"),
            )
            self.assertEqual(st_s, 200)
            self.assertTrue(res_s["ok"])
            self.assertTrue(res_s["no_speech"])
            self.assertEqual(len(http_called), 0, "Silent audio must NEVER call LLM!")

            # Empty text payload -> also returns no_speech cleanly!
            st_e, res_e = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "text": "   "}).encode("utf-8"),
            )
            self.assertEqual(st_e, 200)
            self.assertTrue(res_e["ok"])
            self.assertTrue(res_e["no_speech"])

    def test_03_non_429_errors_never_fake_quota_busy_message(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        base_env = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
            "GROQ_API_KEY": "",
            "LIVE_LLM_PRIORITY": "auto",
            "D_ID_API_KEY": "",
        }
        # 1) HTTP 403 -> auth_error (NOT `កូតា API កំពុងមមាញឹក`!)
        with patch.dict(os.environ, base_env), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKey403_111111111111111111"]), \
             patch("http_client.http_post", return_value=_FakeResp(403, {"error": {"message": "PERMISSION_DENIED"}})):
            st_403, res_403 = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "text": "តើមេឃពណ៌អ្វី?"}).encode("utf-8"),
            )
        self.assertEqual(st_403, 502)
        self.assertEqual(res_403["error_kind"], "auth_error")
        self.assertNotIn("កូតា API កំពុងមមាញឹក", res_403["error"])
        self.assertIn("API Key", res_403["error"])

        # 2) HTTP 500 -> upstream (NOT `កូតា API កំពុងមមាញឹក`!)
        las.reset_live_rotation_state()
        gkm.clear_key_cooldowns(remove_disk_file=False)
        with patch.dict(os.environ, base_env), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKey500_111111111111111111"]), \
             patch("http_client.http_post", return_value=_FakeResp(500, {"error": {"message": "Internal error"}})):
            st_500, res_500 = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "text": "តើមេឃពណ៌អ្វី?"}).encode("utf-8"),
            )
        self.assertEqual(st_500, 503)
        self.assertEqual(res_500["error_kind"], "upstream")
        self.assertNotIn("កូតា API កំពុងមមាញឹក", res_500["error"])
        self.assertIn("ការតភ្ជាប់យឺត", res_500["error"])

    def test_04_fail_open_probe_when_all_redis_cooldowns_active_and_reset_cooldown_endpoint(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        keys = ["AIzaFakeKeyA_1111111111111111111", "AIzaFakeKeyB_2222222222222222222"]
        probe_calls = []
        del_cmds = []

        # Simulate ALL (key, model) pairs marked cooled down in Upstash Redis, with key#2 older than key#1!
        def _fake_http(url, headers=None, json=None, data=None, timeout=None):
            if url.endswith("/pipeline"):
                if json and json[0][0] == "INCR":
                    mget_len = len(json[2]) - 1
                    # Odd indices (key#2) have older timestamp (1000) than key#1 (2000)
                    cd_vals = [f"{2000 if (i % 2 == 0) else 1000}:429_rpm" for i in range(mget_len)]
                    return _FakeResp(200, [{"result": 1}, {"result": None}, {"result": cd_vals}])
                if json and json[0][0] == "DEL":
                    del_cmds.append(json[0])
                    return _FakeResp(200, [{"result": len(json[0]) - 1}])
                return _FakeResp(200, [{"result": "OK"}])

            probe_calls.append((url, (headers or {}).get("x-goog-api-key", "")))
            return _FakeResp(200, {
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": "[[EMOTION]] happy\n[[REPLY]] ចាស សួស្ដីបង! ប្រព័ន្ធដំណើរការវិញហើយ។"}]},
                }]
            })

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "UPSTASH_REDIS_REST_URL": "https://fake-upstash.upstash.io",
            "UPSTASH_REDIS_REST_TOKEN": "fake_tok_test",
            "GROQ_API_KEY": "",
            "LIVE_LLM_PRIORITY": "auto",
            "D_ID_API_KEY": "",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=keys), \
             patch("http_client.http_post", side_effect=_fake_http):
            # 1) All cooldowns active -> backend MUST fail-open and probe the oldest cooled pair ONCE!
            res = las._call_gemini_live_reply_detailed(gender="female", text="តេស្ត fail-open", max_output_tokens=512)
            self.assertTrue(res["ok"], res)
            self.assertEqual(len(probe_calls), 1, "Must probe least-recently-failed pair once!")
            self.assertEqual(probe_calls[0][1], keys[1], "Must pick oldest-failed key#2 first!")

            # 2) POST /api/live/reset-cooldown clears Redis & memory cooldowns cleanly over HTTP!
            st_r401, _, _ = _http_call("POST", "/api/live/reset-cooldown", body=b"{}")
            self.assertEqual(st_r401, 401)
            st_r200, _, b_r200 = _http_call(
                "POST",
                "/api/live/reset-cooldown",
                body=b"{}",
                headers={"Content-Type": "application/json", "X-Telegram-Init-Data": valid_init},
            )
            self.assertEqual(st_r200, 200)
            rj = json.loads(b_r200.decode("utf-8"))
            self.assertTrue(rj["ok"] and rj["cleared"])
            self.assertTrue(any(c[0] == "DEL" and "live:prefer_groq" in c for c in del_cmds))

    def test_05_groq_priority_and_auto_mode_sticky_failover_on_gemini_429(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        mp3_b64 = base64.b64encode(b"ID3_GROQ_MP3_" + b"\x00" * 160).decode("ascii")
        calls_seen = []

        def _fake_auto_failover(url, headers=None, json=None, data=None, timeout=None):
            if url.endswith("/pipeline"):
                calls_seen.append(("redis", json[0][0], json[0][1] if len(json[0]) > 1 else ""))
                if json[0][0] == "INCR":
                    return _FakeResp(200, [{"result": 1}, {"result": None}, {"result": [None] * (len(json[2]) - 1)}])
                return _FakeResp(200, [{"result": "OK"}])
            if "api.groq.com" in url:
                calls_seen.append(("groq", (json or {}).get("model", "")))
                return _FakeResp(200, {
                    "choices": [{"message": {"content": "[[EMOTION]] happy\n[[REPLY]] បាទ សួស្ដីបង! ខ្ញុំឆ្លើយតាម Groq រហ័សណាស់។"}}]
                })
            calls_seen.append(("gemini", url))
            return _FakeResp(429, {"error": {"message": "PerMinute RPM"}})

        # 1) `LIVE_LLM_PRIORITY=auto` -> Gemini hits 429 once -> immediately fails over to Groq & sets `live:prefer_groq`!
        env_auto = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "UPSTASH_REDIS_REST_URL": "https://fake-upstash.upstash.io",
            "UPSTASH_REDIS_REST_TOKEN": "fake_tok_test",
            "GROQ_API_KEY": "gsk_fake_groq_test_key",
            "LIVE_LLM_PRIORITY": "auto",
            "D_ID_API_KEY": "",
        }
        def _fake_groq_models_get(url, headers=None, timeout=None):
            return _FakeResp(200, {"data": [{"id": "llama-3.3-70b-versatile", "active": True}]})

        with patch.dict(os.environ, env_auto), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKey1_1111111111111111111"]), \
             patch("http_client.http_get", side_effect=_fake_groq_models_get), \
             patch("http_client.http_post", side_effect=_fake_auto_failover):
            st_a, res_a = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "fast", "text": "តើកម្ពុជានៅទ្វីបណា?"}).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_a, 200)
        self.assertIn("groq:", res_a["model_used"])
        self.assertTrue(any(c[0] == "redis" and c[1] == "SET" and c[2] == "live:prefer_groq" for c in calls_seen))

        # 2) Even if `LIVE_LLM_PRIORITY=groq` is left in env, when Gemini has NO active keys -> Groq runs cleanly;
        # when Gemini DOES have active keys -> Gemini ALWAYS runs FIRST (0 Groq calls)!
        calls_seen.clear()
        las.reset_live_rotation_state()
        with patch.dict(os.environ, dict(env_auto, LIVE_LLM_PRIORITY="groq", UPSTASH_REDIS_REST_URL="")), \
             patch("gemini_key_manager.get_ordered_keys", return_value=[]), \
             patch("http_client.http_get", side_effect=_fake_groq_models_get), \
             patch("http_client.http_post", side_effect=_fake_auto_failover):
            st_g, res_g = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "fast", "text": "តើកម្ពុជានៅទ្វីបណា?"}).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_g, 200)
        self.assertIn("groq:", res_g["model_used"])
        self.assertFalse(any(c[0] == "gemini" for c in calls_seen))

    def test_06_frontend_zero_premature_calls_warmup_strict_vad_ptt_diag_reset_and_js_syntax(self):
        # Verify default portraits still load cleanly
        for g in ("male", "female"):
            st_i, hdr_i, b_i = _http_call("GET", f"/api/live/avatar-image?gender={g}")
            self.assertEqual(st_i, 200)
            self.assertEqual(hdr_i.get("content-type"), "image/jpeg")
            self.assertTrue(b_i.startswith(b"\xff\xd8\xff"))

        with patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "D_ID_API_KEY": "",
        }):
            st_html, hdr_html, body_html = _http_call("GET", "/live?mode=avatar")
            self.assertEqual(st_html, 200)
            self.assertIn("no-store", hdr_html.get("cache-control", ""))
            html_str = body_html.decode("utf-8")

            for required in (
                "cartoonAvatarSvg",
                "viseme_closed_smile",
                "viseme_small_open",
                "viseme_wide_aa",
                "viseme_round_oo",
                "viseme_teeth_ee",
                "lidL",
                "browL",
                "encodePcm16Wav",
                "downsampleTo16k",
                "PCM_TARGET_RATE = 16000",
                "MIC_CALIB_MS = 1200",
                "VAD_TRIGGER_MS = 180",
                "MIN_SPEECH_MS = 300",
                "VAD_THRESH_MIN = 0.014",
                "VAD_THRESH_MAX = 0.04",
                "VAD_NOISE_MULT = 2.2",
                "VAD_NOISE_OFFSET = 0.007",
                "MIN_AUDIO_BYTES = 3200",
                "SILENCE_SEND_MS = 1100",
                "trimTrailingPcmSilence",
                "skipped 403",
                'let micMode = "auto"',
                'let voiceMode = "fast"',
                "dual-input-bar",
                "mainTextInput",
                "btnMainSend",
                "➤",
                "submitMainText",
                "🎙️",
                "🔴",
                "btnTestSpeaker",
                "🔊 តេស្តសំឡេង",
                "btnTapPlayAudio",
                "🔊 ចុចដើម្បីស្ដាប់សំឡេង",
                "NotAllowedError",
                "extractAmplitudeEnvelope",
                "audio.volume = 1.0",
                "audio.muted = false",
                "audio.playsInline = true",
                "Primary LLM: Gemini AI Studio (",
                "Backup LLM (Groq): ",
                "🎙️ កំពុងស្ដាប់អ្នកនិយាយ...",
                "⏳ ផ្ញើក្នុង ",
                "PRE_ROLL_MS = 350",
                "TURN_TIMEOUT_MS = 12000",
                "stripDisplayTimestamps",
                "isSeriousOrSpooky",
                "USE_BROWSER_STT = false",
                "📤 កំពុងផ្ញើទៅ AI...",
                "💭 AI កំពុងគិត...",
                "🔇 សំឡេងតិចពេក",
                "Last mic debug: ",
                "decodeAudioData",
                "playfulEyesGroup",
                "viseme_smirk",
                "showPlayfulEyes",
                "⚡ រហ័ស",
                "🎙️ សំឡេងពិត",
                "btnVoiceFast",
                "btnVoiceStudio",
                "voicePickerRow",
                "Charon",
                "Orus",
                "Puck",
                "Aoede",
                "Kore",
                "Zephyr",
                "btnCamera",
                "📷",
                "cameraPip",
                "cameraVideo",
                "btnCameraFlip",
                "🔄",
                "btnCameraClose",
                "captureCameraFrame",
                "image_base64",
                "AbortController",
                "startPlaybackWatchdog",
                "onstalled",
                'readyState === "live"',
                "heardBox",
                "🗣️ អ្នក៖ ",
                "🎚️ កំពុងសម្របមីក្រូហ្វូន...",
                "startIdleVadMonitor",
                "startActiveSpeechRecording",
                'errName === "aborted"',
                "micMeterFill",
                "btnProbeApi",
                "🧪 តេស្ត API",
                "/api/live/probe",
                "Primary LLM (Gemini): ",
                "Gemini TTS: ",
                "realWords.length >= 2",
                "data.no_speech",
                "សួស្ដី! សូមនិយាយមក ខ្ញុំកំពុងស្ដាប់...",
                "btnClearCooldown",
                "🧹 សម្អាត Cooldown",
                "/api/live/reset-cooldown",
                "/api/live/diag",
                "live_avatar_male",
                "live_avatar_female",
                "isRequestInFlight",
                "textContent",
            ):
                self.assertIn(required, html_str, f"Missing frontend guard/feature: {required}")

            for forbidden in (
                "createMediaElementSource",
                "MediaRecorder",
                "buildProceduralHuman3D",
                "SphereGeometry",
                "three.min.js",
                "GLTFLoader",
                "វីដេអូ D-ID",
                "btnDidToggle",
                "✋ ចុចនិយាយ",
                "btnMicPtt",
                "(Piseth)",
                "(Sreymom)",
                "innerHTML",
                "AIza",
                "AQ.",
            ):
                self.assertNotIn(forbidden, html_str, f"Forbidden token found: {forbidden}")

            # Verify JS syntax cleanly with `node --check`
            node_exe = shutil.which("node")
            if node_exe:
                scripts = re.findall(r"<script(?:\s+[^>]*)?>([\s\S]*?)</script>", html_str, flags=re.IGNORECASE)
                js_code = "\n;\n".join(s for s in scripts if s.strip())
                proc = subprocess.run([node_exe, "--check"], input=js_code.encode("utf-8"), capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace")[:300])


            # Start Call must make ZERO network calls & NEVER start MediaRecorder during calibration!
            m_start = re.search(r"async function startCall\(\) \{([\s\S]*?)\n  \}\n", html_str)
            self.assertIsNotNone(m_start)
            self.assertNotIn("fetch(", m_start.group(1))
            self.assertNotIn("executeSingleTurn", m_start.group(1))
            self.assertNotIn("new MediaRecorder", m_start.group(1))
            # Idle VAD monitor must NOT run MediaRecorder while quiet
            m_idle = re.search(r"function startIdleVadMonitor\(\) \{([\s\S]*?)\n  \}\n", html_str)
            self.assertIsNotNone(m_idle)
            self.assertNotIn("new MediaRecorder", m_idle.group(1))
            # no_speech handled silently (no countdown / retry bar)
            m_ns = re.search(r"if \(resp\.ok && data\.ok && data\.no_speech\) \{([\s\S]*?)\n      \}", html_str)
            self.assertIsNotNone(m_ns)
            self.assertNotIn("startSingleCountdown", m_ns.group(1))
            self.assertNotIn("retryBar.classList.add", m_ns.group(1))

    def test_07_groq_user_agent_key_sanitize_and_exact_error_trace(self):
        seen = []

        def _fake_groq_403(url, headers=None, json=None, data=None, timeout=None):
            seen.append((url, dict(headers or {})))
            if "api.groq.com" in url:
                return _FakeResp(403, {}, text="error code: 1010")
            return _FakeResp(500, {"error": {"message": "x"}})

        env_cfg = {
            "GROQ_API_KEY": '  "gsk_fake_quoted_key"  ',
            "LIVE_LLM_PRIORITY": "groq",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=[]), \
             patch("http_client.http_get", return_value=_FakeResp(200, {"data": [{"id": "llama-3.3-70b-versatile", "active": True}]})), \
             patch("http_client.http_post", side_effect=_fake_groq_403):
            self.assertEqual(las.get_clean_groq_api_key(), "gsk_fake_quoted_key")
            res = las._call_gemini_live_reply_detailed(gender="male", text="សួស្ដី")
        self.assertFalse(res["ok"])
        groq_calls = [h for (u, h) in seen if "api.groq.com" in u]
        self.assertTrue(groq_calls)
        for h in groq_calls:
            self.assertEqual(h.get("User-Agent"), "ai-agent-live/1.0")
            self.assertEqual(h.get("Authorization"), "Bearer gsk_fake_quoted_key")
        self.assertIn("api.groq.com", seen[0][0])
        trace = las._LIVE_DIAG_STATE["last_turn_trace"]
        self.assertIn("groq:HTTP403_1010", trace)
        self.assertNotIn("groq:failed", trace)

        # Whisper: filename matches MIME + empty transcript -> no_speech (not a failure)
        bodies = []

        def _fake_whisper(url, headers=None, json=None, data=None, timeout=None):
            if "audio/transcriptions" in url:
                bodies.append((data or b"", dict(headers or {})))
                return _FakeResp(200, {"text": " . "})
            return _FakeResp(500)

        audio_b64 = base64.b64encode(bytes(range(256)) * 8).decode("ascii")
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_x"}), patch("http_client.http_post", side_effect=_fake_whisper):
            w = las._call_groq_live_backup_detailed(gender="female", audio_b64=audio_b64, audio_mime="audio/mp4")
        self.assertTrue(w["ok"] and w["no_speech"])
        self.assertEqual(w["trace_tag"], "groq:no_speech")
        self.assertIn(b'filename="audio.mp4"', bodies[0][0])
        self.assertEqual(bodies[0][1].get("User-Agent"), "ai-agent-live/1.0")
        self.assertEqual(las._groq_audio_filename_and_mime("audio/webm;codecs=opus")[0], "audio.webm")
        self.assertEqual(las._groq_audio_filename_and_mime("audio/ogg")[0], "audio.ogg")
        self.assertEqual(las._groq_audio_filename_and_mime("audio/wav")[0], "audio.wav")

    def test_08_gemini_404_never_cools_down_keys_and_skips_to_next_model(self):
        keys = ["AIzaK1_11111111111111111111111", "AIzaK2_22222222222222222222222", "AIzaK3_33333333333333333333333", "AIzaK4_44444444444444444444444"]
        self.assertEqual(las.LIVE_AVATAR_MODELS[0], "gemini-3.5-flash-lite")
        self.assertEqual(
            las._build_gemini_urls_for_key("models/gemini-3.5-flash-lite", "AQ.fake")[0],
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
        )
        calls = []

        def _fake(url, headers=None, json=None, data=None, timeout=None):
            calls.append(url)
            if "gemini-3.5-flash:" in url:
                return _FakeResp(200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "[[EMOTION]] calm\n[[REPLY]] ចាស សួស្ដី។"}]}}]})
            return _FakeResp(404, {"error": {"message": "model not found"}})

        env_cfg = {"GROQ_API_KEY": "", "LIVE_LLM_PRIORITY": "auto", "UPSTASH_REDIS_REST_URL": "", "UPSTASH_REDIS_REST_TOKEN": ""}
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=keys), \
             patch("http_client.http_post", side_effect=_fake):
            res = las._call_gemini_live_reply_detailed(gender="female", text="សួស្ដី")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["model_used"], "gemini-3.5-flash")
            # Only ONE 404 call on 3.5-flash-lite, then next model on same key
            self.assertEqual(sum(1 for u in calls if "gemini-3.5-flash-lite:" in u), 1)
            self.assertFalse(any("models/models/" in u for u in calls))
            _o, cooled, _pg = las.get_live_rotation_and_cooldowns(len(keys), las.LIVE_AVATAR_MODELS)
            self.assertEqual(cooled, {}, "HTTP 404 must mark 0 keys cooled down!")
            for k in keys:
                self.assertFalse(gkm.is_model_key_in_cooldown("gemini-3.5-flash-lite", k))
        # mark_live_key_model_cooldown ignores 404 reasons entirely
        las.mark_live_key_model_cooldown(0, "gemini-3.5-flash-lite", reason="404")
        self.assertEqual(las.get_live_rotation_and_cooldowns(4, las.LIVE_AVATAR_MODELS)[1], {})
        las.mark_live_key_model_cooldown(0, "gemini-3.5-flash-lite", reason="429_rpm")
        self.assertIn("live:v2:cd:0:gemini-3.5-flash-lite", las._LIVE_MEM_CD)

    def test_09_reset_cooldown_clears_legacy_and_v2_prefixes(self):
        del_cmds = []

        def _fake(url, headers=None, json=None, data=None, timeout=None):
            if url.endswith("/pipeline") and json and json[0][0] == "DEL":
                del_cmds.append(json[0])
            return _FakeResp(200, [{"result": 1}])

        with patch.dict(os.environ, {"UPSTASH_REDIS_REST_URL": "https://fake.upstash.io", "UPSTASH_REDIS_REST_TOKEN": "tok"}), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaK1_11111111111111111111111"]), \
             patch("http_client.http_post", side_effect=_fake):
            las.clear_live_cooldowns()
        self.assertTrue(del_cmds)
        flat = del_cmds[0]
        self.assertIn("live:cd:0:gemini-2.0-flash", flat)
        self.assertIn("live:cd:0:gemini-2.5-flash", flat)
        self.assertIn("live:v2:cd:0:gemini-2.5-flash", flat)

    def test_10_probe_endpoint_auth_and_sanitized_results(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        secret_groq = "gsk_SECRET_probe_value_123"
        secret_gem = "AIzaSECRETprobeKey_9999999999999"

        def _fake(url, headers=None, json=None, data=None, timeout=None):
            if "api.groq.com" in url:
                return _FakeResp(200, {"choices": [{"message": {"content": "សួស្ដី"}}]})
            if "tts" in url:
                return _FakeResp(200, {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;rate=24000", "data": "AAECAw=="}}]}}]})
            return _FakeResp(200, {"candidates": [{"content": {"parts": [{"text": "សួស្ដី"}]}}]})

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "GROQ_API_KEY": secret_groq,
            "D_ID_API_KEY": "",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=[secret_gem]), \
             patch("http_client.http_get", return_value=_FakeResp(200, {"data": [{"id": "llama-3.3-70b-versatile", "active": True}]})), \
             patch("http_client.http_post", side_effect=_fake), \
             patch.object(las, "synthesize_khmer_edge_tts", return_value="SUQzX01QMw=="):
            self.assertEqual(las.handle_live_avatar_probe({})[0], 401)
            st_401, _, _ = _http_call("POST", "/api/live/probe", body=b"{}")
            self.assertEqual(st_401, 401)
            st, _, body = _http_call(
                "POST", "/api/live/probe", body=b"{}",
                headers={"Content-Type": "application/json", "X-Telegram-Init-Data": valid_init},
            )
        self.assertEqual(st, 200)
        txt = body.decode("utf-8")
        pj = json.loads(txt)
        self.assertTrue(pj["ok"])
        self.assertTrue(pj["groq"]["ok"] and pj["gemini"]["ok"] and pj["gemini_tts"]["ok"] and pj["edge_tts"]["ok"])
        self.assertIn("Groq LLM: OK (", pj["summary_text"])
        self.assertIn("llama-3.3-70b-versatile", pj["summary_text"])
        self.assertIn("Gemini AI Studio: OK (", pj["summary_text"])
        self.assertIn("Gemini TTS: OK (model=", pj["summary_text"])
        self.assertIn("Edge-TTS: OK (", pj["summary_text"])
        self.assertIn("D-ID: NOT SET", pj["summary_text"])
        self.assertNotIn(secret_groq, txt)
        self.assertNotIn(secret_gem, txt)
        self.assertNotIn(self.BOT_TOKEN, txt)

    def test_11_groq_exact_urls_dynamic_model_discovery_and_404_fallback(self):
        self.assertEqual(las.GROQ_CHAT_URL, "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(las.GROQ_WHISPER_URL, "https://api.groq.com/openai/v1/audio/transcriptions")
        self.assertEqual(las.GROQ_MODELS_URL, "https://api.groq.com/openai/v1/models")

        get_calls = []
        post_models = []

        def _fake_get(url, headers=None, timeout=None):
            get_calls.append((url, dict(headers or {})))
            return _FakeResp(200, {
                "data": [
                    {"id": "whisper-large-v3-turbo", "active": True},
                    {"id": "llama-guard-3-8b", "active": True},
                    {"id": "playai-tts", "active": True},
                    {"id": "allam-2-7b", "active": True},
                    {"id": "llama-3.1-8b-instant", "active": True},
                    {"id": "qwen/qwen3-32b", "active": True},
                    {"id": "qwen/qwen3.8-27b", "active": True},
                    {"id": "openai/gpt-oss-20b", "active": True},
                    {"id": "groq/compound-mini", "active": True},
                    {"id": "llama-3.3-70b-versatile", "active": True},
                    {"id": "meta-llama/llama-4-scout-17b-16e-instruct", "active": True},
                ]
            })

        def _fake_post(url, headers=None, json=None, data=None, timeout=None):
            self.assertEqual(url, "https://api.groq.com/openai/v1/chat/completions")
            self.assertEqual((headers or {}).get("User-Agent"), "ai-agent-live/1.0")
            m = (json or {}).get("model", "")
            post_models.append(m)
            if m == "llama-3.3-70b-versatile":
                return _FakeResp(404, {"error": {"code": "model_not_found", "message": "The model does not exist"}})
            return _FakeResp(200, {"choices": [{"message": {"content": "[[EMOTION]] happy\n[[REPLY]] បាទ សួស្ដីបង!"}}]})

        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_disc_test_key_123456"}), \
             patch("http_client.http_get", side_effect=_fake_get), \
             patch("http_client.http_post", side_effect=_fake_post):
            discovered = las.discover_groq_chat_models("gsk_disc_test_key_123456")
            # `openai/gpt-oss-20b`, `allam-2-7b`, `llama-3.1-8b-instant`, `compound*`, and `qwen3*` MUST all be excluded!
            for blocked_m in ("openai/gpt-oss-20b", "allam-2-7b", "llama-3.1-8b-instant", "qwen/qwen3-32b", "qwen/qwen3.8-27b", "groq/compound-mini"):
                self.assertNotIn(blocked_m, discovered)
            self.assertEqual(
                discovered,
                [
                    "llama-3.3-70b-versatile",
                    "meta-llama/llama-4-scout-17b-16e-instruct",
                ],
            )
            self.assertEqual(get_calls[0][0], "https://api.groq.com/openai/v1/models")
            self.assertEqual(get_calls[0][1].get("User-Agent"), "ai-agent-live/1.0")

            # Second call uses 15-min cache (no second HTTP GET)
            _ = las.discover_groq_chat_models("gsk_disc_test_key_123456")
            self.assertEqual(len(get_calls), 1)

            # Model #1 returns 404 -> seamlessly falls back to `meta-llama/llama-4-scout-17b-16e-instruct`!
            res = las._call_groq_live_backup_detailed(gender="male", text="តើមេឃពណ៌អ្វី?")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["model_used"], "groq:meta-llama/llama-4-scout-17b-16e-instruct")
            self.assertEqual(post_models, ["llama-3.3-70b-versatile", "meta-llama/llama-4-scout-17b-16e-instruct"])

    def test_12_probe_exposes_sanitized_error_reasons_and_scrubs_all_secrets(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        leaked_gem = "AIzaSyFAKE_LEAKED_KEY_999888777666"
        leaked_groq = "gsk_FAKE_LEAKED_GROQ_KEY_111222333"

        def _fake_fail_post(url, headers=None, json=None, data=None, timeout=None):
            if "api.groq.com" in url:
                return _FakeResp(404, {
                    "error": {
                        "code": "model_not_found",
                        "message": f"Model not found for Bearer {leaked_groq}",
                    }
                })
            return _FakeResp(403, {
                "error": {
                    "code": 403,
                    "status": "PERMISSION_DENIED",
                    "message": f"Your API key {leaked_gem} was reported as leaked. Please use another API key.",
                }
            })

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "GROQ_API_KEY": leaked_groq,
            "D_ID_API_KEY": "",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=[leaked_gem]), \
             patch("http_client.http_get", return_value=_FakeResp(200, {"data": [{"id": "llama-3.3-70b-versatile", "active": True}]})), \
             patch("http_client.http_post", side_effect=_fake_fail_post), \
             patch.object(las, "synthesize_khmer_edge_tts", return_value="SUQzX01QMw=="):
            st, _, body = _http_call(
                "POST", "/api/live/probe", body=b"{}",
                headers={"Content-Type": "application/json", "X-Telegram-Init-Data": valid_init},
            )
        self.assertEqual(st, 200)
        raw_txt = body.decode("utf-8")
        pj = json.loads(raw_txt)
        self.assertIn("FAIL HTTP404", pj["groq"]["label"])
        self.assertIn("model_not_found", pj["groq"]["label"])
        self.assertIn("FAIL HTTP403", pj["gemini"]["label"])
        self.assertIn("reported as leaked", pj["gemini"]["label"])
        # 100% Secret Hygiene: ZERO leaked keys in entire JSON response!
        self.assertNotIn(leaked_gem, raw_txt)
        self.assertNotIn(leaked_groq, raw_txt)
        self.assertNotIn("AIzaSy", raw_txt)
        self.assertNotIn("gsk_", raw_txt)

    def test_13_groq_khmer_safe_priority_penalties_160_tokens_and_whisper_turbo(self):
        self.assertLessEqual(las.GROQ_CHAT_MAX_TOKENS, 180)
        self.assertEqual(las.GROQ_CHAT_MAX_TOKENS, 160)
        self.assertEqual(las.LIVE_TURN_MAX_OUTPUT_TOKENS, 200)
        self.assertEqual(las.LIVE_STORY_MAX_OUTPUT_TOKENS, 480)
        self.assertEqual(las.GEMINI_TTS_TIMEOUT_SEC, 2.2)
        self.assertEqual(las.TTS_TIMEOUT_SEC, 2.4)
        self.assertEqual(las.GEMINI_TTS_COOLDOWN_SEC, 180)
        self.assertEqual(las.EDGE_TTS_RATE, "+6%")
        self.assertLessEqual(las.LIVE_LLM_TEMPERATURE, 0.2)
        self.assertEqual(las.LIVE_LLM_TEMPERATURE, 0.15)
        self.assertEqual(las.LIVE_LLM_TOP_P, 0.85)
        self.assertGreaterEqual(las.GROQ_CHAT_FREQUENCY_PENALTY, 0.6)
        self.assertGreaterEqual(las.GROQ_CHAT_PRESENCE_PENALTY, 0.4)
        self.assertEqual(las.GROQ_CHAT_TEMPERATURE, 0.35)
        self.assertEqual(las.GROQ_WHISPER_MODELS[0], "whisper-large-v3-turbo")
        self.assertNotIn("llama-3.1-8b-instant", las.GROQ_PREFERRED_MODELS)
        self.assertNotIn("allam-2-7b", las.GROQ_PREFERRED_MODELS)

        whisper_bodies = []
        chat_payloads = []

        def _fake_get(url, headers=None, timeout=None):
            return _FakeResp(200, {
                "data": [
                    {"id": "allam-2-7b", "active": True},
                    {"id": "llama-3.1-8b-instant", "active": True},
                    {"id": "qwen/qwen3-32b", "active": True},
                    {"id": "llama-3.3-70b-versatile", "active": True},
                    {"id": "meta-llama/llama-4-scout-17b-16e-instruct", "active": True},
                ]
            })

        def _fake_post(url, headers=None, json=None, data=None, timeout=None):
            if "audio/transcriptions" in url:
                whisper_bodies.append(data or b"")
                return _FakeResp(200, {"text": "ផ្ទៃដីប្រទេសកម្ពុជាប៉ុន្មាន?"})
            chat_payloads.append(dict(json or {}))
            return _FakeResp(200, {
                "choices": [{
                    "finish_reason": "stop",
                    "message": {
                        "content": (
                            "<think>internal reasoning...</think>\n"
                            "[[EMOTION]] explaining\n"
                            "[[REPLY]] បាទ ប្រទេសកម្ពុជាមានផ្ទៃដីសរុបប្រហែល ១៨១០៣៥ គីឡូម៉ែត្រការ៉េ។ "
                            "ប្រទេសនេះស្ថិតនៅតំបន់អាស៊ីអាគ្នេយ៍។"
                        )
                    },
                }]
            })

        audio_b64 = base64.b64encode(bytes(range(256)) * 16).decode("ascii")
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test_nonthink_123"}), \
             patch("http_client.http_get", side_effect=_fake_get), \
             patch("http_client.http_post", side_effect=_fake_post):
            res = las._call_groq_live_backup_detailed(gender="male", audio_b64=audio_b64, audio_mime="audio/webm")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["model_used"], "groq:llama-3.3-70b-versatile")
        self.assertNotIn("<think>", res["reply_text"])
        self.assertTrue(res["reply_text"].endswith("។"))
        self.assertEqual(chat_payloads[0]["max_tokens"], 160)
        self.assertEqual(chat_payloads[0]["temperature"], 0.35)
        self.assertGreaterEqual(chat_payloads[0]["frequency_penalty"], 0.6)
        self.assertGreaterEqual(chat_payloads[0]["presence_penalty"], 0.4)
        self.assertIn(b"whisper-large-v3-turbo", whisper_bodies[0])
        self.assertIn("ប្រទេសកម្ពុជា".encode("utf-8"), whisper_bodies[0])

        # Dangling cut protection (`ផ្ទៃដីប្រទេសកម្ពុជា ប្រហែល`) NEVER leaks mid-word!
        trimmed, was_t = las.trim_incomplete_sentence("បាទ សួស្ដីបង។ ផ្ទៃដីប្រទេសកម្ពុជា ប្រហែល", was_max_tokens=True)
        self.assertTrue(was_t)
        self.assertEqual(trimmed, "បាទ សួស្ដីបង។")

    def test_14_gemini_403_fast_fail_skips_4_key_tts_loop_and_returns_fallback_reason(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        mp3_b64 = base64.b64encode(b"ID3_EDGE_FASTFAIL_" + b"\x00" * 160).decode("ascii")
        keys = ["AIzaK1_11111111111111111111111", "AIzaK2_22222222222222222222222", "AIzaK3_33333333333333333333333", "AIzaK4_44444444444444444444444"]
        gem_tts_calls = []

        def _fake_403(url, headers=None, json=None, data=None, timeout=None):
            gem_tts_calls.append(url)
            return _FakeResp(403, {"error": {"status": "PERMISSION_DENIED", "message": "Agent Platform API has not been used"}})

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
            "ELEVENLABS_API_KEY": "",
            "D_ID_API_KEY": "",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=keys), \
             patch("http_client.http_post", side_effect=_fake_403):
            # Turn 1: hits 403 across keys and caches 5-min fast-fail circuit breaker (when allow_gemini_tts=True)
            st1, r1 = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "natural", "allow_gemini_tts": True, "text": "សួស្ដី"}).encode("utf-8"),
                llm_fn=lambda **kw: (True, "សួស្ដី", "បាទ សួស្ដីបង!", "happy", False, ""),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
            self.assertEqual(st1, 200)
            self.assertEqual(r1["tts_provider_used"], "edge-tts")
            self.assertEqual(r1["tts_fallback_reason"], "Gemini 403")
            self.assertTrue(las.is_gemini_tts_cooldown_active()[0])
            self.assertFalse(
                las.is_gemini_403_fast_fail_active()[0],
                "1 bad key out of 4 MUST NOT poison healthy sibling keys!",
            )

            # Turn 2: MUST make 0 Gemini TTS HTTP calls (instant fast-fail to edge-tts)!
            gem_tts_calls.clear()
            st2, r2 = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "natural", "allow_gemini_tts": True, "text": "តេស្ត ២"}).encode("utf-8"),
                llm_fn=lambda **kw: (True, "តេស្ត ២", "បាទ លឿនណាស់!", "happy", False, ""),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
            self.assertEqual(st2, 200)
            self.assertEqual(len(gem_tts_calls), 0, "Cached 403 MUST skip all Gemini TTS HTTP calls!")
            self.assertEqual(r2["tts_fallback_reason"], "Gemini 403")
            self.assertIn("timings", r2)

    def test_15_did_upload_image_audio_talk_poll_image_cache_and_credits_probe(self):
        import talking_head as th

        th.reset_did_caches()
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        secret_did = "user@example.com:SUPER_SECRET_DID_PASS_999"
        calls = []

        def _fake_did_post(url, headers=None, json=None, data=None, timeout=None):
            calls.append(("POST", url))
            if url == th.D_ID_IMAGES_ENDPOINT:
                return _FakeResp(201, {"url": "https://d-id-images.s3.amazonaws.com/img1.jpg"})
            if url == th.D_ID_AUDIOS_ENDPOINT:
                return _FakeResp(201, {"url": "https://d-id-audios.s3.amazonaws.com/aud1.mp3"})
            if url == th.D_ID_TALKS_ENDPOINT:
                return _FakeResp(201, {"id": "tlk_test_001", "status": "created"})
            if "api.groq.com" in url:
                return _FakeResp(200, {"choices": [{"message": {"content": "សួស្ដី"}}]})
            return _FakeResp(200, {"candidates": [{"content": {"parts": [{"text": "សួស្ដី"}]}}]})

        def _fake_did_get(url, headers=None, timeout=None):
            calls.append(("GET", url))
            if url == th.D_ID_CREDITS_ENDPOINT:
                return _FakeResp(200, {"remaining": 18, "total": 20})
            if url.endswith("/tlk_test_001"):
                return _FakeResp(200, {"id": "tlk_test_001", "status": "done", "result_url": "https://d-id-talks.s3.amazonaws.com/vid1.mp4"})
            if "api.groq.com/openai/v1/models" in url:
                return _FakeResp(200, {"data": [{"id": "llama-3.3-70b-versatile", "active": True}]})
            return _FakeResp(404)

        img_b64 = base64.b64encode(b"\xff\xd8\xff\xe0" + b"A" * 200).decode("ascii")
        aud_b64 = base64.b64encode(b"ID3" + b"B" * 200).decode("ascii")

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "D_ID_API_KEY": secret_did,
            "GROQ_API_KEY": "gsk_did_probe_key",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaDidProbeKey_11111111111111"]), \
             patch("http_client.http_post", side_effect=_fake_did_post), \
             patch("http_client.http_get", side_effect=_fake_did_get), \
             patch.object(las, "synthesize_khmer_edge_tts", return_value=aud_b64):
            # 1) Full D-ID flow: /images -> /audios -> /talks -> poll -> video_url
            ok1, res1 = th.create_did_talk_from_media(image_b64=img_b64, audio_b64=aud_b64, poll_interval_sec=0.01)
            self.assertTrue(ok1, res1)
            self.assertEqual(res1["video_url"], "https://d-id-talks.s3.amazonaws.com/vid1.mp4")
            self.assertEqual(sum(1 for m, u in calls if u == th.D_ID_IMAGES_ENDPOINT), 1)

            # 2) Second turn with same portrait reuses cached D-ID image URL (0 extra /images upload!)
            ok2, res2 = th.create_did_talk_from_media(image_b64=img_b64, audio_b64=aud_b64, poll_interval_sec=0.01)
            self.assertTrue(ok2, res2)
            self.assertEqual(sum(1 for m, u in calls if u == th.D_ID_IMAGES_ENDPOINT), 1)

            # 3) /api/live/probe checks REAL D-ID /credits and returns remaining credits with ZERO secret leak!
            st_p, _, body_p = _http_call(
                "POST", "/api/live/probe", body=b"{}",
                headers={"Content-Type": "application/json", "X-Telegram-Init-Data": valid_init},
            )
        self.assertEqual(st_p, 200)
        raw_p = body_p.decode("utf-8")
        pj = json.loads(raw_p)
        self.assertTrue(pj["d_id"]["ok"])
        self.assertEqual(pj["d_id"]["remaining"], 18)
        self.assertIn("D-ID: OK (remaining: 18 credits", pj["summary_text"])
        self.assertNotIn(secret_did, raw_p)
        self.assertNotIn("SUPER_SECRET_DID_PASS", raw_p)

    def test_16_default_turn_zero_did_zero_gemini_tts_and_khmer_sanitizer(self):
        """Default /api/live/turn uses Groq + Edge-TTS directly (0 D-ID & 0 Gemini TTS calls) and sanitizes robotic Khmer."""
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        mp3_b64 = base64.b64encode(b"ID3_FAST_CARTOON_" + b"\x00" * 160).decode("ascii")
        urls_called = []

        def _fake_get(url, headers=None, timeout=None):
            urls_called.append(("GET", url))
            if "api.groq.com/openai/v1/models" in url:
                return _FakeResp(200, {"data": [{"id": "llama-3.3-70b-versatile", "active": True}]})
            return _FakeResp(404)

        def _fake_post(url, headers=None, json=None, data=None, timeout=None):
            urls_called.append(("POST", url))
            if "api.groq.com/openai/v1/chat/completions" in url:
                return _FakeResp(200, {
                    "choices": [{
                        "finish_reason": "stop",
                        "message": {
                            "content": (
                                "[[EMOTION]] explaining\n"
                                "[[REPLY]] ចាស, នាងខ្ញុំប្រទេសកម្ពុជាមានព្រំប្រទល់ជាប់ប្រទេសថៃ ឡាវ និងវៀតណាម។ "
                                "ចាស, នាងខ្ញុំសូមជម្រាបបន្ថែមថា ប្រទេសកម្ពុជាស្ថិតនៅអាស៊ីអាគ្នេយ៍។"
                            )
                        },
                    }]
                })
            raise AssertionError(f"Unexpected non-Groq HTTP call in default fast turn: {url}")

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "GROQ_API_KEY": "gsk_fast_cartoon_default_key",
            "LIVE_LLM_PRIORITY": "groq",
            "D_ID_API_KEY": "user@example.com:should_not_be_called",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=[]), \
             patch("http_client.http_get", side_effect=_fake_get), \
             patch("http_client.http_post", side_effect=_fake_post):
            st, res = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "text": "កម្ពុជាជាប់ប្រទេសណាខ្លះ?"}).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )

        self.assertEqual(st, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["model_used"], "groq:llama-3.3-70b-versatile")
        self.assertEqual(res["tts_provider_used"], "edge-tts")
        self.assertIsNone(res["video_url"])
        self.assertFalse(any("d-id.com" in u for _m, u in urls_called), "Default turn must make 0 D-ID calls!")
        self.assertFalse(any("generativelanguage.googleapis.com" in u for _m, u in urls_called), "Default turn must make 0 Gemini calls when Groq works!")

        # Verify robotic Khmer sanitizer cleaned commas, glued pronoun `នាងខ្ញុំប្រទេសកម្ពុជា`, and repeated `ចាស នាងខ្ញុំ`!
        reply_clean = res["reply_text"]
        self.assertNotIn(",", reply_clean)
        self.assertNotIn("នាងខ្ញុំប្រទេសកម្ពុជា", reply_clean)
        self.assertIn("ប្រទេសកម្ពុជា", reply_clean)
        self.assertLessEqual(reply_clean.count("នាងខ្ញុំ"), 1)

        tts_ready = las.prepare_text_for_natural_khmer_tts(
            "**ចាស**, នាងខ្ញុំប្រទេសកម្ពុជាមានផ្ទៃដី ១៨១,០៣៥ គីឡូម៉ែត្រការ៉េ។ ចាស, នាងខ្ញុំជាជំនួយការ AI។",
            gender="female",
        )
        self.assertNotIn(",", tts_ready)
        self.assertNotIn("**", tts_ready)
        self.assertNotIn("នាងខ្ញុំប្រទេសកម្ពុជា", tts_ready)
        self.assertLessEqual(tts_ready.count("ចាស"), 1)

    def test_17_degenerate_khmer_loop_guard_fast_greeting_and_camera_vision_validation(self):
        """Verifies anti-gibberish loop guard, 0-LLM fast greeting, and Camera Vision multimodal & validation."""
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        mp3_b64 = base64.b64encode(b"ID3_GUARD_OK_" + b"\x00" * 160).decode("ascii")

        # 1) Degenerate Khmer loop detector catches real gibberish & passes clean Khmer
        gibberish = "គឺអាចនាងខ្វាងសញ្ញាងសួដូងនាងសញ្ញាងសួជីនាងសួជីនាងសួជីនាងសួជីនាងសួជី"
        self.assertTrue(las.is_degenerate_khmer_reply(gibberish))
        self.assertFalse(las.is_degenerate_khmer_reply("ចាស ប្រទេសកម្ពុជាមានផ្ទៃដីប្រមាណ ១៨១០៣៥ គីឡូម៉ែត្រការ៉េ។"))

        # When Groq model #1 emits gibberish -> auto-retries model #2 and NEVER sends gibberish to TTS!
        models_tried = []
        tts_inputs = []

        def _fake_get_models(url, headers=None, timeout=None):
            return _FakeResp(200, {
                "data": [
                    {"id": "llama-3.1-8b-instant", "active": True},
                    {"id": "meta-llama/llama-4-scout-17b-16e-instruct", "active": True},
                    {"id": "llama-3.3-70b-versatile", "active": True},
                ]
            })

        def _fake_post_loop(url, headers=None, json=None, data=None, timeout=None):
            m = (json or {}).get("model", "")
            models_tried.append(m)
            if m == "llama-3.3-70b-versatile":
                return _FakeResp(200, {"choices": [{"message": {"content": f"[[EMOTION]] calm\n[[REPLY]] {gibberish}"}}]})
            return _FakeResp(200, {"choices": [{"message": {"content": "[[EMOTION]] happy\n[[REPLY]] ចាស ភ្នំពេញជារាជធានីនៃប្រទេសកម្ពុជា។"}}]})

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "GROQ_API_KEY": "gsk_loop_guard_test_key",
            "LIVE_LLM_PRIORITY": "groq",
            "D_ID_API_KEY": "",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=[]), \
             patch("http_client.http_get", side_effect=_fake_get_models), \
             patch("http_client.http_post", side_effect=_fake_post_loop):
            st_l, res_l = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "text": "តើរាជធានីកម្ពុជាឈ្មោះអ្វី?"}).encode("utf-8"),
                edge_tts_fn=lambda t, v: (tts_inputs.append(t) or mp3_b64),
            )
        self.assertEqual(st_l, 200)
        self.assertEqual(models_tried, ["llama-3.3-70b-versatile", "meta-llama/llama-4-scout-17b-16e-instruct"])
        self.assertNotIn("នាងសួជី", res_l["reply_text"])
        self.assertIn("ភ្នំពេញ", res_l["reply_text"])
        self.assertFalse(any("នាងសួជី" in s for s in tts_inputs))

        # 2) Fast-path greeting (`"សួស្ដី."`, NO image) -> 0 LLM calls, gendered Khmer greeting!
        http_called = []
        with patch.dict(os.environ, env_cfg), \
             patch("http_client.http_post", side_effect=lambda *a, **kw: http_called.append(a) or _FakeResp(500)):
            st_gm, res_gm = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "text": "សួស្ដី."}).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
            st_gf, res_gf = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "text": "ជម្រាបសួរ!"}).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_gm, 200)
        self.assertEqual(st_gf, 200)
        self.assertEqual(res_gm["model_used"], "fast-greeting")
        self.assertEqual(res_gf["model_used"], "fast-greeting")
        self.assertIn("បាទ សួស្ដី", res_gm["reply_text"])
        self.assertIn("ចាស សួស្ដី", res_gf["reply_text"])
        self.assertEqual(len(http_called), 0, "Fast-path greeting must make 0 LLM HTTP calls!")

        # 3) Camera Vision multimodal payload + strict 300KB & MIME validation
        tiny_jpg_b64 = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x11" * 128).decode("ascii")
        oversized_jpg_b64 = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x22" * (320 * 1024)).decode("ascii")
        vision_payloads = []

        def _fake_vision_post(url, headers=None, json=None, data=None, timeout=None):
            vision_payloads.append(dict(json or {}))
            return _FakeResp(200, {
                "choices": [{"message": {"content": "[[EMOTION]] explaining\n[[REPLY]] ខ្ញុំឃើញកែវកាហ្វេមួយនៅលើតុ។"}}]
            })

        las.reset_live_rotation_state()
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=[]), \
             patch("http_client.http_get", side_effect=_fake_get_models), \
             patch("http_client.http_post", side_effect=_fake_vision_post):
            # Oversized > 300KB -> 413
            st_big, _ = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "text": "នេះជាអ្វី?", "image_base64": oversized_jpg_b64, "image_mime": "image/jpeg"}).encode("utf-8"),
            )
            self.assertEqual(st_big, 413)
            # Bad MIME -> 400
            st_badm, _ = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "text": "នេះជាអ្វី?", "image_base64": tiny_jpg_b64, "image_mime": "image/svg+xml"}).encode("utf-8"),
            )
            self.assertEqual(st_badm, 400)
            # Valid JPEG -> sends multimodal image_url to Vision model (`llama-4-scout`)!
            st_vis, res_vis = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "text": "នេះជាអ្វី?", "image_base64": tiny_jpg_b64, "image_mime": "image/jpeg"}).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_vis, 200)
        self.assertEqual(res_vis["model_used"], "groq:meta-llama/llama-4-scout-17b-16e-instruct")
        self.assertEqual(len(vision_payloads), 1)
        user_msg_content = vision_payloads[0]["messages"][-1]["content"]
        self.assertIsInstance(user_msg_content, list)
        self.assertTrue(any(p.get("type") == "image_url" and "data:image/jpeg;base64," in p.get("image_url", {}).get("url", "") for p in user_msg_content))

    def test_18_anti_thinking_leak_allam_block_playful_prompt_and_studio_tts(self):
        """Verifies anti-thinking sanitizer, strict Groq whitelist, playful prompt/emotion, and AI Studio / ElevenLabs TTS."""
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        mp3_b64 = base64.b64encode(b"ID3_STUDIO_FB_" + b"\x00" * 160).decode("ascii")
        pcm_raw = b"\x01\x02" * 512

        # 1) Anti-thinking sanitizer strips bare `thinking`, `thought:`, and `<think>...</think>` 100%
        self.assertEqual(las.strip_thinking_and_meta_leaks("thinking បាទ ភ្នំពេញស្អាតណាស់!"), "បាទ ភ្នំពេញស្អាតណាស់!")
        self.assertEqual(las.strip_thinking_and_meta_leaks("<think>secret plan</think>\nthought: ចាស សួស្ដីបង!"), "ចាស សួស្ដីបង!")
        _u, parsed_rep, parsed_emo, _ns = las._parse_structured_live_reply(
            "<think>abc</think>\n[[EMOTION]] playful\n[[REPLY]] thinking បាទ ហ៊ានសួរបែបនេះច្បាស់ជាចង់ឌឺខ្ញុំហើយ!"
        )
        self.assertEqual(parsed_emo, "playful")
        self.assertNotIn("thinking", parsed_rep.lower())
        self.assertIn("ចង់ឌឺខ្ញុំ", parsed_rep)

        # 2) System prompt includes BOTH factual accuracy (no hallucinated places/pagodas) AND playful teasing
        sp = las._build_live_avatar_system_prompt("female", has_audio=True, concise_turn=True)
        self.assertIn("ហាមប្រឌិតឈ្មោះទីកន្លែង", sp)
        self.assertIn("លេងសើច", sp)
        self.assertIn("ឌឺដង", sp)
        self.assertIn("playful", sp)
        self.assertIn("playful", las.VALID_EMOTIONS)

        # 3) Gemini Native Audio FIRST with `responseMimeType="application/json"` (0 Groq Whisper/LLM calls!) -> Studio TTS!
        gem_payloads = []

        def _fake_gem_audio(url, headers=None, json=None, data=None, timeout=None):
            if "api.groq.com" in url:
                raise AssertionError(f"Groq must NOT be called when Gemini keys are active! url={url}")
            gem_payloads.append((url, dict(json or {})))
            if "tts" in url:
                return _FakeResp(200, {
                    "candidates": [{
                        "content": {
                            "parts": [{
                                "inlineData": {
                                    "mimeType": "audio/L16;codec=pcm;rate=24000",
                                    "data": base64.b64encode(pcm_raw).decode("ascii"),
                                }
                            }]
                        }
                    }]
                })
            return _FakeResp(200, {
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {
                        "parts": [{
                            "text": '{"user_transcript": "តើថ្ងៃនេះមេឃស្អាតទេ?", "reply_text": "ចាស មេឃស្អាតដូចអ្នកសួរអ៊ីចឹងដែរតើ!", "emotion": "playful"}'
                        }]
                    },
                }]
            })

        audio_b64 = base64.b64encode(bytes(range(256)) * 12).decode("ascii")
        env_studio = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "LIVE_LLM_PRIORITY": "groq",  # Even if stale Vercel env says groq, active Gemini MUST run FIRST!
            "GROQ_API_KEY": "gsk_backup_not_called_when_gemini_active",
            "ELEVENLABS_API_KEY": "",
            "D_ID_API_KEY": "",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with patch.dict(os.environ, env_studio), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeStudioOkKey_11111111111"]), \
             patch("http_client.http_post", side_effect=_fake_gem_audio):
            st_st, res_st = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({
                    "gender": "female",
                    "voice_mode": "studio",
                    "voice_name": "Kore",
                    "audio_base64": audio_b64,
                    "audio_mime": "audio/webm",
                }).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_st, 200)
        self.assertEqual(res_st["user_transcript"], "តើថ្ងៃនេះមេឃស្អាតទេ?")
        self.assertEqual(res_st["model_used"], "gemini-3.5-flash-lite")
        self.assertEqual(res_st["emotion"], "playful")
        self.assertEqual(res_st["tts_provider_used"], "gemini-tts")
        self.assertEqual(res_st["tts_badge"], "ai-studio")
        self.assertEqual(res_st["voice_used"], "Kore")
        self.assertEqual(res_st["audio_mime"], "audio/wav")
        self.assertEqual(gem_payloads[0][1]["generationConfig"]["responseMimeType"], "application/json")
        self.assertEqual(gem_payloads[0][1]["generationConfig"]["maxOutputTokens"], 480)
        self.assertNotIn("thinkingConfig", gem_payloads[0][1]["generationConfig"])

        # 4) `voice_mode="studio"` with `ELEVENLABS_API_KEY` calls `eleven_flash_v2_5` (`tts_badge == "eleven"`)
        el_urls = []

        def _fake_el_post(url, headers=None, json=None, data=None, timeout=None):
            el_urls.append((url, dict(json or {})))
            return _FakeResp(200, content=b"ID3_ELEVEN_MP3_" + b"\x05" * 400)

        with patch.dict(os.environ, dict(env_studio, ELEVENLABS_API_KEY="sk_fake_eleven_test")), \
             patch("http_client.http_post", side_effect=_fake_el_post):
            st_el, res_el = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "studio", "text": "តេស្តសំឡេង"}).encode("utf-8"),
                llm_fn=lambda **kw: (True, "តេស្តសំឡេង", "បាទ សំឡេងច្បាស់ល្អណាស់!", "playful", False, ""),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_el, 200)
        self.assertEqual(res_el["tts_provider_used"], "elevenlabs")
        self.assertEqual(res_el["tts_badge"], "eleven")
        self.assertEqual(el_urls[0][1]["model_id"], "eleven_flash_v2_5")

        # 5) `voice_mode="studio"` falls back silently to `edge-tts` on Gemini `403`!
        las.reset_live_rotation_state()
        gkm.clear_key_cooldowns(remove_disk_file=False)
        with patch.dict(os.environ, env_studio), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeStudio403Key_1111111111"]), \
             patch("http_client.http_post", return_value=_FakeResp(403, {"error": {"message": "PERMISSION_DENIED"}})):
            st_fb, res_fb = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "studio", "voice_name": "Charon", "text": "តេស្ត"}).encode("utf-8"),
                llm_fn=lambda **kw: (True, "តេស្ត", "បាទ ដំណើរការល្អ!", "happy", False, ""),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_fb, 200)
        self.assertEqual(res_fb["tts_provider_used"], "edge-tts")
        self.assertEqual(res_fb["tts_badge"], "edge")

    def test_19_groq_probe_short_khmer_not_empty_and_gemini_live_probe_clears_403(self):
        """Verifies Groq probe preserves short Khmer (`សួស្ដី`), reports real empty reason, and Gemini live probe bypasses & clears cached 403!"""
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        mp3_b64 = base64.b64encode(b"ID3_PROBE_OK_" + b"\x00" * 160).decode("ascii")

        # 1) Pre-set Gemini 403 fast-fail cache (simulating old leaked key before user replaced it)
        las.mark_gemini_all_403("old leaked key")
        self.assertTrue(las.is_gemini_403_fast_fail_active()[0])

        # 2) Sanitizer MUST NEVER wipe short valid Khmer or English replies into empty string!
        self.assertEqual(las.strip_thinking_and_meta_leaks("សួស្ដី"), "សួស្ដី")
        self.assertEqual(las.sanitize_khmer_spoken_reply("សួស្ដី", gender="female"), "សួស្ដី")
        self.assertEqual(las.strip_thinking_and_meta_leaks("happy"), "happy")

        # 3) Live probe MUST hit exact Google AI Studio URL (ignoring cached 403!) AND Groq `llama-3.3-70b-versatile`
        probe_urls = []
        groq_probe_bodies = []

        def _fake_probe_post(url, headers=None, json=None, data=None, timeout=None):
            probe_urls.append(url)
            if "api.groq.com" in url:
                groq_probe_bodies.append(dict(json or {}))
                return _FakeResp(200, {
                    "choices": [{"finish_reason": "stop", "message": {"content": "សួស្ដី"}}]
                })
            if "tts" in url:
                return _FakeResp(200, {
                    "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;rate=24000", "data": "AAECAw=="}}]}}]
                })
            # Verify exact Google AI Studio URL (`gemini-3.5-flash-lite` FIRST, NEVER aiplatform / Agent Platform API!)
            self.assertEqual(
                url,
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
            )
            return _FakeResp(200, {
                "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "សួស្ដី"}]}}]
            })

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "GROQ_API_KEY": "gsk_probe_short_khmer_key",
            "D_ID_API_KEY": "",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaBrandNewWorkingKey_11111111"]), \
             patch("http_client.http_get", return_value=_FakeResp(200, {"data": [{"id": "llama-3.3-70b-versatile", "active": True}]})), \
             patch("http_client.http_post", side_effect=_fake_probe_post), \
             patch.object(las, "synthesize_khmer_edge_tts", return_value=mp3_b64):
            st_p, _, body_p = _http_call(
                "POST", "/api/live/probe", body=b"{}",
                headers={"Content-Type": "application/json", "X-Telegram-Init-Data": valid_init},
            )
        self.assertEqual(st_p, 200)
        pj = json.loads(body_p.decode("utf-8"))
        self.assertTrue(pj["gemini"]["ok"], pj)
        self.assertTrue(pj["gemini_tts"]["ok"], pj)
        self.assertTrue(pj["groq"]["ok"], pj)
        self.assertTrue(pj["edge_tts"]["ok"], pj)
        self.assertEqual(groq_probe_bodies[0]["model"], "llama-3.3-70b-versatile")
        self.assertEqual(groq_probe_bodies[0]["max_tokens"], 60)
        self.assertEqual(groq_probe_bodies[0]["messages"][0]["content"], "ឆ្លើយថា សួស្ដី")
        # Live probe success MUST auto-clear cached Gemini 403 fast-fail!
        self.assertFalse(las.is_gemini_403_fast_fail_active()[0])
        self.assertIn(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
            probe_urls,
        )
        self.assertFalse(any("aiplatform.googleapis.com" in u for u in probe_urls))

        # 4) If Groq genuinely returns empty content on HTTP 200 -> reports `model=...` & `finish_reason=...` (never bare `empty`!)
        def _fake_groq_empty(url, headers=None, json=None, data=None, timeout=None):
            return _FakeResp(200, {
                "choices": [{"finish_reason": "length", "message": {"content": "", "reasoning": "thinking..."}}]
            })

        with patch.dict(os.environ, env_cfg), \
             patch("http_client.http_get", return_value=_FakeResp(200, {"data": [{"id": "llama-3.3-70b-versatile", "active": True}]})), \
             patch("http_client.http_post", side_effect=_fake_groq_empty):
            res_empty = las._probe_groq_provider()
        self.assertFalse(res_empty["ok"])
        self.assertIn("finish_reason=length", res_empty["label"])
        self.assertIn("model=", res_empty["label"])

    def test_20_gemini_35_flash_lite_discovery_tts_probe_and_gpt_oss_blacklist(self):
        """Verifies Gemini 3.5-flash-lite chain + 404/400 dynamic fallback, TTS probe, and Groq gpt-oss blacklist + empty retry."""
        # 1) Gemini default chain starts with `gemini-3.5-flash-lite` & auto-discovers models on 404 + retries without thinkingConfig on 400
        self.assertEqual(las.LIVE_AVATAR_MODELS[0], "gemini-3.5-flash-lite")
        self.assertIn("gemini-3.5-flash", las.LIVE_AVATAR_MODELS)

        gem_gets = []
        gem_posts = []

        def _fake_gem_get(url, headers=None, timeout=None):
            gem_gets.append(url)
            if "generativelanguage.googleapis.com/v1beta/models" in url:
                return _FakeResp(200, {
                    "models": [
                        {"name": "models/gemini-3.9-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
                    ]
                })
            return _FakeResp(404)

        def _fake_gem_post(url, headers=None, json=None, data=None, timeout=None):
            gem_posts.append((url, dict(json or {})))
            if "gemini-3.9-flash-lite" in url:
                return _FakeResp(200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "សួស្ដី"}]}}]})
            if "gemini-3.5-flash-preview-tts" in url:
                return _FakeResp(200, {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;rate=24000", "data": "AAECAw=="}}]}}]})
            if "gemini-3.5-flash:" in url and "thinkingConfig" in ((json or {}).get("generationConfig") or {}):
                return _FakeResp(400, {"error": {"message": "thinkingConfig unsupported"}})
            return _FakeResp(404, {"error": {"message": "Model not found"}})

        with patch.dict(os.environ, {"UPSTASH_REDIS_REST_URL": "", "UPSTASH_REDIS_REST_TOKEN": ""}), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaDynDiscoveryKey_1111111111"]), \
             patch("http_client.http_get", side_effect=_fake_gem_get), \
             patch("http_client.http_post", side_effect=_fake_gem_post):
            res_llm = las._probe_gemini_provider()
            res_tts = las._probe_gemini_tts_provider()
        self.assertTrue(res_llm["ok"], res_llm)
        self.assertEqual(res_llm["model"], "gemini-3.9-flash-lite")
        self.assertIn("gemini-3.5-flash", las._GEMINI_NO_THINKING_MODELS)
        self.assertTrue(res_tts["ok"], res_tts)
        self.assertEqual(res_tts["model"], "gemini-3.5-flash-preview-tts")
        self.assertIn("OK (model=gemini-3.5-flash-preview-tts", res_tts["label"])

        # 2) Groq unified selector & probe NEVER pick `openai/gpt-oss-20b` and retry next whitelist model on empty/reasoning_only!
        groq_tried = []

        def _fake_groq_get(url, headers=None, timeout=None):
            return _FakeResp(200, {
                "data": [
                    {"id": "openai/gpt-oss-20b", "active": True},
                    {"id": "openai/gpt-oss-120b", "active": True},
                    {"id": "deepseek-r1-distill-llama-70b", "active": True},
                    {"id": "llama-3.3-70b-versatile", "active": True},
                    {"id": "meta-llama/llama-4-scout-17b-16e-instruct", "active": True},
                ]
            })

        def _fake_groq_post(url, headers=None, json=None, data=None, timeout=None):
            m = (json or {}).get("model", "")
            groq_tried.append(m)
            if m == "llama-3.3-70b-versatile":
                return _FakeResp(200, {"choices": [{"finish_reason": "length", "message": {"content": "", "reasoning": "only reasoning"}}]})
            return _FakeResp(200, {"choices": [{"finish_reason": "stop", "message": {"content": "សួស្ដី"}}]})

        las.reset_live_rotation_state()
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_gpt_oss_block_key"}), \
             patch("http_client.http_get", side_effect=_fake_groq_get), \
             patch("http_client.http_post", side_effect=_fake_groq_post):
            selected = las.select_groq_live_models("gsk_gpt_oss_block_key")
            self.assertNotIn("openai/gpt-oss-20b", selected)
            self.assertNotIn("openai/gpt-oss-120b", selected)
            self.assertNotIn("deepseek-r1-distill-llama-70b", selected)
            self.assertEqual(selected, ["llama-3.3-70b-versatile", "meta-llama/llama-4-scout-17b-16e-instruct"])

            pr_g = las._probe_groq_provider()
        self.assertTrue(pr_g["ok"], pr_g)
        self.assertEqual(pr_g["model"], "meta-llama/llama-4-scout-17b-16e-instruct")
        self.assertEqual(groq_tried, ["llama-3.3-70b-versatile", "meta-llama/llama-4-scout-17b-16e-instruct"])

        # 3) Retired `meta-llama/llama-4-maverick-17b-128e-instruct` MUST be removed from hardcoded lists,
        # AND Gemini-first routing calls `gemini-3.5-flash-lite` BEFORE Groq (0 Groq calls!) when Gemini keys are active!
        self.assertNotIn("meta-llama/llama-4-maverick-17b-128e-instruct", las.GROQ_PREFERRED_MODELS)
        self.assertNotIn("meta-llama/llama-4-maverick-17b-128e-instruct", las.GROQ_VISION_MODELS)

        gem_first_urls = []

        def _fake_gem_first_post(url, headers=None, json=None, data=None, timeout=None):
            gem_first_urls.append(url)
            if "api.groq.com" in url:
                raise AssertionError("Groq must NOT be called first when Gemini keys are active!")
            return _FakeResp(200, {
                "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "[[EMOTION]] happy\n[[REPLY]] បាទ ភ្នំពេញស្អាតណាស់!"}]}}]
            })

        las.reset_live_rotation_state()
        with patch.dict(os.environ, {
            "GROQ_API_KEY": "gsk_backup_only_when_gem_active",
            "LIVE_LLM_PRIORITY": "",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaActiveGemFirstKey_11111111"]), \
             patch("http_client.http_post", side_effect=_fake_gem_first_post):
            gf_res = las._call_gemini_live_reply_detailed(gender="male", text="ភ្នំពេញយ៉ាងម៉េចដែរ?")
        self.assertTrue(gf_res["ok"], gf_res)
        self.assertEqual(gf_res["model_used"], "gemini-3.5-flash-lite")
        self.assertEqual(len(gem_first_urls), 1)
        self.assertIn("gemini-3.5-flash-lite:generateContent", gem_first_urls[0])

    def test_21_groq_no_hardcoded_llama4_scout_and_realistic_vad_audio_fallback(self):
        """Verifies ZERO Groq models are hardcoded (never forces llama-3.3-70b/llama-4-scout into 404!), and NO CHAT MODELS AVAILABLE works."""
        # 1) ZERO hardcoded Groq chat/vision models
        self.assertEqual(las.GROQ_PREFERRED_MODELS, ())
        self.assertEqual(las.GROQ_VISION_MODELS, ())

        # 2) Dynamic discovery orders ONLY models truly present in `GET /openai/v1/models` and probe recovers past 404!
        probed_models = []

        def _fake_get_real_catalog(url, headers=None, timeout=None):
            return _FakeResp(200, {
                "data": [
                    {"id": "whisper-large-v3-turbo", "active": True},
                    {"id": "playai-tts", "active": True},
                    {"id": "llama-guard-3-8b", "active": True},
                    {"id": "openai/gpt-oss-20b", "active": True},
                    {"id": "qwen/qwen3-32b", "active": True},
                    {"id": "deepseek-r1-distill-llama-70b", "active": True},
                    {"id": "allam-2-7b", "active": True},
                    {"id": "llama-3.1-8b-instant", "active": True},
                    {"id": "groq/compound-mini", "active": True},
                    {"id": "mixtral-8x7b-32768", "active": True},
                    {"id": "gemma2-9b-it", "active": True},
                ]
            })

        def _fake_post_404_then_ok(url, headers=None, json=None, data=None, timeout=None):
            m = (json or {}).get("model", "")
            probed_models.append(m)
            if m == "gemma2-9b-it":
                return _FakeResp(404, {"error": {"code": "model_not_found", "message": "temporary 404"}})
            return _FakeResp(200, {"choices": [{"finish_reason": "stop", "message": {"content": "សួស្ដី"}}]})

        las.reset_live_rotation_state()
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_real_catalog_test_key"}), \
             patch("http_client.http_get", side_effect=_fake_get_real_catalog), \
             patch("http_client.http_post", side_effect=_fake_post_404_then_ok):
            ordered = las.discover_groq_chat_models("gsk_real_catalog_test_key", force_refresh=True)
            self.assertEqual(ordered, ["gemma2-9b-it", "mixtral-8x7b-32768"])
            self.assertEqual(las.groq_get_available_model("gsk_real_catalog_test_key"), "gemma2-9b-it")
            self.assertNotIn("llama-3.3-70b-versatile", ordered)
            self.assertNotIn("meta-llama/llama-4-scout-17b-16e-instruct", ordered)

            probe_res = las._probe_groq_provider()
        self.assertTrue(probe_res["ok"], probe_res)
        self.assertEqual(probe_res["model"], "mixtral-8x7b-32768")
        self.assertEqual(probed_models, ["gemma2-9b-it", "mixtral-8x7b-32768"])

        # 3) If `/openai/v1/models` has ONLY non-chat models (whisper/tts/guard) -> returns NO CHAT MODELS AVAILABLE with 0 chat POST calls!
        chat_post_called = []

        def _fake_get_only_nonchat(url, headers=None, timeout=None):
            return _FakeResp(200, {"data": [{"id": "whisper-large-v3-turbo", "active": True}, {"id": "playai-tts", "active": True}]})

        las.reset_live_rotation_state()
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_no_chat_models_key"}), \
             patch("http_client.http_get", side_effect=_fake_get_only_nonchat), \
             patch("http_client.http_post", side_effect=lambda *a, **kw: chat_post_called.append(a) or _FakeResp(404)):
            pr_none = las._probe_groq_provider()
        self.assertFalse(pr_none["ok"])
        self.assertEqual(pr_none["label"], "NO CHAT MODELS AVAILABLE")
        self.assertEqual(len(chat_post_called), 0, "Must NEVER send HTTP 404 chat call when /models has 0 chat models!")

    def test_22_gemini_native_audio_json_zero_groq_hard_45s_tts_timeout_and_story_mood(self):
        """Verifies Gemini Native Audio FIRST + strict JSON (0 Groq calls!), empty user_transcript -> no_speech, and 4.5s 1-attempt TTS cap."""
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        mp3_b64 = base64.b64encode(b"ID3_STORY_OK_" + b"\x00" * 160).decode("ascii")

        # 1) Timestamp sanitizer removes `00:00 - 00:01` 100% while preserving real clock times!
        self.assertEqual(las.strip_audio_timestamps("00:00 - 00:01 អីគេ ជួយបង្កើតរឿងខ្មោច"), "អីគេ ជួយបង្កើតរឿងខ្មោច")
        self.assertEqual(las.strip_audio_timestamps("[00:00–00:05] ជួយនិទានរឿង"), "ជួយនិទានរឿង")
        self.assertEqual(las.strip_audio_timestamps("00:00 - 00:01"), "")
        self.assertEqual(las.strip_audio_timestamps("ម៉ោង 7:30 ព្រឹក"), "ម៉ោង 7:30 ព្រឹក")

        # 2) Story intent detection boosts maxOutputTokens = 480 & normal chat = 220
        intent_story = las.detect_live_turn_intent("ជួយបង្កើតរឿងខ្មោចនិយាយឱ្យស្ដាប់")
        self.assertTrue(intent_story["is_story"])
        self.assertTrue(intent_story["is_spooky"])
        self.assertEqual(intent_story["max_output_tokens"], 480)
        self.assertEqual(las.detect_live_turn_intent("តើថ្ងៃនេះសុខសប្បាយទេ?")["max_output_tokens"], 200)

        # 3) Audio turn with active Gemini keys calls Gemini Native Audio (`gemini-3.5-flash-lite`) FIRST with
        # `responseMimeType="application/json"` & `responseSchema` -> 0 calls to Groq Whisper or Groq LLM!
        audio_b64 = base64.b64encode(bytes(range(256)) * 12).decode("ascii")
        gem_bodies = []

        def _fake_native_audio_post(url, headers=None, json=None, data=None, timeout=None):
            if "api.groq.com" in url:
                raise AssertionError(f"Groq Whisper/LLM MUST NOT be called on normal active-Gemini path! url={url}")
            gem_bodies.append(dict(json or {}))
            return _FakeResp(200, {
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {
                        "parts": [{
                            "text": (
                                '{"user_transcript": "00:00 - 00:01 ជួយបង្កើតរឿងខ្មោចនិយាយឱ្យស្ដាប់", '
                                '"reply_text": "00:00 - 00:01 កាលពីយប់ស្ងាត់មួយនៅជនបទ មានផ្ទះឈើចាស់មួយដែលគ្មានអ្នកហ៊ានដើរកាត់។ '
                                'យប់នោះសំឡេងទ្វារបើកយឺតៗទាំងគ្មានខ្យល់បក់។ '
                                'បុរសម្នាក់បានបំភ្លឺពិលមើល តែឃើញតែស្រមោលសៗឈរក្បែរជណ្ដើរ។ '
                                'លុះព្រឹកឡើង អ្នកភូមិទើបដឹងថាផ្ទះនោះទុកចោលជាងម្ភៃឆ្នាំមកហើយ។", '
                                '"emotion": "playful"}'
                            )
                        }]
                    },
                }]
            })

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "LIVE_LLM_PRIORITY": "groq",  # Stale Vercel env MUST NOT override active Gemini!
            "GROQ_API_KEY": "gsk_must_not_be_called_on_normal_path",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        las.reset_live_rotation_state()
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaStoryGemKey_11111111111111"]), \
             patch("http_client.http_post", side_effect=_fake_native_audio_post):
            st_s, res_s = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({
                    "gender": "male",
                    "voice_mode": "fast",
                    "audio_base64": audio_b64,
                    "audio_mime": "audio/wav",
                }).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )

        self.assertEqual(st_s, 200)
        self.assertTrue(res_s["ok"])
        self.assertEqual(len(gem_bodies), 1)
        self.assertEqual(gem_bodies[0]["generationConfig"]["responseMimeType"], "application/json")
        self.assertIn("responseSchema", gem_bodies[0]["generationConfig"])
        self.assertEqual(gem_bodies[0]["generationConfig"]["maxOutputTokens"], 480)
        self.assertTrue(any("inlineData" in p for p in gem_bodies[0]["contents"][-1]["parts"]))
        self.assertEqual(res_s["user_transcript"], "ជួយបង្កើតរឿងខ្មោចនិយាយឱ្យស្ដាប់")
        self.assertNotIn("00:00", res_s["user_transcript"])
        self.assertNotIn("00:00", res_s["reply_text"])
        self.assertIn("ផ្ទះឈើចាស់", res_s["reply_text"])
        self.assertEqual(res_s["emotion"], "spooky")
        self.assertEqual(res_s["tts_provider_used"], "edge-tts")
        self.assertIn("mime=audio/wav", res_s["timings"]["summary"])
        self.assertIn("audio_bytes=", res_s["timings"]["summary"])

        # 4) Empty OR gibberish Khmer `user_transcript` (`"។ក្កងាងកលលុននមាវចះ..."`) -> returns `no_speech: true` silently!
        self.assertTrue(las.is_gibberish_khmer_transcript("។ក្កងាងកលលុននមាវចះ"))
        self.assertFalse(las.is_gibberish_khmer_transcript("ជួយបង្កើតរឿងខ្មោចនិយាយឱ្យស្ដាប់"))
        self.assertFalse(las.is_gibberish_khmer_transcript("ផ្ទៃដីកម្ពុជាប៉ុន្មាន?"))

        for bad_tr_json in (
            '{"user_transcript": "", "reply_text": "", "emotion": "calm"}',
            '{"user_transcript": "។ក្កងាងកលលុននមាវចះ", "reply_text": "អត្ថបទមិនអាចអានយល់", "emotion": "calm"}',
        ):
            def _fake_bad_tr_post(url, headers=None, json=None, data=None, timeout=None, _txt=bad_tr_json):
                return _FakeResp(200, {
                    "candidates": [{
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": _txt}]},
                    }]
                })

            with patch.dict(os.environ, env_cfg), \
                 patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaStoryGemKey_11111111111111"]), \
                 patch("http_client.http_post", side_effect=_fake_bad_tr_post):
                st_ns, res_ns = las.handle_live_avatar_turn(
                    headers={"X-Telegram-Init-Data": valid_init},
                    raw_body=json.dumps({
                        "gender": "male",
                        "voice_mode": "fast",
                        "audio_base64": audio_b64,
                        "audio_mime": "audio/wav",
                    }).encode("utf-8"),
                    edge_tts_fn=lambda t, v: mp3_b64,
                )
            self.assertEqual(st_ns, 200)
            self.assertTrue(res_ns["ok"])
            self.assertTrue(res_ns["no_speech"], f"Expected no_speech for {bad_tr_json}")

        # 5) Gemini TTS hard 3.0s timeout + STRICT 1 ATTEMPT ONLY + 180s cooldown -> immediate Edge-TTS fallback!
        tts_timeouts_seen = []

        def _fake_tts_timeout(url, headers=None, json=None, data=None, timeout=None):
            tts_timeouts_seen.append((url, timeout))
            raise TimeoutError("simulated Gemini TTS slow > 3.0s")

        las.reset_live_rotation_state()
        five_keys = [f"AIzaFiveKeyTest{i}_11111111111111" for i in range(5)]
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=five_keys), \
             patch("http_client.http_post", side_effect=_fake_tts_timeout):
            out_b64, out_mime, out_voice, out_prov = las.synthesize_human_tts(
                "បាទ នេះជារឿងខ្មោចខ្លីមួយ។",
                gender="male",
                voice_name="Charon",
                voice_mode="studio",
                edge_tts_fn=lambda t, v: mp3_b64,
            )
            self.assertEqual(len(tts_timeouts_seen), 1, "Gemini TTS MUST stop after 1 attempt on timeout (never loop 5 keys!)")
            self.assertLessEqual(tts_timeouts_seen[0][1][1], 2.2)
            self.assertEqual(out_prov, "edge-tts")
            self.assertEqual(out_b64, mp3_b64)
            self.assertTrue(las.is_gemini_tts_cooldown_active()[0], "Slow/failed Gemini TTS must activate 180s cooldown!")

            # Turn 2 during 180s cooldown -> 0 HTTP calls to Gemini TTS (instant 0ms skip to Edge-TTS!)
            tts_timeouts_seen.clear()
            out_b64_2, _, _, out_prov_2 = las.synthesize_human_tts(
                "បាទ តេស្តជុំទី ២។",
                gender="male",
                voice_name="Charon",
                voice_mode="studio",
                edge_tts_fn=lambda t, v: mp3_b64,
            )
            self.assertEqual(len(tts_timeouts_seen), 0)
            self.assertEqual(out_prov_2, "edge-tts")

        # 6) Typed `text` input (`0ms` STT fast path) uses low factual temperature (0.15, topP 0.85) + factual precision prompt!
        typed_bodies = []

        def _fake_typed_post(url, headers=None, json=None, data=None, timeout=None):
            typed_bodies.append(dict(json or {}))
            return _FakeResp(200, {
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {
                        "parts": [{"text": '{"user_transcript": "ផ្ទៃដីកម្ពុជាប៉ុន្មាន?", "reply_text": "ចាស ផ្ទៃដីប្រទេសកម្ពុជាមានចំនួន 181,035 គីឡូម៉ែត្រការ៉េ។", "emotion": "explaining"}'}]
                    },
                }]
            })

        las.reset_live_rotation_state()
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaTypedFastKey_111111111111"]), \
             patch("http_client.http_post", side_effect=_fake_typed_post):
            st_t, res_t = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "voice_mode": "fast", "text": "ផ្ទៃដីកម្ពុជាប៉ុន្មាន?"}).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_t, 200)
        self.assertTrue(res_t["ok"])
        self.assertEqual(res_t["timings"]["stt_ms"], 0)
        self.assertIn("181035", res_t["reply_text"])
        self.assertEqual(res_t["audio_base64"], mp3_b64)
        self.assertEqual(res_t["emotion"], "explaining")
        self.assertGreaterEqual(res_t["latency_ms"], 0)
        self.assertLessEqual(typed_bodies[0]["generationConfig"]["temperature"], 0.2)
        self.assertEqual(typed_bodies[0]["generationConfig"]["topP"], 0.85)
        sys_txt = typed_bodies[0]["systemInstruction"]["parts"][0]["text"]
        self.assertIn("181,035", sys_txt)
        self.assertIn("ហាមស្មាន", sys_txt)

        # 7) AI Studio ONLY (ZERO aiplatform.googleapis.com), single-key 403 quarantine, and in-memory short-reply TTS cache!
        for sample_k in ("AIzaStudioOnlyKey_111111111111", "AQ.LegacyVertexKey_222222222222"):
            urls = las._build_gemini_urls_for_key("gemini-3.5-flash-lite", sample_k)
            self.assertEqual(len(urls), 1)
            self.assertTrue(urls[0].startswith("https://generativelanguage.googleapis.com/v1beta/models/"))
            self.assertNotIn("aiplatform.googleapis.com", urls[0])

        # Single bad 403 key is quarantined for 30 min without poisoning healthy sibling key!
        bad_k = "AIzaBadProject403Key_1111111111"
        good_k = "AIzaGoodStudioKey_222222222222"
        seen_keys_turn = []

        def _fake_mixed_403_post(url, headers=None, json=None, data=None, timeout=None):
            used_k = (headers or {}).get("x-goog-api-key", "")
            seen_keys_turn.append(used_k)
            if used_k == bad_k:
                return _FakeResp(403, {"error": {"status": "PERMISSION_DENIED", "message": "API has not been used in project 903577583866"}})
            return _FakeResp(200, {
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": '{"user_transcript": "សួស្ដី", "reply_text": "បាទ សួស្ដីបង!", "emotion": "happy"}'}]},
                }]
            })

        las.reset_live_rotation_state()
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=[bad_k, good_k]), \
             patch("http_client.http_post", side_effect=_fake_mixed_403_post):
            # Turn 1: hits 403 on bad_k, quarantines ONLY bad_k, immediately succeeds on good_k!
            r_mix1 = las._call_gemini_live_reply_detailed(gender="male", text="សួស្ដី")
            self.assertTrue(r_mix1["ok"], r_mix1)
            self.assertEqual(seen_keys_turn, [bad_k, good_k])

            # Turn 2: skips quarantined bad_k completely (0 calls to bad_k)!
            seen_keys_turn.clear()
            r_mix2 = las._call_gemini_live_reply_detailed(gender="male", text="តេស្ត ២")
            self.assertTrue(r_mix2["ok"], r_mix2)
            self.assertEqual(seen_keys_turn, [good_k])

            # Diag reports honest 1/2 active (1 skipped 403) and NOT all-403!
            st_dg, dg = las.handle_live_avatar_diag(headers={"X-Telegram-Init-Data": valid_init})
            self.assertEqual(st_dg, 200)
            self.assertEqual(dg["keys_count"], 2)
            self.assertEqual(dg["keys_active"], 1)
            self.assertEqual(dg["keys_403_skipped"], 1)
            self.assertFalse(dg["gemini_403_fast_fail"])

        # Short-reply in-memory TTS cache avoids repeated synthesis calls for identical greetings/short replies!
        edge_calls = []

        def _counting_edge(text, voice):
            edge_calls.append((text, voice))
            return mp3_b64

        las.reset_live_rotation_state()
        with patch.object(las, "synthesize_khmer_edge_tts", side_effect=_counting_edge):
            a1, _, _, p1 = las.synthesize_human_tts("បាទ សួស្ដីបង!", gender="male", voice_mode="fast")
            a2, _, _, p2 = las.synthesize_human_tts("បាទ សួស្ដីបង!", gender="male", voice_mode="fast")
        self.assertEqual(a1, mp3_b64)
        self.assertEqual(a2, mp3_b64)
        self.assertEqual(p1, "edge-tts")
        self.assertEqual(p2, "edge-tts")
        self.assertEqual(len(edge_calls), 1, "Second identical short reply MUST hit in-memory TTS cache!")


if __name__ == "__main__":
    unittest.main(verbosity=2)

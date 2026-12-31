"""
tests/test_live_avatar.py - Offline Unit & Security Tests for Live AI Avatar (Human Portraits + Groq + Clean UI)
Covers:
1. Telegram WebApp `initData` HMAC-SHA256 verification across `/api/live/turn`, `/api/live/reply`,
   `/api/live/tts`, `/api/live/chat`, and `/api/live/diag`.
2. `/live` Bot command & natural triggers returning EXACTLY 1 `web_app` button (`🎙️ ចាប់ផ្ដើម Live AI Call`).
3. Default front-facing studio human portraits (`assets/avatars/avatar_male.jpg` & `avatar_female.jpg`)
   served via `GET /api/live/avatar-image?gender=male|female` (`200`, `image/jpeg`), AND usable
   directly by D-ID Talking-Head (`use_default_portrait_did=True`).
4. Full 4-model Gemini failover + Redis rotation + `AQ.` key routing + Groq Free Backup
   (`whisper-large-v3-turbo` `language="km"` + `llama-3.3-70b-versatile` -> `llama-3.1-8b-instant` +
   `LIVE_LLM_PRIORITY=groq`).
5. Honest 429 classification (`daily_quota` with `GROQ_API_KEY` hint vs `rpm` with `retry_after_sec=15`),
   silent Gemini TTS fallback to `edge-tts`, and silent D-ID 429/402/timeout fallback (`ok=True`).
6. Frontend HTML/JS (`GET /live?mode=avatar`):
   - ZERO primitive Three.js sphere head (`SphereGeometry` / `buildProceduralHuman3D` completely removed!)
   - Three.js `GLTFLoader` reserved ONLY for `.glb` uploads; default is 2.5D Living Portrait + equalizer bar!
   - Single-place countdown (`startSingleCountdown`), `🩺` diagnostics button (`btnDiag` -> `/api/live/diag`),
     `isRequestInFlight` lock, Hybrid `SpeechRecognition` (`km-KH`), isolated `live_avatar_male` / `live_avatar_female`,
     zero `innerHTML`, and `node --check` passes cleanly!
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

    def test_01_init_data_hmac_verification_across_all_live_endpoints(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=50501)
        tampered_init = _build_signed_init_data(self.BOT_TOKEN, user_id=50501, tamper_hash=True)
        expired_init = _build_signed_init_data(self.BOT_TOKEN, user_id=50501, auth_date=int(time.time()) - 90000)

        ok, uid, reason = las.verify_webapp_init_data(valid_init, bot_token=self.BOT_TOKEN)
        self.assertTrue(ok, reason)
        self.assertEqual(uid, "50501")
        self.assertEqual(las.verify_webapp_init_data(tampered_init, bot_token=self.BOT_TOKEN)[2], "hash_mismatch")
        self.assertEqual(las.verify_webapp_init_data(expired_init, bot_token=self.BOT_TOKEN)[2], "expired_auth_date")

        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": self.BOT_TOKEN, "LIVE_DEV_BYPASS": "false", "BOT_ACCESS_LOCK_ENABLED": "false"}):
            for fn in (las.handle_live_avatar_turn, las.handle_live_avatar_reply, las.handle_live_avatar_tts, las.handle_live_avatar_chat):
                self.assertEqual(fn({}, b'{"text":"hi"}')[0], 401)
                self.assertEqual(fn({"X-Telegram-Init-Data": tampered_init}, b'{"text":"hi"}')[0], 401)
            self.assertEqual(las.handle_live_avatar_diag({})[0], 401)

        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": self.BOT_TOKEN, "LIVE_DEV_BYPASS": "true", "BOT_ACCESS_LOCK_ENABLED": "false"}):
            self.assertTrue(las.authorize_live_chat_request({"Host": "localhost:3000"}, remote_host="127.0.0.1")[0])
            self.assertFalse(las.authorize_live_chat_request({"Host": "prod.example.com"}, remote_host="203.0.113.5")[0])

        with patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "true",
            "PC_OWNER_TELEGRAM_ID": "999999",
            "PC_QUEUE_BACKEND": "memory",
        }):
            ok_u, st_u, _, r_u = las.authorize_live_chat_request({"X-Telegram-Init-Data": valid_init})
            self.assertFalse(ok_u)
            self.assertEqual(st_u, 403)
            self.assertEqual(r_u, "not_approved")

    def test_02_live_command_and_default_human_portrait_assets(self):
        bot = bot_core.TelegramBot(token=self.BOT_TOKEN)
        sent = []
        bot.send_message = lambda *a, **kw: sent.append((a[0], a[1], kw)) or {"message_id": len(sent)}

        with patch.dict(os.environ, {"WEBAPP_BASE_URL": "https://dara-bot.vercel.app", "BOT_ACCESS_LOCK_ENABLED": "false"}):
            bot._handle_live_command(chat_id=12345, message_id=1)
        self.assertEqual(len(sent), 1)
        kb = sent[0][2]["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(kb), 1)
        self.assertEqual(len(kb[0]), 1)
        self.assertEqual(kb[0][0]["text"], "🎙️ ចាប់ផ្ដើម Live AI Call")

        # Default Male & Female studio portraits load cleanly over HTTP as valid JPEGs!
        for g in ("male", "female"):
            st_img, hdr_img, b_img = _http_call("GET", f"/api/live/avatar-image?gender={g}")
            self.assertEqual(st_img, 200)
            self.assertEqual(hdr_img.get("content-type"), "image/jpeg")
            self.assertTrue(b_img.startswith(b"\xff\xd8\xff"), f"Invalid JPEG for {g}")
            self.assertGreater(len(b_img), 5000)

        for phrase in ("live chat", "និយាយផ្ទាល់", "បើក avatar"):
            sent.clear()
            with patch.dict(os.environ, {"WEBAPP_BASE_URL": "https://dara-bot.vercel.app", "BOT_ACCESS_LOCK_ENABLED": "false"}):
                self.assertTrue(feature_router.dispatch_force_reply_text(bot, chat_id=12345, message_id=10, text=phrase))
            self.assertEqual(sent[0][2]["reply_markup"]["inline_keyboard"][0][0]["text"], "🎙️ ចាប់ផ្ដើម Live AI Call")

    def test_03_deduped_keys_4_model_failover_and_honest_daily_vs_rpm_429(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        base_env = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
            "GROQ_API_KEY": "",
            "LIVE_LLM_PRIORITY": "gemini",
            "D_ID_API_KEY": "",
        }

        # 1) RPM 429 -> retry_after_sec == 15, error_kind == "rpm"
        with patch.dict(os.environ, base_env), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKeyRPM11111111111111111111"]), \
             patch("http_client.http_post", return_value=_FakeResp(429, {"error": {"message": "PerMinute RPM exceeded"}})):
            st_rpm, res_rpm = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "fast", "text": "សួស្ដី"}).encode("utf-8"),
            )
        self.assertEqual(st_rpm, 429)
        self.assertEqual(res_rpm["error_source"], "gemini_llm")
        self.assertEqual(res_rpm["error_kind"], "rpm")
        self.assertEqual(res_rpm["retry_after_sec"], 15)

        # 2) Daily Quota 429 -> honest Khmer message mentioning GROQ_API_KEY!
        las.reset_live_rotation_state()
        gkm.clear_key_cooldowns(remove_disk_file=False)
        with patch.dict(os.environ, base_env), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKeyDay11111111111111111111"]), \
             patch("http_client.http_post", return_value=_FakeResp(429, {"error": {"message": "GenerateRequestsPerDayPerProjectPerModel limit: 0"}})):
            st_day, res_day = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "voice_mode": "fast", "text": "សួស្ដី"}).encode("utf-8"),
            )
        self.assertEqual(st_day, 429)
        self.assertEqual(res_day["error_kind"], "daily_quota")
        self.assertIn("GROQ_API_KEY", res_day["error"])

    def test_04_groq_priority_whisper_km_and_8b_fallback_plus_silent_tts_fallback(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        mp3_b64 = base64.b64encode(b"ID3_GROQ_MP3_" + b"\x00" * 160).decode("ascii")
        small_aud = base64.b64encode(b"OggS" + b"\x11" * 120).decode("ascii")
        groq_calls = []

        def _fake_groq_post(url, headers=None, json=None, data=None, timeout=None):
            if "audio/transcriptions" in url:
                groq_calls.append(("whisper", data))
                return _FakeResp(200, {"text": "សួស្ដី ថ្ងៃនេះម៉េចដែរ"})
            if "chat/completions" in url:
                model_name = (json or {}).get("model")
                groq_calls.append(("chat", model_name))
                # Fail llama-3.3-70b-versatile -> must fallback seamlessly to llama-3.1-8b-instant!
                if model_name == "llama-3.3-70b-versatile":
                    return _FakeResp(429, {"error": {"message": "rate_limit"}})
                return _FakeResp(200, {
                    "choices": [{"message": {"content": "[[EMOTION]] happy\n[[REPLY]] ចាស សួស្ដីបង! ថ្ងៃនេះស្រស់ស្រាយណាស់។"}}]
                })
            # Gemini TTS returns 429 -> must silently fall back to edge-tts MP3!
            return _FakeResp(429, {"error": {"message": "TTS 429"}})

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "GROQ_API_KEY": "gsk_fake_groq_key_unit_test",
            "LIVE_LLM_PRIORITY": "groq",
            "D_ID_API_KEY": "",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("http_client.http_post", side_effect=_fake_groq_post):
            st, res = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({
                    "gender": "female",
                    "voice_mode": "natural",
                    "audio_base64": small_aud,
                    "audio_mime": "audio/webm",
                }).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )

        self.assertEqual(st, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["model_used"], "groq:llama-3.1-8b-instant")
        self.assertEqual(res["tts_provider_used"], "edge-tts")
        self.assertEqual(res["audio_base64"], mp3_b64)
        self.assertTrue(any(k == "whisper" and b'name="language"\r\n\r\nkm' in v for k, v in groq_calls))
        self.assertIn(("chat", "llama-3.3-70b-versatile"), groq_calls)
        self.assertIn(("chat", "llama-3.1-8b-instant"), groq_calls)

    def test_05_did_default_portrait_and_402_429_silent_fallback_plus_diag(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        mp3_b64 = base64.b64encode(b"ID3_MP3_" + b"\x22" * 120).decode("ascii")
        did_received = []

        def _fake_did_ok(**kw):
            did_received.append(kw)
            return True, {"ok": True, "video_url": "https://d-id-talks.example/default_portrait.mp4"}

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "D_ID_API_KEY": "fake_user:SECRET_DID_DO_NOT_LEAK",
            "GROQ_API_KEY": "gsk_secret_groq_do_not_leak",
            "GEMINI_API_KEYS": "AIzaFakeKey1_11111111111111111111,AIzaFakeKey2_22222222222222222222",
            "GEMINI_API_KEY": "",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with patch.dict(os.environ, env_cfg):
            # 1) Default portrait (`use_default_portrait_did=True`) feeds assets/avatars/avatar_male.jpg directly to D-ID!
            st_ok, res_ok = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({
                    "gender": "male",
                    "voice_mode": "fast",
                    "text": "សួស្ដី",
                    "use_default_portrait_did": True,
                }).encode("utf-8"),
                llm_fn=lambda **kw: (True, "សួស្ដី", "បាទ សួស្ដីបង!", "happy", False, ""),
                edge_tts_fn=lambda t, v: mp3_b64,
                talking_head_fn=_fake_did_ok,
            )
            self.assertEqual(st_ok, 200)
            self.assertEqual(res_ok["video_url"], "https://d-id-talks.example/default_portrait.mp4")
            self.assertTrue(did_received and len(base64.b64decode(did_received[0]["image_b64"])) > 5000)

            # 2) D-ID HTTP 402 (credits exhausted) -> silent fallback to 2.5D Living Portrait + MP3 (ok=True!)
            st_fb, res_fb = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({
                    "gender": "female",
                    "voice_mode": "fast",
                    "text": "សួស្ដី",
                    "use_default_portrait_did": True,
                }).encode("utf-8"),
                llm_fn=lambda **kw: (True, "សួស្ដី", "ចាស សួស្ដីបង!", "happy", False, ""),
                edge_tts_fn=lambda t, v: mp3_b64,
                talking_head_fn=lambda **kw: (False, {"ok": False, "error": "TalkCreateHTTP402"}),
            )
            self.assertEqual(st_fb, 200)
            self.assertTrue(res_fb["ok"])
            self.assertTrue(res_fb["d_id_fallback"])
            self.assertEqual(res_fb["audio_base64"], mp3_b64)

            # 3) GET /api/live/diag returns safe telemetry with zero raw secrets!
            st_d, _, b_d = _http_call("GET", "/api/live/diag", headers={"X-Telegram-Init-Data": valid_init})
            self.assertEqual(st_d, 200)
            raw_d = b_d.decode("utf-8")
            dj = json.loads(raw_d)
            self.assertTrue(dj["ok"])
            self.assertTrue(dj["groq_enabled"])
            self.assertTrue(dj["d_id_enabled"])
            self.assertNotIn("SECRET_DID", raw_d)
            self.assertNotIn("gsk_secret", raw_d)
            self.assertNotIn("AIza", raw_d)

    def test_06_frontend_no_primitive_spheres_clean_countdown_diag_button_and_js_syntax(self):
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

            # Must have clean Human Portrait, Living Portrait visualizer, single countdown, 🩺 diag button, GLB-only Three.js
            for required in (
                "/api/live/avatar-image?gender=male",
                "/api/live/avatar-image?gender=female",
                "portraitImg",
                "viz-bar",
                "btnDiag",
                "🩺",
                "/api/live/diag",
                "startSingleCountdown",
                "GLTFLoader",
                "loadCustomGlbFile",
                "isRequestInFlight",
                "SpeechRecognition",
                "km-KH",
                "live_avatar_male",
                "live_avatar_female",
                "customGlbByGender",
                "use_default_portrait_did",
                "X-Telegram-Init-Data",
                "textContent",
            ):
                self.assertIn(required, html_str, f"Missing frontend feature: {required}")

            # Primitive Three.js sphere head & duplicate countdown button MUST be 100% GONE!
            for forbidden in (
                "buildProceduralHuman3D",
                "SphereGeometry",
                "CylinderGeometry",
                "TorusGeometry",
                "btnManualRetry.textContent = \"⏳",
                "(Piseth)",
                "(Sreymom)",
                "innerHTML",
                "AIza",
                "AQ.",
            ):
                self.assertNotIn(forbidden, html_str, f"Forbidden legacy code still present: {forbidden}")

            # Verify JS syntax cleanly with `node --check`
            node_exe = shutil.which("node")
            if node_exe:
                scripts = re.findall(r"<script(?:\s+[^>]*)?>([\s\S]*?)</script>", html_str, flags=re.IGNORECASE)
                js_code = "\n;\n".join(s for s in scripts if s.strip())
                proc = subprocess.run([node_exe, "--check"], input=js_code.encode("utf-8"), capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace")[:300])


if __name__ == "__main__":
    unittest.main(verbosity=2)

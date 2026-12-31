"""
tests/test_live_avatar.py - Offline Unit & Security Tests for Live AI Avatar (Anti-429 + 3D + Gender Isolation)
Covers:
1. Telegram WebApp `initData` HMAC-SHA256 verification across `/api/live/turn`, `/api/live/reply`,
   `/api/live/tts`, `/api/live/chat`, and `/api/live/diag` (valid -> 200, missing/tampered/expired -> 401,
   unapproved under lock -> 403, `LIVE_DEV_BYPASS=true` strictly localhost-only).
2. `/live` Bot command & natural triggers returning EXACTLY 1 `web_app` button (`🎙️ ចាប់ផ្ដើម Live AI Call`).
3. `/api/live/turn` dedupes `GEMINI_API_KEYS` + `GEMINI_API_KEY` (and orders `aiplatform` first for `AQ.` keys!),
   rotates across all keys via Redis/memory, and falls back across ALL 4 models:
   `gemini-2.5-flash` -> `gemini-2.5-flash-lite` -> `gemini-2.0-flash` -> `gemini-2.0-flash-lite`
   (never sending `thinkingConfig` to `-lite` or `2.0`).
4. When D-ID fails/429s/times out -> `/api/live/turn` STILL returns `200`, `ok=True`, non-empty `audio_base64`,
   `d_id_fallback=True` (NOT `429 RPM` error!).
5. When ALL LLM keys/models return `429` -> returns structured `error_source="gemini_llm"`, `error_kind`
   (`"rpm"` with `retry_after_sec=12` vs `"daily_quota"` with `retry_after_sec=60`), plus optional
   `GROQ_API_KEY` backup when configured!
6. `GET /api/live/diag` protected telemetry with ZERO secret leakage.
7. Frontend HTML/JS (`GET /live?mode=avatar`): `isRequestInFlight` lock, cooldown countdown + manual retry
   (ZERO 3s auto-retry storm!), Hybrid `SpeechRecognition` (`km-KH`) -> `MediaRecorder` fallback,
   100% isolated `live_avatar_male` vs `live_avatar_female` & `customGlbByGender`, zero `innerHTML`, `node --check`.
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
import talking_head as th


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
    """Drives `api.index.handler` completely in-memory without binding a TCP socket."""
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
                st_m, b_m = fn({}, b'{"text":"hi"}')
                self.assertEqual(st_m, 401)
                self.assertFalse(b_m["ok"])
                st_t, b_t = fn({"X-Telegram-Init-Data": tampered_init}, b'{"text":"hi"}')
                self.assertEqual(st_t, 401)
                self.assertFalse(b_t["ok"])

            st_dm, _ = las.handle_live_avatar_diag({})
            self.assertEqual(st_dm, 401)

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

    def test_02_live_command_single_button_launch_preserved(self):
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
        self.assertIn("mode=avatar", kb[0][0]["web_app"]["url"])

        for phrase in ("live chat", "និយាយផ្ទាល់", "បើក avatar"):
            sent.clear()
            with patch.dict(os.environ, {"WEBAPP_BASE_URL": "https://dara-bot.vercel.app", "BOT_ACCESS_LOCK_ENABLED": "false"}):
                self.assertTrue(feature_router.dispatch_force_reply_text(bot, chat_id=12345, message_id=10, text=phrase))
            self.assertEqual(sent[0][2]["reply_markup"]["inline_keyboard"][0][0]["text"], "🎙️ ចាប់ផ្ដើម Live AI Call")

    def test_03_deduped_keys_aq_url_order_and_full_4_model_fallback_on_429(self):
        # Dedupes GEMINI_API_KEYS + GEMINI_API_KEY cleanly and orders aiplatform FIRST for AQ. keys!
        k1 = "AIzaFakeKey1_11111111111111111111"
        k2 = "AQ.FakeVertexKey2_22222222222222"
        k3 = "AIzaFakeKey3_33333333333333333333"
        env_keys = {
            "GEMINI_API_KEYS": f" {k1} , {k2}\n{k1} ",
            "GEMINI_API_KEY": k3,
            "UPSTASH_REDIS_REST_URL": "https://fake-upstash.upstash.io",
            "UPSTASH_REDIS_REST_TOKEN": "fake_upstash_tok_unit_test",
            "GROQ_API_KEY": "",
        }
        for i in range(1, 11):
            env_keys[f"GEMINI_API_KEY_{i}"] = ""

        urls_k2 = las._build_gemini_urls_for_key("gemini-2.5-flash", k2)
        self.assertTrue(urls_k2[0].startswith("https://aiplatform.googleapis.com/"), "AQ. keys must try aiplatform FIRST!")

        attempts = []
        redis_cmds = []

        def _fake_http_post(url, headers=None, json=None, timeout=None, data=None):
            if url.endswith("/pipeline"):
                redis_cmds.append(json)
                if json and json[0][0] == "INCR":
                    return _FakeResp(200, [{"result": 1}, {"result": [None] * (len(json[1]) - 1)}])
                return _FakeResp(200, [{"result": "OK"}])

            attempts.append((url, (headers or {}).get("x-goog-api-key", ""), json))
            # First 3 models return 429 across all 3 keys -> must reach 4th model `gemini-2.0-flash-lite`!
            if "gemini-2.0-flash-lite:" in url:
                return _FakeResp(200, {
                    "candidates": [{
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": "[[EMOTION]] happy\n[[REPLY]] ចាស សួស្ដីបង! ខ្ញុំស្ដាប់បានច្បាស់ណាស់។"}]},
                    }]
                })
            return _FakeResp(429, {"error": {"message": "RESOURCE_EXHAUSTED: RPM exceeded"}})

        with patch.dict(os.environ, env_keys), \
             patch("http_client.http_post", side_effect=_fake_http_post):
            deduped = las.get_live_gemini_keys()
            self.assertEqual(len(deduped), 3)
            self.assertEqual(set(deduped), {k1, k2, k3})

            res = las._call_gemini_live_reply_detailed(gender="female", text="តេស្ត 4 models", max_output_tokens=512)

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["model_used"], "gemini-2.0-flash-lite")
        self.assertIn("ចាស", res["reply_text"])

        # Verify all 4 models were traversed in exact priority order & zero thinkingConfig on -lite/2.0!
        models_hit = []
        for u, _k, payload in attempts:
            for m in las.LIVE_AVATAR_MODELS:
                if f"/{m}:" in u:
                    if m not in models_hit:
                        models_hit.append(m)
                    if m != "gemini-2.5-flash":
                        self.assertNotIn("thinkingConfig", payload["generationConfig"])
                    else:
                        self.assertEqual(payload["generationConfig"].get("thinkingConfig", {}).get("thinkingBudget"), 0)
        self.assertEqual(models_hit, list(las.LIVE_AVATAR_MODELS))

        # Verify Redis rotation + 65s cooldown commands fired
        flat_cmds = [c for batch in redis_cmds for c in batch]
        self.assertTrue(any(c[0] == "INCR" and c[1] == "live:key_rr" for c in flat_cmds))
        self.assertTrue(any(c[0] == "SET" and c[1].startswith("live:cd:") and c[4] == 65 for c in flat_cmds))

    def test_04_all_429_returns_structured_error_source_kind_retry_after_and_groq_backup(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        base_env = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
            "GROQ_API_KEY": "",
            "D_ID_API_KEY": "",
        }

        # 1) All Gemini keys/models return RPM 429 -> HTTP 429, error_source="gemini_llm", error_kind="rpm", retry_after_sec >= 10
        with patch.dict(os.environ, base_env), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKeyRPM11111111111111111111"]), \
             patch("http_client.http_post", return_value=_FakeResp(429, {"error": {"message": "Rate limit RPM exceeded"}})):
            st_rpm, res_rpm = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "fast", "text": "សួស្ដី"}).encode("utf-8"),
            )
        self.assertEqual(st_rpm, 429)
        self.assertFalse(res_rpm["ok"])
        self.assertEqual(res_rpm["error_source"], "gemini_llm")
        self.assertEqual(res_rpm["error_kind"], "rpm")
        self.assertGreaterEqual(res_rpm["retry_after_sec"], 10)

        # 2) Daily Quota 429 -> error_kind="daily_quota", retry_after_sec == 60
        las.reset_live_rotation_state()
        gkm.clear_key_cooldowns(remove_disk_file=False)
        with patch.dict(os.environ, base_env), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKeyDay11111111111111111111"]), \
             patch("http_client.http_post", return_value=_FakeResp(429, {"error": {"message": "GenerateRequestsPerDayPerProjectPerModel quota exceeded"}})):
            st_day, res_day = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "fast", "text": "សួស្ដី"}).encode("utf-8"),
            )
        self.assertEqual(st_day, 429)
        self.assertEqual(res_day["error_source"], "gemini_llm")
        self.assertEqual(res_day["error_kind"], "daily_quota")
        self.assertEqual(res_day["retry_after_sec"], 60)

        # 3) Optional GROQ_API_KEY free backup saves the turn when all Gemini keys return 429!
        las.reset_live_rotation_state()
        gkm.clear_key_cooldowns(remove_disk_file=False)
        mp3_b64 = base64.b64encode(b"ID3_GROQ_MP3_" + b"\x00" * 160).decode("ascii")

        def _fake_all_429_then_groq(url, headers=None, json=None, timeout=None, data=None):
            if "api.groq.com" in url:
                return _FakeResp(200, {
                    "choices": [{"message": {"content": "[[EMOTION]] happy\n[[REPLY]] បាទ សួស្ដីបង! ខ្ញុំរួចរាល់ជួយបងហើយ។"}}]
                })
            return _FakeResp(429, {"error": {"message": "RPM exceeded"}})

        with patch.dict(os.environ, dict(base_env, GROQ_API_KEY="gsk_fake_groq_backup_unit_test")), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKey1111111111111111111111"]), \
             patch("http_client.http_post", side_effect=_fake_all_429_then_groq):
            st_gq, res_gq = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "fast", "text": "សួស្ដី"}).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_gq, 200)
        self.assertTrue(res_gq["ok"])
        self.assertIn("groq:", res_gq["model_used"])
        self.assertEqual(res_gq["audio_base64"], mp3_b64)

    def test_05_did_429_or_timeout_never_fails_live_turn_and_diag_is_safe(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        fake_jpg_b64 = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x11" * 120).decode("ascii")
        fake_mp3_b64 = base64.b64encode(b"ID3_MP3_" + b"\x22" * 120).decode("ascii")

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "D_ID_API_KEY": "fake_user:SECRET_DID_KEY_DO_NOT_LEAK",
            "CRON_SECRET": "fake_cron_secret_123",
            "GEMINI_API_KEYS": "AIzaFakeKeyA111111111111111111111,AIzaFakeKeyB222222222222222222222",
            "GEMINI_API_KEY": "",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
            "GROQ_API_KEY": "",
        }
        with patch.dict(os.environ, env_cfg):
            # When D-ID hits 429 / fails -> /api/live/turn STILL returns 200 ok=True + audio_base64!
            st_t, res_t = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({
                    "gender": "female",
                    "voice_mode": "fast",
                    "text": "សួស្ដី",
                    "custom_photo_base64": fake_jpg_b64,
                }).encode("utf-8"),
                llm_fn=lambda **kw: (True, "សួស្ដី", "ចាស សួស្ដីបង!", "happy", False, ""),
                edge_tts_fn=lambda t, v: fake_mp3_b64,
                talking_head_fn=lambda **kw: (False, {"ok": False, "error": "TalkCreateHTTP429"}),
            )
            self.assertEqual(st_t, 200)
            self.assertTrue(res_t["ok"])
            self.assertEqual(res_t["audio_base64"], fake_mp3_b64)
            self.assertIsNone(res_t["video_url"])
            self.assertTrue(res_t["d_id_fallback"])
            self.assertNotIn("SECRET_DID_KEY", json.dumps(res_t))

            # GET /api/live/diag over HTTP: 401 without auth; 200 with initData or X-Cron-Secret, ZERO secrets!
            st_d401, _, _ = _http_call("GET", "/api/live/diag")
            self.assertEqual(st_d401, 401)

            st_d200, _, b_d200 = _http_call("GET", "/api/live/diag", headers={"X-Telegram-Init-Data": valid_init})
            self.assertEqual(st_d200, 200)
            diag_raw = b_d200.decode("utf-8")
            diag_j = json.loads(diag_raw)
            self.assertTrue(diag_j["ok"])
            self.assertGreaterEqual(diag_j["keys_count"], 2)
            self.assertEqual(diag_j["live_model_chain"], list(las.LIVE_AVATAR_MODELS))
            self.assertTrue(diag_j["d_id_enabled"])
            self.assertFalse(diag_j["groq_enabled"])
            self.assertEqual(diag_j["last_error_source"], "d_id")
            self.assertNotIn("AIza", diag_raw)
            self.assertNotIn("SECRET_DID_KEY", diag_raw)
            self.assertNotIn("fake_cron_secret", diag_raw)

    def test_06_frontend_single_flight_lock_cooldown_hybrid_stt_gender_isolation_and_js_syntax(self):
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
                "isRequestInFlight",
                "startCooldownCountdown",
                "btnManualRetry",
                "🔄 សាកម្ដងទៀត",
                "SpeechRecognition",
                "km-KH",
                "live_avatar_male",
                "live_avatar_female",
                "customGlbByGender",
                "syncThreeSceneForCurrentGender",
                "three.min.js",
                "GLTFLoader.js",
                "drawCanvas2DFallback",
                "echoLocked",
                "ECHO_COOLDOWN_MS = 450",
                "MIN_SPEECH_MS = 450",
                "audioBitsPerSecond: 16000",
                "/api/live/turn",
                "X-Telegram-Init-Data",
                "history = []",
                "textContent",
            ):
                self.assertIn(required, html_str, f"Missing frontend capability: {required}")

            # Must NOT contain 3-second infinite auto-retry storm or innerHTML or robotic labels or secrets
            self.assertNotIn("executeSingleTurn(payloadPart, true)", html_str)
            self.assertNotIn("retryTimer", html_str)
            self.assertNotIn("(Piseth)", html_str)
            self.assertNotIn("(Sreymom)", html_str)
            self.assertNotIn("innerHTML", html_str)
            self.assertNotIn("AIza", html_str)
            self.assertNotIn("AQ.", html_str)

            # Verify JS syntax cleanly with `node --check`
            node_exe = shutil.which("node")
            if node_exe:
                scripts = re.findall(r"<script(?:\s+[^>]*)?>([\s\S]*?)</script>", html_str, flags=re.IGNORECASE)
                js_code = "\n;\n".join(s for s in scripts if s.strip())
                proc = subprocess.run([node_exe, "--check"], input=js_code.encode("utf-8"), capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace")[:300])


if __name__ == "__main__":
    unittest.main(verbosity=2)

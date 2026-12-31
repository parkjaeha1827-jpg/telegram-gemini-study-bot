"""
tests/test_live_avatar.py - Offline Unit & Security Tests for Live AI Avatar (3D + Anti-429 + Talking-Head)
Covers:
1. Telegram WebApp `initData` HMAC-SHA256 verification (valid -> 200, missing/tampered/expired -> 401,
   unapproved under lock -> 403, `LIVE_DEV_BYPASS=true` strictly localhost-only) across `/api/live/turn`,
   `/api/live/reply`, `/api/live/tts`, and `/api/live/chat`.
2. `/live` Bot command & natural triggers returning EXACTLY 1 `web_app` button (`🎙️ ចាប់ផ្ដើម Live AI Call`).
3. `POST /api/live/turn` single combined endpoint:
   - Exactly **1 LLM call + 1 TTS call** per turn (NOT 3-5!) with `thinkingBudget == 0` & `maxOutputTokens == 512`.
   - `voice_mode == "fast"` uses `edge-tts` MP3 directly (`tts_provider_used == "edge-tts"`).
   - `voice_mode == "natural"` silently falls back to `edge-tts` MP3 on Gemini TTS `HTTP 429` with
     `ok == True`, non-empty `audio_base64`, and ZERO `⚠️ សេវា AI កំពុងមមាញឹក` error!
4. Upstash Redis + memory round-robin key rotation (`live:key_rr`, `live:cd:{idx}:{model}`) and
   automatic 429 failover across `key#1..4` -> `gemini-2.5-flash-lite` (no `thinkingConfig` on `-lite`!).
5. `talking_head.py`: disabled cleanly when `D_ID_API_KEY` unset; returns `video_url` with zero
   secret leak when mocked `D_ID_API_KEY` is configured (standalone + inside `/api/live/turn`).
6. Frontend HTML/JS (`GET /live?mode=avatar`):
   - Echo-Lock (`echoLocked`, `ECHO_COOLDOWN_MS = 450`), min-speech VAD gate (`MIN_SPEECH_MS = 450`),
     16kbps opus, 3D Three.js + WebGL + Canvas 2.5D fallback, `.glb` upload + ARKit blendshapes,
     `⚡ រហ័ស` | `🎙️ ធម្មជាតិ`, `/api/live/turn`, zero `innerHTML`, zero `(Piseth)`/`(Sreymom)`,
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
    def __init__(self, status_code: int, data=None, content: bytes = b""):
        self.status_code = status_code
        self._data = data if data is not None else {}
        self.content = content

    def json(self):
        return self._data


class TestLiveAIAvatar(unittest.TestCase):
    BOT_TOKEN = "99887766:AAFakeUnitTestBotToken_LiveAvatar_12345"

    def setUp(self):
        las.reset_live_rotation_state()
        gkm.clear_model_key_cooldowns()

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

    def test_03_live_turn_single_llm_single_tts_512_tokens_and_silent_429_tts_fallback(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "ELEVENLABS_API_KEY": "",
            "D_ID_API_KEY": "",
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }

        llm_payloads = []
        tts_calls = []

        def _fake_http_post(url, headers=None, json=None, timeout=None, data=None):
            if "generateContent" in url and "preview-tts" in url:
                tts_calls.append(("gemini-tts", url))
                # Simulate Gemini TTS HTTP 429 rate limit!
                return _FakeResp(429, {"error": {"message": "RESOURCE_EXHAUSTED"}})
            if "generateContent" in url:
                llm_payloads.append((url, json))
                return _FakeResp(200, {
                    "candidates": [{
                        "finishReason": "STOP",
                        "content": {
                            "parts": [{"text": "[[EMOTION]] happy\n[[REPLY]] បាទ សួស្ដីបង! ថ្ងៃនេះខ្ញុំរីករាយណាស់ដែលបានជួយបង។"}]
                        },
                    }]
                })
            return _FakeResp(404)

        edge_calls = []

        def _fake_edge_tts(txt, voice):
            edge_calls.append((txt, voice))
            return base64.b64encode(b"ID3_FAST_MP3_" + b"\x00" * 160).decode("ascii")

        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKeyOne111111111111111111111"]), \
             patch("http_client.http_post", side_effect=_fake_http_post):
            # 1) Natural mode + Gemini TTS returns HTTP 429 -> silent auto-fallback to edge-tts!
            st_nat, res_nat = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "natural", "voice_name": "Charon", "text": "សួស្ដី"}).encode("utf-8"),
                edge_tts_fn=_fake_edge_tts,
            )

        self.assertEqual(st_nat, 200)
        self.assertTrue(res_nat["ok"])
        self.assertIsNotNone(res_nat["audio_base64"])
        self.assertEqual(res_nat["audio_mime"], "audio/mpeg")
        self.assertEqual(res_nat["tts_provider_used"], "edge-tts")
        self.assertNotIn("មមាញឹក", res_nat.get("reply_text", ""))
        self.assertNotIn("error", res_nat)

        # Verify EXACTLY 1 LLM call with maxOutputTokens=512 & thinkingBudget=0, and 1 edge-tts call!
        self.assertEqual(len(llm_payloads), 1)
        gen_cfg = llm_payloads[0][1]["generationConfig"]
        self.assertEqual(gen_cfg["maxOutputTokens"], 512)
        self.assertEqual(gen_cfg["thinkingConfig"]["thinkingBudget"], 0)
        self.assertEqual(len(tts_calls), 1)
        self.assertEqual(len(edge_calls), 1)

        # 2) Fast mode -> skips Gemini TTS completely (0 Gemini TTS calls, 1 LLM + 1 edge-tts!)
        llm_payloads.clear()
        tts_calls.clear()
        edge_calls.clear()
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKeyOne111111111111111111111"]), \
             patch("http_client.http_post", side_effect=_fake_http_post):
            st_fast, res_fast = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "voice_mode": "fast", "text": "សួស្ដី"}).encode("utf-8"),
                edge_tts_fn=_fake_edge_tts,
            )
        self.assertEqual(st_fast, 200)
        self.assertTrue(res_fast["ok"])
        self.assertEqual(res_fast["tts_provider_used"], "edge-tts")
        self.assertEqual(res_fast["voice_used"], "km-KH-SreymomNeural")
        self.assertEqual(len(llm_payloads), 1)
        self.assertEqual(len(tts_calls), 0, "Fast mode must not spend Gemini TTS quota")
        self.assertEqual(len(edge_calls), 1)
        # Strict female persona check (male `បាទ` from fake response gets enforced into `ចាស`!)
        self.assertNotIn("បាទ", res_fast["reply_text"])
        self.assertIn("ចាស", res_fast["reply_text"])

    def test_04_redis_key_rotation_and_429_failover_to_keys_2_4_and_flash_lite(self):
        four_keys = [
            "AIzaFakeKey1_11111111111111111111",
            "AIzaFakeKey2_22222222222222222222",
            "AIzaFakeKey3_33333333333333333333",
            "AIzaFakeKey4_44444444444444444444",
        ]
        redis_cmds_seen = []
        gemini_attempts = []

        def _fake_http_post(url, headers=None, json=None, timeout=None, data=None):
            if url.endswith("/pipeline"):
                redis_cmds_seen.append(json)
                if json and json[0][0] == "INCR":
                    return _FakeResp(200, [{"result": 1}, {"result": [None] * (len(json[1]) - 1)}])
                return _FakeResp(200, [{"result": "OK"}])

            key_used = (headers or {}).get("x-goog-api-key", "")
            gemini_attempts.append((url, key_used, json))
            # All 4 keys hit 429 on gemini-2.5-flash -> must rotate key#1..4 then fallback to gemini-2.5-flash-lite!
            if "gemini-2.5-flash:" in url:
                return _FakeResp(429, {"error": {"message": "Quota exceeded"}})
            if "gemini-2.5-flash-lite:" in url:
                return _FakeResp(200, {
                    "candidates": [{
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": "[[EMOTION]] calm\n[[REPLY]] ចាស ខ្ញុំស្ដាប់បានច្បាស់ហើយបង។"}]},
                    }]
                })
            return _FakeResp(500)

        with patch.dict(os.environ, {
            "UPSTASH_REDIS_REST_URL": "https://fake-upstash.upstash.io",
            "UPSTASH_REDIS_REST_TOKEN": "fake_upstash_tok_unit_test",
        }), patch("gemini_key_manager.get_ordered_keys", return_value=four_keys), \
            patch("http_client.http_post", side_effect=_fake_http_post):
            ok, _u, rep, emo, _max, err = las._call_gemini_live_reply(
                gender="female",
                text="តេស្ត 429",
                max_output_tokens=512,
            )

        self.assertTrue(ok, f"Expected fallback success, got err={err}")
        self.assertEqual(emo, "calm")
        self.assertIn("ចាស", rep)

        # Verify Redis INCR live:key_rr + SET live:cd:{idx}:gemini-2.5-flash EX 65 were called!
        flat_cmds = [cmd for batch in redis_cmds_seen for cmd in batch]
        self.assertTrue(any(c[0] == "INCR" and c[1] == "live:key_rr" for c in flat_cmds))
        self.assertTrue(any(c[0] == "SET" and c[1].startswith("live:cd:") and c[3] == "EX" and c[4] == 65 for c in flat_cmds))

        # Verify all 4 keys were tried on gemini-2.5-flash before falling back to gemini-2.5-flash-lite
        flash_keys_tried = [k for u, k, _p in gemini_attempts if "gemini-2.5-flash:" in u]
        self.assertEqual(len(flash_keys_tried), 4)
        self.assertEqual(set(flash_keys_tried), set(four_keys))

        # Verify gemini-2.5-flash-lite attempt NEVER sent `thinkingConfig` (AGENTS.md rule!)
        lite_attempts = [(u, p) for u, _k, p in gemini_attempts if "gemini-2.5-flash-lite:" in u]
        self.assertEqual(len(lite_attempts), 1)
        self.assertNotIn("thinkingConfig", lite_attempts[0][1]["generationConfig"])

    def test_05_talking_head_adapter_disabled_and_mocked_did_video_url(self):
        # 1) Disabled cleanly when D_ID_API_KEY & SIMLI_API_KEY unset
        with patch.dict(os.environ, {"D_ID_API_KEY": "", "SIMLI_API_KEY": ""}):
            self.assertFalse(th.is_talking_head_enabled())
            self.assertEqual(th.get_talking_head_provider_name(), "none")
            ok_d, pay_d = th.create_did_talk_from_media(image_b64="AAAA", audio_b64="BBBB")
            self.assertFalse(ok_d)
            self.assertFalse(pay_d["enabled"])

        # 2) Mocked D_ID_API_KEY -> uploads photo + audio, creates talk, polls to video_url, zero secret leak!
        secret_did_key = "fake_did_user:SECRET_DID_TOKEN_987654"
        fake_jpg_b64 = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x11" * 120).decode("ascii")
        fake_mp3_b64 = base64.b64encode(b"ID3_MP3_" + b"\x22" * 120).decode("ascii")

        def _fake_did_post(url, headers=None, json=None, data=None, timeout=None):
            if url.endswith("/images"):
                return _FakeResp(201, {"url": "https://d-id-images.example/avatar.jpg"})
            if url.endswith("/audios"):
                return _FakeResp(201, {"url": "https://d-id-audios.example/reply.mp3"})
            if url.endswith("/talks"):
                return _FakeResp(201, {"id": "tlk_unit_123", "status": "created"})
            return _FakeResp(404)

        def _fake_did_get(url, headers=None, timeout=None):
            if url.endswith("/talks/tlk_unit_123"):
                return _FakeResp(200, {
                    "id": "tlk_unit_123",
                    "status": "done",
                    "result_url": "https://d-id-talks.example/tlk_unit_123.mp4",
                })
            return _FakeResp(404)

        with patch.dict(os.environ, {"D_ID_API_KEY": secret_did_key, "SIMLI_API_KEY": ""}), \
             patch("http_client.http_post", side_effect=_fake_did_post), \
             patch("http_client.http_get", side_effect=_fake_did_get):
            self.assertTrue(th.is_talking_head_enabled())
            self.assertEqual(th.get_talking_head_provider_name(), "d-id")
            ok_v, pay_v = th.create_did_talk_from_media(
                image_b64=fake_jpg_b64,
                image_mime="image/jpeg",
                audio_b64=fake_mp3_b64,
                audio_mime="audio/mpeg",
                poll_interval_sec=0.01,
            )
            self.assertTrue(ok_v, pay_v)
            self.assertEqual(pay_v["video_url"], "https://d-id-talks.example/tlk_unit_123.mp4")
            self.assertNotIn("SECRET_DID_TOKEN", json.dumps(pay_v))

            # Integrated inside POST /api/live/turn with custom_photo_base64!
            valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
            with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": self.BOT_TOKEN, "LIVE_DEV_BYPASS": "false", "BOT_ACCESS_LOCK_ENABLED": "false"}):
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
                )
            self.assertEqual(st_t, 200)
            self.assertTrue(res_t["ok"])
            self.assertTrue(res_t["talking_head_enabled"])
            self.assertEqual(res_t["video_url"], "https://d-id-talks.example/tlk_unit_123.mp4")
            self.assertNotIn("SECRET_DID_TOKEN", json.dumps(res_t))

    def test_06_http_routes_3d_avatar_echo_lock_vad_glb_and_js_syntax(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        with patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "D_ID_API_KEY": "",
        }):
            # 1) GET /live?mode=avatar serves 3D Interactive Human Avatar Mini App with no-store
            st_html, hdr_html, body_html = _http_call("GET", "/live?mode=avatar")
            self.assertEqual(st_html, 200)
            self.assertIn("no-store", hdr_html.get("cache-control", ""))
            html_str = body_html.decode("utf-8")
            for required in (
                "telegram-web-app.js",
                "three.min.js",
                "GLTFLoader.js",
                "WebGLRenderer",
                "buildProceduralHuman3D",
                "drawCanvas2DFallback",
                "loadCustomGlbFile",
                ".glb",
                "jawOpen",
                "eyeBlinkLeft",
                "talkingHeadVideo",
                "D_ID_API_KEY",
                "👨 ប្រុស",
                "👩 ស្រី",
                "⚡ រហ័ស",
                "🎙️ ធម្មជាតិ",
                "📞 ចាប់ផ្ដើមនិយាយផ្ទាល់",
                "🔴 បញ្ចប់ការហៅ",
                "echoLocked",
                "ECHO_COOLDOWN_MS = 450",
                "MIN_SPEECH_MS = 450",
                "NOISE_CALIB_MS = 500",
                "audioBitsPerSecond: 16000",
                "/api/live/turn",
                "X-Telegram-Init-Data",
                "history = []",
                "textContent",
            ):
                self.assertIn(required, html_str, f"Missing frontend capability: {required}")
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

            # 2) HTTP POST /api/live/turn enforces 401 when missing initData, 200 when signed
            st_401, _, _ = _http_call("POST", "/api/live/turn", body=b'{"gender":"male","text":"hi"}', headers={"Content-Type": "application/json"})
            self.assertEqual(st_401, 401)

            mp3_b64 = base64.b64encode(b"ID3_UNIT_MP3_" + b"\x00" * 160).decode("ascii")
            with patch("live_avatar_service._call_gemini_live_reply", return_value=(True, "សួស្ដី", "បាទ សួស្ដីបង!", "happy", False, "")), \
                 patch("live_avatar_service.synthesize_khmer_edge_tts", return_value=mp3_b64):
                st_200, _, b_200 = _http_call(
                    "POST",
                    "/api/live/turn",
                    body=json.dumps({"gender": "male", "voice_mode": "fast", "text": "សួស្ដី"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Telegram-Init-Data": valid_init},
                )
            self.assertEqual(st_200, 200)
            parsed = json.loads(b_200.decode("utf-8"))
            self.assertTrue(parsed["ok"])
            self.assertEqual(parsed["tts_provider_used"], "edge-tts")
            self.assertEqual(parsed["audio_mime"], "audio/mpeg")
            self.assertIsInstance(parsed["latency_ms"], int)


if __name__ == "__main__":
    unittest.main(verbosity=2)

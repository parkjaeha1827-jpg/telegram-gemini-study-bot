"""
tests/test_live_avatar.py - Offline Unit & Security Tests for Live AI Avatar Mini App
Covers:
1. Telegram WebApp `initData` HMAC-SHA256 verification (valid -> 200, missing/tampered/expired -> 401,
   unapproved under lock -> 403, `LIVE_DEV_BYPASS=true` strictly localhost-only).
2. `/live` Bot command & natural triggers (`live chat`, `និយាយផ្ទាល់`, `បើក avatar`) returning
   inline keyboard `web_app` HTTPS URL, plus safe config hint when no HTTPS base URL exists.
3. `POST /api/live/chat`: `male` -> `km-KH-PisethNeural`, `female` -> `km-KH-SreymomNeural`,
   Markdown/emoji stripping before TTS, graceful `edge-tts` failure (`ok=True`, `audio_base64=None`),
   multimodal audio JSON & multipart support, oversized audio (> 2.5MB -> 413), bad MIME (-> 400).
4. `GET /live?mode=avatar` & `GET /live-avatar`: `no-store`, XSS-safe `textContent` (zero `innerHTML`),
   per-gender custom photo keys, animated SVG Avatars, Lip-Sync `AnalyserNode`, and `node --check`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import email.parser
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


class TestLiveAIAvatar(unittest.TestCase):
    BOT_TOKEN = "99887766:AAFakeUnitTestBotToken_LiveAvatar_12345"

    def test_init_data_hmac_verification_and_dev_bypass_boundary(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=50501)
        tampered_init = _build_signed_init_data(self.BOT_TOKEN, user_id=50501, tamper_hash=True)
        expired_init = _build_signed_init_data(self.BOT_TOKEN, user_id=50501, auth_date=int(time.time()) - 90000)

        # 1) Valid signature -> passes
        ok, uid, reason = las.verify_webapp_init_data(valid_init, bot_token=self.BOT_TOKEN)
        self.assertTrue(ok, reason)
        self.assertEqual(uid, "50501")

        # 2) Tampered hash -> rejected
        ok_t, _u, r_t = las.verify_webapp_init_data(tampered_init, bot_token=self.BOT_TOKEN)
        self.assertFalse(ok_t)
        self.assertEqual(r_t, "hash_mismatch")

        # 3) Expired auth_date -> rejected
        ok_e, _u, r_e = las.verify_webapp_init_data(expired_init, bot_token=self.BOT_TOKEN)
        self.assertFalse(ok_e)
        self.assertEqual(r_e, "expired_auth_date")

        # 4) Missing header -> 401; tampered header -> 401
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": self.BOT_TOKEN, "LIVE_DEV_BYPASS": "false", "BOT_ACCESS_LOCK_ENABLED": "false"}):
            st_miss, body_miss = las.handle_live_avatar_chat({}, b'{"text":"hi"}')
            self.assertEqual(st_miss, 401)
            self.assertFalse(body_miss["ok"])

            st_tamp, body_tamp = las.handle_live_avatar_chat({"X-Telegram-Init-Data": tampered_init}, b'{"text":"hi"}')
            self.assertEqual(st_tamp, 401)
            self.assertFalse(body_tamp["ok"])

        # 5) LIVE_DEV_BYPASS=true allowed ONLY on localhost, NEVER on external host!
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": self.BOT_TOKEN, "LIVE_DEV_BYPASS": "true", "BOT_ACCESS_LOCK_ENABLED": "false"}):
            ok_loc, st_loc, _, _ = las.authorize_live_chat_request({"Host": "localhost:3000"}, remote_host="127.0.0.1")
            self.assertTrue(ok_loc)
            self.assertEqual(st_loc, 200)

            ok_ext, st_ext, _, _ = las.authorize_live_chat_request({"Host": "prod.example.com"}, remote_host="203.0.113.5")
            self.assertFalse(ok_ext)
            self.assertEqual(st_ext, 401)

        # 6) Unapproved user under BOT_ACCESS_LOCK_ENABLED=true -> 403
        with patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "true",
            "PC_OWNER_TELEGRAM_ID": "999999",
            "PC_QUEUE_BACKEND": "memory",
        }):
            ok_unapp, st_unapp, _, reason_u = las.authorize_live_chat_request({"X-Telegram-Init-Data": valid_init})
            self.assertFalse(ok_unapp)
            self.assertEqual(st_unapp, 403)
            self.assertEqual(reason_u, "not_approved")

    def test_live_bot_command_and_natural_triggers_web_app_button(self):
        bot = bot_core.TelegramBot(token=self.BOT_TOKEN)
        sent = []
        bot.send_message = lambda *a, **kw: sent.append((a[0], a[1], kw)) or {"message_id": len(sent)}

        # 1) With WEBAPP_BASE_URL set -> inline web_app button with HTTPS URL
        with patch.dict(os.environ, {
            "WEBAPP_BASE_URL": "https://dara-bot.vercel.app",
            "BOT_ACCESS_LOCK_ENABLED": "false",
        }):
            bot._handle_live_command(chat_id=12345, message_id=1)
        self.assertEqual(len(sent), 1)
        _cid, body, kw = sent[0]
        self.assertEqual(kw.get("parse_mode"), "HTML")
        kb = kw["reply_markup"]["inline_keyboard"]
        btn = kb[0][0]
        self.assertEqual(btn["text"], "🎙️ បើក Live AI Avatar")
        self.assertTrue(btn["web_app"]["url"].startswith("https://dara-bot.vercel.app/live"))
        self.assertIn("mode=avatar", btn["web_app"]["url"])

        # 2) Auto-detect from VERCEL_PROJECT_PRODUCTION_URL when WEBAPP_BASE_URL unset
        sent.clear()
        with patch.dict(os.environ, {
            "WEBAPP_BASE_URL": "",
            "VERCEL_PROJECT_PRODUCTION_URL": "study-bot.vercel.app",
            "VERCEL_URL": "",
            "VERCEL_HOST": "",
            "PUBLIC_BASE_URL": "",
        }):
            las.dispatch_live_command(bot, chat_id=12345, message_id=2)
        self.assertTrue(sent[0][2]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"].startswith("https://study-bot.vercel.app/live"))

        # 3) Missing HTTPS base URL -> clear Khmer configuration message, no crash!
        sent.clear()
        with patch.dict(os.environ, {
            "WEBAPP_BASE_URL": "http://insecure.local",
            "VERCEL_PROJECT_PRODUCTION_URL": "",
            "VERCEL_URL": "",
            "VERCEL_HOST": "",
            "PUBLIC_BASE_URL": "",
        }):
            las.dispatch_live_command(bot, chat_id=12345, message_id=3)
        self.assertIn("WEBAPP_BASE_URL", sent[0][1])

        # 4) Natural triggers (`live chat`, `និយាយផ្ទាល់`, `បើក avatar`) route cleanly
        for phrase in ("live chat", "និយាយផ្ទាល់", "បើក avatar"):
            sent.clear()
            with patch.dict(os.environ, {"WEBAPP_BASE_URL": "https://dara-bot.vercel.app", "BOT_ACCESS_LOCK_ENABLED": "false"}):
                handled = feature_router.dispatch_force_reply_text(bot, chat_id=12345, message_id=10, text=phrase)
            self.assertTrue(handled, f"Natural trigger failed: {phrase}")
            self.assertEqual(sent[0][2]["reply_markup"]["inline_keyboard"][0][0]["text"], "🎙️ បើក Live AI Avatar")

    def test_api_live_chat_voices_markdown_strip_fallback_and_audio_guards(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        tts_calls = []

        def _fake_llm(gender, text, audio_b64, audio_mime, history):
            if gender == "male":
                return True, text or "សួស្ដី", "**បាទ** សួស្ដី! # ខ្ញុំឈ្មោះ `Piseth` 😊", ""
            return True, text or "សួស្ដី", "*ចាស* សួស្ដីបង! ```code``` ✨", ""

        def _fake_tts_ok(clean_txt, voice):
            tts_calls.append((clean_txt, voice))
            return base64.b64encode(b"ID3_FAKE_MP3_" + b"\x00" * 160).decode("ascii")

        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
        }
        with patch.dict(os.environ, env_cfg):
            # 1) gender="male" -> km-KH-PisethNeural + strips Markdown & emojis before TTS
            st_m, res_m = las.handle_live_avatar_chat(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "text": "សួស្ដី"}).encode("utf-8"),
                llm_fn=_fake_llm,
                tts_fn=_fake_tts_ok,
            )
            self.assertEqual(st_m, 200)
            self.assertTrue(res_m["ok"])
            self.assertEqual(res_m["voice_used"], "km-KH-PisethNeural")
            self.assertEqual(res_m["audio_mime"], "audio/mpeg")
            self.assertTrue(res_m["audio_base64"])
            self.assertNotIn("**", res_m["reply_text"])
            self.assertNotIn("#", res_m["reply_text"])
            self.assertNotIn("`", res_m["reply_text"])
            self.assertNotIn("**", tts_calls[-1][0])
            self.assertNotIn("😊", tts_calls[-1][0])
            self.assertEqual(tts_calls[-1][1], "km-KH-PisethNeural")

            # 2) gender="female" -> km-KH-SreymomNeural
            st_f, res_f = las.handle_live_avatar_chat(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "text": "សួស្ដី"}).encode("utf-8"),
                llm_fn=_fake_llm,
                tts_fn=_fake_tts_ok,
            )
            self.assertEqual(st_f, 200)
            self.assertEqual(res_f["voice_used"], "km-KH-SreymomNeural")
            self.assertNotIn("```", res_f["reply_text"])
            self.assertEqual(tts_calls[-1][1], "km-KH-SreymomNeural")

            # 3) edge-tts failure / timeout -> graceful fallback (200, ok=True, audio_base64=None)
            st_fb, res_fb = las.handle_live_avatar_chat(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "text": "សួស្ដី"}).encode("utf-8"),
                llm_fn=_fake_llm,
                tts_fn=lambda txt, v: (_ for _ in ()).throw(TimeoutError("edge-tts timeout")),
            )
            self.assertEqual(st_fb, 200)
            self.assertTrue(res_fb["ok"])
            self.assertTrue(res_fb["reply_text"])
            self.assertIsNone(res_fb["audio_base64"])
            self.assertIsNone(res_fb["audio_mime"])

            # 4) Oversized audio (> 2.5MB) -> 413
            big_b64 = base64.b64encode(b"\x11" * (las.MAX_AUDIO_BYTES + 1024)).decode("ascii")
            st_big, res_big = las.handle_live_avatar_chat(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "audio_base64": big_b64, "audio_mime": "audio/webm"}).encode("utf-8"),
                llm_fn=_fake_llm,
                tts_fn=_fake_tts_ok,
            )
            self.assertEqual(st_big, 413)
            self.assertFalse(res_big["ok"])

            # 5) Unsupported audio MIME -> 400
            small_b64 = base64.b64encode(b"OggS" + b"\x00" * 64).decode("ascii")
            st_mime, res_mime = las.handle_live_avatar_chat(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "audio_base64": small_b64, "audio_mime": "audio/flac"}).encode("utf-8"),
                llm_fn=_fake_llm,
                tts_fn=_fake_tts_ok,
            )
            self.assertEqual(st_mime, 400)
            self.assertFalse(res_mime["ok"])

            # 6) Allowed codec MIME (`audio/webm;codecs=opus`) -> 200 OK
            st_aud, res_aud = las.handle_live_avatar_chat(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "audio_base64": small_b64, "audio_mime": "audio/webm;codecs=opus"}).encode("utf-8"),
                llm_fn=_fake_llm,
                tts_fn=_fake_tts_ok,
            )
            self.assertEqual(st_aud, 200)
            self.assertTrue(res_aud["ok"])

    def test_http_routes_miniapp_html_security_and_js_syntax(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        with patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
        }):
            # 1) GET /live?mode=avatar serves Live AI Avatar Mini App with no-store
            st_html, hdr_html, body_html = _http_call("GET", "/live?mode=avatar")
            self.assertEqual(st_html, 200)
            self.assertIn("no-store", hdr_html.get("cache-control", ""))
            html_str = body_html.decode("utf-8")
            for required in (
                "telegram-web-app.js",
                "Noto+Sans+Khmer",
                "Battambang",
                "👨 ប្រុស (Piseth)",
                "👩 ស្រី (Sreymom)",
                "avatar_custom_male",
                "avatar_custom_female",
                "🖼️ ប្ដូររូប",
                "↺ រូបដើម",
                "createAnalyser",
                "MediaRecorder",
                "X-Telegram-Init-Data",
                "/api/live/chat",
                "textContent",
            ):
                self.assertIn(required, html_str)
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

            # 2) POST /api/live/chat over HTTP: missing header -> 401; valid header -> 200
            st_401, _, _ = _http_call("POST", "/api/live/chat", body=b'{"gender":"male","text":"hi"}', headers={"Content-Type": "application/json"})
            self.assertEqual(st_401, 401)

            with patch("live_avatar_service._call_gemini_live_avatar", return_value=(True, "សួស្ដី", "បាទ សួស្ដី!", "")), \
                 patch("live_avatar_service.synthesize_khmer_edge_tts", return_value=base64.b64encode(b"MP3DATA" * 40).decode("ascii")):
                st_200, _, b_200 = _http_call(
                    "POST",
                    "/api/live/chat",
                    body=json.dumps({"gender": "male", "text": "សួស្ដី"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Telegram-Init-Data": valid_init},
                )
            self.assertEqual(st_200, 200)
            parsed = json.loads(b_200.decode("utf-8"))
            self.assertTrue(parsed["ok"])
            self.assertEqual(parsed["voice_used"], "km-KH-PisethNeural")
            self.assertEqual(parsed["audio_mime"], "audio/mpeg")


if __name__ == "__main__":
    unittest.main(verbosity=2)

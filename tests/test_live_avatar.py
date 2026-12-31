"""
tests/test_live_avatar.py - Offline Unit & Security Tests for Live AI Avatar (Hands-Free Call)
Covers:
1. Telegram WebApp `initData` HMAC-SHA256 verification (valid -> 200, missing/tampered/expired -> 401,
   unapproved under lock -> 403, `LIVE_DEV_BYPASS=true` strictly localhost-only) across `/api/live/reply`,
   `/api/live/tts`, and `/api/live/chat`.
2. `/live` Bot command & natural triggers (`live chat`, `និយាយផ្ទាល់`, `បើក avatar`) returning
   EXACTLY 1 `web_app` button (`🎙️ ចាប់ផ្ដើម Live AI Call`) with HTTPS URL (`mode=avatar`).
3. `POST /api/live/reply`:
   - Gemini payload uses `maxOutputTokens >= 1024`, `thinkingConfig.thinkingBudget == 0` on `gemini-2.5-flash`
     (never on `*-lite` models).
   - `finishReason == "MAX_TOKENS"` trims cleanly to last complete sentence (`។`/`?`) without mid-word cut.
   - Strict gender persona prompts & `enforce_gender_pronouns` (male never leaks `ចាស`/`ស្រីមុំ`;
     female never leaks `បាទ`/`ខ្ញុំបាទ`).
   - Returns `sentences: [...]`, valid `emotion`, `user_transcript`, Markdown stripped.
4. `POST /api/live/tts`:
   - Primary Gemini Native Neural TTS (`Charon/Orus/Puck` male, `Aoede/Kore/Zephyr` female) wrapping
     24kHz PCM16 into valid `RIFF...WAVE` WAV bytes (`audio/wav`).
   - Clean fallback to `edge-tts` (`km-KH-PisethNeural` / `km-KH-SreymomNeural`) on Gemini TTS error/429/403.
   - Graceful fallback (`ok=True`, `audio_base64=None`, `provider="none"`) if all TTS fail.
5. `POST /api/live/chat` backward compatibility + audio size guard (> 2.5MB -> 413) + MIME guard (-> 400).
6. `GET /live?mode=avatar` HTML/JS security (`no-store`, zero `innerHTML`, zero `(Piseth)`/`(Sreymom)`,
   `switchGender` resets `history = []`, single Hands-Free Auto-VAD button, 5-viseme lip-sync, `node --check`).
7. Optional `talking_head_provider.py` disabled by default.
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
import live_avatar_service as las
import talking_head_provider as thp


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

    def test_01_init_data_hmac_verification_and_dev_bypass_boundary(self):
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

        # 4) Missing & tampered headers rejected across /reply, /tts, and /chat
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": self.BOT_TOKEN, "LIVE_DEV_BYPASS": "false", "BOT_ACCESS_LOCK_ENABLED": "false"}):
            for fn in (las.handle_live_avatar_reply, las.handle_live_avatar_tts, las.handle_live_avatar_chat):
                st_miss, body_miss = fn({}, b'{"text":"hi"}')
                self.assertEqual(st_miss, 401)
                self.assertFalse(body_miss["ok"])

                st_tamp, body_tamp = fn({"X-Telegram-Init-Data": tampered_init}, b'{"text":"hi"}')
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

    def test_02_live_command_returns_single_clean_web_app_button(self):
        bot = bot_core.TelegramBot(token=self.BOT_TOKEN)
        sent = []
        bot.send_message = lambda *a, **kw: sent.append((a[0], a[1], kw)) or {"message_id": len(sent)}

        # 1) With WEBAPP_BASE_URL set -> EXACTLY 1 inline web_app button (no duplicate legacy buttons)
        with patch.dict(os.environ, {
            "WEBAPP_BASE_URL": "https://dara-bot.vercel.app",
            "BOT_ACCESS_LOCK_ENABLED": "false",
        }):
            bot._handle_live_command(chat_id=12345, message_id=1)
        self.assertEqual(len(sent), 1)
        _cid, _body, kw = sent[0]
        self.assertEqual(kw.get("parse_mode"), "HTML")
        kb = kw["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(kb), 1, "Must show exactly 1 button row")
        self.assertEqual(len(kb[0]), 1, "Must show exactly 1 web_app button")
        btn = kb[0][0]
        self.assertEqual(btn["text"], "🎙️ ចាប់ផ្ដើម Live AI Call")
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

        # 3) Missing HTTPS base URL -> clear Khmer configuration message, no crash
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
            self.assertEqual(sent[0][2]["reply_markup"]["inline_keyboard"][0][0]["text"], "🎙️ ចាប់ផ្ដើម Live AI Call")

    def test_03_live_reply_tokens_thinking_zero_truncation_trim_and_strict_gender(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
        }

        # 1) Verify Gemini payload config: maxOutputTokens >= 1024 & thinkingBudget == 0 on 2.5-flash, omitted on *-lite
        captured_payloads = []

        class _FakeResp:
            def __init__(self, status_code, data):
                self.status_code = status_code
                self._data = data

            def json(self):
                return self._data

        def _fake_post(url, json=None, timeout=None, headers=None):
            captured_payloads.append((url, json))
            return _FakeResp(200, {
                "candidates": [{
                    "finishReason": "MAX_TOKENS",
                    "content": {
                        "parts": [{
                            "text": "[[EMOTION]] explaining\n[[REPLY]] បាទ ប្រទេសកម្ពុជាសម្បូរដំណាំស្រូវណាស់។ សេដ្ឋកិច្ចពឹងផ្អែកលើវិស័យកសិកម្ម។ វាមានសារៈសំខាន់សម្រាប់កសិ"
                        }]
                    },
                }]
            })

        with patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeTestKeyForUnitTestOnly123456"]), \
             patch("gemini_key_manager.is_model_key_in_cooldown", return_value=False), \
             patch("http_client.http_post", side_effect=_fake_post):
            ok_ai, _u, rep_txt, emo, was_max, _err = las._call_gemini_live_reply(gender="male", text="និយាយពីកម្ពុជា")
        self.assertTrue(ok_ai)
        self.assertTrue(was_max)
        self.assertEqual(emo, "explaining")
        self.assertGreaterEqual(len(captured_payloads), 1)
        first_url, first_payload = captured_payloads[0]
        gen_cfg = first_payload["generationConfig"]
        self.assertGreaterEqual(gen_cfg["maxOutputTokens"], 1024)
        if "lite" in first_url:
            self.assertNotIn("thinkingConfig", gen_cfg)
        else:
            self.assertEqual(gen_cfg.get("thinkingConfig", {}).get("thinkingBudget"), 0)

        # Verify strict gender system prompt instructions
        sys_txt = first_payload["systemInstruction"]["parts"][0]["text"]
        self.assertIn("បាទ", sys_txt)
        self.assertIn("ហាមប្រើពាក្យ «ចាស»", sys_txt)
        self.assertIn("ស្រីមុំ", sys_txt)

        # 2) MAX_TOKENS truncation trim cleanly drops `...សម្រាប់កសិ` back to last complete `។`
        trimmed, did_trim = las.trim_incomplete_sentence(rep_txt, was_max_tokens=True)
        self.assertTrue(did_trim)
        self.assertTrue(trimmed.endswith("។"))
        self.assertNotIn("សម្រាប់កសិ", trimmed)

        # 3) enforce_gender_pronouns prevents male from saying `ចាស`/`ស្រីមុំ` & female from saying `បាទ`/`ខ្ញុំបាទ`
        fixed_m = las.enforce_gender_pronouns("ចាស សួស្ដី! ខ្ញុំឈ្មោះ ស្រីមុំ នាងខ្ញុំរីករាយជួយអ្នក។", "male")
        self.assertNotIn("ចាស", fixed_m)
        self.assertNotIn("ស្រីមុំ", fixed_m)
        self.assertIn("បាទ", fixed_m)

        fixed_f = las.enforce_gender_pronouns("បាទ សួស្ដី! ខ្ញុំបាទ ពិសិដ្ឋ រីករាយជួយបង។", "female")
        self.assertNotIn("បាទ", fixed_f)
        self.assertNotIn("ពិសិដ្ឋ", fixed_f)
        self.assertIn("ចាស", fixed_f)

        # 4) handle_live_avatar_reply returns sentences[], valid emotion, trimmed reply, gender/voice
        with patch.dict(os.environ, env_cfg):
            st, res = las.handle_live_avatar_reply(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice": "Orus", "text": "សួស្ដី"}).encode("utf-8"),
                llm_fn=lambda **kw: (
                    True,
                    "សួស្ដី",
                    "**ចាស** សួស្ដីបង! ថ្ងៃនេះមានរឿងអ្វីឱ្យជួយ? វានឹងល្អសម្រាប់កសិ",
                    "happy",
                    True,
                    "",
                ),
            )
        self.assertEqual(st, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["emotion"], "happy")
        self.assertEqual(res["voice"], "Orus")
        self.assertTrue(res["truncated_trimmed"])
        self.assertNotIn("សម្រាប់កសិ", res["reply_text"])
        self.assertNotIn("ចាស", res["reply_text"])
        self.assertIn("បាទ", res["reply_text"])
        self.assertGreaterEqual(len(res["sentences"]), 1)

    def test_04_live_tts_gemini_native_wav_and_edge_fallback(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "ELEVENLABS_API_KEY": "",
        }

        # 1) PCM16 -> WAV wrapper produces valid RIFF...WAVE header
        raw_pcm = b"\x00\x01" * 2400  # 0.1s 24kHz 16-bit mono
        wav_bytes = las.wrap_pcm16_to_wav_bytes(raw_pcm, sample_rate=24000)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))
        self.assertEqual(wav_bytes[8:12], b"WAVE")
        self.assertGreater(len(wav_bytes), len(raw_pcm))

        # 2) Gemini Native TTS primary path (Charon for male, Aoede/Kore for female) + real PCM->WAV test
        wav_b64 = base64.b64encode(wav_bytes).decode("ascii")
        gem_calls = []

        def _fake_gem_tts(txt, g, voice_name):
            gem_calls.append((txt, g, voice_name))
            return wav_b64, "audio/wav", voice_name

        # Verify real synthesize_gemini_native_tts request payload & PCM->WAV wrapping
        tts_payloads = []

        class _FakeTTSResp:
            def __init__(self, sc, data):
                self.status_code = sc
                self._data = data

            def json(self):
                return self._data

        def _fake_tts_post(url, headers=None, json=None, timeout=None):
            tts_payloads.append((url, json))
            return _FakeTTSResp(200, {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "inlineData": {
                                "mimeType": "audio/L16;codec=pcm;rate=24000",
                                "data": base64.b64encode(raw_pcm).decode("ascii"),
                            }
                        }]
                    }
                }]
            })

        with patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeTestKeyForUnitTestOnly123456"]), \
             patch("gemini_key_manager.is_model_key_in_cooldown", return_value=False), \
             patch("http_client.http_post", side_effect=_fake_tts_post):
            native_res = las.synthesize_gemini_native_tts("សួស្ដីបង!", gender="male", voice_name="Charon")
        self.assertIsNotNone(native_res)
        n_b64, n_mime, n_voice = native_res
        self.assertEqual(n_mime, "audio/wav")
        self.assertEqual(n_voice, "Charon")
        self.assertTrue(base64.b64decode(n_b64).startswith(b"RIFF"))
        self.assertEqual(tts_payloads[0][1]["generationConfig"]["responseModalities"], ["AUDIO"])
        self.assertEqual(
            tts_payloads[0][1]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"],
            "Charon",
        )

        with patch.dict(os.environ, env_cfg):
            st_m, res_m = las.handle_live_avatar_tts(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "text": "**សួស្ដី** បង! 😊"}).encode("utf-8"),
                gemini_tts_fn=_fake_gem_tts,
            )
            self.assertEqual(st_m, 200)
            self.assertTrue(res_m["ok"])
            self.assertEqual(res_m["provider"], "gemini-tts")
            self.assertEqual(res_m["voice_used"], "Charon")
            self.assertEqual(res_m["audio_mime"], "audio/wav")
            decoded_wav = base64.b64decode(res_m["audio_base64"])
            self.assertTrue(decoded_wav.startswith(b"RIFF"))
            self.assertNotIn("**", gem_calls[-1][0])
            self.assertNotIn("😊", gem_calls[-1][0])

            st_f, res_f = las.handle_live_avatar_tts(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "voice": "Kore", "text": "ចាស សួស្ដីបង!"}).encode("utf-8"),
                gemini_tts_fn=_fake_gem_tts,
            )
            self.assertEqual(st_f, 200)
            self.assertEqual(res_f["voice_used"], "Kore")
            self.assertEqual(res_f["provider"], "gemini-tts")

            # 3) Gemini TTS fails (429/403/None) -> clean fallback to edge-tts
            st_fb, res_fb = las.handle_live_avatar_tts(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "female", "text": "សួស្ដី"}).encode("utf-8"),
                gemini_tts_fn=lambda t, g, v: None,
                edge_tts_fn=lambda t, v: base64.b64encode(b"ID3_EDGE_FALLBACK_" + b"\x00" * 120).decode("ascii"),
            )
            self.assertEqual(st_fb, 200)
            self.assertTrue(res_fb["ok"])
            self.assertEqual(res_fb["provider"], "edge-tts")
            self.assertEqual(res_fb["voice_used"], "km-KH-SreymomNeural")
            self.assertEqual(res_fb["audio_mime"], "audio/mpeg")

            # 4) Both fail -> graceful text-only response (ok=True, audio_base64=None)
            st_none, res_none = las.handle_live_avatar_tts(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "text": "សួស្ដី"}).encode("utf-8"),
                gemini_tts_fn=lambda t, g, v: (_ for _ in ()).throw(RuntimeError("429")),
                edge_tts_fn=lambda t, v: (_ for _ in ()).throw(TimeoutError("timeout")),
            )
            self.assertEqual(st_none, 200)
            self.assertTrue(res_none["ok"])
            self.assertIsNone(res_none["audio_base64"])
            self.assertEqual(res_none["provider"], "none")

    def test_05_backward_compat_chat_and_audio_guards(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        env_cfg = {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
        }
        fake_llm = lambda **kw: (True, "សួស្ដី", "បាទ សួស្ដីបង!", "happy", False, "")
        fake_tts = lambda txt, v: base64.b64encode(b"ID3_MP3_" + b"\x00" * 120).decode("ascii")

        with patch.dict(os.environ, env_cfg):
            # Oversized audio (> 2.5MB) -> 413
            big_b64 = base64.b64encode(b"\x11" * (las.MAX_AUDIO_BYTES + 1024)).decode("ascii")
            st_big, res_big = las.handle_live_avatar_reply(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "audio_base64": big_b64, "audio_mime": "audio/webm"}).encode("utf-8"),
                llm_fn=fake_llm,
            )
            self.assertEqual(st_big, 413)
            self.assertFalse(res_big["ok"])

            # Unsupported audio MIME -> 400
            small_b64 = base64.b64encode(b"OggS" + b"\x00" * 64).decode("ascii")
            st_mime, res_mime = las.handle_live_avatar_reply(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "audio_base64": small_b64, "audio_mime": "audio/flac"}).encode("utf-8"),
                llm_fn=fake_llm,
            )
            self.assertEqual(st_mime, 400)
            self.assertFalse(res_mime["ok"])

            # Allowed codec MIME (`audio/webm;codecs=opus`) -> 200 OK
            st_aud, res_aud = las.handle_live_avatar_chat(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "audio_base64": small_b64, "audio_mime": "audio/webm;codecs=opus"}).encode("utf-8"),
                llm_fn=fake_llm,
                tts_fn=fake_tts,
            )
            self.assertEqual(st_aud, 200)
            self.assertTrue(res_aud["ok"])
            self.assertEqual(res_aud["voice_used"], "km-KH-PisethNeural")

    def test_06_http_routes_handsfree_html_security_and_js_syntax(self):
        valid_init = _build_signed_init_data(self.BOT_TOKEN, user_id=777001)
        with patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "LIVE_DEV_BYPASS": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "ELEVENLABS_API_KEY": "",
        }):
            # 1) GET /live?mode=avatar serves Hands-Free Live AI Call Mini App with no-store
            st_html, hdr_html, body_html = _http_call("GET", "/live?mode=avatar")
            self.assertEqual(st_html, 200)
            self.assertIn("no-store", hdr_html.get("cache-control", ""))
            html_str = body_html.decode("utf-8")
            for required in (
                "telegram-web-app.js",
                "Noto+Sans+Khmer",
                "Battambang",
                "👨 ប្រុស",
                "👩 ស្រី",
                "Charon",
                "Orus",
                "Puck",
                "Aoede",
                "Kore",
                "Zephyr",
                "📞 ចាប់ផ្ដើមនិយាយផ្ទាល់",
                "🔴 បញ្ចប់ការហៅ",
                "avatar_custom_male",
                "avatar_custom_female",
                "🖼️ ប្ដូររូប",
                "↺ រូបដើម",
                "createAnalyser",
                "MediaRecorder",
                "X-Telegram-Init-Data",
                "/api/live/reply",
                "/api/live/tts",
                "history = []",
                "textContent",
            ):
                self.assertIn(required, html_str, f"Missing UI element: {required}")
            # Must NOT hardcode robotic labels or use innerHTML or leak keys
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

            # 2) HTTP POST /api/live/reply & /api/live/tts enforce 401 when missing initData
            st_rep_401, _, _ = _http_call("POST", "/api/live/reply", body=b'{"gender":"male","text":"hi"}', headers={"Content-Type": "application/json"})
            self.assertEqual(st_rep_401, 401)
            st_tts_401, _, _ = _http_call("POST", "/api/live/tts", body=b'{"gender":"male","text":"hi"}', headers={"Content-Type": "application/json"})
            self.assertEqual(st_tts_401, 401)

            # 3) Valid signed initData over HTTP -> 200 OK for both /api/live/reply & /api/live/tts
            wav_b64 = base64.b64encode(las.wrap_pcm16_to_wav_bytes(b"\x00\x02" * 600)).decode("ascii")
            with patch("live_avatar_service._call_gemini_live_reply", return_value=(True, "សួស្ដី", "បាទ សួស្ដីបង! ថ្ងៃនេះសុខសប្បាយទេ?", "happy", False, "")):
                st_r200, _, b_r200 = _http_call(
                    "POST",
                    "/api/live/reply",
                    body=json.dumps({"gender": "male", "text": "សួស្ដី"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Telegram-Init-Data": valid_init},
                )
            self.assertEqual(st_r200, 200)
            rep_j = json.loads(b_r200.decode("utf-8"))
            self.assertTrue(rep_j["ok"])
            self.assertEqual(rep_j["emotion"], "happy")
            self.assertGreaterEqual(len(rep_j["sentences"]), 1)

            with patch("live_avatar_service.synthesize_gemini_native_tts", return_value=(wav_b64, "audio/wav", "Charon")):
                st_t200, _, b_t200 = _http_call(
                    "POST",
                    "/api/live/tts",
                    body=json.dumps({"gender": "male", "voice": "Charon", "text": "បាទ សួស្ដីបង!"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Telegram-Init-Data": valid_init},
                )
            self.assertEqual(st_t200, 200)
            tts_j = json.loads(b_t200.decode("utf-8"))
            self.assertTrue(tts_j["ok"])
            self.assertEqual(tts_j["provider"], "gemini-tts")
            self.assertEqual(tts_j["voice_used"], "Charon")
            self.assertEqual(tts_j["audio_mime"], "audio/wav")

    def test_07_optional_talking_head_provider_disabled_by_default(self):
        with patch.dict(os.environ, {"D_ID_API_KEY": ""}, clear=False):
            self.assertFalse(thp.is_talking_head_enabled())
            self.assertEqual(thp.get_talking_head_provider_name(), "none")
            ok_clip, payload_clip = thp.create_did_talk_clip("https://example.com/a.jpg", "https://example.com/a.wav")
            self.assertFalse(ok_clip)
            self.assertFalse(payload_clip.get("enabled", True))


if __name__ == "__main__":
    unittest.main(verbosity=2)

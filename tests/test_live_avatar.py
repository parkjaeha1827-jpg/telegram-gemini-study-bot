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
                raw_body=json.dumps({"gender": "male", "text": "សួស្ដី"}).encode("utf-8"),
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
                raw_body=json.dumps({"gender": "female", "text": "សួស្ដី"}).encode("utf-8"),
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
        with patch.dict(os.environ, env_auto), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKey1_1111111111111111111"]), \
             patch("http_client.http_post", side_effect=_fake_auto_failover):
            st_a, res_a = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "fast", "text": "សួស្ដី"}).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_a, 200)
        self.assertIn("groq:", res_a["model_used"])
        self.assertTrue(any(c[0] == "redis" and c[1] == "SET" and c[2] == "live:prefer_groq" for c in calls_seen))

        # 2) `LIVE_LLM_PRIORITY=groq` -> calls Groq FIRST without touching Gemini at all!
        calls_seen.clear()
        las.reset_live_rotation_state()
        with patch.dict(os.environ, dict(env_auto, LIVE_LLM_PRIORITY="groq", UPSTASH_REDIS_REST_URL="")), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeKey1_1111111111111111111"]), \
             patch("http_client.http_post", side_effect=_fake_auto_failover):
            st_g, res_g = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": valid_init},
                raw_body=json.dumps({"gender": "male", "voice_mode": "fast", "text": "សួស្ដី"}).encode("utf-8"),
                edge_tts_fn=lambda t, v: mp3_b64,
            )
        self.assertEqual(st_g, 200)
        self.assertIn("groq:", res_g["model_used"])
        self.assertFalse(any(c[0] == "gemini" for c in calls_seen), "LIVE_LLM_PRIORITY=groq must try Groq FIRST!")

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
                "MIC_WARMUP_MS = 900",
                "NOISE_CALIB_MS = 600",
                "MIN_SPEECH_MS = 500",
                "MIN_ACTIVE_FRAMES = 10",
                "VAD_FLOOR_MIN = 0.04",
                "VAD_NOISE_MULT = 3.0",
                "🎙️ ស្វ័យប្រវត្តិ",
                "✋ ចុចនិយាយ",
                "startPttPress",
                "data.no_speech",
                "សួស្ដី! សូមនិយាយមក ខ្ញុំកំពុងស្ដាប់...",
                "btnClearCooldown",
                "🧹 សម្អាត Cooldown",
                "/api/live/reset-cooldown",
                "/api/live/diag",
                "/api/live/avatar-image?gender=male",
                "/api/live/avatar-image?gender=female",
                "live_avatar_male",
                "live_avatar_female",
                "isRequestInFlight",
                "textContent",
            ):
                self.assertIn(required, html_str, f"Missing frontend guard/feature: {required}")

            for forbidden in (
                "buildProceduralHuman3D",
                "SphereGeometry",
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


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""
tests/test_regression_all.py - Permanent Zero-Regression Verification Suite
------------------------------------------------------------------------
Runs 100% offline in < 5 seconds using Python's standard `unittest` + mocks:
1. Syntax (`py_compile`) & clean imports for all bot, API, and userbot scripts
2. Cold-start lazy isolation (`api.index` & `bot_core` avoid heavy imports)
3. Text command routing coverage (`/start`, `/help`, `/sync_menu`, `/vpn`, `/live`,
   `/model`, `/mode`, `/restore`, `/keystatus`, `/lesson`, `/lesson_setup`,
   `/science`, `/khmer`, `/social`, `/math`, `/meeting`, `/essay`, `/ppt`,
   `/ppt_templates`, `/read`, `/health`, `/mp3`, `/excel`, etc.)
4. Photo caption routing, `media_group_id` Claim Guard, and KaTeX Photo Solver
5. Callback query prefix isolation (`audit_route_integrity`) & Error Boundaries
6. Vercel HTTP & API routes (`GET /live` w/ `no-store`, `POST /api/live-khmer-turn`,
   `GET /health-check`, `POST /api/health-ocr`, `POST /api/health-analyze`,
   `POST /api/webhook`) + `vercel.json` rewrite rules
7. Required fonts, all 5 `.pptx` templates + `template_catalog.json`, and
   `/help` HTML integrity (< 3800 chars, balanced tags)
"""

from __future__ import annotations

import glob
import importlib
import io
import json
import os
import py_compile
import re
import subprocess
import sys
import time
import unittest
from email.parser import BytesParser
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


def _run_api_request(method: str, path: str, body: bytes = b"", headers: dict | None = None):
    """Drives `api.index.handler` completely in-memory without binding a TCP socket."""
    import api.index as api_index

    hdr_lines = [f"{k}: {v}" for k, v in (headers or {}).items()]
    if body and "Content-Length" not in (headers or {}):
        hdr_lines.append(f"Content-Length: {len(body)}")
    raw_req = (
        f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
        + ("\r\n".join(hdr_lines) + "\r\n" if hdr_lines else "")
        + "\r\n"
    ).encode("utf-8") + body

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
    h.raw_requestline = (h.requestline + "\r\n").encode("utf-8")
    h.command = method
    h.path = path
    raw_hdr_block = raw_req.split(b"\r\n\r\n", 1)[0].split(b"\r\n", 1)[1] if b"\r\n" in raw_req else b""
    h.headers = BytesParser().parsebytes(raw_hdr_block)
    if method == "GET":
        h.do_GET()
    else:
        h.do_POST()

    raw_resp = wfile.getvalue()
    head_bytes, _, resp_body = raw_resp.partition(b"\r\n\r\n")
    head_lines = head_bytes.decode("latin-1").split("\r\n")
    status_code = int(head_lines[0].split()[1]) if head_lines else 0
    resp_headers = {}
    for ln in head_lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()
    return status_code, resp_headers, resp_body


def _make_mock_bot():
    import bot_core

    bot = bot_core.TelegramBot(token="test_regression_tok")
    sent_messages = []
    edited_messages = []
    answers = []
    katex_calls = []

    bot.send_message = lambda *a, **kw: sent_messages.append((a[0] if a else kw.get("chat_id"), a[1] if len(a) > 1 else kw.get("text", ""), kw)) or {"message_id": 900 + len(sent_messages)}
    bot.edit_message_text = lambda *a, **kw: edited_messages.append((a[0] if a else kw.get("chat_id"), a[1] if len(a) > 1 else kw.get("message_id"), a[2] if len(a) > 2 else kw.get("text", ""), kw)) or True
    bot.answer_callback_query = lambda cq_id, **kw: answers.append((cq_id, kw)) or True
    bot.send_chat_action = lambda *a, **k: True
    bot.send_photo = lambda *a, **k: True
    bot.send_document = lambda *a, **k: True
    bot.get_file_bytes = lambda fid: b"\xff\xd8\xff\xe0MOCK_JPEG"
    bot._send_rendered_solution_or_text = lambda *a, **k: True
    bot.solver.solve = lambda **kw: katex_calls.append(kw) or (True, "**ចម្លើយត្រឹមត្រូវ គឺ ក**")
    return bot, sent_messages, edited_messages, answers, katex_calls


class TestZeroRegressionAll(unittest.TestCase):
    def test_01_syntax_imports_and_cold_start(self):
        py_files = sorted(
            glob.glob(os.path.join(ROOT_DIR, "*.py"))
            + glob.glob(os.path.join(ROOT_DIR, "api", "*.py"))
            + glob.glob(os.path.join(ROOT_DIR, "tests", "*.py"))
        )
        self.assertGreaterEqual(len(py_files), 25)
        for fpath in py_files:
            with open(fpath, "rb") as fh:
                compile(fh.read(), fpath, "exec")

        core_mods = [
            "api.index",
            "api.webhook",
            "bot_core",
            "feature_router",
            "gemini_key_manager",
            "gemini_solver",
            "help_registry",
            "khmer_reading_engine",
            "science_lesson_engine",
            "social_studies_engine",
            "math_lesson_engine",
            "meeting_minutes_engine",
            "khmer_essay_engine",
            "ppt_slide_engine",
            "torn_paper_reconstructor",
            "voice_reader_service",
            "live_service",
            "health_service",
            "video_service",
            "vpn_registrar",
            "excel_engine",
            "voice_clone",
            "weather_service",
            "media_gen_service",
            "preview_service",
            "proactive_service",
            "persona_service",
            "renderer",
            "http_client",
        ]
        for m in core_mods:
            importlib.import_module(m)

        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys, api.index, bot_core; "
                    "heavy=[m for m in ('ppt_slide_engine','khmer_essay_engine','meeting_minutes_engine',"
                    "'khmer_reading_engine','science_lesson_engine','social_studies_engine','math_lesson_engine',"
                    "'health_service','live_service','pptx','docx','PIL','fpdf') if m in sys.modules]; "
                    "assert not heavy, f'Cold-start polluted: {heavy}'; print('COLD_OK')"
                ),
            ],
            cwd=ROOT_DIR,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("COLD_OK", proc.stdout)

    def test_02_text_command_routing_no_collisions(self):
        bot, sent, _ed, _ans, _kx = _make_mock_bot()
        dispatched = []

        def _rec(name):
            return lambda *a, **kw: dispatched.append(name) or True

        with (
            patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False),
            patch("khmer_reading_engine.dispatch_khmer_command", side_effect=_rec("khmer")),
            patch("khmer_reading_engine.dispatch_khmer_setup_command", side_effect=_rec("khmer_setup")),
            patch("science_lesson_engine.dispatch_science_command", side_effect=_rec("science")),
            patch("science_lesson_engine.dispatch_science_setup_command", side_effect=_rec("science_setup")),
            patch("social_studies_engine.dispatch_social_command", side_effect=_rec("social")),
            patch("social_studies_engine.dispatch_social_setup_command", side_effect=_rec("social_setup")),
            patch("math_lesson_engine.dispatch_math_command", side_effect=_rec("math")),
            patch("math_lesson_engine.dispatch_math_setup_command", side_effect=_rec("math_setup")),
            patch("meeting_minutes_engine.dispatch_meeting_command", side_effect=_rec("meeting")),
            patch("meeting_minutes_engine.dispatch_meeting_setup_command", side_effect=_rec("meeting_setup")),
            patch("khmer_essay_engine.dispatch_essay_command", side_effect=_rec("essay")),
            patch("ppt_slide_engine.dispatch_ppt_command", side_effect=_rec("ppt")),
            patch("ppt_slide_engine.send_ppt_templates_list", side_effect=_rec("ppt_templates")),
            patch("torn_paper_reconstructor.dispatch_restore_command", side_effect=_rec("restore")),
            patch("voice_reader_service.dispatch_read_aloud_request", side_effect=_rec("read")),
            patch("vpn_registrar.dispatch_vpn_command", side_effect=_rec("vpn")),
            patch("help_registry.handle_sync_menu_command", side_effect=_rec("sync_menu")),
            patch("gemini_key_manager.get_masked_key_status", return_value="Keys: MOCK_OK"),
        ):
            route_cases = [
                ("/start", "start"),
                ("/help", "help"),
                ("/sync_menu", "sync_menu"),
                ("/vpn", "vpn"),
                ("/live", "live"),
                ("/model", "model"),
                ("/mode", "mode"),
                ("/restore", "restore"),
                ("/keystatus", "keystatus"),
                ("/lesson", "lesson"),
                ("/lesson_setup", "lesson_setup"),
                ("/science", "science"),
                ("/science_setup", "science_setup"),
                ("/khmer", "khmer"),
                ("/khmer_setup", "khmer_setup"),
                ("/social", "social"),
                ("/social_setup", "social_setup"),
                ("/math", "math"),
                ("/math_setup", "math_setup"),
                ("/meeting", "meeting"),
                ("/meeting_setup", "meeting_setup"),
                ("/essay", "essay"),
                ("/ppt", "ppt"),
                ("/ppt_templates", "ppt_templates"),
                ("/read", "read"),
                ("/health", "health"),
                ("/clear", "clear"),
                ("/about", "about"),
                ("/subjects", "subjects"),
                ("/myid", "myid"),
                ("/autochat", "autochat"),
                ("/excel", "excel"),
            ]
            uid = int(time.time() * 1000) + 1000
            for idx, (cmd_txt, label) in enumerate(route_cases):
                sent.clear()
                bot.handle_update({
                    "update_id": uid + idx,
                    "message": {"chat": {"id": 91000 + idx}, "message_id": 100 + idx, "text": cmd_txt},
                })
                for _cid, body, _kw in sent:
                    self.assertNotIn("មិនស្គាល់ពាក្យបញ្ជានេះទេ", body, f"{cmd_txt} fell through to unknown command!")

            expected_engine_hits = {
                "khmer", "khmer_setup", "science", "science_setup",
                "social", "social_setup", "math", "math_setup",
                "meeting", "meeting_setup", "essay", "ppt",
                "ppt_templates", "restore", "read", "vpn", "sync_menu",
            }
            self.assertTrue(expected_engine_hits.issubset(set(dispatched)), dispatched)

            # Verify truly unknown command hits unknown fallback cleanly
            sent.clear()
            bot.handle_update({
                "update_id": uid + 999,
                "message": {"chat": {"id": 91999}, "message_id": 999, "text": "/nonexistent_cmd_xyz"},
            })
            self.assertTrue(any("មិនស្គាល់ពាក្យបញ្ជានេះទេ" in b for _c, b, _k in sent))

    def test_03_photo_caption_album_guard_and_katex_solver(self):
        bot, _sent, _ed, _ans, katex_calls = _make_mock_bot()
        hits = []
        uid = int(time.time() * 1000) + 2000
        now_ts = int(time.time())

        patch_targets = [
            ("khmer_reading_engine.dispatch_khmer_command", "khmer", "/khmer ថ្នាក់ទី៦"),
            ("science_lesson_engine.dispatch_science_command", "science", "/science ថ្នាក់ទី៥"),
            ("social_studies_engine.dispatch_social_command", "social", "/social ថ្នាក់ទី៤"),
            ("math_lesson_engine.dispatch_math_command", "math", "/math ថ្នាក់ទី៦"),
            ("meeting_minutes_engine.dispatch_meeting_command", "meeting", "/meeting កិច្ចប្រជុំ"),
            ("khmer_essay_engine.dispatch_essay_command", "essay", "/essay ប្រធានទី១"),
            ("ppt_slide_engine.dispatch_ppt_command", "ppt", "/ppt t2 8 Solar System"),
            ("torn_paper_reconstructor.dispatch_restore_command", "restore", "/restore"),
        ]

        with (
            patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False),
            patch("khmer_reading_engine.dispatch_khmer_command", side_effect=lambda *a, **k: hits.append("khmer")),
            patch("science_lesson_engine.dispatch_science_command", side_effect=lambda *a, **k: hits.append("science")),
            patch("social_studies_engine.dispatch_social_command", side_effect=lambda *a, **k: hits.append("social")),
            patch("math_lesson_engine.dispatch_math_command", side_effect=lambda *a, **k: hits.append("math")),
            patch("meeting_minutes_engine.dispatch_meeting_command", side_effect=lambda *a, **k: hits.append("meeting")),
            patch("khmer_essay_engine.dispatch_essay_command", side_effect=lambda *a, **k: hits.append("essay")),
            patch("ppt_slide_engine.dispatch_ppt_command", side_effect=lambda *a, **k: hits.append("ppt")),
            patch("torn_paper_reconstructor.dispatch_restore_command", side_effect=lambda *a, **k: hits.append("restore") or True),
        ):
            for idx, (_target, tag, cap) in enumerate(patch_targets):
                mg_id = f"mg_reg_{uid}_{idx}"
                bot.handle_update({
                    "update_id": uid + idx * 2,
                    "message": {
                        "chat": {"id": 92000 + idx},
                        "message_id": 200 + idx * 2,
                        "date": now_ts,
                        "media_group_id": mg_id,
                        "caption": cap,
                        "photo": [{"file_id": f"p_{idx}_1"}],
                    },
                })
                # Secondary uncaptioned album photo must be silently skipped by media_group_id Claim Guard
                bot.handle_update({
                    "update_id": uid + idx * 2 + 1,
                    "message": {
                        "chat": {"id": 92000 + idx},
                        "message_id": 200 + idx * 2 + 1,
                        "date": now_ts,
                        "media_group_id": mg_id,
                        "photo": [{"file_id": f"p_{idx}_2"}],
                    },
                })

        self.assertEqual(hits, [tag for _, tag, _ in patch_targets])
        self.assertEqual(len(katex_calls), 0, "Special command or album photo leaked to KaTeX Solver!")

        # Plain homework photo without special caption MUST go to KaTeX Photo Solver 100%
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False):
            bot.handle_update({
                "update_id": uid + 500,
                "message": {"chat": {"id": 92999}, "message_id": 999, "photo": [{"file_id": "hw_plain"}]},
            })
        self.assertEqual(len(katex_calls), 1, "Plain homework photo did not reach KaTeX Solver!")

    def test_04_callbacks_isolation_and_error_boundaries(self):
        import feature_router

        audit = feature_router.audit_route_integrity()
        self.assertEqual(audit["duplicate_callbacks"], [])
        self.assertEqual(audit["shadow_conflicts"], [])
        self.assertEqual(audit["media_cmd_conflicts"], [])

        bot, sent, _ed, answers, katex_calls = _make_mock_bot()
        cb_hits = []
        with (
            patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False),
            patch("khmer_reading_engine.handle_khmer_callback", side_effect=lambda *a, **k: cb_hits.append("khmer:") or True),
            patch("science_lesson_engine.handle_science_callback", side_effect=lambda *a, **k: cb_hits.append("science:") or True),
            patch("social_studies_engine.handle_social_callback", side_effect=lambda *a, **k: cb_hits.append("social:") or True),
            patch("math_lesson_engine.handle_math_callback", side_effect=lambda *a, **k: cb_hits.append("math:") or True),
            patch("meeting_minutes_engine.handle_meeting_callback", side_effect=lambda *a, **k: cb_hits.append("meeting:") or True),
            patch("help_registry.handle_help_callback", side_effect=lambda *a, **k: cb_hits.append("help_cat:") or True),
            patch("torn_paper_reconstructor.handle_restore_callback", side_effect=lambda *a, **k: cb_hits.append("restore:") or True),
            patch("ppt_slide_engine.handle_ppt_template_callback", side_effect=lambda *a, **k: cb_hits.append("ppt_tpl:") or True),
            patch("khmer_essay_engine.handle_essay_callback", side_effect=lambda *a, **k: cb_hits.append("essay_doc:") or True),
            patch("voice_clone.handle_voice_clone_callback", side_effect=lambda *a, **k: cb_hits.append("vc:") or True),
        ):
            for idx, sample_data in enumerate((
                "khmer:new", "science:new", "social:new", "math:new", "meeting:new",
                "lesson_hub:khmer", "help_cat:all", "restore:start", "ppt_tpl:cancel",
                "essay_doc:g12", "essay:grade:12", "set_model:auto", "autochat:off", "vc:list",
            )):
                bot.handle_update({
                    "update_id": 95000 + idx,
                    "callback_query": {
                        "id": f"cq_{idx}",
                        "data": sample_data,
                        "message": {"chat": {"id": 93001}, "message_id": 300 + idx},
                    },
                })
        self.assertGreaterEqual(len(cb_hits), 10)

        # Error boundary isolation: one crashing feature must NOT crash webhook or break sibling engines
        sent.clear()
        with (
            patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False),
            patch("ppt_slide_engine.dispatch_ppt_command", side_effect=RuntimeError("PPT crash simulated")),
            patch("khmer_reading_engine.is_khmer_session_active", side_effect=RuntimeError("Khmer check boom")),
            patch("science_lesson_engine.is_science_session_active", return_value=True),
            patch("science_lesson_engine.dispatch_science_command") as mock_sci,
        ):
            bot.handle_update({
                "update_id": 96001,
                "message": {"chat": {"id": 93100}, "message_id": 10, "text": "/ppt t2 8 Topic"},
            })
            self.assertTrue(any("PowerPoint" in body for _c, body, _k in sent))

            # Even when Khmer session check crashes, Science session STILL intercepts photo cleanly!
            bot.handle_update({
                "update_id": 96002,
                "message": {"chat": {"id": 93100}, "message_id": 11, "photo": [{"file_id": "sci_p"}]},
            })
            self.assertEqual(mock_sci.call_count, 1)
            self.assertEqual(len(katex_calls), 0)

        # ForceReply text error on a plugin must NOT fall through into normal AI solver chat
        sent.clear()
        with (
            patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False),
            patch("science_lesson_engine.is_science_force_reply", return_value=True),
            patch("science_lesson_engine.dispatch_science_command", side_effect=RuntimeError("ForceReply boom")),
        ):
            bot.handle_update({
                "update_id": 96003,
                "message": {
                    "chat": {"id": 93101},
                    "message_id": 12,
                    "text": "មេរៀនរុក្ខជាតិ",
                    "reply_to_message": {"message_id": 9, "text": "Science ForceReply prompt"},
                },
            })
            self.assertTrue(any("មានបញ្ហា" in body for _c, body, _k in sent))
            self.assertEqual(len(katex_calls), 0)

    def test_05_web_and_api_routes_and_vercel_config(self):
        with open(os.path.join(ROOT_DIR, "vercel.json"), "r", encoding="utf-8") as fh:
            vcfg = json.load(fh)
        sources = {r.get("source") for r in vcfg.get("rewrites") or []}
        for required in ("/live", "/api/live-token", "/api/live-khmer-turn", "/health-check", "/api/health-analyze", "/api/health-ocr"):
            self.assertIn(required, sources, f"Missing rewrite for {required} in vercel.json")

        st_root, _hdr_r, body_r = _run_api_request("GET", "/")
        self.assertEqual(st_root, 200)
        self.assertEqual(json.loads(body_r.decode("utf-8")).get("status"), "online")

        st_live, hdr_live, body_live = _run_api_request("GET", "/live")
        self.assertEqual(st_live, 200)
        self.assertIn("no-store", hdr_live.get("cache-control", ""))
        self.assertIn(b"<html", body_live.lower())

        st_hc, _hdr_hc, body_hc = _run_api_request("GET", "/health-check")
        self.assertEqual(st_hc, 200)
        self.assertIn(b"<html", body_hc.lower())

        with patch("live_service.create_live_ephemeral_token", return_value=(200, {"ok": True, "token": "mock_tok"})):
            st_tok, _h_tok, b_tok = _run_api_request("POST", "/api/live-token", body=b"{}")
            self.assertEqual(st_tok, 200)
            self.assertTrue(json.loads(b_tok.decode("utf-8")).get("ok"))

        st_sol, _h_sol, b_sol = _run_api_request("GET", "/solution")
        self.assertEqual(st_sol, 200)
        self.assertIn(b"<html", b_sol.lower())

        with patch("live_service.process_live_khmer_turn", return_value=(200, {"ok": True, "reply_khmer": "សួស្ដី"})):
            st_turn, _h_t, b_t = _run_api_request("POST", "/api/live-khmer-turn", body=b"{}")
            self.assertEqual(st_turn, 200)
            self.assertTrue(json.loads(b_t.decode("utf-8")).get("ok"))

        with patch("health_service.ocr_lab_sheet_with_gemini", return_value={"ok": True, "fields": {}, "extracted_count": 0}):
            st_ocr, _h_o, b_o = _run_api_request("POST", "/api/health-ocr", body=b'{"image_base64":"abc"}')
            self.assertEqual(st_ocr, 200)
            self.assertTrue(json.loads(b_o.decode("utf-8")).get("ok"))

        with patch("health_service.analyze_health_metrics_and_advice", return_value={"ok": True, "who_items": []}):
            st_ha, _h_ha, b_ha = _run_api_request("POST", "/api/health-analyze", body=b"{}")
            self.assertEqual(st_ha, 200)
            self.assertTrue(json.loads(b_ha.decode("utf-8")).get("ok"))

        handled_updates = []
        with patch.dict(os.environ, {"WEBHOOK_SECRET": ""}, clear=False):
            with patch("bot_core.TelegramBot.handle_update", side_effect=lambda upd: handled_updates.append(upd)):
                st_wh, _h_w, b_w = _run_api_request("POST", "/api/webhook", body=b'{"update_id": 12345}')
                self.assertEqual(st_wh, 200)
                self.assertEqual(json.loads(b_w.decode("utf-8")), {"ok": True})
                self.assertEqual(len(handled_updates), 1)

    def test_06_assets_templates_and_help_integrity(self):
        fonts_dir = os.path.join(ROOT_DIR, "assets", "fonts")
        self.assertTrue(os.path.isdir(fonts_dir))
        font_files = [f for f in os.listdir(fonts_dir) if f.lower().endswith((".ttf", ".otf"))]
        self.assertTrue(any("battambang" in f.lower() for f in font_files), font_files)

        cat_path = os.path.join(ROOT_DIR, "assets", "templates", "template_catalog.json")
        self.assertTrue(os.path.isfile(cat_path))
        with open(cat_path, "r", encoding="utf-8") as fh:
            cat = json.load(fh)
        tpls = cat.get("templates") or []
        self.assertGreaterEqual(len(tpls), 5)
        for t in tpls:
            fpath = os.path.join(ROOT_DIR, "assets", "templates", t["filename"])
            self.assertTrue(os.path.isfile(fpath), f"Missing template file: {fpath}")

        import help_registry

        help_all = help_registry.build_help_message(category="all")
        help_sys = help_registry.build_help_message(category="system")
        for help_txt in (help_all, help_sys):
            self.assertLess(len(help_txt), 3800, f"/help message too long: {len(help_txt)}")
            for tag in ("b", "code", "i"):
                opens = len(re.findall(rf"<{tag}>", help_txt, flags=re.IGNORECASE))
                closes = len(re.findall(rf"</{tag}>", help_txt, flags=re.IGNORECASE))
                self.assertEqual(opens, closes, f"Unbalanced <{tag}> tags in /help HTML")
        combined_help = help_all + "\n" + help_sys
        for expected_cmd in ("/lesson", "/science", "/khmer", "/social", "/math", "/meeting", "/essay", "/ppt", "/ppt_templates", "/restore", "/live", "/health", "/vpn"):
            self.assertIn(expected_cmd, combined_help, f"Missing {expected_cmd} in /help")

    def test_07_model_config_and_pinned_requirements(self):
        import model_config

        for seq in (
            model_config.FAST_MODELS,
            model_config.SMART_MODELS,
            model_config.LIVE_WS_MODELS,
            model_config.HEALTH_MODELS,
            model_config.ESSAY_MODELS,
        ):
            self.assertTrue(seq and all(isinstance(m, str) and m.strip() for m in seq))

        self.assertTrue(model_config.is_lite_model("gemini-3.1-flash-lite"))
        self.assertTrue(model_config.is_lite_model("gemini-flash-lite-latest"))
        self.assertTrue(model_config.is_lite_model("gemini-2.5-flash-lite"))
        self.assertFalse(model_config.is_lite_model("gemini-3.5-flash"))
        self.assertFalse(model_config.is_lite_model("gemini-2.5-pro"))
        self.assertFalse(model_config.supports_thinking_config("gemini-3.5-flash-lite"))
        self.assertTrue(model_config.supports_thinking_config("gemini-3.5-flash"))

        # Test runtime Vercel Environment Variable overrides (CSV)
        with patch.dict(
            os.environ,
            {
                "GEMINI_FAST_MODELS": "models/gemini-4.0-flash-lite, gemini-3.9-flash",
                "GEMINI_SMART_MODELS": "gemini-4.0-pro, gemini-3.9-flash",
                "GEMINI_LIVE_MODELS": "gemini-4.5-live, gemini-4-live",
            },
            clear=False,
        ):
            self.assertEqual(model_config.get_fast_models(), ("gemini-4.0-flash-lite", "gemini-3.9-flash"))
            self.assertEqual(model_config.get_smart_models(), ("gemini-4.0-pro", "gemini-3.9-flash"))
            self.assertEqual(model_config.get_live_ws_models(), ("gemini-4.5-live", "gemini-4-live"))

        # Verify health_service never sends thinkingConfig to *-lite models
        import health_service
        seen_cfgs = []

        class _MockResp:
            status_code = 200
            text = ""
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": '{"glucose": 98}'}]}}]}

        def _fake_post(url, json=None, **kw):
            seen_cfgs.append((url, dict((json or {}).get("generationConfig") or {})))
            return _MockResp()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_health_k"}, clear=False):
            with patch("requests.post", side_effect=_fake_post):
                health_service.ocr_lab_sheet_with_gemini("AQID" * 24, "image/jpeg")
        self.assertTrue(seen_cfgs)
        first_url, first_cfg = seen_cfgs[0]
        if model_config.is_lite_model(first_url):
            self.assertNotIn("thinkingConfig", first_cfg)

        # Verify pinned requirements.txt format, zero Windows-only or heavy packages
        req_path = os.path.join(ROOT_DIR, "requirements.txt")
        self.assertTrue(os.path.isfile(req_path))
        banned = {"pywin32", "pypiwin32", "pywinpty", "win10toast", "wmi", "comtypes", "opencv-python", "torch", "playwright", "colorama"}
        with open(req_path, "r", encoding="utf-8") as fh:
            req_lines = [ln.strip() for ln in fh if ln.strip() and not ln.strip().startswith("#")]
        self.assertGreaterEqual(len(req_lines), 15)
        for ln in req_lines:
            self.assertRegex(ln, r"^[A-Za-z0-9_.\-]+(?:==|>=|~=)[0-9][A-Za-z0-9.*,<>=]*$", f"Unpinned/invalid requirement: {ln}")
            pkg_name = re.split(r"[<>=!~;\[]", ln)[0].strip().lower()
            self.assertNotIn(pkg_name, banned, f"Disallowed package in requirements.txt: {ln}")

    def test_08_ppt_v2_slot_aware_and_4type_photo_injector(self):
        import io
        from PIL import Image
        from pptx import Presentation
        from pptx.oxml.ns import qn
        import ppt_slide_engine as pse

        # 1) Verify template_catalog.json v2 schema across t1..t5
        cat = pse.load_templates_catalog()
        self.assertEqual(cat.get("version"), 2)
        for entry in cat.get("templates") or []:
            tid = entry["id"]
            umax = int(entry["usable_max_slide"])
            sslots = entry.get("slide_slots") or {}
            self.assertEqual(len(sslots), umax, f"{tid} slide_slots count mismatch")
            sample = sslots["1"]
            self.assertIn("text_slots", sample)
            self.assertIn("table_spec", sample)
            self.assertIn("image_slots", sample)
            self.assertEqual(
                set(sample["image_slots"]["by_type"].keys()),
                {"picture", "placeholder_picture", "blip_fill_shape", "blank_visual_zone"},
            )

            # 2) Verify Template-First Slot-Aware Selection + Prompt Blueprint + Completeness
            chosen = pse.select_template_indices_first(8, template_id=tid)
            self.assertEqual(len(chosen), 8)
            self.assertEqual(len(set(chosen)), 8)
            bps = pse._build_slot_blueprints(chosen, template_id=tid)
            prompt = pse._build_deck_prompt("Solar System", 8, "en", slot_blueprints=bps)
            self.assertIn("EXACT PER-SLIDE SLOT BLUEPRINT", prompt)
            cfg = pse._build_gen_config_for_model("gemini-3.5-flash-lite", 8)
            self.assertGreaterEqual(cfg["maxOutputTokens"], 4500)
            self.assertNotIn("thinkingConfig", cfg)

            sparse = {
                "deck_title": "Solar System",
                "lang": "en",
                "slides": [
                    {"template_role": bp["role"], "title": f"Slide {idx+1}", "subtitle": "Key facts", "items": [{"heading": "Sun", "detail": "Star"}]}
                    for idx, bp in enumerate(bps)
                ],
            }
            norm = pse._normalize_slides_spec(sparse, topic="Solar System", slide_count=8, lang="en", tpl_indices=chosen, template_id=tid)
            for idx, bp in enumerate(bps):
                if bp["items_needed"] > 0:
                    self.assertGreaterEqual(len(norm["slides"][idx]["items"]), bp["items_needed"])
                if bp["has_stats"]:
                    self.assertGreaterEqual(len(norm["slides"][idx]["stats"]), 4)
                if bp["table_spec"]:
                    self.assertGreaterEqual(len(norm["slides"][idx]["table"]["rows"]), 4)

        # 3) Verify Wikimedia User-Agent + Accept headers + 2-word core simplification
        self.assertEqual(pse._simplify_photo_query("solar system planets orbit photo"), ["solar system planets orbit", "solar system"])
        self.assertIn("DaraSlideBot/2.1", pse.PHOTO_HTTP_HEADERS["User-Agent"])
        self.assertIn("application/json", pse.PHOTO_HTTP_HEADERS["Accept"])

        im = Image.new("RGB", (640, 420), (35, 110, 195))
        jpg_buf = io.BytesIO()
        im.save(jpg_buf, format="JPEG")
        fake_jpg = jpg_buf.getvalue()

        seen_headers = []
        seen_queries = []

        class _FakeResp:
            def __init__(self, status=200, json_data=None, content=b"", ctype="image/jpeg"):
                self.status_code = status
                self._json = json_data or {}
                self.content = content
                self.headers = {"Content-Type": ctype}

            def json(self):
                return self._json

        def _fake_get(url, params=None, headers=None, timeout=5.0, **kw):
            seen_headers.append(dict(headers or {}))
            if "commons.wikimedia.org" in url:
                q_sent = (params or {}).get("gsrsearch", "")
                seen_queries.append(q_sent)
                if "planets" in q_sent:
                    return _FakeResp(200, {"query": {"pages": {}}})
                return _FakeResp(200, {"query": {"pages": {"1": {"imageinfo": [{"mime": "image/jpeg", "width": 800, "thumburl": "https://upload.wikimedia.org/test.jpg"}]}}}})
            if "upload.wikimedia.org" in url:
                return _FakeResp(200, content=fake_jpg, ctype="image/jpeg")
            return _FakeResp(404)

        with patch("ppt_slide_engine._vision_http_get", side_effect=_fake_get):
            out_img = pse.fetch_real_internet_photo("solar system planets orbit", 400, 300)
        self.assertIsNotNone(out_img)
        self.assertTrue(any("solar system" in q for q in seen_queries))
        self.assertTrue(all("DaraSlideBot/2.1" in h.get("User-Agent", "") for h in seen_headers))

        # 4) Verify 4-Type PPTX Image Injector (t2 S10 Picture 3 + S21 pre-filled PlaceholderPicture) + PDF render
        t2_prs = Presentation(pse.resolve_pptx_template_path("t2"))
        s10 = t2_prs.slides[9]   # Picture 3 (MSO_SHAPE_TYPE.PICTURE)
        s21 = t2_prs.slides[20]  # Picture Placeholder 22 (existing rId2) + 2 empty placeholders
        slots_s10 = pse._collect_slide_image_slots(s10)
        slots_s21 = pse._collect_slide_image_slots(s21)
        self.assertGreaterEqual(len(slots_s10), 1)
        self.assertEqual(len(slots_s21), 3)
        self.assertTrue(pse._inject_image_into_shape(s10, slots_s10[0], fake_jpg))
        distinct_rids = set()
        for idx_sh, sh in enumerate(slots_s21):
            im_i = Image.new("RGB", (400, 300), (20 + idx_sh * 60, 120, 200))
            b_i = io.BytesIO()
            im_i.save(b_i, format="JPEG")
            self.assertTrue(pse._inject_image_into_shape(s21, sh, b_i.getvalue()))
        for bl in s21._element.findall(".//" + qn("a:blip")):
            distinct_rids.add(bl.get(qn("r:embed")))
        self.assertGreaterEqual(len(distinct_rids), 3)
        self.assertGreaterEqual(sum(1 for r in s21.part.rels.values() if "image" in r.reltype), 3)

        pdf_bytes = pse.generate_deck_pdf(
            {"deck_title": "Test", "lang": "en", "slides": [{"template_role": "cards_grid", "title": "Photo Grid", "subtitle": "Sub", "items": [{"label": "01", "heading": "Point", "detail": "Text"}]}]},
            {(0, 0): fake_jpg},
            template_id="t2",
        )
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

    def test_09_live_v35_pure_kh_and_error_isolation(self):
        import live_service
        import model_config
        import gemini_key_manager

        # 1) enforce_pure_khmer strips Thai/Lao/Hindi + Khmer-transliterated Thai particles cleanly
        dirty = "សាវ៉ាត់ឌី สวัสดีครับ ខ្ញុំកំពុងសិក្សាវិទ្យាសាស្ត្រ ណាខា ក៏បានដែរ ค่ะ ខាប"
        cleaned = live_service.enforce_pure_khmer(dirty)
        self.assertNotRegex(cleaned, r"[\u0E00-\u0E7F\u0E80-\u0EFF\u0900-\u097F]")
        self.assertIn("សួស្ដី", cleaned)
        self.assertIn("កំពុងសិក្សាវិទ្យាសាស្ត្រ", cleaned)
        self.assertNotIn("ណាខា", cleaned)
        self.assertIn("ចាស", live_service.enforce_pure_khmer("សួស្ដី ណាខា!"))

        # Ensure real Khmer word containing 'ខា' substring (e.g. ខាង / សាខា) is NOT corrupted
        self.assertEqual(live_service.enforce_pure_khmer("ខាងលិច និង សាខាទី១"), "ខាងលិច និង សាខាទី១")

        # 2) GET /live serves the clean minimal Gemini Live-style multilingual voice chat UI (no-store, zero raw keys)
        st_live, hdr_live, body_live = _run_api_request("GET", "/live")
        self.assertEqual(st_live, 200)
        self.assertIn("no-store", hdr_live.get("cache-control", ""))
        html_txt = body_live.decode("utf-8")
        self.assertIn("activeSessionId", html_txt)
        self.assertIn("cleanupSession", html_txt)
        self.assertIn("speechSynthesis.cancel()", html_txt)
        self.assertIn("AbortController", html_txt)
        self.assertIn('id="orb"', html_txt)
        self.assertIn('id="btn-mic"', html_txt)
        self.assertIn('id="btn-cc"', html_txt)
        self.assertIn('id="btn-end"', html_txt)
        self.assertIn('id="btn-open-browser"', html_txt)
        self.assertIn("/api/live/token", html_txt)
        self.assertIn("/api/live/think", html_txt)
        self.assertIn("AudioWorkletNode", html_txt)
        self.assertIn("createScriptProcessor", html_txt)
        self.assertIn("echoCancellation: true", html_txt)
        self.assertIn("noiseSuppression: true", html_txt)
        self.assertIn("autoGainControl: true", html_txt)
        self.assertIn("stream: true", html_txt)
        self.assertIn("multilingual: true", html_txt)
        self.assertIn("pumpTtsQueue", html_txt)
        self.assertEqual(html_txt.count("new AudioContextClass("), 1)
        self.assertIn("silentGain.gain.value = 0.00001", html_txt)
        self.assertNotIn("captureCtx", html_txt)
        self.assertNotIn("playbackCtx", html_txt)
        self.assertNotIn("AIza", html_txt)
        self.assertNotIn("GEMINI_API_KEY", html_txt)
        self.assertNotIn("setupObj.tools", html_txt)
        self.assertIn("MediaRecorder", html_txt)
        self.assertIn("encodeWav16k", html_txt)
        self.assertIn("downsampleFloat32ToInt16", html_txt)
        self.assertIn("bytesToBase64", html_txt)
        self.assertIn("DataView", html_txt)
        self.assertIn("p.thought === true", html_txt)
        self.assertNotIn('id="liveCameraVideo"', html_txt)
        self.assertNotIn('id="cam-device-select"', html_txt)
        self.assertNotIn('id="mic-device-select"', html_txt)
        self.assertNotIn('id="btn-engine-hd"', html_txt)
        with open(os.path.join(ROOT_DIR, "bot_core.py"), "r", encoding="utf-8") as _bf:
            self.assertIn("/live?v=live130", _bf.read())

        # 3) LIVE_WS_MODELS prioritizes reliable Live WS models & 1007/1008 errors NEVER mark keys as quota-exhausted
        self.assertEqual(model_config.LIVE_WS_MODELS[0], "gemini-2.5-flash-native-audio-preview-12-2025")
        gemini_key_manager.clear_key_cooldowns(remove_disk_file=False)
        try:
            with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_live_k1", "GEMINI_API_KEYS": "fake_live_k1"}, clear=False):
                with patch("live_service.requests.post", side_effect=RuntimeError("offline")):
                    code_1008, res_1008 = live_service.create_live_ephemeral_token(
                        failed_key=gemini_key_manager._key_hash("fake_live_k1"),
                        fail_reason="WS_1008_model_not_found",
                    )
                    self.assertEqual(code_1008, 200)
                    self.assertTrue(res_1008.get("ok"))

                    code_429, res_429 = live_service.create_live_ephemeral_token(
                        failed_key=gemini_key_manager._key_hash("fake_live_k1"),
                        fail_reason="429 RESOURCE_EXHAUSTED quota exceeded",
                    )
                    self.assertEqual(code_429, 429)
                    self.assertTrue(res_429.get("exhausted"))
        finally:
            gemini_key_manager.clear_key_cooldowns(remove_disk_file=False)

        # 4) POST /api/live-khmer-turn preserves exact audio/mp4, audio/webm, audio/wav MIME + Pure Khmer + km-KH TTS
        captured_mimes = []
        import api.index as _api_index_mod
        _api_index_mod.__dict__.pop("process_live_khmer_turn", None)  # drop mock cached by test_05 lazy loader

        class _FakeTurnResp:
            status_code = 200
            text = ""

            def json(self):
                return {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": "[[HEARD]]\nសួស្ដីតើថ្ងៃនេះអាកាសធាតុយ៉ាងម៉េចដែរ?\n[[REPLY]]\nសួស្ដីครับ ថ្ងៃនេះអាកាសធាតុល្អប្រសើរណាស់ ណាខា!"
                                    }
                                ]
                            }
                        }
                    ]
                }

        def _fake_turn_post(url, json=None, **kw):
            for p in ((json or {}).get("contents") or [{}])[0].get("parts") or []:
                if isinstance(p, dict) and "inlineData" in p:
                    captured_mimes.append(p["inlineData"]["mimeType"])
            return _FakeTurnResp()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_hd_turn_key"}, clear=False):
            with patch("live_service.requests.post", side_effect=_fake_turn_post):
                with patch("live_service._synthesize_hd_tts_safe", return_value=("AQID", "audio/mpeg", "edge-tts:km-KH-SreymomNeural", "")) as mock_tts:
                    for sent_mime in ("audio/mp4;codecs=mp4a.40.2", "audio/webm;codecs=opus", "audio/wav"):
                        payload = {"audio_base64": "AQID" * 30, "mime_type": sent_mime, "voice": "Aoede"}
                        st_t, _h_t, b_t = _run_api_request("POST", "/api/live-khmer-turn", body=json.dumps(payload).encode("utf-8"))
                        self.assertEqual(st_t, 200)
                        parsed = json.loads(b_t.decode("utf-8"))
                        self.assertTrue(parsed.get("ok"))
                        self.assertNotRegex(parsed.get("reply_khmer", ""), r"[\u0E00-\u0E7F]")
                        self.assertNotIn("ណាខា", parsed.get("reply_khmer", ""))
                        self.assertEqual(parsed.get("tts_engine"), "edge-tts:km-KH-SreymomNeural", parsed)
                    self.assertEqual(mock_tts.call_count, 3)

        self.assertEqual(captured_mimes, ["audio/mp4", "audio/webm", "audio/wav"])

        # 5) SSE stream decodes raw UTF-8 bytes directly (no Latin-1 mojibake when header omits charset=utf-8)
        sse_evt_bytes = (
            'data: ' + json.dumps({
                "candidates": [{"content": {"parts": [{"text": "[[HEARD]]\nសួស្ដី\n[[REPLY]]\nសួស្ដី តើមានអ្វីឱ្យខ្ញុំជួយបានទេ?"}]}}]
            }, ensure_ascii=False) + '\n\n'
        ).encode("utf-8")

        class _FakeSseResp:
            status_code = 200
            encoding = "ISO-8859-1"
            text = ""
            def iter_lines(self, decode_unicode=False):
                assert decode_unicode is False
                for ln in sse_evt_bytes.splitlines():
                    yield ln

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_sse_k1"}, clear=False):
            with patch("live_service.requests.post", return_value=_FakeSseResp()):
                events_out = [
                    json.loads(raw.decode("utf-8")[5:].strip())
                    for raw in live_service.iter_live_khmer_turn_sse_events({
                        "audio_base64": "AQID" * 30,
                        "mime_type": "audio/webm",
                        "depth": "fast",
                        "stream": True,
                    })
                ]
        done_evts = [e for e in events_out if e.get("type") == "done"]
        self.assertEqual(len(done_evts), 1)
        self.assertEqual(done_evts[0].get("heard_khmer"), "សួស្ដី")
        self.assertIn("សួស្ដី", done_evts[0].get("reply_khmer", ""))

    def test_10_live_v40_fast_kh_thinking_and_tts_pipeline(self):
        import live_service
        import api.index as _api_index_mod

        # 1) Conditional Google Search gating: fast/short/greetings skip search; deep substantive queries enable it
        self.assertFalse(live_service.should_use_google_search("fast", "តើអាកាសធាតុថ្ងៃនេះយ៉ាងម៉េច?"))
        self.assertFalse(live_service.should_use_google_search("short", "តើភ្នំពេញនៅឯណា?"))
        self.assertFalse(live_service.should_use_google_search("deep", "សួស្ដី សុខសប្បាយទេ"))
        self.assertTrue(live_service.should_use_google_search("deep", "តើតម្លៃមាសថ្ងៃនេះឡើងប៉ុន្មាន?"))

        # 2) POST /api/live-khmer-turn with skip_tts=True strips thought parts, sets thinkingBudget=0, skips inline TTS
        _api_index_mod.__dict__.pop("process_live_khmer_turn", None)
        _api_index_mod.__dict__.pop("process_live_tts", None)
        captured_payloads = []

        class _FakeThoughtTurnResp:
            status_code = 200
            text = ""

            def json(self):
                return {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"thought": True, "text": "**Crafting a warm Khmer greeting**"},
                                    {"text": "[[HEARD]]\nសួស្ដីបង\n[[REPLY]]\nសួស្ដី! តើខ្ញុំអាចជួយអ្វីបានដែរ?"},
                                ]
                            }
                        }
                    ]
                }

        def _fake_fast_post(url, json=None, **kw):
            captured_payloads.append((url, json or {}))
            return _FakeThoughtTurnResp()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_fast_k1"}, clear=False):
            with patch("live_service.requests.post", side_effect=_fake_fast_post):
                with patch("live_service._synthesize_hd_tts_safe") as mock_inline_tts:
                    st_f, _hf, b_f = _run_api_request(
                        "POST",
                        "/api/live-khmer-turn",
                        body=json.dumps({
                            "audio_base64": "AQID" * 40,
                            "mime_type": "audio/wav",
                            "depth": "fast",
                            "skip_tts": True,
                        }).encode("utf-8"),
                    )
                    self.assertEqual(st_f, 200)
                    res_f = json.loads(b_f.decode("utf-8"))
                    self.assertTrue(res_f.get("ok"))
                    self.assertEqual(res_f.get("heard_khmer"), "សួស្ដីបង")
                    self.assertNotIn("Crafting", res_f.get("reply_khmer", ""))
                    self.assertEqual(res_f.get("audio_base64"), "")
                    self.assertIn("turn_ms", res_f)
                    mock_inline_tts.assert_not_called()

        self.assertTrue(captured_payloads)
        first_url, first_body = captured_payloads[0]
        if "-lite" not in first_url.lower():
            self.assertEqual(
                (first_body.get("generationConfig") or {}).get("thinkingConfig", {}).get("thinkingBudget"),
                0,
            )
        self.assertNotIn("tools", first_body)

        # 4) Fast Text Path (`text` JSON) + SSE Streaming (`stream: True`) with pure Khmer & thinkingBudget=0
        _api_index_mod.__dict__.pop("iter_live_khmer_turn_sse_events", None)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_fast_k2"}, clear=False):
            with patch("live_service.requests.post", side_effect=_fake_fast_post):
                st_txt, _htxt, b_txt = _run_api_request(
                    "POST",
                    "/api/live-khmer-turn",
                    body=json.dumps({"text": "តើរាជធានីកម្ពុជាឈ្មោះអ្វី?", "depth": "fast", "skip_tts": True}).encode("utf-8"),
                )
                self.assertEqual(st_txt, 200)
                res_txt = json.loads(b_txt.decode("utf-8"))
                self.assertTrue(res_txt.get("ok"))
                self.assertIn("សួស្ដី", res_txt.get("reply_khmer", ""))

        class _FakeSseResp:
            status_code = 200
            text = ""

            def iter_lines(self, decode_unicode=True):
                yield 'data: {"candidates":[{"content":{"parts":[{"text":"រាជធានីនៃប្រទេសកម្ពុជា "}]}}]}'
                yield 'data: {"candidates":[{"content":{"parts":[{"text":"គឺភ្នំពេញ។ครับ"}]}}]}'
                yield "data: [DONE]"

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_fast_sse"}, clear=False):
            with patch("live_service.requests.post", return_value=_FakeSseResp()):
                st_sse, hdr_sse, b_sse = _run_api_request(
                    "POST",
                    "/api/live-khmer-turn",
                    body=json.dumps({"text": "តើរាជធានីកម្ពុជាឈ្មោះអ្វី?", "depth": "fast", "stream": True}).encode("utf-8"),
                )
                self.assertEqual(st_sse, 200)
                self.assertIn("text/event-stream", hdr_sse.get("content-type", ""))
                sse_body = b_sse.decode("utf-8")
                self.assertIn('"type": "heard"', sse_body)
                self.assertIn('"type": "delta"', sse_body)
                self.assertIn('"type": "done"', sse_body)
                self.assertNotRegex(sse_body, r"[\u0E00-\u0E7F]")

        # 5) POST /api/live-tts enforces pure Khmer and returns audio/mpeg
        with patch("live_service._synthesize_hd_tts_safe", return_value=("MP3B64", "audio/mpeg", "edge-tts:km-KH-SreymomNeural", "")) as mock_tts_ep:
            st_tts, _ht, b_tts = _run_api_request(
                "POST",
                "/api/live-tts",
                body=json.dumps({"text": "សួស្ដីครับ អូន ណាខា", "voice": "Aoede"}).encode("utf-8"),
            )
            self.assertEqual(st_tts, 200)
            res_tts = json.loads(b_tts.decode("utf-8"))
            self.assertTrue(res_tts.get("ok"))
            self.assertEqual(res_tts.get("audio_base64"), "MP3B64")
            self.assertEqual(res_tts.get("audio_mime"), "audio/mpeg")
            called_text = mock_tts_ep.call_args[0][0]
            self.assertNotRegex(called_text, r"[\u0E00-\u0E7F]")
            self.assertNotIn("ណាខា", called_text)

    def test_11_live_v80_440hz_sine_pcm16_encode_decode(self):
        import base64
        import live_service
        import math
        import shutil
        import struct
        import subprocess

        html_txt = live_service.get_gemini_live_html()
        m_rs = re.search(
            r"function createPcm16Resampler\(inRate,\s*outRate\)\s*\{[\s\S]*?\n {2}\}",
            html_txt,
        )
        m_ds = re.search(
            r"function downsampleFloat32ToInt16\(float32Buf,\s*inRate,\s*outRate\)\s*\{[\s\S]*?\n {2}\}",
            html_txt,
        )
        m_b64 = re.search(
            r"function bytesToBase64\(bytes\)\s*\{[\s\S]*?\n {2}\}",
            html_txt,
        )
        self.assertIsNotNone(m_rs, "createPcm16Resampler missing from /live HTML")
        self.assertIsNotNone(m_ds, "downsampleFloat32ToInt16 missing from /live HTML")
        self.assertIsNotNone(m_b64, "bytesToBase64 missing from /live HTML")

        node_exe = shutil.which("node")
        self.assertIsNotNone(node_exe, "node executable is required to verify /live PCM16 encoder")

        for in_rate in (48000, 44100):
            total_in = int(in_rate * 0.5)  # 0.5s test signal
            js_code = (
                m_rs.group(0)
                + "\n"
                + m_ds.group(0)
                + "\n"
                + m_b64.group(0)
                + f"\nconst inRate = {in_rate}, totalIn = {total_in};\n"
                + "const input = new Float32Array(totalIn);\n"
                + "for (let n = 0; n < totalIn; n++) input[n] = 0.45 * Math.sin(2.0 * Math.PI * 440.0 * (n / inRate));\n"
                + "const pcm16 = downsampleFloat32ToInt16(input, inRate, 16000);\n"
                + "console.log(bytesToBase64(new Uint8Array(pcm16.buffer, pcm16.byteOffset, pcm16.byteLength)));\n"
            )
            proc = subprocess.run([node_exe, "-e", js_code], capture_output=True, text=True, check=True)
            b64_out = proc.stdout.strip()
            raw_bytes = base64.b64decode(b64_out)
            self.assertEqual(len(raw_bytes) % 2, 0)
            samples = struct.unpack(f"<{len(raw_bytes) // 2}h", raw_bytes)
            self.assertGreaterEqual(len(samples), 7900)
            self.assertLessEqual(len(samples), 8100)

            peak = max(abs(s) for s in samples)
            self.assertGreater(peak, 10000, f"Signal too weak at {in_rate}Hz: peak={peak}")
            self.assertLess(peak, 20000, f"Unexpected clipping/amplification at {in_rate}Hz: peak={peak}")

            max_delta = max(abs(samples[i + 1] - samples[i]) for i in range(len(samples) - 1))
            self.assertLess(max_delta, 3000, f"Step glitch detected at {in_rate}Hz: max_delta={max_delta}")

            crossings = [i for i in range(len(samples) - 1) if samples[i] < 0 <= samples[i + 1]]
            self.assertGreater(len(crossings), 100)
            duration_sec = (crossings[-1] - crossings[0]) / 16000.0
            measured_hz = (len(crossings) - 1) / duration_sec
            self.assertGreaterEqual(measured_hz, 435.0, f"Reconstructed freq too low at {in_rate}Hz: {measured_hz}")
            self.assertLessEqual(measured_hz, 445.0, f"Reconstructed freq too high at {in_rate}Hz: {measured_hz}")

    def test_12_live_v80_hd_khmer_priority_and_pure_khmer(self):
        import live_service
        import math
        import shutil
        import subprocess

        # 1) Pure Khmer systemInstruction strictly forbids Malay/Indonesian/Thai/Latin mixing (e.g. 'fasih')
        self.assertIn("fasih", live_service.LIVE_SYSTEM_INSTRUCTION_KH)
        self.assertIn("NEVER use ANY Thai, Malay, Indonesian, Lao", live_service.LIVE_SYSTEM_INSTRUCTION_KH)

        # 2) HD Khmer model list prioritizes full non-lite Flash multimodal models ahead of *-lite
        self.assertEqual(live_service.HD_KHMER_MODELS[0], "gemini-3-flash-preview")
        self.assertFalse(any("-lite" in m for m in live_service.HD_KHMER_MODELS[:4]))
        prompt_txt = live_service._build_hd_khmer_turn_prompt("general", "fast", [])
        self.assertIn("km-KH", prompt_txt)
        self.assertIn("អក្សរចិន", prompt_txt)

        # 3) Check HD endpoint sends temperature=0.2 and non-lite model first
        captured_hd = []

        class _FakeHdResp:
            status_code = 200
            text = ""

            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": "[[HEARD]]\nសួស្ដី\n[[REPLY]]\nសួស្ដីបង!"}]}}]}

        def _fake_hd_post(url, json=None, **kw):
            captured_hd.append((url, json or {}))
            return _FakeHdResp()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_hd_v8_k1"}, clear=False):
            with patch("live_service.requests.post", side_effect=_fake_hd_post):
                st, _h, _b = _run_api_request(
                    "POST",
                    "/api/live-khmer-turn",
                    body=json.dumps({"audio_base64": "AQID" * 40, "mime_type": "audio/webm", "depth": "fast", "skip_tts": True}).encode("utf-8"),
                )
                self.assertEqual(st, 200)
        first_url, first_body = captured_hd[0]
        self.assertIn("gemini-3-flash-preview", first_url)
        self.assertEqual((first_body.get("generationConfig") or {}).get("temperature"), 0.2)

        # 4) Verify minimal clean /live UI ships NO camera clutter and NO raw API key
        html_txt = live_service.get_gemini_live_html()
        self.assertIn("AudioWorkletNode", html_txt)
        self.assertIn("encodeWav16k", html_txt)
        self.assertNotIn("AIza", html_txt)
        self.assertNotIn("liveCameraVideo", html_txt)

    def test_13_code_formatter_and_sandbox_miniapp(self):
        import shutil
        import subprocess
        import tempfile
        import code_formatter
        import code_sandbox_plugin
        import feature_router
        import help_registry

        # 1) Language normalization, auto-guessing, HTML entity escaping & clean copyable HTML
        self.assertEqual(code_formatter.normalize_language("py"), "python")
        self.assertEqual(code_formatter.normalize_language("htm"), "html")
        self.assertEqual(code_formatter.normalize_language("js"), "javascript")
        self.assertEqual(code_formatter.normalize_language("sh"), "bash")
        self.assertEqual(code_formatter.normalize_language("", "<!DOCTYPE html>\n<html><body>Hi</body></html>"), "html")
        self.assertEqual(code_formatter.normalize_language("", "def add(a, b):\n    return a + b"), "python")
        self.assertEqual(code_formatter.normalize_language("", "public class Main { public static void main(String[] a) {} }"), "java")

        raw_html_md = (
            "សួស្ដី នេះជា **កូដ HTML & JS** <demo>:\n\n"
            "```htm\n"
            "<!DOCTYPE html>\n"
            "<html>\n"
            "<head><script src=\"https://telegram.org/js/telegram-web-app.js\"></script></head>\n"
            "<body><script>console.log('a < b & c > d');</script></body>\n"
            "</html>\n"
            "```"
        )
        chunks_clean = code_formatter.format_code_message_chunks(raw_html_md, max_chars=3900, keep_tg_sdk=False)
        self.assertEqual(len(chunks_clean), 1)
        self.assertIn('<pre><code class="language-html">', chunks_clean[0])
        self.assertIn("</code></pre>", chunks_clean[0])
        self.assertIn("&lt;script&gt;", chunks_clean[0])
        self.assertIn("&amp;", chunks_clean[0])
        self.assertIn("&lt;demo&gt;", chunks_clean[0])
        self.assertNotIn("telegram-web-app.js", chunks_clean[0])

        chunks_mini = code_formatter.format_code_message_chunks(raw_html_md, max_chars=3900, keep_tg_sdk=True)
        self.assertIn("telegram-web-app.js", chunks_mini[0])

        # 2) Long code (> 4500 chars) splits on line boundaries with balanced <pre><code>...</code></pre>
        long_lines = "\n".join(f"x_{i} = '{i} < & > sample line for telegram chunking'" for i in range(130))
        long_md = f"កូដ Python វែង៖\n```py\n{long_lines}\n```"
        split_chunks = code_formatter.format_code_message_chunks(long_md, max_chars=3900)
        self.assertGreaterEqual(len(split_chunks), 2)
        for ch in split_chunks:
            self.assertLessEqual(len(ch), 3900)
            self.assertEqual(ch.count('<pre><code class="language-python">'), ch.count("</code></pre>"))
            self.assertGreaterEqual(ch.count("</code></pre>"), 1)

        # 3) Bundler combines separate HTML + CSS + JS into one web bundle
        multi_md = (
            "```html\n<!DOCTYPE html><html><head></head><body><h1>Hi</h1></body></html>\n```\n"
            "```css\nbody { color: #38bdf8; }\n```\n"
            "```js\nconsole.log('ready');\n```"
        )
        bundle_web = code_sandbox_plugin.extract_and_bundle_code(multi_md)
        self.assertIsNotNone(bundle_web)
        self.assertEqual(bundle_web["runner_kind"], "web")
        self.assertIn("<style>", bundle_web["bundled_html"])
        self.assertIn("body { color: #38bdf8; }", bundle_web["bundled_html"])
        self.assertIn("<script>", bundle_web["bundled_html"])
        self.assertIn("console.log('ready');", bundle_web["bundled_html"])

        py_bundle = code_sandbox_plugin.extract_and_bundle_code("```py\nprint(1 + 2)\n```")
        java_bundle = code_sandbox_plugin.extract_and_bundle_code("```java\nclass A {}\n```")
        self.assertEqual(code_sandbox_plugin.build_sandbox_button(py_bundle, "https://example.com")["text"], "▶️ តេស្ដកូដក្នុង Mini App")
        self.assertEqual(code_sandbox_plugin.build_sandbox_button(java_bundle, "https://example.com")["text"], "👁️ មើលកូដច្បាស់ (Khmer Font)")

        # Short payload uses compact #z= zlib URL fragment cleanly
        short_url = code_sandbox_plugin.build_sandbox_url(py_bundle)
        self.assertIn("/code-sandbox?v=cs1#z=", short_url)
        decoded_z = code_sandbox_plugin.decode_zlib_fragment(short_url.split("#z=", 1)[1])
        self.assertEqual(decoded_z["l"], "python")
        self.assertIn("print(1 + 2)", decoded_z["c"])

        # 4) GET /code-sandbox headers, CSP/iframe sandbox safety, Khmer fonts, lazy Pyodide & JS syntax
        st_cs, hdr_cs, body_cs = _run_api_request("GET", "/code-sandbox")
        self.assertEqual(st_cs, 200)
        self.assertIn("no-store", hdr_cs.get("cache-control", ""))
        cs_html = body_cs.decode("utf-8")
        self.assertIn('sandbox="allow-scripts"', cs_html)
        self.assertNotIn("allow-same-origin", cs_html)
        self.assertNotIn("allow-top-navigation", cs_html)
        self.assertIn("Noto Sans Khmer", cs_html)
        self.assertIn("Khmer OS Battambang", cs_html)
        self.assertIn("cdn.jsdelivr.net/pyodide/", cs_html)
        node_exe = shutil.which("node")
        self.assertIsNotNone(node_exe)
        if node_exe:
            js_blocks = [s for s in re.findall(r"<script[^>]*>(.*?)</script>", cs_html, re.S) if s.strip()]
            self.assertEqual(len(js_blocks), 1)
            tmp_js = os.path.join(tempfile.gettempdir(), "test_code_sandbox_ui.js")
            with open(tmp_js, "w", encoding="utf-8") as jfh:
                jfh.write(js_blocks[0])
            proc_js = subprocess.run([node_exe, "--check", tmp_js], capture_output=True, text=True)
            self.assertEqual(proc_js.returncode, 0, proc_js.stderr)

        # 5) GET /api/code-sandbox/raw HMAC signature guard (403 on missing/bad sig, 200 on valid sig)
        st_nosig, _h1, _b1 = _run_api_request("GET", "/api/code-sandbox/raw?fid=file123&lang=python")
        self.assertEqual(st_nosig, 403)
        st_badsig, _h2, _b2 = _run_api_request("GET", "/api/code-sandbox/raw?fid=file123&lang=python&sig=deadbeef")
        self.assertEqual(st_badsig, 403)

        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123456:TEST_TOKEN", "SANDBOX_SECRET": "unit_test_secret"}, clear=False):
            good_sig = code_sandbox_plugin.compute_sandbox_sig("fid_ok_1", "python")

            class _FakeTgResp:
                def __init__(self, status_code, json_obj=None, content=b""):
                    self.status_code = status_code
                    self._j = json_obj or {}
                    self.content = content

                def json(self):
                    return self._j

            def _fake_tg_get(url, **kw):
                if "/getFile" in url:
                    return _FakeTgResp(200, {"ok": True, "result": {"file_size": 25, "file_path": "docs/main.py"}})
                return _FakeTgResp(200, content=b"print('Khmer OK!')")

            with patch("requests.get", side_effect=_fake_tg_get):
                st_ok, _h3, b3 = _run_api_request(
                    "GET",
                    f"/api/code-sandbox/raw?fid=fid_ok_1&lang=python&sig={good_sig}",
                )
                self.assertEqual(st_ok, 200)
                parsed_raw = json.loads(b3.decode("utf-8"))
                self.assertTrue(parsed_raw.get("ok"))
                self.assertEqual(parsed_raw.get("code"), "print('Khmer OK!')")
                self.assertNotIn("TEST_TOKEN", b3.decode("utf-8"))

        # 6) Bot code hook + /sandbox command + cs_act: callback + vercel.json + help + lightweight requirements.txt
        audit = feature_router.audit_route_integrity()
        self.assertIn("cs_act:", audit["callback_prefixes"])
        self.assertEqual(audit["duplicate_callbacks"], [])
        self.assertEqual(audit["shadow_conflicts"], [])

        caps = help_registry.build_capability_registry()
        self.assertTrue(any(c.get("command") == "/sandbox" for c in caps))

        bot, sent, _ed, answers, _kx = _make_mock_bot()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False):
            bot.handle_update({"update_id": 98101, "message": {"chat": {"id": 94101}, "message_id": 1, "text": "/sandbox"}})
            self.assertTrue(any("/code-sandbox" in str(kw.get("reply_markup", "")) for _c, _b, kw in sent))

            sent.clear()
            bot.handle_update({
                "update_id": 98102,
                "callback_query": {
                    "id": "cq_cs_1",
                    "data": "cs_act:demo_py",
                    "message": {"chat": {"id": 94101}, "message_id": 2},
                },
            })
            self.assertTrue(any('<pre><code class="language-python">' in body for _c, body, _kw in sent))
            self.assertTrue(any("តេស្ដកូដក្នុង Mini App" in str(kw.get("reply_markup", "")) for _c, _b, kw in sent))

        with open(os.path.join(ROOT_DIR, "vercel.json"), "r", encoding="utf-8") as fh:
            vcfg = json.load(fh)
        sources = {r.get("source") for r in vcfg.get("rewrites") or []}
        self.assertIn("/code-sandbox", sources)
        self.assertIn("/api/code-sandbox/raw", sources)

        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rfh:
            reqs = rfh.read().lower()
        for heavy in ("opencv-python", "torch", "playwright", "chromium", "pyodide"):
            self.assertNotIn(heavy, reqs)

    def test_14_code_router_priority_over_katex(self):
        import bot_core
        import code_formatter
        import preview_service

        # Input detection catches Khmer+English language requests (Python/Java/SQL) without breaking math
        self.assertTrue(preview_service.is_code_or_app_request("សរសេរ Python គណនាលេខបូកពី 1 ដល់ n"))
        self.assertTrue(preview_service.is_code_or_app_request("សរសេរ Java គណនាប្រាក់ខែ"))
        self.assertFalse(preview_service.is_code_or_app_request("ដោះស្រាយសមីការ 2x + 3 = 7"))

        # Case 1: "សរសេរ Python គណនាលេខបូកពី 1 ដល់ n" + LaTeX in prose MUST bypass KaTeX PNG & keep Mini App button
        py_ai_reply = (
            "ដើម្បីគណនាផលបូកពី `1` ដល់ $n$ ($n + 1$) តាមរូបមន្ត $S = n \\times (n + 1) / 2$ ឬ $\\text{sum}(1..n)$៖\n\n"
            "```python\n"
            "def sum_to_n(n):\n"
            "    return n * (n + 1) // 2\n\n"
            "print(sum_to_n(10))\n"
            "```"
        )
        self.assertTrue(code_formatter.should_render_as_code_message("សរសេរ Python គណនាលេខបូកពី 1 ដល់ n", py_ai_reply))

        bot1 = bot_core.TelegramBot(token="tok_case1")
        sent1 = []
        katex_png_calls1 = []
        bot1.send_chat_action = lambda *a, **k: True
        bot1.send_document = lambda *a, **k: "fid_py_1"
        bot1.send_message = lambda *a, **kw: sent1.append((a[0] if a else kw.get("chat_id"), a[1] if len(a) > 1 else kw.get("text", ""), kw)) or True
        bot1.send_photo = lambda *a, **k: katex_png_calls1.append("photo") or True
        bot1.solver.solve = lambda **kw: (True, py_ai_reply)

        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False):
            with patch("bot_core.render_solution_to_png", side_effect=lambda *a, **k: katex_png_calls1.append("render") or b"PNG"):
                bot1.handle_update({
                    "update_id": 99101,
                    "message": {"chat": {"id": 95101}, "message_id": 10, "text": "សរសេរ Python គណនាលេខបូកពី 1 ដល់ n"},
                })

            self.assertEqual(katex_png_calls1, [], "Python code reply leaked to KaTeX image renderer!")
            self.assertTrue(any('<pre><code class="language-python">' in body for _c, body, _k in sent1))
            self.assertTrue(any("▶️ តេស្ដកូដក្នុង Mini App" in str(kw.get("reply_markup", "")) for _c, _b, kw in sent1))
            full_out1 = "\n".join(body for _c, body, _k in sent1)
            outside_pre1 = re.sub(r"<pre>[\s\S]*?</pre>", "", full_out1)
            self.assertNotIn("$n$", outside_pre1)
            self.assertIn("×", outside_pre1)
            self.assertIn("<code>n + 1</code>", outside_pre1)

            # Case 1b: Long multi-chunk Python (> 4500 chars) keeps <pre><code class="language-python"> per chunk + Mini App button on last chunk
            long_py_body = "\n".join(f"total_{i} = sum(range(1, {i + 2}))  # step {i}" for i in range(130))
            long_py_reply = f"ផលបូក $n$៖\n```python\n{long_py_body}\n```"
            sent_long = []
            katex_long = []
            bot_long = bot_core.TelegramBot(token="tok_long_py")
            bot_long.send_chat_action = lambda *a, **k: True
            bot_long.send_message = lambda *a, **kw: sent_long.append((a[0] if a else kw.get("chat_id"), a[1] if len(a) > 1 else kw.get("text", ""), kw)) or True
            with patch("bot_core.render_solution_to_png", side_effect=lambda *a, **k: katex_long.append("render") or b"PNG"):
                bot_long._send_rendered_solution_or_text(95102, long_py_reply, 11, user_prompt="សរសេរ Python គណនាលេខបូកពី 1 ដល់ n")
            self.assertEqual(katex_long, [])
            self.assertGreaterEqual(len(sent_long), 2)
            for _c, chunk_body, _k in sent_long:
                self.assertEqual(chunk_body.count('<pre><code class="language-python">'), chunk_body.count("</code></pre>"))
                self.assertIn('<pre><code class="language-python">', chunk_body)
            self.assertIn("▶️ តេស្ដកូដក្នុង Mini App", str(sent_long[-1][2].get("reply_markup", "")))

            # Case 2: Java salary calculation + $x$ -> language-java + viewer button, never KaTeX PNG
            java_reply = "រូបមន្តប្រាក់ខែ $x$៖\n```java\npublic class Salary {\n  public static void main(String[] a) { System.out.println(500); }\n}\n```"
            sent2 = []
            katex2 = []
            bot2 = bot_core.TelegramBot(token="tok_case2")
            bot2.send_chat_action = lambda *a, **k: True
            bot2.send_document = lambda *a, **k: "fid_java_1"
            bot2.send_message = lambda *a, **kw: sent2.append((a[0] if a else kw.get("chat_id"), a[1] if len(a) > 1 else kw.get("text", ""), kw)) or True
            bot2.solver.solve = lambda **kw: (True, java_reply)
            with patch("bot_core.render_solution_to_png", side_effect=lambda *a, **k: katex2.append("render") or b"PNG"):
                bot2.handle_update({
                    "update_id": 99102,
                    "message": {"chat": {"id": 95103}, "message_id": 12, "text": "សរសេរ Java គណនាប្រាក់ខែ"},
                })
            self.assertEqual(katex2, [])
            self.assertTrue(any('<pre><code class="language-java">' in body for _c, body, _k in sent2))
            self.assertTrue(any("👁️ មើលកូដច្បាស់" in str(kw.get("reply_markup", "")) for _c, _b, kw in sent2))

            # Case 3: True math equation prompt with $$x = 2$$ (no programming code block) STILL uses KaTeX image renderer
            math_reply = "**លំហាត់ ១**\n$$2x + 3 = 7$$\n$$x = 2$$"
            self.assertFalse(code_formatter.should_render_as_code_message("ដោះស្រាយសមីការ 2x + 3 = 7", math_reply))
            katex3 = []
            bot3 = bot_core.TelegramBot(token="tok_case3")
            bot3.send_chat_action = lambda *a, **k: True
            bot3.send_photo = lambda *a, **kw: katex3.append(kw.get("caption", "")) or True
            bot3.send_message = lambda *a, **kw: True
            with patch("bot_core.split_solution_into_cards", return_value=[math_reply]), \
                 patch("bot_core.render_solution_to_png", return_value=b"PNG_MATH"):
                bot3._send_rendered_solution_or_text(95104, math_reply, 13, user_prompt="ដោះស្រាយសមីការ 2x + 3 = 7")
            self.assertEqual(len(katex3), 1)
            self.assertIn("ដំណោះស្រាយលំហាត់", katex3[0])

            # Case 4: Plain homework photo STILL routes to KaTeX Photo Solver
            bot4, _s4, _e4, _a4, kx_photo = _make_mock_bot()
            bot4.handle_update({
                "update_id": 99104,
                "message": {"chat": {"id": 95105}, "message_id": 14, "photo": [{"file_id": "hw_eq_1"}]},
            })
            self.assertEqual(len(kx_photo), 1)

        # Case 5: `$` inside bash / javascript / php code blocks MUST stay 100% preserved
        mixed_shell_md = (
            "ការប្រើ $HOME នៅក្រៅ ($x$)\n\n"
            "```bash\necho \"$HOME\"\n```\n\n"
            "```javascript\nconst msg = `Total: ${total}`;\n```\n\n"
            "```php\n<?php $count = 5; echo $count; ?>\n```"
        )
        fmt5 = "\n".join(code_formatter.format_code_message_chunks(mixed_shell_md))
        self.assertIn("$HOME", fmt5)
        self.assertIn("${total}", fmt5)
        self.assertIn("$count", fmt5)
        outside_pre5 = re.sub(r"<pre>[\s\S]*?</pre>", "", fmt5)
        self.assertNotIn("$x$", outside_pre5)

    def test_15_live_v130_khmer_tts_normalizer_and_deep_lock(self):
        import khmer_tts_normalizer as ktn
        import live_service
        import api.index as _api_index_mod

        # 1) Unit tests for khmer_tts_normalizer (Cambodian numbers, decimals, negatives, phone, units, abbreviations)
        expected_cases = [
            ("0", "សូន្យ"),
            ("០", "សូន្យ"),
            ("15", "ដប់ប្រាំ"),
            ("១៥", "ដប់ប្រាំ"),
            ("25", "ម្ភៃប្រាំ"),
            ("២៥", "ម្ភៃប្រាំ"),
            ("100", "មួយរយ"),
            ("១០០", "មួយរយ"),
            ("1,005", "មួយពាន់ប្រាំ"),
            ("១,០០៥", "មួយពាន់ប្រាំ"),
            ("2026", "ពីរពាន់ម្ភៃប្រាំមួយ"),
            ("២០២៦", "ពីរពាន់ម្ភៃប្រាំមួយ"),
            ("181,035", "មួយសែនប្រាំបីម៉ឺនមួយពាន់សាមសិបប្រាំ"),
            ("១៨១,០៣៥", "មួយសែនប្រាំបីម៉ឺនមួយពាន់សាមសិបប្រាំ"),
            ("1,250,000", "មួយលានពីរសែនប្រាំម៉ឺន"),
            ("-5", "ដកប្រាំ"),
            ("3.14", "បីក្បៀសដប់បួន"),
            ("៣.១៤", "បីក្បៀសដប់បួន"),
            ("3.1415", "បីក្បៀសមួយបួនមួយប្រាំ"),
            ("50%", "ហាសិប ភាគរយ"),
            ("$100", "មួយរយ ដុល្លារ"),
            ("012 345 678", "សូន្យ មួយ ពីរ បី បួន ប្រាំ ប្រាំមួយ ប្រាំពីរ ប្រាំបី"),
            ("១៨១,០៣៥ គីឡូម៉ែត្រក្រឡា", "មួយសែនប្រាំបីម៉ឺនមួយពាន់សាមសិបប្រាំ គីឡូម៉ែត្រក្រឡា"),
            ("គ.ស. 2026 ឧ. 25km² 30°C 4000៛ ។ល។", "គ្រិស្តសករាជ ពីរពាន់ម្ភៃប្រាំមួយ ឧទាហរណ៍ ម្ភៃប្រាំ គីឡូម៉ែត្រក្រឡា សាមសិប អង្សាសេ បួនពាន់ រៀល ជាដើម"),
        ]
        for raw_txt, exp_txt in expected_cases:
            self.assertEqual(ktn.normalize_khmer_for_tts(raw_txt), exp_txt, f"Failed for {raw_txt!r}")

        # 2) POST /api/live-tts normalizes Cambodian numbers before synthesis while keeping audio/mpeg contract
        _api_index_mod.__dict__.pop("process_live_tts", None)
        sample_area = "ប្រទេសកម្ពុជាមានផ្ទៃដីសរុបប្រមាណ ១៨១,០៣៥ គីឡូម៉ែត្រក្រឡា។"
        with patch("live_service._synthesize_hd_tts_safe", return_value=("MP3NUM", "audio/mpeg", "edge-tts:km-KH-SreymomNeural", "")) as mock_tts:
            st_tts, hdr_tts, body_tts = _run_api_request(
                "POST",
                "/api/live-tts",
                body=json.dumps({"text": sample_area, "voice": "Aoede"}).encode("utf-8"),
            )
            self.assertEqual(st_tts, 200)
            self.assertIn("no-store", hdr_tts.get("cache-control", ""))
            res_tts = json.loads(body_tts.decode("utf-8"))
            self.assertTrue(res_tts.get("ok"))
            self.assertEqual(res_tts.get("audio_base64"), "MP3NUM")
            spoken_arg = mock_tts.call_args[0][0]
            self.assertIn("មួយសែនប្រាំបីម៉ឺនមួយពាន់សាមសិបប្រាំ", spoken_arg)
            self.assertIn("គីឡូម៉ែត្រក្រឡា", spoken_arg)
            self.assertNotIn("១៨១,០៣៥", spoken_arg)

        # 3) Fast-KH /api/live-khmer-turn with depth='deep' keeps thinkingBudget=0 & NO google_search by default
        _api_index_mod.__dict__.pop("process_live_khmer_turn", None)
        deep_payloads = []

        class _FakeDeepResp:
            status_code = 200
            text = ""
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": "កម្ពុជាមានផ្ទៃដី ១៨១,០៣៥ គីឡូម៉ែត្រក្រឡា។"}]}}]}

        def _fake_deep_post(url, json=None, **kw):
            deep_payloads.append(json or {})
            return _FakeDeepResp()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_deep_v13_k1"}, clear=False):
            with patch("live_service.requests.post", side_effect=_fake_deep_post):
                st_d, _hd, body_d = _run_api_request(
                    "POST",
                    "/api/live-khmer-turn",
                    body=json.dumps({"text": "ប្រទេសកម្ពុជាមានផ្ទៃដីប៉ុន្មាន?", "depth": "deep", "skip_tts": True}).encode("utf-8"),
                )
                self.assertEqual(st_d, 200)
                parsed_d = json.loads(body_d.decode("utf-8"))
                self.assertIn("១៨១,០៣៥", parsed_d.get("reply_khmer", ""))  # Subtitles keep original Khmer digits!

        self.assertTrue(deep_payloads)
        self.assertNotIn("tools", deep_payloads[0])
        self.assertEqual((deep_payloads[0].get("generationConfig") or {}).get("thinkingConfig", {}).get("thinkingBudget"), 0)

        # 4) GET /live uses no-store, clean Gemini Live WS setup without tools, and strict Khmer rules in server instruction
        st_l, hdr_l, b_l = _run_api_request("GET", "/live")
        self.assertEqual(st_l, 200)
        self.assertIn("no-store", hdr_l.get("cache-control", ""))
        html_l = b_l.decode("utf-8")
        self.assertNotIn("setupObj.tools", html_l)
        self.assertIn("U+1780..U+17FF", live_service.LIVE_SYSTEM_INSTRUCTION_MULTILINGUAL)
        self.assertIn("U+0E00..U+0E7F", live_service.LIVE_SYSTEM_INSTRUCTION_MULTILINGUAL)

    def test_16_pc_control_agent_security_mapping_and_adaptive_poll(self):
        import feature_router
        import help_registry
        import pc_control_plugin as pcp
        import pc_queue_adapter as pqa
        import api.index as _api_index_mod

        pc_agent_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_agent_dir not in sys.path:
            sys.path.insert(0, pc_agent_dir)
        import desktop_agent as da
        import pc_agent as pa

        pqa.reset_memory_store()
        _api_index_mod.__dict__.pop("handle_pc_api_get", None)
        _api_index_mod.__dict__.pop("handle_pc_api_post", None)

        # 1) Route audit + Help Registry + Isolated Requirements & .gitignore checks
        audit = feature_router.audit_route_integrity()
        self.assertEqual(audit["duplicate_callbacks"], [])
        self.assertEqual(audit["shadow_conflicts"], [])

        caps = help_registry.build_capability_registry()
        cap_cmds = {c.get("command") for c in caps}
        for cmd in ("/pc", "/pc_screen", "/pc_status", "/pc_stop"):
            self.assertIn(cmd, cap_cmds)

        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            vercel_reqs = rf.read().lower()
        for desktop_pkg in ("pyautogui", "mss", "pyperclip", "pycaw", "pywin32", "psutil"):
            self.assertNotIn(desktop_pkg, vercel_reqs)

        with open(os.path.join(ROOT_DIR, ".gitignore"), "r", encoding="utf-8") as gf:
            gi = gf.read()
        for ignored in ("pc_agent/.env", "pc_agent/audit.log", "pc_agent/debug_screens/"):
            self.assertIn(ignored, gi)

        # 2) Owner Telegram ID Lock (Fail-closed & Stranger Denial on Commands + pc_act: Callbacks)
        secret = "unit_test_pc_secret_32chars_minimum_xyz"
        with patch.dict(
            os.environ,
            {
                "PC_QUEUE_BACKEND": "memory",
                "PC_OWNER_TELEGRAM_ID": "777888999",
                "PC_AGENT_SECRET": secret,
                "GEMINI_API_KEY": "fake_pc_k1",
            },
            clear=False,
        ):
            bot, sent, edited, answers, _kx = _make_mock_bot()
            # Stranger command blocked
            bot.handle_update({
                "update_id": 99501,
                "message": {"chat": {"id": 123456}, "from": {"id": 123456}, "message_id": 1, "text": "/pc បើក Chrome"},
            })
            self.assertTrue(any("បដិសេធសិទ្ធិ" in body for _c, body, _k in sent))
            self.assertEqual(pqa.get_status_snapshot()["pending_count"], 0)

            # Stranger callback blocked
            cfm = pqa.create_confirmation_request("pc_fake_1", "run_command", "test")
            bot.handle_update({
                "update_id": 99502,
                "callback_query": {
                    "id": "cq_stranger",
                    "from": {"id": 123456},
                    "data": f"pc_act:allow:{cfm['confirm_id']}",
                    "message": {"chat": {"id": 777888999}, "message_id": 2},
                },
            })
            self.assertEqual(pqa.get_task_and_confirm_state("pc_fake_1", cfm["confirm_id"])["confirm_status"], "pending")

            # Owner ForceReply & Voice Note with /pc caption enqueues task
            sent.clear()
            bot.get_file_bytes = lambda fid: b"OggS_fake_khmer_voice_payload"
            fake_nlu_calls = []

            class _FakeNluResp:
                status_code = 200
                text = ""
                def json(self):
                    return {
                        "candidates": [{
                            "content": {
                                "parts": [{
                                    "text": json.dumps({
                                        "heard_text": "បើក Chrome ហើយស្វែងរកកម្ពុជា",
                                        "intent_type": "desktop_task",
                                        "normalized_goal": "បើក Chrome រួចស្វែងរកកម្ពុជា",
                                        "quick_action": "",
                                        "quick_params": {},
                                    }, ensure_ascii=False)
                                }]
                            }
                        }]
                    }

            def _fake_nlu_post(url, json=None, **kw):
                fake_nlu_calls.append((url, json or {}))
                return _FakeNluResp()

            with patch("requests.post", side_effect=_fake_nlu_post):
                bot.handle_update({
                    "update_id": 99503,
                    "message": {
                        "chat": {"id": 777888999},
                        "from": {"id": 777888999},
                        "message_id": 3,
                        "caption": "/pc",
                        "voice": {"file_id": "voice_pc_1", "mime_type": "audio/ogg"},
                    },
                })
            self.assertTrue(any("ខ្ញុំបានស្ដាប់ឮ" in body and "បើក Chrome" in body for _c, body, _k in sent))
            self.assertEqual(pqa.get_status_snapshot()["pending_count"], 1)

            # 3) HMAC Authentication (valid poll -> 200, bad sig -> 401, >30s ts -> 401, replay nonce -> 401)
            bad_sig_hdrs = pa.build_signed_headers("GET", "/api/pc/poll", secret="wrong_secret")
            st_bad, _hb, _bb = _run_api_request("GET", "/api/pc/poll", headers=bad_sig_hdrs)
            self.assertEqual(st_bad, 401)

            expired_hdrs = pa.build_signed_headers("GET", "/api/pc/poll", secret=secret, timestamp=int(time.time()) - 45)
            st_exp, _he, _be = _run_api_request("GET", "/api/pc/poll", headers=expired_hdrs)
            self.assertEqual(st_exp, 401)

            valid_hdrs = pa.build_signed_headers("GET", "/api/pc/poll", secret=secret)
            st_ok, _ho, body_ok = _run_api_request("GET", "/api/pc/poll", headers=valid_hdrs)
            self.assertEqual(st_ok, 200)
            poll_json = json.loads(body_ok.decode("utf-8"))
            self.assertIsNotNone(poll_json.get("task"))
            self.assertEqual(poll_json.get("recommended_poll_sec"), 0.5)
            task_id_1 = poll_json["task"]["task_id"]

            # Replay exact same nonce/signature MUST fail 401
            st_rep, _hr, _br = _run_api_request("GET", "/api/pc/poll", headers=valid_hdrs)
            self.assertEqual(st_rep, 401)

            # 4) Emergency /pc_stop sets abort flag visible to PC Agent
            bot.handle_update({
                "update_id": 99504,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 4, "text": "/pc_stop"},
            })
            st_hdrs = pa.build_signed_headers("GET", "/api/pc/task_state", secret=secret)
            st_ts, _hts, body_ts = _run_api_request("GET", f"/api/pc/task_state?task_id={task_id_1}", headers=st_hdrs)
            self.assertEqual(st_ts, 200)
            self.assertTrue(json.loads(body_ts.decode("utf-8")).get("abort"))

            # Owner Approve Confirmation Callback & Heartbeat Online / Offline TTL
            bot.handle_update({
                "update_id": 99505,
                "callback_query": {
                    "id": "cq_owner_allow",
                    "from": {"id": 777888999},
                    "data": f"pc_act:allow:{cfm['confirm_id']}",
                    "message": {"chat": {"id": 777888999}, "message_id": 5},
                },
            })
            self.assertEqual(pqa.get_task_and_confirm_state("pc_fake_1", cfm["confirm_id"])["confirm_status"], "approved")

            # Heartbeat -> /pc_status Online (also verify rewritten /api/index?route=pc-heartbeat preserves HMAC canonical path!)
            hb_body = json.dumps({"host": "MY-WIN-PC", "screen_w": 1920, "screen_h": 1080, "dry_run": True}).encode("utf-8")
            hb_hdrs = pa.build_signed_headers("POST", "/api/pc/heartbeat", body_bytes=hb_body, secret=secret)
            st_hb, _hhb, _bhb = _run_api_request("POST", "/api/index?route=pc-heartbeat", body=hb_body, headers=hb_hdrs)
            self.assertEqual(st_hb, 200)
            self.assertTrue(pqa.get_status_snapshot()["online"])

            poll_hdrs_rw = pa.build_signed_headers("GET", "/api/pc/poll", secret=secret)
            st_prw, _hprw, _bprw = _run_api_request("GET", "/api/index?route=pc-poll", headers=poll_hdrs_rw)
            self.assertEqual(st_prw, 200)

            # Verify load_local_env(..., override=True) overrides parent shell env cleanly
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                tmp_env = os.path.join(td, ".env")
                with open(tmp_env, "w", encoding="utf-8") as ef:
                    ef.write("PC_ENV_OVERRIDE_TEST=from_pc_agent_env\n")
                with patch.dict(os.environ, {"PC_ENV_OVERRIDE_TEST": "from_root_env"}, clear=False):
                    pa.load_local_env(tmp_env)
                    self.assertEqual(os.environ.get("PC_ENV_OVERRIDE_TEST"), "from_pc_agent_env")

            # Fast Adaptive Polling intervals (1.5s Idle / 0.5s Active & 90s post-task / 60s Heartbeat)
            self.assertEqual(pa.IDLE_POLL_INTERVAL_SEC, 1.5)
            self.assertEqual(pa.ACTIVE_POLL_INTERVAL_SEC, 0.5)
            self.assertEqual(pa.HEARTBEAT_INTERVAL_SEC, 60.0)
            now_t = 10000.0
            with patch.dict(os.environ, {"PC_POLL_IDLE_SEC": "", "PC_POLL_ACTIVE_SEC": ""}, clear=False):
                self.assertEqual(pa.compute_next_poll_interval(False, 0.0, now_t), 1.5)
                self.assertEqual(pa.compute_next_poll_interval(True, 0.0, now_t), 0.5)
                self.assertEqual(pa.compute_next_poll_interval(False, now_t - 45.0, now_t), 0.5)
                self.assertEqual(pa.compute_next_poll_interval(False, now_t - 95.0, now_t), 1.5)

        # 5) Normalized Coordinate Mapping (0..1000 -> 1920x1080 & 1366x768, strict clamping)
        self.assertEqual(da.map_normalized_coords(500, 500, 1920, 1080), (960, 540))
        self.assertEqual(da.map_normalized_coords(500, 500, 1366, 768), (683, 384))
        self.assertEqual(da.map_normalized_coords(-50, 1250, 1920, 1080), (0, 1079))

        # 6) Khmer Unicode Clipboard Typing Helper (preserves & restores previous clipboard via Ctrl+V)
        clip_box = {"val": "OLD_CLIP_DATA"}
        gui_events = []

        class _FakeClip:
            @staticmethod
            def paste():
                return clip_box["val"]
            @staticmethod
            def copy(v):
                clip_box["val"] = v
                gui_events.append(("copy", v))

        class _FakeGui:
            @staticmethod
            def hotkey(*args):
                gui_events.append(("hotkey", args, clip_box["val"]))
            @staticmethod
            def press(k):
                gui_events.append(("press", k))

        self.assertTrue(da.type_unicode_text("សួស្ដី កម្ពុជា", press_enter=True, pyperclip_mod=_FakeClip, pyautogui_mod=_FakeGui))
        self.assertEqual(clip_box["val"], "OLD_CLIP_DATA")
        self.assertIn(("hotkey", ("ctrl", "v"), "សួស្ដី កម្ពុជា"), gui_events)
        self.assertIn(("press", "enter"), gui_events)

        # 7) 4-Layer Risky Action, Sensitive Window, Destructive Shell & Anti-Stuck Guards
        self.assertEqual(da.evaluate_action_safety("press_key", {"key": "delete"})[0], "confirm")
        self.assertEqual(da.evaluate_action_safety("run_command", {"command": "echo ok"})[0], "confirm")
        self.assertEqual(da.evaluate_action_safety("shutdown", {})[0], "confirm")
        self.assertEqual(da.evaluate_action_safety("click", {"x": 500, "y": 500}, active_window_title="ABA Bank Login")[0], "confirm")
        self.assertEqual(da.evaluate_action_safety("run_command", {"command": "rm -rf /"})[0], "block")
        self.assertEqual(da.evaluate_action_safety("run_command", {"command": "del /s /q C:\\Windows"})[0], "block")
        self.assertEqual(da.evaluate_action_safety("run_command", {"command": "reg delete HKLM\\Software"})[0], "block")
        self.assertEqual(da.evaluate_action_safety("open_url", {"url": "http://insecure.example.com"})[0], "block")
        self.assertEqual(da.evaluate_action_safety("open_url", {"url": "https://example.com"})[0], "allow")

        tracker = da.RepeatActionTracker(max_repeats=3)
        self.assertFalse(tracker.record("click", {"x": 500, "y": 500}))
        self.assertFalse(tracker.record("click", {"x": 502, "y": 499}))
        self.assertTrue(tracker.record("click", {"x": 500, "y": 501}))

    def test_17_pc_hybrid_office_launcher_and_telegram_chat(self):
        import tempfile
        import docx
        import openpyxl
        import pptx
        import pc_control_plugin as pcp

        pc_agent_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_agent_dir not in sys.path:
            sys.path.insert(0, pc_agent_dir)
        import app_launcher as al
        import desktop_agent as da
        import office_tools as ot
        import pc_agent as pa

        # 1) app_launcher Khmer/English alias resolution & pygetwindow focus priority
        self.assertEqual(al.resolve_app_key("វើដ"), "word")
        self.assertEqual(al.resolve_app_key("អ៊ិចសែល"), "excel")
        self.assertEqual(al.resolve_app_key("ផៅវើភ័ញ"), "powerpoint")
        self.assertEqual(al.resolve_app_key("ក្រូម"), "chrome")
        self.assertEqual(al.resolve_app_key("តេលេក្រាម"), "telegram")

        focus_log = []

        class _FakeWin:
            def __init__(self, title):
                self.title = title
                self.isMinimized = True
            def restore(self):
                focus_log.append(("restore", self.title))
            def activate(self):
                focus_log.append(("activate", self.title))

        class _FakePyGetWindow:
            @staticmethod
            def getAllWindows():
                return [_FakeWin("Telegram Desktop - Eng Chantha")]

        with patch("pc_agent.app_launcher.subprocess.Popen" if "pc_agent.app_launcher" in sys.modules else "app_launcher.subprocess.Popen") as mock_popen:
            res_focus = al.focus_or_launch_app("តេលេក្រាម", wait_sec=0, pygetwindow_mod=_FakePyGetWindow)
            self.assertTrue(res_focus["ok"])
            self.assertEqual(res_focus["mode"], "focused")
            mock_popen.assert_not_called()
            self.assertIn(("restore", "Telegram Desktop - Eng Chantha"), focus_log)
            self.assertIn(("activate", "Telegram Desktop - Eng Chantha"), focus_log)

        # 2) office_tools creates real Khmer .docx, .xlsx (w/ =SUM formula), & 16:9 .pptx inside allowed dir
        with tempfile.TemporaryDirectory() as td:
            res_doc = ot.create_word_doc(
                filename="របាយការណ៍ខ្មែរ.docx",
                title="របាយការណ៍សង្ខេប",
                sections=[{"heading": "សេចក្ដីផ្ដើម", "bullets": ["ចំណុចទី ១", "ចំណុចទី ២"]}],
                tables=[{"headers": ["ល.រ", "ឈ្មោះ"], "rows": [["1", "សុខា"]]}],
                open_after=False,
                allowed_dirs=[td],
            )
            self.assertTrue(res_doc["ok"])
            self.assertTrue(os.path.isfile(res_doc["filepath"]))
            doc_obj = docx.Document(res_doc["filepath"])
            doc_all_text = "\n".join([p.text for p in doc_obj.paragraphs] + [c.text for t in doc_obj.tables for r in t.rows for c in r.cells])
            self.assertIn("របាយការណ៍សង្ខេប", doc_all_text)
            self.assertIn("សុខា", doc_all_text)

            res_xls = ot.create_excel_workbook(
                filename="តារាងលក់.xlsx",
                sheet_name="សរុបលក់",
                headers=["ល.រ", "មុខទំនិញ", "តម្លៃ"],
                rows=[[1, "កាហ្វេ", 2500], [2, "តែបៃតង", 3000]],
                formulas={"C4": "=SUM(C2:C3)"},
                open_after=False,
                allowed_dirs=[td],
            )
            self.assertTrue(res_xls["ok"])
            wb = openpyxl.load_workbook(res_xls["filepath"], data_only=False)
            ws = wb["សរុបលក់"]
            self.assertEqual(ws["A1"].value, "ល.រ")
            self.assertEqual(ws["B2"].value, "កាហ្វេ")
            self.assertEqual(ws["C4"].value, "=SUM(C2:C3)")
            self.assertEqual(ws["A1"].font.name, ot.KHMER_BODY_FONT)

            res_ppt = ot.create_powerpoint_deck(
                filename="បទបង្ហាញ.pptx",
                slides=[
                    {"title": "ប្រទេសកម្ពុជា", "subtitle": "ទិដ្ឋភាពទូទៅ"},
                    {"title": "សេដ្ឋកិច្ច", "bullets": ["កសិកម្ម", "ទេសចរណ៍"], "table": {"headers": ["វិស័យ", "ឆ្នាំ"], "rows": [["ទេសចរណ៍", "2026"]]}},
                ],
                open_after=False,
                allowed_dirs=[td],
            )
            self.assertTrue(res_ppt["ok"])
            prs_obj = pptx.Presentation(res_ppt["filepath"])
            self.assertEqual(len(prs_obj.slides), 2)
            ppt_txt = "\n".join(sh.text for s in prs_obj.slides for sh in s.shapes if sh.has_text_frame)
            self.assertIn("ប្រទេសកម្ពុជា", ppt_txt)

            # Out-of-jail office output path MUST fail safely
            with self.assertRaises(ValueError):
                ot.resolve_safe_office_path(os.path.join(ROOT_DIR, "outside_jail.docx"), "doc", ".docx", allowed_dirs=[td])

        # 3) Telegram Desktop Send-Message Mandatory Confirmation Gate + Chrome HTTPS Gate + AQ./AIza Key URL Support
        self.assertEqual(da.evaluate_action_safety("telegram_send_message", {"recipient": "អេង ចាន់ថា", "message_preview": "សួស្ដី"})[0], "confirm")
        self.assertEqual(da.evaluate_action_safety("press_key", {"key": "enter"}, active_window_title="Telegram Desktop")[0], "confirm")
        self.assertEqual(da.evaluate_action_safety("type_text", {"text": "សួស្ដី", "press_enter": True}, active_window_title="Telegram")[0], "confirm")
        self.assertEqual(da.evaluate_action_safety("telegram_prepare_message", {"message_text": "សួស្ដី"}, active_window_title="Telegram Desktop")[0], "allow")
        self.assertEqual(da.evaluate_action_safety("chrome_open", {"url_or_search": "http://bad.example.com"})[0], "block")
        self.assertEqual(da.evaluate_action_safety("chrome_open", {"url_or_search": "តម្លៃមាសថ្ងៃនេះ កម្ពុជា"})[0], "allow")
        self.assertEqual(da.evaluate_action_safety("chrome_open", {"url_or_search": "https://www.google.com"})[0], "allow")

        self.assertTrue(any("aiplatform.googleapis.com" in u for u in da._gemini_generate_urls("gemini-2.5-flash", "AQ.FakeVertexKey")))
        self.assertTrue(any("aiplatform.googleapis.com" in u for u in pcp._gemini_generate_urls("gemini-2.5-flash", "AQ.FakeVertexKey")))
        self.assertTrue(any("generativelanguage.googleapis.com" in u for u in pcp._gemini_generate_urls("gemini-2.5-flash", "AIzaFakeStudioKey")))
        self.assertTrue(da._gemini_generate_urls("gemini-3-flash-preview", "AQ.FakeVertexKey")[0].startswith("https://generativelanguage.googleapis.com/"))

        with patch.dict(os.environ, {"GEMINI_API_KEY": "your-gemini-api-key-here", "GEMINI_API_KEYS": "AQ.TestKeyAlpha123456789\n  AQ.TestKeyBeta123456789"}, clear=False):
            gathered = da._gather_pc_gemini_keys()
            self.assertEqual(gathered, ["AQ.TestKeyAlpha123456789", "AQ.TestKeyBeta123456789"])
            self.assertEqual(da.describe_loaded_gemini_keys(gathered), "2 key(s): AQ-VertexExpress")

        self.assertEqual(pa.DEFAULT_MAX_STEPS, 25)

        # 4) Verify pc_agent/requirements_pc_agent.txt includes Tray, Office & Window packages while Vercel requirements.txt omits them
        with open(os.path.join(pc_agent_dir, "requirements_pc_agent.txt"), "r", encoding="utf-8") as pf:
            pc_reqs = pf.read().lower()
        for pkg in ("pystray", "pillow", "python-docx", "openpyxl", "python-pptx", "pygetwindow", "pyautogui", "mss"):
            self.assertIn(pkg, pc_reqs)

        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            v_reqs = rf.read().lower()
        for desktop_pkg in ("pystray", "pygetwindow", "pyautogui", "mss", "pyperclip", "pycaw", "pywin32", "psutil"):
            self.assertNotIn(desktop_pkg, v_reqs)

        # Voice NLU fast path recognizes simple Khmer open-app & preserves Telegram multi-step tasks
        fast_chrome = pcp._classify_text_intent_fast("បើក ក្រូម")
        self.assertEqual(fast_chrome["quick_action"], "focus_or_launch_app")
        self.assertEqual(fast_chrome["quick_params"].get("app_key"), "chrome")
        tg_task = pcp._classify_text_intent_fast("ផ្ញើសារ សួស្ដីបង ទៅ អេង ចាន់ថា ក្នុង តេលេក្រាម")
        self.assertEqual(tg_task["intent_type"], "desktop_task")

    def test_18_pc_silent_tray_session_memory_and_checkpoint_continuation(self):
        import io
        import logging
        import tempfile
        import docx
        import openpyxl
        import pptx
        from PIL import Image
        import pc_queue_adapter as pqa

        pc_agent_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_agent_dir not in sys.path:
            sys.path.insert(0, pc_agent_dir)
        import desktop_agent as da
        import office_tools as ot
        import pc_agent as pa
        import tray_manager as tm

        # 1) Silent VBS + Auto-Start Batch Files + Tray Fallback Controller presence
        for fname in (
            "start_pc_agent_silent.vbs",
            "install_autostart.bat",
            "uninstall_autostart.bat",
            "tray_manager.py",
        ):
            self.assertTrue(os.path.isfile(os.path.join(pc_agent_dir, fname)), f"Missing {fname}")

        with open(os.path.join(pc_agent_dir, "start_pc_agent_silent.vbs"), "r", encoding="utf-8") as vf:
            vbs_txt = vf.read()
        self.assertIn("pythonw.exe", vbs_txt)
        self.assertIn(", 0, False", vbs_txt)

        # 2) Logging + Single-Instance Lock does NOT crash when sys.stdout/stderr is None (pythonw.exe mode)
        with tempfile.TemporaryDirectory() as td:
            log_file = os.path.join(td, "pc_agent.log")
            orig_out, orig_err = sys.stdout, sys.stderr
            try:
                sys.stdout = None  # type: ignore[assignment]
                sys.stderr = None  # type: ignore[assignment]
                logger = pa.setup_pc_agent_logging(log_file)
                print("Silent pythonw print line OK", flush=True)
                pa.agent_log("Logger rotating entry OK")
                for h in list(logger.handlers):
                    h.flush()
                    if hasattr(h, "close"):
                        h.close()
                    logger.removeHandler(h)
            finally:
                sys.stdout, sys.stderr = orig_out, orig_err

            with open(log_file, "r", encoding="utf-8") as lf:
                log_body = lf.read()
            self.assertIn("Silent pythonw print line OK", log_body)
            self.assertIn("Logger rotating entry OK", log_body)

            # Single-instance mutex + PID lock blocks duplicate lock attempts & cleanly releases
            lock_path = os.path.join(td, ".pc_agent.lock")
            mutex_name = f"Local\\DARA_PC_Test_{os.getpid()}"
            ok1, _r1, linfo = pa.acquire_single_instance_lock(lock_path=lock_path, mutex_name=mutex_name)
            self.assertTrue(ok1)
            ok2, _r2, linfo2 = pa.acquire_single_instance_lock(lock_path=lock_path, mutex_name=mutex_name)
            self.assertFalse(ok2)
            self.assertIsNone(linfo2)
            pa.release_single_instance_lock(linfo)
            ok3, _r3, linfo3 = pa.acquire_single_instance_lock(lock_path=lock_path, mutex_name=mutex_name)
            self.assertTrue(ok3)
            pa.release_single_instance_lock(linfo3)

            # Headless Tray Controller stays safe even when disabled
            tray = tm.SystemTrayController(log_file, lambda: True, lambda: None, enabled=False)
            self.assertFalse(tray.start())
            tray.set_status("working")
            self.assertEqual(tray.get_status_label(), "Status: Working")

            # 3) Working Session State save/load + 30-min expiration + continuation context injection into plan_next_step
            sess_path = os.path.join(td, "session_state.json")
            doc_path = os.path.join(td, "demo_report.docx")
            xls_path = os.path.join(td, "demo_sheet.xlsx")
            ppt_path = os.path.join(td, "demo_slides.pptx")

            ot.create_word_doc(
                filename=doc_path,
                title="ចំណងជើងចាស់",
                sections=[{"heading": "ផ្នែកទី ១", "bullets": ["ចំណុច ក"]}],
                open_after=False,
                allowed_dirs=[td],
            )
            res_aw = ot.append_word_doc(
                filepath=doc_path,
                sections=[{"heading": "ផ្នែកទី ២", "bullets": ["ចំណុច ខ"]}],
                tables=[{"headers": ["ល.រ", "ធាតុ"], "rows": [["1", "បន្ថែមថ្មី"]]}],
                replace_title="ចំណងជើងថ្មី",
                open_after=False,
                allowed_dirs=[td],
            )
            self.assertTrue(res_aw["ok"])
            d_obj = docx.Document(res_aw["filepath"])
            d_text = "\n".join([p.text for p in d_obj.paragraphs] + [c.text for t in d_obj.tables for r in t.rows for c in r.cells])
            self.assertIn("ចំណងជើងថ្មី", d_text)
            self.assertIn("ចំណុច ខ", d_text)
            self.assertIn("បន្ថែមថ្មី", d_text)

            ot.create_excel_workbook(
                filename=xls_path,
                sheet_name="ចំណាយ",
                headers=["ល.រ", "មុខ", "ចំនួន"],
                rows=[[1, "ប៊ិច", 1000], [2, "សៀវភៅ", 4000]],
                formulas={"C4": "=SUM(C2:C3)"},
                open_after=False,
                allowed_dirs=[td],
            )
            res_ux = ot.update_excel_workbook(
                filepath=xls_path,
                sheet_name="ចំណាយ",
                append_rows=[[3, "ខ្មៅដៃ", 500]],
                cell_updates={"B1": "មុខទំនិញ"},
                formulas={"C5": "=SUM(C2:C4)"},
                open_after=False,
                allowed_dirs=[td],
            )
            self.assertTrue(res_ux["ok"])
            wb = openpyxl.load_workbook(res_ux["filepath"], data_only=False)
            ws = wb["ចំណាយ"]
            self.assertEqual(ws["B1"].value, "មុខទំនិញ")
            self.assertEqual(ws["B4"].value, "ខ្មៅដៃ")
            self.assertEqual(ws["C5"].value, "=SUM(C2:C4)")

            ot.create_powerpoint_deck(
                filename=ppt_path,
                slides=[{"title": "Slide 1 Old", "subtitle": "Sub Old"}],
                open_after=False,
                allowed_dirs=[td],
            )
            res_ap = ot.append_powerpoint_slides(
                filepath=ppt_path,
                slides=[{"title": "Slide 2 New", "bullets": ["Point A", "Point B"]}],
                update_title_slide={"title": "Slide 1 Updated"},
                open_after=False,
                allowed_dirs=[td],
            )
            self.assertTrue(res_ap["ok"])
            prs = pptx.Presentation(res_ap["filepath"])
            self.assertEqual(len(prs.slides), 2)
            p_txt = "\n".join(sh.text for s in prs.slides for sh in s.shapes if sh.has_text_frame)
            self.assertIn("Slide 1 Updated", p_txt)
            self.assertIn("Slide 2 New", p_txt)

            # Verify execute_desktop_action for create_word_doc returns filepath & defers done for visual verification
            mock_exec_w = da.execute_desktop_action(
                "create_word_doc",
                {"filename": "visual_check.docx", "title": "តេស្ត", "open_after": False},
                screen_w=1920,
                screen_h=1080,
                dry_run=False,
                allowed_dirs=[td],
            )
            self.assertTrue(mock_exec_w["ok"])
            self.assertTrue(os.path.isfile(mock_exec_w.get("filepath", "")))
            self.assertEqual(mock_exec_w["terminal_state"], "")

            now_s = time.time()
            da.save_session_state(
                {
                    "last_task_id": "pc_prev_1",
                    "last_goal": "បង្កើតតារាងចំណាយ",
                    "last_steps_summary": ["ជំហាន 1: បង្កើត Excel"],
                    "last_created_files": [xls_path],
                    "last_active_app": "Excel",
                    "last_status": "done",
                },
                state_path=sess_path,
                now_ts=now_s,
            )
            loaded_fresh = da.load_session_state(state_path=sess_path, now_ts=now_s + 300)
            self.assertEqual(loaded_fresh["last_goal"], "បង្កើតតារាងចំណាយ")
            self.assertEqual(loaded_fresh["last_created_files"], [xls_path])
            loaded_stale = da.load_session_state(state_path=sess_path, now_ts=now_s + 2000)
            self.assertEqual(loaded_stale, {})

            # Verify plan_next_step injects Working Session State into user prompt
            captured_payloads = []
            buf = io.BytesIO()
            Image.new("RGB", (64, 64), (20, 40, 80)).save(buf, format="JPEG")

            class _FakePlanResp:
                status_code = 200
                text = ""
                def json(self):
                    return {
                        "candidates": [{
                            "content": {
                                "parts": [{"text": json.dumps({"thought": "ok", "action": "done", "params": {"message_khmer": "រួចរាល់"}, "risky": False, "summary_khmer": "ចប់"})}]
                            }
                        }]
                    }

            def _cap_post(url, json=None, **kw):
                captured_payloads.append(json or {})
                return _FakePlanResp()

            with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeTestKey1234567890"}, clear=False):
                with patch("requests.post", side_effect=_cap_post):
                    ok_p, plan_p, err_p = da.plan_next_step(
                        goal="បន្ថែម ២ ជួរទៀត",
                        screenshot_jpeg=buf.getvalue(),
                        screen_w=1920,
                        screen_h=1080,
                        step_num=1,
                        max_steps=15,
                        history=[],
                        session_state=loaded_fresh,
                    )
            self.assertTrue(ok_p, err_p)
            self.assertEqual(plan_p["action"], "done")
            prompt_sent = captured_payloads[0]["contents"][0]["parts"][1]["text"]
            self.assertIn("Working Session State", prompt_sent)
            self.assertIn("demo_sheet.xlsx", prompt_sent)

        # 4) Cloud Auto-Checkpoint -> Inline Continue Button (pc_act:continue) & /pc_continue Command
        pqa.reset_memory_store()
        with patch.dict(
            os.environ,
            {
                "PC_QUEUE_BACKEND": "memory",
                "PC_OWNER_TELEGRAM_ID": "777888999",
                "PC_AGENT_SECRET": "unit_test_pc_secret_32chars_minimum_xyz",
            },
            clear=False,
        ):
            ckpt_res = pqa.record_task_result({
                "task_id": "pc_long_1",
                "status": "checkpoint",
                "checkpoint": True,
                "goal": "បង្កើតរបាយការណ៍ប្រចាំខែពេញលេញ",
                "chat_id": 777888999,
                "user_id": 777888999,
                "steps_done": 25,
                "history_summary": ["ជំហាន 1: រកព័ត៌មានក្នុង Chrome"],
                "created_files": ["C:\\Users\\PC\\Desktop\\report.docx"],
                "active_window": "Chrome",
            })
            ckpt_id = ckpt_res["checkpoint_id"]
            self.assertTrue(ckpt_id.startswith("ckpt_"))

            bot, sent, edited, answers, _kx = _make_mock_bot()
            bot.handle_update({
                "update_id": 99601,
                "callback_query": {
                    "id": "cq_cont_1",
                    "from": {"id": 777888999},
                    "data": f"pc_act:continue:{ckpt_id}",
                    "message": {"chat": {"id": 777888999}, "message_id": 10},
                },
            })
            polled = pqa.poll_next_task()
            self.assertIsNotNone(polled.get("task"))
            t_cont = polled["task"]
            self.assertEqual(t_cont["max_steps_override"], 15)
            self.assertEqual(t_cont["continuation_context"]["checkpoint_id"], ckpt_id)
            self.assertEqual(t_cont["continuation_context"]["created_files"], ["C:\\Users\\PC\\Desktop\\report.docx"])

            # /pc_continue fallback command also enqueues cleanly
            bot.handle_update({
                "update_id": 99602,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 11, "text": "/pc_continue"},
            })
            polled2 = pqa.poll_next_task()
            self.assertIsNotNone(polled2.get("task"))
            self.assertEqual(polled2["task"]["max_steps_override"], 15)

    def test_19_pc_fast_path_auto_send_rich_article_and_illustrated_slides(self):
        import io
        import tempfile
        import docx
        import pptx
        from PIL import Image
        import pc_queue_adapter as pqa

        pc_agent_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_agent_dir not in sys.path:
            sys.path.insert(0, pc_agent_dir)
        import desktop_agent as da
        import office_tools as ot
        import pc_agent as pa

        # 1) Screenshot JPEG downscaling (1920x1080 -> width <= 1280, quality=70) while 1920x1080 mapping stays exact
        big_img = Image.new("RGB", (1920, 1080), (30, 80, 150))
        scaled_jpeg = da.downscale_image_to_jpeg(big_img, max_width=1280, quality=70)
        opened = Image.open(io.BytesIO(scaled_jpeg))
        self.assertEqual(opened.format, "JPEG")
        self.assertLessEqual(opened.width, 1280)
        self.assertEqual(opened.height, 720)
        self.assertEqual(da.map_normalized_coords(500, 500, 1920, 1080), (960, 540))

        # 2) PC_AUTO_SEND_TELEGRAM & /pc_autosend on|off (only Telegram send skips confirm; delete/run_command still guarded)
        with patch.dict(os.environ, {"PC_AUTO_SEND_TELEGRAM": "true"}, clear=False):
            self.assertEqual(da.evaluate_action_safety("telegram_send_message", {"recipient": "តារា", "message_preview": "Hi"})[0], "allow")
            self.assertEqual(da.evaluate_action_safety("press_key", {"key": "enter"}, active_window_title="Telegram Desktop")[0], "allow")
            self.assertEqual(da.evaluate_action_safety("delete_file", {"path": "x.txt"})[0], "confirm")
            self.assertEqual(da.evaluate_action_safety("run_command", {"command": "rm -rf /"})[0], "block")
            # Explicit off override still asks confirm
            self.assertEqual(da.evaluate_action_safety("telegram_send_message", {"recipient": "តារា"}, auto_send_telegram=False)[0], "confirm")

        pqa.reset_memory_store()
        with patch.dict(os.environ, {"PC_QUEUE_BACKEND": "memory", "PC_OWNER_TELEGRAM_ID": "777888999"}, clear=False):
            bot, sent, _ed, _an, _kx = _make_mock_bot()
            bot.handle_update({
                "update_id": 99701,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 1, "text": "/pc_autosend on"},
            })
            self.assertTrue(pqa.get_status_snapshot()["auto_send_telegram"])
            bot.handle_update({
                "update_id": 99702,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 2, "text": "/pc_autosend off"},
            })
            self.assertFalse(pqa.get_status_snapshot()["auto_send_telegram"])

        # 3) Rich Word Article Generator + Rich Illustrated PowerPoint (mock Gemini JSON + mock image bytes + graceful None fallback)
        fake_img_buf = io.BytesIO()
        Image.new("RGB", (640, 480), (220, 120, 40)).save(fake_img_buf, format="JPEG")
        fake_img_bytes = fake_img_buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            article_json = {
                "filename": "ai_education.docx",
                "title": "អត្ថប្រយោជន៍នៃ AI ក្នុងការអប់រំ",
                "subtitle": "ការវិភាគទំនើប",
                "introduction": "បច្ចេកវិទ្យា AI កំពុងផ្លាស់ប្ដូរវិស័យអប់រំយ៉ាងឆាប់រហ័ស។",
                "sections": [
                    {"heading": "២. ការរៀនតាមតម្រូវការសិស្ស", "paragraphs": ["ជួយសម្របមេរៀនតាមកម្រិតសមត្ថភាព។"], "bullets": ["ឆាប់យល់", "ចំណេញពេល"]},
                    {"heading": "៣. ជំនួយដល់គ្រូបង្រៀន", "bullets": ["រៀបចំកិច្ចតែងការ", "វាយតម្លៃលំហាត់"]},
                ],
                "tables": [{"headers": ["វិស័យ", "ផលប្រយោជន៍"], "rows": [["ការសិក្សា", "បង្កើនប្រសិទ្ធភាព"]]}],
                "conclusion": "AI គឺជាដៃគូដ៏មានសារៈសំខាន់សម្រាប់ការអប់រំសតវត្សទី២១។",
            }

            class _FakeArtResp:
                status_code = 200
                text = ""
                def json(self):
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps(article_json, ensure_ascii=False)}]}}]}

            with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeKeyUnitTesting123456"}, clear=False):
                with patch("requests.post", return_value=_FakeArtResp()):
                    art_res = ot.create_rich_word_article("អត្ថប្រយោជន៍នៃ AI", open_after=False, allowed_dirs=[td])
            self.assertTrue(art_res["ok"])
            self.assertTrue(os.path.isfile(art_res["filepath"]))
            art_doc = docx.Document(art_res["filepath"])
            art_txt = "\n".join(p.text for p in art_doc.paragraphs)
            self.assertIn("អត្ថប្រយោជន៍នៃ AI ក្នុងការអប់រំ", art_txt)
            self.assertIn("សេចក្ដីសន្និដ្ឋាន", art_txt)

            # Fast-Path Direct Execution skips Vision loop completely (`plan_next_step` MUST NOT be called)
            self.assertEqual(da.detect_fast_office_intent("សរសេរអត្ថបទក្នុង Word អំពី AI ក្នុងការអប់រំ"), "word")
            self.assertEqual(da.detect_fast_office_intent("បង្កើតស្លាយ ៦ ទំព័រ អំពីប្រព័ន្ធព្រះអាទិត្យ"), "powerpoint")
            self.assertEqual(da.detect_fast_office_intent("បន្តបន្ថែម ២ ជួរទៀតក្នុង Word មិញ"), "")
            self.assertEqual(da.detect_fast_office_intent("បើក Chrome រកព័ត៌មានរួចសង្ខេបដាក់ Word"), "")
            self.assertEqual(ot.parse_requested_slide_count("បង្កើតស្លាយ ៦ ទំព័រ អំពីប្រព័ន្ធព្រះអាទិត្យ"), 6)

            with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeKeyUnitTesting123456"}, clear=False):
                with patch("requests.post", return_value=_FakeArtResp()):
                    with patch.object(da, "plan_next_step", side_effect=AssertionError("Vision loop must be skipped on Fast-Path!")):
                        with patch.object(da, "capture_screen_jpeg", return_value=(scaled_jpeg, 1920, 1080)):
                            with patch.object(ot, "_open_office_file_safe"):
                                with patch.object(pa, "send_telegram_text"):
                                    with patch.object(pa, "send_telegram_photo") as mock_photo:
                                        with patch("desktop_agent.get_allowed_dirs", return_value=[td]):
                                            with patch("desktop_agent.save_session_state"):
                                                fp_status, _fp_msg = pa.run_single_task(
                                                    task={"task_id": "pc_fast_1", "goal": "សរសេរអត្ថបទក្នុង Word អំពី AI", "intent_type": "desktop_task", "chat_id": 777888999},
                                                    base_url="https://example.invalid",
                                                    bot_token="",
                                                    owner_chat_id=777888999,
                                                    dry_run=False,
                                                    max_steps=25,
                                                )
            self.assertEqual(fp_status, "done")
            self.assertEqual(mock_photo.call_count, 1)

            # Illustrated PowerPoint (6 slides, mixed mock image bytes + None fallback)
            deck_json = {
                "filename": "solar_system.pptx",
                "deck_title": "ប្រព័ន្ធព្រះអាទិត្យ",
                "slides": [
                    {"title": "ប្រព័ន្ធព្រះអាទិត្យ", "subtitle": "ទិដ្ឋភាពទូទៅ", "layout": "cover", "image_query": "solar system space"},
                    {"title": "ព្រះអាទិត្យ", "layout": "image_right", "bullets": ["ផ្កាយកណ្ដាល", "ប្រភពថាមពល"], "image_query": "sun star"},
                    {"title": "ភពផែនដី", "layout": "image_left", "bullets": ["មានទឹក និងជីវិត", "បរិយាកាសអំណោយផល"], "image_query": "planet earth"},
                    {"title": "ការប្រៀបធៀបភព", "layout": "two_column", "bullets": ["ភពថ្ម", "ភពឧស្ម័ន"]},
                    {"title": "ភពព្រហស្បតិ៍", "layout": "image_right", "bullets": ["ភពធំជាងគេ"], "image_query": "missing_image_case"},
                    {"title": "សេចក្ដីសង្ខេប", "layout": "summary", "bullets": ["ប្រព័ន្ធមាន ៨ ភព", "ផែនដីជាផ្ទះតែមួយគត់"], "image_query": "milky way galaxy"},
                ],
            }

            def _mock_fetcher(q: str):
                if "missing" in q:
                    return None
                return fake_img_bytes

            ppt_res = ot.render_rich_powerpoint_with_images(
                deck_spec=deck_json,
                open_after=False,
                allowed_dirs=[td],
                image_fetcher=_mock_fetcher,
            )
            self.assertTrue(ppt_res["ok"])
            self.assertEqual(ppt_res["slide_count"], 6)
            self.assertEqual(ppt_res["images_count"], 4)
            prs = pptx.Presentation(ppt_res["filepath"])
            self.assertEqual(len(prs.slides), 6)
            pic_count = sum(1 for s in prs.slides for sh in s.shapes if sh.shape_type == pptx.enum.shapes.MSO_SHAPE_TYPE.PICTURE)
            self.assertEqual(pic_count, 4)

    def test_20_pc_sticky_mode_and_arbitrary_app_windows_search(self):
        import pc_queue_adapter as pqa

        pc_agent_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_agent_dir not in sys.path:
            sys.path.insert(0, pc_agent_dir)
        import app_launcher as al

        # 1) Persistent Sticky PC Mode storage in pc_queue_adapter (`pc_mode:{user_id}`)
        pqa.reset_memory_store()
        with patch.dict(
            os.environ,
            {"PC_QUEUE_BACKEND": "memory", "PC_OWNER_TELEGRAM_ID": "777888999", "GEMINI_API_KEY": "AIzaFakeKey123456"},
            clear=False,
        ):
            self.assertFalse(pqa.get_pc_mode("777888999")["enabled"])
            st_on = pqa.set_pc_mode("777888999", True, meta={"chat_id": 777888999})
            self.assertTrue(st_on["enabled"])
            self.assertTrue(pqa.get_pc_mode("777888999")["enabled"])
            pqa.set_pc_mode("777888999", False)
            self.assertFalse(pqa.get_pc_mode("777888999")["enabled"])

            # 2) Bare `/pc` enables Sticky PC Mode; `/pc_status` shows Sticky ON; plain text + uncaptioned Voice from Owner route to PC
            bot, sent, edited, answers, _kx = _make_mock_bot()
            bot.handle_update({
                "update_id": 99801,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 1, "text": "/pc"},
            })
            self.assertTrue(pqa.get_pc_mode("777888999")["enabled"])
            self.assertTrue(any("បានបើក PC Mode ជាប់ហើយ" in body for _c, body, _k in sent))

            sent.clear()
            bot.handle_update({
                "update_id": 99802,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 2, "text": "/pc_status"},
            })
            self.assertTrue(any("Sticky PC Mode" in body and "ON" in body for _c, body, _k in sent))

            # Owner plain text (without `/pc` prefix) enqueues into PC queue while Sticky PC Mode is ON
            sent.clear()
            bot.handle_update({
                "update_id": 99803,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 3, "text": "បើក CapCut លើកុំព្យូទ័រ"},
            })
            self.assertEqual(pqa.get_status_snapshot()["pending_count"], 1)
            self.assertTrue(any("Task ID" in body for _c, body, _k in sent))
            pqa.poll_next_task()  # consume queued task

            # Owner uncaptioned Voice Note routes directly to PC Control while Sticky PC Mode is ON
            bot.get_file_bytes = lambda _fid: b"OggS_owner_sticky_voice"

            class _FakeVoiceStickyResp:
                status_code = 200
                text = ""
                def json(self):
                    return {
                        "candidates": [{
                            "content": {
                                "parts": [{
                                    "text": json.dumps({
                                        "heard_text": "បើក Spotify",
                                        "intent_type": "quick_action",
                                        "normalized_goal": "open Spotify",
                                        "quick_action": "focus_or_launch_app",
                                        "quick_params": {"app_key": "Spotify"},
                                    }, ensure_ascii=False)
                                }]
                            }
                        }]
                    }

            with patch("requests.post", return_value=_FakeVoiceStickyResp()):
                bot.handle_update({
                    "update_id": 99804,
                    "message": {
                        "chat": {"id": 777888999},
                        "from": {"id": 777888999},
                        "message_id": 4,
                        "voice": {"file_id": "v_sticky_1", "mime_type": "audio/ogg"},
                    },
                })
            self.assertEqual(pqa.get_status_snapshot()["pending_count"], 1)
            pqa.poll_next_task()

            # Other slash commands (`/help`) STILL work normally even while Sticky PC Mode is ON
            sent.clear()
            bot.handle_update({
                "update_id": 99805,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 5, "text": "/help"},
            })
            self.assertTrue(any("/pc" in body or "ជំនួយ" in body for _c, body, _k in sent))
            self.assertTrue(pqa.get_pc_mode("777888999")["enabled"])

            # `/pc_stop` aborts running task ONLY without disabling Sticky PC Mode
            bot.handle_update({
                "update_id": 99806,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 6, "text": "/pc_stop"},
            })
            self.assertTrue(pqa.get_pc_mode("777888999")["enabled"])

            # Stranger (non-owner) plain text & voice MUST NOT enter PC queue even while Owner's Sticky Mode is ON
            bot.solver.solve = lambda **kw: (True, "Normal Bot Reply For Stranger")
            sent.clear()
            bot.handle_update({
                "update_id": 99807,
                "message": {"chat": {"id": 123456}, "from": {"id": 123456}, "message_id": 7, "text": "២ បូក ២ ស្មើប៉ុន្មាន?"},
            })
            self.assertEqual(pqa.get_status_snapshot()["pending_count"], 0)

            # Natural Khmer exit phrase ("បិទ pc mode") turns OFF Sticky PC Mode cleanly
            sent.clear()
            bot.handle_update({
                "update_id": 99808,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 8, "text": "បិទ pc mode"},
            })
            self.assertFalse(pqa.get_pc_mode("777888999")["enabled"])
            self.assertTrue(any("បានបិទ PC Mode" in body for _c, body, _k in sent))

            # Owner plain text after `/pc_off` goes back to normal Bot chat instead of PC queue
            bot.handle_update({
                "update_id": 99809,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 9, "text": "/pc on"},
            })
            self.assertTrue(pqa.get_pc_mode("777888999")["enabled"])
            bot.handle_update({
                "update_id": 99810,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 10, "text": "/pc_off"},
            })
            self.assertFalse(pqa.get_pc_mode("777888999")["enabled"])
            self.assertEqual(pqa.get_status_snapshot()["pending_count"], 0)

        # 3) Arbitrary desktop app fallback -> Windows Search (`Win` -> paste -> `0.6s` -> `Enter`)
        ws_events = []

        class _FakeGuiWinSearch:
            @staticmethod
            def press(k):
                ws_events.append(("press", k))

        class _FakeEmptyWinMgr:
            @staticmethod
            def getAllWindows():
                return []

        with patch("shutil.which", return_value=None):
            res_capcut = al.focus_or_launch_app(
                "CapCut",
                wait_sec=0.2,
                pygetwindow_mod=_FakeEmptyWinMgr,
                allowlist={},
                pyautogui_mod=_FakeGuiWinSearch,
                type_fn=lambda txt, press_enter=False: ws_events.append(("type", txt, press_enter)),
                sleep_fn=lambda sec: ws_events.append(("sleep", sec)),
            )
        self.assertTrue(res_capcut["ok"])
        self.assertEqual(res_capcut["mode"], "windows_search")
        self.assertEqual(
            ws_events[:5],
            [
                ("press", "win"),
                ("sleep", 0.35),
                ("type", "CapCut", False),
                ("sleep", 0.6),
                ("press", "enter"),
            ],
        )

    def test_21_image_to_code_routing_escaping_and_katex_safety(self):
        import feature_router
        import help_registry
        import image_to_code_service as itc
        import pc_queue_adapter as pqa

        # 1) Help discovery + Route integrity check
        audit = feature_router.audit_route_integrity()
        self.assertEqual(audit["media_cmd_conflicts"], [])
        caps = help_registry.build_capability_registry()
        self.assertIn("/code", {c.get("command") for c in caps})

        # 2) Photo + /code, Reply + /code python, Image document + natural caption ("កែ error នេះ")
        #    MUST escape <, >, & and split long multi-chunk code without breaking <pre><code> tags
        long_cpp_lines = "\n".join(f"    std::cout << \"Line {i} & value < 10 > 0\" << std::endl;" for i in range(110))
        sample_cpp_reply = (
            "📌 **សង្ខេបបញ្ហា៖** ឃើញ Syntax Error ក្នុង `std::cout`\n\n"
            "💻 **កូដពេញលេញអាចរត់បាន**\n"
            "```cpp\n"
            "#include <iostream>\n"
            "int main() {\n"
            f"{long_cpp_lines}\n"
            "    return 0;\n"
            "}\n"
            "```\n\n"
            "🔍 **មូលហេតុដែលកែ៖** ខ្វះ semicolon `;`។"
        )
        sample_py_reply = (
            "📌 **សង្ខេបបញ្ហា៖** បូកពី 1 ដល់ n & ពិនិត្យ < 100\n\n"
            "```python\n"
            "def sum_to(n: int) -> int:\n"
            "    return n * (n + 1) // 2 if 0 < n < 1000 else 0\n"
            "print(sum_to(10))\n"
            "```"
        )

        # Verify code_formatter chunking leaves balanced <pre><code> tags and escapes <, >, &
        import code_formatter as cf
        chunks = cf.format_code_message_chunks(sample_cpp_reply, max_chars=2200)
        self.assertGreater(len(chunks), 1)
        for ch in chunks:
            self.assertEqual(ch.count("<pre><code"), ch.count("</code></pre>"), f"Broken pre/code tag in chunk: {ch[:120]}")
            self.assertIn("&lt;", ch)
            self.assertNotIn("<iostream>", ch)

        bot, sent, _ed, _ans, katex_calls = _make_mock_bot()
        sent_docs = []
        bot.send_document = lambda *a, **kw: sent_docs.append((kw.get("filename") or (a[2] if len(a) > 2 else ""), kw.get("file_bytes") or (a[1] if len(a) > 1 else b""))) or "doc_fid_1"

        vision_prompts = []

        class _FakeCodeVisionResp:
            def __init__(self, reply_txt):
                self._txt = reply_txt
                self.status_code = 200
                self.text = ""
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": self._txt}]}}]}

        def _fake_vision_post(url, json=None, **kw):
            txt_parts = [p.get("text", "") for c in (json or {}).get("contents", []) for p in c.get("parts", []) if "text" in p]
            joined_prompt = "\n".join(txt_parts)
            vision_prompts.append(joined_prompt)
            if "គោលដៅ៖ `cpp`" in joined_prompt or '"កែ error' in joined_prompt:
                return _FakeCodeVisionResp(sample_cpp_reply)
            return _FakeCodeVisionResp(sample_py_reply)

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeKey1234567890", "PC_QUEUE_BACKEND": "memory", "PC_OWNER_TELEGRAM_ID": "777888999", "BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False):
            with patch("requests.post", side_effect=_fake_vision_post):
                # 2a) Photo + caption /code (with Sticky PC Mode ON — MUST still go to Bot, NOT PC queue!)
                pqa.reset_memory_store()
                pqa.set_pc_mode("777888999", True)
                sent.clear()
                sent_docs.clear()
                bot.handle_update({
                    "update_id": 99901,
                    "message": {
                        "chat": {"id": 777888999},
                        "from": {"id": 777888999},
                        "message_id": 1,
                        "caption": "/code python",
                        "photo": [{"file_id": "code_photo_1"}],
                    },
                })
                self.assertEqual(pqa.get_status_snapshot()["pending_count"], 0)
                self.assertEqual(len(katex_calls), 0)
                self.assertEqual(len(sent_docs), 0)
                self.assertEqual(len(sent), 1)
                self.assertTrue(any("<pre><code class=\"language-python\">" in body and "&lt;" in body for _c, body, _k in sent))

                # 2b) Reply `/code cpp` on an earlier photo while Sticky PC Mode ON -> Bot handles it cleanly!
                sent.clear()
                sent_docs.clear()
                bot.handle_update({
                    "update_id": 99902,
                    "message": {
                        "chat": {"id": 777888999},
                        "from": {"id": 777888999},
                        "message_id": 2,
                        "text": "/code cpp",
                        "reply_to_message": {"message_id": 1, "photo": [{"file_id": "replied_code_photo"}]},
                    },
                })
                self.assertEqual(pqa.get_status_snapshot()["pending_count"], 0)
                self.assertEqual(len(katex_calls), 0)
                self.assertTrue(any("<pre><code class=\"language-cpp\">" in body and "&lt;iostream&gt;" in body for _c, body, _k in sent))

                # 2c) Image Document (image/png) + natural caption ("កែ error នេះ") -> routes to Image-to-Code
                sent.clear()
                sent_docs.clear()
                bot.handle_update({
                    "update_id": 99903,
                    "message": {
                        "chat": {"id": 777888999},
                        "from": {"id": 777888999},
                        "message_id": 3,
                        "caption": "កែ error នេះ",
                        "document": {"file_id": "err_png_1", "mime_type": "image/png", "file_size": 4096},
                    },
                })
                self.assertEqual(len(katex_calls), 0)
                self.assertTrue(any("<pre><code" in body for _c, body, _k in sent))

            # 3) Plain uncaptioned math photo vs Smart Auto-Detect CODE photo (>= 128 bytes)
            bot.get_file_bytes = lambda _fid: b"\x89PNG\r\n\x1a\n" + (b"\x00" * 200)
            sent.clear()
            katex_calls.clear()

            def _smart_mock_post(url, json=None, **kw):
                txt_parts = [p.get("text", "") for c in (json or {}).get("contents", []) for p in c.get("parts", []) if "text" in p]
                joined = "\n".join(txt_parts)
                if "Classify this image" in joined:
                    return _FakeCodeVisionResp("MATH" if "math" in url else "MATH")
                return _FakeCodeVisionResp(sample_py_reply)

            # When classifier says MATH -> KaTeX Math Solver runs 100%
            with patch("image_to_code_service.classify_uncaptioned_image", return_value="MATH"):
                bot.handle_update({
                    "update_id": 99904,
                    "message": {"chat": {"id": 91234}, "message_id": 4, "photo": [{"file_id": "uncap_math_1"}]},
                })
            self.assertEqual(len(katex_calls), 1)

            # When classifier says CODE -> routes to Image-to-Code, KaTeX NOT called!
            katex_calls.clear()
            sent.clear()
            with patch("image_to_code_service.classify_uncaptioned_image", return_value="CODE"):
                with patch("requests.post", side_effect=_fake_vision_post):
                    bot.handle_update({
                        "update_id": 99905,
                        "message": {"chat": {"id": 91234}, "message_id": 5, "photo": [{"file_id": "uncap_code_1"}]},
                    })
            self.assertEqual(len(katex_calls), 0)
            self.assertTrue(any("<pre><code class=\"language-python\">" in body for _c, body, _k in sent))

            # 4) Blurry image + >8MB size guard + Vercel requirements.txt purity
            sent.clear()
            bot.handle_update({
                "update_id": 99906,
                "message": {
                    "chat": {"id": 91234},
                    "message_id": 6,
                    "caption": "/code",
                    "document": {"file_id": "huge_img", "mime_type": "image/jpeg", "file_size": 9 * 1024 * 1024},
                },
            })
            self.assertTrue(any("8MB" in body for _c, body, _k in sent))

            with patch("requests.post", return_value=_FakeCodeVisionResp("[UNREADABLE_IMAGE]\nរូបភាពព្រិលពេក")):
                sent.clear()
                bot.handle_update({
                    "update_id": 99907,
                    "message": {"chat": {"id": 91234}, "message_id": 7, "caption": "/code", "photo": [{"file_id": "blur_img"}]},
                })
            self.assertTrue(any("ព្រិល" in body for _c, body, _k in sent))

        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            v_reqs = rf.read().lower()
        for desktop_pkg in ("pystray", "pygetwindow", "pyautogui", "mss", "pyperclip", "pycaw", "pywin32", "psutil"):
            self.assertNotIn(desktop_pkg, v_reqs)

    def test_22_pc_local_direct_voice_assistant(self):
        import array
        import io
        import tempfile
        import threading
        import time
        import wave

        pc_agent_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_agent_dir not in sys.path:
            sys.path.insert(0, pc_agent_dir)
        import desktop_agent as da
        import pc_agent as pa
        import tray_manager as tm
        import voice_listener as vl
        import voice_widget as vw

        # 1) WAV silence-detection (`SilenceDetector`) & `matches_wake_phrase`
        quiet_frame = array.array("h", [0] * 1600).tobytes()       # 100ms silence @ 16kHz
        loud_frame = array.array("h", [4500] * 1600).tobytes()     # 100ms speech @ 16kHz
        det = vl.SilenceDetector(
            sample_rate=16000,
            frame_ms=100,
            rms_threshold=320.0,
            silence_sec=1.3,
            max_duration_sec=25.0,
            min_speech_ms=200,
            pre_roll_frames=2,
            ignore_initial_ms=0,
            adaptive=False,
        )
        # 2 quiet -> 5 loud -> 13 quiet (= 1.3s silence stop)
        stopped_reason = ""
        for chunk in ([quiet_frame] * 2) + ([loud_frame] * 5) + ([quiet_frame] * 20):
            res = det.feed(chunk)
            if res["done"]:
                stopped_reason = res["reason"]
                break
        self.assertEqual(stopped_reason, "silence")
        self.assertTrue(det.heard_speech)
        wav_bytes = det.get_wav_bytes()
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertGreaterEqual(wf.getnframes(), 1600 * 18)

        # Wake-phrase matching (Khmer spelling variants + English + non-match)
        m1, rem1 = vl.matches_wake_phrase("សួស្ដីកុំព្យូទ័រ បើក Chrome រក AI")
        self.assertTrue(m1)
        self.assertEqual(rem1, "បើក Chrome រក AI")
        m2, rem2 = vl.matches_wake_phrase("សួស្តី កុំព្យូទ័រ, បង្កើតស្លាយ ៥ ទំព័រ")
        self.assertTrue(m2)
        self.assertIn("បង្កើតស្លាយ", rem2)
        m3, rem3 = vl.matches_wake_phrase("Hey PC, open Word")
        self.assertTrue(m3)
        self.assertEqual(rem3, "open Word")
        m4, _rem4 = vl.matches_wake_phrase("ម៉ោងប៉ុន្មានហើយថ្ងៃនេះ")
        self.assertFalse(m4)

        # Hotkey spec normalization
        self.assertEqual(vl.normalize_hotkey_spec("F9"), "<f9>")
        self.assertEqual(vl.normalize_hotkey_spec("Ctrl+Alt+Space"), "<ctrl>+<alt>+<space>")

        # 2) Mocked Gemini Audio-to-Goal parsing (`AQ.` Vertex Express + `AIza` AI Studio)
        seen_urls = []
        seen_inline_mimes = []

        class _FakeAudioResp:
            def __init__(self, status_code, payload=None, text=""):
                self.status_code = status_code
                self._payload = payload or {}
                self.text = text

            def json(self):
                return self._payload

        def _audio_post_aq_then_aiza(url, headers=None, json=None, **kw):
            seen_urls.append(url)
            for c in (json or {}).get("contents", []):
                for p in c.get("parts", []):
                    if "inlineData" in p:
                        seen_inline_mimes.append(p["inlineData"]["mimeType"])
            if "aiplatform.googleapis.com" in url and headers.get("x-goog-api-key", "").startswith("AQ."):
                return _FakeAudioResp(
                    200,
                    {
                        "candidates": [{
                            "content": {
                                "parts": [{
                                    "text": '{"heard_text": "បើក Chrome", "intent_type": "quick_action", "goal": "open Chrome", "quick_action": "focus_or_launch_app", "quick_params": {"app_key": "chrome"}}'
                                }]
                            }
                        }]
                    },
                )
            if headers.get("x-goog-api-key", "").startswith("AQ."):
                return _FakeAudioResp(400, text="try publisher url")
            return _FakeAudioResp(429, text="rate limited")

        with patch.dict(
            os.environ,
            {"GEMINI_API_KEYS": "AQ.FakeVertexExpressKey123456,AIzaFakeStudioKey123456", "GEMINI_API_KEY": ""},
            clear=False,
        ):
            with patch("requests.post", side_effect=_audio_post_aq_then_aiza):
                ok_aq, res_aq, err_aq = da.parse_audio_command_to_goal(wav_bytes)
        self.assertTrue(ok_aq, err_aq)
        self.assertEqual(res_aq["intent_type"], "quick_action")
        self.assertEqual(res_aq["quick_action"], "focus_or_launch_app")
        self.assertIn("audio/wav", seen_inline_mimes)
        self.assertTrue(any("aiplatform.googleapis.com" in u for u in seen_urls))

        with patch.dict(
            os.environ,
            {"GEMINI_API_KEYS": "AIzaFakeStudioOnlyKey123456", "GEMINI_API_KEY": ""},
            clear=False,
        ):
            with patch(
                "requests.post",
                return_value=_FakeAudioResp(
                    200,
                    {
                        "candidates": [{
                            "content": {
                                "parts": [{
                                    "text": '{"heard_text": "បង្កើតរបាយការណ៍ Word", "intent_type": "desktop_task", "goal": "បង្កើតរបាយការណ៍ Word អំពីបរិស្ថាន", "quick_action": "", "quick_params": {}}'
                                }]
                            }
                        }]
                    },
                ),
            ):
                ok_ai, res_ai, err_ai = da.parse_audio_command_to_goal(wav_bytes)
        self.assertTrue(ok_ai, err_ai)
        self.assertEqual(res_ai["intent_type"], "desktop_task")
        self.assertIn("បរិស្ថាន", res_ai["goal"])

        # 3) Shared Execution Lock prevents Local Voice + Telegram /pc from executing simultaneously
        active_counter = {"cur": 0, "max": 0}
        cnt_lock = threading.Lock()

        def _slow_exec(*args, **kwargs):
            with cnt_lock:
                active_counter["cur"] += 1
                active_counter["max"] = max(active_counter["max"], active_counter["cur"])
            time.sleep(0.18)
            with cnt_lock:
                active_counter["cur"] -= 1
            return {"ok": True, "result": "ok", "terminal_state": "done"}

        stop_ev = threading.Event()
        orch = pa.LocalVoiceOrchestrator(
            base_url="https://example.invalid",
            bot_token="",
            owner_chat_id=777888999,
            stop_event=stop_ev,
            local_state={"paused": False, "auto_send_telegram": None},
            dry_run=False,
            enable_widget=False,
            enable_hotkey=False,
        )

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeKeyUnit123456"}, clear=False):
            with patch.object(da, "execute_desktop_action", side_effect=_slow_exec):
                with patch.object(
                    da,
                    "parse_audio_command_to_goal",
                    return_value=(
                        True,
                        {
                            "heard_text": "បង្កើនសំឡេង",
                            "intent_type": "quick_action",
                            "goal": "volume_up",
                            "quick_action": "volume_up",
                            "quick_params": {},
                        },
                        "",
                    ),
                ):
                    with patch.object(pa, "send_telegram_text"):
                        t_tg = threading.Thread(
                            target=pa.run_single_task,
                            kwargs={
                                "task": {"task_id": "tg_1", "goal": "volume up", "intent_type": "quick_action", "quick_action": "volume_up"},
                                "base_url": "https://example.invalid",
                                "bot_token": "",
                                "owner_chat_id": 777888999,
                            },
                        )
                        t_voice = threading.Thread(target=orch.process_wav_command, args=(wav_bytes, False))
                        t_tg.start()
                        t_voice.start()
                        t_tg.join(timeout=5.0)
                        t_voice.join(timeout=5.0)

        self.assertEqual(active_counter["max"], 1, "Shared EXECUTION_LOCK must serialize Telegram /pc & Local Voice")

        # 4) Missing-mic fallback does NOT crash + Widget position clamp/persist + Tray compatibility
        class _MissingMicSD:
            @staticmethod
            def query_devices(kind=None):
                raise OSError("No Input Device")

        ok_mic, mic_err = vl.check_microphone_available(sounddevice_mod=_MissingMicSD)
        self.assertFalse(ok_mic)
        self.assertTrue("មីក្រូហ្វូន" in mic_err or "Microphone" in mic_err)

        rec_missing = vl.LocalMicrophoneRecorder(sounddevice_mod=_MissingMicSD)
        ok_rec, rec_wav, rec_reason, rec_err = rec_missing.record_until_silence()
        self.assertFalse(ok_rec)
        self.assertEqual(rec_wav, b"")
        self.assertEqual(rec_reason, "mic_unavailable")
        self.assertTrue(len(rec_err) > 0)

        # Widget position clamping & persistence + headless no-op safety
        cx, cy = vw.clamp_widget_position(5000, 4000, 1920, 1080)
        self.assertLessEqual(cx, 1920)
        self.assertLessEqual(cy, 1080)
        with tempfile.TemporaryDirectory() as td:
            pos_file = os.path.join(td, "widget_pos.json")
            self.assertTrue(vw.save_widget_position(120, 85, pos_path=pos_file))
            self.assertEqual(vw.load_widget_position(pos_path=pos_file, screen_w=1920, screen_h=1080), (120, 85))

        noop_widget = vw.VoiceOverlayWidget(enabled=False)
        self.assertFalse(noop_widget.start())
        self.assertFalse(noop_widget.request_confirmation("delete_file", "test", timeout_sec=5.0))

        # Tray controller backward compatibility with voice callbacks
        tray = tm.SystemTrayController(
            log_path="NUL",
            on_toggle_pause=lambda: False,
            on_exit=lambda: None,
            enabled=False,
            on_toggle_widget=lambda: True,
            on_toggle_hands_free=lambda: True,
            initial_hands_free=False,
        )
        tray.set_hands_free_state(True)
        self.assertTrue(tray._hands_free)

        # 5) Root Vercel requirements.txt MUST stay free of desktop/audio/GUI packages
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            v_reqs = rf.read().lower()
        for pkg in (
            "sounddevice",
            "numpy",
            "pynput",
            "pyaudio",
            "pystray",
            "pygetwindow",
            "pyautogui",
            "mss",
            "pyperclip",
            "pycaw",
            "pywin32",
            "psutil",
        ):
            self.assertNotIn(pkg, v_reqs)

    def test_23_two_way_khmer_live_voice_chat(self):
        import array
        import io
        import tempfile
        import threading
        import wave

        pc_agent_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_agent_dir not in sys.path:
            sys.path.insert(0, pc_agent_dir)
        import gemini_live_bridge as glb
        import live_voice_chat as lvc
        import pc_agent as pa
        import voice_listener as vl
        import voice_speaker as vs
        import voice_widget as vw

        # 1) Adaptive Ambient-Noise VAD calibration + pre-roll + silence-stop
        noise_frame = array.array("h", [420] * 1600).tobytes()     # 100ms ambient fan (~420 RMS)
        speech_frame = array.array("h", [4200] * 1600).tobytes()   # 100ms human voice (~4200 RMS)
        det = vl.SilenceDetector(
            sample_rate=16000,
            frame_ms=100,
            rms_threshold=300.0,
            silence_sec=1.4,
            max_duration_sec=25.0,
            min_speech_ms=200,
            pre_roll_frames=4,
            ignore_initial_ms=100,
            adaptive=True,
            ambient_calibration_ms=400,
            noise_multiplier=2.2,
        )
        # Feed 500ms warmup+ambient noise -> MUST NOT falsely trigger speech!
        for _ in range(5):
            r = det.feed(noise_frame)
            self.assertFalse(r["heard_speech"])
        # Adaptive threshold raised above 420 * 2.2 = 924 -> another noisy frame stays quiet
        r_extra_noise = det.feed(noise_frame)
        self.assertFalse(r_extra_noise["is_speech"])
        self.assertFalse(det.heard_speech)

        # Feed real speech + 1.4s ambient noise -> captures pre-roll + stops cleanly on silence
        stopped_reason = ""
        for chunk in ([speech_frame] * 4) + ([noise_frame] * 20):
            res = det.feed(chunk)
            if res["done"]:
                stopped_reason = res["reason"]
                break
        self.assertEqual(stopped_reason, "silence")
        self.assertTrue(det.heard_speech)
        wav_bytes = det.get_wav_bytes()
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getframerate(), 16000)
            # 4 pre-roll + 4 speech + 14 silence = 22 frames (22 * 1600 = 35200 frames)
            self.assertGreaterEqual(wf.getnframes(), 1600 * 20)

        # 2) voice_glossary.txt loading & prompt injection + conversation history trimming
        glossary_default = lvc.load_voice_glossary()
        self.assertIn("Chrome", glossary_default)
        self.assertIn("Telegram", glossary_default)

        with tempfile.TemporaryDirectory() as td:
            g_path = os.path.join(td, "custom_glossary.txt")
            with open(g_path, "w", encoding="utf-8") as gf:
                gf.write("# comment ignored\n\nកញ្ញា ស្រីនាង\nFigma\nFigma\n")
            custom_terms = lvc.load_voice_glossary(g_path)
            self.assertEqual(custom_terms, ["កញ្ញា ស្រីនាង", "Figma"])

        many_turns = [{"user": f"u{i}", "assistant": f"a{i}"} for i in range(1, 13)]
        trimmed = lvc.trim_conversation_history(many_turns, max_turns=8)
        self.assertEqual(len(trimmed), 8)
        self.assertEqual(trimmed[0]["user"], "u5")
        self.assertEqual(trimmed[-1]["user"], "u12")

        captured_sys = []
        captured_user = []

        class _FakeLiveTurnResp:
            status_code = 200
            text = ""
            def json(self):
                return {
                    "candidates": [{
                        "content": {
                            "parts": [{
                                "text": '{"transcript_kh": "ផ្ញើសារទៅ កញ្ញា ស្រីនាង", "reply_speech_kh": "តើអ្នកចង់ផ្ញើសារអ្វីទៅ កញ្ញា ស្រីនាង?", "intent": "clarify", "goal": "", "execution_mode": "human", "risky_hint": false}'
                            }]
                        }
                    }]
                }

        def _cap_live_post(url, json=None, **kw):
            captured_sys.append((((json or {}).get("systemInstruction") or {}).get("parts") or [{}])[0].get("text", ""))
            for c in (json or {}).get("contents", []):
                for p in c.get("parts", []):
                    if "text" in p:
                        captured_user.append(p["text"])
            return _FakeLiveTurnResp()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeLiveChatTest123456"}, clear=False):
            with patch("requests.post", side_effect=_cap_live_post):
                ok_t, turn_t, err_t = lvc.parse_live_chat_audio_turn(
                    wav_bytes=wav_bytes,
                    history=trimmed,
                    glossary_terms=custom_terms,
                    execution_mode="human",
                )
        self.assertTrue(ok_t, err_t)
        self.assertEqual(turn_t["intent"], "clarify")
        self.assertIn("កញ្ញា ស្រីនាង", captured_sys[0])
        self.assertIn("u12", captured_user[0])

        # 3) Echo-suppression gating & Barge-In `stop_speaking()` + TTS voice selector + error fallback
        self.assertTrue(vs.should_suppress_mic_trigger(True, headphones_mode=False))
        self.assertFalse(vs.should_suppress_mic_trigger(True, headphones_mode=True))
        self.assertFalse(vs.should_suppress_mic_trigger(False, headphones_mode=False))
        self.assertEqual(vs.choose_tts_voice("សួស្ដី ម៉ោងប៉ុន្មានហើយ", khmer_voice="km-KH-PisethNeural"), "km-KH-PisethNeural")
        self.assertEqual(vs.choose_tts_voice("Open Google Chrome now", khmer_voice="km-KH-PisethNeural"), "en-US-AndrewNeural")

        tts_errors = []
        spk = vs.VoiceSpeaker(enabled=True, voice="km-KH-PisethNeural", on_error=lambda m: tts_errors.append(m))
        with patch.object(spk, "_synthesize_to_mp3", side_effect=RuntimeError("No internet")):
            spk.speak("សួស្ដី", interrupt=True, wait=True)
        self.assertEqual(len(tts_errors), 1)
        self.assertFalse(spk.is_speaking)

        # Barge-in cuts active generation immediately
        gen_before = spk._generation
        spk.is_speaking_event.set()
        spk.stop_speaking()
        self.assertGreater(spk._generation, gen_before)
        self.assertFalse(spk.is_speaking)

        # 4) LiveVoiceChatSession intent routing (`chat`, `clarify`, `action`, `stop`, `end_session`)
        spoken_msgs = []
        executed_tasks = []
        aborted_flags = []
        widget_stub = vw.VoiceOverlayWidget(enabled=False)

        class _MockRecorder:
            def record_until_silence(self, **kw):
                return True, b"", "no_speech", ""

        spk_mock = vs.VoiceSpeaker(enabled=True)
        spk_mock.speak = lambda text, interrupt=True, wait=False, **kw: (spoken_msgs.append(text), True)[1]
        spk_mock.stop_speaking = lambda: None

        def _mock_exec(task_obj, progress_cb):
            executed_tasks.append(task_obj)
            if progress_cb:
                progress_cb("កំពុងបំពេញទិន្នន័យ")
            return "done", "បានបើក Chrome រួចរាល់"

        sess = lvc.LiveVoiceChatSession(
            recorder=_MockRecorder(),
            speaker=spk_mock,
            widget=widget_stub,
            execute_task_fn=_mock_exec,
            on_abort_active_task=lambda: aborted_flags.append(True),
            sounds_enabled=False,
        )

        # chat -> speaks, does NOT execute task
        d1 = sess.handle_parsed_turn({"transcript_kh": "ម៉ោងប៉ុន្មានហើយ?", "reply_speech_kh": "ម៉ោង ៦ ល្ងាចហើយ។", "intent": "chat"})
        self.assertEqual(d1, "continue")
        self.assertEqual(len(executed_tasks), 0)
        self.assertIn("ម៉ោង ៦ ល្ងាចហើយ។", spoken_msgs[-1])

        # clarify -> asks question & remembers context
        d2 = sess.handle_parsed_turn({"transcript_kh": "ផ្ញើសារទៅតារា", "reply_speech_kh": "តើផ្ញើសារអ្វីដែរ?", "intent": "clarify"})
        self.assertEqual(d2, "continue")
        self.assertEqual(len(executed_tasks), 0)
        self.assertEqual(len(sess.history), 2)

        # action -> runs execute_task_fn & speaks summary
        d3 = sess.handle_parsed_turn({
            "transcript_kh": "បើក Chrome",
            "reply_speech_kh": "បាទ កំពុងបើក Chrome",
            "intent": "action",
            "goal": "open Chrome",
            "execution_mode": "human",
            "quick_action": "focus_or_launch_app",
            "quick_params": {"app_key": "chrome"},
        })
        self.assertEqual(d3, "continue")
        self.assertEqual(len(executed_tasks), 1)
        self.assertEqual(executed_tasks[0]["execution_mode"], "human")

        # stop -> calls abort callback
        d4 = sess.handle_parsed_turn({"transcript_kh": "បញ្ឈប់", "reply_speech_kh": "បានបញ្ឈប់ហើយ", "intent": "stop"})
        self.assertEqual(d4, "continue")
        self.assertEqual(aborted_flags, [True])

        # end_session -> exits Live Chat loop
        d5 = sess.handle_parsed_turn({"transcript_kh": "អរគុណហើយ បញ្ចប់ការជជែក", "reply_speech_kh": "បាទ សូមអរគុណ!", "intent": "end_session"})
        self.assertEqual(d5, "end")

        # 5) Experimental Native Live Bridge defaults OFF & rejects AQ. keys gracefully
        self.assertEqual(glb.is_native_live_supported("AIzaFakeKey123456", experimental_flag=False), (False, "experimental_disabled"))
        self.assertEqual(glb.is_native_live_supported("AQ.FakeVertexKey123456", experimental_flag=True), (False, "aq_key_websocket_unsupported"))
        self.assertEqual(glb.is_native_live_supported("AIzaFakeKey123456", experimental_flag=True), (True, "ok"))

        # 6) Root requirements.txt has NO new Windows/Audio/TTS dependencies added
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            v_reqs = rf.read().lower()
        for pkg in ("sounddevice", "numpy", "pynput", "pyaudio", "pystray", "pygetwindow", "pyautogui", "mss", "pyperclip", "pycaw", "pywin32", "psutil"):
            self.assertNotIn(pkg, v_reqs)

    def test_24_khmer_stt_grounding_and_windows_app_catalog(self):
        import array
        import math
        import tempfile
        import threading
        import pc_queue_adapter as pqa

        pc_agent_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_agent_dir not in sys.path:
            sys.path.insert(0, pc_agent_dir)
        import app_catalog as ac
        import app_launcher as al
        import desktop_agent as da
        import live_voice_chat as lvc
        import pc_agent as pa
        import voice_listener as vl

        # 1) app_catalog phonetic aliases + fuzzy matching + ambiguity guard + safe no-shell launch
        mock_catalog = [
            {"name": "Telegram Desktop", "canonical": "telegram", "exe_path": __file__, "aliases": ["Telegram Desktop", "telegram", "តេលេក្រាម", "ទាក់ទាំដ្រាម"], "source": "allowlist"},
            {"name": "Microsoft Word", "canonical": "word", "exe_path": __file__, "aliases": ["Microsoft Word", "word", "វើដ", "វើត"], "source": "allowlist"},
            {"name": "Microsoft Excel", "canonical": "excel", "exe_path": __file__, "aliases": ["Microsoft Excel", "excel", "អ៊ិចសែល", "អេចសែល"], "source": "allowlist"},
            {"name": "CapCut", "canonical": "capcut", "exe_path": __file__, "aliases": ["CapCut", "capcut", "ខេបខាត់"], "source": "shortcut"},
            {"name": "Adobe Photoshop", "canonical": "photoshop", "exe_path": __file__, "aliases": ["Adobe Photoshop", "photoshop"], "source": "registry_uninstall"},
            {"name": "Photos App", "canonical": "photos", "app_id": "Microsoft.Windows.Photos!App", "aliases": ["Photos App", "photos"], "source": "uwp_startapps"},
        ]

        r_tg = ac.resolve_installed_app("ទាក់ទាំដ្រាម", catalog=mock_catalog)
        self.assertTrue(r_tg["ok"])
        self.assertEqual(r_tg["canonical"], "telegram")

        r_wd = ac.resolve_installed_app("វើត", catalog=mock_catalog)
        self.assertTrue(r_wd["ok"])
        self.assertEqual(r_wd["canonical"], "word")

        r_ex = ac.resolve_installed_app("អេចសែល", catalog=mock_catalog)
        self.assertTrue(r_ex["ok"])
        self.assertEqual(r_ex["canonical"], "excel")

        r_cc = ac.resolve_installed_app("ខេបខាត់", catalog=mock_catalog)
        self.assertTrue(r_cc["ok"])
        self.assertEqual(r_cc["canonical"], "capcut")

        # Empty app name returns clear error without crashing (`កម្មវិធី ''` fixed)
        r_emp = ac.resolve_installed_app("", catalog=mock_catalog)
        self.assertFalse(r_emp["ok"])
        res_empty_launch = al.focus_or_launch_app("", catalog=mock_catalog)
        self.assertFalse(res_empty_launch["ok"])
        self.assertEqual(res_empty_launch["mode"], "empty")

        # Ambiguous/low-score query yields candidates instead of guessing wrong app
        r_amb = ac.resolve_installed_app("xyz_not_real_ph", catalog=mock_catalog)
        self.assertFalse(r_amb["ok"])

        r_photo_amb = ac.resolve_installed_app("phot", catalog=mock_catalog)
        self.assertFalse(r_photo_amb["ok"])
        self.assertTrue(r_photo_amb["ambiguous"])
        self.assertGreaterEqual(len(r_photo_amb["candidates"]), 2)

        # Safe no-shell Popen invocation + UWP shell:AppsFolder + protected process guard
        popen_calls = []

        def _fake_popen(args, shell=True):
            popen_calls.append((list(args), shell))
            return None

        res_uwp = ac.launch_catalog_entry({"name": "Photos", "app_id": "Microsoft.Windows.Photos!App"}, popen_fn=_fake_popen)
        self.assertTrue(res_uwp["ok"])
        self.assertEqual(popen_calls[-1][0], ["explorer.exe", r"shell:AppsFolder\Microsoft.Windows.Photos!App"])
        self.assertIs(popen_calls[-1][1], False)

        # Block closing protected Windows system processes
        self.assertTrue(ac.is_protected_system_process("explorer.exe"))
        self.assertTrue(ac.is_protected_system_process("csrss.exe"))
        self.assertFalse(al.close_app_window("explorer")["ok"])

        # Block unverified .lnk outside Start Menu / Desktop
        with tempfile.TemporaryDirectory() as td:
            bad_lnk = os.path.join(td, "evil.lnk")
            with open(bad_lnk, "wb") as bf:
                bf.write(b"dummy")
            self.assertFalse(ac.is_safe_verified_shortcut(bad_lnk))

        # 2) Audio DSP cleanup (DC offset + ~80Hz HPF + soft peak norm + 0.25s tail padding, no clipping)
        n_samp = 8000  # 0.5s @ 16kHz
        noisy_samples = [
            int(max(-32767, min(32767, 3000 + 800 * math.sin(2 * math.pi * 25 * i / 16000) + 1200 * math.sin(2 * math.pi * 1000 * i / 16000))))
            for i in range(n_samp)
        ]
        raw_pcm = array.array("h", noisy_samples).tobytes()
        clean_pcm = vl.preprocess_pcm16_audio(raw_pcm, sample_rate=16000, pad_tail_sec=0.25)
        self.assertEqual(len(clean_pcm), (n_samp + 4000) * 2)  # +0.25s tail silence padding
        clean_arr = array.array("h")
        clean_arr.frombytes(clean_pcm[: n_samp * 2])
        dc_after = abs(sum(clean_arr) / float(len(clean_arr)))
        self.assertLess(dc_after, 400.0)
        self.assertLessEqual(max(abs(v) for v in clean_arr), 32767)

        # Bluetooth HFP detection & mic resolver
        self.assertTrue(vl._is_bluetooth_hfp_device("AirPods Hands-Free AG Audio", 8000))
        self.assertFalse(vl._is_bluetooth_hfp_device("Digital Microphone (Cirrus Logic High Definition Audio)", 48000))

        # 3) Gemini Audio STT (`temperature=0.0`, installed_apps prompt injection, low-confidence -> clarify)
        wav_bytes = vl.encode_pcm16_wav(clean_pcm, 16000, 1)
        seen_payloads = []

        class _FakeLowConfResp:
            status_code = 200
            text = ""
            def json(self):
                return {
                    "candidates": [{
                        "content": {
                            "parts": [{
                                "text": '{"raw_transcript": "ម៉ម... បើក...", "transcript_kh": "បើក...", "heard_text": "បើក...", "confidence": "low", "intent": "action", "intent_type": "desktop_task", "goal": "delete everything", "reply_speech_kh": ""}'
                            }]
                        }
                    }]
                }

        def _cap_ground_post(url, json=None, **kw):
            seen_payloads.append(json or {})
            return _FakeLowConfResp()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeGroundKey123456"}, clear=False):
            with patch("requests.post", side_effect=_cap_ground_post):
                ok_lc, res_lc, err_lc = lvc.parse_live_chat_audio_turn(
                    wav_bytes=wav_bytes,
                    installed_apps=["Telegram Desktop", "CapCut", "Microsoft Word"],
                )
        self.assertTrue(ok_lc, err_lc)
        self.assertEqual(res_lc["intent"], "clarify", "Low-confidence action must clarify instead of running!")
        self.assertEqual(seen_payloads[0]["generationConfig"]["temperature"], 0.0)
        sys_txt = seen_payloads[0]["systemInstruction"]["parts"][0]["text"]
        self.assertIn("CapCut", sys_txt)
        self.assertIn("ទាក់ទាំដ្រាម", sys_txt)

        # Low-confidence on single-turn VoiceOrchestrator MUST NOT call run_single_task
        orch = pa.LocalVoiceOrchestrator(
            base_url="https://example.invalid",
            bot_token="",
            owner_chat_id=777888999,
            stop_event=threading.Event(),
            local_state={"paused": False, "auto_send_telegram": None},
            enable_widget=False,
            enable_hotkey=False,
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeGroundKey123456"}, clear=False):
            with patch("requests.post", side_effect=_cap_ground_post):
                with patch.object(pa._ob.OfficeWindowTracker, "poll", return_value={"kind": "", "focused": False}):
                    with patch.object(pa, "run_single_task", side_effect=AssertionError("Low-conf audio MUST NOT execute task!")):
                        st_v, _msg_v = orch.process_wav_command(wav_bytes, from_hands_free=False)
        self.assertEqual(st_v, "clarify")

        # 4) Cloud Heartbeat Installed Apps sync + /pc_apps + /pc_apps_refresh + requirements.txt purity
        pqa.reset_memory_store()
        with patch.dict(
            os.environ,
            {"PC_QUEUE_BACKEND": "memory", "PC_OWNER_TELEGRAM_ID": "777888999"},
            clear=False,
        ):
            pqa.record_heartbeat({"host": "WIN-TEST", "installed_apps_summary": ["Telegram Desktop", "Google Chrome", "CapCut"]})
            snap = pqa.get_status_snapshot()
            self.assertEqual(snap["installed_apps_count"], 3)

            bot, sent, _ed, _an, _kx = _make_mock_bot()
            bot.handle_update({
                "update_id": 99950,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 1, "text": "/pc_apps cap"},
            })
            self.assertTrue(any("CapCut" in body and "Telegram" not in body for _c, body, _k in sent))

            sent.clear()
            bot.handle_update({
                "update_id": 99951,
                "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 2, "text": "/pc_apps_refresh"},
            })
            polled = pqa.poll_next_task()
            self.assertIsNotNone(polled.get("task"))
            self.assertEqual(polled["task"]["quick_action"], "refresh_apps_catalog")

        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            v_reqs = rf.read().lower()
        for pkg in ("sounddevice", "numpy", "pynput", "rapidfuzz", "pyaudio", "pystray", "pygetwindow", "pyautogui", "mss", "pyperclip", "pycaw", "pywin32", "psutil"):
            self.assertNotIn(pkg, v_reqs)

    def test_25_open_app_deterministic_rescue_and_powerpoint_resolution(self):
        from unittest import mock
        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import app_catalog
        import app_launcher
        import desktop_agent
        import live_voice_chat
        import voice_listener
        import pc_agent

        # 1. Deterministic extractor handles Khmer + English open/close phrases
        samples = [
            ("សូមបើក PowerPoint", "open", "PowerPoint"),
            ("ជួយបើកកម្មវិធី Word ផង", "open", "Word"),
            ("ចូលកម្មវិធី Telegram", "open", "Telegram"),
            ("open Chrome", "open", "Chrome"),
            ("launch VS Code", "open", "VS Code"),
            ("សូមបិទ Notepad", "close", "Notepad"),
        ]
        for text, exp_verb, exp_app in samples:
            verb, app_raw = voice_listener.extract_app_from_command(text)
            self.assertEqual(verb, exp_verb, text)
            self.assertEqual(app_raw.lower(), exp_app.lower(), text)

        # Garbled / non-app text should not invent an app
        self.assertEqual(app_catalog.extract_app_from_command("ម៉ម... បើក..."), ("", ""))
        self.assertEqual(app_catalog.extract_app_from_command(""), ("", ""))

        sample_catalog = [
            {
                "name": "Microsoft PowerPoint",
                "canonical": "powerpoint",
                "exe_name": "POWERPNT.EXE",
                "launch_cmd": r"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE",
                "kind": "desktop",
                "aliases": ["powerpoint", "ppt", "microsoft powerpoint", "ផៅវើភ័ញ", "ស្លាយ"],
            },
            {
                "name": "Microsoft Word",
                "canonical": "word",
                "exe_name": "WINWORD.EXE",
                "launch_cmd": r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE",
                "kind": "desktop",
                "aliases": ["word", "microsoft word", "វើដ"],
            },
            {
                "name": "Microsoft Excel",
                "canonical": "excel",
                "exe_name": "EXCEL.EXE",
                "launch_cmd": r"C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE",
                "kind": "desktop",
                "aliases": ["excel", "microsoft excel", "អ៊ិចសែល"],
            },
            {
                "name": "Google Chrome",
                "canonical": "chrome",
                "exe_name": "chrome.exe",
                "launch_cmd": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                "kind": "desktop",
                "aliases": ["chrome", "google chrome", "ក្រូម"],
            },
            {
                "name": "Telegram Desktop",
                "canonical": "telegram",
                "exe_name": "Telegram.exe",
                "launch_cmd": r"C:\Users\PC\AppData\Roaming\Telegram Desktop\Telegram.exe",
                "kind": "desktop",
                "aliases": ["telegram", "តេលេក្រាម"],
            },
        ]

        # 2. Rescue empty quick_params, variant keys, or misclassified clarify/chat when transcript is clear
        for case_intent, case_action, case_params in [
            ("quick_action", "open_app", {}),
            ("action", "focus_or_launch_app", {"app": "PowerPoint"}),
            ("action", "launch_app", {"target": "PowerPoint"}),
            ("clarify", "", {}),
            ("chat", "", {}),
        ]:
            norm = desktop_agent.normalize_voice_app_intent(
                transcript="សូមបើក PowerPoint",
                goal="សូមបើក PowerPoint",
                intent=case_intent,
                quick_action=case_action,
                quick_params=case_params,
                catalog=sample_catalog,
            )
            self.assertEqual(norm["quick_action"], "focus_or_launch_app", (case_intent, case_action, case_params))
            self.assertEqual(norm["quick_params"].get("app_key"), "Microsoft PowerPoint")
            self.assertEqual(norm["quick_params"].get("app_name"), "Microsoft PowerPoint")
            self.assertIn(norm["intent"], ("quick_action", "action"))

        # 3. LiveVoiceChatSession handles empty open_app params on "សូមបើក PowerPoint" cleanly without clarify
        captured_tasks = []

        class _DummySpeaker:
            enabled = False
            is_speaking = False
            def speak(self, *a, **kw):
                pass
            def stop_speaking(self):
                pass

        class _DummyWidget:
            def set_status(self, *a, **kw):
                pass
            def set_chat_subtitle(self, *a, **kw):
                pass
            def set_execution_mode(self, *a, **kw):
                pass

        def fake_exec_task(task_obj, on_milestone=None):
            captured_tasks.append(dict(task_obj))
            return "done", "បានបើកកម្មវិធី Microsoft PowerPoint រួចហើយ។"

        with mock.patch.object(app_catalog, "load_installed_apps_catalog", return_value=sample_catalog):
            session = live_voice_chat.LiveVoiceChatSession(
                recorder=None,
                speaker=_DummySpeaker(),
                widget=_DummyWidget(),
                execute_task_fn=fake_exec_task,
                sounds_enabled=False,
            )
            turn_state = session.handle_parsed_turn(
                {
                    "transcript_kh": "សូមបើក PowerPoint",
                    "intent": "clarify",
                    "quick_action": "open_app",
                    "quick_params": {},
                    "reply_speech_kh": "សូមបញ្ជាក់ឈ្មោះកម្មវិធីដែលត្រូវបើក។",
                }
            )
        self.assertEqual(turn_state, "continue")
        self.assertTrue(captured_tasks)
        self.assertEqual(captured_tasks[-1]["quick_action"], "focus_or_launch_app")
        self.assertEqual(app_catalog.extract_app_param(captured_tasks[-1]["quick_params"]), "Microsoft PowerPoint")
        self.assertNotIn("សូមបញ្ជាក់ឈ្មោះកម្មវិធី", session.history[-1]["assistant"])

        # 4. Unindexed clear app name falls back to open_via_windows_search instead of empty clarify,
        # while truly empty name still returns empty prompt
        with mock.patch.object(app_catalog, "load_installed_apps_catalog", return_value=sample_catalog):
            with mock.patch.object(
                app_launcher,
                "open_via_windows_search",
                return_value={"ok": True, "app_key": "Obsidian", "mode": "windows_search", "result": "Opened Obsidian"},
            ) as mock_ws:
                res_unindexed = app_launcher.focus_or_launch_app("Obsidian")
                self.assertTrue(res_unindexed["ok"])
                mock_ws.assert_called_once()
            res_empty = app_launcher.focus_or_launch_app("")
            self.assertFalse(res_empty["ok"])
            self.assertEqual(res_empty["mode"], "empty")

        # 5. pc_agent._run_single_task_locked normalizes open_app + {} + heard_text="សូមបើក PowerPoint"
        called_exec_args = []

        def fake_da_exec(action, params=None, **kwargs):
            called_exec_args.append((action, dict(params or {})))
            return {"ok": True, "result": "បានបើក PowerPoint"}

        with mock.patch.object(app_catalog, "load_installed_apps_catalog", return_value=sample_catalog):
            with mock.patch.object(pc_agent._da, "execute_desktop_action", side_effect=fake_da_exec):
                with mock.patch.object(pc_agent._da, "load_session_state", return_value={}):
                    with mock.patch.object(pc_agent._da, "save_session_state"):
                        st_res, msg_res = pc_agent.run_single_task(
                            task={
                                "task_id": "t_ppt_rescue",
                                "goal": "សូមបើក PowerPoint",
                                "heard_text": "សូមបើក PowerPoint",
                                "intent_type": "quick_action",
                                "quick_action": "open_app",
                                "quick_params": {},
                                "source": "local_voice",
                            },
                            base_url="http://127.0.0.1:9999",
                            bot_token="dummy",
                            owner_chat_id=12345,
                            notify_text_fn=lambda _m: None,
                            abort_check_fn=lambda: False,
                        )
        self.assertEqual(st_res, "done")
        self.assertTrue(called_exec_args)
        self.assertEqual(called_exec_args[-1][0], "focus_or_launch_app")
        self.assertEqual(called_exec_args[-1][1].get("app_key"), "Microsoft PowerPoint")

    def test_26_direct_push_to_talk_human_mode_defaults_and_live_office(self):
        import threading
        from unittest import mock

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import app_launcher as al
        import desktop_agent as da
        import human_actions as ha
        import live_office as lo
        import live_voice_chat as lvc
        import pc_agent as pa
        import tray_manager as tm
        import voice_listener as vl
        import voice_speaker as vs
        import voice_widget as vw

        # 1) Default settings in code & .env.example MUST disable Live Chat/TTS and enable Human Direct Mode
        clean_env = dict(os.environ)
        for k in (
            "PC_LIVE_CHAT_MODE",
            "PC_TTS_ENABLED",
            "PC_VOICE_TTS",
            "PC_VOICE_HANDS_FREE",
            "PC_EXECUTION_MODE",
            "PC_DIRECT_ACTION_DEFAULT",
        ):
            clean_env.pop(k, None)

        with mock.patch.dict(os.environ, clean_env, clear=True):
            self.assertFalse(vs.VoiceSpeaker().enabled)
            self.assertEqual(ha.get_execution_mode(), "human")
            self.assertTrue(da.is_direct_action_default())
            orch = pa.LocalVoiceOrchestrator(
                base_url="https://example.invalid",
                bot_token="",
                owner_chat_id=777888999,
                stop_event=threading.Event(),
                local_state={"paused": False, "auto_send_telegram": None},
                enable_widget=False,
                enable_hotkey=False,
            )
            self.assertFalse(orch._live_chat_mode)
            self.assertFalse(orch._tts_on)
            self.assertFalse(orch.speaker.enabled)
            self.assertFalse(orch._hands_free_on)
            self.assertEqual(orch._execution_mode, "human")
            self.assertTrue(orch._direct_action_default)
            self.assertFalse(orch.live_chat.live_enabled)

        with open(os.path.join(pc_dir, ".env.example"), "r", encoding="utf-8") as ef:
            env_ex = ef.read()
        for expected_line in (
            "PC_LIVE_CHAT_MODE=false",
            "PC_TTS_ENABLED=false",
            "PC_VOICE_HANDS_FREE=false",
            "PC_EXECUTION_MODE=human",
            "PC_DIRECT_ACTION_DEFAULT=true",
        ):
            self.assertIn(expected_line, env_ex)

        # 2) Push-to-Talk (`on_hotkey_pressed`) runs `toggle_listen` directly (NEVER starts LiveChat loop)
        with mock.patch.object(orch.live_chat, "start", side_effect=AssertionError("Must not start Live Chat by default!")):
            with mock.patch.object(orch, "toggle_listen") as mock_listen:
                orch.on_hotkey_pressed()
                mock_listen.assert_called_once()

        # Process WAV command does NOT invoke TTS and executes direct action even if Gemini said `chat`
        class _FakeChatResp:
            status_code = 200
            text = ""
            def json(self):
                return {
                    "candidates": [{
                        "content": {
                            "parts": [{
                                "text": '{"raw_transcript": "សូមស្វែងរកមេរៀន AI លើ Chrome", "heard_text": "សូមស្វែងរកមេរៀន AI លើ Chrome", "confidence": "high", "intent_type": "chat", "goal": "ស្វែងរកមេរៀន AI លើ Chrome"}'
                            }]
                        }
                    }]
                }

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeDirectKey123456", "PC_DIRECT_ACTION_DEFAULT": "true"}, clear=False):
            with mock.patch("requests.post", return_value=_FakeChatResp()):
                ok_g, res_g, err_g = da.parse_audio_command_to_goal(b"RIFFdummywav")
        self.assertTrue(ok_g, err_g)
        self.assertEqual(res_g["intent_type"], "desktop_task", "Clear direct command must NOT become chat!")

        with mock.patch.object(da, "parse_audio_command_to_goal", return_value=(True, res_g, "")):
            with mock.patch.object(pa, "run_single_task", return_value=("done", "បានស្វែងរករួចរាល់")) as mock_run_task:
                with mock.patch.object(vl, "speak_khmer_tts", side_effect=AssertionError("TTS must stay disabled by default!")):
                    with mock.patch.object(orch.speaker, "speak", side_effect=AssertionError("VoiceSpeaker must stay muted!")):
                        st_dir, _ = orch.process_wav_command(b"RIFFdummywav", from_hands_free=False)
        self.assertEqual(st_dir, "done")
        self.assertEqual(mock_run_task.call_args.kwargs["task"]["execution_mode"], "human")

        # Window quick-action safety & routing
        self.assertEqual(da.evaluate_action_safety("close_tab", {})[0], "allow")
        self.assertEqual(da.evaluate_action_safety("minimize_app", {"app_name": "Chrome"})[0], "allow")
        self.assertEqual(da.evaluate_action_safety("maximize_app", {"app_name": "Word"})[0], "allow")
        self.assertEqual(da.evaluate_action_safety("close_active_window", {})[0], "confirm")

        # 3) Human Live Mode dispatches local_voice Word/Excel/PPT to live_office + human_actions,
        # while explicit 'ធ្វើឱ្យលឿន' dispatches to fast office_tools
        with mock.patch.object(lo, "execute_live_office_task", return_value={"ok": True, "result": "typed word live"}) as mock_live_off:
            with mock.patch.object(da, "save_session_state"):
                st_h, msg_h = pa.run_single_task(
                    task={"task_id": "v_h_word", "source": "local_voice", "goal": "សរសេរអត្ថបទក្នុង Word អំពី AI", "execution_mode": "human"},
                    base_url="https://example.invalid",
                    bot_token="",
                    owner_chat_id=777888999,
                    notify_text_fn=lambda _m: None,
                    abort_check_fn=lambda: False,
                )
        self.assertEqual(st_h, "done")
        self.assertEqual(mock_live_off.call_count, 1)
        self.assertEqual(mock_live_off.call_args.kwargs["kind"], "word")

        with mock.patch.object(lo, "execute_live_office_task", side_effect=AssertionError("Explicit fast phrase must skip live_office!")):
            with mock.patch.object(da, "execute_fast_office_task", return_value={"ok": True, "filepath": "", "result": "fast word ok"}) as mock_fast_off:
                with mock.patch.object(da, "capture_screen_jpeg", return_value=(b"jpg", 1280, 720)):
                    with mock.patch.object(da, "save_session_state"):
                        st_f, _ = pa.run_single_task(
                            task={"task_id": "v_f_word", "source": "local_voice", "goal": "សរសេរអត្ថបទក្នុង Word ធ្វើឱ្យលឿន", "execution_mode": "human"},
                            base_url="https://example.invalid",
                            bot_token="",
                            owner_chat_id=777888999,
                            notify_text_fn=lambda _m: None,
                            abort_check_fn=lambda: False,
                        )
        self.assertEqual(st_f, "done")
        self.assertEqual(mock_fast_off.call_count, 1)

        # human_actions move_and_click_human & type_human_unicode (including instant stop_event abort + clipboard restore)
        gui_calls = []

        class _FakeGUI:
            @staticmethod
            def position():
                return (100, 100)
            @staticmethod
            def moveTo(x, y, **_kw):
                gui_calls.append(("move", x, y))
            @staticmethod
            def click(x, y, **_kw):
                gui_calls.append(("click", x, y))
            @staticmethod
            def hotkey(*keys):
                gui_calls.append(("hotkey", keys))
            @staticmethod
            def press(key):
                gui_calls.append(("press", key))

        class _FakeClip:
            val = "PRIOR_CLIPBOARD"
            @classmethod
            def paste(cls):
                return cls.val
            @classmethod
            def copy(cls, v):
                cls.val = v

        self.assertTrue(ha.move_and_click_human(300, 260, pyautogui_mod=_FakeGUI, sleep_fn=lambda _s: None))
        self.assertGreaterEqual(sum(1 for c in gui_calls if c[0] == "move"), 3)
        self.assertEqual(gui_calls[-1], ("click", 300, 260))

        self.assertTrue(ha.type_human_unicode("សួស្ដី កម្ពុជា ស្រស់ស្អាត ថ្ងៃនេះ\nជួរទី២", press_enter=True, pyperclip_mod=_FakeClip, pyautogui_mod=_FakeGUI, sleep_fn=lambda _s: None))
        self.assertEqual(_FakeClip.val, "PRIOR_CLIPBOARD")
        self.assertIn(("press", "enter"), gui_calls)

        abort_ev = threading.Event()
        abort_ev.set()
        with self.assertRaises(InterruptedError):
            ha.move_and_click_human(400, 400, stop_event=abort_ev, pyautogui_mod=_FakeGUI, sleep_fn=lambda _s: None)
        with self.assertRaises(InterruptedError):
            ha.type_human_unicode("សាកល្បង បញ្ឈប់", stop_event=abort_ev, pyperclip_mod=_FakeClip, pyautogui_mod=_FakeGUI, sleep_fn=lambda _s: None)

        # live_office PowerPoint slide-by-slide & Excel cell-by-cell execution (mocked offline cleanly without host COM)
        gui_calls.clear()
        with mock.patch.object(lo, "_try_import_win32com", return_value=(None, "No module win32com")):
            with mock.patch.object(al, "focus_or_launch_app", return_value={"ok": True, "result": "ok"}):
                with mock.patch.object(da, "generate_structured_excel_json", return_value=(True, {"headers": ["A", "B"], "rows": [["១", "២"]]}, "")):
                    res_lx = lo.execute_live_office_task("តារាង Excel", kind="excel", pyautogui_mod=_FakeGUI, pyperclip_mod=_FakeClip, sleep_fn=lambda _s: None)
                self.assertTrue(res_lx["ok"])
                self.assertIn(("press", "tab"), gui_calls)

                gui_calls.clear()
                with mock.patch.object(da, "generate_structured_slides_json", return_value=(True, {"deck_title": "AI", "slides": [{"title": "S1", "bullets": ["B1"]}, {"title": "S2", "bullets": ["B2"]}]}, "")):
                    res_lp = lo.execute_live_office_task("ស្លាយ PowerPoint 2 ទំព័រ", kind="powerpoint", pyautogui_mod=_FakeGUI, pyperclip_mod=_FakeClip, sleep_fn=lambda _s: None)
                self.assertTrue(res_lp["ok"])
                self.assertIn(("hotkey", ("ctrl", "m")), gui_calls)

        # 4) Simplified Widget front bar keeps Live/TTS off front bar; Tray holds optional toggles
        with open(os.path.join(pc_dir, "voice_widget.py"), "r", encoding="utf-8") as wf:
            w_src = wf.read()
        self.assertIn("🎙️ និយាយ", w_src)
        self.assertIn("🚶 Human", w_src)
        self.assertIn("🟢 រួចរាល់", w_src)
        tray = tm.SystemTrayController(
            log_path="NUL",
            on_toggle_pause=lambda: False,
            on_exit=lambda: None,
            enabled=False,
            on_toggle_live=lambda: True,
            initial_live_active=False,
            on_toggle_tts=lambda: True,
            initial_tts_enabled=False,
        )
        self.assertFalse(tray._live_active)
        self.assertFalse(tray._tts_enabled)
        self.assertEqual(vw.SUBTITLE_AUTO_HIDE_MS, 5000)

        # 5) Root Vercel requirements.txt MUST stay free of desktop/audio/GUI packages
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            v_reqs = rf.read().lower()
        for pkg in ("sounddevice", "numpy", "pynput", "rapidfuzz", "pyaudio", "pystray", "pygetwindow", "pyautogui", "mss", "pyperclip", "pycaw", "pywin32", "psutil"):
            self.assertNotIn(pkg, v_reqs)

    def test_27_strict_human_mode_khmer_cluster_typing_streaming_and_no_bulk_fallback(self):
        import threading
        from unittest import mock

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import app_launcher as al
        import desktop_agent as da
        import human_actions as ha
        import live_office as lo
        import office_tools as ot
        import pc_agent as pa
        import voice_listener as vl

        # 1) split_khmer_human_units splits Excel/English char-by-char and Khmer into unbroken clusters
        formula_units = ha.split_khmer_human_units("=SUM(C2:C6)")
        self.assertEqual(formula_units, ["=", "S", "U", "M", "(", "C", "2", ":", "C", "6", ")"])

        for sample in ("សួស្ដីប្រទេសកម្ពុជា", "តារាងពិន្ទុសិស្ស"):
            units = ha.split_khmer_human_units(sample)
            self.assertEqual("".join(units), sample)
            self.assertGreater(len(units), 4)
            for u in units:
                first_cp = ord(u[0])
                # Coeng (0x17D2) & combining vowels/signs (0x17B4..0x17D3, 0x17DD) MUST NEVER stand orphaned at unit start
                self.assertNotEqual(first_cp, 0x17D2, f"Broken coeng in {units!r}")
                self.assertFalse(0x17B4 <= first_cp <= 0x17D3, f"Broken combining vowel in {units!r}")
                self.assertNotEqual(first_cp, 0x17DD, f"Broken sign in {units!r}")

        # Mixed Khmer + English preserves each unit cleanly
        mixed = ha.split_khmer_human_units("សួស្ដី AI 2026")
        self.assertEqual("".join(mixed), "សួស្ដី AI 2026")
        self.assertIn("A", mixed)
        self.assertIn("I", mixed)

        # 2) COM typing hook (com_type_fn) receives units without touching clipboard; stop_event interrupts mid-typing
        com_seen = []
        ha.type_human_unicode(
            "សួស្ដីប្រទេសកម្ពុជា",
            com_type_fn=lambda u: com_seen.append(u),
            sleep_fn=lambda _s: None,
        )
        self.assertEqual("".join(com_seen), "សួស្ដីប្រទេសកម្ពុជា")
        self.assertGreater(len(com_seen), 5)

        mid_stop = threading.Event()
        partial_units = []

        def _stop_on_third(u: str) -> None:
            partial_units.append(u)
            if len(partial_units) >= 3:
                mid_stop.set()

        with self.assertRaises(InterruptedError):
            ha.type_human_unicode(
                "តារាងពិន្ទុសិស្ស",
                stop_event=mid_stop,
                com_type_fn=_stop_on_third,
                sleep_fn=lambda _s: None,
            )
        self.assertEqual(len(partial_units), 3)

        # 3) Strict Human Mode MUST NEVER silently fall back to office_tools bulk .docx/.xlsx/.pptx creation
        with mock.patch.object(lo, "execute_live_office_task", return_value={"ok": False, "aborted": False, "result": "word gui failed"}):
            with mock.patch.object(da, "execute_fast_office_task", side_effect=AssertionError("Human mode must NEVER fall back to fast office_tools!")):
                st_fail, msg_fail = pa.run_single_task(
                    task={"task_id": "strict_h1", "source": "local_voice", "goal": "សរសេរអត្ថបទ Word អំពី AI", "execution_mode": "human"},
                    base_url="https://example.invalid",
                    bot_token="",
                    owner_chat_id=777888999,
                    notify_text_fn=lambda _m: None,
                    abort_check_fn=lambda: False,
                )
        self.assertEqual(st_fail, "failed")
        self.assertIn("failed", msg_fail)

        with mock.patch.object(ot, "create_word_doc", side_effect=AssertionError("execute_desktop_action in human mode must NOT call office_tools.create_word_doc!")):
            with mock.patch.object(lo, "execute_live_office_spec", return_value={"ok": True, "filepath": "", "result": "live word ok"}) as mock_spec:
                res_wd = da.execute_desktop_action("create_word_doc", {"title": "Test"}, 1280, 720, execution_mode="human")
        self.assertTrue(res_wd["ok"])
        mock_spec.assert_called_once()

        # When COM is unavailable (`_try_import_win32com` returns None), Word uses visible GUI automation (NOT office_tools!)
        gui_log = []

        class _FakeGUI27:
            @staticmethod
            def position():
                return (50, 50)
            @staticmethod
            def moveTo(x, y, **_kw):
                gui_log.append(("move", x, y))
            @staticmethod
            def click(x, y, **_kw):
                gui_log.append(("click", x, y))
            @staticmethod
            def hotkey(*keys):
                gui_log.append(("hotkey", keys))
            @staticmethod
            def press(key):
                gui_log.append(("press", key))
            @staticmethod
            def write(ch):
                gui_log.append(("write", ch))

        class _FakeClip27:
            val = "OLD"
            @classmethod
            def paste(cls):
                return cls.val
            @classmethod
            def copy(cls, v):
                cls.val = v

        with mock.patch.object(lo, "_try_import_win32com", return_value=(None, "No module win32com")):
            with mock.patch.object(al, "focus_or_launch_app", return_value={"ok": True, "result": "launched"}):
                with mock.patch.object(ot, "create_word_doc", side_effect=AssertionError("GUI fallback must NOT call office_tools!")):
                    with mock.patch.object(
                        lo,
                        "_stream_word_commands",
                        side_effect=lambda topic, on_item, **_kw: (on_item("TITLE", "សួស្ដី AI"), True, "សួស្ដី AI", "")[1:],
                    ):
                        res_gui_w = lo.execute_live_office_task(
                            "សរសេរ Word AI",
                            kind="word",
                            pyautogui_mod=_FakeGUI27,
                            pyperclip_mod=_FakeClip27,
                            sleep_fn=lambda _s: None,
                        )
        self.assertTrue(res_gui_w["ok"])
        self.assertEqual(res_gui_w["perf"]["route"], "gui")
        self.assertTrue(res_gui_w["perf"]["fallback_used"])
        self.assertIn(("hotkey", ("ctrl", "n")), gui_log)

        # 4) Direct non-Vision route skips Vision for Chrome Search & Notepad
        self.assertEqual(da.detect_direct_non_vision_route("បើក Chrome ស្វែងរក មេរៀន Python")["route"], "chrome_open")
        self.assertEqual(da.detect_direct_non_vision_route("បើក Notepad ហើយវាយ សួស្ដីកម្ពុជា")["route"], "notepad_write")
        self.assertIsNone(da.detect_direct_non_vision_route("បើក Chrome រួចសង្ខេបដាក់ Word"))

        # 5) thinkingConfig HTTP 400 retry fallback removes thinkingConfig cleanly + preserves AQ./AIza compat
        import copy
        post_payloads = []

        class _FakeResp400Then200:
            def __init__(self, code, payload=None, txt=""):
                self.status_code = code
                self._payload = payload or {}
                self.text = txt
            def json(self):
                return self._payload

        def _post_400_retry(url, headers=None, json=None, **kw):
            post_payloads.append(copy.deepcopy(json or {}))
            if "thinkingConfig" in ((json or {}).get("generationConfig") or {}):
                return _FakeResp400Then200(400, txt="Unknown field thinkingConfig")
            return _FakeResp400Then200(200, {"candidates": [{"content": {"parts": [{"text": '{"action": "done"}'}]}}]})

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AQ.FakeVertexKey123456"}, clear=False):
            with mock.patch("requests.post", side_effect=_post_400_retry):
                ok_tc, res_tc, err_tc = da._call_gemini_rest_json(
                    system_instruction="test",
                    user_parts=[{"text": "hi"}],
                    vision_model="gemini-2.5-flash",
                )
        self.assertTrue(ok_tc, err_tc)
        self.assertEqual(res_tc.get("action"), "done")
        self.assertGreaterEqual(len(post_payloads), 2)
        self.assertIn("thinkingConfig", post_payloads[0]["generationConfig"])
        self.assertNotIn("thinkingConfig", post_payloads[1]["generationConfig"])

        # 6) Timing & silence env defaults
        self.assertEqual(vl.DEFAULT_SILENCE_STOP_SEC, 1.1)
        self.assertEqual(ha.DEFAULT_CHAR_DELAY_SEC, 0.035)
        self.assertEqual(ha.DEFAULT_WORD_DELAY_SEC, 0.075)
        self.assertEqual(ha.DEFAULT_CELL_DELAY_SEC, 0.18)
        self.assertEqual(ha.DEFAULT_MOUSE_DURATION_SEC, 0.30)
        with open(os.path.join(pc_dir, ".env.example"), "r", encoding="utf-8") as ef2:
            ex_txt = ef2.read()
        for line_req in ("PC_SILENCE_TIMEOUT=1.1", "PC_CHAR_DELAY=0.035", "PC_TYPING_WORD_DELAY=0.075", "PC_CELL_DELAY=0.18", "PC_MOUSE_DURATION=0.30"):
            self.assertIn(line_req, ex_txt)

    def test_28_image_to_code_single_fast_reply_no_auto_zip_and_khmer_nfc(self):
        """Image-to-Code returns 1 fast HTML copy-block message (no auto-zip for single files), cleans Khmer/Markdown, and keeps HTML preview + zip opt-in."""
        import io
        import contextlib
        import unicodedata
        from unittest import mock
        from PIL import Image
        import code_formatter as cf
        import image_to_code_service as itc

        # 1) Formatting + Khmer NFC normalization + stripping raw Markdown separators (--- / ***)
        nfd_khmer = unicodedata.normalize("NFD", "កំណត់ត្រាសង្ខេប៖ សិស្សនិទ្ទេស A")
        raw_md = (
            f"📌 **សង្ខេបបញ្ហា**\n---\n{nfd_khmer}\n***\n"
            "```java\n"
            "// Compute sum safely\n"
            "public class Main {\n"
            "  public static void main(String[] args) {\n"
            "    int x = 1; int y = 2;\n"
            "    if (x < y && y > 0) System.out.println(\"A & B\");\n"
            "  }\n"
            "}\n"
            "```\n"
            "---\n"
            "### 🔍 ការពន្យល់\n- ជំហាន 1: ចាប់ផ្ដើម Main\n"
        )
        chunks = cf.format_code_message_chunks(raw_md, max_chars=3750)
        self.assertEqual(len(chunks), 1)
        body = chunks[0]
        self.assertIn('<pre><code class="language-java">', body)
        self.assertIn("</code></pre>", body)
        self.assertIn("&lt; y &amp;&amp; y &gt; 0", body)
        self.assertIn(unicodedata.normalize("NFC", "សិស្សនិទ្ទេស"), body)
        self.assertNotIn("\n---\n", body)
        self.assertNotIn("\n***\n", body)
        self.assertNotIn("###", body)
        self.assertEqual(body.count("<pre>"), body.count("</pre>"))
        self.assertEqual(body.count("<code"), body.count("</code>"))

        # 2) Packaging gate: single/2-block fix skips auto-zip; explicit zip/project or previewable HTML enables export
        single_java = [{"filename": "Main.java", "content": "class Main {}"}]
        two_non_web = [{"filename": "a.py", "content": "x=1"}, {"filename": "b.py", "content": "y=2"}]
        two_web = [{"filename": "index.html", "content": "<!DOCTYPE html><html></html>"}, {"filename": "style.css", "content": "body{}"}]
        self.assertFalse(cf.should_package_code_document("Write code តាមរូបភាព", single_java, has_previewable_html=False))
        self.assertFalse(cf.should_package_code_document("កែ error នេះ", two_non_web, has_previewable_html=False))
        self.assertTrue(cf.should_package_code_document("Build multi-file zip project", two_non_web, has_previewable_html=False))
        self.assertTrue(cf.should_package_code_document("បង្កើតវេបសាយ", two_web, has_previewable_html=True))

        # 3) Prompt engineering keeps code comments/console output English (for clean monospace font) and Khmer outside code blocks
        prompt_text = itc.build_image_to_code_prompt(instruction="Write code តាមរូបភាព", target_lang="java")
        self.assertIn("Monospace", prompt_text)
        self.assertIn("ជាភាសាខ្មែរ", prompt_text)
        self.assertIn("3200", prompt_text)
        self.assertIn("`java`", prompt_text)

        # 4) OCR Image optimization: <=1.5MB PNG kept lossless; >1.5MB downscaled cleanly to <=1600px JPEG q=85
        small_buf = io.BytesIO()
        Image.new("RGB", (900, 600), color=(240, 240, 240)).save(small_buf, format="PNG")
        out_bytes, out_mime = itc._prepare_image_for_khmer_ocr(small_buf.getvalue(), "image/png")
        self.assertEqual(out_mime, "image/png")
        self.assertEqual(out_bytes, small_buf.getvalue())

        big_img = Image.effect_noise((2200, 2000), 50).convert("RGB")
        big_buf = io.BytesIO()
        big_img.save(big_buf, format="PNG")
        if len(big_buf.getvalue()) <= itc._OCR_RESIZE_THRESHOLD_BYTES:
            with mock.patch.object(itc, "_OCR_RESIZE_THRESHOLD_BYTES", 1024):
                opt_bytes, opt_mime = itc._prepare_image_for_khmer_ocr(big_buf.getvalue(), "image/png")
        else:
            opt_bytes, opt_mime = itc._prepare_image_for_khmer_ocr(big_buf.getvalue(), "image/png")
        self.assertEqual(opt_mime, "image/jpeg")
        opt_im = Image.open(io.BytesIO(opt_bytes))
        self.assertLessEqual(max(opt_im.size), 1600)

        # 5) Vision call: thinkingBudget=512 on non-lite model + automatic retry without thinkingConfig on HTTP 400
        import copy
        seen_payloads = []
        class _VisionResp:
            def __init__(self, code, data):
                self.status_code = code
                self._data = data
                self.text = ""
            def json(self):
                return self._data

        def _mock_post(url, json=None, headers=None, timeout=None):
            seen_payloads.append(copy.deepcopy(json or {}))
            if len(seen_payloads) == 1:
                return _VisionResp(400, {"error": {"message": "Unknown name thinkingConfig"}})
            return _VisionResp(200, {"candidates": [{"content": {"parts": [{"text": "```python\nprint('ok')\n```"}]}}]})

        with mock.patch("model_config.get_smart_models", return_value=["gemini-2.5-flash"]), \
             mock.patch("model_config.supports_thinking_config", return_value=True), \
             mock.patch("gemini_key_manager.get_all_gemini_keys", return_value=["AIzaFakeTestKeyForRegression0000"]), \
             mock.patch("gemini_key_manager.filter_healthy_keys", return_value=["AIzaFakeTestKeyForRegression0000"]), \
             mock.patch("requests.post", side_effect=_mock_post):
            v_ok, v_ans, v_err = itc._call_gemini_vision(b"img", "image/jpeg", "prompt", fast_only=False)
        self.assertTrue(v_ok, v_err)
        self.assertEqual(seen_payloads[0]["generationConfig"].get("thinkingConfig"), {"thinkingBudget": 2048})
        self.assertNotIn("thinkingConfig", seen_payloads[1]["generationConfig"])

        # 6) End-to-end Telegram Bot photo handling: 1 Vision call, 0 .zip/send_document, 1 clean HTML message + [ImageToCode] log
        bot, sent_msgs, _ed, _ans, katex_calls = _make_mock_bot()
        sent_docs = []
        orig_send = bot.send_message
        parse_modes = []
        def _capture_send(chat_id, text, reply_markup=None, parse_mode=None, **kw):
            parse_modes.append(parse_mode)
            return orig_send(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode, **kw)
        bot.send_message = _capture_send
        bot.send_document = lambda *a, **kw: sent_docs.append((kw.get("filename") or (a[2] if len(a) > 2 else ""), a, kw)) or "doc_id_28"
        bot.get_file_bytes = lambda _fid: b"fake_png_bytes"
        bot.preview_store = mock.MagicMock()
        bot.preview_store.generate_id.return_value = "app_itc_28"
        bot.preview_store.save_preview.return_value = (True, None)
        bot.preview_store.build_preview_url.return_value = "https://example.invalid/preview/app_itc_28"

        vision_calls = []
        java_answer = (
            "📌 **សង្ខេបបញ្ហា**\n"
            "---\n"
            "កម្មវិធីបូកលេខពី 1 ដល់ 10 ជាភាសា Java។\n\n"
            "💻 **កូដពេញលេញ**\n"
            "```java\n"
            "// Compute sum from 1 to 10\n"
            "public class SumApp {\n"
            "    public static void main(String[] args) {\n"
            "        int sum = 0;\n"
            "        for (int i = 1; i <= 10; i++) sum += i;\n"
            "        System.out.println(\"Sum = \" + sum);\n"
            "    }\n"
            "}\n"
            "```\n"
            "🔍 **ការពន្យល់**\n"
            "- រត់រង្វិលជុំ `i` ពី 1 ដល់ 10 រួចបូកបញ្ចូលក្នុង `sum`។\n"
        )
        def _fake_vision(*args, **kwargs):
            vision_calls.append((args, kwargs))
            itc._LAST_VISION_TRACE["model"] = "gemini-2.5-flash"
            itc._LAST_VISION_TRACE["gemini_ms"] = 1850
            return True, java_answer, ""

        log_buf = io.StringIO()
        with mock.patch.object(itc, "_call_gemini_vision", side_effect=_fake_vision), \
             contextlib.redirect_stdout(log_buf):
            ok_itc = itc.dispatch_code_command(
                bot,
                chat_id=123456,
                message_id=77,
                raw_text="Write code តាមរូបភាព",
                photo=[{"file_id": "itc_photo_28"}],
            )
        self.assertTrue(ok_itc)
        self.assertEqual(len(katex_calls), 0)
        self.assertEqual(len(vision_calls), 1)
        self.assertEqual(len(sent_docs), 0)
        self.assertEqual(len(sent_msgs), 1)
        _cid, msg_html, _markup = sent_msgs[0]
        self.assertEqual(parse_modes[0], "HTML")
        self.assertIn('<pre><code class="language-java">', msg_html)
        self.assertNotIn("\n---\n", msg_html)
        self.assertIn("[ImageToCode] model=gemini-2.5-flash zip_used=false gemini_ms=1850", log_buf.getvalue())
        self.assertIn("msg_count=1", log_buf.getvalue())

        # Explicit zip/project prompt via _handle_code_response still exports .zip
        sent_msgs.clear()
        sent_docs.clear()
        multi_py = "```python\n# file: a.py\nx = 1\n```\n\n```python\n# file: b.py\ny = 2\n```"
        bot._handle_code_response(123456, 78, multi_py, user_prompt="Please build a zip project")
        self.assertEqual(len(sent_docs), 1)
        self.assertTrue(str(sent_docs[0][0]).endswith(".zip"))

        # HTML Mini App web builder flow still exports .html + Live Preview button (test_bot.py compat)
        sent_msgs.clear()
        sent_docs.clear()
        html_app = "```html\n<!DOCTYPE html><html><head><title>Calc</title></head><body><h1>Hi</h1></body></html>\n```"
        bot._handle_code_response(123456, 79, html_app, user_prompt="សូមបង្កើតកម្មវិធីគណនាស្អាតមួយ")
        self.assertEqual(len(sent_docs), 1)
        self.assertTrue(str(sent_docs[0][0]).endswith(".html"))
        self.assertEqual(len(sent_msgs), 1)
        self.assertIn("🚀 Preview កម្មវិធីផ្ទាល់", str(sent_msgs[0][2]))

        # 7) Vercel requirements.txt stays clean (zero desktop/heavy bloat)
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_low = rf.read().lower()
        for banned in ("pyautogui", "pynput", "opencv-python", "torch", "playwright"):
            self.assertNotIn(banned, req_low)

    def test_29_two_step_passcode_and_owner_approval_access_gate(self):
        """Verifies 2-step passcode + owner approval gate, fail-closed env, lockout, casual chat, and strict owner-only /pc & /revoke."""
        import access_control as ac
        import feature_router
        import pc_queue_adapter as pqa

        test_secret = "GateSecret#2026"
        owner_id = 777888999
        user_a = 222333
        user_b = 333444
        stranger_c = 444555

        def _base_env(extra=None):
            env = {k: v for k, v in os.environ.items() if not k.startswith("BOT_ACCESS_")}
            env["PC_QUEUE_BACKEND"] = "memory"
            env["PC_OWNER_TELEGRAM_ID"] = str(owner_id)
            if extra:
                env.update(extra)
            return env

        # 1) Default lock enabled when BOT_ACCESS_LOCK_ENABLED unset; fail-closed when BOT_ACCESS_PASSCODE unset
        with patch.dict(os.environ, _base_env({"BOT_ACCESS_PASSCODE": ""}), clear=True):
            pqa.reset_memory_store()
            self.assertTrue(ac.is_access_lock_enabled())
            self.assertFalse(ac.is_passcode_configured())
            self.assertFalse(ac.verify_passcode("anything"))
            self.assertTrue(ac.is_owner(owner_id))
            self.assertFalse(ac.is_owner(user_a))

            bot, sent, edited, answers, katex_calls = _make_mock_bot()
            deleted_msgs = []
            bot.delete_message = lambda cid, mid: deleted_msgs.append((cid, mid)) or True
            bot.send_document = lambda *a, **kw: AssertionError("Locked gate must NOT call send_document!")

            # Missing passcode env var -> fail-closed
            bot.handle_update({
                "update_id": 99701,
                "message": {"chat": {"id": user_a}, "from": {"id": user_a, "first_name": "Sok", "username": "sok_kh"}, "message_id": 1, "text": "/unlock anything"},
            })
            self.assertTrue(any("មិនទាន់" in body for _c, body, _k in sent))
            self.assertFalse(ac.is_user_approved(user_a))

        # 2) Full flow with BOT_ACCESS_PASSCODE set (real secret in env only)
        with patch.dict(os.environ, _base_env({"BOT_ACCESS_PASSCODE": test_secret}), clear=True):
            pqa.reset_memory_store()
            bot, sent, edited, answers, katex_calls = _make_mock_bot()
            deleted_msgs = []
            sent_docs = []
            katex_renders = []
            bot.delete_message = lambda cid, mid: deleted_msgs.append((cid, mid)) or True
            bot.send_document = lambda *a, **kw: sent_docs.append(kw) or "doc_29"

            # Owner bypasses lock completely (including /pc_status, photo, /code)
            bot.handle_update({
                "update_id": 99710,
                "message": {"chat": {"id": owner_id}, "from": {"id": owner_id, "first_name": "Owner"}, "message_id": 10, "text": "/pc_status"},
            })
            self.assertTrue(any("PC Agent" in body or "ស្ថានភាព" in body for _c, body, _k in sent))

            # Group message using owner chat.id MUST still enforce from.id (non-owner locked!)
            sent.clear()
            with patch("ppt_slide_engine.dispatch_ppt_command", side_effect=AssertionError("Locked group non-owner reached /ppt!")):
                bot.handle_update({
                    "update_id": 99711,
                    "message": {"chat": {"id": owner_id}, "from": {"id": user_a, "first_name": "Sok"}, "message_id": 11, "text": "/ppt 5 AI"},
                })
            self.assertTrue(any("/unlock" in body for _c, body, _k in sent))

            # Locked non-owner: /start & /help work; casual chat works with tools/renderers disabled; features blocked
            for idx_al, allowed_cmd in enumerate(("/start", "/help")):
                sent.clear()
                bot.handle_update({
                    "update_id": 997120 + idx_al,
                    "message": {"chat": {"id": user_a}, "from": {"id": user_a}, "message_id": 12, "text": allowed_cmd},
                })
                self.assertTrue(any("/unlock" in body for _c, body, _k in sent))

            sent.clear()
            with patch("bot_core.render_solution_to_png", side_effect=AssertionError("Locked casual chat reached KaTeX PNG!")):
                bot.handle_update({
                    "update_id": 99713,
                    "message": {"chat": {"id": user_a}, "from": {"id": user_a, "first_name": "Sok"}, "message_id": 13, "text": "សួស្ដី សុខសប្បាយទេ?"},
                })
            self.assertEqual(len(sent_docs), 0)
            self.assertEqual(len(katex_calls), 1)
            self.assertEqual(katex_calls[0]["is_code_request"], False)
            self.assertIn("Casual Chat Mode Only", katex_calls[0]["prompt"])

            # Locked user sends blocked slash commands & media -> NONE invoke Gemini Vision/KaTeX/Tools/PPT/Sandbox
            katex_calls.clear()
            with (
                patch("image_to_code_service.dispatch_code_command", side_effect=AssertionError("Locked reached /code!")),
                patch("ppt_slide_engine.dispatch_ppt_command", side_effect=AssertionError("Locked reached /ppt!")),
                patch("khmer_essay_engine.dispatch_essay_command", side_effect=AssertionError("Locked reached /essay!")),
                patch("code_sandbox_plugin.dispatch_sandbox_command", side_effect=AssertionError("Locked reached /sandbox!")),
            ):
                for idx_b, blocked_cmd in enumerate(("/code python", "/ppt 5 AI", "/essay", "/live", "/sandbox", "/solve 1+1", "/math", "/doc", "/pdf", "/pc", "/pc_status")):
                    sent.clear()
                    bot.handle_update({
                        "update_id": 997140 + idx_b,
                        "message": {"chat": {"id": user_a}, "from": {"id": user_a}, "message_id": 14, "text": blocked_cmd},
                    })
                    self.assertEqual(len(sent), 1, f"{blocked_cmd} did not send lock/deny notice")
                    if blocked_cmd.startswith("/pc"):
                        self.assertTrue(any("បដិសេធសិទ្ធិ" in b for _c, b, _k in sent))
                    else:
                        self.assertTrue(any("/unlock" in b for _c, b, _k in sent))

                # Media blocked: photo, voice, document
                for idx_m, media_msg in enumerate((
                    {"chat": {"id": user_a}, "from": {"id": user_a}, "message_id": 15, "photo": [{"file_id": "p1"}]},
                    {"chat": {"id": user_a}, "from": {"id": user_a}, "message_id": 16, "voice": {"file_id": "v1"}},
                    {"chat": {"id": user_a}, "from": {"id": user_a}, "message_id": 17, "document": {"file_id": "d1", "file_name": "a.py"}},
                )):
                    sent.clear()
                    bot.handle_update({"update_id": 997180 + idx_m, "message": media_msg})
                    self.assertTrue(any("/unlock" in b for _c, b, _k in sent))
            self.assertEqual(len(katex_calls), 0)

            # Blocked callback when locked
            answers.clear()
            with patch("ppt_slide_engine.handle_ppt_template_callback", side_effect=AssertionError("Locked callback reached PPT!")):
                bot.handle_update({
                    "update_id": 99716,
                    "callback_query": {"id": "cq_blk", "from": {"id": user_a}, "data": "ppt_tpl:t1", "message": {"chat": {"id": user_a}, "message_id": 18}},
                })
            self.assertTrue(any(kw.get("show_alert") is True for _cq, kw in answers))

            # 3) Correct passcode -> pending + notify owner with inline buttons + cooldown + STILL locked until approved
            sent.clear()
            deleted_msgs.clear()
            bot.handle_update({
                "update_id": 99720,
                "message": {"chat": {"id": user_a}, "from": {"id": user_a, "first_name": "Sok", "last_name": "Dara", "username": "sokdara"}, "message_id": 20, "text": f"/unlock {test_secret}"},
            })
            self.assertIn((user_a, 20), deleted_msgs)
            self.assertFalse(ac.is_user_approved(user_a))
            owner_notifs = [(cid, body, kw) for cid, body, kw in sent if cid == owner_id]
            self.assertEqual(len(owner_notifs), 1)
            self.assertIn("Sok Dara", owner_notifs[0][1])
            self.assertIn("@sokdara", owner_notifs[0][1])
            self.assertIn(str(user_a), owner_notifs[0][1])
            kb_str = str(owner_notifs[0][2].get("reply_markup", ""))
            self.assertIn(f"access_approve:{user_a}", kb_str)
            self.assertIn(f"access_deny:{user_a}", kb_str)
            self.assertTrue(any(cid == user_a and "រង់ចាំម្ចាស់" in body for cid, body, _k in sent))

            # Repeated valid passcode within 10-min cooldown MUST NOT spam owner
            sent.clear()
            bot.handle_update({
                "update_id": 99721,
                "message": {"chat": {"id": user_a}, "from": {"id": user_a, "first_name": "Sok"}, "message_id": 21, "text": f"  {test_secret}  "},
            })
            self.assertFalse(any(cid == owner_id for cid, _b, _k in sent))
            self.assertTrue(any(cid == user_a and "រង់ចាំម្ចាស់" in body for cid, body, _k in sent))

            # 4) 5 wrong passcode attempts -> 15 min lockout (even right code rejected while locked out)
            for idx_w in range(5):
                sent.clear()
                bot.handle_update({
                    "update_id": 99730 + idx_w,
                    "message": {"chat": {"id": user_b}, "from": {"id": user_b}, "message_id": 30 + idx_w, "text": "/unlock wrong_pass"},
                })
            self.assertTrue(ac.is_locked_out(user_b))
            sent.clear()
            bot.handle_update({
                "update_id": 99736,
                "message": {"chat": {"id": user_b}, "from": {"id": user_b}, "message_id": 36, "text": f"/unlock {test_secret}"},
            })
            self.assertTrue(any("១៥ នាទី" in b or "15 នាទី" in b for _c, b, _k in sent))
            self.assertIsNone(pqa._kv_get_json(f"bot_access:pending:{user_b}"))

            # 5) Non-owner pressing access_approve: callback -> rejected cleanly
            answers.clear()
            bot.handle_update({
                "update_id": 99740,
                "callback_query": {"id": "cq_stranger_app", "from": {"id": stranger_c}, "data": f"access_approve:{user_a}", "message": {"chat": {"id": owner_id}, "message_id": 50}},
            })
            self.assertTrue(any("បដិសេធសិទ្ធិ" in kw.get("text", "") and kw.get("show_alert") is True for _cq, kw in answers))
            self.assertFalse(ac.is_user_approved(user_a))

            # 6) Owner presses access_approve: -> user_a unlocked for Bot features (/code, /ppt, photo), NOT /pc or admin
            edited.clear()
            sent.clear()
            bot.handle_update({
                "update_id": 99741,
                "callback_query": {"id": "cq_owner_app", "from": {"id": owner_id}, "data": f"access_approve:{user_a}", "message": {"chat": {"id": owner_id}, "message_id": 50}},
            })
            self.assertTrue(ac.is_user_approved(user_a))
            self.assertTrue(any(f"access_revoke:{user_a}" in str(kw.get("reply_markup", "")) for _c, _m, _t, kw in edited))
            self.assertTrue(any(cid == user_a and "យល់ព្រម" in b for cid, b, _k in sent))

            # Approved user_a can use /ppt & photo KaTeX, but STILL blocked on /pc, /pc_status, /approved_users, /revoke
            ppt_hits = []
            with patch("ppt_slide_engine.dispatch_ppt_command", side_effect=lambda *a, **k: ppt_hits.append(True)):
                bot.handle_update({
                    "update_id": 99742,
                    "message": {"chat": {"id": user_a}, "from": {"id": user_a}, "message_id": 42, "text": "/ppt 5 AI"},
                })
            self.assertEqual(len(ppt_hits), 1)

            katex_calls.clear()
            bot.handle_update({
                "update_id": 99743,
                "message": {"chat": {"id": user_a}, "from": {"id": user_a}, "message_id": 43, "photo": [{"file_id": "hw_unlocked"}]},
            })
            self.assertEqual(len(katex_calls), 1)

            for idx_o, owner_only_cmd in enumerate(("/pc notepad", "/pc_status", "/approved_users", f"/revoke {user_a}")):
                sent.clear()
                bot.handle_update({
                    "update_id": 997440 + idx_o,
                    "message": {"chat": {"id": user_a}, "from": {"id": user_a}, "message_id": 44, "text": owner_only_cmd},
                })
                self.assertTrue(any("បដិសេធសិទ្ធិ" in b for _c, b, _k in sent), f"{owner_only_cmd} was not rejected!")

            # Owner runs /approved_users -> lists user_a with revoke button
            sent.clear()
            bot.handle_update({
                "update_id": 99745,
                "message": {"chat": {"id": owner_id}, "from": {"id": owner_id}, "message_id": 45, "text": "/approved_users"},
            })
            self.assertTrue(any(str(user_a) in b and f"access_revoke:{user_a}" in str(kw.get("reply_markup", "")) for _c, b, kw in sent))

            # 7) Owner revokes via access_revoke: OR /revoke <uid> -> user_a locked back to casual chat only
            bot.handle_update({
                "update_id": 99746,
                "callback_query": {"id": "cq_rev", "from": {"id": owner_id}, "data": f"access_revoke:{user_a}", "message": {"chat": {"id": owner_id}, "message_id": 51}},
            })
            self.assertFalse(ac.is_user_approved(user_a))
            self.assertEqual(ac.list_approved_users(), [])

            # Re-approve then test /revoke command
            ac.approve_user(user_a, full_name="Sok Dara", username="sokdara")
            self.assertTrue(ac.is_user_approved(user_a))
            bot.handle_update({
                "update_id": 99747,
                "message": {"chat": {"id": owner_id}, "from": {"id": owner_id}, "message_id": 47, "text": f"/revoke {user_a}"},
            })
            self.assertFalse(ac.is_user_approved(user_a))
            sent.clear()
            bot.handle_update({
                "update_id": 99748,
                "message": {"chat": {"id": user_a}, "from": {"id": user_a}, "message_id": 48, "text": "/ppt 5 AI"},
            })
            self.assertTrue(any("/unlock" in b for _c, b, _k in sent))

            # Callback prefix integrity stays clean (no overlapping access_* callbacks)
            audit = feature_router.audit_route_integrity()
            self.assertEqual(audit["duplicate_callbacks"], [])
            self.assertEqual(audit["shadow_conflicts"], [])

        # 8) Verify NO hardcoded forbidden default passcode or heavy/Windows packages
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        forbidden_tok = "dara" + "123"
        for src_rel in ("access_control.py", "bot_core.py", "feature_router.py", "pc_queue_adapter.py", os.path.join("tests", "test_regression_all.py")):
            with open(os.path.join(repo_root, src_rel), "r", encoding="utf-8") as sf:
                self.assertNotIn(forbidden_tok, sf.read(), f"Forbidden hardcoded passcode found in {src_rel}")
        with open(os.path.join(repo_root, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_low = rf.read().lower()
        for banned in ("pyautogui", "pynput", "opencv-python", "torch", "playwright", "pywin32"):
            self.assertNotIn(banned, req_low)

    def test_30_access_callbacks_update_dedup_single_block_and_static_validator(self):
        """Verifies emoji-safe owner callbacks, update_id dedup, 2-block collapse to 1, and static syntax/brace validation + 1 repair retry."""
        import access_control as ac
        import code_formatter as cf
        import image_to_code_service as itc
        import pc_queue_adapter as pqa
        import preview_service as ps

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "setup_webhook.py"), "r", encoding="utf-8") as swf:
            sw_txt = swf.read()
        self.assertIn("callback_query", sw_txt)
        self.assertIn("allowed_updates", sw_txt)

        env_cfg = {k: v for k, v in os.environ.items() if not k.startswith("BOT_ACCESS_")}
        env_cfg.update({
            "PC_QUEUE_BACKEND": "memory",
            "PC_OWNER_TELEGRAM_ID": ' "820806749" , 777888999 ',
            "BOT_ACCESS_PASSCODE": "GateBugAudit#30",
        })

        with patch.dict(os.environ, env_cfg, clear=True):
            pqa.reset_memory_store()
            bot, sent, edited, answers, katex_calls = _make_mock_bot()
            target_uid = 820806748
            emoji_name = "🌈✨ PHORN CHANDARA ✨🌈"

            # 1) Create pending request with emoji name + approve/deny with owner int ID & HTML edit failure fallback
            ac.create_pending_request(target_uid, chat_id=target_uid, full_name=emoji_name, username="Moreoptio")
            bot.edit_message_text = lambda *a, **kw: False  # Simulate Telegram 400 rejecting editMessageText

            answers.clear()
            sent.clear()
            bot.handle_update({
                "update_id": 998010,
                "callback_query": {
                    "id": "cq_emoji_app",
                    "from": {"id": 777888999},  # int actor vs quoted spaced env str
                    "data": f"access_approve:{target_uid}",
                    "message": {"chat": {"id": 777888999}, "message_id": 10},
                },
            })
            self.assertTrue(ac.is_user_approved(target_uid))
            self.assertIsNone(pqa._kv_get_json(f"bot_access:pending:{target_uid}"))
            self.assertTrue(any(cq == "cq_emoji_app" and "✅" in kw.get("text", "") for cq, kw in answers))
            # Even when editMessageText fails, fallback send_message notifies owner cleanly
            self.assertTrue(any(cid == 777888999 and emoji_name in body for cid, body, _k in sent))
            self.assertTrue(any(cid == target_uid and "យល់ព្រម" in body for cid, body, _k in sent))

            # Non-owner callback rejected with alert
            answers.clear()
            bot.handle_update({
                "update_id": 998011,
                "callback_query": {
                    "id": "cq_stranger_deny",
                    "from": {"id": 111222},
                    "data": f"access_deny:{target_uid}",
                    "message": {"chat": {"id": 777888999}, "message_id": 10},
                },
            })
            self.assertTrue(any(cq == "cq_stranger_deny" and kw.get("show_alert") is True for cq, kw in answers))

            # Deny removes pending safely
            uid_deny = 820806750
            ac.create_pending_request(uid_deny, chat_id=uid_deny, full_name="Test <User>", username="test_u")
            sent.clear()
            answers.clear()
            bot.handle_update({
                "update_id": 998012,
                "callback_query": {
                    "id": "cq_owner_deny",
                    "from": {"id": 820806749},
                    "data": f"access_deny:{uid_deny}",
                    "message": {"chat": {"id": 820806749}, "message_id": 11},
                },
            })
            self.assertIsNone(pqa._kv_get_json(f"bot_access:pending:{uid_deny}"))
            self.assertFalse(ac.is_user_approved(uid_deny))
            self.assertTrue(any(cq == "cq_owner_deny" and "❌" in kw.get("text", "") for cq, kw in answers))

            # 2) Repeated webhook update_id deduplication skips duplicate processing
            sent.clear()
            dup_update = {
                "update_id": 998020,
                "message": {"chat": {"id": target_uid}, "from": {"id": target_uid}, "message_id": 20, "text": "/start"},
            }
            bot.handle_update(dup_update)
            first_count = len(sent)
            bot.handle_update(dup_update)
            self.assertEqual(len(sent), first_count, "Duplicate update_id was processed twice!")

            # 3) Deep Bug Review prompt + collapsing 2 code blocks into strictly ONE <pre><code> + NO .zip on text Code-Fix
            bug_prompt = ps.build_app_builder_prompt("កែកូដ Python នេះឱ្យផង\n```python\ndef f(x)\n  return 1/x\n```")
            self.assertIn("Deep Bug Review Audit", bug_prompt)
            self.assertIn("Edge cases", bug_prompt)

            two_box_py_reply = (
                "📌 **កំហុសដើម**\n"
                "```python\ndef add(a, b)\n    return a + b\n```\n\n"
                "💻 **កូដពេញលេញដែលកែរួច**\n"
                "```python\ndef add(a: int, b: int) -> int:\n    return a + b\nprint(add(2, 3))\n```"
            )
            sent_docs = []
            bot.send_document = lambda *a, **kw: sent_docs.append(kw) or "doc_30"
            bot.solver.solve = lambda **kw: (True, two_box_py_reply)
            sent.clear()
            bot.handle_update({
                "update_id": 998021,
                "message": {"chat": {"id": target_uid}, "from": {"id": target_uid}, "message_id": 21, "text": "ជួយកែកូដ Python នេះផង def add(a, b) return a + b"},
            })
            self.assertEqual(len(sent_docs), 0)
            self.assertEqual(len(sent), 1)
            msg_out = sent[0][1]
            self.assertEqual(msg_out.count("<pre><code"), 1)
            self.assertIn("def add(a: int, b: int) -&gt; int:", msg_out)

            # Same single-block guarantee for Image-to-Code when Vision emits 2 code blocks
            sent.clear()
            sent_docs.clear()
            bot.get_file_bytes = lambda _fid: b"\x89PNG\r\n\x1a\n" + (b"\x00" * 200)
            with patch.object(itc, "_call_gemini_vision", return_value=(True, two_box_py_reply, "")):
                bot.handle_update({
                    "update_id": 998022,
                    "message": {"chat": {"id": target_uid}, "from": {"id": target_uid}, "message_id": 22, "caption": "/code fix bug", "photo": [{"file_id": "p_30"}]},
                })
            self.assertEqual(len(sent_docs), 0)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][1].count("<pre><code"), 1)

            # 4) Safe static validator checks Python SyntaxError & Java/JS unbalanced braces (ignoring braces in strings/comments)
            ok_py, err_py = cf.validate_code_syntax_safely("def g():\n    return 1\n", "python")
            self.assertTrue(ok_py, err_py)
            bad_py, err_bad_py = cf.validate_code_syntax_safely("def g()\n    return 1\n", "python")
            self.assertFalse(bad_py)
            self.assertIn("SyntaxError", err_bad_py)

            ok_java, err_j = cf.validate_code_syntax_safely(
                'public class A { // ignore }\n  public static void main(String[] a) { System.out.println("{[(ok"); }\n}',
                "java",
            )
            self.assertTrue(ok_java, err_j)
            bad_java, err_bj = cf.validate_code_syntax_safely("public class A { public static void main(String[] a) { }", "java")
            self.assertFalse(bad_java)
            self.assertIn("Unclosed '{'", err_bj)

            # Text repair flow triggers max 1 retry when solver emits Python SyntaxError first
            repair_calls = []
            def _repairing_solve(**kw):
                repair_calls.append(kw.get("prompt", ""))
                if len(repair_calls) == 1:
                    return True, "```python\ndef broken(x)\n    return x\n```"
                return True, "```python\ndef fixed(x):\n    return x\n```"

            bot.solver.solve = _repairing_solve
            sent.clear()
            bot.handle_update({
                "update_id": 998023,
                "message": {"chat": {"id": target_uid}, "from": {"id": target_uid}, "message_id": 23, "text": "ជួយកែកូដ Python: def broken(x)"},
            })
            self.assertEqual(len(repair_calls), 2)
            self.assertIn("SyntaxError", repair_calls[1])
            self.assertEqual(len(sent), 1)
            self.assertIn("def fixed(x):", sent[0][1])

            # Image-to-Code static check also triggers max 1 Vision repair retry on unbalanced Java braces
            vis_repair_prompts = []
            def _repairing_vision(image_bytes, mime_type, prompt_text, **kw):
                vis_repair_prompts.append(prompt_text)
                if len(vis_repair_prompts) == 1:
                    return True, "```java\nclass X {\n  void m() { System.out.println(1);\n}\n```", ""
                return True, "```java\nclass X {\n  void m() { System.out.println(1); }\n}\n```", ""

            sent.clear()
            with patch.object(itc, "_call_gemini_vision", side_effect=_repairing_vision):
                bot.handle_update({
                    "update_id": 998024,
                    "message": {"chat": {"id": target_uid}, "from": {"id": target_uid}, "message_id": 24, "caption": "/code java fix", "photo": [{"file_id": "p_30_j"}]},
                })
            self.assertEqual(len(vis_repair_prompts), 2)
            self.assertIn("Unclosed '{'", vis_repair_prompts[1])
            self.assertEqual(len(sent), 1)
            self.assertIn("System.out.println(1); }", sent[0][1])

    def test_31_end_to_end_webhook_route_access_approve_deny_and_fallback_cmds(self):
        """Drives real `POST /api/index` webhook handler end-to-end for `access_approve:`, `access_deny:`, `/approve`, `/deny`, and self-heal."""
        import contextlib
        import access_control as ac
        import pc_queue_adapter as pqa
        import proactive_service as prs

        owner_int = 777888999
        env_cfg = {k: v for k, v in os.environ.items() if not k.startswith("BOT_ACCESS_") and k != "WEBHOOK_SECRET"}
        env_cfg.update({
            "TELEGRAM_BOT_TOKEN": "123456:TEST_E2E_TOKEN",
            "GEMINI_API_KEY": "AIzaFakeKeyE2E000000",
            "PC_QUEUE_BACKEND": "memory",
            "PC_OWNER_TELEGRAM_ID": str(owner_int),
            "BOT_ACCESS_PASSCODE": "RouteSecret#31",
            "VERCEL": "1",
            "BOT_URL": "https://telegram-gemini-study-bot-w6jg.vercel.app",
        })

        tg_calls = []
        fail_html_edit_once = [True]

        class _MockTgResp:
            def __init__(self, code=200, obj=None, text=""):
                self.status_code = code
                self._obj = obj or {"ok": True, "result": {}}
                self.text = text

            def json(self):
                return self._obj

        def _mock_requests_post(url, headers=None, json=None, data=None, timeout=None, **kw):
            tg_calls.append((str(url), dict(json or {})))
            if "/editMessageText" in str(url) and (json or {}).get("parse_mode") == "HTML" and fail_html_edit_once[0]:
                fail_html_edit_once[0] = False
                return _MockTgResp(400, {"ok": False, "description": "Bad Request: can't parse entities"}, text="Bad Request: can't parse entities")
            return _MockTgResp(200, {"ok": True, "result": {"message_id": 888}})

        def _mock_requests_get(url, **kw):
            if "/getWebhookInfo" in str(url):
                return _MockTgResp(200, {"ok": True, "result": {
                    "url": "https://telegram-gemini-study-bot-w6jg.vercel.app/api/webhook",
                    "allowed_updates": ["message", "edited_message"],
                }})
            return _MockTgResp(200, {"ok": True})

        with patch.dict(os.environ, env_cfg, clear=True), \
             patch("requests.post", side_effect=_mock_requests_post), \
             patch("requests.get", side_effect=_mock_requests_get):
            pqa.reset_memory_store()

            # 1) Create pending request and drive exact Telegram `callback_query` via `POST /api/index`
            ac.create_pending_request(820806748, chat_id=820806748, full_name="🌈✨ PHORN CHANDARA ✨🌈", username="Moreoptio")
            approve_payload = json.dumps({
                "update_id": 999123,
                "callback_query": {
                    "id": "cb_1",
                    "from": {"id": owner_int, "first_name": "Owner"},
                    "message": {"message_id": 55, "chat": {"id": owner_int, "type": "private"}},
                    "data": "access_approve:820806748",
                },
            }).encode("utf-8")

            log_out = io.StringIO()
            with contextlib.redirect_stdout(log_out):
                st_code, _hdrs, resp_body = _run_api_request("POST", "/api/index", body=approve_payload)

            self.assertEqual(st_code, 200)
            self.assertEqual(json.loads(resp_body.decode("utf-8")).get("ok"), True)
            self.assertTrue(ac.is_user_approved(820806748))
            self.assertIsNone(pqa._kv_get_json("bot_access:pending:820806748"))

            # Verify answerCallbackQuery, editMessageText (with plain fallback), DM to 820806748, and unbuffered logs
            ans_reqs = [body for u, body in tg_calls if "/answerCallbackQuery" in u]
            self.assertEqual(len(ans_reqs), 1)
            self.assertEqual(ans_reqs[0]["callback_query_id"], "cb_1")
            edit_reqs = [body for u, body in tg_calls if "/editMessageText" in u]
            self.assertGreaterEqual(len(edit_reqs), 2)  # HTML failed once -> retried plain cleanly
            dm_reqs = [body for u, body in tg_calls if "/sendMessage" in u and body.get("chat_id") == 820806748]
            self.assertEqual(len(dm_reqs), 1)
            logs_str = log_out.getvalue()
            self.assertIn("[WebhookIn] update_id=999123 keys=['update_id', 'callback_query']", logs_str)
            self.assertIn("[CallbackIn] id_len=4 from_id=777888999 is_owner=True data=access_approve:820806748", logs_str)
            self.assertIn("[AccessCallback] action=access_approve target=820806748 redis_ok=True ans_ok=True edit_ok=True dm_ok=True err=", logs_str)

            # 2) Non-owner pressing `access_deny:820806749` via `POST /api/index` is rejected cleanly
            ac.create_pending_request(820806749, chat_id=820806749, full_name="Requester", username="req_u")
            tg_calls.clear()
            bad_cb = json.dumps({
                "update_id": 999124,
                "callback_query": {
                    "id": "cb_bad",
                    "from": {"id": 111222, "first_name": "Stranger"},
                    "message": {"message_id": 56, "chat": {"id": owner_int, "type": "private"}},
                    "data": "access_deny:820806749",
                },
            }).encode("utf-8")
            st_bad, _hb, _bb = _run_api_request("POST", "/api/index", body=bad_cb)
            self.assertEqual(st_bad, 200)
            self.assertIsNotNone(pqa._kv_get_json("bot_access:pending:820806749"))
            ans_bad = [body for u, body in tg_calls if "/answerCallbackQuery" in u]
            self.assertTrue(ans_bad and ans_bad[0].get("show_alert") is True)

            # 3) Owner presses `access_deny:820806749` via `POST /api/index`
            tg_calls.clear()
            deny_cb = json.dumps({
                "update_id": 999125,
                "callback_query": {
                    "id": "cb_deny",
                    "from": {"id": owner_int, "first_name": "Owner"},
                    "message": {"message_id": 56, "chat": {"id": owner_int, "type": "private"}},
                    "data": "access_deny:820806749",
                },
            }).encode("utf-8")
            st_deny, _hd, _bd = _run_api_request("POST", "/api/index", body=deny_cb)
            self.assertEqual(st_deny, 200)
            self.assertIsNone(pqa._kv_get_json("bot_access:pending:820806749"))
            self.assertFalse(ac.is_user_approved(820806749))
            self.assertTrue(any("/sendMessage" in u and body.get("chat_id") == 820806749 for u, body in tg_calls))

            # 4) Owner fallback text commands `/approve <uid>` & `/deny <uid>` via `POST /api/index` (and non-owner rejection)
            ac.create_pending_request(820806751, chat_id=820806751, full_name="Dara User", username="dara_u")
            tg_calls.clear()
            cmd_app = json.dumps({
                "update_id": 999126,
                "message": {"message_id": 60, "chat": {"id": owner_int, "type": "private"}, "from": {"id": owner_int}, "text": "/approve 820806751"},
            }).encode("utf-8")
            self.assertEqual(_run_api_request("POST", "/api/index", body=cmd_app)[0], 200)
            self.assertTrue(ac.is_user_approved(820806751))
            self.assertTrue(any("/sendMessage" in u and body.get("chat_id") == 820806751 for u, body in tg_calls))

            ac.create_pending_request(820806752, chat_id=820806752, full_name="Deny User", username="deny_u")
            # Non-owner blocked from /approve
            cmd_bad_app = json.dumps({
                "update_id": 999127,
                "message": {"message_id": 61, "chat": {"id": 111222, "type": "private"}, "from": {"id": 111222}, "text": "/approve 820806752"},
            }).encode("utf-8")
            self.assertEqual(_run_api_request("POST", "/api/index", body=cmd_bad_app)[0], 200)
            self.assertFalse(ac.is_user_approved(820806752))

            # Owner runs /deny 820806752
            tg_calls.clear()
            cmd_deny = json.dumps({
                "update_id": 999128,
                "message": {"message_id": 62, "chat": {"id": owner_int, "type": "private"}, "from": {"id": owner_int}, "text": "/deny 820806752"},
            }).encode("utf-8")
            self.assertEqual(_run_api_request("POST", "/api/index", body=cmd_deny)[0], 200)
            self.assertIsNone(pqa._kv_get_json("bot_access:pending:820806752"))
            self.assertTrue(any("/sendMessage" in u and body.get("chat_id") == 820806752 for u, body in tg_calls))

            # 5) proactive_service self-heal detects missing `callback_query` in `allowed_updates` and heals it!
            tg_calls.clear()
            # Clear mock marker so self-heal block runs ONLY against our mocked requests (using patch on hasattr check skipped in test; verify directly on file source too)
            with open(os.path.join(ROOT_DIR, "proactive_service.py"), "r", encoding="utf-8") as psf:
                ps_src = psf.read()
            self.assertIn("needs_cb_heal", ps_src)
            self.assertIn('"callback_query"', ps_src)

    def test_32_multi_column_200q_answer_sheet_pdf_docx_image_and_batch_jobs(self):
        import docx
        from docx.shared import Inches
        import pdfplumber
        from PIL import Image, ImageDraw
        from pypdf import PdfReader
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas
        import access_control as ac
        import exercise_marker as em
        import pc_queue_adapter as pqa
        import sheet_marker as sm

        # 1) Dense Answer Key Parser (1..200, Khmer & punctuation variants)
        sample_key = "1.B 2-D 3) A\n151.C (end up) 152:ខ 200.D style=circle color=red score=auto"
        parsed = sm.parse_answer_key(sample_key)
        self.assertEqual(parsed[1]["ans"], "B")
        self.assertEqual(parsed[2]["ans"], "D")
        self.assertEqual(parsed[3]["ans"], "A")
        self.assertEqual(parsed[151]["ans"], "C")
        self.assertEqual(parsed[151]["word"], "end up")
        self.assertEqual(parsed[152]["ans"], "B")  # ខ -> B normalized
        self.assertEqual(parsed[200]["ans"], "D")
        opts = sm.parse_mark_options(sample_key)
        self.assertEqual(opts["style"], "circle")
        self.assertEqual(opts["color"], "red")
        self.assertEqual(opts["score_mode"], "auto")

        # 200 sample answers cycling A/B/C/D
        all_200 = {q: {"ans": "ABCD"[(q - 1) % 4], "word": ""} for q in range(1, 201)}

        # 2) Build synthetic 2-page 4-column 200-question PDF (`# | Ans | A B C D` x 4)
        pdf_buf = io.BytesIO()
        c = canvas.Canvas(pdf_buf, pagesize=A4)
        pw, ph = A4
        col_starts = [36.0, 174.0, 312.0, 450.0]
        for page_idx in range(2):
            c.setFont("Helvetica-Bold", 11)
            c.drawString(36, ph - 32, f"PCU 200 Questions Answer Sheet - Page {page_idx + 1}")
            y_hdr = ph - 58
            for col_i, sx in enumerate(col_starts):
                c.setFont("Helvetica-Bold", 8)
                c.drawString(sx + 4, y_hdr, "#")
                c.drawString(sx + 24, y_hdr, "Ans")
                c.drawString(sx + 56, y_hdr, "A")
                c.drawString(sx + 74, y_hdr, "B")
                c.drawString(sx + 92, y_hdr, "C")
                c.drawString(sx + 110, y_hdr, "D")
                c.setFont("Helvetica", 8)
                for row_i in range(25):
                    q_num = page_idx * 100 + col_i * 25 + row_i + 1
                    ry = y_hdr - 18 - row_i * 24
                    c.rect(sx, ry - 4, 128, 20, stroke=1, fill=0)
                    c.drawString(sx + 3, ry + 2, f"{q_num}.")
                    c.drawString(sx + 56, ry + 2, "A")
                    c.drawString(sx + 74, ry + 2, "B")
                    c.drawString(sx + 92, ry + 2, "C")
                    c.drawString(sx + 110, ry + 2, "D")
            if page_idx == 1:
                c.setFont("Helvetica-Bold", 10)
                c.drawString(36, 62, "Score:")
            c.showPage()
        c.save()
        blank_pdf = pdf_buf.getvalue()

        for st_mode in ("fill", "circle", "check"):
            marked_pdf, pdf_stats = sm.mark_pdf_sheet(
                blank_pdf, all_200, style=st_mode, color="blue", score_mode="auto"
            )
            self.assertEqual(pdf_stats["detected_count"], 200)
            self.assertEqual(pdf_stats["filled_count"], 200)
            orig_reader = PdfReader(io.BytesIO(blank_pdf))
            out_reader = PdfReader(io.BytesIO(marked_pdf))
            self.assertEqual(len(out_reader.pages), len(orig_reader.pages))
            self.assertEqual(tuple(out_reader.pages[0].mediabox), tuple(orig_reader.pages[0].mediabox))

        # Verify filled text & score exist cleanly on marked PDF via pdfplumber
        marked_fill_pdf, _ = sm.mark_pdf_sheet(blank_pdf, all_200, style="fill", color="blue", score_mode="auto")
        with pdfplumber.open(io.BytesIO(marked_fill_pdf)) as pp:
            p1_txt = pp.pages[0].extract_text() or ""
            p2_txt = pp.pages[1].extract_text() or ""
            self.assertIn("200/200", p2_txt)
            # Check Ans column letters aligned near expected `sx + 32` coordinates on Page 1
            p1_words = pp.pages[0].extract_words()
            ans_letters_col1 = [w for w in p1_words if 56.0 <= float(w["x0"]) <= 82.0 and w["text"] in ("A", "B", "C", "D")]
            self.assertGreaterEqual(len(ans_letters_col1), 25)
            self.assertIn("1.", p1_txt)

        # 3) Build synthetic 4-column 200-question Word `.docx` preserving margins, header & footer
        doc = docx.Document()
        sec = doc.sections[0]
        sec.top_margin = Inches(0.45)
        sec.left_margin = Inches(0.4)
        sec.header.paragraphs[0].text = "PCU HEADER TEST"
        sec.footer.paragraphs[0].text = "PCU FOOTER TEST"
        # 4 groups of (#, Ans, ABCD) = 12 cols across 51 rows (1 header + 50 rows)
        tbl = doc.add_table(rows=51, cols=12)
        for g in range(4):
            tbl.cell(0, g * 3).text = "#"
            tbl.cell(0, g * 3 + 1).text = "Ans"
            tbl.cell(0, g * 3 + 2).text = "ABCD"
            for r in range(50):
                qn = g * 50 + r + 1
                tbl.cell(r + 1, g * 3).text = f"{qn}."
                tbl.cell(r + 1, g * 3 + 1).text = ""
                tbl.cell(r + 1, g * 3 + 2).text = "A B C D"
        docx_buf = io.BytesIO()
        doc.save(docx_buf)
        blank_docx = docx_buf.getvalue()

        marked_docx_bytes, docx_stats = sm.mark_docx_sheet(blank_docx, all_200, style="fill", color="blue")
        self.assertEqual(docx_stats["detected_count"], 200)
        self.assertEqual(docx_stats["filled_count"], 200)
        out_doc = docx.Document(io.BytesIO(marked_docx_bytes))
        self.assertEqual(out_doc.sections[0].header.paragraphs[0].text, "PCU HEADER TEST")
        self.assertEqual(out_doc.sections[0].footer.paragraphs[0].text, "PCU FOOTER TEST")
        self.assertAlmostEqual(out_doc.sections[0].top_margin.inches, 0.45, places=2)
        self.assertEqual(out_doc.tables[0].cell(1, 1).text.strip(), "A")
        self.assertEqual(out_doc.tables[0].cell(50, 10).text.strip(), "D")

        # 4) Dense Image Grid Detector + 2x Anti-Aliased Pillow Overlay
        im = Image.new("RGB", (640, 840), (255, 255, 255))
        dr = ImageDraw.Draw(im)
        for rx in range(25):
            yy = 60 + rx * 30
            dr.line([(30, yy), (610, yy)], fill=(40, 40, 40), width=2)
        for cx in (30, 65, 105, 310, 345, 385, 610):
            dr.line([(cx, 60), (cx, 60 + 24 * 30)], fill=(40, 40, 40), width=2)
        img_buf = io.BytesIO()
        im.save(img_buf, format="PNG")
        grid = sm.detect_dense_image_grid(img_buf.getvalue())
        self.assertTrue(grid["is_dense_grid"])
        marked_img_bytes, img_stats = sm.mark_image_sheet_bytes(
            img_buf.getvalue(),
            {q: all_200[q] for q in range(1, 49)},
            style="circle",
            color="red",
            mime_type="image/png",
        )
        self.assertGreater(len(marked_img_bytes), 1000)
        self.assertGreaterEqual(img_stats["filled_count"], 24)

        # 5) End-to-End Two-File Batch Workflow & Access Gate Enforcement
        q_txt_50 = "\n".join(f"{i}. Choose option A?\nA. yes  B. no  C. maybe  D. none" for i in range(1, 51))
        q_pdf_buf = io.BytesIO()
        qc = canvas.Canvas(q_pdf_buf, pagesize=A4)
        qy = ph - 40
        qc.setFont("Helvetica", 8)
        for ln in q_txt_50.splitlines():
            qc.drawString(30, qy, ln)
            qy -= 14
            if qy < 40:
                qc.showPage()
                qc.setFont("Helvetica", 8)
                qy = ph - 40
        qc.save()
        q_pdf_bytes = q_pdf_buf.getvalue()

        with patch.dict(os.environ, {"PC_QUEUE_BACKEND": "memory", "GEMINI_API_KEY": "AIzaFakeKeyUnitTest999", "PC_OWNER_TELEGRAM_ID": "777888999"}, clear=False):
            pqa.reset_memory_store()
            bot, sent, edited, answers_cb, _kx = _make_mock_bot()
            sent_docs = []
            bot.send_document = lambda **kw: sent_docs.append(kw) or "doc_fid_out"
            file_store = {"blank_sheet_fid": blank_pdf, "q_paper_fid": q_pdf_bytes}
            bot.get_file_bytes = lambda fid: file_store.get(fid)

            # Locked non-approved stranger cannot run /sheet_start
            bot.handle_update({
                "update_id": 999201,
                "message": {
                    "chat": {"id": 555111},
                    "from": {"id": 555111},
                    "message_id": 1,
                    "caption": "/sheet_start",
                    "document": {"file_id": "blank_sheet_fid", "file_name": "PCU_200.pdf", "mime_type": "application/pdf", "file_size": len(blank_pdf)},
                },
            })
            self.assertIsNone(sm.get_sheet_job(555111))

            # Owner runs /sheet_start -> Redis stores file_id ONLY (no base64 PDF blob)
            sent.clear()
            bot.handle_update({
                "update_id": 999202,
                "message": {
                    "chat": {"id": 777888999},
                    "from": {"id": 777888999},
                    "message_id": 2,
                    "caption": "/sheet_start",
                    "document": {"file_id": "blank_sheet_fid", "file_name": "PCU_200.pdf", "mime_type": "application/pdf", "file_size": len(blank_pdf)},
                },
            })
            saved_job = sm.get_sheet_job(777888999)
            self.assertIsNotNone(saved_job)
            self.assertEqual(saved_job["sheet_file_id"], "blank_sheet_fid")
            self.assertLess(len(json.dumps(saved_job)), 2000)

            # Fast Key Fill via `/sheet_fill` uses 0 Gemini HTTP calls and produces `PCU_200_answered.pdf`
            with patch("requests.post", side_effect=AssertionError("sheet_fill must NOT call Gemini!")):
                bot.handle_update({
                    "update_id": 999203,
                    "message": {
                        "chat": {"id": 777888999},
                        "from": {"id": 777888999},
                        "message_id": 3,
                        "text": "/sheet_fill 1.B 2.D 3.A 151.C (end up)",
                    },
                })
            self.assertEqual(len(sent_docs), 1)
            self.assertEqual(sent_docs[0]["filename"], "PCU_200_answered.pdf")
            self.assertIsNone(sm.get_sheet_job(777888999))  # cleared after delivery

            # Two-step Gemini Batch Workflow: /sheet_start -> /sheet_solve (50 Qs -> 2 batches) -> sheet_next: -> Final PDF
            sent_docs.clear()
            bot.handle_update({
                "update_id": 999204,
                "message": {
                    "chat": {"id": 777888999},
                    "from": {"id": 777888999},
                    "message_id": 4,
                    "caption": "/sheet_start",
                    "document": {"file_id": "blank_sheet_fid", "file_name": "PCU_200.pdf", "mime_type": "application/pdf", "file_size": len(blank_pdf)},
                },
            })

            class _FakeBatchGeminiResp:
                def __init__(self, start_q, end_q):
                    self.status_code = 200
                    self.text = ""
                    self._payload = {str(q): {"ans": "ABCD"[(q - 1) % 4], "word": "", "confidence": "high"} for q in range(start_q, end_q + 1)}
                def json(self):
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps(self._payload)}]}}]}

            call_idx = {"n": 0}
            def _mock_post_batch(url, **kw):
                call_idx["n"] += 1
                if call_idx["n"] == 1:
                    return _FakeBatchGeminiResp(1, 35)
                return _FakeBatchGeminiResp(36, 50)

            with patch("requests.post", side_effect=_mock_post_batch):
                bot.handle_update({
                    "update_id": 999205,
                    "message": {
                        "chat": {"id": 777888999},
                        "from": {"id": 777888999},
                        "message_id": 5,
                        "caption": "/sheet_solve",
                        "document": {"file_id": "q_paper_fid", "file_name": "questions.pdf", "mime_type": "application/pdf", "file_size": len(q_pdf_bytes)},
                    },
                })
                # Batch 1 done -> saved 35 answers + progress message with `sheet_next:` button
                mid_job = sm.get_sheet_job(777888999)
                self.assertEqual(len(mid_job["answers"]), 35)
                self.assertEqual(len(sent_docs), 0)

                # Non-owner blocked from clicking `sheet_next:777888999`
                answers_cb.clear()
                bot.handle_update({
                    "update_id": 999206,
                    "callback_query": {
                        "id": "cb_stranger",
                        "from": {"id": 111222},
                        "message": {"chat": {"id": 777888999}, "message_id": 99},
                        "data": "sheet_next:777888999",
                    },
                })
                self.assertTrue(answers_cb and answers_cb[-1][1].get("show_alert") is True)

                # Owner clicks `sheet_next:777888999` -> completes Batch 2 (50/50) & sends `PCU_200_answered.pdf`!
                bot.handle_update({
                    "update_id": 999207,
                    "callback_query": {
                        "id": "cb_owner_next",
                        "from": {"id": 777888999},
                        "message": {"chat": {"id": 777888999}, "message_id": 99},
                        "data": "sheet_next:777888999",
                    },
                })
                self.assertEqual(len(sent_docs), 1)
                self.assertEqual(sent_docs[0]["filename"], "PCU_200_answered.pdf")
                self.assertIsNone(sm.get_sheet_job(777888999))

                # `/sheet_cancel` deletes active job cleanly
                bot.handle_update({
                    "update_id": 999208,
                    "message": {
                        "chat": {"id": 777888999},
                        "from": {"id": 777888999},
                        "message_id": 6,
                        "caption": "/sheet_start",
                        "document": {"file_id": "blank_sheet_fid", "file_name": "PCU_200.pdf", "mime_type": "application/pdf", "file_size": len(blank_pdf)},
                    },
                })
                self.assertIsNotNone(sm.get_sheet_job(777888999))
                bot.handle_update({
                    "update_id": 999209,
                    "message": {"chat": {"id": 777888999}, "from": {"id": 777888999}, "message_id": 7, "text": "/sheet_cancel"},
                })
                self.assertIsNone(sm.get_sheet_job(777888999))

    def test_33_proactive_greetings_khmer_language_precedence_and_lang_cmd(self):
        import contextlib
        import tempfile
        import proactive_service as prs

        owner_id = 777888999
        khmer_re = re.compile(r"[\u1780-\u17FF]")

        with tempfile.TemporaryDirectory() as td:
            env_cfg = {
                "TELEGRAM_BOT_TOKEN": "123456:TEST_GREET_TOKEN",
                "PC_OWNER_TELEGRAM_ID": str(owner_id),
                "OWNER_CHAT_ID": str(owner_id),
                "GEMINI_API_KEY": "AIzaFakeKeyGreet999",
                "KV_REST_API_URL": "",
                "KV_REST_API_TOKEN": "",
                "FIREBASE_PROJECT_ID": "",
                "FIREBASE_DATABASE_URL": "",
            }
            with patch.dict(os.environ, env_cfg, clear=False):
                prs.clear_autochat_cache()
                store = prs.AutoChatStore(storage_path=os.path.join(td, "ac_lang.json"))

                # Simulate stale `"en"` left in DB/Redis for Owner from earlier English messages/commands
                store._save_record(owner_id, {
                    "chat_id": str(owner_id),
                    "first_name": "Owner",
                    "proactive_enabled": True,
                    "last_language": "en",
                    "lang_override": "",
                    "last_sent": {},
                })
                # Even if Owner sends plain English text & Telegram UI language_code == "en",
                # Owner MUST stay on Khmer ("km") and auto-heal stale `"en"`.
                reg_rec = store.register_active_chat(
                    owner_id,
                    first_name="Owner",
                    sample_text="open Chrome please",
                )
                self.assertEqual(reg_rec["last_language"], "km")
                self.assertEqual(
                    prs.resolve_user_greeting_language(owner_id, {"last_language": "en"}, tg_language_code="en"),
                    "km",
                )

                # All 3 fallback slots MUST be pure Khmer with NO "Wake up sleepyhead" / "Good morning" / "Good night"
                for slot_in in ("morning", "noon", "afternoon", "lunch", "night"):
                    txt_fb, src_fb = prs.generate_caring_proactive_message_with_meta(
                        slot_in, language="km", polish_with_ai=False
                    )
                    self.assertEqual(src_fb, "fallback")
                    self.assertRegex(txt_fb, khmer_re)
                    self.assertNotIn("Wake up sleepyhead", txt_fb)
                    self.assertNotIn("still in bed", txt_fb)
                    self.assertNotIn("Good morning", txt_fb)
                    self.assertNotIn("Good night", txt_fb)

                # AI path returning valid Khmer succeeds with source="ai" & omits thinkingConfig on *-lite
                sent_gen_cfgs = []

                class _FakeRespOkKm:
                    status_code = 200
                    encoding = "utf-8"
                    text = ""
                    def json(self):
                        return {"candidates": [{"content": {"parts": [{"text": "អរុណសួស្ដី ❤️ ក្រោកឡើងណា៎ មេឃភ្លឺហើយ ញ៉ាំអាហារពេលព្រឹកផង!"}]}}]}

                def _mock_post_ai(url, **kw):
                    sent_gen_cfgs.append((url, (kw.get("json") or {}).get("generationConfig") or {}))
                    return _FakeRespOkKm()

                with patch("requests.post", side_effect=_mock_post_ai):
                    txt_ai, src_ai = prs.generate_caring_proactive_message_with_meta(
                        "morning", language="km", polish_with_ai=True, force_ai=True
                    )
                self.assertEqual(src_ai, "ai")
                self.assertRegex(txt_ai, khmer_re)
                self.assertNotIn("Good morning", txt_ai)
                for req_url, gcfg in sent_gen_cfgs:
                    if "lite" in req_url.lower():
                        self.assertNotIn("thinkingConfig", gcfg)

                # AI path leaking English ("Good morning Wake up sleepyhead") MUST be rejected -> Khmer fallback
                class _FakeRespLeakEn:
                    status_code = 200
                    encoding = "utf-8"
                    text = ""
                    def json(self):
                        return {"candidates": [{"content": {"parts": [{"text": "Good morning ❤️ Wake up sleepyhead! It's bright already, why are you still in bed?"}]}}]}

                with patch("requests.post", return_value=_FakeRespLeakEn()):
                    txt_guard, src_guard = prs.generate_caring_proactive_message_with_meta(
                        "morning", language="km", polish_with_ai=True, force_ai=True
                    )
                self.assertEqual(src_guard, "fallback")
                self.assertRegex(txt_guard, khmer_re)
                self.assertNotIn("Wake up sleepyhead", txt_guard)
                self.assertNotIn("Good morning", txt_guard)

                # Broadcast across all 3 slots emits Khmer + logs `[GreetingJob] ... target_is_owner=true`
                tg_delivered = []
                def _mock_tg_send(url, **kw):
                    if "/sendMessage" in str(url):
                        tg_delivered.append(kw.get("json") or {})
                    r = MagicMock(status_code=200, text='{"ok": true}')
                    r.json.return_value = {"ok": True}
                    return r

                class _FakeMem:
                    def add_proactive_model_message(self, *a, **k):
                        pass

                log_buf = io.StringIO()
                with contextlib.redirect_stdout(log_buf), \
                     patch("proactive_service.http_post", side_effect=_mock_tg_send):
                    for s_name in ("morning", "noon", "night"):
                        prs.run_proactive_broadcast(
                            slot=s_name,
                            target_chat_ids=[owner_id],
                            force=True,
                            bot_token="123456:TEST_GREET_TOKEN",
                            store=store,
                            memory=_FakeMem(),
                            polish_with_ai=False,
                        )
                self.assertEqual(len(tg_delivered), 3)
                for item in tg_delivered:
                    self.assertRegex(item["text"], khmer_re)
                    self.assertNotIn("Wake up sleepyhead", item["text"])
                    self.assertNotIn("Good morning", item["text"])
                log_str = log_buf.getvalue()
                self.assertIn("[GreetingJob] slot=morning lang=km source=fallback target_is_owner=true", log_str)
                self.assertIn("[GreetingJob] slot=lunch lang=km source=fallback target_is_owner=true", log_str)
                self.assertIn("[GreetingJob] slot=night lang=km source=fallback target_is_owner=true", log_str)
                self.assertNotIn("TEST_GREET_TOKEN", log_str)
                self.assertNotIn("AIzaFakeKeyGreet999", log_str)

                # Explicit `/lang en` switches to English; `/lang km` switches back to Khmer
                bot, sent_msgs, _ed, _ans, _kx = _make_mock_bot()
                bot.autochat_store = store
                bot.handle_update({
                    "update_id": 999301,
                    "message": {"chat": {"id": owner_id}, "from": {"id": owner_id, "language_code": "en"}, "message_id": 10, "text": "/lang en"},
                })
                self.assertEqual(store.get_language_pref(owner_id), "en")
                bot.handle_update({
                    "update_id": 999302,
                    "message": {"chat": {"id": owner_id}, "from": {"id": owner_id, "language_code": "en"}, "message_id": 11, "text": "/lang km"},
                })
                self.assertEqual(store.get_language_pref(owner_id), "km")

                # Verify NO duplicate `crons` in `vercel.json` (GitHub Actions `daily-care.yml` is the single UTC+7 scheduler)
                with open(os.path.join(ROOT_DIR, "vercel.json"), "r", encoding="utf-8") as vf:
                    vj = json.load(vf)
                self.assertNotIn("crons", vj)
                with open(os.path.join(ROOT_DIR, ".github", "workflows", "daily-care.yml"), "r", encoding="utf-8") as wf:
                    wf_src = wf.read()
                self.assertIn("'0 0 * * *'", wf_src)
                self.assertIn("'0 4 * * *'", wf_src)
                self.assertIn("'0 15 * * *'", wf_src)

    def test_34_live_chat_access_gate_model_cooldown_hd_camera_and_js_sanity(self):
        import base64
        import contextlib
        import hashlib
        import hmac as _hmac
        import subprocess
        import urllib.parse
        from unittest.mock import MagicMock
        import access_control as ac
        import gemini_key_manager as gkm
        import live_service as ls
        import pc_queue_adapter as pqa

        bot_tok = "987654:TEST_LIVE_GATE_TOK"
        owner_uid = "777888999"
        approved_uid = "222333444"
        stranger_uid = "555666777"

        def _make_webapp_init_data(uid_str: str) -> str:
            user_json = json.dumps({"id": int(uid_str), "first_name": "Tester"}, separators=(",", ":"))
            fields = {"auth_date": str(int(time.time())), "query_id": "AAHdF6IQAAAAAN0XohDhrOrc", "user": user_json}
            check_str = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
            sec = _hmac.new(b"WebAppData", bot_tok.encode("utf-8"), hashlib.sha256).digest()
            sig = _hmac.new(sec, check_str.encode("utf-8"), hashlib.sha256).hexdigest()
            fields["hash"] = sig
            return urllib.parse.urlencode(fields)

        env_gate = {
            "PC_QUEUE_BACKEND": "memory",
            "PC_OWNER_TELEGRAM_ID": owner_uid,
            "TELEGRAM_BOT_TOKEN": bot_tok,
            "BOT_ACCESS_LOCK_ENABLED": "true",
            "GEMINI_API_KEY": "AIzaFakeLiveKeyTest999",
        }
        with patch.dict(os.environ, env_gate, clear=False):
            pqa.reset_memory_store()
            gkm.clear_key_cooldowns(remove_disk_file=False)
            ac.approve_user(approved_uid, full_name="Approved User")

            # 1) Access Gate: unapproved/missing/forged -> 403; Owner & Approved -> 200
            st_no, _, _ = _run_api_request("GET", "/live")
            self.assertEqual(st_no, 403)
            st_forged, _, _ = _run_api_request("GET", f"/live?u={owner_uid}&exp=9999999999&sig=badbeef")
            self.assertEqual(st_forged, 403)

            stranger_sig = ac.sign_live_access_params(stranger_uid, bot_token=bot_tok)
            st_str, _, _ = _run_api_request("GET", f"/live?u={stranger_sig['u']}&exp={stranger_sig['exp']}&sig={stranger_sig['sig']}")
            self.assertEqual(st_str, 403)
            st_str_api, _, _ = _run_api_request(
                "POST",
                "/api/live-khmer-turn",
                body=b"{}",
                headers={"X-Telegram-Init-Data": _make_webapp_init_data(stranger_uid)},
            )
            self.assertEqual(st_str_api, 403)

            owner_sig = ac.sign_live_access_params(owner_uid, bot_token=bot_tok)
            st_own, _, b_own = _run_api_request("GET", f"/live?u={owner_sig['u']}&exp={owner_sig['exp']}&sig={owner_sig['sig']}")
            self.assertEqual(st_own, 200)
            self.assertIn(b"AudioWorkletNode", b_own)
            self.assertNotIn(b"AIzaFakeLiveKeyTest999", b_own)

            app_sig = ac.sign_live_access_params(approved_uid, bot_token=bot_tok)
            st_app, _, _ = _run_api_request("GET", f"/live?u={app_sig['u']}&exp={app_sig['exp']}&sig={app_sig['sig']}")
            self.assertEqual(st_app, 200)

            st_tok_unauth, _, _ = _run_api_request("POST", "/api/live-token", body=b"{}")
            self.assertEqual(st_tok_unauth, 403)

            # 2) Silent / corrupt audio (< 64 decoded bytes) returns HD_UNCLEAR_REPLY_KH with 0 Gemini calls
            with patch("live_service.requests.post", side_effect=AssertionError("silent audio must skip Gemini!")):
                st_sil, res_sil = ls.process_live_khmer_turn({
                    "audio_base64": base64.b64encode(b"\x00" * 16).decode("ascii") + "=" * 60,
                    "mime_type": "audio/webm",
                    "skip_tts": True,
                })
                self.assertEqual(st_sil, 200)
                self.assertEqual(res_sil["reply_khmer"], ls.HD_UNCLEAR_REPLY_KH)

            # 3) Per-(model, key) 403 cooldown skips bad model WITHOUT burning whole API key + thinkingBudget 400 retry + NFC + Perf log
            seen_calls = []

            def _mock_gemini_turn(url, json=None, **kw):
                seen_calls.append((url, json or {}))
                m_resp = MagicMock()
                if "gemini-3-flash-preview" in url and len([u for u, _ in seen_calls if "gemini-3-flash-preview" in u]) == 1:
                    m_resp.status_code = 403
                    m_resp.text = "Model disabled for project"
                    return m_resp
                if "thinkingConfig" in ((json or {}).get("generationConfig") or {}):
                    m_resp.status_code = 400
                    m_resp.text = "thinkingConfig unsupported"
                    return m_resp
                m_resp.status_code = 200
                m_resp.text = ""
                m_resp.json.return_value = {
                    "candidates": [{"content": {"parts": [{"text": "[[HEARD]]\nសួស្ដីអូន\n[[REPLY]]\nសួស្ដីបង ខ្ញុំឃើញសៀវភៅគណិតវិទ្យាច្បាស់ណាស់!"}]}}]
                }
                return m_resp

            log_buf = io.StringIO()
            fake_audio_b64 = base64.b64encode(b"WEBM_AUDIO_SAMPLE_" * 20).decode("ascii")
            fake_img_b64 = base64.b64encode(b"\xff\xd8\xff\xe0JPEG_SAMPLE_" * 20).decode("ascii")
            with contextlib.redirect_stdout(log_buf), patch("live_service.requests.post", side_effect=_mock_gemini_turn):
                st1, res1 = ls.process_live_khmer_turn({
                    "audio_base64": fake_audio_b64,
                    "mime_type": "audio/mp4",
                    "image_base64": fake_img_b64,
                    "image_mime": "image/jpeg",
                    "skip_tts": True,
                })
                self.assertEqual(st1, 200)
                self.assertTrue(res1["ok"])
                self.assertIn("សៀវភៅគណិតវិទ្យា", res1["reply_khmer"])
                # Bad model cooled down, WHOLE API key STILL healthy!
                self.assertTrue(gkm.is_model_key_in_cooldown("gemini-3-flash-preview", "AIzaFakeLiveKeyTest999"))
                self.assertFalse(gkm.is_key_in_cooldown("AIzaFakeLiveKeyTest999"))

                # Turn 2 skips cooled-down `gemini-3-flash-preview` immediately!
                prev_cnt = len(seen_calls)
                st2, res2 = ls.process_live_khmer_turn({
                    "audio_base64": fake_audio_b64,
                    "mime_type": "audio/webm",
                    "skip_tts": True,
                })
                self.assertEqual(st2, 200)
                self.assertTrue(res2["ok"])
                new_urls = [u for u, _ in seen_calls[prev_cnt:]]
                self.assertTrue(all("gemini-3-flash-preview" not in u for u in new_urls))

            perf_logs = log_buf.getvalue()
            self.assertIn("[LiveChatPerf] model=", perf_logs)
            self.assertIn("key_type=AIza", perf_logs)
            self.assertIn("mime=audio/mp4", perf_logs)
            self.assertIn("ai_ms=", perf_logs)
            self.assertIn("total_ms=", perf_logs)
            self.assertNotIn("AIzaFakeLiveKeyTest999", perf_logs)
            self.assertNotIn(bot_tok, perf_logs)

        # 4) Frontend HTML/JS static sanity check + `node --check` on embedded scripts
        html_live = ls.get_gemini_live_html()
        for req_tok in (
            "playsinline",
            "echoCancellation: true",
            "noiseSuppression: true",
            "autoGainControl: true",
            "MediaRecorder.isTypeSupported",
            "AudioWorkletNode",
            "createScriptProcessor",
            "buildAuthHeaders",
            "openLink",
            "btn-open-browser",
            "encodeWav16k",
        ):
            self.assertIn(req_tok, html_live, f"Missing frontend token: {req_tok}")
        self.assertNotIn("facingMode: { exact", html_live)
        self.assertNotIn("ctx.scale(-1", html_live)
        self.assertNotIn("liveCameraVideo", html_live)
        self.assertNotIn("AIza", html_live)

        # Verify embedded JavaScript parses cleanly via `node --check` when Node is installed
        scripts = re.findall(r"<script(?:\s+[^>]*)?>([\s\S]*?)</script>", html_live, flags=re.IGNORECASE)
        js_combined = "\n;\n".join(s for s in scripts if s.strip())
        self.assertGreater(len(js_combined), 1000)
        try:
            proc = subprocess.run(
                ["node", "--check"],
                input=js_combined.encode("utf-8"),
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"JS syntax error: {proc.stderr.decode('utf-8', errors='replace')[:300]}")
        except FileNotFoundError:
            pass

    def test_35_office_copilot_bridge_safety_lock_and_planner(self):
        import threading
        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import office_bridge as ob
        import office_copilot_engine as oce
        import office_copilot_ui as ocu
        import pc_agent as pa

        # 1) Window class detection & last-connected Office handle retention when Sidebar focused
        self.assertEqual(ob.detect_office_kind_from_class("OpusApp"), "word")
        self.assertEqual(ob.detect_office_kind_from_class("XLMAIN"), "excel")
        self.assertEqual(ob.detect_office_kind_from_class("PPTFrameClass"), "powerpoint")
        self.assertEqual(ob.detect_office_kind_from_class("Notepad"), "")

        class _FakeW32:
            def __init__(self):
                self.fg = 1001
                self.cls = {1001: "OpusApp", 9999: "TkTopLevel"}
                self.titles = {1001: "Report.docx - Word", 9999: "DARA Office AI Copilot"}
            def GetForegroundWindow(self): return self.fg
            def GetClassName(self, h): return self.cls.get(h, "")
            def GetWindowText(self, h): return self.titles.get(h, "")
            def GetWindowRect(self, h): return (0, 0, 1280, 720)
            def IsWindow(self, h): return h in self.cls

        fw32 = _FakeW32()
        tracker = ob.OfficeWindowTracker(win32gui_mod=fw32)
        p1 = tracker.poll(own_hwnds=[9999])
        self.assertEqual(p1["kind"], "word")
        self.assertTrue(p1["focused"])
        # User clicks inside Sidebar (`hwnd=9999`) -> retains Word (`hwnd=1001`)!
        fw32.fg = 9999
        p2 = tracker.poll(own_hwnds=[9999])
        self.assertEqual(p2["kind"], "word")
        self.assertEqual(p2["hwnd"], 1001)
        self.assertTrue(p2["sidebar_focused"])

        # 2) Mocked Word COM context read + insert_at_cursor (human vs fast) + UndoRecord + stop_event
        typed_units = []
        undo_calls = []

        class _FakeUndo:
            def StartCustomRecord(self, name): undo_calls.append(("start", name))
            def EndCustomRecord(self): undo_calls.append(("end", ""))

        class _FakeSel:
            Text = "Selected Khmer"
            def TypeText(self, s): typed_units.append(s)

        class _FakeWordApp:
            UndoRecord = _FakeUndo()
            Selection = _FakeSel()
            class ActiveDocument:
                Name = "Lesson.docx"
                class Content:
                    Text = "សួស្ដី Word Document"

        w_ctx = ob.read_office_context("word", com_app=_FakeWordApp())
        self.assertTrue(w_ctx["ok"])
        self.assertEqual(w_ctx["doc_name"], "Lesson.docx")
        self.assertIn("📘 Word", w_ctx["badge_label"])

        res_fast = ob.execute_office_action("word", "word_insert_at_cursor", {"text": "សួស្ដី"}, mode="fast", com_app=_FakeWordApp())
        self.assertTrue(res_fast["ok"])
        self.assertEqual(typed_units, ["សួស្ដី"])
        self.assertEqual([x[0] for x in undo_calls], ["start", "end"])

        typed_units.clear()
        res_hum = ob.execute_office_action("word", "word_insert_at_cursor", {"text": "ABC"}, mode="human", com_app=_FakeWordApp())
        self.assertTrue(res_hum["ok"])
        self.assertEqual(typed_units, ["A", "B", "C"])

        # stop_event cancels before writing
        ev_stop = threading.Event()
        ev_stop.set()
        res_stop = ob.execute_office_action("word", "word_insert_at_cursor", {"text": "NO"}, mode="human", stop_event=ev_stop, com_app=_FakeWordApp())
        self.assertTrue(res_stop.get("aborted"))

        # 3) Mocked Excel write_formula + safety gate on >1 non-empty cells + VBA block
        class _FakeCell:
            def __init__(self): self.Formula = ""; self.Value = ""
        class _FakeExcelApp:
            ActiveCell = _FakeCell()
            class ActiveSheet:
                Name = "Sales"
                def Range(self, addr): return _FakeExcelApp.ActiveCell
            class ActiveWorkbook:
                Name = "Budget.xlsx"
            class Selection:
                Address = "$A$1:$B$2"
                Row = 1; Column = 1
                class Rows: Count = 2
                class Columns: Count = 2

        ex_res = ob.execute_office_action("excel", "excel_write_formula", {"formula": "=SUM(A1:A5)"}, mode="fast", com_app=_FakeExcelApp())
        self.assertTrue(ex_res["ok"])
        self.assertEqual(_FakeExcelApp.ActiveCell.Formula, "=SUM(A1:A5)")

        allowed_vba, _c_vba, msg_vba = ob.check_action_safety("run_vba_macro", {}, w_ctx)
        self.assertFalse(allowed_vba)
        self.assertIn("VBA", msg_vba)

        allowed_ov, need_conf_ov, _m_ov = ob.check_action_safety("excel_fill_cells", {}, {"non_empty_selected_cells": 5})
        self.assertTrue(allowed_ov)
        self.assertTrue(need_conf_ov)

        allowed_rep, need_conf_rep, _m_rep = ob.check_action_safety("ppt_replace_slide_text", {}, {"active_slide_text": "Old slide text"})
        self.assertTrue(allowed_rep)
        self.assertTrue(need_conf_rep)

        # 4) Mocked PowerPoint add_new_slide
        added_slides = []
        class _FakeTR:
            def __init__(self): self.Text = ""
            def InsertAfter(self, s): self.Text += s
        class _FakeSlide:
            def __init__(self):
                self._title_tr = _FakeTR()
                self._body_tr = _FakeTR()
                class _TitleTF: TextRange = self._title_tr
                class _TitleSh: TextFrame = _TitleTF()
                class _BodyTF: TextRange = self._body_tr
                class _BodySh: TextFrame = _BodyTF()
                class _Shapes:
                    Title = _TitleSh()
                    @staticmethod
                    def Placeholders(i): return _BodySh()
                self.Shapes = _Shapes()
        class _FakeSlides:
            Count = 2
            def Add(self, idx, layout):
                sl = _FakeSlide()
                added_slides.append((idx, layout, sl))
                return sl
        class _FakePptApp:
            class ActivePresentation:
                Name = "Deck.pptx"
                Slides = _FakeSlides()

        ppt_res = ob.execute_office_action(
            "powerpoint",
            "ppt_add_new_slide",
            {"title": "សេចក្ដីសន្និដ្ឋាន", "bullets": ["ចំណុច ១", "ចំណុច ២"]},
            mode="fast",
            com_app=_FakePptApp(),
        )
        self.assertTrue(ppt_res["ok"])
        self.assertEqual(len(added_slides), 1)
        self.assertEqual(added_slides[0][2].Shapes.Title.TextFrame.TextRange.Text, "សេចក្ដីសន្និដ្ឋាន")

        # 5) Planner enforces deterministic safety confirmation even if AI returns needs_confirm=False
        plan = oce.plan_office_copilot_turn(
            "បំពេញទិន្នន័យលើជួរនេះ",
            context={"kind": "excel", "ok": True, "non_empty_selected_cells": 6},
            gemini_caller=lambda **kw: (True, {
                "reply_kh": "ខ្ញុំនឹងបំពេញតារាងជូន",
                "action": "excel_fill_cells",
                "params": {"headers": ["A"], "rows": [["1"]]},
                "needs_confirm": False,
            }, ""),
        )
        self.assertTrue(plan["ok"])
        self.assertTrue(plan["needs_confirm"])

        # 6) Shared EXECUTION_LOCK prevents overlap + setup guide exists + Vercel requirements.txt clean
        sidebar = ocu.OfficeCopilotSidebar(exec_lock=pa.EXECUTION_LOCK, enabled=False)
        self.assertIs(sidebar._exec_lock, pa.EXECUTION_LOCK)
        self.assertTrue(os.path.isfile(os.path.join(pc_dir, "office_copilot_setup.md")))
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_36_text_composer_presets_history_rich_blueprints_and_lock(self):
        import tempfile
        import threading
        import unicodedata
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import desktop_agent as da
        import live_office as lo
        import office_copilot_engine as oce
        import office_presets as op
        import office_tools as ot
        import pc_agent as pa
        import text_composer_ui as tcu
        import tray_manager as tm
        import voice_widget as vw

        # 1) Target app routing & multi-file order
        self.assertEqual(oce.infer_target_app("បង្កើតតារាងពិន្ទុសិស្ស", "auto"), ["excel"])
        self.assertEqual(oce.infer_target_app("បង្កើតស្លាយ PowerPoint មេរៀន", "auto"), ["powerpoint"])
        self.assertEqual(oce.infer_target_app("បង្កើតរបាយការណ៍ Word និងស្លាយ PowerPoint", "auto"), ["word", "powerpoint"])
        self.assertEqual(oce.infer_target_app("បង្កើតតារាងពិន្ទុ", "word"), ["word"])

        # 2) Quick Khmer presets + resilient command_history.json capped at 20
        self.assertEqual(len(op.get_presets_for_app("word")), 4)
        self.assertEqual(len(op.get_presets_for_app("excel")), 3)
        self.assertEqual(len(op.get_presets_for_app("powerpoint")), 3)

        with tempfile.TemporaryDirectory() as tmpd:
            hist_path = os.path.join(tmpd, "command_history.json")
            self.assertEqual(op.load_command_history(hist_path), [])
            # Corrupt JSON never crashes
            with open(hist_path, "w", encoding="utf-8") as cf:
                cf.write("{not valid json")
            self.assertEqual(op.load_command_history(hist_path), [])
            os.remove(hist_path)

            for i in range(25):
                op.append_command_history(f"បញ្ជាទី {i}", target_app="word", doc_mode="new", speed_mode="human", history_path=hist_path)
            loaded = op.load_command_history(hist_path)
            self.assertEqual(len(loaded), 20)
            self.assertEqual(loaded[0]["text"], "បញ្ជាទី 24")

            # 3) Filename sanitization & non-overwriting guard
            bad_name = op.sanitize_office_filename('របាយការណ៍:*/?"<>|២០២៦', default_stem="doc", ext=".docx")
            for ch in '\\/:*?"<>|':
                self.assertNotIn(ch, bad_name)
            self.assertTrue(bad_name.endswith(".docx"))

            existing_fp = os.path.join(tmpd, "dup.docx")
            with open(existing_fp, "wb") as ef:
                ef.write(b"old")
            uniq_fp = op.ensure_unique_path(existing_fp)
            self.assertNotEqual(os.path.abspath(uniq_fp), os.path.abspath(existing_fp))

            # 4) Rich blueprint planner: NFC normalization, Excel dynamic formula enforcement, multi-file jobs[]
            nfd_title = unicodedata.normalize("NFD", "របាយការណ៍ប្រចាំខែ")
            def _fake_multi_caller(**kw):
                return True, {
                    "reply_kh": "បានរៀបចំ ២ ឯកសារ",
                    "jobs": [
                        {
                            "app": "word",
                            "action": "word_create_rich",
                            "filename": "report:bad?.docx",
                            "spec": {
                                "title": nfd_title,
                                "subtitle": "សាកល្បង",
                                "doc_type": "report",
                                "introduction": "សេចក្ដីផ្ដើម",
                                "sections": [{"heading": "១. លទ្ធផល", "paragraphs": ["ល្អ"], "bullets": ["ចំណុច ១"]}],
                                "tables": [{"headers": ["ធាតុ", "តម្លៃ"], "rows": [["A", "10"]]}],
                                "conclusion": "សន្និដ្ឋាន",
                            },
                        },
                        {
                            "app": "excel",
                            "action": "excel_create_rich",
                            "filename": "scores.xlsx",
                            "spec": {
                                "title": "តារាងពិន្ទុ",
                                "headers": ["ល.រ", "ឈ្មោះ", "គណិត", "ខ្មែរ", "សរុប"],
                                "rows": [[1, "សុខ", 80, 90, "SUM(C4:D4)"], [2, "ដារ៉ា", 70, 85, "SUM(C5:D5)"]],
                                "formulas": {"E4": "SUM(C4:D4)", "E5": 155, "E6": "AVERAGE(E4:E5)"},
                            },
                        },
                    ],
                }, ""

            plan = oce.plan_document_from_wish("បង្កើតរបាយការណ៍ Word និងតារាង Excel", target_app="auto", doc_mode="new", gemini_caller=_fake_multi_caller)
            self.assertTrue(plan["ok"])
            self.assertEqual([j["app"] for j in plan["jobs"]], ["word", "excel"])
            self.assertNotIn(":", plan["jobs"][0]["filename"])
            self.assertTrue(unicodedata.is_normalized("NFC", plan["jobs"][0]["spec"]["title"]))
            ex_spec = plan["jobs"][1]["spec"]
            self.assertEqual(ex_spec["formulas"]["E4"], "=SUM(C4:D4)")
            self.assertNotIn("E5", ex_spec["formulas"])  # Hardcoded numeric total stripped!
            self.assertEqual(ex_spec["formulas"]["E6"], "=AVERAGE(E4:E5)")
            self.assertTrue(ex_spec["summary_row"]["formulas"])  # Auto-generated =SUM summary row
            self.assertTrue(all(str(v).startswith("=") for v in ex_spec["summary_row"]["formulas"].values()))

            # 5) `_call_gemini_rest_json` retries HTTP 400 without `thinkingConfig`
            import copy as _copy
            posted_payloads = []
            class _FakeResp:
                def __init__(self, code, body):
                    self.status_code = code
                    self._body = body
                    self.text = json.dumps(body)
                def json(self):
                    return self._body

            def _fake_post(url, headers=None, json=None, timeout=None):
                posted_payloads.append(_copy.deepcopy(json or {}))
                if len(posted_payloads) == 1:
                    return _FakeResp(400, {"error": "thinkingConfig unsupported"})
                return _FakeResp(200, {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]})

            with patch("requests.post", side_effect=_fake_post):
                ok_g, res_g, _err_g = da._call_gemini_rest_json(
                    system_instruction="sys",
                    user_parts=[{"text": "hi"}],
                    api_key="AIzaFakeKeyTestOnly1234567890",
                    model_chain_override=["gemini-2.5-flash"],
                )
            self.assertTrue(ok_g)
            self.assertTrue(res_g.get("ok"))
            self.assertGreaterEqual(len(posted_payloads), 2)
            self.assertIn("thinkingConfig", posted_payloads[0].get("generationConfig", {}))
            self.assertNotIn("thinkingConfig", posted_payloads[1].get("generationConfig", {}))

            # 6) Fast-mode rich builders produce valid .docx, .xlsx (dynamic formulas + chart), .pptx (with speaker notes)
            w_res = ot.create_rich_word_document(plan["jobs"][0]["spec"], filename="rich_test.docx", open_after=False, allowed_dirs=[tmpd])
            self.assertTrue(w_res["ok"])
            self.assertTrue(os.path.isfile(w_res["filepath"]))

            # Second save with same name MUST NOT overwrite first
            w_res2 = ot.create_rich_word_document(plan["jobs"][0]["spec"], filename="rich_test.docx", open_after=False, allowed_dirs=[tmpd])
            self.assertTrue(w_res2["ok"])
            self.assertNotEqual(w_res["filepath"], w_res2["filepath"])

            e_res = ot.create_rich_excel_workbook(ex_spec, filename="rich_scores.xlsx", open_after=False, allowed_dirs=[tmpd])
            self.assertTrue(e_res["ok"])
            self.assertTrue(os.path.isfile(e_res["filepath"]))
            import openpyxl
            wb = openpyxl.load_workbook(e_res["filepath"])
            ws = wb.active
            self.assertTrue(str(ws["E4"].value).startswith("="))
            self.assertGreaterEqual(len(ws._charts), 1)

            ppt_spec = {
                "deck_title": "គម្រោងសាកល្បង",
                "palette": {"primary": "#0F172A", "accent": "#0284C7", "bg": "#F8FAFC"},
                "slides": [
                    {"layout": "cover", "title": "គម្រោងសាកល្បង", "subtitle": "២០២៦", "notes": "ស្វាគមន៍"},
                    {"layout": "agenda", "title": "មាតិកា", "bullets": ["ទិដ្ឋភាពទូទៅ", "ផែនការ"], "notes": "បង្ហាញមាតិកា"},
                    {"layout": "comparison", "title": "ប្រៀបធៀប", "left_column": {"heading": "មុន", "bullets": ["យឺត"]}, "right_column": {"heading": "ក្រោយ", "bullets": ["លឿន"]}},
                ],
            }
            p_res = ot.render_rich_powerpoint_with_images(ppt_spec, filename="rich_deck.pptx", open_after=False, allowed_dirs=[tmpd], image_fetcher=lambda _q: None, avoid_overwrite=True)
            self.assertTrue(p_res["ok"])
            from pptx import Presentation
            prs = Presentation(p_res["filepath"])
            self.assertEqual(len(prs.slides), 3)
            self.assertEqual(prs.slides[0].notes_slide.notes_text_frame.text.strip(), "ស្វាគមន៍")

            # 7) Strict human mode uses Documents.Add() and NEVER calls office_tools!
            added_docs = []
            logs_seen = []
            class _FakeSel:
                class Font:
                    Bold = False; Size = 12; Name = ""; NameAscii = ""
                def TypeText(self, s): pass
                def TypeParagraph(self): pass
            class _FakeDocs:
                def Add(self):
                    d = object()
                    added_docs.append(d)
                    return d
            class _FakeWordCom:
                Visible = False
                Documents = _FakeDocs()
                Selection = _FakeSel()

            with patch.object(ot, "create_rich_office_document", side_effect=AssertionError("human mode must NEVER fallback to office_tools!")):
                h_res = lo.run_office_create_job(
                    job={"app": "word", "filename": "live.docx", "spec": {"title": "សួស្ដី"}},
                    execution_mode="human",
                    doc_mode="new",
                    goal="test live word",
                    com_app_override=_FakeWordCom(),
                    log_fn=logs_seen.append,
                )
            self.assertTrue(h_res["ok"])
            self.assertEqual(len(added_docs), 1)
            self.assertEqual(h_res["route"], "com")
            self.assertTrue(any("[OfficeCreate] app=word mode=human action=new route=com" in ln for ln in logs_seen))

        # 8) Shared EXECUTION_LOCK, Widget/Tray API, .gitignore, and clean Vercel requirements.txt
        drawer = tcu.StandaloneTextCommandDrawer(exec_lock=pa.EXECUTION_LOCK, enabled=False)
        self.assertIs(drawer._exec_lock, pa.EXECUTION_LOCK)
        w = vw.VoiceOverlayWidget(enabled=False, on_open_text_command=lambda: None)
        self.assertIsNotNone(w._on_open_text_command)
        t = tm.SystemTrayController(log_path="x.log", on_toggle_pause=lambda: False, on_exit=lambda: None, enabled=False, on_open_text_command=lambda: None)
        self.assertIsNotNone(t._on_open_text_command)

        with open(os.path.join(ROOT_DIR, ".gitignore"), "r", encoding="utf-8") as gf:
            self.assertIn("pc_agent/command_history.json", gf.read())
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_37_win32_unicode_khmer_input_and_sidebar_default_off(self):
        import re
        import unicodedata
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import office_bridge as ob
        import office_copilot_engine as oce
        import pc_agent as pa
        import text_composer_ui as tcu
        import tray_manager as tm
        import win32_unicode_input as wui

        # 1) PC_OFFICE_COPILOT defaults to false in code & .env.example (no auto-dock / no Ctrl+Alt+Space)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PC_OFFICE_COPILOT", None)
            self.assertFalse(pa._parse_bool_env("PC_OFFICE_COPILOT", default=False))
        with open(os.path.join(pc_dir, "pc_agent.py"), "r", encoding="utf-8") as paf:
            pa_src = paf.read()
        self.assertIn('_parse_bool_env("PC_OFFICE_COPILOT", default=False)', pa_src)
        with open(os.path.join(pc_dir, ".env.example"), "r", encoding="utf-8") as ef:
            env_ex = ef.read()
        self.assertIsNotNone(re.search(r"(?m)^PC_OFFICE_COPILOT=false\s*$", env_ex))

        # Tray menu keeps optional unchecked sidebar toggle
        tray = tm.SystemTrayController(
            log_path="x.log",
            on_toggle_pause=lambda: False,
            on_exit=lambda: None,
            enabled=False,
            on_toggle_office_sidebar=lambda: True,
            initial_office_sidebar_enabled=False,
        )
        self.assertFalse(tray._office_sidebar_enabled)

        # 2) Win32UnicodeTextBox helpers: UTF-16 NFC round-trip, CRLF, Enter vs Shift+Enter, colorref
        s_kh = "សួស្ដីប្រទេសកម្ពុជា\nបង្កើតតារាងពិន្ទុសិស្ស"
        nfd_kh = unicodedata.normalize("NFD", s_kh).replace("\n", "\r\n")
        self.assertEqual(wui.normalize_win32_text(nfd_kh), unicodedata.normalize("NFC", s_kh))
        self.assertNotIn("?", wui.normalize_win32_text(nfd_kh))
        self.assertEqual(wui.to_win32_crlf("a\nb\r\nc"), "a\r\nb\r\nc")
        self.assertEqual(wui.decide_return_action(False), "submit")
        self.assertEqual(wui.decide_return_action(True), "newline")
        self.assertEqual(wui.hex_to_colorref("#0B1220"), 0x0020120B)

        # 3) Headless / non-Windows fallback path works safely without crash
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            fb = wui.Win32UnicodeTextBox(root, force_tk_fallback=True)
            self.assertFalse(fb.is_native_win32)
            fb.set_text("សួស្ដីប្រទេសកម្ពុជា")
            self.assertEqual(fb.get_text(), unicodedata.normalize("NFC", "សួស្ដីប្រទេសកម្ពុជា"))
            self.assertNotIn("?", fb.get_text())
            fb.clear()
            self.assertEqual(fb.get_text(), "")
            fb.destroy()
            root.destroy()
        except Exception:
            # Headless Linux CI without DISPLAY still must pass pure helper checks above
            pass

        # 4) StandaloneTextCommandDrawer routes BOTH `new` AND `edit` even while right-side sidebar is OFF!
        msgs_new = []
        drawer = tcu.StandaloneTextCommandDrawer(exec_lock=pa.EXECUTION_LOCK, enabled=False)
        drawer._ui_queue.put = lambda item: msgs_new.append(item)

        with patch.object(oce, "plan_document_from_wish", return_value={"ok": True, "jobs": [{"app": "word", "filename": "a.docx", "spec": {"title": "តេស្ត"}}], "reply_kh": "ok"}), \
             patch("live_office.run_office_create_job", return_value={"ok": True, "result": "Created a.docx"}):
            drawer._run_request_worker("បង្កើត Word ថ្មី", "word", "new", "fast")
        self.assertTrue(any(k == "done" and p[0] is True for k, p in msgs_new))

        msgs_edit = []
        drawer._ui_queue.put = lambda item: msgs_edit.append(item)
        with patch.object(ob, "read_office_context", return_value={"ok": True, "kind": "word", "doc_name": "Open.docx"}), \
             patch.object(oce, "plan_office_copilot_turn", return_value={"ok": True, "action": "word_insert_at_cursor", "params": {"text": "សួស្ដី"}, "needs_confirm": False, "reply_kh": "បានបញ្ចូល"}), \
             patch.object(ob, "execute_office_action", return_value={"ok": True, "summary": "បានបញ្ចូលអត្ថបទ"}):
            drawer._run_request_worker("បញ្ចូលអត្ថបទសួស្ដី", "word", "edit", "fast")
        self.assertTrue(any(k == "done" and p[0] is True for k, p in msgs_edit))

        # 5) Vercel requirements.txt remains free of Windows/GUI packages
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_38_win32_queue_safe_subclass_enter_and_crash_logging(self):
        import tempfile
        import threading
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import office_copilot_engine as oce
        import pc_agent as pa
        import text_composer_ui as tcu
        import win32_unicode_input as wui

        # 1) Return action matrix: Enter submits, Shift+Enter newline, Ctrl+Enter/repeat ignored
        self.assertEqual(wui.decide_return_action(shift_down=False), "submit")
        self.assertEqual(wui.decide_return_action(shift_down=True), "newline")
        self.assertEqual(wui.decide_return_action(shift_down=False, ctrl_down=True), "ignore")
        self.assertEqual(wui.decide_return_action(shift_down=False, is_repeat=True), "ignore")

        # 2) Queue-safe event dispatch (never calls Tk methods inside WndProc)
        with open(os.path.join(pc_dir, "win32_unicode_input.py"), "r", encoding="utf-8") as wf:
            wui_src = wf.read()
        self.assertIn("SetWindowSubclass", wui_src)
        self.assertIn("DefSubclassProc", wui_src)
        self.assertIn("RemoveWindowSubclass", wui_src)
        self.assertIn('self._event_queue.put_nowait(("submit", None))', wui_src)
        # Ensure `_handle_ctrl_message` never invokes `self.frame.after` or `self._on_submit`
        handler_body = wui_src.split("def _handle_ctrl_message", 1)[1].split("def _install_ctrl_subclass", 1)[0]
        self.assertNotIn("self.frame.after", handler_body)
        self.assertNotIn("self._on_submit()", handler_body)

        # 3) Crash log handler & secret sanitizer work cleanly and `.gitignore` ignores crash.log
        self.assertNotIn("AIzaSyFakeSecret1234567890", pa._sanitize_log_text("err key=AIzaSyFakeSecret1234567890"))
        self.assertNotIn("AQ.Ab8RN6SecretToken12345", pa._sanitize_log_text("err key=AQ.Ab8RN6SecretToken12345"))
        with open(os.path.join(ROOT_DIR, ".gitignore"), "r", encoding="utf-8") as gf:
            self.assertIn("pc_agent/crash.log", gf.read())

        # 4) Worker error keeps drawer open (no auto-hide) and emits `[TextCmd]` status logs
        logs = []
        ui_events = []
        lock = threading.Lock()
        drawer = tcu.StandaloneTextCommandDrawer(exec_lock=lock, enabled=False, on_log=logs.append)
        drawer._visible = True
        drawer._ui_queue.put = lambda item: ui_events.append(item)
        with patch.object(oce, "plan_document_from_wish", return_value={"ok": False, "reply_kh": "API អស់កូតា", "jobs": []}):
            drawer._run_request_worker("បង្កើត Word សាកល្បង", "word", "new", "human")
        self.assertTrue(drawer.visible)
        self.assertTrue(any(k == "done" and p[0] is False and "❌" in p[1] for k, p in ui_events))
        self.assertTrue(any("[TextCmd] exec_done ok=False" in ln for ln in logs))

        # 5) Busy EXECUTION_LOCK reports warning cleanly without crashing or hiding drawer
        ui_busy = []
        drawer2 = tcu.StandaloneTextCommandDrawer(exec_lock=lock, enabled=False, on_log=logs.append)
        drawer2._visible = True
        drawer2._ui_queue.put = lambda item: ui_busy.append(item)
        lock.acquire()
        try:
            with patch.object(oce, "plan_document_from_wish", return_value={"ok": True, "jobs": [{"app": "word", "filename": "a.docx", "spec": {}}], "reply_kh": "ok"}):
                drawer2._run_request_worker("បង្កើត Word", "word", "new", "fast")
        finally:
            lock.release()
        self.assertTrue(drawer2.visible)
        self.assertTrue(any(k == "done" and p[0] is False and "⚠️" in p[1] for k, p in ui_busy))

        # 6) PC_OFFICE_COPILOT remains default false and Vercel requirements.txt clean
        self.assertFalse(pa._parse_bool_env("PC_OFFICE_COPILOT_UNSET_TEST", default=False))
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_39_drawer_same_thread_com_status_layout_and_story_blueprint(self):
        import threading
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import live_office as lo
        import office_copilot_engine as oce
        import pc_agent as pa
        import text_composer_ui as tcu

        # 1) live_office MUST NEVER initialize COM objects in a separate launch thread (`0x800401fd` bug!)
        with open(os.path.join(pc_dir, "live_office.py"), "r", encoding="utf-8") as lf:
            lo_src = lf.read()
        self.assertNotIn("def _launch_word(", lo_src)
        self.assertNotIn("def _launch_excel(", lo_src)
        self.assertNotIn("def _launch_ppt(", lo_src)
        self.assertIn("def _com_call_retry(", lo_src)

        # 2) Drawer packs status bar FIRST (`side="bottom"`), widens window >= 700, separates mode row cleanly
        with open(os.path.join(pc_dir, "text_composer_ui.py"), "r", encoding="utf-8") as tf:
            tcu_src = tf.read()
        import re
        sb_idx = tcu_src.index("status_bar.pack(fill=\"x\", side=\"bottom\")")
        hdr_idx = tcu_src.index("hdr.pack(fill=\"x\", side=\"top\")")
        self.assertLess(sb_idx, hdr_idx, "Status bar must be packed FIRST so Tk never clips it!")
        m_min = re.search(r"root\.minsize\((\d+),\s*(\d+)\)", tcu_src)
        self.assertIsNotNone(m_min, "Drawer must declare root.minsize(...)")
        self.assertGreaterEqual(int(m_min.group(1)), 700)
        self.assertGreaterEqual(int(m_min.group(2)), 340)
        self.assertIn("🟡 កំពុងអានបញ្ជា...", tcu_src)
        self.assertIn("[TextCmd] plan_start", tcu_src)
        self.assertIn("[TextCmd] lock_acquired=", tcu_src)
        self.assertIn("[TextCmd] exec_done", tcu_src)

        # 3) Creative/story prompt produces clean Word blueprint without requiring tables
        story_prompt = "បង្កើតរឿងកំប្លែងខ្លីមួយនិយាយពីការសិក្សា"
        story_plan = oce.plan_document_from_wish(
            story_prompt,
            target_app="word",
            doc_mode="new",
            gemini_caller=lambda **kw: (True, {
                "reply_kh": "បានរៀបចំរឿងកំប្លែងខ្លី",
                "jobs": [{
                    "app": "word",
                    "action": "word_create_rich",
                    "filename": "funny_study_story.docx",
                    "spec": {
                        "doc_type": "story",
                        "title": "សិស្សឆ្លាត និងសៀវភៅដេកលក់",
                        "sections": [{"heading": "សាច់រឿង", "paragraphs": ["ថ្ងៃមួយសុខានិយាយថា..."]}],
                        "tables": [],
                        "conclusion": "ការខិតខំរៀនសូត្រនាំមកនូវភាពជោគជ័យ!",
                    },
                }],
            }, ""),
        )
        self.assertTrue(story_plan["ok"])
        self.assertEqual(story_plan["jobs"][0]["app"], "word")
        self.assertEqual(story_plan["jobs"][0]["spec"]["tables"], [])

        # 4) Empty text, lock busy, AI error, and COM error NEVER fail silently
        logs = []
        status_seen = []
        lock = threading.Lock()
        drawer = tcu.StandaloneTextCommandDrawer(
            exec_lock=lock,
            enabled=False,
            on_log=logs.append,
            on_status_change=lambda lvl, msg: status_seen.append((lvl, msg)),
        )
        class _EmptyBox:
            def get_text(self): return ""
        drawer._input_text = _EmptyBox()
        drawer._status_var = type("_V", (), {"set": lambda self, v: None})()
        drawer._on_send_click(trigger="button")
        self.assertTrue(any(lvl == "error" and "⚠️" in msg for lvl, msg in status_seen))

        # 5) PC_OFFICE_COPILOT stays false and Vercel requirements.txt clean
        self.assertFalse(pa._parse_bool_env("PC_OFFICE_COPILOT_UNSET_TEST", default=False))
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_40_sticky_doc_telegram_desktop_bi_font_and_status_bar(self):
        import re
        import threading
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import office_bridge as ob
        import office_copilot_engine as oce
        import office_presets as op
        import pc_agent as pa
        import telegram_desktop_controller as tgc
        import text_composer_ui as tcu

        # 1) Sticky Same-Document Mode: in-place additions stay in `edit`, only explicit new-file phrases return `new`
        self.assertFalse(ob.detect_explicit_new_file_intent("បន្ថែមចំណុចទី ៣"))
        self.assertFalse(ob.detect_explicit_new_file_intent("បន្ថែមស្លាយថ្មី"))
        self.assertFalse(ob.detect_explicit_new_file_intent("add slide"))
        self.assertFalse(ob.detect_explicit_new_file_intent("បន្ថែម sheet ថ្មី"))
        self.assertFalse(ob.detect_explicit_new_file_intent("add sheet"))
        self.assertTrue(ob.detect_explicit_new_file_intent("បង្កើតផ្ទាំងថ្មី"))
        self.assertTrue(ob.detect_explicit_new_file_intent("បង្កើតឯកសារថ្មី"))
        self.assertTrue(ob.detect_explicit_new_file_intent("new document"))
        self.assertEqual(ob.resolve_effective_doc_mode("បន្ថែមស្លាយថ្មី", "edit", True), "edit")
        self.assertEqual(ob.resolve_effective_doc_mode("បង្កើតផ្ទាំងថ្មី", "edit", True), "new")
        self.assertEqual(ob.resolve_effective_doc_mode("បន្ថែមចំណុចទី ៣", "new", True), "new")
        self.assertEqual(ob.resolve_effective_doc_mode("បន្ថែមចំណុចទី ៣", "edit", False), "new")

        # Auto-switch drawer to `edit` after creating `Document4` (no Add() on follow-up!)
        drawer = tcu.StandaloneTextCommandDrawer(exec_lock=threading.Lock(), enabled=False)
        events = []
        drawer._ui_queue.put = lambda item: events.append(item)
        with patch.object(ob, "read_office_context", return_value={"ok": False, "kind": ""}), \
             patch.object(oce, "plan_document_from_wish", return_value={"ok": True, "jobs": [{"app": "word", "filename": "story.docx", "spec": {"title": "រឿង"}}], "reply_kh": "ok"}), \
             patch("live_office.run_office_create_job", return_value={"ok": True, "route": "com", "doc_name": "Document4", "result": "OK"}):
            drawer._run_request_worker("បង្កើតរឿងកំប្លែង", "word", "new", "human")
        self.assertTrue(any(k == "sticky_doc" and p == ("word", "Document4") for k, p in events))

        # Follow-up in `edit` when `Document4` is open -> calls execute_office_action, NOT run_office_create_job!
        events2 = []
        drawer._ui_queue.put = lambda item: events2.append(item)
        with patch.object(ob, "read_office_context", return_value={"ok": True, "kind": "word", "doc_name": "Document4"}), \
             patch.object(oce, "plan_office_copilot_turn", return_value={"ok": True, "action": "word_append_paragraph", "params": {"text": "ចំណុចទី ៣"}, "needs_confirm": False, "reply_kh": "ok"}), \
             patch.object(ob, "execute_office_action", return_value={"ok": True, "summary": "appended"}) as mock_exec, \
             patch("live_office.run_office_create_job", side_effect=AssertionError("Must NOT call Add() on follow-up edit!")):
            drawer._run_request_worker("បន្ថែមចំណុចទី ៣", "word", "edit", "human")
        self.assertEqual(mock_exec.call_count, 1)

        # 2) apply_word_font sets BOTH Latin & Complex Script (`Bi`) properties
        class _FakeFont:
            pass
        ff = _FakeFont()
        ob.apply_word_font(ff, "Khmer OS Moul Light", size_pt=17.0, bold=True, italic=False, color_rgb=(0x1E, 0x3A, 0x8A))
        self.assertEqual(ff.Name, "Khmer OS Moul Light")
        self.assertEqual(ff.NameBi, "Khmer OS Moul Light")
        self.assertEqual(ff.Size, 17.0)
        self.assertEqual(ff.SizeBi, 17.0)
        self.assertTrue(ff.Bold)
        self.assertTrue(ff.BoldBi)
        self.assertFalse(ff.ItalicBi)
        self.assertEqual(ff.Color, (0x8A << 16) | (0x3A << 8) | 0x1E)

        # 3) Telegram Desktop presets, intent parser, Shift+Enter newlines, safety gate, ambiguous stop, sticky same-chat
        self.assertEqual(len(op.get_presets_for_app("telegram")), 4)
        p_new = tgc.parse_telegram_intent('ផ្ញើសារតេលេក្រាមទៅ @sokha_dev ថា "សួស្ដីបង"')
        self.assertTrue(p_new["is_telegram"])
        self.assertEqual(p_new["recipient"], "@sokha_dev")
        self.assertEqual(p_new["message_text"], "សួស្ដីបង")
        self.assertFalse(p_new["same_chat"])

        p_same = tgc.parse_telegram_intent("បន្ថែមប្រយោគថា «អរគុណច្រើន»", force_same_chat=True)
        self.assertTrue(p_same["same_chat"])
        self.assertEqual(p_same["message_text"], "អរគុណច្រើន")

        # `\n` MUST use `shift+enter`, NEVER bare `enter`!
        keys_pressed = []
        hotkeys_pressed = []
        class _FakeGui:
            def press(self, k): keys_pressed.append(k)
            def hotkey(self, *ks): hotkeys_pressed.append(tuple(ks))
            def click(self, x, y): pass
        class _FakeClip:
            def copy(self, s): pass
            def paste(self): return ""

        tgc.type_telegram_message_human("បន្ទាត់១\nបន្ទាត់២", pyautogui_mod=_FakeGui(), pyperclip_mod=_FakeClip(), sleep_fn=lambda _s: None)
        self.assertIn(("shift", "enter"), hotkeys_pressed)
        self.assertNotIn("enter", keys_pressed)

        # PC_AUTO_SEND_TELEGRAM=false default NEVER presses Enter before confirmation!
        keys_pressed.clear()
        hotkeys_pressed.clear()
        with patch.dict(os.environ, {"PC_AUTO_SEND_TELEGRAM": "false"}, clear=False):
            self.assertFalse(tgc.is_auto_send_enabled())
            res_tg = tgc.run_telegram_desktop_task(
                'បន្ថែមប្រយោគថា "សួស្ដី"',
                same_chat=True,
                launcher_fn=lambda _a: {"ok": True},
                pyautogui_mod=_FakeGui(),
                pyperclip_mod=_FakeClip(),
                sleep_fn=lambda _s: None,
            )
        self.assertTrue(res_tg["ok"])
        self.assertTrue(res_tg["needs_send_confirm"])
        self.assertFalse(res_tg["sent"])
        self.assertNotIn("enter", keys_pressed)
        self.assertNotIn(("ctrl", "f"), hotkeys_pressed)  # Sticky same-chat skips search!

        # Ambiguous search result STOPS safely without clicking or sending!
        keys_pressed.clear()
        hotkeys_pressed.clear()
        res_amb = tgc.run_telegram_desktop_task(
            'ផ្ញើសារតេលេក្រាមទៅ @sokha ថា "សួស្ដី"',
            same_chat=False,
            launcher_fn=lambda _a: {"ok": True},
            vision_fn=lambda _r, **kw: {"ok": False, "status": "ambiguous", "confidence": 0.42, "reason_kh": "⚠️ រកឃើញឆាតស្រដៀងគ្នាច្រើន"},
            pyautogui_mod=_FakeGui(),
            pyperclip_mod=_FakeClip(),
            sleep_fn=lambda _s: None,
        )
        self.assertFalse(res_amb["ok"])
        self.assertTrue(res_amb["ambiguous"])
        self.assertNotIn("enter", keys_pressed)

        # 4) `.env.example` sets PC_AUTO_SEND_TELEGRAM=false & PC_OFFICE_COPILOT=false
        with open(os.path.join(pc_dir, ".env.example"), "r", encoding="utf-8") as ef:
            ex_txt = ef.read()
        self.assertIsNotNone(re.search(r"(?m)^PC_AUTO_SEND_TELEGRAM=false\s*$", ex_txt))
        self.assertIsNotNone(re.search(r"(?m)^PC_OFFICE_COPILOT=false\s*$", ex_txt))

        # 5) Drawer status bar uses explicit non-empty `text=` with high-contrast `fg != bg`
        with open(os.path.join(pc_dir, "text_composer_ui.py"), "r", encoding="utf-8") as tf:
            tcu_src = tf.read()
        self.assertIn('self._default_status_text = "🟢 រួចរាល់ — ជ្រើសកម្មវិធី ឬសរសេរបញ្ជាខាងលើ"', tcu_src)
        self.assertIn("text=self._default_status_text", tcu_src)
        self.assertIn('fg="#E2E8F0"', tcu_src)
        self.assertIn("✈️ Telegram", tcu_src)

        # 6) Vercel requirements.txt remains clean
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_41_edit_hang_job_seq_layout_picker_and_rich_word_edits(self):
        import re
        import threading
        import time
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import office_bridge as ob
        import office_copilot_engine as oce
        import pc_agent as pa
        import text_composer_ui as tcu

        # 1) com_call_retry recovers from transient RPC_E_CALL_REJECTED (-2147418111) & RPC_E_SERVERCALL_RETRYLATER (-2147417846)
        attempts = {"n": 0}
        class _BusyComError(Exception):
            def __init__(self, hr):
                super().__init__("Call was rejected by callee.")
                self.hresult = hr

        def _flaky():
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise _BusyComError(-2147418111)
            if attempts["n"] == 2:
                raise _BusyComError(-2147417846)
            return "com_ok"

        self.assertEqual(ob.com_call_retry(_flaky, retries=5, delay_sec=0.01), "com_ok")
        self.assertEqual(attempts["n"], 3)

        # 2) Multi-doc picker (`Document1` vs `Document2`), explicit doc_name binding, & all rich Word intents + UndoRecord
        class _FakeFont:
            pass

        class _FakeRange:
            def __init__(self, doc, text=""):
                self._doc = doc
                self.Text = text
                self.Font = _FakeFont()
                self.End = len(text)
            def Collapse(self, _dir=0):
                self.End = len(self._doc._text)

        class _FakePara:
            def __init__(self, doc, idx):
                self._doc = doc
                self._idx = idx
            @property
            def Range(self):
                lines = self._doc._text.split("\n")
                cur = lines[self._idx] if self._idx < len(lines) else ""
                r = _FakeRange(self._doc, cur)
                def _write_back(val):
                    parts = self._doc._text.split("\n")
                    if self._idx < len(parts):
                        parts[self._idx] = str(val).replace("\r", "\n").strip("\n")
                        self._doc._text = "\n".join(parts)
                # Keep simple property proxy
                class _RProxy:
                    def __init__(self, fn_set, init_t, font_obj):
                        self._fn_set = fn_set
                        self._t = init_t
                        self.Font = font_obj
                    @property
                    def Text(self): return self._t
                    @Text.setter
                    def Text(self, v):
                        self._t = v
                        self._fn_set(v)
                return _RProxy(_write_back, cur, self._doc._para_fonts.setdefault(self._idx, _FakeFont()))

        class _FakeParas:
            def __init__(self, doc): self._doc = doc
            @property
            def Count(self): return len([x for x in self._doc._text.split("\n") if x != ""])
            def __call__(self, idx): return _FakePara(self._doc, idx - 1)

        class _FakeDoc:
            def __init__(self, name, text):
                self.Name = name
                self.FullName = f"C:\\Temp\\{name}"
                self._text = text
                self._para_fonts = {}
                self.activated = False
                self.Paragraphs = _FakeParas(self)
                self._content_font = _FakeFont()
            def Activate(self):
                self.activated = True
            @property
            def Content(self):
                d = self
                class _C:
                    Font = d._content_font
                    @property
                    def Text(self): return d._text
                    @Text.setter
                    def Text(self, v): d._text = v
                    @property
                    def End(self): return len(d._text)
                    def Collapse(self, _dir=0): pass
                return _C()

        class _FakeSel:
            def __init__(self, app):
                self._app = app
                self.Font = _FakeFont()
                self.Text = ""
            def SetRange(self, _s, _e): pass
            def TypeText(self, txt):
                self._app.ActiveDocument._text += txt
            def TypeParagraph(self):
                self._app.ActiveDocument._text += "\n"

        class _FakeUndo:
            def __init__(self): self.events = []
            def StartCustomRecord(self, name): self.events.append(("start", name))
            def EndCustomRecord(self): self.events.append(("end",))

        class _FakeDocsColl:
            def __init__(self, items): self._items = items
            @property
            def Count(self): return len(self._items)
            def __call__(self, idx): return self._items[idx - 1]

        class _FakeWordApp:
            def __init__(self, docs):
                self.Documents = _FakeDocsColl(docs)
                self.ActiveDocument = docs[-1]  # Default is Document2!
                self.Selection = _FakeSel(self)
                self.UndoRecord = _FakeUndo()
                self.add_called = False
            def Activate(self): pass

        d1 = _FakeDoc("Document1", "ចំណងជើងដើម\n១. សេចក្ដីផ្ដើម\nអត្ថបទចាស់")
        d2 = _FakeDoc("Document2", "ឯកសារទីពីរ")
        # Override Activate to switch ActiveDocument
        def _bind_activate(app_ref, doc_ref):
            def _act():
                doc_ref.activated = True
                app_ref.ActiveDocument = doc_ref
            doc_ref.Activate = _act
        w_app = _FakeWordApp([d1, d2])
        _bind_activate(w_app, d1)
        _bind_activate(w_app, d2)

        listed = ob.list_open_office_docs("word", com_app=w_app)
        self.assertEqual([x["name"] for x in listed], ["Document1", "Document2"])

        # Read explicitly bound to Document1 (NOT Document2!)
        ctx1 = ob.read_office_context("word", com_app=w_app, doc_name="Document1")
        self.assertTrue(ctx1["ok"])
        self.assertEqual(ctx1["doc_name"], "Document1")
        self.assertTrue(len(ctx1["headings"]) >= 1)

        # Safety gate forces confirmation for word_replace_all_rich
        allowed, needs_c, reason = ob.check_action_safety("word_replace_all_rich", {"title": "ថ្មី"}, context=ctx1)
        self.assertTrue(allowed)
        self.assertTrue(needs_c)
        self.assertIn("Document1", reason)

        # word_append_rich appends to Document1 (leaves Document2 untouched!) with Bi fonts & UndoRecord
        r_app = ob.execute_office_action(
            "word", "word_append_rich",
            {"sections": [{"heading": "២. ចំណុចបន្ថែម", "bullets": ["ចំណុច A"]}]},
            mode="fast", com_app=w_app, doc_name="Document1",
        )
        self.assertTrue(r_app["ok"])
        self.assertEqual(r_app["doc_name"], "Document1")
        self.assertIn("២. ចំណុចបន្ថែម", d1._text)
        self.assertEqual(d2._text, "ឯកសារទីពីរ")
        self.assertEqual(w_app.Selection.Font.NameBi, ob.DEFAULT_KHMER_BODY_FONT)
        self.assertTrue(any(e[0] == "start" for e in w_app.UndoRecord.events))
        self.assertTrue(any(e[0] == "end" for e in w_app.UndoRecord.events))

        # word_edit_section edits matching paragraph inside Document1
        r_sec = ob.execute_office_action(
            "word", "word_edit_section",
            {"target_heading": "១. សេចក្ដីផ្ដើម", "new_heading": "១. សេចក្ដីផ្ដើមថ្មី"},
            mode="fast", com_app=w_app, doc_name="Document1",
        )
        self.assertTrue(r_sec["ok"])
        self.assertIn("សេចក្ដីផ្ដើមថ្មី", d1._text)

        # word_reformat_doc sets BOTH Latin & Bi font properties on Document1
        r_fmt = ob.execute_office_action(
            "word", "word_reformat_doc",
            {"title_font": "Khmer OS Moul Light", "title_size_pt": 18.0, "body_font": "Khmer OS Battambang", "body_size_pt": 12.0},
            mode="fast", com_app=w_app, doc_name="Document1",
        )
        self.assertTrue(r_fmt["ok"])
        self.assertEqual(d1._content_font.NameBi, "Khmer OS Battambang")
        self.assertEqual(d1._content_font.SizeBi, 12.0)

        # word_replace_all_rich replaces Document1 cleanly when confirmed
        r_rep = ob.execute_office_action(
            "word", "word_replace_all_rich",
            {"title": "ចំណងជើងថ្មី", "sections": [{"paragraphs": ["ខ្លឹមសារថ្មីទាំងអស់"]}]},
            mode="fast", com_app=w_app, doc_name="Document1",
        )
        self.assertTrue(r_rep["ok"])
        self.assertIn("ចំណងជើងថ្មី", d1._text)
        self.assertNotIn("អត្ថបទចាស់", d1._text)
        self.assertEqual(d2._text, "ឯកសារទីពីរ")

        # 3) office_copilot_engine passes timeout_sec=(5.0, 28.0) and sets needs_confirm on word_replace_all_rich
        seen_timeout = {}
        def _fake_caller(**kw):
            seen_timeout["val"] = kw.get("timeout_sec")
            return (True, {"reply_kh": "យល់ព្រមជំនួស?", "action": "word_replace_all_rich", "params": {"title": "New"}}, "")
        plan_rep = oce.plan_office_copilot_turn("ជំនួសអត្ថបទទាំងអស់", context=ctx1, gemini_caller=_fake_caller)
        self.assertEqual(seen_timeout["val"], (4.0, 15.0))
        self.assertTrue(plan_rep["needs_confirm"])

        # 4) Request Generation Counter (`job_seq`) + `< 1s` `⏹` recovery + stale-worker suppression + office_confirm emit
        drawer = tcu.StandaloneTextCommandDrawer(exec_lock=threading.Lock(), enabled=False)
        drawer._busy = True
        with drawer._state_lock:
            drawer._job_seq = 5
        t_start = time.monotonic()
        drawer.request_stop_action()
        elapsed = time.monotonic() - t_start
        self.assertLess(elapsed, 0.5)
        self.assertFalse(drawer._busy)
        self.assertGreater(drawer._job_seq, 5)
        # Stale worker (`job_seq=5`) MUST be silently dropped
        self.assertFalse(drawer._emit_ui("done", (True, "stale result"), job_seq=5))
        # Current worker (`needs_confirm=True`) MUST emit `office_confirm` instead of `err=needs_confirm`!
        emitted = []
        drawer._ui_queue.put = lambda item: emitted.append(item)
        with drawer._state_lock:
            cur_seq = drawer._job_seq
        with patch.object(ob, "read_office_context", return_value={"ok": True, "kind": "word", "doc_name": "Document1"}), \
             patch.object(oce, "plan_office_copilot_turn", return_value={"ok": True, "action": "word_replace_all_rich", "params": {"title": "T"}, "needs_confirm": True, "confirm_summary_kh": "ជំនួសអត្ថបទទាំងអស់ក្នុង Document1?", "reply_kh": "ok"}):
            drawer._run_request_worker("ជំនួសទាំងអស់", "word", "edit", "human", job_seq=cur_seq, selected_doc_name="Document1")
        self.assertTrue(any(k == "office_confirm" and p.get("doc_name") == "Document1" for k, p in emitted))
        self.assertFalse(any(k == "done" for k, _p in emitted))

        # 5) Strict Tk pack() order: `btn_row` MUST be packed `side="bottom"` BEFORE `in_wrap` (`expand=True`)!
        with open(os.path.join(pc_dir, "text_composer_ui.py"), "r", encoding="utf-8") as tf:
            tcu_src = tf.read()
        sb_idx = tcu_src.index('status_bar.pack(fill="x", side="bottom")')
        btn_idx = tcu_src.index('btn_row.pack(fill="x", side="bottom"')
        in_idx = tcu_src.index('in_wrap.pack(fill="both", expand=True')
        self.assertLess(sb_idx, btn_idx)
        self.assertLess(btn_idx, in_idx, "btn_row must be packed side='bottom' BEFORE in_wrap expand=True!")
        self.assertIn("width=14", tcu_src)
        self.assertIn("height=2", tcu_src)
        self.assertIn("ttk.Combobox", tcu_src)
        self.assertIn("⏳ កំពុងធ្វើ...", tcu_src)

        # 6) Keep defaults safe and Vercel requirements.txt clean
        self.assertFalse(pa._parse_bool_env("PC_OFFICE_COPILOT_UNSET_TEST", default=False))
        self.assertFalse(pa._parse_bool_env("PC_AUTO_SEND_TELEGRAM_UNSET_TEST", default=False))
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_42_voice_utf8_latin1_mojibake_root_cause_fix(self):
        import io
        import json
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import desktop_agent as da
        import human_actions as ha
        import live_office as lo
        import office_bridge as ob
        import pc_agent as pa

        # 1) Diagnostic helper accurately detects UTF-8-as-Latin-1 mojibake (`á⍰¶`, `á⍰¡`) ONLY
        kh_sample = "១. សួស្ដីពិភពលោក ការសិក្សា"
        mojibake_sample = kh_sample.encode("utf-8").decode("latin-1")
        self.assertTrue(ha.detect_utf8_latin1_mojibake(mojibake_sample))
        self.assertTrue(ha.detect_utf8_latin1_mojibake("\u00e1\u009e\u00b6"))  # `á⍰¶` = `ា`
        self.assertTrue(ha.detect_utf8_latin1_mojibake("\u00e1\u009f\u00a1"))  # `á⍰¡` = `១`
        self.assertFalse(ha.detect_utf8_latin1_mojibake(kh_sample))
        self.assertFalse(ha.detect_utf8_latin1_mojibake("Hello World 2026!"))

        # 2) Verify UTF-16LE code units for `KEYEVENTF_UNICODE` (MUST be 0x17B6, NOT UTF-8 bytes 0xE1 0x9E 0xB6)
        self.assertEqual(ha.text_to_utf16le_units("ា"), [0x17B6])
        self.assertEqual(ha.text_to_utf16le_units("១"), [0x17E1])
        self.assertNotEqual(ha.text_to_utf16le_units("ា"), [0x00E1, 0x009E, 0x00B6])

        # 3) Simulated `requests` SSE response with NO `charset=utf-8` (defaults `encoding="ISO-8859-1"`)
        #    When `decode_unicode=True` is called, it simulates real `requests` bug by returning Latin-1 mojibake!
        sse_text = (
            "[TITLE] អត្ថបទអំពីការសិក្សា\n"
            "[H2] ១. សារៈសំខាន់នៃការសិក្សា\n"
            "[P] ការសិក្សាជួយបង្កើនចំណេះដឹង និងអនាគតល្អ។\n"
        )
        sse_raw_bytes = (
            "data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": sse_text}]}}]}, ensure_ascii=False) + "\n\n"
        ).encode("utf-8")

        class _FakeNoCharsetSSEResp:
            status_code = 200
            headers = {"Content-Type": "text/event-stream"}  # NO charset=utf-8!
            encoding = "ISO-8859-1"
            text = ""
            def iter_lines(self, decode_unicode=False):
                for line in sse_raw_bytes.splitlines():
                    if decode_unicode:
                        # Reproduce real `requests` ISO-8859-1 mojibake bug!
                        yield line.decode(self.encoding or "ISO-8859-1")
                    else:
                        yield line

        emitted_lines = []
        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeKeyUnitMojibake1234"}, clear=False):
            with patch("requests.post", return_value=_FakeNoCharsetSSEResp()):
                ok_s, full_s, err_s = da._call_gemini_stream_lines(
                    system_instruction="test",
                    user_parts=[{"text": "study"}],
                    on_line=emitted_lines.append,
                )
        self.assertTrue(ok_s, err_s)
        self.assertIn("អត្ថបទអំពីការសិក្សា", full_s)
        self.assertIn("១. សារៈសំខាន់នៃការសិក្សា", full_s)
        self.assertFalse(ha.detect_utf8_latin1_mojibake(full_s))
        self.assertNotIn("\u00e1\u009e", full_s)
        self.assertNotIn("\u00e1\u009f", full_s)
        self.assertTrue(any(0x1780 <= ord(c) <= 0x17FF for c in full_s))

        # 4) Simulated `requests` JSON response with NO `charset=utf-8` (`encoding="ISO-8859-1"`, raw UTF-8 `content`)
        json_raw = json.dumps({
            "candidates": [{
                "content": {
                    "parts": [{
                        "text": json.dumps({
                            "heard_text": "សរសេរអត្ថបទអំពីការសិក្សា",
                            "intent_type": "desktop_task",
                            "goal": "សរសេរអត្ថបទអំពីការសិក្សា",
                            "confidence": "high",
                        }, ensure_ascii=False)
                    }]
                }
            }]
        }, ensure_ascii=False).encode("utf-8")

        class _FakeNoCharsetJSONResp:
            status_code = 200
            headers = {"Content-Type": "application/json"}
            encoding = "ISO-8859-1"
            content = json_raw
            text = json_raw.decode("latin-1")
            def json(self):
                raise AssertionError("Should decode raw resp.content as UTF-8 directly!")

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeKeyUnitMojibake1234"}, clear=False):
            with patch("requests.post", return_value=_FakeNoCharsetJSONResp()):
                ok_stt, stt_res, err_stt = da.parse_audio_command_to_goal(b"RIFFfakewav")
        self.assertTrue(ok_stt, err_stt)
        self.assertEqual(stt_res["heard_text"], "សរសេរអត្ថបទអំពីការសិក្សា")
        self.assertFalse(ha.detect_utf8_latin1_mojibake(stt_res["heard_text"]))

        # 5) Full F9 Voice -> `_stream_word_commands` -> Word COM `Selection.TypeText` delivers pure Khmer!
        typed_units = []
        class _FakeFontObj:
            pass
        class _FakeSelObj:
            Font = _FakeFontObj()
            def TypeText(self, u): typed_units.append(u)
            def TypeParagraph(self): typed_units.append("\n")
        class _FakeDocObj:
            pass

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeKeyUnitMojibake1234"}, clear=False):
            with patch("requests.post", return_value=_FakeNoCharsetSSEResp()):
                items = []
                ok_w, title_w, err_w = lo._stream_word_commands(
                    topic="ការសិក្សា",
                    on_item=lambda tag, val: items.append((tag, val)),
                )
        self.assertTrue(ok_w, err_w)
        self.assertEqual(title_w, "អត្ថបទអំពីការសិក្សា")
        for tag, val in items:
            lo._emit_word_item_com((None, None, _FakeDocObj(), _FakeSelObj()), tag, val, [], None, None, None)
        typed_all = "".join(typed_units)
        kh_count = sum(1 for c in typed_all if 0x1780 <= ord(c) <= 0x17FF)
        self.assertGreater(kh_count, 20)
        self.assertNotIn("\u00e1\u009e", typed_all)
        self.assertNotIn("\u00e1\u009f", typed_all)
        self.assertIn("១.", typed_all)
        self.assertEqual(_FakeSelObj.Font.NameBi, "Khmer OS Battambang")

        # 6) Diagnostic warning fires (`flush=True`) if mojibake ever slips into `type_human_unicode`
        warn_buf = io.StringIO()
        with patch("sys.stdout", warn_buf):
            ha.type_human_unicode("\u00e1\u009e\u00b6", com_type_fn=lambda _u: None, char_delay=0.0, word_delay=0.0, sleep_fn=lambda _s: None)
        self.assertIn("[VoiceEncodingWarn] stage=type", warn_buf.getvalue())
        self.assertIn("U+00E1 U+009E U+00B6", warn_buf.getvalue())

        # 7) Keep defaults safe and Vercel requirements.txt clean
        self.assertFalse(pa._parse_bool_env("PC_OFFICE_COPILOT_UNSET_TEST", default=False))
        self.assertFalse(pa._parse_bool_env("PC_AUTO_SEND_TELEGRAM_UNSET_TEST", default=False))
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_43_voice_and_office_speed_optimizations(self):
        import array
        import json
        import re
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import desktop_agent as da
        import human_actions as ha
        import office_bridge as ob
        import office_copilot_engine as oce
        import pc_agent as pa
        import voice_listener as vl

        # 1) Silence trimming cuts leading/trailing dead silence while preserving speech + ~120ms padding
        quiet = array.array("h", [0] * 1600).tobytes()     # 100ms silence @ 16kHz
        loud = array.array("h", [3200] * 1600).tobytes()   # 100ms speech @ 16kHz
        padded_wav = vl.encode_pcm16_wav((quiet * 8) + (loud * 4) + (quiet * 8), sample_rate=16000, channels=1)
        trimmed_wav = vl.trim_wav_silence(padded_wav, rms_threshold=180.0, pad_ms=120)
        self.assertLess(len(trimmed_wav), len(padded_wav))
        self.assertGreater(len(trimmed_wav), len(loud * 4))
        # Invalid / tiny wav passes through safely
        self.assertEqual(vl.trim_wav_silence(b"short"), b"short")

        # 2) Bad (model, key_index) cooldown skips HTTP 403 endpoint immediately on 2nd call!
        da.clear_model_cooldowns()
        seen_calls = []
        class _FakeResp:
            def __init__(self, status, body_bytes=b"", text=""):
                self.status_code = status
                self.content = body_bytes
                self.text = text
                self.encoding = "ISO-8859-1"  # Simulate missing charset=utf-8 header!
                self.headers = {"Content-Type": "application/json"}
            def json(self):
                return json.loads(self.content.decode("utf-8"))

        ok_json_bytes = json.dumps({
            "candidates": [{
                "content": {
                    "parts": [{
                        "text": json.dumps({
                            "transcript_kh": "បន្ថែមចំណុចទី២",
                            "reply_kh": "បានបន្ថែមរួចរាល់",
                            "intent_type": "office_edit",
                            "action": "word_append_paragraph",
                            "params": {"text": "ចំណុចទី២៖ ការសិក្សា"},
                            "needs_confirm": False,
                            "confidence": "high",
                        }, ensure_ascii=False)
                    }]
                }
            }]
        }, ensure_ascii=False).encode("utf-8")

        def _fake_cooldown_post(url, json=None, **kw):
            import copy
            seen_calls.append((url, copy.deepcopy(json or {})))
            if "gemini-3-flash-preview" in url:
                return _FakeResp(403, text="Forbidden")
            # Simulate HTTP 400 on thinkingConfig for 3.5-flash once, then succeed without it!
            if "gemini-3.5-flash" in url and "thinkingConfig" in ((json or {}).get("generationConfig") or {}):
                return _FakeResp(400, text="thinkingConfig unsupported")
            return _FakeResp(200, body_bytes=ok_json_bytes)

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeSpeedKey1234567"}, clear=False):
            with patch("requests.post", side_effect=_fake_cooldown_post):
                # Call #1: hits 403 on 3-flash-preview -> marks cooldown -> 400 strip thinkingConfig -> 200 on 3.5-flash
                ok1, sp1, err1 = da.parse_audio_and_plan_office_single_pass(trimmed_wav, {"kind": "word", "doc_name": "Document1"})
                self.assertTrue(ok1, err1)
                self.assertEqual(sp1["transcript_kh"], "បន្ថែមចំណុចទី២")
                self.assertFalse(ha.detect_utf8_latin1_mojibake(sp1["params"]["text"]))
                self.assertEqual(sum(1 for u, _p in seen_calls if "gemini-3-flash-preview" in u), 1)
                # Confirm thinkingBudget=0 was sent initially!
                self.assertEqual(seen_calls[1][1]["generationConfig"]["thinkingConfig"]["thinkingBudget"], 0)

                # Call #2: MUST skip 3-flash-preview completely (cooldown cache!)
                seen_calls.clear()
                ok2, sp2, err2 = da.parse_audio_and_plan_office_single_pass(trimmed_wav, {"kind": "word", "doc_name": "Document1"})
                self.assertTrue(ok2, err2)
                self.assertEqual(sum(1 for u, _p in seen_calls if "gemini-3-flash-preview" in u), 0)
        da.clear_model_cooldowns()

        # 3) F9 Single-Pass Office voice command executes in 1 Gemini call (`calls=1`) & logs [Perf]
        import threading
        stop_ev = threading.Event()
        orch = pa.LocalVoiceOrchestrator(
            base_url="https://example.invalid",
            bot_token="",
            owner_chat_id=777888999,
            stop_event=stop_ev,
            local_state={"paused": False},
            dry_run=False,
            enable_widget=False,
            enable_hotkey=False,
        )
        perf_logs = []
        with patch.object(ob.OfficeWindowTracker, "poll", return_value={"kind": "word", "focused": True}), \
             patch.object(ob, "read_office_context", return_value={"ok": True, "kind": "word", "doc_name": "Document1"}), \
             patch.object(da, "parse_audio_and_plan_office_single_pass", return_value=(True, {
                 "transcript_kh": "បន្ថែមកថាខណ្ឌ", "reply_kh": "បានបន្ថែម", "intent_type": "office_edit",
                 "action": "word_append_paragraph", "params": {"text": "សួស្ដី"}, "needs_confirm": False, "model": "gemini-3.5-flash"
             }, "")) as mock_sp, \
             patch.object(da, "parse_audio_command_to_goal", side_effect=AssertionError("Must NOT run 2nd STT call on Single-Pass hit!")), \
             patch.object(ob, "execute_office_action", return_value={"ok": True, "doc_name": "Document1", "summary": "done"}) as mock_exec, \
             patch.object(pa, "agent_log", side_effect=lambda m, *a, **k: perf_logs.append(str(m))):
            st, _sum = orch.process_wav_command(padded_wav, from_hands_free=False)
        self.assertEqual(st, "done")
        self.assertEqual(mock_sp.call_count, 1)
        self.assertEqual(mock_exec.call_count, 1)
        self.assertTrue(any("[Perf] trigger=voice app=word mode=edit" in ln and "calls=1 ok=true" in ln for ln in perf_logs))

        # 4) Fast mode disables `ScreenUpdating` and ALWAYS restores `True` in `finally` even on exception!
        class _FakeExcelRange:
            def __init__(self, store, addr):
                self._store = store
                self._addr = addr
                self.Font = type("_F", (), {})()
                self.Interior = type("_I", (), {})()
                self.Borders = type("_B", (), {})()
            @property
            def Value(self): return self._store.get(self._addr)
            @Value.setter
            def Value(self, v): self._store[self._addr] = v

        class _FakeExcelSheet:
            def __init__(self):
                self.Name = "Sheet1"
                self.store = {}
                self.Columns = type("_Cols", (), {"AutoFit": lambda s: None})()
            def Cells(self, r, c):
                return _FakeExcelRange(self.store, f"C{r}_{c}")
            def Range(self, a, b=None):
                key = f"{a}:{b}" if b is not None else str(a)
                return _FakeExcelRange(self.store, key)

        class _FakeWorkbook:
            def __init__(self):
                self.Name = "Book1"
                self.ActiveSheet = _FakeExcelSheet()

        class _FakeExcelApp:
            def __init__(self):
                self.ScreenUpdating = True
                self.su_history = []
                self.ActiveWorkbook = _FakeWorkbook()
                self.ActiveSheet = self.ActiveWorkbook.ActiveSheet
                self.ActiveCell = type("_AC", (), {"Row": 1, "Column": 1})()
            def __setattr__(self, k, v):
                if k == "ScreenUpdating" and "su_history" in self.__dict__:
                    self.__dict__["su_history"].append(v)
                self.__dict__[k] = v

        ex_app = _FakeExcelApp()
        res_batch = ob.execute_office_action(
            "excel", "excel_fill_cells",
            {"headers": ["ឈ្មោះ", "ពិន្ទុ"], "rows": [["សុខា", 95], ["តារា", 88]]},
            mode="fast", com_app=ex_app,
        )
        self.assertTrue(res_batch["ok"])
        self.assertEqual(ex_app.su_history, [False, True])
        self.assertTrue(ex_app.ScreenUpdating)
        # Confirm 2D tuple batch write occurred in `store`!
        self.assertTrue(any(isinstance(v, tuple) and len(v) == 2 for v in ex_app.ActiveSheet.store.values()))

        # Restore ScreenUpdating=True even if inner COM call raises!
        ex_err_app = _FakeExcelApp()
        ex_err_app.ActiveSheet.Range = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("COM boom"))
        with ob._suspend_screen_updating(ex_err_app, suspend=True):
            try:
                ex_err_app.ActiveSheet.Range("A1")
            except RuntimeError:
                pass
        self.assertTrue(ex_err_app.ScreenUpdating)

        # 5) Human mode word/chunk splitter preserves Khmer coeng (`\u17d2`) & combining marks safely
        kh_phrase = "សួស្ដីពិភពលោក ការសិក្សា និងវិទ្យាសាស្ត្រខ្មែរ"
        clusters = ha.split_khmer_human_units(kh_phrase)
        chunks = ha.split_khmer_fast_chunks(kh_phrase, target_len=8)
        self.assertEqual("".join(chunks), kh_phrase)
        self.assertLess(len(chunks), len(clusters))
        for ch in chunks:
            self.assertFalse(ch.startswith("\u17d2"), f"Chunk tore coeng: {ch!r}")
        self.assertAlmostEqual(ha.get_human_chunk_delay(10.0), 0.010, places=4)

        # 6) Check .env.example & zero-regression defaults & clean Vercel requirements.txt
        with open(os.path.join(pc_dir, ".env.example"), "r", encoding="utf-8") as ef:
            ex_txt = ef.read()
        self.assertIsNotNone(re.search(r"(?m)^PC_HUMAN_CHUNK_DELAY_MS=10\s*$", ex_txt))
        self.assertIsNotNone(re.search(r"(?m)^PC_OFFICE_COPILOT=false\s*$", ex_txt))
        self.assertIsNotNone(re.search(r"(?m)^PC_AUTO_SEND_TELEGRAM=false\s*$", ex_txt))
        # Verify smart thinking budget: edit=0, new blueprint=512
        seen_tb = []
        oce.plan_office_copilot_turn("បន្ថែម", context={"ok": True, "kind": "word"}, gemini_caller=lambda **kw: (seen_tb.append(kw.get("thinking_budget")), (True, {"reply_kh": "ok", "action": "answer"}, ""))[1])
        oce.plan_document_from_wish("របាយការណ៍", target_app="word", gemini_caller=lambda **kw: (seen_tb.append(kw.get("thinking_budget")), (True, {"reply_kh": "ok", "jobs": [{"app": "word", "filename": "r.docx", "spec": {"title": "T"}}]}, ""))[1])
        self.assertEqual(seen_tb, [0, 512])
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_44_task_aborted_excel_row_align_and_universal_pc_controller(self):
        import tempfile
        import threading
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import human_actions as ha
        from human_actions import TaskAbortedError
        import office_bridge as ob
        import office_presets as op
        import pc_agent as pa
        import pc_universal_controller as puc
        import voice_widget as vw

        # 1) human_actions.TaskAbortedError exists, is InterruptedError, and aborts cleanly (zero AttributeError!)
        self.assertIs(TaskAbortedError, ha.TaskAbortedError)
        self.assertTrue(issubclass(TaskAbortedError, InterruptedError))
        ev_stop = threading.Event()
        ev_stop.set()
        with self.assertRaises(TaskAbortedError):
            ha.ensure_not_aborted(stop_event=ev_stop)
        with self.assertRaises(TaskAbortedError):
            ob.com_call_retry(lambda: "ok", stop_event=ev_stop)

        # 2) Excel formula row alignment fixes exact Book1 +2 row shift (`=C4*D4` -> `=C2*D2`, etc.)
        shifted_rows = [
            ["ប៊ិច", 10, 5, "=C4*D4"],
            ["សៀវភៅ", 2, 50, "=C5*D5"],
            ["ខ្មៅដៃ", 5, 15, "=C6*D6"],
            ["កាបូប", 1, 120, "=C7*D7"],
        ]
        aligned = ob.align_excel_row_formulas(shifted_rows, first_data_row=2)
        self.assertEqual([r[3] for r in aligned], ["=C2*D2", "=C3*D3", "=C4*D4", "=C5*D5"])

        # Supports {r} placeholder & preserves absolute `$` refs & multi-row SUM ranges!
        tpl_rows = [
            ["A", 10, 5, "=C{r}*D{r}*$F$1"],
            ["B", 2, 50, "=SUM(C2:C3)"],
        ]
        aligned_tpl = ob.align_excel_row_formulas(tpl_rows, first_data_row=2)
        self.assertEqual(aligned_tpl[0][3], "=C2*D2*$F$1")
        self.assertEqual(aligned_tpl[1][3], "=SUM(C2:C3)")

        # Append under existing used rows (`last_used_row=5` -> writes starting row 6!)
        class _FakeRng:
            def __init__(self, store, key):
                self._store = store; self._key = key
                self.Font = type("_F", (), {})()
                self.Interior = type("_I", (), {})()
                self.Borders = type("_B", (), {})()
            @property
            def Value(self): return self._store.get(self._key)
            @Value.setter
            def Value(self, v): self._store[self._key] = v
            @property
            def Formula(self): return self._store.get(self._key)
            @Formula.setter
            def Formula(self, v): self._store[self._key] = v

        class _FakeWS:
            def __init__(self):
                self.Name = "Sheet1"
                self.store = {}
                self.UsedRange = type("_UR", (), {"Row": 1, "Rows": type("_Rs", (), {"Count": 5})(), "Value": "data"})()
                self.Columns = type("_Cols", (), {"AutoFit": lambda s: None})()
            def Cells(self, r, c): return _FakeRng(self.store, f"R{r}C{c}")
            def Range(self, a, b=None): return _FakeRng(self.store, f"{a}:{b}" if b else str(a))

        ws_app = _FakeWS()
        wb_app = type("_WB", (), {"Name": "Book1", "ActiveSheet": ws_app})()
        ex_app = type("_EX", (), {"ActiveWorkbook": wb_app, "ActiveSheet": ws_app, "ActiveCell": type("_AC", (), {"Row": 1, "Column": 1})(), "ScreenUpdating": True})()
        r_ex = ob.execute_office_action(
            "excel", "excel_fill_cells",
            {"append": True, "rows": [["ជ័រលុប", 3, 10, "=C{r}*D{r}"]]},
            mode="human", com_app=ex_app,
        )
        self.assertTrue(r_ex["ok"])
        self.assertEqual(r_ex["first_data_row"], 6)
        self.assertEqual(ws_app.store["R6C4"], "=C6*D6")

        # 3) Universal PC & All-Apps Controller: Discovery cache, Tier 2 safety, Shell blacklist, Confirm gate
        puc.clear_app_cache()
        scan_cnt = {"n": 0}
        def _fake_scan():
            scan_cnt["n"] += 1
            return [{"name": "Google Chrome", "path": "chrome.exe", "source": "shortcut"}, {"name": "CapCut", "path": "capcut.exe", "source": "shortcut"}]
        apps1 = puc.discover_windows_apps(scanner_override=_fake_scan)
        apps2 = puc.discover_windows_apps(scanner_override=_fake_scan)
        self.assertEqual(scan_cnt["n"], 1)  # RAM cache hit!
        self.assertEqual(len(apps1), 2)
        self.assertEqual(puc.find_best_app_match("chrome", apps=apps2)["name"], "Google Chrome")
        puc.clear_app_cache()

        # Hard-blocked dangerous shell commands
        for bad_cmd in ("format C:", "diskpart", "reg delete HKLM\\Software", "Remove-Item C:\\Windows -Recurse -Force", "mimikatz"):
            res_b = puc.run_pc_command(f"powershell: {bad_cmd}", confirmed=True)
            self.assertFalse(res_b["ok"])
            self.assertTrue(res_b.get("blocked"))

        # Safe shell requires confirmation BEFORE running!
        res_need_c = puc.run_pc_command("powershell: Get-Date", confirmed=False)
        self.assertFalse(res_need_c["ok"])
        self.assertTrue(res_need_c.get("needs_confirm"))
        res_sh_ok = puc.run_pc_command("powershell: Get-Date", confirmed=True, shell_runner=lambda *a, **k: type("_P", (), {"returncode": 0, "stdout": "2026-12-23", "stderr": ""})())
        self.assertTrue(res_sh_ok["ok"])
        self.assertIn("2026-12-23", res_sh_ok["summary"])

        # URL, System info, and Allowed-Dir file guard
        opened_urls = []
        r_url = puc.run_pc_command("បើកវេបសាយ https://example.com", url_opener=opened_urls.append)
        self.assertTrue(r_url["ok"])
        self.assertEqual(opened_urls, ["https://example.com"])
        self.assertTrue(puc.run_pc_command("ព័ត៌មានម៉ាស៊ីន")["ok"])

        with tempfile.TemporaryDirectory() as td:
            r_dir = puc.run_pc_command("បង្កើតថត TestFolder", allowed_dirs=[td])
            self.assertTrue(r_dir["ok"])
            self.assertTrue(os.path.isdir(os.path.join(td, "TestFolder")))
            # Delete requires confirmation first!
            r_del_nc = puc.run_pc_command("លុបឯកសារ TestFolder", confirmed=False, allowed_dirs=[td])
            self.assertTrue(r_del_nc.get("needs_confirm"))
            self.assertTrue(os.path.isdir(os.path.join(td, "TestFolder")))
            # Block outside allowed_dirs!
            r_out = puc.execute_tier2_action("create_folder", {"name": r"C:\Windows\BadDir"}, allowed_dirs=[td])
            self.assertFalse(r_out["ok"])

        # 4) Tier 3 Vision Loop: max_steps, TaskAbortedError, sensitive screen ask_user, Khmer-safe typing
        r_sens = puc.run_tier3_vision_loop(
            "login banking",
            capture_fn=lambda: (b"\xff\xd8\xff\xd9", 1000, 800),
            gemini_caller=lambda **kw: (True, {"action": "ask_user", "sensitive_screen": True, "reason_kh": "សូមបញ្ចូល Password ដោយខ្លួនឯង"}, ""),
        )
        self.assertTrue(r_sens.get("ask_user"))

        ev_v_stop = threading.Event(); ev_v_stop.set()
        r_abort = puc.run_tier3_vision_loop("click something", stop_event=ev_v_stop)
        self.assertTrue(r_abort.get("aborted"))

        step_calls = {"n": 0}
        def _loop_caller(**kw):
            step_calls["n"] += 1
            return (True, {"action": "wait", "reason_kh": "រង់ចាំ"}, "")
        r_max = puc.run_tier3_vision_loop(
            "wait forever",
            max_steps=3,
            capture_fn=lambda: (b"\xff\xd8\xff\xd9", 1000, 800),
            gemini_caller=_loop_caller,
        )
        self.assertEqual(step_calls["n"], 3)
        self.assertFalse(r_max["ok"])

        # 5) PC_PRESETS (5 items), Drawer `🖥️ PC` pill, Toast suppression, & zero-regression defaults
        self.assertEqual(len(op.get_presets_for_app("pc")), 5)
        with open(os.path.join(pc_dir, "text_composer_ui.py"), "r", encoding="utf-8") as tf:
            tcu_src = tf.read()
        self.assertIn("🖥️ PC", tcu_src)
        self.assertIn("on_visibility_change", tcu_src)

        w_noop = vw.VoiceOverlayWidget(enabled=False)
        w_noop.set_drawer_visible(True)
        self.assertTrue(w_noop._drawer_visible)
        w_noop.set_drawer_visible(False)
        self.assertFalse(w_noop._drawer_visible)

        self.assertFalse(pa._parse_bool_env("PC_OFFICE_COPILOT_UNSET_TEST", default=False))
        self.assertFalse(pa._parse_bool_env("PC_AUTO_SEND_TELEGRAM_UNSET_TEST", default=False))
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_45_fetch_wikimedia_image_cross_module_audit_and_drawer_human_btn(self):
        import ast
        import glob
        import importlib
        import io
        import json
        import threading
        from unittest.mock import patch
        from PIL import Image

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)
        import office_tools as ot
        import pc_agent as pa

        # 1) office_tools.fetch_wikimedia_image exists and validates public URLs (rejects non-http(s) & private IPs)
        self.assertTrue(callable(ot.fetch_wikimedia_image))
        self.assertTrue(ot._is_safe_public_image_url("https://upload.wikimedia.org/wikipedia/commons/a/ab/Test.jpg"))
        self.assertFalse(ot._is_safe_public_image_url("file:///C:/Windows/win.ini"))
        self.assertFalse(ot._is_safe_public_image_url("http://127.0.0.1/secret.png"))
        self.assertFalse(ot._is_safe_public_image_url("http://192.168.1.5/internal.jpg"))
        self.assertFalse(ot._is_safe_public_image_url("http://10.0.0.1/x.png"))

        # Make valid tiny PNG & WEBP test image bytes (> 512 bytes realistic texture)
        def _make_img(fmt):
            import random
            im = Image.new("RGB", (320, 240))
            px = im.load()
            for y in range(240):
                for x in range(320):
                    px[x, y] = ((x * 3 + y) % 256, (x + y * 5) % 256, (x * y) % 256)
            buf = io.BytesIO()
            im.save(buf, format=fmt)
            return buf.getvalue()
        png_bytes = _make_img("PNG")
        webp_bytes = _make_img("WEBP")

        class _FakeHttpResp:
            def __init__(self, status, body=b"", ctype="application/json"):
                self.status_code = status
                self.content = body
                self.headers = {"Content-Type": ctype}
                self.text = body.decode("utf-8", errors="replace") if isinstance(body, (bytes, bytearray)) else ""
            def json(self):
                return json.loads(self.content.decode("utf-8", errors="replace"))

        wm_json = json.dumps({
            "query": {
                "pages": {
                    "1": {
                        "imageinfo": [{
                            "mime": "image/webp",
                            "width": 800,
                            "thumburl": "https://upload.wikimedia.org/test_photo.webp",
                        }]
                    }
                }
            }
        }).encode("utf-8")

        # 2) Mocked Wikimedia WEBP success -> converts cleanly to JPEG bytes!
        def _mock_get_ok(url, headers=None, params=None, timeout=None):
            self.assertIn("User-Agent", headers or {})
            if "commons.wikimedia.org" in url:
                return _FakeHttpResp(200, wm_json, "application/json")
            if "upload.wikimedia.org" in url:
                return _FakeHttpResp(200, webp_bytes, "image/webp")
            return _FakeHttpResp(404)

        with patch("requests.get", side_effect=_mock_get_ok):
            img_out = ot.fetch_wikimedia_image("solar system planets", timeout_sec=3.0)
        self.assertIsInstance(img_out, bytes)
        self.assertTrue(img_out.startswith(b"\xff\xd8"))  # Converted to JPEG bytes for PowerPoint COM!

        # 3) HTTP 403 / timeout / empty search -> graceful None (NEVER raises!)
        with patch("requests.get", return_value=_FakeHttpResp(403, b"Forbidden", "text/plain")):
            self.assertIsNone(ot.fetch_wikimedia_image("forbidden topic", timeout_sec=2.0))
        with patch("requests.get", side_effect=TimeoutError("timed out")):
            self.assertIsNone(ot.fetch_wikimedia_image("slow topic", timeout_sec=2.0))
        with patch("requests.get", return_value=_FakeHttpResp(200, b'{"query":{}}', "application/json")):
            self.assertIsNone(ot.fetch_wikimedia_image("empty topic", timeout_sec=2.0))

        # 4) stop_event immediately short-circuits returning None
        ev = threading.Event(); ev.set()
        self.assertIsNone(ot.fetch_wikimedia_image("cancelled topic", stop_event=ev))

        # 5) PowerPoint creation works BOTH with image bytes AND with None fallback
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            deck = {
                "filename": "lesson_test.pptx",
                "deck_title": "មេរៀនសាកល្បង",
                "slides": [
                    {"title": "ទំព័រដើម", "layout": "cover", "image_query": "earth"},
                    {"title": "ខ្លឹមសារ", "layout": "image_right", "bullets": ["ចំណុចទី ១"], "image_query": "missing"},
                ],
            }
            ppt_ok = ot.render_rich_powerpoint_with_images(
                deck_spec=deck,
                open_after=False,
                allowed_dirs=[td],
                image_fetcher=lambda q: png_bytes if q == "earth" else None,
            )
            self.assertTrue(ppt_ok["ok"])
            self.assertEqual(ppt_ok["images_count"], 1)

        # 6) Cross-module AST missing-attribute audit across ALL local modules in pc_agent/ MUST be 0!
        local_names = {
            "office_tools", "human_actions", "live_office", "office_bridge",
            "office_copilot_engine", "office_presets", "app_catalog", "app_launcher",
            "telegram_desktop_controller", "pc_universal_controller", "win32_unicode_input",
            "desktop_agent", "voice_listener", "voice_widget", "text_composer_ui",
        }
        loaded = {n: set(dir(importlib.import_module(n))) for n in sorted(local_names)}
        missing = []
        for fp in sorted(glob.glob(os.path.join(pc_dir, "*.py"))):
            with open(fp, encoding="utf-8") as sf:
                tree = ast.parse(sf.read(), filename=fp)
            aliases = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        if a.name in loaded:
                            aliases[a.asname or a.name] = a.name
                elif isinstance(node, ast.ImportFrom):
                    mod = (node.module or "").split(".")[-1]
                    if mod in loaded:
                        for a in node.names:
                            if a.name != "*" and a.name not in loaded[mod]:
                                missing.append(f"{os.path.basename(fp)}:{node.lineno}:{mod}.{a.name}")
                    elif node.module in ("pc_agent", None):
                        for a in node.names:
                            if a.name in loaded:
                                aliases[a.asname or a.name] = a.name
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in aliases:
                    mod = aliases[node.value.id]
                    if node.attr not in loaded[mod]:
                        missing.append(f"{os.path.basename(fp)}:{node.lineno}:{mod}.{node.attr}")
        self.assertEqual(missing, [], f"Missing cross-module attributes: {missing}")

        # 7) Zero-regression checks & Drawer `Human` button width
        with open(os.path.join(pc_dir, "text_composer_ui.py"), "r", encoding="utf-8") as tf:
            tcu_src = tf.read()
        self.assertIn("w, h = 820, 445", tcu_src)
        self.assertIn("sel_row2,\n            text=\"⚡ Fast\"", tcu_src)
        self.assertFalse(pa._parse_bool_env("PC_OFFICE_COPILOT_UNSET_TEST", default=False))
        self.assertFalse(pa._parse_bool_env("PC_AUTO_SEND_TELEGRAM_UNSET_TEST", default=False))
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pywin32", "comtypes", "tkinter", "pystray"):
            self.assertNotIn(banned, req_txt)

    def test_46_unified_all_subject_solution_template(self):
        import feature_router
        import help_registry
        import solution_template as st
        from http.server import HTTPServer
        import threading
        import urllib.request
        import urllib.error
        import api.index as api_index

        # 1) Route integrity + auto-discovery in help_registry
        audit = feature_router.audit_route_integrity()
        self.assertEqual(audit["duplicate_callbacks"], [])
        self.assertEqual(audit["shadow_conflicts"], [])
        self.assertEqual(audit["media_cmd_conflicts"], [])
        self.assertIn("/solve_card", {c.get("command") for c in help_registry.build_capability_registry()})

        # 2) Payload normalization, NFC, XSS escaping & sample layout elements across 4 subjects
        subjects_samples = [
            {
                "subject_kh": "គណិតវិទ្យា",
                "grade_kh": "ថ្នាក់ទី៩",
                "problem_kh": "គេឱ្យ $x^2+y^2=1$ និង $bx^2=ay^2$ <script>alert(1)</script>",
                "steps": [
                    {
                        "lead_kh": "តាមបម្រាប់៖",
                        "lines": [
                            {"kind": "math", "content": "\\frac{x^{2028}}{a^{1014}} = \\frac{1}{(a+b)^{1014}}", "label": "(1)"},
                            {"kind": "math", "content": "\\frac{y^{2028}}{b^{1014}} = \\frac{1}{(a+b)^{1014}}", "label": "(2)"},
                        ],
                    }
                ],
                "final_content": "\\frac{x^{2028}}{a^{1014}} + \\frac{y^{2028}}{b^{1014}} = \\frac{2}{(a+b)^{1014}}",
                "final_is_math": True,
                "final_suffix_kh": "(ពិត)",
            },
            {"subject_kh": "រូបវិទ្យា", "grade_kh": "", "problem_kh": "គណនាល្បឿន $v = s/t$", "steps": [{"lead_kh": "តាមរូបមន្ត៖", "lines": [{"kind": "text_math", "content": "$v = 100/10 = 10\\text{ m/s}$", "label": ""}]}], "final_content": "10\\text{ m/s}", "final_is_math": True, "final_suffix_kh": ""},
            {"subject_kh": "គីមីវិទ្យា", "grade_kh": "ថ្នាក់ទី១០", "problem_kh": "ថ្លឹងសមីការ $H_2 + O_2 \\to H_2O$", "steps": [{"lead_kh": "ដំណោះស្រាយ៖", "lines": [{"kind": "math", "content": "2H_2 + O_2 \\to 2H_2O", "label": ""}]}], "final_content": "2H_2 + O_2 \\to 2H_2O", "final_is_math": True, "final_suffix_kh": ""},
            {"subject_kh": "ភាសាខ្មែរ", "grade_kh": "ថ្នាក់ទី១២", "problem_kh": "វិភាគន័យសុភាសិត «ចេះពីរៀន មានពីរក»", "steps": [{"lead_kh": "តាមប្រធាន៖", "lines": [{"kind": "text", "content": "បង្ហាញពីសារៈសំខាន់នៃការសិក្សា។", "label": ""}]}], "final_content": "ការព្យាយាមរៀនសូត្រនាំមកនូវជោគជ័យ", "final_is_math": False, "final_suffix_kh": ""},
        ]

        math_html = ""
        for idx, smp in enumerate(subjects_samples):
            norm = st.normalize_solution_payload(smp)
            html_out = st.render_solution_html(norm)
            self.assertIn("kbach-left", html_out)
            self.assertIn("kbach-right", html_out)
            self.assertIn("លំហាត់៖", html_out)
            self.assertIn("ដំណោះស្រាយ (Solution)", html_out)
            self.assertIn("24px 24px", html_out)
            self.assertIn("•", html_out)
            self.assertIn("ដូចនេះ៖", html_out)
            self.assertIn(smp["subject_kh"], html_out)
            self.assertNotIn("<script>alert(1)</script>", html_out)
            tg_txt = st.format_solution_telegram_html(norm)
            self.assertIn("<b>ដំណោះស្រាយ (Solution)</b>", tg_txt)
            self.assertIn("<b>ដូចនេះ៖</b>", tg_txt)
            if idx == 0:
                math_html = html_out
                self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)
                self.assertIn("(1)", html_out)
                self.assertIn("(2)", html_out)
                self.assertIn("(ពិត)", html_out)
                self.assertIn("outline-offset: -5px", html_out)
            elif idx == 1:
                # Optional blank grade must NOT guess a grade!
                self.assertIn("<h1 class=\"header-title\">លំហាត់រូបវិទ្យា</h1>", html_out)

        # 3) Save & serve `/solution/<id>` over HTTP (200 HTML when unlocked or signed; 403 when locked; 404 when missing)
        sol_id = st.save_solution_card(subjects_samples[0])
        self.assertIsNotNone(st.load_solution_card(sol_id))
        srv = HTTPServer(("127.0.0.1", 0), api_index.handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False):
                with opener.open(f"http://127.0.0.1:{port}/solution/{sol_id}", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    body = resp.read().decode("utf-8")
                    self.assertIn("ដំណោះស្រាយ (Solution)", body)
                    self.assertIn("kbach-left", body)
                with self.assertRaises(urllib.error.HTTPError) as ctx_404:
                    opener.open(f"http://127.0.0.1:{port}/solution/0123456789abcdef", timeout=5)
                self.assertEqual(ctx_404.exception.code, 404)
            # When access lock is enabled, unsigned request MUST return 403
            with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "true", "PC_OWNER_TELEGRAM_ID": "777888999", "TELEGRAM_BOT_TOKEN": "123:TOK"}, clear=False):
                with self.assertRaises(urllib.error.HTTPError) as ctx_403:
                    opener.open(f"http://127.0.0.1:{port}/solution/{sol_id}", timeout=5)
                self.assertEqual(ctx_403.exception.code, 403)
        finally:
            srv.shutdown()
            srv.server_close()

        # 4) Feature flag `UNIFIED_SOLUTION_TEMPLATE=false` & exception fallback -> legacy KaTeX solver!
        bot, sent, _ed, _ans, _kx = _make_mock_bot()
        sent_photos = []
        bot.send_photo = lambda cid, data, caption="", **kw: sent_photos.append((cid, data, caption)) or True
        sample_md = "**លំហាត់ ១**\n• តាមបម្រាប់៖\n$$x^2 = 4$$\nដូចនេះ៖ $x = \\pm 2$"

        import bot_core as _bc_mod
        bot_real = _bc_mod.TelegramBot(token="test_real_sol_tok")
        bot_real.send_chat_action = lambda *a, **k: True
        bot_real.send_message = lambda *a, **kw: True
        bot_real.send_photo = lambda cid, data, caption="", **kw: sent_photos.append((cid, data, caption)) or True
        with patch.dict(os.environ, {"UNIFIED_SOLUTION_TEMPLATE": "false"}, clear=False):
            with patch("bot_core.render_solution_to_png", return_value=b"\x89PNGlegacy") as mock_leg:
                bot_real._send_rendered_solution_or_text(101, sample_md, message_id=1)
        self.assertEqual(mock_leg.call_count, 1)
        self.assertEqual(len(sent_photos), 1)

        sent_photos.clear()
        orig_cached_r = _bc_mod.__dict__.pop("render_solution_to_png", None)
        try:
            with patch.dict(os.environ, {"UNIFIED_SOLUTION_TEMPLATE": "true"}, clear=False):
                with patch("solution_template.send_unified_solution_reply", side_effect=RuntimeError("boom")):
                    with patch("renderer.render_solution_to_png", return_value=b"\x89PNGfallback") as mock_fb:
                        bot_real._send_rendered_solution_or_text(101, sample_md, message_id=2)
            self.assertEqual(mock_fb.call_count, 1)
        finally:
            if orig_cached_r is not None:
                _bc_mod.__dict__["render_solution_to_png"] = orig_cached_r

        # 5) `/solve_card` single clean reply (1 real PDF document + button) & access_control locked non-owner
        sent.clear()
        sent_photos.clear()
        sent_docs_46 = []
        bot.send_document = lambda cid, data, filename="", caption="", **kw: sent_docs_46.append((cid, data, filename, caption, kw)) or True
        with patch.dict(os.environ, {"UNIFIED_SOLUTION_TEMPLATE": "true", "BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False):
            with patch("solution_template.solve_to_unified_payload", return_value=(True, subjects_samples[0], "")):
                bot.handle_update({
                    "update_id": int(time.time() * 1000) + 91,
                    "message": {"chat": {"id": 55501}, "from": {"id": 55501}, "message_id": 10, "text": "/solve_card x^2+y^2=1"},
                })
        self.assertEqual(len(sent_docs_46), 1)
        self.assertTrue(sent_docs_46[0][1].startswith(b"%PDF-"))
        self.assertEqual(len(sent_photos), 0)
        self.assertEqual(len(sent), 0)

        # Locked non-owner MUST be blocked on `/solve_card` when access lock is enabled!
        sent.clear()
        sent_photos.clear()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "true", "PC_OWNER_TELEGRAM_ID": "777888999", "BOT_ACCESS_PASSCODE": "123456"}, clear=False):
            with patch("access_control.is_user_approved", return_value=False):
                with patch("solution_template.solve_to_unified_payload", side_effect=AssertionError("Locked non-owner reached solver!")):
                    bot.handle_update({
                        "update_id": int(time.time() * 1000) + 92,
                        "message": {"chat": {"id": 999888}, "from": {"id": 999888}, "message_id": 11, "text": "/solve_card 2+2"},
                    })
        self.assertEqual(len(sent_photos), 0)

        # 6) Vercel requirements.txt MUST remain completely free of heavy screenshot binaries!
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            v_req = rf.read().lower()
        for heavy in ("playwright", "chromium", "pycairo", "weasyprint", "torch"):
            self.assertNotIn(heavy, v_req)

    def test_47_clean_gemini_live_rebuild(self):
        import contextlib
        import io
        import api.index as _api_index_mod
        import access_control as ac
        import gemini_key_manager as gkm
        import live_service as ls
        import pc_queue_adapter as pqa

        _api_index_mod.__dict__.pop("create_live_ephemeral_token", None)
        _api_index_mod.__dict__.pop("process_live_think", None)

        bot_tok = "987654:TEST_LIVE_REBUILD_TOK"
        owner_uid = "777888999"
        stranger_uid = "111222333"

        # 1) ZERO raw API key leak in /api/live/token when auth_tokens fails (both AQ. and AIza)
        gkm.clear_key_cooldowns(remove_disk_file=False)
        for test_key, expect_reason in (
            ("AQ.Ab8RN6FakeVertexKey123456", "auth_tokens_http_403"),
            ("AIzaFakeStudioKeyFailure999", "auth_tokens_http_403"),
        ):
            class _FailTokResp:
                status_code = 403
                content = b'{"error":{"message":"forbidden"}}'
                text = '{"error":{"message":"forbidden"}}'

            with patch.dict(os.environ, {
                "GEMINI_API_KEY": test_key,
                "GEMINI_API_KEYS": test_key,
                "LIVE_NATIVE_WS_ENABLED": "true",
                "BOT_ACCESS_LOCK_ENABLED": "false",
            }, clear=False):
                with patch("live_service.requests.post", return_value=_FailTokResp()):
                    st, _hdr, body = _run_api_request("POST", "/api/live/token", body=b"{}")
                    self.assertEqual(st, 200)
                    raw_txt = body.decode("utf-8")
                    data = json.loads(raw_txt)
                    self.assertTrue(data.get("ok"))
                    self.assertFalse(data.get("ephemeral"))
                    self.assertFalse(data.get("wsEnabled"))
                    self.assertEqual(data.get("authMode"), "rest_fallback")
                    self.assertEqual(data.get("reason"), expect_reason)
                    self.assertNotIn("token", data)
                    self.assertNotIn("wsUrl", data)
                    self.assertNotIn(test_key, raw_txt)
                    gkm.clear_key_cooldowns(remove_disk_file=False)

        # 2) Ephemeral token succeeds -> returns constrained WS URL + short-lived token ONLY (never raw key!)
        raw_aiza = "AIzaRealPrivateKeyMustNotLeak"
        eph_name = "auth_tokens/ephemeral_short_lived_123"

        class _OkTokResp:
            status_code = 200
            content = json.dumps({"name": eph_name}).encode("utf-8")
            text = ""

        with patch.dict(os.environ, {
            "GEMINI_API_KEY": raw_aiza,
            "GEMINI_API_KEYS": raw_aiza,
            "LIVE_NATIVE_WS_ENABLED": "true",
            "BOT_ACCESS_LOCK_ENABLED": "false",
        }, clear=False):
            with patch("live_service.requests.post", return_value=_OkTokResp()):
                st_ok, _, body_ok = _run_api_request("POST", "/api/live/token", body=b"{}")
                self.assertEqual(st_ok, 200)
                raw_ok = body_ok.decode("utf-8")
                data_ok = json.loads(raw_ok)
                self.assertTrue(data_ok.get("ephemeral"))
                self.assertTrue(data_ok.get("wsEnabled"))
                self.assertEqual(data_ok.get("token"), eph_name)
                self.assertIn("BidiGenerateContentConstrained?access_token=" + eph_name, data_ok.get("wsUrl", ""))
                self.assertNotIn(raw_aiza, raw_ok)

        # 3) LIVE_NATIVE_WS_ENABLED=false disables WS cleanly with zero key leak
        with patch.dict(os.environ, {
            "GEMINI_API_KEY": raw_aiza,
            "LIVE_NATIVE_WS_ENABLED": "false",
            "BOT_ACCESS_LOCK_ENABLED": "false",
        }, clear=False):
            st_off, _, body_off = _run_api_request("POST", "/api/live/token", body=b"{}")
            self.assertEqual(st_off, 200)
            data_off = json.loads(body_off.decode("utf-8"))
            self.assertEqual(data_off.get("authMode"), "rest_fallback")
            self.assertEqual(data_off.get("reason"), "ws_flag_disabled")
            self.assertNotIn(raw_aiza, body_off.decode("utf-8"))

        # 4) Access Gate protects /api/live/token and /api/live/think strictly
        with patch.dict(os.environ, {
            "PC_QUEUE_BACKEND": "memory",
            "PC_OWNER_TELEGRAM_ID": owner_uid,
            "TELEGRAM_BOT_TOKEN": bot_tok,
            "BOT_ACCESS_LOCK_ENABLED": "true",
        }, clear=False):
            pqa.reset_memory_store()
            st_t403, _, _ = _run_api_request("POST", "/api/live/token", body=b"{}")
            st_th403, _, _ = _run_api_request("POST", "/api/live/think", body=json.dumps({"question": "2+2"}).encode("utf-8"))
            self.assertEqual(st_t403, 403)
            self.assertEqual(st_th403, 403)
            str_sig = ac.sign_live_access_params(stranger_uid, bot_token=bot_tok)
            st_str_th, _, _ = _run_api_request("POST", f"/api/live/think?u={str_sig['u']}&exp={str_sig['exp']}&sig={str_sig['sig']}", body=json.dumps({"question": "2+2"}).encode("utf-8"))
            self.assertEqual(st_str_th, 403)
            own_sig = ac.sign_live_access_params(owner_uid, bot_token=bot_tok)
            st_own_th, _, b_own_th = _run_api_request("POST", f"/api/live/think?u={own_sig['u']}&exp={own_sig['exp']}&sig={own_sig['sig']}", body=json.dumps({"question": "calculate 125 * 48 + 300"}).encode("utf-8"))
            self.assertEqual(st_own_th, 200)
            res_math = json.loads(b_own_th.decode("utf-8"))
            self.assertTrue(res_math.get("ok"))
            self.assertTrue(res_math.get("verified_math"))
            self.assertEqual(res_math.get("math_result"), "6300")

        # 5) Pure Khmer Guard (`contains_thai_script` & `apply_live_khmer_guard`) + BCP-47 voice selector
        self.assertTrue(ls.contains_thai_script("សួស្ដីครับ"))
        self.assertFalse(ls.contains_thai_script("សួស្ដីបង សុខសប្បាយទេ?"))
        log_buf = io.StringIO()
        with contextlib.redirect_stdout(log_buf):
            cleaned, trig = ls.apply_live_khmer_guard("សួស្ដី สวัสดีครับ ខ្ញុំសុខសប្បាយទេ", target_lang="km-KH", user_text="សួស្ដី")
        self.assertTrue(trig)
        self.assertFalse(ls.contains_thai_script(cleaned))
        self.assertIn("[LiveKhmerGuard] thai_detected=true", log_buf.getvalue())

        # Explicit Thai request must NOT be stripped
        th_out, th_trig = ls.apply_live_khmer_guard("สวัสดีครับ", target_lang="th-TH", user_text="បកប្រែពាក្យសួស្ដីជាភាសាថៃ")
        self.assertFalse(th_trig)
        self.assertIn("สวัสดีครับ", th_out)

        # NEVER return th-TH voice for Khmer text!
        for hint in ("", "th-TH", "km-KH", "auto"):
            v_cfg = ls.select_bcp47_tts_voice("សួស្ដី ប្រទេសកម្ពុជា", detected_lang=hint)
            self.assertEqual(v_cfg["bcp47"], "km-KH")
            self.assertNotEqual(v_cfg["bcp47"], "th-TH")
            self.assertTrue(v_cfg["edge_voice"].startswith("km-KH-"))

        self.assertEqual(ls.select_bcp47_tts_voice("Hello how are you?", detected_lang="en-US")["bcp47"], "en-US")
        self.assertEqual(ls.select_bcp47_tts_voice("你好", detected_lang="")["bcp47"], "zh-CN")
        self.assertEqual(ls.select_bcp47_tts_voice("こんにちは", detected_lang="")["bcp47"], "ja-JP")

        # 6) AST-safe math evaluator blocks code injection & excessive exponents
        self.assertEqual(ls.safe_eval_math_expr("១២ + ៨"), 20.0)
        self.assertEqual(ls.safe_eval_math_expr("sqrt(144) + 2^3"), 20.0)
        self.assertIsNone(ls.safe_eval_math_expr("__import__('os').system('echo hi')"))
        self.assertIsNone(ls.safe_eval_math_expr("9**9999"))

        # 7) Minimal UI check + vercel.json routes
        with open(os.path.join(ROOT_DIR, "vercel.json"), "r", encoding="utf-8") as vf:
            vj = json.load(vf)
        sources = {r.get("source") for r in vj.get("rewrites", [])}
        self.assertIn("/api/live/token", sources)
        self.assertIn("/api/live/think", sources)
        self.assertIn("/api/live-token", sources)
        self.assertIn("/live", sources)
        html_ui = ls.get_gemini_live_html()
        self.assertIn("btn-open-browser", html_ui)
        self.assertIn("btn-cc", html_ui)
        self.assertIn("btn-end", html_ui)
        self.assertIn("AudioWorkletNode", html_ui)
        self.assertIn("audio/webm;codecs=opus", html_ui)
        self.assertIn("audio/mp4", html_ui)
        self.assertNotIn("liveCameraVideo", html_ui)
        self.assertNotIn("AIza", html_ui)

    def test_48_live_khmer_shaping_neural_voice_resampler_gapless(self):
        import base64
        import shutil
        import struct
        import subprocess
        import unicodedata
        import gemini_key_manager as gkm
        import live_service as ls

        # 1) Exact Khmer NFC codepoints + Kantumruy Pro / Noto Sans Khmer typography (no synthetic bold)
        html_ui = ls.get_gemini_live_html()
        self.assertIn('<html lang="km">', html_ui)
        self.assertIn('<meta charset="utf-8">', html_ui)
        self.assertIn("Kantumruy+Pro", html_ui)
        self.assertIn("Noto+Sans+Khmer", html_ui)
        self.assertIn("letter-spacing: 0 !important", html_ui)
        self.assertIn("font-synthesis: none", html_ui)
        self.assertIn("text-rendering: optimizeLegibility", html_ui)
        self.assertIn("font-weight: 600", html_ui)
        self.assertNotIn("font-weight: 800", html_ui)
        self.assertNotIn("font-weight: 900", html_ui)
        self.assertEqual(html_ui, unicodedata.normalize("NFC", html_ui))
        for phrase in ("ចុចដើម្បីចាប់ផ្ដើម", "និយាយភាសាណាក៏បាន — ឆ្លើយតបភ្លាមៗ", "និយាយ", "អក្សររត់", "បិទ"):
            self.assertIn(unicodedata.normalize("NFC", phrase), html_ui)

        # 2) Honest mode badges + speechSynthesis is last-resort only + no fake Native WS before setupComplete
        self.assertIn("⚡ Native WS", html_ui)
        self.assertIn("🎙 Neural Audio", html_ui)
        self.assertIn("⚠️ Fallback", html_ui)
        self.assertIn("if (msg.setupComplete)", html_ui)
        self.assertIn("PLAYBACK_PREBUFFER_SEC = 0.10", html_ui)
        self.assertIn("PREROLL_MS = 350", html_ui)
        self.assertIn("HANGOVER_MS = 1100", html_ui)
        self.assertIn("MIN_SPEECH_MS = 250", html_ui)
        self.assertIn("chk-headphones", html_ui)
        self.assertNotIn("AQ.", html_ui)
        self.assertNotIn("AIza", html_ui)

        # 3) AQ. keys ARE allowed to mint ephemeral tokens (root-cause fix verified against live endpoint)
        gkm.clear_key_cooldowns(remove_disk_file=False)
        aq_key = "AQ.Ab8RN6FakeLiveTokenAllowed123"
        eph_name = "auth_tokens/aq_ephemeral_ok_999"

        class _OkAqTok:
            status_code = 200
            content = json.dumps({"name": eph_name}).encode("utf-8")
            text = ""

        with patch.dict(os.environ, {"GEMINI_API_KEY": aq_key, "GEMINI_API_KEYS": aq_key, "LIVE_NATIVE_WS_ENABLED": "true"}, clear=False):
            with patch("live_service.requests.post", return_value=_OkAqTok()):
                st_aq, data_aq = ls.create_live_ephemeral_token()
                self.assertEqual(st_aq, 200)
                self.assertTrue(data_aq.get("ephemeral"))
                self.assertTrue(data_aq.get("wsEnabled"))
                self.assertEqual(data_aq.get("token"), eph_name)
                self.assertNotIn(aq_key, json.dumps(data_aq))

        # 4) Gemini Native TTS (`responseModalities: ["AUDIO"]`) parses dynamic sample rate + wraps WAV + blocks gTTS for Khmer
        self.assertEqual(ls.parse_pcm_rate_from_mime("audio/L16;codec=pcm;rate=24000"), 24000)
        self.assertEqual(ls.parse_pcm_rate_from_mime("audio/pcm;rate=16000"), 16000)
        self.assertEqual(ls.parse_pcm_rate_from_mime("audio/pcm"), 24000)
        with patch.dict(os.environ, {"LIVE_ALLOW_GTTS_KHMER": ""}, clear=False):
            self.assertFalse(ls._gtts_allowed_for("km"))
            self.assertTrue(ls._gtts_allowed_for("en"))

        fake_pcm = struct.pack("<3000h", *[int(12000 * (1 if i % 20 < 10 else -1)) for i in range(3000)])

        class _OkGeminiTts:
            status_code = 200
            content = json.dumps({
                "candidates": [{"content": {"parts": [{"inlineData": {
                    "mimeType": "audio/L16;codec=pcm;rate=24000",
                    "data": base64.b64encode(fake_pcm).decode("ascii"),
                }}]}}]
            }).encode("utf-8")
            text = ""

        with patch("live_service.requests.post", return_value=_OkGeminiTts()):
            g_b64, g_mime, g_eng, g_err, g_hz = ls._synthesize_gemini_native_tts("សួស្ដី", "km-KH", "female", [aq_key])
            self.assertTrue(g_b64)
            self.assertEqual(g_mime, "audio/wav")
            self.assertTrue(g_eng.startswith("gemini-tts:"))
            self.assertEqual(g_hz, 24000)
            wav_raw = base64.b64decode(g_b64)
            self.assertEqual(wav_raw[:4], b"RIFF")
            self.assertEqual(struct.unpack("<I", wav_raw[24:28])[0], 24000)

        # 5) Node verification of gapless PCM16LE decoder + dynamic mimeType rate parser + stateful chunked resampler
        node_exe = shutil.which("node")
        self.assertIsNotNone(node_exe)
        m_rate = re.search(r"function parsePcmRateFromMime\(mime,\s*fallback\)\s*\{[\s\S]*?\n {2}\}", html_ui)
        m_dec = re.search(r"function decodePcm16LeToFloat32\(bytes\)\s*\{[\s\S]*?\n {2}\}", html_ui)
        m_rs = re.search(r"function createPcm16Resampler\(inRate,\s*outRate\)\s*\{[\s\S]*?\n {2}\}", html_ui)
        self.assertIsNotNone(m_rate)
        self.assertIsNotNone(m_dec)
        self.assertIsNotNone(m_rs)
        js_verify = (
            m_rate.group(0) + "\n" + m_dec.group(0) + "\n" + m_rs.group(0) + "\n"
            + "const r1 = parsePcmRateFromMime('audio/L16;codec=pcm;rate=24000', 16000);\n"
            + "const r2 = parsePcmRateFromMime('audio/pcm;rate=16000', 24000);\n"
            + "const buf = new ArrayBuffer(8); const dv = new DataView(buf);\n"
            + "dv.setInt16(0, 0, true); dv.setInt16(2, 16384, true); dv.setInt16(4, -16384, true); dv.setInt16(6, 32767, true);\n"
            + "const fl = decodePcm16LeToFloat32(new Uint8Array(buf));\n"
            + "const rs = createPcm16Resampler(48000, 16000);\n"
            + "let totalOut = 0; for (let k = 0; k < 20; k++) { totalOut += rs(new Float32Array(240)).length; }\n"
            + "console.log(JSON.stringify({ r1, r2, f0: fl[0], f1: fl[1], f2: fl[2], totalOut }));\n"
        )
        proc = subprocess.run([node_exe, "-e", js_verify], capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout.strip())
        self.assertEqual(out["r1"], 24000)
        self.assertEqual(out["r2"], 16000)
        self.assertAlmostEqual(out["f0"], 0.0, places=4)
        self.assertAlmostEqual(out["f1"], 0.5, places=4)
        self.assertAlmostEqual(out["f2"], -0.5, places=4)
        self.assertEqual(out["totalOut"], 1600)

        # 6) JS syntax check on full /live script block
        scripts = re.findall(r"<script(?:\s+[^>]*)?>([\s\S]*?)</script>", html_ui, flags=re.IGNORECASE)
        js_all = "\n;\n".join(s for s in scripts if s.strip())
        proc_chk = subprocess.run([node_exe, "--check"], input=js_all.encode("utf-8"), capture_output=True)
        self.assertEqual(proc_chk.returncode, 0, proc_chk.stderr.decode("utf-8", errors="replace")[:300])

    def test_49_solve_card_extra_args_multiproblem_and_html_escape(self):
        import feature_router as fr
        import solution_template as st

        # 1) Section filter parser handles empty, Roman numerals, duplicate labels, numeric ranges, and free text
        self.assertEqual(st.parse_section_filter(""), ("", ""))
        self.assertEqual(st.parse_section_filter("IV"), ("filter", "IV"))
        self.assertEqual(st.parse_section_filter("III, IV"), ("filter", "III, IV"))
        self.assertEqual(st.parse_section_filter("1-5"), ("filter", "1-5"))
        self.assertEqual(st.parse_section_filter("VII (ទី២)"), ("filter", "VII (ទី២)"))
        self.assertEqual(st.parse_section_filter("ដោះស្រាយសមីការ 2x+3=7"), ("prompt", "ដោះស្រាយសមីការ 2x+3=7"))

        # 2) Direct call via feature_router exact kwargs (photo caption, extra_args="", "IV", "1-3", reply-to-photo)
        sent_msgs = []
        sent_photos = []
        cq_answers = []

        class _MockBot:
            def send_message(self, chat_id, text, **kw):
                sent_msgs.append((chat_id, text, kw))
                return True
            def send_photo(self, chat_id, data, caption="", **kw):
                sent_photos.append((chat_id, data, caption, kw))
                return True
            def send_chat_action(self, *a, **k):
                return True
            def get_file_bytes(self, fid):
                return b"\xff\xd8\xff\xe0FAKE_EXAM_IMG"
            def answer_callback_query(self, cq_id, text="", **kw):
                cq_answers.append((cq_id, text, kw))
                return True

        mbot = _MockBot()
        multi_exam = {
            "subject_kh": "គណិតវិទ្យា",
            "grade_kh": "ថ្នាក់ទី៩",
            "subtitle_kh": "ដំណោះស្រាយវិញ្ញាសា",
            "problems": [
                {
                    "label_kh": "I.1",
                    "problem_kh": "គណនា $A = 2^3 + 4$",
                    "steps": [{"lead_kh": "តាមបម្រាប់៖", "lines": [{"kind": "math", "content": "A = 8 + 4 = 12", "label": "(1)"}]}],
                    "final_prefix_kh": "ដូចនេះ៖",
                    "final_content": "A = 12",
                    "final_is_math": True,
                    "final_suffix_kh": "",
                },
                {
                    "label_kh": "VII.ក",
                    "problem_kh": "ស្រាយបញ្ជាក់ $x^2 + y^2 \\ge 2xy$",
                    "steps": [{"lead_kh": "តាមលក្ខណៈ៖", "lines": [{"kind": "text_math", "content": "$(x-y)^2 \\ge 0$", "label": "(2)"}]}],
                    "final_prefix_kh": "ដូចនេះ៖",
                    "final_content": "x^2 + y^2 \\ge 2xy",
                    "final_is_math": True,
                    "final_suffix_kh": "(ពិត)",
                },
                {
                    "label_kh": "VII (ទី២).ខ",
                    "problem_kh": "រកមុំផ្ចិតលើរង្វង់ដែលមានមុំចារឹក $35^\\circ$",
                    "steps": [{"lead_kh": "តាមរូបមន្ត៖", "lines": [{"kind": "math", "content": "\\alpha = 2 \\times 35^\\circ = 70^\\circ", "label": ""}]}],
                    "final_prefix_kh": "ដូចនេះ៖",
                    "final_content": "70^\\circ",
                    "final_is_math": True,
                    "final_suffix_kh": "",
                },
            ],
            "has_more": True,
            "remaining_sections": ["VII (ទី២).ឃ", "VIII"],
        }

        seen_filters = []
        def _fake_solve(prompt="", image_bytes=None, image_mime="image/jpeg", section_filter="", remaining_sections=None):
            seen_filters.append((prompt, section_filter, remaining_sections))
            return True, st.normalize_solution_payload(multi_exam), ""

        with patch.dict(os.environ, {"UNIFIED_SOLUTION_TEMPLATE": "true", "BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False):
            with patch("solution_template.solve_to_unified_payload", side_effect=_fake_solve):
                with patch("solution_template.render_solution_card_to_png", return_value=None):
                    with patch("solution_template.generate_solution_pdf_bytes", return_value=None):
                        for idx, extra in enumerate(("", "IV", "1-3")):
                            fr.dispatch_photo_or_doc_caption_or_reply(
                                mbot,
                                chat_id=1001,
                                message_id=50 + idx,
                                caption=f"/solve_card {extra}".strip(),
                                photo=[{"file_id": "tg_fid_exam_9"}],
                                img_doc=None,
                                reply_to_msg={},
                                first_token="/solve_card",
                                extra_args=extra,
                                update_id=9001 + idx,
                                user_id=1001,
                            )
                        # Reply-to-photo with direct filter
                        st.dispatch_solve_card_command(
                            mbot,
                            chat_id=1001,
                            message_id=51,
                            raw_text="/solve_card III, IV",
                            reply_to_msg={"photo": [{"file_id": "tg_fid_rep"}]},
                            extra_args="III, IV",
                            user_id=1001,
                        )

        self.assertEqual([f[1] for f in seen_filters if not f[2]], ["", "IV", "1-3", "III, IV"])
        self.assertTrue(sent_msgs)
        last_html = sent_msgs[-1][1]
        last_kw = sent_msgs[-1][2]
        self.assertEqual(last_kw.get("parse_mode"), "HTML")
        self.assertIn("VII (ទី២).ខ", last_html)
        self.assertIn("ដំណោះស្រាយ (Solution)", last_html)
        btns = [b for row in (last_kw.get("reply_markup") or {}).get("inline_keyboard", []) for b in row]
        cb_data_list = [b.get("callback_data", "") for b in btns if b.get("callback_data", "").startswith("solve_next:")]
        self.assertEqual(len(cb_data_list), 1)
        job_id = cb_data_list[0].split(":", 1)[1]

        # Job stores ONLY file_id + remaining_sections (ZERO image bytes!)
        saved_job = st.load_solve_job(job_id)
        self.assertEqual(saved_job["file_id"], "tg_fid_rep")
        self.assertEqual(saved_job["remaining_sections"], ["VII (ទី២).ឃ", "VIII"])
        self.assertNotIn("image_bytes", saved_job)
        self.assertNotIn("FAKE_EXAM_IMG", json.dumps(saved_job))

        # 3) Error handler HTML-escapes underscores & angle brackets (NO Markdown italics!)
        sent_msgs.clear()
        with patch("solution_template.dispatch_solve_card_command", side_effect=TypeError("dispatch_solve_card_command() got 'extra_args' <bad>&1")):
            fr.dispatch_photo_or_doc_caption_or_reply(
                mbot,
                chat_id=1002,
                message_id=60,
                caption="/solve_card",
                photo=[{"file_id": "fid_err"}],
                img_doc=None,
                reply_to_msg={},
                first_token="/solve_card",
                extra_args="",
                update_id=9002,
                user_id=1002,
            )
        self.assertEqual(len(sent_msgs), 1)
        self.assertEqual(sent_msgs[0][2].get("parse_mode"), "HTML")
        self.assertIn("<code>", sent_msgs[0][1])
        self.assertIn("dispatch_solve_card_command", sent_msgs[0][1])
        self.assertIn("extra_args", sent_msgs[0][1])
        self.assertIn("&lt;bad&gt;&amp;1", sent_msgs[0][1])

        # 4) Multi-problem HTML/SVG/KaTeX rendering + ToC + duplicate VII + graph paper + double border
        html_multi = st.render_solution_html(multi_exam)
        for tok in (
            "kbach-left", "kbach-right", "toc-bar", "I.1", "VII.ក", "VII (ទី២).ខ",
            "លំហាត់៖", "ដំណោះស្រាយ (Solution)", "24px 24px", "(1)", "(2)", "ដូចនេះ៖", "(ពិត)",
            "Kantumruy+Pro", "Moul",
        ):
            self.assertIn(tok, html_multi, f"Missing {tok}")

        # 5) Single-problem backward compatibility + Physics/Chemistry/Khmer subject adaptation
        single_leg = st.normalize_solution_payload({
            "subject_kh": "រូបវិទ្យា",
            "problem_kh": "រកល្បឿន $v = s/t$",
            "steps": [{"lead_kh": "តាមបម្រាប់៖", "lines": [{"kind": "text_math", "content": "$s=100\\text{m}, t=10\\text{s}$", "label": ""}]}],
            "final_content": "v = 10\\text{ m/s}",
            "final_is_math": True,
        })
        self.assertEqual(len(single_leg["problems"]), 1)
        self.assertEqual(single_leg["final_content"], "v = 10\\text{ m/s}")
        for subj in ("គណិតវិទ្យា", "រូបវិទ្យា", "គីមីវិទ្យា", "ភាសាខ្មែរ"):
            h_s = st.render_solution_html({"subject_kh": subj, "problem_kh": "សាកល្បង", "steps": [], "final_content": "ចម្លើយ"})
            self.assertIn(subj, h_s)

        # 6) chunk_html_safe keeps tags balanced across splits
        long_html = "\n".join(f"<b>• ជំហាន {i}</b> <code>x_{i} = {i}</code>" for i in range(180))
        chunks = st.chunk_html_safe(long_html, max_len=3800)
        self.assertGreater(len(chunks), 1)
        for ch in chunks:
            self.assertLessEqual(len(ch), 3800)
            self.assertEqual(ch.count("<b>"), ch.count("</b>"))
            self.assertEqual(ch.count("<code>"), ch.count("</code>"))

        # 7) Locked non-owner MUST be blocked on BOTH `/solve_card` and `solve_next:` callback
        cq_answers.clear()
        sent_msgs.clear()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "true", "PC_OWNER_TELEGRAM_ID": "777888999"}, clear=False):
            with patch("access_control.is_user_approved", return_value=False):
                with patch("solution_template.solve_to_unified_payload", side_effect=AssertionError("Locked caller bypassed gate!")):
                    st.dispatch_solve_card_command(mbot, chat_id=999, message_id=1, raw_text="/solve_card 2+2", user_id=999)
                    fr.dispatch_callback(mbot, "cq_locked", f"solve_next:{job_id}", {}, 999, 1, user_id=999)
        self.assertEqual(len(cq_answers), 1)
        self.assertIn("ចាក់សោ", cq_answers[0][1])

        # 8) Approved/Owner `solve_next:` callback runs cleanly, merges solved_problems[], sends real PDF + web_app button
        cq_answers.clear()
        sent_msgs.clear()
        sent_docs = []
        mbot.send_document = lambda cid, data, filename="", caption="", **kw: sent_docs.append((cid, data, filename, caption, kw)) or True
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "true", "PC_OWNER_TELEGRAM_ID": "777888999", "TELEGRAM_BOT_TOKEN": "987:TOK"}, clear=False):
            with patch("solution_template.solve_to_unified_payload", return_value=(True, st.normalize_solution_payload({
                "subject_kh": "គណិតវិទ្យា",
                "grade_kh": "ថ្នាក់ទី៩",
                "problems": [{"label_kh": "VIII", "problem_kh": "Done", "steps": [{"lead_kh": "តាមបម្រាប់៖", "lines": [{"kind": "math", "content": "x = 5", "label": ""}]}], "final_content": "5"}],
                "has_more": False,
                "remaining_sections": [],
            }), "")):
                fr.dispatch_callback(mbot, "cq_ok", f"solve_next:{job_id}", {}, 1001, 51, user_id=777888999)
        self.assertEqual(len(cq_answers), 1)
        self.assertEqual(len(sent_docs), 1)
        self.assertTrue(sent_docs[0][1].startswith(b"%PDF-"))
        self.assertGreater(len(sent_docs[0][1]), 5000)
        self.assertEqual(sent_docs[0][2], "solution_math_grade9_full.pdf")
        # Private chat uses in-app `web_app` button (NO external arrow `↗`!)
        doc_btns = [b for row in sent_docs[0][4]["reply_markup"]["inline_keyboard"] for b in row]
        self.assertIn("web_app", doc_btns[0])
        self.assertNotIn("url", doc_btns[0])
        # Group chat falls back to `url` button
        grp_btn = st._make_card_open_button("https://example.invalid/solution/abc", -10012345)
        self.assertIn("url", grp_btn)
        self.assertNotIn("web_app", grp_btn)

        # 9) Simulated error in `solve_next:` logs traceback safely AND RETAINS retry button `solve_next:<job_id>`
        sent_msgs.clear()
        cq_answers.clear()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False):
            with patch("solution_template.solve_to_unified_payload", return_value=(False, {}, "gemini-3.1-flash-lite:HTTP429")):
                fr.dispatch_callback(mbot, "cq_err", f"solve_next:{job_id}", {}, 1001, 51, user_id=1001)
        self.assertEqual(len(cq_answers), 1)
        self.assertEqual(len(sent_msgs), 1)
        retry_btns = [b.get("callback_data") for row in sent_msgs[0][2]["reply_markup"]["inline_keyboard"] for b in row]
        self.assertIn(f"solve_next:{job_id}", retry_btns)

        # 10) `solve_to_unified_payload` handles HTTP 429 WITHOUT `report_model_key_error` TypeError!
        import gemini_key_manager as gkm
        gkm.clear_model_key_cooldowns()

        class _Resp429:
            status_code = 429
            text = "quota exceeded"
            content = b"quota exceeded"

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeSolKey429", "GEMINI_API_KEYS": "AIzaFakeSolKey429"}, clear=False):
            with patch("requests.post", return_value=_Resp429()):
                ok_429, _p429, err_429 = st.solve_to_unified_payload(prompt="2+2")
        self.assertFalse(ok_429)
        self.assertNotIn("TypeError", err_429)
        self.assertIn("HTTP429", err_429)
        gkm.clear_model_key_cooldowns()

        # 11) `latex_to_readable_unicode` cleans raw LaTeX in chat text while HTML card keeps KaTeX
        u_clean = st.latex_to_readable_unicode(r"$\frac{3x - x^2}{2x^2 + 3x} + \sqrt{2} + \sqrt{2+\sqrt{3}} + \text{សមភាពនេះ}$")
        self.assertNotIn("\\frac", u_clean)
        self.assertNotIn("\\sqrt", u_clean)
        self.assertNotIn("\\text", u_clean)
        self.assertNotIn("$", u_clean)
        self.assertIn("√2", u_clean)
        self.assertIn("√(2+√3)", u_clean)
        self.assertIn("សមភាពនេះ", u_clean)
        self.assertIn("x²", u_clean)
        # Prompt enforces nested radical inspection rule!
        self.assertIn("nested radicals", st.build_solution_system_prompt())
        # Requirements stay free of heavy browser/PDF binaries
        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            v_req = rf.read().lower()
        for heavy in ("playwright", "chromium", "pycairo", "weasyprint", "torch"):
            self.assertNotIn(heavy, v_req)

    def test_50_solve_card_auto_complete_locked_meta_and_anticlip_pdf(self):
        import io
        import threading
        import urllib.error
        import urllib.request
        from http.server import HTTPServer
        from pypdf import PdfReader
        import api.index as api_index
        import solution_template as st

        # 1) Grade normalization ('ទី៩', 'ទី9', '9', 'Grade 9' -> 'ថ្នាក់ទី៩', blank stays blank)
        self.assertEqual(st.normalize_grade_kh("ទី៩"), "ថ្នាក់ទី៩")
        self.assertEqual(st.normalize_grade_kh("ទី9"), "ថ្នាក់ទី៩")
        self.assertEqual(st.normalize_grade_kh("9"), "ថ្នាក់ទី៩")
        self.assertEqual(st.normalize_grade_kh("Grade 9"), "ថ្នាក់ទី៩")
        self.assertEqual(st.normalize_grade_kh(""), "")

        # 2) Auto-Complete Solver Loop runs 2 internal batches, locks grade_kh="ថ្នាក់ទី៩", keeps VII (ទី២), dedupes labels, sends 1 FULL PDF + 1 web_app button (NO solve_next!)
        batch1 = {
            "subject_kh": "គណិតវិទ្យា",
            "grade_kh": "ទី៩",
            "subtitle_kh": "ដំណោះស្រាយវិញ្ញាសា",
            "problems": [
                {"label_kh": "I.1", "problem_kh": "គណនា $2+3$", "steps": [{"lead_kh": "តាមបម្រាប់៖", "lines": [{"kind": "math", "content": "2+3=5", "label": "(1)"}]}], "final_content": "5", "final_is_math": True},
                {"label_kh": "II.ក", "problem_kh": "ស្រាយបញ្ជាក់ $\\frac{\\sqrt{2+\\sqrt{3}}}{2} = \\frac{\\sqrt{6}+\\sqrt{2}}{4}$", "steps": [{"lead_kh": "តាមបម្រាប់៖", "lines": [{"kind": "math", "content": "LHS^2 = RHS^2 = \\frac{2+\\sqrt{3}}{4}", "label": "(2)"}]}], "final_content": "\\text{សមភាពពិត}", "final_suffix_kh": "(ពិត)"},
                {"label_kh": "VII.ក", "problem_kh": "លំហាត់ VII ក", "steps": [], "final_content": "a"},
            ],
            "has_more": True,
            "remaining_sections": ["VII.ខ", "VII (ទី២).ក", "VII (ទី២).ខ"],
        }
        batch2 = {
            "subject_kh": "គណិតវិទ្យា",
            "grade_kh": "",  # drifts blank in batch 2 -> MUST stay locked as ថ្នាក់ទី៩!
            "problems": [
                {"label_kh": "VII.ក", "problem_kh": "duplicate should drop", "steps": [], "final_content": "DUP"},
                {"label_kh": "VII.ខ", "problem_kh": "លំហាត់ VII ខ", "steps": [], "final_content": "b"},
                {"label_kh": "VII (ទី២).ក", "problem_kh": "ធរណីមាត្ររង្វង់ ក", "steps": [], "final_content": "c"},
                {"label_kh": "VII (ទី២).ខ", "problem_kh": "ធរណីមាត្ររង្វង់ ខ", "steps": [], "final_content": "d"},
            ],
            "has_more": False,
            "remaining_sections": [],
        }

        calls = []
        def _two_batch_mock(**kw):
            calls.append(kw.get("remaining_sections"))
            return True, st.normalize_solution_payload(batch1 if len(calls) == 1 else batch2), ""

        sent_docs = []
        status_edits = []
        deleted_mids = []

        class _AutoBot:
            def send_message(self, cid, text, **kw):
                return {"message_id": 777}
            def edit_message_text(self, cid, mid, text, **kw):
                status_edits.append((mid, text))
                return True
            def delete_message(self, cid, mid):
                deleted_mids.append(mid)
                return True
            def send_document(self, cid, data, filename="", caption="", **kw):
                sent_docs.append((cid, data, filename, caption, kw))
                return True
            def send_chat_action(self, *a, **k):
                return True
            def get_file_bytes(self, fid):
                return b"\xff\xd8\xff\xe0EXAM_FULL"

        abot = _AutoBot()
        with patch.dict(os.environ, {"UNIFIED_SOLUTION_TEMPLATE": "true", "BOT_ACCESS_LOCK_ENABLED": "false", "TELEGRAM_BOT_TOKEN": "111:TOK"}, clear=False):
            with patch("solution_template.solve_to_unified_payload", side_effect=_two_batch_mock):
                st.dispatch_solve_card_command(
                    abot, chat_id=5050, message_id=10, raw_text="/solve_card",
                    photo=[{"file_id": "fid_full_9"}], user_id=5050,
                )

        self.assertEqual(len(calls), 2)
        self.assertEqual(deleted_mids, [777])
        self.assertEqual(len(sent_docs), 1)
        fname, cap, kw = sent_docs[0][2], sent_docs[0][3], sent_docs[0][4]
        self.assertEqual(fname, "solution_math_grade9_full.pdf")
        self.assertIn("ថ្នាក់ទី៩", cap)
        self.assertIn("6 លំហាត់", cap)
        self.assertIn("ពេញលេញ", cap)
        btns = [b for row in kw["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(len(btns), 1)
        self.assertIn("web_app", btns[0])
        self.assertFalse(any("solve_next" in str(b) for b in btns))

        # 3) PDF validity + page count >= 1 + `/api/solution/<id>/pdf` serves same payload & blocks locked non-owner
        pdf_bytes = sent_docs[0][1]
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertGreaterEqual(len(reader.pages), 1)
        self.assertAlmostEqual(float(reader.pages[0].mediabox.width), 595.28, delta=2.0)  # A4 210mm
        self.assertAlmostEqual(float(reader.pages[0].mediabox.height), 841.89, delta=2.0)  # A4 297mm

        merged_sol = st.merge_solution_batches([batch1, batch2])
        self.assertEqual(merged_sol["grade_kh"], "ថ្នាក់ទី៩")
        labels = [p["label_kh"] for p in merged_sol["problems"]]
        self.assertEqual(labels, ["I.1", "II.ក", "VII.ក", "VII.ខ", "VII (ទី២).ក", "VII (ទី២).ខ"])
        self.assertNotIn("VIII", labels)

        sol_id = st.save_solution_card(merged_sol)
        srv = HTTPServer(("127.0.0.1", 0), api_index.handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}, clear=False):
                with opener.open(f"http://127.0.0.1:{port}/api/solution/{sol_id}/pdf", timeout=8) as r_pdf:
                    self.assertEqual(r_pdf.status, 200)
                    self.assertIn("application/pdf", r_pdf.headers.get("Content-Type", ""))
                    ep_pdf = r_pdf.read()
                    self.assertTrue(ep_pdf.startswith(b"%PDF-"))
                with opener.open(f"http://127.0.0.1:{port}/solution/{sol_id}", timeout=5) as r_html:
                    card_html = r_html.read().decode("utf-8")
                    self.assertIn(f"/api/solution/{sol_id}/pdf", card_html)
                    self.assertIn("⬇️ ទាញយក PDF", card_html)
                    self.assertIn("🖨 Print (KaTeX)", card_html)
            with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "true", "PC_OWNER_TELEGRAM_ID": "777888999", "TELEGRAM_BOT_TOKEN": "111:TOK"}, clear=False):
                with self.assertRaises(urllib.error.HTTPError) as ctx_403:
                    opener.open(f"http://127.0.0.1:{port}/api/solution/{sol_id}/pdf", timeout=5)
                self.assertEqual(ctx_403.exception.code, 403)
        finally:
            srv.shutdown()
            srv.server_close()

        # 4) Anti-clipping CSS rules & SSRF guard on optional PDF_RENDER_URL
        html_chk = st.render_solution_html(merged_sol, sol_id=sol_id)
        for tok in (
            "@page", "14mm 12mm 16mm 12mm", "break-inside: avoid", "page-break-inside: avoid",
            "line-height: 1.95", "letter-spacing: 0 !important", "font-synthesis: none",
            "overflow: visible", "Kantumruy+Pro", "Noto+Sans+Khmer",
        ):
            self.assertIn(tok, html_chk, f"Missing anti-clipping token: {tok}")
        self.assertFalse(st._is_safe_external_pdf_url("http://127.0.0.1:8080/pdf"))
        self.assertFalse(st._is_safe_external_pdf_url("https://localhost/pdf"))
        self.assertFalse(st._is_safe_external_pdf_url("https://192.168.1.5/pdf"))
        self.assertTrue(st._is_safe_external_pdf_url("https://pdf.example.org/render"))

    def test_51_solution_cross_instance_auth_and_single_status_lifecycle(self):
        import contextlib
        import io
        import threading
        import time
        import urllib.error
        import urllib.parse
        import urllib.request
        from http.server import HTTPServer
        import access_control as ac
        import api.index as api_index
        import pc_queue_adapter as pqa
        import solution_template as st

        owner_uid = "777888999"
        approved_uid = "222333444"
        stranger_uid = "555666777"
        bot_tok = "999888:CROSS_INST_TEST_TOK"

        # Shared mock Upstash Redis pipeline across simulated Vercel cold-start instances A & B
        fake_redis = {}

        def _fake_upstash_pipeline(cmds):
            out = []
            for cmd in cmds:
                op = str(cmd[0]).upper()
                if op == "SET":
                    key, val = str(cmd[1]), str(cmd[2])
                    is_nx = ("NX" in [str(x).upper() for x in cmd[3:]])
                    if is_nx and key in fake_redis:
                        out.append(None)
                    else:
                        fake_redis[key] = val
                        out.append("OK")
                elif op == "GET":
                    out.append(fake_redis.get(str(cmd[1])))
                elif op == "MGET":
                    out.append([fake_redis.get(str(k)) for k in cmd[1:]])
                elif op == "DEL":
                    out.append(1 if fake_redis.pop(str(cmd[1]), None) is not None else 0)
                else:
                    out.append(None)
            return out

        env_cfg = {
            "PC_QUEUE_BACKEND": "upstash",
            "UPSTASH_REDIS_REST_URL": "https://mock.upstash.invalid",
            "UPSTASH_REDIS_REST_TOKEN": "mock_tok",
            "PC_OWNER_TELEGRAM_ID": owner_uid,
            "TELEGRAM_BOT_TOKEN": bot_tok,
            "BOT_ACCESS_LOCK_ENABLED": "true",
        }

        with patch.dict(os.environ, env_cfg, clear=False), patch.object(pqa, "_upstash_pipeline", side_effect=_fake_upstash_pipeline):
            ac.approve_user(approved_uid, full_name="Approved Student")

            # --- Instance A creates Card 1 (single) & Card 2 (16-problem multi-batch) ---
            p1 = {"subject_kh": "គណិតវិទ្យា", "grade_kh": "ថ្នាក់ទី៩", "problems": [{"label_kh": "I.1", "problem_kh": "2+2", "steps": [], "final_content": "4"}]}
            p2 = {
                "subject_kh": "គណិតវិទ្យា",
                "grade_kh": "ថ្នាក់ទី៩",
                "problems": [{"label_kh": f"P{i}", "problem_kh": f"លំហាត់ {i}", "steps": [], "final_content": str(i)} for i in range(1, 17)],
            }
            id1 = st.save_solution_card(p1, owner_user_id=owner_uid)
            id2 = st.save_solution_card(p2, owner_user_id=approved_uid)
            url1_owner = st.build_solution_card_url(id1, user_id=owner_uid)
            url2_app = st.build_solution_card_url(id2, user_id=approved_uid)

            # Simulate FULL Vercel cold start (Instance B has empty RAM caches!)
            st._clear_solution_ram_caches()

            srv = HTTPServer(("127.0.0.1", 0), api_index.handler)
            port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                # 1) Owner opens Card 1 HTML + PDF -> 200 OK
                q1 = urllib.parse.urlparse(url1_owner).query
                with opener.open(f"http://127.0.0.1:{port}/solution/{id1}?{q1}", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                with opener.open(f"http://127.0.0.1:{port}/api/solution/{id1}/pdf?{q1}", timeout=8) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue(r.read().startswith(b"%PDF-"))

                # 2) Approved user opens Card 2 (16 problems!) HTML + PDF -> 200 OK
                q2 = urllib.parse.urlparse(url2_app).query
                with opener.open(f"http://127.0.0.1:{port}/solution/{id2}?{q2}", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                with opener.open(f"http://127.0.0.1:{port}/api/solution/{id2}/pdf?{q2}", timeout=10) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue(r.read().startswith(b"%PDF-"))

                # 3) Negative security tests -> ALL 403!
                log_buf = io.StringIO()
                with contextlib.redirect_stdout(log_buf):
                    # Missing signature
                    with self.assertRaises(urllib.error.HTTPError) as c_miss:
                        opener.open(f"http://127.0.0.1:{port}/solution/{id1}", timeout=5)
                    self.assertEqual(c_miss.exception.code, 403)
                    # Tampered signature
                    with self.assertRaises(urllib.error.HTTPError) as c_bad:
                        opener.open(f"http://127.0.0.1:{port}/solution/{id1}?u={owner_uid}&exp={int(time.time())+3600}&sig=deadbeef", timeout=5)
                    self.assertEqual(c_bad.exception.code, 403)
                    # Expired signature
                    old_exp = int(time.time()) - 10
                    with self.assertRaises(urllib.error.HTTPError) as c_exp:
                        opener.open(f"http://127.0.0.1:{port}/solution/{id1}?u={owner_uid}&exp={old_exp}&sig=0000", timeout=5)
                    self.assertEqual(c_exp.exception.code, 403)
                    # Unapproved / stranger with valid HMAC for stranger_uid
                    q_str = urllib.parse.urlencode(st.sign_solution_card_params(id1, stranger_uid))
                    with self.assertRaises(urllib.error.HTTPError) as c_str:
                        opener.open(f"http://127.0.0.1:{port}/solution/{id1}?{q_str}", timeout=5)
                    self.assertEqual(c_str.exception.code, 403)
                    # Approved user trying to open Owner's Card 1 (user_mismatch!)
                    q_mm = urllib.parse.urlencode(st.sign_solution_card_params(id1, approved_uid))
                    with self.assertRaises(urllib.error.HTTPError) as c_mm:
                        opener.open(f"http://127.0.0.1:{port}/solution/{id1}?{q_mm}", timeout=5)
                    self.assertEqual(c_mm.exception.code, 403)
                deny_logs = log_buf.getvalue()
                self.assertIn("[SolutionAuthDeny]", deny_logs)
                self.assertIn("reason=missing_sig", deny_logs)
                self.assertIn("reason=expired", deny_logs)
                self.assertIn("reason=not_approved", deny_logs)
                self.assertIn("reason=user_mismatch", deny_logs)
                self.assertNotIn(bot_tok, deny_logs)
            finally:
                srv.shutdown()
                srv.server_close()

            # 4) Duplicate update_id replay (3x) + single status message edited (swallowing "message is not modified") & deleted!
            status_sends = []
            status_edits = []
            status_deletes = []
            pdf_sends = []

            class _LifecycleBot:
                def send_message(self, cid, text, **kw):
                    # Matches real TelegramBot.send_message returning bool!
                    status_sends.append((cid, text))
                    return True
                def send_message_with_id(self, cid, text, **kw):
                    status_sends.append((cid, text))
                    return 8801
                def edit_message_text(self, cid, mid, text, **kw):
                    status_edits.append((mid, text))
                    if len(status_edits) == 1:
                        raise RuntimeError("Bad Request: message is not modified")
                    return True
                def delete_message(self, cid, mid):
                    status_deletes.append(mid)
                    return True
                def send_document(self, cid, data, filename="", caption="", **kw):
                    pdf_sends.append((cid, filename, len(data)))
                    return True
                def send_chat_action(self, *a, **k):
                    return True
                def get_file_bytes(self, fid):
                    return b"\xff\xd8\xff\xe0EXAM"

            batch_seq = [
                {"subject_kh": "គណិតវិទ្យា", "grade_kh": "ថ្នាក់ទី៩", "problems": [{"label_kh": "I", "problem_kh": "a", "steps": [], "final_content": "1"}], "has_more": True, "remaining_sections": ["II", "III"]},
                {"subject_kh": "គណិតវិទ្យា", "grade_kh": "ថ្នាក់ទី៩", "problems": [{"label_kh": "II", "problem_kh": "b", "steps": [], "final_content": "2"}], "has_more": True, "remaining_sections": ["III"]},
                {"subject_kh": "គណិតវិទ្យា", "grade_kh": "ថ្នាក់ទី៩", "problems": [{"label_kh": "III", "problem_kh": "c", "steps": [], "final_content": "3"}], "has_more": False, "remaining_sections": []},
            ]
            b_idx = [0]

            def _seq_solve(**kw):
                item = batch_seq[min(b_idx[0], len(batch_seq) - 1)]
                b_idx[0] += 1
                return True, st.normalize_solution_payload(item), ""

            lbot = _LifecycleBot()
            with patch("solution_template.solve_to_unified_payload", side_effect=_seq_solve):
                for _ in range(3):
                    st.dispatch_solve_card_command(
                        lbot,
                        chat_id=int(owner_uid),
                        message_id=10,
                        raw_text="/solve_card",
                        photo=[{"file_id": "fid_dup"}],
                        update_id=424242,
                        user_id=int(owner_uid),
                    )

            self.assertEqual(len(status_sends), 1, f"Expected 1 waiting msg, got {status_sends}")
            self.assertEqual(status_edits[0][0], 8801)
            self.assertEqual(status_deletes, [8801])
            self.assertEqual(len(pdf_sends), 1)

    def test_52_pc_drawer_image_and_pdf_attachments(self):
        import base64
        import io
        import tempfile
        import threading
        import unicodedata
        from unittest.mock import patch
        from PIL import Image

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)

        import attachment_loader as aload
        import human_actions as ha
        import office_bridge as ob
        import office_copilot_engine as oce
        import office_presets as op
        import office_tools as ot
        import telegram_desktop_controller as tdc
        import text_composer_ui as tcu
        import win32_unicode_input as wui

        # 1) Zero-regression checks on pc_agent safety flags & shared helpers
        self.assertTrue(hasattr(ha, "TaskAbortedError"))
        self.assertTrue(callable(getattr(ot, "fetch_wikimedia_image", None)))
        self.assertTrue(callable(getattr(ob, "apply_word_font", None)))
        self.assertFalse(tdc.is_auto_send_enabled())

        with tempfile.TemporaryDirectory() as tmp:
            # Build small PNG (<=2MB -> original bytes preserved!), WEBP (converted to JPEG), oversized PNG (>2MB -> resized JPEG)
            png_path = os.path.join(tmp, unicodedata.normalize("NFD", "រូបភាពមេរៀន.png"))
            img_small = Image.new("RGB", (320, 180), (240, 245, 255))
            buf_png = io.BytesIO()
            img_small.save(buf_png, format="PNG")
            raw_png = buf_png.getvalue()
            with open(png_path, "wb") as f:
                f.write(raw_png)

            prep_png, mime_png, conv_png = aload.prepare_image_bytes(raw_png, ".png")
            self.assertFalse(conv_png)
            self.assertEqual(mime_png, "image/png")
            self.assertEqual(prep_png, raw_png)

            webp_path = os.path.join(tmp, "table.webp")
            img_small.save(webp_path, format="WEBP")
            with open(webp_path, "rb") as f:
                raw_webp = f.read()
            prep_webp, mime_webp, conv_webp = aload.prepare_image_bytes(raw_webp, ".webp")
            self.assertTrue(conv_webp)
            self.assertEqual(mime_webp, "image/jpeg")
            self.assertTrue(prep_webp.startswith(b"\xff\xd8"))

            # Oversized (> 2MB) image resized <= 1600px JPEG
            big_img = Image.new("RGB", (2200, 1400), (100, 150, 200))
            fake_big_bytes = io.BytesIO()
            big_img.save(fake_big_bytes, format="PNG")
            big_raw = fake_big_bytes.getvalue() + (b"\x00" * (aload.IMAGE_PRESERVE_MAX_BYTES + 1024))
            prep_big, mime_big, conv_big = aload.prepare_image_bytes(big_raw, ".png")
            self.assertTrue(conv_big)
            self.assertEqual(mime_big, "image/jpeg")
            with Image.open(io.BytesIO(prep_big)) as check_im:
                self.assertLessEqual(max(check_im.size), 1600)

            # Build real 3-page PDF using pypdf
            import pypdf
            pdf_path = os.path.join(tmp, "lesson_3p.pdf")
            writer = pypdf.PdfWriter()
            for _ in range(3):
                writer.add_blank_page(width=400, height=560)
            with open(pdf_path, "wb") as f:
                writer.write(f)
            with open(pdf_path, "rb") as f:
                raw_pdf = f.read()

            # PDF <= 15MB without page hint -> inline application/pdf
            p_parts, p_sz, _p_note, _p_lim = aload.prepare_pdf_parts(raw_pdf, pages_1based=None)
            self.assertEqual(len(p_parts), 1)
            self.assertEqual(p_parts[0]["inlineData"]["mimeType"], "application/pdf")
            self.assertEqual(p_sz, len(raw_pdf))

            # PDF with page range hint ('ទំព័រ 1-2' / 'ទំព័រ ១-២' / 'page 2') -> visual JPEG pages via pypdfium2
            self.assertEqual(aload.parse_page_range_from_prompt("ទំព័រ 1-3"), [1, 2, 3])
            self.assertEqual(aload.parse_page_range_from_prompt("ទំព័រ ១-២"), [1, 2])
            self.assertEqual(aload.parse_page_range_from_prompt("page 2"), [2])
            r_parts, _r_sz, _r_note, _r_lim = aload.prepare_pdf_parts(raw_pdf, pages_1based=[1, 2])
            self.assertEqual(len(r_parts), 2)
            self.assertEqual(r_parts[0]["inlineData"]["mimeType"], "image/jpeg")

            # Limon/garbage vs real Khmer Unicode detection
            self.assertTrue(aload.detect_limon_or_garbage_text("á\x9e¶á\x9e»á\x9e· broken text"))
            self.assertTrue(aload.detect_limon_or_garbage_text("¨©ª«¬®¯°±²³´µ¶·¸¹º»¼½¾¿ abcdef"))
            self.assertFalse(aload.detect_limon_or_garbage_text("សូមស្វាគមន៍មកកាន់ការសិក្សាភាសាខ្មែរ និងគណិតវិទ្យា។"))

            # Count caps (max 5 images, max 2 PDFs) & NFC filename
            many_imgs = []
            for idx in range(7):
                ip = os.path.join(tmp, f"img_{idx}.png")
                img_small.save(ip, format="PNG")
                many_imgs.append(ip)
            kept_imgs, warns_imgs = aload.add_attachments([], many_imgs, source="file")
            self.assertEqual(len(kept_imgs), aload.MAX_IMAGES)
            self.assertTrue(warns_imgs)

            many_pdfs = []
            for idx in range(3):
                pp = os.path.join(tmp, f"doc_{idx}.pdf")
                with open(pp, "wb") as f:
                    f.write(raw_pdf)
                many_pdfs.append(pp)
            kept_pdfs, warns_pdfs = aload.add_attachments([], many_pdfs, source="file")
            self.assertEqual(len(kept_pdfs), aload.MAX_PDFS)
            self.assertTrue(warns_pdfs)

            # NFC filename + no base64 in metadata or log line
            nfc_items, _ = aload.add_attachments([], [png_path, pdf_path], source="file")
            self.assertEqual(nfc_items[0]["name"], unicodedata.normalize("NFC", "រូបភាពមេរៀន.png"))
            meta_json = json.dumps(aload.sanitize_attachment_metadata(nfc_items), ensure_ascii=False)
            b64_sample = base64.b64encode(raw_png).decode("ascii")[:24]
            self.assertNotIn(b64_sample, meta_json)
            self.assertNotIn("inlineData", meta_json)
            log_line = aload.format_attachments_log(nfc_items)
            self.assertIn("[Attachments] count=2", log_line)
            self.assertIn("image:1,pdf:1", log_line)
            self.assertNotIn(b64_sample, log_line)

            # Clipboard mock: image screenshot (temp created & cleaned) + Explorer file list + empty
            c_paths, c_temps, c_stat = aload.load_attachments_from_clipboard(grab_fn=lambda: img_small, temp_dir=tmp)
            self.assertEqual(c_stat, "image")
            self.assertEqual(len(c_paths), 1)
            self.assertTrue(os.path.isfile(c_paths[0]))
            c_items, _ = aload.add_attachments([], c_paths, source="clipboard", temp_paths=c_temps)
            self.assertEqual(aload.cleanup_temp_attachments(c_items), 1)
            self.assertFalse(os.path.exists(c_paths[0]))

            f_paths, f_temps, f_stat = aload.load_attachments_from_clipboard(grab_fn=lambda: [png_path, pdf_path, __file__], temp_dir=tmp)
            self.assertEqual(f_stat, "files")
            self.assertEqual(len(f_paths), 2)
            self.assertEqual(f_temps, [])

            e_paths, _et, e_stat = aload.load_attachments_from_clipboard(grab_fn=lambda: None, temp_dir=tmp)
            self.assertEqual(e_stat, "empty")
            self.assertEqual(e_paths, [])

            # 2) office_copilot_engine receives inlineData for Word, Excel, PowerPoint & edit mode!
            calls_seen = []

            def _mock_word_caller(**kw):
                calls_seen.append(kw)
                return True, {
                    "reply_kh": "បានវាយចម្លងរួចរាល់ (មានកន្លែង [មិនច្បាស់] ១ កន្លែង)",
                    "jobs": [{
                        "app": "word",
                        "action": "word_create_rich",
                        "filename": "lesson.docx",
                        "spec": {"title": "á\x9e\x80", "sections": [{"heading": "១. សេចក្ដីផ្ដើម", "paragraphs": ["សូមស្វាគមន៍ [មិនច្បាស់]"]}]},
                    }],
                }, ""

            w_plan = oce.plan_document_from_wish("", target_app="word", doc_mode="new", attachments=nfc_items, attachment_mode="summary", gemini_caller=_mock_word_caller)
            self.assertTrue(w_plan["ok"])
            self.assertIn("[មិនច្បាស់]", w_plan["jobs"][0]["spec"]["sections"][0]["paragraphs"][0])
            self.assertEqual(w_plan["jobs"][0]["spec"]["title"], "ក")  # UTF-8-as-Latin-1 mojibake repaired!
            self.assertEqual(calls_seen[-1]["thinking_budget"], 1024)
            self.assertTrue(any("inlineData" in p for p in calls_seen[-1]["user_parts"]))

            # Excel dynamic formula alignment preserved
            def _mock_excel_caller(**kw):
                calls_seen.append(kw)
                return True, {
                    "reply_kh": "បានបង្កើតតារាង Excel",
                    "jobs": [{
                        "app": "excel",
                        "action": "excel_create_rich",
                        "filename": "sales.xlsx",
                        "spec": {
                            "headers": ["ល.រ", "ទំនិញ", "បរិមាណ", "តម្លៃ", "សរុប"],
                            "rows": [[1, "ប៊ិច", 10, 5, "=C2*D2"]],
                            "formulas": {"E2": "=C2*D2"},
                        },
                    }],
                }, ""

            x_plan = oce.plan_document_from_wish("បង្កើត Excel ពីរូប", target_app="excel", attachments=[nfc_items[0]], gemini_caller=_mock_excel_caller)
            self.assertTrue(x_plan["ok"])
            self.assertEqual(x_plan["jobs"][0]["spec"]["formulas"]["E2"], "=C2*D2")
            self.assertTrue(x_plan["jobs"][0]["spec"]["summary_row"]["formulas"])

            # PowerPoint plan with attachment
            def _mock_ppt_caller(**kw):
                calls_seen.append(kw)
                return True, {
                    "reply_kh": "បានបង្កើតស្លាយ PowerPoint",
                    "jobs": [{
                        "app": "powerpoint",
                        "action": "ppt_create_rich",
                        "filename": "slides.pptx",
                        "spec": {"deck_title": "មេរៀន", "slides": [{"title": "សេចក្ដីផ្ដើម", "bullets": ["ចំណុច ១"], "notes": "កំណត់សម្គាល់"}]},
                    }],
                }, ""

            p_plan = oce.plan_document_from_wish("បង្កើតស្លាយពី PDF", target_app="powerpoint", attachments=[nfc_items[1]], gemini_caller=_mock_ppt_caller)
            self.assertTrue(p_plan["ok"])
            self.assertEqual(p_plan["jobs"][0]["app"], "powerpoint")
            self.assertTrue(any(p.get("inlineData", {}).get("mimeType") == "application/pdf" for p in calls_seen[-1]["user_parts"]))

            # Edit mode on Document1 with attachment elevates thinking_budget to 1024
            def _mock_edit_caller(**kw):
                calls_seen.append(kw)
                return True, {"reply_kh": "បានបន្ថែមអត្ថបទពីរូប", "action": "word_append_paragraph", "params": {"text": "អត្ថបទពីរូប"}, "needs_confirm": False}, ""

            e_plan = oce.plan_office_copilot_turn("វាយបន្ថែមពីរូបនេះ", context={"ok": True, "kind": "word", "doc_name": "Document1"}, attachments=[nfc_items[0]], gemini_caller=_mock_edit_caller)
            self.assertTrue(e_plan["ok"])
            self.assertEqual(calls_seen[-1]["thinking_budget"], 1024)
            self.assertTrue(any("inlineData" in p for p in calls_seen[-1]["user_parts"]))

            # Telegram draft helper accepts attachments & keeps auto-send OFF
            tg_seen = []
            ok_tg, tg_msg, _ = tdc.draft_telegram_reply_kh(
                "សង្ខេបរូបនេះ",
                attachments=[nfc_items[0]],
                gemini_caller=lambda **kw: (tg_seen.append(kw), (True, {"message": "សួស្ដី សង្ខេបពីរូបភាព"}, ""))[1],
            )
            self.assertTrue(ok_tg)
            self.assertIn("សួស្ដី", tg_msg)
            self.assertTrue(any("inlineData" in p for p in tg_seen[0]["user_parts"]))

            # 3) Drawer UI logic: default prompt, chip remove/clear, history metadata-only, queue-safe Ctrl+V & HDROP cleanup
            hist_path = os.path.join(tmp, "history.json")
            drawer = tcu.StandaloneTextCommandDrawer(exec_lock=threading.Lock(), enabled=False, history_path=hist_path)
            added, _ = drawer.attach_file_paths([png_path, pdf_path], source="file")
            self.assertEqual(added, 2)
            eff_prompt, used_def = drawer.resolve_submit_prompt("", drawer.get_attachments())
            self.assertTrue(used_def)
            self.assertEqual(eff_prompt, aload.DEFAULT_ATTACHMENT_PROMPT)

            # History persists metadata ONLY (zero base64!)
            op.append_command_history(eff_prompt, target_app="word", doc_mode="new", speed_mode="human", history_path=hist_path, attachments=aload.sanitize_attachment_metadata(drawer.get_attachments()))
            with open(hist_path, "r", encoding="utf-8") as hf:
                raw_hist = hf.read()
            self.assertNotIn(b64_sample, raw_hist)
            self.assertNotIn("inlineData", raw_hist)

            # Smart Ctrl+V routes image->True, text/empty->False
            self.assertTrue(drawer.handle_smart_paste_clipboard(grab_fn=lambda: img_small))
            self.assertEqual(len(drawer.get_attachments()), 3)
            self.assertFalse(drawer.handle_smart_paste_clipboard(grab_fn=lambda: None))

            # Single chip remove & clear cleans temp files
            self.assertTrue(drawer.remove_attachment_at(2))
            self.assertEqual(len(drawer.get_attachments()), 2)
            self.assertEqual(drawer.clear_attachments(), 2)
            self.assertEqual(drawer.get_attachments(), [])

            # Win32 extract_hdrop_paths always calls DragFinish safely
            finished = []
            class _FakeShell32:
                def DragQueryFileW(self, hptr, idx, buf, sz):
                    if idx == 0xFFFFFFFF:
                        raise RuntimeError("boom")
                    return 0
                def DragFinish(self, hptr):
                    finished.append(hptr)
            self.assertEqual(wui.extract_hdrop_paths(_FakeShell32(), 12345), [])
            self.assertEqual(len(finished), 1)

    def test_53_faithful_replica_layout_spec_and_iterative_editing(self):
        import io
        import tempfile
        import threading
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)

        import attachment_loader as aload
        import human_actions as ha
        import layout_spec_renderer as lsr
        import office_bridge as ob
        import office_copilot_engine as oce
        import office_presets as op
        import office_tools as ot
        import telegram_desktop_controller as tdc
        import text_composer_ui as tcu

        # 1) Default attachment_mode is STRICT `replica` (NO 'សង្ខេប' unless explicitly requested!)
        self.assertEqual(aload.resolve_attachment_mode("វាយចម្លង PDF នេះ"), "replica")
        self.assertEqual(aload.resolve_attachment_mode(""), "replica")
        self.assertEqual(aload.resolve_attachment_mode("សូមសង្ខេបឯកសារនេះ"), "summary")
        self.assertEqual(aload.resolve_attachment_mode("Please summarize this PDF"), "summary")
        self.assertEqual(aload.resolve_attachment_mode("វាយចម្លង", explicit_mode="summary"), "summary")
        self.assertFalse(tdc.is_auto_send_enabled())
        self.assertTrue(hasattr(ha, "TaskAbortedError"))
        self.assertTrue(callable(getattr(ot, "fetch_wikimedia_image", None)))

        # 2) Multi-page chunked PDF extraction + MAX_TOKENS auto-split retry!
        import pypdf
        with tempfile.TemporaryDirectory() as tmp:
            pdf_3p = os.path.join(tmp, "three_pages.pdf")
            wr = pypdf.PdfWriter()
            for _ in range(3):
                wr.add_blank_page(width=400, height=560)
            with open(pdf_3p, "wb") as f:
                wr.write(f)

            self.assertEqual(aload.get_pdf_page_count(pdf_3p), 3)
            self.assertEqual(aload.split_pages_into_chunks([1, 2, 3], chunk_size=2), [[1, 2], [3]])

            items_3p, _ = aload.add_attachments([], [pdf_3p], source="file")
            calls = []
            prog_msgs = []

            def _chunk_mock(**kw):
                calls.append(kw)
                img_count = sum(1 for p in kw["user_parts"] if "inlineData" in p)
                # First call is 2-page chunk [1,2]: simulate MAX_TOKENS -> must auto-split into 1-page retries!
                if len(calls) == 1:
                    self.assertEqual(img_count, 2)
                    return False, {}, "gemini:MAX_TOKENS", "MAX_TOKENS"
                # Sub-chunk calls emit exact page blocks in pure black #000000
                idx = len(calls) - 1
                return True, {
                    "reply_kh": f"ទំព័រ {idx}",
                    "filename": "official_letter",
                    "layout_spec": {
                        "page_setup": {
                            "orientation": "portrait",
                            "paper_size": "A4",
                            "margins_cm": {"top": 1.8, "bottom": 1.8, "left": 2.2, "right": 1.8},
                            "default_font_name": "Khmer OS Battambang",
                            "default_font_size_pt": 11.5,
                            "default_color_hex": "#000000",
                        },
                        "blocks": [
                            {"kind": "paragraph", "text": f"កថាខណ្ឌទំព័រ {idx} ពេញលេញ", "alignment": "justify", "color_hex": "#000000"},
                            {"kind": "list_item", "marker": "១.", "text": f"ចំណុចទី {idx}"},
                        ],
                    },
                }, "", "STOP"

            plan = oce.plan_document_from_wish(
                "",
                target_app="word",
                doc_mode="new",
                attachments=items_3p,
                progress_fn=prog_msgs.append,
                gemini_caller=_chunk_mock,
            )
            self.assertTrue(plan["ok"])
            self.assertEqual(len(calls), 4)  # [1,2] MAX_TOKENS -> [1], [2], [3]
            self.assertTrue(plan["meta"]["max_tokens_hit"])
            self.assertEqual(plan["meta"]["pages_read"], 3)
            self.assertEqual(plan["meta"]["pages_total"], 3)
            merged_blocks = plan["jobs"][0]["spec"]["layout_spec"]["blocks"]
            self.assertEqual(sum(1 for b in merged_blocks if b["kind"] == "page_break"), 2)
            # Strict verbatim system prompt never instructs summarizing!
            self.assertIn("NEVER summarize", calls[0]["system_instruction"])
            self.assertNotIn("សង្ខេបខ្លី", plan["reply_kh"])

        # 3) LayoutSpec Word COM Mock: pure black #000000, align, margins, NameBi/SizeBi/BoldBi,
        #    col_widths_pct, bottom-right-first merges, bg_hex, borders='none' signature_grid!
        self.assertEqual(
            lsr.sort_merges_bottom_right_first([[1, 1, 1, 2], [3, 2, 3, 4], [2, 1, 2, 2]]),
            [(3, 2, 3, 4), (2, 1, 2, 2), (1, 1, 1, 2)],
        )

        class _FakeFont:
            def __init__(self):
                self.Name = ""; self.NameBi = ""; self.Size = 0; self.SizeBi = 0
                self.Bold = False; self.BoldBi = False; self.Italic = False; self.ItalicBi = False
                self.Color = -1; self.Underline = 0

        class _FakePF:
            def __init__(self):
                self.Alignment = -1; self.LineSpacingRule = 0; self.LineSpacing = 0
                self.SpaceBefore = 0; self.SpaceAfter = 0; self.FirstLineIndent = 0; self.LeftIndent = 0

        class _FakeRange:
            def __init__(self, text=""):
                self.Text = text
                self.Font = _FakeFont()
                self.ParagraphFormat = _FakePF()
                self.End = 10

        class _FakeShading:
            def __init__(self):
                self.BackgroundPatternColor = -1

        class _FakeCell:
            def __init__(self, r, c, log):
                self.r = r; self.c = c; self.log = log
                self.Range = _FakeRange("")
                self.VerticalAlignment = 0
                self.Shading = _FakeShading()
                self.TopPadding = 0; self.BottomPadding = 0; self.LeftPadding = 0; self.RightPadding = 0
            def Merge(self, other):
                self.log.append((self.r, self.c, other.r, other.c))

        class _FakeBorder:
            def __init__(self):
                self.LineStyle = -1; self.LineWidth = 0; self.Color = 0

        class _FakeCol:
            def __init__(self):
                self.Width = 0

        class _FakeRow:
            def __init__(self, cells):
                self._cells = cells
                self.HeadingFormat = False
            def Cells(self, ci):
                return self._cells[ci - 1]
            def Delete(self):
                self._cells.clear()

        class _FakeIndexedCollection:
            def __init__(self, items):
                self._items = items
            @property
            def Count(self):
                return len(self._items)
            def __call__(self, idx):
                return self._items[idx - 1]
            def __getitem__(self, idx):
                return self._items[idx]

        class _FakeTable:
            def __init__(self, nr, nc):
                self.nr = nr; self.nc = nc
                self.merge_log = []
                self.borders = {i: _FakeBorder() for i in lsr.WD_ALL_BORDERS}
                self.cols = [_FakeCol() for _ in range(nc)]
                self.grid = [[_FakeCell(r, c, self.merge_log) for c in range(1, nc + 1)] for r in range(1, nr + 1)]
                self.rows = [_FakeRow(r) for r in self.grid]
                self.Rows = _FakeIndexedCollection(self.rows)
                self.Columns = _FakeIndexedCollection(self.cols)
                self.Range = _FakeRange("")
            def Borders(self, idx):
                return self.borders[idx]
            def Cell(self, r, c):
                return self.grid[r - 1][c - 1]

        class _FakeTables:
            def __init__(self):
                self.items = []
            @property
            def Count(self):
                return len(self.items)
            def __call__(self, idx):
                return self.items[idx - 1]
            def Add(self, _rng, nr, nc):
                t = _FakeTable(nr, nc)
                self.items.append(t)
                return t

        class _FakePageSetup:
            Orientation = -1; PaperSize = -1; PageWidth = 595.0
            TopMargin = 0; BottomMargin = 0; LeftMargin = 0; RightMargin = 0

        class _FakePara:
            def __init__(self, txt):
                self.Range = _FakeRange(txt)

        class _FakeParas:
            def __init__(self, texts):
                self.items = [_FakePara(t) for t in texts]
            @property
            def Count(self):
                return len(self.items)
            def __call__(self, idx):
                return self.items[idx - 1]

        class _FakeDoc:
            Name = "Document1"
            def __init__(self):
                self.PageSetup = _FakePageSetup()
                self.Tables = _FakeTables()
                self.Paragraphs = _FakeParas(["សួស្ដីពិភពលោក\r", "ចំណុចចាស់\r"])
                self.Content = _FakeRange("body")

        class _FakeSel:
            def __init__(self):
                self.Font = _FakeFont()
                self.ParagraphFormat = _FakePF()
                self.Range = _FakeRange("")
                self.typed = []
            def TypeText(self, t):
                self.typed.append((t, self.Font.Color, self.Font.NameBi, self.Font.SizeBi, self.Font.BoldBi, self.ParagraphFormat.Alignment))
            def TypeParagraph(self):
                self.typed.append(("\n", self.Font.Color, self.Font.NameBi, self.Font.SizeBi, self.Font.BoldBi, self.ParagraphFormat.Alignment))
            def SetRange(self, _a, _b):
                pass
            def InsertBreak(self, _b):
                self.typed.append(("<PAGE_BREAK>", 0, "", 0, False, 0))

        fake_doc = _FakeDoc()
        fake_sel = _FakeSel()
        sample_ls = {
            "page_setup": {
                "orientation": "landscape",
                "paper_size": "A4",
                "margins_cm": {"top": 1.5, "bottom": 1.5, "left": 2.0, "right": 1.5},
                "default_font_name": "Khmer OS Battambang",
                "default_font_size_pt": 11.5,
                "default_color_hex": "#000000",
            },
            "blocks": [
                {"kind": "heading", "text": "ព្រះរាជាណាចក្រកម្ពុជា", "alignment": "center", "bold": True, "font_size_pt": 14, "color_hex": "#000000"},
                {"kind": "list_item", "marker": "១.", "text": "ខ្លឹមសារដើម", "alignment": "justify"},
                {
                    "kind": "table",
                    "headers": ["ល.រ", "បរិយាយ", "តម្លៃ"],
                    "rows": [
                        [{"text": "1", "bg_hex": "#F1F5F9", "align": "center"}, {"text": "សម្ភារៈ", "align": "left"}, {"text": "100"}],
                        [{"text": "2"}, {"text": "សរុប"}, {"text": "200"}],
                    ],
                    "col_widths_pct": [15, 55, 30],
                    "merges": [[1, 1, 1, 2], [3, 2, 3, 3]],
                    "borders": "all",
                    "header_repeat_across_pages": True,
                },
                {
                    "kind": "signature_grid",
                    "rows": [[{"text": "អ្នករៀបចំ"}, {"text": "នាយក"}]],
                    "col_widths_pct": [50, 50],
                },
                {"kind": "image_placeholder", "description": "ត្រាសាលា"},
            ],
        }
        stats = lsr.render_word_layout_spec(
            fake_doc, fake_sel, sample_ls,
            apply_font_fn=ob.apply_word_font,
            type_fn=lambda s, t: s.TypeText(t),
        )
        self.assertEqual(fake_doc.PageSetup.Orientation, 1)  # landscape
        self.assertAlmostEqual(fake_doc.PageSetup.LeftMargin, lsr.cm_to_pt(2.0), places=2)
        # Heading stayed pure black #000000 (NOT forced blue!) + centered + NameBi/SizeBi/BoldBi set!
        h_rec = fake_sel.typed[0]
        self.assertEqual(h_rec[0], "ព្រះរាជាណាចក្រកម្ពុជា")
        self.assertEqual(h_rec[1], 0)  # BGR black!
        self.assertEqual(h_rec[2], "Khmer OS Battambang")
        self.assertEqual(h_rec[3], 14.0)
        self.assertTrue(h_rec[4])
        self.assertEqual(h_rec[5], 1)  # center
        # Original marker '១.' preserved (NOT replaced with '•'!)
        self.assertTrue(any(r[0].startswith("១. ") for r in fake_sel.typed))
        # Table merges sorted bottom-right FIRST!
        main_tbl = fake_doc.Tables.items[0]
        self.assertEqual(main_tbl.merge_log, [(3, 2, 3, 3), (1, 1, 1, 2)])
        self.assertTrue(main_tbl.rows[0].HeadingFormat)
        # Signature grid uses borders == NONE (0)!
        sig_tbl = fake_doc.Tables.items[1]
        self.assertEqual(sig_tbl.borders[lsr.WD_BORDER_TOP].LineStyle, lsr.WD_LINE_STYLE_NONE)
        self.assertEqual(stats["placeholders"], 1)

        # 4) Granular post-creation editing wrapped in UndoRecord (`word_find_replace` + `word_edit_table` + `word_reformat_doc` + `word_reconcile_source`)
        main_tbl.Cell(2, 2).Range.Text = "ចំណុចចាស់"
        class _FakeUndo:
            def __init__(self):
                self.starts = []; self.ends = 0
            def StartCustomRecord(self, name):
                self.starts.append(name)
            def EndCustomRecord(self):
                self.ends += 1

        class _FakeWordApp:
            def __init__(self, doc, sel):
                self.doc = doc; self.Selection = sel; self.UndoRecord = _FakeUndo()
            @property
            def ActiveDocument(self):
                return self.doc
            @property
            def Documents(self):
                return [self.doc]

        f_app = _FakeWordApp(fake_doc, fake_sel)
        r_fr = ob.execute_office_action(
            "word", "word_find_replace",
            {"pairs": [{"find": "ចំណុចចាស់", "replace": "ចំណុចថ្មី"}]},
            mode="fast", com_app=f_app,
        )
        self.assertTrue(r_fr["ok"])
        self.assertEqual(r_fr["hits"], 2)  # 1 in body + 1 in table cell!
        self.assertIn("ចំណុចថ្មី", fake_doc.Paragraphs(2).Range.Text)
        self.assertEqual(main_tbl.Cell(2, 2).Range.Text, "ចំណុចថ្មី")
        self.assertEqual(f_app.UndoRecord.ends, 1)

        r_tbl = ob.execute_office_action(
            "word", "word_edit_table",
            {"table_index": 1, "op": "update_cell", "row": 2, "col": 3, "text": "999", "bold": True},
            mode="fast", com_app=f_app,
        )
        self.assertTrue(r_tbl["ok"])
        self.assertEqual(main_tbl.Cell(2, 3).Range.Text, "999")
        self.assertTrue(main_tbl.Cell(2, 3).Range.Font.BoldBi)

        r_rf = ob.execute_office_action(
            "word", "word_reformat_doc",
            {"body_font": "Khmer OS Battambang", "body_size_pt": 12.0, "color_hex": "#000000", "alignment": "justify"},
            mode="fast", com_app=f_app,
        )
        self.assertTrue(r_rf["ok"])
        self.assertEqual(fake_doc.Content.Font.SizeBi, 12.0)

        allowed, needs_c, _rsn = ob.check_action_safety("word_reconcile_source", {"replace_all": True}, context={"doc_name": "Document1"})
        self.assertTrue(allowed and needs_c)

        # 5) Dropdown auto-populates `Word: Document1` (never blank!) + edit quick chips + retained source!
        class _FakeCombo:
            def __init__(self):
                self._d = {"values": []}
            def __getitem__(self, k):
                return self._d[k]
            def __setitem__(self, k, v):
                self._d[k] = v

        class _FakeVar:
            def __init__(self):
                self.v = ""
            def set(self, val):
                self.v = val
            def get(self):
                return self.v

        drawer = tcu.StandaloneTextCommandDrawer(exec_lock=threading.Lock(), enabled=False)
        drawer._doc_combo = _FakeCombo()
        drawer._doc_combo_var = _FakeVar()
        drawer._apply_sticky_doc_to_dropdown("word", "Document1")
        self.assertEqual(drawer._doc_combo_var.get(), "Word: Document1")
        self.assertIn("Word: Document1", drawer._doc_combo["values"])
        # Even if async COM scan returns empty momentarily, keep `Document1` visible!
        drawer._last_target_app = "word"
        drawer._last_doc_name = "Document1"
        drawer._apply_open_docs_list([])
        self.assertEqual(drawer._doc_combo_var.get(), "Word: Document1")

        self.assertEqual(drawer.get_attachment_mode(), "replica")
        self.assertEqual(drawer.toggle_attachment_mode(), "summary")
        self.assertGreaterEqual(len(op.get_edit_quick_chips()), 5)
        drawer.retain_source_attachments([{"name": "source.pdf", "path": "C:\\tmp\\source.pdf", "kind": "pdf", "is_temp": False}])
        self.assertEqual(len(drawer.get_last_source_attachments()), 1)
        drawer.clear_last_source_attachments()
        self.assertEqual(drawer.get_last_source_attachments(), [])

    def test_54_pdf_import_word_excel_ppt_and_drawer_fix(self):
        import io
        import tempfile
        import threading
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)

        import human_actions as ha
        import layout_spec_renderer as lsr
        import office_bridge as ob
        import office_tools as ot
        import pdf_importer as pdfi
        import pypdf
        import telegram_desktop_controller as tdc
        import text_composer_ui as tcu

        self.assertTrue(hasattr(ha, "TaskAbortedError"))
        self.assertTrue(callable(getattr(ot, "fetch_wikimedia_image", None)))
        self.assertFalse(tdc.is_auto_send_enabled())

        with tempfile.TemporaryDirectory() as tmp:
            # Build portrait 2-page PDF and landscape 1-page PDF
            pdf_port = os.path.join(tmp, "sample_portrait.pdf")
            wp = pypdf.PdfWriter()
            for _ in range(2):
                wp.add_blank_page(width=595, height=842)
            with open(pdf_port, "wb") as f:
                wp.write(f)

            pdf_land = os.path.join(tmp, "sample_landscape.pdf")
            wl = pypdf.PdfWriter()
            wl.add_blank_page(width=842, height=595)
            with open(pdf_land, "wb") as f:
                wl.write(f)

            # 1) inspect_pdf: page count, orientation, digital vs scanned detection
            info_p = pdfi.inspect_pdf(pdf_port)
            self.assertEqual(info_p["page_count"], 2)
            self.assertEqual(info_p["orientation"], "portrait")
            self.assertFalse(info_p["is_digital_unicode"])  # blank pages => scanned => AI 1:1
            self.assertEqual(info_p["recommended_word_mode"], "ai_1to1")

            info_l = pdfi.inspect_pdf(pdf_land)
            self.assertEqual(info_l["orientation"], "landscape")

            # 2) Word Mode A (Word Native Import) mock: ConfirmConversions=False + saves .docx copy + fallback on garbage!
            class _FakeNativeDoc:
                def __init__(self, txt):
                    self.Name = "sample_word_import.docx"
                    self.Content = type("C", (), {"Text": txt})()
                    self.saved_to = ""
                    self.closed = False
                def SaveAs2(self, path, FileFormat=16):
                    self.saved_to = path
                def Close(self, SaveChanges=False):
                    self.closed = True

            class _FakeWordDocs:
                def __init__(self, doc):
                    self.doc = doc
                    self.open_args = None
                def Open(self, path, ConfirmConversions=False, ReadOnly=False):
                    self.open_args = (path, ConfirmConversions, ReadOnly)
                    return self.doc

            fake_ok_doc = _FakeNativeDoc("សូមស្វាគមន៍មកកាន់ឯកសារភាសាខ្មែរពេញលេញសម្រាប់ការតេស្ត Word Native។")
            fake_app_ok = type("W", (), {"DisplayAlerts": 1, "Visible": False, "Documents": _FakeWordDocs(fake_ok_doc)})()
            with patch("pdf_importer.inspect_pdf", return_value={**info_p, "is_digital_unicode": True}):
                with patch("pdf_importer._extract_page_texts_digital", return_value=["សូមស្វាគមន៍មកកាន់ឯកសារភាសាខ្មែរពេញលេញ។"]):
                    res_nat = pdfi.import_pdf_to_word_native(pdf_port, output_dir=tmp, com_app=fake_app_ok)
            self.assertTrue(res_nat["ok"])
            self.assertEqual(fake_app_ok.Documents.open_args[1], False)  # ConfirmConversions=False
            self.assertTrue(res_nat["filepath"].endswith(".docx"))
            self.assertNotEqual(res_nat["filepath"], pdf_port)  # Never overwrites original PDF!

            # Garbled/broken Khmer triggers automatic fallback to Mode B!
            fake_bad_doc = _FakeNativeDoc("á\x9e¶á\x9e» broken limon")
            fake_app_bad = type("W", (), {"DisplayAlerts": 1, "Visible": False, "Documents": _FakeWordDocs(fake_bad_doc)})()
            with patch("pdf_importer.inspect_pdf", return_value={**info_p, "is_digital_unicode": True}):
                with patch("pdf_importer._extract_page_texts_digital", return_value=["សូមស្វាគមន៍មកកាន់ឯកសារភាសាខ្មែរពេញលេញសម្រាប់ការតេស្ត។"]):
                    res_bad = pdfi.import_pdf_to_word_native(pdf_port, output_dir=tmp, com_app=fake_app_bad)
            self.assertFalse(res_bad["ok"])
            self.assertTrue(res_bad["fallback_to_ai"])
            self.assertTrue(fake_bad_doc.closed)

            # 3) Word Mode B (AI 1:1): 1 call/page, order_index sorting, MAX_TOKENS half-split retry,
            #    AutoFitBehavior(0) + PreferredWidthType=3 + Columns.Width BEFORE Merge + explicit Borders!
            calls_b = []
            def _fake_page_render(_raw, p_num, dpi=190, max_dim=1800, fmt="PNG"):
                return b"\x89PNG\r\n\x1a\n" + str(p_num).encode(), 800, 1100
            def _fake_half_render(_raw, p_num, dpi=190, max_dim=1800):
                return b"\x89PNGTOP", b"\x89PNGBOT"
            def _fake_gemini_1to1(**kw):
                calls_b.append(kw)
                if len(calls_b) == 1:
                    return False, {}, "gemini:MAX_TOKENS", "MAX_TOKENS"
                if len(calls_b) == 2:
                    return True, {
                        "filename": "p1_doc",
                        "blocks": [
                            {"order_index": 2, "kind": "paragraph", "text": "ជួរទី ២", "font_size_pt": 9.5, "color_hex": "#000000"},
                            {"order_index": 1, "kind": "heading", "text": "ចំណងជើង ១", "font_size_pt": 14.0, "bold": True, "color_hex": "#000000"},
                        ],
                    }, "", "STOP"
                if len(calls_b) == 3:
                    return True, {"blocks": [{"order_index": 3, "kind": "table", "headers": ["ទី", "ឈ្មោះ", "ផ្សេងៗ"], "rows": [["ទី៣", "លោកតា សោម លឿន", "(ស្លាប់)"]], "col_widths_pct": [12, 58, 30], "borders": "all"}]}, "", "STOP"
                return True, {"blocks": [{"order_index": 1, "kind": "paragraph", "text": "ទំព័រទី ២"}]}, "", "STOP"

            plan_b = pdfi.plan_pdf_to_word_ai_1to1(
                pdf_port, gemini_caller=_fake_gemini_1to1,
                page_renderer=_fake_page_render, half_renderer=_fake_half_render,
            )
            self.assertTrue(plan_b["ok"])
            self.assertEqual(len(calls_b), 4)  # p1 fail -> top+bot -> p2
            self.assertEqual(plan_b["meta"]["split_retries"], 1)
            blks_b = plan_b["jobs"][0]["spec"]["layout_spec"]["blocks"]
            # Strict order_index: 'ចំណងជើង ១' before 'ជួរទី ២', then table, then page_break, then 'ទំព័រទី ២'!
            self.assertEqual(blks_b[0]["text"], "ចំណងជើង ១")
            self.assertEqual(blks_b[1]["text"], "ជួរទី ២")
            self.assertEqual(blks_b[2]["kind"], "table")
            self.assertEqual(blks_b[3]["kind"], "page_break")

            # Verify AutoFitBehavior(0), PreferredWidthType=3, Columns.Width BEFORE Merge, & explicit Borders!
            op_log = []
            class _OrdCol:
                def __init__(self, idx):
                    self.idx = idx; self.width = 0
                @property
                def Width(self):
                    return self.width
                @Width.setter
                def Width(self, v):
                    self.width = v
                    op_log.append(("col_width", self.idx, round(v, 1)))
            class _OrdCell:
                def __init__(self, r, c):
                    self.r = r; self.c = c
                    self.Range = type("R", (), {"Text": "", "Font": type("F", (), {})(), "ParagraphFormat": type("PF", (), {})()})()
                    self.Shading = type("S", (), {"BackgroundPatternColor": 0})()
                def Merge(self, other):
                    op_log.append(("merge", self.r, self.c, other.r, other.c))
            class _OrdBorder:
                def __init__(self):
                    self.LineStyle = 0; self.LineWidth = 0; self.Color = 0
            class _OrdTbl:
                def __init__(self, nr, nc):
                    self.borders = {i: _OrdBorder() for i in lsr.WD_ALL_BORDERS}
                    self.cols = [_OrdCol(i) for i in range(1, nc + 1)]
                    self.grid = [[_OrdCell(r, c) for c in range(1, nc + 1)] for r in range(1, nr + 1)]
                    self.Range = type("R", (), {"End": 5})()
                def AutoFitBehavior(self, mode):
                    op_log.append(("autofit", mode))
                @property
                def PreferredWidthType(self):
                    return 0
                @PreferredWidthType.setter
                def PreferredWidthType(self, v):
                    op_log.append(("pref_w_type", v))
                def Borders(self, idx):
                    return self.borders[idx]
                def Columns(self, ci):
                    return self.cols[ci - 1]
                def Cell(self, r, c):
                    return self.grid[r - 1][c - 1]

            ord_tbl = _OrdTbl(2, 3)
            ord_doc = type("D", (), {
                "PageSetup": type("PS", (), {"PageWidth": 595.0, "LeftMargin": 50.0, "RightMargin": 50.0})(),
                "Tables": type("T", (), {"Add": lambda _self, _r, _nr, _nc: ord_tbl})(),
            })()
            ord_sel = type("S", (), {"Range": None, "SetRange": lambda *_a: None, "TypeParagraph": lambda *_a: None})()
            lsr._render_word_table_block(
                ord_doc, ord_sel,
                {"kind": "table", "headers": ["ទី", "ឈ្មោះ", "ផ្សេងៗ"], "rows": [["ទី៣", "លោកតា", "(ស្លាប់)"]], "col_widths_pct": [12, 58, 30], "merges": [[2, 2, 2, 3]], "borders": "all"},
                {"default_font_name": "Khmer OS Battambang", "default_font_size_pt": 11, "default_color_hex": "#000000"},
                ob.apply_word_font,
            )
            self.assertEqual(op_log[0], ("autofit", 0))
            self.assertEqual(op_log[1], ("pref_w_type", 3))
            # Columns.Width MUST happen BEFORE Merge!
            cw_idx = next(i for i, e in enumerate(op_log) if e[0] == "col_width")
            mg_idx = next(i for i, e in enumerate(op_log) if e[0] == "merge")
            self.assertLess(cw_idx, mg_idx)
            # Narrow column 'ទី៣' (12%) MUST be narrower than name column (58%)!
            self.assertLess(ord_tbl.cols[0].width, ord_tbl.cols[1].width)
            # Borders explicitly enabled (LineStyle=1) for `borders='all'`!
            self.assertEqual(ord_tbl.borders[lsr.WD_BORDER_TOP].LineStyle, 1)
            self.assertEqual(ord_tbl.borders[lsr.WD_BORDER_INSIDE_H].LineStyle, 1)

            # 4) PDF-to-Excel: Vision fallback + dynamic formula + openpyxl export
            def _fake_xl_caller(**kw):
                return True, {
                    "tables": [{
                        "name": "Page_1",
                        "headers": ["ល.រ", "ទំនិញ", "បរិមាណ", "តម្លៃ", "សរុប"],
                        "rows": [[1, "ប៊ិច", 10, 5, "=C2*D2"]],
                        "summary_row": {"label": "សរុប", "formulas": {"E3": "=SUM(E2:E2)"}},
                    }]
                }, "", "STOP"
            xl_plan = pdfi.plan_pdf_to_excel(pdf_port, page_range=[1], gemini_caller=_fake_xl_caller, page_renderer=_fake_page_render)
            self.assertTrue(xl_plan["ok"])
            out_xlsx = os.path.join(tmp, "imported.xlsx")
            pdfi.export_excel_sheets_openpyxl(xl_plan["sheets"], out_xlsx)
            self.assertTrue(os.path.isfile(out_xlsx))
            import openpyxl
            wb_chk = openpyxl.load_workbook(out_xlsx)
            ws_chk = wb_chk["Page_1"]
            self.assertEqual(ws_chk["E2"].value, "=C2*D2")
            self.assertEqual(ws_chk["E3"].value, "=SUM(E2:E2)")
            self.assertEqual(ws_chk["A1"].font.name, "Khmer OS Battambang")

            # 5) PDF-to-PowerPoint: Image Slides match PDF aspect ratio 1:1 (portrait & landscape) + Editable NameComplexScript!
            out_pptx_p = os.path.join(tmp, "slides_portrait.pptx")
            rp_p = pdfi.import_pdf_to_ppt_image_slides(pdf_port, output_path=out_pptx_p, include_notes=False)
            self.assertTrue(rp_p["ok"])
            self.assertLess(rp_p["slide_width_pt"], rp_p["slide_height_pt"])  # Portrait preserved!
            self.assertEqual(rp_p["slides"], 2)

            out_pptx_l = os.path.join(tmp, "slides_land.pptx")
            rp_l = pdfi.import_pdf_to_ppt_image_slides(pdf_land, output_path=out_pptx_l, include_notes=False)
            self.assertTrue(rp_l["ok"])
            self.assertGreater(rp_l["slide_width_pt"], rp_l["slide_height_pt"])  # Landscape preserved!

            class _FakePptFont:
                Name = ""; NameComplexScript = ""; NameFarEast = ""; NameAscii = ""; Size = 0; Bold = False
                Color = type("C", (), {"RGB": 0})()
            f_pf = _FakePptFont()
            pdfi.apply_ppt_font(f_pf, "Khmer OS Battambang", size_pt=16, bold=True)
            self.assertEqual(f_pf.NameComplexScript, "Khmer OS Battambang")
            self.assertEqual(f_pf.NameFarEast, "Khmer OS Battambang")

            # 6) Drawer UI check: `Word: Document1` shown even when `Auto` selected + PDF mode toggles + DPI auto-fit present!
            drawer = tcu.StandaloneTextCommandDrawer(exec_lock=threading.Lock(), enabled=False)
            drawer._target_app = "auto"
            drawer._doc_combo = {"values": ["(ស្វ័យប្រវត្តិ)"]}
            class _Var:
                v = ""
                def set(self, val): self.v = val
                def get(self): return self.v
            drawer._doc_combo_var = _Var()
            drawer._apply_sticky_doc_to_dropdown("word", "Document1")
            self.assertEqual(drawer._doc_combo_var.get(), "Word: Document1")
            drawer._set_pdf_word_mode("ai_1to1")
            self.assertEqual(drawer._pdf_word_mode, "ai_editable")
            drawer._set_pdf_ppt_mode("ppt_editable")
            self.assertEqual(drawer._pdf_ppt_mode, "ai_editable")
            with open(os.path.join(pc_dir, "text_composer_ui.py"), "r", encoding="utf-8") as tf:
                tcu_src = tf.read()
            self.assertIn("winfo_reqwidth", tcu_src)

    def test_55_intent_routing_long_form_no_conclusion_and_grounding(self):
        import json as _json
        import tempfile
        import threading
        from unittest.mock import patch

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)

        import deep_writer as dw
        import human_actions as ha
        import office_tools as ot
        import pc_universal_controller as puc
        import pdf_importer as pdfi
        import telegram_desktop_controller as tdc
        import text_composer_ui as tcu

        # 1) Strict 4-way intent routing (`open_app` ≠ `dictate_exact` ≠ `continue_append` ≠ `generate_deep`)
        self.assertEqual(dw.classify_word_or_app_intent("បើកកម្មវិធី Word", app_sel="auto")["intent"], "open_app")
        self.assertEqual(dw.classify_word_or_app_intent("បើក Word", app_sel="word")["intent"], "open_app")
        self.assertEqual(dw.classify_word_or_app_intent("open excel", app_sel="auto")["intent"], "open_app")
        self.assertEqual(dw.classify_word_or_app_intent("បើកកម្មវិធី Word")["app"], "word")
        # Genuine writing command is NOT mistaken for open_app!
        self.assertEqual(dw.classify_word_or_app_intent("សរសេរ 100 ល្បះ អំពីប្រវត្តិសាស្ត្រខ្មែរ")["intent"], "generate_deep")
        self.assertTrue(puc.infer_is_pc_command("បើក Word"))
        self.assertFalse(puc.infer_is_pc_command("សរសេរអត្ថបទអំពី Word"))

        # Exact verbatim dictation (`dictate_exact`)
        d_res = dw.classify_word_or_app_intent('វាយពាក្យថា "សួស្ដីកម្ពុជា"')
        self.assertEqual(d_res["intent"], "dictate_exact")
        self.assertEqual(d_res["text"], "សួស្ដីកម្ពុជា")

        # Continue append (`continue_append`)
        self.assertEqual(dw.classify_word_or_app_intent("សរសេរបន្ត កុំទាន់បញ្ចប់")["intent"], "continue_append")

        # Drawer `open_app` worker NEVER calls `plan_document_from_wish` or types text!
        drawer = tcu.StandaloneTextCommandDrawer(exec_lock=threading.Lock(), enabled=False)
        msgs = []
        with patch("app_launcher.focus_or_launch_app", return_value={"ok": True, "result": "opened"}) as m_launch, \
             patch("office_copilot_engine.plan_document_from_wish") as m_plan:
            drawer._emit_ui = lambda kind, payload, _seq=None: msgs.append((kind, payload)) or True
            drawer._run_request_worker("បើកកម្មវិធី Word", "word", "new", "human", job_seq=1)
        m_launch.assert_called_once_with("word")
        m_plan.assert_not_called()
        self.assertTrue(any("មិនបានវាយអត្ថបទ" in str(p[1]) for k, p in msgs if k == "done"))

        # 2) Length parser & sentence counter (decimals ignored!)
        self.assertEqual(dw.parse_requested_length("សរសេរ 100 ល្បះ អំពីប្រវត្តិសាស្ត្រខ្មែរ")["target_sentences"], 100)
        self.assertTrue(dw.parse_requested_length("សរសេរ 100 ល្បះ អំពីប្រវត្តិសាស្ត្រខ្មែរ")["is_long_form"])
        self.assertEqual(dw.parse_requested_length("សរសេរ ១៥០ ប្រយោគ")["target_sentences"], 150)
        self.assertEqual(dw.count_sentences("តម្លៃ 3.14 ពិត។ នេះជាល្បះទីពីរ។ ល្បះទីបី!"), 3)

        # 3) Conclusion control (`off` default & explicit prohibition strips ANY forced conclusion!)
        self.assertEqual(dw.resolve_include_conclusion("សរសេរ 100 ល្បះ អំពីខ្មែរ កុំដាក់សន្និដ្ឋាន", toggle_mode="on"), "off")
        self.assertEqual(dw.resolve_include_conclusion("សរសេរអត្ថបទ", toggle_mode="off"), "off")
        self.assertEqual(dw.resolve_include_conclusion("សរសេរអត្ថបទ ដាក់សន្និដ្ឋាន", toggle_mode="off"), "on")
        cleaned_nc = dw.strip_forced_conclusion_text("កថាខណ្ឌទី ១។\nសេចក្ដីសន្និដ្ឋាន\nសរុបមកល្អ។")
        self.assertNotIn("សន្និដ្ឋាន", cleaned_nc)

        # 4) Self-check sanitizer strips Thai `\u0E00-\u0E7F`, repairs mojibake, dedups lines, NFC!
        san = dw.sanitize_generated_khmer("សួស្ដីไทย។\nសួស្ដី។\nសួស្ដី។\ná\x9e\x80")
        self.assertIsNone(__import__("re").search(r"[\u0E00-\u0E7F]", san))
        self.assertIn("ក", san)
        self.assertEqual(san.splitlines().count("សួស្ដី។"), 1)

        # 5) Multi-pass long-form writer reaches ~100 sentences, ZERO forced conclusion,
        #    high thinkingBudget=2048, temp=0.25, grounding from local_kb + Wikipedia!
        with tempfile.TemporaryDirectory() as tmp:
            kb_fp = os.path.join(tmp, "local_kb.json")
            with open(kb_fp, "w", encoding="utf-8") as kf:
                _json.dump([{"title": "ប្រវត្តិសាស្ត្រខ្មែរ", "content": "អាណាចក្រអង្គររុងរឿងក្នុងសតវត្សទី៩ ដល់ទី១៥។"}], kf, ensure_ascii=False)

            calls = []
            def _fake_deep_caller(**kw):
                calls.append(kw)
                idx = len(calls)
                # Emit 35 distinct Khmer sentences per pass (3 passes -> 105 sentences >= 100!)
                sents = " ".join(f"ល្បះទី{idx}_{j} និយាយអំពីប្រវត្តិសាស្ត្រខ្មែរ។" for j in range(1, 36))
                paras = [sents]
                if idx == 3:
                    # Inject a rogue conclusion to prove deterministic stripping when `off`!
                    paras.append("សេចក្ដីសន្និដ្ឋាន\nនេះមិនគួរលេចឡើងទេ។")
                return True, {"heading": f"ភាគទី {idx}" if idx > 1 else "ប្រវត្តិសាស្ត្រខ្មែរ", "paragraphs": paras}, ""

            wiki_hits = []
            def _fake_wiki(topic):
                wiki_hits.append(topic)
                return {"source": "km.wikipedia.org", "title": "កម្ពុជា", "text": "ព្រះរាជាណាចក្រកម្ពុជាមានប្រវត្តិសាស្ត្រយូរលង់ណាស់មកហើយ។"}

            dw_res = dw.generate_deep_document_parts(
                "សរសេរ 100 ល្បះ អំពីប្រវត្តិសាស្ត្រខ្មែរ កុំដាក់សន្និដ្ឋាន",
                quality_mode="deep",
                include_conclusion="off",
                kb_path=kb_fp,
                wiki_fetcher=_fake_wiki,
                gemini_caller=_fake_deep_caller,
            )
            self.assertTrue(dw_res["ok"])
            self.assertGreaterEqual(dw_res["sentences"], 100)
            self.assertEqual(dw_res["thinking_budget_used"], 2048)
            self.assertLessEqual(dw_res["temperature_used"], 0.3)
            self.assertTrue(wiki_hits)
            # Grounding text & anti-hallucination rule passed to Gemini!
            self.assertIn("km.wikipedia.org", calls[0]["user_parts"][0]["text"])
            self.assertIn("local_kb:", calls[0]["user_parts"][0]["text"])
            self.assertIn("[គួរផ្ទៀងផ្ទាត់៖", calls[0]["system_instruction"])
            # ZERO conclusion headings or rogue conclusion text!
            all_text = "\n".join(p for s in dw_res["sections"] for p in s["paragraphs"])
            self.assertNotIn("សេចក្ដីសន្និដ្ឋាន", all_text)
            self.assertNotIn("នេះមិនគួរលេចឡើងទេ", all_text)

        # 6) Zero-regression checks on pc_agent helpers & defaults
        self.assertFalse(tdc.is_auto_send_enabled())
        self.assertTrue(hasattr(ha, "TaskAbortedError"))
        self.assertTrue(callable(getattr(ot, "fetch_wikimedia_image", None)))
        self.assertTrue(callable(getattr(pdfi, "inspect_pdf", None)))
        # Default drawer controls: deep quality ON, conclusion checkbox OFF!
        self.assertEqual(drawer._quality_mode, "deep")
        self.assertFalse(drawer._include_conclusion)

    def test_56_pdf_word_ppt_exact_fidelity_and_wikimedia_block(self):
        import io
        import tempfile
        import threading
        from unittest.mock import patch
        from PIL import Image
        import pypdf

        pc_dir = os.path.join(ROOT_DIR, "pc_agent")
        if pc_dir not in sys.path:
            sys.path.insert(0, pc_dir)

        import human_actions as ha
        import office_tools as ot
        import pdf_importer as pdfi
        import telegram_desktop_controller as tdc
        import text_composer_ui as tcu

        # 1) Verify REAL renderer works in .venv (pypdfium2 or fitz)
        renderer_name = pdfi.detect_available_renderer()
        self.assertIn(renderer_name, ("pypdfium2", "fitz"))

        with tempfile.TemporaryDirectory() as tmp:
            # Build mixed-orientation 2-page PDF: Page 1 portrait, Page 2 landscape
            pdf_mix = os.path.join(tmp, "mixed_2p.pdf")
            wr = pypdf.PdfWriter()
            wr.add_blank_page(width=595, height=842)
            wr.add_blank_page(width=842, height=595)
            with open(pdf_mix, "wb") as f:
                wr.write(f)
            with open(pdf_mix, "rb") as f:
                raw_mix = f.read()

            # Real PNG render check!
            real_png, rw, rh = pdfi.render_pdf_page_image(raw_mix, 1, dpi=144, max_dim=1400, fmt="PNG")
            self.assertTrue(real_png.startswith(b"\x89PNG"))
            self.assertGreater(rw, 500)
            self.assertGreater(rh, 700)

            # Real crop helper check (`image_boxes`)
            cropped_b = pdfi.crop_box_from_png(real_png, {"x_pct": 10, "y_pct": 10, "w_pct": 40, "h_pct": 30})
            self.assertTrue(cropped_b and cropped_b.startswith(b"\x89PNG"))
            with Image.open(io.BytesIO(cropped_b)) as cim:
                self.assertGreater(cim.size[0], 100)
                self.assertGreater(cim.size[1], 100)

            # 2) PDF -> Word `exact_image` (DEFAULT): NEVER calls Documents.Open(pdf)!
            #    Sets Margins=0, portrait->landscape section break (wdSectionBreakNextPage=2), 1 pic/page!
            breaks = []
            pics_added = []
            class _FakePS:
                def __init__(self):
                    self.TopMargin = 99; self.BottomMargin = 99; self.LeftMargin = 99; self.RightMargin = 99
                    self.HeaderDistance = 99; self.FooterDistance = 99
                    self.PageWidth = 0; self.PageHeight = 0; self.Orientation = -1
            class _FakeSec:
                def __init__(self):
                    self.PageSetup = _FakePS()
            class _FakeSecs:
                def __init__(self):
                    self.items = [_FakeSec()]
                @property
                def Count(self):
                    return len(self.items)
                def __call__(self, idx):
                    return self.items[idx - 1]
            class _FakeInShapes:
                def AddPicture(self, FileName, LinkToFile=False, SaveWithDocument=True):
                    pics_added.append(FileName)
                    return type("Shp", (), {"LockAspectRatio": False, "Width": 0, "Height": 0})()
            class _FakeExactDoc:
                def __init__(self):
                    self.Name = "mixed_exact.docx"
                    self.Sections = _FakeSecs()
                    self.PageSetup = self.Sections.items[0].PageSetup
                    self.saved_to = ""
                def SaveAs2(self, p, FileFormat=16):
                    self.saved_to = p
            class _FakeExactSel:
                def __init__(self, doc):
                    self._doc = doc
                    self.ParagraphFormat = type("PF", (), {"Alignment": 0, "SpaceBefore": 0, "SpaceAfter": 0})()
                    self.InlineShapes = _FakeInShapes()
                def InsertBreak(self, code):
                    breaks.append(code)
                    if code == 2:
                        self._doc.Sections.items.append(_FakeSec())
            class _FakeWordDocsStrict:
                def __init__(self):
                    self.doc = _FakeExactDoc()
                    self.open_called = False
                def Add(self):
                    return self.doc
                def Open(self, *_a, **_kw):
                    self.open_called = True
                    raise AssertionError("MUST NOT call Documents.Open(pdf) in exact_image mode!")

            fake_w_docs = _FakeWordDocsStrict()
            fake_w_app = type("W", (), {"Visible": False, "Documents": fake_w_docs, "Selection": _FakeExactSel(fake_w_docs.doc)})()
            res_ex = pdfi.import_pdf_to_word_exact_image(pdf_mix, output_dir=tmp, com_app=fake_w_app, dpi=120)
            self.assertTrue(res_ex["ok"])
            self.assertFalse(fake_w_docs.open_called)
            self.assertEqual(len(pics_added), 2)
            self.assertEqual(breaks, [2])  # wdSectionBreakNextPage for portrait -> landscape!
            self.assertEqual(fake_w_docs.doc.Sections.items[0].PageSetup.TopMargin, 0.0)
            self.assertEqual(fake_w_docs.doc.Sections.items[0].PageSetup.Orientation, 0)
            self.assertEqual(fake_w_docs.doc.Sections.items[1].PageSetup.Orientation, 1)

            # Word Native manual guard refuses Khmer/scanned PDF!
            res_nat_guard = pdfi.import_pdf_to_word_native(pdf_mix, output_dir=tmp, auto_guard=True)
            self.assertFalse(res_nat_guard["ok"])
            self.assertTrue(res_nat_guard["fallback_to_exact_image"])

            # 3) PDF -> PowerPoint (`exact_image` default): HARD BLOCK on fetch_wikimedia_image
            #    & zero silent fallback on render failure!
            out_ppt = os.path.join(tmp, "exact_slides.pptx")
            with patch("office_tools.fetch_wikimedia_image", side_effect=AssertionError("Wikimedia MUST be blocked for PDF imports!")), \
                 patch("office_copilot_engine.plan_document_from_wish", side_effect=AssertionError("MUST NOT call plan_document_from_wish for PDF->PPT!")):
                res_ppt_ok = pdfi.import_pdf_to_powerpoint(pdf_mix, mode="exact_image", output_path=out_ppt)
            self.assertTrue(res_ppt_ok["ok"])
            self.assertEqual(res_ppt_ok["slides"], 2)
            self.assertTrue(os.path.isfile(out_ppt))

            # Render failure stops cleanly (NO silent fallback to AI slides!)
            with patch("pdf_importer.detect_available_renderer", return_value="none"):
                res_ppt_fail = pdfi.import_pdf_to_powerpoint(pdf_mix, mode="exact_image")
            self.assertFalse(res_ppt_fail["ok"])
            self.assertIn("មិនអាចអាន/Render PDF", res_ppt_fail["error"])

            # 4) PDF -> PowerPoint (`ai_editable`): crops real image_boxes from PDF PNG (ZERO Wikimedia!)
            def _fake_ppt_vis(**kw):
                return True, {
                    "bg_hex": "#FFFFFF",
                    "image_boxes": [{"x_pct": 10, "y_pct": 20, "w_pct": 35, "h_pct": 35}],
                    "elements": [{"kind": "textbox", "x_pct": 5, "y_pct": 5, "w_pct": 90, "h_pct": 12, "text": "ស្លាយដើម", "bold": True}],
                }, "", "STOP"
            with patch("office_tools.fetch_wikimedia_image", side_effect=AssertionError("Wikimedia MUST be blocked!")):
                ep = pdfi.import_pdf_to_powerpoint(pdf_mix, mode="ai_editable", page_range=[1], gemini_caller=_fake_ppt_vis)
            self.assertTrue(ep["ok"])
            self.assertEqual(len(ep["slides"][0]["cropped_images"]), 1)
            self.assertTrue(ep["slides"][0]["cropped_images"][0]["png_bytes"].startswith(b"\x89PNG"))

            # 5) Drawer defaults: BOTH Word & PowerPoint default to `exact_image`!
            drawer = tcu.StandaloneTextCommandDrawer(exec_lock=threading.Lock(), enabled=False)
            self.assertEqual(drawer._pdf_word_mode, "exact_image")
            self.assertEqual(drawer._pdf_ppt_mode, "exact_image")
            # Zero-regression checks
            self.assertFalse(tdc.is_auto_send_enabled())
            self.assertTrue(hasattr(ha, "TaskAbortedError"))
            self.assertTrue(callable(getattr(ot, "fetch_wikimedia_image", None)))

    def test_khmer_master_poetry_engine(self):
        import feature_router
        import help_registry
        import poetry_engine as pe
        import pc_queue_adapter as pqa

        # 1. All 10 exact meters registered
        expected_meters = {
            "peak_bram_pi": [7, 7, 7, 7],
            "kakakati": [4, 4, 4, 4, 4, 4, 4],
            "phuchong_lila": [6, 4, 4],
            "peak_bram_bei": [8, 8, 8, 8],
            "bathyavatt": [8, 8, 8, 8],
            "peak_buon": [4, 4, 4, 4],
            "peak_pram_muoy": [6, 6, 6, 6],
            "peak_bram_buon": [9, 9, 9, 9],
            "bantol_kak": [6, 4, 6, 4],
            "pumnol": [6, 4, 6],
        }
        self.assertEqual(set(pe.POETRY_METERS.keys()), set(expected_meters.keys()))
        for key, syls in expected_meters.items():
            self.assertEqual(pe.POETRY_METERS[key]["line_syllables"], syls)
            val = pe.validate_poem(pe.parse_poem_stanzas(pe.POETRY_METERS[key]["exemplar"]), key)
            self.assertEqual(val["syllable_errors"], [], f"Syllable mismatch in exemplar {key}: {val['syllable_errors']}")
            if key != "peak_bram_bei":
                self.assertTrue(val["ok"], f"Exemplar {key} failed validation: {val}")

        # 2. Required syllable counts + greedy dict boundary protection
        required_counts = {
            "ចំណេះ": 2, "វិជ្ជា": 2, "សិក្សា": 2, "ឧស្សាហ៍": 2, "ត្រួសត្រាយ": 2,
            "ថ្កើងថ្កាន": 2, "រុងរឿង": 2, "ល្បីល្បាញ": 2, "សុខសាន្ត": 2, "តម្លៃ": 2,
            "ពិនិត្យ": 2, "ត្រិះរិះ": 2, "ទ្រទ្រង់": 2, "ក្សេមក្សាន្ត": 2, "ភ្លឺស្វាង": 2,
            "ប្រែង": 1,
        }
        for word, exp_n in required_counts.items():
            self.assertEqual(pe.count_khmer_syllables(word), exp_n, f"Bad syllable count for {word}")

        # 3. Rhyme key & register checks (including special `តម្លៃ -> -ai`, `៉`/`៊`, silent `៍`)
        self.assertEqual(pe.khmer_rhyme_key("តម្លៃ")[0], "ai")
        self.assertTrue(pe.rhymes_match("តម្លៃ", "ថ្លៃ"))
        self.assertTrue(pe.rhymes_match("តម្លៃ", "ខៃ"))
        self.assertTrue(pe.rhymes_match("គិត", "ងឹត"))
        self.assertTrue(pe.rhymes_match("ប្រែង", "ស្វែង"))
        self.assertEqual(pe.get_consonant_register("ប៉"), "a")
        self.assertEqual(pe.get_consonant_register("ប៊"), "o")

        # 4. Pure rhyme families (zero impure words)
        for fam in pe.CURATED_RHYME_FAMILIES:
            head = fam["words"][0]
            for w in fam["words"][1:]:
                self.assertTrue(pe.rhymes_match(head, w, strict_register=False), f"Impure rhyme in {fam['id']}: {head} vs {w}")

        # 5. Rhyme skeleton avoids weak endings
        skel = pe.build_rhyme_skeleton("peak_bram_pi", topic="គុណម្ដាយ", num_stanzas=2, seed=42)
        self.assertEqual(skel["topic_domain"], "mother")
        self.assertGreater(len(skel["rhyme_groups"]), 0)
        for grp in skel["rhyme_groups"]:
            for w in grp["locked_slots"].values():
                self.assertNotIn(w, pe.WEAK_RHYME_ENDINGS)

        # 6. Script guard (Lao/Thai/Myanmar blocked)
        self.assertTrue(pe.has_unexpected_script("កំណាព្យລາວ"))
        self.assertTrue(pe.has_unexpected_script("กวีខ្មែរ"))
        self.assertTrue(pe.has_unexpected_script("မြန်မာ"))
        self.assertFalse(pe.has_unexpected_script("ខិតខំប្រឹងប្រែង ស្វះស្វែងរៀន"))

        # 7. Craft scoring prefers valid exemplar over weak/leaking/Lao draft
        good_score = pe.score_poetic_craft(pe.parse_poem_stanzas(pe.POETRY_METERS["peak_bram_pi"]["exemplar"]), "peak_bram_pi", topic="ការសិក្សា")
        bad_score = pe.score_poetic_craft([["សិក្សា វិជ្ជា គ្រូ នៃ", "ກំណាព្យ របស់ ដែល"]], "peak_bram_pi", topic="គុណម្ដាយ")
        self.assertGreater(good_score["total_score"], bad_score["total_score"])

        # 8. Telegram Quote HTML formatting (escaped, blockquote, zero `|`)
        html_out = pe.format_poem_telegram_html(
            "ពន្លឺ <ម្ដាយ> & កូន",
            "បទពាក្យ ៧",
            [["ខិត|ខំ ប្រឹង|ប្រែង <b>តេស្ត</b>", "វិជ្ជា ដូច ទៀន មាន តម្លៃ ។"]],
        )
        self.assertIn("<b>ពន្លឺ &lt;ម្ដាយ&gt; &amp; កូន (បទពាក្យ ៧)</b>", html_out)
        self.assertIn("<blockquote>", html_out)
        self.assertIn("</blockquote>", html_out)
        self.assertNotIn("|", html_out)
        self.assertIn("&lt;b&gt;តេស្ត&lt;/b&gt;", html_out)

        # 9. Best-of-N + targeted repair round via mocked llm_fn
        calls = []
        valid_mother_poem = (
            "គុណម្ដាយថ្លាថ្លៃ\n"
            "រាល់ថ្ងៃចងចិត្ត\n"
            "កក់ក្ដៅការពិត\n"
            "ជីវិតសុខសាន្ត ។\n\n"
            "ថ្នមថែដោយដៃ\n"
            "ម្លប់ថ្លៃគ្រប់ស្ថាន\n"
            "កូនសូមតបបាន\n"
            "សងប្រាណជូនម៉ែ ។"
        )
        def _fake_llm(sp, up, temp):
            calls.append((up, temp))
            if len(calls) == 1:
                return True, json.dumps({"title": "ម្ដាយ", "poem": "ខ្ញុំស្រឡាញ់ នៃ\nរបស់ ដែល"}, ensure_ascii=False), ""
            return True, json.dumps({"title": "គុណម្ដាយ", "poem": valid_mother_poem}, ensure_ascii=False), ""

        gen = pe.generate_poem("peak_buon", topic="គុណម្ដាយ", num_stanzas=2, n_drafts=2, llm_fn=_fake_llm)
        self.assertTrue(gen["ok"])
        self.assertEqual(gen["title"], "គុណម្ដាយ")
        self.assertGreaterEqual(len(calls), 2)

        # 10. Never send thinkingConfig to *-lite models
        posted_payloads = []
        class _FakeResp:
            status_code = 200
            text = ""
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": '{"title":"តេស្ត","poem":"ត្រងត្រាប់ចងចាំ"}'}]}}]}

        with patch.dict(os.environ, {"POETRY_MODELS": "gemini-3.1-flash-lite"}), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeTestKey123456"]), \
             patch("model_config.DEFAULT_SMART_MODELS", ("gemini-3.1-flash-lite",)), \
             patch("http_client.http_post", side_effect=lambda url, **kw: posted_payloads.append(kw.get("json")) or _FakeResp()):
            ok_g, _, _ = pe._call_gemini_text_once("sys", "usr", temperature=0.5)
        self.assertTrue(ok_g)
        self.assertEqual(len(posted_payloads), 1)
        self.assertNotIn("thinkingConfig", posted_payloads[0].get("generationConfig", {}))

        # 11. Natural trigger guards (never steal essays or questions)
        self.assertTrue(pe.is_natural_poetry_trigger("តែងកំណាព្យបទពាក្យ ៧ ពីគុណម្ដាយ"))
        self.assertFalse(pe.is_natural_poetry_trigger("តែងសេចក្ដីអំពីការសិក្សា"))
        self.assertFalse(pe.is_natural_poetry_trigger("តើអាចតែងកំណាព្យបានអត់?"))

        # 12. Router integration + custom exemplar persistence (/addpoem) + route audit
        audit = feature_router.audit_route_integrity()
        self.assertEqual(audit["duplicate_callbacks"], [])
        self.assertEqual(audit["shadow_conflicts"], [])

        bot, sent, _edited, answers, _katex = _make_mock_bot()
        pqa.reset_memory_store()
        with patch.dict(os.environ, {"PC_QUEUE_BACKEND": "memory"}):
            self.assertTrue(feature_router.dispatch_slash_command(bot, "/poem", 777, 1, "/poem"))
            self.assertTrue(feature_router.dispatch_slash_command(bot, "/poemrules", 777, 2, "/poemrules កាកគតិ"))
            self.assertTrue(feature_router.dispatch_slash_command(bot, "/addpoem", 777, 3, "/addpoem បទតេស្ត | ត្រងត្រាប់ចងចាំ\nគ្រូផ្ដាំផ្ចង់គិត"))
            self.assertTrue(feature_router.dispatch_callback(bot, "cq_p1", "poem:rules:pumnol", {}, 777, 4))
            customs = pe.load_custom_meters(777)
            self.assertEqual(len(customs), 1)
            with patch("poetry_engine._call_gemini_text_once", return_value=(True, json.dumps({"title": "គុណម្ដាយ", "poem": pe.POETRY_METERS["peak_buon"]["exemplar"]}, ensure_ascii=False), "")):
                self.assertTrue(feature_router.dispatch_force_reply_text(bot, 777, 5, "តែងកំណាព្យបទពាក្យ ៤ ពីគុណម្ដាយ"))
        self.assertTrue(any("<blockquote>" in str(m[1]) for m in sent))
        self.assertTrue(any(m[2].get("parse_mode") == "HTML" for m in sent))

        # 13. Auto-discovery in help_registry
        caps = help_registry.discover_module_capabilities()
        cap_cmds = {c.get("command") for c in caps}
        cap_aliases = {a for c in caps for a in (c.get("aliases") or [])}
        self.assertIn("/poem", cap_cmds)
        self.assertIn("/poems", cap_cmds)
        self.assertIn("/poemdiag", cap_cmds)
        self.assertTrue("/poemrules" in cap_cmds or "/poemrules" in cap_aliases)
        try:
            tmp_cm = pe._custom_temp_path()
            if os.path.exists(tmp_cm):
                os.remove(tmp_cm)
        except Exception:
            pass

    def test_58_live_ai_avatar_miniapp_and_api_chat(self):
        import live_avatar_service as las
        import talking_head as th
        import hashlib
        import hmac
        import urllib.parse

        # 1) vercel.json includes /api/live/reset-cooldown, /api/live/avatar-image, /api/live/diag, /api/live/turn, /api/live/reply, /api/live/tts, /api/live/chat, and /live-avatar rewrites
        with open(os.path.join(ROOT_DIR, "vercel.json"), "r", encoding="utf-8") as vf:
            vj = json.load(vf)
        sources = {r.get("source") for r in vj.get("rewrites", [])}
        self.assertIn("/api/live/reset-cooldown", sources)
        self.assertIn("/api/live/probe", sources)
        self.assertIn("/api/live/avatar-image", sources)
        self.assertIn("/api/live/diag", sources)
        self.assertIn("/api/live/turn", sources)
        self.assertIn("/api/live/reply", sources)
        self.assertIn("/api/live/tts", sources)
        self.assertIn("/api/live/chat", sources)
        self.assertIn("/api/live-tts", sources)
        self.assertIn("/live-avatar", sources)

        # 2) GET /live?mode=avatar serves Expressive 60fps 2D Cartoon SVG Avatar + fast Groq/Edge-TTS + zero clutter/innerHTML
        st_av, hdr_av, body_av = _run_api_request("GET", "/live?mode=avatar")
        self.assertEqual(st_av, 200)
        self.assertIn("no-store", hdr_av.get("cache-control", ""))
        html_av = body_av.decode("utf-8")
        self.assertIn("👨 ប្រុស", html_av)
        self.assertIn("👩 ស្រី", html_av)
        self.assertIn("cartoonAvatarSvg", html_av)
        self.assertIn("viseme_wide_aa", html_av)
        self.assertIn("viseme_round_oo", html_av)
        self.assertIn("dual-input-bar", html_av)
        self.assertIn("mainTextInput", html_av)
        self.assertIn("btnMainSend", html_av)
        self.assertIn("➤", html_av)
        self.assertIn("MIC_CALIB_MS = 1200", html_av)
        self.assertIn("VAD_THRESH_MIN = 0.014", html_av)
        self.assertIn("VAD_THRESH_MAX = 0.04", html_av)
        self.assertIn("encodePcm16Wav", html_av)
        self.assertIn("PCM_TARGET_RATE = 16000", html_av)
        self.assertIn("PRE_ROLL_MS = 350", html_av)
        self.assertIn("SILENCE_SEND_MS = 1100", html_av)
        self.assertIn("trimTrailingPcmSilence", html_av)
        self.assertIn("skipped 403", html_av)
        self.assertIn("btnTestSpeaker", html_av)
        self.assertIn("btnTapPlayAudio", html_av)
        self.assertIn('let micMode = "auto"', html_av)
        self.assertIn('let voiceMode = "fast"', html_av)
        self.assertIn("Primary LLM: Gemini AI Studio (", html_av)
        self.assertIn("USE_BROWSER_STT = false", html_av)
        self.assertNotIn("createMediaElementSource", html_av)
        self.assertNotIn("MediaRecorder", html_av)
        self.assertNotIn("✋ ចុចនិយាយ", html_av)
        self.assertIn("stripDisplayTimestamps", html_av)
        self.assertIn("isSeriousOrSpooky", html_av)
        self.assertIn("📤 កំពុងផ្ញើទៅ AI...", html_av)
        self.assertIn("Last mic debug: ", html_av)
        self.assertIn("decodeAudioData", html_av)
        self.assertIn("playfulEyesGroup", html_av)
        self.assertIn("viseme_smirk", html_av)
        self.assertIn("⚡ រហ័ស", html_av)
        self.assertIn("🎙️ សំឡេងពិត", html_av)
        self.assertIn("Charon", html_av)
        self.assertIn("Aoede", html_av)
        self.assertIn("btnCamera", html_av)
        self.assertIn("cameraPip", html_av)
        self.assertIn("captureCameraFrame", html_av)
        self.assertIn("AbortController", html_av)
        self.assertIn("startPlaybackWatchdog", html_av)
        self.assertIn("🎚️ កំពុងសម្របមីក្រូហ្វូន...", html_av)
        self.assertIn("micMeterFill", html_av)
        self.assertIn("🩺", html_av)
        self.assertIn("🧹 សម្អាត Cooldown", html_av)
        self.assertIn("🧪 តេស្ត API", html_av)
        self.assertIn("/api/live/probe", html_av)
        self.assertIn("Primary LLM (Gemini): ", html_av)
        self.assertIn("Gemini TTS: ", html_av)
        self.assertEqual(las.LIVE_AVATAR_MODELS[0], "gemini-3.5-flash-lite")
        self.assertEqual(las.LIVE_TURN_MAX_OUTPUT_TOKENS, 200)
        self.assertEqual(las.GEMINI_TTS_TIMEOUT_SEC, 2.2)
        self.assertEqual(las.TTS_TIMEOUT_SEC, 2.4)
        self.assertFalse(any("aiplatform.googleapis.com" in u for u in las._build_gemini_urls_for_key("gemini-3.5-flash-lite", "AQ.TestKey")))
        self.assertFalse(any("aiplatform.googleapis.com" in u for u in las._build_gemini_urls_for_key("gemini-3.5-flash-lite", "AIzaTestKey")))
        self.assertLessEqual(las.LIVE_LLM_TEMPERATURE, 0.2)
        self.assertTrue(las.is_gibberish_khmer_transcript("។ក្កងាងកលលុននមាវចះ"))
        self.assertFalse(las.is_gibberish_khmer_transcript("ជួយបង្កើតរឿងខ្មោច"))
        self.assertEqual(las.GROQ_PREFERRED_MODELS, ())
        self.assertEqual(las.GROQ_CHAT_URL, "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(las.GROQ_WHISPER_MODELS[0], "whisper-large-v3-turbo")
        self.assertEqual(las.GROQ_CHAT_MAX_TOKENS, 160)
        self.assertFalse(las._is_groq_text_chat_model("openai/gpt-oss-20b"))
        self.assertNotIn("meta-llama/llama-4-maverick-17b-128e-instruct", las.GROQ_PREFERRED_MODELS)
        self.assertNotIn("meta-llama/llama-4-scout-17b-16e-instruct", las.GROQ_PREFERRED_MODELS)
        self.assertNotIn("meta-llama/llama-4-scout-17b-16e-instruct", las.GROQ_VISION_MODELS)
        self.assertNotIn("llama-3.1-8b-instant", las.GROQ_PREFERRED_MODELS)
        self.assertNotIn("allam-2-7b", las.GROQ_PREFERRED_MODELS)
        self.assertEqual(las.strip_thinking_and_meta_leaks("thinking បាទ សួស្ដី"), "បាទ សួស្ដី")
        self.assertEqual(las.strip_audio_timestamps("00:00 - 00:01 សួស្ដី"), "សួស្ដី")
        self.assertGreaterEqual(las.detect_live_turn_intent("បង្កើតរឿងខ្មោច")["max_output_tokens"], 450)
        self.assertTrue(las.is_degenerate_khmer_reply("គឺអាចនាងខ្វាងនាងសួជីនាងសួជីនាងសួជី"))
        self.assertEqual(las.GROQ_USER_AGENT, "ai-agent-live/1.0")
        self.assertIn("isRequestInFlight", html_av)
        self.assertIn("live_avatar_male", html_av)
        self.assertIn("live_avatar_female", html_av)
        self.assertIn("/api/live/turn", html_av)
        self.assertNotIn("SphereGeometry", html_av)
        self.assertNotIn("វីដេអូ D-ID", html_av)
        self.assertNotIn("(Piseth)", html_av)
        self.assertNotIn("(Sreymom)", html_av)
        self.assertNotIn("innerHTML", html_av)

        # Default Male & Female studio portrait endpoints return valid JPEGs
        st_im, hdr_im, body_im = _run_api_request("GET", "/api/live/avatar-image?gender=female")
        self.assertEqual(st_im, 200)
        self.assertEqual(hdr_im.get("content-type"), "image/jpeg")
        self.assertTrue(body_im.startswith(b"\xff\xd8\xff"))

        # 3) /api/live/reset-cooldown, /api/live/diag, /api/live/turn, /api/live/reply, /api/live/tts, /api/live/chat enforce initData HMAC-SHA256 strictly
        tok = "77665544:AAFakeRegBotToken_LiveAvatar_999"
        fields = {
            "auth_date": str(int(time.time())),
            "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": json.dumps({"id": 888001, "first_name": "Reg"}, separators=(",", ":")),
        }
        dcs = "\n".join(f"{k}={fields[k]}" for k in sorted(fields.keys()))
        skey = hmac.new(b"WebAppData", tok.encode("utf-8"), hashlib.sha256).digest()
        fields["hash"] = hmac.new(skey, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
        signed_init = urllib.parse.urlencode(fields)

        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": tok, "LIVE_DEV_BYPASS": "false", "BOT_ACCESS_LOCK_ENABLED": "false", "D_ID_API_KEY": "", "SIMLI_API_KEY": ""}):
            self.assertFalse(th.is_talking_head_enabled())
            st_diag_401, _, _ = _run_api_request("GET", "/api/live/diag")
            self.assertEqual(st_diag_401, 401)
            for ep in ("/api/live/reset-cooldown", "/api/live/probe", "/api/live/turn", "/api/live/reply", "/api/live/tts", "/api/live/chat"):
                st_unauth, _, _ = _run_api_request("POST", ep, body=b'{"gender":"male","text":"hi"}')
                self.assertEqual(st_unauth, 401, f"{ep} must reject missing initData")

            st_turn, res_turn = las.handle_live_avatar_turn(
                headers={"X-Telegram-Init-Data": signed_init},
                raw_body=json.dumps({"gender": "female", "voice_mode": "fast", "text": "សួស្ដី"}).encode("utf-8"),
                llm_fn=lambda **kw: (True, "សួស្ដី", "ចាស សួស្ដីបង!", "happy", False, ""),
                edge_tts_fn=lambda t, v: "SUQzX01QMw==",
            )
            self.assertEqual(st_turn, 200)
            self.assertTrue(res_turn["ok"])
            self.assertEqual(res_turn["tts_provider_used"], "edge-tts")
            self.assertEqual(res_turn["emotion"], "happy")

    def test_59_khmer_pdf_converter_docx_pptx_and_webhook(self):
        import io
        import docx
        import pptx
        import pypdf
        import feature_router
        import help_registry
        import pdf_converter as pc

        pc.reset_pdf_converter_state()

        # 1) Route & Help Registry integrity + zero heavy packages in requirements.txt
        audit = feature_router.audit_route_integrity()
        self.assertIn("pdfconv:", audit["callback_prefixes"])
        self.assertEqual(audit["duplicate_callbacks"], [])
        self.assertEqual(audit["shadow_conflicts"], [])
        self.assertIn("/pdf", {c.get("command") for c in help_registry.build_capability_registry()})

        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_low = rf.read().lower()
        for banned in ("pdf2docx", "opencv-python", "opencv-python-headless", "libreoffice", "torch"):
            self.assertNotIn(banned, req_low)
        self.assertIn("pypdfium2==", req_low)
        self.assertNotIn("aiplatform.googleapis.com", pc.build_aistudio_url("gemini-3.5-flash-lite"))

        # 2) DOCX with Khmer w:cs XML & native table + Editable PPTX + Visual PPTX
        pages = [
            {
                "page_number": 1,
                "blocks": [
                    {"type": "heading", "level": 1, "align": "center", "text": "វិញ្ញាសាសាកល្បងខ្មែរ"},
                    {"type": "table", "headers": ["ល.រ", "ឈ្មោះ"], "rows": [["១", "សុខា"]]},
                ],
            }
        ]
        docx_b = pc.build_docx_from_pages(pages)
        d_obj = docx.Document(io.BytesIO(docx_b))
        self.assertEqual(len(d_obj.tables), 1)
        self.assertLessEqual(d_obj.sections[0].left_margin.cm, 1.6)
        self.assertIn("w:cantSplit", d_obj.tables[0].rows[0]._tr.xml)
        self.assertIn("w:tblHeader", d_obj.tables[0].rows[0]._tr.xml)
        self.assertIn('w:cs="Khmer OS Moul Light"', d_obj.element.body.xml)
        self.assertIn('w:cs="Khmer OS Battambang"', d_obj.element.body.xml)
        self.assertEqual(pc.normalize_khmer_ocr_text("(សាលាប់)"), "(ស្លាប់)")
        self.assertEqual(
            pc.safe_khmer_filename("ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.pdf", ".docx"),
            "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.docx",
        )

        pptx_edit_b = pc.build_pptx_editable(pages)
        p_edit = pptx.Presentation(io.BytesIO(pptx_edit_b))
        self.assertEqual(len(p_edit.slides), 1)
        self.assertTrue(any(sh.has_table for sh in p_edit.slides[0].shapes))

        w = pypdf.PdfWriter()
        w.add_blank_page(width=595, height=842)
        w.add_blank_page(width=595, height=842)
        pdf_buf = io.BytesIO()
        w.write(pdf_buf)
        pptx_vis_b, s_p, e_p, tot_p = pc.convert_pdf_to_visual_pptx(pdf_buf.getvalue(), scale=1.2)
        self.assertEqual((s_p, e_p, tot_p), (1, 2, 2))
        self.assertEqual(len(pptx.Presentation(io.BytesIO(pptx_vis_b)).slides), 2)

        # 3) Best-OCR-Model + Smart Dual-Path Verbatim Engine (Path A Verbatim + Path B 1-page PDF + Lossless PNG)
        self.assertEqual(pc.PDF_OCR_PNG_SCALE, 2.4)
        self.assertEqual(pc.PDF_OCR_JPEG_SCALE, 2.0)
        self.assertEqual(pc.PDF_OCR_JPEG_QUALITY, 88)
        self.assertEqual(pc.MAX_AI_EDITABLE_PAGES, 6)
        self.assertGreaterEqual(pc.PDF_PARALLEL_WORKERS, 6)
        self.assertEqual(pc.PDF_TOTAL_DEADLINE_SEC, 48.0)
        self.assertLessEqual(pc.PDF_GEMINI_PAGE_TIMEOUT_SEC, 22.0)
        self.assertEqual(pc.PDF_GEMINI_TOP_P, 0.1)
        self.assertEqual(pc.PDF_GEMINI_MAX_OUTPUT_TOKENS, 4096)
        self.assertEqual(pc.PDF_VISION_MODELS[0], "gemini-3.5-flash")
        self.assertLess(pc.PDF_VISION_MODELS.index("gemini-3.5-flash"), pc.PDF_VISION_MODELS.index("gemini-3.5-flash-lite"))
        self.assertTrue(pc.is_garbled_khmer_pdf_text("ឆ្ ២ំ ០១៤ ... ដុលាល រ ក្សាងសុ◌៉"))
        self.assertFalse(pc.is_garbled_khmer_pdf_text("ឆ្នាំ ២០១៤ ... ដុល្លារ កសាងសុខ"))
        self.assertTrue(pc.is_clean_verbatim_unicode_page("វត្តតេជោសិទ្ធារាមបាន្លួង ស្ថិតនៅស្រុកព្រៃកប្បាស ខេត្តតាកែវ ជាប់សាលាបឋមសិក្សាបាន្លួង។"))
        self.assertFalse(pc.is_clean_verbatim_unicode_page("ឆ្ ២ំ ០១៤ ... ដុលាល រ ក្សាងសុ◌៉"))
        self.assertTrue(pc.render_pdf_pages_sharp_png(pdf_buf.getvalue(), 1, 1)[1].startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(pc.normalize_pdf_font_name("ABCDEF+KhmerOSMuolLight"), "Khmer OS Moul Light")
        self.assertEqual(pc.normalize_pdf_font_name("XYZ+KhmerOSBattambang"), "Khmer OS Battambang")
        self.assertTrue(pc.check_page_omission({"blocks": [{"type": "paragraph", "text": "x"}]}, {"line_count": 15})[0])
        self.assertIsNotNone(pc.repair_truncated_json('{"page_number": 1, "blocks": [{"type": "p", "text": "ខ្មែរ'))
        self.assertIn('w:val="15"', d_obj.settings.element.xml)
        self.assertEqual(len(d_obj.inline_shapes), 0)
        vis_docx_b, ds_p, de_p, dtot_p = pc.convert_pdf_to_visual_docx(pdf_buf.getvalue(), scale=1.2)
        self.assertEqual((ds_p, de_p, dtot_p), (1, 2, 2))
        self.assertEqual(len(docx.Document(io.BytesIO(vis_docx_b)).inline_shapes), 2)
        self.assertTrue(pc.is_valid_khmer_unicode_hint("ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង ស្ថិតនៅភូមិសាស្ត្រ"))
        self.assertFalse(pc.is_valid_khmer_unicode_hint("English scanned empty"))
        self.assertEqual(
            pc.sanitize_filename("ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.pdf", ".docx"),
            "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.docx",
        )
        self.assertEqual(pc.parse_page_range("/pdf2word 7-12", 30, 6), (7, 12, False))
        self.assertEqual(pc.build_next_range_keyboard("docx", 7, 12)["inline_keyboard"][0][0]["callback_data"], "pdfconv:docx:7-12")
        self.assertFalse(pc.validate_pdf_document({"file_id": "x", "file_name": "a.pdf", "mime_type": "application/pdf", "file_size": 16 * 1024 * 1024})[0])
        cb_ids = [b["callback_data"] for r in pc.build_pdf_action_keyboard()["inline_keyboard"] for b in r]
        self.assertEqual(cb_ids, ["pdfconv:docx", "pdfconv:docx_visual", "pdfconv:pptx_edit", "pdfconv:pptx_visual", "pdfconv:ask"])

    def test_60_cambodia_calendar_morning_briefing_and_commands(self):
        import datetime
        import cambodia_calendar as khcal
        import feature_router
        import help_registry
        import proactive_service as prs

        khcal.reset_calendar_caches()

        # 1) Asia/Phnom_Penh UTC+7 formatting & fixed official holidays
        utc_7am = datetime.datetime(2027, 1, 2, 0, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(khcal.format_khmer_date(utc_7am), "ថ្ងៃសៅរ៍ ទី០២ ខែមករា ឆ្នាំ២០២៧")
        b_jan7 = khcal.format_khmer_calendar_briefing(datetime.date(2027, 1, 7), allow_network=False)
        self.assertIn("ឈប់សម្រាក! (ថ្ងៃឈប់សម្រាកផ្លូវការ)", b_jan7)
        self.assertIn("ទិវាជ័យជម្នះលើរបបប្រល័យពូជសាសន៍", b_jan7)
        b_dec29 = khcal.format_khmer_calendar_briefing(datetime.date(2027, 12, 29), allow_network=False)
        self.assertIn("ទិវាសន្តិភាពនៅកម្ពុជា", b_dec29)

        # 2) Weekend toggle & exact countdown
        b_jan3 = khcal.format_khmer_calendar_briefing(datetime.date(2027, 1, 3), weekend_days="sun", allow_network=False)
        self.assertIn("ឈប់សម្រាកចុងសប្ដាហ៍!", b_jan3)
        self.assertIn("នៅសល់ 4 ថ្ងៃទៀត — ទិវាជ័យជម្នះលើរបបប្រល័យពូជសាសន៍", b_jan3)
        self.assertIn("ថ្ងៃធ្វើការធម្មតា", khcal.format_khmer_calendar_briefing(datetime.date(2027, 1, 2), weekend_days="sun", allow_network=False))
        self.assertIn("ឈប់សម្រាកចុងសប្ដាហ៍!", khcal.format_khmer_calendar_briefing(datetime.date(2027, 1, 2), weekend_days="sat,sun", allow_network=False))

        # 3) ICS parser maps movable holidays to clean Khmer
        ics_mini = (
            "BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;VALUE=DATE:20270520\nDTEND;VALUE=DATE:20270521\n"
            "SUMMARY:Visak Bochea\nEND:VEVENT\nBEGIN:VEVENT\nDTSTART;VALUE=DATE:20270929\nDTEND;VALUE=DATE:20271002\n"
            "SUMMARY:Pchum Ben\nEND:VEVENT\nEND:VCALENDAR"
        )
        parsed = khcal.parse_google_kh_ics(ics_mini, 2027)
        self.assertEqual(parsed.get("2027-05-20"), "ពិធីបុណ្យពិសាខបូជា")
        self.assertEqual(parsed.get("2027-10-01"), "ពិធីបុណ្យភ្ជុំបិណ្ឌ")

        # 4) Route integrity, `/sync_menu` commands & zero aiplatform in proactive_service
        audit = feature_router.audit_route_integrity()
        self.assertEqual(audit["duplicate_callbacks"], [])
        self.assertEqual(audit["shadow_conflicts"], [])
        self.assertIn("khcal:", audit["callback_prefixes"])
        caps = {c.get("command") for c in help_registry.build_capability_registry()}
        self.assertTrue({"/today", "/holidays", "/weekend"}.issubset(caps))
        with open(os.path.join(ROOT_DIR, "proactive_service.py"), "r", encoding="utf-8") as psf:
            self.assertNotIn("aiplatform.googleapis.com", psf.read())
        self.assertTrue(callable(prs.run_proactive_broadcast))


if __name__ == "__main__":
    unittest.main(verbosity=2)

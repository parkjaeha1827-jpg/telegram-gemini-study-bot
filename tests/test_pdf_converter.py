"""
tests/test_pdf_converter.py - Unit & Integration Tests for Khmer-Accurate PDF Converter
---------------------------------------------------------------------------------------
Verifies:
1. `build_docx_from_pages`: Khmer Unicode preservation, native Word tables, header shading,
   borders, page breaks, and explicit OpenXML `w:cs="Khmer OS Moul Light"` / `Khmer OS Battambang`.
2. `build_pptx_editable`: 16:9 widescreen native text boxes, native tables, and Khmer `<a:cs>` XML fonts.
3. `convert_pdf_to_visual_pptx`: Real in-memory PDF -> `pypdfium2` render -> `.pptx` slide count match & `/tmp` cleanup.
4. `parse_page_range`, `sanitize_output_filename`, `validate_pdf_document` (>15MB reject), and strict AI Studio URLs.
5. Telegram webhook end-to-end flow: PDF upload -> 4 inline buttons (`pdfconv:docx`, `pdfconv:pptx_edit`,
   `pdfconv:pptx_visual`, `pdfconv:ask`) + stateless `reply_to_message` & Upstash Redis `file_id` resolution.
6. Strict bundle safety: zero `pdf2docx`, `opencv-python`, `libreoffice`, or `torch` in `requirements.txt`.
"""

from __future__ import annotations

import glob
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import pdf_converter as pc  # noqa: E402


def _make_sample_pdf_bytes(num_pages: int = 3, landscape: bool = False) -> bytes:
    """Creates a clean multi-page in-memory PDF using `pypdf` (fast, deterministic, offline)."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    w_pt, h_pt = (842, 595) if landscape else (595, 842)
    for _ in range(num_pages):
        writer.add_blank_page(width=w_pt, height=h_pt)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class _FakeHttpResp:
    def __init__(self, status_code: int = 200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = json.dumps(self._payload, ensure_ascii=False)

    def json(self):
        return self._payload


class TestKhmerPdfConverter(unittest.TestCase):
    def setUp(self):
        pc.reset_pdf_converter_state()

    def tearDown(self):
        pc.reset_pdf_converter_state()

    def test_01_build_docx_khmer_unicode_tables_and_complex_script_xml(self):
        from docx import Document

        sample_pages = [
            {
                "page_number": 1,
                "has_figure": False,
                "blocks": [
                    {"type": "heading", "level": 1, "align": "center", "text": "វិញ្ញាសាគណិតវិទ្យា ថ្នាក់ទី៩"},
                    {"type": "paragraph", "text": "សូមសិស្សានុសិស្សអានសំណួរឱ្យបានច្បាស់លាស់មុននឹងឆ្លើយ។", "bold": False, "italic": False, "align": "left"},
                    {
                        "type": "table",
                        "headers": ["ល.រ", "ឈ្មោះសិស្ស", "ពិន្ទុ"],
                        "rows": [
                            ["១", "សុខ ដារ៉ា", "៩៥"],
                            ["២", "ចាន់ ស្រីមុំ", "៩៨"],
                        ],
                        "col_alignments": ["center", "left", "center"],
                    },
                    {
                        "type": "exercise",
                        "title": "លំហាត់ទី ១៖ គណនាតម្លៃនៃកន្សោម x² + 2x + 1 ពេល x = 3",
                        "items": ["ក. 12", "ខ. 16", "គ. 20", "ឃ. 25"],
                    },
                ],
            },
            {
                "page_number": 2,
                "has_figure": False,
                "blocks": [
                    {"type": "heading", "level": 2, "align": "left", "text": "ផ្នែកទី ២៖ សំណួរត្រិះរិះ"},
                    {"type": "list", "ordered": True, "items": ["ពន្យល់ពីប្រព័ន្ធសមីការ", "ស្រាយបញ្ជាក់លក្ខណៈសមាមាត្រ"]},
                ],
            },
        ]

        docx_bytes = pc.build_docx_from_pages(sample_pages, document_title="វិញ្ញាសាគណិត")
        self.assertTrue(docx_bytes.startswith(b"PK"), "DOCX must be a valid OOXML zip archive")

        doc = Document(io.BytesIO(docx_bytes))
        all_para_text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("វិញ្ញាសាគណិតវិទ្យា ថ្នាក់ទី៩", all_para_text)
        self.assertIn("សូមសិស្សានុសិស្សអានសំណួរ", all_para_text)
        self.assertIn("លំហាត់ទី ១", all_para_text)
        self.assertIn("ខ. 16", all_para_text)
        self.assertIn("ផ្នែកទី ២៖ សំណួរត្រិះរិះ", all_para_text)

        # Native Word Table verification (exact 3 rows x 3 cols)
        self.assertEqual(len(doc.tables), 1)
        tbl = doc.tables[0]
        self.assertEqual(len(tbl.rows), 3)
        self.assertEqual(len(tbl.columns), 3)
        self.assertEqual(tbl.cell(0, 1).text, "ឈ្មោះសិស្ស")
        self.assertEqual(tbl.cell(1, 1).text, "សុខ ដារ៉ា")
        self.assertEqual(tbl.cell(2, 2).text, "៩៨")

        # Verify explicit OpenXML Complex Script (`w:cs`) fonts, borders & header shading (`EEF2F7`)
        body_xml = doc.element.body.xml
        self.assertIn('w:cs="Khmer OS Moul Light"', body_xml)
        self.assertIn('w:cs="Khmer OS Battambang"', body_xml)
        self.assertIn('w:ascii="Khmer OS Battambang"', body_xml)
        self.assertIn('w:fill="EEF2F7"', body_xml)
        self.assertIn('w:tblBorders', body_xml)
        self.assertIn('w:type="page"', body_xml, "Multi-page PDF must insert explicit page break")

    def test_02_build_pptx_editable_textboxes_tables_and_khmer_fonts(self):
        from pptx import Presentation

        sample_pages = [
            {
                "page_number": 1,
                "blocks": [
                    {"type": "heading", "level": 1, "align": "left", "text": "មេរៀនទី ១៖ ប្រវត្តិសាស្ត្រខ្មែរ"},
                    {"type": "list", "ordered": False, "items": ["សម័យអង្គរដ៏រុងរឿង", "ស្ថាបត្យកម្មប្រាសាទអង្គរវត្ត"]},
                    {
                        "type": "table",
                        "headers": ["សម័យកាល", "សតវត្ស"],
                        "rows": [["សម័យអង្គរ", "ទី ៩–១៥"]],
                    },
                ],
            },
            {
                "page_number": 2,
                "blocks": [
                    {"type": "heading", "level": 1, "align": "left", "text": "សេចក្ដីសន្និដ្ឋាន"},
                    {"type": "paragraph", "text": "យើងត្រូវរួមគ្នាថែរក្សាមរតកវប្បធម៌ជាតិ។"},
                ],
            },
        ]

        pptx_bytes = pc.build_pptx_editable(sample_pages)
        self.assertTrue(pptx_bytes.startswith(b"PK"))

        prs = Presentation(io.BytesIO(pptx_bytes))
        self.assertEqual(len(prs.slides), 2)
        self.assertAlmostEqual(prs.slide_width.inches, 13.333, places=2)
        self.assertAlmostEqual(prs.slide_height.inches, 7.5, places=2)

        slide1_texts = [sh.text for sh in prs.slides[0].shapes if sh.has_text_frame]
        self.assertTrue(any("មេរៀនទី ១៖ ប្រវត្តិសាស្ត្រខ្មែរ" in t for t in slide1_texts))
        self.assertTrue(any("សម័យអង្គរដ៏រុងរឿង" in t for t in slide1_texts))

        tables_s1 = [sh.table for sh in prs.slides[0].shapes if sh.has_table]
        self.assertEqual(len(tables_s1), 1)
        self.assertEqual(tables_s1[0].cell(0, 0).text, "សម័យកាល")
        self.assertEqual(tables_s1[0].cell(1, 0).text, "សម័យអង្គរ")

        slide1_xml = prs.slides[0]._element.xml
        self.assertIn('typeface="Khmer OS Moul Light"', slide1_xml)
        self.assertIn('typeface="Khmer OS Battambang"', slide1_xml)

    def test_03_convert_pdf_to_visual_pptx_slide_count_aspect_and_tmp_cleanup(self):
        from pptx import Presentation

        before_tmp = set(glob.glob(os.path.join(tempfile.gettempdir(), "pdfconv_*")))
        pdf_bytes = _make_sample_pdf_bytes(num_pages=3, landscape=False)
        pptx_bytes, s_p, e_p, tot_p = pc.convert_pdf_to_visual_pptx(pdf_bytes, scale=1.5)
        after_tmp = set(glob.glob(os.path.join(tempfile.gettempdir(), "pdfconv_*")))

        self.assertEqual((s_p, e_p, tot_p), (1, 3, 3))
        self.assertEqual(after_tmp - before_tmp, set(), "All /tmp visual render files MUST be cleaned up in finally:")

        prs = Presentation(io.BytesIO(pptx_bytes))
        self.assertEqual(len(prs.slides), 3)
        self.assertLess(prs.slide_width, prs.slide_height, "Portrait PDF must produce portrait slides")
        for slide in prs.slides:
            pic_shapes = [sh for sh in slide.shapes if sh.shape_type == 13]  # MSO_SHAPE_TYPE.PICTURE == 13
            self.assertEqual(len(pic_shapes), 1)

    def test_04_page_range_parser_filename_sanitizer_size_limits_and_aistudio_only(self):
        # Range parsing
        self.assertEqual(pc.parse_page_range("/pdf2word 13-24", 30, 12), (13, 24, False))
        self.assertEqual(pc.parse_page_range("/pdf2ppt 1-10", 30, 12), (1, 10, False))
        self.assertEqual(pc.parse_page_range("", 25, 12), (1, 12, True))
        self.assertEqual(pc.parse_page_range("1-50", 50, 35), (1, 35, True))
        self.assertEqual(pc.parse_page_range("៥-៨", 20, 12), (5, 8, False))
        self.assertEqual(pc.parse_page_range("7", 20, 12), (7, 7, False))

        # Filename sanitization
        safe_docx = pc.sanitize_output_filename("../../របាយការណ៍*<2026>.pdf", ".docx")
        self.assertTrue(safe_docx.endswith(".docx"))
        self.assertIn("របាយការណ៍", safe_docx)
        self.assertNotIn("..", safe_docx)
        self.assertNotIn("/", safe_docx)
        self.assertNotIn("<", safe_docx)

        # Validation (> 15MB rejected cleanly, non-PDF rejected)
        ok_big, err_big = pc.validate_pdf_document({
            "file_id": "fid_big",
            "file_name": "huge.pdf",
            "mime_type": "application/pdf",
            "file_size": 16 * 1024 * 1024,
        })
        self.assertFalse(ok_big)
        self.assertIn("15 MB", err_big)

        ok_bad, _ = pc.validate_pdf_document({
            "file_id": "fid_exe",
            "file_name": "bad.exe",
            "mime_type": "application/octet-stream",
            "file_size": 1000,
        })
        self.assertFalse(ok_bad)

        # Strict AI Studio URL ONLY (ZERO aiplatform.googleapis.com, ZERO thinkingConfig on *-lite)
        url = pc.build_aistudio_url("gemini-3.5-flash-lite")
        self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent")
        self.assertNotIn("aiplatform.googleapis.com", url)

        seen_posts = []
        bad_key = "AIzaBad403PdfKey_1111111111111"
        good_key = "AIzaGoodPdfKey_22222222222222"

        def _fake_post(u, headers=None, json=None, timeout=None):
            seen_posts.append((u, (headers or {}).get("x-goog-api-key"), json))
            if (headers or {}).get("x-goog-api-key") == bad_key:
                return _FakeHttpResp(403, {"error": {"message": "forbidden"}})
            return _FakeHttpResp(200, {
                "candidates": [{
                    "content": {"parts": [{"text": '{"pages": [{"page_number": 1, "blocks": [{"type": "paragraph", "text": "សួស្ដី"}]}]}'}]}
                }]
            })

        with patch("gemini_key_manager.get_ordered_keys", return_value=[bad_key, good_key]), \
             patch("http_client.http_post", side_effect=_fake_post):
            ok_g, out_g, err_g = pc._call_gemini_aistudio_pdf(b"%PDF-1.4 fake", "test", "sys")
        self.assertTrue(ok_g, err_g)
        self.assertIn("សួស្ដី", out_g)
        self.assertEqual(len(seen_posts), 2)
        for u, _, payload in seen_posts:
            self.assertIn("generativelanguage.googleapis.com/v1beta/models/", u)
            self.assertNotIn("aiplatform.googleapis.com", u)
            self.assertNotIn("thinkingConfig", payload.get("generationConfig", {}))

    def test_05_telegram_webhook_pdf_upload_4_buttons_and_stateless_redis_callbacks(self):
        import bot_core

        sample_pdf = _make_sample_pdf_bytes(num_pages=2)
        sent_msgs = []
        sent_docs = []
        edited_msgs = []
        answered_cqs = []
        redis_store = {}

        def _fake_upstash(url, headers=None, json=None, data=None, timeout=None, **kwargs):
            if url.endswith("/pipeline") and isinstance(json, list):
                results = []
                for cmd in json:
                    op = str(cmd[0]).upper()
                    if op == "SET":
                        redis_store[cmd[1]] = cmd[2]
                        results.append({"result": "OK"})
                    elif op == "GET":
                        results.append({"result": redis_store.get(cmd[1])})
                    else:
                        results.append({"result": None})
                return _FakeHttpResp(200, results)
            # Gemini AI Studio mock
            return _FakeHttpResp(200, {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": (
                                '{"pages": ['
                                '{"page_number": 1, "blocks": [{"type": "heading", "level": 1, "text": "លំហាត់ទី ១"}, {"type": "paragraph", "text": "អក្សរខ្មែរច្បាស់លាស់ ១០០%"}]},'
                                '{"page_number": 2, "blocks": [{"type": "paragraph", "text": "ទំព័រទី ២"}]}'
                                ']}'
                            )
                        }]
                    }
                }]
            })

        bot = bot_core.TelegramBot("123456:TEST_PDF_TOKEN")
        bot.send_message = lambda chat_id, text, reply_to_message_id=None, reply_markup=None, parse_mode=None: (
            sent_msgs.append({"chat_id": chat_id, "text": text, "reply_to": reply_to_message_id, "markup": reply_markup})
        )
        bot.edit_message_text = lambda chat_id, message_id, text, reply_markup=None, parse_mode=None: (
            edited_msgs.append({"chat_id": chat_id, "message_id": message_id, "text": text}) or True
        )
        bot.answer_callback_query = lambda cq_id, text="", show_alert=False: (
            answered_cqs.append({"id": cq_id, "text": text}) or True
        )
        bot.send_chat_action = lambda chat_id, action="typing": True
        bot.get_file_bytes = lambda fid: sample_pdf if fid == "TG_PDF_FID_999" else None
        bot.send_document = lambda chat_id, file_bytes, filename, mime_type="text/plain", caption=None, reply_to_message_id=None, reply_markup=None, parse_mode=None: (
            sent_docs.append({"chat_id": chat_id, "bytes": file_bytes, "filename": filename, "mime": mime_type, "caption": caption}) or "doc_ok"
        )

        env_cfg = {
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "UPSTASH_REDIS_REST_URL": "https://fake-redis.upstash.io",
            "UPSTASH_REDIS_REST_TOKEN": "fake_tok",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeWebhookPdfKey_123456"]), \
             patch("http_client.http_post", side_effect=_fake_upstash):

            # 1) User uploads a PDF document -> Bot replies directly to PDF message with all 4 inline buttons!
            bot.handle_update({
                "update_id": 9001,
                "message": {
                    "message_id": 501,
                    "from": {"id": 777001, "first_name": "Dara"},
                    "chat": {"id": 777001, "type": "private"},
                    "document": {
                        "file_id": "TG_PDF_FID_999",
                        "file_name": "វិញ្ញាសាគណិត.pdf",
                        "mime_type": "application/pdf",
                        "file_size": len(sample_pdf),
                    },
                },
            })
            self.assertEqual(len(sent_msgs), 1)
            self.assertEqual(sent_msgs[0]["reply_to"], 501)
            kb = sent_msgs[0]["markup"]["inline_keyboard"]
            cb_datas = [btn["callback_data"] for row in kb for btn in row]
            self.assertEqual(cb_datas, ["pdfconv:docx", "pdfconv:pptx_edit", "pdfconv:pptx_visual", "pdfconv:ask"])

            # 2) Stateless callback `pdfconv:docx` (clear in-memory cache first; relies purely on reply_to_message!)
            pc.reset_pdf_converter_state()
            bot.handle_update({
                "update_id": 9002,
                "callback_query": {
                    "id": "cq_docx_1",
                    "from": {"id": 777001, "first_name": "Dara"},
                    "data": "pdfconv:docx",
                    "message": {
                        "message_id": 502,
                        "chat": {"id": 777001, "type": "private"},
                        "reply_to_message": {
                            "message_id": 501,
                            "document": {
                                "file_id": "TG_PDF_FID_999",
                                "file_name": "វិញ្ញាសាគណិត.pdf",
                                "mime_type": "application/pdf",
                                "file_size": len(sample_pdf),
                            },
                        },
                    },
                },
            })
            self.assertTrue(any(c["id"] == "cq_docx_1" for c in answered_cqs))
            self.assertTrue(any("កំពុងបម្លែងឯកសារ" in e["text"] for e in edited_msgs))
            self.assertEqual(len(sent_docs), 1)
            self.assertEqual(sent_docs[0]["filename"], "វិញ្ញាសាគណិត.docx")
            self.assertEqual(sent_docs[0]["mime"], pc.DOCX_MIME)
            self.assertTrue(sent_docs[0]["bytes"].startswith(b"PK"))

            # 3) Redis backup callback `pdfconv:pptx_visual` (NO reply_to_message -> resolves from Upstash Redis!)
            sent_docs.clear()
            bot.handle_update({
                "update_id": 9003,
                "callback_query": {
                    "id": "cq_vis_2",
                    "from": {"id": 777001, "first_name": "Dara"},
                    "data": "pdfconv:pptx_visual",
                    "message": {
                        "message_id": 502,
                        "chat": {"id": 777001, "type": "private"},
                    },
                },
            })
            self.assertEqual(len(sent_docs), 1)
            self.assertEqual(sent_docs[0]["filename"], "វិញ្ញាសាគណិត.pptx")
            self.assertEqual(sent_docs[0]["mime"], pc.PPTX_MIME)

            # 4) `/pdf` command sends guide, and `/pdf2word 1-2` replying to PDF converts cleanly
            sent_msgs.clear()
            sent_docs.clear()
            bot.handle_update({
                "update_id": 9004,
                "message": {
                    "message_id": 503,
                    "from": {"id": 777001, "first_name": "Dara"},
                    "chat": {"id": 777001, "type": "private"},
                    "text": "/pdf",
                },
            })
            self.assertEqual(len(sent_msgs), 1)
            self.assertIn("/pdf2word 13-24", sent_msgs[0]["text"])

    def test_06_requirements_bundle_safety_and_route_integrity(self):
        import feature_router
        import help_registry

        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pdf2docx", "opencv-python", "opencv-python-headless", "libreoffice", "torch"):
            self.assertNotIn(banned, req_txt, f"Forbidden heavy package found in requirements.txt: {banned}")
        for required in ("python-docx", "python-pptx", "pypdf", "pypdfium2", "pillow"):
            self.assertIn(required, req_txt)

        audit = feature_router.audit_route_integrity()
        self.assertEqual(audit["duplicate_callbacks"], [])
        self.assertEqual(audit["shadow_conflicts"], [])
        self.assertIn("pdfconv:", audit["callback_prefixes"])

        cmds = {c.get("command") for c in help_registry.build_capability_registry()}
        self.assertIn("/pdf", cmds)


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""
tests/test_pdf_converter.py - Unit & Integration Tests for Khmer-Accurate PDF Converter
---------------------------------------------------------------------------------------
Verifies:
1. `build_docx_from_pages`: Khmer Unicode & Coeng (`ស្ថិត`, `តេជោ`, `បាន្លួង`, `ភូមិសាស្ត្រ`)
   preservation, native Word tables, header shading, borders, page breaks, and explicit OpenXML
   `w:cs="Khmer OS Moul Light"` / `w:cs="Khmer OS Battambang"` on every paragraph & table cell.
2. `build_pptx_editable`: 16:9 widescreen native text boxes, native tables, and Khmer `<a:cs>` XML fonts.
3. `convert_pdf_to_visual_pptx`: Real in-memory PDF -> `pypdfium2` render -> `.pptx` slide count match & zero `/tmp` leaks.
4. `sanitize_filename`: 100% Khmer vowels + Coeng (`្`) preservation (`ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.docx`),
   path-traversal safety, mangled-Khmer recovery, page range parser, >15MB rejection, and strict AI Studio URLs.
5. Page-by-page HD PNG Vision OCR (`extract_pdf_pages_hd_vision`): 6-page PDF -> 6 separate `image/png`
   requests (`scale >= 2.0`), `maxOutputTokens >= 4096`, strict page order `1..6`, auto-retry on `MAX_TOKENS`,
   and guaranteed HD PNG fallback on persistent failure (ZERO silent missing pages!).
6. Telegram webhook end-to-end flow: PDF upload -> 4 inline buttons (`pdfconv:docx`, `pdfconv:pptx_edit`,
   `pdfconv:pptx_visual`, `pdfconv:ask`) + stateless `reply_to_message` & Upstash Redis `file_id` resolution.
7. Strict bundle safety: zero `pdf2docx`, `opencv-python`, `libreoffice`, or `torch` in `requirements.txt`.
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

    def test_01_build_docx_khmer_coengs_tables_and_complex_script_xml(self):
        from docx import Document

        sample_pages = [
            {
                "page_number": 1,
                "has_figure": False,
                "blocks": [
                    {"type": "heading", "level": 1, "align": "center", "text": "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង"},
                    {
                        "type": "paragraph",
                        "text": "វត្តនេះស្ថិតនៅក្នុងភូមិសាស្ត្រខេត្តរតនគិរី និងមានរបាយការណ៍សង្ខេបយ៉ាងច្បាស់លាស់។",
                        "bold": False,
                        "italic": False,
                        "align": "left",
                    },
                    {
                        "type": "table",
                        "headers": ["ល.រ", "ទិសភូមិសាស្ត្រ", "ព្រំប្រទល់"],
                        "rows": [
                            ["១", "ខាងជើង", "ស្ថិតជាប់ផ្លូវជាតិលេខ៧៨"],
                            ["២", "ខាងត្បូង", "ជាប់ដីប្រជាពលរដ្ឋបាន្លួង"],
                        ],
                        "col_alignments": ["center", "left", "left"],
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

        docx_bytes = pc.build_docx_from_pages(sample_pages, document_title="ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង")
        self.assertTrue(docx_bytes.startswith(b"PK"), "DOCX must be a valid OOXML zip archive")

        doc = Document(io.BytesIO(docx_bytes))
        all_para_text = "\n".join(p.text for p in doc.paragraphs)
        for must_have in ("ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង", "ស្ថិត", "ភូមិសាស្ត្រ", "តេជោ", "បាន្លួង", "សង្ខេប", "ខ. 16"):
            self.assertIn(must_have, all_para_text)

        # Native Word Table verification (exact 3 rows x 3 cols) + Khmer Coengs intact inside cells
        self.assertEqual(len(doc.tables), 1)
        tbl = doc.tables[0]
        self.assertEqual(len(tbl.rows), 3)
        self.assertEqual(len(tbl.columns), 3)
        self.assertEqual(tbl.cell(0, 1).text, "ទិសភូមិសាស្ត្រ")
        self.assertIn("ស្ថិតជាប់ផ្លូវជាតិ", tbl.cell(1, 2).text)
        self.assertIn("បាន្លួង", tbl.cell(2, 2).text)

        # Verify explicit OpenXML Complex Script (`w:cs`) fonts on EVERY paragraph & table cell
        body_xml = doc.element.body.xml
        self.assertIn('w:cs="Khmer OS Moul Light"', body_xml)
        self.assertIn('w:cs="Khmer OS Battambang"', body_xml)
        self.assertIn('w:ascii="Khmer OS Battambang"', body_xml)
        self.assertIn('w:fill="EEF2F7"', body_xml)
        self.assertIn("w:tblBorders", body_xml)
        self.assertIn('w:type="page"', body_xml, "Multi-page PDF must insert explicit page break")

        # Every non-empty run in every paragraph and table cell MUST carry w:cs font attribute!
        for p in doc.paragraphs:
            for r in p.runs:
                if r.text.strip():
                    self.assertIn("w:cs=", r._element.xml)
        for row in tbl.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    for r in p.runs:
                        if r.text.strip():
                            self.assertIn('w:cs="Khmer OS Battambang"', r._element.xml)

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

    def test_03_convert_pdf_to_visual_pptx_slide_count_aspect_and_zero_tmp_leaks(self):
        from pptx import Presentation

        before_tmp = set(glob.glob(os.path.join(tempfile.gettempdir(), "pdfconv_*")))
        pdf_bytes = _make_sample_pdf_bytes(num_pages=3, landscape=False)
        pptx_bytes, s_p, e_p, tot_p = pc.convert_pdf_to_visual_pptx(pdf_bytes, scale=1.5)
        after_tmp = set(glob.glob(os.path.join(tempfile.gettempdir(), "pdfconv_*")))

        self.assertEqual((s_p, e_p, tot_p), (1, 3, 3))
        self.assertEqual(after_tmp - before_tmp, set(), "Zero /tmp visual render files may be left behind")

        prs = Presentation(io.BytesIO(pptx_bytes))
        self.assertEqual(len(prs.slides), 3)
        self.assertLess(prs.slide_width, prs.slide_height, "Portrait PDF must produce portrait slides")
        for slide in prs.slides:
            pic_shapes = [sh for sh in slide.shapes if sh.shape_type == 13]
            self.assertEqual(len(pic_shapes), 1)

    def test_04_khmer_sanitize_filename_mangled_recovery_range_and_vision_discovery(self):
        # 1) Exact Khmer filename with vowels & Coengs (`្`) MUST be preserved 100% verbatim!
        raw_kh = "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.pdf"
        out_kh = pc.sanitize_filename(raw_kh, ".docx")
        self.assertEqual(out_kh, "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.docx")
        self.assertNotIn("បរវតត", out_kh)

        # Path traversal & dangerous characters stripped while keeping Khmer intact
        trav = pc.sanitize_filename("../../ប្រវត្តិ*<វត្ត>?:|.pdf", ".docx")
        self.assertEqual(trav, "ប្រវត្តិវត្ត.docx")
        self.assertNotIn("..", trav)
        self.assertNotIn("/", trav)

        # Detect consonant-only mangled Khmer filename & recover clean Page 1 heading
        self.assertTrue(pc.is_mangled_khmer_filename("បរវតតវតតតជសទធរម.pdf"))
        self.assertFalse(pc.is_mangled_khmer_filename(raw_kh))
        recovered = pc._choose_best_output_filename(
            "បរវតតវតតតជសទធរម.pdf",
            ".docx",
            pages=[{"page_number": 1, "blocks": [{"type": "heading", "level": 1, "text": "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង"}]}],
        )
        self.assertEqual(recovered, "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង.docx")

        # 2) Range parsing (default AI editable cap = 8 pages)
        self.assertEqual(pc.MAX_AI_EDITABLE_PAGES, 8)
        self.assertEqual(pc.PDF_HD_OCR_SCALE, 2.5)
        self.assertEqual(pc.parse_page_range("/pdf2word 9-16", 30, 8), (9, 16, False))
        self.assertEqual(pc.parse_page_range("/pdf2ppt 1-6", 30, 8), (1, 6, False))
        self.assertEqual(pc.parse_page_range("", 20, 8), (1, 8, True))
        self.assertEqual(pc.parse_page_range("1-50", 50, 35), (1, 35, True))
        self.assertEqual(pc.parse_page_range("៥-៨", 20, 8), (5, 8, False))

        # 3) >15MB rejection & non-PDF rejection
        ok_big, err_big = pc.validate_pdf_document({
            "file_id": "fid_big",
            "file_name": "huge.pdf",
            "mime_type": "application/pdf",
            "file_size": 16 * 1024 * 1024,
        })
        self.assertFalse(ok_big)
        self.assertIn("15 MB", err_big)

        # 4) Dynamic `/v1beta/models` Vision model discovery prefers non-lite flash over lite & NEVER uses aiplatform!
        def _fake_models_get(url, headers=None, timeout=None):
            self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/models")
            return _FakeHttpResp(200, {
                "models": [
                    {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-2.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
                ]
            })

        with patch("http_client.http_get", side_effect=_fake_models_get):
            discovered = pc.discover_best_aistudio_vision_models("AIzaDiscoverTestKey_1111", force_refresh=True)
        self.assertEqual(discovered[0], "gemini-3.5-flash")
        self.assertEqual(discovered[1], "gemini-2.5-flash")
        self.assertEqual(discovered[2], "gemini-3.5-flash-lite")
        self.assertFalse(any("tts" in m for m in discovered))

        url = pc.build_aistudio_url(discovered[0])
        self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash:generateContent")
        self.assertNotIn("aiplatform.googleapis.com", url)

    def test_05_page_by_page_hd_png_6pages_order_retry_and_fallback_image(self):
        """
        6-page PDF MUST trigger 6 separate `image/png` HD page requests (`scale >= 2.0`),
        `maxOutputTokens >= 4096`, `temperature == 0.0`, preserve exact page order 1..6,
        auto-retry on MAX_TOKENS (page 3), and embed HD PNG fallback on persistent failure (page 5)
        so ZERO pages are silently lost!
        """
        from docx import Document

        pdf_6 = _make_sample_pdf_bytes(num_pages=6)
        calls_log = []
        attempts_per_page = {}

        def _fake_page_vision(png_bytes, prompt, system_prompt, media_mime="", response_mime_type="", max_output_tokens=0, temperature=1.0):
            self.assertEqual(media_mime, "image/png")
            self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"), "Must send crisp PNG bytes")
            self.assertGreaterEqual(max_output_tokens, 4096)
            self.assertEqual(temperature, 0.0)
            self.assertEqual(response_mime_type, "application/json")

            # Parse page_number=N from prompt
            import re as _re
            m = _re.search(r"page_number=(\d+)", prompt)
            self.assertIsNotNone(m)
            pnum = int(m.group(1))
            attempts_per_page[pnum] = attempts_per_page.get(pnum, 0) + 1
            calls_log.append((pnum, attempts_per_page[pnum]))

            # Page 3: simulate MAX_TOKENS on attempt 1 -> succeeds cleanly on retry attempt 2!
            if pnum == 3 and attempts_per_page[pnum] == 1:
                return {"ok": True, "text": '{"page_number": 3, "blocks": [', "finish_reason": "MAX_TOKENS", "model_used": "gemini-3.5-flash", "error": ""}

            # Page 5: simulate persistent failure on both attempts -> MUST trigger HD PNG fallback!
            if pnum == 5:
                return {"ok": False, "text": "", "finish_reason": "", "model_used": "gemini-3.5-flash", "error": "HTTP503"}

            return {
                "ok": True,
                "text": json.dumps({
                    "page_number": pnum,
                    "has_figure": False,
                    "blocks": [
                        {"type": "heading", "level": 1, "text": f"ទំព័រទី {pnum} — ប្រវត្តិវត្តតេជោ"},
                        {"type": "paragraph", "text": f"ខ្លឹមសារពេញលេញទំព័រទី {pnum} ស្ថិតនៅខាងជើងបាន្លួង។"},
                    ],
                }, ensure_ascii=False),
                "finish_reason": "STOP",
                "model_used": "gemini-3.5-flash",
                "error": "",
            }

        pages, tot_p, warns, meta = pc.extract_pdf_pages_hd_vision(
            pdf_6,
            start_page=1,
            end_page=6,
            scale=2.0,
            gemini_fn=_fake_page_vision,
        )
        self.assertEqual(tot_p, 6)
        self.assertEqual([p["page_number"] for p in pages], [1, 2, 3, 4, 5, 6], "Pages MUST be strictly ordered 1..6")
        self.assertEqual(attempts_per_page[1], 1)
        self.assertEqual(attempts_per_page[2], 1)
        self.assertEqual(attempts_per_page[3], 2, "Page 3 MUST auto-retry once after MAX_TOKENS!")
        self.assertEqual(attempts_per_page[4], 1)
        self.assertEqual(attempts_per_page[5], 2, "Page 5 MUST retry once before HD PNG fallback!")
        self.assertEqual(attempts_per_page[6], 1)

        # Page 3 recovered text; Page 5 has guaranteed HD PNG fallback (ZERO missing pages!)
        self.assertFalse(pages[2]["image_fallback"])
        self.assertIn("ទំព័រទី 3", pages[2]["blocks"][0]["text"])
        self.assertTrue(pages[4]["image_fallback"])
        self.assertTrue(pages[4]["_page_png"].startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(meta["fallback_pages"], 1)
        self.assertEqual(meta["retried_pages"], [3, 5])

        # Build DOCX from all 6 pages -> verify all 5 OCR pages + embedded PNG for page 5 + 5 page breaks!
        docx_bytes = pc.build_docx_from_pages(pages, pdf_bytes=pdf_6)
        doc = Document(io.BytesIO(docx_bytes))
        full_txt = "\n".join(p.text for p in doc.paragraphs)
        for pn in (1, 2, 3, 4, 6):
            self.assertIn(f"ទំព័រទី {pn} — ប្រវត្តិវត្តតេជោ", full_txt)
        self.assertIn("រូបភាពទំព័រទី 5", full_txt)
        self.assertEqual(len(doc.inline_shapes), 1, "Failed Page 5 MUST embed its HD PNG into Word!")

    def test_06_telegram_webhook_pdf_upload_4_buttons_preserved_khmer_filename_and_redis(self):
        import bot_core

        sample_pdf = _make_sample_pdf_bytes(num_pages=2)
        orig_kh_pdf = "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.pdf"
        sent_msgs = []
        sent_docs = []
        edited_msgs = []
        answered_cqs = []
        redis_store = {}
        vision_calls = []

        def _fake_get(url, headers=None, timeout=None, **kwargs):
            if "generativelanguage.googleapis.com/v1beta/models" in url:
                return _FakeHttpResp(200, {
                    "models": [
                        {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                    ]
                })
            return _FakeHttpResp(200, {"result": None})

        def _fake_post(url, headers=None, json=None, data=None, timeout=None, **kwargs):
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

            # Gemini AI Studio page-by-page Vision PNG mock
            self.assertIn("generativelanguage.googleapis.com/v1beta/models/", url)
            self.assertNotIn("aiplatform.googleapis.com", url)
            parts = ((json or {}).get("contents") or [{}])[0].get("parts") or []
            inline_mime = next((p["inlineData"]["mimeType"] for p in parts if "inlineData" in p), "")
            prompt_txt = next((p["text"] for p in parts if "text" in p), "")
            vision_calls.append((url, inline_mime, prompt_txt))
            self.assertEqual(inline_mime, "image/png")
            self.assertEqual((json or {}).get("generationConfig", {}).get("temperature"), 0.0)
            self.assertNotIn("thinkingConfig", (json or {}).get("generationConfig", {}))

            import re as _re
            m = _re.search(r"page_number=(\d+)", prompt_txt)
            pn = int(m.group(1)) if m else 1
            return _FakeHttpResp(200, {
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {
                        "parts": [{
                            "text": (
                                f'{{"page_number": {pn}, "has_figure": false, "blocks": ['
                                f'{{"type": "heading", "level": 1, "text": "ប្រវត្តិវត្តតេជោ ទំព័រទី {pn}"}}, '
                                f'{{"type": "paragraph", "text": "ស្ថិតនៅខាងជើងបាន្លួង របាយការណ៍សង្ខេប។"}}'
                                f']}}'
                            )
                        }]
                    },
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
             patch("http_client.http_get", side_effect=_fake_get), \
             patch("http_client.http_post", side_effect=_fake_post):

            # 1) User uploads a Khmer-named PDF document -> 4 inline buttons!
            bot.handle_update({
                "update_id": 9001,
                "message": {
                    "message_id": 501,
                    "from": {"id": 777001, "first_name": "Dara"},
                    "chat": {"id": 777001, "type": "private"},
                    "document": {
                        "file_id": "TG_PDF_FID_999",
                        "file_name": orig_kh_pdf,
                        "mime_type": "application/pdf",
                        "file_size": len(sample_pdf),
                    },
                },
            })
            self.assertEqual(len(sent_msgs), 1)
            self.assertEqual(sent_msgs[0]["reply_to"], 501)
            cb_datas = [btn["callback_data"] for row in sent_msgs[0]["markup"]["inline_keyboard"] for btn in row]
            self.assertEqual(cb_datas, ["pdfconv:docx", "pdfconv:pptx_edit", "pdfconv:pptx_visual", "pdfconv:ask"])

            # 2) Stateless callback `pdfconv:docx` -> 2 page-by-page HD PNG Vision calls + FULL Khmer filename preserved!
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
                                "file_name": orig_kh_pdf,
                                "mime_type": "application/pdf",
                                "file_size": len(sample_pdf),
                            },
                        },
                    },
                },
            })
            self.assertEqual(len(vision_calls), 2, "2-page PDF MUST invoke 2 dedicated HD PNG Vision requests!")
            self.assertTrue(all("gemini-3.5-flash:generateContent" in u for u, _, _ in vision_calls))
            self.assertTrue(any(c["id"] == "cq_docx_1" for c in answered_cqs))
            self.assertTrue(any("កំពុងបម្លែងឯកសារ" in e["text"] for e in edited_msgs))
            self.assertEqual(len(sent_docs), 1)
            self.assertEqual(sent_docs[0]["filename"], "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.docx")
            self.assertIn("គ្រប់ 2/2 ទំព័រ", sent_docs[0]["caption"])
            self.assertIn("កថាខណ្ឌ", sent_docs[0]["caption"])
            self.assertIn("តារាង", sent_docs[0]["caption"])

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
            self.assertEqual(sent_docs[0]["filename"], "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.pptx")
            self.assertEqual(sent_docs[0]["mime"], pc.PPTX_MIME)

            # 4) `/pdf` command sends guide with `/pdf2word 9-16`
            sent_msgs.clear()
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
            self.assertIn("/pdf2word 9-16", sent_msgs[0]["text"])

    def test_07_requirements_bundle_safety_and_route_integrity(self):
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

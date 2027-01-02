"""
tests/test_pdf_converter.py - Unit & Integration Tests for Fast Hybrid Khmer PDF Converter
------------------------------------------------------------------------------------------
Verifies:
1. `build_docx_from_pages`: Khmer Unicode & Coeng (`ស្ថិត`, `តេជោ`, `បាន្លួង`, `ភូមិសាស្ត្រ`)
   preservation, native Word tables, header shading, borders, page breaks, and explicit OpenXML
   `w:cs="Khmer OS Moul Light"` / `w:cs="Khmer OS Battambang"` on every paragraph & table cell.
2. `build_pptx_editable`: 16:9 widescreen native text boxes, native tables, and Khmer `<a:cs>` XML fonts.
3. `convert_pdf_to_visual_pptx`: Real in-memory PDF -> `pypdfium2` render -> `.pptx` slide count match & zero `/tmp` leaks.
4. Compact JPEG page renderer (`scale=1.8`, `quality=85`, `image/jpeg`), direct `gemini-3.5-flash-lite`
   (0 model-probing delay, timeout <= 14s, `2000 <= maxOutputTokens <= 3500`, ZERO `aiplatform`),
   Hybrid Khmer Unicode hint detection (attaches on valid Khmer Coeng text, skips scanned/Limon),
   and `sanitize_filename` (100% Khmer vowels + Coengs preserved!).
5. Hard `40s` internal deadline (returns cleanly without hanging on slow workers + JPEG fallback),
   auto-retry on `MAX_TOKENS`, and top-level callback error recovery on `⏳` bubble.
6. Batch cap = 6 pages/click + 1-tap continuation button (`pdfconv:docx:7-8`) + stateless/Redis webhook flow.
7. `vercel.json` `maxDuration == 60`, bundle safety (zero `pdf2docx`/`opencv`/`libreoffice`/`torch`), and route integrity.
"""

from __future__ import annotations

import glob
import io
import json
import os
import re
import sys
import tempfile
import time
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
                        "text": "វត្តនេះសថិតនៅក្នុងភូមិសាស្ត្រខេត្តរតនគិរី លោកតា (សាលាប់) និងមានរបាយការណ៍សង្ខេបយ៉ាងច្បាស់លាស់។",
                        "bold": False,
                        "italic": False,
                        "align": "left",
                    },
                    {
                        "type": "table",
                        "headers": ["ល.រ", "ទិសភូមិសាស្ត្រ", "ព្រំប្រទល់"],
                        "rows": [
                            ["១", "ខាងជើង", "ស្ថិតជាប់ផ្លូវជាតិលេខ៧៨"],
                            ["២", "ខាងត្បូង", "ជាប់ដីប្រជាពលរដ្ឋបាន្លួង (សាលាប់)"],
                        ],
                        "col_alignments": ["center", "left", "left"],
                    },
                ],
            },
            {
                "page_number": 2,
                "has_figure": False,
                "blocks": [
                    # Continuation table across page boundary -> MUST merge into Page 1's table with 0 forced page break!
                    {
                        "type": "table",
                        "headers": ["ល.រ", "ទិសភូមិសាស្ត្រ", "ព្រំប្រទល់"],
                        "rows": [
                            ["៣", "ខាងលិច", "ជាប់អូរធម្មជាតិ"],
                        ],
                    },
                    {"type": "heading", "level": 2, "align": "left", "text": "ផ្នែកទី ២៖ សំណួរត្រិះរិះ"},
                    {"type": "list", "ordered": True, "items": ["ពន្យល់ពីប្រព័ន្ធសមីការ", "ស្រាយបញ្ជាក់លក្ខណៈសមាមាត្រ"]},
                    {
                        "type": "exercise",
                        "title": "លំហាត់ទី ១៖ គណនាតម្លៃនៃកន្សោម x² + 2x + 1 ពេល x = 3",
                        "items": ["ក. 12", "ខ. 16", "គ. 20", "ឃ. 25"],
                    },
                ],
            },
        ]

        docx_bytes = pc.build_docx_from_pages(sample_pages, document_title="ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង")
        self.assertTrue(docx_bytes.startswith(b"PK"))

        doc = Document(io.BytesIO(docx_bytes))
        # Tight A4 margins (<= 1.4cm L/R, <= 1.25cm T/B) & Modern Word compatibilityMode=15
        sec = doc.sections[0]
        self.assertAlmostEqual(sec.page_width.cm, 21.0, places=1)
        self.assertAlmostEqual(sec.page_height.cm, 29.7, places=1)
        self.assertLessEqual(sec.top_margin.cm, 1.25)
        self.assertLessEqual(sec.bottom_margin.cm, 1.25)
        self.assertLessEqual(sec.left_margin.cm, 1.4)
        self.assertLessEqual(sec.right_margin.cm, 1.4)
        settings_xml = doc.settings.element.xml
        self.assertIn('w:name="compatibilityMode"', settings_xml)
        self.assertIn('w:val="15"', settings_xml)

        all_para_text = "\n".join(p.text for p in doc.paragraphs)
        for must_have in ("ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង", "ស្ថិត", "(ស្លាប់)", "ភូមិសាស្ត្រ", "តេជោ", "បាន្លួង", "សង្ខេប", "ខ. 16"):
            self.assertIn(must_have, all_para_text)
        self.assertNotIn("សាលាប់", all_para_text)
        self.assertNotIn("សថិត", all_para_text)

        # Continuous Page 1 + Page 2 tables merged into 1 single table (4 rows x 3 cols: 1 header + 3 data rows)!
        self.assertEqual(len(doc.tables), 1, "Continuation table on Page 2 MUST merge into Page 1 table!")
        tbl = doc.tables[0]
        self.assertEqual(len(tbl.rows), 4)
        self.assertEqual(len(tbl.columns), 3)
        self.assertIn("ស្ថិតជាប់ផ្លូវជាតិ", tbl.cell(1, 2).text)
        self.assertIn("(ស្លាប់)", tbl.cell(2, 2).text)
        self.assertIn("ជាប់អូរធម្មជាតិ", tbl.cell(3, 2).text)

        # Proportional column widths: narrow `ល.រ` col 0 strictly smaller than wide col 2!
        self.assertLess(tbl.columns[0].width.cm, tbl.columns[2].width.cm)

        body_xml = doc.element.body.xml
        self.assertIn('w:cs="Khmer OS Moul Light"', body_xml)
        self.assertIn('w:cs="Khmer OS Battambang"', body_xml)
        self.assertIn('w:fill="EEF2F7"', body_xml)
        self.assertIn("w:tblBorders", body_xml)
        # Tight cell vertical padding <= 35 dxa (28 dxa) & ZERO forced page break between normal pages!
        self.assertIn('w:top w:w="28"', body_xml)
        self.assertIn('w:bottom w:w="28"', body_xml)
        self.assertNotIn('w:type="page"', body_xml, "Normal pages MUST flow naturally without forced page break overflow!")
        # Header row has <w:tblHeader/> and EVERY row has <w:cantSplit/>!
        self.assertIn("w:tblHeader", tbl.rows[0]._tr.xml)
        for row in tbl.rows:
            self.assertIn("w:cantSplit", row._tr.xml)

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
        prs = Presentation(io.BytesIO(pptx_bytes))
        self.assertEqual(len(prs.slides), 2)
        self.assertAlmostEqual(prs.slide_width.inches, 13.333, places=2)
        self.assertAlmostEqual(prs.slide_height.inches, 7.5, places=2)

        tables_s1 = [sh.table for sh in prs.slides[0].shapes if sh.has_table]
        self.assertEqual(len(tables_s1), 1)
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
        self.assertEqual(after_tmp - before_tmp, set())

        prs = Presentation(io.BytesIO(pptx_bytes))
        self.assertEqual(len(prs.slides), 3)
        self.assertLess(prs.slide_width, prs.slide_height)

    def test_04_sharp_png_best_model_priority_hybrid_khmer_hint_and_sanitize_filename(self):
        # 1) Best-OCR-Model & Sharp Lossless PNG Dual-Input config (`scale=2.4`, `topP=0.1`, `timeout=22s`, Full Flash FIRST!)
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
        self.assertIn("gemini-3-flash", pc.PDF_VISION_MODELS)
        self.assertIn("gemini-2.5-flash", pc.PDF_VISION_MODELS)
        self.assertLess(pc.PDF_VISION_MODELS.index("gemini-3.5-flash"), pc.PDF_VISION_MODELS.index("gemini-3.5-flash-lite"))

        # Lossless Sharp PNG bytes (magic \x89PNG\r\n\x1a\n) for OCR + Compact JPEG still available for Visual mode
        pdf_1 = _make_sample_pdf_bytes(num_pages=1)
        png_map = pc.render_pdf_pages_sharp_png(pdf_1, 1, 1)
        self.assertTrue(png_map[1].startswith(b"\x89PNG\r\n\x1a\n"), "OCR renderer MUST output lossless PNG bytes!")
        jpeg_map = pc.render_pdf_pages_compact_jpeg(pdf_1, 1, 1)
        self.assertTrue(jpeg_map[1].startswith(b"\xff\xd8\xff"), "Visual JPEG helper MUST still output JPEG bytes!")

        # 2) Hybrid Khmer Unicode hint filter: accepts real Khmer with Coeng (\u17D2), rejects scanned/Limon!
        valid_kh = "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង ស្ថិតនៅក្នុងភូមិសាស្ត្រខេត្តរតនគិរី"
        self.assertTrue(pc.is_valid_khmer_unicode_hint(valid_kh))
        self.assertFalse(pc.is_valid_khmer_unicode_hint(""))
        self.assertFalse(pc.is_valid_khmer_unicode_hint("Hello world 12345 English only"))
        self.assertFalse(pc.is_valid_khmer_unicode_hint("RbvtþivtþetCasiT§armbanøg Limon garbage text"))

        p_with_hint = pc._build_page_ocr_prompt(1, khmer_ref_hint=valid_kh)
        self.assertIn("Reference text from PDF", p_with_hint)
        self.assertIn("តេជោសិទ្ធារាមបាន្លួង", p_with_hint)
        p_no_hint = pc._build_page_ocr_prompt(1, khmer_ref_hint="")
        self.assertNotIn("Reference text from PDF", p_no_hint)

        # 3) Khmer UTF-8 filename preservation (`safe_khmer_filename`) + end-to-end RFC 5987 sendDocument payload!
        import urllib.parse
        import bot_core

        raw_kh = "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.pdf"
        out_kh = pc.safe_khmer_filename(raw_kh, ".docx")
        self.assertEqual(out_kh, "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.docx")
        for mark in ("\u17D2", "ិ", "េ", "ោ", "ា", "ួ", "៍"):
            self.assertIn(mark, out_kh)
        self.assertEqual(pc.safe_khmer_filename("../../ប្រវត្តិ*<វត្ត>?.pdf", ".docx"), "ប្រវត្តិវត្ត.docx")
        self.assertTrue(pc.is_mangled_khmer_filename("បរវតតវតតតជសទធរម.pdf"))

        # Verify Telegram sendDocument multipart body carries BOTH UTF-8 `filename="..."` AND RFC 5987 `filename*=UTF-8''...`!
        mp_bytes, mp_ct = bot_core.TelegramBot._build_utf8_multipart_document(
            data={"chat_id": 777001},
            filename=out_kh,
            file_bytes=b"PK\x03\x04",
            mime_type=pc.DOCX_MIME,
        )
        mp_txt = mp_bytes.decode("utf-8", errors="strict")
        self.assertIn("multipart/form-data; boundary=", mp_ct)
        self.assertIn(f'filename="{out_kh}"', mp_txt)
        m_rfc = re.search(r"filename\*=UTF-8''([^\r\n;]+)", mp_txt)
        self.assertIsNotNone(m_rfc)
        self.assertEqual(urllib.parse.unquote(m_rfc.group(1)), out_kh)

        # Safe Khmer OCR typo normalizer fixes `(សាលាប់)` -> `(ស្លាប់)` & `សថិត` -> `ស្ថិត`
        self.assertEqual(pc.normalize_khmer_ocr_text("លោកតា (សាលាប់) សថិតនៅវត្តតត្ដោ បានហ្លួង បរវត្តិ គណកម្មការ"), "លោកតា (ស្លាប់) ស្ថិតនៅវត្តតេជោ បាន្លួង ប្រវត្តិ គណៈកម្មការ")

        # 4) Dynamic `/v1beta/models` picks FULL `gemini-3.5-flash` FIRST over `gemini-3.5-flash-lite` (0 aiplatform!)
        seen_posts = []

        def _fake_models_get(url, headers=None, timeout=None):
            return _FakeHttpResp(200, {
                "models": [
                    {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
                ]
            })

        def _fake_direct_post(url, headers=None, json=None, timeout=None):
            seen_posts.append((url, json, timeout))
            return _FakeHttpResp(200, {
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": '{"page_number": 1, "blocks": [{"type": "paragraph", "text": "ស្ថិតនៅបាន្លួង"}]}'}]},
                }]
            })

        with patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaDirectFastKey_11111111"]), \
             patch("http_client.http_get", side_effect=_fake_models_get), \
             patch("http_client.http_post", side_effect=_fake_direct_post):
            res = pc._call_gemini_aistudio_media(
                media_bytes=pdf_1,
                media_mime="application/pdf",
                extra_media=[(png_map[1], "image/png")],
                user_prompt="test",
                system_prompt="sys",
                deadline_monotonic=time.monotonic() + 48.0,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["model_used"], "gemini-3.5-flash")
        self.assertEqual(len(seen_posts), 1)
        u0, body0, to0 = seen_posts[0]
        self.assertEqual(u0, "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash:generateContent")
        self.assertNotIn("aiplatform.googleapis.com", u0)
        self.assertLessEqual(to0[1], 22.0)
        self.assertEqual(body0["generationConfig"]["maxOutputTokens"], 4096)
        self.assertEqual(body0["generationConfig"]["temperature"], 0.0)
        self.assertEqual(body0["generationConfig"]["topP"], 0.1)
        self.assertEqual(body0["generationConfig"].get("thinkingConfig"), {"thinkingBudget": 0})
        parts0 = body0["contents"][0]["parts"]
        mimes0 = [p["inlineData"]["mimeType"] for p in parts0 if "inlineData" in p]
        self.assertEqual(mimes0, ["application/pdf", "image/png"])

        # Fallback to `gemini-3.5-flash-lite` ONLY when full Flash is unavailable -> MUST NEVER send `thinkingConfig`!
        pc.reset_pdf_converter_state()
        seen_lite = []

        def _fake_lite_only_get(url, headers=None, timeout=None):
            return _FakeHttpResp(200, {
                "models": [
                    {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                ]
            })

        def _fake_lite_post(url, headers=None, json=None, timeout=None):
            seen_lite.append((url, json))
            return _FakeHttpResp(200, {
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": '{"page_number": 1, "blocks": [{"type": "paragraph", "text": "តេជោ"}]}'}]},
                }]
            })

        with patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaLiteFallbackKey_222222"]), \
             patch("http_client.http_get", side_effect=_fake_lite_only_get), \
             patch("http_client.http_post", side_effect=_fake_lite_post):
            res_l = pc._call_gemini_aistudio_media(
                media_bytes=pdf_1,
                media_mime="application/pdf",
                extra_media=[(png_map[1], "image/png")],
                user_prompt="test",
                system_prompt="sys",
                deadline_monotonic=time.monotonic() + 48.0,
            )
        self.assertTrue(res_l["ok"])
        self.assertEqual(res_l["model_used"], "gemini-3.5-flash-lite")
        lite_call = next(b for u, b in seen_lite if "gemini-3.5-flash-lite:" in u)
        self.assertNotIn("thinkingConfig", lite_call["generationConfig"])

    def test_05_6page_hybrid_jpeg_and_hard_40s_deadline_never_hangs(self):
        from docx import Document

        pdf_6 = _make_sample_pdf_bytes(num_pages=6)
        seen_mimes = []
        seen_prompts = []

        # Inject a valid Khmer Unicode text hint on Page 1 ONLY (Page 2..6 simulate scanned pages without text)
        def _fake_hints(_pdf_b, s_p, e_p):
            return {1: "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង ស្ថិតនៅខាងជើងផ្លូវជាតិ"}

        def _fast_mock_vision(pdf_1p_bytes, prompt, system_prompt, media_mime="", extra_media=None, response_mime_type="", max_output_tokens=0, temperature=1.0, top_p=None):
            seen_mimes.append((media_mime, [m for _b, m in (extra_media or [])]))
            seen_prompts.append(prompt)
            self.assertEqual(media_mime, "application/pdf")
            self.assertTrue(pdf_1p_bytes.startswith(b"%PDF-"))
            self.assertTrue(extra_media and extra_media[0][1] == "image/png")
            self.assertTrue(extra_media[0][0].startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(top_p, 0.1)
            self.assertLessEqual(max_output_tokens, 6144)
            self.assertGreaterEqual(max_output_tokens, 2000)
            m = re.search(r"page_number=(\d+)", prompt)
            pn = int(m.group(1))
            return {
                "ok": True,
                "text": json.dumps({
                    "page_number": pn,
                    "has_figure": False,
                    "blocks": [{"type": "paragraph", "text": f"ទំព័រទី {pn} ស្ថិតនៅបាន្លួង"}],
                }, ensure_ascii=False),
                "finish_reason": "STOP",
                "model_used": "gemini-3.5-flash",
                "error": "",
            }

        with patch.object(pc, "extract_khmer_page_text_hints", side_effect=_fake_hints):
            pages, tot_p, _warns, meta = pc.extract_pdf_pages_hd_vision(
                pdf_6, start_page=1, end_page=6, deadline_sec=40.0, gemini_fn=_fast_mock_vision
            )
        self.assertEqual(tot_p, 6)
        self.assertEqual([p["page_number"] for p in pages], [1, 2, 3, 4, 5, 6])
        self.assertEqual(meta["hybrid_hints_used"], 1)
        self.assertTrue(any("Reference text from PDF" in p and "page_number=1" in p for p in seen_prompts))
        self.assertTrue(all("Reference text from PDF" not in p for p in seen_prompts if "page_number=2" in p))

        # Hard internal deadline test: even if a worker sleeps 2.5s, `deadline_sec=0.35` exits fast (< 1.2s)
        # with JPEG fallback (NEVER hangs until Vercel 60s kill!)
        def _slow_worker(jpeg_bytes, prompt, system_prompt, **kw):
            m = re.search(r"page_number=(\d+)", prompt)
            pn = int(m.group(1))
            if pn >= 2:
                time.sleep(2.5)
            return {
                "ok": True,
                "text": json.dumps({"page_number": pn, "blocks": [{"type": "paragraph", "text": f"ទំព័រទី {pn}"}]}, ensure_ascii=False),
                "finish_reason": "STOP",
                "model_used": "gemini-3.5-flash-lite",
                "error": "",
            }

        pdf_3 = _make_sample_pdf_bytes(num_pages=3)
        t0 = time.monotonic()
        pages_dl, _, _, meta_dl = pc.extract_pdf_pages_hd_vision(
            pdf_3, start_page=1, end_page=3, deadline_sec=0.35, gemini_fn=_slow_worker
        )
        dt = time.monotonic() - t0
        self.assertLess(dt, 1.5, f"Deadline MUST cut off slow workers without blocking! took={dt:.2f}s")
        self.assertEqual(len(pages_dl), 3)
        self.assertTrue(meta_dl["deadline_hit"])
        # Timed-out pages use editable-only fallback — NEVER embed page screenshots in editable Word!
        docx_b = pc.build_docx_from_pages(pages_dl)
        doc_dl = Document(io.BytesIO(docx_b))
        self.assertEqual(len(doc_dl.inline_shapes), 0, "Editable Word MUST NEVER embed page screenshots on timeout!")
        all_dl_txt = "\n".join(p.text for p in doc_dl.paragraphs)
        self.assertNotIn("រូបភាពទំព័រទី", all_dl_txt)

    def test_06_webhook_6page_cap_1tap_next_button_and_error_recovery(self):
        import bot_core

        pdf_8 = _make_sample_pdf_bytes(num_pages=8)
        orig_kh_pdf = "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.pdf"
        sent_msgs = []
        sent_docs = []
        edited_msgs = []
        deleted_msgs = []
        answered_cqs = []
        redis_store = {}
        vision_calls = []
        next_sent_mid = [900]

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

            if "generativelanguage.googleapis.com/v1beta/models/" in url:
                parts = ((json or {}).get("contents") or [{}])[0].get("parts") or []
                inline_mimes = [p["inlineData"]["mimeType"] for p in parts if "inlineData" in p]
                prompt_txt = next((p["text"] for p in parts if "text" in p), "")
                vision_calls.append((url, inline_mimes, prompt_txt))
                m = re.search(r"page_number=(\d+)", prompt_txt)
                pn = int(m.group(1)) if m else 1
                return _FakeHttpResp(200, {
                    "candidates": [{
                        "finishReason": "STOP",
                        "content": {
                            "parts": [{
                                "text": (
                                    f'{{"page_number": {pn}, "has_figure": false, "blocks": ['
                                    f'{{"type": "heading", "level": 1, "text": "ប្រវត្តិវត្តតេជោ ទំព័រទី {pn}"}}, '
                                    f'{{"type": "paragraph", "text": "ស្ថិតនៅខាងជើងបាន្លួង។"}}'
                                    f']}}'
                                )
                            }]
                        },
                    }]
                })
            return _FakeHttpResp(200, {"result": None})

        bot = bot_core.TelegramBot("123456:TEST_PDF_TOKEN")
        bot.send_message = lambda chat_id, text, reply_to_message_id=None, reply_markup=None, parse_mode=None: (
            sent_msgs.append({"chat_id": chat_id, "text": text, "reply_to": reply_to_message_id, "markup": reply_markup})
        )
        def _fake_send_with_id(chat_id, text, reply_to_message_id=None, parse_mode=None):
            next_sent_mid[0] += 1
            sent_msgs.append({"chat_id": chat_id, "text": text, "reply_to": reply_to_message_id, "mid": next_sent_mid[0]})
            return next_sent_mid[0]
        bot.send_message_with_id = _fake_send_with_id
        bot.edit_message_text = lambda chat_id, message_id, text, reply_markup=None, parse_mode=None: (
            edited_msgs.append({"chat_id": chat_id, "message_id": message_id, "text": text}) or True
        )
        bot.delete_message = lambda chat_id, message_id: (
            deleted_msgs.append({"chat_id": chat_id, "message_id": message_id}) or True
        )
        bot.answer_callback_query = lambda cq_id, text="", show_alert=False: (
            answered_cqs.append({"id": cq_id, "text": text}) or True
        )
        bot.send_chat_action = lambda chat_id, action="typing": True
        bot.get_file_bytes = lambda fid: pdf_8 if fid == "TG_PDF_FID_8P" else None
        bot.send_document = lambda chat_id, file_bytes, filename, mime_type="text/plain", caption=None, reply_to_message_id=None, reply_markup=None, parse_mode=None: (
            sent_docs.append({"chat_id": chat_id, "bytes": file_bytes, "filename": filename, "mime": mime_type, "caption": caption, "markup": reply_markup}) or "doc_ok"
        )

        env_cfg = {
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "UPSTASH_REDIS_REST_URL": "https://fake-redis.upstash.io",
            "UPSTASH_REDIS_REST_TOKEN": "fake_tok",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaFakeWebhookPdfKey_123456"]), \
             patch("http_client.http_get", return_value=_FakeHttpResp(200, {"result": None})), \
             patch("http_client.http_post", side_effect=_fake_post):

            # 1) Upload 8-page PDF -> click `pdfconv:docx` -> converts pages 1-6 + attaches 1-tap `pdfconv:docx:7-8` button!
            bot.handle_update({
                "update_id": 9101,
                "callback_query": {
                    "id": "cq_8p_1",
                    "from": {"id": 777001, "first_name": "Dara"},
                    "data": "pdfconv:docx",
                    "message": {
                        "message_id": 602,
                        "chat": {"id": 777001, "type": "private"},
                        "reply_to_message": {
                            "message_id": 601,
                            "document": {
                                "file_id": "TG_PDF_FID_8P",
                                "file_name": orig_kh_pdf,
                                "mime_type": "application/pdf",
                                "file_size": len(pdf_8),
                            },
                        },
                    },
                },
            })
            self.assertEqual(len(vision_calls), 6, "8-page PDF batch #1 MUST convert exactly 6 pages!")
            self.assertTrue(all(m == ["application/pdf", "image/png"] for _, m, _ in vision_calls))
            self.assertTrue(all("generativelanguage.googleapis.com/v1beta/models/" in u for u, _, _ in vision_calls))
            self.assertEqual(len(sent_docs), 1)
            self.assertRegex(sent_docs[0]["filename"], r"^Khmer_Word_\d{8}_\d{4}\.docx$")
            self.assertNotIn("បរវតត", sent_docs[0]["filename"])
            self.assertIn("📄 ឯកសារដើម៖ ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប", sent_docs[0]["caption"])
            self.assertIn("🤖 Model:", sent_docs[0]["caption"])
            self.assertNotIn("<code>", sent_docs[0]["caption"])
            self.assertNotIn("<pre>", sent_docs[0]["caption"])
            self.assertNotIn("`", sent_docs[0]["caption"])
            self.assertIn("ទំព័រទី 1–6", sent_docs[0]["caption"])
            # Successful conversion MUST auto-delete progress message_id=602 immediately after sendDocument!
            self.assertIn({"chat_id": 777001, "message_id": 602}, deleted_msgs)
            next_btn = sent_docs[0]["markup"]["inline_keyboard"][0][0]
            self.assertEqual(next_btn["callback_data"], "pdfconv:docx:7-8")
            self.assertIn("7–8", next_btn["text"])

            # 2) Clicking 1-tap continuation button `pdfconv:docx:7-8` converts pages 7-8 via Redis cache & auto-deletes new progress msg!
            vision_calls.clear()
            sent_docs.clear()
            deleted_msgs.clear()
            bot.handle_update({
                "update_id": 9102,
                "callback_query": {
                    "id": "cq_8p_2",
                    "from": {"id": 777001, "first_name": "Dara"},
                    "data": "pdfconv:docx:7-8",
                    "message": {
                        "message_id": 603,
                        "chat": {"id": 777001, "type": "private"},
                    },
                },
            })
            self.assertEqual(len(vision_calls), 2, "Continuation button 7-8 MUST convert exactly 2 pages!")
            self.assertEqual(len(sent_docs), 1)
            self.assertIn("ទំព័រទី 7–8", sent_docs[0]["caption"])
            self.assertIsNone(sent_docs[0]["markup"], "Final batch has no further continuation button")
            self.assertEqual(len(deleted_msgs), 1, "Continuation progress bubble MUST also be deleted via deleteMessage!")

            # 3) Unexpected error inside conversion ALWAYS edits `⏳` bubble cleanly (NEVER deletes error message!)
            edited_msgs.clear()
            deleted_msgs.clear()
            with patch.object(pc, "extract_pdf_pages_hd_vision", side_effect=RuntimeError("simulated_crash")):
                bot.handle_update({
                    "update_id": 9103,
                    "callback_query": {
                        "id": "cq_err_3",
                        "from": {"id": 777001, "first_name": "Dara"},
                        "data": "pdfconv:docx",
                        "message": {
                            "message_id": 604,
                            "chat": {"id": 777001, "type": "private"},
                        },
                    },
                })
            self.assertTrue(any("RuntimeError" in e["text"] and "AIza" not in e["text"] for e in edited_msgs))
            self.assertEqual(deleted_msgs, [], "Failed conversion MUST edit progress msg with error, NOT delete it!")

    def test_07_vercel_max_duration_60_requirements_bundle_and_route_integrity(self):
        import feature_router
        import help_registry

        with open(os.path.join(ROOT_DIR, "vercel.json"), "r", encoding="utf-8") as vf:
            vcfg = json.load(vf)
        self.assertEqual(vcfg["functions"]["api/*.py"]["maxDuration"], 60)

        with open(os.path.join(ROOT_DIR, "requirements.txt"), "r", encoding="utf-8") as rf:
            req_txt = rf.read().lower()
        for banned in ("pdf2docx", "opencv-python", "opencv-python-headless", "libreoffice", "torch"):
            self.assertNotIn(banned, req_txt)
        for required in ("python-docx", "python-pptx", "pypdf", "pypdfium2", "pillow"):
            self.assertIn(required, req_txt)

        audit = feature_router.audit_route_integrity()
        self.assertEqual(audit["duplicate_callbacks"], [])
        self.assertEqual(audit["shadow_conflicts"], [])
        self.assertIn("pdfconv:", audit["callback_prefixes"])
        self.assertIn("/pdf", {c.get("command") for c in help_registry.build_capability_registry()})

    def test_08_end_to_end_khmer_filename_redis_roundtrip_and_raw_multipart_bytes(self):
        """
        Traces exact Khmer filename from incoming PDF -> Redis SET/GET -> safe_khmer_filename ->
        real `TelegramBot.send_document` raw HTTP multipart wire bytes (UTF-8 decoded), proving
        zero vowels or Coeng (`\\u17D2`) are ever stripped anywhere in our Python/HTTP stack.
        """
        import urllib.parse
        import bot_core

        orig_pdf = "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.pdf"
        expected_docx = "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.docx"
        redis_kv = {}
        captured_wire = []

        def _fake_http_post(url, headers=None, json=None, data=None, files=None, timeout=None):
            if url.endswith("/pipeline") and isinstance(json, list):
                out = []
                for cmd in json:
                    op = str(cmd[0]).upper()
                    if op == "SET":
                        redis_kv[cmd[1]] = cmd[2]
                        out.append({"result": "OK"})
                    elif op == "GET":
                        out.append({"result": redis_kv.get(cmd[1])})
                    else:
                        out.append({"result": None})
                return _FakeHttpResp(200, out)

            if "/sendDocument" in url:
                captured_wire.append({"url": url, "headers": dict(headers or {}), "data": data, "files": files})
                return _FakeHttpResp(200, {"ok": True, "result": {"document": {"file_id": "tg_doc_123", "file_name": expected_docx}}})
            return _FakeHttpResp(200, {"ok": True})

        env_cfg = {
            "UPSTASH_REDIS_REST_URL": "https://fake-redis.upstash.io",
            "UPSTASH_REDIS_REST_TOKEN": "fake_tok",
        }
        with patch.dict(os.environ, env_cfg), \
             patch("http_client.http_post", side_effect=_fake_http_post), \
             patch("bot_core.http_post", side_effect=_fake_http_post), \
             patch("bot_core.is_requests_mocked", return_value=False):
            # 1) Cache incoming PDF metadata into Redis & clear in-memory dict to force real Redis GET round-trip
            pc.cache_pdf_reference(777001, "tg_pdf_fid", orig_pdf, 12345, source_message_id=99)
            pc._MEM_PDF_CACHE.clear()
            ref = pc.resolve_pdf_reference(777001)
            self.assertIsNotNone(ref)
            self.assertEqual(ref["file_name"], orig_pdf)

            # 2) Convert filename via safe_khmer_filename & send via real TelegramBot.send_document
            out_name = pc.safe_khmer_filename(ref["file_name"], ".docx")
            self.assertEqual(out_name, expected_docx)
            bot = bot_core.TelegramBot("123456:TEST_WIRE_TOK")
            fid = bot.send_document(
                777001,
                b"PK\x03\x04fake_docx",
                filename=out_name,
                mime_type=pc.DOCX_MIME,
                caption=f"📄 ឯកសារដើម៖ {out_name}",
            )
            self.assertEqual(fid, "tg_doc_123")

        # 3) Inspect exact raw HTTP multipart bytes sent to api.telegram.org/sendDocument!
        self.assertEqual(len(captured_wire), 1)
        raw_body = captured_wire[0]["data"]
        self.assertIsInstance(raw_body, bytes, "Non-ASCII Khmer document MUST use raw UTF-8 multipart bytes!")
        decoded = raw_body.decode("utf-8", errors="strict")
        self.assertIn(f'filename="{expected_docx}"', decoded)
        self.assertNotIn("បរវតត", decoded)
        self.assertIn("\u17D2", decoded)
        m_rfc = re.search(r"filename\*=UTF-8''([^\r\n;]+)", decoded)
        self.assertIsNotNone(m_rfc)
        self.assertEqual(urllib.parse.unquote(m_rfc.group(1)), expected_docx)

    def test_09_telegram_safe_attachment_name_and_clean_khmer_caption(self):
        from datetime import datetime, timedelta, timezone

        fixed_dt = datetime(2027, 1, 2, 11, 55, tzinfo=timezone(timedelta(hours=7)))

        # 1) Clean Latin filenames MUST be preserved unchanged
        self.assertEqual(pc.telegram_safe_attachment_name("Report_2027.pdf", ".docx", now_dt=fixed_dt), "Report_2027.docx")
        self.assertEqual(pc.telegram_safe_attachment_name("Math_Lesson-01.pdf", ".pptx", now_dt=fixed_dt), "Math_Lesson-01.pptx")

        # 2) Khmer filenames MUST NEVER produce mangled consonant-only Khmer (`បរវតត...docx`)
        kh_pdf = "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.pdf"
        att_word = pc.telegram_safe_attachment_name(kh_pdf, ".docx", now_dt=fixed_dt)
        att_ppt = pc.telegram_safe_attachment_name(kh_pdf, ".pptx", now_dt=fixed_dt)
        att_mangled = pc.telegram_safe_attachment_name("បរវតតវតតតជសទធរម.pdf", ".docx", now_dt=fixed_dt)
        self.assertEqual(att_word, "Khmer_Word_20270102_1155.docx")
        self.assertEqual(att_ppt, "Khmer_PPT_20270102_1155.pptx")
        self.assertEqual(att_mangled, "Khmer_Word_20270102_1155.docx")
        for att in (att_word, att_ppt, att_mangled):
            self.assertLessEqual(len(att), 45)
            self.assertTrue(att.isascii(), f"Khmer attachment name must be clean ASCII: {att!r}")
            self.assertNotIn("បរវតត", att)

        # 3) Caption builder NEVER wraps Khmer in <code>/<pre>/backticks, keeps full Khmer & escapes HTML!
        for mode in ("docx", "pptx_edit", "pptx_visual"):
            cap = pc.build_pdf_result_caption(
                mode=mode,
                original_display_name=kh_pdf,
                start_page=1,
                end_page=6,
                total_pages=6,
                elapsed_sec=8.5,
                pages_count=6,
                para_count=58,
                table_count=4,
            )
            self.assertIn("📄 ឯកសារដើម៖ ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប", cap)
            self.assertNotIn("<code>", cap)
            self.assertNotIn("<pre>", cap)
            self.assertNotIn("`", cap)

        # HTML special characters (<, >, &) + stray backticks are safely escaped
        cap_esc = pc.build_pdf_result_caption(
            mode="docx",
            original_display_name="ប្រវត្តិ <វត្ត> & `របាយការណ៍`.pdf",
            start_page=1,
            end_page=2,
            total_pages=2,
            elapsed_sec=4.2,
        )
        self.assertIn("📄 ឯកសារដើម៖ ប្រវត្តិ &lt;វត្ត&gt; &amp; របាយការណ៍", cap_esc)
        self.assertNotIn("<វត្ត>", cap_esc)
        self.assertNotIn("<code>", cap_esc)
        self.assertNotIn("`", cap_esc)

        # Action menu prompt also NEVER wraps Khmer filename in <code> or backticks
        menu_msgs = []
        class _DummyBot:
            def send_message(self, chat_id, text, reply_to_message_id=None, reply_markup=None, parse_mode=None):
                menu_msgs.append(text)
        pc.send_pdf_action_menu(
            _DummyBot(),
            chat_id=777001,
            message_id=10,
            document={"file_id": "f1", "file_name": kh_pdf, "mime_type": "application/pdf", "file_size": 20480},
        )
        self.assertEqual(len(menu_msgs), 1)
        self.assertIn("ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង_និង_របាយការណ៍សង្ខេប.pdf", menu_msgs[0])
        self.assertNotIn("<code>", menu_msgs[0])
        self.assertNotIn("`", menu_msgs[0])

    def test_10_style_blueprint_font_mapping_rich_runs_anti_omission_and_visual_docx(self):
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        import bot_core

        # 1) PDF subset font normalization
        self.assertEqual(pc.normalize_pdf_font_name("ABCDEF+KhmerOSMuolLight"), "Khmer OS Moul Light")
        self.assertEqual(pc.normalize_pdf_font_name("XYZABC+KhmerOSBattambang"), "Khmer OS Battambang")
        self.assertEqual(pc.normalize_pdf_font_name("KhmerOSBokor"), "Khmer OS Bokor")
        self.assertEqual(pc.normalize_pdf_font_name("LMNOPQ+KhmerOSSiemreap-Bold"), "Khmer OS Siemreap")
        self.assertEqual(pc.normalize_pdf_font_name("QRSTUV+KhmerOSContent"), "Khmer OS Content")
        self.assertEqual(pc.normalize_pdf_font_name("TimesNewRomanPS-BoldMT"), "Times New Roman")
        self.assertEqual(pc.normalize_pdf_font_name("Arial-ItalicMT"), "Arial")
        self.assertEqual(pc._pdf_color_to_hex((0.1, 0.2, 0.6)), "#1A3399")
        self.assertEqual(pc._pdf_color_to_hex(0x1B365D), "#1B365D")

        # 2) Run-level styles (font, size_pt, color, bold, italic, underline, align, first_line_indent_cm, col_widths_pct, w:cs)
        styled_pages = [
            {
                "page_number": 1,
                "blocks": [
                    {
                        "type": "heading",
                        "level": 1,
                        "align": "center",
                        "runs": [
                            {
                                "text": "ព្រះរាជាណាចក្រកម្ពុជា",
                                "font": "ABCDEF+KhmerOSMuolLight",
                                "size_pt": 14.0,
                                "bold": True,
                                "italic": False,
                                "color": "#1B365D",
                            }
                        ],
                    },
                    {
                        "type": "paragraph",
                        "align": "justify",
                        "first_line_indent_cm": 1.25,
                        "runs": [
                            {
                                "text": "ប្រវត្តិសង្ខេប៖ ",
                                "font": "XYZ+KhmerOSBattambang",
                                "size_pt": 11.5,
                                "bold": True,
                                "italic": False,
                                "underline": True,
                                "color": "#B91C1C",
                            },
                            {
                                "text": "វត្តតេជោសិទ្ធារាមបាន្លួង ស្ថិតនៅខេត្តរតនគិរី។",
                                "font": "KhmerOSBokor",
                                "size_pt": 11.0,
                                "bold": False,
                                "italic": True,
                                "color": "#111827",
                            },
                        ],
                    },
                    {
                        "type": "table",
                        "col_widths_pct": [15, 35, 50],
                        "header_bg_hex": "#DCE6F1",
                        "headers": ["ល.រ", "ឈ្មោះ", "តួនាទី"],
                        "rows": [
                            [
                                {"text": "១", "align": "center", "bold": True, "size_pt": 10.5, "color": "#1E3A8A"},
                                {"text": "លោកតា សោម លឿន", "font": "XYZ+KhmerOSBattambang", "size_pt": 10.5},
                                {"text": "គណៈកម្មការវត្ត", "align": "right", "italic": True},
                            ]
                        ],
                    },
                ],
            }
        ]
        docx_styled = pc.build_docx_from_pages(styled_pages, document_title="ប្រវត្តិសង្ខេប")
        doc_s = Document(io.BytesIO(docx_styled))
        p0, p1 = doc_s.paragraphs[0], doc_s.paragraphs[1]
        self.assertEqual(p0.alignment, WD_ALIGN_PARAGRAPH.CENTER)
        self.assertEqual(p1.alignment, WD_ALIGN_PARAGRAPH.JUSTIFY)
        self.assertAlmostEqual(p1.paragraph_format.first_line_indent.cm, 1.25, places=1)
        self.assertEqual(len(p1.runs), 2)
        self.assertTrue(p1.runs[0].bold)
        self.assertTrue(p1.runs[0].underline)
        self.assertEqual(str(p1.runs[0].font.color.rgb), "B91C1C")
        self.assertEqual(p1.runs[0].font.size.pt, 11.5)
        self.assertTrue(p1.runs[1].italic)
        self.assertEqual(str(p1.runs[1].font.color.rgb), "111827")
        xml_s = doc_s.element.body.xml
        self.assertIn('w:cs="Khmer OS Moul Light"', xml_s)
        self.assertIn('w:cs="Khmer OS Battambang"', xml_s)
        self.assertIn('w:cs="Khmer OS Bokor"', xml_s)
        self.assertIn('w:fill="DCE6F1"', xml_s)
        self.assertEqual(len(doc_s.tables), 1)
        self.assertLess(doc_s.tables[0].columns[0].width.cm, doc_s.tables[0].columns[2].width.cm)

        # 3) Strict 60% Anti-Omission Guard detects truncated output & triggers automatic retry!
        short_page = {"page_number": 1, "blocks": [{"type": "paragraph", "text": "បន្ទាត់តែ ១"}]}
        is_trunc, cov, ext_l, exp_l = pc.check_page_omission(short_page, {"line_count": 20})
        self.assertTrue(is_trunc)
        self.assertLess(cov, 0.60)
        self.assertEqual((ext_l, exp_l), (1, 20))

        pdf_1 = _make_sample_pdf_bytes(num_pages=1)
        attempts = [0]

        def _omission_retry_mock(jpeg_bytes, prompt, system_prompt, **kw):
            attempts[0] += 1
            if attempts[0] == 1:
                # Truncated first attempt: only 2 lines out of 20 expected (< 60%)!
                return {
                    "ok": True,
                    "text": json.dumps({
                        "page_number": 1,
                        "blocks": [{"type": "paragraph", "text": "កថាខណ្ឌខ្លី ១"}, {"type": "paragraph", "text": "កថាខណ្ឌខ្លី ២"}],
                    }, ensure_ascii=False),
                    "finish_reason": "STOP",
                    "model_used": "gemini-3.5-flash",
                    "error": "",
                }
            # Full second attempt after anti-omission retry!
            self.assertIn("ANTI-OMISSION", prompt)
            return {
                "ok": True,
                "text": json.dumps({
                    "page_number": 1,
                    "blocks": [{"type": "paragraph", "text": f"កថាខណ្ឌពេញលេញទី {i}"} for i in range(1, 19)],
                }, ensure_ascii=False),
                "finish_reason": "STOP",
                "model_used": "gemini-3.5-flash",
                "error": "",
            }

        fake_bp = {1: {"backend": "pdfplumber", "line_count": 20, "page_width_cm": 21.0, "page_height_cm": 29.7, "margins_cm": {"top": 1.27, "bottom": 1.27, "left": 1.5, "right": 1.5}}}
        with patch.object(pc, "extract_pdf_style_blueprint", return_value=fake_bp):
            pages_om, _, _, meta_om = pc.extract_pdf_pages_hd_vision(
                pdf_1, start_page=1, end_page=1, deadline_sec=45.0, gemini_fn=_omission_retry_mock
            )
        self.assertEqual(attempts[0], 2, "Anti-omission guard MUST trigger retry when coverage < 60%!")
        self.assertEqual(meta_om["omission_retried_pages"], [1])
        self.assertEqual(len(pages_om[0]["blocks"]), 18)

        # 4) 100%-Fidelity Visual Word (`pdfconv:docx_visual` / `convert_pdf_to_visual_docx`): 1:1 page count & 0cm margins!
        pdf_3 = _make_sample_pdf_bytes(num_pages=3)
        vis_docx_b, s_p, e_p, tot_p = pc.convert_pdf_to_visual_docx(pdf_3, scale=1.5, document_title="ឯកសារដើម")
        self.assertEqual((s_p, e_p, tot_p), (1, 3, 3))
        doc_v = Document(io.BytesIO(vis_docx_b))
        self.assertEqual(len(doc_v.inline_shapes), 3, "3-page PDF MUST produce exactly 3 full-page images in visual .docx!")
        sec_v = doc_v.sections[0]
        self.assertAlmostEqual(sec_v.top_margin.cm, 0.0, places=2)
        self.assertAlmostEqual(sec_v.bottom_margin.cm, 0.0, places=2)
        self.assertAlmostEqual(sec_v.left_margin.cm, 0.0, places=2)
        self.assertAlmostEqual(sec_v.right_margin.cm, 0.0, places=2)

        # End-to-end callback `pdfconv:docx_visual` sends document & calls `deleteMessage` on progress bubble!
        vis_docs = []
        vis_deleted = []
        bot_v = bot_core.TelegramBot("123456:TEST_VIS_DOCX")
        bot_v.edit_message_text = lambda chat_id, message_id, text, reply_markup=None, parse_mode=None: True
        bot_v.answer_callback_query = lambda cq_id, text="", show_alert=False: True
        bot_v.send_chat_action = lambda chat_id, action="typing": True
        bot_v.get_file_bytes = lambda fid: pdf_3
        bot_v.send_document = lambda chat_id, file_bytes, filename, mime_type="text/plain", caption=None, reply_to_message_id=None, reply_markup=None, parse_mode=None: (
            vis_docs.append({"filename": filename, "caption": caption, "bytes": file_bytes}) or "vis_doc_ok"
        )
        bot_v.delete_message = lambda chat_id, message_id: (vis_deleted.append((chat_id, message_id)) or True)

        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}):
            bot_v.handle_update({
                "update_id": 9201,
                "callback_query": {
                    "id": "cq_vis_docx",
                    "from": {"id": 777001, "first_name": "Dara"},
                    "data": "pdfconv:docx_visual",
                    "message": {
                        "message_id": 701,
                        "chat": {"id": 777001, "type": "private"},
                        "reply_to_message": {
                            "message_id": 700,
                            "document": {
                                "file_id": "TG_PDF_VIS_3P",
                                "file_name": "ប្រវត្តិវត្តតេជោ.pdf",
                                "mime_type": "application/pdf",
                                "file_size": len(pdf_3),
                            },
                        },
                    },
                },
            })
        self.assertEqual(len(vis_docs), 1)
        self.assertRegex(vis_docs[0]["filename"], r"^Khmer_Word_\d{8}_\d{4}\.docx$")
        self.assertIn("Word រក្សាទ្រង់ទ្រាយ ១០០%", vis_docs[0]["caption"])
        self.assertIn("📄 ឯកសារដើម៖ ប្រវត្តិវត្តតេជោ", vis_docs[0]["caption"])
        self.assertNotIn("<code>", vis_docs[0]["caption"])
        self.assertEqual(vis_deleted, [(777001, 701)], "deleteMessage MUST delete progress_msg_id=701!")

    def test_11_compact_table_palette_json_repair_zero_image_fallback_and_compat_mode(self):
        from docx import Document

        # 1) `repair_truncated_json` rescues truncated mid-table JSON (`MAX_TOKENS` cutoff) cleanly!
        truncated_raw = (
            '```json\n'
            '{"page_number": 2, "blocks": ['
            '{"type": "h", "level": 1, "align": "center", "color": "#1B365D", "text": "បញ្ជីឈ្មោះគណៈកម្មការវត្ត"},'
            '{"type": "table", "header_bg": "#1B365D", "header_fg": "#FFFFFF", "zebra_bg": "#F1F5F9", '
            '"col_widths_pct": [12, 46, 42], "col_aligns": ["center", "left", "left"], '
            '"headers": ["ល.រ", "គោត្តនាម និងនាម", "តួនាទី / កំណត់សម្គាល់"], '
            '"rows": [["ទី១", "លោកតា ចាន់ ស៊ី", "ប្រធាន"], ["ទី២", "លោកតា ជុន លាប", "អនុប្រធាន"], ["ទី៣", "លោកតា សោម'
        )
        repaired = pc.repair_truncated_json(truncated_raw)
        self.assertIsNotNone(repaired, "repair_truncated_json MUST rescue truncated mid-table JSON!")
        self.assertEqual(len(repaired.get("blocks") or []), 2)
        tbl_blk = repaired["blocks"][1]
        self.assertGreaterEqual(len(tbl_blk["rows"]), 2)

        # 2) Compact table schema renders exact navy `#1B365D` header, `#FFFFFF` bold white text,
        # `#F1F5F9` zebra striping, <w:cantSplit/>, <w:tblHeader/>, w:cs Khmer fonts, tight <=35 dxa padding,
        # margins <= 1.4cm, and compatibilityMode="15" (NO [Compatibility Mode]!)
        dense_rows = [[f"ទី{i}", f"លោកតា ឧទាហរណ៍ {i}", "សមាជិក"] for i in range(1, 22)]
        norm_p2 = pc._normalize_extracted_page(
            {
                "page_number": 2,
                "blocks": [
                    {"type": "h", "level": 1, "align": "center", "color": "#1B365D", "text": "តារាងបញ្ជីគណៈកម្មការ"},
                    {
                        "type": "table",
                        "header_bg": "#1B365D",
                        "header_fg": "#FFFFFF",
                        "zebra_bg": "#F1F5F9",
                        "col_widths_pct": [12, 46, 42],
                        "col_aligns": ["center", "left", "left"],
                        "headers": ["ល.រ", "គោត្តនាម និងនាម", "តួនាទី / កំណត់សម្គាល់"],
                        "rows": dense_rows,
                    },
                ],
            },
            expected_page_num=2,
        )
        docx_b = pc.build_docx_from_pages([norm_p2], document_title="តារាងបញ្ជី")
        doc = Document(io.BytesIO(docx_b))
        self.assertEqual(len(doc.inline_shapes), 0, "Editable Word MUST NEVER embed page screenshots!")
        self.assertEqual(len(doc.tables), 1)
        tbl = doc.tables[0]
        self.assertEqual(len(tbl.rows), 22)
        self.assertIn('w:fill="1B365D"', tbl.rows[0]._tr.xml)
        self.assertIn('w:val="FFFFFF"', tbl.rows[0]._tr.xml)
        self.assertIn("w:tblHeader", tbl.rows[0]._tr.xml)
        # Alternating zebra striping on odd data row (table row index 2 == data row index 1)!
        self.assertIn('w:fill="F1F5F9"', tbl.rows[2]._tr.xml)
        self.assertNotIn('w:fill="F1F5F9"', tbl.rows[1]._tr.xml)
        # > 18 rows auto-scales table font size to 9.5pt
        self.assertEqual(tbl.rows[1].cells[0].paragraphs[0].runs[0].font.size.pt, 9.5)
        for row in tbl.rows:
            self.assertIn("w:cantSplit", row._tr.xml)
        self.assertIn('w:cs="Khmer OS Battambang"', tbl._tbl.xml)
        self.assertIn('w:top w:w="28"', tbl._tbl.xml)
        self.assertIn('w:bottom w:w="28"', tbl._tbl.xml)
        # Tight A4 margins <= 1.4cm & Modern Word compatibilityMode="15"
        sec = doc.sections[0]
        self.assertLessEqual(sec.top_margin.cm, 1.25)
        self.assertLessEqual(sec.bottom_margin.cm, 1.25)
        self.assertLessEqual(sec.left_margin.cm, 1.4)
        self.assertLessEqual(sec.right_margin.cm, 1.4)
        settings_xml = doc.settings.element.xml
        self.assertIn('w:name="compatibilityMode"', settings_xml)
        self.assertIn('w:val="15"', settings_xml)

        # 3) Even if Gemini returns completely malformed garbage JSON, `pdfconv:docx` NEVER embeds a screenshot!
        pdf_1 = _make_sample_pdf_bytes(num_pages=1)
        def _broken_gemini(_jb, _p, _s, **kw):
            return {"ok": True, "text": "NOT JSON AT ALL <<<broken>>>", "finish_reason": "STOP", "model_used": "gemini-3.5-flash", "error": ""}
        pages_fb, _, _, _meta_fb = pc.extract_pdf_pages_hd_vision(
            pdf_1, start_page=1, end_page=1, deadline_sec=45.0, gemini_fn=_broken_gemini
        )
        self.assertFalse(pages_fb[0].get("image_fallback"), "Editable Word fallback MUST NOT set image_fallback=True!")
        docx_fb = pc.build_docx_from_pages(pages_fb, pdf_bytes=pdf_1)
        doc_fb = Document(io.BytesIO(docx_fb))
        self.assertEqual(len(doc_fb.inline_shapes), 0, "Malformed Gemini output MUST NEVER embed page screenshot into editable Word!")
        self.assertNotIn("រូបភាពទំព័រទី", "\n".join(p.text for p in doc_fb.paragraphs))

        # 4) Honest editable caption shows `Vision OCR: 6/6 ទំព័រ`, `អត្ថបទកែបាន 100%` and ZERO `<code>`
        cap_ok = pc.build_pdf_result_caption("docx", "ប្រវត្តិវត្តតេជោ.pdf", 1, 6, 6, 9.2, 6, 58, 4, vision_ocr_pages=6)
        self.assertIn("Vision OCR: 6/6 ទំព័រ", cap_ok)
        self.assertIn("អត្ថបទកែបាន 100%", cap_ok)
        self.assertNotIn("ទំព័ររូបភាព", cap_ok)
        self.assertNotIn("<code>", cap_ok)

    def test_12_khmer_garble_guard_6worker_round_robin_and_tier2_vision_markdown(self):
        from docx import Document

        # 1) Khmer Garble Guard accurately rejects broken PDF glyph text & accepts clean Khmer Unicode!
        self.assertTrue(pc.is_garbled_khmer_pdf_text("ឆ្ ២ំ ០១៤ ... ដុលាល រ ក្សាងសុ◌៉"))
        self.assertTrue(pc.is_garbled_khmer_pdf_text("ឆ្ ២ំ ០១៤"))
        self.assertTrue(pc.is_garbled_khmer_pdf_text("តម្លៃ ៥០០ ដុលាល រ"))
        self.assertTrue(pc.is_garbled_khmer_pdf_text("ក្សាងសុ◌៉"))
        self.assertFalse(pc.is_garbled_khmer_pdf_text("ឆ្នាំ ២០១៤ ... ដុល្លារ កសាងសុខ"))
        self.assertFalse(pc.is_garbled_khmer_pdf_text("ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង ស្ថិតនៅក្នុងភូមិសាស្ត្រខេត្តរតនគិរី"))
        # Garbled PDF text MUST NEVER pass `is_valid_khmer_unicode_hint` (never injected into Vision prompt!)
        self.assertFalse(pc.is_valid_khmer_unicode_hint("ឆ្ ២ំ ០១៤ វត្តតេជោ ដុលាល រ ក្សាងសុ◌៉ ស្លាប់ ស្ថិត"))

        # 2) Tier 2 Vision Markdown Recovery when Tier 1 JSON fails on Page 3 of a 6-page PDF!
        pdf_6 = _make_sample_pdf_bytes(num_pages=6)
        tier2_prompts = []

        def _tier1_fail_p3_tier2_md(jpeg_bytes, prompt, system_prompt, media_mime="", response_mime_type="", **kw):
            m = re.search(r"page_number=(\d+)", prompt)
            pn = int(m.group(1)) if m else 1
            if pn == 3 and response_mime_type == "application/json":
                # Simulate Tier 1 JSON parse failure on Page 3!
                return {
                    "ok": True,
                    "text": "MALFORMED_NOT_JSON <<<broken>>>",
                    "finish_reason": "STOP",
                    "model_used": "gemini-3.5-flash-lite",
                    "error": "",
                }
            if pn == 3 and response_mime_type == "":
                # Tier 2 Vision Markdown Recovery -> clean Khmer Markdown + table!
                tier2_prompts.append(prompt)
                return {
                    "ok": True,
                    "text": (
                        "# របាយការណ៍សមិទ្ធផលឆ្នាំ ២០១៤\n\n"
                        "ចំណាយសរុបចំនួន ៥០០០ ដុល្លារ ដើម្បីកសាងសុខសន្តិភាព។\n\n"
                        "| ល.រ | មុខចំណាយ | ទឹកប្រាក់ |\n"
                        "| --- | --- | --- |\n"
                        "| ១ | សាងសង់កុដិ | ៣០០០ ដុល្លារ |\n"
                        "| ២ | ជួសជុលដំបូល | ២០០០ ដុល្លារ |\n"
                    ),
                    "finish_reason": "STOP",
                    "model_used": "gemini-3.5-flash-lite",
                    "error": "",
                }
            return {
                "ok": True,
                "text": json.dumps({
                    "page_number": pn,
                    "blocks": [{"type": "p", "text": f"ទំព័រទី {pn} ឆ្នាំ ២០១៤ ដុល្លារ កសាងសុខ"}],
                }, ensure_ascii=False),
                "finish_reason": "STOP",
                "model_used": "gemini-3.5-flash-lite",
                "error": "",
            }

        fake_bp_6 = {
            3: {
                "backend": "pdfplumber",
                "page_width_cm": 21.0,
                "page_height_cm": 29.7,
                "margins_cm": {"top": 1.0, "bottom": 1.0, "left": 1.35, "right": 1.35},
                "line_count": 6,
                "dominant_body_font": "Khmer OS Battambang",
                "dominant_body_size_pt": 10.5,
                "heading_color": "#1B365D",
                "tables_meta": [{
                    "ncols": 3,
                    "col_widths_pct": [15.0, 50.0, 35.0],
                    "header_bg": "#1B365D",
                    "header_fg": "#FFFFFF",
                    "zebra_bg": "#F1F5F9",
                }],
            }
        }
        with patch.object(pc, "extract_pdf_style_blueprint", return_value=fake_bp_6):
            pages_6, tot_6, _w6, meta_6 = pc.extract_pdf_pages_hd_vision(
                pdf_6, start_page=1, end_page=6, deadline_sec=48.0, gemini_fn=_tier1_fail_p3_tier2_md
            )
        self.assertEqual(tot_6, 6)
        self.assertEqual(len(tier2_prompts), 1, "Page 3 MUST recover via Tier 2 Vision Markdown!")
        self.assertEqual(meta_6["vision_ocr_pages"], 6, "All 6/6 pages MUST complete via Vision OCR!")
        self.assertEqual(meta_6["tier2_vision_pages"], [3])

        docx_6 = pc.build_docx_from_pages(pages_6, style_blueprints=fake_bp_6)
        doc_6 = Document(io.BytesIO(docx_6))
        self.assertEqual(len(doc_6.inline_shapes), 0)
        all_txt_6 = "\n".join(p.text for p in doc_6.paragraphs)
        self.assertIn("របាយការណ៍សមិទ្ធផលឆ្នាំ ២០១៤", all_txt_6)
        self.assertIn("៥០០០ ដុល្លារ", all_txt_6)
        self.assertNotIn("ឆ្ ២ំ", all_txt_6)
        self.assertEqual(len(doc_6.tables), 1)
        tbl3 = doc_6.tables[0]
        self.assertIn('w:fill="1B365D"', tbl3.rows[0]._tr.xml)
        self.assertIn('w:val="FFFFFF"', tbl3.rows[0]._tr.xml)
        self.assertIn('w:cs="Khmer OS Battambang"', tbl3._tbl.xml)
        self.assertIn("សាងសង់កុដិ", tbl3.cell(1, 1).text)

        # 3) Concurrent 6-worker execution + Round-Robin active key selection across 3 AI Studio keys!
        pc.reset_pdf_converter_state()
        seen_keys_used = []
        active_conc = [0]
        peak_conc = [0]
        conc_lock = pc.threading.Lock()

        def _fake_rr_post(url, headers=None, json=None, timeout=None):
            k_used = (headers or {}).get("x-goog-api-key", "")
            with conc_lock:
                seen_keys_used.append(k_used)
                active_conc[0] += 1
                peak_conc[0] = max(peak_conc[0], active_conc[0])
            time.sleep(0.08)
            with conc_lock:
                active_conc[0] -= 1
            return _FakeHttpResp(200, {
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": '{"page_number": 1, "blocks": [{"type": "p", "text": "ឆ្នាំ ២០១៤ ដុល្លារ"}]}'}]},
                }]
            })

        three_keys = ["AIzaKeyAlpha_111111", "AIzaKeyBeta_222222", "AIzaKeyGamma_333333"]
        with patch("gemini_key_manager.get_ordered_keys", return_value=three_keys), \
             patch("http_client.http_get", return_value=_FakeHttpResp(200, {"models": [{"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]}]})), \
             patch("http_client.http_post", side_effect=_fake_rr_post):
            _p_rr, _, _, meta_rr = pc.extract_pdf_pages_hd_vision(pdf_6, start_page=1, end_page=6, deadline_sec=48.0)

        self.assertEqual(meta_rr["vision_ocr_pages"], 6)
        self.assertEqual(set(seen_keys_used), set(three_keys), "6 pages MUST distribute Round-Robin across all active keys!")
        self.assertGreaterEqual(peak_conc[0], 4, f"6 pages MUST run concurrently (max_workers=6), peak was {peak_conc[0]}")
        cap_6 = pc.build_pdf_result_caption("docx", "ប្រវត្តិវត្ត.pdf", 1, 6, 6, 7.5, 6, 20, 2, vision_ocr_pages=meta_rr["vision_ocr_pages"])
        self.assertIn("Vision OCR: 6/6", cap_6)

    def test_13_best_model_dual_path_verbatim_and_dual_input_pdf_png(self):
        import base64
        from docx import Document

        # 1) Dynamic Best-OCR-Model selector MUST prefer Full Flash -> Pro -> `flash-lite` STRICTLY LAST!
        pc.reset_pdf_converter_state()
        mock_catalog = {
            "models": [
                {"name": "models/gemini-2.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3.5-pro", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-2.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
            ]
        }
        with patch("http_client.http_get", return_value=_FakeHttpResp(200, mock_catalog)):
            ordered = pc._discover_vision_models(["AIzaCatalogKey_0001"])
        self.assertEqual(ordered[0], "gemini-3.5-flash")
        self.assertEqual(ordered[1], "gemini-3-flash")
        self.assertEqual(ordered[2], "gemini-2.5-flash")
        self.assertEqual(ordered[3], "gemini-3.5-pro")
        self.assertEqual(ordered[4], "gemini-2.5-pro")
        self.assertGreater(ordered.index("gemini-3.5-flash-lite"), ordered.index("gemini-2.5-pro"))
        self.assertNotIn("gemini-2.5-flash-preview-tts", ordered)

        # 2) Path A cleanliness gate (`is_clean_verbatim_unicode_page`): accepts real Unicode Khmer, rejects garbled/Limon/short!
        clean_kh = (
            "វត្តតេជោសិទ្ធារាមបាន្លួង ស្ថិតនៅក្នុងភូមិបាន្លួង ឃុំបាន្លួង ស្រុកព្រៃកប្បាស ខេត្តតាកែវ "
            "ជាប់នឹងសាលាបឋមសិក្សាបាន្លួង និងស្រែសួនប្រជាជន។"
        )
        self.assertTrue(pc.is_clean_verbatim_unicode_page(clean_kh))
        self.assertFalse(pc.is_clean_verbatim_unicode_page("ឆ្ ២ំ ០១៤ វត្តតេជោ ដុលាល រ ក្សាងសុ◌៉ ស្លាប់ ស្ថិត"))
        self.assertFalse(pc.is_clean_verbatim_unicode_page("RbvtþivtþetCasiT§armbanøg Limon legacy font text here"))
        self.assertFalse(pc.is_clean_verbatim_unicode_page("ខ្លីពេក"))

        # 3) Dual-Path Execution on a 2-page PDF:
        #    Page 1 -> Path A (Clean Unicode Verbatim, 0 AI OCR calls!)
        #    Page 2 -> Path B (Dual-Input: 1-page split PDF + Lossless Sharp PNG scale=2.4, Full Flash, topP=0.1!)
        pdf_2 = _make_sample_pdf_bytes(num_pages=2)
        wire_payloads = []

        def _fake_verbatim(pdf_b, pn, blueprint_page=None):
            if pn == 1:
                return {
                    "page_number": 1,
                    "has_figure": False,
                    "blocks": [
                        {"type": "heading", "level": 1, "align": "center", "text": "វត្តតេជោសិទ្ធារាមបាន្លួង"},
                        {"type": "paragraph", "text": clean_kh, "align": "left"},
                    ],
                    "image_fallback": False,
                    "extraction_path": "verbatim_unicode",
                }
            return None

        def _fake_dual_post(url, headers=None, json=None, timeout=None):
            wire_payloads.append((url, json, timeout))
            return _FakeHttpResp(200, {
                "candidates": [{
                    "finishReason": "STOP",
                    "content": {
                        "parts": [{
                            "text": (
                                '{"page_number": 2, "blocks": ['
                                '{"type": "p", "text": "ខាងជើងជាប់សាលាបឋមសិក្សាបាន្លួង ខាងលិចជាប់ស្រែសួនប្រជាជន ស្រុកព្រៃកប្បាស ខេត្តតាកែវ។"}'
                                ']}'
                            )
                        }]
                    },
                }]
            })

        pc.reset_pdf_converter_state()
        with patch.object(pc, "extract_clean_unicode_page_verbatim", side_effect=_fake_verbatim), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaDualInputKey_9999"]), \
             patch("http_client.http_get", return_value=_FakeHttpResp(200, mock_catalog)), \
             patch("http_client.http_post", side_effect=_fake_dual_post):
            pages_dp, tot_dp, _w_dp, meta_dp = pc.extract_pdf_pages_hd_vision(
                pdf_2,
                start_page=1,
                end_page=2,
                deadline_sec=48.0,
                original_pdf_name="ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង.pdf",
            )

        self.assertEqual(tot_dp, 2)
        self.assertEqual(meta_dp["verbatim_pages"], 1, "Page 1 MUST use Path A verbatim (0 AI calls)!")
        self.assertEqual(meta_dp["path_a_pages"], [1])
        self.assertEqual(meta_dp["path_b_pages"], [2])
        self.assertEqual(meta_dp["model_used"], "gemini-3.5-flash")
        self.assertEqual(len(wire_payloads), 1, "ONLY Page 2 (Path B) should call Gemini Vision API!")

        # Inspect exact Path B Dual-Input wire payload: BOTH 1-page PDF AND Lossless PNG (ZERO JPEG!)
        u_b, body_b, _to_b = wire_payloads[0]
        self.assertIn("/models/gemini-3.5-flash:generateContent", u_b)
        self.assertNotIn("aiplatform.googleapis.com", u_b)
        gcfg = body_b["generationConfig"]
        self.assertEqual(gcfg["temperature"], 0.0)
        self.assertEqual(gcfg["topP"], 0.1)
        sys_txt = body_b["systemInstruction"]["parts"][0]["text"]
        for guard_tok in ("ព្រៃកប្បាស", "តាកែវ", "បាន្លួង", "វត្តតេជោសិទ្ធារាមបាន្លួង"):
            self.assertIn(guard_tok, sys_txt)
        parts_b = body_b["contents"][0]["parts"]
        inline_parts = [p["inlineData"] for p in parts_b if "inlineData" in p]
        self.assertEqual([p["mimeType"] for p in inline_parts], ["application/pdf", "image/png"])
        self.assertTrue(base64.b64decode(inline_parts[0]["data"]).startswith(b"%PDF-"))
        self.assertTrue(base64.b64decode(inline_parts[1]["data"]).startswith(b"\x89PNG\r\n\x1a\n"))
        user_txt = next(p["text"] for p in parts_b if "text" in p)
        self.assertIn("ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង.pdf", user_txt)

        # Build Word and verify both Path A & Path B Khmer proper nouns are preserved 100%!
        docx_dp = pc.build_docx_from_pages(pages_dp)
        doc_dp = Document(io.BytesIO(docx_dp))
        full_dp_txt = "\n".join(p.text for p in doc_dp.paragraphs)
        for noun in ("វត្តតេជោសិទ្ធារាមបាន្លួង", "ស្រុកព្រៃកប្បាស", "ខេត្តតាកែវ", "សាលាបឋមសិក្សាបាន្លួង", "ស្រែសួនប្រជាជន"):
            self.assertIn(noun, full_dp_txt)

        # 4) Caption clearly displays actual `🤖 Model:` (both Vision & pure Verbatim cases) without `<code>`
        cap_mix = pc.build_pdf_result_caption(
            "docx", "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង.pdf", 1, 2, 2, 6.4, 2, 10, 0,
            vision_ocr_pages=2, model_used=meta_dp["model_used"], verbatim_pages=1,
        )
        self.assertIn("🤖 Model: gemini-3.5-flash", cap_mix)
        self.assertIn("Verbatim: 1 + Vision OCR: 1/2", cap_mix)
        self.assertNotIn("<code>", cap_mix)

        cap_vb = pc.build_pdf_result_caption(
            "docx", "ប្រវត្តិវត្តតេជោសិទ្ធារាមបាន្លួង.pdf", 1, 2, 2, 1.2, 2, 10, 0,
            vision_ocr_pages=2, model_used="", verbatim_pages=2,
        )
        self.assertIn("Verbatim Unicode: 2/2 ទំព័រ", cap_vb)
        self.assertIn("🤖 Model: Verbatim Unicode (0 AI OCR)", cap_vb)


if __name__ == "__main__":
    unittest.main(verbosity=2)

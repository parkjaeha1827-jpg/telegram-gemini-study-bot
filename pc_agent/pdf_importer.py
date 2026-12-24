"""
pc_agent/pdf_importer.py - Full-Fidelity PDF Importer (Word, Excel, PowerPoint)
===============================================================================
Uses already-installed lightweight libraries (`pypdfium2`, `pdfplumber`, `pypdf`,
`openpyxl`, `python-pptx`, `Pillow`) — ZERO changes to Vercel `requirements.txt`.

Capabilities:
  - `inspect_pdf(path_or_bytes)`: page count, aspect ratio, orientation, digital Unicode
    vs scanned/Limon legacy font detection, recommended Word import mode.
  - Word Mode A (`import_pdf_to_word_native`): Word COM `Documents.Open(ConfirmConversions=False)`
    saving a NEW `.docx` copy inside `PC_ALLOWED_DIRS` + Khmer Unicode integrity check
    (auto-flags `fallback_to_ai=True` if Word mangles Khmer!).
  - Word Mode B (`plan_pdf_to_word_ai_1to1`): 1 PDF page = 1 Gemini Vision call (`~190 DPI`),
    strict top-to-bottom `order_index` ordering, `MAX_TOKENS` / completeness guard that
    auto-splits the page into overlapping top/bottom halves and retries, real `page_break`
    between pages, exact fonts/colors/table widths/borders (`#000000` default!).
  - Excel (`extract_pdf_tables_digital`, `plan_pdf_to_excel`, `export_excel_sheets_com`):
    digital `pdfplumber` tables OR 1-page-at-a-time Vision extraction, multi-sheet support,
    merged headers, borders, fills, Khmer font, and dynamic `=SUM`/`=AVERAGE`/`=C{r}*D{r}` formulas.
  - PowerPoint:
    * Image Slides (`import_pdf_to_ppt_image_slides`): 1 Slide = 1 PDF Page matching PDF
      aspect ratio (`SlideWidth`/`SlideHeight`, ZERO stretching!) + Speaker Notes.
    * Editable Slides (`plan_pdf_to_ppt_editable`, `render_ppt_editable_com`): 1 PDF page =
      1 Vision call with ratio coords (`x_pct, y_pct, w_pct, h_pct`), tables, colors,
      and `apply_ppt_font` (`NameComplexScript`, `NameFarEast`, `Name`).
"""

from __future__ import annotations

import base64
import io
import os
import re
import tempfile
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    import attachment_loader as _aload
    import desktop_agent as _da
    import human_actions as _ha
    import layout_spec_renderer as _lsr
    import office_presets as _op
except ImportError:
    from pc_agent import attachment_loader as _aload  # type: ignore
    from pc_agent import desktop_agent as _da  # type: ignore
    from pc_agent import human_actions as _ha  # type: ignore
    from pc_agent import layout_spec_renderer as _lsr  # type: ignore
    from pc_agent import office_presets as _op  # type: ignore


DEFAULT_KHMER_BODY_FONT = "Khmer OS Battambang"
DEFAULT_KHMER_HEADING_FONT = "Khmer OS Moul Light"
DEFAULT_PDF_DPI = 210
DEFAULT_PDF_WORD_DPI = 225
DEFAULT_PDF_MAX_DIM = 2200

WD_FORMAT_DOCX = 16
WD_SECTION_BREAK_NEXT_PAGE = 2


def detect_available_renderer() -> str:
    """Returns `'pypdfium2'`, `'fitz'`, or `'none'`."""
    try:
        import pypdfium2  # noqa: F401
        return "pypdfium2"
    except Exception:
        pass
    try:
        import fitz  # noqa: F401
        return "fitz"
    except Exception:
        pass
    return "none"


def _emit_pdf_log(
    app: str,
    mode: str,
    pages: int,
    renderer: str,
    ok: bool,
    fallback: str = "none",
    err: str = "",
) -> None:
    """Sanitized diagnostic log (zero secrets/base64/private text)."""
    clean_err = re.sub(r"[\r\n]+", " ", str(err or ""))[:140]
    print(
        f"[PdfImport] app={app} mode={mode} pages={int(pages)} renderer={renderer} "
        f"wikimedia_blocked=true fallback={fallback} ok={str(bool(ok)).lower()} err={clean_err}",
        flush=True,
    )


def crop_box_from_png(
    png_bytes: bytes,
    box_pct: Dict[str, Any],
) -> Optional[bytes]:
    """Crops `{x_pct, y_pct, w_pct, h_pct}` (0..100) directly from a rendered PDF page PNG."""
    try:
        from PIL import Image
        x_p = max(0.0, min(98.0, float(box_pct.get("x_pct", 0))))
        y_p = max(0.0, min(98.0, float(box_pct.get("y_pct", 0))))
        w_p = max(2.0, min(100.0 - x_p, float(box_pct.get("w_pct", 20))))
        h_p = max(2.0, min(100.0 - y_p, float(box_pct.get("h_pct", 20))))
        with Image.open(io.BytesIO(png_bytes)) as im:
            iw, ih = im.size
            left = int(round(iw * x_p / 100.0))
            top = int(round(ih * y_p / 100.0))
            right = min(iw, max(left + 4, int(round(iw * (x_p + w_p) / 100.0))))
            bottom = min(ih, max(top + 4, int(round(ih * (y_p + h_p) / 100.0))))
            cropped = im.crop((left, top, right, bottom))
            buf = io.BytesIO()
            cropped.save(buf, format="PNG", optimize=True)
            return buf.getvalue()
    except Exception:
        return None


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or ""))


def _load_pdf_bytes(path_or_bytes: Any) -> bytes:
    if isinstance(path_or_bytes, (bytes, bytearray)):
        return bytes(path_or_bytes)
    p = str(path_or_bytes or "").strip()
    if not p or not os.path.isfile(p):
        raise FileNotFoundError(f"រកមិនឃើញ PDF៖ {os.path.basename(p)}")
    with open(p, "rb") as fh:
        return fh.read()


def _count_khmer_chars(text: str) -> int:
    return sum(1 for ch in str(text or "") if 0x1780 <= ord(ch) <= 0x17FF)


def _extract_page_texts_digital(raw_bytes: bytes, pages_1based: Optional[Sequence[int]] = None) -> List[str]:
    """Best-effort per-page text extraction using `pdfplumber` -> `pypdf`."""
    try:
        import pdfplumber  # type: ignore
        with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
            total = len(pdf.pages)
            targets = [p for p in (pages_1based or range(1, total + 1)) if 1 <= p <= total]
            return [_nfc(pdf.pages[p - 1].extract_text() or "") for p in targets]
    except Exception:
        pass
    try:
        import pypdf  # type: ignore
        reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
        total = len(reader.pages)
        targets = [p for p in (pages_1based or range(1, total + 1)) if 1 <= p <= total]
        return [_nfc(reader.pages[p - 1].extract_text() or "") for p in targets]
    except Exception:
        return []


def inspect_pdf(path_or_bytes: Any) -> Dict[str, Any]:
    """
    Inspects PDF metadata: page count, dimensions, orientation, digital Khmer/English
    Unicode validity vs scanned/Limon legacy font detection, and recommended Word import mode.
    """
    raw = _load_pdf_bytes(path_or_bytes)
    page_count = 0
    width_pt = 595.0
    height_pt = 842.0
    pages_meta: List[Dict[str, Any]] = []

    try:
        import pypdfium2 as pdfium  # type: ignore
        doc = pdfium.PdfDocument(raw)
        try:
            page_count = len(doc)
            for idx in range(page_count):
                pw, ph = doc[idx].get_size()
                pw_f, ph_f = float(pw or 595.0), float(ph or 842.0)
                if idx == 0:
                    width_pt, height_pt = pw_f, ph_f
                pages_meta.append({
                    "page": idx + 1,
                    "width_pt": round(pw_f, 1),
                    "height_pt": round(ph_f, 1),
                    "orientation": "landscape" if pw_f > ph_f else "portrait",
                })
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except Exception:
        try:
            import pypdf  # type: ignore
            reader = pypdf.PdfReader(io.BytesIO(raw))
            page_count = len(reader.pages)
            for idx in range(page_count):
                mb = reader.pages[idx].mediabox
                pw_f, ph_f = float(mb.width or 595.0), float(mb.height or 842.0)
                if idx == 0:
                    width_pt, height_pt = pw_f, ph_f
                pages_meta.append({
                    "page": idx + 1,
                    "width_pt": round(pw_f, 1),
                    "height_pt": round(ph_f, 1),
                    "orientation": "landscape" if pw_f > ph_f else "portrait",
                })
        except Exception:
            pass

    sample_pages = _extract_page_texts_digital(raw, pages_1based=list(range(1, min(page_count, 3) + 1)) if page_count else [1])
    sample_txt = "\n".join(sample_pages).strip()
    non_ws_len = len(re.sub(r"\s+", "", sample_txt))
    kh_chars = _count_khmer_chars(sample_txt)
    limon_detected = _aload.detect_limon_or_garbage_text(sample_txt)
    # Digital Unicode if meaningful extractable text AND NOT Limon/garbage!
    is_digital_unicode = (non_ws_len >= 25) and (not limon_detected)
    orientation = "landscape" if width_pt > height_pt else "portrait"
    aspect_ratio = round(width_pt / height_pt, 4) if height_pt > 0 else 0.7067

    return {
        "page_count": page_count,
        "width_pt": round(width_pt, 1),
        "height_pt": round(height_pt, 1),
        "aspect_ratio": aspect_ratio,
        "orientation": orientation,
        "is_digital_unicode": is_digital_unicode,
        "limon_detected": limon_detected,
        "kh_char_count": kh_chars,
        "sample_text_len": non_ws_len,
        "recommended_word_mode": "word_native" if is_digital_unicode else "ai_1to1",
        "pages_meta": pages_meta,
    }


def render_pdf_page_image(
    raw_bytes: bytes,
    page_1based: int,
    dpi: int = DEFAULT_PDF_DPI,
    max_dim: int = DEFAULT_PDF_MAX_DIM,
    fmt: str = "PNG",
) -> Tuple[bytes, int, int]:
    """Renders 1 PDF page sharply using `pypdfium2` (~180-200 DPI, capped `<= max_dim`)."""
    import pypdfium2 as pdfium  # type: ignore
    from PIL import Image

    doc = pdfium.PdfDocument(raw_bytes)
    try:
        idx = max(0, min(len(doc) - 1, int(page_1based) - 1))
        page = doc[idx]
        pw, ph = page.get_size()
        dpi_scale = float(dpi) / 72.0
        max_side = max(float(pw or 1.0), float(ph or 1.0))
        cap_scale = float(max_dim) / max_side if max_side > 0 else dpi_scale
        scale = max(1.0, min(dpi_scale, cap_scale))
        pil_img = page.render(scale=scale).to_pil()
        if pil_img.mode != "RGB":
            pil_img = pil_img.convert("RGB")
        if max(pil_img.size) > max_dim:
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            pil_img.thumbnail((max_dim, max_dim), resample)
        buf = io.BytesIO()
        if str(fmt).upper() in ("JPG", "JPEG"):
            pil_img.save(buf, format="JPEG", quality=90, optimize=True)
        else:
            pil_img.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), int(pil_img.size[0]), int(pil_img.size[1])
    finally:
        try:
            doc.close()
        except Exception:
            pass


def render_pdf_page_half_images(
    raw_bytes: bytes,
    page_1based: int,
    dpi: int = DEFAULT_PDF_DPI,
    max_dim: int = DEFAULT_PDF_MAX_DIM,
) -> Tuple[bytes, bytes]:
    """Splits 1 PDF page into overlapping top 55% & bottom 55% PNG halves (10% overlap so no row is sliced)."""
    from PIL import Image

    full_png, _w, _h = render_pdf_page_image(raw_bytes, page_1based, dpi=dpi, max_dim=max_dim, fmt="PNG")
    with Image.open(io.BytesIO(full_png)) as im:
        w, h = im.size
        top = im.crop((0, 0, w, min(h, max(16, int(round(h * 0.55))))))
        bot = im.crop((0, max(0, int(round(h * 0.45))), w, h))
        b_top, b_bot = io.BytesIO(), io.BytesIO()
        top.save(b_top, format="PNG", optimize=True)
        bot.save(b_bot, format="PNG", optimize=True)
        return b_top.getvalue(), b_bot.getvalue()


# ---------------------------------------------------------------------------
# PowerPoint Complex-Script Khmer Font Helper
# ---------------------------------------------------------------------------

def apply_ppt_font(
    font_obj: Any,
    name: str = DEFAULT_KHMER_BODY_FONT,
    size_pt: Optional[float] = None,
    bold: Optional[bool] = None,
    italic: Optional[bool] = None,
    color_rgb: Optional[Tuple[int, int, int]] = None,
) -> None:
    """
    Sets Latin (`Name`), Complex Script / Khmer (`NameComplexScript`), and FarEast
    (`NameFarEast`) font properties on a PowerPoint COM `Font` object!
    """
    if font_obj is None:
        return
    clean_name = _nfc(name or DEFAULT_KHMER_BODY_FONT).strip() or DEFAULT_KHMER_BODY_FONT
    for attr in ("Name", "NameComplexScript", "NameFarEast", "NameAscii"):
        try:
            setattr(font_obj, attr, clean_name)
        except Exception:
            pass
    if size_pt is not None:
        try:
            font_obj.Size = float(size_pt)
        except Exception:
            pass
    if bold is not None:
        try:
            font_obj.Bold = bool(bold)
        except Exception:
            pass
    if italic is not None:
        try:
            font_obj.Italic = bool(italic)
        except Exception:
            pass
    if color_rgb is not None:
        try:
            font_obj.Color.RGB = _lsr.rgb_to_com_bgr(color_rgb)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Word Mode 1 (DEFAULT): Exact Visual Image Pages (ZERO Khmer breakage, 100% kbach/tables!)
# ---------------------------------------------------------------------------

def import_pdf_to_word_exact_image(
    pdf_path: str,
    page_range: Optional[Sequence[int]] = None,
    com_app: Any = None,
    output_dir: Optional[str] = None,
    dpi: int = DEFAULT_PDF_WORD_DPI,
    stop_event: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    page_renderer: Any = None,
) -> Dict[str, Any]:
    """
    Renders every PDF page as a high-clarity PNG (`~225 DPI`) and embeds it FULL-PAGE
    into a NEW Word document (`Documents.Add()`) with `Margins = 0` and per-page
    portrait/landscape section orientation (`wdSectionBreakNextPage`).
    NEVER calls `Documents.Open(pdf_path)` — 100% immune to Khmer subscript breakage,
    lost kbach, or scrambled tables!
    """
    renderer = detect_available_renderer()
    p_render = page_renderer or render_pdf_page_image
    if renderer == "none" and page_renderer is None:
        err_msg = "❌ មិនអាចអាន/Render PDF បាន៖ ខ្វះ pypdfium2 ឬ PyMuPDF"
        _emit_pdf_log("word", "exact_image", 0, renderer, False, err=err_msg)
        return {"ok": False, "route": "exact_image", "error": err_msg}

    try:
        raw_pdf = _load_pdf_bytes(pdf_path)
        info = inspect_pdf(raw_pdf)
    except Exception as exc:
        err_msg = f"❌ មិនអាចអាន PDF បាន៖ {str(exc)[:120]}"
        _emit_pdf_log("word", "exact_image", 0, renderer, False, err=err_msg)
        return {"ok": False, "route": "exact_image", "error": err_msg}

    total_pg = max(1, int(info["page_count"] or 1))
    targets = [p for p in (page_range or range(1, total_pg + 1)) if 1 <= p <= total_pg]
    pages_meta = {int(m["page"]): m for m in (info.get("pages_meta") or [])}

    out_folder = output_dir or _op.get_default_output_folder()
    os.makedirs(out_folder, exist_ok=True)
    stem = os.path.splitext(os.path.basename(str(pdf_path)))[0] if isinstance(pdf_path, str) else "pdf_replica"
    out_docx = _op.ensure_unique_path(
        os.path.join(out_folder, _op.sanitize_office_filename(f"{stem}_exact", default_stem="pdf_exact", ext=".docx"))
    )

    tmp_files: List[str] = []
    try:
        # Render all requested pages first so failures stop cleanly before creating empty Word doc!
        rendered_pages: List[Tuple[int, str, float, float, str]] = []
        for p_num in targets:
            if stop_event is not None and bool(stop_event.is_set()):
                raise _ha.TaskAbortedError("Stopped by user")
            if progress_fn is not None:
                try:
                    progress_fn(f"🖼 កំពុង Render ទំព័រ {p_num}/{total_pg} (~{dpi} DPI)...")
                except Exception:
                    pass
            try:
                png_b, _iw, _ih = p_render(raw_pdf, p_num, dpi=dpi, max_dim=2400, fmt="PNG")
            except Exception as exc:
                err_msg = f"❌ មិនអាច Render PDF ទំព័រ {p_num} បាន៖ {str(exc)[:120]}"
                _emit_pdf_log("word", "exact_image", len(rendered_pages), renderer, False, err=err_msg)
                return {"ok": False, "route": "exact_image", "error": err_msg}
            tf = os.path.join(tempfile.gettempdir(), f"dara_wpdf_{os.getpid()}_{p_num}.png")
            with open(tf, "wb") as fh:
                fh.write(png_b)
            tmp_files.append(tf)
            pm = pages_meta.get(p_num, {})
            pw_pt = float(pm.get("width_pt") or info["width_pt"] or 595.0)
            ph_pt = float(pm.get("height_pt") or info["height_pt"] or 842.0)
            orient = str(pm.get("orientation") or ("landscape" if pw_pt > ph_pt else "portrait"))
            rendered_pages.append((p_num, tf, pw_pt, ph_pt, orient))

        def _populate_word(word_app: Any) -> Dict[str, Any]:
            try:
                word_app.Visible = True
            except Exception:
                pass
            doc = word_app.Documents.Add()
            sel = word_app.Selection
            prev_orient = ""
            for idx, (p_num, tf_path, pw_pt, ph_pt, orient) in enumerate(rendered_pages):
                if stop_event is not None and bool(stop_event.is_set()):
                    raise _ha.TaskAbortedError("Stopped by user")
                if idx > 0:
                    if orient != prev_orient:
                        sel.InsertBreak(WD_SECTION_BREAK_NEXT_PAGE)
                    else:
                        sel.InsertBreak(7)  # wdPageBreak
                prev_orient = orient
                try:
                    ps = doc.Sections(doc.Sections.Count).PageSetup
                except Exception:
                    ps = doc.PageSetup
                for prop, val in (
                    ("TopMargin", 0.0),
                    ("BottomMargin", 0.0),
                    ("LeftMargin", 0.0),
                    ("RightMargin", 0.0),
                    ("HeaderDistance", 0.0),
                    ("FooterDistance", 0.0),
                    ("PageWidth", pw_pt),
                    ("PageHeight", ph_pt),
                    ("Orientation", 1 if orient == "landscape" else 0),
                ):
                    try:
                        setattr(ps, prop, val)
                    except Exception:
                        pass
                try:
                    sel.ParagraphFormat.Alignment = 1  # center
                    sel.ParagraphFormat.SpaceBefore = 0
                    sel.ParagraphFormat.SpaceAfter = 0
                except Exception:
                    pass
                shp = sel.InlineShapes.AddPicture(FileName=tf_path, LinkToFile=False, SaveWithDocument=True)
                try:
                    # Fit exact PDF dimensions without distortion or page overflow!
                    shp.LockAspectRatio = True
                    shp.Width = pw_pt
                    if float(shp.Height) > ph_pt:
                        shp.Height = ph_pt
                except Exception:
                    pass
            if hasattr(doc, "SaveAs2"):
                doc.SaveAs2(out_docx, FileFormat=WD_FORMAT_DOCX)
            elif hasattr(doc, "SaveAs"):
                doc.SaveAs(out_docx, FileFormat=WD_FORMAT_DOCX)
            doc_name = _nfc(getattr(doc, "Name", "") or os.path.basename(out_docx))
            _emit_pdf_log("word", "exact_image", len(rendered_pages), renderer, True)
            return {
                "ok": True,
                "route": "exact_image",
                "filepath": out_docx,
                "doc_name": doc_name,
                "pages": len(rendered_pages),
                "result": f"✅ បាននាំចូល PDF ដូចដើម 100% ({len(rendered_pages)} ទំព័រ, រក្សាក្បាច់/តារាង/អក្សរខ្មែរ) -> {doc_name}",
            }

        if com_app is not None:
            return _populate_word(com_app)

        try:
            import office_bridge as _ob
        except ImportError:
            from pc_agent import office_bridge as _ob  # type: ignore
        with _ob.com_session():
            import win32com.client  # type: ignore
            w_app = win32com.client.Dispatch("Word.Application")
            return _populate_word(w_app)
    finally:
        for tf in tmp_files:
            try:
                if os.path.exists(tf):
                    os.remove(tf)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Word Mode 3 (Manual EN-Only): Word Native PDF Import (Documents.Open)
# ---------------------------------------------------------------------------

def import_pdf_to_word_native(
    pdf_path: str,
    output_dir: Optional[str] = None,
    com_app: Any = None,
    stop_event: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    auto_guard: bool = True,
) -> Dict[str, Any]:
    """
    Opens a simple English digital PDF via Microsoft Word Native PDF Reflow.
    STRICT KHMER GUARD (`auto_guard=True`): refuses `Documents.Open(pdf)` for any PDF
    containing Khmer Unicode, Limon legacy font, or scanned pages (because Word PDF
    Reflow destroys Khmer subscripts/tables/kbach!).
    """
    abs_pdf = os.path.abspath(str(pdf_path or "").strip())
    if not os.path.isfile(abs_pdf):
        return {"ok": False, "fallback_to_ai": False, "error": f"រកមិនឃើញ PDF៖ {os.path.basename(abs_pdf)}"}

    if stop_event is not None and bool(stop_event.is_set()):
        raise _ha.TaskAbortedError("Stopped by user")

    raw_pdf = _load_pdf_bytes(abs_pdf)
    info = inspect_pdf(raw_pdf)
    if auto_guard and (not info["is_digital_unicode"] or info.get("kh_char_count", 0) > 0 or info.get("limon_detected")):
        reason = "PDF នេះមានអក្សរខ្មែរ/Limon/Scanned — បិទ Word Native Reflow ដើម្បីការពារការដាច់ជើងខ្មែរ"
        _emit_pdf_log("word", "native", info["page_count"], detect_available_renderer(), False, fallback="exact_image", err=reason)
        return {
            "ok": False,
            "fallback_to_ai": True,
            "fallback_to_exact_image": True,
            "reason": reason,
        }

    ref_texts = _extract_page_texts_digital(raw_pdf)
    expected_kh = _count_khmer_chars("\n".join(ref_texts))

    if progress_fn is not None:
        try:
            progress_fn("⚡ កំពុងបើក PDF ដោយ Microsoft Word Native...")
        except Exception:
            pass

    out_folder = output_dir or _op.get_default_output_folder()
    os.makedirs(out_folder, exist_ok=True)
    stem = os.path.splitext(os.path.basename(abs_pdf))[0]
    safe_name = _op.sanitize_office_filename(f"{stem}_word_import", default_stem="pdf_import", ext=".docx")
    out_docx = _op.ensure_unique_path(os.path.join(out_folder, safe_name))

    def _run_with_app(word_app: Any) -> Dict[str, Any]:
        prev_alerts = None
        try:
            prev_alerts = getattr(word_app, "DisplayAlerts", None)
            word_app.DisplayAlerts = 0  # wdAlertsNone
        except Exception:
            pass
        try:
            try:
                word_app.Visible = True
            except Exception:
                pass
            doc = word_app.Documents.Open(abs_pdf, ConfirmConversions=False, ReadOnly=False)
            doc_text = _nfc(getattr(getattr(doc, "Content", None), "Text", "") or "")
            got_kh = _count_khmer_chars(doc_text)
            garbage = _aload.detect_limon_or_garbage_text(doc_text)
            if garbage or (expected_kh >= 20 and got_kh < int(expected_kh * 0.40)):
                try:
                    doc.Close(SaveChanges=False)
                except Exception:
                    pass
                return {
                    "ok": False,
                    "fallback_to_ai": True,
                    "reason": "Word Native បំប្លែងអក្សរខ្មែរមិនពេញលេញ — ប្ដូរទៅ AI 1:1 ដោយស្វ័យប្រវត្តិ",
                }
            # Save NEW `.docx` copy (NEVER overwrite original PDF!)
            if hasattr(doc, "SaveAs2"):
                doc.SaveAs2(out_docx, FileFormat=WD_FORMAT_DOCX)
            elif hasattr(doc, "SaveAs"):
                doc.SaveAs(out_docx, FileFormat=WD_FORMAT_DOCX)
            doc_name = _nfc(getattr(doc, "Name", "") or os.path.basename(out_docx))
            return {
                "ok": True,
                "route": "word_native",
                "filepath": out_docx,
                "doc_name": doc_name,
                "pages": info["page_count"],
                "kh_chars": got_kh,
                "result": f"✅ បាននាំចូល PDF ដោយ Word Native ({info['page_count']} ទំព័រ) -> {doc_name}",
            }
        finally:
            if prev_alerts is not None:
                try:
                    word_app.DisplayAlerts = prev_alerts
                except Exception:
                    pass

    if com_app is not None:
        return _run_with_app(com_app)

    try:
        import office_bridge as _ob
    except ImportError:
        from pc_agent import office_bridge as _ob  # type: ignore
    with _ob.com_session():
        import win32com.client  # type: ignore
        app = win32com.client.Dispatch("Word.Application")
        return _run_with_app(app)


# ---------------------------------------------------------------------------
# Word Mode B: AI 1:1 Strict Per-Page Vision Replica (`order_index` + Auto-Split)
# ---------------------------------------------------------------------------

_PAGE_1TO1_SYSTEM_PROMPT = (
    "You are DARA STRICT 1:1 SINGLE-PAGE PDF-TO-WORD REPLICATOR.\n"
    "Transcribe EVERYTHING visible on this SINGLE page image in EXACT top-to-bottom, "
    "left-to-right reading order using sequential integer `order_index: 1, 2, 3, ...`!\n"
    "ABSOLUTE RULES:\n"
    "- NEVER summarize, NEVER skip lines/rows/headers/footers/dates/numbers, NEVER reorder blocks!\n"
    "- Preserve EXACT colors (default '#000000' BLACK — NEVER force blue headings!).\n"
    "- Preserve EXACT font sizes (titles/subtitles/body sizes accurately in `font_size_pt`).\n"
    "- Preserve EXACT list markers ('១.', 'ក.', '-', '•', or '' empty — NEVER inject '•'!).\n"
    "- For EVERY data table: set `borders: \"all\"`, accurate `col_widths_pct` summing to 100 "
    "(e.g. narrow column 'ទី៣' ~10-14%, name column ~50-60%, note column ~25-35%!), "
    "`merges` (`[r1,c1,r2,c2]`), `bg_hex`, `align`, `valign`, `bold`.\n"
    "- For signature blocks: use `kind: \"signature_grid\"`, `borders: \"none\"`, 2-3 columns.\n"
    "- For blurry/unreadable words: write `[មិនច្បាស់]`.\n"
    "- For seals/logos/stamps: emit `kind: \"image_placeholder\"` with short Khmer `description`.\n"
    "- Output STRICT JSON ONLY:\n"
    "{\n"
    '  "filename": "clean_name",\n'
    '  "page_setup": {"orientation": "portrait|landscape", "paper_size": "A4|Letter", '
    '"margins_cm": {"top": 1.8, "bottom": 1.8, "left": 2.0, "right": 1.8}, '
    '"default_font_name": "Khmer OS Battambang", "default_font_size_pt": 11, "default_color_hex": "#000000"},\n'
    '  "blocks": [\n'
    '    {"order_index": 1, "kind": "header_banner|heading|paragraph|list_item|table|signature_grid|image_placeholder",\n'
    '     "text": "...", "marker": "", "font_name": "Khmer OS Battambang", "font_size_pt": 11, '
    '"bold": false, "italic": false, "underline": false, "color_hex": "#000000", '
    '"alignment": "left|center|right|justify", "line_spacing_mult": 1.15, "space_before_pt": 0, "space_after_pt": 3,\n'
    '     "headers": [], "rows": [], "col_widths_pct": [], "merges": [], "borders": "all", "description": ""}\n'
    "  ]\n"
    "}"
)


def _blocks_text_len(blocks: Sequence[Dict[str, Any]]) -> int:
    total = 0
    for b in blocks:
        if not isinstance(b, dict):
            continue
        total += len(re.sub(r"\s+", "", str(b.get("text") or "")))
        for r in list(b.get("runs") or []):
            if isinstance(r, dict):
                total += len(re.sub(r"\s+", "", str(r.get("text") or "")))
        for row in list(b.get("headers") or []):
            total += len(re.sub(r"\s+", "", str(row or "")))
        for row in list(b.get("rows") or []):
            if isinstance(row, (list, tuple)):
                for cell in row:
                    txt = cell.get("text", "") if isinstance(cell, dict) else str(cell or "")
                    total += len(re.sub(r"\s+", "", str(txt)))
    return total


def _call_ex(caller: Any, **kwargs: Any) -> Tuple[bool, Dict[str, Any], str, str]:
    res = caller(**kwargs)
    if isinstance(res, tuple) and len(res) == 4:
        return bool(res[0]), (res[1] if isinstance(res[1], dict) else {}), str(res[2] or ""), str(res[3] or "")
    if isinstance(res, tuple) and len(res) == 3:
        return bool(res[0]), (res[1] if isinstance(res[1], dict) else {}), str(res[2] or ""), ""
    return False, {}, "invalid_caller_return", ""


def plan_pdf_to_word_ai_1to1(
    pdf_path_or_bytes: Any,
    prompt: str = "",
    page_range: Optional[Sequence[int]] = None,
    gemini_caller: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    stop_event: Any = None,
    api_key: Optional[str] = None,
    half_renderer: Any = None,
    page_renderer: Any = None,
) -> Dict[str, Any]:
    """
    Renders PDF 1 page at a time (`~190 DPI`) and sends **EXACTLY 1 page per Gemini Vision call**.
    Sorts blocks strictly by `order_index`, inserts `page_break` between pages, and auto-splits
    into overlapping top/bottom halves on `MAX_TOKENS` or `>25%` digital text shortfall!
    """
    raw_pdf = _load_pdf_bytes(pdf_path_or_bytes)
    info = inspect_pdf(raw_pdf)
    total_pdf_pages = max(1, int(info["page_count"] or 1))
    hint_pages = list(page_range) if page_range else _aload.parse_page_range_from_prompt(prompt, max_pages=total_pdf_pages)
    target_pages = [p for p in hint_pages if 1 <= p <= total_pdf_pages] if hint_pages else list(range(1, total_pdf_pages + 1))

    ref_texts = _extract_page_texts_digital(raw_pdf, pages_1based=target_pages)
    ref_map = {p: (ref_texts[i] if i < len(ref_texts) else "") for i, p in enumerate(target_pages)}
    caller = gemini_caller or _da._call_gemini_rest_json_ex
    p_render = page_renderer or render_pdf_page_image
    h_render = half_renderer or render_pdf_page_half_images

    all_blocks: List[Dict[str, Any]] = []
    first_ps: Optional[Dict[str, Any]] = None
    filename_hint = "pdf_replica"
    if isinstance(pdf_path_or_bytes, str) and os.path.isfile(pdf_path_or_bytes):
        filename_hint = os.path.splitext(os.path.basename(pdf_path_or_bytes))[0]
    split_retries = 0
    max_tokens_hit = False

    def _call_single_image(img_bytes: bytes, label_txt: str, mime: str = "image/png") -> Tuple[bool, List[Dict[str, Any]], Dict[str, Any], str, str]:
        if stop_event is not None and bool(stop_event.is_set()):
            raise _ha.TaskAbortedError("Stopped by user")
        u_parts = [
            {"inlineData": {"mimeType": mime, "data": base64.b64encode(img_bytes).decode("ascii")}},
            {"text": f"[STRICT 1:1 PAGE — {label_txt}]\nCopy EVERYTHING verbatim top-to-bottom with order_index.\n{prompt}".strip()},
        ]
        try:
            ok_c, parsed_c, err_c, fr_c = _call_ex(
                caller,
                system_instruction=_PAGE_1TO1_SYSTEM_PROMPT,
                user_parts=u_parts,
                api_key=api_key,
                max_output_tokens=16384,
                temperature=0.0,
                timeout_sec=(6.0, 55.0),
                thinking_budget=1024,
            )
        except TypeError:
            ok_c, parsed_c, err_c, fr_c = _call_ex(
                caller,
                system_instruction=_PAGE_1TO1_SYSTEM_PROMPT,
                user_parts=u_parts,
                api_key=api_key,
                max_output_tokens=16384,
                temperature=0.0,
            )
        if not ok_c or not isinstance(parsed_c, dict):
            return False, [], {}, err_c, fr_c
        raw_ps = parsed_c.get("page_setup") if isinstance(parsed_c.get("page_setup"), dict) else {}
        if not raw_ps and isinstance(parsed_c.get("layout_spec"), dict):
            raw_ps = parsed_c["layout_spec"].get("page_setup") or {}
        raw_blks = list(parsed_c.get("blocks") or [])
        if not raw_blks and isinstance(parsed_c.get("layout_spec"), dict):
            raw_blks = list(parsed_c["layout_spec"].get("blocks") or [])
        return True, raw_blks, raw_ps, "", fr_c

    for p_idx, p_num in enumerate(target_pages):
        if stop_event is not None and bool(stop_event.is_set()):
            raise _ha.TaskAbortedError("Stopped by user")
        if progress_fn is not None:
            try:
                progress_fn(f"⏳ កំពុងនាំចូលទំព័រ {p_num}/{total_pdf_pages} (AI 1:1)...")
            except Exception:
                pass
        img_b, _iw, _ih = p_render(raw_pdf, p_num, dpi=DEFAULT_PDF_DPI, max_dim=DEFAULT_PDF_MAX_DIM, fmt="PNG")
        ok_p, blks, ps_p, err_p, fr_p = _call_single_image(img_b, f"ទំព័រ {p_num}/{total_pdf_pages}")

        # Completeness Guard: split into overlapping top/bottom halves on MAX_TOKENS or >25% shortfall!
        ref_len = len(re.sub(r"\s+", "", ref_map.get(p_num, "")))
        got_len = _blocks_text_len(blks)
        shortfall = (info["is_digital_unicode"] and ref_len >= 80 and got_len < int(ref_len * 0.75))
        need_split = (fr_p == "MAX_TOKENS" or "MAX_TOKENS" in err_p or shortfall or not ok_p)
        if need_split:
            if fr_p == "MAX_TOKENS" or "MAX_TOKENS" in err_p:
                max_tokens_hit = True
            try:
                top_png, bot_png = h_render(raw_pdf, p_num, dpi=DEFAULT_PDF_DPI, max_dim=DEFAULT_PDF_MAX_DIM)
                ok_t, b_top, ps_t, _et, _ft = _call_single_image(top_png, f"ទំព័រ {p_num} (ផ្នែកលើ)")
                ok_b, b_bot, _ps_b, _eb, _fb = _call_single_image(bot_png, f"ទំព័រ {p_num} (ផ្នែកក្រោម)")
                combined = (b_top if ok_t else []) + (b_bot if ok_b else [])
                if combined and (_blocks_text_len(combined) >= got_len or not ok_p):
                    blks = combined
                    if not ps_p:
                        ps_p = ps_t
                    ok_p = True
                    split_retries += 1
            except Exception:
                pass

        if not ok_p or not blks:
            continue

        if first_ps is None and ps_p:
            first_ps = ps_p
        # Strict top-to-bottom order_index sort inside each page
        ordered = _lsr.sort_blocks_by_order_index(blks)
        if p_idx > 0 and all_blocks:
            all_blocks.append({"kind": "page_break"})
        all_blocks.extend(ordered)

    if not all_blocks:
        return {"ok": False, "reply_kh": "⚠️ មិនអាចអានខ្លឹមសារ PDF បានទេ", "jobs": [], "error": "pdf_ai_empty"}

    # Preserve PDF orientation if not explicitly set
    ps_final = dict(first_ps or {})
    ps_final.setdefault("orientation", info["orientation"])
    ps_final.setdefault("paper_size", "A4")
    ps_final.setdefault("default_font_name", DEFAULT_KHMER_BODY_FONT)
    ps_final.setdefault("default_color_hex", "#000000")

    layout_spec = _lsr.normalize_layout_spec({"page_setup": ps_final, "blocks": all_blocks})
    stats = _lsr.count_layout_spec_stats(layout_spec)
    meta = {
        "attachment_mode": "replica",
        "import_mode": "ai_1to1",
        "pages_read": len(target_pages),
        "pages_total": total_pdf_pages,
        "paragraphs": stats["paragraphs"] + stats["headings"],
        "tables": stats["tables"] + stats["signature_grids"],
        "placeholders": stats["placeholders"],
        "unclear_count": stats["unclear_count"],
        "split_retries": split_retries,
        "max_tokens_hit": max_tokens_hit,
    }
    return {
        "ok": True,
        "reply_kh": (
            f"បានចម្លង PDF 1:1 — ទំព័រ {meta['pages_read']}/{meta['pages_total']} · "
            f"កថាខណ្ឌ {meta['paragraphs']} · តារាង {meta['tables']}"
        ),
        "meta": meta,
        "jobs": [{
            "app": "word",
            "action": "word_create_rich",
            "filename": _op.sanitize_office_filename(filename_hint, default_stem="pdf_replica", ext=".docx"),
            "spec": {"title": "", "layout_spec": layout_spec, "replica_meta": meta},
        }],
        "error": "",
    }


# ---------------------------------------------------------------------------
# PDF-to-Excel Importer (`pdfplumber` Digital + 1-Page Vision Fallback)
# ---------------------------------------------------------------------------

def extract_pdf_tables_digital(raw_bytes: bytes, pages_1based: Optional[Sequence[int]] = None) -> List[Dict[str, Any]]:
    """Extracts structured tables from digital Unicode PDFs via `pdfplumber`."""
    out: List[Dict[str, Any]] = []
    try:
        import pdfplumber  # type: ignore
        with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
            total = len(pdf.pages)
            targets = [p for p in (pages_1based or range(1, total + 1)) if 1 <= p <= total]
            for p_num in targets:
                pg = pdf.pages[p_num - 1]
                tbls = pg.extract_tables() or []
                for t_idx, raw_t in enumerate(tbls, start=1):
                    cleaned = [[_nfc(c).strip() if c is not None else "" for c in row] for row in raw_t if row]
                    if len(cleaned) < 2:
                        continue
                    joined = " ".join(" ".join(r) for r in cleaned[:3])
                    if _aload.detect_limon_or_garbage_text(joined):
                        continue
                    out.append({
                        "name": f"Page_{p_num}" if len(tbls) == 1 else f"P{p_num}_T{t_idx}",
                        "page": p_num,
                        "headers": cleaned[0],
                        "rows": cleaned[1:],
                        "merged_ranges": [],
                        "borders": True,
                        "header_bg_hex": "#1E3A8A",
                    })
    except Exception:
        return []
    return out


_EXCEL_PAGE_SYSTEM_PROMPT = (
    "You are DARA PDF-to-EXCEL TABLE EXTRACTOR.\n"
    "Extract ALL tables visible on this PDF page accurately into STRICT JSON:\n"
    '{"tables": [{"name": "Page_1", "headers": ["..."], "rows": [["..."]], '
    '"merged_ranges": ["A1:C1"], "formulas": {"E2": "=C2*D2"}, '
    '"summary_row": {"label": "សរុប", "formulas": {"E10": "=SUM(E2:E9)"}}, '
    '"header_bg_hex": "#1E3A8A", "number_formats": {"E": "#,##0.00"}}]}\n'
    "Preserve exact row/column order, Khmer Unicode text, numbers, and use dynamic formulas (=SUM, =AVERAGE, =C{r}*D{r}) for totals!"
)


def plan_pdf_to_excel(
    pdf_path_or_bytes: Any,
    prompt: str = "",
    page_range: Optional[Sequence[int]] = None,
    gemini_caller: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    stop_event: Any = None,
    api_key: Optional[str] = None,
    page_renderer: Any = None,
) -> Dict[str, Any]:
    """
    Extracts tables from PDF into multi-sheet Excel spec:
      1. Digital Unicode PDF -> `pdfplumber` tables (instant, lossless!).
      2. Scanned/Limon or no digital tables -> 1-page-at-a-time Gemini Vision JSON!
    Merges consecutive pages with identical headers into the same sheet cleanly.
    """
    raw_pdf = _load_pdf_bytes(pdf_path_or_bytes)
    info = inspect_pdf(raw_pdf)
    total_pg = max(1, int(info["page_count"] or 1))
    hint_pages = list(page_range) if page_range else _aload.parse_page_range_from_prompt(prompt, max_pages=total_pg)
    targets = [p for p in hint_pages if 1 <= p <= total_pg] if hint_pages else list(range(1, total_pg + 1))

    extracted: List[Dict[str, Any]] = []
    source_mode = "pdfplumber"
    if info["is_digital_unicode"]:
        extracted = extract_pdf_tables_digital(raw_pdf, pages_1based=targets)

    if not extracted:
        source_mode = "ai_vision"
        caller = gemini_caller or _da._call_gemini_rest_json_ex
        p_render = page_renderer or render_pdf_page_image
        for p_num in targets:
            if stop_event is not None and bool(stop_event.is_set()):
                raise _ha.TaskAbortedError("Stopped by user")
            if progress_fn is not None:
                try:
                    progress_fn(f"⏳ កំពុងទាញតារាង Excel ពីទំព័រ {p_num}/{total_pg}...")
                except Exception:
                    pass
            img_b, _w, _h = p_render(raw_pdf, p_num, dpi=DEFAULT_PDF_DPI, max_dim=DEFAULT_PDF_MAX_DIM, fmt="PNG")
            u_parts = [
                {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(img_b).decode("ascii")}},
                {"text": f"Extract all tables on PDF page {p_num}/{total_pg}.\n{prompt}".strip()},
            ]
            ok_x, parsed_x, _ex, _fx = _call_ex(
                caller,
                system_instruction=_EXCEL_PAGE_SYSTEM_PROMPT,
                user_parts=u_parts,
                api_key=api_key,
                max_output_tokens=8192,
                temperature=0.0,
                timeout_sec=(6.0, 45.0),
                thinking_budget=1024,
            )
            if ok_x and isinstance(parsed_x, dict):
                for ti, tbl in enumerate(list(parsed_x.get("tables") or []), start=1):
                    if isinstance(tbl, dict) and (tbl.get("headers") or tbl.get("rows")):
                        tbl.setdefault("name", f"Page_{p_num}" if ti == 1 else f"P{p_num}_T{ti}")
                        extracted.append(tbl)

    if not extracted:
        return {"ok": False, "reply_kh": "⚠️ រកមិនឃើញតារាងក្នុង PDF នេះទេ", "sheets": [], "error": "no_tables"}

    # Merge consecutive tables with identical headers into one sheet!
    sheets: List[Dict[str, Any]] = []
    for tbl in extracted:
        hdrs = [_nfc(h).strip() for h in (tbl.get("headers") or [])]
        rows = [list(r) for r in (tbl.get("rows") or []) if isinstance(r, (list, tuple))]
        if sheets and hdrs and sheets[-1]["headers"] == hdrs and not tbl.get("merged_ranges"):
            sheets[-1]["rows"].extend(rows)
            continue
        sheet_name = re.sub(r"[:\\/?*\[\]]+", "_", _nfc(tbl.get("name") or f"Sheet{len(sheets)+1}"))[:31]
        sheets.append({
            "name": sheet_name or f"Sheet{len(sheets)+1}",
            "headers": hdrs,
            "rows": rows,
            "merged_ranges": list(tbl.get("merged_ranges") or []),
            "formulas": dict(tbl.get("formulas") or {}),
            "summary_row": tbl.get("summary_row") if isinstance(tbl.get("summary_row"), dict) else {},
            "column_formats": dict(tbl.get("number_formats") or tbl.get("column_formats") or {}),
            "header_bg_hex": str(tbl.get("header_bg_hex") or "#1E3A8A"),
            "borders": True,
        })

    return {
        "ok": True,
        "source_mode": source_mode,
        "sheets": sheets,
        "reply_kh": f"✅ បានទាញតារាង Excel ({len(sheets)} Sheet) ពី PDF ({source_mode})",
    }


def _estimate_khmer_col_width(values: Sequence[Any]) -> float:
    max_len = 8.0
    for v in values:
        s = str(v or "")
        # Khmer base chars often render slightly wider than ASCII
        kh = _count_khmer_chars(s)
        est = (len(s) - kh) * 1.05 + kh * 1.35 + 3.0
        if est > max_len:
            max_len = est
    return min(50.0, max(9.0, max_len))


def export_excel_sheets_openpyxl(sheets: Sequence[Dict[str, Any]], output_path: str) -> str:
    """Exports multi-sheet PDF tables to `.xlsx` via `openpyxl` (borders, fills, Khmer font, dynamic formulas!)."""
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    try:
        import office_bridge as _ob
    except ImportError:
        from pc_agent import office_bridge as _ob  # type: ignore

    wb = openpyxl.Workbook()
    default_ws = wb.active
    thin = Side(border_style="thin", color="000000")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for idx, sh in enumerate(sheets):
        ws = default_ws if idx == 0 else wb.create_sheet()
        ws.title = re.sub(r"[:\\/?*\[\]]+", "_", _nfc(sh.get("name") or f"Sheet{idx+1}"))[:31]
        hdrs = list(sh.get("headers") or [])
        raw_rows = list(sh.get("rows") or [])
        first_data_row = 2 if hdrs else 1
        rows = _ob.align_excel_row_formulas(raw_rows, first_data_row=first_data_row)
        n_c = max(len(hdrs), max((len(r) for r in rows), default=1))

        bg_hex = str(sh.get("header_bg_hex") or "#1E3A8A").lstrip("#")
        if len(bg_hex) != 6:
            bg_hex = "1E3A8A"
        hdr_fill = PatternFill(fill_type="solid", fgColor=bg_hex)
        hdr_font = Font(name=DEFAULT_KHMER_BODY_FONT, size=11, bold=True, color="FFFFFF")
        body_font = Font(name=DEFAULT_KHMER_BODY_FONT, size=11, color="000000")

        cur_r = 1
        if hdrs:
            for ci in range(1, n_c + 1):
                c = ws.cell(row=cur_r, column=ci, value=hdrs[ci - 1] if ci - 1 < len(hdrs) else "")
                c.font = hdr_font
                c.fill = hdr_fill
                c.border = border
                c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cur_r += 1

        for r_vals in rows:
            for ci in range(1, n_c + 1):
                val = r_vals[ci - 1] if ci - 1 < len(r_vals) else ""
                c = ws.cell(row=cur_r, column=ci, value=val)
                c.font = body_font
                c.border = border
                c.alignment = Alignment(horizontal="left" if isinstance(val, str) and not val.startswith("=") else "right", vertical="center")
            cur_r += 1

        # Explicit formulas + summary row
        for ref, expr in dict(sh.get("formulas") or {}).items():
            try:
                c = ws[str(ref)]
                c.value = str(expr)
                c.font = body_font
                c.border = border
            except Exception:
                pass
        sum_row = sh.get("summary_row") if isinstance(sh.get("summary_row"), dict) else {}
        if sum_row.get("formulas"):
            for ref, expr in dict(sum_row["formulas"]).items():
                try:
                    c = ws[str(ref)]
                    c.value = str(expr)
                    c.font = Font(name=DEFAULT_KHMER_BODY_FONT, size=11, bold=True, color="000000")
                    c.border = border
                except Exception:
                    pass

        for m_rng in list(sh.get("merged_ranges") or []):
            try:
                ws.merge_cells(str(m_rng))
            except Exception:
                pass

        for ci in range(1, n_c + 1):
            col_let = openpyxl.utils.get_column_letter(ci)
            col_vals = ([hdrs[ci - 1]] if ci - 1 < len(hdrs) else []) + [r[ci - 1] for r in rows if ci - 1 < len(r)]
            ws.column_dimensions[col_let].width = _estimate_khmer_col_width(col_vals)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    wb.save(output_path)
    return output_path


def export_excel_sheets_com(
    sheets: Sequence[Dict[str, Any]],
    com_app: Any = None,
    mode: str = "fast",
    stop_event: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    output_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Exports multi-sheet tables to Excel via COM (`ScreenUpdating` restored in `finally:`)."""
    try:
        import office_bridge as _ob
    except ImportError:
        from pc_agent import office_bridge as _ob  # type: ignore

    wb = com_app.Workbooks.Add()
    with _ob._suspend_screen_updating(com_app, suspend=(mode == "fast")):
        for idx, sh in enumerate(sheets):
            if stop_event is not None and bool(stop_event.is_set()):
                raise _ha.TaskAbortedError("Stopped by user")
            ws = wb.Sheets(1) if idx == 0 else wb.Sheets.Add()
            try:
                ws.Name = re.sub(r"[:\\/?*\[\]]+", "_", _nfc(sh.get("name") or f"Sheet{idx+1}"))[:31]
            except Exception:
                pass
            if progress_fn is not None:
                try:
                    progress_fn(f"📗 Excel: កំពុងបង្កើត Sheet {idx+1}/{len(sheets)} ({ws.Name})...")
                except Exception:
                    pass
            hdrs = list(sh.get("headers") or [])
            raw_rows = list(sh.get("rows") or [])
            rows = _ob.align_excel_row_formulas(raw_rows, first_data_row=(2 if hdrs else 1))
            n_c = max(len(hdrs), max((len(r) for r in rows), default=1))
            cur_r = 1
            if hdrs:
                hdr_rng = ws.Range(ws.Cells(1, 1), ws.Cells(1, n_c))
                hdr_rng.Value = (tuple(hdrs + [""] * (n_c - len(hdrs))),)
                try:
                    hdr_rng.Font.Name = DEFAULT_KHMER_BODY_FONT
                    hdr_rng.Font.Bold = True
                    hdr_rng.Interior.Color = _lsr.hex_to_com_bgr(sh.get("header_bg_hex") or "#1E3A8A")
                    hdr_rng.Font.Color = _lsr.rgb_to_com_bgr((255, 255, 255))
                except Exception:
                    pass
                cur_r = 2
            if rows:
                data_rng = ws.Range(ws.Cells(cur_r, 1), ws.Cells(cur_r + len(rows) - 1, n_c))
                matrix = tuple(tuple(r[j] if j < len(r) else "" for j in range(n_c)) for r in rows)
                if any(isinstance(v, str) and v.startswith("=") for r in rows for v in r):
                    data_rng.Formula = matrix
                else:
                    data_rng.Value = matrix
                try:
                    data_rng.Font.Name = DEFAULT_KHMER_BODY_FONT
                except Exception:
                    pass
            for ref, expr in dict(sh.get("formulas") or {}).items():
                try:
                    ws.Range(str(ref)).Formula = str(expr)
                except Exception:
                    pass
            sum_row = sh.get("summary_row") if isinstance(sh.get("summary_row"), dict) else {}
            for ref, expr in dict(sum_row.get("formulas") or {}).items():
                try:
                    ws.Range(str(ref)).Formula = str(expr)
                    ws.Range(str(ref)).Font.Bold = True
                except Exception:
                    pass
            _lsr.apply_excel_layout_spec(ws, sh)
            try:
                ws.Columns.AutoFit()
            except Exception:
                pass
    wb_name = _nfc(getattr(wb, "Name", "") or "Book1")
    return {"ok": True, "doc_name": wb_name, "sheets": len(sheets), "result": f"✅ បាននាំចូលតារាង PDF ({len(sheets)} Sheet) ចូល {wb_name}"}


# ---------------------------------------------------------------------------
# PDF-to-PowerPoint Importer (Image Slides 1:1 + Editable Ratio Slides)
# ---------------------------------------------------------------------------

def import_pdf_to_ppt_image_slides(
    pdf_path_or_bytes: Any,
    page_range: Optional[Sequence[int]] = None,
    com_app: Any = None,
    output_path: Optional[str] = None,
    include_notes: bool = True,
    stop_event: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    dpi: int = DEFAULT_PDF_DPI,
) -> Dict[str, Any]:
    """
    Converts each PDF page into a crisp full-bleed PowerPoint slide matching the EXACT
    original PDF aspect ratio (`SlideWidth` / `SlideHeight`, portrait OR landscape — ZERO stretching!)
    and optionally populates Speaker Notes with extracted Unicode text.
    """
    raw_pdf = _load_pdf_bytes(pdf_path_or_bytes)
    info = inspect_pdf(raw_pdf)
    total_pg = max(1, int(info["page_count"] or 1))
    targets = [p for p in (page_range or range(1, total_pg + 1)) if 1 <= p <= total_pg]
    notes_list = _extract_page_texts_digital(raw_pdf, pages_1based=targets) if include_notes else []

    # Exact aspect-ratio slide dimensions (keep standard 10in / 720pt on shorter/longer side)
    pw_pt = float(info["width_pt"] or 595.0)
    ph_pt = float(info["height_pt"] or 842.0)
    if pw_pt >= ph_pt:
        slide_w_pt = 960.0
        slide_h_pt = round(960.0 * (ph_pt / pw_pt), 2)
    else:
        slide_h_pt = 720.0
        slide_w_pt = round(720.0 * (pw_pt / ph_pt), 2)

    tmp_files: List[str] = []
    try:
        if com_app is not None:
            prs = com_app.Presentations.Add()
            try:
                prs.PageSetup.SlideWidth = slide_w_pt
                prs.PageSetup.SlideHeight = slide_h_pt
            except Exception:
                pass
            for idx, p_num in enumerate(targets, start=1):
                if stop_event is not None and bool(stop_event.is_set()):
                    raise _ha.TaskAbortedError("Stopped by user")
                if progress_fn is not None:
                    try:
                        progress_fn(f"📙 PowerPoint: កំពុងបញ្ចូលទំព័រ {p_num}/{total_pg}...")
                    except Exception:
                        pass
                png_b, _iw, _ih = render_pdf_page_image(raw_pdf, p_num, dpi=dpi, max_dim=DEFAULT_PDF_MAX_DIM, fmt="PNG")
                tf = os.path.join(tempfile.gettempdir(), f"dara_pdf_sl_{os.getpid()}_{p_num}.png")
                with open(tf, "wb") as fh:
                    fh.write(png_b)
                tmp_files.append(tf)
                sl = prs.Slides.Add(idx, 12)  # ppLayoutBlank = 12
                sl.Shapes.AddPicture(tf, LinkToFile=False, SaveWithDocument=True, Left=0, Top=0, Width=slide_w_pt, Height=slide_h_pt)
                if include_notes and (idx - 1) < len(notes_list) and notes_list[idx - 1].strip():
                    try:
                        sl.NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text = notes_list[idx - 1].strip()
                    except Exception:
                        pass
            prs_name = _nfc(getattr(prs, "Name", "") or "Presentation1")
            return {
                "ok": True,
                "route": "ppt_image_slides",
                "doc_name": prs_name,
                "slides": len(targets),
                "slide_width_pt": slide_w_pt,
                "slide_height_pt": slide_h_pt,
                "result": f"✅ បាននាំចូល PDF ជា {len(targets)} ស្លាយរូបភាព 1:1 ({prs_name})",
            }

        # Headless / python-pptx path
        from pptx import Presentation
        from pptx.util import Pt

        prs = Presentation()
        prs.slide_width = Pt(slide_w_pt)
        prs.slide_height = Pt(slide_h_pt)
        blank_layout = prs.slide_layouts[6] if len(prs.slide_layouts) > 6 else prs.slide_layouts[-1]
        for idx, p_num in enumerate(targets, start=1):
            if stop_event is not None and bool(stop_event.is_set()):
                raise _ha.TaskAbortedError("Stopped by user")
            png_b, _iw, _ih = render_pdf_page_image(raw_pdf, p_num, dpi=dpi, max_dim=DEFAULT_PDF_MAX_DIM, fmt="PNG")
            sl = prs.slides.add_slide(blank_layout)
            sl.shapes.add_picture(io.BytesIO(png_b), Pt(0), Pt(0), width=Pt(slide_w_pt), height=Pt(slide_h_pt))
            if include_notes and (idx - 1) < len(notes_list) and notes_list[idx - 1].strip():
                try:
                    sl.notes_slide.notes_text_frame.text = notes_list[idx - 1].strip()
                except Exception:
                    pass
        out_fp = output_path or _op.ensure_unique_path(os.path.join(_op.get_default_output_folder(), "pdf_slides.pptx"))
        os.makedirs(os.path.dirname(os.path.abspath(out_fp)), exist_ok=True)
        prs.save(out_fp)
        return {
            "ok": True,
            "route": "ppt_image_slides",
            "filepath": out_fp,
            "doc_name": os.path.basename(out_fp),
            "slides": len(targets),
            "slide_width_pt": slide_w_pt,
            "slide_height_pt": slide_h_pt,
            "result": f"✅ បាននាំចូល PDF ជា {len(targets)} ស្លាយរូបភាព 1:1 ({os.path.basename(out_fp)})",
        }
    finally:
        for tf in tmp_files:
            try:
                if os.path.exists(tf):
                    os.remove(tf)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Unified PDF-to-PowerPoint Entrypoint (ZERO Wikimedia, ZERO Silent Fallback!)
# ---------------------------------------------------------------------------

def import_pdf_to_powerpoint(
    pdf_path_or_bytes: Any,
    mode: str = "exact_image",
    page_range: Optional[Sequence[int]] = None,
    prompt: str = "",
    com_app: Any = None,
    output_path: Optional[str] = None,
    gemini_caller: Any = None,
    stop_event: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    page_renderer: Any = None,
) -> Dict[str, Any]:
    """
    Strict PDF-to-PowerPoint importer with **hard Wikimedia block** and **zero silent fallback**:
      - `mode='exact_image'` (DEFAULT): 1 PDF page = 1 full-bleed PNG slide matching PDF aspect ratio.
      - `mode='ai_editable'`: 1 PNG page = 1 Gemini Vision call + real cropped `image_boxes` from PDF!
    """
    norm_mode = "ai_editable" if str(mode or "exact_image").strip().lower() in ("ai_editable", "ppt_editable", "editable") else "exact_image"
    renderer = detect_available_renderer()
    if renderer == "none" and page_renderer is None:
        err_msg = "❌ មិនអាចអាន/Render PDF បាន៖ ខ្វះ pypdfium2 ឬ PyMuPDF"
        _emit_pdf_log("ppt", norm_mode, 0, renderer, False, err=err_msg)
        return {"ok": False, "route": norm_mode, "error": err_msg}

    if norm_mode == "ai_editable":
        ep = plan_pdf_to_ppt_editable(
            pdf_path_or_bytes,
            prompt=prompt,
            page_range=page_range,
            gemini_caller=gemini_caller,
            progress_fn=progress_fn,
            stop_event=stop_event,
            page_renderer=page_renderer,
        )
        if not ep.get("ok"):
            err_msg = str(ep.get("error") or "❌ មិនអាចបម្លែង PDF ជាស្លាយកែអត្ថបទបានទេ")
            _emit_pdf_log("ppt", norm_mode, 0, renderer, False, err=err_msg)
            return {"ok": False, "route": norm_mode, "error": err_msg}
        if com_app is None:
            _emit_pdf_log("ppt", norm_mode, len(ep["slides"]), renderer, True)
            return ep
        res_e = render_ppt_editable_com(
            ep["slides"],
            com_app,
            slide_width_pt=ep["slide_width_pt"],
            slide_height_pt=ep["slide_height_pt"],
            stop_event=stop_event,
        )
        _emit_pdf_log("ppt", norm_mode, len(ep["slides"]), renderer, bool(res_e.get("ok")))
        return res_e

    res_i = import_pdf_to_ppt_image_slides(
        pdf_path_or_bytes,
        page_range=page_range,
        com_app=com_app,
        output_path=output_path,
        include_notes=False,  # Zero AI-generated overlay on exact visual PDF slides!
        stop_event=stop_event,
        progress_fn=progress_fn,
    )
    _emit_pdf_log("ppt", "exact_image", int(res_i.get("slides") or 0), renderer, bool(res_i.get("ok")), err=str(res_i.get("error") or ""))
    return res_i


_PPT_EDITABLE_PAGE_PROMPT = (
    "You are DARA PDF-to-EDITABLE-POWERPOINT ARCHITECT.\n"
    "Convert this single PDF page PNG into positioned editable slide elements using ratio coordinates (0..100):\n"
    '{"bg_hex": "#FFFFFF", "notes": "Speaker notes in Khmer", '
    '"image_boxes": [{"x_pct": 10, "y_pct": 30, "w_pct": 35, "h_pct": 40}], '
    '"elements": [{"kind": "textbox|table", "x_pct": 5, "y_pct": 5, "w_pct": 90, "h_pct": 12, '
    '"text": "...", "font_name": "Khmer OS Battambang", "font_size_pt": 18, "bold": true, '
    '"color_hex": "#000000", "align": "left|center|right", '
    '"headers": [], "rows": []}]}\n'
    "Return EXACT verbatim Khmer/English text, tables, colors, and bounding boxes for real photos/logos in `image_boxes`! "
    "NEVER invent topics or fetch external images!"
)


def plan_pdf_to_ppt_editable(
    pdf_path_or_bytes: Any,
    prompt: str = "",
    page_range: Optional[Sequence[int]] = None,
    gemini_caller: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    stop_event: Any = None,
    api_key: Optional[str] = None,
    page_renderer: Any = None,
) -> Dict[str, Any]:
    """1 PDF page = 1 Gemini Vision call returning ratio-positioned editable slide specs."""
    raw_pdf = _load_pdf_bytes(pdf_path_or_bytes)
    info = inspect_pdf(raw_pdf)
    total_pg = max(1, int(info["page_count"] or 1))
    targets = [p for p in (page_range or range(1, total_pg + 1)) if 1 <= p <= total_pg]
    caller = gemini_caller or _da._call_gemini_rest_json_ex
    p_render = page_renderer or render_pdf_page_image

    pw_pt, ph_pt = float(info["width_pt"] or 960.0), float(info["height_pt"] or 540.0)
    slide_w = 960.0 if pw_pt >= ph_pt else round(720.0 * (pw_pt / ph_pt), 2)
    slide_h = round(960.0 * (ph_pt / pw_pt), 2) if pw_pt >= ph_pt else 720.0

    slides_out: List[Dict[str, Any]] = []
    for p_num in targets:
        if stop_event is not None and bool(stop_event.is_set()):
            raise _ha.TaskAbortedError("Stopped by user")
        if progress_fn is not None:
            try:
                progress_fn(f"✏️ PowerPoint: កំពុងបម្លែងទំព័រ {p_num}/{total_pg} ជាស្លាយកែបាន...")
            except Exception:
                pass
        img_b, _w, _h = p_render(raw_pdf, p_num, dpi=DEFAULT_PDF_DPI, max_dim=DEFAULT_PDF_MAX_DIM, fmt="PNG")
        u_parts = [
            {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(img_b).decode("ascii")}},
            {"text": f"Convert PDF page {p_num}/{total_pg} into editable PowerPoint elements.\n{prompt}".strip()},
        ]
        ok_p, parsed_p, _ep, _fp = _call_ex(
            caller,
            system_instruction=_PPT_EDITABLE_PAGE_PROMPT,
            user_parts=u_parts,
            api_key=api_key,
            max_output_tokens=8192,
            temperature=0.05,
            timeout_sec=(6.0, 45.0),
            thinking_budget=1024,
        )
        if ok_p and isinstance(parsed_p, dict):
            cropped_imgs: List[Dict[str, Any]] = []
            for b_box in list(parsed_p.get("image_boxes") or []):
                if isinstance(b_box, dict):
                    cb = crop_box_from_png(img_b, b_box)
                    if cb:
                        cropped_imgs.append({
                            "x_pct": float(b_box.get("x_pct", 5)),
                            "y_pct": float(b_box.get("y_pct", 5)),
                            "w_pct": float(b_box.get("w_pct", 30)),
                            "h_pct": float(b_box.get("h_pct", 30)),
                            "png_bytes": cb,
                        })
            slides_out.append({
                "page": p_num,
                "bg_hex": str(parsed_p.get("bg_hex") or "#FFFFFF"),
                "notes": _nfc(parsed_p.get("notes") or ""),
                "elements": list(parsed_p.get("elements") or []),
                "cropped_images": cropped_imgs,
            })
    return {
        "ok": bool(slides_out),
        "slide_width_pt": slide_w,
        "slide_height_pt": slide_h,
        "slides": slides_out,
        "reply_kh": f"✅ បានបម្លែង PDF ជា {len(slides_out)} ស្លាយអាចកែអត្ថបទបាន",
    }


def render_ppt_editable_com(
    slides_spec: Sequence[Dict[str, Any]],
    com_app: Any,
    slide_width_pt: float = 960.0,
    slide_height_pt: float = 540.0,
    stop_event: Any = None,
) -> Dict[str, Any]:
    """Renders ratio-positioned editable slides over PowerPoint COM with `apply_ppt_font` (`NameComplexScript`)."""
    prs = com_app.Presentations.Add()
    try:
        prs.PageSetup.SlideWidth = float(slide_width_pt)
        prs.PageSetup.SlideHeight = float(slide_height_pt)
    except Exception:
        pass
    tmp_crop_files: List[str] = []
    try:
        for idx, sl_data in enumerate(slides_spec, start=1):
            if stop_event is not None and bool(stop_event.is_set()):
                raise _ha.TaskAbortedError("Stopped by user")
            sl = prs.Slides.Add(idx, 12)  # ppLayoutBlank
            # Insert real cropped images directly from original PDF page PNG (ZERO Wikimedia!)
            for c_idx, c_img in enumerate(list(sl_data.get("cropped_images") or [])):
                png_b = c_img.get("png_bytes")
                if not png_b:
                    continue
                tf_c = os.path.join(tempfile.gettempdir(), f"dara_pdf_crop_{os.getpid()}_{idx}_{c_idx}.png")
                with open(tf_c, "wb") as fh:
                    fh.write(png_b)
                tmp_crop_files.append(tf_c)
                c_left = float(c_img.get("x_pct", 5)) / 100.0 * slide_width_pt
                c_top = float(c_img.get("y_pct", 5)) / 100.0 * slide_height_pt
                c_w = max(24.0, float(c_img.get("w_pct", 30)) / 100.0 * slide_width_pt)
                c_h = max(24.0, float(c_img.get("h_pct", 30)) / 100.0 * slide_height_pt)
                try:
                    sl.Shapes.AddPicture(tf_c, LinkToFile=False, SaveWithDocument=True, Left=c_left, Top=c_top, Width=c_w, Height=c_h)
                except Exception:
                    pass
            for el in list(sl_data.get("elements") or []):
                if not isinstance(el, dict):
                    continue
                left = float(el.get("x_pct", 5)) / 100.0 * slide_width_pt
                top = float(el.get("y_pct", 5)) / 100.0 * slide_height_pt
                width = max(40.0, float(el.get("w_pct", 90)) / 100.0 * slide_width_pt)
                height = max(20.0, float(el.get("h_pct", 12)) / 100.0 * slide_height_pt)
                kind = str(el.get("kind") or "textbox").lower()
                if kind == "table":
                    hdrs = list(el.get("headers") or [])
                    rows = ([hdrs] if hdrs else []) + list(el.get("rows") or [])
                    if not rows:
                        continue
                    nc = max(len(r) for r in rows)
                    tbl = sl.Shapes.AddTable(len(rows), nc, left, top, width, height).Table
                    for ri, rv in enumerate(rows, start=1):
                        for ci in range(1, nc + 1):
                            val = _nfc(rv[ci - 1]) if ci - 1 < len(rv) else ""
                            tr = tbl.Cell(ri, ci).Shape.TextFrame.TextRange
                            tr.Text = val
                            apply_ppt_font(
                                tr.Font,
                                str(el.get("font_name") or DEFAULT_KHMER_BODY_FONT),
                                size_pt=float(el.get("font_size_pt") or 12),
                                bold=(bool(hdrs) and ri == 1),
                                color_rgb=_lsr.parse_hex_rgb(el.get("color_hex"), default=(0, 0, 0)),
                            )
                else:
                    shp = sl.Shapes.AddTextbox(1, left, top, width, height)
                    tr = shp.TextFrame.TextRange
                    tr.Text = _nfc(el.get("text") or "")
                    apply_ppt_font(
                        tr.Font,
                        str(el.get("font_name") or (DEFAULT_KHMER_HEADING_FONT if el.get("bold") else DEFAULT_KHMER_BODY_FONT)),
                        size_pt=float(el.get("font_size_pt") or 16),
                        bold=bool(el.get("bold", False)),
                        color_rgb=_lsr.parse_hex_rgb(el.get("color_hex"), default=(0, 0, 0)),
                    )
            if sl_data.get("notes"):
                try:
                    sl.NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text = _nfc(sl_data["notes"])
                except Exception:
                    pass
    finally:
        for tf_c in tmp_crop_files:
            try:
                if os.path.exists(tf_c):
                    os.remove(tf_c)
            except Exception:
                pass
    prs_name = _nfc(getattr(prs, "Name", "") or "Presentation1")
    return {"ok": True, "route": "ppt_editable_slides", "doc_name": prs_name, "slides": len(slides_spec)}

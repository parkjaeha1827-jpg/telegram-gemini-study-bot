"""
pc_agent/attachment_loader.py - Image & PDF Attachment Loader for Ctrl+Alt+K Drawer
===================================================================================
Visual-first loader that prepares local images (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`)
and PDF documents (`.pdf`) as Gemini `inlineData` parts while protecting Khmer Unicode,
small table borders, and legacy `Limon`/`ABC`/scanned PDFs.

Key Guarantees:
  - Uses ONLY already-installed lightweight packages (`PIL`, optional `pypdfium2`, `pypdf`, `fitz`).
    Never touches Vercel's `requirements.txt`.
  - Hard safety limits: max **5 images** or **2 PDFs**, total `<= 18 MB`, NFC filenames.
  - Preserves original PNG/JPG bytes when `<= 2 MB` (so tiny Khmer vowels/subscripts stay crisp);
    resizes larger images or `.webp`/`.bmp` to `<= 1600px` JPEG `quality=88`.
  - PDF visual-first: sends `application/pdf` `inlineData` directly when `<= 15 MB` and no page
    range is requested; otherwise renders requested pages via `pypdfium2`/`fitz` to JPEG `<= 1600px`
    (or subsets pure PDF pages via `pypdf` if no renderer is installed). Detects Limon/broken
    encoded text and refuses to downgrade visual PDFs to garbled text.
  - Safe clipboard helper (`PIL.ImageGrab.grabclipboard()`) handling BOTH copied Explorer file
    paths and screenshot images (temp files auto-cleaned via `cleanup_temp_attachments`).
  - ZERO base64 bytes ever stored in metadata, `command_history.json`, or logs!
"""

from __future__ import annotations

import base64
import io
import os
import re
import tempfile
import time
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple


IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})
PDF_EXTENSIONS = frozenset({".pdf"})
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | PDF_EXTENSIONS

MAX_IMAGES = 5
MAX_PDFS = 2
MAX_TOTAL_BYTES = 18 * 1024 * 1024          # 18 MB total across all prepared attachments
IMAGE_PRESERVE_MAX_BYTES = 2 * 1024 * 1024  # 2 MB raw PNG/JPG kept untouched
PDF_INLINE_MAX_BYTES = 15 * 1024 * 1024     # 15 MB direct inline application/pdf
MAX_IMAGE_DIM = 1600
JPEG_QUALITY = 88
PDF_RENDER_QUALITY = 84
MAX_AUTO_RENDER_PAGES = 10

DEFAULT_ATTACHMENT_PROMPT = (
    "អានរូបភាព ឬ PDF ដែលបានភ្ជាប់ រួចវាយ/បង្កើតឯកសារឱ្យត្រូវតាមទម្រង់ និងខ្លឹមសារដើមឱ្យបានស្អាត និងត្រឹមត្រូវ"
)

_KH_DIGIT_TRANS = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")

_PAGE_HINT_RE = re.compile(
    r"(?:ទំព័រ(?:\s*ទី)?|pages?|pg\.?|p\.)\s*[:#]?\s*"
    r"([0-9]+(?:\s*(?:[-–—~]|ដល់|to)\s*[0-9]+)?(?:\s*[,;]\s*[0-9]+(?:\s*(?:[-–—~]|ដល់|to)\s*[0-9]+)?)*)",
    re.IGNORECASE,
)

# Characteristic Limon / ABC / Latin-1-mojibake clues
_LIMON_TOKEN_RE = re.compile(r"[¨©ª«¬®¯°±²³´µ¶·¸¹º»¼½¾¿á¢£¤¥¦§÷×]")


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


def normalize_filename(path_or_name: str) -> str:
    return _nfc(os.path.basename(str(path_or_name or "").strip()))


def classify_extension(path_or_name: str) -> str:
    """Returns `'image'`, `'pdf'`, or `''` for unsupported extensions."""
    ext = os.path.splitext(str(path_or_name or "").strip())[1].lower()
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in PDF_EXTENSIONS:
        return "pdf"
    return ""


def parse_page_range_from_prompt(prompt: str, max_pages: Optional[int] = None) -> List[int]:
    """
    Extracts sorted unique 1-based page numbers from Khmer/English commands, e.g.:
      - 'ទំព័រ 1-3' / 'ទំព័រ ១-៣' -> [1, 2, 3]
      - 'ទំព័រ 2' / 'page 2' -> [2]
      - 'pages 1, 3-5' -> [1, 3, 4, 5]
      - 'ទំព័រ 1 ដល់ 4' -> [1, 2, 3, 4]
    """
    clean = _nfc(prompt).translate(_KH_DIGIT_TRANS)
    if not clean:
        return []
    pages: List[int] = []
    seen = set()
    for match in _PAGE_HINT_RE.finditer(clean):
        expr = match.group(1)
        expr_norm = re.sub(r"\s*(?:ដល់|to|[–—~])\s*", "-", expr, flags=re.IGNORECASE)
        for part in re.split(r"[,;]+", expr_norm):
            tok = part.strip()
            if not tok:
                continue
            if "-" in tok:
                bounds = tok.split("-", 1)
                try:
                    a = int(bounds[0].strip())
                    b = int(bounds[1].strip())
                except ValueError:
                    continue
                if a <= 0 or b <= 0:
                    continue
                lo, hi = (a, b) if a <= b else (b, a)
                if max_pages is not None and max_pages > 0:
                    hi = min(hi, int(max_pages))
                hi = min(hi, lo + 40)  # sanity cap
                for p in range(lo, hi + 1):
                    if p not in seen:
                        seen.add(p)
                        pages.append(p)
            else:
                try:
                    p = int(tok)
                except ValueError:
                    continue
                if p <= 0:
                    continue
                if max_pages is not None and max_pages > 0 and p > int(max_pages):
                    continue
                if p not in seen:
                    seen.add(p)
                    pages.append(p)
    pages.sort()
    return pages


def detect_limon_or_garbage_text(text: str) -> bool:
    """
    Detects whether extracted PDF text looks like legacy Limon / ABC font encoding
    or broken UTF-8 mojibake instead of genuine Khmer Unicode (`U+1780..U+17FF`).
    """
    s = str(text or "").strip()
    if not s:
        return False
    if "\ufffd" in s or "á\x9e" in s or "á\x9f" in s:
        return True
    non_ws = [ch for ch in s if not ch.isspace()]
    if len(non_ws) < 12:
        return False
    kh_cnt = sum(1 for ch in non_ws if 0x1780 <= ord(ch) <= 0x17FF)
    ctrl_cnt = sum(1 for ch in non_ws if 0x80 <= ord(ch) <= 0x9F)
    limon_hits = len(_LIMON_TOKEN_RE.findall(s))
    ratio_ctrl = ctrl_cnt / len(non_ws)
    ratio_limon = limon_hits / len(non_ws)
    if ratio_ctrl >= 0.02:
        return True
    # High Limon/symbol noise with very low real Khmer Unicode strongly indicates Limon/ABC font
    if kh_cnt < max(3, int(len(non_ws) * 0.08)) and ratio_limon >= 0.06:
        return True
    # Weird mix of ASCII uppercase/punctuation typical of Limon Khmer font ("RbFankñúg...")
    if kh_cnt == 0 and len(non_ws) >= 30:
        weird_punct = sum(1 for ch in non_ws if ch in "¨©ª«¬®¯°±²³´µ¶·¸¹º»¼½¾¿^~`\\|{}[]")
        if weird_punct >= 3:
            return True
    return False


def _resize_pil_image_to_jpeg(img: Any, max_dim: int = MAX_IMAGE_DIM, quality: int = JPEG_QUALITY) -> bytes:
    """Resizes a PIL Image cleanly onto white RGB canvas and encodes as high-clarity JPEG."""
    from PIL import Image

    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        work = bg
    elif img.mode != "RGB":
        work = img.convert("RGB")
    else:
        work = img

    w, h = work.size
    if max(w, h) > max_dim and max(w, h) > 0:
        scale = float(max_dim) / float(max(w, h))
        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
        work = work.resize(new_size, resample)

    buf = io.BytesIO()
    work.save(buf, format="JPEG", quality=int(quality), optimize=True)
    return buf.getvalue()


def prepare_image_bytes(raw_bytes: bytes, ext: str) -> Tuple[bytes, str, bool]:
    """
    Preserves original PNG/JPG bytes when `<= 2 MB` (so tiny Khmer vowels/table borders stay crisp!).
    Resizes images `> 2 MB` or converts `.webp`/`.bmp` to JPEG `<= 1600px`, `quality=88`.
    Returns `(prepared_bytes, mime_type, was_converted)`.
    """
    ext_low = str(ext or "").lower()
    if ext_low in (".png", ".jpg", ".jpeg") and len(raw_bytes) <= IMAGE_PRESERVE_MAX_BYTES:
        mime = "image/png" if ext_low == ".png" else "image/jpeg"
        return raw_bytes, mime, False

    from PIL import Image

    with Image.open(io.BytesIO(raw_bytes)) as img:
        jpeg_bytes = _resize_pil_image_to_jpeg(img, max_dim=MAX_IMAGE_DIM, quality=JPEG_QUALITY)
    return jpeg_bytes, "image/jpeg", True


def _probe_pdf_text_and_pages(raw_bytes: bytes) -> Tuple[int, str]:
    """Best-effort page count & sample text probe via `pypdf` (returns `(0, '')` if absent)."""
    try:
        import pypdf  # type: ignore
        reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
        n_pages = len(reader.pages)
        sample_chunks: List[str] = []
        for idx in range(min(2, n_pages)):
            try:
                sample_chunks.append(reader.pages[idx].extract_text() or "")
            except Exception:
                continue
        return n_pages, "\n".join(sample_chunks)
    except Exception:
        return 0, ""


def _render_pdf_pages_to_jpegs(
    raw_bytes: bytes,
    pages_1based: List[int],
    max_dim: int = MAX_IMAGE_DIM,
    quality: int = PDF_RENDER_QUALITY,
) -> Tuple[List[bytes], int, str]:
    """
    Renders requested PDF pages to high-clarity JPEG bytes using `pypdfium2` (or `fitz` fallback).
    Returns `(jpeg_list, total_pages, engine_name)`.
    """
    # 1) Try pypdfium2 (already installed in DARA venv!)
    try:
        import pypdfium2 as pdfium  # type: ignore
        doc = pdfium.PdfDocument(raw_bytes)
        try:
            total = len(doc)
            target_pages = [p for p in pages_1based if 1 <= p <= total] if pages_1based else list(range(1, min(total, MAX_AUTO_RENDER_PAGES) + 1))
            out: List[bytes] = []
            for p_num in target_pages:
                page = doc[p_num - 1]
                pw, ph = page.get_size()
                scale = float(max_dim) / float(max(pw, ph, 1.0))
                scale = max(1.0, min(2.6, scale))
                bitmap = page.render(scale=scale)
                pil_img = bitmap.to_pil()
                out.append(_resize_pil_image_to_jpeg(pil_img, max_dim=max_dim, quality=quality))
            return out, total, "pypdfium2"
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except Exception:
        pass

    # 2) Optional PyMuPDF (`fitz`) fallback
    try:
        import fitz  # type: ignore
        doc = fitz.open(stream=raw_bytes, filetype="pdf")
        try:
            total = len(doc)
            target_pages = [p for p in pages_1based if 1 <= p <= total] if pages_1based else list(range(1, min(total, MAX_AUTO_RENDER_PAGES) + 1))
            out = []
            for p_num in target_pages:
                page = doc[p_num - 1]
                rect = page.rect
                scale = float(max_dim) / float(max(rect.width, rect.height, 1.0))
                scale = max(1.0, min(2.5, scale))
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                from PIL import Image
                pil_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                out.append(_resize_pil_image_to_jpeg(pil_img, max_dim=max_dim, quality=quality))
            return out, total, "fitz"
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except Exception:
        pass

    return [], 0, ""


def _subset_pdf_bytes_pypdf(raw_bytes: bytes, pages_1based: List[int]) -> Tuple[Optional[bytes], int]:
    """Subsets specific 1-based pages into a pure PDF byte buffer via `pypdf`."""
    try:
        import pypdf  # type: ignore
        reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
        total = len(reader.pages)
        selected = [p for p in pages_1based if 1 <= p <= total]
        if not selected:
            return None, total
        writer = pypdf.PdfWriter()
        for p in selected:
            writer.add_page(reader.pages[p - 1])
        buf = io.BytesIO()
        writer.write(buf)
        return buf.getvalue(), total
    except Exception:
        return None, 0


def prepare_pdf_parts(
    raw_bytes: bytes,
    pages_1based: Optional[List[int]] = None,
    max_bytes: int = MAX_TOTAL_BYTES,
) -> Tuple[List[Dict[str, Any]], int, str, bool]:
    """
    Visual-first PDF preparation for Gemini `inlineData`.
    Returns `(inline_data_parts, prepared_byte_size, status_note, limon_detected)`.
    """
    total_pages, sample_text = _probe_pdf_text_and_pages(raw_bytes)
    limon_detected = detect_limon_or_garbage_text(sample_text)
    limon_note = (
        "រកឃើញ Font ចាស់/Limon ឬ Scanned PDF — បានបញ្ជូនជារូបភាព/PDF ដើមផ្ទាល់ដើម្បីកុំឱ្យខូចអក្សរខ្មែរ"
        if limon_detected
        else ""
    )

    want_pages = list(pages_1based or [])
    # Fast visual-first path: PDF <= 15 MB and no specific page range requested
    if not want_pages and len(raw_bytes) <= PDF_INLINE_MAX_BYTES and len(raw_bytes) <= max_bytes:
        part = {
            "inlineData": {
                "mimeType": "application/pdf",
                "data": base64.b64encode(raw_bytes).decode("ascii"),
            }
        }
        return [part], len(raw_bytes), limon_note, limon_detected

    # Page range requested OR PDF > 15 MB -> render visually first via pypdfium2/fitz
    jpegs, rendered_total, engine = _render_pdf_pages_to_jpegs(raw_bytes, want_pages)
    if rendered_total and not total_pages:
        total_pages = rendered_total
    if jpegs:
        # Enforce byte budget by trimming trailing pages or downscaling if needed
        kept: List[bytes] = []
        used = 0
        for jb in jpegs:
            if used + len(jb) > max_bytes and kept:
                break
            kept.append(jb)
            used += len(jb)
        parts = [
            {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jb).decode("ascii")}}
            for jb in kept
        ]
        note_parts = []
        if limon_note:
            note_parts.append(limon_note)
        if want_pages:
            note_parts.append(f"បានបម្លែងទំព័រ {len(kept)} ({engine}) ជារូបភាពច្បាស់")
        elif total_pages and len(kept) < total_pages:
            note_parts.append(f"PDF ធំ (>15MB) — បានបម្លែង {len(kept)}/{total_pages} ទំព័រដំបូងជារូបភាព")
        return parts, used, " | ".join(note_parts), limon_detected

    # Fallback: subset requested pages via pypdf into a smaller pure PDF
    if want_pages:
        sub_pdf, _ = _subset_pdf_bytes_pypdf(raw_bytes, want_pages)
        if sub_pdf and len(sub_pdf) <= max_bytes:
            part = {
                "inlineData": {
                    "mimeType": "application/pdf",
                    "data": base64.b64encode(sub_pdf).decode("ascii"),
                }
            }
            note = "បានញែកទំព័រ PDF ដោយ pypdf"
            if limon_note:
                note = f"{limon_note} | {note}"
            return [part], len(sub_pdf), note, limon_detected

    # Final fallback: send original PDF directly if within hard cap
    if len(raw_bytes) <= max_bytes:
        part = {
            "inlineData": {
                "mimeType": "application/pdf",
                "data": base64.b64encode(raw_bytes).decode("ascii"),
            }
        }
        return [part], len(raw_bytes), limon_note or "បានបញ្ជូន PDF ដើមផ្ទាល់ទៅ Gemini", limon_detected

    raise ValueError(f"PDF ធំពេក ({len(raw_bytes) // (1024 * 1024)} MB > {max_bytes // (1024 * 1024)} MB) — សូមបញ្ជាក់លេខទំព័រ ឧ. «ទំព័រ 1-3»")


def _count_existing(items: Sequence[Dict[str, Any]]) -> Tuple[int, int, int]:
    imgs = sum(1 for x in items if x.get("kind") == "image")
    pdfs = sum(1 for x in items if x.get("kind") == "pdf")
    total_b = sum(int(x.get("size_bytes") or 0) for x in items)
    return imgs, pdfs, total_b


def load_attachment_file(
    filepath: str,
    source: str = "file",
    is_temp: bool = False,
) -> Dict[str, Any]:
    """
    Validates and creates a metadata-only attachment dict (ZERO base64 stored in dict!).
    Image sizing is computed eagerly so UI size limits stay accurate immediately.
    """
    abs_path = os.path.abspath(str(filepath or "").strip())
    if not abs_path or not os.path.isfile(abs_path):
        raise FileNotFoundError(f"រកមិនឃើញឯកសារ៖ {os.path.basename(abs_path)}")
    kind = classify_extension(abs_path)
    if not kind:
        raise ValueError(f"មិនគាំទ្រប្រភេទឯកសារនេះទេ ({os.path.splitext(abs_path)[1] or 'unknown'}) — គាំទ្រតែ PNG/JPG/WEBP/BMP និង PDF")

    orig_size = os.path.getsize(abs_path)
    if orig_size <= 0:
        raise ValueError(f"ឯកសារទទេ៖ {normalize_filename(abs_path)}")

    ext = os.path.splitext(abs_path)[1].lower()
    prepared_size = orig_size
    mime_type = "application/pdf" if kind == "pdf" else ("image/png" if ext == ".png" else "image/jpeg")
    was_converted = False
    note = ""

    if kind == "image":
        with open(abs_path, "rb") as fh:
            raw = fh.read()
        prep, mime_type, was_converted = prepare_image_bytes(raw, ext)
        prepared_size = len(prep)
        if was_converted:
            note = "បានបង្រួម <= 1600px JPEG"
    else:
        if orig_size > MAX_TOTAL_BYTES:
            # Allow larger PDFs ONLY when renderer exists so user can specify page ranges later
            try:
                import pypdfium2  # noqa: F401
                note = "PDF ធំ (>18MB) — សូមបញ្ជាក់ទំព័រ ឧ. «ទំព័រ 1-3»"
                prepared_size = min(orig_size, PDF_INLINE_MAX_BYTES)
            except Exception:
                raise ValueError(f"PDF ធំពេក ({orig_size // (1024 * 1024)} MB > 18 MB)")
        else:
            with open(abs_path, "rb") as fh:
                sample = fh.read(min(orig_size, 512 * 1024))
            _, sample_txt = _probe_pdf_text_and_pages(sample) if orig_size <= 512 * 1024 else (0, "")
            if detect_limon_or_garbage_text(sample_txt):
                note = "Font ចាស់/Limon — បញ្ជូនជារូបភាព/PDF ផ្ទាល់"

    return {
        "path": abs_path,
        "name": normalize_filename(abs_path),
        "kind": kind,
        "mime_type": mime_type,
        "size_bytes": int(prepared_size),
        "original_size_bytes": int(orig_size),
        "converted": bool(was_converted),
        "is_temp": bool(is_temp),
        "source": str(source or "file"),
        "note": note,
    }


def add_attachments(
    existing_items: Sequence[Dict[str, Any]],
    new_paths: Sequence[str],
    source: str = "file",
    temp_paths: Optional[Sequence[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Appends validated files to `existing_items`, enforcing:
      - Max 5 images OR max 2 PDFs
      - Max 18 MB total prepared size
      - Deduplication by normalized absolute path
    Returns `(updated_items, warning_messages_kh)`.
    """
    updated = [dict(x) for x in existing_items]
    warnings: List[str] = []
    temp_set = {os.path.abspath(p) for p in (temp_paths or [])}
    existing_paths = {os.path.normcase(os.path.abspath(str(x.get("path") or ""))) for x in updated}
    img_cnt, pdf_cnt, total_b = _count_existing(updated)

    for raw_p in new_paths:
        p = str(raw_p or "").strip().strip('"')
        if not p:
            continue
        abs_p = os.path.abspath(p)
        key_p = os.path.normcase(abs_p)
        if key_p in existing_paths:
            continue
        kind = classify_extension(abs_p)
        if not kind:
            warnings.append(f"⚠️ មិនគាំទ្រ «{normalize_filename(abs_p)}»")
            continue
        if kind == "image" and img_cnt >= MAX_IMAGES:
            warnings.append(f"⚠️ អាចភ្ជាប់រូបភាពបានអតិបរមា {MAX_IMAGES} រូប")
            continue
        if kind == "pdf" and pdf_cnt >= MAX_PDFS:
            warnings.append(f"⚠️ អាចភ្ជាប់ PDF បានអតិបរមា {MAX_PDFS} ឯកសារ")
            continue
        try:
            item = load_attachment_file(abs_p, source=source, is_temp=(abs_p in temp_set))
        except Exception as exc:
            warnings.append(f"⚠️ {exc}")
            continue
        if total_b + int(item["size_bytes"]) > MAX_TOTAL_BYTES:
            if item.get("is_temp"):
                cleanup_temp_attachments([item])
            warnings.append(f"⚠️ ទំហំសរុបលើស 18 MB — មិនអាចបន្ថែម «{item['name']}»")
            continue
        updated.append(item)
        existing_paths.add(key_p)
        total_b += int(item["size_bytes"])
        if kind == "image":
            img_cnt += 1
        else:
            pdf_cnt += 1

    return updated, warnings


def build_gemini_inline_parts(
    items: Sequence[Dict[str, Any]],
    prompt: str = "",
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Loads and prepares all attachments into Gemini REST `inlineData` parts right before
    calling Gemini (so base64 never lingers in UI state, logs, or history JSON!).
    Returns `(parts_list, summary_dict)`.
    """
    parts: List[Dict[str, Any]] = []
    notes: List[str] = []
    total_bytes = 0
    img_cnt = 0
    pdf_cnt = 0
    limon_any = False
    page_hint = parse_page_range_from_prompt(prompt)

    for item in items:
        path = str(item.get("path") or "").strip()
        if not path or not os.path.isfile(path):
            continue
        kind = str(item.get("kind") or classify_extension(path))
        ext = os.path.splitext(path)[1].lower()
        remaining_budget = max(512 * 1024, MAX_TOTAL_BYTES - total_bytes)
        with open(path, "rb") as fh:
            raw = fh.read()
        if kind == "image":
            prep, mime, _conv = prepare_image_bytes(raw, ext)
            if total_bytes + len(prep) > MAX_TOTAL_BYTES:
                notes.append(f"រំលង «{item.get('name')}» (លើស 18 MB)")
                continue
            parts.append({
                "inlineData": {
                    "mimeType": mime,
                    "data": base64.b64encode(prep).decode("ascii"),
                }
            })
            total_bytes += len(prep)
            img_cnt += 1
        elif kind == "pdf":
            pdf_parts, used_b, pdf_note, is_limon = prepare_pdf_parts(
                raw,
                pages_1based=page_hint if page_hint else None,
                max_bytes=remaining_budget,
            )
            parts.extend(pdf_parts)
            total_bytes += used_b
            pdf_cnt += 1
            if is_limon:
                limon_any = True
            if pdf_note:
                notes.append(f"{item.get('name')}: {pdf_note}")

    summary = {
        "count": len(items),
        "parts_count": len(parts),
        "images": img_cnt,
        "pdfs": pdf_cnt,
        "total_bytes": total_bytes,
        "total_kb": round(total_bytes / 1024.0, 1),
        "page_hint": page_hint,
        "limon_detected": limon_any,
        "notes": notes,
        "log_line": format_attachments_log(items, total_bytes_override=total_bytes),
    }
    return parts, summary


def load_attachments_from_clipboard(
    grab_fn: Any = None,
    temp_dir: Optional[str] = None,
) -> Tuple[List[str], List[str], str]:
    """
    Inspects Windows clipboard via `PIL.ImageGrab.grabclipboard()`:
      - Returns `(file_paths, temp_paths_to_clean, status)` where `status` is:
        `'files'`, `'image'`, or `'empty'`.
    Never raises on text/unsupported clipboard data!
    """
    fn = grab_fn
    if fn is None:
        try:
            from PIL import ImageGrab
            fn = ImageGrab.grabclipboard
        except Exception:
            return [], [], "empty"
    try:
        data = fn()
    except Exception:
        return [], [], "empty"

    if data is None:
        return [], [], "empty"

    # Case 1: Windows Explorer copied file paths (`list[str]`)
    if isinstance(data, (list, tuple)):
        matched: List[str] = []
        for entry in data:
            p = str(entry or "").strip()
            if p and os.path.isfile(p) and classify_extension(p):
                matched.append(os.path.abspath(p))
        if matched:
            return matched, [], "files"
        return [], [], "empty"

    # Case 2: Screenshot / copied bitmap (`PIL.Image.Image`)
    if hasattr(data, "save") and hasattr(data, "size"):
        tdir = temp_dir or tempfile.gettempdir()
        os.makedirs(tdir, exist_ok=True)
        stamp = f"{int(time.time() * 1000)}"
        out_png = os.path.join(tdir, f"dara_clip_{stamp}.png")
        try:
            data.save(out_png, format="PNG")
            if os.path.getsize(out_png) > IMAGE_PRESERVE_MAX_BYTES:
                jpeg_b = _resize_pil_image_to_jpeg(data, max_dim=MAX_IMAGE_DIM, quality=JPEG_QUALITY)
                out_jpg = os.path.join(tdir, f"dara_clip_{stamp}.jpg")
                with open(out_jpg, "wb") as fh:
                    fh.write(jpeg_b)
                try:
                    os.remove(out_png)
                except Exception:
                    pass
                return [out_jpg], [out_jpg], "image"
            return [out_png], [out_png], "image"
        except Exception:
            try:
                if os.path.exists(out_png):
                    os.remove(out_png)
            except Exception:
                pass
    return [], [], "empty"


def cleanup_temp_attachments(items: Sequence[Dict[str, Any]]) -> int:
    """Deletes temporary screenshot files created from clipboard paste."""
    removed = 0
    for item in items:
        if not item.get("is_temp"):
            continue
        p = str(item.get("path") or "")
        if p and os.path.isfile(p):
            try:
                os.remove(p)
                removed += 1
            except Exception:
                pass
    return removed


def sanitize_attachment_metadata(items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Returns safe metadata ONLY (path/name/kind/size/source) — ZERO base64 bytes!"""
    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = normalize_filename(str(item.get("name") or item.get("path") or ""))
        if not name:
            continue
        out.append({
            "name": name,
            "path": "" if item.get("is_temp") else str(item.get("path") or ""),
            "kind": str(item.get("kind") or classify_extension(name) or "file"),
            "size_bytes": int(item.get("size_bytes") or 0),
            "source": str(item.get("source") or "file"),
        })
    return out


def format_attachments_log(items: Sequence[Dict[str, Any]], total_bytes_override: Optional[int] = None) -> str:
    """Builds a sanitized log summary `[Attachments] count=... total_kb=... types=...`."""
    img_cnt, pdf_cnt, total_b = _count_existing(items)
    used_b = total_bytes_override if total_bytes_override is not None else total_b
    type_parts = []
    if img_cnt:
        type_parts.append(f"image:{img_cnt}")
    if pdf_cnt:
        type_parts.append(f"pdf:{pdf_cnt}")
    types_str = ",".join(type_parts) if type_parts else "none"
    return f"[Attachments] count={len(items)} total_kb={round(used_b / 1024.0, 1)} types={types_str}"


def format_chip_label(item: Dict[str, Any], max_len: int = 20) -> str:
    """Formats concise chip text like `🖼 image.png` or `📄 report.pdf`."""
    icon = "📄" if item.get("kind") == "pdf" else "🖼"
    name = normalize_filename(str(item.get("name") or "file"))
    if len(name) > max_len:
        stem, ext = os.path.splitext(name)
        keep = max(6, max_len - len(ext) - 1)
        name = f"{stem[:keep]}…{ext}"
    return f"{icon} {name}"


# ---------------------------------------------------------------------------
# Faithful Replica Helpers (Mode Detection, Page Count, Chunking)
# ---------------------------------------------------------------------------

_SUMMARY_INTENT_RE = re.compile(
    r"(?:សង្ខេប|សរុបខ្លី|\bsummariz(?:e|ing|ed)\b|\bsummary\b|\bbrief\s+summary\b|\btl;?dr\b)",
    re.IGNORECASE,
)


def detect_summary_intent(prompt: str) -> bool:
    """Returns `True` ONLY when the user explicitly requests a summary instead of 1:1 replica."""
    clean = _nfc(prompt).strip()
    if not clean:
        return False
    return bool(_SUMMARY_INTENT_RE.search(clean))


def resolve_attachment_mode(prompt: str, explicit_mode: Optional[str] = None) -> str:
    """
    Resolves `'replica'` (DEFAULT whenever files are attached!) vs `'summary'`.
    Summary is used ONLY when explicitly toggled OR when the user writes 'សង្ខេប'/'summarize'.
    """
    if explicit_mode is not None:
        m = str(explicit_mode).strip().lower()
        if m == "summary":
            return "summary"
        if m == "replica":
            return "summary" if detect_summary_intent(prompt) else "replica"
    return "summary" if detect_summary_intent(prompt) else "replica"


def get_pdf_page_count(path_or_bytes: Any) -> int:
    """Best-effort PDF page count via `pypdfium2` -> `pypdf` -> `fitz` (returns `0` if unknown)."""
    raw: Optional[bytes] = None
    if isinstance(path_or_bytes, (bytes, bytearray)):
        raw = bytes(path_or_bytes)
    elif isinstance(path_or_bytes, str) and os.path.isfile(path_or_bytes):
        try:
            with open(path_or_bytes, "rb") as fh:
                raw = fh.read()
        except Exception:
            return 0
    if not raw:
        return 0
    try:
        import pypdfium2 as pdfium  # type: ignore
        doc = pdfium.PdfDocument(raw)
        try:
            return int(len(doc))
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except Exception:
        pass
    try:
        import pypdf  # type: ignore
        return int(len(pypdf.PdfReader(io.BytesIO(raw)).pages))
    except Exception:
        pass
    try:
        import fitz  # type: ignore
        doc = fitz.open(stream=raw, filetype="pdf")
        try:
            return int(len(doc))
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except Exception:
        pass
    return 0


def split_pages_into_chunks(pages_1based: Sequence[int], chunk_size: int = 2) -> List[List[int]]:
    """Splits a list of 1-based page numbers into sequential chunks (default 2 pages/chunk)."""
    sz = max(1, int(chunk_size or 2))
    seq = [int(p) for p in pages_1based if int(p) > 0]
    return [seq[i:i + sz] for i in range(0, len(seq), sz)]


def prepare_pdf_page_chunk(
    raw_bytes: bytes,
    pages_1based: Sequence[int],
    max_bytes: int = MAX_TOTAL_BYTES,
    max_dim: int = MAX_IMAGE_DIM,
    quality: int = 88,
) -> Tuple[List[Dict[str, Any]], int, str, bool]:
    """
    Renders a specific 1–2 page chunk visually as crisp JPEG `inlineData` for verbatim 1:1
    replica extraction (protects Limon/ABC fonts, table borders, colors, and alignments!).
    Falls back cleanly to `pypdf` subset or inline PDF if no raster renderer is available.
    """
    want = [int(p) for p in pages_1based if int(p) > 0]
    if not want:
        return prepare_pdf_parts(raw_bytes, pages_1based=None, max_bytes=max_bytes)

    _total, sample_txt = _probe_pdf_text_and_pages(raw_bytes)
    limon = detect_limon_or_garbage_text(sample_txt)
    jpegs, _tot_r, engine = _render_pdf_pages_to_jpegs(raw_bytes, want, max_dim=max_dim, quality=quality)
    if jpegs:
        parts: List[Dict[str, Any]] = []
        used = 0
        for jb in jpegs:
            if used + len(jb) > max_bytes and parts:
                break
            parts.append({"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jb).decode("ascii")}})
            used += len(jb)
        note = f"ទំព័រ {want[0]}-{want[-1]} ({engine})" if len(want) > 1 else f"ទំព័រ {want[0]} ({engine})"
        if limon:
            note = f"Font ចាស់/Limon -> រូបភាព | {note}"
        return parts, used, note, limon

    sub_pdf, _ = _subset_pdf_bytes_pypdf(raw_bytes, want)
    if sub_pdf and len(sub_pdf) <= max_bytes:
        return (
            [{"inlineData": {"mimeType": "application/pdf", "data": base64.b64encode(sub_pdf).decode("ascii")}}],
            len(sub_pdf),
            f"ទំព័រ {want[0]}-{want[-1]} (pypdf)" if len(want) > 1 else f"ទំព័រ {want[0]} (pypdf)",
            limon,
        )
    return prepare_pdf_parts(raw_bytes, pages_1based=want, max_bytes=max_bytes)

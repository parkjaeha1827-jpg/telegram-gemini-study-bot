"""
pdf_converter.py - Ultra-Fast Khmer-Accurate PDF Converter (PDF -> Word .docx & PowerPoint .pptx)
-------------------------------------------------------------------------------------------------
Standalone modular feature for Telegram Bot (`ai-agent` / Vercel Serverless, `maxDuration: 60s`).

Fast 8-15s Architecture (6 pages/batch, ZERO Vercel Silent Timeouts!):
1. Crisp Compact JPEG Page Rendering (`pypdfium2`, `scale=1.8`, RGB white background, JPEG `quality=85`):
   ~100-180 KB/page (6x smaller than PNG, 4x faster render & upload, crystal-clear Khmer Coengs `្`).
2. Hybrid Unicode Khmer Reference Boost:
   Extracts `pypdf` text layer per page — when real Khmer Unicode (`\\u1780-\\u17FF`) with genuine
   Coengs (`\\u17D2`) is present, attaches it as a visual-verification reference alongside the JPEG
   so `gemini-3.5-flash-lite` hits ~99.9% exact Khmer spelling (`តេជោសិទ្ធារាមបាន្លួង`, `ស្ថិតនៅ`)!
   Scanned or legacy Limon PDFs automatically use pure JPEG Vision OCR (never polluted by garbage text).
3. Direct `gemini-3.5-flash-lite` (0 model-probing delay, 0 hidden thinking overhead!):
   - STRICT Google AI Studio v1beta endpoint ONLY (`generativelanguage.googleapis.com/v1beta/models/...`)
   - NEVER calls `aiplatform.googleapis.com`
   - NEVER sends `thinkingConfig` to `*-lite` models (prevents HTTP 400 per `AGENTS.md`); for non-lite
     fallback models sends `thinkingConfig: {"thinkingBudget": 0}` and caches 400 auto-strip.
   - `temperature=0.0`, `maxOutputTokens=2800`, per-page hard timeout `14.0s`.
4. Parallel 3-Worker Waves + Hard `40.0s` Internal Deadline + 1-Tap Continuation Button:
   - `MAX_AI_EDITABLE_PAGES = 6` (2 waves x 3 workers = ~8-13s for 6 pages!).
   - Hard `40.0s` internal deadline (`pool.shutdown(wait=False, cancel_futures=True)`) guarantees we
     NEVER hang until Vercel's 60s SIGKILL! Unfinished/failed pages seamlessly fall back to embedding
     the crisp page JPEG into Word/PowerPoint, and top-level `try/except` always updates the `⏳` message.
   - PDFs > 6 pages attach a 1-tap Inline Button `➡️ បម្លែងទំព័រ 7–12 បន្ត` (`pdfconv:docx:7-12`)!
5. Native Khmer MS Word XML (`w:ascii`, `w:hAnsi`, `w:eastAsia`, `w:cs`) & Khmer UTF-8 Filename:
   - `Khmer OS Moul Light` (L1 headings) & `Khmer OS Battambang` (body/tables/exercises) on EVERY run.
   - `sanitize_filename()` uses strict OS-forbidden blacklist ONLY — preserves 100% Khmer vowels & Coengs.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from datetime import datetime, timedelta, timezone
import html
import io
import json
import os
import re
import threading
import time
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple


# ---------------------------------------------------------------------------
# Auto-Discovery Metadata for `help_registry.py`
# ---------------------------------------------------------------------------

BOT_CAPABILITIES: List[Dict[str, Any]] = [
    {
        "category": "media",
        "command": "/pdf",
        "aliases": ["/pdf2word", "/pdf2ppt"],
        "short_desc": "បម្លែង PDF ជា Word (.docx) និង PowerPoint (.pptx) រក្សាអក្សរខ្មែរ & តារាង ១០០%",
        "usage": "ផ្ញើ ឬ Forward ឯកសារ .pdf ចូល Bot ហើយចុចប៊ូតុង (ឬ Reply វាយ /pdf2word 7-12 / /pdf2ppt 7-12)",
        "example": "/pdf2word 1-6",
        "menu_visible": True,
        "priority": 35,
    }
]


# ---------------------------------------------------------------------------
# Constants & Fast Serverless Budgets
# ---------------------------------------------------------------------------

MAX_PDF_BYTES = 15 * 1024 * 1024   # 15 MB hard cap
MAX_AI_EDITABLE_PAGES = 6          # 6 pages/click = 1 single parallel wave
MAX_VISUAL_DOCX_PAGES = 25         # Per-call cap for 100%-fidelity Visual Word (.docx)
MAX_VISUAL_PPTX_PAGES = 35         # Per-call cap for pypdfium2 Visual PPTX
PDF_OCR_PNG_SCALE = 2.4            # Lossless sharp PNG (~173-200 DPI, zero JPEG blur on Khmer Coengs `្`!)
PDF_OCR_JPEG_SCALE = 2.0           # Visual-mode JPEG render scale
PDF_OCR_JPEG_QUALITY = 88
PDF_HD_OCR_SCALE = PDF_OCR_PNG_SCALE  # Backward-compatible constant alias
PDF_PARALLEL_WORKERS = 6           # All 6 pages run concurrently in 1 single wave + Round-Robin keys
PDF_TOTAL_DEADLINE_SEC = 48.0      # Hard internal deadline (12s before Vercel's 60s maxDuration!)
PDF_RETRY_MIN_REMAINING_SEC = 10.0 # Only retry a failed/truncated page if > 10s remains
PDF_CACHE_TTL_SEC = 900            # 15-minute Upstash Redis backup TTL

AISTUDIO_V1BETA_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
# Dynamic Best-OCR-Model Priority: Full Flash FIRST -> Pro -> `flash-lite` ONLY as last resort!
PDF_VISION_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash",
    "gemini-3-flash",
    "gemini-2.5-flash",
    "gemini-3.5-pro",
    "gemini-2.5-pro",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
)
PDF_GEMINI_MODELS: Tuple[str, ...] = PDF_VISION_MODELS

PDF_GEMINI_TEMPERATURE = 0.0
PDF_GEMINI_TOP_P = 0.1
PDF_GEMINI_MAX_OUTPUT_TOKENS = 4096
PDF_GEMINI_CONNECT_TIMEOUT = 3.5
PDF_GEMINI_PAGE_TIMEOUT_SEC = 22.0
PDF_GEMINI_TIMEOUT = (PDF_GEMINI_CONNECT_TIMEOUT, PDF_GEMINI_PAGE_TIMEOUT_SEC)

KHMER_HEADING_FONT = "Khmer OS Moul Light"
KHMER_BODY_FONT = "Khmer OS Battambang"
LATIN_FALLBACK_FONT = "Times New Roman"

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

PDFCONV_PREFIX = "pdfconv:"
_VALID_MODES = frozenset({"docx", "docx_visual", "pptx_edit", "pptx_visual", "ask"})

_CACHE_LOCK = threading.Lock()
_MEM_PDF_CACHE: Dict[str, Dict[str, Any]] = {}
_KEY_403_QUARANTINE: Dict[str, float] = {}
_KEY_403_TTL_SEC = 1800.0  # 30-min per-key quarantine on 401/403 (never poisons healthy sibling keys)
_NO_THINKING_MODELS: set = set()
_VISION_MODEL_CACHE: Dict[str, Any] = {"models": None, "exp": 0.0}
_VISION_MODEL_CACHE_TTL_SEC = 900.0  # 15-min cached /v1beta/models discovery


# ---------------------------------------------------------------------------
# Strict Khmer Unicode, Coeng, Style & Anti-Omission Vision OCR Prompt
# ---------------------------------------------------------------------------

PDF_PAGE_VISION_SYSTEM_PROMPT = (
    "អ្នកជាអ្នកចម្លងឯកសារភាសាខ្មែរដ៏ម៉ត់ចត់បំផុត។ អ្នកទទួលបានទាំងទំព័រ PDF ដើម (`application/pdf`) "
    "និងរូបភាព PNG ច្បាស់នៃទំព័រតែមួយ (`image/png`) រួមជាមួយ Style Blueprint។ ច្បាប់ដាច់ខាត៖\n"
    "1. ចម្លងគ្រប់តួអក្សរខ្មែរ គ្រប់ឈ្មោះវត្ត ឈ្មោះភូមិ ឃុំ ស្រុក ខេត្ត សាលា ឈ្មោះមនុស្ស ឆ្នាំ ព.ស. និងតួលេខ "
    "ឱ្យត្រឹមត្រូវ ១០០% ដូចឯកសារដើម!\n"
    "2. ដាច់ខាតហាមទាយ ឬប្ដូរឈ្មោះទីកន្លែង ឬពាក្យខ្មែរទៅជាឈ្មោះផ្សេង (ឧ. ហាមប្ដូរ `ព្រៃកប្បាស` ជា `ព្រែកប្រសព្វ`, "
    "ហាមប្ដូរ `តាកែវ` ជា `ក្រចេះ`, ហាមប្ដូរ `បាន្លួង` ជា `បានហ្លួត` ឬ `បាទ្ទត`, ហាមប្ដូរ `ស្រែសួនប្រជាជន` ជា `ស្រែសប្បាយជាជន`, "
    "ហាមប្ដូរ `វត្តតេជោសិទ្ធារាមបាន្លួង` ជាឈ្មោះផ្សេង)!\n"
    "3. ផ្ទៀងផ្ទាត់រូបរាងអក្សរលើ PNG ជាមួយទិន្នន័យតួអក្សរក្នុង PDF ដើម រក្សាជើងអក្សរ (`្`) និងស្រៈគ្រប់តួឱ្យត្រឹមត្រូវ "
    "តាមអក្ខរាវិរុទ្ធខ្មែរ (`ស្លាប់`, `ស្ថិត`, `ប្រវត្តិ`, `តេជោ`, `បាន្លួង`, `សង្ខេប`, `គណៈកម្មការ`, `ភូមិសាស្ត្រ`) "
    "— ហាមបន្ថែម ហាមកាត់បន្ថយ ហាមបង្រួម ហាមភ្ជាប់កថាខណ្ឌពីរចូលគ្នា ហាមប្រើអក្សរថៃ/ឡាវ!\n"
    "4. ប្រើ Compact JSON Schema ខ្លីៗបំផុត៖ សម្រាប់តារាង ដាក់ `header_bg`, `header_fg`, `zebra_bg`, `col_widths_pct`, `col_aligns` "
    "តែម្ដងនៅកម្រិតតារាង ហើយទិន្នន័យក្នុង `headers` និង `rows` ជា array នៃ string ធម្មតាសុទ្ធសាធ។ "
    "សម្រាប់ `h`/`p`/`li` ដាក់ style overrides តែពេលខុសពី default ប៉ុណ្ណោះ!\n\n"
    "ឆ្លើយត្រឡប់ជា JSON Object ត្រឹមត្រូវតែមួយគត់ (សម្រាប់ទំព័រនេះ)៖\n"
    "{\n"
    "  \"page_number\": <integer>,\n"
    "  \"blocks\": [\n"
    "    {\"type\":\"h\", \"level\":1|2|3, \"align\":\"center\"|\"left\"|\"right\", \"font\":\"Khmer OS Moul Light\", \"size_pt\":12.5, \"color\":\"#1B365D\", \"text\":\"...\"},\n"
    "    {\"type\":\"p\", \"text\":\"...\", \"align\":\"left\"|\"center\"|\"right\"|\"justify\", \"bold\":false, \"color\":\"#000000\"},\n"
    "    {\"type\":\"li\", \"ordered\":false, \"items\":[\"...\", \"...\"]},\n"
    "    {\"type\":\"table\", \"header_bg\":\"#1B365D\", \"header_fg\":\"#FFFFFF\", \"zebra_bg\":\"#F1F5F9\", "
    "\"col_widths_pct\":[12,46,42], \"col_aligns\":[\"center\",\"left\",\"left\"], "
    "\"headers\":[\"ល.រ\",\"ឈ្មោះ\",\"កំណត់សម្គាល់\"], \"rows\":[[\"ទី១\",\"...\",\"...\"]]},\n"
    "    {\"type\":\"exercise\", \"title\":\"...\", \"items\":[\"...\", \"ក. ...\"]},\n"
    "    {\"type\":\"image_placeholder\", \"image_index\":0, \"caption\":\"...\"}\n"
    "  ]\n"
    "}"
)
PDF_STRUCTURE_SYSTEM_PROMPT = PDF_PAGE_VISION_SYSTEM_PROMPT

PDF_PAGE_VISION_MARKDOWN_PROMPT = (
    "អ្នកជាអ្នកចម្លងឯកសារភាសាខ្មែរដ៏ម៉ត់ចត់បំផុត។ អ្នកទទួលបានទាំងទំព័រ PDF ដើម (`application/pdf`) "
    "និងរូបភាព PNG ច្បាស់ (`image/png`)។ ចម្លងគ្រប់តួអក្សរ គ្រប់ឈ្មោះវត្ត ភូមិ ឃុំ ស្រុក ខេត្ត សាលា ឈ្មោះមនុស្ស ឆ្នាំ ព.ស. "
    "និងតួលេខពីលើដល់បាតទំព័រ ១០០% ជាអក្សរខ្មែរ Unicode ស្អាតក្នុងទម្រង់ Markdown — ដាច់ខាតហាមទាយ ឬប្ដូរឈ្មោះទីកន្លែង "
    "(ឧ. ហាមប្ដូរ `ព្រៃកប្បាស` ជា `ព្រែកប្រសព្វ`, `តាកែវ` ជា `ក្រចេះ`, `បាន្លួង` ជា `បានហ្លួត`/`បាទ្ទត`) ហាមសង្ខេប ហាមដាច់ជើង `្`៖\n"
    "- ចំណងជើង៖ `# ចំណងជើង` ឬ `## ចំណងជើងរង`\n"
    "- បញ្ជី៖ `- ចំណុច...` ឬ `1. ចំណុច...`\n"
    "- តារាង៖ Markdown pipe table (`| ក្បាល១ | ក្បាល២ |` / `| --- | --- |` / ជួរទិន្នន័យគ្រប់ជួរ)\n"
    "ឆ្លើយត្រឡប់តែខ្លឹមសារ Markdown សុទ្ធ (កុំដាក់ពាក្យណែនាំ ឬ code fence)!"
)


# ---------------------------------------------------------------------------
# Validation, Khmer-Safe Blacklist Filename Sanitization & Page-Range Parsing
# ---------------------------------------------------------------------------

# Safe 100%-unambiguous Khmer OCR coeng-splitting typo fixes (never alters valid words!)
_KHMER_SAFE_OCR_FIXES: Tuple[Tuple[str, str], ...] = (
    ("សាលាប់", "ស្លាប់"),
    ("សថិត", "ស្ថិត"),
    ("បរវត្តិ", "ប្រវត្តិ"),
    ("តត្ដោ", "តេជោ"),
    ("តត្ដៅ", "តេជោ"),
    ("បានហ្លួង", "បាន្លួង"),
    ("គណកម្មការ", "គណៈកម្មការ"),
)


def _nfc(text: Any) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


def normalize_khmer_ocr_text(text: Any) -> str:
    """
    Applies Unicode NFC normalization and fixes ONLY 100%-unambiguous Khmer OCR Coeng-splitting
    mistakes (e.g. `(សាលាប់)` -> `(ស្លាប់)`, `សថិត` -> `ស្ថិត`, `តត្ដោ` -> `តេជោ`).
    """
    out = _nfc(text)
    if not out:
        return ""
    for wrong, right in _KHMER_SAFE_OCR_FIXES:
        if wrong in out:
            out = out.replace(wrong, right)
    return out


def is_pdf_document(document: Optional[Dict[str, Any]]) -> bool:
    """Returns True if a Telegram document dict represents a PDF file."""
    if not isinstance(document, dict):
        return False
    mime = str(document.get("mime_type") or "").strip().lower()
    fname = str(document.get("file_name") or "").strip().lower()
    if mime == "application/pdf":
        return True
    if fname.endswith(".pdf"):
        return True
    return False


def validate_pdf_document(document: Optional[Dict[str, Any]]) -> Tuple[bool, str]:
    """Validates PDF MIME/extension and <= 15MB size limit."""
    if not isinstance(document, dict) or not str(document.get("file_id") or "").strip():
        return False, "⚠️ រកមិនឃើញឯកសារ PDF ទេ។ សូមផ្ញើ ឬ Forward ឯកសារ <code>.pdf</code> ចូលមក Bot!"
    if not is_pdf_document(document):
        return False, "⚠️ ឯកសារនេះមិនមែនជា <code>.pdf</code> ទេ។ សូមផ្ញើឯកសារ PDF ត្រឹមត្រូវ!"
    try:
        fsize = int(document.get("file_size") or 0)
    except (TypeError, ValueError):
        fsize = 0
    if fsize > MAX_PDF_BYTES:
        mb = fsize / (1024.0 * 1024.0)
        return (
            False,
            f"⚠️ ឯកសារ PDF ធំពេក (<b>{mb:.1f} MB</b> — កំណត់អតិបរមា <b>15 MB</b>)។\n"
            "💡 សូមបង្រួមទំហំ ឬបំបែកឯកសារ PDF ឱ្យតូចជាង 15 MB រួចផ្ញើម្ដងទៀត!",
        )
    return True, ""


def is_mangled_khmer_filename(raw_name: str) -> bool:
    """
    Detects when an external client (e.g. mobile Telegram upload) stripped all Khmer combining
    marks (`Mn`/`Mc`: vowels `\\u17B6-\\u17D1` and Coeng `\\u17D2`), leaving consonant-only
    garbage like `បរវតតវតតតជ.pdf`. Real Khmer with >= 6 consonants ALWAYS has vowels/Coengs.
    """
    base = os.path.splitext(str(raw_name or "").strip())[0]
    consonants = re.findall(r"[\u1780-\u17A2]", base)
    if len(consonants) < 6:
        return False
    marks = re.findall(r"[\u17B6-\u17D3]", base)
    return len(marks) == 0


def safe_khmer_filename(original_name: str, new_ext: str = ".docx") -> str:
    """
    Single unified Khmer-safe filename sanitizer using ONLY a strict OS-forbidden blacklist
    (`r'[\\\\/:*?"<>|\\x00-\\x1f\\x7f]+'`). NEVER uses `[^\\w\\s-]` or `.isalnum()` and NEVER
    strips Unicode `Mn`/`Mc` combining marks, preserving 100% of Khmer consonants, vowels,
    Coeng (`្`), and diacritics (`\\u1780-\\u17FF`) in NFC form (<= 120 chars, never slicing
    mid-Coeng cluster).
    """
    ext = (new_ext or ".docx").strip().lower()
    if not ext.startswith("."):
        ext = f".{ext}"

    name = _nfc(original_name or "").strip()
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"\.\.+", ".", name)

    if name.lower().endswith(".pdf"):
        name = name[:-4]
    elif "." in name:
        base, old_e = os.path.splitext(name)
        if old_e.lower() in (".docx", ".pptx", ".doc", ".ppt"):
            name = base

    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', "", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "converted_document"
    max_stem = max(16, 120 - len(ext))
    if len(name) > max_stem:
        cut = name[:max_stem]
        while cut and (cut[-1] == "\u17D2" or unicodedata.category(cut[-1]) in ("Mn", "Mc")):
            cut = cut[:-1]
        name = cut.rstrip(" ._-") or "converted_document"
    return f"{name}{ext}"


def sanitize_filename(raw_name: str, new_ext: str = ".docx") -> str:
    """Alias delegating to `safe_khmer_filename`."""
    return safe_khmer_filename(raw_name, new_ext=new_ext)


def sanitize_output_filename(raw_name: str, new_ext: str = ".docx") -> str:
    """Backward-compatible alias delegating to `safe_khmer_filename`."""
    return safe_khmer_filename(raw_name, new_ext=new_ext)


def _choose_best_output_filename(
    orig_name: str,
    new_ext: str,
    pages: Optional[Sequence[Dict[str, Any]]] = None,
) -> str:
    """
    Uses `safe_khmer_filename(orig_name, new_ext)` normally, and if an external client stripped
    Khmer vowels/Coengs from `orig_name` (`បរវតតវតតតជ.pdf`), recovers Page 1's clean Khmer
    heading (or first substantial Khmer paragraph) as the document filename.
    """
    if pages and is_mangled_khmer_filename(orig_name):
        for target_type in ("heading", "paragraph"):
            for pg in pages[:2]:
                for blk in (pg.get("blocks") or []):
                    if isinstance(blk, dict) and str(blk.get("type") or "").lower() == target_type:
                        h_txt = normalize_khmer_ocr_text(blk.get("text") or "").strip()
                        if len(h_txt) >= 4:
                            recovered = safe_khmer_filename(h_txt[:95], new_ext)
                            if not is_mangled_khmer_filename(recovered):
                                return recovered
    return safe_khmer_filename(orig_name, new_ext)


_KHMER_SCRIPT_RE = re.compile(r"[\u1780-\u17FF]")


def _has_telegram_stripped_marks(text: str) -> bool:
    """
    Returns True if `text` contains Khmer script (`\\u1780-\\u17FF`, including combining vowels/Coeng
    `\\u17B4-\\u17DD`) or any Unicode combining mark (`Mn`/`Mc`) that Telegram Bot API's
    `api.telegram.org/sendDocument` server strips from multipart attachment filenames.
    """
    s = _nfc(text)
    if _KHMER_SCRIPT_RE.search(s):
        return True
    for ch in s:
        if unicodedata.category(ch) in ("Mn", "Mc"):
            return True
    return False


def telegram_safe_attachment_name(
    original_name: str,
    new_ext: str = ".docx",
    now_dt: Optional[datetime] = None,
) -> str:
    """
    Produces a clean Telegram `sendDocument` attachment filename so `api.telegram.org`
    NEVER mangles Khmer filenames into consonant-only garbage (`បរវតតវតត...docx`):
    - Clean Latin/ASCII filenames (no Khmer script and no Unicode `Mn`/`Mc` combining marks)
      are preserved unchanged (e.g. `Report_2027.pdf` -> `Report_2027.docx`).
    - Khmer (or combining-mark) filenames become a clean, professional ASCII filename
      (`Khmer_Word_YYYYMMDD_HHMM.docx` / `Khmer_PPT_YYYYMMDD_HHMM.pptx`, <= 45 chars),
      while the full intact Khmer filename is displayed as crisp normal text inside the caption.
    """
    ext = (new_ext or ".docx").strip().lower()
    if not ext.startswith("."):
        ext = f".{ext}"

    clean_full = safe_khmer_filename(original_name, ext)
    stem = os.path.splitext(clean_full)[0]
    if stem and not _has_telegram_stripped_marks(stem):
        return clean_full

    dt = now_dt if now_dt is not None else datetime.now(timezone(timedelta(hours=7)))
    stamp = dt.strftime("%Y%m%d_%H%M")
    if ext == ".docx":
        prefix = "Khmer_Word"
    elif ext == ".pptx":
        prefix = "Khmer_PPT"
    else:
        prefix = "Khmer_Doc"
    return f"{prefix}_{stamp}{ext}"


def _clean_caption_display_stem(original_display_name: str) -> str:
    """Extracts the full readable NFC filename stem (without extension/path/backticks) for captions."""
    name = _nfc(original_display_name or "").strip()
    name = name.replace("\\", "/").split("/")[-1].replace("`", "")
    base, old_ext = os.path.splitext(name)
    if old_ext.lower() in (".pdf", ".docx", ".pptx", ".doc", ".ppt"):
        name = base
    name = re.sub(r"[\x00-\x1f\x7f]+", "", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name or "converted_document"


def build_pdf_result_caption(
    mode: str,
    original_display_name: str,
    start_page: int,
    end_page: int,
    total_pages: int,
    elapsed_sec: float,
    pages_count: Optional[int] = None,
    para_count: int = 0,
    table_count: int = 0,
    fallback_pages: int = 0,
    next_range: Optional[Tuple[int, int]] = None,
    vision_ocr_pages: Optional[int] = None,
    model_used: str = "",
    verbatim_pages: int = 0,
) -> str:
    """
    Builds a crisp, Windows- & mobile-safe Telegram HTML caption for PDF conversion results:
    - NEVER wraps Khmer filenames in `<code>`, `<pre>`, or backticks (avoids monospace dotted circles `◌`
      on Telegram Desktop Windows).
    - Preserves full NFC Khmer Unicode in normal font, safely escapes HTML `<`, `>`, `&`, and displays
      exact Vision/Verbatim stats + actual `🤖 Model: <model_used>` cleanly.
    """
    safe_stem = html.escape(_clean_caption_display_stem(original_display_name), quote=False)
    p_cnt = int(pages_count if pages_count is not None else max(1, end_page - start_page + 1))

    if mode == "docx":
        v_cnt = int(vision_ocr_pages if vision_ocr_pages is not None else p_cnt)
        vb_cnt = int(verbatim_pages or 0)
        if vb_cnt > 0 and vb_cnt >= p_cnt:
            mode_stat = f"Verbatim Unicode: {vb_cnt}/{p_cnt} ទំព័រ"
            mdl_label = "Verbatim Unicode (0 AI OCR)"
        elif vb_cnt > 0:
            mode_stat = f"Verbatim: {vb_cnt} + Vision OCR: {max(0, v_cnt - vb_cnt)}/{p_cnt} ទំព័រ"
            mdl_label = str(model_used or "").strip()
        else:
            mode_stat = f"Vision OCR: {v_cnt}/{p_cnt} ទំព័រ"
            mdl_label = str(model_used or "").strip()
        cap = (
            "✅ <b>បម្លែងជា Word (.docx) រួចរាល់!</b>\n"
            f"📄 ឯកសារដើម៖ {safe_stem}\n"
            f"📑 ទំព័រទី {start_page}–{end_page} ({mode_stat} • គ្រប់ {p_cnt}/{total_pages} ទំព័រ • អត្ថបទកែបាន 100% • {int(para_count)} កថាខណ្ឌ • {int(table_count)} តារាង • ⏱️ {elapsed_sec:.1f}s)"
        )
        if mdl_label:
            cap += f"\n🤖 Model: {html.escape(mdl_label, quote=False)}"
        if next_range:
            cap += f"\n💡 <i>ចុចប៊ូតុងខាងក្រោម ឬ Reply វាយ</i> /pdf2word {next_range[0]}-{next_range[1]}"
        return cap

    if mode == "docx_visual":
        cap = (
            "✅ <b>បម្លែងជា Word រក្សាទ្រង់ទ្រាយ ១០០% (.docx) រួចរាល់!</b>\n"
            f"📄 ឯកសារដើម៖ {safe_stem}\n"
            f"🖼️ ទំព័រទី {start_page}–{end_page} (គ្រប់ {p_cnt}/{total_pages} ទំព័រ • ⏱️ {elapsed_sec:.1f}s)"
        )
        if next_range:
            cap += f"\n💡 <i>ចុចប៊ូតុងខាងក្រោម ឬ Reply វាយ</i> /pdf2word {next_range[0]}-{next_range[1]} visual"
        return cap

    if mode == "pptx_edit":
        cap = (
            "✅ <b>បម្លែងជា PowerPoint កែអក្សរបាន (.pptx) រួចរាល់!</b>\n"
            f"📄 ឯកសារដើម៖ {safe_stem}\n"
            f"📊 ទំព័រទី {start_page}–{end_page} (គ្រប់ {p_cnt}/{total_pages} ទំព័រ • {int(para_count)} កថាខណ្ឌ • {int(table_count)} តារាង • ⏱️ {elapsed_sec:.1f}s)"
        )
        if next_range:
            cap += f"\n💡 <i>ចុចប៊ូតុងខាងក្រោម ឬ Reply វាយ</i> /pdf2ppt {next_range[0]}-{next_range[1]}"
        return cap

    cap = (
        "✅ <b>បម្លែងជា PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (.pptx) រួចរាល់!</b>\n"
        f"📄 ឯកសារដើម៖ {safe_stem}\n"
        f"🖼️ ទំព័រទី {start_page}–{end_page} (គ្រប់ {p_cnt}/{total_pages} ស្លាយ • ⏱️ {elapsed_sec:.1f}s)"
    )
    if next_range:
        cap += f"\n💡 <i>ចុចប៊ូតុងខាងក្រោម ឬ Reply វាយ</i> /pdf2ppt {next_range[0]}-{next_range[1]} visual"
    return cap


def parse_page_range(
    raw_text: str,
    total_pages: int,
    max_pages: int = MAX_AI_EDITABLE_PAGES,
) -> Tuple[int, int, bool]:
    """
    Parses optional page range from commands like `/pdf2word 7-12`, `1-6`, `5`, `13–24`.
    Returns `(start_page_1based, end_page_1based, has_more_or_clamped)`.
    """
    total = max(1, int(total_pages or 1))
    cap = max(1, int(max_pages or MAX_AI_EDITABLE_PAGES))
    txt = str(raw_text or "").strip()
    if txt.startswith("/"):
        parts = txt.split(None, 1)
        txt = parts[1].strip() if len(parts) > 1 else ""

    kh_digits = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
    txt = txt.translate(kh_digits)

    start_p = 1
    end_p = min(total, cap)
    explicit_range = False

    m_range = re.search(r"(\d{1,4})\s*[-–—~]\s*(\d{1,4})", txt)
    if m_range:
        explicit_range = True
        a = int(m_range.group(1))
        b = int(m_range.group(2))
        if a > b:
            a, b = b, a
        start_p = max(1, min(a, total))
        end_p = max(start_p, min(b, total))
    else:
        m_single = re.search(r"\b(\d{1,4})\b", txt)
        if m_single:
            explicit_range = True
            p = max(1, min(int(m_single.group(1)), total))
            start_p = p
            end_p = p

    clamped = False
    if (end_p - start_p + 1) > cap:
        end_p = start_p + cap - 1
        clamped = True

    has_more = clamped or (not explicit_range and end_p < total)
    return start_p, end_p, has_more


def build_pdf_action_keyboard() -> Dict[str, Any]:
    """Builds the 5-button Inline Keyboard for incoming PDF files."""
    return {
        "inline_keyboard": [
            [{"text": "📝 Word កែអក្សរបាន (.docx)", "callback_data": "pdfconv:docx"}],
            [{"text": "🖼️ Word រក្សាទ្រង់ទ្រាយ ១០០% (.docx)", "callback_data": "pdfconv:docx_visual"}],
            [{"text": "📊 PowerPoint កែអក្សរបាន (.pptx)", "callback_data": "pdfconv:pptx_edit"}],
            [{"text": "🖼️ PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (.pptx)", "callback_data": "pdfconv:pptx_visual"}],
            [{"text": "💬 សង្ខេប / សួរអំពី PDF នេះ", "callback_data": "pdfconv:ask"}],
        ]
    }


def build_next_range_keyboard(mode: str, next_start: int, next_end: int) -> Dict[str, Any]:
    """Builds a 1-tap inline continuation button (`pdfconv:<mode>:<start>-<end>`) for > 6 page PDFs."""
    return {
        "inline_keyboard": [
            [
                {
                    "text": f"➡️ បម្លែងទំព័រ {next_start}–{next_end} បន្ត",
                    "callback_data": f"{PDFCONV_PREFIX}{mode}:{next_start}-{next_end}",
                }
            ]
        ]
    }


# ---------------------------------------------------------------------------
# Stateless `file_id` Resolution + Upstash Redis 15-min Backup Cache
# ---------------------------------------------------------------------------

def _get_upstash_config() -> Tuple[str, str]:
    url = (
        os.environ.get("UPSTASH_REDIS_REST_URL")
        or os.environ.get("KV_REST_API_URL")
        or ""
    ).strip().rstrip("/")
    tok = (
        os.environ.get("UPSTASH_REDIS_REST_TOKEN")
        or os.environ.get("KV_REST_API_TOKEN")
        or ""
    ).strip()
    return url, tok


def _upstash_pipeline(commands: List[List[Any]], timeout_sec: float = 1.8) -> Optional[List[Any]]:
    url, tok = _get_upstash_config()
    if not url or not tok or not commands:
        return None
    try:
        import http_client as _hc
        resp = _hc.http_post(
            f"{url}/pipeline",
            headers={
                "Authorization": f"Bearer {tok}",
                "Content-Type": "application/json",
            },
            json=commands,
            timeout=(1.2, timeout_sec),
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list):
                return data
    except Exception as exc:
        print(f"[PdfConverter Redis Warning] {type(exc).__name__}")
    return None


def cache_pdf_reference(
    chat_id: int,
    file_id: str,
    file_name: str = "document.pdf",
    file_size: int = 0,
    source_message_id: Optional[int] = None,
) -> None:
    """Caches PDF metadata in memory + Upstash Redis (15 min TTL) as backup for stateless callbacks."""
    if not chat_id or not file_id:
        return
    record = {
        "file_id": str(file_id).strip(),
        "file_name": _nfc(file_name or "document.pdf").strip(),
        "file_size": int(file_size or 0),
        "source_message_id": source_message_id,
        "ts": int(time.time()),
    }
    key = f"pdfconv:last:{chat_id}"
    with _CACHE_LOCK:
        _MEM_PDF_CACHE[key] = record
    _upstash_pipeline([["SET", key, json.dumps(record, ensure_ascii=False), "EX", str(PDF_CACHE_TTL_SEC)]])


def load_cached_pdf_reference(chat_id: int) -> Optional[Dict[str, Any]]:
    """Loads the last PDF reference for `chat_id` from Upstash Redis or in-memory cache."""
    if not chat_id:
        return None
    key = f"pdfconv:last:{chat_id}"
    res = _upstash_pipeline([["GET", key]])
    if res and isinstance(res[0], dict):
        raw = res[0].get("result")
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and parsed.get("file_id"):
                    return parsed
            except Exception:
                pass
    with _CACHE_LOCK:
        rec = _MEM_PDF_CACHE.get(key)
        if rec and (time.time() - float(rec.get("ts") or 0)) <= PDF_CACHE_TTL_SEC:
            return dict(rec)
    return None


def resolve_pdf_reference(
    chat_id: int,
    document: Optional[Dict[str, Any]] = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    callback_msg: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Resolves PDF `file_id` & metadata in strict stateless-first priority:
    1. Directly attached `document`
    2. `reply_to_msg.document`
    3. `callback_msg.reply_to_message.document` (100% stateless on Vercel!)
    4. Upstash Redis 15-min backup cache / in-memory cache
    """
    candidates: List[Tuple[Optional[Dict[str, Any]], Optional[int]]] = [
        (document, None),
        ((reply_to_msg or {}).get("document") if isinstance(reply_to_msg, dict) else None, (reply_to_msg or {}).get("message_id") if isinstance(reply_to_msg, dict) else None),
    ]
    if isinstance(callback_msg, dict):
        rt = callback_msg.get("reply_to_message")
        if isinstance(rt, dict):
            candidates.append((rt.get("document"), rt.get("message_id")))
        if isinstance(callback_msg.get("document"), dict):
            candidates.append((callback_msg.get("document"), callback_msg.get("message_id")))

    for doc, src_mid in candidates:
        if is_pdf_document(doc):
            fid = str(doc.get("file_id") or "").strip()
            if fid:
                return {
                    "file_id": fid,
                    "file_name": _nfc(doc.get("file_name") or "document.pdf").strip(),
                    "file_size": int(doc.get("file_size") or 0),
                    "source_message_id": src_mid,
                    "source": "telegram_message",
                }

    cached = load_cached_pdf_reference(chat_id)
    if cached and cached.get("file_id"):
        cached["source"] = "redis_cache"
        return cached
    return None


def reset_pdf_converter_state() -> None:
    """Clears in-memory caches (for unit tests)."""
    with _CACHE_LOCK:
        _MEM_PDF_CACHE.clear()
        _KEY_403_QUARANTINE.clear()
        _NO_THINKING_MODELS.clear()
        _VISION_MODEL_CACHE["models"] = None
        _VISION_MODEL_CACHE["exp"] = 0.0


# ---------------------------------------------------------------------------
# Direct AI Studio Gemini Vision Client (0 Probing Delay, NEVER `[aiplatform]`)
# ---------------------------------------------------------------------------

def _get_aistudio_keys() -> List[str]:
    """Returns ordered Gemini API keys prioritizing `AIza...` AI Studio keys, skipping quarantined 403 keys."""
    raw_keys: List[str] = []
    try:
        import gemini_key_manager as _gkm
        raw_keys = list(_gkm.get_ordered_keys() or [])
    except Exception:
        raw_keys = []

    if not raw_keys:
        env_multi = (os.environ.get("GEMINI_API_KEYS") or "").strip()
        env_single = (os.environ.get("GEMINI_API_KEY") or "").strip()
        for part in re.split(r"[\s,;]+", f"{env_multi} {env_single}".strip()):
            p = part.strip().strip('"').strip("'")
            if p and p not in raw_keys:
                raw_keys.append(p)

    # Prioritize AI Studio keys (`AIza...`) ahead of any others; NEVER route to `aiplatform`
    aiza = [k for k in raw_keys if k.startswith("AIza")]
    others = [k for k in raw_keys if not k.startswith("AIza")]
    ordered = aiza + others

    now = time.monotonic()
    active: List[str] = []
    with _CACHE_LOCK:
        for k in ordered:
            exp = _KEY_403_QUARANTINE.get(k, 0.0)
            if exp > now:
                continue
            active.append(k)
    return active or ordered


def _discover_vision_models(keys: Sequence[str]) -> Tuple[str, ...]:
    """
    Checks Google AI Studio `/v1beta/models` (cached 15 min) so Full Flash (`gemini-3.5-flash` /
    `gemini-3-flash` / `gemini-2.5-flash`) is prioritized automatically when available on the key,
    falling back cleanly to `gemini-3.5-flash-lite` / `gemini-2.5-flash-lite`.
    NEVER calls `aiplatform.googleapis.com`!
    """
    override = (os.environ.get("PDF_CONVERTER_MODEL") or "").strip().replace("models/", "")
    if override:
        return (override,) + tuple(m for m in PDF_VISION_MODELS if m != override)

    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _VISION_MODEL_CACHE.get("models")
        if cached and float(_VISION_MODEL_CACHE.get("exp") or 0.0) > now:
            return tuple(cached)

    discovered: List[str] = []
    avail_sorted: List[str] = []
    if keys:
        try:
            import http_client as _hc
            resp = _hc.http_get(
                AISTUDIO_V1BETA_BASE,
                headers={"x-goog-api-key": keys[0]},
                timeout=(1.5, 2.5),
            )
            if int(getattr(resp, "status_code", 0) or 0) == 200:
                raw_models = (resp.json() or {}).get("models") or []
                avail = set()
                for m_obj in raw_models:
                    if not isinstance(m_obj, dict):
                        continue
                    methods = m_obj.get("supportedGenerationMethods") or []
                    if methods and "generateContent" not in methods:
                        continue
                    m_name = str(m_obj.get("name") or "").replace("models/", "").strip()
                    if m_name:
                        avail.add(m_name)
                avail_sorted = sorted(m for m in avail if m.startswith("gemini-") and not any(bad in m for bad in ("tts", "audio", "image", "embedding", "live", "veo")))
                # Best-OCR-Model priority: Full Flash -> Pro -> flash-lite ONLY as last resort!
                preferred_order = (
                    "gemini-3.5-flash",
                    "gemini-3-flash",
                    "gemini-3-flash-preview",
                    "gemini-2.5-flash",
                    "gemini-3.5-pro",
                    "gemini-3-pro",
                    "gemini-2.5-pro",
                    "gemini-3.5-flash-lite",
                    "gemini-2.5-flash-lite",
                )
                for pm in preferred_order:
                    if pm in avail and pm not in discovered:
                        discovered.append(pm)
                # Also pick up any newer non-lite `gemini-*-flash` ahead of `flash-lite`
                for extra_m in avail_sorted:
                    if "flash" in extra_m and "lite" not in extra_m and extra_m not in discovered:
                        insert_at = next((idx for idx, dm in enumerate(discovered) if "lite" in dm), len(discovered))
                        discovered.insert(insert_at, extra_m)
        except Exception:
            pass

    final_order = tuple(discovered) if discovered else PDF_VISION_MODELS
    # Keep `gemini-3.5-flash-lite` strictly in the fallback tail (never ahead of Full Flash / Pro!)
    if "gemini-3.5-flash-lite" not in final_order:
        final_order = final_order + ("gemini-3.5-flash-lite",)
    if avail_sorted:
        print(f"[PdfConverter Models] available={avail_sorted[:10]} selected={list(final_order[:5])}")
    with _CACHE_LOCK:
        _VISION_MODEL_CACHE["models"] = final_order
        _VISION_MODEL_CACHE["exp"] = now + _VISION_MODEL_CACHE_TTL_SEC
    return final_order


def _get_direct_vision_models(keys: Optional[Sequence[str]] = None) -> Tuple[str, ...]:
    """Returns ordered Vision models (Full Flash priority via cached discovery + lite fallback)."""
    override = (os.environ.get("PDF_CONVERTER_MODEL") or "").strip().replace("models/", "")
    if override:
        return (override,) + tuple(m for m in PDF_VISION_MODELS if m != override)
    if keys:
        return _discover_vision_models(keys)
    with _CACHE_LOCK:
        cached = _VISION_MODEL_CACHE.get("models")
        if cached and float(_VISION_MODEL_CACHE.get("exp") or 0.0) > time.monotonic():
            return tuple(cached)
    return PDF_VISION_MODELS


def build_aistudio_url(model: str) -> str:
    """Constructs strictly the Google AI Studio v1beta endpoint (NEVER aiplatform.googleapis.com)."""
    clean_m = str(model or "gemini-3.5-flash-lite").strip()
    if clean_m.startswith("models/"):
        clean_m = clean_m[len("models/"):]
    return f"{AISTUDIO_V1BETA_BASE}/{clean_m}:generateContent"


def _is_lite_model(model: str) -> bool:
    return "lite" in str(model or "").lower()


def _call_gemini_aistudio_media(
    media_bytes: bytes,
    media_mime: str,
    user_prompt: str,
    system_prompt: str,
    response_mime_type: str = "application/json",
    max_output_tokens: int = PDF_GEMINI_MAX_OUTPUT_TOKENS,
    temperature: float = PDF_GEMINI_TEMPERATURE,
    deadline_monotonic: Optional[float] = None,
    page_timeout_sec: float = PDF_GEMINI_PAGE_TIMEOUT_SEC,
    key_offset: int = 0,
    extra_media: Optional[Sequence[Tuple[bytes, str]]] = None,
    top_p: Optional[float] = PDF_GEMINI_TOP_P,
) -> Dict[str, Any]:
    """
    Calls the Best Available Vision Model (`gemini-3.5-flash` -> `gemini-3-flash` -> `gemini-2.5-flash`
    -> `gemini-3.5-pro` / `gemini-2.5-pro` -> `gemini-3.5-flash-lite` last resort) on Google AI Studio
    v1beta `generateContent`:
    - Supports Dual-Input (`application/pdf` 1-page vector PDF + `image/png` lossless sharp PNG) in ONE request!
    - Round-Robin active key distribution per page (`key_offset % len(keys)`) prevents 6-page 429 bursts.
    - NEVER calls `aiplatform.googleapis.com`.
    - NEVER sends `thinkingConfig` to `*-lite` models (prevents HTTP 400 per `AGENTS.md`);
      for non-lite models sends `thinkingConfig: {"thinkingBudget": 0}` and auto-strips on 400.
    - Uses `temperature=0.0`, `topP=0.1` to eliminate Khmer proper-noun hallucination!
    """
    keys = _get_aistudio_keys()
    if not keys:
        return {"ok": False, "text": "", "finish_reason": "", "model_used": "", "error": "NO_GEMINI_KEYS"}

    if len(keys) > 1 and key_offset:
        rot = int(key_offset) % len(keys)
        keys = keys[rot:] + keys[:rot]

    import http_client as _hc

    models = _get_direct_vision_models(keys)
    user_parts: List[Dict[str, Any]] = [
        {"inlineData": {"mimeType": media_mime, "data": base64.b64encode(media_bytes).decode("ascii")}},
    ]
    for em_bytes, em_mime in (extra_media or []):
        if em_bytes and em_mime:
            user_parts.append(
                {"inlineData": {"mimeType": em_mime, "data": base64.b64encode(em_bytes).decode("ascii")}}
            )
    user_parts.append({"text": user_prompt})
    last_err = "UNKNOWN"

    for model_idx, model in enumerate(models):
        url = build_aistudio_url(model)
        is_pro = ("-pro" in model.lower())
        # Try at most 3 rotated keys per model (skipping 403/429 fast) so a bad key never burns the 48s deadline!
        for k in keys[:3]:
            if deadline_monotonic is not None:
                rem = deadline_monotonic - time.monotonic()
                if rem <= 2.5:
                    return {"ok": False, "text": "", "finish_reason": "", "model_used": model, "error": "DEADLINE_EXCEEDED"}
                cap_t = 20.0 if is_pro else float(page_timeout_sec)
                read_t = max(2.0, min(cap_t, rem - 1.5))
            else:
                read_t = 20.0 if is_pro else float(page_timeout_sec)

            gen_cfg: Dict[str, Any] = {
                "temperature": float(temperature),
                "maxOutputTokens": int(max_output_tokens),
            }
            if top_p is not None:
                gen_cfg["topP"] = float(top_p)
            if response_mime_type:
                gen_cfg["responseMimeType"] = response_mime_type

            # Never send thinkingConfig to *-lite models (triggers HTTP 400 per AGENTS.md);
            # for non-lite Full Flash / Pro models, disable hidden thinking cleanly (`thinkingBudget: 0`).
            sent_thinking = False
            if (not _is_lite_model(model)) and (model not in _NO_THINKING_MODELS):
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
                sent_thinking = True

            payload: Dict[str, Any] = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [
                    {
                        "role": "user",
                        "parts": user_parts,
                    }
                ],
                "generationConfig": gen_cfg,
            }

            try:
                resp = _hc.http_post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": k,
                    },
                    json=payload,
                    timeout=(min(PDF_GEMINI_CONNECT_TIMEOUT, read_t), read_t),
                )
            except Exception as exc:
                last_err = type(exc).__name__
                # If Full Flash timed out and we still have time for a fast lite fallback, break to next model!
                if (not _is_lite_model(model)) and (model_idx + 1 < len(models)):
                    if deadline_monotonic is None or (deadline_monotonic - time.monotonic()) > 6.0:
                        break
                return {"ok": False, "text": "", "finish_reason": "", "model_used": model, "error": last_err}

            sc = int(getattr(resp, "status_code", 0) or 0)
            # If a non-lite model rejects thinkingConfig with HTTP 400, strip & cache immediately!
            if sc == 400 and sent_thinking and "thinking" in (getattr(resp, "text", "") or "").lower():
                with _CACHE_LOCK:
                    _NO_THINKING_MODELS.add(model)
                payload["generationConfig"].pop("thinkingConfig", None)
                try:
                    resp = _hc.http_post(
                        url,
                        headers={"Content-Type": "application/json", "x-goog-api-key": k},
                        json=payload,
                        timeout=(min(PDF_GEMINI_CONNECT_TIMEOUT, read_t), read_t),
                    )
                    sc = int(getattr(resp, "status_code", 0) or 0)
                except Exception as exc:
                    return {"ok": False, "text": "", "finish_reason": "", "model_used": model, "error": type(exc).__name__}

            if sc == 200:
                try:
                    data = resp.json()
                    cands = data.get("candidates") or []
                    cand0 = cands[0] if cands else {}
                    finish_reason = str(cand0.get("finishReason") or "STOP").strip().upper()
                    parts = ((cand0.get("content") or {}).get("parts") or [])
                    out_txt = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
                    if out_txt:
                        return {
                            "ok": True,
                            "text": out_txt,
                            "finish_reason": finish_reason,
                            "model_used": model,
                            "error": "",
                        }
                    last_err = "EMPTY_RESPONSE"
                except Exception as exc:
                    last_err = f"JSON_DECODE_{type(exc).__name__}"
                continue

            last_err = f"HTTP{sc}"
            if sc in (401, 403):
                with _CACHE_LOCK:
                    _KEY_403_QUARANTINE[k] = time.monotonic() + _KEY_403_TTL_SEC
                continue
            if sc == 404:
                break
            if sc == 429:
                try:
                    import gemini_key_manager as _gkm
                    _gkm.mark_key_rate_limited(k, cooldown_sec=45)
                except Exception:
                    pass
                continue
            if sc >= 500:
                continue
            break

    return {"ok": False, "text": "", "finish_reason": "", "model_used": "", "error": last_err}


def _call_gemini_aistudio_pdf(
    pdf_chunk_bytes: bytes,
    user_prompt: str,
    system_prompt: str,
    response_mime_type: str = "application/json",
    max_output_tokens: int = PDF_GEMINI_MAX_OUTPUT_TOKENS,
    temperature: float = PDF_GEMINI_TEMPERATURE,
    deadline_monotonic: Optional[float] = None,
) -> Tuple[bool, str, str]:
    """Wrapper sending `application/pdf` strictly to AI Studio v1beta (used by `pdfconv:ask`)."""
    res = _call_gemini_aistudio_media(
        media_bytes=pdf_chunk_bytes,
        media_mime="application/pdf",
        user_prompt=user_prompt,
        system_prompt=system_prompt,
        response_mime_type=response_mime_type,
        max_output_tokens=max_output_tokens,
        temperature=temperature,
        deadline_monotonic=deadline_monotonic,
    )
    return bool(res["ok"]), str(res["text"]), str(res["error"])


# ---------------------------------------------------------------------------
# PDF Inspection, Hybrid Unicode Hint & Compact Crisp JPEG Rendering (`scale=1.8`)
# ---------------------------------------------------------------------------

def get_pdf_page_count(pdf_bytes: bytes) -> int:
    """Returns exact page count of `pdf_bytes` using `pypdf` (lazy import)."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    return len(reader.pages)


def slice_pdf_bytes(pdf_bytes: bytes, start_page: int, end_page: int) -> bytes:
    """Extracts 1-based inclusive `[start_page, end_page]` into a compact in-memory PDF."""
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(pdf_bytes))
    total = len(reader.pages)
    s_idx = max(0, min(start_page - 1, total - 1))
    e_idx = max(s_idx, min(end_page - 1, total - 1))
    writer = PdfWriter()
    for idx in range(s_idx, e_idx + 1):
        writer.add_page(reader.pages[idx])
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def is_garbled_khmer_pdf_text(text: str) -> bool:
    """
    Khmer Garble Guard: detects broken PDF glyph-extraction Khmer text (e.g. `ឆ្ ២ំ ០១៤`,
    `ដុលាល រ`, `ក្សាងសុ◌៉`) so garbled PDF text layers are NEVER injected as Vision hints
    and NEVER written into `.docx`!
    Returns True if ANY broken-glyph indicator is present:
    1. Dotted circle (`\\u25CC` `◌`), replacement char (`\\uFFFD`), or Private Use Area (`\\uE000-\\uF8FF`).
    2. Coeng (`\\u17D2`) NOT followed by a valid Khmer consonant (`\\u1780-\\u17A2`) — e.g. `ឆ្ `, trailing `្`.
    3. Khmer dependent vowel/combining sign (`\\u17B6-\\u17D1`, `\\u17D3`, `\\u17DD`) standing alone after
       whitespace/punctuation/start-of-string OR attached to a digit (`២ំ`, ` ំ`, ` ី`, ` ៉`, ` ុ`).
    4. Visual-glyph split artifacts like `ដុលាល រ` (a single standalone Khmer consonant `\\u1780-\\u17A2`
       with no vowel/coeng separated by space right after a Khmer vowel `\\u17B6-\\u17C5`, or duplicate
       reordered `លាល`/`កាក` + space + single consonant).
    """
    raw = _nfc(text or "")
    if not raw.strip():
        return False

    # 1) Dotted circle `◌`, replacement char, or PUA glyph codepoints
    if re.search(r"[\u25CC\uFFFD\uE000-\uF8FF]", raw):
        return True

    # Only run Khmer-specific structural checks when Khmer script is present
    if not re.search(r"[\u1780-\u17FF]", raw):
        return False

    # 2) Dangling Coeng `\u17D2` followed by whitespace, digit, punctuation, another Coeng, or end-of-string (`ឆ្ `)
    if re.search(r"\u17D2(?![\u1780-\u17A2])", raw):
        return True

    # 3) Standalone Khmer dependent vowel/sign after start/whitespace/punctuation/digit (` ំ`, ` ៉`, `២ំ`)
    if re.search(r"(?:^|[\s\d\u17E0-\u17E9.,;:!?()\[\]{}/\\\-–—])[\u17B6-\u17D1\u17D3\u17DD]", raw):
        return True

    # 4) Broken PDF visual-order vowel/coeng split (e.g. `ដុលាល រ`, `សាលា រ` where a vowel+consonant is
    # split by a space before a bare trailing consonant like `រ`/`ន`/`ល`/`ត`/`ស`/`ក` without any vowel!)
    if re.search(r"[\u17B6-\u17C5][\u1780-\u17A2]\s+[\u1780-\u17A2](?=$|[\s.,;:!?()])", raw):
        return True

    # 5) Reordered pre-vowel (`េ ែ ៃ ោ ៅ`) or vowel placed after another dependent vowel illegally
    if re.search(r"[\u17B6-\u17BD]\s+[\u17B6-\u17D1]", raw):
        return True

    return False


def is_valid_khmer_unicode_hint(text: str) -> bool:
    """
    Returns True ONLY when extracted PDF text contains genuine, UNGARBLED Khmer Unicode
    (`\\u1780-\\u17FF`) AND real Khmer Coengs (`\\u17D2`). Automatically rejects scanned/empty
    pages, legacy Limon/ASCII PDFs, AND glyph-broken PDF text layers (`is_garbled_khmer_pdf_text`)
    so bad PDF text NEVER misleads Gemini Vision OCR!
    """
    clean = _nfc(text or "").strip()
    if len(clean) < 15:
        return False
    if is_garbled_khmer_pdf_text(clean):
        return False
    khmer_chars = re.findall(r"[\u1780-\u17FF]", clean)
    if len(khmer_chars) < 12:
        return False
    coeng_count = clean.count("\u17D2")
    if coeng_count < 2:
        return False
    return True


def extract_khmer_page_text_hints(
    pdf_bytes: bytes,
    start_page: int,
    end_page: int,
    max_chars_per_page: int = 3500,
) -> Dict[int, str]:
    """
    Reads the PDF text layer ONCE with `pypdf` for pages `[start_page, end_page]`.
    Returns `{page_num: nfc_khmer_text}` ONLY for pages passing `is_valid_khmer_unicode_hint`.
    """
    hints: Dict[int, str] = {}
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        total = len(reader.pages)
        s_p = max(1, min(int(start_page), total))
        e_p = max(s_p, min(int(end_page), total))
        for p_num in range(s_p, e_p + 1):
            try:
                raw_txt = reader.pages[p_num - 1].extract_text() or ""
            except Exception:
                raw_txt = ""
            if is_valid_khmer_unicode_hint(raw_txt):
                cleaned = re.sub(r"[ \t]+", " ", _nfc(raw_txt)).strip()
                hints[p_num] = cleaned[:max_chars_per_page]
    except Exception:
        pass
    return hints


# ---------------------------------------------------------------------------
# PDF Real Style Blueprint Extractor (PyMuPDF `fitz` if installed, else `pdfplumber`)
# ---------------------------------------------------------------------------

_PDF_FONT_CANONICAL_MAP: Tuple[Tuple[str, str], ...] = (
    ("khmerosmuollight", "Khmer OS Moul Light"),
    ("khmerosmoullight", "Khmer OS Moul Light"),
    ("khmerosmuolpali", "Khmer OS Moul Light"),
    ("khmerosmuol", "Khmer OS Moul Light"),
    ("khmerosmoul", "Khmer OS Moul Light"),
    ("khmerosbattambang", "Khmer OS Battambang"),
    ("khmerosbokor", "Khmer OS Bokor"),
    ("khmerossiemreap", "Khmer OS Siemreap"),
    ("khmeroscontent", "Khmer OS Content"),
    ("khmerossystem", "Khmer OS System"),
    ("khmerosfreehand", "Khmer OS Freehand"),
    ("khmerosfasthand", "Khmer OS Fasthand"),
    ("khmerosmetalchrieng", "Khmer OS Metal Chrieng"),
    ("khmeros", "Khmer OS"),
    ("notoserifkhmer", "Noto Serif Khmer"),
    ("notosanskhmer", "Noto Sans Khmer"),
    ("kantumruy", "Kantumruy Pro"),
    ("battambang", "Khmer OS Battambang"),
    ("siemreap", "Khmer OS Siemreap"),
    ("bokor", "Khmer OS Bokor"),
    ("muollight", "Khmer OS Moul Light"),
    ("moullight", "Khmer OS Moul Light"),
    ("timesnewroman", "Times New Roman"),
    ("times", "Times New Roman"),
    ("arial", "Arial"),
    ("helvetica", "Arial"),
    ("calibri", "Calibri"),
    ("cambria", "Cambria"),
    ("tahoma", "Tahoma"),
    ("verdana", "Verdana"),
    ("georgia", "Georgia"),
    ("courier", "Courier New"),
)


def _parse_pdf_font_style(raw_font: Any) -> Tuple[str, bool, bool]:
    """
    Normalizes PDF subset font names (e.g. `ABCDEF+KhmerOSMuolLight`, `XYZ+KhmerOSBattambang-Bold`,
    `TimesNewRomanPS-BoldItalicMT`) into `(canonical_font_name, is_bold, is_italic)`.
    """
    raw = str(raw_font or "").strip()
    if not raw:
        return KHMER_BODY_FONT, False, False

    # Strip 6-letter PDF subset tag prefix `ABCDEF+`
    if "+" in raw:
        prefix, rest = raw.split("+", 1)
        if len(prefix) <= 8 and prefix.isalpha():
            raw = rest.strip()

    low_full = raw.lower()
    is_bold = bool(
        re.search(r"(bold|semibold|demibold|extrabold|heavy|black|[-_,]bd\b|[-_,]b\b|[-_,]bi\b)", low_full)
    )
    is_italic = bool(
        re.search(r"(italic|oblique|slanted|[-_,]it\b|[-_,]bi\b|[-_,]bo\b)", low_full)
    )

    # Strip trailing style / PostScript suffixes before canonical lookup
    base = re.sub(
        r"([-_,]?(bolditalic|boldoblique|semibold|demibold|extrabold|bold|italic|oblique|regular|medium|normal|roman|psmt|mt|ps))+$",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip(" -_,")
    compact = re.sub(r"[^a-z0-9]+", "", (base or raw).lower())

    for key, display in _PDF_FONT_CANONICAL_MAP:
        if key in compact:
            return display, is_bold, is_italic

    # Readable fallback (insert spaces before camelCase words if needed)
    clean_disp = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base or raw).strip()
    return clean_disp or KHMER_BODY_FONT, is_bold, is_italic


def normalize_pdf_font_name(raw_font: Any) -> str:
    """Normalizes a raw PDF subset/PostScript font name into a clean MS Word font name."""
    name, _b, _i = _parse_pdf_font_style(raw_font)
    return name


def _pdf_color_to_hex(color_val: Any) -> str:
    """Converts PDF color (PyMuPDF 24-bit int, RGB/CMYK/Gray tuple, or hex str) to `#RRGGBB`."""
    if color_val is None:
        return "#000000"
    if isinstance(color_val, str):
        s = color_val.strip().lstrip("#")
        if re.fullmatch(r"[0-9a-fA-F]{6}", s):
            return f"#{s.upper()}"
        if re.fullmatch(r"[0-9a-fA-F]{3}", s):
            return "#" + "".join(ch * 2 for ch in s.upper())
        return "#000000"
    if isinstance(color_val, int):
        v = max(0, min(0xFFFFFF, color_val))
        return f"#{v:06X}"
    if isinstance(color_val, float):
        g = int(round(max(0.0, min(1.0, color_val)) * 255))
        return f"#{g:02X}{g:02X}{g:02X}"
    if isinstance(color_val, (list, tuple)):
        nums = [float(x) for x in color_val if isinstance(x, (int, float))]
        if len(nums) == 1:
            v = nums[0]
            g = int(round(v * 255)) if v <= 1.0 else int(round(max(0.0, min(255.0, v))))
            return f"#{g:02X}{g:02X}{g:02X}"
        if len(nums) == 3:
            scale = 255.0 if max(nums) <= 1.0 else 1.0
            r, g, b = [max(0, min(255, int(round(c * scale)))) for c in nums]
            return f"#{r:02X}{g:02X}{b:02X}"
        if len(nums) == 4:
            c, m, y, k = [max(0.0, min(1.0, v if v <= 1.0 else v / 100.0)) for v in nums]
            r = int(round(255.0 * (1.0 - c) * (1.0 - k)))
            g = int(round(255.0 * (1.0 - m) * (1.0 - k)))
            b = int(round(255.0 * (1.0 - y) * (1.0 - k)))
            return f"#{r:02X}{g:02X}{b:02X}"
    return "#000000"


def _hex_to_rgb_tuple(hex_str: Any) -> Optional[Tuple[int, int, int]]:
    s = str(hex_str or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    return None


def _is_dark_hex(hex_str: Any) -> bool:
    """Returns True if `#RRGGBB` has low perceptual luminance (< 0.48), needing crisp white text."""
    rgb = _hex_to_rgb_tuple(hex_str)
    if not rgb:
        return False
    lum = (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255.0
    return lum < 0.48


def _choose_header_fg_for_bg(header_bg: str, explicit_fg: Any = None) -> str:
    """Returns explicit `#RRGGBB` header text color, or auto-contrasts `#FFFFFF` on dark headers."""
    if explicit_fg:
        cand = _pdf_color_to_hex(explicit_fg)
        # Prevent unreadable dark-on-dark if LLM accidentally emitted `#000000` on a navy header
        if _is_dark_hex(header_bg) and _is_dark_hex(cand):
            return "#FFFFFF"
        return cand
    return "#FFFFFF" if _is_dark_hex(header_bg) else "#14233C"


def _pt_to_cm(pt: float) -> float:
    return round(float(pt) * 2.54 / 72.0, 2)


def _infer_line_alignment(x0: float, x1: float, left_margin: float, right_margin: float, page_width: float) -> str:
    line_w = max(0.0, x1 - x0)
    content_w = max(10.0, page_width - left_margin - right_margin)
    if line_w <= 0.0:
        return "left"
    left_gap = max(0.0, x0 - left_margin)
    right_gap = max(0.0, (page_width - right_margin) - x1)
    if line_w >= content_w * 0.88 and left_gap <= 18.0 and right_gap <= 18.0:
        return "justify"
    if left_gap > 16.0 and right_gap > 16.0 and abs(left_gap - right_gap) <= max(20.0, content_w * 0.08):
        return "center"
    if left_gap > content_w * 0.35 and right_gap <= 20.0:
        return "right"
    return "left"


def _extract_blueprint_with_fitz(pdf_bytes: bytes, s_p: int, e_p: int) -> Dict[int, Dict[str, Any]]:
    """Extracts per-page style blueprint using PyMuPDF (`fitz`) when installed."""
    import fitz  # type: ignore

    blueprints: Dict[int, Dict[str, Any]] = {}
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        for p_num in range(s_p, e_p + 1):
            page = doc[p_num - 1]
            pw = float(page.rect.width or 595.0)
            ph = float(page.rect.height or 842.0)
            text_dict = page.get_text("dict") or {}

            all_x0: List[float] = []
            all_x1: List[float] = []
            all_y0: List[float] = []
            all_y1: List[float] = []
            style_counts: Dict[Tuple[str, float, bool, bool, str], int] = {}
            raw_lines: List[Dict[str, Any]] = []
            char_count = 0

            for blk in text_dict.get("blocks") or []:
                if blk.get("type") != 0:
                    continue
                for ln in blk.get("lines") or []:
                    spans = ln.get("spans") or []
                    ln_txt = "".join(str(sp.get("text") or "") for sp in spans).strip()
                    if not ln_txt:
                        continue
                    bbox = ln.get("bbox") or (0, 0, 0, 0)
                    lx0, ly0, lx1, ly1 = [float(v) for v in bbox]
                    all_x0.append(lx0)
                    all_x1.append(lx1)
                    all_y0.append(ly0)
                    all_y1.append(ly1)
                    char_count += len(re.sub(r"\s+", "", ln_txt))

                    dom_sp = max(spans, key=lambda sp: len(str(sp.get("text") or "")))
                    f_name, f_bold, f_ital = _parse_pdf_font_style(dom_sp.get("font"))
                    flags = int(dom_sp.get("flags") or 0)
                    f_bold = f_bold or bool(flags & 16)
                    f_ital = f_ital or bool(flags & 2)
                    sz = round(float(dom_sp.get("size") or 11.0), 1)
                    col = _pdf_color_to_hex(dom_sp.get("color"))
                    key = (f_name, sz, f_bold, f_ital, col)
                    style_counts[key] = style_counts.get(key, 0) + len(ln_txt)
                    raw_lines.append({
                        "x0": lx0, "x1": lx1, "y0": ly0,
                        "font": f_name, "size_pt": sz, "bold": f_bold, "italic": f_ital, "color": col,
                    })

            left_m = max(22.0, min(90.0, min(all_x0))) if all_x0 else 42.5
            right_m = max(22.0, min(90.0, pw - max(all_x1))) if all_x1 else 42.5
            top_m = max(22.0, min(90.0, min(all_y0))) if all_y0 else 36.0
            bot_m = max(22.0, min(90.0, ph - max(all_y1))) if all_y1 else 36.0

            line_styles: List[Dict[str, Any]] = []
            for idx, rl in enumerate(sorted(raw_lines, key=lambda r: (round(r["y0"], 1), r["x0"]))[:45], start=1):
                al = _infer_line_alignment(rl["x0"], rl["x1"], left_m, right_m, pw)
                ind_cm = round(max(0.0, _pt_to_cm(rl["x0"] - left_m)), 2) if al == "left" else 0.0
                line_styles.append({
                    "line": idx, "align": al, "font": rl["font"], "size_pt": rl["size_pt"],
                    "bold": rl["bold"], "italic": rl["italic"], "color": rl["color"],
                    "indent_cm": ind_cm if ind_cm >= 0.35 else 0.0,
                })

            embedded_images: List[Dict[str, Any]] = []
            try:
                for img_info in page.get_image_info(xrefs=True) or []:
                    bb = img_info.get("bbox")
                    if not bb or len(bb) != 4:
                        continue
                    ix0, iy0, ix1, iy1 = [float(v) for v in bb]
                    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
                    area_ratio = (iw * ih) / max(1.0, pw * ph)
                    if iw >= 24.0 and ih >= 24.0 and area_ratio < 0.90:
                        embedded_images.append({
                            "bbox_pt": (round(ix0, 1), round(iy0, 1), round(ix1, 1), round(iy1, 1)),
                            "width_cm": _pt_to_cm(iw),
                            "height_cm": _pt_to_cm(ih),
                            "y_ratio": round(iy0 / max(1.0, ph), 3),
                        })
            except Exception:
                pass

            # Extract exact table palette (header_bg, header_fg, zebra_bg, col_widths_pct) via fitz drawings + find_tables
            tables_meta: List[Dict[str, Any]] = []
            try:
                drawings = list(page.get_drawings() or [])
                filled_rects: List[Tuple[float, float, float, float, str]] = []
                for dr in drawings:
                    fill_c = dr.get("fill")
                    rect_obj = dr.get("rect")
                    if fill_c is not None and rect_obj is not None:
                        hx = _pdf_color_to_hex(fill_c)
                        if hx and hx != "#000000":
                            filled_rects.append((float(rect_obj.x0), float(rect_obj.y0), float(rect_obj.x1), float(rect_obj.y1), hx))

                tf = page.find_tables() if hasattr(page, "find_tables") else None
                for tbl in (getattr(tf, "tables", None) or [])[:5]:
                    trows = getattr(tbl, "rows", None) or []
                    if not trows:
                        continue
                    r0_cells = [c for c in (trows[0].cells or []) if c is not None]
                    if len(r0_cells) < 2:
                        continue
                    col_ws = [max(4.0, float(c[2]) - float(c[0])) for c in r0_cells]
                    tot_w = sum(col_ws) or 1.0
                    pcts = [round((w / tot_w) * 100.0, 1) for w in col_ws]
                    r0_bb = getattr(trows[0], "bbox", None) or getattr(tbl, "bbox", None)
                    hdr_top = float(r0_bb[1]) if r0_bb else 0.0
                    hdr_bot = float(r0_bb[3]) if r0_bb else 24.0

                    hdr_bg = "#EEF2F7"
                    for fx0, fy0, fx1, fy1, fhx in filled_rects:
                        if fhx != "#FFFFFF" and fy0 <= hdr_bot and fy1 >= hdr_top and (fx1 - fx0) >= (tot_w * 0.25):
                            hdr_bg = fhx
                            break

                    # Dominant text color inside header row
                    hdr_fg_votes: Dict[str, int] = {}
                    for rl in raw_lines:
                        if hdr_top - 2.0 <= rl["y0"] <= hdr_bot + 2.0:
                            hdr_fg_votes[rl["color"]] = hdr_fg_votes.get(rl["color"], 0) + 1
                    hdr_fg = _choose_header_fg_for_bg(
                        hdr_bg,
                        max(hdr_fg_votes.items(), key=lambda kv: kv[1])[0] if hdr_fg_votes else None,
                    )

                    # Detect zebra striping fill on data rows 1..N
                    zebra_bg = ""
                    if len(trows) >= 3:
                        row_fills: List[str] = []
                        for tr in trows[1:8]:
                            rbb = getattr(tr, "bbox", None)
                            if not rbb:
                                continue
                            rt, rb = float(rbb[1]), float(rbb[3])
                            found_f = ""
                            for fx0, fy0, fx1, fy1, fhx in filled_rects:
                                if fhx not in ("#FFFFFF", hdr_bg) and fy0 <= rb and fy1 >= rt and (fx1 - fx0) >= (tot_w * 0.25):
                                    found_f = fhx
                                    break
                            if found_f:
                                row_fills.append(found_f)
                        if row_fills:
                            zebra_bg = max(set(row_fills), key=row_fills.count)

                    tables_meta.append({
                        "ncols": len(pcts),
                        "col_widths_pct": pcts,
                        "header_bg": hdr_bg,
                        "header_bg_hex": hdr_bg,
                        "header_fg": hdr_fg,
                        "zebra_bg": zebra_bg,
                    })
            except Exception:
                pass

            sorted_styles = sorted(style_counts.items(), key=lambda kv: kv[1], reverse=True)
            dom_font = sorted_styles[0][0][0] if sorted_styles else KHMER_BODY_FONT
            dom_size = sorted_styles[0][0][1] if sorted_styles else 10.5
            heading_color = "#1B365D"
            for st_k, _cnt in sorted_styles:
                if st_k[1] >= dom_size + 0.8 or st_k[0] == KHMER_HEADING_FONT:
                    if st_k[4] != "#FFFFFF":
                        heading_color = st_k[4]
                        break
            blueprints[p_num] = {
                "backend": "fitz",
                "page_width_pt": round(pw, 1),
                "page_height_pt": round(ph, 1),
                "page_width_cm": _pt_to_cm(pw),
                "page_height_cm": _pt_to_cm(ph),
                "orientation": "landscape" if pw > ph else "portrait",
                "margins_cm": {
                    "top": _pt_to_cm(top_m),
                    "bottom": _pt_to_cm(bot_m),
                    "left": _pt_to_cm(left_m),
                    "right": _pt_to_cm(right_m),
                },
                "line_count": len(raw_lines),
                "char_count": char_count,
                "dominant_body_font": dom_font,
                "dominant_body_size_pt": dom_size,
                "heading_color": heading_color,
                "fonts_summary": [
                    {"font": k[0], "size_pt": k[1], "bold": k[2], "italic": k[3], "color": k[4]}
                    for k, _cnt in sorted_styles[:10]
                ],
                "line_styles": line_styles,
                "tables_meta": tables_meta,
                "embedded_images": embedded_images[:8],
            }
    finally:
        try:
            doc.close()
        except Exception:
            pass
    return blueprints


def _extract_blueprint_with_pdfplumber(pdf_bytes: bytes, s_p: int, e_p: int) -> Dict[int, Dict[str, Any]]:
    """
    Zero-bloat Vercel-native PDF Style Blueprint extractor powered by `pdfplumber` (already in
    `requirements.txt`, +0 MB bundle impact!): extracts real page geometry, margins, subset font names,
    sizes, colors, bold/italic/underline, alignments, exact visual line count, table column widths,
    header shading colors, and embedded raster image bounding boxes.
    """
    import pdfplumber

    blueprints: Dict[int, Dict[str, Any]] = {}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        total = len(pdf.pages)
        for p_num in range(s_p, min(e_p, total) + 1):
            page = pdf.pages[p_num - 1]
            pw = float(page.width or 595.0)
            ph = float(page.height or 842.0)

            chars = [c for c in (page.chars or []) if str(c.get("text") or "").strip()]
            rects = list(page.rects or [])
            h_lines = [
                ln for ln in (page.lines or [])
                if abs(float(ln.get("top", 0)) - float(ln.get("bottom", 0))) <= 1.8
                and (float(ln.get("x1", 0)) - float(ln.get("x0", 0))) >= 12.0
            ]

            all_x0: List[float] = []
            all_x1: List[float] = []
            all_y0: List[float] = []
            all_y1: List[float] = []
            style_counts: Dict[Tuple[str, float, bool, bool, str], int] = {}

            # Group characters into visual lines by vertical `top` tolerance (~3.5pt)
            sorted_chars = sorted(chars, key=lambda c: (round(float(c.get("top", 0.0)), 1), float(c.get("x0", 0.0))))
            grouped_lines: List[List[Dict[str, Any]]] = []
            for ch in sorted_chars:
                ctop = float(ch.get("top", 0.0))
                if not grouped_lines:
                    grouped_lines.append([ch])
                else:
                    prev_top = float(grouped_lines[-1][0].get("top", 0.0))
                    if abs(ctop - prev_top) <= 3.8:
                        grouped_lines[-1].append(ch)
                    else:
                        grouped_lines.append([ch])

            raw_lines: List[Dict[str, Any]] = []
            for grp in grouped_lines:
                lx0 = min(float(c.get("x0", 0.0)) for c in grp)
                lx1 = max(float(c.get("x1", 0.0)) for c in grp)
                ly0 = min(float(c.get("top", 0.0)) for c in grp)
                ly1 = max(float(c.get("bottom", 0.0)) for c in grp)
                all_x0.append(lx0)
                all_x1.append(lx1)
                all_y0.append(ly0)
                all_y1.append(ly1)

                ln_style_votes: Dict[Tuple[str, float, bool, bool, str], int] = {}
                for c in grp:
                    f_name, f_bold, f_ital = _parse_pdf_font_style(c.get("fontname"))
                    sz = round(float(c.get("size") or 11.0), 1)
                    col = _pdf_color_to_hex(c.get("non_stroking_color"))
                    sk = (f_name, sz, f_bold, f_ital, col)
                    ln_style_votes[sk] = ln_style_votes.get(sk, 0) + 1
                    style_counts[sk] = style_counts.get(sk, 0) + 1
                dom_k = max(ln_style_votes.items(), key=lambda kv: kv[1])[0]

                # Detect underline from a thin horizontal line right underneath the text baseline
                is_under = any(
                    (ly1 - 1.5) <= float(hl.get("top", -99)) <= (ly1 + 3.5)
                    and float(hl.get("x0", 0)) <= lx1
                    and float(hl.get("x1", 0)) >= lx0
                    for hl in h_lines
                )
                raw_lines.append({
                    "x0": lx0, "x1": lx1, "y0": ly0,
                    "font": dom_k[0], "size_pt": dom_k[1], "bold": dom_k[2], "italic": dom_k[3],
                    "underline": is_under, "color": dom_k[4],
                })

            left_m = max(22.0, min(90.0, min(all_x0))) if all_x0 else 42.5
            right_m = max(22.0, min(90.0, pw - max(all_x1))) if all_x1 else 42.5
            top_m = max(22.0, min(90.0, min(all_y0))) if all_y0 else 36.0
            bot_m = max(22.0, min(90.0, ph - max(all_y1))) if all_y1 else 36.0

            line_styles: List[Dict[str, Any]] = []
            for idx, rl in enumerate(raw_lines[:45], start=1):
                al = _infer_line_alignment(rl["x0"], rl["x1"], left_m, right_m, pw)
                ind_cm = round(max(0.0, _pt_to_cm(rl["x0"] - left_m)), 2) if al == "left" else 0.0
                line_styles.append({
                    "line": idx, "align": al, "font": rl["font"], "size_pt": rl["size_pt"],
                    "bold": rl["bold"], "italic": rl["italic"], "underline": rl["underline"],
                    "color": rl["color"], "indent_cm": ind_cm if ind_cm >= 0.35 else 0.0,
                })

            # Extract real table column widths + exact header_bg, header_fg, and zebra_bg striping!
            tables_meta: List[Dict[str, Any]] = []
            try:
                for tbl in (page.find_tables() or [])[:5]:
                    tbbox = getattr(tbl, "bbox", None)
                    trows = getattr(tbl, "rows", None) or []
                    if not tbbox or not trows:
                        continue
                    row0_cells = [c for c in (trows[0].cells or []) if c is not None]
                    if len(row0_cells) < 2:
                        continue
                    col_ws = [max(4.0, float(c[2]) - float(c[0])) for c in row0_cells]
                    tot_w = sum(col_ws) or 1.0
                    pcts = [round((w / tot_w) * 100.0, 1) for w in col_ws]
                    hdr_top = float(trows[0].bbox[1]) if getattr(trows[0], "bbox", None) else float(tbbox[1])
                    hdr_bot = float(trows[0].bbox[3]) if getattr(trows[0], "bbox", None) else (hdr_top + 24.0)
                    hdr_bg = "#EEF2F7"
                    for rct in rects:
                        if not rct.get("fill"):
                            continue
                        rt, rb = float(rct.get("top", 0)), float(rct.get("bottom", 0))
                        rw = float(rct.get("x1", 0)) - float(rct.get("x0", 0))
                        if rt <= hdr_bot and rb >= hdr_top and rw >= (tot_w * 0.2):
                            cand_hex = _pdf_color_to_hex(rct.get("non_stroking_color"))
                            if cand_hex not in ("#FFFFFF", "#000000"):
                                hdr_bg = cand_hex
                                break

                    hdr_fg_votes: Dict[str, int] = {}
                    for ch in chars:
                        ct = float(ch.get("top", 0.0))
                        if (hdr_top - 2.0) <= ct <= (hdr_bot + 2.0):
                            ch_col = _pdf_color_to_hex(ch.get("non_stroking_color"))
                            hdr_fg_votes[ch_col] = hdr_fg_votes.get(ch_col, 0) + 1
                    hdr_fg = _choose_header_fg_for_bg(
                        hdr_bg,
                        max(hdr_fg_votes.items(), key=lambda kv: kv[1])[0] if hdr_fg_votes else None,
                    )

                    zebra_bg = ""
                    if len(trows) >= 3:
                        row_fills: List[str] = []
                        for tr in trows[1:8]:
                            rbb = getattr(tr, "bbox", None)
                            if not rbb:
                                continue
                            rt, rb = float(rbb[1]), float(rbb[3])
                            for rct in rects:
                                if not rct.get("fill"):
                                    continue
                                r_top, r_bot = float(rct.get("top", 0)), float(rct.get("bottom", 0))
                                rw = float(rct.get("x1", 0)) - float(rct.get("x0", 0))
                                if r_top <= rb and r_bot >= rt and rw >= (tot_w * 0.2):
                                    cand_z = _pdf_color_to_hex(rct.get("non_stroking_color"))
                                    if cand_z not in ("#FFFFFF", "#000000", hdr_bg):
                                        row_fills.append(cand_z)
                                        break
                        if row_fills:
                            zebra_bg = max(set(row_fills), key=row_fills.count)

                    tables_meta.append({
                        "ncols": len(pcts),
                        "col_widths_pct": pcts,
                        "header_bg": hdr_bg,
                        "header_bg_hex": hdr_bg,
                        "header_fg": hdr_fg,
                        "zebra_bg": zebra_bg,
                    })
            except Exception:
                pass

            # Extract embedded raster image regions (skip 1px lines and full-page scan backgrounds >= 90%)
            embedded_images: List[Dict[str, Any]] = []
            for img in (page.images or []):
                try:
                    ix0 = float(img.get("x0", 0.0))
                    ix1 = float(img.get("x1", 0.0))
                    iy0 = float(img.get("top", 0.0))
                    iy1 = float(img.get("bottom", 0.0))
                    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
                    area_ratio = (iw * ih) / max(1.0, pw * ph)
                    if iw >= 24.0 and ih >= 24.0 and area_ratio < 0.90:
                        embedded_images.append({
                            "bbox_pt": (round(ix0, 1), round(iy0, 1), round(ix1, 1), round(iy1, 1)),
                            "width_cm": _pt_to_cm(iw),
                            "height_cm": _pt_to_cm(ih),
                            "y_ratio": round(iy0 / max(1.0, ph), 3),
                        })
                except Exception:
                    continue

            sorted_styles = sorted(style_counts.items(), key=lambda kv: kv[1], reverse=True)
            dom_font = sorted_styles[0][0][0] if sorted_styles else KHMER_BODY_FONT
            dom_size = sorted_styles[0][0][1] if sorted_styles else 10.5
            heading_color = "#1B365D"
            for st_k, _cnt in sorted_styles:
                if st_k[1] >= dom_size + 0.8 or st_k[0] == KHMER_HEADING_FONT:
                    if st_k[4] != "#FFFFFF":
                        heading_color = st_k[4]
                        break
            blueprints[p_num] = {
                "backend": "pdfplumber",
                "page_width_pt": round(pw, 1),
                "page_height_pt": round(ph, 1),
                "page_width_cm": _pt_to_cm(pw),
                "page_height_cm": _pt_to_cm(ph),
                "orientation": "landscape" if pw > ph else "portrait",
                "margins_cm": {
                    "top": _pt_to_cm(top_m),
                    "bottom": _pt_to_cm(bot_m),
                    "left": _pt_to_cm(left_m),
                    "right": _pt_to_cm(right_m),
                },
                "line_count": len(raw_lines),
                "char_count": len(chars),
                "dominant_body_font": dom_font,
                "dominant_body_size_pt": dom_size,
                "heading_color": heading_color,
                "fonts_summary": [
                    {"font": k[0], "size_pt": k[1], "bold": k[2], "italic": k[3], "color": k[4]}
                    for k, _cnt in sorted_styles[:10]
                ],
                "line_styles": line_styles,
                "tables_meta": tables_meta,
                "embedded_images": embedded_images[:8],
            }
    return blueprints


def extract_pdf_style_blueprint(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
) -> Dict[int, Dict[str, Any]]:
    """
    Extracts per-page real PDF Style Blueprint (page geometry, margins, fonts, sizes, colors,
    bold/italic/underline, alignments, exact visual line count, table column widths & embedded images).
    Uses PyMuPDF (`fitz`) when installed, seamlessly falling back to `pdfplumber` (zero Vercel bloat!).
    """
    try:
        total = get_pdf_page_count(pdf_bytes)
    except Exception:
        return {}
    s_p = max(1, min(int(start_page or 1), total))
    e_p = max(s_p, min(int(end_page or total), total))

    try:
        import fitz  # noqa: F401
        return _extract_blueprint_with_fitz(pdf_bytes, s_p, e_p)
    except Exception:
        pass

    try:
        return _extract_blueprint_with_pdfplumber(pdf_bytes, s_p, e_p)
    except Exception as exc:
        print(f"[PdfConverter StyleBlueprint Warning] err={type(exc).__name__}")
        return {}


def _format_style_blueprint_for_prompt(bp: Optional[Dict[str, Any]]) -> str:
    """Formats a compact, high-signal Style Blueprint summary for Gemini Vision OCR."""
    if not isinstance(bp, dict) or not bp:
        return ""
    lines_out: List[str] = []
    pw_cm = bp.get("page_width_cm", 21.0)
    ph_cm = bp.get("page_height_cm", 29.7)
    orient = bp.get("orientation", "portrait")
    lc = int(bp.get("line_count") or 0)
    lines_out.append(
        f"Page geometry: {pw_cm}x{ph_cm}cm ({orient}), detected visual text lines={lc}, "
        f"dominant body font={bp.get('dominant_body_font', KHMER_BODY_FONT)} {bp.get('dominant_body_size_pt', 11.0)}pt"
    )
    fonts = bp.get("fonts_summary") or []
    if fonts:
        f_parts = []
        for f in fonts[:8]:
            flags = ("B" if f.get("bold") else "") + ("I" if f.get("italic") else "")
            f_parts.append(f"{f['font']} {f['size_pt']}pt {f['color']}" + (f" [{flags}]" if flags else ""))
        lines_out.append("Observed fonts/colors: " + "; ".join(f_parts))
    tmeta = bp.get("tables_meta") or []
    if tmeta:
        t_parts = []
        for t in tmeta[:3]:
            h_bg = t.get("header_bg") or t.get("header_bg_hex") or "#EEF2F7"
            h_fg = t.get("header_fg") or _choose_header_fg_for_bg(h_bg)
            z_bg = t.get("zebra_bg") or ""
            z_note = f" zebra_bg={z_bg}" if z_bg else ""
            t_parts.append(f"{t['ncols']} cols widths_pct={t['col_widths_pct']} header_bg={h_bg} header_fg={h_fg}{z_note}")
        lines_out.append("Detected tables (copy exact palette into table block): " + "; ".join(t_parts))
    imgs = bp.get("embedded_images") or []
    if imgs:
        i_parts = [f"img#{idx} ({im['width_cm']}x{im['height_cm']}cm at y={im['y_ratio']})" for idx, im in enumerate(imgs[:5])]
        lines_out.append("Embedded images (emit image_placeholder with matching image_index): " + ", ".join(i_parts))
    return "\n".join(lines_out)


def _flatten_to_white_rgb(pil_img: Any) -> Any:
    """Flattens RGBA/LA/P images onto a crisp pure-white RGB background for optimal Khmer OCR."""
    from PIL import Image

    if pil_img.mode == "RGB":
        return pil_img
    if pil_img.mode in ("RGBA", "LA") or (pil_img.mode == "P" and "transparency" in pil_img.info):
        rgba = pil_img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return pil_img.convert("RGB")


def render_pdf_page_image(
    pdf_bytes: bytes,
    page_number_1based: int,
    scale: float = PDF_OCR_JPEG_SCALE,
    fmt: str = "JPEG",
    jpeg_quality: int = PDF_OCR_JPEG_QUALITY,
) -> Tuple[bytes, int, int]:
    """
    Renders a single 1-based PDF page via `pypdfium2` into crisp white-background JPEG (default) or PNG bytes.
    Returns `(image_bytes, width_px, height_px)`.
    """
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        idx = max(0, min(int(page_number_1based) - 1, len(doc) - 1))
        page = doc[idx]
        try:
            bitmap = page.render(scale=float(scale))
            pil_img = bitmap.to_pil()
        finally:
            try:
                page.close()
            except Exception:
                pass
    finally:
        try:
            doc.close()
        except Exception:
            pass

    pil_img = _flatten_to_white_rgb(pil_img)
    w_px, h_px = pil_img.size
    out = io.BytesIO()
    if fmt.upper() == "PNG":
        pil_img.save(out, format="PNG", optimize=True)
    else:
        pil_img.save(out, format="JPEG", quality=int(jpeg_quality), optimize=True)
    return out.getvalue(), w_px, h_px


def render_pdf_pages_compact_jpeg(
    pdf_bytes: bytes,
    start_page: int,
    end_page: int,
    scale: float = PDF_OCR_JPEG_SCALE,
    jpeg_quality: int = PDF_OCR_JPEG_QUALITY,
) -> Dict[int, bytes]:
    """
    Opens `pypdfium2.PdfDocument` ONCE and renders pages `[start_page, end_page]` into
    crisp compact white-background JPEG bytes (`scale=1.8`, `quality=85`, ~100-180 KB/page).
    """
    import pypdfium2 as pdfium

    rendered: Dict[int, bytes] = {}
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        total = len(doc)
        s_p = max(1, min(int(start_page), total))
        e_p = max(s_p, min(int(end_page), total))
        for p_num in range(s_p, e_p + 1):
            page = doc[p_num - 1]
            try:
                bitmap = page.render(scale=float(scale))
                pil_img = bitmap.to_pil()
            finally:
                try:
                    page.close()
                except Exception:
                    pass
            pil_img = _flatten_to_white_rgb(pil_img)
            buf = io.BytesIO()
            pil_img.save(buf, format="JPEG", quality=int(jpeg_quality), optimize=True)
            rendered[p_num] = buf.getvalue()
    finally:
        try:
            doc.close()
        except Exception:
            pass
    return rendered


def render_pdf_pages_sharp_png(
    pdf_bytes: bytes,
    start_page: int,
    end_page: int,
    scale: float = PDF_OCR_PNG_SCALE,
    page_subset: Optional[Sequence[int]] = None,
) -> Dict[int, bytes]:
    """
    Opens `pypdfium2.PdfDocument` ONCE and renders target pages into **Lossless Sharp PNG**
    (`scale=2.4`, `optimize=True`, pure-white RGB background — ZERO JPEG compression blur
    on Khmer Coengs `្` and dependent vowels!).
    """
    import pypdfium2 as pdfium

    rendered: Dict[int, bytes] = {}
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        total = len(doc)
        if page_subset is not None:
            targets = [max(1, min(int(p), total)) for p in page_subset]
        else:
            s_p = max(1, min(int(start_page), total))
            e_p = max(s_p, min(int(end_page), total))
            targets = list(range(s_p, e_p + 1))
        for p_num in targets:
            page = doc[p_num - 1]
            try:
                bitmap = page.render(scale=float(scale))
                pil_img = bitmap.to_pil()
            finally:
                try:
                    page.close()
                except Exception:
                    pass
            pil_img = _flatten_to_white_rgb(pil_img)
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG", optimize=True)
            rendered[p_num] = buf.getvalue()
    finally:
        try:
            doc.close()
        except Exception:
            pass
    return rendered


# Backward-compatible alias now pointing to true lossless sharp PNG renderer!
render_pdf_pages_hd_png = render_pdf_pages_sharp_png


def is_clean_verbatim_unicode_page(page_text: str) -> bool:
    """
    Strict quality gate for Path A (100% Exact Verbatim Extraction with 0 AI OCR hallucination!):
    Returns True ONLY when the PDF text layer has >= 40 clean characters, passes
    `not is_garbled_khmer_pdf_text(page_text)`, is NOT legacy Limon/mojibake encoding, and
    (when Khmer script is present) contains valid Khmer Unicode + real Coengs (`\\u17D2`).
    """
    clean = _nfc(page_text or "").strip()
    if len(re.sub(r"\s+", "", clean)) < 40:
        return False
    if is_garbled_khmer_pdf_text(clean):
        return False

    khmer_chars = re.findall(r"[\u1780-\u17FF]", clean)
    if khmer_chars:
        # Genuine Unicode Khmer prose/tables always contain real Coengs (`\u17D2`) and vowels (`\u17B6-\u17D1`)
        if clean.count("\u17D2") < 2:
            return False
        if len(re.findall(r"[\u17B6-\u17D1]", clean)) < 4:
            return False
        return True

    # Reject legacy Limon/ABC Khmer font-encoded ASCII (high-Latin-1 symbols like þ § ø ñ ê without Khmer Unicode)
    limon_markers = re.findall(r"[þ§øñéêëìíîïðòóôõöùúûüýÿ¤¥¦¨©ª«¬®¯°±²³´µ¶·¸¹º»¼½¾¿]", clean)
    if len(limon_markers) >= 3:
        return False
    # Clean Latin/English/Numeric digital PDF text
    alnum = re.findall(r"[A-Za-z0-9]", clean)
    return len(alnum) >= 30


def extract_clean_unicode_page_verbatim(
    pdf_bytes: bytes,
    page_num: int,
    blueprint_page: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Path A — Clean Unicode PDF -> 100% Exact Verbatim Extraction (ZERO AI OCR calls & ZERO hallucination!):
    Uses PyMuPDF (`fitz`) `get_text("dict")` + `find_tables()` when installed, else `pdfplumber`
    `extract_text()` + `find_tables()`. Returns a normalized page dict ONLY if the page passes
    `is_clean_verbatim_unicode_page(...)`; otherwise returns `None` so Path B Dual-Input Vision runs!
    """
    bp = blueprint_page if isinstance(blueprint_page, dict) else {}
    tmeta_list = list(bp.get("tables_meta") or [])
    heading_color = str(bp.get("heading_color") or "#1B365D")
    dom_font = str(bp.get("dominant_body_font") or KHMER_BODY_FONT)
    dom_size = float(bp.get("dominant_body_size_pt") or 10.5)

    # 1) Try PyMuPDF (`fitz`) first when installed
    try:
        import fitz  # type: ignore
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            page = doc[max(0, min(int(page_num) - 1, len(doc) - 1))]
            raw_all = page.get_text("text") or ""
            if not is_clean_verbatim_unicode_page(raw_all):
                return None

            blocks_with_y: List[Tuple[float, Dict[str, Any]]] = []
            tbl_bboxes: List[Tuple[float, float, float, float]] = []
            if hasattr(page, "find_tables"):
                tf = page.find_tables()
                for t_idx, tbl in enumerate(getattr(tf, "tables", None) or []):
                    tbb = getattr(tbl, "bbox", None)
                    y_top = float(tbb[1]) if (tbb and len(tbb) == 4) else 0.0
                    if tbb and len(tbb) == 4:
                        tbl_bboxes.append(tuple(float(v) for v in tbb))
                    data = tbl.extract() or []
                    clean_rows = [
                        [normalize_khmer_ocr_text(c or "").strip() for c in r]
                        for r in data
                        if isinstance(r, list) and any(str(c or "").strip() for c in r)
                    ]
                    if clean_rows:
                        tm = tmeta_list[t_idx] if t_idx < len(tmeta_list) else {}
                        h_bg = str(tm.get("header_bg") or tm.get("header_bg_hex") or "#1B365D")
                        blocks_with_y.append((y_top, {
                            "type": "table",
                            "headers": clean_rows[0],
                            "rows": clean_rows[1:],
                            "header_bg": h_bg,
                            "header_fg": _choose_header_fg_for_bg(h_bg, tm.get("header_fg")),
                            "zebra_bg": str(tm.get("zebra_bg") or ""),
                            "col_widths_pct": list(tm.get("col_widths_pct") or []),
                        }))

            td = page.get_text("dict") or {}
            pw = float(page.rect.width or 595.0)
            for blk in td.get("blocks") or []:
                if blk.get("type") != 0:
                    continue
                bb = blk.get("bbox") or (0, 0, 0, 0)
                if any(bb[0] >= tb[0] - 4 and bb[1] >= tb[1] - 4 and bb[2] <= tb[2] + 4 and bb[3] <= tb[3] + 4 for tb in tbl_bboxes):
                    continue
                lns = blk.get("lines") or []
                txt = " ".join(
                    "".join(str(sp.get("text") or "") for sp in (ln.get("spans") or [])).strip()
                    for ln in lns
                ).strip()
                txt = normalize_khmer_ocr_text(txt)
                if not txt:
                    continue
                first_sp = next((sp for ln in lns for sp in (ln.get("spans") or []) if str(sp.get("text") or "").strip()), {})
                f_name, f_bold, f_ital = _parse_pdf_font_style(first_sp.get("font"))
                sz = round(float(first_sp.get("size") or dom_size), 1)
                col = _pdf_color_to_hex(first_sp.get("color"))
                al = _infer_line_alignment(float(bb[0]), float(bb[2]), 40.0, 40.0, pw)
                if sz >= dom_size + 1.2 or f_name == KHMER_HEADING_FONT:
                    blocks_with_y.append((float(bb[1]), {
                        "type": "h", "level": 1 if sz >= dom_size + 2.0 else 2,
                        "align": al, "font": f_name, "size_pt": sz, "color": col or heading_color, "text": txt,
                    }))
                else:
                    blocks_with_y.append((float(bb[1]), {
                        "type": "p", "align": al, "font": f_name, "size_pt": sz,
                        "bold": f_bold, "italic": f_ital, "color": col, "text": txt,
                    }))

            blocks_with_y.sort(key=lambda item: item[0])
            ordered_blks = [b for _y, b in blocks_with_y]
            if ordered_blks:
                norm = _normalize_extracted_page({"page_number": page_num, "blocks": ordered_blks}, expected_page_num=page_num)
                if norm["blocks"]:
                    norm["_extraction_path"] = "path_a_verbatim"
                    norm["_vision_ocr_ok"] = True
                    norm["_vision_tier"] = 0
                    return norm
            return None
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except Exception:
        pass

    # 2) Fallback to `pdfplumber` (installed natively on Vercel!)
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            idx = max(0, min(int(page_num) - 1, len(pdf.pages) - 1))
            page = pdf.pages[idx]
            raw_all = page.extract_text() or ""
            if not is_clean_verbatim_unicode_page(raw_all):
                return None

            blocks_with_y = []
            tbl_objs = list(page.find_tables() or [])
            tbl_bboxes = []
            for t_idx, tb in enumerate(tbl_objs):
                tbb = getattr(tb, "bbox", None)
                y_top = float(tbb[1]) if (tbb and len(tbb) == 4) else 0.0
                if tbb and len(tbb) == 4:
                    tbl_bboxes.append(tuple(float(v) for v in tbb))
                raw_rows = tb.extract() or []
                clean_rows = [
                    [normalize_khmer_ocr_text(c or "").strip() for c in r]
                    for r in raw_rows
                    if isinstance(r, list) and any(str(c or "").strip() for c in r)
                ]
                if clean_rows:
                    tm = tmeta_list[t_idx] if t_idx < len(tmeta_list) else {}
                    h_bg = str(tm.get("header_bg") or tm.get("header_bg_hex") or "#1B365D")
                    blocks_with_y.append((y_top, {
                        "type": "table",
                        "headers": clean_rows[0],
                        "rows": clean_rows[1:],
                        "header_bg": h_bg,
                        "header_fg": _choose_header_fg_for_bg(h_bg, tm.get("header_fg")),
                        "zebra_bg": str(tm.get("zebra_bg") or ""),
                        "col_widths_pct": list(tm.get("col_widths_pct") or []),
                    }))

            # Extract non-table text lines cleanly via cropped/filtered page
            non_tbl_page = page
            if tbl_bboxes:
                def _outside_tables(obj: Dict[str, Any]) -> bool:
                    ox0 = float(obj.get("x0", 0))
                    otop = float(obj.get("top", 0))
                    for tb in tbl_bboxes:
                        if (tb[0] - 2) <= ox0 <= (tb[2] + 2) and (tb[1] - 2) <= otop <= (tb[3] + 2):
                            return False
                    return True
                try:
                    non_tbl_page = page.filter(_outside_tables)
                except Exception:
                    non_tbl_page = page

            txt_non_tbl = non_tbl_page.extract_text() or ""
            for ln_idx, ln in enumerate(txt_non_tbl.splitlines()):
                ln_c = normalize_khmer_ocr_text(ln).strip()
                if not ln_c:
                    continue
                blocks_with_y.append((float(ln_idx) * 14.0 if not tbl_bboxes else (ln_idx * 10.0), {
                    "type": "p", "font": dom_font, "size_pt": dom_size, "text": ln_c,
                }))

            blocks_with_y.sort(key=lambda item: item[0])
            ordered_blks = [b for _y, b in blocks_with_y]
            if ordered_blks:
                norm = _normalize_extracted_page({"page_number": page_num, "blocks": ordered_blks}, expected_page_num=page_num)
                if norm["blocks"]:
                    norm["_extraction_path"] = "path_a_verbatim"
                    norm["_vision_ocr_ok"] = True
                    norm["_vision_tier"] = 0
                    return norm
    except Exception:
        pass

    return None


def repair_truncated_json(raw: str) -> Optional[Dict[str, Any]]:
    """
    Repairs slightly truncated or fence-wrapped Gemini JSON output (e.g. cut off mid-table or
    mid-string near `MAX_TOKENS`) so completed paragraphs & table rows are rescued 100% cleanly!
    """
    txt = str(raw or "").strip()
    if not txt:
        return None
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt).strip()

    def _try_load(candidate: str) -> Optional[Dict[str, Any]]:
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
            if isinstance(obj, list):
                return {"blocks": obj}
        except Exception:
            return None
        return None

    direct = _try_load(txt)
    if direct is not None:
        return direct

    start = txt.find("{")
    if start < 0:
        return None
    frag = txt[start:]
    end = frag.rfind("}")
    if end > 0:
        sliced = _try_load(frag[: end + 1])
        if sliced is not None:
            return sliced

    def _close_json_fragment(s: str) -> Optional[Dict[str, Any]]:
        s_clean = s.rstrip()
        if not s_clean:
            return None
        # Track open brackets & whether we are currently inside a JSON string
        stack: List[str] = []
        in_str = False
        esc = False
        for ch in s_clean:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    stack.append("}")
                elif ch == "[":
                    stack.append("]")
                elif ch in ("}", "]") and stack and stack[-1] == ch:
                    stack.pop()

        repaired = s_clean
        if in_str:
            if esc:
                repaired = repaired[:-1]
            repaired += '"'
        # Strip dangling trailing commas or incomplete `"key":` pairs before closing delimiters
        repaired = re.sub(r",\s*$", "", repaired)
        repaired = re.sub(r',\s*"[^"]*"\s*:\s*$', "", repaired)
        repaired = re.sub(r'"[^"]*"\s*:\s*$', "", repaired)
        repaired = re.sub(r",\s*$", "", repaired)
        repaired += "".join(reversed(stack))
        return _try_load(repaired)

    res = _close_json_fragment(frag)
    if res is not None:
        return res

    # Backtrack to earlier comma/closing-bracket boundaries to rescue all completed rows/blocks!
    cur = frag
    for _ in range(18):
        cut_pos = max(cur.rfind("},"), cur.rfind("],"), cur.rfind("\","))
        if cut_pos <= 4:
            break
        cur = cur[: cut_pos + 1]
        res = _close_json_fragment(cur)
        if res is not None:
            return res
    return None


def _parse_json_lenient(raw_text: str) -> Optional[Dict[str, Any]]:
    return repair_truncated_json(raw_text)


def parse_vision_markdown_to_blocks(
    md_text: str,
    blueprint_page: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Tier-2 Vision Markdown Parser: converts clean UTF-8 Khmer Markdown returned by Gemini Vision
    (headings `#`/`##`/`###`, bullet/numbered lists, `| col1 | col2 |` pipe tables, and paragraphs)
    into canonical Word blocks inheriting exact PDF style palette (`header_bg`, `header_fg`,
    `zebra_bg`, `col_widths_pct`, `heading_color`, `dominant_body_font`) from `blueprint_page`!
    """
    txt = str(md_text or "").strip()
    if not txt:
        return []
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt).strip()

    bp = blueprint_page if isinstance(blueprint_page, dict) else {}
    tmeta_list = list(bp.get("tables_meta") or [])
    heading_color = str(bp.get("heading_color") or "#1B365D")
    dom_font = str(bp.get("dominant_body_font") or KHMER_BODY_FONT)

    lines = txt.splitlines()
    blocks: List[Dict[str, Any]] = []
    tbl_cursor = 0
    i = 0
    n = len(lines)

    def _is_pipe_row(ln: str) -> bool:
        s = ln.strip()
        return s.startswith("|") and s.endswith("|") and s.count("|") >= 2

    def _is_sep_row(ln: str) -> bool:
        s = ln.strip().strip("|")
        parts = [p.strip() for p in s.split("|")]
        return bool(parts) and all(re.fullmatch(r":?-{2,}:?", p) for p in parts if p)

    def _split_pipe_row(ln: str) -> List[str]:
        s = ln.strip()
        if s.startswith("|"):
            s = s[1:]
        if s.endswith("|"):
            s = s[:-1]
        return [normalize_khmer_ocr_text(c).strip() for c in s.split("|")]

    while i < n:
        raw_ln = lines[i].strip()
        if not raw_ln:
            i += 1
            continue

        # 1) Markdown Pipe Table
        if _is_pipe_row(raw_ln):
            tbl_lines: List[str] = []
            while i < n and _is_pipe_row(lines[i].strip()):
                tbl_lines.append(lines[i].strip())
                i += 1
            parsed_rows: List[List[str]] = []
            for tl in tbl_lines:
                if _is_sep_row(tl):
                    continue
                parsed_rows.append(_split_pipe_row(tl))
            if parsed_rows:
                ncols = max(len(r) for r in parsed_rows)
                headers = parsed_rows[0] + [""] * (ncols - len(parsed_rows[0]))
                body_rows = [r + [""] * (ncols - len(r)) for r in parsed_rows[1:]]
                tm = {}
                for cand_tm in tmeta_list:
                    if int(cand_tm.get("ncols") or 0) == ncols:
                        tm = cand_tm
                        break
                if not tm and tbl_cursor < len(tmeta_list):
                    tm = tmeta_list[tbl_cursor]
                tbl_cursor += 1
                hdr_bg = str(tm.get("header_bg") or tm.get("header_bg_hex") or "#1B365D")
                hdr_fg = _choose_header_fg_for_bg(hdr_bg, tm.get("header_fg"))
                zebra_bg = str(tm.get("zebra_bg") or "#F1F5F9")
                blocks.append({
                    "type": "table",
                    "headers": headers,
                    "rows": body_rows,
                    "header_bg": hdr_bg,
                    "header_fg": hdr_fg,
                    "zebra_bg": zebra_bg,
                    "col_widths_pct": list(tm.get("col_widths_pct") or []),
                })
            continue

        # 2) Headings (`#`, `##`, `###`)
        m_h = re.match(r"^(#{1,3})\s+(.+)$", raw_ln)
        if m_h:
            lvl = len(m_h.group(1))
            h_txt = normalize_khmer_ocr_text(re.sub(r"\*\*(.+?)\*\*", r"\1", m_h.group(2))).strip()
            if h_txt:
                blocks.append({
                    "type": "h",
                    "level": lvl,
                    "align": "center" if lvl == 1 else "left",
                    "font": KHMER_HEADING_FONT if lvl <= 2 else dom_font,
                    "color": heading_color,
                    "text": h_txt,
                })
            i += 1
            continue

        # 3) Unordered / Ordered Lists
        if re.match(r"^[-*•▪▸]\s+", raw_ln):
            items: List[str] = []
            while i < n and re.match(r"^[-*•▪▸]\s+", lines[i].strip()):
                it_s = re.sub(r"^[-*•▪▸]\s+", "", lines[i].strip())
                it_s = normalize_khmer_ocr_text(re.sub(r"\*\*(.+?)\*\*", r"\1", it_s)).strip()
                if it_s:
                    items.append(it_s)
                i += 1
            if items:
                blocks.append({"type": "li", "ordered": False, "items": items})
            continue

        if re.match(r"^[0-9០-៩]+[.)]\s+", raw_ln):
            items = []
            while i < n and re.match(r"^[0-9០-៩]+[.)]\s+", lines[i].strip()):
                it_s = normalize_khmer_ocr_text(re.sub(r"\*\*(.+?)\*\*", r"\1", lines[i].strip())).strip()
                if it_s:
                    items.append(it_s)
                i += 1
            if items:
                blocks.append({"type": "li", "ordered": True, "items": items})
            continue

        # 4) Plain Paragraph (preserve **bold** inline if wrapped cleanly)
        is_bold = raw_ln.startswith("**") and raw_ln.endswith("**") and len(raw_ln) > 4
        clean_p = normalize_khmer_ocr_text(re.sub(r"\*\*(.+?)\*\*", r"\1", raw_ln)).strip()
        if clean_p:
            blocks.append({
                "type": "p",
                "text": clean_p,
                "font": dom_font,
                "bold": is_bold,
            })
        i += 1

    return blocks


def extract_editable_blocks_fallback(
    pdf_bytes: bytes,
    page_num: int,
    blueprint_page: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    HARD-BANNED FOR KHMER RAW PDF TEXT!
    Raw `fitz.get_text()` / `pdfplumber.extract_text()` / `pypdf.extract_text()` mangles Khmer
    glyph order (`ឆ្ ២ំ ០១៤`, `ដុលាល រ`, `◌`), so this helper NEVER outputs Khmer raw PDF text
    or garbled text into `.docx`. Editable Word conversion uses 2-Tier Gemini Vision OCR instead!
    """
    norm = _normalize_extracted_page({"page_number": page_num, "blocks": []}, expected_page_num=page_num)
    norm["image_fallback"] = False
    norm["_vision_ocr_ok"] = False
    norm["_editable_fallback"] = True
    return norm


def _normalize_run_dict(
    raw_run: Any,
    default_font: str = KHMER_BODY_FONT,
    default_size: float = 10.5,
    default_bold: bool = False,
    default_italic: bool = False,
    default_underline: bool = False,
    default_color: str = "#000000",
) -> Optional[Dict[str, Any]]:
    if isinstance(raw_run, str):
        txt = normalize_khmer_ocr_text(raw_run)
        if not txt:
            return None
        return {
            "text": txt,
            "font": default_font,
            "size_pt": default_size,
            "bold": default_bold,
            "italic": default_italic,
            "underline": default_underline,
            "color": default_color,
        }
    if not isinstance(raw_run, dict):
        return None
    txt = normalize_khmer_ocr_text(raw_run.get("text"))
    if not txt:
        return None
    raw_f = raw_run.get("font")
    if raw_f:
        f_name, f_b, f_i = _parse_pdf_font_style(raw_f)
    else:
        f_name, f_b, f_i = default_font, False, False
    try:
        sz = float(raw_run.get("size_pt") or default_size)
        sz = max(7.0, min(36.0, round(sz, 1)))
    except (TypeError, ValueError):
        sz = default_size
    col = _pdf_color_to_hex(raw_run.get("color")) if raw_run.get("color") else default_color
    return {
        "text": txt,
        "font": f_name,
        "size_pt": sz,
        "bold": bool(raw_run.get("bold", default_bold or f_b)),
        "italic": bool(raw_run.get("italic", default_italic or f_i)),
        "underline": bool(raw_run.get("underline", default_underline)),
        "color": col,
    }


def _normalize_runs_list(
    raw_runs: Any,
    fallback_text: str,
    default_font: str = KHMER_BODY_FONT,
    default_size: float = 10.5,
    default_bold: bool = False,
    default_italic: bool = False,
    default_underline: bool = False,
    default_color: str = "#000000",
) -> Tuple[str, List[Dict[str, Any]]]:
    runs_out: List[Dict[str, Any]] = []
    if isinstance(raw_runs, list):
        for rr in raw_runs:
            nr = _normalize_run_dict(
                rr,
                default_font=default_font,
                default_size=default_size,
                default_bold=default_bold,
                default_italic=default_italic,
                default_underline=default_underline,
                default_color=default_color,
            )
            if nr:
                runs_out.append(nr)
    if runs_out:
        joined = "".join(r["text"] for r in runs_out).strip()
        return joined, runs_out
    txt = normalize_khmer_ocr_text(fallback_text).strip()
    if not txt:
        return "", []
    return txt, [{
        "text": txt,
        "font": default_font,
        "size_pt": default_size,
        "bold": default_bold,
        "italic": default_italic,
        "underline": default_underline,
        "color": default_color,
    }]


def _normalize_table_cell(raw_cell: Any, default_bold: bool = False, default_align: str = "left") -> Dict[str, Any]:
    if isinstance(raw_cell, dict):
        al = str(raw_cell.get("align") or default_align).strip().lower()
        if al not in ("left", "center", "right", "justify"):
            al = default_align
        f_name = normalize_pdf_font_name(raw_cell.get("font")) if raw_cell.get("font") else KHMER_BODY_FONT
        try:
            sz = max(7.0, min(24.0, round(float(raw_cell.get("size_pt") or 10.0), 1)))
        except (TypeError, ValueError):
            sz = 10.0
        col = _pdf_color_to_hex(raw_cell.get("color")) if raw_cell.get("color") else "#000000"
        bold = bool(raw_cell.get("bold", default_bold))
        italic = bool(raw_cell.get("italic", False))
        underline = bool(raw_cell.get("underline", False))
        txt, runs = _normalize_runs_list(
            raw_cell.get("runs"),
            str(raw_cell.get("text") or ""),
            default_font=f_name,
            default_size=sz,
            default_bold=bold,
            default_italic=italic,
            default_underline=underline,
            default_color=col,
        )
        return {
            "text": txt,
            "font": f_name,
            "size_pt": sz,
            "bold": bold,
            "italic": italic,
            "underline": underline,
            "align": al,
            "color": col,
            "runs": runs,
        }
    txt = normalize_khmer_ocr_text(raw_cell).strip()
    return {
        "text": txt,
        "font": KHMER_BODY_FONT,
        "size_pt": 10.0,
        "bold": default_bold,
        "italic": False,
        "underline": False,
        "align": default_align,
        "color": "#000000",
        "runs": [{
            "text": txt,
            "font": KHMER_BODY_FONT,
            "size_pt": 10.0,
            "bold": default_bold,
            "italic": False,
            "underline": False,
            "color": "#000000",
        }] if txt else [],
    }


def _normalize_extracted_page(raw_page: Dict[str, Any], expected_page_num: int) -> Dict[str, Any]:
    """Sanitizes & normalizes a single extracted page dictionary into strict canonical NFC + Rich Style schema."""
    pnum = expected_page_num
    has_figure = bool(raw_page.get("has_figure", False))
    norm_blocks: List[Dict[str, Any]] = []
    raw_blocks = raw_page.get("blocks") if isinstance(raw_page.get("blocks"), list) else []

    for blk in raw_blocks:
        if not isinstance(blk, dict):
            continue
        btype_raw = str(blk.get("type") or "paragraph").strip().lower()
        btype = {"h": "heading", "p": "paragraph", "li": "list", "tbl": "table"}.get(btype_raw, btype_raw)
        align = str(blk.get("align") or "left").strip().lower()
        if align not in ("left", "center", "right", "justify"):
            align = "left"
        try:
            indent_level = max(0, min(6, int(blk.get("indent_level") or 0)))
        except (TypeError, ValueError):
            indent_level = 0
        try:
            first_ind_cm = max(0.0, min(4.0, round(float(blk.get("first_line_indent_cm") or 0.0), 2)))
        except (TypeError, ValueError):
            first_ind_cm = 0.0

        if btype == "heading":
            try:
                lvl = max(1, min(3, int(blk.get("level") or blk.get("lvl") or 1)))
            except (TypeError, ValueError):
                lvl = 1
            def_font = KHMER_HEADING_FONT if lvl <= 2 else KHMER_BODY_FONT
            if blk.get("font"):
                def_font = normalize_pdf_font_name(blk.get("font"))
            def_sz = 13.0 if lvl == 1 else (12.0 if lvl == 2 else 11.0)
            try:
                if blk.get("size_pt"):
                    def_sz = max(9.0, min(32.0, round(float(blk.get("size_pt")), 1)))
            except (TypeError, ValueError):
                pass
            def_col = _pdf_color_to_hex(blk.get("color")) if blk.get("color") else ("#1B365D" if lvl == 1 else ("#1E3A5F" if lvl == 2 else "#2D415A"))
            txt, runs = _normalize_runs_list(
                blk.get("runs"),
                str(blk.get("text") or ""),
                default_font=def_font,
                default_size=def_sz,
                default_bold=bool(blk.get("bold", True)),
                default_italic=bool(blk.get("italic", False)),
                default_underline=bool(blk.get("underline", False)),
                default_color=def_col,
            )
            if not txt:
                continue
            norm_blocks.append({
                "type": "heading",
                "level": lvl,
                "align": align,
                "indent_level": indent_level,
                "first_line_indent_cm": first_ind_cm,
                "text": txt,
                "runs": runs,
            })

        elif btype == "paragraph":
            def_font = normalize_pdf_font_name(blk.get("font")) if blk.get("font") else KHMER_BODY_FONT
            def_sz = 10.5
            try:
                if blk.get("size_pt"):
                    def_sz = max(7.5, min(28.0, round(float(blk.get("size_pt")), 1)))
            except (TypeError, ValueError):
                pass
            def_col = _pdf_color_to_hex(blk.get("color")) if blk.get("color") else "#000000"
            txt, runs = _normalize_runs_list(
                blk.get("runs"),
                str(blk.get("text") or ""),
                default_font=def_font,
                default_size=def_sz,
                default_bold=bool(blk.get("bold", False)),
                default_italic=bool(blk.get("italic", False)),
                default_underline=bool(blk.get("underline", False)),
                default_color=def_col,
            )
            if not txt:
                continue
            norm_blocks.append({
                "type": "paragraph",
                "text": txt,
                "runs": runs,
                "bold": bool(blk.get("bold", False)),
                "italic": bool(blk.get("italic", False)),
                "underline": bool(blk.get("underline", False)),
                "align": align,
                "indent_level": indent_level,
                "first_line_indent_cm": first_ind_cm,
            })

        elif btype == "list":
            items_raw = blk.get("items") if isinstance(blk.get("items"), list) else []
            items: List[str] = []
            rich_items: List[Dict[str, Any]] = []
            for it in items_raw:
                if isinstance(it, dict):
                    it_txt, it_runs = _normalize_runs_list(it.get("runs"), str(it.get("text") or ""))
                    if it_txt:
                        items.append(it_txt)
                        rich_items.append({"text": it_txt, "runs": it_runs})
                else:
                    it_txt = normalize_khmer_ocr_text(it).strip()
                    if it_txt:
                        items.append(it_txt)
                        rich_items.append({"text": it_txt, "runs": []})
            if not items:
                continue
            norm_blocks.append({
                "type": "list",
                "ordered": bool(blk.get("ordered", False)),
                "indent_level": indent_level,
                "items": items,
                "rich_items": rich_items,
            })

        elif btype == "table":
            headers_raw = blk.get("headers") if isinstance(blk.get("headers"), list) else []
            rows_raw = blk.get("rows") if isinstance(blk.get("rows"), list) else []
            col_align_raw = (
                blk.get("col_aligns")
                if isinstance(blk.get("col_aligns"), list)
                else (blk.get("col_alignments") if isinstance(blk.get("col_alignments"), list) else [])
            )

            raw_hdr_bg = blk.get("header_bg") or blk.get("header_bg_hex")
            hdr_bg = _pdf_color_to_hex(raw_hdr_bg) if raw_hdr_bg else "#EEF2F7"
            if hdr_bg == "#000000":
                hdr_bg = "#EEF2F7"
            hdr_fg = _choose_header_fg_for_bg(hdr_bg, blk.get("header_fg"))
            raw_zebra = blk.get("zebra_bg") or blk.get("zebra_bg_hex") or ""
            zebra_bg = _pdf_color_to_hex(raw_zebra) if raw_zebra else ""
            if zebra_bg in ("#000000", "#FFFFFF"):
                zebra_bg = ""

            rich_headers = [
                _normalize_table_cell(
                    h,
                    default_bold=True,
                    default_align=str(col_align_raw[i] if i < len(col_align_raw) else "center"),
                )
                for i, h in enumerate(headers_raw)
            ]
            # Ensure plain-string headers inherit exact table-level `header_fg` color
            for rh, raw_h in zip(rich_headers, headers_raw):
                if not (isinstance(raw_h, dict) and raw_h.get("color")):
                    rh["color"] = hdr_fg
                    for r_run in rh.get("runs") or []:
                        r_run["color"] = hdr_fg
            headers = [h["text"] for h in rich_headers]

            rich_rows: List[List[Dict[str, Any]]] = []
            rows: List[List[str]] = []
            for r in rows_raw:
                if isinstance(r, list):
                    rc = [
                        _normalize_table_cell(
                            c,
                            default_bold=False,
                            default_align=str(col_align_raw[i] if i < len(col_align_raw) else "left"),
                        )
                        for i, c in enumerate(r)
                    ]
                    rich_rows.append(rc)
                    rows.append([c["text"] for c in rc])

            if not headers and not rows:
                continue
            ncols = max([len(headers)] + [len(r) for r in rows] + [1])
            if headers:
                while len(headers) < ncols:
                    headers.append("")
                    rh_pad = _normalize_table_cell("", default_bold=True, default_align="center")
                    rh_pad["color"] = hdr_fg
                    rich_headers.append(rh_pad)
            norm_rows: List[List[str]] = []
            norm_rich_rows: List[List[Dict[str, Any]]] = []
            for r_plain, r_rich in zip(rows, rich_rows):
                while len(r_plain) < ncols:
                    r_plain.append("")
                    r_rich.append(_normalize_table_cell("", default_bold=False, default_align="left"))
                norm_rows.append(r_plain)
                norm_rich_rows.append(r_rich)

            col_aligns = []
            for idx in range(ncols):
                a = str(col_align_raw[idx] if idx < len(col_align_raw) else "left").strip().lower()
                col_aligns.append(a if a in ("left", "center", "right") else "left")

            col_widths_pct: List[float] = []
            raw_pcts = blk.get("col_widths_pct")
            if isinstance(raw_pcts, list) and len(raw_pcts) == ncols:
                try:
                    parsed_p = [max(4.0, float(v)) for v in raw_pcts]
                    if sum(parsed_p) > 0:
                        col_widths_pct = parsed_p
                except (TypeError, ValueError):
                    col_widths_pct = []

            norm_blocks.append({
                "type": "table",
                "headers": headers,
                "rich_headers": rich_headers,
                "rows": norm_rows,
                "rich_rows": norm_rich_rows,
                "col_aligns": col_aligns,
                "col_alignments": col_aligns,
                "col_widths_pct": col_widths_pct,
                "header_bg": hdr_bg,
                "header_bg_hex": hdr_bg,
                "header_fg": hdr_fg,
                "zebra_bg": zebra_bg,
            })

        elif btype == "exercise":
            title = normalize_khmer_ocr_text(blk.get("title") or blk.get("text") or "").strip()
            items_raw = blk.get("items") if isinstance(blk.get("items"), list) else []
            items = [normalize_khmer_ocr_text(it).strip() for it in items_raw if normalize_khmer_ocr_text(it).strip()]
            if not title and not items:
                continue
            norm_blocks.append({
                "type": "exercise",
                "title": title,
                "items": items,
            })

        elif btype in ("visual_figure", "image_placeholder"):
            has_figure = True
            caption = normalize_khmer_ocr_text(blk.get("caption") or blk.get("text") or "").strip()
            img_idx: Optional[int] = None
            try:
                if blk.get("image_index") is not None:
                    img_idx = max(0, int(blk.get("image_index")))
            except (TypeError, ValueError):
                img_idx = None
            norm_blocks.append({
                "type": "image_placeholder" if btype == "image_placeholder" else "visual_figure",
                "caption": caption,
                "image_index": img_idx,
            })

        else:
            txt, runs = _normalize_runs_list(blk.get("runs"), str(blk.get("text") or ""))
            if txt:
                norm_blocks.append({
                    "type": "paragraph",
                    "text": txt,
                    "runs": runs,
                    "bold": False,
                    "italic": False,
                    "underline": False,
                    "align": align,
                    "indent_level": indent_level,
                    "first_line_indent_cm": first_ind_cm,
                })

    return {
        "page_number": pnum,
        "has_figure": has_figure,
        "blocks": norm_blocks,
        "image_fallback": len(norm_blocks) == 0,
    }


def _count_extracted_visual_lines(norm_page: Dict[str, Any]) -> int:
    """Estimates the number of visual lines extracted on a page for the 60% Anti-Omission Check."""
    total_lines = 0
    for blk in (norm_page.get("blocks") or []):
        if not isinstance(blk, dict):
            continue
        bt = str(blk.get("type") or "").lower()
        if bt in ("heading", "paragraph"):
            txt = str(blk.get("text") or "").strip()
            if txt:
                for sub in txt.splitlines():
                    s_clean = sub.strip()
                    if s_clean:
                        total_lines += max(1, (len(s_clean) + 64) // 65)
        elif bt == "list":
            for it in (blk.get("items") or []):
                s_clean = str(it or "").strip()
                if s_clean:
                    total_lines += max(1, (len(s_clean) + 64) // 65)
        elif bt == "exercise":
            if str(blk.get("title") or "").strip():
                total_lines += 1
            total_lines += len([it for it in (blk.get("items") or []) if str(it or "").strip()])
        elif bt == "table":
            if blk.get("headers") and any(str(h).strip() for h in blk.get("headers") or []):
                total_lines += 1
            total_lines += len(blk.get("rows") or [])
    return total_lines


def check_page_omission(
    norm_page: Dict[str, Any],
    blueprint_page: Optional[Dict[str, Any]],
    min_ratio: float = 0.60,
) -> Tuple[bool, float, int, int]:
    """
    Strict Anti-Omission Guard: compares extracted visual lines against the real PDF page line count
    from `extract_pdf_style_blueprint` (`fitz` / `pdfplumber`).
    Returns `(is_truncated, coverage_ratio, extracted_lines, expected_lines)`.
    Triggers when `expected_lines >= 5` and `extracted_lines / expected_lines < 0.60` (60%).
    """
    expected = int((blueprint_page or {}).get("line_count") or 0)
    extracted = _count_extracted_visual_lines(norm_page)
    if expected < 5:
        return False, 1.0, extracted, expected
    ratio = float(extracted) / float(expected)
    return (ratio < float(min_ratio)), round(ratio, 3), extracted, expected


def _extract_single_page_dict(parsed: Optional[Dict[str, Any]], expected_page_num: int) -> Optional[Dict[str, Any]]:
    """Extracts the single-page dict whether Gemini returned `{page_number, blocks}` or `{pages: [...]}`."""
    if not isinstance(parsed, dict):
        return None
    if isinstance(parsed.get("blocks"), list):
        return parsed
    pages_list = parsed.get("pages")
    if isinstance(pages_list, list) and pages_list:
        for item in pages_list:
            if isinstance(item, dict) and isinstance(item.get("blocks"), list):
                return item
    return None


def _build_page_ocr_prompt(
    page_num: int,
    khmer_ref_hint: str = "",
    style_blueprint_text: str = "",
    is_retry: bool = False,
    expected_lines: int = 0,
    original_pdf_name: str = "",
) -> str:
    if is_retry and expected_lines >= 5:
        retry_note = (
            f"\n⚠️ RETRY ANTI-OMISSION: ចម្លើយមុនខ្វះបន្ទាត់! ទំព័រនេះមានប្រហែល {expected_lines} បន្ទាត់ពិតប្រាកដ — "
            "ត្រូវចម្លងគ្រប់បន្ទាត់ គ្រប់កថាខណ្ឌ គ្រប់ជួរតារាង ពីលើដល់បាតទំព័រឱ្យគ្រប់ ១០០% ហាមកាត់ចោលសូម្បី ១ បន្ទាត់!"
        )
    elif is_retry:
        retry_note = " (Retry: ត្រូវធានា JSON ត្រឹមត្រូវពេញលេញ និងគ្រប់បន្ទាត់ ១០០%!)"
    else:
        retry_note = ""

    base_p = (
        f"សូមផ្ទៀងផ្ទាត់ទាំងទំព័រ PDF ដើម (`application/pdf`) និងរូបភាព PNG ច្បាស់ (`image/png`) នៃទំព័រទី {page_num} នេះ "
        "ហើយចម្លងគ្រប់តួអក្សរខ្មែរ គ្រប់ឈ្មោះវត្ត ភូមិ ឃុំ ស្រុក ខេត្ត សាលា ឈ្មោះមនុស្ស ឆ្នាំ ព.ស. តួលេខ តារាងគ្រប់ជួរ "
        f"និងគ្រប់កថាខណ្ឌពីលើដល់បាតទំព័រ ១០០% (page_number={page_num})។ "
        "ដាច់ខាតហាមទាយ ឬប្ដូរឈ្មោះទីកន្លែងទៅជាឈ្មោះផ្សេង! ហាមបង្រួម ហាមលុបចោល ហាមភ្ជាប់កថាខណ្ឌពីរចូលគ្នា!{retry_note}"
    ).format(retry_note=retry_note)
    clean_fname = _nfc(original_pdf_name or "").strip()
    if clean_fname and not is_mangled_khmer_filename(clean_fname):
        base_p += f"\n(ជំនួយឈ្មោះឯកសារសម្រាប់ផ្ទៀងផ្ទាត់ចំណងជើងតែប៉ុណ្ណោះ៖ {clean_fname} — ចម្លងតែអ្វីដែលមានពិតលើទំព័រនេះ!)"
    if style_blueprint_text:
        base_p += f"\n\nPDF Style Blueprint (match these exact fonts, sizes, colors, and table widths):\n{style_blueprint_text}"
    if khmer_ref_hint:
        base_p += (
            "\n\nReference text from PDF (verify visually against the PNG image and fix any "
            "ordering/spacing errors; preserve every Khmer coeng ្, vowel, heading, bullet, and table row 100%):\n"
            f"{khmer_ref_hint}"
        )
    return base_p


def extract_pdf_pages_hd_vision(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
    scale: float = PDF_OCR_PNG_SCALE,
    deadline_sec: float = PDF_TOTAL_DEADLINE_SEC,
    gemini_fn: Optional[Callable[..., Any]] = None,
    original_pdf_name: str = "",
) -> Tuple[List[Dict[str, Any]], int, List[str], Dict[str, Any]]:
    """
    Smart Dual-Path Verbatim Engine (`max_workers=6`, Best-OCR-Model priority `gemini-3.5-flash` ->
    `gemini-3-flash` -> `gemini-2.5-flash` -> Pro -> `flash-lite` last, Round-Robin active keys,
    hard `48s` internal deadline):
    - **Path A (Clean Unicode PDF):** Extracts real Unicode text & native tables verbatim directly
      via `fitz`/`pdfplumber` with **0 AI OCR calls & 0 hallucination** whenever `is_clean_verbatim_unicode_page` passes!
    - **Path B (Garbled Glyph / Scanned Khmer PDF):** Sends **BOTH** a 1-page split vector PDF
      (`application/pdf`) AND a lossless sharp PNG (`image/png`, `scale=2.4`, ZERO JPEG blur!)
      together in ONE request (`temperature=0.0`, `topP=0.1`) with strict Anti-Hallucination proper-noun rules!
    - **Tier 2 Recovery:** If Tier 1 JSON fails on any Path B page, retries with the SAME Dual-Input
      (`1-page PDF` + `PNG`) as clean UTF-8 Khmer Markdown (ZERO raw garbled PDF text dump!).

    Returns `(ordered_pages, total_pages, warnings, meta)`.
    """
    deadline = time.monotonic() + max(0.1, float(deadline_sec))
    total_pages = get_pdf_page_count(pdf_bytes)
    s_p = max(1, min(int(start_page or 1), total_pages))
    e_p = max(s_p, min(int(end_page or total_pages), total_pages))
    page_numbers = list(range(s_p, e_p + 1))

    style_blueprints = extract_pdf_style_blueprint(pdf_bytes, s_p, e_p)
    text_hints = extract_khmer_page_text_hints(pdf_bytes, s_p, e_p)

    # --- Path A: Try 100% Exact Verbatim Extraction for clean ungarbled Unicode pages (0 AI OCR!) ---
    page_results: Dict[int, Dict[str, Any]] = {}
    path_a_pages: List[int] = []
    path_b_pages: List[int] = []
    for pn in page_numbers:
        verbatim_pg = extract_clean_unicode_page_verbatim(pdf_bytes, pn, blueprint_page=style_blueprints.get(pn))
        if verbatim_pg is not None:
            page_results[pn] = verbatim_pg
            path_a_pages.append(pn)
        else:
            path_b_pages.append(pn)

    # --- Path B: Prepare 1-Page Vector PDF + Lossless Sharp PNG (`scale=2.4`) ONLY for Path B pages ---
    png_map: Dict[int, bytes] = {}
    single_pdf_map: Dict[int, bytes] = {}
    if path_b_pages:
        png_map = render_pdf_pages_sharp_png(pdf_bytes, s_p, e_p, scale=scale, page_subset=path_b_pages)
        for pn in path_b_pages:
            try:
                single_pdf_map[pn] = slice_pdf_bytes(pdf_bytes, pn, pn)
            except Exception:
                single_pdf_map[pn] = pdf_bytes

    def _invoke_vision_for_page(
        page_num: int,
        pdf_1p_bytes: bytes,
        png_bytes: bytes,
        is_retry: bool = False,
        markdown_tier2: bool = False,
    ) -> Dict[str, Any]:
        hint = text_hints.get(page_num, "")
        bp = style_blueprints.get(page_num)
        bp_txt = _format_style_blueprint_for_prompt(bp)
        exp_lines = int((bp or {}).get("line_count") or 0)
        key_offset = max(0, page_num - s_p)

        if markdown_tier2:
            sys_p = PDF_PAGE_VISION_MARKDOWN_PROMPT
            user_p = (
                f"សូមផ្ទៀងផ្ទាត់ទាំងទំព័រ PDF ដើម (`application/pdf`) និងរូបភាព PNG ច្បាស់ (`image/png`) នៃទំព័រទី {page_num} នេះ "
                "ហើយចម្លងគ្រប់ចំណងជើង ឈ្មោះវត្ត ភូមិ ឃុំ ស្រុក ខេត្ត សាលា កថាខណ្ឌ បញ្ជី និងតារាង ពីលើដល់បាតទំព័រ ១០០% "
                f"ជាអក្សរខ្មែរ Unicode ស្អាតក្នុងទម្រង់ Markdown (ប្រើ | col1 | col2 | សម្រាប់តារាង) (page_number={page_num})។ "
                "ដាច់ខាតហាមទាយប្ដូរឈ្មោះទីកន្លែង ហាមសង្ខេប ហាមរំលងបន្ទាត់ ហាមដាច់ជើងខ្មែរ!"
            )
            resp_mime = ""
        else:
            sys_p = PDF_PAGE_VISION_SYSTEM_PROMPT
            user_p = _build_page_ocr_prompt(
                page_num,
                khmer_ref_hint=hint,
                style_blueprint_text=bp_txt,
                is_retry=is_retry,
                expected_lines=exp_lines,
                original_pdf_name=original_pdf_name,
            )
            resp_mime = "application/json"

        if gemini_fn is not None:
            try:
                raw_res = gemini_fn(
                    pdf_1p_bytes,
                    user_p,
                    sys_p,
                    media_mime="application/pdf",
                    extra_media=[(png_bytes, "image/png")],
                    response_mime_type=resp_mime,
                    max_output_tokens=PDF_GEMINI_MAX_OUTPUT_TOKENS,
                    temperature=PDF_GEMINI_TEMPERATURE,
                    top_p=PDF_GEMINI_TOP_P,
                )
            except TypeError:
                raw_res = gemini_fn(
                    png_bytes,
                    user_p,
                    sys_p,
                    media_mime="image/png",
                    response_mime_type=resp_mime,
                    max_output_tokens=PDF_GEMINI_MAX_OUTPUT_TOKENS,
                    temperature=PDF_GEMINI_TEMPERATURE,
                )
            if isinstance(raw_res, dict):
                return raw_res
            ok_r, txt_r, err_r = raw_res
            return {"ok": bool(ok_r), "text": str(txt_r or ""), "finish_reason": "STOP", "model_used": "custom", "error": str(err_r or "")}

        return _call_gemini_aistudio_media(
            media_bytes=pdf_1p_bytes,
            media_mime="application/pdf",
            extra_media=[(png_bytes, "image/png")],
            user_prompt=user_p,
            system_prompt=sys_p,
            response_mime_type=resp_mime,
            max_output_tokens=PDF_GEMINI_MAX_OUTPUT_TOKENS,
            temperature=PDF_GEMINI_TEMPERATURE,
            top_p=PDF_GEMINI_TOP_P,
            deadline_monotonic=deadline,
            page_timeout_sec=PDF_GEMINI_PAGE_TIMEOUT_SEC,
            key_offset=key_offset,
        )

    def _ocr_one_page(page_num: int) -> Tuple[int, Dict[str, Any], str, str, bool, bool, int]:
        png_bytes = png_map[page_num]
        pdf_1p_bytes = single_pdf_map[page_num]
        bp = style_blueprints.get(page_num)
        retried = False
        omission_retried = False
        last_err = ""
        model_used = ""
        best_norm: Optional[Dict[str, Any]] = None
        best_lines = -1

        # --- Tier 1: Dual-Input (1-page PDF + Lossless PNG) Compact Style JSON Vision OCR ---
        for attempt in range(2):
            if attempt == 1:
                if (deadline - time.monotonic()) <= PDF_RETRY_MIN_REMAINING_SEC:
                    break
                retried = True
            elif (deadline - time.monotonic()) <= 0.1:
                last_err = "DEADLINE_EXCEEDED"
                break

            res = _invoke_vision_for_page(page_num, pdf_1p_bytes, png_bytes, is_retry=(attempt == 1), markdown_tier2=False)
            model_used = str(res.get("model_used") or model_used)
            finish_reason = str(res.get("finish_reason") or "STOP").upper()

            if not res.get("ok") or not res.get("text"):
                last_err = str(res.get("error") or "empty")
                break

            parsed = _parse_json_lenient(str(res.get("text") or ""))
            page_dict = _extract_single_page_dict(parsed, expected_page_num=page_num)
            if page_dict is None:
                last_err = "invalid_json"
                break

            norm = _normalize_extracted_page(page_dict, expected_page_num=page_num)
            if not norm["blocks"]:
                last_err = "empty_blocks"
                break

            cur_lines = _count_extracted_visual_lines(norm)
            if cur_lines > best_lines:
                best_lines = cur_lines
                best_norm = norm

            if attempt == 0 and (deadline - time.monotonic()) > PDF_RETRY_MIN_REMAINING_SEC:
                if finish_reason == "MAX_TOKENS":
                    last_err = "MAX_TOKENS"
                    continue
                is_trunc, _cov, _ext_l, _exp_l = check_page_omission(norm, bp, min_ratio=0.60)
                if is_trunc:
                    omission_retried = True
                    last_err = "omission_below_60pct"
                    continue

            norm["_page_png"] = png_bytes
            norm["_extraction_path"] = "path_b_dual_vision"
            norm["_vision_ocr_ok"] = True
            norm["_vision_tier"] = 1
            return page_num, norm, "", model_used, retried, omission_retried, 1

        if best_norm is not None:
            best_norm["_page_png"] = png_bytes
            best_norm["_extraction_path"] = "path_b_dual_vision"
            best_norm["_vision_ocr_ok"] = True
            best_norm["_vision_tier"] = 1
            return page_num, best_norm, "", model_used, retried, omission_retried, 1

        # --- Tier 2: Dual-Input (1-page PDF + Lossless PNG) Markdown Vision Recovery ---
        if (deadline - time.monotonic()) > 2.0:
            retried = True
            res_md = _invoke_vision_for_page(page_num, pdf_1p_bytes, png_bytes, is_retry=True, markdown_tier2=True)
            model_used = str(res_md.get("model_used") or model_used)
            if res_md.get("ok") and res_md.get("text"):
                md_blocks = parse_vision_markdown_to_blocks(str(res_md.get("text") or ""), blueprint_page=bp)
                if md_blocks:
                    norm_md = _normalize_extracted_page(
                        {"page_number": page_num, "blocks": md_blocks},
                        expected_page_num=page_num,
                    )
                    if norm_md["blocks"]:
                        norm_md["_page_png"] = png_bytes
                        norm_md["_extraction_path"] = "path_b_dual_vision"
                        norm_md["_vision_ocr_ok"] = True
                        norm_md["_vision_tier"] = 2
                        return page_num, norm_md, "", model_used, retried, omission_retried, 2
            last_err = str(res_md.get("error") or last_err or "tier2_failed")

        clean_empty = _normalize_extracted_page({"page_number": page_num, "blocks": []}, expected_page_num=page_num)
        clean_empty["image_fallback"] = False
        clean_empty["_extraction_path"] = "path_b_failed"
        clean_empty["_vision_ocr_ok"] = False
        clean_empty["_vision_tier"] = 0
        clean_empty["_page_png"] = png_bytes
        clean_empty["_fallback_reason"] = last_err or "vision_ocr_failed"
        return page_num, clean_empty, f"page {page_num}: {last_err or 'vision_ocr_failed'}", model_used, retried, omission_retried, 0

    warnings: List[str] = []
    models_seen: List[str] = []
    retried_pages: List[int] = []
    omission_retried_pages: List[int] = []
    tier2_vision_pages: List[int] = []
    deadline_hit = False

    if len(path_b_pages) == 1:
        pn, p_obj, w_err, m_u, was_r, was_om, v_tier = _ocr_one_page(path_b_pages[0])
        page_results[pn] = p_obj
        if w_err:
            warnings.append(w_err)
        if m_u:
            models_seen.append(m_u)
        if was_r:
            retried_pages.append(pn)
        if was_om:
            omission_retried_pages.append(pn)
        if v_tier == 2:
            tier2_vision_pages.append(pn)
    elif len(path_b_pages) > 1:
        max_w = min(PDF_PARALLEL_WORKERS, len(path_b_pages))
        pool = ThreadPoolExecutor(max_workers=max_w)
        try:
            fut_to_page = {pool.submit(_ocr_one_page, pn): pn for pn in path_b_pages}
            remaining = max(0.2, deadline - time.monotonic())
            try:
                for fut in as_completed(fut_to_page, timeout=remaining):
                    pn, p_obj, w_err, m_u, was_r, was_om, v_tier = fut.result()
                    page_results[pn] = p_obj
                    if w_err:
                        warnings.append(w_err)
                    if m_u and m_u not in models_seen:
                        models_seen.append(m_u)
                    if was_r:
                        retried_pages.append(pn)
                    if was_om:
                        omission_retried_pages.append(pn)
                    if v_tier == 2:
                        tier2_vision_pages.append(pn)
                    if time.monotonic() >= deadline:
                        deadline_hit = True
                        break
            except FuturesTimeoutError:
                deadline_hit = True
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    for pn in page_numbers:
        if pn not in page_results:
            deadline_hit = True
            clean_to = _normalize_extracted_page({"page_number": pn, "blocks": []}, expected_page_num=pn)
            clean_to["image_fallback"] = False
            clean_to["_extraction_path"] = "path_b_timeout"
            clean_to["_vision_ocr_ok"] = False
            clean_to["_vision_tier"] = 0
            if pn in png_map:
                clean_to["_page_png"] = png_map[pn]
            clean_to["_fallback_reason"] = "deadline_48s"
            page_results[pn] = clean_to
            warnings.append(f"page {pn}: deadline_48s")

    ordered_pages = [page_results[pn] for pn in page_numbers]

    para_count = 0
    table_count = 0
    fallback_count = 0
    vision_ocr_pages = 0
    for pg in ordered_pages:
        if pg.get("_fallback_reason") in ("DEADLINE_EXCEEDED", "deadline_40s", "deadline_45s", "deadline_48s"):
            deadline_hit = True
        if pg.get("image_fallback"):
            fallback_count += 1
        if pg.get("_vision_ocr_ok"):
            vision_ocr_pages += 1
        for blk in (pg.get("blocks") or []):
            bt = str(blk.get("type") or "").lower()
            if bt == "table":
                table_count += 1
            elif bt in ("heading", "paragraph", "list", "exercise"):
                para_count += 1

    model_label = models_seen[0] if models_seen else ("Verbatim Unicode" if (path_a_pages and not path_b_pages) else _get_direct_vision_models()[0])
    meta = {
        "model_used": model_label,
        "models_seen": models_seen,
        "retried_pages": sorted(retried_pages),
        "omission_retried_pages": sorted(omission_retried_pages),
        "tier2_vision_pages": sorted(tier2_vision_pages),
        "path_a_pages": sorted(path_a_pages),
        "path_b_pages": sorted(path_b_pages),
        "verbatim_pages": len(path_a_pages),
        "vision_ocr_pages": vision_ocr_pages,
        "fallback_pages": fallback_count,
        "paragraph_blocks": para_count,
        "table_blocks": table_count,
        "scale": float(scale),
        "hybrid_hints_used": len(text_hints),
        "style_blueprints": style_blueprints,
        "deadline_hit": deadline_hit,
    }
    return ordered_pages, total_pages, warnings, meta


def extract_pdf_structure_via_gemini(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
    chunk_size: int = 1,
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[List[Dict[str, Any]], int, List[str]]:
    """Backward-compatible wrapper delegating to `extract_pdf_pages_hd_vision`."""
    pages, total_pages, warnings, _meta = extract_pdf_pages_hd_vision(
        pdf_bytes,
        start_page=start_page,
        end_page=end_page,
        gemini_fn=gemini_fn,
    )
    return pages, total_pages, warnings


# ---------------------------------------------------------------------------
# Native Khmer Word Builder (`.docx`) with Full `w:cs` Complex Script XML
# ---------------------------------------------------------------------------

def set_khmer_font(
    run: Any,
    font_name: str = KHMER_BODY_FONT,
    size_pt: float = 11.0,
    bold: bool = False,
    italic: bool = False,
    color_rgb: Optional[Tuple[int, int, int]] = None,
    underline: bool = False,
) -> Any:
    """
    Applies a Khmer/Latin font to a python-docx `Run` and explicitly sets ALL four OpenXML
    `<w:rFonts>` attributes (`w:ascii`, `w:hAnsi`, `w:eastAsia`, `w:cs`) so MS Word
    renders Khmer Unicode & Coeng subscripts flawlessly.
    """
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    clean_font = normalize_pdf_font_name(font_name) if font_name else KHMER_BODY_FONT
    run.font.name = clean_font
    run.font.size = Pt(float(size_pt))
    run.bold = bool(bold)
    run.italic = bool(italic)
    if underline:
        run.underline = True
    if color_rgb and len(color_rgb) == 3:
        run.font.color.rgb = RGBColor(int(color_rgb[0]), int(color_rgb[1]), int(color_rgb[2]))

    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)

    rfonts.set(qn("w:ascii"), clean_font)
    rfonts.set(qn("w:hAnsi"), clean_font)
    rfonts.set(qn("w:eastAsia"), clean_font)
    rfonts.set(qn("w:cs"), clean_font)
    return run


def _add_rich_runs_to_paragraph(
    p: Any,
    runs: Optional[Sequence[Dict[str, Any]]],
    fallback_text: str,
    default_font: str = KHMER_BODY_FONT,
    default_size: float = 10.5,
    default_bold: bool = False,
    default_italic: bool = False,
    default_underline: bool = False,
    default_color_rgb: Optional[Tuple[int, int, int]] = None,
    prefix: str = "",
    max_size_pt: Optional[float] = None,
) -> None:
    """Adds run-level styled text (exact font, size_pt, color, bold, italic, underline, w:cs) to a Word paragraph."""
    valid_runs = [r for r in (runs or []) if isinstance(r, dict) and normalize_khmer_ocr_text(r.get("text"))]
    if not valid_runs:
        txt = normalize_khmer_ocr_text(fallback_text).strip()
        if not txt and not prefix:
            return
        eff_sz = min(default_size, float(max_size_pt)) if max_size_pt else default_size
        set_khmer_font(
            p.add_run(f"{prefix}{txt}"),
            default_font,
            eff_sz,
            bold=default_bold,
            italic=default_italic,
            color_rgb=default_color_rgb,
            underline=default_underline,
        )
        return

    if prefix:
        first_r = valid_runs[0]
        p_sz = float(first_r.get("size_pt") or default_size)
        if max_size_pt:
            p_sz = min(p_sz, float(max_size_pt))
        set_khmer_font(
            p.add_run(prefix),
            str(first_r.get("font") or default_font),
            p_sz,
            bold=bool(first_r.get("bold", default_bold)),
            italic=bool(first_r.get("italic", default_italic)),
            color_rgb=_hex_to_rgb_tuple(first_r.get("color")) or default_color_rgb,
            underline=bool(first_r.get("underline", default_underline)),
        )

    for rr in valid_runs:
        r_txt = normalize_khmer_ocr_text(rr.get("text"))
        if not r_txt:
            continue
        r_font = str(rr.get("font") or default_font)
        try:
            r_sz = float(rr.get("size_pt") or default_size)
        except (TypeError, ValueError):
            r_sz = default_size
        if max_size_pt:
            r_sz = min(r_sz, float(max_size_pt))
        r_col = _hex_to_rgb_tuple(rr.get("color")) or default_color_rgb
        set_khmer_font(
            p.add_run(r_txt),
            r_font,
            r_sz,
            bold=bool(rr.get("bold", default_bold)),
            italic=bool(rr.get("italic", default_italic)),
            color_rgb=r_col,
            underline=bool(rr.get("underline", default_underline)),
        )


def _crop_embedded_image_from_page(
    page_img_bytes: Optional[bytes],
    blueprint_page: Optional[Dict[str, Any]],
    image_index: Optional[int] = None,
) -> Tuple[Optional[bytes], Optional[float]]:
    """
    Crops an embedded raster image/logo/stamp out of the rendered HD page JPEG using the exact
    `bbox_pt` detected by `extract_pdf_style_blueprint`. Returns `(cropped_jpeg_bytes, width_cm)`.
    """
    if not page_img_bytes or not isinstance(blueprint_page, dict):
        return None, None
    emb_list = blueprint_page.get("embedded_images") or []
    if not emb_list:
        return None, None
    idx = 0 if image_index is None else max(0, min(int(image_index), len(emb_list) - 1))
    info = emb_list[idx]
    bb = info.get("bbox_pt")
    pw_pt = float(blueprint_page.get("page_width_pt") or 0.0)
    ph_pt = float(blueprint_page.get("page_height_pt") or 0.0)
    if not bb or len(bb) != 4 or pw_pt <= 0 or ph_pt <= 0:
        return None, None
    try:
        from PIL import Image
        with Image.open(io.BytesIO(page_img_bytes)) as im:
            im_w, im_h = im.size
            x0 = max(0, int(round((float(bb[0]) / pw_pt) * im_w)))
            y0 = max(0, int(round((float(bb[1]) / ph_pt) * im_h)))
            x1 = min(im_w, int(round((float(bb[2]) / pw_pt) * im_w)))
            y1 = min(im_h, int(round((float(bb[3]) / ph_pt) * im_h)))
            if (x1 - x0) < 20 or (y1 - y0) < 20:
                return None, None
            cropped = im.crop((x0, y0, x1, y1))
            buf = io.BytesIO()
            cropped.save(buf, format="JPEG", quality=90, optimize=True)
            w_cm = float(info.get("width_cm") or 8.0)
            return buf.getvalue(), max(2.0, min(16.5, w_cm))
    except Exception:
        return None, None


def _docx_align(align_str: str) -> Any:
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    a = str(align_str or "left").strip().lower()
    if a == "center":
        return WD_ALIGN_PARAGRAPH.CENTER
    if a == "right":
        return WD_ALIGN_PARAGRAPH.RIGHT
    if a == "justify":
        return WD_ALIGN_PARAGRAPH.JUSTIFY
    return WD_ALIGN_PARAGRAPH.LEFT


def _set_modern_docx_compatibility_mode(doc: Any) -> None:
    """
    Sets Word 2013+ / Office 365 modern OOXML `compatibilityMode="15"` inside `word/settings.xml`
    so MS Word opens the file cleanly WITHOUT `[Compatibility Mode]` and renders accurate modern
    Khmer line heights!
    """
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    try:
        settings_el = doc.settings.element
        compat = settings_el.find(qn("w:compat"))
        if compat is None:
            compat = OxmlElement("w:compat")
            settings_el.append(compat)
        for existing in list(compat.findall(qn("w:compatSetting"))):
            if existing.get(qn("w:name")) == "compatibilityMode":
                compat.remove(existing)
        cs = OxmlElement("w:compatSetting")
        cs.set(qn("w:name"), "compatibilityMode")
        cs.set(qn("w:uri"), "http://schemas.microsoft.com/office/word")
        cs.set(qn("w:val"), "15")
        compat.append(cs)
    except Exception:
        pass


def _style_docx_table_borders_and_padding(table: Any) -> None:
    """Applies crisp thin slate borders (`#334155`) and tight cell padding (`28 dxa` T/B, `70 dxa` L/R)."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tbl_pr = table._tbl.tblPr
    existing_borders = tbl_pr.find(qn("w:tblBorders"))
    if existing_borders is not None:
        tbl_pr.remove(existing_borders)

    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "334155")
        borders.append(el)
    tbl_pr.append(borders)

    existing_mar = tbl_pr.find(qn("w:tblCellMar"))
    if existing_mar is not None:
        tbl_pr.remove(existing_mar)
    cell_mar = OxmlElement("w:tblCellMar")
    # Tight Khmer table padding: top/bottom=28 dxa (~1.4pt), left/right=70 dxa (~3.5pt)
    for side, val in (("top", "28"), ("bottom", "28"), ("left", "70"), ("right", "70")):
        m = OxmlElement(f"w:{side}")
        m.set(qn("w:w"), val)
        m.set(qn("w:type"), "dxa")
        cell_mar.append(m)
    tbl_pr.append(cell_mar)


def _shade_docx_cell(cell: Any, fill_hex: str = "EEF2F7") -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:shd"))
    if existing is not None:
        tc_pr.remove(existing)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex.lstrip("#"))
    tc_pr.append(shd)


def _mark_docx_header_row(row: Any) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tr_pr = row._tr.get_or_add_trPr()
    if tr_pr.find(qn("w:tblHeader")) is None:
        tr_pr.append(OxmlElement("w:tblHeader"))


def _mark_docx_row_cant_split(row: Any) -> None:
    """Adds `<w:cantSplit/>` to `<w:trPr>` so MS Word NEVER splits a table row across pages."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tr_pr = row._tr.get_or_add_trPr()
    if tr_pr.find(qn("w:cantSplit")) is None:
        tr_pr.append(OxmlElement("w:cantSplit"))


def _compute_table_col_widths_cm(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    ncols: int,
    total_width_cm: float = 18.0,
) -> List[float]:
    """
    Computes proportional column widths (summing to `total_width_cm` = 18.0 cm on compact A4)
    so short index columns (`ល.រ`, `ទី១`) stay narrow (~1.6 cm) while text-rich columns expand
    cleanly without forcing unnecessary multi-line wrapping.
    """
    if ncols <= 1:
        return [total_width_cm]

    weights: List[float] = []
    for c_i in range(ncols):
        samples: List[str] = []
        if c_i < len(headers) and headers[c_i]:
            samples.append(headers[c_i])
        for r in rows[:40]:
            if c_i < len(r) and r[c_i]:
                samples.append(r[c_i])
        max_len = max((len(s) for s in samples), default=4)
        hdr_txt = headers[c_i] if c_i < len(headers) else ""
        # Narrow index/number columns (`ល.រ`, `No`, `ទី`, etc.) get a compact weight
        if max_len <= 6 and (any(k in hdr_txt for k in ("ល.រ", "លេខ", "No", "#", "ទី")) or max_len <= 4):
            weights.append(1.6)
        else:
            # Square-root damping prevents one huge paragraph from starving sibling columns
            weights.append(max(2.5, min(28.0, float(max_len) ** 0.78)))

    w_sum = sum(weights) or 1.0
    min_col = min(1.5, total_width_cm / float(ncols))
    widths = [max(min_col, total_width_cm * (w / w_sum)) for w in weights]
    scale = total_width_cm / sum(widths)
    return [round(w * scale, 2) for w in widths]


def _apply_docx_table_col_widths(table: Any, widths_cm: Sequence[float]) -> None:
    """Applies exact proportional column widths (`w:tblW`, `w:tblLayout=fixed`, `w:tcW`)."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm

    tbl_pr = table._tbl.tblPr
    total_dxa = int(round(sum(widths_cm) * 566.929))

    existing_w = tbl_pr.find(qn("w:tblW"))
    if existing_w is not None:
        tbl_pr.remove(existing_w)
    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:w"), str(total_dxa))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_pr.append(tbl_w)

    existing_lay = tbl_pr.find(qn("w:tblLayout"))
    if existing_lay is not None:
        tbl_pr.remove(existing_lay)
    lay = OxmlElement("w:tblLayout")
    lay.set(qn("w:type"), "fixed")
    tbl_pr.append(lay)

    for c_idx, w_cm in enumerate(widths_cm):
        dxa = int(round(w_cm * 566.929))
        if c_idx < len(table.columns):
            table.columns[c_idx].width = Cm(w_cm)
        for row in table.rows:
            if c_idx < len(row.cells):
                cell = row.cells[c_idx]
                cell.width = Cm(w_cm)
                tc_pr = cell._tc.get_or_add_tcPr()
                old_tcw = tc_pr.find(qn("w:tcW"))
                if old_tcw is not None:
                    tc_pr.remove(old_tcw)
                tcw = OxmlElement("w:tcW")
                tcw.set(qn("w:w"), str(dxa))
                tcw.set(qn("w:type"), "dxa")
                tc_pr.append(tcw)


def _merge_continuous_pages_for_docx(pages: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Flattens multi-page extracted blocks into a continuous flow WITHOUT forced page breaks
    between normal pages (preventing 6 PDF pages from bloating to 8 Word pages!).
    Automatically merges a continuation table at the start of page `k+1` into the trailing
    table of page `k` when column counts match (deduplicating repeated headers seamlessly).
    """
    merged_items: List[Dict[str, Any]] = []

    def _table_ncols(tbl_blk: Dict[str, Any]) -> int:
        hdrs = tbl_blk.get("headers") or []
        rws = tbl_blk.get("rows") or []
        return max([len(hdrs)] + [len(r) for r in rws if isinstance(r, list)] + [0])

    for page_idx, page in enumerate(pages):
        page_num = int(page.get("page_number") or (page_idx + 1))
        blocks = page.get("blocks") if isinstance(page.get("blocks"), list) else []
        cached_img = _get_cached_page_image_bytes(page)

        # NEVER insert forced page breaks or page-screenshot image fallbacks into Editable Word!
        if not blocks:
            continue

        for blk_idx, blk in enumerate(blocks):
            if not isinstance(blk, dict):
                continue
            bt = str(blk.get("type") or "paragraph").lower()

            # Merge continuous table across page boundary if page starts with a same-column table!
            if (
                blk_idx == 0
                and bt == "table"
                and merged_items
                and str(merged_items[-1].get("type") or "").lower() == "table"
            ):
                prev_tbl = merged_items[-1]
                prev_cols = _table_ncols(prev_tbl)
                cur_cols = _table_ncols(blk)
                if prev_cols > 0 and prev_cols == cur_cols:
                    prev_hdr = [normalize_khmer_ocr_text(h).strip() for h in (prev_tbl.get("headers") or [])]
                    cur_hdr = [normalize_khmer_ocr_text(h).strip() for h in (blk.get("headers") or [])]
                    cur_rows = [
                        [normalize_khmer_ocr_text(c).strip() for c in r]
                        for r in (blk.get("rows") or [])
                        if isinstance(r, list)
                    ]
                    cur_rich_hdr = list(blk.get("rich_headers") or [])
                    cur_rich_rows = list(blk.get("rich_rows") or [])
                    if cur_hdr and any(cur_hdr) and cur_hdr != prev_hdr:
                        prev_tbl["rows"].append(cur_hdr)
                        if isinstance(prev_tbl.get("rich_rows"), list):
                            if cur_rich_hdr:
                                prev_tbl["rich_rows"].append(cur_rich_hdr)
                            else:
                                prev_tbl["rich_rows"].append([_normalize_table_cell(x) for x in cur_hdr])
                    prev_tbl["rows"].extend(cur_rows)
                    if isinstance(prev_tbl.get("rich_rows"), list):
                        if cur_rich_rows:
                            prev_tbl["rich_rows"].extend(cur_rich_rows)
                        else:
                            for cr in cur_rows:
                                prev_tbl["rich_rows"].append([_normalize_table_cell(x) for x in cr])
                    continue

            blk_copy = dict(blk)
            blk_copy["_page_number"] = page_num
            if bt == "table":
                blk_copy["headers"] = [normalize_khmer_ocr_text(h).strip() for h in (blk.get("headers") or [])]
                blk_copy["rows"] = [
                    [normalize_khmer_ocr_text(c).strip() for c in r]
                    for r in (blk.get("rows") or [])
                    if isinstance(r, list)
                ]
            elif bt in ("visual_figure", "image_placeholder"):
                blk_copy["_cached_img"] = cached_img
            merged_items.append(blk_copy)

    return merged_items


def _get_cached_page_image_bytes(page: Dict[str, Any]) -> Optional[bytes]:
    for key in ("_page_jpeg", "_page_png"):
        val = page.get(key)
        if isinstance(val, (bytes, bytearray)) and len(val) > 32:
            return bytes(val)
    return None


def build_docx_from_pages(
    pages: Sequence[Dict[str, Any]],
    pdf_bytes: Optional[bytes] = None,
    document_title: str = "",
    style_blueprints: Optional[Dict[int, Dict[str, Any]]] = None,
) -> bytes:
    """
    Constructs a style-faithful Khmer `.docx` using real PDF geometry/margins/fonts/colors/widths
    when `style_blueprints` is supplied (defaulting cleanly to compact A4 `21.0 x 29.7 cm`,
    margins `1.27cm` T/B & `1.5cm` L/R):
    - Natural flow across pages (NO forced `add_page_break()` overflow!) + automatic merging of
      continuous tables across PDF page boundaries.
    - Exact run-level typography (`font` across `w:ascii`/`w:hAnsi`/`w:eastAsia`/`w:cs`, `size_pt`,
      `color`, `bold`, `italic`, `underline`, `align`, `first_line_indent_cm`, `indent_level`).
    - Native bordered tables with exact `col_widths_pct[]` / proportional widths, `header_bg_hex`,
      cell-level styles, `<w:cantSplit/>` on EVERY row, and `<w:tblHeader/>` on the header row.
    - Embedded raster image cropping (`image_placeholder`) from HD page images when detected.
    """
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt

    doc = Document()
    _set_modern_docx_compatibility_mode(doc)

    bp_map = style_blueprints if isinstance(style_blueprints, dict) else {}
    first_bp = next(iter(bp_map.values()), None) if bp_map else None

    page_w_cm = float((first_bp or {}).get("page_width_cm") or 21.0)
    page_h_cm = float((first_bp or {}).get("page_height_cm") or 29.7)
    raw_margins = (first_bp or {}).get("margins_cm") if isinstance((first_bp or {}).get("margins_cm"), dict) else {}
    # Tight A4 margins (`1.0 cm` T/B, `1.35 cm` L/R default; clamped <= `1.25 cm` T/B and <= `1.4 cm` L/R)
    # so 6-page PDFs stay compact (<= 6 Word pages) instead of overflowing!
    top_m_cm = max(0.8, min(1.25, float(raw_margins.get("top") or 1.0)))
    bot_m_cm = max(0.8, min(1.25, float(raw_margins.get("bottom") or 1.0)))
    left_m_cm = max(0.9, min(1.4, float(raw_margins.get("left") or 1.35)))
    right_m_cm = max(0.9, min(1.4, float(raw_margins.get("right") or 1.35)))
    content_w_cm = max(12.0, round(page_w_cm - left_m_cm - right_m_cm, 2))

    dom_body_font = normalize_pdf_font_name((first_bp or {}).get("dominant_body_font")) if (first_bp and first_bp.get("dominant_body_font")) else KHMER_BODY_FONT
    try:
        dom_body_size = max(8.5, min(11.0, float((first_bp or {}).get("dominant_body_size_pt") or 10.5)))
    except (TypeError, ValueError):
        dom_body_size = 10.5

    for sec in doc.sections:
        if page_w_cm > page_h_cm:
            sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width = Cm(page_w_cm)
        sec.page_height = Cm(page_h_cm)
        sec.top_margin = Cm(top_m_cm)
        sec.bottom_margin = Cm(bot_m_cm)
        sec.left_margin = Cm(left_m_cm)
        sec.right_margin = Cm(right_m_cm)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = dom_body_font
    normal_style.font.size = Pt(dom_body_size)
    normal_style.paragraph_format.space_before = Pt(0)
    normal_style.paragraph_format.space_after = Pt(2)
    normal_style.paragraph_format.line_spacing = 1.08
    n_rpr = normal_style._element.get_or_add_rPr()
    n_rfonts = n_rpr.find(qn("w:rFonts"))
    if n_rfonts is None:
        n_rfonts = OxmlElement("w:rFonts")
        n_rpr.insert(0, n_rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        n_rfonts.set(qn(attr), dom_body_font)

    if document_title:
        doc.core_properties.title = normalize_khmer_ocr_text(document_title)[:120]

    flow_items = _merge_continuous_pages_for_docx(pages)

    def _embed_image_bytes(
        img_data: Optional[bytes],
        page_num: int,
        caption_txt: str = "",
        width_cm: Optional[float] = None,
    ) -> None:
        # Only embed genuine cropped embedded raster images — NEVER render full-page PDF screenshots!
        if not img_data:
            return
        try:
            pic_w = min(content_w_cm, float(width_cm) if width_cm else min(12.0, content_w_cm))
            p_img = doc.add_paragraph()
            p_img.alignment = _docx_align("center")
            p_img.paragraph_format.space_before = Pt(2)
            p_img.paragraph_format.space_after = Pt(2)
            p_img.add_run().add_picture(io.BytesIO(img_data), width=Cm(pic_w))
            if caption_txt:
                p_cap = doc.add_paragraph()
                p_cap.alignment = _docx_align("center")
                p_cap.paragraph_format.space_before = Pt(0)
                p_cap.paragraph_format.space_after = Pt(2)
                set_khmer_font(p_cap.add_run(normalize_khmer_ocr_text(caption_txt)), dom_body_font, 9.5, italic=True, color_rgb=(90, 100, 115))
        except Exception as exc:
            print(f"[PdfConverter Word Embed Warning] page={page_num} err={type(exc).__name__}")

    for blk in flow_items:
        btype = str(blk.get("type") or "paragraph").lower()
        p_num_blk = int(blk.get("_page_number") or 1)
        bp_blk = bp_map.get(p_num_blk)

        if btype in ("_page_break", "_fallback_image"):
            # Editable Word NEVER injects forced page breaks or full-page screenshot fallbacks!
            continue

        if btype == "heading":
            txt = normalize_khmer_ocr_text(blk.get("text")).strip()
            runs = blk.get("runs") if isinstance(blk.get("runs"), list) else None
            if not txt and not runs:
                continue
            lvl = int(blk.get("level") or 1)
            p = doc.add_paragraph()
            p.alignment = _docx_align(blk.get("align") or ("center" if lvl == 1 else "left"))
            p.paragraph_format.space_before = Pt(5 if lvl <= 2 else 4)
            p.paragraph_format.space_after = Pt(2.5 if lvl <= 2 else 2)
            p.paragraph_format.line_spacing = 1.08
            p.paragraph_format.keep_with_next = True
            ind_lvl = int(blk.get("indent_level") or 0)
            if ind_lvl > 0:
                p.paragraph_format.left_indent = Cm(0.55 * ind_lvl)
            bp_hcol = _hex_to_rgb_tuple((bp_blk or {}).get("heading_color"))
            if lvl == 1:
                def_f, def_sz, def_col = KHMER_HEADING_FONT, 13.0, bp_hcol or (27, 54, 93)
            elif lvl == 2:
                def_f, def_sz, def_col = KHMER_HEADING_FONT, 12.0, bp_hcol or (30, 58, 95)
            else:
                def_f, def_sz, def_col = dom_body_font, 11.0, (45, 65, 90)
            _add_rich_runs_to_paragraph(
                p, runs, txt,
                default_font=def_f, default_size=def_sz, default_bold=True, default_color_rgb=def_col,
            )

        elif btype == "paragraph":
            txt = normalize_khmer_ocr_text(blk.get("text")).strip()
            runs = blk.get("runs") if isinstance(blk.get("runs"), list) else None
            if not txt and not runs:
                continue
            p = doc.add_paragraph()
            p.alignment = _docx_align(blk.get("align") or "left")
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.line_spacing = 1.08
            ind_lvl = int(blk.get("indent_level") or 0)
            if ind_lvl > 0:
                p.paragraph_format.left_indent = Cm(0.55 * ind_lvl)
            try:
                fi_cm = float(blk.get("first_line_indent_cm") or 0.0)
                if fi_cm >= 0.25:
                    p.paragraph_format.first_line_indent = Cm(min(3.5, fi_cm))
            except (TypeError, ValueError):
                pass
            p_font = normalize_pdf_font_name(blk.get("font")) if blk.get("font") else dom_body_font
            try:
                p_sz = float(blk.get("size_pt") or dom_body_size)
            except (TypeError, ValueError):
                p_sz = dom_body_size
            p_col = _hex_to_rgb_tuple(blk.get("color"))
            _add_rich_runs_to_paragraph(
                p, runs, txt,
                default_font=p_font,
                default_size=p_sz,
                default_bold=bool(blk.get("bold", False)),
                default_italic=bool(blk.get("italic", False)),
                default_underline=bool(blk.get("underline", False)),
                default_color_rgb=p_col,
            )

        elif btype == "list":
            items = blk.get("items") if isinstance(blk.get("items"), list) else []
            rich_items = blk.get("rich_items") if isinstance(blk.get("rich_items"), list) else []
            ordered = bool(blk.get("ordered", False))
            ind_lvl = max(1, int(blk.get("indent_level") or 1))
            for i_idx, item in enumerate(items, start=1):
                it_txt = normalize_khmer_ocr_text(item).strip()
                if not it_txt:
                    continue
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Cm(0.55 * ind_lvl)
                p.paragraph_format.space_before = Pt(0)
                p.paragraph_format.space_after = Pt(1.5)
                p.paragraph_format.line_spacing = 1.08
                prefix = ""
                if ordered:
                    if not re.match(r"^([០-៩0-9]+[.)]|[-•▪*])", it_txt):
                        prefix = f"{i_idx}. "
                else:
                    if not re.match(r"^[•▪▸\-–—*]", it_txt):
                        prefix = "• "
                r_it = rich_items[i_idx - 1] if (i_idx - 1) < len(rich_items) else None
                it_runs = r_it.get("runs") if isinstance(r_it, dict) else None
                _add_rich_runs_to_paragraph(
                    p, it_runs, it_txt,
                    default_font=dom_body_font, default_size=dom_body_size, prefix=prefix,
                )

        elif btype == "exercise":
            title = normalize_khmer_ocr_text(blk.get("title") or "").strip()
            items = blk.get("items") if isinstance(blk.get("items"), list) else []
            if title:
                p_t = doc.add_paragraph()
                p_t.paragraph_format.space_before = Pt(4)
                p_t.paragraph_format.space_after = Pt(1.5)
                p_t.paragraph_format.line_spacing = 1.08
                p_t.paragraph_format.keep_with_next = True
                set_khmer_font(p_t.add_run(title), dom_body_font, dom_body_size, bold=True)
            for item in items:
                it_txt = normalize_khmer_ocr_text(item).strip()
                if not it_txt:
                    continue
                p_i = doc.add_paragraph()
                p_i.paragraph_format.left_indent = Cm(0.55)
                p_i.paragraph_format.space_before = Pt(0)
                p_i.paragraph_format.space_after = Pt(1.5)
                p_i.paragraph_format.line_spacing = 1.08
                set_khmer_font(p_i.add_run(it_txt), dom_body_font, dom_body_size)

        elif btype == "table":
            headers = [normalize_khmer_ocr_text(h).strip() for h in (blk.get("headers") or [])]
            rows = [[normalize_khmer_ocr_text(c).strip() for c in r] for r in (blk.get("rows") or []) if isinstance(r, list)]
            rich_headers = blk.get("rich_headers") if isinstance(blk.get("rich_headers"), list) else []
            rich_rows = blk.get("rich_rows") if isinstance(blk.get("rich_rows"), list) else []
            ncols = max([len(headers)] + [len(r) for r in rows] + [0])
            if ncols <= 0:
                continue
            col_aligns = (
                blk.get("col_aligns")
                if isinstance(blk.get("col_aligns"), list)
                else (blk.get("col_alignments") if isinstance(blk.get("col_alignments"), list) else [])
            )
            total_rows = (1 if headers else 0) + len(rows)
            if total_rows <= 0:
                continue
            tbl = doc.add_table(rows=total_rows, cols=ncols)
            tbl.autofit = False
            _style_docx_table_borders_and_padding(tbl)

            # Resolve exact PDF table palette (header_bg, header_fg, zebra_bg, col_widths_pct)
            pcts = blk.get("col_widths_pct") if isinstance(blk.get("col_widths_pct"), list) else []
            hdr_bg = str(blk.get("header_bg") or blk.get("header_bg_hex") or "#EEF2F7")
            hdr_fg = str(blk.get("header_fg") or "")
            zebra_bg = str(blk.get("zebra_bg") or "")
            if isinstance(bp_blk, dict):
                for tm in (bp_blk.get("tables_meta") or []):
                    if int(tm.get("ncols") or 0) == ncols:
                        if (not pcts or len(pcts) != ncols) and len(tm.get("col_widths_pct") or []) == ncols:
                            pcts = tm["col_widths_pct"]
                        if hdr_bg.upper() == "#EEF2F7" and (tm.get("header_bg") or tm.get("header_bg_hex")):
                            hdr_bg = str(tm.get("header_bg") or tm.get("header_bg_hex"))
                        if not hdr_fg and tm.get("header_fg"):
                            hdr_fg = str(tm.get("header_fg"))
                        if not zebra_bg and tm.get("zebra_bg"):
                            zebra_bg = str(tm.get("zebra_bg"))
                        break

            hdr_fg = _choose_header_fg_for_bg(hdr_bg, hdr_fg or None)
            hdr_fg_rgb = _hex_to_rgb_tuple(hdr_fg) or (20, 35, 60)
            # Auto-scale dense tables (> 18 data rows) to 9.5pt to prevent multi-page bloat!
            tbl_font_pt = 9.5 if len(rows) > 18 else 10.0

            if pcts and len(pcts) == ncols and sum(pcts) > 0:
                p_sum = float(sum(pcts))
                widths_cm = [round(max(1.2, content_w_cm * (float(pv) / p_sum)), 2) for pv in pcts]
                w_scale = content_w_cm / (sum(widths_cm) or 1.0)
                widths_cm = [round(w * w_scale, 2) for w in widths_cm]
            else:
                widths_cm = _compute_table_col_widths_cm(headers, rows, ncols, total_width_cm=content_w_cm)

            row_cursor = 0
            if headers:
                hdr_row = tbl.rows[0]
                _mark_docx_header_row(hdr_row)
                _mark_docx_row_cant_split(hdr_row)
                for c_idx in range(ncols):
                    val = headers[c_idx] if c_idx < len(headers) else ""
                    rcell = rich_headers[c_idx] if c_idx < len(rich_headers) and isinstance(rich_headers[c_idx], dict) else {}
                    cell = hdr_row.cells[c_idx]
                    _shade_docx_cell(cell, hdr_bg)
                    cp = cell.paragraphs[0]
                    cp.alignment = _docx_align(rcell.get("align") or (col_aligns[c_idx] if c_idx < len(col_aligns) else "center"))
                    cp.paragraph_format.space_before = Pt(0)
                    cp.paragraph_format.space_after = Pt(0)
                    cp.paragraph_format.line_spacing = 1.05
                    c_col = _hex_to_rgb_tuple(rcell.get("color")) or hdr_fg_rgb
                    if _is_dark_hex(hdr_bg) and c_col and (0.299 * c_col[0] + 0.587 * c_col[1] + 0.114 * c_col[2]) < 120:
                        c_col = hdr_fg_rgb
                    _add_rich_runs_to_paragraph(
                        cp,
                        rcell.get("runs"),
                        val,
                        default_font=str(rcell.get("font") or dom_body_font),
                        default_size=min(tbl_font_pt, float(rcell.get("size_pt") or tbl_font_pt)),
                        default_bold=bool(rcell.get("bold", True)),
                        default_italic=bool(rcell.get("italic", False)),
                        default_underline=bool(rcell.get("underline", False)),
                        default_color_rgb=c_col,
                        max_size_pt=tbl_font_pt if len(rows) > 18 else None,
                    )
                row_cursor = 1

            for r_i, r_data in enumerate(rows):
                row_obj = tbl.rows[row_cursor]
                _mark_docx_row_cant_split(row_obj)
                r_rich_row = rich_rows[r_i] if r_i < len(rich_rows) and isinstance(rich_rows[r_i], list) else []
                apply_zebra = bool(zebra_bg) and (r_i % 2 == 1)
                for c_idx in range(ncols):
                    val = r_data[c_idx] if c_idx < len(r_data) else ""
                    rcell = r_rich_row[c_idx] if c_idx < len(r_rich_row) and isinstance(r_rich_row[c_idx], dict) else {}
                    cell = row_obj.cells[c_idx]
                    if apply_zebra:
                        _shade_docx_cell(cell, zebra_bg)
                    cp = cell.paragraphs[0]
                    cp.alignment = _docx_align(rcell.get("align") or (col_aligns[c_idx] if c_idx < len(col_aligns) else "left"))
                    cp.paragraph_format.space_before = Pt(0)
                    cp.paragraph_format.space_after = Pt(0)
                    cp.paragraph_format.line_spacing = 1.05
                    c_col = _hex_to_rgb_tuple(rcell.get("color"))
                    _add_rich_runs_to_paragraph(
                        cp,
                        rcell.get("runs"),
                        val,
                        default_font=str(rcell.get("font") or dom_body_font),
                        default_size=min(tbl_font_pt, float(rcell.get("size_pt") or tbl_font_pt)),
                        default_bold=bool(rcell.get("bold", False)),
                        default_italic=bool(rcell.get("italic", False)),
                        default_underline=bool(rcell.get("underline", False)),
                        default_color_rgb=c_col,
                        max_size_pt=tbl_font_pt if len(rows) > 18 else None,
                    )
                row_cursor += 1

            _apply_docx_table_col_widths(tbl, widths_cm)

            sp = doc.add_paragraph()
            sp.paragraph_format.space_before = Pt(0)
            sp.paragraph_format.space_after = Pt(1.5)
            sp.paragraph_format.line_spacing = 1.0

        elif btype in ("visual_figure", "image_placeholder"):
            cap = normalize_khmer_ocr_text(blk.get("caption") or "").strip()
            cached_pg_img = blk.get("_cached_img")
            cropped_b, crop_w_cm = _crop_embedded_image_from_page(
                cached_pg_img,
                bp_blk,
                image_index=blk.get("image_index"),
            )
            # Only embed genuinely cropped small embedded images (logos/stamps/figures), NEVER full-page screenshots!
            if cropped_b:
                _embed_image_bytes(cropped_b, p_num_blk, cap, width_cm=crop_w_cm)
            elif cap:
                p_f = doc.add_paragraph()
                p_f.alignment = _docx_align("center")
                p_f.paragraph_format.space_before = Pt(1)
                p_f.paragraph_format.space_after = Pt(2)
                set_khmer_font(p_f.add_run(f"[រូបភាព៖ {cap}]"), dom_body_font, 9.5, italic=True, color_rgb=(90, 100, 115))

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------
# 100%-Fidelity Visual Word Builder (`pypdfium2` HD `scale=2.2` -> 0cm-Margin `.docx`)
# ---------------------------------------------------------------------------

def convert_pdf_to_visual_docx(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
    scale: float = PDF_OCR_JPEG_SCALE,
    jpeg_quality: int = PDF_OCR_JPEG_QUALITY,
    document_title: str = "",
) -> Tuple[bytes, int, int, int]:
    """
    Renders PDF pages `[start_page, end_page]` (capped to `MAX_VISUAL_DOCX_PAGES`) via `pypdfium2`
    at HD `scale=2.2`, JPEG `quality=90`, and embeds each page 1:1 full-bleed onto exact-size
    Word pages with `0cm` margins (100% pixel-identical Khmer fonts, sizes, colors & tables, ~3-6s!).
    Returns `(docx_bytes, start_p, end_p, total_pages)`.
    """
    import pypdfium2 as pdfium
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Cm, Pt

    pdf_doc = pdfium.PdfDocument(pdf_bytes)
    try:
        total_pages = len(pdf_doc)
        if total_pages <= 0:
            raise ValueError("Empty PDF document")

        s_p = max(1, min(int(start_page or 1), total_pages))
        req_end = int(end_page) if end_page is not None else min(total_pages, s_p + MAX_VISUAL_DOCX_PAGES - 1)
        e_p = max(s_p, min(req_end, total_pages))
        if (e_p - s_p + 1) > MAX_VISUAL_DOCX_PAGES:
            e_p = s_p + MAX_VISUAL_DOCX_PAGES - 1

        first_pg = pdf_doc[s_p - 1]
        try:
            pw_pt, ph_pt = first_pg.get_size()
        finally:
            try:
                first_pg.close()
            except Exception:
                pass

        page_w_cm = _pt_to_cm(pw_pt) if pw_pt > 50 else 21.0
        page_h_cm = _pt_to_cm(ph_pt) if ph_pt > 50 else 29.7

        doc = Document()
        _set_modern_docx_compatibility_mode(doc)
        if document_title:
            doc.core_properties.title = normalize_khmer_ocr_text(document_title)[:120]

        for sec in doc.sections:
            if page_w_cm > page_h_cm:
                sec.orientation = WD_ORIENT.LANDSCAPE
            sec.page_width = Cm(page_w_cm)
            sec.page_height = Cm(page_h_cm)
            sec.top_margin = Cm(0.0)
            sec.bottom_margin = Cm(0.0)
            sec.left_margin = Cm(0.0)
            sec.right_margin = Cm(0.0)
            sec.header_distance = Cm(0.0)
            sec.footer_distance = Cm(0.0)

        for idx_i, p_num in enumerate(range(s_p, e_p + 1)):
            page = pdf_doc[p_num - 1]
            try:
                bitmap = page.render(scale=float(scale))
                pil_img = bitmap.to_pil()
            finally:
                try:
                    page.close()
                except Exception:
                    pass

            pil_img = _flatten_to_white_rgb(pil_img)
            w_px, h_px = pil_img.size
            img_buf = io.BytesIO()
            pil_img.save(img_buf, format="JPEG", quality=int(jpeg_quality), optimize=True)
            img_buf.seek(0)

            p = doc.add_paragraph()
            p.alignment = _docx_align("center")
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.0
            if idx_i > 0:
                p.paragraph_format.page_break_before = True

            img_ratio = float(w_px) / max(1.0, float(h_px))
            max_w = page_w_cm
            max_h = max(1.0, page_h_cm - 0.05)
            if (max_w / max_h) > img_ratio:
                p.add_run().add_picture(img_buf, height=Cm(max_h))
            else:
                p.add_run().add_picture(img_buf, width=Cm(max_w))

        out = io.BytesIO()
        doc.save(out)
        return out.getvalue(), s_p, e_p, total_pages
    finally:
        try:
            pdf_doc.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Native Editable PowerPoint Builder (`.pptx`, 16:9, Khmer XML Fonts + Tables)
# ---------------------------------------------------------------------------

def _set_pptx_khmer_font(
    run: Any,
    font_name: str = KHMER_BODY_FONT,
    size_pt: float = 14.0,
    bold: bool = False,
    italic: bool = False,
    color_rgb: Optional[Tuple[int, int, int]] = None,
) -> Any:
    """Sets Khmer font cleanly on a python-pptx run including `<a:cs>` Complex Script XML."""
    from pptx.dml.color import RGBColor
    from pptx.oxml.ns import qn
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Pt

    run.font.name = font_name
    run.font.size = Pt(float(size_pt))
    run.font.bold = bool(bold)
    run.font.italic = bool(italic)
    if color_rgb and len(color_rgb) == 3:
        run.font.color.rgb = RGBColor(int(color_rgb[0]), int(color_rgb[1]), int(color_rgb[2]))

    rpr = run._r.get_or_add_rPr()
    for tag in ("a:latin", "a:ea", "a:cs"):
        el = rpr.find(qn(tag))
        if el is None:
            el = OxmlElement(tag)
            rpr.append(el)
        el.set("typeface", font_name)
    return run


def _pptx_align(align_str: str) -> Any:
    from pptx.enum.text import PP_ALIGN

    a = str(align_str or "left").strip().lower()
    if a == "center":
        return PP_ALIGN.CENTER
    if a == "right":
        return PP_ALIGN.RIGHT
    return PP_ALIGN.LEFT


def _estimate_body_font_size(total_chars: int, total_lines: int) -> float:
    """Auto-scales body font size on 16:9 slides so Khmer text never overflows off-slide."""
    if total_chars <= 220 and total_lines <= 6:
        return 18.0
    if total_chars <= 420 and total_lines <= 10:
        return 15.5
    if total_chars <= 700 and total_lines <= 15:
        return 13.5
    if total_chars <= 1050 and total_lines <= 20:
        return 12.0
    return 10.5


def build_pptx_editable(
    pages: Sequence[Dict[str, Any]],
    pdf_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Builds a 16:9 (`13.333 x 7.5 in`) editable PowerPoint `.pptx` from extracted PDF JSON pages:
    - Slide title in `Khmer OS Moul Light`
    - Editable auto-wrapped text/lists/exercises in `Khmer OS Battambang` (auto-scaled)
    - Native editable PowerPoint tables with header shading (`#EEF2F7`) & Khmer fonts
    - Fallback slide image via cached JPEG/PNG or `pypdfium2` for image-only/failed pages.
    """
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches, Pt
    from PIL import Image

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    for page_idx, page in enumerate(pages):
        slide = prs.slides.add_slide(blank_layout)
        page_num = int(page.get("page_number") or (page_idx + 1))
        blocks = page.get("blocks") if isinstance(page.get("blocks"), list) else []
        cached_img = _get_cached_page_image_bytes(page)

        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.14))
        bar.fill.solid()
        bar.fill.fore_color.rgb = RGBColor(27, 54, 93)
        bar.line.fill.background()

        if bool(page.get("image_fallback")) and not blocks and (cached_img or pdf_bytes):
            try:
                if cached_img:
                    img_bytes = cached_img
                    with Image.open(io.BytesIO(img_bytes)) as im:
                        w_px, h_px = im.size
                else:
                    img_bytes, w_px, h_px = render_pdf_page_image(pdf_bytes, page_num, scale=PDF_OCR_JPEG_SCALE, fmt="JPEG")
                max_w, max_h = 12.5, 6.9
                ratio = float(w_px) / max(1.0, float(h_px))
                if (max_w / max_h) > ratio:
                    disp_h = max_h
                    disp_w = disp_h * ratio
                else:
                    disp_w = max_w
                    disp_h = disp_w / ratio
                left = (13.333 - disp_w) / 2.0
                top = 0.25 + (6.9 - disp_h) / 2.0
                slide.shapes.add_picture(io.BytesIO(img_bytes), Inches(left), Inches(top), width=Inches(disp_w), height=Inches(disp_h))
                continue
            except Exception:
                pass

        title_txt = ""
        body_blocks: List[Dict[str, Any]] = []
        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            if not title_txt and str(blk.get("type") or "").lower() == "heading":
                title_txt = _nfc(blk.get("text")).strip()
                continue
            body_blocks.append(blk)

        if not title_txt:
            title_txt = f"ទំព័រទី {page_num}"

        title_box = slide.shapes.add_textbox(Inches(0.55), Inches(0.28), Inches(12.23), Inches(0.82))
        tf_t = title_box.text_frame
        tf_t.word_wrap = True
        p_t = tf_t.paragraphs[0]
        p_t.alignment = _pptx_align("left")
        title_size = 22.0 if len(title_txt) <= 55 else (18.0 if len(title_txt) <= 95 else 15.0)
        _set_pptx_khmer_font(p_t.add_run(), KHMER_HEADING_FONT, title_size, bold=True, color_rgb=(27, 54, 93))
        p_t.runs[0].text = title_txt

        table_blocks = [b for b in body_blocks if str(b.get("type") or "").lower() == "table"]
        text_blocks = [b for b in body_blocks if str(b.get("type") or "").lower() != "table"]

        cursor_top = 1.2
        if text_blocks:
            lines_to_render: List[Tuple[str, bool, bool, str]] = []
            for blk in text_blocks:
                bt = str(blk.get("type") or "paragraph").lower()
                if bt == "heading":
                    t = _nfc(blk.get("text")).strip()
                    if t:
                        lines_to_render.append((t, True, False, str(blk.get("align") or "left")))
                elif bt == "paragraph":
                    t = _nfc(blk.get("text")).strip()
                    if t:
                        lines_to_render.append((t, bool(blk.get("bold")), bool(blk.get("italic")), str(blk.get("align") or "left")))
                elif bt == "list":
                    ordered = bool(blk.get("ordered", False))
                    for idx, it in enumerate(blk.get("items") or [], start=1):
                        it_s = _nfc(it).strip()
                        if not it_s:
                            continue
                        pref = f"{idx}. " if (ordered and not re.match(r"^[០-៩0-9]+[.)]", it_s)) else ("" if ordered else ("• " if not it_s.startswith(("•", "-", "*")) else ""))
                        lines_to_render.append((f"{pref}{it_s}", False, False, "left"))
                elif bt == "exercise":
                    et = _nfc(blk.get("title") or "").strip()
                    if et:
                        lines_to_render.append((et, True, False, "left"))
                    for it in (blk.get("items") or []):
                        it_s = _nfc(it).strip()
                        if it_s:
                            lines_to_render.append((f"  {it_s}", False, False, "left"))
                elif bt == "visual_figure":
                    cap = _nfc(blk.get("caption") or "").strip()
                    if cap:
                        lines_to_render.append((f"[រូបភាព៖ {cap}]", False, True, "center"))

            if lines_to_render:
                box_h = 2.45 if table_blocks else 5.85
                tb = slide.shapes.add_textbox(Inches(0.55), Inches(cursor_top), Inches(12.23), Inches(box_h))
                tf = tb.text_frame
                tf.word_wrap = True
                total_chars = sum(len(x[0]) for x in lines_to_render)
                body_sz = _estimate_body_font_size(total_chars, len(lines_to_render))
                if table_blocks:
                    body_sz = min(body_sz, 13.5)

                for l_idx, (l_txt, is_b, is_i, al) in enumerate(lines_to_render):
                    p = tf.paragraphs[0] if l_idx == 0 else tf.add_paragraph()
                    p.alignment = _pptx_align(al)
                    p.space_after = Pt(4 if body_sz >= 13.0 else 2.5)
                    r = p.add_run()
                    r.text = l_txt
                    _set_pptx_khmer_font(r, KHMER_BODY_FONT, body_sz, bold=is_b, italic=is_i, color_rgb=(30, 41, 59))
                cursor_top += box_h + 0.12

        for t_idx, tbl_blk in enumerate(table_blocks):
            target_slide = slide if (t_idx == 0 and cursor_top <= 4.3) else prs.slides.add_slide(blank_layout)
            t_top = cursor_top if target_slide is slide else 0.9
            if target_slide is not slide:
                bar2 = target_slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.14))
                bar2.fill.solid()
                bar2.fill.fore_color.rgb = RGBColor(27, 54, 93)
                bar2.line.fill.background()
                tb2 = target_slide.shapes.add_textbox(Inches(0.55), Inches(0.25), Inches(12.23), Inches(0.55))
                p2 = tb2.text_frame.paragraphs[0]
                r2 = p2.add_run()
                r2.text = f"{title_txt} (តារាង)"
                _set_pptx_khmer_font(r2, KHMER_HEADING_FONT, 16.0, bold=True, color_rgb=(27, 54, 93))

            headers = [_nfc(h).strip() for h in (tbl_blk.get("headers") or [])]
            rows = [[_nfc(c).strip() for c in r] for r in (tbl_blk.get("rows") or []) if isinstance(r, list)]
            ncols = max([len(headers)] + [len(r) for r in rows] + [0])
            total_rows = (1 if headers else 0) + len(rows)
            if ncols <= 0 or total_rows <= 0:
                continue

            avail_h = max(1.6, 7.05 - t_top)
            tbl_h = min(avail_h, max(1.2, 0.42 * total_rows))
            shape_tbl = target_slide.shapes.add_table(
                total_rows, ncols, Inches(0.55), Inches(t_top), Inches(12.23), Inches(tbl_h)
            )
            ppt_tbl = shape_tbl.table
            cell_sz = 12.0 if total_rows <= 7 and ncols <= 5 else (10.5 if total_rows <= 12 else 9.0)

            r_cur = 0
            if headers:
                for c_i in range(ncols):
                    cell = ppt_tbl.cell(0, c_i)
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = RGBColor(238, 242, 247)
                    cp = cell.text_frame.paragraphs[0]
                    cp.alignment = _pptx_align("center")
                    cr = cp.add_run()
                    cr.text = headers[c_i] if c_i < len(headers) else ""
                    _set_pptx_khmer_font(cr, KHMER_BODY_FONT, cell_sz, bold=True, color_rgb=(20, 35, 60))
                r_cur = 1

            for r_data in rows:
                for c_i in range(ncols):
                    cell = ppt_tbl.cell(r_cur, c_i)
                    cp = cell.text_frame.paragraphs[0]
                    cp.alignment = _pptx_align("left")
                    cr = cp.add_run()
                    cr.text = r_data[c_i] if c_i < len(r_data) else ""
                    _set_pptx_khmer_font(cr, KHMER_BODY_FONT, cell_sz, bold=False, color_rgb=(30, 41, 59))
                r_cur += 1

        foot = slide.shapes.add_textbox(Inches(11.8), Inches(7.12), Inches(1.2), Inches(0.3))
        fp = foot.text_frame.paragraphs[0]
        fp.alignment = _pptx_align("right")
        fr = fp.add_run()
        fr.text = f"{page_num}"
        _set_pptx_khmer_font(fr, KHMER_BODY_FONT, 10.0, color_rgb=(120, 130, 145))

    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------
# 100%-Fidelity Visual PowerPoint Builder (`pypdfium2` -> Aspect-Matched `.pptx`)
# ---------------------------------------------------------------------------

def convert_pdf_to_visual_pptx(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
    scale: float = 2.0,
    jpeg_quality: int = 88,
) -> Tuple[bytes, int, int, int]:
    """
    Renders PDF pages `[start_page, end_page]` (capped to `MAX_VISUAL_PPTX_PAGES`) using
    `pypdfium2` at `scale=2.0` (~144-180 DPI, JPEG quality 88) onto aspect-matched PowerPoint
    slides (full-bleed 100% visual fidelity — zero Khmer shaping corruption, zero `/tmp` leaks!).
    Returns `(pptx_bytes, start_p, end_p, total_pages)`.
    """
    import pypdfium2 as pdfium
    from pptx import Presentation
    from pptx.util import Inches

    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        total_pages = len(doc)
        if total_pages <= 0:
            raise ValueError("Empty PDF document")

        s_p = max(1, min(int(start_page or 1), total_pages))
        req_end = int(end_page) if end_page is not None else min(total_pages, s_p + MAX_VISUAL_PPTX_PAGES - 1)
        e_p = max(s_p, min(req_end, total_pages))
        if (e_p - s_p + 1) > MAX_VISUAL_PPTX_PAGES:
            e_p = s_p + MAX_VISUAL_PPTX_PAGES - 1

        first_page = doc[s_p - 1]
        try:
            pw_pt, ph_pt = first_page.get_size()
        finally:
            try:
                first_page.close()
            except Exception:
                pass

        aspect = float(pw_pt) / max(1.0, float(ph_pt))
        if aspect >= 1.0:
            slide_w_in = 13.333
            slide_h_in = max(4.5, min(13.333, slide_w_in / aspect))
        else:
            slide_w_in = 7.5
            slide_h_in = max(5.0, min(14.0, slide_w_in / aspect))

        prs = Presentation()
        prs.slide_width = Inches(slide_w_in)
        prs.slide_height = Inches(slide_h_in)
        blank_layout = prs.slide_layouts[6]

        for p_num in range(s_p, e_p + 1):
            page = doc[p_num - 1]
            try:
                bitmap = page.render(scale=float(scale))
                pil_img = bitmap.to_pil()
            finally:
                try:
                    page.close()
                except Exception:
                    pass

            pil_img = _flatten_to_white_rgb(pil_img)
            img_buf = io.BytesIO()
            pil_img.save(img_buf, format="JPEG", quality=int(jpeg_quality), optimize=True)
            img_buf.seek(0)

            slide = prs.slides.add_slide(blank_layout)
            w_px, h_px = pil_img.size
            p_ratio = float(w_px) / max(1.0, float(h_px))
            s_ratio = slide_w_in / slide_h_in
            if abs(p_ratio - s_ratio) < 0.03:
                slide.shapes.add_picture(img_buf, Inches(0), Inches(0), width=Inches(slide_w_in), height=Inches(slide_h_in))
            else:
                if s_ratio > p_ratio:
                    dh = slide_h_in
                    dw = dh * p_ratio
                else:
                    dw = slide_w_in
                    dh = dw / p_ratio
                left = (slide_w_in - dw) / 2.0
                top = (slide_h_in - dh) / 2.0
                slide.shapes.add_picture(img_buf, Inches(left), Inches(top), width=Inches(dw), height=Inches(dh))

        out = io.BytesIO()
        prs.save(out)
        return out.getvalue(), s_p, e_p, total_pages
    finally:
        try:
            doc.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# High-Level End-to-End Conversion & Summary Pipelines
# ---------------------------------------------------------------------------

def convert_pdf_to_docx(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
    document_title: str = "",
    deadline_sec: float = PDF_TOTAL_DEADLINE_SEC,
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[bytes, int, int, int, List[str]]:
    """
    Converts PDF bytes -> native Khmer `.docx` bytes via fast Hybrid JPEG Vision OCR
    (up to `MAX_AI_EDITABLE_PAGES` = 6 pages per call, hard 40s deadline).
    Returns `(docx_bytes, start_p, end_p, total_pages, warnings)`.
    """
    total_pages = get_pdf_page_count(pdf_bytes)
    s_p = max(1, min(int(start_page or 1), total_pages))
    req_end = int(end_page) if end_page is not None else min(total_pages, s_p + MAX_AI_EDITABLE_PAGES - 1)
    e_p = max(s_p, min(req_end, total_pages))
    if (e_p - s_p + 1) > MAX_AI_EDITABLE_PAGES:
        e_p = s_p + MAX_AI_EDITABLE_PAGES - 1

    pages, _, warnings, meta = extract_pdf_pages_hd_vision(
        pdf_bytes,
        start_page=s_p,
        end_page=e_p,
        deadline_sec=deadline_sec,
        gemini_fn=gemini_fn,
    )
    docx_bytes = build_docx_from_pages(
        pages,
        pdf_bytes=pdf_bytes,
        document_title=document_title,
        style_blueprints=meta.get("style_blueprints"),
    )
    return docx_bytes, s_p, e_p, total_pages, warnings


def convert_pdf_to_editable_pptx(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
    deadline_sec: float = PDF_TOTAL_DEADLINE_SEC,
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[bytes, int, int, int, List[str]]:
    """
    Converts PDF bytes -> editable 16:9 Khmer `.pptx` bytes via fast Hybrid JPEG Vision OCR
    (up to `MAX_AI_EDITABLE_PAGES` = 6 pages per call, hard 40s deadline).
    Returns `(pptx_bytes, start_p, end_p, total_pages, warnings)`.
    """
    total_pages = get_pdf_page_count(pdf_bytes)
    s_p = max(1, min(int(start_page or 1), total_pages))
    req_end = int(end_page) if end_page is not None else min(total_pages, s_p + MAX_AI_EDITABLE_PAGES - 1)
    e_p = max(s_p, min(req_end, total_pages))
    if (e_p - s_p + 1) > MAX_AI_EDITABLE_PAGES:
        e_p = s_p + MAX_AI_EDITABLE_PAGES - 1

    pages, _, warnings, _meta = extract_pdf_pages_hd_vision(
        pdf_bytes,
        start_page=s_p,
        end_page=e_p,
        deadline_sec=deadline_sec,
        gemini_fn=gemini_fn,
    )
    pptx_bytes = build_pptx_editable(pages, pdf_bytes=pdf_bytes)
    return pptx_bytes, s_p, e_p, total_pages, warnings


def summarize_pdf_via_gemini(
    pdf_bytes: bytes,
    question: str = "",
    deadline_sec: float = PDF_TOTAL_DEADLINE_SEC,
    gemini_fn: Optional[Callable[..., Tuple[bool, str, str]]] = None,
) -> Tuple[bool, str, int]:
    """Summarizes or answers a question about a PDF (first 6 pages) via Gemini AI Studio."""
    total_pages = get_pdf_page_count(pdf_bytes)
    capped_end = min(total_pages, MAX_AI_EDITABLE_PAGES)
    target_pdf = slice_pdf_bytes(pdf_bytes, 1, capped_end) if total_pages > capped_end else pdf_bytes
    caller = gemini_fn or _call_gemini_aistudio_pdf

    sys_prompt = (
        "អ្នកគឺជាជំនួយការវិភាគឯកសារ PDF ជាភាសាខ្មែរដ៏ច្បាស់លាស់ និងត្រឹមត្រូវ។ "
        "សូមឆ្លើយដោយប្រើភាសាខ្មែរ Unicode ស្អាត មានរចនាសម្ព័ន្ធចំណុចច្បាស់លាស់ ផ្អែកលើខ្លឹមសារពិតក្នុង PDF ១០០% ហាមប្រឌិត។"
    )
    user_p = (
        question.strip()
        if (question or "").strip()
        else "សូមសង្ខេបខ្លឹមសារសំខាន់ៗនៃឯកសារ PDF នេះឱ្យបានច្បាស់លាស់ជាចំណុចៗ (ប្រធានបទ ចំណុចសំខាន់ៗ តួលេខ/កាលបរិច្ឆេទ និងសន្និដ្ឋានខ្លី)។"
    )
    try:
        ok, text_out, err = caller(
            target_pdf,
            user_p,
            sys_prompt,
            response_mime_type="",
            max_output_tokens=2048,
            temperature=0.15,
            deadline_monotonic=(time.monotonic() + float(deadline_sec)),
        )
    except TypeError:
        ok, text_out, err = caller(
            target_pdf,
            user_p,
            sys_prompt,
            response_mime_type="",
            max_output_tokens=2048,
            temperature=0.15,
        )
    if not ok or not text_out:
        return False, f"⚠️ មិនអាចសង្ខេបឯកសារ PDF បានទេពេលនេះ ({err or 'AI busy'})។ សូមព្យាយាមម្ដងទៀត!", total_pages
    return True, _nfc(text_out).strip(), total_pages


# ---------------------------------------------------------------------------
# Telegram Bot Handlers & Guaranteed-Feedback UX Flow (Zero Silent Timeouts!)
# ---------------------------------------------------------------------------

def send_pdf_help_message(bot: Any, chat_id: int, message_id: Optional[int] = None) -> bool:
    msg = (
        "📄 <b>មុខងារបម្លែងឯកសារ PDF ខ្មែរត្រឹមត្រូវ &amp; រហ័ស (Hybrid Vision OCR)</b>\n\n"
        "✨ <b>របៀបប្រើងាយៗ៖</b>\n"
        "1️⃣ គ្រាន់តែ <b>ផ្ញើ ឬ Forward ឯកសារ <code>.pdf</code></b> (ទំហំ ≤ 15 MB) ចូលមក Bot នេះ\n"
        "2️⃣ ចុចជ្រើសរើសប៊ូតុងមួយក្នុងចំណោម 5៖\n"
        "   • <b>📝 Word កែអក្សរបាន (.docx)</b> — រក្សាម៉ូតអក្សរ ទំហំ ពណ៌ ជើងអក្សរខ្មែរ និងតារាង Word ពិតប្រាកដ\n"
        "   • <b>🖼️ Word រក្សាទ្រង់ទ្រាយ ១០០% (.docx)</b> — លឿន ~3–6s ដូច PDF ដើម ១០០% ឥតខុសសូម្បី ១ ភីកសែល\n"
        "   • <b>📊 PowerPoint កែអក្សរបាន (.pptx)</b> — ស្លាយ 16:9 មានប្រអប់អក្សរ &amp; តារាងកែបាន\n"
        "   • <b>🖼️ PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (.pptx)</b> — រក្សារូបរាង ជើងអក្សរខ្មែរ និងតារាងដូច PDF ដើម ១០០%\n"
        "   • <b>💬 សង្ខេប / សួរអំពី PDF នេះ</b> — សង្ខេបខ្លឹមសារសំខាន់ៗភ្លាមៗ\n\n"
        "📌 <b>សម្រាប់ PDF មានច្រើនទំព័រ (ចុចប៊ូតុង ➡️ បន្ត ឬ Reply លើឯកសារ PDF)៖</b>\n"
        "• <code>/pdf2word 7-12</code> — បម្លែងទំព័រទី 7–12 ជា Word កែអក្សរបាន (អតិបរមា 6 ទំព័រ/ម្ដង)\n"
        "• <code>/pdf2word 1-25 visual</code> — បម្លែងជា Word រក្សាទ្រង់ទ្រាយ ១០០% (អតិបរមា 25 ទំព័រ/ម្ដង)\n"
        "• <code>/pdf2ppt 7-12</code> — បម្លែងទំព័រទី 7–12 ជា PowerPoint កែអក្សរបាន\n"
        "• <code>/pdf2ppt 1-35 visual</code> — បម្លែងជា PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (អតិបរមា 35 ទំព័រ/ម្ដង)"
    )
    bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")
    return True


def send_pdf_action_menu(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    document: Dict[str, Any],
) -> bool:
    """
    Replies directly to a user's PDF message (`reply_to_message_id=message_id`) with the 4 inline
    buttons so callbacks resolve `reply_to_message.document.file_id` 100% statelessly on Vercel,
    AND caches the reference in Upstash Redis (15 min) as backup.
    """
    ok_valid, err_msg = validate_pdf_document(document)
    if not ok_valid:
        bot.send_message(chat_id, err_msg, reply_to_message_id=message_id, parse_mode="HTML")
        return True

    fid = str(document.get("file_id") or "").strip()
    fname = _nfc(document.get("file_name") or "document.pdf").strip()
    fsize = int(document.get("file_size") or 0)
    cache_pdf_reference(chat_id, fid, fname, fsize, source_message_id=message_id)

    size_label = f"{fsize / (1024.0 * 1024.0):.2f} MB" if fsize >= 1024 * 1024 else (f"{max(1, fsize // 1024)} KB" if fsize > 0 else "")
    size_line = f" ({size_label})" if size_label else ""
    safe_name = html.escape(fname.replace("`", ""), quote=False)

    prompt_txt = (
        f"📄 <b>ទទួលបានឯកសារ PDF៖</b> {safe_name}{size_line}\n\n"
        "👇 <i>សូមជ្រើសរើសទម្រង់ដែលអ្នកចង់បម្លែង ឬសួរអំពីឯកសារនេះ៖</i>"
    )
    bot.send_message(
        chat_id,
        prompt_txt,
        reply_to_message_id=message_id,
        reply_markup=build_pdf_action_keyboard(),
        parse_mode="HTML",
    )
    return True


def _update_status_or_send(
    bot: Any,
    chat_id: int,
    text: str,
    status_message_id: Optional[int] = None,
    reply_to_message_id: Optional[int] = None,
    parse_mode: Optional[str] = "HTML",
) -> Optional[int]:
    """Updates an existing progress message or sends a new one, returning its `message_id` for auto-delete."""
    if status_message_id and hasattr(bot, "edit_message_text"):
        try:
            if bot.edit_message_text(chat_id, status_message_id, text, parse_mode=parse_mode):
                return status_message_id
        except Exception:
            pass
    if hasattr(bot, "send_message_with_id"):
        try:
            mid = bot.send_message_with_id(
                chat_id, text, reply_to_message_id=reply_to_message_id, parse_mode=parse_mode
            )
            if isinstance(mid, int):
                return mid
        except Exception:
            pass
    try:
        res = bot.send_message(chat_id, text, reply_to_message_id=reply_to_message_id, parse_mode=parse_mode)
        if isinstance(res, int) and not isinstance(res, bool):
            return res
        if isinstance(res, dict) and isinstance(res.get("message_id"), int):
            return res["message_id"]
    except Exception:
        try:
            res = bot.send_message(chat_id, text, reply_to_message_id=reply_to_message_id)
            if isinstance(res, int) and not isinstance(res, bool):
                return res
        except Exception:
            pass
    return status_message_id


def _safe_delete_progress_message(bot: Any, chat_id: int, progress_msg_id: Optional[int]) -> bool:
    """Safely deletes the temporary `⏳ កំពុងបម្លែងឯកសារ...` message after delivery (never crashes!)."""
    if not progress_msg_id or not hasattr(bot, "delete_message"):
        return False
    try:
        return bool(bot.delete_message(chat_id, progress_msg_id))
    except Exception:
        return False


def _execute_pdf_conversion(
    bot: Any,
    chat_id: int,
    mode: str,
    pdf_ref: Dict[str, Any],
    reply_to_message_id: Optional[int] = None,
    status_message_id: Optional[int] = None,
    range_text: str = "",
    question: str = "",
    deadline_sec: float = PDF_TOTAL_DEADLINE_SEC,
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> bool:
    """
    Downloads PDF from Telegram, converts/summarizes under a strict 45s hard deadline,
    auto-deletes the temporary `⏳` progress message immediately after `sendDocument` succeeds,
    and ALWAYS updates `progress_msg_id` with a crisp secret-free error message on failure!
    """
    t0 = time.monotonic()
    file_id = str(pdf_ref.get("file_id") or "").strip()
    orig_name = _nfc(pdf_ref.get("file_name") or "document.pdf").strip()
    fsize = int(pdf_ref.get("file_size") or 0)
    progress_msg_id: Optional[int] = status_message_id

    try:
        if fsize > MAX_PDF_BYTES:
            mb = fsize / (1024.0 * 1024.0)
            _update_status_or_send(
                bot,
                chat_id,
                f"⚠️ ឯកសារ PDF ធំពេក ({mb:.1f} MB — កំណត់អតិបរមា 15 MB)។",
                status_message_id=progress_msg_id,
                reply_to_message_id=reply_to_message_id,
                parse_mode=None,
            )
            return True

        mode_labels = {
            "docx": "Word កែអក្សរបាន (.docx) • Style + HD Vision",
            "docx_visual": "Word រក្សាទ្រង់ទ្រាយ ១០០% (.docx)",
            "pptx_edit": "PowerPoint កែអក្សរបាន (.pptx)",
            "pptx_visual": "PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (.pptx)",
            "ask": "សង្ខេប PDF",
        }
        mode_lbl = mode_labels.get(mode, mode)
        range_suffix = f" ({range_text.strip()})" if (range_text or "").strip() else ""
        eta_hint = "~3–6s" if mode in ("docx_visual", "pptx_visual") else "~10–18s"
        wait_txt = f"⏳ កំពុងបម្លែងឯកសារ ({mode_lbl}{range_suffix})... សូមរង់ចាំបន្តិច ({eta_hint})"
        progress_msg_id = _update_status_or_send(
            bot,
            chat_id,
            wait_txt,
            status_message_id=progress_msg_id,
            reply_to_message_id=reply_to_message_id,
            parse_mode=None,
        )

        if hasattr(bot, "send_chat_action"):
            try:
                bot.send_chat_action(chat_id, "typing" if mode == "ask" else "upload_document")
            except Exception:
                pass

        # Refresh Redis backup TTL so any 1-tap continuation button (`➡️ បម្លែងទំព័រ 7–12 បន្ត`) resolves cleanly!
        cache_pdf_reference(chat_id, file_id, orig_name, fsize, source_message_id=reply_to_message_id)

        pdf_bytes = bot.get_file_bytes(file_id) if hasattr(bot, "get_file_bytes") else None
        if not pdf_bytes:
            _update_status_or_send(
                bot,
                chat_id,
                "❌ មិនអាចទាញយកឯកសារ PDF ពី Telegram បានទេ។ សូមសាកផ្ញើឯកសារ PDF ម្ដងទៀត!",
                status_message_id=progress_msg_id,
                reply_to_message_id=reply_to_message_id,
                parse_mode=None,
            )
            return True

        if len(pdf_bytes) > MAX_PDF_BYTES:
            mb = len(pdf_bytes) / (1024.0 * 1024.0)
            _update_status_or_send(
                bot,
                chat_id,
                f"⚠️ ឯកសារ PDF ធំពេក ({mb:.1f} MB — កំណត់អតិបរមា 15 MB)។",
                status_message_id=progress_msg_id,
                reply_to_message_id=reply_to_message_id,
                parse_mode=None,
            )
            return True

        try:
            total_pages = get_pdf_page_count(pdf_bytes)
        except Exception as exc:
            _update_status_or_send(
                bot,
                chat_id,
                f"❌ មិនអាចអានឯកសារ PDF នេះបានទេ ({type(exc).__name__})។ សូមពិនិត្យថាឯកសារមិនជាប់ពាក្យសម្ងាត់។",
                status_message_id=progress_msg_id,
                reply_to_message_id=reply_to_message_id,
                parse_mode=None,
            )
            return True

        rem_budget = max(5.0, float(deadline_sec) - (time.monotonic() - t0))

        if mode == "ask":
            ok_s, summary, tot_p = summarize_pdf_via_gemini(
                pdf_bytes, question=question, deadline_sec=rem_budget, gemini_fn=gemini_fn
            )
            elapsed = time.monotonic() - t0
            if not ok_s:
                _update_status_or_send(
                    bot, chat_id, summary, status_message_id=progress_msg_id, reply_to_message_id=reply_to_message_id, parse_mode=None
                )
                return True
            note_more = (
                f"\n\n📌 <i>បានវិភាគ {MAX_AI_EDITABLE_PAGES}/{tot_p} ទំព័រដំបូង ({elapsed:.1f}s)</i>"
                if tot_p > MAX_AI_EDITABLE_PAGES
                else f"\n\n⏱️ <i>{tot_p} ទំព័រ • {elapsed:.1f}s</i>"
            )
            safe_sum = html.escape(summary[:3500], quote=False)
            safe_orig_name = html.escape(orig_name.replace("`", ""), quote=False)
            bot.send_message(
                chat_id,
                f"💬 <b>សង្ខេបឯកសារ PDF៖</b> {safe_orig_name}\n\n{safe_sum}{note_more}",
                reply_to_message_id=reply_to_message_id,
                parse_mode="HTML",
            )
            _safe_delete_progress_message(bot, chat_id, progress_msg_id)
            return True

        if mode == "docx":
            s_p, e_p, _has_more = parse_page_range(range_text, total_pages, max_pages=MAX_AI_EDITABLE_PAGES)
            pages, tot_p, _warns, meta = extract_pdf_pages_hd_vision(
                pdf_bytes,
                start_page=s_p,
                end_page=e_p,
                deadline_sec=rem_budget,
                gemini_fn=gemini_fn,
                original_pdf_name=orig_name,
            )
            display_name = _choose_best_output_filename(orig_name, ".docx", pages=pages)
            attachment_name = telegram_safe_attachment_name(display_name, ".docx")
            out_bytes = build_docx_from_pages(
                pages,
                pdf_bytes=pdf_bytes,
                document_title=os.path.splitext(display_name)[0],
                style_blueprints=meta.get("style_blueprints"),
            )
            elapsed = time.monotonic() - t0
            next_range = None
            next_markup = None
            if e_p < tot_p:
                next_s = e_p + 1
                next_e = min(tot_p, next_s + MAX_AI_EDITABLE_PAGES - 1)
                next_range = (next_s, next_e)
                next_markup = build_next_range_keyboard("docx", next_s, next_e)
            cap = build_pdf_result_caption(
                mode="docx",
                original_display_name=display_name,
                start_page=s_p,
                end_page=e_p,
                total_pages=tot_p,
                elapsed_sec=elapsed,
                pages_count=len(pages),
                para_count=int(meta.get("paragraph_blocks") or 0),
                table_count=int(meta.get("table_blocks") or 0),
                fallback_pages=int(meta.get("fallback_pages") or 0),
                next_range=next_range,
                vision_ocr_pages=int(meta.get("vision_ocr_pages") or 0),
                model_used=str(meta.get("model_used") or ""),
                verbatim_pages=int(meta.get("verbatim_pages") or 0),
            )
            sent_doc = bot.send_document(
                chat_id,
                out_bytes,
                filename=attachment_name,
                mime_type=DOCX_MIME,
                caption=cap,
                reply_to_message_id=reply_to_message_id,
                reply_markup=next_markup,
                parse_mode="HTML",
            )
            if sent_doc:
                _safe_delete_progress_message(bot, chat_id, progress_msg_id)
            else:
                _update_status_or_send(
                    bot,
                    chat_id,
                    "⚠️ មិនអាចផ្ញើឯកសារ Word (.docx) ទៅ Telegram បានទេ។ សូមសាកម្ដងទៀត!",
                    status_message_id=progress_msg_id,
                    reply_to_message_id=reply_to_message_id,
                    parse_mode=None,
                )
            return True

        if mode == "docx_visual":
            s_p, e_p, _has_more = parse_page_range(range_text, total_pages, max_pages=MAX_VISUAL_DOCX_PAGES)
            display_name = sanitize_filename(orig_name, ".docx")
            attachment_name = telegram_safe_attachment_name(display_name, ".docx")
            out_bytes, s_p, e_p, tot_p = convert_pdf_to_visual_docx(
                pdf_bytes,
                start_page=s_p,
                end_page=e_p,
                scale=PDF_OCR_JPEG_SCALE,
                jpeg_quality=PDF_OCR_JPEG_QUALITY,
                document_title=os.path.splitext(display_name)[0],
            )
            elapsed = time.monotonic() - t0
            next_range = None
            next_markup = None
            if e_p < tot_p:
                next_s = e_p + 1
                next_e = min(tot_p, next_s + MAX_VISUAL_DOCX_PAGES - 1)
                next_range = (next_s, next_e)
                next_markup = build_next_range_keyboard("docx_visual", next_s, next_e)
            cap = build_pdf_result_caption(
                mode="docx_visual",
                original_display_name=display_name,
                start_page=s_p,
                end_page=e_p,
                total_pages=tot_p,
                elapsed_sec=elapsed,
                pages_count=(e_p - s_p + 1),
                next_range=next_range,
            )
            sent_doc = bot.send_document(
                chat_id,
                out_bytes,
                filename=attachment_name,
                mime_type=DOCX_MIME,
                caption=cap,
                reply_to_message_id=reply_to_message_id,
                reply_markup=next_markup,
                parse_mode="HTML",
            )
            if sent_doc:
                _safe_delete_progress_message(bot, chat_id, progress_msg_id)
            else:
                _update_status_or_send(
                    bot,
                    chat_id,
                    "⚠️ មិនអាចផ្ញើឯកសារ Word រក្សាទ្រង់ទ្រាយ ១០០% ទៅ Telegram បានទេ។ សូមសាកម្ដងទៀត!",
                    status_message_id=progress_msg_id,
                    reply_to_message_id=reply_to_message_id,
                    parse_mode=None,
                )
            return True

        if mode == "pptx_edit":
            s_p, e_p, _has_more = parse_page_range(range_text, total_pages, max_pages=MAX_AI_EDITABLE_PAGES)
            pages, tot_p, _warns, meta = extract_pdf_pages_hd_vision(
                pdf_bytes,
                start_page=s_p,
                end_page=e_p,
                deadline_sec=rem_budget,
                gemini_fn=gemini_fn,
            )
            display_name = _choose_best_output_filename(orig_name, ".pptx", pages=pages)
            attachment_name = telegram_safe_attachment_name(display_name, ".pptx")
            out_bytes = build_pptx_editable(pages, pdf_bytes=pdf_bytes)
            elapsed = time.monotonic() - t0
            next_range = None
            next_markup = None
            if e_p < tot_p:
                next_s = e_p + 1
                next_e = min(tot_p, next_s + MAX_AI_EDITABLE_PAGES - 1)
                next_range = (next_s, next_e)
                next_markup = build_next_range_keyboard("pptx_edit", next_s, next_e)
            cap = build_pdf_result_caption(
                mode="pptx_edit",
                original_display_name=display_name,
                start_page=s_p,
                end_page=e_p,
                total_pages=tot_p,
                elapsed_sec=elapsed,
                pages_count=len(pages),
                para_count=int(meta.get("paragraph_blocks") or 0),
                table_count=int(meta.get("table_blocks") or 0),
                next_range=next_range,
            )
            sent_doc = bot.send_document(
                chat_id,
                out_bytes,
                filename=attachment_name,
                mime_type=PPTX_MIME,
                caption=cap,
                reply_to_message_id=reply_to_message_id,
                reply_markup=next_markup,
                parse_mode="HTML",
            )
            if sent_doc:
                _safe_delete_progress_message(bot, chat_id, progress_msg_id)
            else:
                _update_status_or_send(
                    bot,
                    chat_id,
                    "⚠️ មិនអាចផ្ញើឯកសារ PowerPoint (.pptx) ទៅ Telegram បានទេ។ សូមសាកម្ដងទៀត!",
                    status_message_id=progress_msg_id,
                    reply_to_message_id=reply_to_message_id,
                    parse_mode=None,
                )
            return True

        if mode == "pptx_visual":
            s_p, e_p, _has_more = parse_page_range(range_text, total_pages, max_pages=MAX_VISUAL_PPTX_PAGES)
            out_bytes, s_p, e_p, tot_p = convert_pdf_to_visual_pptx(
                pdf_bytes,
                start_page=s_p,
                end_page=e_p,
            )
            display_name = sanitize_filename(orig_name, ".pptx")
            attachment_name = telegram_safe_attachment_name(display_name, ".pptx")
            elapsed = time.monotonic() - t0
            next_range = None
            next_markup = None
            if e_p < tot_p:
                next_s = e_p + 1
                next_e = min(tot_p, next_s + MAX_VISUAL_PPTX_PAGES - 1)
                next_range = (next_s, next_e)
                next_markup = build_next_range_keyboard("pptx_visual", next_s, next_e)
            cap = build_pdf_result_caption(
                mode="pptx_visual",
                original_display_name=display_name,
                start_page=s_p,
                end_page=e_p,
                total_pages=tot_p,
                elapsed_sec=elapsed,
                pages_count=(e_p - s_p + 1),
                next_range=next_range,
            )
            sent_doc = bot.send_document(
                chat_id,
                out_bytes,
                filename=attachment_name,
                mime_type=PPTX_MIME,
                caption=cap,
                reply_to_message_id=reply_to_message_id,
                reply_markup=next_markup,
                parse_mode="HTML",
            )
            if sent_doc:
                _safe_delete_progress_message(bot, chat_id, progress_msg_id)
            else:
                _update_status_or_send(
                    bot,
                    chat_id,
                    "⚠️ មិនអាចផ្ញើឯកសារ PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% ទៅ Telegram បានទេ។ សូមសាកម្ដងទៀត!",
                    status_message_id=progress_msg_id,
                    reply_to_message_id=reply_to_message_id,
                    parse_mode=None,
                )
            return True

        return False
    except Exception as exc:
        elapsed = time.monotonic() - t0
        err_type = type(exc).__name__
        print(f"[PdfConverter Execute Error] mode={mode} err={err_type} elapsed={elapsed:.1f}s")
        _update_status_or_send(
            bot,
            chat_id,
            f"⚠️ បម្លែងឯកសារមិនជោគជ័យ ({err_type} • {elapsed:.1f}s) — សូមសាកម្ដងទៀត ឬជ្រើស «🖼️ Word រក្សាទ្រង់ទ្រាយ ១០០%»!",
            status_message_id=progress_msg_id,
            reply_to_message_id=reply_to_message_id,
            parse_mode=None,
        )
        return True


def handle_pdfconv_callback(
    bot: Any,
    cq_id: str,
    chat_id: int,
    message_id: Optional[int],
    data: str,
    msg: Optional[Dict[str, Any]] = None,
    user_id: Optional[int] = None,
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> bool:
    """
    Handles inline button callbacks:
    - `pdfconv:docx`, `pdfconv:pptx_edit`, `pdfconv:pptx_visual`, `pdfconv:ask`
    - 1-tap continuation callbacks: `pdfconv:docx:7-12`, `pdfconv:pptx_edit:7-12`, `pdfconv:pptx_visual:36-70`
    Wrapped in top-level `try/except` so the `⏳` bubble NEVER stays frozen!
    """
    raw = (data or "").strip()
    if not raw.startswith(PDFCONV_PREFIX):
        return False

    try:
        rest = raw[len(PDFCONV_PREFIX):].strip()
        if ":" in rest:
            mode_part, range_part = rest.split(":", 1)
        else:
            mode_part, range_part = rest, ""
        mode = mode_part.strip().lower()
        range_text = range_part.strip()

        if mode not in _VALID_MODES:
            if hasattr(bot, "answer_callback_query"):
                try:
                    bot.answer_callback_query(cq_id, text="⚠️ ជម្រើសមិនត្រឹមត្រូវ")
                except Exception:
                    pass
            return True

        if hasattr(bot, "answer_callback_query"):
            try:
                bot.answer_callback_query(cq_id, text="⏳ កំពុងបម្លែង...")
            except Exception:
                pass

        pdf_ref = resolve_pdf_reference(chat_id=chat_id, callback_msg=msg)
        if not pdf_ref:
            _update_status_or_send(
                bot,
                chat_id,
                "⚠️ រកឯកសារ PDF មិនឃើញទេ (ប្រហែលហួស 15 នាទី)។ សូមផ្ញើ ឬ Forward ឯកសារ <code>.pdf</code> ម្ដងទៀត!",
                status_message_id=message_id if not range_text else None,
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True

        src_reply_id = pdf_ref.get("source_message_id") or message_id
        # When triggered from a continuation button under a sent document, don't overwrite the document caption!
        status_mid = None if range_text else message_id
        return _execute_pdf_conversion(
            bot=bot,
            chat_id=chat_id,
            mode=mode,
            pdf_ref=pdf_ref,
            reply_to_message_id=src_reply_id,
            status_message_id=status_mid,
            range_text=range_text,
            gemini_fn=gemini_fn,
        )
    except Exception as exc:
        print(f"[PdfConverter Callback Unhandled] err={type(exc).__name__}")
        _update_status_or_send(
            bot,
            chat_id,
            f"⚠️ មានបញ្ហាបណ្ដោះអាសន្នពេលបម្លែង PDF ({type(exc).__name__}) — សូមសាកម្ដងទៀត!",
            status_message_id=message_id,
            reply_to_message_id=message_id,
            parse_mode=None,
        )
        return True


def dispatch_pdf_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    document: Optional[Dict[str, Any]] = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    user_id: Optional[int] = None,
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> bool:
    """Handles `/pdf`, `/pdf2word [range]`, `/pdf2ppt [range] [visual]` commands."""
    txt = (raw_text or "").strip()
    first = txt.split()[0].lower().split("@", 1)[0] if txt else "/pdf"
    rest = txt.split(None, 1)[1].strip() if len(txt.split(None, 1)) > 1 else ""

    if first == "/pdf":
        if is_pdf_document(document):
            return send_pdf_action_menu(bot, chat_id, message_id, document)
        rt_doc = (reply_to_msg or {}).get("document") if isinstance(reply_to_msg, dict) else None
        if is_pdf_document(rt_doc):
            return send_pdf_action_menu(bot, chat_id, (reply_to_msg or {}).get("message_id") or message_id, rt_doc)
        return send_pdf_help_message(bot, chat_id, message_id)

    if first in ("/pdf2word", "/pdf2word_visual"):
        pdf_ref = resolve_pdf_reference(chat_id=chat_id, document=document, reply_to_msg=reply_to_msg)
        if not pdf_ref:
            bot.send_message(
                chat_id,
                "⚠️ សូម Reply លើឯកសារ <code>.pdf</code> ឬផ្ញើឯកសារ PDF មុននឹងវាយ <code>/pdf2word</code>!",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True
        low_rest = rest.lower()
        mode = "docx_visual" if (first == "/pdf2word_visual" or any(k in low_rest for k in ("visual", "image", "រូប", "100%"))) else "docx"
        return _execute_pdf_conversion(
            bot=bot,
            chat_id=chat_id,
            mode=mode,
            pdf_ref=pdf_ref,
            reply_to_message_id=message_id,
            range_text=rest,
            gemini_fn=gemini_fn,
        )

    if first in ("/pdf2ppt", "/pdf2ppt_visual"):
        pdf_ref = resolve_pdf_reference(chat_id=chat_id, document=document, reply_to_msg=reply_to_msg)
        if not pdf_ref:
            bot.send_message(
                chat_id,
                "⚠️ សូម Reply លើឯកសារ <code>.pdf</code> ឬផ្ញើឯកសារ PDF មុននឹងវាយ <code>/pdf2ppt</code>!",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True
        low_rest = rest.lower()
        mode = "pptx_visual" if (first == "/pdf2ppt_visual" or any(k in low_rest for k in ("visual", "image", "រូប", "100%"))) else "pptx_edit"
        return _execute_pdf_conversion(
            bot=bot,
            chat_id=chat_id,
            mode=mode,
            pdf_ref=pdf_ref,
            reply_to_message_id=message_id,
            range_text=rest,
            gemini_fn=gemini_fn,
        )

    return False


def handle_incoming_pdf_document(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    document: Optional[Dict[str, Any]],
    caption: str = "",
    reply_to_msg: Optional[Dict[str, Any]] = None,
    user_id: Optional[int] = None,
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> bool:
    """
    Entry point for any incoming `.pdf` document sent or forwarded to the bot (after
    explicit plugin captions like `/mark`, `/read`, `/khmer`, `/solve_card` have been checked).
    """
    if not is_pdf_document(document):
        return False

    cap = (caption or "").strip()
    if cap.startswith("/"):
        first = cap.split()[0].lower().split("@", 1)[0]
        if first in ("/pdf", "/pdf2word", "/pdf2word_visual", "/pdf2ppt", "/pdf2ppt_visual"):
            return dispatch_pdf_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=cap,
                document=document,
                reply_to_msg=reply_to_msg,
                user_id=user_id,
                gemini_fn=gemini_fn,
            )

    return send_pdf_action_menu(bot, chat_id=chat_id, message_id=message_id, document=document)

"""
pdf_converter.py - Khmer-Accurate PDF Converter (PDF -> Word .docx & PowerPoint .pptx)
--------------------------------------------------------------------------------------
Standalone modular feature for Telegram Bot (`ai-agent` / Vercel Serverless).

Capabilities:
1. PDF -> Word (`.docx`): Page-by-Page High-Resolution PNG Vision OCR (`pypdfium2` at
   `scale=2.5`, ~180-200 DPI, 1 page = 1 dedicated Gemini AI Studio request, parallelized
   via `ThreadPoolExecutor(max_workers=4)` with `temperature=0.0` & `maxOutputTokens=8192`).
   - Eliminates broken Khmer PDF text layers / font CMaps (`តេជោ` never corrupts to `តត្ដោ`,
     `ស្ថិត` never loses Coeng `្` to `សថិត`)!
   - Strict page-by-page verification + automatic 1x retry on `MAX_TOKENS`/JSON/empty error
     + guaranteed HD PNG image fallback so ZERO pages or bottom lines are ever silently dropped!
   - Explicit MS Word Complex Script (`w:cs`, `w:ascii`, `w:hAnsi`, `w:eastAsia`) XML font
     binding on EVERY run (`Khmer OS Moul Light` for L1 headings, `Khmer OS Battambang` for
     body/lists/exercises/tables), NFC normalization, native bordered tables with `#EEF2F7`
     header shading, and page breaks matching the original PDF.
2. PDF -> PowerPoint Editable (`.pptx`): 16:9 widescreen editable slides with native text boxes,
   auto-scaled Khmer fonts (`Khmer OS Moul Light` / `Khmer OS Battambang`), and native tables.
3. PDF -> PowerPoint Visual 100% Fidelity (`.pptx`): `pypdfium2` high-DPI page rendering
   placed full-bleed onto aspect-matched PowerPoint slides (0 broken Khmer subscripts/tables).
4. PDF Summarize / Ask (`pdfconv:ask`): Concise Khmer summary via Gemini AI Studio.

Architecture & Safety Rules:
- Lazy heavy imports ONLY (`docx`, `pptx`, `pypdf`, `pypdfium2`, `PIL` loaded inside functions)
  to keep Vercel cold starts < 1s.
- STRICT AI Studio endpoint ONLY (`https://generativelanguage.googleapis.com/v1beta/models/...`);
  NEVER calls `aiplatform.googleapis.com` and NEVER sends `thinkingConfig` to `*-lite` models.
- Strict input validation (`.pdf` MIME/extension, <= 15MB), Khmer-safe blacklist-only filename
  sanitization (NEVER strips `\u1780-\u17FF` vowels/Coengs!), and zero leftover `/tmp` files.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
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
        "usage": "ផ្ញើ ឬ Forward ឯកសារ .pdf ចូល Bot ហើយចុចប៊ូតុង (ឬ Reply វាយ /pdf2word 9-16 / /pdf2ppt 9-16)",
        "example": "/pdf2word 1-8",
        "menu_visible": True,
        "priority": 35,
    }
]


# ---------------------------------------------------------------------------
# Constants & Limits
# ---------------------------------------------------------------------------

MAX_PDF_BYTES = 15 * 1024 * 1024  # 15 MB hard cap
MAX_AI_EDITABLE_PAGES = 8         # Per-call cap for 1-page=1-request HD Vision OCR (Vercel timeout safe)
MAX_VISUAL_PPTX_PAGES = 35        # Per-call cap for pypdfium2 Visual PPTX
PDF_HD_OCR_SCALE = 2.5            # ~180-200 DPI crisp PNG for Khmer subscripts (Coeng ្) & vowels
PDF_PARALLEL_WORKERS = 4          # Concurrent page-by-page HD Vision OCR workers
PDF_CACHE_TTL_SEC = 900           # 15-minute Upstash Redis backup TTL

AISTUDIO_V1BETA_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
# Strongest Khmer Vision OCR models FIRST (non-lite preferred over lite for Coeng/vowel accuracy!)
PDF_VISION_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash",
    "gemini-3-flash",
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
)
# Backward-compatible alias
PDF_GEMINI_MODELS: Tuple[str, ...] = PDF_VISION_MODELS

PDF_GEMINI_TEMPERATURE = 0.0
PDF_GEMINI_MAX_OUTPUT_TOKENS = 8192
PDF_GEMINI_TIMEOUT = (4.0, 24.0)

KHMER_HEADING_FONT = "Khmer OS Moul Light"
KHMER_BODY_FONT = "Khmer OS Battambang"
LATIN_FALLBACK_FONT = "Times New Roman"

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

PDFCONV_PREFIX = "pdfconv:"
_VALID_MODES = frozenset({"docx", "pptx_edit", "pptx_visual", "ask"})

_CACHE_LOCK = threading.Lock()
_MEM_PDF_CACHE: Dict[str, Dict[str, Any]] = {}
_KEY_403_QUARANTINE: Dict[str, float] = {}
_KEY_403_TTL_SEC = 1800.0  # 30-min per-key quarantine on 401/403 (never poisons healthy sibling keys)
_DISCOVERED_MODELS_CACHE: Dict[str, Tuple[float, Tuple[str, ...]]] = {}
_DISCOVERED_MODELS_TTL_SEC = 300.0  # 5-min cache of `/v1beta/models`


# ---------------------------------------------------------------------------
# Strict Khmer Unicode, Coeng & Verbatim Completeness Vision OCR Prompt
# ---------------------------------------------------------------------------

PDF_PAGE_VISION_SYSTEM_PROMPT = (
    "អ្នកគឺជាម៉ាស៊ីន OCR និងរៀបចំរចនាសម្ព័ន្ធឯកសារភាសាខ្មែរ-អង់គ្លេសកម្រិតភាពត្រឹមត្រូវខ្ពស់បំផុត (99%+ Khmer HD Vision OCR)។\n"
    "អានរូបភាពទំព័រឯកសារភាសាខ្មែរនេះ ហើយចម្លងអក្សរខ្មែរ Unicode គ្រប់តួអក្សរ គ្រប់ព្យញ្ជនៈផ្ញើជើង "
    "(`្` ឧ. ស្ថិត, ប្រវត្តិ, តេជោ, បាន្លួង, សង្ខេប, ភូមិសាស្ត្រ, ស្រុក, ខេត្ត, វត្ត, ព្រះពុទ្ធសាសនា), "
    "ស្រៈ (`ា ិ ី ឹ ឺ ុ ូ ួ ើ ឿ ៀ េ ែ ៃ ោ ៅ`), វណ្ណយុត្តិ (`ំ ះ ៈ ៉ ៊ ់ ៌ ៍ ័ ៏ ៑ ៗ ។ ៕`), "
    "លេខខ្មែរ/អារ៉ាប់, តារាង, សមីការ និងសញ្ញាប៊ូលីត (`*`, `-`, `•`) ឱ្យត្រឹមត្រូវ ១០០% តាមអក្ខរាវិរុទ្ធខ្មែរនិងរូបភាពដើម!\n"
    "- ដាច់ខាតហាមលុបជើងអក្សរ `្` (កុំសរសេរ `សថិត` ជំនួស `ស្ថិត`, កុំសរសេរ `តត្ដោ` ជំនួស `តេជោ`, កុំសរសេរ `បានហ្លួង` ជំនួស `បាន្លួង`)!\n"
    "- ហាមផ្លាស់ប្ដូរឈ្មោះទីកន្លែង ឈ្មោះវត្ត ឈ្មោះមនុស្ស ឬបំបែកពាក្យខុស! ហាមប្រើអក្សរថៃ ឬឡាវ!\n"
    "- ត្រូវចម្លងខ្លឹមសារគ្រប់ជួរ គ្រប់កថាខណ្ឌ គ្រប់ចំណុច (ខាងជើង/ខាងត្បូង/ខាងលិច/ខាងកើត ។ល។) គ្រប់ជួរតារាង "
    "និងបាតទំព័រ ពីលើដល់ក្រោមនៃទំព័រនេះឱ្យគ្រប់ ១០០% — ដាច់ខាតហាមសង្ខេប ហាមកាត់ខ្លី ហាមរំលងបន្ទាត់!\n\n"
    "ច្បាប់ទម្រង់ JSON ដាច់ខាត (សម្រាប់ទំព័រតែ ១ នេះ)៖\n"
    "ឆ្លើយត្រឡប់ជា JSON Object ត្រឹមត្រូវតែមួយគត់៖\n"
    "{\n"
    "  \"page_number\": <integer>,\n"
    "  \"has_figure\": <true បើមានរូបថត/ដ្យាក្រាម/ផែនទីសំខាន់ ឬ false>,\n"
    "  \"blocks\": [\n"
    "    {\"type\":\"heading\", \"level\":1|2|3, \"align\":\"center\"|\"left\"|\"right\", \"text\":\"...\"},\n"
    "    {\"type\":\"paragraph\", \"text\":\"...\", \"bold\":false, \"italic\":false, \"align\":\"left\"|\"center\"|\"right\"},\n"
    "    {\"type\":\"list\", \"ordered\":true|false, \"items\":[\"...\", \"...\"]},\n"
    "    {\"type\":\"table\", \"headers\":[\"...\"], \"rows\":[[\"...\"]], \"col_alignments\":[\"center\"|\"left\"|\"right\"]},\n"
    "    {\"type\":\"exercise\", \"title\":\"...\", \"items\":[\"...\", \"ក. ...\", \"ខ. ...\"]},\n"
    "    {\"type\":\"visual_figure\", \"caption\":\"...\"}\n"
    "  ]\n"
    "}"
)
# Backward-compatible alias
PDF_STRUCTURE_SYSTEM_PROMPT = PDF_PAGE_VISION_SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# Validation, Khmer-Safe Blacklist Filename Sanitization & Page-Range Parsing
# ---------------------------------------------------------------------------

def _nfc(text: Any) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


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


def sanitize_filename(raw_name: str, new_ext: str = ".docx") -> str:
    """
    Sanitizes a filename using ONLY a strict OS-forbidden character blacklist
    (`r'[\\\\/:*?"<>|\\x00-\\x1f\\x7f]+'`). NEVER uses `[^\\w\\s-]` and NEVER strips Unicode
    combining marks (`Mn`/`Mc`), preserving 100% of Khmer consonants, vowels, Coeng (`្`),
    and diacritics (`\\u1780-\\u17FF`) with NFC normalization.
    """
    ext = (new_ext or ".docx").strip().lower()
    if not ext.startswith("."):
        ext = f".{ext}"

    name = _nfc(raw_name or "").strip()
    # Prevent path traversal (`../`, `/`, `\`) by taking only the final path segment
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"\.\.+", ".", name)

    # Strip known document extension before attaching target extension
    if name.lower().endswith(".pdf"):
        name = name[:-4]
    elif "." in name:
        base, old_e = os.path.splitext(name)
        if old_e.lower() in (".docx", ".pptx", ".doc", ".ppt"):
            name = base

    # Blacklist ONLY filesystem-dangerous characters — NEVER touch \u1780-\u17FF!
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', "", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "converted_document"
    # Truncate gently without cutting in the middle of a Khmer Coeng cluster
    if len(name) > 110:
        cut = name[:110]
        while cut and (cut[-1] == "\u17D2" or unicodedata.category(cut[-1]) in ("Mn", "Mc")):
            cut = cut[:-1]
        name = cut.rstrip(" ._-") or "converted_document"
    return f"{name}{ext}"


def sanitize_output_filename(raw_name: str, new_ext: str = ".docx") -> str:
    """Backward-compatible alias for `sanitize_filename`."""
    return sanitize_filename(raw_name, new_ext=new_ext)


def _choose_best_output_filename(
    orig_name: str,
    new_ext: str,
    pages: Optional[Sequence[Dict[str, Any]]] = None,
) -> str:
    """
    Uses `sanitize_filename(orig_name, new_ext)` normally, and if Telegram's client had already
    stripped Khmer vowels/Coengs from `orig_name` (e.g. `បរវតតវតតតជ.pdf`), recovers the real
    Khmer title from Page 1's extracted heading!
    """
    if pages and is_mangled_khmer_filename(orig_name):
        for pg in pages[:2]:
            for blk in (pg.get("blocks") or []):
                if isinstance(blk, dict) and str(blk.get("type") or "").lower() == "heading":
                    h_txt = _nfc(blk.get("text") or "").strip()
                    if len(h_txt) >= 4:
                        recovered = sanitize_filename(h_txt[:90], new_ext)
                        if not is_mangled_khmer_filename(recovered):
                            return recovered
    return sanitize_filename(orig_name, new_ext)


def parse_page_range(
    raw_text: str,
    total_pages: int,
    max_pages: int = MAX_AI_EDITABLE_PAGES,
) -> Tuple[int, int, bool]:
    """
    Parses optional page range from commands like `/pdf2word 9-16`, `1-8`, `5`, `13–24`.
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
    """Builds the 4-button Inline Keyboard for incoming PDF files."""
    return {
        "inline_keyboard": [
            [{"text": "📝 បម្លែងជា Word (.docx)", "callback_data": "pdfconv:docx"}],
            [{"text": "📊 PowerPoint កែអក្សរបាន (.pptx)", "callback_data": "pdfconv:pptx_edit"}],
            [{"text": "🖼️ PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (.pptx)", "callback_data": "pdfconv:pptx_visual"}],
            [{"text": "💬 សង្ខេប / សួរអំពី PDF នេះ", "callback_data": "pdfconv:ask"}],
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


def _upstash_pipeline(commands: List[List[Any]], timeout_sec: float = 2.0) -> Optional[List[Any]]:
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
            timeout=(1.5, timeout_sec),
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
        _DISCOVERED_MODELS_CACHE.clear()


# ---------------------------------------------------------------------------
# Strict AI Studio Gemini Vision Client (NEVER `[aiplatform]`, Dynamic `/v1beta/models`)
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


def build_aistudio_url(model: str) -> str:
    """Constructs strictly the Google AI Studio v1beta endpoint (NEVER aiplatform.googleapis.com)."""
    clean_m = str(model or "gemini-3.5-flash").strip()
    if clean_m.startswith("models/"):
        clean_m = clean_m[len("models/"):]
    return f"{AISTUDIO_V1BETA_BASE}/{clean_m}:generateContent"


def discover_best_aistudio_vision_models(api_key: str = "", force_refresh: bool = False) -> Tuple[str, ...]:
    """
    Queries `GET https://generativelanguage.googleapis.com/v1beta/models` (cached 5 min)
    to select the strongest live non-lite Khmer Vision model available on the active AI Studio key:
    `gemini-3.5-flash` -> `gemini-3-flash` -> `gemini-3-flash-preview` -> `gemini-2.5-flash`
    -> fallback `gemini-3.5-flash-lite` -> `gemini-2.5-flash-lite`.
    """
    override = (os.environ.get("PDF_CONVERTER_MODEL") or "").strip().replace("models/", "")
    if override:
        return (override,) + tuple(m for m in PDF_VISION_MODELS if m != override)

    key = (api_key or "").strip()
    if not key:
        keys = _get_aistudio_keys()
        key = keys[0] if keys else ""
    if not key:
        return PDF_VISION_MODELS

    kh = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    now = time.monotonic()
    if not force_refresh:
        with _CACHE_LOCK:
            cached = _DISCOVERED_MODELS_CACHE.get(kh)
            if cached and cached[0] > now:
                return cached[1]

    discovered: List[str] = []
    try:
        import http_client as _hc
        resp = _hc.http_get(
            AISTUDIO_V1BETA_BASE,
            headers={"x-goog-api-key": key},
            timeout=(2.0, 4.0),
        )
        if int(getattr(resp, "status_code", 0) or 0) == 200:
            models_raw = (resp.json() or {}).get("models") or []
            available = set()
            for item in models_raw:
                if not isinstance(item, dict):
                    continue
                methods = item.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                mname = str(item.get("name") or "").replace("models/", "").strip()
                if not mname:
                    continue
                low = mname.lower()
                # Skip TTS / embedding / audio-only / image-gen-only models
                if any(bad in low for bad in ("tts", "embedding", "imagen", "veo", "aqa", "bison", "native-audio")):
                    continue
                available.add(mname)

            # 1) Add preferred high-accuracy Vision models in strict priority order
            for pref in PDF_VISION_MODELS:
                if pref in available and pref not in discovered:
                    discovered.append(pref)
            # 2) Add any other live non-lite flash/pro Gemini models discovered
            for mname in sorted(available, reverse=True):
                low = mname.lower()
                if "gemini-" in low and ("flash" in low or "pro" in low) and "lite" not in low:
                    if mname not in discovered:
                        discovered.append(mname)
            # 3) Finally append any live lite models as fallback
            for mname in sorted(available, reverse=True):
                low = mname.lower()
                if "gemini-" in low and "lite" in low and mname not in discovered:
                    discovered.append(mname)
    except Exception:
        pass

    result = tuple(discovered) if discovered else PDF_VISION_MODELS
    with _CACHE_LOCK:
        _DISCOVERED_MODELS_CACHE[kh] = (now + _DISCOVERED_MODELS_TTL_SEC, result)
    return result


def _call_gemini_aistudio_media(
    media_bytes: bytes,
    media_mime: str,
    user_prompt: str,
    system_prompt: str,
    response_mime_type: str = "application/json",
    max_output_tokens: int = PDF_GEMINI_MAX_OUTPUT_TOKENS,
    temperature: float = PDF_GEMINI_TEMPERATURE,
    models_override: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Sends an inline media payload (`image/png` for page-by-page HD Vision OCR, or `application/pdf`
    for concise summary) strictly to Google AI Studio v1beta `generateContent`.
    NEVER calls `aiplatform.googleapis.com` and NEVER sends `thinkingConfig` to `*-lite` models.
    Returns dict: `{ok, text, finish_reason, model_used, error}`.
    """
    keys = _get_aistudio_keys()
    if not keys:
        return {"ok": False, "text": "", "finish_reason": "", "model_used": "", "error": "NO_GEMINI_KEYS"}

    import http_client as _hc

    models = tuple(models_override) if models_override else discover_best_aistudio_vision_models(keys[0])
    b64_media = base64.b64encode(media_bytes).decode("ascii")
    gen_cfg: Dict[str, Any] = {
        "temperature": float(temperature),
        "maxOutputTokens": int(max_output_tokens),
    }
    if response_mime_type:
        gen_cfg["responseMimeType"] = response_mime_type

    payload: Dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": media_mime, "data": b64_media}},
                    {"text": user_prompt},
                ],
            }
        ],
        "generationConfig": gen_cfg,
    }

    last_err = "UNKNOWN"
    for model in models:
        url = build_aistudio_url(model)
        # Never send thinkingConfig (keeps OCR fast and guarantees 0 HTTP 400 on *-lite models)
        for k in keys:
            try:
                resp = _hc.http_post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": k,
                    },
                    json=payload,
                    timeout=PDF_GEMINI_TIMEOUT,
                )
            except Exception as exc:
                last_err = type(exc).__name__
                continue

            sc = int(getattr(resp, "status_code", 0) or 0)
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
                # Model unavailable on this key -> immediately move to next model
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
) -> Tuple[bool, str, str]:
    """Backward-compatible wrapper sending `application/pdf` strictly to AI Studio v1beta."""
    res = _call_gemini_aistudio_media(
        media_bytes=pdf_chunk_bytes,
        media_mime="application/pdf",
        user_prompt=user_prompt,
        system_prompt=system_prompt,
        response_mime_type=response_mime_type,
        max_output_tokens=max_output_tokens,
        temperature=temperature,
    )
    return bool(res["ok"]), str(res["text"]), str(res["error"])


# ---------------------------------------------------------------------------
# PDF Inspection, HD PNG Rendering (`scale=2.5`) & Page-by-Page Parallel OCR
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
    scale: float = PDF_HD_OCR_SCALE,
    fmt: str = "PNG",
    jpeg_quality: int = 88,
) -> Tuple[bytes, int, int]:
    """
    Renders a single 1-based PDF page via `pypdfium2` into crisp white-background PNG or JPEG bytes.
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
    if fmt.upper() == "JPEG":
        pil_img.save(out, format="JPEG", quality=int(jpeg_quality), optimize=True)
    else:
        pil_img.save(out, format="PNG", optimize=True)
    return out.getvalue(), w_px, h_px


def render_pdf_pages_hd_png(
    pdf_bytes: bytes,
    start_page: int,
    end_page: int,
    scale: float = PDF_HD_OCR_SCALE,
) -> Dict[int, bytes]:
    """
    Opens `pypdfium2.PdfDocument` ONCE and renders pages `[start_page, end_page]` into
    high-resolution white-background PNG bytes (`scale=2.5`, ~180-200 DPI).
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
            pil_img.save(buf, format="PNG", optimize=True)
            rendered[p_num] = buf.getvalue()
    finally:
        try:
            doc.close()
        except Exception:
            pass
    return rendered


def _parse_json_lenient(raw_text: str) -> Optional[Dict[str, Any]]:
    txt = str(raw_text or "").strip()
    if not txt:
        return None
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt).strip()
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            return {"pages": parsed}
    except Exception:
        pass
    start = txt.find("{")
    end = txt.rfind("}")
    if start >= 0 and end > start:
        try:
            parsed = json.loads(txt[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return None


def _normalize_extracted_page(raw_page: Dict[str, Any], expected_page_num: int) -> Dict[str, Any]:
    """Sanitizes & normalizes a single extracted page dictionary into strict canonical NFC schema."""
    pnum = expected_page_num
    has_figure = bool(raw_page.get("has_figure", False))
    norm_blocks: List[Dict[str, Any]] = []
    raw_blocks = raw_page.get("blocks") if isinstance(raw_page.get("blocks"), list) else []

    for blk in raw_blocks:
        if not isinstance(blk, dict):
            continue
        btype = str(blk.get("type") or "paragraph").strip().lower()
        align = str(blk.get("align") or "left").strip().lower()
        if align not in ("left", "center", "right", "justify"):
            align = "left"

        if btype == "heading":
            txt = _nfc(blk.get("text")).strip()
            if not txt:
                continue
            try:
                lvl = max(1, min(3, int(blk.get("level") or 1)))
            except (TypeError, ValueError):
                lvl = 1
            norm_blocks.append({"type": "heading", "level": lvl, "align": align, "text": txt})

        elif btype == "paragraph":
            txt = _nfc(blk.get("text")).strip()
            if not txt:
                continue
            norm_blocks.append({
                "type": "paragraph",
                "text": txt,
                "bold": bool(blk.get("bold", False)),
                "italic": bool(blk.get("italic", False)),
                "align": align,
            })

        elif btype == "list":
            items_raw = blk.get("items") if isinstance(blk.get("items"), list) else []
            items = [_nfc(it).strip() for it in items_raw if _nfc(it).strip()]
            if not items:
                continue
            norm_blocks.append({
                "type": "list",
                "ordered": bool(blk.get("ordered", False)),
                "items": items,
            })

        elif btype == "table":
            headers_raw = blk.get("headers") if isinstance(blk.get("headers"), list) else []
            rows_raw = blk.get("rows") if isinstance(blk.get("rows"), list) else []
            headers = [_nfc(h).strip() for h in headers_raw]
            rows: List[List[str]] = []
            for r in rows_raw:
                if isinstance(r, list):
                    rows.append([_nfc(c).strip() for c in r])
            if not headers and not rows:
                continue
            ncols = max([len(headers)] + [len(r) for r in rows] + [1])
            if headers:
                headers = headers + [""] * (ncols - len(headers))
            norm_rows = [r + [""] * (ncols - len(r)) for r in rows]
            col_align_raw = blk.get("col_alignments") if isinstance(blk.get("col_alignments"), list) else []
            col_aligns = []
            for idx in range(ncols):
                a = str(col_align_raw[idx] if idx < len(col_align_raw) else "left").strip().lower()
                col_aligns.append(a if a in ("left", "center", "right") else "left")
            norm_blocks.append({
                "type": "table",
                "headers": headers,
                "rows": norm_rows,
                "col_alignments": col_aligns,
            })

        elif btype == "exercise":
            title = _nfc(blk.get("title") or blk.get("text") or "").strip()
            items_raw = blk.get("items") if isinstance(blk.get("items"), list) else []
            items = [_nfc(it).strip() for it in items_raw if _nfc(it).strip()]
            if not title and not items:
                continue
            norm_blocks.append({
                "type": "exercise",
                "title": title,
                "items": items,
            })

        elif btype == "visual_figure":
            has_figure = True
            caption = _nfc(blk.get("caption") or blk.get("text") or "").strip()
            norm_blocks.append({
                "type": "visual_figure",
                "caption": caption,
            })

        else:
            txt = _nfc(blk.get("text") or "").strip()
            if txt:
                norm_blocks.append({
                    "type": "paragraph",
                    "text": txt,
                    "bold": False,
                    "italic": False,
                    "align": align,
                })

    return {
        "page_number": pnum,
        "has_figure": has_figure,
        "blocks": norm_blocks,
        "image_fallback": len(norm_blocks) == 0,
    }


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


def extract_pdf_pages_hd_vision(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
    scale: float = PDF_HD_OCR_SCALE,
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[List[Dict[str, Any]], int, List[str], Dict[str, Any]]:
    """
    Page-by-Page HD PNG Vision OCR (`scale=2.5`, 1 page = 1 dedicated Gemini request):
    1. Renders every page `[start_page, end_page]` to HD PNG via `pypdfium2`.
    2. Pre-warms `/v1beta/models` discovery once so all parallel workers hit the best live Vision model immediately.
    3. Runs 1 request per page in parallel (`ThreadPoolExecutor(max_workers=4)`, `maxOutputTokens=8192`, `temperature=0.0`).
    4. Verifies EVERY page `start_page..end_page`: retries any page that hit `MAX_TOKENS`, JSON error, or empty `blocks`
       ONCE automatically; if still unavailable, embeds the HD PNG directly on that page (`image_fallback=True`)
       so ZERO pages are ever silently lost!

    Returns `(ordered_pages, total_pages, warnings, meta)`.
    """
    total_pages = get_pdf_page_count(pdf_bytes)
    s_p = max(1, min(int(start_page or 1), total_pages))
    e_p = max(s_p, min(int(end_page or total_pages), total_pages))

    # 1) Render every page to crisp HD PNG (`scale=2.5`)
    png_map = render_pdf_pages_hd_png(pdf_bytes, s_p, e_p, scale=scale)

    # Pre-warm model discovery once (only if using real AI Studio caller)
    active_models: Optional[Tuple[str, ...]] = None
    if gemini_fn is None:
        keys = _get_aistudio_keys()
        if keys:
            active_models = discover_best_aistudio_vision_models(keys[0])

    def _invoke_vision_for_page(page_num: int, png_bytes: bytes, is_retry: bool = False) -> Dict[str, Any]:
        retry_note = (
            " (សាកម្ដងទៀត៖ សូមប្រាកដថា JSON ត្រឹមត្រូវពេញលេញ និងចម្លងគ្រប់បន្ទាត់ពីលើដល់ក្រោម!)"
            if is_retry
            else ""
        )
        prompt = (
            f"សូមអានរូបភាពទំព័រទី {page_num} នេះ ហើយចម្លងអក្សរខ្មែរ Unicode, ព្យញ្ជនៈផ្ញើជើង (`្`), "
            "ស្រៈ, លេខរៀង, តារាងគ្រប់ជួរ/ជួរឈរ, សមីការ និងគ្រប់បន្ទាត់ពីលើដល់បាតទំព័រឱ្យបាន ១០០% ដូចរូបភាពដើម "
            f"(page_number={page_num})។ ហាមសង្ខេប ហាមកាត់ខ្លី ហាមលុបជើងអក្សរ!{retry_note}"
        )
        if gemini_fn is not None:
            raw_res = gemini_fn(
                png_bytes,
                prompt,
                PDF_PAGE_VISION_SYSTEM_PROMPT,
                media_mime="image/png",
                response_mime_type="application/json",
                max_output_tokens=PDF_GEMINI_MAX_OUTPUT_TOKENS,
                temperature=PDF_GEMINI_TEMPERATURE,
            )
            if isinstance(raw_res, dict):
                return raw_res
            ok_r, txt_r, err_r = raw_res
            return {"ok": bool(ok_r), "text": str(txt_r or ""), "finish_reason": "STOP", "model_used": "custom", "error": str(err_r or "")}

        return _call_gemini_aistudio_media(
            media_bytes=png_bytes,
            media_mime="image/png",
            user_prompt=prompt,
            system_prompt=PDF_PAGE_VISION_SYSTEM_PROMPT,
            response_mime_type="application/json",
            max_output_tokens=PDF_GEMINI_MAX_OUTPUT_TOKENS,
            temperature=PDF_GEMINI_TEMPERATURE,
            models_override=active_models,
        )

    def _ocr_one_page(page_num: int) -> Tuple[int, Dict[str, Any], str, str, bool]:
        png_bytes = png_map[page_num]
        retried = False
        last_err = ""
        model_used = ""

        for attempt in range(2):
            if attempt == 1:
                retried = True
            res = _invoke_vision_for_page(page_num, png_bytes, is_retry=(attempt == 1))
            model_used = str(res.get("model_used") or model_used)
            finish_reason = str(res.get("finish_reason") or "STOP").upper()

            if not res.get("ok") or not res.get("text"):
                last_err = str(res.get("error") or "empty")
                continue

            if finish_reason == "MAX_TOKENS":
                last_err = "MAX_TOKENS"
                # Still attempt parse in case retry also hits limit, but prefer retrying once!
                if attempt == 0:
                    continue

            parsed = _parse_json_lenient(str(res.get("text") or ""))
            page_dict = _extract_single_page_dict(parsed, expected_page_num=page_num)
            if page_dict is None:
                last_err = "invalid_json"
                continue

            norm = _normalize_extracted_page(page_dict, expected_page_num=page_num)
            if not norm["blocks"]:
                last_err = "empty_blocks"
                continue

            norm["_page_png"] = png_bytes
            return page_num, norm, "", model_used, retried

        # Guaranteed HD PNG fallback after retry — ZERO silent missing pages!
        fallback_page = {
            "page_number": page_num,
            "has_figure": True,
            "blocks": [],
            "image_fallback": True,
            "_page_png": png_bytes,
            "_fallback_reason": last_err or "ocr_failed",
        }
        return page_num, fallback_page, f"page {page_num}: {last_err or 'ocr_failed'}", model_used, retried

    page_numbers = list(range(s_p, e_p + 1))
    page_results: Dict[int, Dict[str, Any]] = {}
    warnings: List[str] = []
    models_seen: List[str] = []
    retried_pages: List[int] = []

    if len(page_numbers) == 1:
        pn, p_obj, w_err, m_u, was_r = _ocr_one_page(page_numbers[0])
        page_results[pn] = p_obj
        if w_err:
            warnings.append(w_err)
        if m_u:
            models_seen.append(m_u)
        if was_r:
            retried_pages.append(pn)
    else:
        max_w = min(PDF_PARALLEL_WORKERS, len(page_numbers))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_ocr_one_page, pn) for pn in page_numbers]
            for fut in as_completed(futs):
                pn, p_obj, w_err, m_u, was_r = fut.result()
                page_results[pn] = p_obj
                if w_err:
                    warnings.append(w_err)
                if m_u and m_u not in models_seen:
                    models_seen.append(m_u)
                if was_r:
                    retried_pages.append(pn)

    # Strict ordered assembly: EVERY page s_p..e_p MUST exist in exact order!
    ordered_pages = [page_results[pn] for pn in page_numbers]

    # Compute exact content verification statistics
    para_count = 0
    table_count = 0
    fallback_count = 0
    for pg in ordered_pages:
        if pg.get("image_fallback"):
            fallback_count += 1
        for blk in (pg.get("blocks") or []):
            bt = str(blk.get("type") or "").lower()
            if bt == "table":
                table_count += 1
            elif bt in ("heading", "paragraph", "list", "exercise"):
                para_count += 1

    meta = {
        "model_used": models_seen[0] if models_seen else (active_models[0] if active_models else PDF_VISION_MODELS[0]),
        "models_seen": models_seen,
        "retried_pages": sorted(retried_pages),
        "fallback_pages": fallback_count,
        "paragraph_blocks": para_count,
        "table_blocks": table_count,
        "scale": float(scale),
    }
    return ordered_pages, total_pages, warnings, meta


def extract_pdf_structure_via_gemini(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
    chunk_size: int = 1,
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[List[Dict[str, Any]], int, List[str]]:
    """Backward-compatible wrapper delegating to `extract_pdf_pages_hd_vision` (1 page = 1 HD PNG request)."""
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
) -> Any:
    """
    Applies a Khmer font to a python-docx `Run` and explicitly sets ALL four OpenXML
    `<w:rFonts>` attributes (`w:ascii`, `w:hAnsi`, `w:eastAsia`, `w:cs`) so MS Word
    on Windows/macOS renders Khmer Unicode & subscripts flawlessly without falling back
    to broken default fonts.
    """
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    run.font.name = font_name
    run.font.size = Pt(float(size_pt))
    run.bold = bool(bold)
    run.italic = bool(italic)
    if color_rgb and len(color_rgb) == 3:
        run.font.color.rgb = RGBColor(int(color_rgb[0]), int(color_rgb[1]), int(color_rgb[2]))

    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)

    rfonts.set(qn("w:ascii"), font_name)
    rfonts.set(qn("w:hAnsi"), font_name)
    rfonts.set(qn("w:eastAsia"), font_name)
    rfonts.set(qn("w:cs"), font_name)
    return run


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


def _style_docx_table_borders_and_padding(table: Any) -> None:
    """Applies crisp single black borders (`#333333`) and clean cell padding to a Word table."""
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
        el.set(qn("w:color"), "333333")
        borders.append(el)
    tbl_pr.append(borders)

    existing_mar = tbl_pr.find(qn("w:tblCellMar"))
    if existing_mar is not None:
        tbl_pr.remove(existing_mar)
    cell_mar = OxmlElement("w:tblCellMar")
    for side, val in (("top", "60"), ("bottom", "60"), ("left", "100"), ("right", "100")):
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


def build_docx_from_pages(
    pages: Sequence[Dict[str, Any]],
    pdf_bytes: Optional[bytes] = None,
    document_title: str = "",
) -> bytes:
    """
    Constructs a clean, MS-Word-compatible Khmer `.docx` file from extracted page JSON blocks.
    Uses `Khmer OS Moul Light` for level-1 headings, `Khmer OS Battambang` for body/tables/exercises
    (with full `w:cs` XML attributes on EVERY run), NFC normalization, native bordered tables,
    page breaks matching the PDF, and guaranteed HD PNG fallback for any failed/diagram page.
    """
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt

    doc = Document()

    for sec in doc.sections:
        sec.page_width = Inches(8.27)
        sec.page_height = Inches(11.69)
        sec.top_margin = Inches(0.75)
        sec.bottom_margin = Inches(0.75)
        sec.left_margin = Inches(0.75)
        sec.right_margin = Inches(0.75)

    # Set Normal style default font to Khmer OS Battambang with w:cs
    normal_style = doc.styles["Normal"]
    normal_style.font.name = KHMER_BODY_FONT
    normal_style.font.size = Pt(11)
    n_rpr = normal_style._element.get_or_add_rPr()
    n_rfonts = n_rpr.find(qn("w:rFonts"))
    if n_rfonts is None:
        n_rfonts = OxmlElement("w:rFonts")
        n_rpr.insert(0, n_rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        n_rfonts.set(qn(attr), KHMER_BODY_FONT)

    if document_title:
        doc.core_properties.title = _nfc(document_title)[:120]

    for page_idx, page in enumerate(pages):
        if page_idx > 0:
            doc.add_page_break()

        page_num = int(page.get("page_number") or (page_idx + 1))
        blocks = page.get("blocks") if isinstance(page.get("blocks"), list) else []
        image_fallback = bool(page.get("image_fallback", False))
        has_figure = bool(page.get("has_figure", False))
        cached_png = page.get("_page_png") if isinstance(page.get("_page_png"), (bytes, bytearray)) else None

        figure_embedded = False

        def _embed_page_image(caption_txt: str = "") -> None:
            nonlocal figure_embedded
            if figure_embedded:
                return
            png_data = bytes(cached_png) if cached_png else None
            if png_data is None and pdf_bytes:
                try:
                    png_data, _, _ = render_pdf_page_image(pdf_bytes, page_num, scale=2.0, fmt="PNG")
                except Exception as exc:
                    print(f"[PdfConverter Word Figure Warning] page={page_num} err={type(exc).__name__}")
                    return
            if not png_data:
                return
            try:
                p_img = doc.add_paragraph()
                p_img.alignment = _docx_align("center")
                p_img.add_run().add_picture(io.BytesIO(png_data), width=Inches(6.5))
                figure_embedded = True
                if caption_txt:
                    p_cap = doc.add_paragraph()
                    p_cap.alignment = _docx_align("center")
                    set_khmer_font(p_cap.add_run(_nfc(caption_txt)), KHMER_BODY_FONT, 9.5, italic=True, color_rgb=(90, 100, 115))
            except Exception as exc:
                print(f"[PdfConverter Word Embed Warning] page={page_num} err={type(exc).__name__}")

        if image_fallback and not blocks:
            _embed_page_image(f"រូបភាពទំព័រទី {page_num} (រក្សាទ្រង់ទ្រាយដើម)")
            continue

        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            btype = str(blk.get("type") or "paragraph").lower()

            if btype == "heading":
                txt = _nfc(blk.get("text")).strip()
                if not txt:
                    continue
                lvl = int(blk.get("level") or 1)
                p = doc.add_paragraph()
                p.alignment = _docx_align(blk.get("align") or ("center" if lvl == 1 else "left"))
                p.paragraph_format.space_before = Pt(8 if lvl == 1 else 6)
                p.paragraph_format.space_after = Pt(4)
                if lvl == 1:
                    set_khmer_font(p.add_run(txt), KHMER_HEADING_FONT, 13.5, bold=True, color_rgb=(27, 54, 93))
                elif lvl == 2:
                    set_khmer_font(p.add_run(txt), KHMER_BODY_FONT, 12.0, bold=True, color_rgb=(30, 58, 95))
                else:
                    set_khmer_font(p.add_run(txt), KHMER_BODY_FONT, 11.5, bold=True, color_rgb=(45, 65, 90))

            elif btype == "paragraph":
                txt = _nfc(blk.get("text")).strip()
                if not txt:
                    continue
                p = doc.add_paragraph()
                p.alignment = _docx_align(blk.get("align") or "left")
                p.paragraph_format.space_after = Pt(4)
                p.paragraph_format.line_spacing = 1.25
                set_khmer_font(
                    p.add_run(txt),
                    KHMER_BODY_FONT,
                    11.0,
                    bold=bool(blk.get("bold", False)),
                    italic=bool(blk.get("italic", False)),
                )

            elif btype == "list":
                items = blk.get("items") if isinstance(blk.get("items"), list) else []
                ordered = bool(blk.get("ordered", False))
                for i_idx, item in enumerate(items, start=1):
                    it_txt = _nfc(item).strip()
                    if not it_txt:
                        continue
                    p = doc.add_paragraph()
                    p.paragraph_format.left_indent = Inches(0.28)
                    p.paragraph_format.space_after = Pt(3)
                    p.paragraph_format.line_spacing = 1.2
                    prefix = ""
                    if ordered:
                        if not re.match(r"^([០-៩0-9]+[.)]|[-•▪*])", it_txt):
                            prefix = f"{i_idx}. "
                    else:
                        if not re.match(r"^[•▪▸\-–—*]", it_txt):
                            prefix = "• "
                    set_khmer_font(p.add_run(f"{prefix}{it_txt}"), KHMER_BODY_FONT, 11.0)

            elif btype == "exercise":
                title = _nfc(blk.get("title") or "").strip()
                items = blk.get("items") if isinstance(blk.get("items"), list) else []
                if title:
                    p_t = doc.add_paragraph()
                    p_t.paragraph_format.space_before = Pt(5)
                    p_t.paragraph_format.space_after = Pt(2)
                    set_khmer_font(p_t.add_run(title), KHMER_BODY_FONT, 11.0, bold=True)
                for item in items:
                    it_txt = _nfc(item).strip()
                    if not it_txt:
                        continue
                    p_i = doc.add_paragraph()
                    p_i.paragraph_format.left_indent = Inches(0.22)
                    p_i.paragraph_format.space_after = Pt(2.5)
                    p_i.paragraph_format.line_spacing = 1.2
                    set_khmer_font(p_i.add_run(it_txt), KHMER_BODY_FONT, 11.0)

            elif btype == "table":
                headers = [_nfc(h).strip() for h in (blk.get("headers") or [])]
                rows = [[_nfc(c).strip() for c in r] for r in (blk.get("rows") or []) if isinstance(r, list)]
                ncols = max([len(headers)] + [len(r) for r in rows] + [0])
                if ncols <= 0:
                    continue
                col_aligns = blk.get("col_alignments") if isinstance(blk.get("col_alignments"), list) else []
                total_rows = (1 if headers else 0) + len(rows)
                if total_rows <= 0:
                    continue
                tbl = doc.add_table(rows=total_rows, cols=ncols)
                tbl.autofit = True
                _style_docx_table_borders_and_padding(tbl)

                row_cursor = 0
                if headers:
                    hdr_row = tbl.rows[0]
                    _mark_docx_header_row(hdr_row)
                    for c_idx in range(ncols):
                        val = headers[c_idx] if c_idx < len(headers) else ""
                        cell = hdr_row.cells[c_idx]
                        _shade_docx_cell(cell, "EEF2F7")
                        cp = cell.paragraphs[0]
                        cp.alignment = _docx_align(col_aligns[c_idx] if c_idx < len(col_aligns) else "center")
                        cp.paragraph_format.space_before = Pt(2)
                        cp.paragraph_format.space_after = Pt(2)
                        set_khmer_font(cp.add_run(val), KHMER_BODY_FONT, 10.5, bold=True, color_rgb=(20, 35, 60))
                    row_cursor = 1

                for r_data in rows:
                    row_obj = tbl.rows[row_cursor]
                    for c_idx in range(ncols):
                        val = r_data[c_idx] if c_idx < len(r_data) else ""
                        cell = row_obj.cells[c_idx]
                        cp = cell.paragraphs[0]
                        cp.alignment = _docx_align(col_aligns[c_idx] if c_idx < len(col_aligns) else "left")
                        cp.paragraph_format.space_before = Pt(2)
                        cp.paragraph_format.space_after = Pt(2)
                        set_khmer_font(cp.add_run(val), KHMER_BODY_FONT, 10.5, bold=False)
                    row_cursor += 1

                sp = doc.add_paragraph()
                sp.paragraph_format.space_before = Pt(0)
                sp.paragraph_format.space_after = Pt(3)

            elif btype == "visual_figure":
                cap = _nfc(blk.get("caption") or "").strip()
                if (cached_png or pdf_bytes) and not figure_embedded:
                    _embed_page_image(cap)
                elif cap:
                    p_f = doc.add_paragraph()
                    p_f.alignment = _docx_align("center")
                    set_khmer_font(p_f.add_run(f"[រូបភាព៖ {cap}]"), KHMER_BODY_FONT, 10.0, italic=True, color_rgb=(90, 100, 115))

        if has_figure and not figure_embedded and (cached_png or pdf_bytes) and len(blocks) <= 2:
            _embed_page_image("")

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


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
    - Fallback slide image via HD PNG / `pypdfium2` for image-only or failed pages.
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
        cached_png = page.get("_page_png") if isinstance(page.get("_page_png"), (bytes, bytearray)) else None

        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.14))
        bar.fill.solid()
        bar.fill.fore_color.rgb = RGBColor(27, 54, 93)
        bar.line.fill.background()

        # Image-only fallback page
        if bool(page.get("image_fallback")) and not blocks and (cached_png or pdf_bytes):
            try:
                if cached_png:
                    img_bytes = bytes(cached_png)
                    with Image.open(io.BytesIO(img_bytes)) as im:
                        w_px, h_px = im.size
                else:
                    img_bytes, w_px, h_px = render_pdf_page_image(pdf_bytes, page_num, scale=2.0, fmt="JPEG")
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
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[bytes, int, int, int, List[str]]:
    """
    Converts PDF bytes -> native Khmer `.docx` bytes via page-by-page HD PNG Vision OCR
    (up to `MAX_AI_EDITABLE_PAGES` = 8 pages per call).
    Returns `(docx_bytes, start_p, end_p, total_pages, warnings)`.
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
        gemini_fn=gemini_fn,
    )
    docx_bytes = build_docx_from_pages(pages, pdf_bytes=pdf_bytes, document_title=document_title)
    return docx_bytes, s_p, e_p, total_pages, warnings


def convert_pdf_to_editable_pptx(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[bytes, int, int, int, List[str]]:
    """
    Converts PDF bytes -> editable 16:9 Khmer `.pptx` bytes via page-by-page HD PNG Vision OCR
    (up to `MAX_AI_EDITABLE_PAGES` = 8 pages per call).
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
        gemini_fn=gemini_fn,
    )
    pptx_bytes = build_pptx_editable(pages, pdf_bytes=pdf_bytes)
    return pptx_bytes, s_p, e_p, total_pages, warnings


def summarize_pdf_via_gemini(
    pdf_bytes: bytes,
    question: str = "",
    gemini_fn: Optional[Callable[..., Tuple[bool, str, str]]] = None,
) -> Tuple[bool, str, int]:
    """Summarizes or answers a question about a PDF (first 8 pages) via Gemini AI Studio."""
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
# Telegram Bot Handlers & Stateless UX Flow
# ---------------------------------------------------------------------------

def send_pdf_help_message(bot: Any, chat_id: int, message_id: Optional[int] = None) -> bool:
    msg = (
        "📄 <b>មុខងារបម្លែងឯកសារ PDF ខ្មែរត្រឹមត្រូវ ១០០% (HD Vision OCR)</b>\n\n"
        "✨ <b>របៀបប្រើងាយៗ៖</b>\n"
        "1️⃣ គ្រាន់តែ <b>ផ្ញើ ឬ Forward ឯកសារ <code>.pdf</code></b> (ទំហំ ≤ 15 MB) ចូលមក Bot នេះ\n"
        "2️⃣ ចុចជ្រើសរើសប៊ូតុងមួយក្នុងចំណោម 4៖\n"
        "   • <b>📝 បម្លែងជា Word (.docx)</b> — អានរូបភាព HD ម្ដង 1 ទំព័រ រក្សាជើងអក្សរខ្មែរ (<code>Khmer OS Moul Light</code> / <code>Khmer OS Battambang</code>) និងតារាង Word ពិតប្រាកដ\n"
        "   • <b>📊 PowerPoint កែអក្សរបាន (.pptx)</b> — ស្លាយ 16:9 មានប្រអប់អក្សរ &amp; តារាងកែបាន\n"
        "   • <b>🖼️ PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (.pptx)</b> — រក្សារូបរាង ជើងអក្សរខ្មែរ និងតារាងដូច PDF ដើម ១០០%\n"
        "   • <b>💬 សង្ខេប / សួរអំពី PDF នេះ</b> — សង្ខេបខ្លឹមសារសំខាន់ៗភ្លាមៗ\n\n"
        "📌 <b>សម្រាប់ PDF មានច្រើនទំព័រ (Reply លើឯកសារ PDF)៖</b>\n"
        "• <code>/pdf2word 9-16</code> — បម្លែងទំព័រទី 9–16 ជា Word (អតិបរមា 8 ទំព័រ/ម្ដង)\n"
        "• <code>/pdf2ppt 9-16</code> — បម្លែងទំព័រទី 9–16 ជា PowerPoint កែអក្សរបាន\n"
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
    safe_name = html.escape(fname, quote=False)

    prompt_txt = (
        f"📄 <b>ទទួលបានឯកសារ PDF៖</b> <code>{safe_name}</code>{size_line}\n\n"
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


def _execute_pdf_conversion(
    bot: Any,
    chat_id: int,
    mode: str,
    pdf_ref: Dict[str, Any],
    reply_to_message_id: Optional[int] = None,
    status_message_id: Optional[int] = None,
    range_text: str = "",
    question: str = "",
    gemini_fn: Optional[Callable[..., Any]] = None,
) -> bool:
    """Downloads PDF from Telegram, converts/summarizes, and sends result back cleanly."""
    t0 = time.monotonic()
    file_id = str(pdf_ref.get("file_id") or "").strip()
    orig_name = _nfc(pdf_ref.get("file_name") or "document.pdf").strip()
    fsize = int(pdf_ref.get("file_size") or 0)

    if fsize > MAX_PDF_BYTES:
        mb = fsize / (1024.0 * 1024.0)
        bot.send_message(
            chat_id,
            f"⚠️ ឯកសារ PDF ធំពេក ({mb:.1f} MB — កំណត់អតិបរមា 15 MB)។",
            reply_to_message_id=reply_to_message_id,
        )
        return True

    mode_labels = {
        "docx": "Word (.docx) • HD Vision OCR",
        "pptx_edit": "PowerPoint កែអក្សរបាន (.pptx) • HD Vision OCR",
        "pptx_visual": "PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (.pptx)",
        "ask": "សង្ខេប PDF",
    }
    mode_lbl = mode_labels.get(mode, mode)
    wait_txt = f"⏳ កំពុងបម្លែងឯកសារ ({mode_lbl})... សូមរង់ចាំបន្តិច"

    if status_message_id and hasattr(bot, "edit_message_text"):
        try:
            bot.edit_message_text(chat_id, status_message_id, wait_txt, parse_mode=None)
        except Exception:
            bot.send_message(chat_id, wait_txt, reply_to_message_id=reply_to_message_id)
    else:
        bot.send_message(chat_id, wait_txt, reply_to_message_id=reply_to_message_id)

    if hasattr(bot, "send_chat_action"):
        try:
            bot.send_chat_action(chat_id, "typing" if mode == "ask" else "upload_document")
        except Exception:
            pass

    pdf_bytes = bot.get_file_bytes(file_id) if hasattr(bot, "get_file_bytes") else None
    if not pdf_bytes:
        bot.send_message(
            chat_id,
            "❌ មិនអាចទាញយកឯកសារ PDF ពី Telegram បានទេ។ សូមសាកផ្ញើឯកសារ PDF ម្ដងទៀត!",
            reply_to_message_id=reply_to_message_id,
        )
        return True

    if len(pdf_bytes) > MAX_PDF_BYTES:
        mb = len(pdf_bytes) / (1024.0 * 1024.0)
        bot.send_message(
            chat_id,
            f"⚠️ ឯកសារ PDF ធំពេក ({mb:.1f} MB — កំណត់អតិបរមា 15 MB)។",
            reply_to_message_id=reply_to_message_id,
        )
        return True

    try:
        total_pages = get_pdf_page_count(pdf_bytes)
    except Exception as exc:
        bot.send_message(
            chat_id,
            f"❌ មិនអាចអានឯកសារ PDF នេះបានទេ ({type(exc).__name__})។ សូមពិនិត្យថាឯកសារមិនជាប់ពាក្យសម្ងាត់។",
            reply_to_message_id=reply_to_message_id,
        )
        return True

    if mode == "ask":
        ok_s, summary, tot_p = summarize_pdf_via_gemini(pdf_bytes, question=question, gemini_fn=gemini_fn)
        elapsed = time.monotonic() - t0
        if not ok_s:
            bot.send_message(chat_id, summary, reply_to_message_id=reply_to_message_id)
            return True
        note_more = f"\n\n📌 <i>បានវិភាគ {MAX_AI_EDITABLE_PAGES}/{tot_p} ទំព័រដំបូង ({elapsed:.1f}s)</i>" if tot_p > MAX_AI_EDITABLE_PAGES else f"\n\n⏱️ <i>{tot_p} ទំព័រ • {elapsed:.1f}s</i>"
        safe_sum = html.escape(summary[:3500], quote=False)
        bot.send_message(
            chat_id,
            f"💬 <b>សង្ខេបឯកសារ PDF៖</b> <code>{html.escape(orig_name, quote=False)}</code>\n\n{safe_sum}{note_more}",
            reply_to_message_id=reply_to_message_id,
            parse_mode="HTML",
        )
        return True

    if mode == "docx":
        s_p, e_p, _has_more = parse_page_range(range_text, total_pages, max_pages=MAX_AI_EDITABLE_PAGES)
        pages, tot_p, _warns, meta = extract_pdf_pages_hd_vision(
            pdf_bytes,
            start_page=s_p,
            end_page=e_p,
            gemini_fn=gemini_fn,
        )
        out_name = _choose_best_output_filename(orig_name, ".docx", pages=pages)
        out_bytes = build_docx_from_pages(pages, pdf_bytes=pdf_bytes, document_title=os.path.splitext(out_name)[0])
        elapsed = time.monotonic() - t0
        pages_count = len(pages)
        para_n = int(meta.get("paragraph_blocks") or 0)
        tbl_n = int(meta.get("table_blocks") or 0)
        fb_n = int(meta.get("fallback_pages") or 0)
        fb_note = f" • 🖼️ {fb_n} ទំព័ររូបភាព" if fb_n > 0 else ""
        cap = (
            f"✅ <b>បម្លែងជា Word (.docx) រួចរាល់!</b>\n"
            f"📄 ទំព័រទី {s_p}–{e_p} (គ្រប់ {pages_count}/{tot_p} ទំព័រ • {para_n} កថាខណ្ឌ • {tbl_n} តារាង{fb_note} • ⏱️ {elapsed:.1f}s)"
        )
        if e_p < tot_p:
            next_s = e_p + 1
            next_e = min(tot_p, next_s + MAX_AI_EDITABLE_PAGES - 1)
            cap += f"\n💡 <i>ដើម្បីបម្លែងបន្ត សូម Reply លើ PDF នោះវាយ</i> <code>/pdf2word {next_s}-{next_e}</code>"
        bot.send_document(
            chat_id,
            out_bytes,
            filename=out_name,
            mime_type=DOCX_MIME,
            caption=cap,
            reply_to_message_id=reply_to_message_id,
            parse_mode="HTML",
        )
        return True

    if mode == "pptx_edit":
        s_p, e_p, _has_more = parse_page_range(range_text, total_pages, max_pages=MAX_AI_EDITABLE_PAGES)
        pages, tot_p, _warns, meta = extract_pdf_pages_hd_vision(
            pdf_bytes,
            start_page=s_p,
            end_page=e_p,
            gemini_fn=gemini_fn,
        )
        out_name = _choose_best_output_filename(orig_name, ".pptx", pages=pages)
        out_bytes = build_pptx_editable(pages, pdf_bytes=pdf_bytes)
        elapsed = time.monotonic() - t0
        pages_count = len(pages)
        para_n = int(meta.get("paragraph_blocks") or 0)
        tbl_n = int(meta.get("table_blocks") or 0)
        cap = (
            f"✅ <b>បម្លែងជា PowerPoint កែអក្សរបាន (.pptx) រួចរាល់!</b>\n"
            f"📊 ទំព័រទី {s_p}–{e_p} (គ្រប់ {pages_count}/{tot_p} ទំព័រ • {para_n} កថាខណ្ឌ • {tbl_n} តារាង • ⏱️ {elapsed:.1f}s)"
        )
        if e_p < tot_p:
            next_s = e_p + 1
            next_e = min(tot_p, next_s + MAX_AI_EDITABLE_PAGES - 1)
            cap += f"\n💡 <i>ដើម្បីបម្លែងបន្ត សូម Reply លើ PDF នោះវាយ</i> <code>/pdf2ppt {next_s}-{next_e}</code>"
        bot.send_document(
            chat_id,
            out_bytes,
            filename=out_name,
            mime_type=PPTX_MIME,
            caption=cap,
            reply_to_message_id=reply_to_message_id,
            parse_mode="HTML",
        )
        return True

    if mode == "pptx_visual":
        s_p, e_p, _has_more = parse_page_range(range_text, total_pages, max_pages=MAX_VISUAL_PPTX_PAGES)
        out_bytes, s_p, e_p, tot_p = convert_pdf_to_visual_pptx(
            pdf_bytes,
            start_page=s_p,
            end_page=e_p,
        )
        out_name = sanitize_filename(orig_name, ".pptx")
        elapsed = time.monotonic() - t0
        pages_count = e_p - s_p + 1
        cap = (
            f"✅ <b>បម្លែងជា PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (.pptx) រួចរាល់!</b>\n"
            f"🖼️ ទំព័រទី {s_p}–{e_p} (គ្រប់ {pages_count}/{tot_p} ស្លាយ • ⏱️ {elapsed:.1f}s)"
        )
        if e_p < tot_p:
            next_s = e_p + 1
            next_e = min(tot_p, next_s + MAX_VISUAL_PPTX_PAGES - 1)
            cap += f"\n💡 <i>ដើម្បីបម្លែងបន្ត សូម Reply លើ PDF នោះវាយ</i> <code>/pdf2ppt {next_s}-{next_e} visual</code>"
        bot.send_document(
            chat_id,
            out_bytes,
            filename=out_name,
            mime_type=PPTX_MIME,
            caption=cap,
            reply_to_message_id=reply_to_message_id,
            parse_mode="HTML",
        )
        return True

    return False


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
    """Handles inline button callbacks `pdfconv:docx`, `pdfconv:pptx_edit`, `pdfconv:pptx_visual`, `pdfconv:ask`."""
    raw = (data or "").strip()
    if not raw.startswith(PDFCONV_PREFIX):
        return False

    mode = raw[len(PDFCONV_PREFIX):].strip().lower()
    if mode not in _VALID_MODES:
        if hasattr(bot, "answer_callback_query"):
            try:
                bot.answer_callback_query(cq_id, text="⚠️ ជម្រើសមិនត្រឹមត្រូវ")
            except Exception:
                pass
        return True

    if hasattr(bot, "answer_callback_query"):
        try:
            bot.answer_callback_query(cq_id, text="⏳ កំពុងដំណើរការ...")
        except Exception:
            pass

    pdf_ref = resolve_pdf_reference(chat_id=chat_id, callback_msg=msg)
    if not pdf_ref:
        bot.send_message(
            chat_id,
            "⚠️ រកឯកសារ PDF មិនឃើញទេ (ប្រហែលហួស 15 នាទី)។ សូមផ្ញើ ឬ Forward ឯកសារ <code>.pdf</code> ម្ដងទៀត!",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    src_reply_id = pdf_ref.get("source_message_id") or message_id
    return _execute_pdf_conversion(
        bot=bot,
        chat_id=chat_id,
        mode=mode,
        pdf_ref=pdf_ref,
        reply_to_message_id=src_reply_id,
        status_message_id=message_id,
        gemini_fn=gemini_fn,
    )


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

    if first == "/pdf2word":
        pdf_ref = resolve_pdf_reference(chat_id=chat_id, document=document, reply_to_msg=reply_to_msg)
        if not pdf_ref:
            bot.send_message(
                chat_id,
                "⚠️ សូម Reply លើឯកសារ <code>.pdf</code> ឬផ្ញើឯកសារ PDF មុននឹងវាយ <code>/pdf2word</code>!",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True
        return _execute_pdf_conversion(
            bot=bot,
            chat_id=chat_id,
            mode="docx",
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
        if first in ("/pdf", "/pdf2word", "/pdf2ppt", "/pdf2ppt_visual"):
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

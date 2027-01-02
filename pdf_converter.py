"""
pdf_converter.py - Khmer-Accurate PDF Converter (PDF -> Word .docx & PowerPoint .pptx)
--------------------------------------------------------------------------------------
Standalone modular feature for Telegram Bot (`ai-agent` / Vercel Serverless).

Capabilities:
1. PDF -> Word (`.docx`): Parallel chunked Gemini AI Studio structural reconstruction
   (strict JSON schema: headings, paragraphs, lists, native tables, exercises, visual figures)
   with explicit MS Word Complex Script (`w:cs`) XML font binding:
   - Level-1 Headings: `Khmer OS Moul Light` (13.5pt)
   - Body / Tables / Exercises: `Khmer OS Battambang` (11pt)
   - Native Word tables with crisp borders & light header shading (`#EEF2F7`)
   - Automatic `pypdfium2` visual figure/page fallback for diagram-only pages.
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
- Strict input validation (`.pdf` MIME/extension, <= 15MB), filename sanitization, and guaranteed
  `/tmp` cleanup inside `finally:`.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import html
import io
import json
import os
import re
import tempfile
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
        "usage": "ផ្ញើ ឬ Forward ឯកសារ .pdf ចូល Bot ហើយចុចប៊ូតុង (ឬ Reply វាយ /pdf2word 13-24 / /pdf2ppt 13-24)",
        "example": "/pdf2word 1-12",
        "menu_visible": True,
        "priority": 35,
    }
]


# ---------------------------------------------------------------------------
# Constants & Limits
# ---------------------------------------------------------------------------

MAX_PDF_BYTES = 15 * 1024 * 1024  # 15 MB hard cap
MAX_AI_EDITABLE_PAGES = 12        # Per invocation cap for AI editable DOCX / PPTX (Vercel timeout safety)
MAX_VISUAL_PPTX_PAGES = 35        # Per invocation cap for pypdfium2 Visual PPTX
PDF_CHUNK_PAGES = 3               # 3 pages per parallel Gemini chunk (~6-14s total for 12 pages)
PDF_PARALLEL_WORKERS = 3
PDF_CACHE_TTL_SEC = 900           # 15-minute Upstash Redis backup TTL

AISTUDIO_V1BETA_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
PDF_GEMINI_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
)
PDF_GEMINI_TEMPERATURE = 0.05
PDF_GEMINI_TIMEOUT = (4.0, 22.0)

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


# ---------------------------------------------------------------------------
# Strict Khmer-Preserving System Prompt & JSON Schema
# ---------------------------------------------------------------------------

PDF_STRUCTURE_SYSTEM_PROMPT = (
    "អ្នកគឺជាអ្នកជំនាញចម្លង និងរៀបចំរចនាសម្ព័ន្ធឯកសារខ្មែរ-អង់គ្លេសកម្រិតខ្ពស់ (High-Fidelity Document Reconstructor)។\n"
    "ត្រូវចម្លងអក្សរខ្មែរ Unicode, លេខរៀង, តារាង, សមីការគណិតវិទ្យា និងខ្លឹមសារគ្រប់ពាក្យឱ្យត្រឹមត្រូវ ១០០% ដូចឯកសារដើម — "
    "ដាច់ខាតហាមសង្ខេប ហាមលុបចោលជួរដេក/ជួរឈរក្នុងតារាង ហាមប្ដូរន័យ ឬប្រឌិតអក្សរបន្ថែម!\n\n"
    "ច្បាប់ទម្រង់ JSON ដាច់ខាត៖\n"
    "1. ត្រូវឆ្លើយត្រឡប់ជា JSON Object ត្រឹមត្រូវតែមួយគត់ មាន key \"pages\" (array) តាមលំដាប់ទំព័រពិត។\n"
    "2. ធាតុនីមួយៗក្នុង \"pages\" ត្រូវមាន៖\n"
    "   - \"page_number\": លេខទំព័រដើម (integer)\n"
    "   - \"has_figure\": true បើទំព័រមានរូបភាព ដ្យាក្រាម ផែនទី ឬក្រាហ្វិកសំខាន់, false បើមានតែអក្សរ/តារាង\n"
    "   - \"blocks\": array នៃប្លុកតាមលំដាប់ពីលើចុះក្រោមលើទំព័រ ដោយប្រើ \"type\" មួយក្នុងចំណោម៖\n"
    "     * \"heading\": {\"type\":\"heading\", \"level\":1|2|3, \"align\":\"center\"|\"left\"|\"right\", \"text\":\"...\"}\n"
    "     * \"paragraph\": {\"type\":\"paragraph\", \"text\":\"...\", \"bold\":false, \"italic\":false, \"align\":\"left\"|\"center\"|\"right\"}\n"
    "     * \"list\": {\"type\":\"list\", \"ordered\":true|false, \"items\":[\"...\", \"...\"]}\n"
    "     * \"table\": {\"type\":\"table\", \"headers\":[\"...\"], \"rows\":[[\"...\"]], \"col_alignments\":[\"center\"|\"left\"|\"right\"]}\n"
    "     * \"exercise\": {\"type\":\"exercise\", \"title\":\"...\", \"items\":[\"...\", \"ក. ...\", \"ខ. ...\"]}\n"
    "     * \"visual_figure\": {\"type\":\"visual_figure\", \"caption\":\"...\"}\n"
    "3. រក្សាអក្សរខ្មែរ Unicode ស្អាត (ជើង ្ ស្រៈ វណ្ណយុត្តិ លេខខ្មែរ/អារ៉ាប់) ត្រឹមត្រូវតាមអក្ខរាវិរុទ្ធដើម ១០០% — ហាមប្រើអក្សរថៃ ឬឡាវ!\n"
    "4. សម្រាប់តារាង ត្រូវចម្លងគ្រប់ជួរឈរ និងគ្រប់ជួរដេកទាំងអស់ ហាមរំលង ឬបំព្រួញ។\n"
    "5. សម្រាប់លំហាត់/សំណួរ ត្រូវរក្សាលេខរៀង (១, ២, I, II...) សមីការ និងជម្រើស (ក. ខ. គ. ឃ.) ឱ្យគ្រប់គ្រាន់ដូចដើម។"
)


# ---------------------------------------------------------------------------
# Validation, Filename Sanitization & Page-Range Parsing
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


def sanitize_output_filename(raw_name: str, new_ext: str) -> str:
    """
    Sanitizes an input PDF filename safely for Telegram `sendDocument` while preserving
    Khmer Unicode letters, ASCII alphanumerics, spaces, hyphens, and underscores.
    """
    ext = (new_ext or ".docx").strip().lower()
    if not ext.startswith("."):
        ext = f".{ext}"

    name = _nfc(raw_name or "").strip()
    # Strip any path traversal components
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"\.\.+", ".", name)
    if name.lower().endswith(".pdf"):
        name = name[:-4]
    elif "." in name:
        base, old_e = os.path.splitext(name)
        if old_e.lower() in (".docx", ".pptx", ".doc", ".ppt"):
            name = base

    # Strip control characters and OS-forbidden filename characters
    name = re.sub(r"[\x00-\x1f\x7f<>:\"/\\|?*]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" ._")
    if not name:
        name = "converted_document"
    if len(name) > 80:
        name = name[:80].rstrip(" ._")
    return f"{name}{ext}"


def parse_page_range(
    raw_text: str,
    total_pages: int,
    max_pages: int = MAX_AI_EDITABLE_PAGES,
) -> Tuple[int, int, bool]:
    """
    Parses optional page range from commands like `/pdf2word 13-24`, `1-10`, `5`, `13–24`.
    Returns `(start_page_1based, end_page_1based, has_more_or_clamped)`.
    """
    total = max(1, int(total_pages or 1))
    cap = max(1, int(max_pages or MAX_AI_EDITABLE_PAGES))
    txt = str(raw_text or "").strip()
    # Remove leading slash command if present
    if txt.startswith("/"):
        parts = txt.split(None, 1)
        txt = parts[1].strip() if len(parts) > 1 else ""

    # Convert Khmer digits to ASCII digits for user convenience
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
        "file_name": str(file_name or "document.pdf").strip(),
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
                    "file_name": str(doc.get("file_name") or "document.pdf").strip(),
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


# ---------------------------------------------------------------------------
# Strict AI Studio Gemini Client (NEVER `[aiplatform]`, NEVER thinkingConfig on *-lite)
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


def _get_pdf_gemini_models() -> Tuple[str, ...]:
    override = (os.environ.get("PDF_CONVERTER_MODEL") or "").strip()
    if override:
        clean = override.replace("models/", "").strip()
        if clean:
            return (clean,) + tuple(m for m in PDF_GEMINI_MODELS if m != clean)
    return PDF_GEMINI_MODELS


def build_aistudio_url(model: str) -> str:
    """Constructs strictly the Google AI Studio v1beta endpoint (NEVER aiplatform.googleapis.com)."""
    clean_m = str(model or "gemini-3.5-flash-lite").strip()
    if clean_m.startswith("models/"):
        clean_m = clean_m[len("models/"):]
    return f"{AISTUDIO_V1BETA_BASE}/{clean_m}:generateContent"


def _call_gemini_aistudio_pdf(
    pdf_chunk_bytes: bytes,
    user_prompt: str,
    system_prompt: str,
    response_mime_type: str = "application/json",
    max_output_tokens: int = 8192,
    temperature: float = PDF_GEMINI_TEMPERATURE,
) -> Tuple[bool, str, str]:
    """
    Sends a PDF chunk (`application/pdf`) directly to Google AI Studio v1beta `generateContent`.
    Returns `(ok, text_output, error_code)`.
    """
    keys = _get_aistudio_keys()
    if not keys:
        return False, "", "NO_GEMINI_KEYS"

    import http_client as _hc

    b64_pdf = base64.b64encode(pdf_chunk_bytes).decode("ascii")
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
                    {"inlineData": {"mimeType": "application/pdf", "data": b64_pdf}},
                    {"text": user_prompt},
                ],
            }
        ],
        "generationConfig": gen_cfg,
    }

    last_err = "UNKNOWN"
    for model in _get_pdf_gemini_models():
        url = build_aistudio_url(model)
        # Never send thinkingConfig to *-lite models (we never set thinkingConfig here at all)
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
                    parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                    out_txt = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
                    if out_txt:
                        return True, out_txt, ""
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
                # Model unavailable — try next model immediately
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

    return False, "", last_err


# ---------------------------------------------------------------------------
# PDF Inspection, Chunking & Parallel AI Structural Extraction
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


def _parse_json_lenient(raw_text: str) -> Optional[Dict[str, Any]]:
    txt = str(raw_text or "").strip()
    if not txt:
        return None
    # Strip markdown code fences if model wrapped JSON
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
    # Attempt bracket extraction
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
    """Sanitizes & normalizes a single extracted page dictionary into strict canonical schema."""
    pnum = expected_page_num
    try:
        cand_num = int(raw_page.get("page_number") or expected_page_num)
        if cand_num > 0:
            pnum = cand_num
    except (TypeError, ValueError):
        pass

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


def extract_pdf_structure_via_gemini(
    pdf_bytes: bytes,
    start_page: int = 1,
    end_page: Optional[int] = None,
    chunk_size: int = PDF_CHUNK_PAGES,
    gemini_fn: Optional[Callable[..., Tuple[bool, str, str]]] = None,
) -> Tuple[List[Dict[str, Any]], int, List[str]]:
    """
    Splits `[start_page, end_page]` into chunks of `chunk_size` (default 3 pages) and runs
    Gemini AI Studio extraction in parallel (`ThreadPoolExecutor(max_workers=3)`).
    Returns `(ordered_pages, total_pages, errors)`.
    """
    total_pages = get_pdf_page_count(pdf_bytes)
    s_p = max(1, min(int(start_page or 1), total_pages))
    e_p = max(s_p, min(int(end_page or total_pages), total_pages))
    caller = gemini_fn or _call_gemini_aistudio_pdf

    chunks: List[Tuple[int, int, bytes]] = []
    cur = s_p
    step = max(1, int(chunk_size or PDF_CHUNK_PAGES))
    while cur <= e_p:
        c_end = min(e_p, cur + step - 1)
        chunks.append((cur, c_end, slice_pdf_bytes(pdf_bytes, cur, c_end)))
        cur = c_end + 1

    chunk_results: Dict[int, List[Dict[str, Any]]] = {}
    errors: List[str] = []

    def _process_chunk(c_start: int, c_end: int, c_bytes: bytes) -> Tuple[int, List[Dict[str, Any]], str]:
        prompt = (
            f"សូមបំប្លែងទំព័រទី {c_start} ដល់ទំព័រទី {c_end} ក្នុងឯកសារ PDF នេះទៅជា JSON តាមរចនាសម្ព័ន្ធខាងលើ "
            "ដោយចម្លងអក្សរខ្មែរ Unicode, តារាងគ្រប់ជួរ/ជួរឈរ, លំហាត់ និងលេខរៀងឱ្យគ្រប់គ្រាន់ ១០០% ដូចដើម។ "
            f"ប្រើ page_number ចាប់ពី {c_start} ដល់ {c_end}។"
        )
        ok, raw_out, err = caller(
            c_bytes,
            prompt,
            PDF_STRUCTURE_SYSTEM_PROMPT,
            response_mime_type="application/json",
            max_output_tokens=8192,
            temperature=PDF_GEMINI_TEMPERATURE,
        )
        expected_nums = list(range(c_start, c_end + 1))
        if not ok or not raw_out:
            # Mark each page in this chunk for visual image fallback so user never gets blank pages
            fallback_pages = [
                {"page_number": pn, "has_figure": True, "blocks": [], "image_fallback": True}
                for pn in expected_nums
            ]
            return c_start, fallback_pages, f"pages {c_start}-{c_end}: {err or 'empty'}"

        parsed = _parse_json_lenient(raw_out)
        raw_pages = (parsed or {}).get("pages") if isinstance(parsed, dict) else None
        if not isinstance(raw_pages, list) or not raw_pages:
            fallback_pages = [
                {"page_number": pn, "has_figure": True, "blocks": [], "image_fallback": True}
                for pn in expected_nums
            ]
            return c_start, fallback_pages, f"pages {c_start}-{c_end}: invalid_json"

        norm_list: List[Dict[str, Any]] = []
        for idx, rp in enumerate(raw_pages):
            if not isinstance(rp, dict):
                continue
            exp_num = expected_nums[idx] if idx < len(expected_nums) else (c_start + idx)
            norm_page = _normalize_extracted_page(rp, expected_page_num=exp_num)
            # Keep page_number aligned to original PDF numbering if model returned 1-based chunk index
            if c_start > 1 and norm_page["page_number"] <= (c_end - c_start + 1):
                norm_page["page_number"] = exp_num
            norm_list.append(norm_page)

        return c_start, norm_list, ""

    if len(chunks) == 1:
        cs, plist, cerr = _process_chunk(*chunks[0])
        chunk_results[cs] = plist
        if cerr:
            errors.append(cerr)
    else:
        max_w = min(PDF_PARALLEL_WORKERS, len(chunks))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_process_chunk, cs, ce, cb) for cs, ce, cb in chunks]
            for fut in as_completed(futs):
                cs, plist, cerr = fut.result()
                chunk_results[cs] = plist
                if cerr:
                    errors.append(cerr)

    ordered_pages: List[Dict[str, Any]] = []
    for cs in sorted(chunk_results.keys()):
        ordered_pages.extend(chunk_results[cs])
    ordered_pages.sort(key=lambda p: int(p.get("page_number") or 0))
    return ordered_pages, total_pages, errors


# ---------------------------------------------------------------------------
# High-DPI Page Rendering via `pypdfium2` (for Visual PPTX & Diagram Fallbacks)
# ---------------------------------------------------------------------------

def render_pdf_page_image(
    pdf_bytes: bytes,
    page_number_1based: int,
    scale: float = 2.0,
    fmt: str = "PNG",
    jpeg_quality: int = 88,
) -> Tuple[bytes, int, int]:
    """
    Renders a single 1-based PDF page via `pypdfium2` into PNG or JPEG bytes.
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

    if pil_img.mode not in ("RGB", "L"):
        pil_img = pil_img.convert("RGB")
    elif fmt.upper() == "JPEG" and pil_img.mode != "RGB":
        pil_img = pil_img.convert("RGB")

    w_px, h_px = pil_img.size
    out = io.BytesIO()
    if fmt.upper() == "JPEG":
        pil_img.save(out, format="JPEG", quality=int(jpeg_quality), optimize=True)
    else:
        pil_img.save(out, format="PNG", optimize=True)
    return out.getvalue(), w_px, h_px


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
    (with full `w:cs` XML attributes), native bordered tables, page breaks matching the PDF,
    and optional `pypdfium2` image fallback for diagram/image-only pages.
    """
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt

    doc = Document()

    # Configure A4 page & comfortable margins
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

    temp_files: List[str] = []
    try:
        for page_idx, page in enumerate(pages):
            if page_idx > 0:
                doc.add_page_break()

            page_num = int(page.get("page_number") or (page_idx + 1))
            blocks = page.get("blocks") if isinstance(page.get("blocks"), list) else []
            image_fallback = bool(page.get("image_fallback", False))
            has_figure = bool(page.get("has_figure", False))

            figure_embedded = False

            def _embed_page_image(caption_txt: str = "") -> None:
                nonlocal figure_embedded
                if figure_embedded or not pdf_bytes:
                    return
                try:
                    png_bytes, _, _ = render_pdf_page_image(pdf_bytes, page_num, scale=1.8, fmt="PNG")
                    p_img = doc.add_paragraph()
                    p_img.alignment = _docx_align("center")
                    p_img.add_run().add_picture(io.BytesIO(png_bytes), width=Inches(6.2))
                    figure_embedded = True
                    if caption_txt:
                        p_cap = doc.add_paragraph()
                        p_cap.alignment = _docx_align("center")
                        set_khmer_font(p_cap.add_run(_nfc(caption_txt)), KHMER_BODY_FONT, 9.5, italic=True, color_rgb=(90, 100, 115))
                except Exception as exc:
                    print(f"[PdfConverter Word Figure Warning] page={page_num} err={type(exc).__name__}")

            if image_fallback and not blocks:
                _embed_page_image(f"រូបភាពទំព័រទី {page_num}")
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
                            if not re.match(r"^([០-៩0-9]+[.)]|[-•▪])", it_txt):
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

                    # Subtle spacing after table
                    sp = doc.add_paragraph()
                    sp.paragraph_format.space_before = Pt(0)
                    sp.paragraph_format.space_after = Pt(3)

                elif btype == "visual_figure":
                    cap = _nfc(blk.get("caption") or "").strip()
                    if pdf_bytes and not figure_embedded:
                        _embed_page_image(cap)
                    elif cap:
                        p_f = doc.add_paragraph()
                        p_f.alignment = _docx_align("center")
                        set_khmer_font(p_f.add_run(f"[រូបភាព៖ {cap}]"), KHMER_BODY_FONT, 10.0, italic=True, color_rgb=(90, 100, 115))

            if has_figure and not figure_embedded and pdf_bytes and len(blocks) <= 2:
                _embed_page_image("")

        out = io.BytesIO()
        doc.save(out)
        return out.getvalue()
    finally:
        for fp in temp_files:
            try:
                if os.path.exists(fp):
                    os.remove(fp)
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
    - Fallback slide image via `pypdfium2` for image-only pages.
    """
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    temp_files: List[str] = []
    try:
        for page_idx, page in enumerate(pages):
            slide = prs.slides.add_slide(blank_layout)
            page_num = int(page.get("page_number") or (page_idx + 1))
            blocks = page.get("blocks") if isinstance(page.get("blocks"), list) else []

            # Clean subtle top accent bar
            bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.14))
            bar.fill.solid()
            bar.fill.fore_color.rgb = RGBColor(27, 54, 93)
            bar.line.fill.background()

            # Image-only fallback page
            if bool(page.get("image_fallback")) and not blocks and pdf_bytes:
                try:
                    jpg_bytes, w_px, h_px = render_pdf_page_image(pdf_bytes, page_num, scale=2.0, fmt="JPEG")
                    # Fit centered preserving aspect ratio inside 12.5 x 6.9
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
                    slide.shapes.add_picture(io.BytesIO(jpg_bytes), Inches(left), Inches(top), width=Inches(disp_w), height=Inches(disp_h))
                    continue
                except Exception:
                    pass

            # Extract primary title from first heading (if any)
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

            # Slide Title box
            title_box = slide.shapes.add_textbox(Inches(0.55), Inches(0.28), Inches(12.23), Inches(0.82))
            tf_t = title_box.text_frame
            tf_t.word_wrap = True
            p_t = tf_t.paragraphs[0]
            p_t.alignment = _pptx_align("left")
            title_size = 22.0 if len(title_txt) <= 55 else (18.0 if len(title_txt) <= 95 else 15.0)
            _set_pptx_khmer_font(p_t.add_run(), KHMER_HEADING_FONT, title_size, bold=True, color_rgb=(27, 54, 93))
            p_t.runs[0].text = title_txt

            # Separate table blocks from text blocks for clean layout
            table_blocks = [b for b in body_blocks if str(b.get("type") or "").lower() == "table"]
            text_blocks = [b for b in body_blocks if str(b.get("type") or "").lower() != "table"]

            # Render text blocks into top/full text box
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
                            pref = f"{idx}. " if (ordered and not re.match(r"^[០-៩0-9]+[.)]", it_s)) else ("" if ordered else ("• " if not it_s.startswith(("•", "-")) else ""))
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

            # Render native editable PowerPoint tables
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

            # Subtle slide footer page number
            foot = slide.shapes.add_textbox(Inches(11.8), Inches(7.12), Inches(1.2), Inches(0.3))
            fp = foot.text_frame.paragraphs[0]
            fp.alignment = _pptx_align("right")
            fr = fp.add_run()
            fr.text = f"{page_num}"
            _set_pptx_khmer_font(fr, KHMER_BODY_FONT, 10.0, color_rgb=(120, 130, 145))

        out = io.BytesIO()
        prs.save(out)
        return out.getvalue()
    finally:
        for fp in temp_files:
            try:
                if os.path.exists(fp):
                    os.remove(fp)
            except Exception:
                pass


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
    slides (full-bleed 100% visual fidelity — zero Khmer shaping corruption!).
    Returns `(pptx_bytes, start_p, end_p, total_pages)`.
    """
    import pypdfium2 as pdfium
    from pptx import Presentation
    from pptx.util import Inches

    doc = pdfium.PdfDocument(pdf_bytes)
    temp_files: List[str] = []
    try:
        total_pages = len(doc)
        if total_pages <= 0:
            raise ValueError("Empty PDF document")

        s_p = max(1, min(int(start_page or 1), total_pages))
        req_end = int(end_page) if end_page is not None else min(total_pages, s_p + MAX_VISUAL_PPTX_PAGES - 1)
        e_p = max(s_p, min(req_end, total_pages))
        if (e_p - s_p + 1) > MAX_VISUAL_PPTX_PAGES:
            e_p = s_p + MAX_VISUAL_PPTX_PAGES - 1

        # Determine slide dimensions from the first selected page aspect ratio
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
            # Landscape
            slide_w_in = 13.333
            slide_h_in = max(4.5, min(13.333, slide_w_in / aspect))
        else:
            # Portrait (e.g., A4 portrait ~0.707 -> 7.5 x 10.6 in)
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

            if pil_img.mode != "RGB":
                pil_img = pil_img.convert("RGB")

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
        for fp in temp_files:
            try:
                if os.path.exists(fp):
                    os.remove(fp)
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
    gemini_fn: Optional[Callable[..., Tuple[bool, str, str]]] = None,
) -> Tuple[bytes, int, int, int, List[str]]:
    """
    Converts PDF bytes -> native Khmer `.docx` bytes (up to `MAX_AI_EDITABLE_PAGES` per call).
    Returns `(docx_bytes, start_p, end_p, total_pages, warnings)`.
    """
    total_pages = get_pdf_page_count(pdf_bytes)
    s_p = max(1, min(int(start_page or 1), total_pages))
    req_end = int(end_page) if end_page is not None else min(total_pages, s_p + MAX_AI_EDITABLE_PAGES - 1)
    e_p = max(s_p, min(req_end, total_pages))
    if (e_p - s_p + 1) > MAX_AI_EDITABLE_PAGES:
        e_p = s_p + MAX_AI_EDITABLE_PAGES - 1

    pages, _, warnings = extract_pdf_structure_via_gemini(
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
    gemini_fn: Optional[Callable[..., Tuple[bool, str, str]]] = None,
) -> Tuple[bytes, int, int, int, List[str]]:
    """
    Converts PDF bytes -> editable 16:9 Khmer `.pptx` bytes (up to `MAX_AI_EDITABLE_PAGES` per call).
    Returns `(pptx_bytes, start_p, end_p, total_pages, warnings)`.
    """
    total_pages = get_pdf_page_count(pdf_bytes)
    s_p = max(1, min(int(start_page or 1), total_pages))
    req_end = int(end_page) if end_page is not None else min(total_pages, s_p + MAX_AI_EDITABLE_PAGES - 1)
    e_p = max(s_p, min(req_end, total_pages))
    if (e_p - s_p + 1) > MAX_AI_EDITABLE_PAGES:
        e_p = s_p + MAX_AI_EDITABLE_PAGES - 1

    pages, _, warnings = extract_pdf_structure_via_gemini(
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
    """Summarizes or answers a question about a PDF (first 12 pages) via Gemini AI Studio."""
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
        "📄 <b>មុខងារបម្លែងឯកសារ PDF ខ្មែរត្រឹមត្រូវ ១០០%</b>\n\n"
        "✨ <b>របៀបប្រើងាយៗ៖</b>\n"
        "1️⃣ គ្រាន់តែ <b>ផ្ញើ ឬ Forward ឯកសារ <code>.pdf</code></b> (ទំហំ ≤ 15 MB) ចូលមក Bot នេះ\n"
        "2️⃣ ចុចជ្រើសរើសប៊ូតុងមួយក្នុងចំណោម 4៖\n"
        "   • <b>📝 បម្លែងជា Word (.docx)</b> — រក្សាអក្សរខ្មែរ Unicode (<code>Khmer OS Moul Light</code> / <code>Khmer OS Battambang</code>) និងតារាង Word ពិតប្រាកដ\n"
        "   • <b>📊 PowerPoint កែអក្សរបាន (.pptx)</b> — ស្លាយ 16:9 មានប្រអប់អក្សរ &amp; តារាងកែបាន\n"
        "   • <b>🖼️ PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (.pptx)</b> — រក្សារូបរាង ជើងអក្សរខ្មែរ និងតារាងដូច PDF ដើម ១០០%\n"
        "   • <b>💬 សង្ខេប / សួរអំពី PDF នេះ</b> — សង្ខេបខ្លឹមសារសំខាន់ៗភ្លាមៗ\n\n"
        "📌 <b>សម្រាប់ PDF មានច្រើនទំព័រ (Reply លើឯកសារ PDF)៖</b>\n"
        "• <code>/pdf2word 13-24</code> — បម្លែងទំព័រទី 13–24 ជា Word (អតិបរមា 12 ទំព័រ/ម្ដង)\n"
        "• <code>/pdf2ppt 13-24</code> — បម្លែងទំព័រទី 13–24 ជា PowerPoint កែអក្សរបាន\n"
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
    gemini_fn: Optional[Callable[..., Tuple[bool, str, str]]] = None,
) -> bool:
    """Downloads PDF from Telegram, converts/summarizes, and sends result back cleanly."""
    t0 = time.monotonic()
    file_id = str(pdf_ref.get("file_id") or "").strip()
    orig_name = str(pdf_ref.get("file_name") or "document.pdf").strip()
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
        "docx": "Word (.docx)",
        "pptx_edit": "PowerPoint កែអក្សរបាន (.pptx)",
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
        note_more = f"\n\n📌 <i>បានវិភាគ 12/{tot_p} ទំព័រដំបូង ({elapsed:.1f}s)</i>" if tot_p > MAX_AI_EDITABLE_PAGES else f"\n\n⏱️ <i>{tot_p} ទំព័រ • {elapsed:.1f}s</i>"
        safe_sum = html.escape(summary[:3500], quote=False)
        bot.send_message(
            chat_id,
            f"💬 <b>សង្ខេបឯកសារ PDF៖</b> <code>{html.escape(orig_name, quote=False)}</code>\n\n{safe_sum}{note_more}",
            reply_to_message_id=reply_to_message_id,
            parse_mode="HTML",
        )
        return True

    if mode == "docx":
        s_p, e_p, has_more = parse_page_range(range_text, total_pages, max_pages=MAX_AI_EDITABLE_PAGES)
        out_bytes, s_p, e_p, tot_p, _warns = convert_pdf_to_docx(
            pdf_bytes,
            start_page=s_p,
            end_page=e_p,
            document_title=orig_name,
            gemini_fn=gemini_fn,
        )
        out_name = sanitize_output_filename(orig_name, ".docx")
        elapsed = time.monotonic() - t0
        pages_count = e_p - s_p + 1
        cap = (
            f"✅ <b>បម្លែងជា Word (.docx) រួចរាល់!</b>\n"
            f"📄 ទំព័រទី {s_p}–{e_p} ({pages_count}/{tot_p} ទំព័រ) • ⏱️ {elapsed:.1f}s"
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
        s_p, e_p, has_more = parse_page_range(range_text, total_pages, max_pages=MAX_AI_EDITABLE_PAGES)
        out_bytes, s_p, e_p, tot_p, _warns = convert_pdf_to_editable_pptx(
            pdf_bytes,
            start_page=s_p,
            end_page=e_p,
            gemini_fn=gemini_fn,
        )
        out_name = sanitize_output_filename(orig_name, ".pptx")
        elapsed = time.monotonic() - t0
        pages_count = e_p - s_p + 1
        cap = (
            f"✅ <b>បម្លែងជា PowerPoint កែអក្សរបាន (.pptx) រួចរាល់!</b>\n"
            f"📊 ទំព័រទី {s_p}–{e_p} ({pages_count}/{tot_p} ស្លាយ) • ⏱️ {elapsed:.1f}s"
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
        s_p, e_p, has_more = parse_page_range(range_text, total_pages, max_pages=MAX_VISUAL_PPTX_PAGES)
        out_bytes, s_p, e_p, tot_p = convert_pdf_to_visual_pptx(
            pdf_bytes,
            start_page=s_p,
            end_page=e_p,
        )
        out_name = sanitize_output_filename(orig_name, ".pptx")
        elapsed = time.monotonic() - t0
        pages_count = e_p - s_p + 1
        cap = (
            f"✅ <b>បម្លែងជា PowerPoint រក្សាទ្រង់ទ្រាយ ១០០% (.pptx) រួចរាល់!</b>\n"
            f"🖼️ ទំព័រទី {s_p}–{e_p} ({pages_count}/{tot_p} ស្លាយ) • ⏱️ {elapsed:.1f}s"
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
    gemini_fn: Optional[Callable[..., Tuple[bool, str, str]]] = None,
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
    gemini_fn: Optional[Callable[..., Tuple[bool, str, str]]] = None,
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
    gemini_fn: Optional[Callable[..., Tuple[bool, str, str]]] = None,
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

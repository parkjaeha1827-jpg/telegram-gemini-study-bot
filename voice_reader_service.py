"""
Image / PDF / Word / Text-to-Voice Reader Service for Vercel Telegram Bot.

Provides:
- `is_read_aloud_request(caption_or_text: str) -> bool`
- `parse_read_aloud_options(caption_or_text: str) -> Dict[str, Any]`
- `extract_readable_text(...)` for Photos, PDFs (Gemini Multimodal primary + pypdf fallback),
  Word `.docx` (`python-docx` paragraphs & tables), `.txt`/`.md`, and direct text.
- `clean_text_for_tts(text: str) -> str`
- `synthesize_voice_chunks(...)` using `edge-tts` (MP3 directly in `/tmp` without `ffmpeg`,
  smart sentence chunking at ~1,800 chars, max 5 parts per request).
- `dispatch_read_aloud_request(...)` for clean isolated integration in `bot_core.py`.
"""

import os
import re
import io
import time
import base64
import asyncio
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import requests

MAX_GEMINI_PDF_BYTES = 15 * 1024 * 1024  # 15 MB limit for Gemini inline multimodal PDF
MAX_TELEGRAM_DOWNLOAD_BYTES = 20 * 1024 * 1024  # 20 MB Telegram Bot API limit
DEFAULT_CHUNK_MAX_CHARS = 1800
DEFAULT_MAX_VOICE_PARTS = 5
GEMINI_RETRY_DELAY_SECONDS = 1.5

BUSY_ERROR_MESSAGE_KH = (
    "សូមអភ័យទោស ប្រព័ន្ធអានអត្ថបទកំពុងមមាញឹកខ្លាំងមួយភ្លែត "
    "សូមព្យាយាមផ្ញើម្ដងទៀតនៅបន្តិចទៀត។"
)

GEMINI_READER_MODELS: List[str] = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-flash-latest",
]

READABLE_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
READABLE_TEXT_EXTS = {".txt", ".md"}
READABLE_DOC_EXTS = {".pdf", ".docx", ".doc"} | READABLE_IMAGE_EXTS | READABLE_TEXT_EXTS

_READ_ALOUD_TRIGGER_RE = re.compile(
    r"(?:^|\s)(?:/read(?:@\w+)?|/voice(?:@\w+)?)(?=$|\s)"
    r"|(?:អានអត្ថបទ|អានជាសម្លេង|អានសម្លេង|អានឱ្យស្ដាប់|អានឲ្យស្ដាប់|អានសង្ខេប|អាន)"
    r"|\b(?:read\s+aloud|read|tts|voice)\b",
    re.IGNORECASE,
)

_FEMALE_VOICE_HINT_RE = re.compile(r"(?:ស្រី|\bfemale\b|\bwoman\b|\bgirl\b)", re.IGNORECASE)
_MALE_VOICE_HINT_RE = re.compile(r"(?:ប្រុស|\bmale\b|\bman\b|\bboy\b)", re.IGNORECASE)
_SUMMARIZE_HINT_RE = re.compile(r"(?:សង្ខេប|\bsummarize\b|\bsummary\b)", re.IGNORECASE)
_PAGE_SPEC_RE = re.compile(
    r"(?:ទំព័រទី|ទំព័រ|\bpages?\b|\bp\.?)\s*([0-9០-៩]+(?:\s*(?:-|–|ដល់|to)\s*[0-9០-៩]+)?)",
    re.IGNORECASE,
)

_KHMER_DIGITS_MAP = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")

_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE00-\U0000FE0F"
    "\U0001F1E0-\U0001F1FF"
    "]+",
    flags=re.UNICODE,
)

_KHMER_RE = re.compile(r"[\u1780-\u17FF]")
_CHINESE_RE = re.compile(r"[\u4E00-\u9FFF]")
_JAPANESE_RE = re.compile(r"[\u3040-\u30FF]")
_KOREAN_RE = re.compile(r"[\uAC00-\uD7AF]")
_THAI_RE = re.compile(r"[\u0E00-\u0E7F]")
_VIETNAMESE_RE = re.compile(r"[ăâđêôơưĂÂĐÊÔƠƯàáạảãằắặẳẵầấậẩẫèéẹẻẽềếệểễìíịỉĩòóọỏõồốộổỗờớợởỡùúụủũừứựửữỳýỵỷỹ]")
_FRENCH_HINT_RE = re.compile(
    r"(?:[éèêëàâçîïôùûüœæ]|\b(?:bonjour|merci|avec|pour|dans|vous|nous|suis|est|sont|les|des|une|que|qui|mais|très)\b)",
    re.IGNORECASE,
)

MALE_NEURAL_VOICES: Dict[str, str] = {
    "km": "km-KH-PisethNeural",
    "en": "en-US-AndrewNeural",
    "zh": "zh-CN-YunxiNeural",
    "ja": "ja-JP-KeitaNeural",
    "ko": "ko-KR-InJoonNeural",
    "fr": "fr-FR-HenriNeural",
    "vi": "vi-VN-NamMinhNeural",
    "th": "th-TH-NiwatNeural",
}

FEMALE_NEURAL_VOICES: Dict[str, str] = {
    "km": "km-KH-SreymomNeural",
    "en": "en-US-AvaNeural",
    "zh": "zh-CN-XiaoxiaoNeural",
    "ja": "ja-JP-NanamiNeural",
    "ko": "ko-KR-SunHiNeural",
    "fr": "fr-FR-DeniseNeural",
    "vi": "vi-VN-HoaiMyNeural",
    "th": "th-TH-PremwadeeNeural",
}


def is_read_aloud_request(caption_or_text: str) -> bool:
    """
    Returns True if a Photo/Document caption, reply message, or command explicitly requests
    reading text aloud as voice (e.g. `អាន`, `អានអត្ថបទ`, `អានជាសម្លេង`, `read`, `tts`, `/read`, `/voice`).
    """
    txt = (caption_or_text or "").strip()
    if not txt:
        return False
    return bool(_READ_ALOUD_TRIGGER_RE.search(txt))


def is_readable_document(document: Optional[Dict[str, Any]]) -> bool:
    """Returns True if a Telegram document dict is PDF, Word (.docx/.doc), TXT/MD, or an Image."""
    if not isinstance(document, dict):
        return False
    mime = str(document.get("mime_type") or "").strip().lower()
    fname = str(document.get("file_name") or "").strip().lower()
    ext = os.path.splitext(fname)[1].lower()
    if mime.startswith("image/"):
        return True
    if mime in (
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/msword",
        "text/plain",
        "text/markdown",
    ):
        return True
    return ext in READABLE_DOC_EXTS


def parse_read_aloud_options(caption_or_text: str) -> Dict[str, Any]:
    """
    Extracts voice gender (`male` default, `female` if `ស្រី`/`female`/`woman`),
    `summarize` flag (`សង្ខេប`/`summarize`), `page_spec` (`ទំព័រទី X`/`page X`),
    and `direct_text` (body after `/read` or `/voice`).
    """
    raw = (caption_or_text or "").strip()
    gender = "female" if _FEMALE_VOICE_HINT_RE.search(raw) else "male"
    if _MALE_VOICE_HINT_RE.search(raw) and not _FEMALE_VOICE_HINT_RE.search(raw):
        gender = "male"

    summarize = bool(_SUMMARIZE_HINT_RE.search(raw))
    page_spec = ""
    m_page = _PAGE_SPEC_RE.search(raw)
    if m_page:
        page_spec = m_page.group(1).translate(_KHMER_DIGITS_MAP).strip()

    direct_text = ""
    cmd_match = re.match(r"^/(?:read|voice)(?:@\w+)?\b\s*([\s\S]*)$", raw, re.IGNORECASE)
    if cmd_match:
        direct_text = (cmd_match.group(1) or "").strip()

    return {
        "gender": gender,
        "summarize": summarize,
        "page_spec": page_spec,
        "direct_text": direct_text,
        "raw": raw,
    }


def _collect_gemini_api_keys(explicit_keys: Optional[List[str]] = None) -> List[str]:
    keys: List[str] = []
    seen = set()

    def _add(k: str) -> None:
        clean = (k or "").strip().strip('"').strip("'")
        if clean and clean not in seen:
            seen.add(clean)
            keys.append(clean)

    for k in explicit_keys or []:
        _add(k)
    for env_name in ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            for part in re.split(r"[,\s]+", val):
                _add(part)
    for idx in range(1, 12):
        val = (os.environ.get(f"GEMINI_API_KEY_{idx}") or "").strip()
        if val:
            _add(val)
    return keys


def call_gemini_with_fallback(
    prompt: str,
    api_keys: List[str],
    file_bytes: Optional[bytes] = None,
    mime_type: Optional[str] = None,
    timeout_seconds: int = 18,
) -> Tuple[bool, str]:
    """
    Multi-Model + Multi-Key Gemini Fallback Caller:
    - Order: `gemini-2.5-flash` -> `gemini-2.5-flash-lite` -> `gemini-2.0-flash` -> `gemini-flash-latest`.
    - Supports comma-separated API keys rotation on 429 rate limits.
    - On 503 (High Demand / Overloaded), 429, 500, 504, or Timeout: logs detailed error to console,
      waits `1.5s`, and automatically switches to the next model in the list.
    - NEVER leaks raw JSON errors to the end user; returns clean polite Khmer message on total failure.
    """
    if not api_keys:
        print("[VoiceReader Gemini] No GEMINI_API_KEY configured in environment.")
        return False, BUSY_ERROR_MESSAGE_KH

    parts: List[Dict[str, Any]] = []
    if file_bytes and mime_type:
        parts.append(
            {
                "inline_data": {
                    "mime_type": mime_type,
                    "data": base64.b64encode(file_bytes).decode("ascii"),
                }
            }
        )
    parts.append({"text": prompt})

    payload: Dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 4096,
        },
        "safetySettings": [
            {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_ONLY_HIGH"},
            {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_ONLY_HIGH"},
            {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_ONLY_HIGH"},
            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_ONLY_HIGH"},
        ],
    }

    total_models = len(GEMINI_READER_MODELS)
    for m_idx, model_name in enumerate(GEMINI_READER_MODELS):
        need_backoff_before_next_model = False
        for k_idx, key in enumerate(api_keys):
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent?key={key}"
            )
            try:
                resp = requests.post(
                    url,
                    json=payload,
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    timeout=timeout_seconds,
                )
                status = resp.status_code
                if status == 200:
                    body = resp.json()
                    cands = body.get("candidates") or []
                    if cands:
                        out_parts = (cands[0].get("content") or {}).get("parts") or []
                        extracted = "".join(
                            p.get("text", "")
                            for p in out_parts
                            if isinstance(p, dict) and p.get("text") and not p.get("thought")
                        ).strip()
                        if extracted:
                            print(f"[VoiceReader Gemini] Success via {model_name} (key #{k_idx + 1}, {len(extracted)} chars)")
                            return True, extracted
                    print(f"[VoiceReader Gemini] {model_name} (key #{k_idx + 1}) returned empty candidate text")
                    need_backoff_before_next_model = True
                    break

                snippet = " ".join((resp.text or "").split())[:220]
                print(f"[VoiceReader Gemini] {model_name} (key #{k_idx + 1}) HTTP {status}: {snippet}")

                if status == 404:
                    # Model unavailable -> jump straight to next model
                    break
                if status == 429:
                    # Per-key rate limit -> try next key first; if last key, backoff & move to next model
                    if k_idx < len(api_keys) - 1:
                        continue
                    need_backoff_before_next_model = True
                    break
                if status in (500, 503, 504):
                    # Server overload / high demand -> backoff 1.5s and switch to next model immediately
                    need_backoff_before_next_model = True
                    break
                if status in (401, 403):
                    # Invalid key -> try next key
                    continue
                # Other 4xx -> switch to next model
                break
            except requests.exceptions.Timeout:
                print(f"[VoiceReader Gemini] {model_name} (key #{k_idx + 1}) timed out after {timeout_seconds}s")
                need_backoff_before_next_model = True
                break
            except Exception as e:
                print(f"[VoiceReader Gemini] {model_name} (key #{k_idx + 1}) exception: {type(e).__name__}: {e}")
                need_backoff_before_next_model = True
                break

        if need_backoff_before_next_model and m_idx < total_models - 1:
            time.sleep(GEMINI_RETRY_DELAY_SECONDS)

    print("[VoiceReader Gemini] All fallback models exhausted — returning clean Khmer busy message.")
    return False, BUSY_ERROR_MESSAGE_KH


def _call_gemini_extract(
    prompt: str,
    api_keys: List[str],
    file_bytes: Optional[bytes] = None,
    mime_type: Optional[str] = None,
    timeout_seconds: int = 18,
) -> Tuple[bool, str]:
    """Backwards-compatible alias delegating to `call_gemini_with_fallback`."""
    return call_gemini_with_fallback(
        prompt=prompt,
        api_keys=api_keys,
        file_bytes=file_bytes,
        mime_type=mime_type,
        timeout_seconds=timeout_seconds,
    )


def _build_extraction_prompt(
    source_kind: str,
    summarize: bool = False,
    page_spec: str = "",
) -> str:
    page_clause = (
        f"- ដកស្រង់តែខ្លឹមសារនៅ **ទំព័រទី {page_spec}** ប៉ុណ្ណោះ (ហាមដាក់ទំព័រផ្សេង)។\n"
        if page_spec
        else ""
    )
    if summarize:
        task_clause = (
            f"សូមអាន និង **សង្ខេបខ្លឹមសារសំខាន់ៗ** ចេញពី{source_kind}នេះ ជាប្រយោគធម្មជាតិរលូនសម្រាប់អានជាសម្លេង (រក្សាភាសាដើមនៃឯកសារ ខ្មែរ/អង់គ្លេស/ចិន ។ល។)។\n"
        )
    else:
        task_clause = (
            f"សូមស្រង់ **អត្ថបទទាំងអស់** ចេញពី{source_kind}នេះ តាមលំដាប់អានធម្មជាតិឱ្យបានត្រឹមត្រូវពេញលេញ ១០០% "
            "(រក្សាអក្សរខ្មែរ Unicode ជើងអក្សរ ស្រៈ អង់គ្លេស ចិន ។ល។ ឱ្យបានច្បាស់លាស់)។\n"
        )
    return (
        f"{task_clause}"
        f"{page_clause}"
        "- ហាមដាក់ការពន្យល់ ឬពាក្យណែនាំក្រៅសាច់រឿង (ឧ. ហាមសរសេរថា «នេះជាអត្ថបទក្នុងរូប...») — បញ្ចេញតែអត្ថបទដែលត្រូវអានសុទ្ធប៉ុណ្ណោះ!\n"
        "- ហាមប្រើនិមិត្តសញ្ញា Markdown (`#`, `**`, `*`, `` ` ``, `---`, បញ្ជី `-`) ដែលធ្វើឱ្យម៉ាស៊ីនអានសម្លេងទាក់ ឬអានឈ្មោះសញ្ញា!\n"
        "- បើឯកសារឬរូបភាពគ្មានអត្ថបទសោះ សូមឆ្លើយត្រឹមពាក្យ `NO_TEXT_FOUND`។"
    )


def _extract_pdf_with_pypdf(pdf_bytes: bytes, page_spec: str = "") -> str:
    """Fallback PDF text extraction via `pypdf` (supporting optional page range like `2` or `1-3`)."""
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception:
        return ""
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        total_pages = len(reader.pages)
        if total_pages == 0:
            return ""
        indices: List[int] = list(range(total_pages))
        if page_spec:
            range_m = re.match(r"^(\d+)\s*(?:-|–|ដល់|to)\s*(\d+)$", page_spec, re.IGNORECASE)
            if range_m:
                start_p = max(1, int(range_m.group(1)))
                end_p = min(total_pages, int(range_m.group(2)))
                if start_p <= end_p:
                    indices = list(range(start_p - 1, end_p))
            elif page_spec.isdigit():
                p_num = int(page_spec)
                if 1 <= p_num <= total_pages:
                    indices = [p_num - 1]
        texts: List[str] = []
        for idx in indices:
            page_txt = (reader.pages[idx].extract_text() or "").strip()
            if page_txt:
                texts.append(page_txt)
        return "\n\n".join(texts).strip()
    except Exception as e:
        print(f"[VoiceReader pypdf Fallback Error] {e}")
        return ""


def _extract_docx_text(docx_bytes: bytes) -> Tuple[bool, str]:
    """Extracts text from all paragraphs and tables of a `.docx` file via `python-docx`."""
    try:
        import docx  # type: ignore
    except Exception as e:
        return False, f"មិនទាន់បានដំឡើងបណ្ណាល័យ `python-docx`: {e}"

    try:
        doc = docx.Document(io.BytesIO(docx_bytes))
        blocks: List[str] = []

        # Preserve natural document order across paragraphs and tables via XML body traversal when available
        body = getattr(getattr(doc, "element", None), "body", None)
        if body is not None:
            from docx.text.paragraph import Paragraph  # type: ignore
            from docx.table import Table  # type: ignore

            for child in body.iterchildren():
                tag = str(child.tag or "")
                if tag.endswith("}p"):
                    p_txt = (Paragraph(child, doc).text or "").strip()
                    if p_txt:
                        blocks.append(p_txt)
                elif tag.endswith("}tbl"):
                    tbl = Table(child, doc)
                    for row in tbl.rows:
                        row_vals: List[str] = []
                        prev_cell = None
                        for cell in row.cells:
                            if cell._tc is prev_cell:
                                continue
                            prev_cell = cell._tc
                            c_txt = " ".join((cell.text or "").split()).strip()
                            if c_txt:
                                row_vals.append(c_txt)
                        if row_vals:
                            blocks.append(" ".join(row_vals))
        else:
            for p in doc.paragraphs:
                t = (p.text or "").strip()
                if t:
                    blocks.append(t)
            for tbl in doc.tables:
                for row in tbl.rows:
                    row_vals = [" ".join((c.text or "").split()).strip() for c in row.cells if (c.text or "").strip()]
                    if row_vals:
                        blocks.append(" ".join(row_vals))

        combined = "\n".join(blocks).strip()
        if not combined:
            return False, "រកមិនឃើញអត្ថបទនៅក្នុងឯកសារ Word នេះទេ។"
        return True, combined
    except Exception as e:
        print(f"[VoiceReader DOCX Error] {e}")
        return False, "មិនអាចអានឯកសារ `.docx` នេះបានទេ សូមពិនិត្យថាឯកសារមិនខូច រួចផ្ញើម្ដងទៀត។"


def extract_readable_text(
    file_bytes: Optional[bytes] = None,
    filename: str = "",
    mime_type: str = "",
    instruction: str = "",
    direct_text: str = "",
    api_keys: Optional[List[str]] = None,
) -> Tuple[bool, str]:
    """
    High-accuracy text extractor across Photos, PDFs (Gemini Multimodal first -> pypdf fallback),
    Word `.docx` (`python-docx`), `.txt`/`.md`, and direct user text.
    """
    opts = parse_read_aloud_options(instruction)
    summarize = opts["summarize"]
    page_spec = opts["page_spec"]
    keys = _collect_gemini_api_keys(api_keys)

    # 1. Direct text reading (`/read <text>`)
    if file_bytes is None:
        raw_txt = (direct_text or "").strip()
        if not raw_txt:
            return False, "សូមផ្ញើអត្ថបទ រូបភាព PDF ឬ Word ដែលចង់ឱ្យអាន។"
        if summarize and keys:
            prompt = (
                "សូមសង្ខេបខ្លឹមសារសំខាន់ៗនៃអត្ថបទខាងក្រោម ជាប្រយោគធម្មជាតិរលូនសម្រាប់អានជាសម្លេង "
                "(រក្សាភាសាដើម គ្មាន Markdown `#`/`*` និងគ្មានពាក្យណែនាំក្រៅសាច់រឿង)៖\n\n"
                + raw_txt[:24000]
            )
            ok, res = _call_gemini_extract(prompt, keys)
            if ok and res and "NO_TEXT_FOUND" not in res:
                return True, res
        return True, raw_txt

    fname = (filename or "").strip()
    ext = os.path.splitext(fname)[1].lower()
    mime = (mime_type or "").strip().lower()

    # 2. Legacy Word `.doc` polite notice
    if ext == ".doc" or mime == "application/msword":
        return (
            False,
            "📄 ឯកសារ `.doc` (Word ជំនាន់ចាស់) មិនអាចអានផ្ទាល់បានទេ។ "
            "សូម **Save As** ជា **`.docx`** ឬ **`.pdf`** រួចផ្ញើមក Bot ម្ដងទៀតដើម្បីឱ្យអានជាសម្លេងណា! 😊",
        )

    # 3. Plain text / Markdown (`.txt`, `.md`)
    if ext in READABLE_TEXT_EXTS or mime in ("text/plain", "text/markdown"):
        try:
            decoded = file_bytes.decode("utf-8-sig")
        except Exception:
            decoded = file_bytes.decode("utf-8", errors="replace")
        decoded = decoded.strip()
        if not decoded:
            return False, "ឯកសារអត្ថបទនេះទទេ គ្មានខ្លឹមសារសម្រាប់អានទេ។"
        if summarize and keys:
            prompt = _build_extraction_prompt("ឯកសារអត្ថបទ", summarize=True, page_spec=page_spec) + "\n\n" + decoded[:28000]
            ok, res = call_gemini_with_fallback(prompt, keys)
            if ok and res and "NO_TEXT_FOUND" not in res:
                return True, res
        return True, decoded

    # 4. Word `.docx` (offline direct extraction via `python-docx`; Gemini ONLY when `summarize` requested)
    if ext == ".docx" or mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        ok_docx, docx_text = _extract_docx_text(file_bytes)
        if not ok_docx:
            return False, docx_text
        if summarize and keys:
            prompt = _build_extraction_prompt("ឯកសារ Word", summarize=True, page_spec=page_spec) + "\n\n" + docx_text[:28000]
            ok_sum, res_sum = call_gemini_with_fallback(prompt, keys)
            if ok_sum and res_sum and "NO_TEXT_FOUND" not in res_sum:
                return True, res_sum
        return True, docx_text

    # 5. PDF (`.pdf`) — Step 1: Multi-model Gemini Multimodal PDF (<15MB) for 100% Khmer Unicode; Step 2: Offline pypdf fallback
    if ext == ".pdf" or mime == "application/pdf":
        if len(file_bytes) < MAX_GEMINI_PDF_BYTES and keys:
            prompt = _build_extraction_prompt("ឯកសារ PDF", summarize=summarize, page_spec=page_spec)
            ok_pdf, res_pdf = call_gemini_with_fallback(
                prompt,
                keys,
                file_bytes=file_bytes,
                mime_type="application/pdf",
                timeout_seconds=18,
            )
            if ok_pdf and res_pdf:
                if "NO_TEXT_FOUND" in res_pdf and len(res_pdf) < 40:
                    return False, "រកមិនឃើញអត្ថបទដែលអាចអានបាននៅក្នុងឯកសារ PDF នេះទេ។"
                return True, res_pdf

        # Step 2 (Offline Fallback): extract via pypdf automatically if Gemini models hit 503/429 or PDF >= 15MB
        fallback_txt = _extract_pdf_with_pypdf(file_bytes, page_spec=page_spec)
        if fallback_txt:
            print(f"[VoiceReader PDF] Used offline pypdf fallback ({len(fallback_txt)} chars)")
            if summarize and keys:
                prompt = _build_extraction_prompt("ឯកសារ PDF", summarize=True, page_spec="") + "\n\n" + fallback_txt[:28000]
                ok_sum, res_sum = call_gemini_with_fallback(prompt, keys)
                if ok_sum and res_sum and "NO_TEXT_FOUND" not in res_sum:
                    return True, res_sum
            return True, fallback_txt
        return False, BUSY_ERROR_MESSAGE_KH

    # 6. Image (`photo` or `image/*` document)
    if mime.startswith("image/") or ext in READABLE_IMAGE_EXTS:
        img_mime = mime if mime.startswith("image/") else (
            "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
        )
        prompt = _build_extraction_prompt("រូបភាព", summarize=summarize, page_spec=page_spec)
        ok_img, res_img = call_gemini_with_fallback(
            prompt,
            keys,
            file_bytes=file_bytes,
            mime_type=img_mime,
            timeout_seconds=18,
        )
        if not ok_img:
            return False, BUSY_ERROR_MESSAGE_KH
        if "NO_TEXT_FOUND" in res_img and len(res_img) < 40:
            return False, "រកមិនឃើញអត្ថបទនៅក្នុងរូបភាពនេះទេ។"
        return True, res_img

    return False, "ប្រភេទឯកសារនេះមិនទាន់គាំទ្រសម្រាប់ការអានជាសម្លេងទេ (គាំទ្រ រូបភាព, PDF, .docx, .txt, .md)។"


def clean_text_for_tts(text: str) -> str:
    """
    Cleans extracted text so Edge-TTS narrates smoothly like a real human:
    removes URLs, Markdown symbols (`**`, `##`, `` ` ``), repeated separator lines (`---`, `===`),
    stray bullet symbols, emojis, and excess whitespace.
    """
    s = (text or "").replace("\u00a0", " ").replace("\r\n", "\n").replace("\r", "\n")
    s = _URL_RE.sub(" ", s)
    s = re.sub(r"```[\s\S]*?```", " ", s)
    s = re.sub(r"(?m)^[ \t]*[-=*_~]{3,}[ \t]*$", "\n", s)
    s = re.sub(r"(?m)^[ \t]*#{1,6}\s+", "", s)
    s = re.sub(r"(?m)^[ \t]*[•●▪▸►\-*+]\s+", "", s)
    s = s.replace("**", "").replace("__", "").replace("`", "").replace("~", "")
    s = re.sub(r"(?<!\w)\*(?!\s)|(?<!\s)\*(?!\w)", "", s)
    s = _EMOJI_RE.sub(" ", s)
    s = re.sub(r"[|<>^\\]+", " ", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{2,}", "\n", s)
    return s.strip()


def detect_tts_language_and_voice(text: str, gender: str = "male") -> Tuple[str, str]:
    """
    Auto-detects the dominant language of `text` and returns `(lang_code, edge_tts_voice_name)`
    matching requested gender (`male` default, `female` when requested).
    """
    sample = (text or "")[:4000]
    voice_map = FEMALE_NEURAL_VOICES if (gender or "").strip().lower() == "female" else MALE_NEURAL_VOICES

    kh_cnt = len(_KHMER_RE.findall(sample))
    zh_cnt = len(_CHINESE_RE.findall(sample))
    ja_cnt = len(_JAPANESE_RE.findall(sample))
    ko_cnt = len(_KOREAN_RE.findall(sample))
    th_cnt = len(_THAI_RE.findall(sample))

    if kh_cnt >= 4 or (kh_cnt > 0 and kh_cnt >= max(zh_cnt, ja_cnt, ko_cnt, th_cnt)):
        lang = "km"
    elif ja_cnt >= 3:
        lang = "ja"
    elif ko_cnt >= 3:
        lang = "ko"
    elif zh_cnt >= 3:
        lang = "zh"
    elif th_cnt >= 4:
        lang = "th"
    elif len(_VIETNAMESE_RE.findall(sample)) >= 3:
        lang = "vi"
    elif len(_FRENCH_HINT_RE.findall(sample)) >= 3:
        lang = "fr"
    else:
        lang = "en"

    return lang, voice_map.get(lang, voice_map["km"])


def split_text_for_voice_chunks(
    text: str,
    max_chars: int = DEFAULT_CHUNK_MAX_CHARS,
    max_chunks: int = DEFAULT_MAX_VOICE_PARTS,
) -> Tuple[List[str], bool]:
    """
    Splits long text cleanly on natural sentence boundaries (`។`, `.`, `?`, `!`, `\\n`) into parts
    of ~`max_chars` (default 1,800), capped at `max_chunks` (default 5) to stay within Vercel timeout.
    Returns `(chunks, was_truncated)`.
    """
    clean = (text or "").strip()
    if not clean:
        return [], False
    if len(clean) <= max_chars:
        return [clean], False

    segments = [seg.strip() for seg in re.split(r"(?<=[។.?!\n])\s+", clean) if seg.strip()]
    chunks: List[str] = []
    cur = ""
    truncated = False

    def _flush_segment(seg: str) -> bool:
        nonlocal cur, truncated
        if not seg:
            return True
        # Split oversized single segment without punctuation at whitespace/safe boundary
        while len(seg) > max_chars:
            cut = seg.rfind(" ", 0, max_chars + 1)
            if cut < max_chars // 2:
                cut = max_chars
            part_piece = seg[:cut].strip()
            seg = seg[cut:].strip()
            if cur:
                chunks.append(cur)
                cur = ""
                if len(chunks) >= max_chunks:
                    truncated = True
                    return False
            if part_piece:
                chunks.append(part_piece)
                if len(chunks) >= max_chunks:
                    truncated = True
                    return False

        if not cur:
            cur = seg
        elif len(cur) + 1 + len(seg) <= max_chars:
            cur = f"{cur} {seg}"
        else:
            chunks.append(cur)
            cur = seg
            if len(chunks) >= max_chunks:
                cur = ""
                truncated = True
                return False
        return True

    for idx, seg in enumerate(segments):
        if not _flush_segment(seg):
            if idx < len(segments) - 1:
                truncated = True
            break

    if cur and len(chunks) < max_chunks:
        chunks.append(cur)
    elif cur:
        truncated = True

    return chunks, truncated


async def _synthesize_chunks_async(chunks: List[str], voice_name: str) -> List[bytes]:
    import edge_tts

    audio_parts: List[bytes] = []
    for idx, chunk in enumerate(chunks, start=1):
        fd, mp3_path = tempfile.mkstemp(prefix=f"vread_p{idx}_", suffix=".mp3")
        os.close(fd)
        try:
            comm = edge_tts.Communicate(chunk, voice_name)
            await comm.save(mp3_path)
            if os.path.isfile(mp3_path) and os.path.getsize(mp3_path) > 256:
                with open(mp3_path, "rb") as f:
                    audio_parts.append(f.read())
        finally:
            try:
                if os.path.exists(mp3_path):
                    os.remove(mp3_path)
            except Exception:
                pass
    return audio_parts


def synthesize_voice_chunks(
    text: str,
    gender: str = "male",
    max_chars: int = DEFAULT_CHUNK_MAX_CHARS,
    max_chunks: int = DEFAULT_MAX_VOICE_PARTS,
) -> Dict[str, Any]:
    """
    Cleans text, detects language & neural voice, splits into sentence-aligned chunks,
    and synthesizes MP3 bytes directly via `edge-tts` (zero `ffmpeg`, guaranteed `/tmp` cleanup).
    """
    cleaned = clean_text_for_tts(text)
    if not cleaned:
        return {"ok": False, "error": "គ្មានអត្ថបទដែលអាចអានជាសម្លេងបានទេ។"}

    lang_code, voice_name = detect_tts_language_and_voice(cleaned, gender=gender)
    chunks, truncated = split_text_for_voice_chunks(cleaned, max_chars=max_chars, max_chunks=max_chunks)
    if not chunks:
        return {"ok": False, "error": "មិនអាចបំបែកអត្ថបទសម្រាប់អានបានទេ។"}

    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            # Fallback if called inside an already-running event loop
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=1) as pool:
                mp3_list = pool.submit(asyncio.run, _synthesize_chunks_async(chunks, voice_name)).result(timeout=45)
        else:
            mp3_list = asyncio.run(_synthesize_chunks_async(chunks, voice_name))
    except Exception as e:
        print(f"[VoiceReader TTS Error] {e}")
        return {"ok": False, "error": "ប្រព័ន្ធបង្កើតសម្លេងកំពុងមមាញឹកមួយភ្លែត សូមព្យាយាមម្ដងទៀតនៅបន្តិចទៀត។"}

    if not mp3_list:
        return {"ok": False, "error": "ប្រព័ន្ធ edge-tts មិនអាចបង្កើតឯកសារសម្លេងបានទេ។"}

    return {
        "ok": True,
        "lang": lang_code,
        "voice": voice_name,
        "chunks_bytes": mp3_list,
        "total_parts": len(mp3_list),
        "truncated": truncated,
        "clean_text": cleaned,
    }


def dispatch_read_aloud_request(
    bot: Any,
    chat_id: int,
    message_id: Any,
    instruction_text: str = "",
    photo: Any = None,
    document: Optional[Dict[str, Any]] = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    End-to-end Telegram Bot handler for Image / PDF / Word / Text-to-Voice Reading.
    Supports:
    - Photo or Document (`.pdf`, `.docx`, `.txt`, `.md`, image) with read-aloud caption
    - Reply message (`អាន`, `read`, `/read`, `/voice`) pointing to a Photo, Document, or Text
    - Direct `/read <text>` or `/voice <text>` command.
    """
    opts = parse_read_aloud_options(instruction_text)
    target_photo = photo
    target_doc = document if is_readable_document(document) else None
    replied_text = ""

    if not target_photo and not target_doc and isinstance(reply_to_msg, dict) and reply_to_msg:
        if reply_to_msg.get("photo"):
            target_photo = reply_to_msg.get("photo")
        elif is_readable_document(reply_to_msg.get("document")):
            target_doc = reply_to_msg.get("document")
        else:
            replied_text = (reply_to_msg.get("text") or reply_to_msg.get("caption") or "").strip()

    direct_text = opts["direct_text"] or replied_text

    if not target_photo and not target_doc and not direct_text:
        bot.send_message(
            chat_id,
            "🔊 *មុខងារអានអត្ថបទ / រូបភាព / PDF / Word ជាសម្លេង:*\n\n"
            "• ផ្ញើ **រូបភាព**, **PDF**, **Word (`.docx`)**, ឬ **`.txt`** ភ្ជាប់ Caption ពាក្យ `អាន` / `អានសង្ខេប` / `អាន ទំព័រទី ២` / `អាន ស្រី`\n"
            "• ឬ **Reply** លើរូបភាព/ឯកសារ/សារ ដោយវាយ `អាន` ឬ `/read`\n"
            "• ឬវាយ `/read <អត្ថបទដែលចង់ឱ្យអាន>` ផ្ទាល់!",
            reply_to_message_id=message_id,
        )
        return True

    bot.send_chat_action(chat_id, "record_voice")

    file_bytes: Optional[bytes] = None
    filename = ""
    mime_type = ""
    display_title = "អត្ថបទសម្លេង"

    if target_doc:
        file_size = int(target_doc.get("file_size") or 0)
        filename = str(target_doc.get("file_name") or "document").strip()
        mime_type = str(target_doc.get("mime_type") or "").strip()
        display_title = os.path.splitext(filename)[0] or filename
        if file_size > MAX_TELEGRAM_DOWNLOAD_BYTES:
            bot.send_message(
                chat_id,
                "⚠️ ឯកសារនេះមានទំហំធំលើស 20MB (លើសកំហិតទាញយករបស់ Telegram Bot)។ សូមបង្រួមទំហំ ឬបំបែកជាឯកសារតូចជាងនេះ។",
                reply_to_message_id=message_id,
            )
            return True
        file_bytes = bot.get_file_bytes(target_doc.get("file_id", ""))
        if not file_bytes:
            bot.send_message(
                chat_id,
                "❌ មិនអាចទាញយកឯកសារពី Telegram បានទេ សូមព្យាយាមផ្ញើម្ដងទៀត។",
                reply_to_message_id=message_id,
            )
            return True
    elif target_photo:
        best_photo = target_photo[-1] if isinstance(target_photo, list) else target_photo
        filename = "image.jpg"
        mime_type = "image/jpeg"
        display_title = "អត្ថបទពីរូបភាព"
        file_bytes = bot.get_file_bytes(best_photo.get("file_id", ""))
        if not file_bytes:
            bot.send_message(
                chat_id,
                "❌ មិនអាចទាញយករូបភាពពី Telegram បានទេ សូមព្យាយាមផ្ញើម្ដងទៀត។",
                reply_to_message_id=message_id,
            )
            return True
    else:
        display_title = "អានអត្ថបទជាសម្លេង"

    solver_keys = list(getattr(getattr(bot, "solver", None), "api_keys", None) or [])
    ok_ext, extracted_or_err = extract_readable_text(
        file_bytes=file_bytes,
        filename=filename,
        mime_type=mime_type,
        instruction=instruction_text,
        direct_text=direct_text,
        api_keys=solver_keys,
    )
    if not ok_ext:
        err_msg = (extracted_or_err or BUSY_ERROR_MESSAGE_KH).strip()
        if not err_msg.startswith(("⚠️", "❌", "📄")):
            err_msg = f"⚠️ {err_msg}"
        bot.send_message(chat_id, err_msg, reply_to_message_id=message_id)
        return True

    bot.send_chat_action(chat_id, "record_voice")
    synth = synthesize_voice_chunks(
        extracted_or_err,
        gender=opts["gender"],
        max_chars=DEFAULT_CHUNK_MAX_CHARS,
        max_chunks=DEFAULT_MAX_VOICE_PARTS,
    )
    if not synth.get("ok"):
        bot.send_message(
            chat_id,
            f"⚠️ មិនអាចបម្លែងអត្ថបទជាសម្លេងបានទេ៖ {synth.get('error', 'Unknown error')}",
            reply_to_message_id=message_id,
        )
        return True

    mp3_parts: List[bytes] = synth["chunks_bytes"]
    total_parts = int(synth["total_parts"])
    truncated = bool(synth["truncated"])
    voice_label = "ស្រី" if opts["gender"] == "female" else "ប្រុស"
    safe_base = re.sub(r"[^\w\-. ]+", "_", display_title).strip("_ ")[:48] or "voice_read"

    sent_any = False
    for idx, mp3_bytes in enumerate(mp3_parts, start=1):
        part_caption = (
            f"🔊 ភាគទី {idx}/{total_parts} — {display_title} (សម្លេង{voice_label})"
            if total_parts > 1
            else f"🔊 {display_title} (សម្លេង{voice_label})"
        )
        if idx == total_parts and truncated:
            part_caption += "\n📌 អត្ថបទវែងខ្លាំង ប្រព័ន្ធបានអានត្រឹម ៥ ភាគដំបូង (អាចបញ្ជាក់ `ទំព័រទី X` ឬ `អានសង្ខេប` បន្ថែម)។"

        rep_id = message_id if idx == 1 else None
        if total_parts == 1 and not target_doc:
            ok_send = bot.send_voice(
                chat_id,
                mp3_bytes,
                caption=part_caption,
                reply_to_message_id=rep_id,
                filename=f"{safe_base}.mp3",
                mime_type="audio/mpeg",
            )
            if not ok_send:
                ok_send = bot.send_audio(
                    chat_id,
                    mp3_bytes,
                    filename=f"{safe_base}.mp3",
                    mime_type="audio/mpeg",
                    caption=part_caption,
                    reply_to_message_id=rep_id,
                    title=display_title,
                )
        else:
            ok_send = bot.send_audio(
                chat_id,
                mp3_bytes,
                filename=f"{safe_base}_part{idx}.mp3",
                mime_type="audio/mpeg",
                caption=part_caption,
                reply_to_message_id=rep_id,
                title=f"{display_title} ({idx}/{total_parts})" if total_parts > 1 else display_title,
            )
        if ok_send:
            sent_any = True

    if not sent_any:
        bot.send_message(
            chat_id,
            "❌ មិនអាចផ្ញើឯកសារសម្លេងទៅ Telegram បានទេ សូមសាកល្បងម្ដងទៀត។",
            reply_to_message_id=message_id,
        )
    return True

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

try:
    from http_client import http_post as _SHARED_HTTP_POST
except Exception:
    _SHARED_HTTP_POST = None  # type: ignore

MAX_GEMINI_PDF_BYTES = 15 * 1024 * 1024  # 15 MB limit for Gemini inline multimodal PDF
MAX_TELEGRAM_DOWNLOAD_BYTES = 20 * 1024 * 1024  # 20 MB Telegram Bot API limit
DEFAULT_CHUNK_MAX_CHARS = 1800
DEFAULT_MAX_VOICE_PARTS = 5
DEFAULT_GEMINI_TIMEOUT_SECONDS = 25
GEMINI_TOTAL_BUDGET_SECONDS = 42.0
EDGE_TTS_MAX_RETRIES = 2  # 1 initial attempt + 2 retries = 3 total attempts before gTTS fallback

BUSY_ERROR_MESSAGE_KH = (
    "សូមអភ័យទោស ប្រព័ន្ធអានអត្ថបទកំពុងមមាញឹកខ្លាំងមួយភ្លែត "
    "សូមព្យាយាមផ្ញើម្ដងទៀតនៅបន្តិចទៀត។"
)

# Working models synced with `gemini_solver.py` (excluding deprecated 404 models like gemini-2.0-flash)
DEPRECATED_404_MODELS = {
    "gemini-1.5-flash-8b",
    "gemini-1.5-flash",
    "gemini-1.5-pro",
    "gemini-2.0-flash",
}

try:
    from model_config import (
        get_fast_models as _mc_get_fast_models,
        is_lite_model as _mc_is_lite_model,
    )
except ImportError:
    def _mc_get_fast_models():
        return (
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
            "gemini-3-flash-preview",
            "gemini-3.1-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-flash-latest",
        )
    def _mc_is_lite_model(model_name: str) -> bool:
        low = (model_name or "").strip().lower()
        return ("-lite" in low) or low.endswith("lite")

GEMINI_READER_MODELS: List[str] = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
]

GTTS_LANG_MAP: Dict[str, str] = {
    "km": "km",
    "en": "en",
    "zh": "zh-CN",
    "ja": "ja",
    "ko": "ko",
    "fr": "fr",
    "vi": "vi",
    "th": "th",
}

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


def _sanitize_diag_reason(reason: str, max_len: int = 80) -> str:
    """
    Produces a compact, single-line diagnostic reason (<= 80 chars) guaranteed free of raw JSON,
    newlines, or API key secrets.
    """
    txt = str(reason or "").strip()
    if not txt:
        return "unknown error"
    # Mask any Google API keys or bearer tokens
    txt = re.sub(r"AIza[0-9A-Za-z_\-]{10,}", "AIza***", txt)
    txt = re.sub(r"key=[^&\s]+", "key=***", txt, flags=re.IGNORECASE)
    # Strip raw JSON objects/arrays if accidentally passed
    if "{" in txt and "}" in txt:
        txt = re.sub(r"\{[\s\S]*\}", "", txt).strip() or "API error"
    txt = " ".join(txt.split()).strip(" -|:,;")
    if not txt:
        txt = "service unavailable"
    if len(txt) > max_len:
        txt = txt[: max_len - 1].rstrip() + "…"
    return txt


def format_voice_reader_error(
    stage: str,
    reason: str,
    headline: str = BUSY_ERROR_MESSAGE_KH,
) -> str:
    """
    Formats a polite Khmer user-facing error message with a single concise diagnostic line:
    `📌 កូដពិនិត្យ: [ដំណាក់កាល: DOWNLOAD / OCR / TTS | មូលហេតុខ្លី <= 80 តួអក្សរ]`
    """
    clean_head = (headline or BUSY_ERROR_MESSAGE_KH).strip()
    if not clean_head.startswith(("⚠️", "❌", "📄")):
        clean_head = f"⚠️ {clean_head}"
    clean_stage = (stage or "OCR").strip().upper()
    short_reason = _sanitize_diag_reason(reason, max_len=80)
    return f"{clean_head}\n📌 កូដពិនិត្យ: [ដំណាក់កាល: {clean_stage} | {short_reason}]"


def _post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any], timeout: float) -> Any:
    """Uses the same pooled `http_post` client as `gemini_solver.py` with `requests.post` fallback."""
    if _SHARED_HTTP_POST is not None:
        return _SHARED_HTTP_POST(url, headers=headers, json=payload, timeout=timeout)
    return requests.post(url, headers=headers, json=payload, timeout=timeout)


def _mark_solver_key_cooldown(api_key: str, status_code: Optional[int] = 429, error_text: str = "") -> None:
    try:
        import gemini_key_manager as _gkm
        secs = _gkm.report_key_error(api_key, status_code=status_code, error_text=error_text)
        if secs <= 0:
            _gkm.mark_key_cooldown(api_key)
        return
    except Exception:
        pass
    try:
        from gemini_solver import mark_key_cooldown
        mark_key_cooldown(api_key)
    except Exception:
        pass


def _collect_gemini_api_keys(
    explicit_keys: Optional[List[str]] = None,
    solver: Optional[Any] = None,
) -> List[str]:
    """
    Reuses the exact working API Key Pool and healthy-key ordering from `gemini_solver.py`
    (`GEMINI_API_KEYS`, `GEMINI_API_KEY`, `bot.solver._ordered_api_keys()`, plus fallbacks).
    """
    keys: List[str] = []
    seen = set()

    def _add(k: str) -> None:
        clean = (k or "").strip().strip('"').strip("'")
        if clean and clean not in seen:
            seen.add(clean)
            keys.append(clean)

    # 1. Reuse active solver's healthy round-robin ordered keys first
    if solver is not None:
        ordered_fn = getattr(solver, "_ordered_api_keys", None)
        if callable(ordered_fn):
            try:
                for k in ordered_fn() or []:
                    _add(str(k))
            except Exception:
                pass
        for k in getattr(solver, "api_keys", None) or []:
            _add(str(k))
        if getattr(solver, "api_key", None):
            _add(str(solver.api_key))

    # 2. Explicit keys passed by caller
    for k in explicit_keys or []:
        _add(k)

    # 3. `gemini_solver.get_gemini_api_keys()` (exact same env parsing as working bot)
    try:
        from gemini_solver import get_gemini_api_keys
        for k in get_gemini_api_keys() or []:
            _add(k)
    except Exception:
        pass

    # 4. Direct environment fallbacks
    for env_name in ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            for part in re.split(r"[,\s]+", val):
                _add(part)
    for idx in range(1, 12):
        val = (os.environ.get(f"GEMINI_API_KEY_{idx}") or "").strip()
        if val:
            _add(val)

    # Apply shared Round-Robin + Cooldown ordering from `gemini_key_manager` so healthy keys go first
    try:
        import gemini_key_manager as _gkm
        for k in _gkm.get_all_gemini_keys() or []:
            _add(k)
        return _gkm.filter_healthy_keys(keys, advance_rotation=True)
    except Exception:
        pass

    try:
        from gemini_solver import filter_healthy_keys
        return filter_healthy_keys(keys)
    except Exception:
        return keys


def _resolve_reader_models(
    solver: Optional[Any] = None,
    preferred_models: Optional[List[str]] = None,
) -> List[str]:
    """
    Builds ordered candidate model list placing the working model from `gemini_solver.py` first,
    followed by `gemini-2.5-flash`, `gemini-2.5-flash-lite`, `gemini-3-flash-preview`,
    `gemini-3.1-flash-lite`, `gemini-flash-lite-latest`, `gemini-flash-latest`.
    """
    ordered: List[str] = []
    seen = set()

    def _add(m: Optional[str]) -> None:
        clean = (m or "").strip()
        if clean and clean not in seen and clean not in DEPRECATED_404_MODELS:
            seen.add(clean)
            ordered.append(clean)

    # 1. Working model(s) from active solver instance (`gemini_solver.py`)
    if solver is not None:
        _add(getattr(solver, "last_model_used", None))
        _add(getattr(solver, "primary_model", None))
    else:
        try:
            from gemini_solver import FLASH_MODEL, FLASH_LITE_MODEL
            _add(FLASH_MODEL)
            _add(FLASH_LITE_MODEL)
        except Exception:
            pass

    # 2. Caller-provided preferred models
    for m in preferred_models or []:
        _add(m)

    # 3. Standard resilient fallback list
    for m in GEMINI_READER_MODELS:
        _add(m)

    return ordered


def _short_model_tag(model_name: str) -> str:
    return (
        model_name.replace("gemini-", "")
        .replace("-preview", "")
        .replace("flash-lite", "lite")
    )


def call_gemini_with_fallback(
    prompt: str,
    api_keys: List[str],
    file_bytes: Optional[bytes] = None,
    mime_type: Optional[str] = None,
    timeout_seconds: int = DEFAULT_GEMINI_TIMEOUT_SECONDS,
    solver: Optional[Any] = None,
    models: Optional[List[str]] = None,
) -> Tuple[bool, str, str]:
    """
    Multi-Model + Multi-Key Gemini Vision/PDF/Text Fallback Caller reusing `gemini_solver.py`'s
    exact REST protocol (`http_post`, `x-goog-api-key` header, `inline_data`, `thinkingBudget=0`
    on `gemini-2.5-flash`, shared 60s key cooldown, and immediate key/model failover).

    Returns `(ok, extracted_text_or_empty, short_diag_reason)`.
    NEVER returns raw JSON errors for end users.
    """
    ordered_keys = _collect_gemini_api_keys(explicit_keys=api_keys, solver=solver)
    if not ordered_keys:
        print("[VoiceReader Gemini] No GEMINI_API_KEY / GEMINI_API_KEYS configured.")
        return False, "", "No GEMINI_API_KEY configured"

    models_to_try = _resolve_reader_models(solver=solver, preferred_models=models)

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

    base_payload: Dict[str, Any] = {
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

    diag_notes: List[str] = []
    started_at = time.monotonic()

    for model_name in models_to_try:
        elapsed = time.monotonic() - started_at
        if elapsed >= GEMINI_TOTAL_BUDGET_SECONDS:
            diag_notes.append(f"budget>{int(GEMINI_TOTAL_BUDGET_SECONDS)}s")
            print(f"[VoiceReader Gemini] Budget reached ({elapsed:.1f}s), stopping model loop.")
            break

        # Mirror `gemini_solver.py`: disable thinking on gemini-2.5-flash for 1-3s OCR speed
        model_payload = dict(base_payload)
        gen_cfg = dict(base_payload["generationConfig"])
        if model_name == "gemini-2.5-flash" and not _mc_is_lite_model(model_name):
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        model_payload["generationConfig"] = gen_cfg

        # Cap per-request timeout so we never overshoot Vercel's 60s function limit
        remaining = max(6.0, GEMINI_TOTAL_BUDGET_SECONDS - elapsed)
        req_timeout = min(float(timeout_seconds), remaining)
        m_tag = _short_model_tag(model_name)
        model_last_code = ""

        for k_idx, active_key in enumerate(ordered_keys):
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent?key={active_key}"
            )
            headers = {
                "Content-Type": "application/json; charset=utf-8",
                "x-goog-api-key": active_key,
            }
            cur_payload = dict(model_payload)

            try:
                resp = _post_json(url, headers=headers, payload=cur_payload, timeout=req_timeout)

                # Strip thinkingConfig and immediately retry if HTTP 400 rejects it
                if resp.status_code == 400 and "thinkingConfig" in cur_payload.get("generationConfig", {}):
                    no_think = dict(cur_payload)
                    nt_cfg = dict(cur_payload["generationConfig"])
                    nt_cfg.pop("thinkingConfig", None)
                    no_think["generationConfig"] = nt_cfg
                    cur_payload = no_think
                    resp = _post_json(url, headers=headers, payload=cur_payload, timeout=req_timeout)

                status = resp.status_code
                if status == 200:
                    resp.encoding = "utf-8"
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
                            print(
                                f"[VoiceReader Gemini] Success via {model_name} "
                                f"(key #{k_idx + 1}, {len(extracted)} chars)"
                            )
                            return True, extracted, f"OK:{m_tag}"
                    finish_reason = (cands[0].get("finishReason") if cands else None) or "EMPTY"
                    print(f"[VoiceReader Gemini] {model_name} (key #{k_idx + 1}) empty output ({finish_reason})")
                    model_last_code = str(finish_reason)
                    break

                snippet = " ".join((resp.text or "").split())[:220]
                print(f"[VoiceReader Gemini] {model_name} (key #{k_idx + 1}) HTTP {status}: {snippet}")

                if "API_KEY_INVALID" in (resp.text or "") or "API key not valid" in (resp.text or ""):
                    _mark_solver_key_cooldown(active_key, status_code=403, error_text=resp.text or "")
                    model_last_code = "INVALID_KEY"
                    if k_idx < len(ordered_keys) - 1:
                        continue
                    break

                if status == 404:
                    # Model unavailable -> skip immediately with zero sleep
                    model_last_code = "404"
                    break

                if status in (429, 503):
                    _mark_solver_key_cooldown(active_key, status_code=status, error_text=resp.text or "")
                    model_last_code = str(status)
                    # Rotate to next API key immediately before switching model
                    if k_idx < len(ordered_keys) - 1:
                        continue
                    break

                if status in (401, 403):
                    _mark_solver_key_cooldown(active_key, status_code=status, error_text=resp.text or "")
                    model_last_code = str(status)
                    if k_idx < len(ordered_keys) - 1:
                        continue
                    break

                if status in (500, 504):
                    model_last_code = str(status)
                    break

                model_last_code = f"HTTP{status}"
                break

            except requests.exceptions.Timeout:
                print(f"[VoiceReader Gemini] {model_name} (key #{k_idx + 1}) timeout ({req_timeout:.0f}s)")
                model_last_code = f"timeout{int(req_timeout)}s"
                break
            except Exception as e:
                print(f"[VoiceReader Gemini] {model_name} (key #{k_idx + 1}) {type(e).__name__}: {e}")
                model_last_code = type(e).__name__
                break

        if model_last_code:
            diag_notes.append(f"{m_tag}:{model_last_code}")

    short_diag = _sanitize_diag_reason(", ".join(diag_notes) or "all Gemini models failed", max_len=80)
    print(f"[VoiceReader Gemini] All fallback models exhausted ({short_diag})")
    return False, "", short_diag


def _call_gemini_extract(
    prompt: str,
    api_keys: List[str],
    file_bytes: Optional[bytes] = None,
    mime_type: Optional[str] = None,
    timeout_seconds: int = DEFAULT_GEMINI_TIMEOUT_SECONDS,
    solver: Optional[Any] = None,
) -> Tuple[bool, str]:
    """Backwards-compatible 2-tuple wrapper delegating to `call_gemini_with_fallback`."""
    ok, text, diag = call_gemini_with_fallback(
        prompt=prompt,
        api_keys=api_keys,
        file_bytes=file_bytes,
        mime_type=mime_type,
        timeout_seconds=timeout_seconds,
        solver=solver,
    )
    return (True, text) if ok else (False, diag)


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
    solver: Optional[Any] = None,
) -> Tuple[bool, str]:
    """
    High-accuracy text extractor across Photos, PDFs (Gemini Multimodal first -> pypdf fallback),
    Word `.docx` (`python-docx`), `.txt`/`.md`, and direct user text.
    """
    opts = parse_read_aloud_options(instruction)
    summarize = opts["summarize"]
    page_spec = opts["page_spec"]
    keys = _collect_gemini_api_keys(explicit_keys=api_keys, solver=solver)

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
            ok, res, _diag = call_gemini_with_fallback(
                prompt,
                keys,
                timeout_seconds=DEFAULT_GEMINI_TIMEOUT_SECONDS,
                solver=solver,
            )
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

    # 3. Plain text / Markdown (`.txt`, `.md`) — offline direct read (Gemini ONLY when summarize requested)
    if ext in READABLE_TEXT_EXTS or mime in ("text/plain", "text/markdown"):
        try:
            decoded = file_bytes.decode("utf-8-sig")
        except Exception:
            decoded = file_bytes.decode("utf-8", errors="replace")
        decoded = decoded.strip()
        if not decoded:
            return False, format_voice_reader_error("OCR", "empty text file", "ឯកសារអត្ថបទនេះទទេ គ្មានខ្លឹមសារសម្រាប់អានទេ។")
        if summarize and keys:
            prompt = _build_extraction_prompt("ឯកសារអត្ថបទ", summarize=True, page_spec=page_spec) + "\n\n" + decoded[:28000]
            ok, res, _diag = call_gemini_with_fallback(
                prompt,
                keys,
                timeout_seconds=DEFAULT_GEMINI_TIMEOUT_SECONDS,
                solver=solver,
            )
            if ok and res and "NO_TEXT_FOUND" not in res:
                return True, res
        return True, decoded

    # 4. Word `.docx` (offline direct extraction via `python-docx`; Gemini ONLY when `summarize` requested)
    if ext == ".docx" or mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        ok_docx, docx_text = _extract_docx_text(file_bytes)
        if not ok_docx:
            return False, format_voice_reader_error("OCR", "docx parse failed", docx_text)
        if summarize and keys:
            prompt = _build_extraction_prompt("ឯកសារ Word", summarize=True, page_spec=page_spec) + "\n\n" + docx_text[:28000]
            ok_sum, res_sum, _diag = call_gemini_with_fallback(
                prompt,
                keys,
                timeout_seconds=DEFAULT_GEMINI_TIMEOUT_SECONDS,
                solver=solver,
            )
            if ok_sum and res_sum and "NO_TEXT_FOUND" not in res_sum:
                return True, res_sum
        return True, docx_text

    # 5. PDF (`.pdf`) — Step 1: Multi-model Gemini Multimodal PDF (<15MB) for 100% Khmer Unicode; Step 2: Offline pypdf fallback
    if ext == ".pdf" or mime == "application/pdf":
        pdf_diag = "PDF >= 15MB" if len(file_bytes) >= MAX_GEMINI_PDF_BYTES else "No GEMINI_API_KEY"
        if len(file_bytes) < MAX_GEMINI_PDF_BYTES and keys:
            prompt = _build_extraction_prompt("ឯកសារ PDF", summarize=summarize, page_spec=page_spec)
            ok_pdf, res_pdf, pdf_diag = call_gemini_with_fallback(
                prompt,
                keys,
                file_bytes=file_bytes,
                mime_type="application/pdf",
                timeout_seconds=DEFAULT_GEMINI_TIMEOUT_SECONDS,
                solver=solver,
            )
            if ok_pdf and res_pdf:
                if "NO_TEXT_FOUND" in res_pdf and len(res_pdf) < 40:
                    return False, format_voice_reader_error(
                        "OCR",
                        "NO_TEXT_FOUND in PDF",
                        "រកមិនឃើញអត្ថបទដែលអាចអានបាននៅក្នុងឯកសារ PDF នេះទេ។",
                    )
                return True, res_pdf

        # Step 2 (Offline Fallback): extract via pypdf automatically if Gemini models fail or PDF >= 15MB
        fallback_txt = _extract_pdf_with_pypdf(file_bytes, page_spec=page_spec)
        if fallback_txt:
            print(f"[VoiceReader PDF] Used offline pypdf fallback ({len(fallback_txt)} chars)")
            if summarize and keys:
                prompt = _build_extraction_prompt("ឯកសារ PDF", summarize=True, page_spec="") + "\n\n" + fallback_txt[:28000]
                ok_sum, res_sum, _diag = call_gemini_with_fallback(
                    prompt,
                    keys,
                    timeout_seconds=DEFAULT_GEMINI_TIMEOUT_SECONDS,
                    solver=solver,
                )
                if ok_sum and res_sum and "NO_TEXT_FOUND" not in res_sum:
                    return True, res_sum
            return True, fallback_txt
        return False, format_voice_reader_error("OCR", f"{pdf_diag}; pypdf empty", BUSY_ERROR_MESSAGE_KH)

    # 6. Image (`photo` or `image/*` document)
    if mime.startswith("image/") or ext in READABLE_IMAGE_EXTS:
        img_mime = mime if mime.startswith("image/") else (
            "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
        )
        prompt = _build_extraction_prompt("រូបភាព", summarize=summarize, page_spec=page_spec)
        ok_img, res_img, img_diag = call_gemini_with_fallback(
            prompt,
            keys,
            file_bytes=file_bytes,
            mime_type=img_mime,
            timeout_seconds=DEFAULT_GEMINI_TIMEOUT_SECONDS,
            solver=solver,
        )
        if not ok_img:
            return False, format_voice_reader_error("OCR", img_diag, BUSY_ERROR_MESSAGE_KH)
        if "NO_TEXT_FOUND" in res_img and len(res_img) < 40:
            return False, format_voice_reader_error(
                "OCR",
                "NO_TEXT_FOUND in image",
                "រកមិនឃើញអត្ថបទនៅក្នុងរូបភាពនេះទេ។",
            )
        return True, res_img

    return False, format_voice_reader_error(
        "OCR",
        f"unsupported file {ext or mime or 'unknown'}",
        "ប្រភេទឯកសារនេះមិនទាន់គាំទ្រសម្រាប់ការអានជាសម្លេងទេ (គាំទ្រ រូបភាព, PDF, .docx, .txt, .md)។",
    )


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


async def _synthesize_edge_chunk_async(
    chunk: str,
    voice_name: str,
    max_retries: int = EDGE_TTS_MAX_RETRIES,
) -> Tuple[Optional[bytes], str]:
    """
    Synthesizes a single text chunk via Microsoft `edge-tts` in-memory streaming
    with `max_retries` retries (1 initial + 2 retries = 3 attempts).
    Returns `(mp3_bytes_or_none, last_error_tag)`.
    """
    try:
        import edge_tts
    except Exception as e:
        return None, f"edge_tts import:{type(e).__name__}"

    last_err = "NoAudioReceived"
    total_attempts = 1 + max(0, int(max_retries))
    for attempt in range(1, total_attempts + 1):
        try:
            async def _stream_once() -> bytes:
                comm = edge_tts.Communicate(chunk, voice_name)
                buf = bytearray()
                async for item in comm.stream():
                    if item.get("type") == "audio" and item.get("data"):
                        buf.extend(item["data"])
                return bytes(buf)

            audio_bytes = await asyncio.wait_for(_stream_once(), timeout=15.0)
            if audio_bytes and len(audio_bytes) > 256:
                return audio_bytes, ""
            last_err = "NoAudioReceived"
            print(f"[VoiceReader EdgeTTS] Attempt {attempt}/{total_attempts} empty audio ({voice_name})")
        except asyncio.TimeoutError:
            last_err = "edge timeout"
            print(f"[VoiceReader EdgeTTS] Attempt {attempt}/{total_attempts} timed out ({voice_name})")
        except Exception as e:
            err_name = type(e).__name__
            err_msg = " ".join(str(e).split())[:60]
            last_err = f"edge:{err_name}" + (f"({err_msg[:30]})" if err_msg else "")
            print(f"[VoiceReader EdgeTTS] Attempt {attempt}/{total_attempts} failed ({voice_name}): {err_name}: {e}")
        if attempt < total_attempts:
            await asyncio.sleep(0.35)
    return None, last_err


def _synthesize_gtts_chunk(chunk: str, lang_code: str) -> Tuple[Optional[bytes], str]:
    """
    Automatic fallback TTS engine using `gTTS` (`gTTS(text=chunk, lang=gtts_lang).save(mp3_path)`)
    when `edge-tts` encounters WebSocket 403 / NoAudioReceived / Timeout on Vercel.
    """
    try:
        from gtts import gTTS  # type: ignore
    except Exception as e:
        return None, f"gTTS missing:{type(e).__name__}"

    gtts_lang = GTTS_LANG_MAP.get((lang_code or "km").strip().lower(), "km")
    fd, mp3_path = tempfile.mkstemp(prefix="vread_gtts_", suffix=".mp3")
    os.close(fd)
    try:
        tts = gTTS(text=chunk, lang=gtts_lang)
        tts.save(mp3_path)
        if os.path.isfile(mp3_path) and os.path.getsize(mp3_path) > 256:
            with open(mp3_path, "rb") as f:
                return f.read(), ""
        return None, "gTTS empty audio"
    except Exception as e:
        err_name = type(e).__name__
        print(f"[VoiceReader gTTS] Failed (lang={gtts_lang}): {err_name}: {e}")
        return None, f"gTTS:{err_name}"
    finally:
        try:
            if os.path.exists(mp3_path):
                os.remove(mp3_path)
        except Exception:
            pass


async def _synthesize_chunks_async(
    chunks: List[str],
    voice_name: str,
    lang_code: str = "km",
) -> Tuple[List[bytes], str, str]:
    """
    Dual-engine chunk synthesizer:
    1) Primary: `edge-tts` (2 retries per chunk).
    2) Automatic Fallback: `gTTS` whenever `edge-tts` fails (e.g., 403 / NoAudioReceived / Timeout).
    Once `edge-tts` fails on Vercel, remaining chunks switch directly to `gTTS` to avoid delays.
    Returns `(audio_parts, engine_used, last_error_diag)`.
    """
    audio_parts: List[bytes] = []
    used_edge = False
    used_gtts = False
    edge_disabled = False
    last_diag = ""

    for idx, chunk in enumerate(chunks, start=1):
        part_bytes: Optional[bytes] = None
        edge_err = ""

        if not edge_disabled:
            part_bytes, edge_err = await _synthesize_edge_chunk_async(
                chunk,
                voice_name,
                max_retries=EDGE_TTS_MAX_RETRIES,
            )
            if part_bytes:
                used_edge = True
            else:
                edge_disabled = True
                print(
                    f"[VoiceReader TTS] Chunk {idx}/{len(chunks)} edge-tts failed ({edge_err}) "
                    f"-> switching to gTTS fallback (lang={lang_code})"
                )

        if not part_bytes:
            gtts_bytes, gtts_err = await asyncio.to_thread(_synthesize_gtts_chunk, chunk, lang_code)
            if gtts_bytes:
                part_bytes = gtts_bytes
                used_gtts = True
            else:
                last_diag = f"{edge_err}; {gtts_err}" if edge_err else gtts_err
                print(f"[VoiceReader TTS] Chunk {idx}/{len(chunks)} both engines failed: {last_diag}")

        if part_bytes:
            audio_parts.append(part_bytes)

    engine_label = (
        "edge-tts+gtts" if (used_edge and used_gtts)
        else ("gtts" if used_gtts else "edge-tts")
    )
    return audio_parts, engine_label, last_diag


def synthesize_voice_chunks(
    text: str,
    gender: str = "male",
    max_chars: int = DEFAULT_CHUNK_MAX_CHARS,
    max_chunks: int = DEFAULT_MAX_VOICE_PARTS,
) -> Dict[str, Any]:
    """
    Cleans text, detects language & neural voice, splits into sentence-aligned chunks,
    and synthesizes MP3 bytes via Dual-Engine TTS (`edge-tts` primary with 2 retries ->
    automatic `gTTS` fallback, zero `ffmpeg`, guaranteed `/tmp` cleanup).
    """
    cleaned = clean_text_for_tts(text)
    if not cleaned:
        return {"ok": False, "error": "គ្មានអត្ថបទដែលអាចអានជាសម្លេងបានទេ។", "diag": "empty cleaned text"}

    lang_code, voice_name = detect_tts_language_and_voice(cleaned, gender=gender)
    chunks, truncated = split_text_for_voice_chunks(cleaned, max_chars=max_chars, max_chunks=max_chunks)
    if not chunks:
        return {"ok": False, "error": "មិនអាចបំបែកអត្ថបទសម្រាប់អានបានទេ។", "diag": "empty chunks"}

    engine_used = "edge-tts"
    tts_diag = ""
    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            # Fallback if called inside an already-running event loop
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=1) as pool:
                mp3_list, engine_used, tts_diag = pool.submit(
                    asyncio.run,
                    _synthesize_chunks_async(chunks, voice_name, lang_code=lang_code),
                ).result(timeout=45)
        else:
            mp3_list, engine_used, tts_diag = asyncio.run(
                _synthesize_chunks_async(chunks, voice_name, lang_code=lang_code)
            )
    except Exception as e:
        print(f"[VoiceReader TTS Error] {type(e).__name__}: {e}")
        return {
            "ok": False,
            "error": "ប្រព័ន្ធបង្កើតសម្លេងកំពុងមមាញឹកមួយភ្លែត សូមព្យាយាមម្ដងទៀតនៅបន្តិចទៀត។",
            "diag": f"TTS runner:{type(e).__name__}",
        }

    if not mp3_list:
        return {
            "ok": False,
            "error": "ប្រព័ន្ធបង្កើតសម្លេងមិនអាចបង្កើតឯកសារសម្លេងបានទេ សូមព្យាយាមម្ដងទៀត។",
            "diag": tts_diag or "both edge-tts and gTTS returned empty",
        }

    return {
        "ok": True,
        "lang": lang_code,
        "voice": voice_name,
        "engine": engine_used,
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
                format_voice_reader_error(
                    "DOWNLOAD",
                    f"file_size {file_size // (1024 * 1024)}MB > 20MB limit",
                    "ឯកសារនេះមានទំហំធំលើស 20MB (លើសកំហិតទាញយករបស់ Telegram Bot)។ សូមបង្រួមទំហំ ឬបំបែកជាឯកសារតូចជាងនេះ។",
                ),
                reply_to_message_id=message_id,
            )
            return True
        file_bytes = bot.get_file_bytes(target_doc.get("file_id", ""))
        if not file_bytes:
            bot.send_message(
                chat_id,
                format_voice_reader_error(
                    "DOWNLOAD",
                    "Telegram getFile failed for document",
                    "❌ មិនអាចទាញយកឯកសារពី Telegram បានទេ សូមព្យាយាមផ្ញើម្ដងទៀត។",
                ),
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
                format_voice_reader_error(
                    "DOWNLOAD",
                    "Telegram getFile failed for photo",
                    "❌ មិនអាចទាញយករូបភាពពី Telegram បានទេ សូមព្យាយាមផ្ញើម្ដងទៀត។",
                ),
                reply_to_message_id=message_id,
            )
            return True
    else:
        display_title = "អានអត្ថបទជាសម្លេង"

    solver_obj = getattr(bot, "solver", None)
    solver_keys = list(getattr(solver_obj, "api_keys", None) or [])
    ok_ext, extracted_or_err = extract_readable_text(
        file_bytes=file_bytes,
        filename=filename,
        mime_type=mime_type,
        instruction=instruction_text,
        direct_text=direct_text,
        api_keys=solver_keys,
        solver=solver_obj,
    )
    if not ok_ext:
        err_msg = (extracted_or_err or format_voice_reader_error("OCR", "extraction failed")).strip()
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
            format_voice_reader_error(
                "TTS",
                str(synth.get("diag") or "TTS synthesis failed"),
                str(synth.get("error") or "មិនអាចបម្លែងអត្ថបទជាសម្លេងបានទេ សូមព្យាយាមម្ដងទៀត។"),
            ),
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
            format_voice_reader_error(
                "TTS",
                f"Telegram upload failed ({synth.get('engine', 'tts')})",
                "❌ មិនអាចផ្ញើឯកសារសម្លេងទៅ Telegram បានទេ សូមសាកល្បងម្ដងទៀត។",
            ),
            reply_to_message_id=message_id,
        )
    return True

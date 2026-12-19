"""
ppt_slide_engine.py - Template-Exact PowerPoint (.pptx) & 16:9 PDF (.pdf) Slide Generator
------------------------------------------------------------------------------------------
Generates bilingual (Khmer / English) presentation decks from the exact master template
`assets/templates/Typing-on-a-Laptop-PowerPoint-Template.pptx` (slides 1-33; never icon
sets 34-37), complete with real internet photography fetched in parallel, watermark removal,
custom slide count (3-25 slides, default 8), and matching 16:9 PDF export via `fpdf2` +
`uharfbuzz` (or optional CloudConvert).

Supports 3 input modes:
1) Direct topic (`/ppt 10 ប្រព័ន្ធព្រះអាទិត្យ`, `/ppt 8 en AI in Education`, `/slide`, `/slides`, `/pptx`)
2) Textbook/document photo (`/ppt` or `/ppt 10` caption -> Gemini Vision OCR + slide generation)
3) Bare `/ppt` -> concise usage guide + interactive ForceReply + 5-minute active session
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait as futures_wait
import html as _html
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if _ENGINE_DIR and _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from science_lesson_engine import (
    GEMINI_API_BASE_V1BETA,
    PREFERRED_VISION_MODELS,
    TELEGRAM_UPLOAD_TIMEOUT_SEC,
    TypingIndicator,
    _extract_image_file_id,
    _load_json_file,
    _optimize_image_for_vision,
    _save_json_file,
    _temp_state_dir,
    _tg_edit_status_message,
    _tg_get_file_bytes_fast,
    _tg_send_document_fast,
    _tg_send_status_message,
    _vision_http_get,
    _vision_http_post,
    call_gemini_vision_json_with_budget,
    clean_khmer_text,
    resolve_font_paths,
    safe_khmer_filename,
)


# ---------------------------------------------------------------------------
# Constants, Capability Auto-Registration & Template Layout Catalog
# ---------------------------------------------------------------------------

PPT_FORCE_REPLY_MARKER = "📊 បង្កើតស្លាយ PowerPoint (.pptx) & PDF (/ppt)"
PPT_SESSION_TTL_SECONDS = 5 * 60
PPT_DEDUP_TTL_SECONDS = 5 * 60
PPT_DEFAULT_SLIDE_COUNT = 8
PPT_MIN_SLIDES = 3
PPT_MAX_SLIDES = 25

PPT_SSE_TOTAL_BUDGET_SEC = 35.0
PPT_SSE_READ_TIMEOUT_SEC = 25.0
PPT_SSE_CONNECT_TIMEOUT_SEC = 5.0
PPT_MAX_OUTPUT_TOKENS = 8192
PHOTO_FETCH_TIMEOUT_SEC = 4.0
PHOTO_FETCH_TOTAL_BUDGET_SEC = 10.5
PPT_RENDER_TIMEOUT_SEC = 14.0

TEMPLATE_REL_PATH = os.path.join("assets", "templates", "Typing-on-a-Laptop-PowerPoint-Template.pptx")

BOT_CAPABILITIES = [
    {
        "category": "ai",
        "command": "/ppt",
        "aliases": ["/slide", "/slides", "/pptx"],
        "short_desc": "បង្កើតស្លាយ PowerPoint (.pptx/.pdf) ភ្ជាប់រូបភាពពិត",
        "usage": "វាយ /ppt [ចំនួនស្លាយ 3-25] [kh|en] <ប្រធានបទ> ឬផ្ញើរូបភាពមេរៀន + Caption /ppt",
        "example": "/ppt 10 ប្រព័ន្ធព្រះអាទិត្យ ឬ /ppt 8 Artificial Intelligence",
        "menu_visible": True,
        "priority": 25,
    },
]

# Verified 1-based slide catalog for `Typing-on-a-Laptop-PowerPoint-Template.pptx`
# Note: Slides 34-37 are Icon/Shape asset sheets and are NEVER selected.
TEMPLATE_CATALOG: Dict[str, List[int]] = {
    "cover": [1],
    "agenda": [2],
    "section": [3],
    "welcome_intro": [4],
    "cards_grid": [5, 14, 24, 28, 29, 22],
    "photo_cards": [6, 10, 13, 21],
    "timeline": [7, 11],
    "photo_split": [8, 16, 19, 23, 25, 27, 30],
    "stats_chart": [9, 17, 26],
    "table": [20, 15],
    "columns": [32, 31],
    "closing": [33],
}

# Number of photo slots on each photo-enabled slide (Slide 1 uses layout bg rel rId2)
SLIDE_PHOTO_SLOT_COUNT: Dict[int, int] = {
    1: 1,
    6: 4,
    8: 1,
    10: 3,
    13: 4,
    16: 2,
    19: 1,
    21: 5,
    23: 2,
    25: 1,
    27: 1,
    30: 1,
}

# Template placeholder / watermark substrings to scrub cleanly
_WATERMARK_EXACT_REMOVE = (
    "free-powerpoint-templates-design.com",
    "www.allppt.com",
    "logotype",
)
_DUMMY_PLACEHOLDER_PATTERNS = (
    "insert the title",
    "your text here",
    "your text  here",
    "easy to change colors",
    "you can simply impress your audience",
    "get a modern powerpoint",
    "this text can be replaced",
    "simple portfolio",
    "portfolio | presentation",
    "simple powerpoint",
    "modern powerpoint presentation",
    "modern  powerpoint  presentation",
    "powerpoint presentation",
    "powerpoint  presentation",
    "contents a",
    "contents b",
    "contents c",
    "contents d",
    "name | here",
    "name here",
    "content here",
    "content h",
    "text here",
    "a title",
    "b title",
    "c title",
    "$10.00",
    "our services",
    "our team layout",
    "timeline style",
    "worldmap style",
    "infographic style",
    "chart style",
    "table style",
    "columns style",
    "agenda style",
    "section break",
    "welcome!!",
    "thank you",
    "free ppt templates",
)
_STANDALONE_PLACEHOLDER_TOKENS = frozenset({"content", "title", "text", "name here", "your text", "name"})

_MEM_LOCK = threading.Lock()
_PPT_SESSIONS_MEM: Dict[str, float] = {}
_PPT_DEDUP_MEM: Dict[str, float] = {}
_KHMER_CHAR_RE = re.compile(r"[\u1780-\u17FF]")
_KHMER_TO_ARABIC = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
_ARABIC_TO_KHMER = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
_THAI_RE = re.compile(r"[\u0E00-\u0E7F]+")


# ---------------------------------------------------------------------------
# Template Path, State, Argument Parsing & Filename Helpers
# ---------------------------------------------------------------------------

def resolve_pptx_template_path() -> str:
    candidates = [
        os.path.join(_ENGINE_DIR, TEMPLATE_REL_PATH),
        os.path.join(os.getcwd(), TEMPLATE_REL_PATH),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    raise FileNotFoundError(f"PPTX template not found: {TEMPLATE_REL_PATH}")


def is_ppt_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(reply_to_msg, dict):
        return False
    txt = str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "")
    return PPT_FORCE_REPLY_MARKER in txt


def set_ppt_session_active(chat_id: int, active: bool) -> None:
    path = os.path.join(_temp_state_dir(), f"ppt_sess_{chat_id}.json")
    now = time.time()
    with _MEM_LOCK:
        if active:
            _PPT_SESSIONS_MEM[str(chat_id)] = now + PPT_SESSION_TTL_SECONDS
        else:
            _PPT_SESSIONS_MEM.pop(str(chat_id), None)
    if active:
        _save_json_file(path, {"expires_at": now + PPT_SESSION_TTL_SECONDS})
    else:
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception:
            pass


def is_ppt_session_active(chat_id: int) -> bool:
    now = time.time()
    key = str(chat_id)
    with _MEM_LOCK:
        if float(_PPT_SESSIONS_MEM.get(key) or 0.0) > now:
            return True
    path = os.path.join(_temp_state_dir(), f"ppt_sess_{chat_id}.json")
    data = _load_json_file(path) or {}
    exp = float(data.get("expires_at") or 0.0)
    if exp > now:
        with _MEM_LOCK:
            _PPT_SESSIONS_MEM[key] = exp
        return True
    return False


def _claim_ppt_dedup(chat_id: int, message_id: Optional[int], update_id: Optional[int]) -> bool:
    if not message_id and not update_id:
        return True
    k = f"{chat_id}:{message_id or 0}:{update_id or 0}"
    now = time.time()
    with _MEM_LOCK:
        for old_k in [kk for kk, exp in _PPT_DEDUP_MEM.items() if exp < now]:
            _PPT_DEDUP_MEM.pop(old_k, None)
        if k in _PPT_DEDUP_MEM:
            return False
        _PPT_DEDUP_MEM[k] = now + PPT_DEDUP_TTL_SECONDS
    path = os.path.join(_temp_state_dir(), f"ppt_dedup_{chat_id}_{message_id or 0}_{update_id or 0}.lock")
    if os.path.exists(path):
        try:
            if (now - os.path.getmtime(path)) < PPT_DEDUP_TTL_SECONDS:
                return False
        except Exception:
            pass
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(now))
    except Exception:
        pass
    return True


def parse_ppt_args(raw_text: str) -> Tuple[int, str, str]:
    """
    Parses flexible `/ppt` arguments into `(slide_count, lang, topic)`:
      - `/ppt 10 ប្រព័ន្ធព្រះអាទិត្យ` -> `(10, "kh", "ប្រព័ន្ធព្រះអាទិត្យ")`
      - `/ppt 8 Artificial Intelligence in Education` -> `(8, "en", "Artificial Intelligence in Education")`
      - `/ppt 12 kh Climate Change` -> `(12, "kh", "Climate Change")`
      - `/ppt 12 en ប្រវត្តិសាស្ត្រខ្មែរ` -> `(12, "en", "ប្រវត្តិសាស្ត្រខ្មែរ")`
      - `/ppt ៣០ មេរៀន` -> clamped to `(25, "kh", "មេរៀន")`
      - `/ppt ប្រព័ន្ធព្រះអាទិត្យ` -> default `(8, "kh", "ប្រព័ន្ធព្រះអាទិត្យ")`
    """
    txt = (raw_text or "").strip()
    m_cmd = re.match(r"^/(?:ppt|slide|slides|pptx)(?:@\w+)?\s*(.*)$", txt, flags=re.IGNORECASE | re.DOTALL)
    body = (m_cmd.group(1) if m_cmd else txt).strip()

    slide_count = PPT_DEFAULT_SLIDE_COUNT
    forced_lang = ""

    # Consume leading count and/or language tokens in any order (up to 3 header tokens)
    tokens = body.split()
    consumed = 0
    for _ in range(min(3, len(tokens))):
        tok = tokens[consumed]
        tok_ar = tok.translate(_KHMER_TO_ARABIC).lower().strip(",.:;")
        if re.fullmatch(r"\d+(?:slides?|ស្លាយ)?", tok_ar):
            num_m = re.match(r"(\d+)", tok_ar)
            if num_m:
                slide_count = max(PPT_MIN_SLIDES, min(PPT_MAX_SLIDES, int(num_m.group(1))))
                consumed += 1
                continue
        if tok_ar in {"kh", "km", "khmer", "ខ្មែរ"}:
            forced_lang = "kh"
            consumed += 1
            continue
        if tok_ar in {"en", "eng", "english", "អង់គ្លេស"}:
            forced_lang = "en"
            consumed += 1
            continue
        if tok_ar in {"slides", "slide", "ស្លាយ"} and consumed > 0:
            consumed += 1
            continue
        break

    topic = " ".join(tokens[consumed:]).strip()
    if forced_lang:
        lang = forced_lang
    elif _KHMER_CHAR_RE.search(topic):
        lang = "kh"
    elif topic:
        lang = "en"
    else:
        lang = "kh"
    return slide_count, lang, topic


def build_ppt_filename(topic: str, slide_count: int, lang: str, ext: str = "pptx") -> str:
    clean_ext = ext.lstrip(".").lower()
    raw_topic = (topic or "").strip() or ("Presentation" if lang == "en" else "បទបង្ហាញ")
    if len(raw_topic) > 42:
        raw_topic = raw_topic[:42].rsplit(" ", 1)[0].strip() or raw_topic[:42]
    if lang == "kh" or _KHMER_CHAR_RE.search(raw_topic):
        prefix = "ស្លាយបទបង្ហាញ"
        suffix = f"{slide_count}ស្លាយ"
    else:
        prefix = "Presentation"
        suffix = f"{slide_count}slides"
    stem = safe_khmer_filename(f"{prefix}_{raw_topic}_{suffix}")
    return f"{stem}.{clean_ext}"


# ---------------------------------------------------------------------------
# Text Cleaning & Presentation Outline Generator (Gemini SSE Streaming)
# ---------------------------------------------------------------------------

def _clean_slide_text(val: Any, lang: str = "kh", default: str = "") -> str:
    if val is None:
        return default
    t = str(val).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    t = _THAI_RE.sub("", t)
    t = t.replace("**", "").replace("__", "").replace("`", "")
    t = re.sub(r"\s+", " ", t).strip()
    if lang == "kh" or _KHMER_CHAR_RE.search(t):
        t = clean_khmer_text(t, default=default)
    return t or default


def _clamp_str(text: str, max_chars: int) -> str:
    t = (text or "").strip()
    if len(t) <= max_chars:
        return t
    cut = t[: max_chars - 1].rsplit(" ", 1)[0].strip()
    if not cut:
        cut = t[: max_chars - 1]
    return cut.rstrip(",.;៖") + "…"


def _get_healthy_gemini_keys() -> List[str]:
    keys: List[str] = []
    try:
        import gemini_key_manager as _gkm
        ordered = _gkm.get_ordered_keys(advance_rotation=True) if hasattr(_gkm, "get_ordered_keys") else []
        if not ordered and hasattr(_gkm, "get_all_gemini_keys"):
            ordered = _gkm.get_all_gemini_keys()
        keys = [str(k).strip() for k in (ordered or []) if str(k).strip()]
    except Exception:
        pass
    if not keys:
        k = (os.environ.get("GEMINI_API_KEY") or "").strip()
        if k:
            keys = [k]
    return keys


def _iter_model_key_pairs() -> List[Tuple[str, str]]:
    keys = _get_healthy_gemini_keys()
    pairs: List[Tuple[str, str]] = []
    for idx_m, m in enumerate(PREFERRED_VISION_MODELS):
        if not keys:
            break
        pairs.append((m, keys[idx_m % len(keys)]))
    return pairs


def _sanitize_json_newlines_and_controls(text: str) -> str:
    """Strips control chars, removes trailing commas, and escapes raw newlines inside strings."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text or "")
    out: List[str] = []
    in_str = False
    esc = False
    for ch in cleaned:
        if esc:
            out.append(ch)
            esc = False
            continue
        if ch == "\\" and in_str:
            out.append(ch)
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            out.append(ch)
            continue
        if in_str and ch in ("\n", "\r"):
            out.append(" ")
            continue
        out.append(ch)
    s = "".join(out)
    # Remove trailing commas before closing brackets/braces
    s = re.sub(r",\s*([}\]])", r"\1", s)
    return s


def _extract_complete_slide_objects(text: str) -> List[Dict[str, Any]]:
    """
    Truncated JSON recovery: scans inside `"slides": [` and extracts every complete `{...}`
    slide object even if the stream cut off mid-way through slide #9 or #10.
    """
    m = re.search(r'"slides"\s*:\s*\[', text)
    if not m:
        return []
    pos = m.end()
    n = len(text)
    recovered: List[Dict[str, Any]] = []
    in_str = False
    esc = False
    depth = 0
    obj_start = -1

    while pos < n:
        ch = text[pos]
        if esc:
            esc = False
        elif ch == "\\" and in_str:
            esc = True
        elif ch == '"':
            in_str = not in_str
        elif not in_str:
            if ch == "{":
                if depth == 0:
                    obj_start = pos
                depth += 1
            elif ch == "}":
                if depth > 0:
                    depth -= 1
                    if depth == 0 and obj_start != -1:
                        frag = text[obj_start : pos + 1]
                        frag_clean = _sanitize_json_newlines_and_controls(frag)
                        try:
                            obj = json.loads(frag_clean)
                            if isinstance(obj, dict) and ("title" in obj or "template_role" in obj or "items" in obj):
                                recovered.append(obj)
                        except Exception:
                            pass
                        obj_start = -1
            elif ch == "]" and depth == 0:
                break
        pos += 1
    return recovered


def parse_and_repair_slides_json(
    raw_text: str,
    expected_count: int = PPT_DEFAULT_SLIDE_COUNT,
) -> Optional[Dict[str, Any]]:
    """
    Resilient 3-tier JSON parser & auto-repair engine for slide decks:
    1) Strips Markdown code fences (` ```json ... ``` `) and parses outermost `{...}`.
    2) Removes control chars, raw string newlines, and trailing commas `,}` / `,]`.
    3) On truncated JSON streams (e.g. token limit cutoff), recovers every complete
       slide object inside `"slides": [...]` so partial decks never turn into InvalidJSON.
    """
    t = (raw_text or "").strip()
    if not t:
        return None
    # Strip markdown fences cleanly
    t = re.sub(r"^```(?:json)?\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s*```\s*$", "", t).strip()

    first = t.find("{")
    if first == -1:
        return None
    body = t[first:]

    # Pass 1: Direct slice parse
    last = body.rfind("}")
    if last > 0:
        cand = body[: last + 1]
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict) and isinstance(obj.get("slides"), list) and len(obj["slides"]) >= 2:
                return obj
        except Exception:
            pass
        # Pass 2: Sanitized parse
        try:
            san = _sanitize_json_newlines_and_controls(cand)
            obj = json.loads(san)
            if isinstance(obj, dict) and isinstance(obj.get("slides"), list) and len(obj["slides"]) >= 2:
                return obj
        except Exception:
            pass

    # Pass 3: Recover complete `{...}` slide objects from truncated `"slides": [`
    san_full = _sanitize_json_newlines_and_controls(body)
    slides_rec = _extract_complete_slide_objects(san_full) or _extract_complete_slide_objects(body)
    if len(slides_rec) >= 2:
        m_title = re.search(r'"deck_title"\s*:\s*"([^"]+)"', san_full)
        m_lang = re.search(r'"lang"\s*:\s*"([^"]+)"', san_full)
        return {
            "deck_title": (m_title.group(1) if m_title else (slides_rec[0].get("title") or "Presentation")),
            "lang": (m_lang.group(1) if m_lang else "kh"),
            "slides": slides_rec[: max(2, expected_count)],
        }
    return None


def _extract_json_obj(raw: str) -> Optional[Dict[str, Any]]:
    return parse_and_repair_slides_json(raw)


def _extract_lesson_topic_from_photo(
    img_bytes: bytes,
    hint_text: str,
    lang: str,
) -> Tuple[Optional[Dict[str, Any]], str, str]:
    opt_bytes, _w, _h = _optimize_image_for_vision(img_bytes, max_side=950, quality=84)
    out_lang = "ភាសាខ្មែរ" if lang == "kh" else "English"
    prompt = (
        "Read this textbook/document photo accurately and summarize its key topic, core facts, "
        f"subtopics, figures, and takeaways in {out_lang} so we can turn it into a presentation.\n"
        f"User instruction note: {hint_text or 'None'}\n"
        "Return ONLY a single JSON object:\n"
        "{\n"
        '  "topic_title": "Concise presentation title",\n'
        '  "detected_lang": "kh or en",\n'
        '  "summary_notes": "Detailed key facts extracted from the photo",\n'
        '  "english_photo_keywords": ["2-4 English photography search keywords matching the subject"]\n'
        "}"
    )
    return call_gemini_vision_json_with_budget(
        opt_bytes,
        prompt=prompt,
        mime_type="image/jpeg",
        total_budget_sec=18.0,
        per_attempt_timeout=12.0,
    )


def _build_deck_prompt(topic: str, slide_count: int, lang: str, extra_notes: str = "") -> str:
    lang_rule = (
        "Write ALL slide titles, subtitles, items, labels, and closing text strictly in natural academic Khmer (ភាសាខ្មែរត្រឹមត្រូវតាមអក្ខរាវិរុទ្ធ គ្មាន Markdown). Keep bullets crisp & presentation-short so they fit slide cards cleanly."
        if lang == "kh"
        else "Write ALL slide titles, subtitles, items, labels, and closing text in crisp, natural professional English (no Markdown). Keep bullets concise for presentation cards."
    )
    roles_desc = (
        "Valid `template_role` values & exact item counts:\n"
        '- "cover" (MUST be slide 1; 1 concise title + subtitle)\n'
        '- "agenda" (recommended slide 2 if slide_count >= 5; 4 items)\n'
        '- "welcome_intro" (intro overview)\n'
        '- "section" (short section divider)\n'
        '- "photo_split" (key explanation paired with 1-2 real photos; 3-4 items + 1-2 specific English `image_queries`)\n'
        '- "photo_cards" (4 visual cards; MUST include 4 `items` where `label` is a 1-2 word badge/tag & `heading` is 1-3 words, PLUS 4 DISTINCT specific English `image_queries` — one for each card!)\n'
        '- "cards_grid" (MUST include 6 structured `items` so all 6 icon cards fill completely)\n'
        '- "timeline" (4-5 chronological steps with short year/step `label`)\n'
        '- "stats_chart" (MUST include 4 `stats` objects each with short `value` e.g. "99.8%", short `label` 1-3 words, and `detail` 1 concise sentence)\n'
        '- "table" (MUST include `table.headers` [4 cols], `table.rows` [4 full rows of 4 short cells], and 3 short summary `items`)\n'
        '- "columns" (1-2 column synthesis)\n'
        f'- "closing" (MUST be slide {slide_count}: "សូមអរគុណ" for Khmer or "Thank You" for English)\n'
    )
    notes_block = f"\nSource material / lesson notes:\n{extra_notes[:1800]}\n" if extra_notes else ""
    return (
        f"You are an expert presentation designer. Create a complete {slide_count}-slide presentation deck on:\n"
        f'Topic: "{topic}"\n'
        f"{notes_block}\n"
        f"{lang_rule}\n"
        "CRITICAL RULES:\n"
        f"1. `slides` array MUST contain EXACTLY {slide_count} objects (slide 1 = `cover`, slide {slide_count} = `closing`). EVERY slide MUST include a non-empty concise `subtitle`.\n"
        "2. For `photo_cards`, supply 4 DISTINCT English photography search queries matching the 4 items (e.g., [\"Mercury planet NASA\", \"Venus planet NASA\", \"Earth planet space\", \"Mars red planet NASA\"]). ALWAYS write `image_queries` in English!\n"
        "3. COMPACT JSON RULE: Keep slide titles <= 10 words, concise headings <= 6 words, details <= 16 words. "
        'NEVER put unescaped double-quotes `"` inside Khmer/English text values (use `«...»` or single quotes). Output ONLY valid pure JSON.\n'
        "4. Include varied `template_role` layouts across middle slides (`photo_split`, `photo_cards`, `cards_grid`, `timeline`, `stats_chart`, `table`, `columns`).\n\n"
        f"{roles_desc}\n"
        "Output ONLY a single JSON object:\n"
        "{\n"
        '  "deck_title": "Short title",\n'
        '  "lang": "' + lang + '",\n'
        '  "slides": [\n'
        "    {\n"
        '      "template_role": "cover",\n'
        '      "title": "...",\n'
        '      "subtitle": "...",\n'
        '      "items": [{"label": "01", "heading": "...", "detail": "..."}],\n'
        '      "stats": [{"value": "75%", "label": "...", "detail": "..."}],\n'
        '      "table": {"headers": ["...", "...", "...", "..."], "rows": [["...", "...", "...", "..."]]},\n'
        '      "image_queries": ["specific english photo search query"]\n'
        "    }\n"
        "  ]\n"
        "}"
    )


def _normalize_slides_spec(
    raw_obj: Dict[str, Any],
    topic: str,
    slide_count: int,
    lang: str,
) -> Dict[str, Any]:
    raw_slides = raw_obj.get("slides") if isinstance(raw_obj.get("slides"), list) else []
    deck_title = _clean_slide_text(raw_obj.get("deck_title") or topic, lang=lang, default=topic)

    cleaned_slides: List[Dict[str, Any]] = []
    valid_roles = set(TEMPLATE_CATALOG.keys())
    default_mid_roles = ["photo_split", "cards_grid", "photo_cards", "timeline", "stats_chart", "columns", "table", "welcome_intro"]

    for idx, s in enumerate(raw_slides):
        if not isinstance(s, dict):
            continue
        role = str(s.get("template_role") or "").strip().lower()
        if role not in valid_roles:
            role = default_mid_roles[idx % len(default_mid_roles)]
        items_clean: List[Dict[str, str]] = []
        for it in (s.get("items") or []):
            if isinstance(it, dict):
                items_clean.append({
                    "label": _clamp_str(_clean_slide_text(it.get("label"), lang=lang), 18),
                    "heading": _clamp_str(_clean_slide_text(it.get("heading"), lang=lang), 45),
                    "detail": _clamp_str(_clean_slide_text(it.get("detail"), lang=lang), 135),
                })
            elif isinstance(it, str) and it.strip():
                items_clean.append({"label": "", "heading": _clamp_str(_clean_slide_text(it, lang=lang), 45), "detail": ""})

        stats_clean: List[Dict[str, str]] = []
        for st in (s.get("stats") or []):
            if isinstance(st, dict):
                stats_clean.append({
                    "value": _clamp_str(_clean_slide_text(st.get("value"), lang=lang), 14),
                    "label": _clamp_str(_clean_slide_text(st.get("label"), lang=lang), 36),
                    "detail": _clamp_str(_clean_slide_text(st.get("detail") or "", lang=lang), 95),
                })

        tbl_raw = s.get("table") if isinstance(s.get("table"), dict) else {}
        tbl_headers = [_clamp_str(_clean_slide_text(h, lang=lang), 28) for h in (tbl_raw.get("headers") or [])[:4]]
        tbl_rows = [
            [_clamp_str(_clean_slide_text(c, lang=lang), 36) for c in row[:4]]
            for row in (tbl_raw.get("rows") or [])[:7]
            if isinstance(row, list)
        ]

        queries = [
            str(q).strip()
            for q in (s.get("image_queries") or [])
            if isinstance(q, str) and q.strip()
        ]
        raw_sub = _clean_slide_text(s.get("subtitle") or "", lang=lang)
        raw_title = _clean_slide_text(s.get("title") or deck_title, lang=lang) or deck_title
        if not raw_sub:
            raw_sub = f"{deck_title} — {raw_title}" if raw_title != deck_title else ("សេចក្ដីសង្ខេបខ្លឹមសារ" if lang == "kh" else "Key Highlights & Overview")

        cleaned_slides.append({
            "template_role": role,
            "title": _clamp_str(raw_title, 72),
            "subtitle": _clamp_str(raw_sub, 110),
            "items": items_clean,
            "stats": stats_clean,
            "table": {"headers": tbl_headers, "rows": tbl_rows},
            "image_queries": queries or ([f"{topic} photo"] if topic.isascii() else ["education science landscape photo"]),
        })

    # Ensure exact target slide_count
    if not cleaned_slides:
        cleaned_slides = [{
            "template_role": "cover",
            "title": _clamp_str(deck_title, 70),
            "subtitle": "បទបង្ហាញសង្ខេប" if lang == "kh" else "Overview & Key Insights",
            "items": [],
            "stats": [],
            "table": {"headers": [], "rows": []},
            "image_queries": ["modern presentation technology photo"],
        }]

    # Pad cleanly if model returned fewer than requested
    while len(cleaned_slides) < slide_count:
        insert_pos = max(1, len(cleaned_slides) - 1)
        next_role = default_mid_roles[len(cleaned_slides) % len(default_mid_roles)]
        cleaned_slides.insert(insert_pos, {
            "template_role": next_role,
            "title": _clamp_str(f"{deck_title} ({len(cleaned_slides)})", 65),
            "subtitle": "ចំណុចសំខាន់បន្ថែម" if lang == "kh" else "Additional Highlights",
            "items": cleaned_slides[min(1, len(cleaned_slides) - 1)].get("items")[:4] if len(cleaned_slides) > 1 else [
                {"label": "01", "heading": deck_title, "detail": "សង្ខេបខ្លឹមសារគោល" if lang == "kh" else "Core summary point"}
            ],
            "stats": [],
            "table": {"headers": [], "rows": []},
            "image_queries": cleaned_slides[0].get("image_queries") or ["education concept photo"],
        })

    # Trim middle slides if model returned too many (keep slide 0 & last slide)
    if len(cleaned_slides) > slide_count:
        cleaned_slides = [cleaned_slides[0]] + cleaned_slides[1 : slide_count - 1] + [cleaned_slides[-1]]

    # Force Cover on index 0 and Closing on last index, Agenda on index 1 if >= 5 slides
    cleaned_slides[0]["template_role"] = "cover"
    if not cleaned_slides[0]["title"]:
        cleaned_slides[0]["title"] = _clamp_str(deck_title, 70)
    if not cleaned_slides[0]["subtitle"]:
        cleaned_slides[0]["subtitle"] = "ស្លាយបទបង្ហាញ" if lang == "kh" else "Presentation Overview"

    if slide_count >= 5 and cleaned_slides[1]["template_role"] not in ("agenda", "welcome_intro"):
        cleaned_slides[1]["template_role"] = "agenda"

    cleaned_slides[-1]["template_role"] = "closing"
    cleaned_slides[-1]["title"] = "សូមអរគុណ!" if lang == "kh" else "Thank You"
    if not cleaned_slides[-1]["subtitle"]:
        cleaned_slides[-1]["subtitle"] = (
            "សូមអរគុណសម្រាប់ការយកចិត្តទុកដាក់ស្ដាប់"
            if lang == "kh"
            else "Thank you for your attention"
        )

    return {
        "deck_title": deck_title,
        "lang": lang,
        "slide_count": slide_count,
        "slides": cleaned_slides,
    }


def _build_gen_config_for_model(model_name: str, slide_count: int) -> Dict[str, Any]:
    """
    Builds Gemini `generationConfig` cleanly:
    - Scales `maxOutputTokens` dynamically (`min(8192, max(4096, slide_count * 500))`) for dense Khmer UTF-8.
    - NEVER adds `thinkingConfig` to `lite` models (which reject it with HTTP 400).
    """
    max_tokens = min(PPT_MAX_OUTPUT_TOKENS, max(4096, int(slide_count) * 500))
    cfg: Dict[str, Any] = {
        "temperature": 0.3,
        "maxOutputTokens": max_tokens,
        "responseMimeType": "application/json",
    }
    if "lite" not in model_name.lower():
        cfg["thinkingConfig"] = {"thinkingBudget": 0}
    return cfg


def _stream_single_model_attempt(
    model_name: str,
    api_key: str,
    prompt: str,
    slide_count: int,
    deadline: float,
) -> Dict[str, Any]:
    """
    Executes one SSE streaming request for `(model_name, api_key)` using thread-local
    HTTP session, Auto-Healing HTTP 400 Retry (strip `thinkingConfig`, then `responseMimeType`),
    and resilient `parse_and_repair_slides_json`.
    """
    short_m = model_name.removeprefix("models/").removeprefix("gemini-")
    rem = deadline - time.monotonic()
    if rem <= 2.0:
        return {"ok": False, "status": None, "trace": f"{short_m}:BudgetExpired", "model": model_name, "parsed": None}

    safety_settings = [
        {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
        {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
        {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
        {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
    ]
    payload: Dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": _build_gen_config_for_model(model_name, slide_count),
        "safetySettings": safety_settings,
    }
    url = f"{GEMINI_API_BASE_V1BETA}/models/{model_name}:streamGenerateContent?alt=sse&key={api_key}"
    headers = {
        "Accept": "text/event-stream",
        "Content-Type": "application/json; charset=utf-8",
        "x-goog-api-key": api_key,
    }

    def _timeouts() -> Tuple[float, float]:
        r = max(2.0, deadline - time.monotonic())
        return (min(PPT_SSE_CONNECT_TIMEOUT_SEC, r), min(PPT_SSE_READ_TIMEOUT_SEC, r))

    resp = None
    try:
        resp = _vision_http_post(url, json=payload, headers=headers, timeout=_timeouts(), stream=True)

        # Auto-Healing HTTP 400 Retry 1: strip `thinkingConfig` (unless key itself is invalid)
        if resp.status_code == 400:
            err0 = (getattr(resp, "text", "") or "")[:180].replace("\n", " ")
            if "api key not valid" not in err0.lower() and "api_key_invalid" not in err0.lower():
                if "thinkingConfig" in payload["generationConfig"]:
                    print(f"[PPT HTTP 400 Retry -thinkingConfig] model={short_m}: {err0[:120]}")
                    try:
                        resp.close()
                    except Exception:
                        pass
                    payload["generationConfig"].pop("thinkingConfig", None)
                    resp = _vision_http_post(url, json=payload, headers=headers, timeout=_timeouts(), stream=True)

        # Auto-Healing HTTP 400 Retry 2: strip `responseMimeType`
        if resp.status_code == 400:
            err1 = (getattr(resp, "text", "") or "")[:180].replace("\n", " ")
            if "api key not valid" not in err1.lower() and "api_key_invalid" not in err1.lower():
                if "responseMimeType" in payload["generationConfig"]:
                    print(f"[PPT HTTP 400 Retry -responseMimeType] model={short_m}: {err1[:120]}")
                    try:
                        resp.close()
                    except Exception:
                        pass
                    payload["generationConfig"].pop("responseMimeType", None)
                    resp = _vision_http_post(url, json=payload, headers=headers, timeout=_timeouts(), stream=True)

        if resp.status_code != 200:
            code = resp.status_code
            err_snip = (getattr(resp, "text", "") or "")[:140].replace("\n", " ")
            print(f"[PPT SSE HTTP {code}] model={short_m}: {err_snip}")
            try:
                import gemini_key_manager as _gkm
                if hasattr(_gkm, "report_key_error"):
                    _gkm.report_key_error(api_key, status_code=code, error_text=err_snip)
            except Exception:
                pass
            return {"ok": False, "status": code, "trace": f"{short_m}:HTTP{code}", "model": model_name, "parsed": None}

        chunks: List[str] = []
        if hasattr(resp, "iter_lines"):
            for raw_line in resp.iter_lines(chunk_size=128, decode_unicode=False):
                if time.monotonic() > deadline:
                    break
                if not raw_line:
                    continue
                ln = (
                    raw_line.decode("utf-8", errors="replace").strip()
                    if isinstance(raw_line, bytes)
                    else str(raw_line).strip()
                )
                if not ln.startswith("data:"):
                    continue
                ds = ln[5:].strip()
                if not ds or ds == "[DONE]":
                    continue
                try:
                    pkt = json.loads(ds)
                    for cand in pkt.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            if part.get("text"):
                                chunks.append(str(part["text"]))
                except Exception:
                    continue
        else:
            raw_body = getattr(resp, "text", "") or ""
            for ln in raw_body.splitlines():
                s_ln = ln.strip()
                if s_ln.startswith("data:"):
                    try:
                        pkt = json.loads(s_ln[5:].strip())
                        for cand in pkt.get("candidates") or []:
                            for part in (cand.get("content") or {}).get("parts") or []:
                                if part.get("text"):
                                    chunks.append(str(part["text"]))
                    except Exception:
                        pass
            if not chunks and raw_body:
                chunks.append(raw_body)

        parsed = parse_and_repair_slides_json("".join(chunks), expected_count=slide_count)
        if parsed and isinstance(parsed.get("slides"), list) and len(parsed["slides"]) >= 2:
            return {"ok": True, "status": 200, "trace": f"{short_m}:OK", "model": model_name, "parsed": parsed}
        return {"ok": False, "status": 200, "trace": f"{short_m}:InvalidJSON", "model": model_name, "parsed": None}
    except Exception as e:
        return {"ok": False, "status": None, "trace": f"{short_m}:{type(e).__name__}", "model": model_name, "parsed": None}
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass


def generate_slides_via_gemini_sse(
    topic: str,
    slide_count: int,
    lang: str,
    extra_notes: str = "",
) -> Tuple[Optional[Dict[str, Any]], str, str]:
    """
    Runs Wave-1 Parallel Model Racing (`gemini-3.5-flash-lite` vs `gemini-3.1-flash-lite` across
    up to 2 API keys simultaneously) with HTTP 429 key rotation & HTTP 400 auto-healing,
    falling back to fast Flash models within `PPT_SSE_TOTAL_BUDGET_SEC`.
    """
    keys = _get_healthy_gemini_keys()
    if not keys:
        # Preserve backward test mocking compatibility if _iter_model_key_pairs is patched
        pairs = _iter_model_key_pairs()
        keys = [k for _, k in pairs]
    if not keys:
        return None, "", "មិនមាន GEMINI_API_KEY សម្រាប់បង្កើតស្លាយទេ"

    prompt = _build_deck_prompt(topic, slide_count, lang, extra_notes=extra_notes)
    deadline = time.monotonic() + PPT_SSE_TOTAL_BUDGET_SEC
    errors: List[str] = []

    def _run_model_with_key_rotation(model_name: str, initial_key_idx: int) -> Dict[str, Any]:
        tried = 0
        last_res: Dict[str, Any] = {"ok": False, "trace": f"{model_name}:NoKeys"}
        max_key_tries = min(2, len(keys))
        for offset in range(max_key_tries):
            if time.monotonic() >= deadline - 1.5:
                break
            k = keys[(initial_key_idx + offset) % len(keys)]
            tried += 1
            res = _stream_single_model_attempt(model_name, k, prompt, slide_count, deadline)
            last_res = res
            if res.get("ok"):
                return res
            if res.get("status") in (429, 400) and offset + 1 < max_key_tries:
                continue  # Rotate to another healthy key on quota/key error
            break
        return last_res

    # Respect custom patched `_iter_model_key_pairs` in unit tests if keys list came from there
    wave1_models: List[Tuple[str, int]] = [
        ("gemini-3.5-flash-lite", 0),
        ("gemini-3.1-flash-lite", 1 if len(keys) > 1 else 0),
    ]

    from concurrent.futures import FIRST_COMPLETED, wait as _wait
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        futs = [pool.submit(_run_model_with_key_rotation, m, kidx) for m, kidx in wave1_models]
        pending = set(futs)
        while pending and time.monotonic() < deadline - 1.5:
            done, pending = _wait(pending, timeout=max(0.5, deadline - time.monotonic()), return_when=FIRST_COMPLETED)
            for f in done:
                res = f.result()
                if res.get("ok") and res.get("parsed"):
                    norm = _normalize_slides_spec(res["parsed"], topic=topic, slide_count=slide_count, lang=lang)
                    return norm, str(res["model"]), ""
                errors.append(str(res.get("trace") or "Wave1Fail"))
    finally:
        pool.shutdown(wait=False)

    # Wave-2 Sequential Fallbacks with remaining budget
    wave2_models = [
        m for m in PREFERRED_VISION_MODELS
        if m not in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
    ]
    for idx, model_name in enumerate(wave2_models):
        if time.monotonic() >= deadline - 2.0:
            break
        res = _run_model_with_key_rotation(model_name, idx % len(keys))
        if res.get("ok") and res.get("parsed"):
            norm = _normalize_slides_spec(res["parsed"], topic=topic, slide_count=slide_count, lang=lang)
            return norm, str(res["model"]), ""
        errors.append(str(res.get("trace") or model_name))

    return None, "", " | ".join(errors[:6]) or "Gemini SSE generation failed"


# ---------------------------------------------------------------------------
# Real Internet Photo Fetcher + Smart Aspect-Ratio Crop (No Fake/Watermarked Pics)
# ---------------------------------------------------------------------------

def _validate_and_crop_photo(raw_bytes: bytes, target_w: int, target_h: int) -> Optional[bytes]:
    """
    Validates downloaded bytes are a real raster image >= 300px wide (rejecting SVG/GIF/icons),
    applies EXIF orientation, and aspect-crops (`ImageOps.fit` LANCZOS) to exact `(target_w, target_h)`.
    """
    if not raw_bytes or len(raw_bytes) < 2048:
        return None
    head = raw_bytes[:128].lstrip().lower()
    if head.startswith(b"<svg") or head.startswith(b"<!doctype") or head.startswith(b"<html") or head.startswith(b"gif8"):
        return None
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(raw_bytes)) as im:
            fmt = (im.format or "").upper()
            if fmt in {"GIF", "ICO", "SVG"}:
                return None
            im = ImageOps.exif_transpose(im)
            if im.width < 300 or im.height < 200:
                return None
            rgb = im.convert("RGB")
            fitted = ImageOps.fit(
                rgb,
                (max(120, target_w), max(120, target_h)),
                method=Image.Resampling.LANCZOS,
            )
            out = io.BytesIO()
            fitted.save(out, format="JPEG", quality=86, optimize=True)
            return out.getvalue()
    except Exception:
        return None


def _candidate_urls_from_pexels(query: str) -> List[str]:
    key = (os.environ.get("PEXELS_API_KEY") or "").strip()
    if not key:
        return []
    try:
        r = _vision_http_get(
            f"https://api.pexels.com/v1/search?query={quote_plus(query)}&per_page=5",
            headers={"Authorization": key},
            timeout=PHOTO_FETCH_TIMEOUT_SEC,
        )
        if r.status_code == 200:
            photos = (r.json() or {}).get("photos") or []
            return [
                str((p.get("src") or {}).get("large") or (p.get("src") or {}).get("medium") or "")
                for p in photos
                if isinstance(p, dict)
            ]
    except Exception:
        pass
    return []


def _candidate_urls_from_unsplash(query: str) -> List[str]:
    key = (os.environ.get("UNSPLASH_ACCESS_KEY") or "").strip()
    if not key:
        return []
    try:
        r = _vision_http_get(
            f"https://api.unsplash.com/search/photos?query={quote_plus(query)}&per_page=5",
            headers={"Authorization": f"Client-ID {key}"},
            timeout=PHOTO_FETCH_TIMEOUT_SEC,
        )
        if r.status_code == 200:
            res = (r.json() or {}).get("results") or []
            return [str((p.get("urls") or {}).get("regular") or "") for p in res if isinstance(p, dict)]
    except Exception:
        pass
    return []


def _candidate_urls_from_openverse(query: str) -> List[str]:
    try:
        r = _vision_http_get(
            f"https://api.openverse.org/v1/images/?q={quote_plus(query)}&page_size=5&license_type=commercial,modification",
            headers={"User-Agent": "KhmerStudyBot/1.0 (+https://t.me/)"},
            timeout=PHOTO_FETCH_TIMEOUT_SEC,
        )
        if r.status_code == 200:
            res = (r.json() or {}).get("results") or []
            urls: List[str] = []
            for p in res:
                if not isinstance(p, dict):
                    continue
                u = str(p.get("url") or p.get("thumbnail") or "").strip()
                if u and not u.lower().endswith((".svg", ".gif")):
                    urls.append(u)
            return urls
    except Exception:
        pass
    return []


def _candidate_urls_from_wikimedia(query: str) -> List[str]:
    try:
        r = _vision_http_get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": f"{query} filetype:bitmap",
                "gsrnamespace": "6",
                "gsrlimit": "6",
                "prop": "imageinfo",
                "iiprop": "url|mime|size",
                "iiurlwidth": "1200",
                "format": "json",
            },
            headers={"User-Agent": "KhmerStudyBot/1.0 (https://github.com/parkjaeha1827-jpg)"},
            timeout=PHOTO_FETCH_TIMEOUT_SEC,
        )
        if r.status_code == 200:
            pages = ((r.json() or {}).get("query") or {}).get("pages") or {}
            urls: List[str] = []
            for p in pages.values():
                for ii in p.get("imageinfo") or []:
                    mime = str(ii.get("mime") or "").lower()
                    if mime not in ("image/jpeg", "image/png", "image/webp"):
                        continue
                    w = int(ii.get("width") or 0)
                    if w and w < 300:
                        continue
                    u = str(ii.get("thumburl") or ii.get("url") or "").strip()
                    if u:
                        urls.append(u)
            return urls
    except Exception:
        pass
    return []


def _candidate_urls_from_wikipedia(query: str) -> List[str]:
    try:
        r = _vision_http_get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": query,
                "gsrlimit": "5",
                "prop": "pageimages",
                "pithumbsize": "1200",
                "format": "json",
            },
            headers={"User-Agent": "KhmerStudyBot/1.0 (https://github.com/parkjaeha1827-jpg)"},
            timeout=PHOTO_FETCH_TIMEOUT_SEC,
        )
        if r.status_code == 200:
            pages = ((r.json() or {}).get("query") or {}).get("pages") or {}
            urls: List[str] = []
            for p in pages.values():
                th = p.get("thumbnail") or {}
                src = str(th.get("source") or "").strip()
                if src and not src.lower().endswith((".svg", ".gif")):
                    urls.append(src)
            return urls
    except Exception:
        pass
    return []


def fetch_real_internet_photo(
    query: str,
    target_w: int = 1200,
    target_h: int = 750,
    used_urls: Optional[set] = None,
    url_lock: Optional[threading.Lock] = None,
) -> Optional[bytes]:
    """
    Fetches a real landscape/subject photograph from Pexels/Unsplash (if env keys configured)
    or zero-key Openverse -> Wikimedia Commons -> Wikipedia PageImages, deduplicates URLs across
    the presentation (`used_urls`), and smart-crops with Pillow LANCZOS to exact `(target_w, target_h)`.
    """
    q = re.sub(r"\s+", " ", (query or "").strip())
    if not q:
        return None

    sources = (
        _candidate_urls_from_pexels,
        _candidate_urls_from_unsplash,
        _candidate_urls_from_openverse,
        _candidate_urls_from_wikimedia,
        _candidate_urls_from_wikipedia,
    )
    tried_urls: set = set()
    for src_fn in sources:
        urls = src_fn(q)
        for u in urls[:8]:
            if not u or u in tried_urls:
                continue
            if used_urls is not None:
                if url_lock is not None:
                    with url_lock:
                        already = u in used_urls
                else:
                    already = u in used_urls
                if already:
                    continue
            tried_urls.add(u)
            try:
                resp = _vision_http_get(
                    u,
                    headers={"User-Agent": "KhmerStudyBot/1.0"},
                    timeout=PHOTO_FETCH_TIMEOUT_SEC,
                )
                if resp.status_code != 200:
                    continue
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if "svg" in ctype or "gif" in ctype or "html" in ctype:
                    continue
                cropped = _validate_and_crop_photo(resp.content, target_w=target_w, target_h=target_h)
                if cropped:
                    if used_urls is not None:
                        if url_lock is not None:
                            with url_lock:
                                if u in used_urls:
                                    continue
                                used_urls.add(u)
                        else:
                            used_urls.add(u)
                    return cropped
            except Exception:
                continue
    return None


# ---------------------------------------------------------------------------
# Template Slide Selector & PowerPoint (.pptx) Injector
# ---------------------------------------------------------------------------

def select_template_indices(slides_spec: List[Dict[str, Any]]) -> List[int]:
    """
    Maps `N` slide specs cleanly to `N` UNIQUE 1-based template slide indices (1..33;
    never icon asset sheets 34..37) preserving presentation flow: Cover -> Agenda -> Body -> Closing.
    """
    n = len(slides_spec)
    selected: List[int] = [0] * n
    used: set = set()

    # Reserve Cover (1) and Closing (33)
    selected[0] = 1
    used.add(1)
    if n >= 2:
        selected[-1] = 33
        used.add(33)

    # Fallback priority pool across 3..32
    fallback_order = [
        2, 8, 5, 6, 7, 16, 14, 9, 10, 11, 20, 23, 25, 27, 28,
        30, 17, 26, 22, 24, 29, 32, 31, 4, 13, 19, 21, 15, 18, 12, 3,
    ]

    for i in range(1, max(1, n - 1)):
        role = str(slides_spec[i].get("template_role") or "cards_grid")
        pool = list(TEMPLATE_CATALOG.get(role) or [])
        # On slide index 1 when n >= 5, strongly prefer Agenda (2)
        if i == 1 and n >= 5 and 2 not in used:
            chosen = 2
        else:
            chosen = next((cand for cand in pool if cand not in used and cand not in (1, 33)), 0)
            if not chosen:
                chosen = next((cand for cand in fallback_order if cand not in used), 0)
        selected[i] = chosen
        if chosen:
            used.add(chosen)

    return selected


def _fetch_all_deck_photos_parallel(
    slides_spec: List[Dict[str, Any]],
    tpl_indices: List[int],
) -> Dict[Tuple[int, int], bytes]:
    """
    Builds distinct per-slot `(slide_pos, slot_idx) -> (query, target_px_w, target_px_h)` jobs
    and downloads unique photos concurrently inside `PHOTO_FETCH_TOTAL_BUDGET_SEC`.
    """
    jobs: Dict[Tuple[int, int], Tuple[str, int, int]] = {}
    used_queries: set = set()
    for pos, (s_spec, tpl_num) in enumerate(zip(slides_spec, tpl_indices)):
        slots = SLIDE_PHOTO_SLOT_COUNT.get(tpl_num, 0)
        if slots <= 0:
            continue
        base_queries = [str(q).strip() for q in (s_spec.get("image_queries") or []) if str(q).strip()]
        items = s_spec.get("items") or []
        for slot_idx in range(slots):
            if slot_idx < len(base_queries):
                q = base_queries[slot_idx]
            elif slot_idx < len(items) and (items[slot_idx].get("heading") or "").isascii():
                q = f"{items[slot_idx]['heading']} {base_queries[0] if base_queries else ''}".strip()
            else:
                q_seed = base_queries[0] if base_queries else "science education photography"
                q = f"{q_seed} view {slot_idx + 1}" if q_seed in used_queries else q_seed
            used_queries.add(q)
            if tpl_num in (1, 27):
                tw, th = 1400, 788
            elif tpl_num in (8, 10, 25):
                tw, th = 620, 860
            elif tpl_num in (13, 16, 23, 30):
                tw, th = 820, 480
            else:
                tw, th = 640, 560
            jobs[(pos, slot_idx)] = (q, tw, th)

    if not jobs:
        return {}

    used_urls: set = set()
    url_lock = threading.Lock()
    results: Dict[Tuple[int, int], bytes] = {}
    pool = ThreadPoolExecutor(max_workers=5)
    try:
        def _run_fetch(q: str, tw: int, th: int) -> Optional[bytes]:
            try:
                return fetch_real_internet_photo(q, tw, th, used_urls=used_urls, url_lock=url_lock)
            except TypeError:
                return fetch_real_internet_photo(q, tw, th)

        fut_map = {
            key: pool.submit(_run_fetch, q, tw, th)
            for key, (q, tw, th) in jobs.items()
        }
        futures_wait(fut_map.values(), timeout=PHOTO_FETCH_TOTAL_BUDGET_SEC)
        for key, fut in fut_map.items():
            if fut.done():
                try:
                    data = fut.result()
                    if data:
                        results[key] = data
                except Exception:
                    pass
    finally:
        pool.shutdown(wait=False)
    return results


def iter_all_shapes(container: Any):
    """
    Recursively yields `(parent_group_or_none, shape)` across top-level shapes and nested
    `MSO_SHAPE_TYPE.GROUP` containers.
    """
    shapes = getattr(container, "shapes", None)
    if shapes is None:
        return
    parent = container if getattr(container, "shape_type", None) and container.shape_type.name == "GROUP" else None
    for sh in shapes:
        yield parent, sh
        if getattr(sh, "shape_type", None) and sh.shape_type.name == "GROUP":
            yield from iter_all_shapes(sh)


def _apply_font_to_run(
    run: Any,
    text: str,
    font_sz_pt: Optional[float] = None,
    is_big_title: bool = False,
    bold: Optional[bool] = None,
    color_rgb: Optional[Tuple[int, int, int]] = None,
) -> None:
    from lxml import etree
    from pptx.dml.color import RGBColor
    from pptx.oxml.ns import qn
    from pptx.util import Pt

    has_khmer = bool(_KHMER_CHAR_RE.search(text or ""))
    if font_sz_pt:
        run.font.size = Pt(font_sz_pt)
    if bold is not None:
        run.font.bold = bold
    if color_rgb is not None:
        run.font.color.rgb = RGBColor(*color_rgb)

    kh_font = "Khmer OS Moul Light" if is_big_title else "Khmer OS Battambang"
    en_font = "Times New Roman"

    # English & Latin letters/digits ALWAYS use `Times New Roman` (`a:latin`),
    # while Khmer Complex Script uses `Khmer OS Moul Light` / `Khmer OS Battambang` (`a:cs`).
    run.font.name = kh_font if has_khmer else en_font
    rPr = run._r.get_or_add_rPr()
    for tag, typeface in (
        ("a:latin", en_font),
        ("a:ea", kh_font if has_khmer else en_font),
        ("a:cs", kh_font if has_khmer else en_font),
    ):
        el = rPr.find(qn(tag))
        if el is None:
            el = etree.SubElement(rPr, qn(tag))
        el.set("typeface", typeface)


def _set_shape_text(
    shape: Any,
    new_text: str,
    max_chars_before_shrink: int = 85,
    is_big_title: bool = False,
    fixed_pt: Optional[float] = None,
    bold: Optional[bool] = None,
    align: Any = None,
    color_rgb: Optional[Tuple[int, int, int]] = None,
    v_anchor: Any = None,
) -> None:
    if hasattr(shape, "paragraphs"):
        tf = shape
    elif hasattr(shape, "has_text_frame"):
        if not shape.has_text_frame:
            return
        tf = shape.text_frame
    elif hasattr(shape, "text_frame"):
        tf = shape.text_frame
    else:
        return
    from pptx.util import Pt

    try:
        tf.word_wrap = True
        if v_anchor is not None:
            if hasattr(shape, "vertical_anchor"):
                shape.vertical_anchor = v_anchor
            else:
                tf.vertical_anchor = v_anchor
        elif is_big_title:
            from pptx.enum.text import MSO_ANCHOR
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf.margin_top = Pt(1)
            tf.margin_bottom = Pt(1)
    except Exception:
        pass
    clean = (new_text or "").strip()
    if not tf.paragraphs:
        tf.text = clean
        return

    p0 = tf.paragraphs[0]
    base_pt: Optional[float] = None
    for p in tf.paragraphs:
        for r in p.runs:
            if r.font.size:
                base_pt = float(r.font.size.pt)
                break
        if base_pt:
            break

    has_khmer = bool(_KHMER_CHAR_RE.search(clean))
    if fixed_pt is not None:
        adj_pt = fixed_pt
    elif is_big_title:
        # Auto-fit big header titles so Khmer Moul Light never overflows top edge or overlaps subtitle
        if has_khmer:
            if len(clean) > 32:
                adj_pt = 17.0
            elif len(clean) > 22:
                adj_pt = 19.0
            else:
                adj_pt = 22.0
        else:
            max_en = min(base_pt or 30.0, 30.0)
            if len(clean) > 34:
                adj_pt = min(max_en, 21.0)
            elif len(clean) > 24:
                adj_pt = min(max_en, 24.0)
            else:
                adj_pt = max_en
    else:
        adj_pt = base_pt
        if adj_pt and clean and len(clean) > max_chars_before_shrink:
            scale = max(0.74, min(0.92, max_chars_before_shrink / float(len(clean) + 12)))
            adj_pt = round(max(9.0, adj_pt * scale), 1)
        elif adj_pt and has_khmer and adj_pt > 24.0:
            adj_pt = 22.0

    lines = [ln.strip() for ln in clean.split("\n")] if "\n" in clean else [clean]
    if p0.runs:
        p0.runs[0].text = lines[0]
        _apply_font_to_run(p0.runs[0], lines[0], font_sz_pt=adj_pt, is_big_title=is_big_title, bold=bold, color_rgb=color_rgb)
        for extra_r in p0.runs[1:]:
            extra_r.text = ""
    else:
        r0 = p0.add_run()
        r0.text = lines[0]
        _apply_font_to_run(r0, lines[0], font_sz_pt=adj_pt, is_big_title=is_big_title, bold=bold, color_rgb=color_rgb)
    if align is not None:
        try:
            p0.alignment = align
        except Exception:
            pass

    # Support optional multi-line bullets cleanly when explicitly separated by \n
    for idx_l in range(1, len(tf.paragraphs)):
        ep = tf.paragraphs[idx_l]
        if idx_l < len(lines):
            val_l = lines[idx_l]
            if ep.runs:
                ep.runs[0].text = val_l
                _apply_font_to_run(ep.runs[0], val_l, font_sz_pt=adj_pt, is_big_title=False, bold=bold, color_rgb=color_rgb)
                for er in ep.runs[1:]:
                    er.text = ""
            else:
                nr = ep.add_run()
                nr.text = val_l
                _apply_font_to_run(nr, val_l, font_sz_pt=adj_pt, is_big_title=False, bold=bold, color_rgb=color_rgb)
            if align is not None:
                try:
                    ep.alignment = align
                except Exception:
                    pass
        else:
            for r in ep.runs:
                r.text = ""
    # Append extra paragraphs if multi-line summary exceeds existing paragraph slots
    for idx_l in range(len(tf.paragraphs), len(lines)):
        np = tf.add_paragraph()
        if align is not None:
            try:
                np.alignment = align
            except Exception:
                pass
        nr = np.add_run()
        nr.text = lines[idx_l]
        _apply_font_to_run(nr, lines[idx_l], font_sz_pt=adj_pt, is_big_title=False, bold=bold, color_rgb=color_rgb)


def _is_forbidden_placeholder_text(txt: str) -> bool:
    norm = re.sub(r"\s+", " ", (txt or "")).strip().lower()
    if not norm:
        return False
    if norm in _STANDALONE_PLACEHOLDER_TOKENS:
        return True
    if any(wm in norm for wm in _WATERMARK_EXACT_REMOVE):
        return True
    if any(dm in norm for dm in _DUMMY_PLACEHOLDER_PATTERNS):
        return True
    return False


def _enforce_all_runs_fonts(slide: Any) -> None:
    """Walks every text run (including Groups & Table cells) to enforce `Times New Roman` on Latin/English."""
    from lxml import etree
    from pptx.oxml.ns import qn

    def _fix_tf(tf: Any) -> None:
        for p in tf.paragraphs:
            for r in p.runs:
                t = r.text or ""
                if not t:
                    continue
                has_kh = bool(_KHMER_CHAR_RE.search(t))
                sz = float(r.font.size.pt) if r.font.size else 12.0
                if not has_kh:
                    r.font.name = "Times New Roman"
                rPr = r._r.get_or_add_rPr()
                for tag, tf_name in (
                    ("a:latin", "Times New Roman"),
                    ("a:cs", ("Khmer OS Moul Light" if sz >= 20.0 else "Khmer OS Battambang") if has_kh else "Times New Roman"),
                ):
                    el = rPr.find(qn(tag))
                    if el is None:
                        el = etree.SubElement(rPr, qn(tag))
                    if not has_kh or tag == "a:latin" or "khmer" not in (el.get("typeface") or "").lower():
                        el.set("typeface", tf_name)

    for _parent, sh in iter_all_shapes(slide):
        if sh.has_text_frame:
            _fix_tf(sh.text_frame)
        if getattr(sh, "has_table", False):
            for row in sh.table.rows:
                for cell in row.cells:
                    if not getattr(cell, "is_spanned", False):
                        _fix_tf(cell.text_frame)


def _scrub_watermarks_and_unused_dummy(slide: Any) -> None:
    """Removes known template watermarks/logos and blanks out unreplaced placeholder prompts recursively."""
    to_remove: List[Any] = []
    for parent, sh in iter_all_shapes(slide):
        # Top-right LogoType PNG on cover slide (8.6, 0.24, 1.03, 0.25)
        if parent is None and sh.shape_type.name == "PICTURE":
            left_in = sh.left / 914400.0
            top_in = sh.top / 914400.0
            w_in = sh.width / 914400.0
            h_in = sh.height / 914400.0
            if left_in >= 7.5 and top_in <= 0.7 and w_in <= 1.6 and h_in <= 0.6:
                to_remove.append(sh)
                continue
        if sh.has_text_frame and _is_forbidden_placeholder_text(sh.text):
            low = re.sub(r"\s+", " ", (sh.text or "")).strip().lower()
            if parent is None and any(wm in low for wm in _WATERMARK_EXACT_REMOVE):
                to_remove.append(sh)
            else:
                _set_shape_text(sh, "")
        if getattr(sh, "has_table", False):
            for row in sh.table.rows:
                for cell in row.cells:
                    if not getattr(cell, "is_spanned", False) and _is_forbidden_placeholder_text(cell.text):
                        _set_shape_text(cell, "")
    for sh in to_remove:
        try:
            sp = sh._element
            sp.getparent().remove(sp)
        except Exception:
            pass


def sweep_remaining_placeholders(prs: Any, slides_spec: List[Dict[str, Any]], lang: str) -> int:
    """
    Final audit pass across EVERY Slide, Shape, GroupShape, and TableCell:
    replaces/removes any stray template dummy text (`Insert the title`, `Name Here`, `Content`, etc.)
    and enforces bilingual font rules (`Times New Roman` for English) — guarantees 0% leftover dummy text.
    """
    cleared = 0
    for idx, slide in enumerate(prs.slides):
        spec = slides_spec[idx] if idx < len(slides_spec) else {}
        sub_fallback = spec.get("subtitle") or ("សង្ខេបខ្លឹមសារ" if lang == "kh" else "Overview")
        for _parent, sh in iter_all_shapes(slide):
            if sh.has_text_frame and _is_forbidden_placeholder_text(sh.text):
                low = (sh.text or "").strip().lower()
                if "insert the title" in low:
                    _set_shape_text(sh, sub_fallback, fixed_pt=12.5)
                else:
                    _set_shape_text(sh, "")
                cleared += 1
            if getattr(sh, "has_table", False):
                for row in sh.table.rows:
                    for cell in row.cells:
                        if not getattr(cell, "is_spanned", False) and _is_forbidden_placeholder_text(cell.text):
                            _set_shape_text(cell, "—", fixed_pt=10.5)
                            cleared += 1
        _enforce_all_runs_fonts(slide)
    return cleared


def _iter_group_text_shapes(group_shape: Any) -> List[Any]:
    out: List[Any] = []
    for s in group_shape.shapes:
        if s.shape_type.name == "GROUP":
            out.extend(_iter_group_text_shapes(s))
        elif getattr(s, "has_text_frame", False):
            out.append(s)
    return out


def _collect_content_groups(slide: Any) -> List[Tuple[Optional[Any], Optional[Any]]]:
    """
    Finds grouped `(heading_shape, body_shape)` text pairs sorted cleanly top-to-bottom, left-to-right.
    """
    pairs: List[Tuple[int, int, Optional[Any], Optional[Any]]] = []
    for sh in slide.shapes:
        if sh.shape_type.name != "GROUP":
            continue
        txt_shapes = [s for s in _iter_group_text_shapes(sh) if (s.text or "").strip()]
        if not txt_shapes:
            continue
        # Sort by top coordinate inside group: top-most concise label is heading, bottom is body
        txt_shapes.sort(key=lambda x: (x.top, len(x.text or "")))
        if len(txt_shapes) >= 2:
            head_sh = txt_shapes[0]
            body_sh = txt_shapes[-1]
            # Handle Slide 2/5/10/22 where TextBox heading has height ~0.3in cleanly above body
            if (txt_shapes[1].top - txt_shapes[0].top) <= 0 or len(txt_shapes[1].text or "") < len(txt_shapes[0].text or ""):
                # Verify via template text pattern ("Your Text Here" vs "You can simply...")
                if "your text" in (txt_shapes[1].text or "").lower():
                    head_sh, body_sh = txt_shapes[1], txt_shapes[0]
            pairs.append((sh.top, sh.left, head_sh, body_sh))
        else:
            pairs.append((sh.top, sh.left, txt_shapes[0], None))
    pairs.sort(key=lambda x: (x[0] // 457200, x[1]))
    return [(h, b) for _, _, h, b in pairs]


def _replace_cover_background_photo(slide: Any, photo_bytes: bytes) -> None:
    """Safely updates the Cover Slide layout background raster blob (`rId2`) with real cropped photo."""
    try:
        layout = slide.slide_layout
        for rId, rel in layout.part.rels.items():
            if "image" in rel.reltype:
                target = rel.target_part
                if len(getattr(target, "blob", b"")) > 50000:
                    target._blob = photo_bytes
                    break
    except Exception as e:
        print(f"[PPT Cover BG Replace SafeFallback] {e}")


def _populate_template_slide(
    slide: Any,
    tpl_num: int,
    spec: Dict[str, Any],
    photo_map: Dict[Tuple[int, int], bytes],
    slide_pos: int,
    lang: str,
) -> None:
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN

    title = spec.get("title") or ""
    subtitle = spec.get("subtitle") or ("សង្ខេបខ្លឹមសារ" if lang == "kh" else "Overview")
    items = spec.get("items") or []
    stats = spec.get("stats") or []
    tbl_data = spec.get("table") or {}

    # 1. Cover Slide (1)
    if tpl_num == 1:
        for _p, sh in iter_all_shapes(slide):
            if sh.has_text_frame:
                low = (sh.text or "").lower()
                if "free ppt" in low:
                    _set_shape_text(sh, title, max_chars_before_shrink=40, is_big_title=True)
                elif "insert the title" in low:
                    _set_shape_text(sh, subtitle, fixed_pt=13.5, is_big_title=False)
                elif "free-powerpoint-templates" in low:
                    _set_shape_text(sh, "")
        cov_pic = photo_map.get((slide_pos, 0))
        if cov_pic:
            _replace_cover_background_photo(slide, cov_pic)
        _scrub_watermarks_and_unused_dummy(slide)
        return

    # 2. Insert real photos into Picture Placeholders (`placeholder_format.type == PICTURE`)
    pic_phs = [
        sh
        for sh in slide.shapes
        if getattr(sh, "is_placeholder", False) and sh.placeholder_format.type.name == "PICTURE"
    ]
    pic_phs.sort(key=lambda s: (s.top // 457200, s.left))
    fallback_photos = list(photo_map.values())
    for slot_idx, ph in enumerate(pic_phs):
        img_bytes = photo_map.get((slide_pos, slot_idx))
        if not img_bytes and fallback_photos:
            img_bytes = fallback_photos[slot_idx % len(fallback_photos)]
        if img_bytes:
            try:
                ph.insert_picture(io.BytesIO(img_bytes))
            except Exception as e:
                print(f"[PPT insert_picture skip] slide={slide_pos+1} slot={slot_idx}: {e}")

    # 3. Closing Slide (33)
    if tpl_num == 33:
        phs = sorted(
            [s for s in slide.shapes if s.has_text_frame and getattr(s, "is_placeholder", False)],
            key=lambda s: s.top,
        )
        if phs:
            _set_shape_text(phs[0], title, max_chars_before_shrink=30, is_big_title=True)
        if len(phs) >= 2:
            _set_shape_text(phs[1], subtitle, fixed_pt=13.5)
        _scrub_watermarks_and_unused_dummy(slide)
        return

    # 4. Subtitle Fill Everywhere (`Insert the title of your subtitle Here` by text content!)
    sub_done = False
    consumed_ids: set = set()
    for _p, sh in iter_all_shapes(slide):
        if sh.has_text_frame and "insert the title" in (sh.text or "").lower():
            _set_shape_text(sh, subtitle, fixed_pt=12.5, is_big_title=False)
            consumed_ids.add(id(sh))
            sub_done = True

    # 5. Main Slide Header Title Fill (Placeholder or Slide 10/30 Title Box)
    main_title_done = False
    header_cands = sorted(
        [
            s
            for s in slide.shapes
            if s.has_text_frame
            and id(s) not in consumed_ids
            and getattr(s, "is_placeholder", False)
            and s.placeholder_format.type.name != "PICTURE"
        ],
        key=lambda s: (s.top, s.left),
    )
    for sh in header_cands:
        low = (sh.text or "").lower()
        if ("name" in low and "here" in low) or low.strip() == "content":
            continue
        _set_shape_text(sh, title, max_chars_before_shrink=36, is_big_title=True)
        consumed_ids.add(id(sh))
        main_title_done = True
        break

    if not main_title_done:
        for sh in sorted([s for s in slide.shapes if s.has_text_frame and id(s) not in consumed_ids], key=lambda x: x.top):
            low = (sh.text or "").lower()
            if "portfolio" in low or "modern" in low or "agenda" in low:
                _set_shape_text(sh, title, max_chars_before_shrink=36, is_big_title=True)
                consumed_ids.add(id(sh))
                main_title_done = True
                break

    # 6. Special Focus Box: Slide 5 (`PowerPoint Presentation` under left red circle)
    if tpl_num == 5:
        for sh in slide.shapes:
            if sh.has_text_frame and "powerpoint" in (sh.text or "").lower():
                focal = (items[0].get("heading") if items else "") or title
                _set_shape_text(sh, _clamp_str(focal, 28), fixed_pt=14.5, bold=True, align=PP_ALIGN.CENTER)
                consumed_ids.add(id(sh))

    # 7. Tables (Slide 20 9x4 comparison table & Slide 15 pricing cards)
    tables = [sh.table for sh in slide.shapes if getattr(sh, "has_table", False)]
    if tables:
        if len(tables) == 1:
            t = tables[0]
            headers = list(tbl_data.get("headers") or [])
            default_hdrs = (
                ["លក្ខណៈ", "ទិន្នន័យសំខាន់", "ការប្រៀបធៀប", "សម្គាល់"]
                if lang == "kh"
                else ["Feature", "Aspect A", "Aspect B", "Highlight"]
            )
            while len(headers) < len(t.columns):
                headers.append(default_hdrs[len(headers) % len(default_hdrs)])
            for c_idx in range(len(t.columns)):
                _set_shape_text(
                    t.cell(0, c_idx),
                    headers[c_idx],
                    fixed_pt=11.0,
                    bold=True,
                    align=PP_ALIGN.CENTER,
                    color_rgb=(255, 255, 255),
                    v_anchor=MSO_ANCHOR.MIDDLE,
                )

            raw_rows = list(tbl_data.get("rows") or [])
            # Build 4 complete row blocks matching Slide 20's merged pairs (r1+r2, r3+r4, r5+r6, r7+r8)
            for idx_it, it in enumerate(items):
                if len(raw_rows) >= 4:
                    break
                raw_rows.append([
                    it.get("heading") or f"{idx_it+1}",
                    it.get("label") or ("សំខាន់" if lang == "kh" else "Key"),
                    _clamp_str(it.get("detail") or title, 28),
                    "✓",
                ])
            while len(raw_rows) < 4:
                r_i = len(raw_rows) + 1
                raw_rows.append([f"#{r_i}", _clamp_str(title, 18), "✓", "—"])

            if len(t.rows) >= 9:
                for g_idx in range(4):
                    r_top = 1 + g_idx * 2
                    r_sub = r_top + 1
                    row_vals = raw_rows[g_idx]
                    _set_shape_text(
                        t.cell(r_top, 0),
                        row_vals[0] if len(row_vals) > 0 else f"#{g_idx+1}",
                        fixed_pt=10.5,
                        bold=True,
                        align=PP_ALIGN.CENTER,
                        v_anchor=MSO_ANCHOR.MIDDLE,
                    )
                    for c_idx in range(1, len(t.columns)):
                        main_v = row_vals[c_idx] if c_idx < len(row_vals) and row_vals[c_idx] else "—"
                        _set_shape_text(
                            t.cell(r_top, c_idx),
                            main_v,
                            fixed_pt=10.5,
                            align=PP_ALIGN.CENTER,
                            v_anchor=MSO_ANCHOR.MIDDLE,
                        )
                        sub_txt = headers[c_idx][:14] if c_idx < len(headers) else "—"
                        _set_shape_text(
                            t.cell(r_sub, c_idx),
                            sub_txt,
                            fixed_pt=9.5,
                            align=PP_ALIGN.CENTER,
                            v_anchor=MSO_ANCHOR.MIDDLE,
                        )
            else:
                for r_idx in range(1, len(t.rows)):
                    row_vals = raw_rows[(r_idx - 1) % len(raw_rows)]
                    for c_idx in range(len(t.columns)):
                        if not getattr(t.cell(r_idx, c_idx), "is_spanned", False):
                            val = row_vals[c_idx] if c_idx < len(row_vals) else "—"
                            _set_shape_text(t.cell(r_idx, c_idx), val, fixed_pt=10.5, align=PP_ALIGN.CENTER, v_anchor=MSO_ANCHOR.MIDDLE)
        else:
            # Slide 15: 4 table cards (fill title row 0, 4 point rows 2..5, footer badge row 7)
            for t_idx, t in enumerate(tables):
                it = items[t_idx] if t_idx < len(items) else {"heading": f"0{t_idx+1}", "detail": subtitle, "label": f"0{t_idx+1}"}
                _set_shape_text(t.cell(0, 0), it.get("heading") or f"0{t_idx+1}", fixed_pt=12.0, bold=True, align=PP_ALIGN.CENTER, color_rgb=(255, 255, 255))
                det = it.get("detail") or subtitle
                parts = [p.strip() for p in re.split(r"[,;។•]", det) if p.strip()]
                while len(parts) < 4:
                    parts.append(_clamp_str(it.get("heading") or title, 22))
                for r_idx in range(2, min(6, len(t.rows))):
                    val = parts[r_idx - 2]
                    for c_idx in range(len(t.columns)):
                        cell = t.cell(r_idx, c_idx)
                        if not getattr(cell, "is_spanned", False) and (cell.text or "").strip():
                            _set_shape_text(cell, val, fixed_pt=10.0, align=PP_ALIGN.CENTER)
                            break
                if len(t.rows) > 7 and not getattr(t.cell(7, 0), "is_spanned", False):
                    _set_shape_text(t.cell(7, 0), it.get("label") or f"0{t_idx+1}", fixed_pt=12.5, bold=True, align=PP_ALIGN.CENTER)

    # 8. KPI Percentages (Slides 9, 17, 19) -> keep single-line centered 13.5-14pt
    pct_boxes = sorted(
        [sh for sh in slide.shapes if sh.has_text_frame and "%" in (sh.text or "")],
        key=lambda s: s.left,
    )
    for idx, pbox in enumerate(pct_boxes):
        val = (stats[idx].get("value") if idx < len(stats) else "") or (items[idx].get("label") if idx < len(items) else "") or f"{min(95, 45 + idx * 15)}%"
        sz_pct = 12.5 if len(val) > 5 else 14.0
        _set_shape_text(pbox, val, fixed_pt=sz_pct, bold=True, align=PP_ALIGN.CENTER, v_anchor=MSO_ANCHOR.MIDDLE)
        consumed_ids.add(id(pbox))

    # 9. Slide 9 Special Groups (`Group 53`: 4 left bar labels; `Group 58`: 4-point right summary)
    if tpl_num == 9:
        s_list = stats[:4] or [
            {"value": f"{25*(i+1)}%", "label": it.get("heading") or f"#{i+1}", "detail": it.get("detail") or ""}
            for i, it in enumerate(items[:4])
        ]
        while len(s_list) < 4:
            k = len(s_list)
            fallback_it = items[k] if k < len(items) else {}
            s_list.append({
                "value": fallback_it.get("label") or f"#{k+1}",
                "label": fallback_it.get("heading") or title[:18],
                "detail": fallback_it.get("detail") or subtitle,
            })
        for sh in slide.shapes:
            if sh.shape_type.name != "GROUP":
                continue
            sub_txts = [c for c in _iter_group_text_shapes(sh)]
            joined_low = " ".join((c.text or "").lower() for c in sub_txts)
            if "contents a" in joined_low:
                sub_txts.sort(key=lambda c: c.top)
                for idx_c, ch_box in enumerate(sub_txts[:4]):
                    lbl = s_list[idx_c].get("label") or f"#{idx_c+1}"
                    _set_shape_text(ch_box, _clamp_str(lbl, 20), fixed_pt=10.0, align=PP_ALIGN.RIGHT)
                    consumed_ids.add(id(ch_box))
            elif "this text can be replaced" in joined_low or "your text" in joined_low:
                sub_txts.sort(key=lambda c: c.top)
                if sub_txts:
                    sum_head = "សង្ខេបទិន្នន័យសំខាន់ៗ" if lang == "kh" else "Key Data Highlights"
                    _set_shape_text(sub_txts[0], sum_head, fixed_pt=13.0, bold=True)
                    consumed_ids.add(id(sub_txts[0]))
                if len(sub_txts) >= 2:
                    bullets = [
                        f"• {st.get('label', '')} ({st.get('value', '')}): {st.get('detail') or subtitle}"
                        for st in s_list[:4]
                    ]
                    _set_shape_text(sub_txts[1], "\n".join(bullets), fixed_pt=10.5)
                    consumed_ids.add(id(sub_txts[1]))

    # 10. Slide 6 (`photo_cards`) -> fill ALL 4 `Name Here`, ALL 4 descriptions, ALL 4 `Content` pill buttons
    if tpl_num == 6:
        name_boxes = sorted(
            [s for s in slide.shapes if s.has_text_frame and "name" in (s.text or "").lower() and "here" in (s.text or "").lower()],
            key=lambda s: s.left,
        )
        pill_boxes = sorted(
            [s for s in slide.shapes if s.has_text_frame and (s.text or "").strip().lower() == "content"],
            key=lambda s: s.left,
        )
        desc_boxes = sorted(
            [s for s in slide.shapes if s.has_text_frame and "impress" in (s.text or "").lower()],
            key=lambda s: s.left,
        )
        for idx in range(4):
            it = items[idx] if idx < len(items) else {"heading": f"0{idx+1}", "detail": subtitle, "label": title[:14]}
            card_title = it.get("heading") or f"0{idx+1}"
            card_detail = it.get("detail") or subtitle
            card_tag = it.get("label") or (card_title.split()[0] if card_title else f"0{idx+1}")
            if idx < len(name_boxes):
                _set_shape_text(name_boxes[idx], _clamp_str(card_title, 22), fixed_pt=12.5, bold=True, align=PP_ALIGN.CENTER, color_rgb=(255, 255, 255), v_anchor=MSO_ANCHOR.MIDDLE)
                consumed_ids.add(id(name_boxes[idx]))
            if idx < len(desc_boxes):
                _set_shape_text(desc_boxes[idx], _clamp_str(card_detail, 95), fixed_pt=10.5)
                consumed_ids.add(id(desc_boxes[idx]))
            if idx < len(pill_boxes):
                _set_shape_text(pill_boxes[idx], _clamp_str(card_tag, 16), fixed_pt=10.5, bold=True, align=PP_ALIGN.CENTER, color_rgb=(255, 255, 255), v_anchor=MSO_ANCHOR.MIDDLE)
                consumed_ids.add(id(pill_boxes[idx]))
        _scrub_watermarks_and_unused_dummy(slide)
        return

    # 11. Fill Grouped `(Heading, Body)` Cards across Slides 2, 5, 7, 10, 11, 12, 14, 17, 18, 22, 25, 26, 27, 28, 29, 30, 31, 32
    groups = _collect_content_groups(slide)
    group_items: List[Dict[str, str]] = list(items)
    if tpl_num in (17, 26) and stats:
        group_items = [
            {"heading": f"{st.get('label', '')} ({st.get('value', '')})".strip(), "detail": st.get("detail") or subtitle}
            for st in stats
        ]
        if len(group_items) < len(groups) and items:
            for extra_it in items:
                if len(group_items) < len(groups):
                    group_items.append(extra_it)

    groups_filled_count = 0
    for g_idx, (head_sh, body_sh) in enumerate(groups):
        if (head_sh and id(head_sh) in consumed_ids) or (body_sh and id(body_sh) in consumed_ids):
            continue
        if g_idx < len(group_items):
            src = group_items[g_idx]
            groups_filled_count += 1
        elif tpl_num in (5, 29) and len(group_items) > 0:
            # Remove unused excess groups + matching icons rather than leaving blank empty icons!
            src = None
        else:
            src = {"heading": f"0{g_idx+1}", "detail": subtitle}

        if src is not None:
            if head_sh is not None:
                _set_shape_text(head_sh, src.get("heading") or "", max_chars_before_shrink=34, bold=True)
                consumed_ids.add(id(head_sh))
            if body_sh is not None:
                _set_shape_text(body_sh, src.get("detail") or "", max_chars_before_shrink=95)
                consumed_ids.add(id(body_sh))

    # Prune excess empty groups + matching icon circles on 6-card slides (5, 29) when fewer than 6 items provided
    if tpl_num in (5, 29) and len(group_items) < 6:
        all_groups = sorted(
            [s for s in slide.shapes if s.shape_type.name == "GROUP" and any("your text" in (c.text or "").lower() or not any(id(c) in consumed_ids for c in _iter_group_text_shapes(s)) for c in _iter_group_text_shapes(s))],
            key=lambda s: (s.top // 457200, s.left),
        )
        # Filter to ONLY groups not consumed
        unused_groups = [
            g for g in all_groups
            if not any(id(c) in consumed_ids for c in _iter_group_text_shapes(g))
        ]
        for ug in unused_groups:
            ug_top, ug_left = ug.top, ug.left
            try:
                ug._element.getparent().remove(ug._element)
            except Exception:
                pass
            for deco in list(slide.shapes):
                if not deco.has_text_frame or (deco.text or "").strip():
                    continue
                if deco.width < 0.7 * 914400 and abs(deco.top - ug_top) < 0.65 * 914400 and 0 <= (ug_left - deco.left) < 1.1 * 914400:
                    try:
                        deco._element.getparent().remove(deco._element)
                    except Exception:
                        pass

    # 12. Remaining slide-specific shapes (Timeline labels, Table summary, Slide 13/16/19/23 headings & bodies)
    if tpl_num == 7:
        yr_boxes = sorted(
            [s for s in slide.shapes if s.has_text_frame and re.fullmatch(r"\d{4}", (s.text or "").strip())],
            key=lambda s: s.left,
        )
        for idx, yb in enumerate(yr_boxes):
            lbl = (items[idx].get("label") if idx < len(items) else "") or f"{idx+1}"
            _set_shape_text(yb, lbl, fixed_pt=14.0, bold=True)
            consumed_ids.add(id(yb))
    elif tpl_num == 11:
        top_lbls = sorted(
            [s for s in slide.shapes if s.has_text_frame and id(s) not in consumed_ids and "your text" in (s.text or "").lower()],
            key=lambda s: s.left,
        )
        for idx, lb in enumerate(top_lbls):
            _set_shape_text(lb, (items[idx].get("label") if idx < len(items) else "") or f"0{idx+1}", fixed_pt=11.5, bold=True)
            consumed_ids.add(id(lb))
    else:
        unconsumed_card_heads = sorted(
            [
                s for s in slide.shapes
                if s.has_text_frame
                and id(s) not in consumed_ids
                and s.shape_type.name != "GROUP"
                and any(k in (s.text or "").lower() for k in ("simple portfolio", "portfolio | presentation"))
            ],
            key=lambda s: (s.top, s.left),
        )
        for idx, c_sh in enumerate(unconsumed_card_heads):
            it = items[idx] if idx < len(items) else {"heading": subtitle}
            _set_shape_text(c_sh, it.get("heading") or "", max_chars_before_shrink=34, bold=True)
            consumed_ids.add(id(c_sh))

        body_cands = sorted(
            [
                s for s in slide.shapes
                if s.has_text_frame
                and id(s) not in consumed_ids
                and s.shape_type.name != "GROUP"
                and any(k in (s.text or "").lower() for k in ("modern", "impress", "beautifully", "replaced"))
            ],
            key=lambda s: (s.top, s.left),
        )
        if tpl_num == 20 and body_cands:
            # Right-hand block under 3 icons on Slide 20: synthesize 3 clean summary points!
            pts = [
                f"• {it.get('heading', '')}: {it.get('detail', '')}" if it.get("detail") else f"• {it.get('heading', '')}"
                for it in (items[:3] if items else [{"heading": title, "detail": subtitle}])
            ]
            _set_shape_text(body_cands[0], "\n".join(pts), fixed_pt=11.0)
            consumed_ids.add(id(body_cands[0]))
        else:
            for idx, b_sh in enumerate(body_cands):
                if idx < len(items):
                    txt = items[idx].get("detail") or items[idx].get("heading") or ""
                elif idx == 0:
                    txt = "\n".join(f"• {it.get('heading', '')}: {it.get('detail', '')}" for it in items[:3]) if items else subtitle
                else:
                    txt = ""
                _set_shape_text(b_sh, txt, max_chars_before_shrink=140)
                consumed_ids.add(id(b_sh))

    _scrub_watermarks_and_unused_dummy(slide)


def generate_pptx_from_template(
    deck_spec: Dict[str, Any],
    photo_map: Dict[Tuple[int, int], bytes],
    output_path: Optional[str] = None,
) -> bytes:
    """
    Loads `assets/templates/Typing-on-a-Laptop-PowerPoint-Template.pptx`, keeps/reorders the
    exact `N` chosen template slides, cleanly drops unused slides via `prs.part.drop_rel(rId)`,
    populates text + real internet photos + runs `sweep_remaining_placeholders` (0% leftovers),
    and returns `.pptx` bytes.
    """
    from pptx import Presentation

    tpl_path = resolve_pptx_template_path()
    prs = Presentation(tpl_path)
    slides_spec = deck_spec.get("slides") or []
    lang = str(deck_spec.get("lang") or "kh")
    tpl_indices = select_template_indices(slides_spec)

    # Snapshot all template slide objects and their sldId XML nodes by 1-based index
    orig_slides_by_num = {i + 1: prs.slides[i] for i in range(len(prs.slides))}
    sld_id_lst = prs.slides._sldIdLst
    orig_sld_ids = {i + 1: sld_id_lst[i] for i in range(len(sld_id_lst))}

    # Populate each chosen slide in place BEFORE reordering/pruning
    for pos, (s_spec, tpl_num) in enumerate(zip(slides_spec, tpl_indices)):
        slide_obj = orig_slides_by_num.get(tpl_num)
        if slide_obj is not None:
            _populate_template_slide(
                slide_obj,
                tpl_num=tpl_num,
                spec=s_spec,
                photo_map=photo_map,
                slide_pos=pos,
                lang=lang,
            )

    # Drop all unselected slides via `drop_rel(rId)` + rebuild `_sldIdLst` in exact order
    selected_set = set(tpl_indices)
    for num, sld_el in orig_sld_ids.items():
        if num not in selected_set:
            try:
                prs.part.drop_rel(sld_el.rId)
            except Exception as e:
                print(f"[PPT drop_rel warn] slide={num}: {e}")

    for child in list(sld_id_lst):
        sld_id_lst.remove(child)
    for num in tpl_indices:
        el = orig_sld_ids.get(num)
        if el is not None:
            sld_id_lst.append(el)

    # Final Zero-Placeholder Audit & Bilingual Font (`Times New Roman` for English) Pass
    sweep_remaining_placeholders(prs, slides_spec, lang)

    buf = io.BytesIO()
    prs.save(buf)
    pptx_bytes = buf.getvalue()
    if output_path:
        with open(output_path, "wb") as f:
            f.write(pptx_bytes)
    return pptx_bytes


# ---------------------------------------------------------------------------
# Fast 16:9 Widescreen PDF Renderer (Matching Template Palette + Khmer Shaping)
# ---------------------------------------------------------------------------

def _try_cloudconvert_pptx_to_pdf(pptx_bytes: bytes) -> Optional[bytes]:
    api_key = (os.environ.get("CLOUDCONVERT_API_KEY") or "").strip()
    if not api_key:
        return None
    try:
        # Lightweight fail-safe CloudConvert check; falls back immediately on any network/auth failure
        import base64 as _b64
        job_resp = _vision_http_post(
            "https://api.cloudconvert.com/v2/jobs",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "tasks": {
                    "import-file": {"operation": "import/base64", "file": _b64.b64encode(pptx_bytes).decode("ascii"), "filename": "deck.pptx"},
                    "convert-pdf": {"operation": "convert", "input": "import-file", "output_format": "pdf"},
                    "export-pdf": {"operation": "export/url", "input": "convert-pdf"},
                }
            },
            timeout=10.0,
        )
        if job_resp.status_code not in (200, 201):
            return None
        job_id = ((job_resp.json() or {}).get("data") or {}).get("id")
        if not job_id:
            return None
        wait_resp = _vision_http_get(
            f"https://sync.api.cloudconvert.com/v2/jobs/{job_id}",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=14.0,
        )
        if wait_resp.status_code != 200:
            return None
        for t in ((wait_resp.json() or {}).get("data") or {}).get("tasks") or []:
            if t.get("name") == "export-pdf":
                files = (t.get("result") or {}).get("files") or []
                if files and files[0].get("url"):
                    dl = _vision_http_get(files[0]["url"], timeout=8.0)
                    if dl.status_code == 200 and dl.content.startswith(b"%PDF-"):
                        return dl.content
    except Exception as e:
        print(f"[CloudConvert PDF Fallback] {e}")
    return None


def generate_deck_pdf(
    deck_spec: Dict[str, Any],
    photo_map: Dict[Tuple[int, int], bytes],
    output_path: Optional[str] = None,
    pptx_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Converts `.pptx` via CloudConvert (if configured) OR renders a clean 16:9 Widescreen Landscape
    (`254mm x 142.875mm`) PDF using `fpdf2` + `uharfbuzz` Khmer OpenType shaping with the exact
    Coral Red (`#EB494B`) & Charcoal (`#3F3F3F`) palette and embedded real photos.
    """
    if pptx_bytes:
        cc_pdf = _try_cloudconvert_pptx_to_pdf(pptx_bytes)
        if cc_pdf:
            if output_path:
                with open(output_path, "wb") as f:
                    f.write(cc_pdf)
            return cc_pdf

    from fpdf import FPDF

    fonts = resolve_font_paths()
    slides_spec = deck_spec.get("slides") or []
    lang = str(deck_spec.get("lang") or "kh")
    total_n = len(slides_spec)

    # Exact 16:9 Widescreen Landscape matching 10.0 x 5.625 inches
    W, H = 254.0, 142.875
    CORAL = (235, 73, 75)
    DARK = (46, 46, 48)
    INK = (26, 26, 28)
    MUTED = (98, 102, 108)
    LIGHT_BG = (247, 246, 243)
    CARD_BORDER = (224, 220, 214)

    class _DeckPDF(FPDF):
        pass

    pdf = _DeckPDF(orientation="L", unit="mm", format=(H, W))
    pdf.set_auto_page_break(auto=False)
    pdf.set_text_shaping(True)
    pdf.add_font("KhBat", "", fonts["regular"])
    pdf.add_font("KhBat", "B", fonts["bold"] or fonts["regular"])
    pdf.add_font("KhMoul", "", fonts["moul"] or fonts["regular"])
    pdf.add_font("KhMoul", "B", fonts["moul_bold"] or fonts["moul"] or fonts["regular"])

    tmp_imgs: List[str] = []

    def _tmp_jpg_path(raw: Optional[bytes]) -> Optional[str]:
        if not raw:
            return None
        p = os.path.join(tempfile.gettempdir(), f"ppt_pdf_img_{int(time.time()*1000)}_{len(tmp_imgs)}.jpg")
        with open(p, "wb") as f:
            f.write(raw)
        tmp_imgs.append(p)
        return p

    def _is_latin1_only(text: str) -> bool:
        try:
            (text or "").encode("latin-1")
            return True
        except UnicodeEncodeError:
            return False

    def _set_title_font(text: str, sz: float, bold: bool = True) -> None:
        if _KHMER_CHAR_RE.search(text or ""):
            pdf.set_font("KhMoul" if sz >= 16 else "KhBat", "B" if bold else "", min(sz, 20.0))
        elif _is_latin1_only(text):
            pdf.set_font("Times", "B" if bold else "", sz)
        else:
            pdf.set_font("KhBat", "B" if bold else "", sz)

    def _set_body_font(sz: float, bold: bool = False, text: str = "") -> None:
        if text:
            if _KHMER_CHAR_RE.search(text) or not _is_latin1_only(text):
                pdf.set_font("KhBat", "B" if bold else "", sz)
            else:
                pdf.set_font("Times", "B" if bold else "", sz)
        else:
            pdf.set_font("KhBat" if lang == "kh" else "Times", "B" if bold else "", sz)

    try:
        fallback_photo = next(iter(photo_map.values()), None)
        for pos, s in enumerate(slides_spec):
            pdf.add_page()
            role = str(s.get("template_role") or "cards_grid")
            title = s.get("title") or ""
            subtitle = s.get("subtitle") or ""
            items = s.get("items") or []
            stats = s.get("stats") or []
            tbl = s.get("table") or {}

            # 1) COVER OR CLOSING SLIDE
            if role in ("cover", "closing"):
                pdf.set_fill_color(*DARK)
                pdf.rect(0, 0, W, H, style="F")
                img_p = _tmp_jpg_path(photo_map.get((pos, 0)) if role == "cover" else fallback_photo)
                if img_p and role == "cover":
                    # Right editorial photo band on cover
                    pdf.image(img_p, x=W * 0.45, y=0, w=W * 0.55, h=H)
                    pdf.set_fill_color(*CORAL)
                    pdf.rect(W * 0.44, 0, 2.2, H, style="F")
                else:
                    # Coral left ribbon on closing
                    pdf.set_fill_color(*CORAL)
                    pdf.rect(0, 0, 14.0, H, style="F")

                pdf.set_fill_color(*CORAL)
                pdf.rect(14.0 if role == "cover" else 30.0, 38.0, 26.0, 2.5, style="F")
                pdf.set_text_color(255, 255, 255)
                _set_title_font(title, 22.0)
                box_x = 14.0 if role == "cover" else 30.0
                box_w = (W * 0.40 - 16.0) if (role == "cover" and img_p) else (W - 60.0)
                pdf.set_xy(box_x, 46.0)
                pdf.multi_cell(box_w, 12.0, _clamp_str(title, 65), align="L")
                if subtitle:
                    pdf.set_text_color(225, 225, 225)
                    _set_body_font(12.5)
                    pdf.set_xy(box_x, max(78.0, pdf.get_y() + 4.0))
                    pdf.multi_cell(box_w, 7.2, _clamp_str(subtitle, 100), align="L")
                continue

            # White/Cream canvas for interior slides
            pdf.set_fill_color(*LIGHT_BG)
            pdf.rect(0, 0, W, H, style="F")
            # Top Coral accent bar
            pdf.set_fill_color(*CORAL)
            pdf.rect(0, 0, W, 3.2, style="F")

            # Slide Title & Subtitle
            pdf.set_text_color(*DARK)
            _set_title_font(title, 16.5)
            pdf.set_xy(14.0, 8.5)
            pdf.cell(W - 40.0, 8.5, _clamp_str(title, 65), align="L")
            if subtitle:
                pdf.set_text_color(*MUTED)
                _set_body_font(10.0)
                pdf.set_xy(14.0, 17.5)
                pdf.cell(W - 40.0, 5.5, _clamp_str(subtitle, 95), align="L")
            # Header divider
            pdf.set_draw_color(*CARD_BORDER)
            pdf.set_line_width(0.3)
            pdf.line(14.0, 24.5, W - 14.0, 24.5)

            # Slide number pill top-right
            pdf.set_fill_color(*CORAL)
            pdf.rect(W - 26.0, 9.0, 12.0, 7.5, style="F")
            pdf.set_text_color(255, 255, 255)
            _set_body_font(9.5, bold=True)
            pdf.set_xy(W - 26.0, 9.8)
            pdf.cell(12.0, 6.0, f"{pos+1:02d}", align="C")

            body_top = 29.0
            body_h = H - body_top - 10.0

            # 2) PHOTO SPLIT
            if role in ("photo_split", "welcome_intro"):
                img_p = _tmp_jpg_path(photo_map.get((pos, 0)) or fallback_photo)
                if img_p:
                    pdf.image(img_p, x=W - 106.0, y=body_top, w=92.0, h=min(body_h - 4.0, 86.0))
                    txt_w = W - 126.0
                else:
                    txt_w = W - 28.0
                y = body_top + 2.0
                for idx, it in enumerate(items[:4]):
                    pdf.set_fill_color(*CORAL)
                    pdf.rect(14.0, y + 1.2, 6.5, 6.5, style="F")
                    pdf.set_text_color(255, 255, 255)
                    _set_body_font(8.8, bold=True)
                    pdf.set_xy(14.0, y + 1.6)
                    pdf.cell(6.5, 5.5, (it.get("label") or f"{idx+1:02d}")[:3], align="C")

                    pdf.set_text_color(*INK)
                    _set_body_font(11.0, bold=True)
                    pdf.set_xy(23.5, y)
                    pdf.cell(txt_w - 10.0, 6.0, _clamp_str(it.get("heading") or "", 48), align="L")
                    y += 6.2
                    if it.get("detail"):
                        pdf.set_text_color(*MUTED)
                        _set_body_font(9.8)
                        pdf.set_xy(23.5, y)
                        pdf.multi_cell(txt_w - 10.0, 5.2, _clamp_str(it["detail"], 115), align="L")
                        y = max(y + 6.0, pdf.get_y() + 3.0)
                    else:
                        y += 4.5
                    if y > H - 14.0:
                        break

            # 3) PHOTO CARDS (3-4 side-by-side cards with real photos)
            elif role == "photo_cards":
                card_n = min(4, max(2, len(items) or 3))
                gap = 5.0
                cw = (W - 28.0 - gap * (card_n - 1)) / card_n
                for idx in range(card_n):
                    cx = 14.0 + idx * (cw + gap)
                    pdf.set_fill_color(255, 255, 255)
                    pdf.set_draw_color(*CARD_BORDER)
                    pdf.rect(cx, body_top, cw, body_h - 4.0, style="DF")
                    img_p = _tmp_jpg_path(photo_map.get((pos, idx)) or photo_map.get((pos, 0)) or fallback_photo)
                    if img_p:
                        pdf.image(img_p, x=cx + 1.5, y=body_top + 1.5, w=cw - 3.0, h=42.0)
                        ty = body_top + 46.5
                    else:
                        ty = body_top + 6.0
                    it = items[idx] if idx < len(items) else {}
                    pdf.set_text_color(*CORAL)
                    _set_body_font(10.5, bold=True, text=it.get("heading") or "")
                    pdf.set_xy(cx + 3.0, ty)
                    pdf.multi_cell(cw - 6.0, 5.5, _clamp_str(it.get("heading") or "", 36), align="L")
                    pdf.set_text_color(*MUTED)
                    _set_body_font(9.2, text=it.get("detail") or "")
                    pdf.set_xy(cx + 3.0, pdf.get_y() + 1.5)
                    pdf.multi_cell(cw - 6.0, 4.8, _clamp_str(it.get("detail") or "", 90), align="L")
                    pill_lbl = it.get("label") or f"0{idx+1}"
                    pdf.set_fill_color(*DARK)
                    pdf.rect(cx + 6.0, body_top + body_h - 13.0, cw - 12.0, 7.0, style="F")
                    pdf.set_text_color(255, 255, 255)
                    _set_body_font(8.8, bold=True, text=pill_lbl)
                    pdf.set_xy(cx + 6.0, body_top + body_h - 12.2)
                    pdf.cell(cw - 12.0, 5.5, _clamp_str(pill_lbl, 18), align="C")

            # 4) STATS CHART
            elif role == "stats_chart":
                s_items = stats[:4] or [{"value": it.get("label") or f"{(i+1)*20}%", "label": it.get("heading") or "", "detail": it.get("detail") or ""} for i, it in enumerate(items[:4])]
                cnt = max(1, len(s_items))
                gap = 6.0
                bw = (W - 28.0 - gap * (cnt - 1)) / cnt
                for idx, st in enumerate(s_items):
                    bx = 14.0 + idx * (bw + gap)
                    pdf.set_fill_color(255, 255, 255)
                    pdf.set_draw_color(*CARD_BORDER)
                    pdf.rect(bx, body_top + 4.0, bw, 46.0, style="DF")
                    pdf.set_fill_color(*CORAL)
                    pdf.rect(bx, body_top + 4.0, bw, 3.0, style="F")
                    pdf.set_text_color(*CORAL)
                    _set_title_font(st.get("value") or "", 18.0)
                    pdf.set_xy(bx + 2.0, body_top + 13.0)
                    pdf.cell(bw - 4.0, 10.0, _clamp_str(st.get("value") or "", 12), align="C")
                    pdf.set_text_color(*DARK)
                    _set_body_font(10.0, bold=True, text=st.get("label") or "")
                    pdf.set_xy(bx + 3.0, body_top + 28.0)
                    pdf.multi_cell(bw - 6.0, 5.2, _clamp_str(st.get("label") or "", 45), align="C")
                # All 4 key breakdown rows below
                y_det = body_top + 54.0
                bullet_char = "-" if lang == "en" else "•"
                for st in s_items[:4]:
                    line_txt = f"{bullet_char} {st.get('label', '')} ({st.get('value', '')}): {st.get('detail') or subtitle}"
                    pdf.set_text_color(*MUTED)
                    _set_body_font(9.5, text=line_txt)
                    pdf.set_xy(14.0, y_det)
                    pdf.multi_cell(W - 28.0, 5.0, line_txt, align="L")
                    y_det = pdf.get_y() + 1.5

            # 5) TABLE
            elif role == "table":
                headers = tbl.get("headers") or ["ចំណុច", "ពិពណ៌នា", "សារៈសំខាន់", "កំណត់សម្គាល់"]
                rows = tbl.get("rows") or [[it.get("label") or f"0{i+1}", it.get("heading") or "", it.get("detail") or "", "OK"] for i, it in enumerate(items[:5])]
                ncols = max(2, min(4, len(headers)))
                col_w = (W - 28.0) / ncols
                pdf.set_fill_color(*CORAL)
                pdf.set_text_color(255, 255, 255)
                y_t = body_top + 2.0
                for ci in range(ncols):
                    h_txt = _clamp_str(headers[ci], 26)
                    _set_body_font(10.0, bold=True, text=h_txt)
                    pdf.rect(14.0 + ci * col_w, y_t, col_w, 9.5, style="F")
                    pdf.set_xy(15.0 + ci * col_w, y_t + 1.8)
                    pdf.cell(col_w - 2.0, 6.0, h_txt, align="C")
                y_t += 9.5
                for ri, row in enumerate(rows[:6]):
                    if y_t > H - 18.0:
                        break
                    bg = (255, 255, 255) if ri % 2 == 0 else (243, 240, 234)
                    pdf.set_fill_color(*bg)
                    pdf.set_draw_color(*CARD_BORDER)
                    pdf.set_text_color(*INK)
                    for ci in range(ncols):
                        val = _clamp_str(row[ci] if ci < len(row) else "", 40)
                        _set_body_font(9.5, text=val)
                        pdf.rect(14.0 + ci * col_w, y_t, col_w, 12.0, style="DF")
                        pdf.set_xy(15.5 + ci * col_w, y_t + 2.0)
                        pdf.multi_cell(col_w - 3.0, 4.6, val, align="L")
                    y_t += 12.0

            # 6) TIMELINE / AGENDA / CARDS GRID / COLUMNS / SECTION
            else:
                show_items = items[:6] or [{"label": "01", "heading": subtitle or title, "detail": ""}]
                cols = 2 if len(show_items) >= 3 else 1
                col_gap = 7.0
                card_w = (W - 28.0 - (col_gap if cols == 2 else 0.0)) / cols
                row_cnt = (len(show_items) + cols - 1) // cols
                card_h = min(38.0, (body_h - 6.0 - (row_cnt - 1) * 4.5) / max(1, row_cnt))
                for idx, it in enumerate(show_items):
                    r_i = idx // cols
                    c_i = idx % cols
                    cx = 14.0 + c_i * (card_w + col_gap)
                    cy = body_top + r_i * (card_h + 4.5)
                    pdf.set_fill_color(255, 255, 255)
                    pdf.set_draw_color(*CARD_BORDER)
                    pdf.rect(cx, cy, card_w, card_h, style="DF")
                    pdf.set_fill_color(*CORAL)
                    pdf.rect(cx, cy, 3.0, card_h, style="F")

                    badge = it.get("label") or f"{idx+1:02d}"
                    pdf.set_text_color(*CORAL)
                    _set_body_font(10.0, bold=True)
                    pdf.set_xy(cx + 5.5, cy + 2.5)
                    pdf.cell(card_w - 8.0, 5.5, f"{badge}  { _clamp_str(it.get('heading') or '', 42) }", align="L")
                    if it.get("detail"):
                        pdf.set_text_color(*MUTED)
                        _set_body_font(9.2)
                        pdf.set_xy(cx + 5.5, cy + 9.0)
                        pdf.multi_cell(card_w - 8.0, 4.7, _clamp_str(it["detail"], 115), align="L")

            # Subtle footer watermark replacement credit
            pdf.set_text_color(155, 155, 160)
            _set_body_font(8.0)
            pdf.set_xy(14.0, H - 7.5)
            pdf.cell(W - 28.0, 5.0, f"{deck_spec.get('deck_title', '')[:60]}  |  {pos+1}/{total_n}", align="R")

        raw_pdf = bytes(pdf.output())
        if output_path:
            with open(output_path, "wb") as f:
                f.write(raw_pdf)
        return raw_pdf
    finally:
        for p in tmp_imgs:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Telegram Menu, Document Sender & Command Dispatcher
# ---------------------------------------------------------------------------

def _send_ppt_menu(bot: Any, chat_id: int, message_id: Optional[int]) -> None:
    set_ppt_session_active(chat_id, True)
    msg = (
        f"<b>{PPT_FORCE_REPLY_MARKER}</b>\n\n"
        "សូម Reply សារនេះដោយ <b>វាយប្រធានបទ</b> ឬ <b>ផ្ញើរូបភាពមេរៀន/ឯកសារ</b> ដើម្បីទទួលបានស្លាយ <code>.pptx</code> &amp; <code>.pdf</code> ភ្ជាប់រូបភាពពិតៗ៖\n\n"
        "📌 <b>ឧទាហរណ៍ការប្រើប្រាស់៖</b>\n"
        "• <code>/ppt 10 ប្រព័ន្ធព្រះអាទិត្យ</code> <i>(10 ស្លាយ ភាសាខ្មែរ)</i>\n"
        "• <code>/ppt 8 Artificial Intelligence in Education</code> <i>(8 ស្លាយ អង់គ្លេស)</i>\n"
        "• <code>/ppt 12 kh Climate Change</code> ឬ <code>/ppt 12 en ប្រវត្តិសាស្ត្រខ្មែរ</code>\n"
        "• ផ្ញើរូបភាពមេរៀន + Caption <code>/ppt 8</code>"
    )
    bot.send_message(
        chat_id,
        msg,
        reply_to_message_id=message_id,
        reply_markup={
            "force_reply": True,
            "selective": True,
            "input_field_placeholder": "ឧ. 10 ប្រព័ន្ធព្រះអាទិត្យ ឬផ្ញើរូបភាពមេរៀន...",
        },
        parse_mode="HTML",
    )


def _send_deck_files(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    deck_spec: Dict[str, Any],
    photo_map: Dict[Tuple[int, int], bytes],
    model_used: str = "",
) -> Tuple[bool, str]:
    topic = deck_spec.get("deck_title") or "Presentation"
    slide_count = int(deck_spec.get("slide_count") or len(deck_spec.get("slides") or []))
    lang = str(deck_spec.get("lang") or "kh")
    pptx_name = build_ppt_filename(topic, slide_count, lang, ext="pptx")
    pdf_name = build_ppt_filename(topic, slide_count, lang, ext="pdf")
    ts = int(time.time() * 1000)
    tmp_pptx = os.path.join(tempfile.gettempdir(), f"ppt_deck_{chat_id}_{ts}.pptx")
    tmp_pdf = os.path.join(tempfile.gettempdir(), f"ppt_deck_{chat_id}_{ts}.pdf")

    try:
        pptx_bytes = generate_pptx_from_template(deck_spec, photo_map, output_path=tmp_pptx)
        if not pptx_bytes or not pptx_bytes.startswith(b"PK"):
            return False, "PPTX build failed"

        title_esc = _html.escape(topic[:90])
        photo_cnt = len(photo_map)
        cap_pptx = (
            f"📊 <b>ស្លាយ PowerPoint ({slide_count} ស្លាយ)</b>\n"
            f"📌 <i>{title_esc}</i> • 🖼 រូបភាពពិត {photo_cnt} សន្លឹក (.pptx កែសម្រួលបាន)"
        )
        ok_pptx = _tg_send_document_fast(
            bot=bot,
            chat_id=chat_id,
            file_bytes=pptx_bytes,
            filename=pptx_name,
            mime_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            caption=cap_pptx,
            reply_to_message_id=message_id,
            ascii_fallback=f"presentation_{slide_count}slides.pptx",
        )

        pdf_bytes = generate_deck_pdf(deck_spec, photo_map, output_path=tmp_pdf, pptx_bytes=pptx_bytes)
        ok_pdf = False
        if pdf_bytes and pdf_bytes.startswith(b"%PDF-"):
            cap_pdf = (
                f"📄 <b>ស្លាយ PDF 16:9 ({slide_count} ស្លាយ)</b>\n"
                f"📌 <i>{title_esc}</i>"
            )
            if model_used:
                cap_pdf += f"\n<i>✨ {model_used}</i>"
            ok_pdf = _tg_send_document_fast(
                bot=bot,
                chat_id=chat_id,
                file_bytes=pdf_bytes,
                filename=pdf_name,
                mime_type="application/pdf",
                caption=cap_pdf,
                reply_to_message_id=message_id,
                ascii_fallback=f"presentation_{slide_count}slides.pdf",
            )

        if ok_pptx or ok_pdf:
            return True, ""
        return False, "Telegram upload failed"
    finally:
        for p in (tmp_pptx, tmp_pdf):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass


def dispatch_ppt_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    photo: Optional[List[Dict[str, Any]]] = None,
    document: Optional[Dict[str, Any]] = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    from_force_reply: bool = False,
    update_id: Optional[int] = None,
    extra_args: str = "",
) -> bool:
    combined = (raw_text or "").strip()
    if extra_args and extra_args not in combined:
        combined = f"{combined} {extra_args}".strip()

    slide_count, lang, topic_text = parse_ppt_args(combined)
    image_file_id = _extract_image_file_id(photo, document, reply_to_msg)

    # Mode 3: Bare /ppt without topic or image
    if not topic_text and not image_file_id:
        _send_ppt_menu(bot, chat_id, message_id)
        return True

    if not _claim_ppt_dedup(chat_id, message_id, update_id):
        return True

    set_ppt_session_active(chat_id, False)
    status_msg_id: Optional[int] = None

    with TypingIndicator(chat_id, bot=bot):
        extra_notes = ""

        # Step A: If Photo/Exam/Textbook page attached -> extract topic + facts first
        if image_file_id:
            status_msg_id = _tg_send_status_message(
                bot,
                chat_id,
                f"🔍 កំពុងអានខ្លឹមសារមេរៀនពីរូបភាព ដើម្បីរៀបចំ {slide_count} ស្លាយ...",
                reply_to_message_id=message_id,
            )
            img_bytes = _tg_get_file_bytes_fast(bot, image_file_id)
            if not img_bytes:
                msg = "❌ មិនអាចទាញយករូបភាពពី Telegram បានទេ។ សូមព្យាយាមម្ដងទៀត។"
                if status_msg_id:
                    _tg_edit_status_message(bot, chat_id, status_msg_id, msg)
                else:
                    bot.send_message(chat_id, msg, reply_to_message_id=message_id)
                return True

            ocr_json, _m, ocr_err = _extract_lesson_topic_from_photo(img_bytes, hint_text=topic_text, lang=lang)
            if ocr_json and (ocr_json.get("topic_title") or ocr_json.get("summary_notes")):
                ocr_title = _clean_slide_text(ocr_json.get("topic_title"), lang=lang)
                if not topic_text and ocr_json.get("detected_lang") in ("kh", "en"):
                    lang = str(ocr_json["detected_lang"])
                if not topic_text:
                    topic_text = ocr_title or "មេរៀនសង្ខេប"
                extra_notes = str(ocr_json.get("summary_notes") or "")
            elif not topic_text:
                err_txt = f"⚠️ មិនអាចអានខ្លឹមសារពីរូបភាពបានទេ ({ocr_err})។ សូមថតឱ្យច្បាស់ ឬវាយប្រធានបទ។"
                if status_msg_id:
                    _tg_edit_status_message(bot, chat_id, status_msg_id, err_txt)
                else:
                    bot.send_message(chat_id, err_txt, reply_to_message_id=message_id)
                return True

        # Step B: Generate structured N-slide deck JSON via Gemini SSE Streaming
        gen_msg = f"✨ កំពុងរៀបចំខ្លឹមសារ {slide_count} ស្លាយ ({'ភាសាខ្មែរ' if lang == 'kh' else 'English'})..."
        if not status_msg_id:
            status_msg_id = _tg_send_status_message(bot, chat_id, gen_msg, reply_to_message_id=message_id)
        else:
            _tg_edit_status_message(bot, chat_id, status_msg_id, gen_msg)

        deck_spec, used_model, gen_err = generate_slides_via_gemini_sse(
            topic=topic_text,
            slide_count=slide_count,
            lang=lang,
            extra_notes=extra_notes,
        )
        if not deck_spec:
            fail_txt = f"⚠️ ប្រព័ន្ធបង្កើតស្លាយកំពុងមមាញឹក ({gen_err})។ សូមព្យាយាមម្ដងទៀតបន្តិចទៀត។"
            _tg_edit_status_message(bot, chat_id, status_msg_id, fail_txt)
            return True

        # Step C: Fetch real internet photos in parallel matching selected template slots
        tpl_indices = select_template_indices(deck_spec["slides"])
        _tg_edit_status_message(bot, chat_id, status_msg_id, f"🖼 កំពុងស្វែងរករូបភាពពិតសម្រាប់ {slide_count} ស្លាយ...")
        photo_map = _fetch_all_deck_photos_parallel(deck_spec["slides"], tpl_indices)

        # Step D: Build template-exact .pptx + 16:9 .pdf & send sequentially
        _tg_edit_status_message(bot, chat_id, status_msg_id, "📊 កំពុងផលិតឯកសារ .pptx និង .pdf...")
        ok, up_err = _send_deck_files(
            bot,
            chat_id=chat_id,
            message_id=message_id,
            deck_spec=deck_spec,
            photo_map=photo_map,
            model_used=used_model,
        )
        if not ok:
            _tg_edit_status_message(bot, chat_id, status_msg_id, f"⚠️ ផ្ញើស្លាយមិនបានសម្រេច៖ {up_err}")
            return True

        if status_msg_id and hasattr(bot, "delete_message"):
            try:
                bot.delete_message(chat_id, status_msg_id)
            except Exception:
                pass
        return True

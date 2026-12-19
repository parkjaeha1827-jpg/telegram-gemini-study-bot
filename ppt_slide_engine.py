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
PHOTO_FETCH_TIMEOUT_SEC = 5.0
PHOTO_FETCH_TOTAL_BUDGET_SEC = 13.0
PPT_RENDER_TIMEOUT_SEC = 14.0

PHOTO_HTTP_HEADERS = {
    "User-Agent": "DaraSlideBot/2.1 (https://github.com/parkjaeha1827-jpg; educational-ppt-bot) python-requests/2.31",
    "Accept": "application/json, image/*",
}

TEMPLATE_REL_PATH = os.path.join("assets", "templates", "Typing-on-a-Laptop-PowerPoint-Template.pptx")
TEMPLATE_CATALOG_REL_PATH = os.path.join("assets", "templates", "template_catalog.json")

BOT_CAPABILITIES = [
    {
        "category": "ai",
        "command": "/ppt",
        "aliases": ["/slide", "/slides", "/pptx"],
        "short_desc": "បង្កើតស្លាយ PowerPoint (.pptx/.pdf) ច្រើនគម្រូ ភ្ជាប់រូបភាពពិត",
        "usage": "វាយ /ppt [t1-t5] [ចំនួនស្លាយ 3-25] [kh|en] <ប្រធានបទ> ឬផ្ញើរូបភាព + /ppt",
        "example": "/ppt t2 10 ប្រព័ន្ធព្រះអាទិត្យ ឬ /ppt 8 AI in Education",
        "menu_visible": True,
        "priority": 25,
    },
    {
        "category": "ai",
        "command": "/ppt_templates",
        "aliases": ["/slides_list", "/ppt_list", "/templates"],
        "short_desc": "បង្ហាញបញ្ជីគម្រូ PowerPoint ទាំងអស់ (t1–t5+) និងរបៀបជ្រើសរើស",
        "usage": "វាយ /ppt_templates ដើម្បីមើលគម្រូស្លាយ និងលេខកូដផ្ទាល់ (t1–t5)",
        "example": "/ppt_templates",
        "menu_visible": True,
        "priority": 26,
    },
]

# Verified 1-based default slide catalog for `t1` (`Typing-on-a-Laptop-PowerPoint-Template.pptx`)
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

# Number of photo slots on each photo-enabled slide for `t1` (Slide 1 uses layout bg rel rId2)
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

# Template placeholder / watermark substrings to scrub cleanly across ALL 5 templates
_WATERMARK_EXACT_REMOVE = (
    "free-powerpoint-templates-design.com",
    "www.allppt.com",
    "www.hompageurl.com",
    "logotype",
    "slidesgo",
    "slidescarnival",
)
_DUMMY_PLACEHOLDER_PATTERNS = (
    "insert the title",
    "insert the sub",
    "insert the subtitle",
    "your text here",
    "your text  here",
    "example text",
    "easy to change colors",
    "you can simply impress your audience",
    "simply impress your audience",
    "get a modern powerpoint",
    "get a powerpoint presentation",
    "this text can be replaced",
    "i hope and i believe that this template",
    "simple portfolio",
    "portfolio | presentation",
    "portfolio presentation",
    "simple powerpoint",
    "modern powerpoint presentation",
    "modern  powerpoint  presentation",
    "powerpoint presentation",
    "powerpoint  presentation",
    "power presentation",
    "no.1 presentation",
    "awesome presentation",
    "we create | quality professional",
    "we create quality",
    "allppt layout",
    "lorem ipsum",
    "dolor sit amet",
    "cu usu agam",
    "add title here",
    "add contents title",
    "contents title",
    "contents_here",
    "contents a",
    "contents b",
    "contents c",
    "contents d",
    "name | here",
    "name here",
    "member name",
    "john doe",
    "personal skills",
    "work experience",
    "content here",
    "content  here",
    "content h",
    "text here",
    "a title",
    "b title",
    "c title",
    "$10.00",
    "our services",
    "our team layout",
    "our team style",
    "timeline style",
    "worldmap style",
    "infographic style",
    "chart style",
    "table style",
    "columns style",
    "agenda style",
    "agenda  | style",
    "section break",
    "welcome!!",
    "thank you",
    "free ppt templates",
    "free  ppt templates",
    "free  | ppt templates",
    "option a",
    "option b",
)
_STANDALONE_PLACEHOLDER_TOKENS = frozenset({
    "content", "contents", "title", "text", "name here", "your text", "name",
    "member name", "john doe", "awesome", "subtitle", "option", "basic",
    "reguler", "pro", "ultimate",
})
_PRICE_PLACEHOLDER_RE = re.compile(r"^\$\d+(?:[.,]\d{1,2})?$")

_CATALOG_LOCK = threading.Lock()
_CATALOG_CACHE: Optional[Dict[str, Any]] = None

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

def _templates_dir() -> str:
    for base in (_ENGINE_DIR, os.getcwd()):
        d = os.path.join(base, "assets", "templates")
        if os.path.isdir(d):
            return d
    return os.path.join(_ENGINE_DIR, "assets", "templates")


def _default_t1_entry() -> Dict[str, Any]:
    return {
        "id": "t1",
        "filename": "Typing-on-a-Laptop-PowerPoint-Template.pptx",
        "display_name": "Modern Red (Typing Laptop)",
        "short_label": "1️⃣ Modern Red (លំនាំដើម)",
        "theme_colors": {
            "primary": [235, 73, 75],
            "accent": [235, 73, 75],
            "dark": [46, 46, 48],
            "header": [46, 46, 48],
            "bg": [247, 246, 243],
            "border": [224, 220, 214],
        },
        "total_slides": 37,
        "usable_max_slide": 33,
        "cover_slide": 1,
        "closing_slide": 33,
        "cover_has_bg_img": True,
        "slides_map": TEMPLATE_CATALOG,
        "photo_slots": {str(k): v for k, v in SLIDE_PHOTO_SLOT_COUNT.items()},
        "photo_dims": {},
        "watermarks": list(_WATERMARK_EXACT_REMOVE),
    }


def _auto_build_entry_for_extra_pptx(tpl_id: str, filename: str, full_path: str) -> Dict[str, Any]:
    """Builds a safe default catalog entry when an extra `.pptx` is dropped into `assets/templates/`."""
    stem = os.path.splitext(filename)[0].replace("-", " ").replace("_", " ").strip()
    usable_max = 20
    closing_slide = 20
    cover_has_bg_img = False
    photo_slots: Dict[str, int] = {}
    photo_dims: Dict[str, List[int]] = {}
    slides_map: Dict[str, List[int]] = {
        "cover": [1],
        "agenda": [2],
        "section": [3],
        "welcome_intro": [],
        "cards_grid": [],
        "photo_cards": [],
        "timeline": [],
        "photo_split": [],
        "stats_chart": [],
        "table": [],
        "columns": [],
        "closing": [closing_slide],
    }
    try:
        from pptx import Presentation
        prs = Presentation(full_path)
        total = len(prs.slides)
        if total >= 3:
            closing_slide = total
            usable_max = total
            for idx, sl in enumerate(prs.slides, 1):
                joined = " ".join(
                    (sh.text or "").lower()
                    for _p, sh in iter_all_shapes(sl)
                    if getattr(sh, "has_text_frame", False)
                )
                if "thank you" in joined and idx > max(3, total // 2):
                    closing_slide = idx
                    usable_max = idx
                pics = [
                    sh for _p, sh in iter_all_shapes(sl)
                    if getattr(sh, "is_placeholder", False) and sh.placeholder_format.type.name == "PICTURE"
                ]
                if pics:
                    photo_slots[str(idx)] = len(pics)
                    w_px = max(320, int(round(pics[0].width / 914400.0 * 180)))
                    h_px = max(240, int(round(pics[0].height / 914400.0 * 180)))
                    photo_dims[str(idx)] = [w_px, h_px]
                if idx == 1 or idx >= usable_max:
                    continue
                if any(getattr(sh, "has_table", False) for _p, sh in iter_all_shapes(sl)):
                    slides_map["table"].append(idx)
                elif len(pics) >= 2:
                    slides_map["photo_cards"].append(idx)
                elif len(pics) == 1:
                    slides_map["photo_split"].append(idx)
                elif "agenda" in joined:
                    slides_map["agenda"].append(idx)
                elif "%" in joined:
                    slides_map["stats_chart"].append(idx)
                else:
                    slides_map["cards_grid"].append(idx)
            slides_map["closing"] = [closing_slide]
            cov_imgs = [r for r in prs.slides[0].slide_layout.part.rels.values() if "image" in r.reltype]
            if cov_imgs:
                cover_has_bg_img = True
                photo_slots.setdefault("1", 1)
    except Exception:
        pass
    return {
        "id": tpl_id,
        "filename": filename,
        "display_name": stem[:38],
        "short_label": f"{tpl_id.upper()} {stem[:22]}",
        "theme_colors": {
            "primary": [45, 95, 175],
            "accent": [45, 95, 175],
            "dark": [35, 42, 54],
            "header": [35, 42, 54],
            "bg": [246, 247, 250],
            "border": [218, 222, 230],
        },
        "total_slides": usable_max,
        "usable_max_slide": usable_max,
        "cover_slide": 1,
        "closing_slide": closing_slide,
        "cover_has_bg_img": cover_has_bg_img,
        "slides_map": slides_map,
        "photo_slots": photo_slots,
        "photo_dims": photo_dims,
        "watermarks": list(_WATERMARK_EXACT_REMOVE),
    }


def load_templates_catalog(force_reload: bool = False) -> Dict[str, Any]:
    """
    Loads `assets/templates/template_catalog.json` (with in-memory cache) and auto-discovers
    any additional `.pptx` templates present in `assets/templates/`.
    """
    global _CATALOG_CACHE
    with _CATALOG_LOCK:
        if _CATALOG_CACHE is not None and not force_reload:
            return _CATALOG_CACHE

        catalog: Dict[str, Any] = {"version": 1, "templates": []}
        for base in (_ENGINE_DIR, os.getcwd()):
            cat_path = os.path.join(base, TEMPLATE_CATALOG_REL_PATH)
            if os.path.isfile(cat_path):
                loaded = _load_json_file(cat_path)
                if isinstance(loaded, dict) and isinstance(loaded.get("templates"), list):
                    catalog = loaded
                    break

        t_dir = _templates_dir()
        existing: List[Dict[str, Any]] = []
        seen_files: set = set()
        seen_ids: set = set()
        for entry in catalog.get("templates") or []:
            if not isinstance(entry, dict):
                continue
            fname = str(entry.get("filename") or "").strip()
            tid = str(entry.get("id") or "").strip().lower()
            if not fname or not tid:
                continue
            if os.path.isfile(os.path.join(t_dir, fname)) or tid == "t1":
                existing.append(entry)
                seen_files.add(fname)
                seen_ids.add(tid)

        if not existing:
            fallback_t1 = _default_t1_entry()
            existing.append(fallback_t1)
            seen_files.add(fallback_t1["filename"])
            seen_ids.add("t1")

        # Auto-discover any newly added `.pptx` files in `assets/templates/` (t6, t7, ...)
        if os.path.isdir(t_dir):
            next_idx = len(existing) + 1
            for fname in sorted(os.listdir(t_dir)):
                if not fname.lower().endswith(".pptx") or fname.startswith("~$"):
                    continue
                if fname in seen_files:
                    continue
                while f"t{next_idx}" in seen_ids:
                    next_idx += 1
                tid = f"t{next_idx}"
                existing.append(_auto_build_entry_for_extra_pptx(tid, fname, os.path.join(t_dir, fname)))
                seen_files.add(fname)
                seen_ids.add(tid)
                next_idx += 1

        _CATALOG_CACHE = {"version": catalog.get("version", 1), "templates": existing}
        return _CATALOG_CACHE


def get_ordered_templates() -> List[Dict[str, Any]]:
    return list((load_templates_catalog() or {}).get("templates") or [])


def normalize_template_id(raw_id: Optional[str]) -> Optional[str]:
    txt = (raw_id or "").strip().translate(_KHMER_TO_ARABIC).lower()
    if not txt:
        return None
    m = re.fullmatch(r"(?:t|m|#|tpl_?)?(\d+)", txt)
    if not m:
        return None
    tid = f"t{int(m.group(1))}"
    valid = {str(t.get("id") or "").lower() for t in get_ordered_templates()}
    return tid if tid in valid else None


def get_template_entry(template_id: Optional[str] = "t1") -> Dict[str, Any]:
    templates = get_ordered_templates()
    norm_id = normalize_template_id(template_id) or "t1"
    for t in templates:
        if str(t.get("id") or "").lower() == norm_id:
            return t
    return templates[0] if templates else _default_t1_entry()


def resolve_pptx_template_path(template_id: str = "t1") -> str:
    entry = get_template_entry(template_id)
    fname = str(entry.get("filename") or os.path.basename(TEMPLATE_REL_PATH))
    rel = os.path.join("assets", "templates", fname)
    candidates = [
        os.path.join(_ENGINE_DIR, rel),
        os.path.join(os.getcwd(), rel),
        os.path.join(_ENGINE_DIR, TEMPLATE_REL_PATH),
        os.path.join(os.getcwd(), TEMPLATE_REL_PATH),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    raise FileNotFoundError(f"PPTX template not found: {rel}")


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


def parse_ppt_args_with_template(raw_text: str) -> Tuple[Optional[str], int, str, str]:
    """
    Parses optional template tag (`t1`–`t5`, `#1`–`#5`, `m1`–`m5`), slide count (`3`–`25`),
    language (`kh`/`en`), and topic from `/ppt` commands or replies.
    Returns `(template_id_or_none, slide_count, lang, topic)`.
    """
    txt = (raw_text or "").strip()
    m_cmd = re.match(r"^/(?:ppt|slide|slides|pptx)(?:@\w+)?\s*(.*)$", txt, flags=re.IGNORECASE | re.DOTALL)
    body = (m_cmd.group(1) if m_cmd else txt).strip()

    template_id: Optional[str] = None
    slide_count = PPT_DEFAULT_SLIDE_COUNT
    forced_lang = ""

    # Consume leading template, count, and/or language tokens in any order (up to 4 header tokens)
    tokens = body.split()
    consumed = 0
    for _ in range(min(4, len(tokens))):
        tok = tokens[consumed]
        tok_ar = tok.translate(_KHMER_TO_ARABIC).lower().strip(",.:;")
        if template_id is None and re.fullmatch(r"(?:t|m|#)\d+", tok_ar):
            norm_tid = normalize_template_id(tok_ar)
            if norm_tid is not None:
                template_id = norm_tid
                consumed += 1
                continue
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
    return template_id, slide_count, lang, topic


def parse_ppt_args(raw_text: str) -> Tuple[int, str, str]:
    """
    Backward-compatible 3-tuple parser returning `(slide_count, lang, topic)`.
      - `/ppt 10 ប្រព័ន្ធព្រះអាទិត្យ` -> `(10, "kh", "ប្រព័ន្ធព្រះអាទិត្យ")`
      - `/ppt t2 10 ប្រព័ន្ធព្រះអាទិត្យ` -> `(10, "kh", "ប្រព័ន្ធព្រះអាទិត្យ")`
    """
    _tpl_id, slide_count, lang, topic = parse_ppt_args_with_template(raw_text)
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


def _build_slot_blueprints(
    tpl_indices: List[int],
    template_id: str = "t1",
) -> List[Dict[str, Any]]:
    """Builds exact per-slide slot expectations from `template_catalog.json` v2."""
    entry = get_template_entry(template_id)
    tpl_id_low = str(entry.get("id") or template_id or "t1").lower()
    is_t1 = tpl_id_low == "t1"
    s_map = entry.get("slides_map") or TEMPLATE_CATALOG
    slot_meta = entry.get("slide_slots") or {}
    photo_slots = entry.get("photo_slots") or {}
    cover_num = int(entry.get("cover_slide") or 1)
    closing_num = int(entry.get("closing_slide") or 33)

    num_to_role: Dict[int, str] = {}
    for role_name, nums in s_map.items():
        if isinstance(nums, list):
            for num in nums:
                if isinstance(num, int) and num not in num_to_role:
                    num_to_role[num] = str(role_name)

    blueprints: List[Dict[str, Any]] = []
    for pos, tpl_num in enumerate(tpl_indices):
        meta = slot_meta.get(str(tpl_num)) or {}
        t_slots = meta.get("text_slots") or {}
        i_slots = meta.get("image_slots") or {}
        tbl_spec = meta.get("table_spec")

        if tpl_num == cover_num:
            role = "cover"
        elif tpl_num == closing_num:
            role = "closing"
        else:
            role = num_to_role.get(tpl_num, "cards_grid")

        img_cnt = int(
            i_slots.get("total")
            or photo_slots.get(str(tpl_num))
            or (SLIDE_PHOTO_SLOT_COUNT.get(tpl_num, 0) if is_t1 else 0)
        )
        if role in ("cover", "closing"):
            items_needed = 0
        else:
            items_needed = int(t_slots.get("items_needed") or 0)
            if items_needed <= 0:
                if role in ("photo_cards", "stats_chart", "timeline", "agenda", "table"):
                    items_needed = 4
                elif role == "section":
                    items_needed = 3
                else:
                    items_needed = max(3, min(6, int(t_slots.get("card_count") or 4)))

        blueprints.append({
            "slide_num": pos + 1,
            "tpl_slide": tpl_num,
            "role": role,
            "items_needed": items_needed,
            "card_count": int(t_slots.get("card_count") or 0),
            "image_slots": img_cnt,
            "table_spec": tbl_spec,
            "has_stats": role == "stats_chart",
        })
    return blueprints


def _build_deck_prompt(
    topic: str,
    slide_count: int,
    lang: str,
    extra_notes: str = "",
    slot_blueprints: Optional[List[Dict[str, Any]]] = None,
) -> str:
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

    bp_block = ""
    if slot_blueprints:
        bp_lines = [
            "EXACT PER-SLIDE SLOT BLUEPRINT (you MUST match the exact `role`, `items` count, `stats`, `table`, and `image_queries` for EVERY slide so ZERO boxes stay blank):"
        ]
        for bp in slot_blueprints:
            parts = [f"Slide {bp['slide_num']}: role=\"{bp['role']}\""]
            if bp.get("items_needed"):
                parts.append(f"exact items={bp['items_needed']}")
            if bp.get("has_stats"):
                parts.append("stats=4 numeric metrics")
            if bp.get("table_spec"):
                parts.append("table=4 headers x 4 rows")
            if bp.get("image_slots"):
                parts.append(f"image_queries={min(4, int(bp['image_slots']))} concise 2-word ASCII English photography terms")
            bp_lines.append("  - " + ", ".join(parts))
        bp_block = "\n" + "\n".join(bp_lines) + "\n"

    return (
        f"You are an expert presentation designer. Create a complete {slide_count}-slide presentation deck on:\n"
        f'Topic: "{topic}"\n'
        f"{notes_block}\n"
        f"{lang_rule}\n"
        f"{bp_block}\n"
        "CRITICAL RULES:\n"
        f"1. `slides` array MUST contain EXACTLY {slide_count} objects (slide 1 = `cover`, slide {slide_count} = `closing`). EVERY slide MUST include a non-empty concise `subtitle`.\n"
        "2. ALWAYS write `image_queries` in plain ASCII English (1-4 concise 2-word or 3-word Wikimedia/Wikipedia photography terms, e.g. [\"solar system\", \"planet earth\"]; avoid generic words like 'photo' or 'wallpaper').\n"
        "3. COMPACT JSON RULE: Keep slide titles <= 10 words, concise headings <= 6 words, details <= 16 words. NEVER return empty items or '...'. "
        'NEVER put unescaped double-quotes `"` inside Khmer/English text values (use `«...»` or single quotes). Output ONLY valid pure JSON.\n'
        "4. Include varied `template_role` layouts across middle slides matching the slot blueprint above (`photo_split`, `photo_cards`, `cards_grid`, `timeline`, `stats_chart`, `table`, `columns`).\n\n"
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
        '      "image_queries": ["solar system", "planet earth"]\n'
        "    }\n"
        "  ]\n"
        "}"
    )


def _derive_ascii_topic_seed(topic: str, slides: List[Dict[str, Any]]) -> str:
    """Extracts a clean 2-3 word ASCII photography seed from `image_queries` or ASCII words in topic."""
    stop_w = {"photo", "image", "picture", "background", "wallpaper", "illustration", "icon", "slide", "ppt"}
    for s in slides:
        for q in (s.get("image_queries") or []):
            words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{1,}", str(q)) if w.lower() not in stop_w]
            if len(words) >= 2:
                return " ".join(words[:3])
            if words:
                return words[0]
    t_words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{1,}", topic or "") if len(w) >= 2 and w.lower() not in stop_w]
    if t_words:
        return " ".join(t_words[:3])
    return "science education"


def _normalize_slides_spec(
    raw_obj: Dict[str, Any],
    topic: str,
    slide_count: int,
    lang: str,
    tpl_indices: Optional[List[int]] = None,
    template_id: Optional[str] = None,
) -> Dict[str, Any]:
    raw_slides = raw_obj.get("slides") if isinstance(raw_obj.get("slides"), list) else []
    deck_title = _clean_slide_text(raw_obj.get("deck_title") or topic, lang=lang, default=topic)
    blueprints = _build_slot_blueprints(tpl_indices, template_id=template_id or "t1") if tpl_indices else None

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
                h_txt = _clamp_str(_clean_slide_text(it.get("heading"), lang=lang), 45)
                d_txt = _clamp_str(_clean_slide_text(it.get("detail"), lang=lang), 135)
                l_txt = _clamp_str(_clean_slide_text(it.get("label"), lang=lang), 18)
                if h_txt or d_txt:
                    items_clean.append({"label": l_txt, "heading": h_txt or deck_title[:32], "detail": d_txt})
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
            if isinstance(q, str) and q.strip() and q.isascii()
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
            "image_queries": queries,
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
            "image_queries": [],
        }]

    ascii_seed = _derive_ascii_topic_seed(topic, cleaned_slides)
    for cs in cleaned_slides:
        if not cs["image_queries"]:
            cs["image_queries"] = [ascii_seed]

    # Pad cleanly if model returned fewer than requested
    while len(cleaned_slides) < slide_count:
        insert_pos = max(1, len(cleaned_slides) - 1)
        src_donor = cleaned_slides[min(1, len(cleaned_slides) - 1)]
        next_role = default_mid_roles[len(cleaned_slides) % len(default_mid_roles)]
        cleaned_slides.insert(insert_pos, {
            "template_role": next_role,
            "title": _clamp_str(f"{deck_title} ({len(cleaned_slides)})", 65),
            "subtitle": "ចំណុចសំខាន់បន្ថែម" if lang == "kh" else "Additional Highlights",
            "items": [dict(x) for x in (src_donor.get("items") or [])[:4]] or [
                {"label": "01", "heading": deck_title[:36], "detail": "សង្ខេបខ្លឹមសារគោល" if lang == "kh" else "Core summary point"}
            ],
            "stats": [dict(x) for x in (src_donor.get("stats") or [])],
            "table": {
                "headers": list((src_donor.get("table") or {}).get("headers") or []),
                "rows": [list(r) for r in ((src_donor.get("table") or {}).get("rows") or [])],
            },
            "image_queries": list(src_donor.get("image_queries") or [ascii_seed]),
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

    if slide_count >= 5 and not blueprints and cleaned_slides[1]["template_role"] not in ("agenda", "welcome_intro"):
        cleaned_slides[1]["template_role"] = "agenda"

    cleaned_slides[-1]["template_role"] = "closing"
    cleaned_slides[-1]["title"] = "សូមអរគុណ!" if lang == "kh" else "Thank You"
    if not cleaned_slides[-1]["subtitle"]:
        cleaned_slides[-1]["subtitle"] = (
            "សូមអរគុណសម្រាប់ការយកចិត្តទុកដាក់ស្ដាប់"
            if lang == "kh"
            else "Thank you for your attention"
        )

    # Local Slot-Completeness Enforcement: guarantee zero empty boxes/cards/stats/tables/queries!
    for pos, cs in enumerate(cleaned_slides):
        bp = blueprints[pos] if (blueprints and pos < len(blueprints)) else None
        if bp:
            cs["tpl_slide"] = bp["tpl_slide"]
            cs["template_role"] = bp["role"]
            need_items = int(bp.get("items_needed") or 0)
            need_imgs = int(bp.get("image_slots") or 0)
            has_table = bool(bp.get("table_spec"))
            has_stats = bool(bp.get("has_stats"))
        else:
            role_now = cs["template_role"]
            need_items = 0 if role_now in ("cover", "closing") else 4
            need_imgs = 1
            has_table = role_now == "table"
            has_stats = role_now == "stats_chart"

        if need_items > 0:
            items_list = cs["items"]
            while len(items_list) < need_items:
                k = len(items_list) + 1
                base_it = items_list[(k - 1) % len(items_list)] if items_list else {}
                base_h = base_it.get("heading") or cs["title"] or deck_title
                items_list.append({
                    "label": f"{k:02d}",
                    "heading": _clamp_str(base_h, 36) if not items_list else _clamp_str(f"{cs['subtitle'][:24]} ({k})", 42),
                    "detail": _clamp_str(base_it.get("detail") or cs["subtitle"] or cs["title"], 115),
                })
            for k_idx, it in enumerate(items_list):
                if not it.get("label"):
                    it["label"] = f"{k_idx + 1:02d}"
                if not it.get("detail"):
                    it["detail"] = _clamp_str(cs["subtitle"] or it.get("heading") or cs["title"], 115)

        if has_stats and len(cs["stats"]) < 4:
            for k_idx in range(len(cs["stats"]), 4):
                src_it = cs["items"][k_idx] if k_idx < len(cs["items"]) else {}
                cs["stats"].append({
                    "value": f"{min(95, 55 + k_idx * 10)}%",
                    "label": _clamp_str(src_it.get("heading") or cs["title"], 32),
                    "detail": _clamp_str(src_it.get("detail") or cs["subtitle"], 90),
                })

        if has_table:
            tbl = cs["table"]
            if len(tbl["headers"]) < 4:
                def_h = (["ចំណុច", "ពិពណ៌នា", "សារៈសំខាន់", "សម្គាល់"] if lang == "kh" else ["Topic", "Description", "Impact", "Status"])
                while len(tbl["headers"]) < 4:
                    tbl["headers"].append(def_h[len(tbl["headers"])])
            while len(tbl["rows"]) < 4:
                r_i = len(tbl["rows"])
                src_it = cs["items"][r_i] if r_i < len(cs["items"]) else {}
                tbl["rows"].append([
                    _clamp_str(src_it.get("heading") or f"#{r_i + 1}", 26),
                    _clamp_str(src_it.get("detail") or cs["subtitle"], 34),
                    _clamp_str(src_it.get("label") or ("សំខាន់" if lang == "kh" else "Key"), 16),
                    "✓",
                ])

        if need_imgs > 1 and len(cs["image_queries"]) < need_imgs:
            q0 = cs["image_queries"][0] if cs["image_queries"] else ascii_seed
            while len(cs["image_queries"]) < min(4, need_imgs):
                k_i = len(cs["image_queries"])
                h_words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{2,}", (cs["items"][k_i]["heading"] if k_i < len(cs["items"]) else ""))]
                cand_q = " ".join(h_words[:2]) if h_words else f"{q0} {k_i + 1}"
                cs["image_queries"].append(cand_q)

    return {
        "deck_title": deck_title,
        "lang": lang,
        "slide_count": slide_count,
        "slides": cleaned_slides,
    }


try:
    from model_config import (
        get_fast_models as _mc_get_fast_models,
        is_lite_model as _mc_is_lite_model,
    )
except ImportError:
    def _mc_get_fast_models() -> Tuple[str, ...]:
        return tuple(PREFERRED_VISION_MODELS)
    def _mc_is_lite_model(model_name: str) -> bool:
        low = (model_name or "").strip().lower()
        return ("-lite" in low) or low.endswith("lite")


def _build_gen_config_for_model(model_name: str, slide_count: int) -> Dict[str, Any]:
    """
    Builds Gemini `generationConfig` cleanly:
    - Scales `maxOutputTokens` dynamically (`min(8192, max(4500, slide_count * 600))`) for dense Khmer UTF-8.
    - NEVER adds `thinkingConfig` to `lite` models (which reject it with HTTP 400).
    """
    max_tokens = min(PPT_MAX_OUTPUT_TOKENS, max(4500, int(slide_count) * 600))
    cfg: Dict[str, Any] = {
        "temperature": 0.3,
        "maxOutputTokens": max_tokens,
        "responseMimeType": "application/json",
    }
    if not _mc_is_lite_model(model_name):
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
    template_id: Optional[str] = None,
    tpl_indices: Optional[List[int]] = None,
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

    eff_tpl_id = normalize_template_id(template_id or "t1") or "t1" if template_id else None
    resolved_indices = tpl_indices
    if resolved_indices is None and eff_tpl_id:
        resolved_indices = select_template_indices_first(slide_count, template_id=eff_tpl_id)
    slot_blueprints = _build_slot_blueprints(resolved_indices, template_id=eff_tpl_id or "t1") if resolved_indices else None

    prompt = _build_deck_prompt(
        topic,
        slide_count,
        lang,
        extra_notes=extra_notes,
        slot_blueprints=slot_blueprints,
    )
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

    # Respect GEMINI_FAST_MODELS env override when explicitly set; otherwise preserve Wave-1 racing order
    fast_pool = list(_mc_get_fast_models())
    if (os.environ.get("GEMINI_FAST_MODELS") or "").strip() and fast_pool:
        wave1_models: List[Tuple[str, int]] = [
            (fast_pool[0], 0),
            (fast_pool[1] if len(fast_pool) > 1 else fast_pool[0], 1 if len(keys) > 1 else 0),
        ]
    else:
        wave1_models = [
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
                    norm = _normalize_slides_spec(
                        res["parsed"],
                        topic=topic,
                        slide_count=slide_count,
                        lang=lang,
                        tpl_indices=resolved_indices,
                        template_id=eff_tpl_id,
                    )
                    return norm, str(res["model"]), ""
                errors.append(str(res.get("trace") or "Wave1Fail"))
    finally:
        pool.shutdown(wait=False)

    # Wave-2 Sequential Fallbacks with remaining budget
    wave1_names = {m for m, _ in wave1_models}
    base_wave2 = list(_mc_get_fast_models()) if (os.environ.get("GEMINI_FAST_MODELS") or "").strip() else list(PREFERRED_VISION_MODELS)
    wave2_models = [m for m in base_wave2 if m not in wave1_names]
    for idx, model_name in enumerate(wave2_models):
        if time.monotonic() >= deadline - 2.0:
            break
        res = _run_model_with_key_rotation(model_name, idx % len(keys))
        if res.get("ok") and res.get("parsed"):
            norm = _normalize_slides_spec(
                res["parsed"],
                topic=topic,
                slide_count=slide_count,
                lang=lang,
                tpl_indices=resolved_indices,
                template_id=eff_tpl_id,
            )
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
            if im.width < 350 or im.height < 220:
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


def _simplify_photo_query(query: str) -> List[str]:
    """
    Produces clean ordered query variants (`[clean_full, core_2_words]`) so Wikimedia Commons /
    Wikipedia don't return 0 results on overly long 4+ word phrases.
    """
    raw = re.sub(r"\s+", " ", (query or "").strip())
    if not raw:
        return []
    stop_words = {
        "photo", "image", "picture", "wallpaper", "background", "illustration",
        "icon", "diagram", "view", "hd", "high", "resolution", "free",
    }
    tokens = re.findall(r"[A-Za-z0-9\u1780-\u17FF'-]+", raw)
    core = [t for t in tokens if t.lower() not in stop_words and not t.isdigit()]
    variants: List[str] = []
    clean_full = " ".join(core) if core else raw
    if clean_full:
        variants.append(clean_full)
    if len(core) >= 2:
        short_2 = " ".join(core[:2])
        if short_2.lower() != clean_full.lower():
            variants.append(short_2)
    return variants or [raw]


def _candidate_urls_from_pexels(query: str) -> List[str]:
    key = (os.environ.get("PEXELS_API_KEY") or "").strip()
    if not key:
        return []
    try:
        hdrs = dict(PHOTO_HTTP_HEADERS)
        hdrs["Authorization"] = key
        r = _vision_http_get(
            f"https://api.pexels.com/v1/search?query={quote_plus(query)}&per_page=5",
            headers=hdrs,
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
        hdrs = dict(PHOTO_HTTP_HEADERS)
        hdrs["Authorization"] = f"Client-ID {key}"
        r = _vision_http_get(
            f"https://api.unsplash.com/search/photos?query={quote_plus(query)}&per_page=5",
            headers=hdrs,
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
            f"https://api.openverse.org/v1/images/?q={quote_plus(query)}&page_size=6&license_type=commercial,modification",
            headers=PHOTO_HTTP_HEADERS,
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
    for gsr_q in (f"{query} filetype:bitmap", query):
        try:
            r = _vision_http_get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": gsr_q,
                    "gsrnamespace": "6",
                    "gsrlimit": "6",
                    "prop": "imageinfo",
                    "iiprop": "url|mime|size",
                    "iiurlwidth": "1200",
                    "format": "json",
                },
                headers=PHOTO_HTTP_HEADERS,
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
                        if w and w < 350:
                            continue
                        u = str(ii.get("thumburl") or ii.get("url") or "").strip()
                        if u:
                            urls.append(u)
                if urls:
                    return urls
        except Exception:
            pass
    return []


def _candidate_urls_from_wikipedia(query: str, wiki_host: str = "en.wikipedia.org") -> List[str]:
    try:
        r = _vision_http_get(
            f"https://{wiki_host}/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": query,
                "gsrlimit": "5",
                "prop": "pageimages",
                "pithumbsize": "1200",
                "format": "json",
            },
            headers=PHOTO_HTTP_HEADERS,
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


def _candidate_urls_from_km_wikipedia(query: str) -> List[str]:
    return _candidate_urls_from_wikipedia(query, wiki_host="km.wikipedia.org")


def fetch_real_internet_photo(
    query: str,
    target_w: int = 1200,
    target_h: int = 750,
    used_urls: Optional[set] = None,
    url_lock: Optional[threading.Lock] = None,
) -> Optional[bytes]:
    """
    Fetches a real landscape/subject photograph from Pexels/Unsplash (optional env keys)
    -> Wikimedia Commons (`iiurlwidth=1200`, `DaraSlideBot/2.1` compliant User-Agent)
    -> Wikipedia (`en.wikipedia.org`, then `km.wikipedia.org`) -> Openverse, automatically
    simplifying multi-word queries when needed, deduplicating `used_urls`, and LANCZOS-cropping.
    """
    variants = _simplify_photo_query(query)
    if not variants:
        return None

    sources = (
        _candidate_urls_from_pexels,
        _candidate_urls_from_unsplash,
        _candidate_urls_from_wikimedia,
        _candidate_urls_from_wikipedia,
        _candidate_urls_from_km_wikipedia,
        _candidate_urls_from_openverse,
    )
    tried_urls: set = set()
    for q_var in variants:
        for src_fn in sources:
            urls = src_fn(q_var)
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
                        headers=PHOTO_HTTP_HEADERS,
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

def _build_template_fallback_order(entry: Dict[str, Any], cover_idx: int, closing_idx: int) -> List[int]:
    """Builds prioritized unique interior slide indices for a given template entry."""
    if str(entry.get("id") or "").lower() == "t1" and int(entry.get("usable_max_slide") or 33) == 33:
        return [
            2, 8, 5, 6, 7, 16, 14, 9, 10, 11, 20, 23, 25, 27, 28,
            30, 17, 26, 22, 24, 29, 32, 31, 4, 13, 19, 21, 15, 18, 12, 3,
        ]
    s_map = entry.get("slides_map") or {}
    usable_max = int(entry.get("usable_max_slide") or closing_idx or 33)
    excluded = {cover_idx, closing_idx}
    ordered: List[int] = []
    seen: set = set(excluded)
    role_priority = (
        "agenda",
        "photo_split",
        "cards_grid",
        "photo_cards",
        "timeline",
        "stats_chart",
        "table",
        "columns",
        "welcome_intro",
        "section",
    )
    for role in role_priority:
        for num in s_map.get(role) or []:
            if isinstance(num, int) and 1 <= num <= usable_max and num not in seen:
                ordered.append(num)
                seen.add(num)
    for num in range(1, usable_max + 1):
        if num not in seen:
            ordered.append(num)
            seen.add(num)
    return ordered


def select_template_indices_first(slide_count: int, template_id: str = "t1") -> List[int]:
    """
    Template-First Slide Selector: chooses `slide_count` unique template slides BEFORE
    prompting Gemini so the LLM knows exact `items_needed`, `table_spec`, and `image_slots`.
    Guarantees 40%–60% of interior slides carry photo slots alongside Agenda, Stats, Table & Cards.
    """
    n = max(2, int(slide_count))
    selected: List[int] = [0] * n
    used: set = set()
    entry = get_template_entry(template_id)
    tpl_id_low = str(entry.get("id") or template_id or "t1").lower()
    s_map = entry.get("slides_map") or TEMPLATE_CATALOG
    slot_meta = entry.get("slide_slots") or {}
    photo_slots = entry.get("photo_slots") or {}
    cover_idx = int(entry.get("cover_slide") or 1)
    closing_idx = int(entry.get("closing_slide") or 33)
    usable_max = int(entry.get("usable_max_slide") or closing_idx or 33)

    if n >= 1:
        selected[0] = cover_idx
        used.add(cover_idx)
    if n >= 2:
        selected[-1] = closing_idx
        used.add(closing_idx)

    agenda_cands = [x for x in (s_map.get("agenda") or []) if isinstance(x, int) and 1 <= x <= usable_max and x not in used]
    agenda_pref = agenda_cands[0] if agenda_cands else 0
    if n >= 5 and agenda_pref:
        selected[1] = agenda_pref
        used.add(agenda_pref)

    def _slot_img_cnt(num: int) -> int:
        meta = slot_meta.get(str(num)) or {}
        tot = int((meta.get("image_slots") or {}).get("total") or photo_slots.get(str(num)) or (SLIDE_PHOTO_SLOT_COUNT.get(num, 0) if tpl_id_low == "t1" else 0))
        return tot

    photo_pool: List[int] = []
    for role in ("photo_split", "photo_cards"):
        for num in s_map.get(role) or []:
            if isinstance(num, int) and 1 <= num <= usable_max and num not in used and num not in photo_pool and _slot_img_cnt(num) > 0:
                photo_pool.append(num)
    for num in range(1, usable_max + 1):
        if num not in used and num not in photo_pool and _slot_img_cnt(num) > 0:
            photo_pool.append(num)

    # Prefer rich non-photo layouts next (stats_chart, table, cards_grid, timeline, columns)
    stats_cands = [x for x in (s_map.get("stats_chart") or []) if isinstance(x, int) and 1 <= x <= usable_max and x not in used]
    table_cands = [x for x in (s_map.get("table") or []) if isinstance(x, int) and 1 <= x <= usable_max and x not in used]
    cards_cands = [x for x in (s_map.get("cards_grid") or []) if isinstance(x, int) and 1 <= x <= usable_max and x not in used]
    time_cands = [x for x in (s_map.get("timeline") or []) if isinstance(x, int) and 1 <= x <= usable_max and x not in used]
    col_cands = [x for x in (s_map.get("columns") or []) if isinstance(x, int) and 1 <= x <= usable_max and x not in used]

    interior_positions = [i for i in range(1, n - 1) if selected[i] == 0]
    min_photo_slides = max(1, (len(interior_positions) * 5 + 9) // 10)  # ~50% of interior slots

    # Build alternating visual-first schedule: [photo, card/timeline, photo, stats, photo, table, ...]
    non_photo_cycle: List[int] = []
    for group in (cards_cands[:2], stats_cands[:1], time_cands[:1], table_cands[:1], cards_cands[2:], col_cands, stats_cands[1:], table_cands[1:]):
        for g in group:
            if g not in non_photo_cycle:
                non_photo_cycle.append(g)

    p_i = 0
    np_i = 0
    photos_assigned = 0
    for idx_in_list, pos in enumerate(interior_positions):
        chosen = 0
        want_photo = (photos_assigned < min_photo_slides and idx_in_list % 2 == 0) or (
            len(interior_positions) - idx_in_list <= max(0, min_photo_slides - photos_assigned)
        )
        if want_photo:
            while p_i < len(photo_pool) and photo_pool[p_i] in used:
                p_i += 1
            if p_i < len(photo_pool):
                chosen = photo_pool[p_i]
                p_i += 1
                photos_assigned += 1
        if not chosen:
            while np_i < len(non_photo_cycle) and non_photo_cycle[np_i] in used:
                np_i += 1
            if np_i < len(non_photo_cycle):
                chosen = non_photo_cycle[np_i]
                np_i += 1
        if not chosen:
            fallback_order = _build_template_fallback_order(entry, cover_idx, closing_idx)
            chosen = next((cand for cand in fallback_order if cand not in used), 0)
            if not chosen and fallback_order:
                chosen = fallback_order[(pos - 1) % len(fallback_order)]
        selected[pos] = chosen
        if chosen:
            used.add(chosen)
            if _slot_img_cnt(chosen) > 0 and not want_photo:
                photos_assigned += 1

    return selected


def select_template_indices(slides_spec: List[Dict[str, Any]], template_id: str = "t1") -> List[int]:
    """
    Maps `N` slide specs cleanly to `N` UNIQUE 1-based template slide indices within the
    selected template's usable range (never icon asset sheets), preserving flow: Cover -> Agenda -> Body -> Closing.
    Honors pre-assigned unique `tpl_slide` stamps from template-first slot-aware generation when valid.
    """
    n = len(slides_spec)
    entry = get_template_entry(template_id)
    cover_idx = int(entry.get("cover_slide") or 1)
    closing_idx = int(entry.get("closing_slide") or 33)
    usable_max = int(entry.get("usable_max_slide") or closing_idx or 33)

    if n >= 2 and all(isinstance(s.get("tpl_slide"), int) and 1 <= int(s["tpl_slide"]) <= usable_max for s in slides_spec):
        pre = [int(s["tpl_slide"]) for s in slides_spec]
        if pre[0] == cover_idx and pre[-1] == closing_idx and len(set(pre)) == n:
            return pre

    selected: List[int] = [0] * n
    used: set = set()
    s_map = entry.get("slides_map") or TEMPLATE_CATALOG
    agenda_cands = [x for x in (s_map.get("agenda") or []) if x not in (cover_idx, closing_idx)]
    agenda_pref = agenda_cands[0] if agenda_cands else 0

    # Reserve Cover and Closing
    if n >= 1:
        selected[0] = cover_idx
        used.add(cover_idx)
    if n >= 2:
        selected[-1] = closing_idx
        used.add(closing_idx)

    fallback_order = _build_template_fallback_order(entry, cover_idx, closing_idx)

    for i in range(1, max(1, n - 1)):
        role = str(slides_spec[i].get("template_role") or "cards_grid")
        pool = list(s_map.get(role) or [])
        if i == 1 and n >= 5 and agenda_pref and agenda_pref not in used:
            chosen = agenda_pref
        else:
            chosen = next((cand for cand in pool if cand not in used and cand not in (cover_idx, closing_idx)), 0)
            if not chosen:
                chosen = next((cand for cand in fallback_order if cand not in used), 0)
        if not chosen and fallback_order:
            # Ultimate wrap-around only if deck exceeds a future compact template's unique interior count
            chosen = fallback_order[(i - 1) % len(fallback_order)]
        selected[i] = chosen
        if chosen:
            used.add(chosen)

    return selected


def _fetch_all_deck_photos_parallel(
    slides_spec: List[Dict[str, Any]],
    tpl_indices: List[int],
    template_id: str = "t1",
) -> Dict[Tuple[int, int], bytes]:
    """
    Builds distinct per-slot `(slide_pos, slot_idx) -> (query, target_px_w, target_px_h)` jobs
    using template-aware v2 `slide_slots` counts & dimensions and downloads unique photos concurrently.
    """
    entry = get_template_entry(template_id)
    slot_meta = entry.get("slide_slots") or {}
    slot_map = entry.get("photo_slots") or {}
    dims_map = entry.get("photo_dims") or {}
    is_t1 = str(entry.get("id") or "t1").lower() == "t1"
    jobs: Dict[Tuple[int, int], Tuple[str, int, int]] = {}
    used_queries: set = set()
    ascii_fallback_seed = _derive_ascii_topic_seed(
        " ".join(str(s.get("title") or "") for s in slides_spec[:2]),
        slides_spec,
    )

    for pos, (s_spec, tpl_num) in enumerate(zip(slides_spec, tpl_indices)):
        meta_i = (slot_meta.get(str(tpl_num)) or {}).get("image_slots") or {}
        slots = int(meta_i.get("total") or slot_map.get(str(tpl_num)) or (SLIDE_PHOTO_SLOT_COUNT.get(tpl_num, 0) if is_t1 else 0))
        if slots <= 0:
            continue
        base_queries = [str(q).strip() for q in (s_spec.get("image_queries") or []) if str(q).strip()]
        items = s_spec.get("items") or []
        dim_pair = meta_i.get("primary_dims") or dims_map.get(str(tpl_num))
        if isinstance(dim_pair, (list, tuple)) and len(dim_pair) >= 2 and int(dim_pair[0]) > 0 and int(dim_pair[1]) > 0:
            raw_w, raw_h = int(dim_pair[0]), int(dim_pair[1])
            scale = 1.0
            if max(raw_w, raw_h) > 1400:
                scale = 1400.0 / max(raw_w, raw_h)
            elif max(raw_w, raw_h) < 700:
                scale = 700.0 / max(raw_w, raw_h)
            tw = max(360, int(round(raw_w * scale)))
            th = max(280, int(round(raw_h * scale)))
        elif tpl_num == int(entry.get("cover_slide") or 1):
            tw, th = 1400, 788
        elif is_t1 and tpl_num == 27:
            tw, th = 1400, 788
        elif is_t1 and tpl_num in (8, 10, 25):
            tw, th = 620, 860
        elif is_t1 and tpl_num in (13, 16, 23, 30):
            tw, th = 820, 480
        else:
            tw, th = 640, 560

        for slot_idx in range(slots):
            if slot_idx < len(base_queries):
                q = base_queries[slot_idx]
            elif slot_idx < len(items) and (items[slot_idx].get("heading") or "").isascii():
                q = f"{items[slot_idx]['heading']} {base_queries[0] if base_queries else ascii_fallback_seed}".strip()
            else:
                q_seed = base_queries[0] if base_queries else ascii_fallback_seed
                q = f"{q_seed} {slot_idx + 1}" if q_seed in used_queries else q_seed
            used_queries.add(q)
            jobs[(pos, slot_idx)] = (q, tw, th)

    if not jobs:
        return {}

    used_urls: set = set()
    url_lock = threading.Lock()
    results: Dict[Tuple[int, int], bytes] = {}
    pool = ThreadPoolExecutor(max_workers=6)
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
    if _PRICE_PLACEHOLDER_RE.fullmatch(norm):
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
                low = re.sub(r"\s+", " ", (sh.text or "")).strip().lower()
                if "insert the title" in low or "insert the sub" in low:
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
    Handles 2-box (`Heading`, `Body`) and 3-box (`01`, `Heading`, `Body`) template groups.
    """
    pairs: List[Tuple[int, int, Optional[Any], Optional[Any]]] = []
    for sh in slide.shapes:
        if sh.shape_type.name != "GROUP":
            continue
        txt_shapes = [s for s in _iter_group_text_shapes(sh) if (s.text or "").strip()]
        if not txt_shapes:
            continue
        # Filter out pure numeric/percentage badges when selecting heading vs body
        non_badge = [
            s for s in txt_shapes
            if not re.fullmatch(r"(?:\d{1,3}%?|\d{4}|\$\d+(?:\.\d{2})?)", (s.text or "").strip())
        ]
        work = non_badge if len(non_badge) >= 2 else txt_shapes
        work.sort(key=lambda x: (x.top, len(x.text or "")))
        if len(work) >= 2:
            # Prefer concise label as heading and longer description as body
            head_sh = min(work, key=lambda x: len((x.text or "").strip()))
            body_sh = max(work, key=lambda x: len((x.text or "").strip()))
            if head_sh is body_sh:
                head_sh, body_sh = work[0], work[-1]
            pairs.append((sh.top, sh.left, head_sh, body_sh))
        else:
            pairs.append((sh.top, sh.left, work[0], None))
    pairs.sort(key=lambda x: (x[0] // 457200, x[1]))
    return [(h, b) for _, _, h, b in pairs]


def _inject_image_into_shape(slide: Any, sh: Any, img_bytes: bytes) -> bool:
    """
    Injects real raster image bytes into any of the 4 PPTX image slot types:
    - Empty `placeholder_picture` (`hasattr(sh, 'insert_picture')`)
    - Pre-filled `PlaceholderPicture` / `PICTURE` shape / `blip_fill_shape` (`a:blip r:embed`),
      both top-level and inside `GroupShape`, by attaching a fresh per-shape image part so
      crop geometry, masks, shadows, and z-order stay 100% intact.
    """
    from pptx.oxml.ns import qn as _qn

    if hasattr(sh, "insert_picture"):
        try:
            sh.insert_picture(io.BytesIO(img_bytes))
            return True
        except Exception:
            pass
    try:
        blips = sh._element.findall(".//" + _qn("a:blip"))
        if blips:
            _img_part, new_rid = slide.part.get_or_add_image_part(io.BytesIO(img_bytes))
            for blip in blips:
                blip.set(_qn("r:embed"), new_rid)
            return True
    except Exception:
        pass
    return False


def _collect_slide_image_slots(slide: Any) -> List[Any]:
    """
    Collects all injectable image shapes on a slide (across top-level & nested GroupShapes),
    covering `placeholder_picture`, `picture` (>=1.2x1.0 in), and `blip_fill_shape` (>=1.2x1.0 in),
    sorted deterministically top-to-bottom, left-to-right.
    """
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from pptx.oxml.ns import qn as _qn

    slots: List[Any] = []
    seen_els: set = set()
    for _p, sh in iter_all_shapes(slide):
        if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
            continue
        el = getattr(sh, "_element", sh)
        if el in seen_els:
            continue
        w_in = (getattr(sh, "width", 0) or 0) / 914400.0
        h_in = (getattr(sh, "height", 0) or 0) / 914400.0
        is_pic_ph = getattr(sh, "is_placeholder", False) and sh.placeholder_format.type.name == "PICTURE"
        is_real_pic = sh.shape_type == MSO_SHAPE_TYPE.PICTURE and w_in >= 1.2 and h_in >= 1.0
        has_blip_fill = bool(sh._element.findall(".//" + _qn("a:blip"))) and w_in >= 1.2 and h_in >= 1.0
        if is_pic_ph or is_real_pic or has_blip_fill:
            seen_els.add(el)
            slots.append(sh)
    slots.sort(key=lambda s: ((getattr(s, "top", 0) or 0) // 457200, getattr(s, "left", 0) or 0))
    return slots


def _replace_cover_background_photo(slide: Any, photo_bytes: bytes, prs: Any = None) -> bool:
    """Safely updates the Cover Slide layout background raster blob when dedicated to Cover."""
    try:
        from pptx.oxml.ns import qn as _qn

        layout = slide.slide_layout
        if prs is not None:
            shared = sum(1 for s in prs.slides if s.slide_layout == layout)
            if shared > 1:
                return False
        cands = []
        for r_id, rel in layout.part.rels.items():
            if "image" in rel.reltype:
                target = rel.target_part
                cands.append((len(getattr(target, "blob", b"")), r_id, target))
        cands.sort(key=lambda x: x[0], reverse=True)
        for blob_len, r_id, target in cands:
            if blob_len > 25000:
                try:
                    _new_part, new_rid = layout.part.get_or_add_image_part(io.BytesIO(photo_bytes))
                    updated = False
                    for blip in layout._element.findall(".//" + _qn("a:blip")):
                        if blip.get(_qn("r:embed")) == r_id:
                            blip.set(_qn("r:embed"), new_rid)
                            updated = True
                    if not updated:
                        target._blob = photo_bytes
                    return True
                except Exception:
                    target._blob = photo_bytes
                    return True
    except Exception as e:
        print(f"[PPT Cover BG Replace SafeFallback] {e}")
    return False


def _populate_template_slide(
    slide: Any,
    tpl_num: int,
    spec: Dict[str, Any],
    photo_map: Dict[Tuple[int, int], bytes],
    slide_pos: int,
    lang: str,
    template_id: str = "t1",
    entry: Optional[Dict[str, Any]] = None,
    prs: Any = None,
) -> None:
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN

    tpl_entry = entry or get_template_entry(template_id)
    tpl_id_low = str(tpl_entry.get("id") or template_id or "t1").lower()
    is_t1 = tpl_id_low == "t1"
    cover_num = int(tpl_entry.get("cover_slide") or 1)
    closing_num = int(tpl_entry.get("closing_slide") or 33)

    title = spec.get("title") or ""
    subtitle = spec.get("subtitle") or ("សង្ខេបខ្លឹមសារ" if lang == "kh" else "Overview")
    items = spec.get("items") or []
    stats = spec.get("stats") or []
    tbl_data = spec.get("table") or {}

    # 1. Cover Slide (supports top-level shapes on t1/t2/t4 AND grouped cover shapes on t3/t5)
    if tpl_num == cover_num:
        title_done = False
        sub_done = False
        for _p, sh in iter_all_shapes(slide):
            if sh.has_text_frame:
                low = re.sub(r"\s+", " ", (sh.text or "")).strip().lower()
                if "free-powerpoint-templates" in low or "allppt" in low or "hompageurl" in low:
                    _set_shape_text(sh, "")
                elif ("free" in low and "ppt" in low) or ("presentation" in low and not title_done and "insert" not in low):
                    _set_shape_text(sh, title, max_chars_before_shrink=40, is_big_title=True)
                    title_done = True
                elif "insert the" in low:
                    _set_shape_text(sh, subtitle, fixed_pt=13.5, is_big_title=False)
                    sub_done = True
        if not title_done:
            rem_txts = [
                sh for _p, sh in iter_all_shapes(slide)
                if sh.has_text_frame and (sh.text or "").strip() and not _is_forbidden_placeholder_text(sh.text)
            ]
            if rem_txts:
                _set_shape_text(rem_txts[0], title, max_chars_before_shrink=40, is_big_title=True)
        cov_pic = photo_map.get((slide_pos, 0))
        if cov_pic:
            for cov_sh in _collect_slide_image_slots(slide):
                _inject_image_into_shape(slide, cov_sh, cov_pic)
            if tpl_entry.get("cover_has_bg_img", is_t1):
                _replace_cover_background_photo(slide, cov_pic, prs=prs)
        _scrub_watermarks_and_unused_dummy(slide)
        return

    # 2. Insert real photos across ALL image slot types (placeholder_picture, picture, blip_fill_shape, incl. Groups)
    pic_slots = _collect_slide_image_slots(slide)
    fallback_photos = list(photo_map.values())
    for slot_idx, sh_slot in enumerate(pic_slots):
        img_bytes = photo_map.get((slide_pos, slot_idx))
        if not img_bytes and fallback_photos:
            img_bytes = fallback_photos[slot_idx % len(fallback_photos)]
        if img_bytes:
            if not _inject_image_into_shape(slide, sh_slot, img_bytes):
                print(f"[PPT insert_picture skip] tpl={tpl_id_low} slide={slide_pos+1} slot={slot_idx}")

    # 3. Closing Slide (handles placeholders on t1, top-level boxes on t2/t4, and GROUPs on t3/t5)
    if tpl_num == closing_num:
        all_txt_shapes = [
            s for _p, s in iter_all_shapes(slide)
            if s.has_text_frame
            and (s.text or "").strip()
            and "free-powerpoint-templates" not in (s.text or "").lower()
            and "allppt" not in (s.text or "").lower()
        ]
        all_txt_shapes.sort(key=lambda s: (s.top, s.left))
        t_box = next((s for s in all_txt_shapes if "thank" in (s.text or "").lower()), None) or (all_txt_shapes[0] if all_txt_shapes else None)
        s_box = next((s for s in all_txt_shapes if s is not t_box and "insert the" in (s.text or "").lower()), None)
        if s_box is None:
            s_box = next((s for s in all_txt_shapes if s is not t_box), None)
        if t_box is not None:
            _set_shape_text(t_box, title, max_chars_before_shrink=30, is_big_title=True)
        if s_box is not None:
            _set_shape_text(s_box, subtitle, fixed_pt=13.5)
        _scrub_watermarks_and_unused_dummy(slide)
        return

    # 4. Subtitle Fill Everywhere (`Insert the title...` / `Insert the Sub Title...` across shapes & groups)
    # Track underlying XML elements (`_element`) rather than transient `id(wrapper)` addresses so GC reuse never collides.
    def _el(sh: Any) -> Any:
        return getattr(sh, "_element", sh)

    consumed_ids: set = set()
    for _p, sh in iter_all_shapes(slide):
        if sh.has_text_frame and "insert the" in (sh.text or "").lower():
            _set_shape_text(sh, subtitle, fixed_pt=12.5, is_big_title=False)
            consumed_ids.add(_el(sh))

    # 5. Main Slide Header Title Fill (Placeholder or top title box across t1-t5)
    main_title_done = False
    header_cands = sorted(
        [
            s
            for _p, s in iter_all_shapes(slide)
            if s.has_text_frame
            and _el(s) not in consumed_ids
            and getattr(s, "is_placeholder", False)
            and s.placeholder_format.type.name != "PICTURE"
        ],
        key=lambda s: (s.top, s.left),
    )
    for sh in header_cands:
        low = re.sub(r"\s+", " ", (sh.text or "")).strip().lower()
        if ("name" in low and "here" in low) or low in ("content", "contents"):
            continue
        _set_shape_text(sh, title, max_chars_before_shrink=36, is_big_title=True)
        consumed_ids.add(_el(sh))
        main_title_done = True
        break

    if not main_title_done:
        top_cands = sorted(
            [s for _p, s in iter_all_shapes(slide) if s.has_text_frame and _el(s) not in consumed_ids and s.top < 1.35 * 914400],
            key=lambda x: (x.top, x.left),
        )
        for sh in top_cands:
            low = re.sub(r"\s+", " ", (sh.text or "")).strip().lower()
            if any(k in low for k in ("portfolio", "modern", "agenda", "style", "infographic", "timeline", "section", "our team")):
                _set_shape_text(sh, title, max_chars_before_shrink=36, is_big_title=True)
                consumed_ids.add(_el(sh))
                main_title_done = True
                break
        if not main_title_done and top_cands:
            for sh in top_cands:
                if _is_forbidden_placeholder_text(sh.text):
                    _set_shape_text(sh, title, max_chars_before_shrink=36, is_big_title=True)
                    consumed_ids.add(_el(sh))
                    main_title_done = True
                    break

    # 6. Special Focus Box: t1 Slide 5 (`PowerPoint Presentation` under left red circle)
    if is_t1 and tpl_num == 5:
        for sh in slide.shapes:
            if sh.has_text_frame and "powerpoint" in (sh.text or "").lower():
                focal = (items[0].get("heading") if items else "") or title
                _set_shape_text(sh, _clamp_str(focal, 28), fixed_pt=14.5, bold=True, align=PP_ALIGN.CENTER)
                consumed_ids.add(_el(sh))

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
            # Multi-table comparison cards (t1 Slide 15, t3 Slide 21, t4 Slide 21, t5 Slide 28)
            tables_sorted = sorted(
                [sh for sh in slide.shapes if getattr(sh, "has_table", False)],
                key=lambda s: (s.top // 457200, s.left),
            )
            for t_idx, t_sh in enumerate(tables_sorted):
                t = t_sh.table
                it = items[t_idx] if t_idx < len(items) else {"heading": f"0{t_idx+1}", "detail": subtitle, "label": f"0{t_idx+1}"}
                # Row 0 header
                hdr_done = False
                for c_idx in range(len(t.columns)):
                    cell = t.cell(0, c_idx)
                    if not getattr(cell, "is_spanned", False) and (c_idx == 0 or (cell.text or "").strip()):
                        _set_shape_text(cell, it.get("heading") or f"0{t_idx+1}", fixed_pt=11.5, bold=True, align=PP_ALIGN.CENTER)
                        hdr_done = True
                        break
                if not hdr_done and len(t.columns) > 0:
                    _set_shape_text(t.cell(0, 0), it.get("heading") or f"0{t_idx+1}", fixed_pt=11.5, bold=True, align=PP_ALIGN.CENTER)
                det = it.get("detail") or subtitle
                parts = [p.strip() for p in re.split(r"[,;។•]", det) if p.strip()]
                while len(parts) < 5:
                    parts.append(_clamp_str(it.get("heading") or title, 22))
                last_r = len(t.rows) - 1
                for r_idx in range(1, last_r):
                    val = parts[(r_idx - 1) % len(parts)]
                    # Pick widest non-spanned cell in this row (or first non-spanned with text)
                    row_cands = [
                        (c_idx, t.cell(r_idx, c_idx))
                        for c_idx in range(len(t.columns))
                        if not getattr(t.cell(r_idx, c_idx), "is_spanned", False)
                    ]
                    filled_this_row = False
                    for _ci, cell in row_cands:
                        if (cell.text or "").strip():
                            _set_shape_text(cell, val, fixed_pt=9.8, align=PP_ALIGN.CENTER)
                            filled_this_row = True
                            break
                    if not filled_this_row and row_cands:
                        # On sparse empty tables (t3), populate center/first column cleanly
                        mid_cell = row_cands[min(1, len(row_cands) - 1)][1]
                        _set_shape_text(mid_cell, val, fixed_pt=9.8, align=PP_ALIGN.CENTER)
                if last_r >= 2 and not getattr(t.cell(last_r, 0), "is_spanned", False):
                    _set_shape_text(t.cell(last_r, 0), it.get("label") or f"0{t_idx+1}", fixed_pt=11.5, bold=True, align=PP_ALIGN.CENTER)

            # Update pricing tier labels/prices if present (t3 Slide 21: BASIC/REGULER/PRO/ULTIMATE + $37..)
            tier_boxes = sorted(
                [
                    s for _p, s in iter_all_shapes(slide)
                    if s.has_text_frame and _el(s) not in consumed_ids
                    and re.sub(r"\s+", " ", (s.text or "")).strip().lower() in {"basic", "reguler", "pro", "ultimate"}
                ],
                key=lambda s: s.left,
            )
            for idx, tb in enumerate(tier_boxes):
                it = items[idx] if idx < len(items) else {"heading": f"0{idx+1}"}
                _set_shape_text(tb, _clamp_str(it.get("heading") or f"0{idx+1}", 18), fixed_pt=11.5, bold=True, align=PP_ALIGN.CENTER)
                consumed_ids.add(_el(tb))
            price_boxes = sorted(
                [
                    s for _p, s in iter_all_shapes(slide)
                    if s.has_text_frame and _el(s) not in consumed_ids
                    and _PRICE_PLACEHOLDER_RE.fullmatch((s.text or "").strip())
                ],
                key=lambda s: s.left,
            )
            for idx, pb in enumerate(price_boxes):
                it = items[idx] if idx < len(items) else {}
                _set_shape_text(pb, _clamp_str(it.get("label") or f"0{idx+1}", 10), fixed_pt=12.0, bold=True, align=PP_ALIGN.CENTER)
                consumed_ids.add(_el(pb))

    # 8. KPI Percentages (across shapes & groups: t1 Slides 9/17/19, t2 24, t3 5/9, t4 22, t5 15) -> single-line centered
    pct_boxes = sorted(
        [sh for _p, sh in iter_all_shapes(slide) if sh.has_text_frame and _el(sh) not in consumed_ids and "%" in (sh.text or "")],
        key=lambda s: (s.top // 457200, s.left),
    )
    for idx, pbox in enumerate(pct_boxes):
        val = (stats[idx].get("value") if idx < len(stats) else "") or (items[idx].get("label") if idx < len(items) else "") or f"{min(95, 45 + idx * 15)}%"
        sz_pct = 12.5 if len(val) > 5 else 14.0
        _set_shape_text(pbox, val, fixed_pt=sz_pct, bold=True, align=PP_ALIGN.CENTER, v_anchor=MSO_ANCHOR.MIDDLE)
        consumed_ids.add(_el(pbox))

    # 9. t1 Slide 9 Special Groups (`Group 53`: 4 left bar labels; `Group 58`: 4-point right summary)
    if is_t1 and tpl_num == 9:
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
                    consumed_ids.add(_el(ch_box))
            elif "this text can be replaced" in joined_low or "your text" in joined_low:
                sub_txts.sort(key=lambda c: c.top)
                if sub_txts:
                    sum_head = "សង្ខេបទិន្នន័យសំខាន់ៗ" if lang == "kh" else "Key Data Highlights"
                    _set_shape_text(sub_txts[0], sum_head, fixed_pt=13.0, bold=True)
                    consumed_ids.add(_el(sub_txts[0]))
                if len(sub_txts) >= 2:
                    bullets = [
                        f"• {st.get('label', '')} ({st.get('value', '')}): {st.get('detail') or subtitle}"
                        for st in s_list[:4]
                    ]
                    _set_shape_text(sub_txts[1], "\n".join(bullets), fixed_pt=10.5)
                    consumed_ids.add(_el(sub_txts[1]))

    # 10. t1 Slide 6 (`photo_cards`) -> fill ALL 4 `Name Here`, ALL 4 descriptions, ALL 4 `Content` pill buttons
    if is_t1 and tpl_num == 6:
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
                consumed_ids.add(_el(name_boxes[idx]))
            if idx < len(desc_boxes):
                _set_shape_text(desc_boxes[idx], _clamp_str(card_detail, 95), fixed_pt=10.5)
                consumed_ids.add(_el(desc_boxes[idx]))
            if idx < len(pill_boxes):
                _set_shape_text(pill_boxes[idx], _clamp_str(card_tag, 16), fixed_pt=10.5, bold=True, align=PP_ALIGN.CENTER, color_rgb=(255, 255, 255), v_anchor=MSO_ANCHOR.MIDDLE)
                consumed_ids.add(_el(pill_boxes[idx]))
        _scrub_watermarks_and_unused_dummy(slide)
        return

    # 11. Fill Grouped `(Heading, Body)` Cards across all 5 templates
    groups = _collect_content_groups(slide)
    group_items: List[Dict[str, str]] = list(items)
    if ((is_t1 and tpl_num in (17, 26)) or str(spec.get("template_role") or "") == "stats_chart") and stats:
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
        if (head_sh and _el(head_sh) in consumed_ids) or (body_sh and _el(body_sh) in consumed_ids):
            continue
        if g_idx < len(group_items):
            src = group_items[g_idx]
            groups_filled_count += 1
        elif len(group_items) > 0 and ((is_t1 and tpl_num in (5, 29)) or g_idx >= len(group_items)):
            # Remove unused excess groups + matching icons rather than leaving blank empty icons!
            src = None
        else:
            src = {"heading": f"0{g_idx+1}", "detail": subtitle}

        if src is not None:
            if head_sh is not None:
                _set_shape_text(head_sh, src.get("heading") or "", max_chars_before_shrink=34, bold=True)
                consumed_ids.add(_el(head_sh))
            if body_sh is not None:
                _set_shape_text(body_sh, src.get("detail") or "", max_chars_before_shrink=95)
                consumed_ids.add(_el(body_sh))

    # Prune excess unconsumed groups + matching nearby icon circles when items < group slots across templates
    if len(group_items) > 0 and len(groups) > len(group_items):
        all_groups = sorted(
            [s for s in slide.shapes if s.shape_type.name == "GROUP" and any("your text" in (c.text or "").lower() or not any(_el(c) in consumed_ids for c in _iter_group_text_shapes(s)) for c in _iter_group_text_shapes(s))],
            key=lambda s: (s.top // 457200, s.left),
        )
        # Filter to ONLY groups not consumed
        unused_groups = [
            g for g in all_groups
            if not any(_el(c) in consumed_ids for c in _iter_group_text_shapes(g))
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

    # 12. Remaining slide-specific shapes (Timeline labels, Table summary, unconsumed headings & bodies across t1-t5)
    if is_t1 and tpl_num == 7:
        yr_boxes = sorted(
            [s for s in slide.shapes if s.has_text_frame and re.fullmatch(r"\d{4}", (s.text or "").strip())],
            key=lambda s: s.left,
        )
        for idx, yb in enumerate(yr_boxes):
            lbl = (items[idx].get("label") if idx < len(items) else "") or f"{idx+1}"
            _set_shape_text(yb, lbl, fixed_pt=14.0, bold=True)
            consumed_ids.add(_el(yb))
    elif is_t1 and tpl_num == 11:
        top_lbls = sorted(
            [s for s in slide.shapes if s.has_text_frame and _el(s) not in consumed_ids and "your text" in (s.text or "").lower()],
            key=lambda s: s.left,
        )
        for idx, lb in enumerate(top_lbls):
            _set_shape_text(lb, (items[idx].get("label") if idx < len(items) else "") or f"0{idx+1}", fixed_pt=11.5, bold=True)
            consumed_ids.add(_el(lb))
    else:
        unconsumed_card_heads = sorted(
            [
                s for _p, s in iter_all_shapes(slide)
                if s.has_text_frame
                and _el(s) not in consumed_ids
                and any(
                    k in re.sub(r"\s+", " ", (s.text or "")).strip().lower()
                    for k in (
                        "simple portfolio", "portfolio | presentation", "portfolio presentation",
                        "name here", "member name", "john doe", "power presentation",
                        "your text here", "content here", "contents", "add title here",
                        "awesome presentation", "no.1 presentation", "we create",
                    )
                )
            ],
            key=lambda s: (s.top // 457200, s.left),
        )
        for idx, c_sh in enumerate(unconsumed_card_heads):
            it = items[idx] if idx < len(items) else {"heading": subtitle}
            _set_shape_text(c_sh, it.get("heading") or "", max_chars_before_shrink=34, bold=True)
            consumed_ids.add(_el(c_sh))

        body_cands = sorted(
            [
                s for _p, s in iter_all_shapes(slide)
                if s.has_text_frame
                and _el(s) not in consumed_ids
                and any(
                    k in re.sub(r"\s+", " ", (s.text or "")).strip().lower()
                    for k in ("modern", "impress", "beautifully", "replaced", "example text", "lorem ipsum", "easy to change", "get a powerpoint")
                )
            ],
            key=lambda s: (s.top // 457200, s.left),
        )
        if is_t1 and tpl_num == 20 and body_cands:
            # Right-hand block under 3 icons on Slide 20: synthesize 3 clean summary points!
            pts = [
                f"• {it.get('heading', '')}: {it.get('detail', '')}" if it.get("detail") else f"• {it.get('heading', '')}"
                for it in (items[:3] if items else [{"heading": title, "detail": subtitle}])
            ]
            _set_shape_text(body_cands[0], "\n".join(pts), fixed_pt=11.0)
            consumed_ids.add(_el(body_cands[0]))
        else:
            for idx, b_sh in enumerate(body_cands):
                if idx < len(items):
                    txt = items[idx].get("detail") or items[idx].get("heading") or ""
                elif idx == 0:
                    txt = "\n".join(f"• {it.get('heading', '')}: {it.get('detail', '')}" for it in items[:3]) if items else subtitle
                else:
                    txt = ""
                _set_shape_text(b_sh, txt, max_chars_before_shrink=140)
                consumed_ids.add(_el(b_sh))

    _scrub_watermarks_and_unused_dummy(slide)


def generate_pptx_from_template(
    deck_spec: Dict[str, Any],
    photo_map: Dict[Tuple[int, int], bytes],
    output_path: Optional[str] = None,
    template_id: Optional[str] = None,
) -> bytes:
    """
    Loads the chosen template `.pptx` (`t1`–`t5+` in `assets/templates/`), keeps/reorders the
    exact `N` chosen template slides, cleanly drops unused slides via `prs.part.drop_rel(rId)`,
    populates text + real internet photos + runs `sweep_remaining_placeholders` (0% leftovers),
    and returns `.pptx` bytes.
    """
    from pptx import Presentation

    tpl_id = normalize_template_id(template_id or str(deck_spec.get("template_id") or "t1")) or "t1"
    entry = get_template_entry(tpl_id)
    tpl_path = resolve_pptx_template_path(tpl_id)
    prs = Presentation(tpl_path)
    slides_spec = deck_spec.get("slides") or []
    lang = str(deck_spec.get("lang") or "kh")
    tpl_indices = select_template_indices(slides_spec, template_id=tpl_id)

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
                template_id=tpl_id,
                entry=entry,
                prs=prs,
            )

    # Drop all unselected slides via `drop_rel(rId)` + rebuild `_sldIdLst` in exact order
    selected_set = set(tpl_indices)
    for num, sld_el in orig_sld_ids.items():
        if num not in selected_set:
            try:
                prs.part.drop_rel(sld_el.rId)
            except Exception as e:
                print(f"[PPT drop_rel warn] tpl={tpl_id} slide={num}: {e}")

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
    template_id: Optional[str] = None,
) -> bytes:
    """
    Converts `.pptx` via CloudConvert (if configured) OR renders a clean 16:9 Widescreen Landscape
    (`254mm x 142.875mm`) PDF using `fpdf2` + `uharfbuzz` Khmer OpenType shaping styled with
    the chosen template's exact color palette (`theme_colors`) and embedded real photos.
    """
    if pptx_bytes:
        cc_pdf = _try_cloudconvert_pptx_to_pdf(pptx_bytes)
        if cc_pdf:
            if output_path:
                with open(output_path, "wb") as f:
                    f.write(cc_pdf)
            return cc_pdf

    from fpdf import FPDF

    tpl_id = normalize_template_id(template_id or str(deck_spec.get("template_id") or "t1")) or "t1"
    entry = get_template_entry(tpl_id)
    tc = entry.get("theme_colors") or {}

    def _rgb_tuple(val: Any, default: Tuple[int, int, int]) -> Tuple[int, int, int]:
        if isinstance(val, (list, tuple)) and len(val) == 3:
            try:
                return (int(val[0]), int(val[1]), int(val[2]))
            except Exception:
                pass
        return default

    fonts = resolve_font_paths()
    slides_spec = deck_spec.get("slides") or []
    lang = str(deck_spec.get("lang") or "kh")
    total_n = len(slides_spec)

    # Exact 16:9 Widescreen Landscape matching 10.0 x 5.625 inches
    W, H = 254.0, 142.875
    CORAL = _rgb_tuple(tc.get("primary"), (235, 73, 75))
    DARK = _rgb_tuple(tc.get("dark"), (46, 46, 48))
    INK = (26, 26, 28)
    MUTED = (98, 102, 108)
    LIGHT_BG = _rgb_tuple(tc.get("bg"), (247, 246, 243))
    CARD_BORDER = _rgb_tuple(tc.get("border"), (224, 220, 214))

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

            # 6) TIMELINE / AGENDA / CARDS GRID / COLUMNS / SECTION (embeds real photo right panel if slide has photo_map entry)
            else:
                slide_img_p = _tmp_jpg_path(photo_map.get((pos, 0)))
                area_w = W - 28.0
                if slide_img_p:
                    img_panel_w = 78.0
                    pdf.image(slide_img_p, x=W - 14.0 - img_panel_w, y=body_top + 2.0, w=img_panel_w, h=min(body_h - 6.0, 82.0))
                    area_w = W - 28.0 - img_panel_w - 6.0
                show_items = items[:6] or [{"label": "01", "heading": subtitle or title, "detail": ""}]
                cols = 2 if (len(show_items) >= 3 and not slide_img_p) else 1
                col_gap = 7.0
                card_w = (area_w - (col_gap if cols == 2 else 0.0)) / cols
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
    templates = get_ordered_templates()
    tpl_lines = "\n".join(
        f"• <code>{t['id']}</code> — {_html.escape(str(t.get('short_label') or t.get('display_name') or t['id']))}"
        for t in templates[:8]
    )
    msg = (
        f"<b>{PPT_FORCE_REPLY_MARKER}</b>\n\n"
        "សូម Reply សារនេះដោយ <b>វាយប្រធានបទ</b> ឬ <b>ផ្ញើរូបភាពមេរៀន/ឯកសារ</b> ដើម្បីទទួលបានស្លាយ <code>.pptx</code> &amp; <code>.pdf</code> ភ្ជាប់រូបភាពពិតៗ៖\n\n"
        "🎨 <b>ជម្រើសគម្រូស្លាយ (ឬទុកទំនេរដើម្បីជ្រើសតាមប៊ូតុង)៖</b>\n"
        f"{tpl_lines}\n\n"
        "📌 <b>ឧទាហរណ៍ការប្រើប្រាស់៖</b>\n"
        "• <code>/ppt 10 ប្រព័ន្ធព្រះអាទិត្យ</code> <i>(បង្ហាញប៊ូតុងជ្រើសគម្រូ)</i>\n"
        "• <code>/ppt t2 10 ប្រព័ន្ធព្រះអាទិត្យ</code> <i>(ប្រើគម្រូទី ២ ផ្ទាល់)</i>\n"
        "• <code>/ppt t4 8 Artificial Intelligence in Education</code> <i>(អង់គ្លេស)</i>\n"
        "• <code>/ppt_templates</code> <i>(មើលបញ្ជីគម្រូលម្អិត)</i> • ផ្ញើរូបភាព + Caption <code>/ppt 8</code>"
    )
    bot.send_message(
        chat_id,
        msg,
        reply_to_message_id=message_id,
        reply_markup={
            "force_reply": True,
            "selective": True,
            "input_field_placeholder": "ឧ. t2 10 ប្រព័ន្ធព្រះអាទិត្យ ឬ 8 AI in Education...",
        },
        parse_mode="HTML",
    )


def send_ppt_templates_list(bot: Any, chat_id: int, message_id: Optional[int]) -> None:
    """Sends the catalog list of available PowerPoint `.pptx` templates (`/ppt_templates`)."""
    templates = get_ordered_templates()
    lines = ["🎨 <b>បញ្ជីគម្រូស្លាយ PowerPoint ដែលអាចជ្រើសរើសបាន</b>\n"]
    for idx, t in enumerate(templates, 1):
        tid = str(t.get("id") or f"t{idx}")
        label = _html.escape(str(t.get("short_label") or t.get("display_name") or tid))
        dname = _html.escape(str(t.get("display_name") or ""))
        u_max = int(t.get("usable_max_slide") or t.get("total_slides") or 30)
        lines.append(f"{idx}. <code>{tid}</code> (ឬ <code>#{idx}</code>) — <b>{label}</b>\n   <i>{dname} • {u_max} ទំព័រគម្រូ</i>")
    lines.append(
        "\n💡 <b>របៀបប្រើ៖</b>\n"
        "• ជ្រើសគម្រូផ្ទាល់៖ <code>/ppt t2 10 ប្រព័ន្ធព្រះអាទិត្យ</code>\n"
        "• ជ្រើសតាមប៊ូតុង៖ <code>/ppt 10 ប្រព័ន្ធព្រះអាទិត្យ</code> រួចចុចប៊ូតុងគម្រូ"
    )
    bot.send_message(
        chat_id,
        "\n".join(lines),
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def _send_ppt_template_picker(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    slide_count: int,
    lang: str,
    topic_text: str,
    has_image: bool = False,
) -> None:
    """Sends a stateless Telegram Inline Keyboard replied to user's message so clicking a template works even across cold starts."""
    templates = get_ordered_templates()
    buttons: List[List[Dict[str, str]]] = []
    row: List[Dict[str, str]] = []
    for t in templates:
        tid = str(t.get("id") or "t1")
        lbl = str(t.get("short_label") or t.get("display_name") or tid)[:30]
        row.append({"text": lbl, "callback_data": f"ppt_tpl:{tid}:{slide_count}:{lang}"})
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([{"text": "❌ បោះបង់", "callback_data": "ppt_tpl:cancel"}])

    lang_lbl = "ភាសាខ្មែរ" if lang == "kh" else "English"
    if topic_text:
        topic_preview = _html.escape(topic_text[:90])
        topic_line = f"📌 <b>ប្រធានបទ៖</b> <i>{topic_preview}</i>"
    elif has_image:
        topic_line = "🖼 <b>ប្រភព៖</b> <i>រូបភាពមេរៀនដែលបានផ្ញើ</i>"
    else:
        topic_line = "📌 <b>ប្រធានបទ៖</b> <i>បទបង្ហាញថ្មី</i>"

    msg = (
        "🎨 <b>សូមជ្រើសរើសគម្រូ PowerPoint សម្រាប់ស្លាយរបស់អ្នក</b>\n\n"
        f"{topic_line}\n"
        f"📊 <b>ចំនួន៖</b> {slide_count} ស្លាយ ({lang_lbl})\n\n"
        "👇 ចុចប៊ូតុងគម្រូណាមួយខាងក្រោមដើម្បីចាប់ផ្ដើមផលិត <code>.pptx</code> &amp; <code>.pdf</code> ភ្លាមៗ៖"
    )
    bot.send_message(
        chat_id,
        msg,
        reply_to_message_id=message_id,
        reply_markup={"inline_keyboard": buttons},
        parse_mode="HTML",
    )


def _send_deck_files(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    deck_spec: Dict[str, Any],
    photo_map: Dict[Tuple[int, int], bytes],
    model_used: str = "",
    template_id: Optional[str] = None,
) -> Tuple[bool, str]:
    tpl_id = normalize_template_id(template_id or str(deck_spec.get("template_id") or "t1")) or "t1"
    deck_spec["template_id"] = tpl_id
    tpl_entry = get_template_entry(tpl_id)
    tpl_name = _html.escape(str(tpl_entry.get("short_label") or tpl_entry.get("display_name") or tpl_id))
    topic = deck_spec.get("deck_title") or "Presentation"
    slide_count = int(deck_spec.get("slide_count") or len(deck_spec.get("slides") or []))
    lang = str(deck_spec.get("lang") or "kh")
    pptx_name = build_ppt_filename(topic, slide_count, lang, ext="pptx")
    pdf_name = build_ppt_filename(topic, slide_count, lang, ext="pdf")
    ts = int(time.time() * 1000)
    tmp_pptx = os.path.join(tempfile.gettempdir(), f"ppt_deck_{chat_id}_{ts}.pptx")
    tmp_pdf = os.path.join(tempfile.gettempdir(), f"ppt_deck_{chat_id}_{ts}.pdf")

    try:
        pptx_bytes = generate_pptx_from_template(deck_spec, photo_map, output_path=tmp_pptx, template_id=tpl_id)
        if not pptx_bytes or not pptx_bytes.startswith(b"PK"):
            return False, "PPTX build failed"

        title_esc = _html.escape(topic[:90])
        photo_cnt = len(photo_map)
        photo_slides_cnt = len({p for p, _s in photo_map.keys()})
        cap_pptx = (
            f"📊 <b>ស្លាយ PowerPoint ({slide_count} ស្លាយ)</b>\n"
            f"🎨 <b>គម្រូ៖</b> {tpl_name} (<code>{tpl_id}</code>)\n"
            f"📌 <i>{title_esc}</i> • 🖼 រូបភាពពិត {photo_cnt} សន្លឹក ({photo_slides_cnt} ស្លាយ .pptx កែសម្រួលបាន)"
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

        pdf_bytes = generate_deck_pdf(
            deck_spec,
            photo_map,
            output_path=tmp_pdf,
            pptx_bytes=pptx_bytes,
            template_id=tpl_id,
        )
        ok_pdf = False
        if pdf_bytes and pdf_bytes.startswith(b"%PDF-"):
            cap_pdf = (
                f"📄 <b>ស្លាយ PDF 16:9 ({slide_count} ស្លាយ)</b>\n"
                f"🎨 <b>គម្រូ៖</b> {tpl_name} • 📌 <i>{title_esc}</i>"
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


def _execute_ppt_pipeline(
    bot: Any,
    chat_id: int,
    reply_msg_id: Optional[int],
    slide_count: int,
    lang: str,
    topic_text: str,
    image_file_id: Optional[str],
    template_id: str,
    existing_status_msg_id: Optional[int] = None,
) -> bool:
    tpl_id = normalize_template_id(template_id) or "t1"
    tpl_entry = get_template_entry(tpl_id)
    tpl_short = str(tpl_entry.get("short_label") or tpl_id)
    status_msg_id: Optional[int] = existing_status_msg_id

    def _set_status(text_val: str) -> None:
        nonlocal status_msg_id
        if status_msg_id:
            _tg_edit_status_message(bot, chat_id, status_msg_id, text_val)
        else:
            status_msg_id = _tg_send_status_message(bot, chat_id, text_val, reply_to_message_id=reply_msg_id)

    with TypingIndicator(chat_id, bot=bot):
        extra_notes = ""

        # Step A: If Photo/Exam/Textbook page attached -> extract topic + facts first
        if image_file_id:
            _set_status(f"🔍 កំពុងអានខ្លឹមសារមេរៀនពីរូបភាព ដើម្បីរៀបចំ {slide_count} ស្លាយ ({tpl_short})...")
            img_bytes = _tg_get_file_bytes_fast(bot, image_file_id)
            if not img_bytes:
                _set_status("❌ មិនអាចទាញយករូបភាពពី Telegram បានទេ។ សូមព្យាយាមម្ដងទៀត។")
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
                _set_status(f"⚠️ មិនអាចអានខ្លឹមសារពីរូបភាពបានទេ ({ocr_err})។ សូមថតឱ្យច្បាស់ ឬវាយប្រធានបទ។")
                return True

        # Step B: Template-First Slot-Aware Selection -> Structured N-slide deck JSON via Gemini SSE Streaming
        tpl_indices = select_template_indices_first(slide_count, template_id=tpl_id)
        _set_status(f"✨ កំពុងរៀបចំខ្លឹមសារ {slide_count} ស្លាយ ({tpl_short} • {'ភាសាខ្មែរ' if lang == 'kh' else 'English'})...")

        deck_spec, used_model, gen_err = generate_slides_via_gemini_sse(
            topic=topic_text,
            slide_count=slide_count,
            lang=lang,
            extra_notes=extra_notes,
            template_id=tpl_id,
            tpl_indices=tpl_indices,
        )
        if not deck_spec:
            _set_status(f"⚠️ ប្រព័ន្ធបង្កើតស្លាយកំពុងមមាញឹក ({gen_err})។ សូមព្យាយាមម្ដងទៀតបន្តិចទៀត។")
            return True

        deck_spec["template_id"] = tpl_id

        # Step C: Fetch real internet photos in parallel matching selected template slots
        tpl_indices = select_template_indices(deck_spec["slides"], template_id=tpl_id)
        _set_status(f"🖼 កំពុងស្វែងរករូបភាពពិតសម្រាប់ {slide_count} ស្លាយ ({tpl_short})...")
        photo_map = _fetch_all_deck_photos_parallel(deck_spec["slides"], tpl_indices, template_id=tpl_id)

        # Step D: Build template-exact .pptx + 16:9 .pdf & send sequentially
        _set_status(f"📊 កំពុងផលិតឯកសារ .pptx និង .pdf ({tpl_short})...")
        ok, up_err = _send_deck_files(
            bot,
            chat_id=chat_id,
            message_id=reply_msg_id,
            deck_spec=deck_spec,
            photo_map=photo_map,
            model_used=used_model,
            template_id=tpl_id,
        )
        if not ok:
            _set_status(f"⚠️ ផ្ញើស្លាយមិនបានសម្រេច៖ {up_err}")
            return True

        if status_msg_id and hasattr(bot, "delete_message"):
            try:
                bot.delete_message(chat_id, status_msg_id)
            except Exception:
                pass
        return True


def handle_ppt_template_callback(
    bot: Any,
    cq_id: str,
    chat_id: int,
    message_id: Optional[int],
    data: str,
    callback_query: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    Handles stateless `ppt_tpl:<template_id|cancel>[:<slide_count>:<lang>]` inline button clicks
    by extracting the original topic/photo from `callback_query.message.reply_to_message`.
    """
    if not (data or "").startswith("ppt_tpl:"):
        return False

    def _ack(text_val: str = "") -> None:
        if hasattr(bot, "answer_callback_query"):
            try:
                bot.answer_callback_query(cq_id, text=text_val)
            except Exception:
                pass

    parts = data.split(":")
    action = (parts[1] if len(parts) > 1 else "").strip().lower()

    if action == "cancel":
        _ack("បានបោះបង់")
        if message_id:
            if hasattr(bot, "edit_message_text"):
                try:
                    bot.edit_message_text(chat_id, message_id, "❌ បានបោះបង់ការបង្កើតស្លាយ PowerPoint។", reply_markup={"inline_keyboard": []})
                    return True
                except Exception:
                    pass
            _tg_edit_status_message(bot, chat_id, message_id, "❌ បានបោះបង់ការបង្កើតស្លាយ PowerPoint។")
        return True

    tpl_id = normalize_template_id(action)
    if not tpl_id:
        _ack("គម្រូមិនត្រឹមត្រូវ")
        return True

    try:
        cb_count = max(PPT_MIN_SLIDES, min(PPT_MAX_SLIDES, int(parts[2]))) if len(parts) > 2 else PPT_DEFAULT_SLIDE_COUNT
    except ValueError:
        cb_count = PPT_DEFAULT_SLIDE_COUNT
    cb_lang = parts[3] if len(parts) > 3 and parts[3] in ("kh", "en") else "kh"

    msg_obj = (callback_query or {}).get("message") or {}
    orig_msg = msg_obj.get("reply_to_message") or {}
    orig_msg_id = orig_msg.get("message_id")
    orig_raw = (orig_msg.get("text") or orig_msg.get("caption") or "").strip()
    orig_photo = orig_msg.get("photo")
    orig_doc = orig_msg.get("document")
    orig_reply = orig_msg.get("reply_to_message")

    image_file_id = _extract_image_file_id(orig_photo, orig_doc, orig_reply)
    _parsed_tpl, parsed_count, parsed_lang, topic_text = parse_ppt_args_with_template(orig_raw)
    slide_count = parsed_count if orig_raw else cb_count
    lang = parsed_lang if orig_raw else cb_lang

    if not topic_text and not image_file_id:
        _ack("⚠️ រកមិនឃើញប្រធានបទ")
        err_msg = f"⚠️ មិនអាចទាញប្រធានបទដើមវិញបានទេ។ សូមវាយបញ្ជាផ្ទាល់ឧទាហរណ៍៖ <code>/ppt {tpl_id} {cb_count} &lt;ប្រធានបទ&gt;</code>"
        if message_id and hasattr(bot, "edit_message_text"):
            try:
                bot.edit_message_text(chat_id, message_id, err_msg, reply_markup={"inline_keyboard": []}, parse_mode="HTML")
                return True
            except Exception:
                pass
        _tg_send_status_message(bot, chat_id, err_msg, reply_to_message_id=orig_msg_id or message_id)
        return True

    if not _claim_ppt_dedup(chat_id, message_id, f"cb_{tpl_id}_{orig_msg_id or 0}"):
        _ack("កំពុងដំណើរការរួចហើយ...")
        return True

    tpl_short = str(get_template_entry(tpl_id).get("short_label") or tpl_id)
    _ack(f"បានជ្រើស {tpl_short}")

    # Convert picker message into clean progress status (clear inline keyboard)
    if message_id and hasattr(bot, "edit_message_text"):
        try:
            bot.edit_message_text(
                chat_id,
                message_id,
                f"⏳ កំពុងចាប់ផ្ដើមគម្រូ <b>{_html.escape(tpl_short)}</b> ({slide_count} ស្លាយ)...",
                reply_markup={"inline_keyboard": []},
                parse_mode="HTML",
            )
        except Exception:
            pass

    return _execute_ppt_pipeline(
        bot=bot,
        chat_id=chat_id,
        reply_msg_id=orig_msg_id or message_id,
        slide_count=slide_count,
        lang=lang,
        topic_text=topic_text,
        image_file_id=image_file_id,
        template_id=tpl_id,
        existing_status_msg_id=message_id,
    )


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
    forced_template_id: Optional[str] = None,
) -> bool:
    combined = (raw_text or "").strip()
    if extra_args and extra_args not in combined:
        combined = f"{combined} {extra_args}".strip()

    parsed_tpl, slide_count, lang, topic_text = parse_ppt_args_with_template(combined)
    effective_tpl = normalize_template_id(forced_template_id) or parsed_tpl
    image_file_id = _extract_image_file_id(photo, document, reply_to_msg)

    # Mode 3: Bare /ppt without topic or image
    if not topic_text and not image_file_id:
        _send_ppt_menu(bot, chat_id, message_id)
        return True

    if not _claim_ppt_dedup(chat_id, message_id, update_id):
        return True

    set_ppt_session_active(chat_id, False)

    # Mode 2: User provided topic or image WITHOUT selecting a template -> show stateless inline template picker
    if not effective_tpl:
        _send_ppt_template_picker(
            bot,
            chat_id=chat_id,
            message_id=message_id,
            slide_count=slide_count,
            lang=lang,
            topic_text=topic_text,
            has_image=bool(image_file_id),
        )
        return True

    # Mode 1: Direct execution with chosen template (t1–t5+)
    return _execute_ppt_pipeline(
        bot=bot,
        chat_id=chat_id,
        reply_msg_id=message_id,
        slide_count=slide_count,
        lang=lang,
        topic_text=topic_text,
        image_file_id=image_file_id,
        template_id=effective_tpl,
    )

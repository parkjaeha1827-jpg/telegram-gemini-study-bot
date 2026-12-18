"""
math_lesson_engine.py - Exact Inquiry-Based Mathematics Lesson Plan Generator
----------------------------------------------------------------------------
Generates official Cambodian Mathematics lesson plans
(កិច្ចតែងការបង្រៀនគណិតវិទ្យា តាមលំនាំគម្រូ ១០០%) for ALL grade levels (Grades 1–12)
from a textbook page photo (or text lesson topic), exporting BOTH Word (`.docx`)
and Khmer-shaped PDF (`.pdf`) with math-symbol glyph safety (`+-×÷=≈≤≥≠°²³√π%`)
and high-clarity cropped textbook diagrams directly in Telegram.

Reuses battle-tested utilities from `science_lesson_engine.py` & `gemini_key_manager.py`:
- Path-safe module imports & `/tmp/` isolated temp cleanup
- Working SSE Streaming + Wave-1 Fast Model Racing + `safetySettings: BLOCK_NONE`
- EXIF-transposed full-res photo prep + `extract_clear_illustration` (`Pillow` only)
- Continuous `TypingIndicator`, `clean_khmer_text`, `safe_khmer_filename`,
  and shared `/math_setup` / `/science_setup` / `/khmer_setup` / `/social_setup` settings.
"""

from __future__ import annotations

import base64
import io
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if _ENGINE_DIR and _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from science_lesson_engine import (
    DEFAULT_SCHOOL_NAME,
    DEFAULT_TEACHER_CREDIT,
    DOC_RENDER_TIMEOUT_SEC,
    GEMINI_VISION_READ_TIMEOUT_SEC,
    GEMINI_VISION_TOTAL_BUDGET_SEC,
    TELEGRAM_FILE_DOWNLOAD_TIMEOUT_SEC,
    TypingIndicator,
    _HTTP_SESSION,
    _docx_add_kv_rows,
    _docx_add_p,
    _docx_add_page_number_field,
    _docx_clear_first_p,
    _docx_remove_table_borders,
    _docx_set_cell_margins,
    _docx_set_cell_shading,
    _docx_set_cell_top_border,
    _docx_set_row_cant_split,
    _docx_set_row_header,
    _docx_set_table_borders,
    _extract_image_file_id,
    _fit_image_box,
    _format_bullet_line,
    _load_json_file,
    _normalize_illustration_bbox,
    _parse_grade_number,
    _render_docx_and_pdf_parallel,
    _resolve_lesson_illustration,
    _save_json_file,
    _temp_state_dir,
    _tg_edit_status_message,
    _tg_get_file_bytes_fast,
    _tg_send_document_fast,
    _tg_send_status_message,
    _to_khmer_digits,
    build_ascii_lesson_filename,
    call_gemini_vision_json_with_budget,
    clean_khmer_text,
    get_user_science_prefs,
    prepare_transposed_lesson_image,
    resolve_font_paths,
    safe_khmer_filename,
    set_user_science_prefs,
)


# ---------------------------------------------------------------------------
# Constants, Math PDF Glyph Safety, Dedup & Session State
# ---------------------------------------------------------------------------

MATH_FORCE_REPLY_MARKER = "📐 កិច្ចតែងការបង្រៀនគណិតវិទ្យា (លំនាំគម្រូ ១០០%)"
MATH_CALLBACK_PREFIX = "math:"
MATH_SESSION_TTL_SECONDS = 5 * 60
MATH_DEDUP_TTL_SECONDS = 5 * 60

BOT_CAPABILITIES = [
    {
        "category": "lesson",
        "command": "/math",
        "aliases": ["/mt", "/konit"],
        "setup_cmd": "/math_setup",
        "short_desc": "បង្កើតកិច្ចតែងការបង្រៀនគណិតវិទ្យា (.docx + .pdf ផ្ទៀងផ្ទាត់លេខ ១០០%)",
        "usage": "ផ្ញើរូបភាពមេរៀនគណិតវិទ្យា ១–២ សន្លឹក + Caption /math ថ្នាក់ទី... (គណនាត្រឹមត្រូវ + កាត់ដ្យាក្រាមដាក់ក្នុងជំហានទី៣)",
        "example": "/math ថ្នាក់ទី៦ ឬវាយ /math ដើម្បីបើកម៉ឺនុយ និងទាញយកគម្រូទទេ",
        "menu_visible": True,
        "priority": 26,
    },
    {
        "category": "lesson",
        "command": "/math_setup",
        "aliases": [],
        "short_desc": "កំណត់ឈ្មោះសាលា គ្រូ និងរយៈពេលបង្រៀនគណិតវិទ្យា",
        "usage": "/math_setup សាលា=... | គ្រូ=... | ម៉ោង=...",
        "example": "/math_setup សាលា=សាលាបឋមសិក្សាអនុវត្ត | គ្រូ=សុខ ដារ៉ា",
        "menu_visible": True,
        "priority": 27,
    },
]

DEFAULT_MATH_DATE_TEMPLATE = (
    "ថ្ងៃ .......... ខែ .......... ឆ្នាំ .......... ព.ស .......... "
    "ត្រូវនឹងថ្ងៃទី ..... ខែ .......... ឆ្នាំ .........."
)

_MATH_CMD_RE = re.compile(r"^/(?:math|mt|konit)(?:@[A-Za-z0-9_]+)?(?:\s+([\s\S]*))?$", re.IGNORECASE)
_MATH_SETUP_RE = re.compile(r"^/math_setup(?:@[A-Za-z0-9_]+)?(?:\s+([\s\S]*))?$", re.IGNORECASE)

_MATH_DEDUP_LOCK = threading.Lock()
_MATH_DEDUP_MEM: Dict[str, float] = {}

_SAFETY_BLOCK_NONE: List[Dict[str, str]] = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
]

# Exotic Unicode math characters replaced safely if absent in Khmer fonts
_PDF_MATH_CHAR_REPLACEMENTS = str.maketrans({
    "\u2212": "-",    # MINUS SIGN -> ASCII hyphen-minus
    "\u2044": "/",    # FRACTION SLASH -> solidus
    "\u2215": "/",    # DIVISION SLASH -> solidus
    "\u22C5": "×",    # DOT OPERATOR -> multiplication sign
    "\u2219": "×",    # BULLET OPERATOR -> multiplication sign
    "\u2010": "-",    # HYPHEN -> ASCII hyphen
    "\u2011": "-",    # NON-BREAKING HYPHEN -> ASCII hyphen
    "\u00B9": "¹",
})


def sanitize_pdf_math_text(text: str) -> str:
    """Normalizes rare Unicode math operators so every glyph renders crisply without missing boxes."""
    cleaned = clean_khmer_text(text)
    if not cleaned:
        return ""
    out = cleaned.translate(_PDF_MATH_CHAR_REPLACEMENTS)
    out = out.replace("¹", "1")
    return out


def _sessions_file_path() -> str:
    return os.path.join(_temp_state_dir(), "math_lesson_sessions.json")


def _dedup_file_path() -> str:
    return os.path.join(_temp_state_dir(), "math_lesson_dedup.json")


def _claim_math_message_once(chat_id: int, message_id: Optional[int], update_id: Optional[int] = None) -> bool:
    """Deduplicates Telegram retries for `(chat_id, message_id)` / `update_id`."""
    keys_to_check: List[str] = []
    if message_id:
        keys_to_check.append(f"msg:{chat_id}:{message_id}")
    if update_id:
        keys_to_check.append(f"upd:{update_id}")
    if not keys_to_check:
        return True

    now = time.time()
    with _MATH_DEDUP_LOCK:
        for dk in [k for k, exp in list(_MATH_DEDUP_MEM.items()) if exp <= now]:
            _MATH_DEDUP_MEM.pop(dk, None)
        disk = _load_json_file(_dedup_file_path())
        disk_clean = {k: float(v) for k, v in disk.items() if isinstance(v, (int, float)) and float(v) > now}
        for k in keys_to_check:
            if k in _MATH_DEDUP_MEM or k in disk_clean:
                return False
        exp_ts = now + MATH_DEDUP_TTL_SECONDS
        for k in keys_to_check:
            _MATH_DEDUP_MEM[k] = exp_ts
            disk_clean[k] = exp_ts
        _save_json_file(_dedup_file_path(), disk_clean)
        return True


def is_math_command(text: str) -> bool:
    return bool(text and _MATH_CMD_RE.match(text.strip()))


def extract_math_command_args(text: str) -> str:
    m = _MATH_CMD_RE.match((text or "").strip())
    return (m.group(1) or "").strip() if m else ""


def is_math_setup_command(text: str) -> bool:
    return bool(text and _MATH_SETUP_RE.match(text.strip()))


def is_math_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(reply_to_msg, dict):
        return False
    txt = str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "")
    return MATH_FORCE_REPLY_MARKER in txt


def set_math_session_active(chat_id: int, active: bool = True) -> None:
    data = _load_json_file(_sessions_file_path())
    now = time.time()
    cleaned = {k: v for k, v in data.items() if isinstance(v, (int, float)) and float(v) > now}
    if active:
        cleaned[str(chat_id)] = now + MATH_SESSION_TTL_SECONDS
        for mod_name, fn_name in (
            ("science_lesson_engine", "set_science_session_active"),
            ("khmer_reading_engine", "set_khmer_session_active"),
            ("social_studies_engine", "set_social_session_active"),
        ):
            try:
                mod = __import__(mod_name)
                getattr(mod, fn_name)(chat_id, False)
            except Exception:
                pass
    else:
        cleaned.pop(str(chat_id), None)
    _save_json_file(_sessions_file_path(), cleaned)


def is_math_session_active(chat_id: int) -> bool:
    data = _load_json_file(_sessions_file_path())
    until = data.get(str(chat_id), 0)
    return isinstance(until, (int, float)) and float(until) > time.time()


def build_math_filename(
    lesson_data: Dict[str, Any],
    ext: str = "docx",
    is_blank: bool = False,
) -> str:
    """
    Preserves ALL Khmer vowels & Coeng subscripts cleanly:
    e.g. `កិច្ចតែងការបង្រៀន_គណិតវិទ្យា_ថ្នាក់ទី៦.docx` & `.pdf`.
    """
    clean_ext = ext.lstrip(".").lower()
    if is_blank:
        stem = safe_khmer_filename("គម្រូទទេ_កិច្ចតែងការបង្រៀន_គណិតវិទ្យា")
    else:
        raw_grade = str(lesson_data.get("grade_label") or "ថ្នាក់ទី៦").strip()
        compact_grade = re.sub(r"ថ្នាក់ទី\s+", "ថ្នាក់ទី", raw_grade)
        grade_part = safe_khmer_filename(compact_grade)
        stem = safe_khmer_filename(f"កិច្ចតែងការបង្រៀន_គណិតវិទ្យា_{grade_part}")
    return f"{stem}.{clean_ext}"


# ---------------------------------------------------------------------------
# Sample Data, Blank Template & Normalizer (Calculation-Verified Schema)
# ---------------------------------------------------------------------------

def _format_list_or_str(val: Any, default_str: str) -> str:
    if isinstance(val, list):
        parts = [clean_khmer_text(x, "") for x in val]
        joined = "\n".join(p for p in parts if p)
        return joined or default_str
    return clean_khmer_text(val, default_str)


def _normalize_qa_pairs(raw_list: Any, default_pairs: List[Dict[str, str]]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if isinstance(raw_list, list):
        for item in raw_list[:5]:
            if not isinstance(item, dict):
                continue
            qt = clean_khmer_text(item.get("q"), "")
            at = clean_khmer_text(item.get("a"), "")
            if qt or at:
                out.append({"q": qt or "តើប្រើប្រមាណវិធីអ្វី?", "a": at or "តាមខ្លឹមសារមេរៀន"})
    return out or list(default_pairs)


def get_grade6_math_sample_data(user_prefs: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """
    Verified Grade 6 Mathematics reference sample:
    មេរៀនទី៣៖ វិធីបូក និងវិធីដកចំនួនទសភាគ — ការប៉ាន់ស្មានផលបូកចំនួនទសភាគ
    """
    prefs = user_prefs or {}
    return {
        "grade_label": "ថ្នាក់ទី ៦",
        "school_name": prefs.get("school_name") or DEFAULT_SCHOOL_NAME,
        "teacher_credit": prefs.get("teacher_credit") or DEFAULT_TEACHER_CREDIT,
        "date_khmer": DEFAULT_MATH_DATE_TEMPLATE,
        "subject_name": "គណិតវិទ្យា (ថ្នាក់ទី ៦)",
        "lesson_num": "មេរៀនទី៣",
        "lesson_title": "វិធីបូក និងវិធីដកចំនួនទសភាគ",
        "sub_content": "ការប៉ាន់ស្មានផលបូកចំនួនទសភាគ",
        "duration": prefs.get("default_duration") or "៤០ នាទី",
        "pub_year": "២០២០",
        "page_num": "១៧",
        "reference": "សៀវភៅសិស្សគណិតវិទ្យាថ្នាក់ទី ៦ បោះពុម្ពឆ្នាំ២០២០ ទំព័រទី១៧",
        "objectives": {
            "knowledge": "សិស្សប្រាប់បានពីរបៀបប៉ាន់ស្មានផលបូកចំនួនទសភាគដោយបង្គត់ទៅចំនួនគត់ជិតបំផុត តាមរយៈសំណួរបំផុសរបស់គ្រូ\u00A0។",
            "skills": "សិស្សគណនាប៉ាន់ស្មានផលបូកចំនួនទសភាគបានត្រឹមត្រូវ ១០០% តាមរយៈការពិភាក្សាក្រុម\u00A0។",
            "attitude": "បណ្តុះស្មារតីសិស្សឱ្យមានភាពម៉ត់ចត់ និងប្រុងប្រយ័ត្នក្នុងការគណនា និងការប៉ាន់ស្មានប្រចាំថ្ងៃ\u00A0។",
        },
        "materials": {
            "teacher": "សៀវភៅសិស្ស ក្តារខៀន ហ្វឺត ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ ផ្ទាំងបញ្ញត្តិ\u00A0។",
            "student": "សៀវភៅសិស្ស សៀវភៅសរសេរ ក្ដារឆ្នួន ដីស ប៊ិក ខ្មៅដៃ បន្ទាត់\u00A0។",
        },
        "step2_review": {
            "homework_ex": (
                "ក. 3.4 + 2.5 = 5.9\n"
                "ខ. 12.6 + 4.3 = 16.9\n"
                "គ. 8.75 - 3.25 = 5.50\n"
                "ឃ. 15.8 - 6.4 = 9.4"
            ),
            "prev_lesson_ref": "មេរៀនទី២៖ ចំនួនទសភាគ",
            "prev_subtopic": "ការបង្គត់ចំនួនទសភាគត្រឹមចំនួនគត់",
            "prev_rule_q": "តើការបង្គត់ចំនួនទសភាគត្រឹមចំនួនគត់មានក្បួនដូចម្តេចខ្លះ?",
            "prev_rule_steps": (
                "១. មើលលេខខ្ទង់ភាគដប់\n"
                "២. បើលេខភាគដប់ < 5 (< 5) រក្សាផ្នែកគត់ដដែល\n"
                "៣. បើលេខភាគដប់ ≥ 5 ថែម 1 ទៅផ្នែកគត់"
            ),
            "slate_exercises": "ក. បង្គត់ 4.8 ≈ 5\nខ. បង្គត់ 7.3 ≈ 7",
            "bridge_expr": "4.8 + 7.3 ≈ 5 + 7 = 12  |  12.4 × 2 = 24.8  |  24.8 ÷ 2 = 12.4",
            "bridge_q": "តើយើងអាចប៉ាន់ស្មានផលបូកចំនួនទសភាគយ៉ាងរហ័សដោយរបៀបណា?",
            "bridge_concept": "បង្គត់ចំនួនទសភាគនីមួយៗត្រឹមចំនួនគត់ រួចបូកចូលគ្នា\u00A0។",
        },
        "step3_lesson": {
            "key_question": "តើដើម្បីប៉ាន់ស្មានផលបូកចំនួនទសភាគ យើងត្រូវធ្វើដូចម្តេច?",
            "prediction_answer": "សិស្សទស្សន៍ទាយ៖ បង្គត់តួបូកនីមួយៗជាមុន រួចយកចំនួនគត់មកបូកបញ្ចូលគ្នា\u00A0។",
            "word_problem": (
                "សុខាទិញសៀវភៅថ្លៃ 4.85 ដុល្លារ និងកាតាបថ្លៃ 12.20 ដុល្លារ។ "
                "ចូរប៉ាន់ស្មានប្រាក់សរុបដែលសុខាត្រូវចំណាយ (ជាដុល្លារ)?"
            ),
            "breakdown_qa": [
                {"q": "តើចំណោទនេះគេឱ្យយើងរកអ្វី?", "a": "រកប្រាក់សរុបប៉ាន់ស្មានដែលសុខាត្រូវចំណាយ"},
                {"q": "តើសៀវភៅ និងកាតាបមានតម្លៃប៉ុន្មាន?", "a": "សៀវភៅ 4.85 ដុល្លារ (≈ 5) និងកាតាប 12.20 ដុល្លារ (≈ 12)"},
                {"q": "តើត្រូវប្រើប្រមាណវិធីអ្វីដើម្បីប៉ាន់ស្មានផលបូក?", "a": "ប្រមាណវិធីបូក៖ 5 + 12 = 17 ដុល្លារ"},
            ],
            "group_expression": "4.85 + 12.20 ≈ ?   និង   7.62 + 3.18 ≈ ?",
            "group_solution": (
                "• 4.85 ≈ 5 និង 12.20 ≈ 12 ➔ ផលបូកប៉ាន់ស្មាន ≈ 5 + 12 = 17 (ផលបូកពិត = 17.05)\n"
                "• 7.62 ≈ 8 និង 3.18 ≈ 3 ➔ ផលបូកប៉ាន់ស្មាន ≈ 8 + 3 = 11 (ផលបូកពិត = 10.80)"
            ),
            "math_rule_concept": (
                "ដើម្បីប៉ាន់ស្មានផលបូកចំនួនទសភាគ យើងត្រូវបង្គត់តួបូកនីមួយៗត្រឹមចំនួនគត់ជិតបំផុត "
                "(ឬខ្ទង់ដូចគ្នា) រួចបូកចំនួនដែលបានបង្គត់នោះចូលគ្នា (ឧ. 4.85 + 12.20 ≈ 5 + 12 = 17)\u00A0។"
            ),
        },
        "step4_reinforce": {
            "game_name": "ល្បែង «ប្រណាំងគិតលេខប៉ាន់ស្មានរហ័ស»",
            "game_desc": "គ្រូបង្ហាញប័ណ្ណលេខ 9.7 + 4.2 ≈ 10 + 4 = 14 និង 6.4 × 1 ≈ 6 — ក្រុមណាគិតលឿន និងត្រូវមុនឈ្នះ\u00A0។",
        },
        "step5_homework": {
            "homework_ref": "លំហាត់ក្នុងសៀវភៅពុម្ពទំព័រទី១៧ (ក ខ គ ឃ ង)",
            "advice_teacher": "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
            "advice_content": "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង\u00A0។",
        },
        "illustration_bbox": None,
    }


def get_blank_math_template_data(user_prefs: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Generates a clean blank Mathematics Lesson Plan template ready for teachers to fill."""
    prefs = user_prefs or {}
    return {
        "grade_label": "ថ្នាក់ទី ...",
        "school_name": prefs.get("school_name") or DEFAULT_SCHOOL_NAME,
        "teacher_credit": prefs.get("teacher_credit") or DEFAULT_TEACHER_CREDIT,
        "date_khmer": DEFAULT_MATH_DATE_TEMPLATE,
        "subject_name": "គណិតវិទ្យា (ថ្នាក់ទី ...)",
        "lesson_num": "មេរៀនទី...",
        "lesson_title": "..................................................",
        "sub_content": "..................................................",
        "duration": prefs.get("default_duration") or "៤០ នាទី",
        "pub_year": "....",
        "page_num": "...",
        "reference": "សៀវភៅសិស្សគណិតវិទ្យា ថ្នាក់ទី... បោះពុម្ពឆ្នាំ.... ទំព័រទី...",
        "objectives": {
            "knowledge": "សិស្សប្រាប់បានពី.................................................. តាមរយៈការណែនាំរបស់គ្រូ\u00A0។",
            "skills": "សិស្សគណនា.................................................. បានត្រឹមត្រូវតាមរយៈការងារក្រុម\u00A0។",
            "attitude": "បណ្តុះស្មារតីសិស្សឱ្យមានភាពម៉ត់ចត់ និងយកចិត្តទុកដាក់ក្នុងការសិក្សា\u00A0។",
        },
        "materials": {
            "teacher": "សៀវភៅសិស្ស ក្តារខៀន ហ្វឺត ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ ផ្ទាំងបញ្ញត្តិ\u00A0។",
            "student": "សៀវភៅសិស្ស សៀវភៅសរសេរ ក្ដារឆ្នួន ដីស ប៊ិក ខ្មៅដៃ បន្ទាត់\u00A0។",
        },
        "step2_review": {
            "homework_ex": "ក. ...............\nខ. ...............\nគ. ...............\nឃ. ...............",
            "prev_lesson_ref": "មេរៀនទី...៖ ....................................",
            "prev_subtopic": "..................................................",
            "prev_rule_q": "តើ..................................................?",
            "prev_rule_steps": "១. ....................\n២. ....................\n៣. ....................",
            "slate_exercises": "ក. ....................\nខ. ....................",
            "bridge_expr": "..................................................",
            "bridge_q": "តើ..................................................?",
            "bridge_concept": "..................................................",
        },
        "step3_lesson": {
            "key_question": "តើ..................................................?",
            "prediction_answer": "..................................................",
            "word_problem": "...................................................................................",
            "breakdown_qa": [
                {"q": "តើចំណោទនេះគេឱ្យយើងរកអ្វី?", "a": "...................................."},
                {"q": "តើគេប្រាប់ទិន្នន័យអ្វីខ្លះ?", "a": "...................................."},
                {"q": "តើត្រូវប្រើប្រមាណវិធី/រូបមន្តអ្វី?", "a": "...................................."},
            ],
            "group_expression": "..................................................",
            "group_solution": "...................................................................................",
            "math_rule_concept": "....................................................................................................\u00A0។",
        },
        "step4_reinforce": {
            "game_name": "ល្បែងសិក្សា",
            "game_desc": "...................................................................................",
        },
        "step5_homework": {
            "homework_ref": "លំហាត់ក្នុងសៀវភៅពុម្ពទំព័រទី... (ក ខ គ ឃ ង)",
            "advice_teacher": "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
            "advice_content": "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង\u00A0។",
        },
        "illustration_bbox": None,
    }


def normalize_math_lesson_data(
    raw: Dict[str, Any],
    user_prefs: Optional[Dict[str, str]] = None,
    hint_text: str = "",
) -> Dict[str, Any]:
    """
    Assembles Compact JSON into the 100% exact Mathematics Lesson Plan schema,
    preserving clean ASCII numerals inside equations while normalizing Khmer text cleanly.
    """
    prefs = user_prefs or {}
    base = get_blank_math_template_data(prefs)
    if not isinstance(raw, dict):
        return base

    hint = (hint_text or "").strip()
    hint_grade_match = re.search(r"ថ្នាក់ទី\s*([០-៩0-9]{1,2})", hint)
    hint_dur_match = re.search(r"([០-៩0-9]{2,3})\s*នាទី", hint)

    grade_raw = clean_khmer_text(raw.get("grade_num") or raw.get("grade_label"), "")
    if hint_grade_match:
        grade_label = f"ថ្នាក់ទី {_to_khmer_digits(hint_grade_match.group(1))}"
    elif not grade_raw:
        grade_label = "ថ្នាក់ទី ៦"
    elif not grade_raw.startswith("ថ្នាក់"):
        grade_label = f"ថ្នាក់ទី {_to_khmer_digits(grade_raw)}"
    else:
        grade_label = _to_khmer_digits(grade_raw)

    grade_num = _parse_grade_number(grade_label)
    default_school = prefs.get("school_name") or (
        "សាលាបឋមសិក្សា ......................" if grade_num <= 6 else "អនុវិទ្យាល័យ/វិទ្យាល័យ ......................"
    )
    school_name = clean_khmer_text(raw.get("school_name"), "")
    if prefs.get("school_name") and prefs["school_name"] != DEFAULT_SCHOOL_NAME:
        school_name = prefs["school_name"]
    elif not school_name:
        school_name = default_school

    teacher_credit = prefs.get("teacher_credit") or clean_khmer_text(raw.get("teacher_credit"), DEFAULT_TEACHER_CREDIT)

    duration = clean_khmer_text(raw.get("duration"), "")
    if hint_dur_match:
        duration = f"{_to_khmer_digits(hint_dur_match.group(1))} នាទី"
    elif prefs.get("default_duration"):
        duration = prefs["default_duration"]
    elif not duration:
        duration = "៤០ នាទី" if grade_num <= 6 else "៥០ នាទី"

    raw_lnum = _to_khmer_digits(clean_khmer_text(raw.get("lesson_num"), ""))
    if not raw_lnum:
        lesson_num = "មេរៀនទី១"
    elif raw_lnum.startswith("មេរៀន"):
        lesson_num = raw_lnum
    else:
        lesson_num = f"មេរៀនទី{raw_lnum}"

    lesson_title = clean_khmer_text(raw.get("lesson_title"), "មេរៀនគណិតវិទ្យា")
    sub_content = clean_khmer_text(raw.get("sub_content"), lesson_title)

    pub_year = _to_khmer_digits(clean_khmer_text(raw.get("pub_year"), "....")) or "...."
    page_num = _to_khmer_digits(clean_khmer_text(raw.get("page_num"), "...")).lstrip("ទំព័រទី").strip() or "..."
    ref_raw = clean_khmer_text(raw.get("reference"), "")
    reference = _to_khmer_digits(ref_raw) if ref_raw else f"សៀវភៅសិស្សគណិតវិទ្យា{grade_label} បោះពុម្ពឆ្នាំ{pub_year} ទំព័រទី{page_num}"

    date_khmer = clean_khmer_text(raw.get("date_khmer"), DEFAULT_MATH_DATE_TEMPLATE)

    obj_raw = raw.get("objectives") if isinstance(raw.get("objectives"), dict) else {}
    mat_raw = raw.get("materials") if isinstance(raw.get("materials"), dict) else {}
    s2_raw = raw.get("step2_review") if isinstance(raw.get("step2_review"), dict) else {}
    s3_raw = raw.get("step3_lesson") if isinstance(raw.get("step3_lesson"), dict) else {}
    s4_raw = raw.get("step4_reinforce") if isinstance(raw.get("step4_reinforce"), dict) else {}
    s5_raw = raw.get("step5_homework") if isinstance(raw.get("step5_homework"), dict) else {}

    group_sol = _format_list_or_str(
        raw.get("group_solution") or s3_raw.get("group_solution"),
        f"ដំណោះស្រាយត្រឹមត្រូវនៃ {sub_content}",
    )
    math_rule = clean_khmer_text(raw.get("math_rule_concept") or s3_raw.get("math_rule_concept"), group_sol)

    advice_teacher = _format_bullet_line(
        clean_khmer_text(
            s5_raw.get("advice_teacher"),
            "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
        )
    )

    return {
        "grade_label": grade_label,
        "school_name": school_name,
        "teacher_credit": teacher_credit,
        "date_khmer": date_khmer,
        "subject_name": f"គណិតវិទ្យា ({grade_label})",
        "lesson_num": lesson_num,
        "lesson_title": lesson_title,
        "sub_content": sub_content,
        "duration": duration,
        "pub_year": pub_year,
        "page_num": page_num,
        "reference": reference,
        "objectives": {
            "knowledge": clean_khmer_text(
                raw.get("obj_knowledge") or obj_raw.get("knowledge"),
                f"សិស្សប្រាប់បានពី {sub_content} តាមរយៈការណែនាំរបស់គ្រូ\u00A0។",
            ),
            "skills": clean_khmer_text(
                raw.get("obj_skills") or obj_raw.get("skills"),
                f"សិស្សគណនា និងដោះស្រាយលំហាត់ {sub_content} បានត្រឹមត្រូវតាមរយៈការងារក្រុម\u00A0។",
            ),
            "attitude": clean_khmer_text(
                raw.get("obj_attitude") or obj_raw.get("attitude"),
                "បណ្តុះស្មារតីសិស្សឱ្យមានភាពម៉ត់ចត់ និងប្រុងប្រយ័ត្នក្នុងការគណនា\u00A0។",
            ),
        },
        "materials": {
            "teacher": clean_khmer_text(mat_raw.get("teacher"), base["materials"]["teacher"]),
            "student": clean_khmer_text(mat_raw.get("student"), base["materials"]["student"]),
        },
        "step2_review": {
            "homework_ex": _format_list_or_str(raw.get("step2_homework_ex") or s2_raw.get("homework_ex"), base["step2_review"]["homework_ex"]),
            "prev_lesson_ref": clean_khmer_text(raw.get("prev_lesson_ref") or s2_raw.get("prev_lesson_ref"), "មេរៀនមុនពាក់ព័ន្ធ"),
            "prev_subtopic": clean_khmer_text(raw.get("prev_subtopic") or s2_raw.get("prev_subtopic"), "ខ្លឹមសារមុនពាក់ព័ន្ធ"),
            "prev_rule_q": clean_khmer_text(raw.get("prev_rule_q") or s2_raw.get("prev_rule_q"), "តើវិធានមេរៀនមុនមានអ្វីខ្លះ?"),
            "prev_rule_steps": _format_list_or_str(raw.get("prev_rule_steps") or s2_raw.get("prev_rule_steps"), "១. កំណត់ចំនួន\n២. អនុវត្តវិធានគណនា"),
            "slate_exercises": _format_list_or_str(raw.get("slate_exercises") or s2_raw.get("slate_exercises"), "ក. លំហាត់ទី១\nខ. លំហាត់ទី២"),
            "bridge_expr": clean_khmer_text(raw.get("bridge_expr") or s2_raw.get("bridge_expr"), sub_content),
            "bridge_q": clean_khmer_text(raw.get("bridge_q") or s2_raw.get("bridge_q"), f"តើយើងគណនា {sub_content} ដោយរបៀបណា?"),
            "bridge_concept": clean_khmer_text(raw.get("bridge_concept") or s2_raw.get("bridge_concept"), sub_content),
        },
        "step3_lesson": {
            "key_question": clean_khmer_text(raw.get("key_question") or s3_raw.get("key_question"), f"តើដើម្បីដោះស្រាយ {sub_content} យើងត្រូវធ្វើដូចម្តេច?"),
            "prediction_answer": clean_khmer_text(raw.get("prediction_answer") or s3_raw.get("prediction_answer"), "ចម្លើយទស្សន៍ទាយរបស់សិស្ស ..."),
            "word_problem": clean_khmer_text(raw.get("word_problem") or s3_raw.get("word_problem"), f"ឧទាហរណ៍គំរូ៖ {sub_content}"),
            "breakdown_qa": _normalize_qa_pairs(raw.get("problem_breakdown_qa") or s3_raw.get("breakdown_qa"), base["step3_lesson"]["breakdown_qa"]),
            "group_expression": clean_khmer_text(raw.get("group_expression") or s3_raw.get("group_expression"), sub_content),
            "group_solution": group_sol,
            "math_rule_concept": math_rule,
        },
        "step4_reinforce": {
            "game_name": clean_khmer_text(raw.get("reinforce_game_name") or s4_raw.get("game_name"), "ល្បែងសិក្សាគណិតវិទ្យា"),
            "game_desc": clean_khmer_text(raw.get("reinforce_game_desc") or s4_raw.get("game_desc"), f"គណនាប្រមាណវិធីរហ័សទាក់ទងនឹង {sub_content}\u00A0។"),
        },
        "step5_homework": {
            "homework_ref": clean_khmer_text(raw.get("homework_ref") or s5_raw.get("homework_ref"), f"លំហាត់ក្នុងសៀវភៅពុម្ពទំព័រទី{page_num} (ក ខ គ ឃ ង)"),
            "advice_teacher": advice_teacher,
            "advice_content": clean_khmer_text(
                s5_raw.get("advice_content"),
                "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង\u00A0។",
            ),
        },
        "illustration_bbox": _normalize_illustration_bbox(raw.get("illustration_bbox")),
    }


# ---------------------------------------------------------------------------
# Compact Gemini Vision Prompt & Analyzer (100% Verified Calculations)
# ---------------------------------------------------------------------------

MATH_VISION_PROMPT = """អ្នកគឺជាអ្នកជំនាញគរុកោសល្យគណិតវិទ្យា ក្រសួងអប់រំ យុវជន និងកីឡា កម្ពុជា។
អានរូបភាពទំព័រមេរៀនគណិតវិទ្យា រួចស្រង់ជា Compact JSON សុទ្ធ (ខ្លី លឿន ច្បាស់ ហាម Markdown ហាមលាយអក្សរថៃ)។

ច្បាប់ដាច់ខាត៖
1. **គណនាលេខឱ្យត្រឹមត្រូវ ១០០%៖** ផ្ទៀងផ្ទាត់លទ្ធផលបូក ដក គុណ (`×`) ចែក (`÷`) បង្គត់ (`≈`) ប្រភាគ និងចំណោទគ្រប់ជំហាន — **ហាមគណនាខុសលេខដាច់ខាត**។
2. អក្ខរាវិរុទ្ធតាមវចនានុក្រមសម្ដេចជួនណាត (ឧ. សម្ភារឧបទ្ទេស, រដ្ឋបាលថ្នាក់, សណ្តាប់ធ្នាប់, បង្គត់, រំឭក, បណ្តាំផ្ញើ) ប្រើលេខខ្មែរសម្រាប់លេខថ្នាក់/មេរៀន/ទំព័រ និងលេខអារ៉ាប់/សញ្ញា `+ - × ÷ = ≈ ≤ ≥ ≠ %` សម្រាប់លំហាត់គណិត។
3. `"illustration_bbox"`: កូអរដោណេ `[ymin, xmin, ymax, xmax]` (០–១០០០) នៃរូបភាព/ដ្យាក្រាមធរណីមាត្រ/តារាងរូបភាពក្នុងទំព័រ (បើមានតែអក្សរនិងលេខសុទ្ធ ដាក់ `null`)។

បញ្ជូនតែ Compact JSON តាមទម្រង់នេះគត់៖
{
  "grade_num": "៦",
  "lesson_num": "មេរៀនទី៣",
  "lesson_title": "ចំណងជើងមេរៀនធំ",
  "sub_content": "ខ្លឹមសារមេរៀនប្រចាំម៉ោង",
  "page_num": "១៧",
  "pub_year": "....",
  "obj_knowledge": "សិស្សប្រាប់បានពី...",
  "obj_skills": "សិស្សគណនា... បានត្រឹមត្រូវ...",
  "obj_attitude": "បណ្តុះស្មារតីសិស្សឱ្យ...",
  "step2_homework_ex": ["ក. ...", "ខ. ...", "គ. ...", "ឃ. ..."],
  "prev_lesson_ref": "មេរៀនមុនពាក់ព័ន្ធ",
  "prev_subtopic": "ចំណុចមុន",
  "prev_rule_q": "សំណួររំឭកក្បួនចាស់?",
  "prev_rule_steps": ["១. ...", "២. ..."],
  "slate_exercises": ["ក. ... = ...", "ខ. ... = ..."],
  "bridge_expr": "ល្បះលេខភ្ជាប់",
  "bridge_q": "សំណួរភ្ជាប់គំនិត?",
  "bridge_concept": "គំនិតភ្ជាប់ខ្លី",
  "key_question": "សំណួរគន្លឹះចំខ្លឹមសារមេរៀន?",
  "prediction_answer": "ចម្លើយទស្សន៍ទាយខ្លី",
  "word_problem": "ចំណោទ ឬឧទាហរណ៍គំរូក្នុងរូបភាព",
  "problem_breakdown_qa": [
    {"q": "តើចំណោទនេះគេរកអ្វី?", "a": "ចម្លើយ១"},
    {"q": "តើទិន្នន័យមានប៉ុន្មាន?", "a": "ចម្លើយ២"},
    {"q": "តើប្រើប្រមាណវិធីអ្វី?", "a": "ចម្លើយ៣"}
  ],
  "group_expression": "ល្បះលេខ/សមីការក្រុម",
  "group_solution": "ដំណោះស្រាយត្រឹមត្រូវ ១០០%",
  "math_rule_concept": "បញ្ញត្តិ/វិធានគណិតវិទ្យាសង្ខេបច្បាស់",
  "reinforce_game_name": "ល្បែងសិក្សា...",
  "reinforce_game_desc": "ខ្លឹមសារល្បែងខ្លី",
  "homework_ref": "លំហាត់ក្នុងសៀវភៅពុម្ពទំព័រទី... (ក ខ គ ឃ ង)",
  "illustration_bbox": null
}"""


def analyze_math_lesson_with_gemini(
    image_bytes: Optional[bytes] = None,
    hint_text: str = "",
    user_prefs: Optional[Dict[str, str]] = None,
    pre_optimized: bool = False,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Analyzes a Mathematics textbook page via Wave-1 Fast Model Racing + SSE Streaming.
    """
    parts: List[Dict[str, Any]] = []
    if image_bytes:
        if pre_optimized:
            opt_bytes, mime = image_bytes, "image/jpeg"
        else:
            _, prep_bytes = prepare_transposed_lesson_image(image_bytes, max_side=880, quality=78)
            opt_bytes = prep_bytes or image_bytes
            mime = "image/jpeg" if opt_bytes.startswith(b"\xff\xd8") else "image/png"
        parts.append({
            "inline_data": {
                "mime_type": mime,
                "data": base64.b64encode(opt_bytes).decode("ascii"),
            }
        })

    user_note = f"\n\nព័ត៌មានបន្ថែមពីគ្រូ៖ {hint_text.strip()}" if (hint_text or "").strip() else ""
    parts.append({"text": MATH_VISION_PROMPT + user_note})

    parsed, model_or_err = call_gemini_vision_json_with_budget(
        parts=parts,
        total_budget_sec=GEMINI_VISION_TOTAL_BUDGET_SEC,
        per_attempt_sec=GEMINI_VISION_READ_TIMEOUT_SEC,
        safety_settings=_SAFETY_BLOCK_NONE,
    )
    if parsed:
        return normalize_math_lesson_data(parsed, user_prefs=user_prefs, hint_text=hint_text), model_or_err
    return None, model_or_err


# ---------------------------------------------------------------------------
# Granular Row-by-Row Mathematics Table Builder (>= 24 Rows)
# ---------------------------------------------------------------------------

def _build_math_table_rows(
    lesson_data: Dict[str, Any],
    textbook_thumb: Optional[bytes] = None,
    illustration_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Constructs >= 24 granular activity rows for the official 3-column Mathematics Lesson Plan table:
    - Step 1 (រដ្ឋបាលថ្នាក់): 4 rows
    - Step 2 (កែកិច្ចការចាស់ / រំឭកមេរៀនចាស់ / ទំនាក់ទំនងមេរៀនថ្មី): 11 rows
    - Step 3 (មេរៀនថ្មី + ចំណោទ + រូបភាព + វិភាគចំណោទ + ៤ក្រុម + បញ្ញត្តិ): 12–14 rows
    - Step 4 (ពង្រឹងចំណេះដឹង + កត់មេរៀន): 3 rows
    - Step 5 (កិច្ចការផ្ទះ និងបណ្តាំផ្ញើ): 3 rows
    Total = 33+ granular rows!
    """
    d = lesson_data
    s2 = d["step2_review"]
    s3 = d["step3_lesson"]
    s4 = d["step4_reinforce"]
    s5 = d["step5_homework"]

    def _T(
        text: str,
        align: str = "L",
        bold: bool = False,
        underline: bool = False,
        moul: bool = False,
        boxed: bool = False,
        italic: bool = False,
        caption: bool = False,
    ) -> Dict[str, Any]:
        return {
            "text": sanitize_pdf_math_text(text),
            "align": align,
            "bold": bold,
            "underline": underline,
            "moul": moul,
            "boxed": boxed,
            "italic": italic,
            "caption": caption,
        }

    def _B(text: str) -> List[Dict[str, Any]]:
        return [_T(_format_bullet_line(text), align="L")]

    rows: List[Dict[str, Any]] = []

    # --- ជំហានទី១ (រដ្ឋបាលថ្នាក់) ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [
            _T("ជំហានទី១", align="C", underline=True, moul=True),
            _T("(រដ្ឋបាលថ្នាក់)", align="C", bold=True, underline=True),
        ],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ពិនិត្យវត្តមានសិស្ស"),
        "c1": [_T("វត្តមាន", align="C")],
        "c2": _B("ប្រធានថ្នាក់ឡើងរាយការណ៍អវត្តមាន"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ពិនិត្យអនាម័យ និងសម្លៀកបំពាក់"),
        "c1": [_T("អនាម័យ", align="C")],
        "c2": _B("ក្រោកឈរឱ្យគ្រូពិនិត្យ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ពង្រឹងវិន័យ និងសណ្តាប់ធ្នាប់"),
        "c1": [_T("វិន័យ និងសណ្តាប់ធ្នាប់", align="C")],
        "c2": _B("រក្សាភាពស្ងៀមស្ងាត់"),
    })

    # --- ជំហានទី២ (កែកិច្ចការចាស់ / រំឭក / ទំនាក់ទំនង) ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [
            _T("ជំហានទី២", align="C", underline=True, moul=True),
            _T("(កែកិច្ចការចាស់)", align="C", bold=True, underline=True),
        ],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សបើកសៀវភៅកិច្ចការផ្ទះដើម្បីកែ"),
        "c1": [
            _T("(លំហាត់)", align="C", bold=True, underline=True),
            _T(s2["homework_ex"], align="L"),
        ],
        "c2": _B("បើកសៀវភៅ និងផ្ទៀងផ្ទាត់ចម្លើយ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": True,
        "c0": [],
        "c1": [_T("(រំឭកមេរៀនចាស់)", align="C", bold=True, underline=True)],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("តើកាលពីថ្ងៃមុនប្អូនរៀនមេរៀនអ្វី?"),
        "c1": [_T(s2["prev_lesson_ref"], align="C")],
        "c2": _B(s2["prev_lesson_ref"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("រៀនត្រង់ចំណុចណា?"),
        "c1": [_T(s2["prev_subtopic"], align="C")],
        "c2": _B(s2["prev_subtopic"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s2["prev_rule_q"]),
        "c1": [_T(s2["prev_rule_steps"], align="L")],
        "c2": _B(s2["prev_rule_steps"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សលើកក្ដារឆ្នួនធ្វើលំហាត់"),
        "c1": [_T(s2["slate_exercises"], align="L")],
        "c2": _B("សរសេរលើក្ដារឆ្នួនបង្ហាញគ្រូ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": True,
        "c0": [],
        "c1": [_T("(ទំនាក់ទំនងមេរៀនថ្មី)", align="C", bold=True, underline=True)],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("គ្រូសរសេរល្បះលេខលើក្តារខៀន"),
        "c1": [_T(s2["bridge_expr"], align="C", bold=True)],
        "c2": _B("សង្កេតល្បះលេខ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s2["bridge_q"]),
        "c1": [_T(s2["bridge_concept"], align="C")],
        "c2": _B(s2["bridge_concept"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("តើថ្ងៃនេះយើងរៀនត្រង់ចំណុចណា?"),
        "c1": [_T(d["sub_content"], align="C", bold=True)],
        "c2": _B(f"ថ្ងៃនេះរៀន៖ {d['sub_content']}"),
    })

    # --- ជំហានទី៣ (មេរៀនថ្មី) ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [
            _T("ជំហានទី៣", align="C", underline=True, moul=True),
            _T("(មេរៀនថ្មី)", align="C", bold=True, underline=True),
            _T(d["sub_content"], align="C", bold=True),
        ],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("សរសេរចំណងជើងមេរៀនដាក់លើក្តារខៀន"),
        "c1": [
            _T(f"{d['lesson_num']}\u00A0៖ {d['lesson_title']}", align="C", bold=True),
            _T(d["sub_content"], align="C", bold=True),
        ],
        "c2": _B("សង្កេត និងអានចំណងជើងមេរៀន"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("បិទវត្ថុបំណង និងឱ្យសិស្សអាន"),
        "c1": [_T("វត្ថុបំណងមេរៀន", align="C")],
        "c2": _B("សង្កេត និងអានវត្ថុបំណង"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("សំណួរគន្លឹះ"),
        "c1": [_T(s3["key_question"], align="C", bold=True)],
        "c2": _B("អានសំណួរគន្លឹះ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ទស្សន៍ទាយ"),
        "c1": [_T(s3["prediction_answer"], align="C")],
        "c2": _B(s3["prediction_answer"]),
    })

    has_illus = bool(textbook_thumb or (illustration_path and os.path.isfile(illustration_path)))
    problem_blocks: List[Dict[str, Any]] = []
    if has_illus:
        problem_blocks.append({"image_bytes": textbook_thumb, "image_path": illustration_path})
        problem_blocks.append(_T("រូបភាពមេរៀន", align="C", italic=True, caption=True))
    problem_blocks.append(_T(f"ចំណោទ\u00A0៖ {s3['word_problem']}", align="L", bold=True))

    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ចំណោទ"),
        "c1": problem_blocks,
        "c2": _B("អាន និងសង្កេតចំណោទ"),
    })

    # 1 question = 1 compact row for breakdown analysis
    for qa in s3["breakdown_qa"]:
        rows.append({
            "kind": "3col",
            "step_start": False,
            "keep_with_next": False,
            "c0": _B(qa["q"]),
            "c1": [_T(qa["a"], align="C")],
            "c2": _B(qa["a"]),
        })

    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ចែកសិស្សជា ៤ ក្រុមពិភាក្សាដោះស្រាយ"),
        "c1": [
            _T("ល្បះលេខ / សមីការក្រុម", align="C", bold=True, underline=True),
            _T(s3["group_expression"], align="C", bold=True),
        ],
        "c2": _B("ចូលក្រុមពិភាក្សាដោះស្រាយ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យតំណាងក្រុមឡើងបង្ហាញចម្លើយ"),
        "c1": [
            _T("ដំណោះស្រាយ", align="C", bold=True, underline=True),
            _T(s3["group_solution"], align="L"),
        ],
        "c2": _B("តំណាងក្រុមបង្ហាញចម្លើយ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ដឹកនាំសិស្សទាញបញ្ញត្តិ និងផ្ទៀងផ្ទាត់ទស្សន៍ទាយ"),
        "c1": [_T("ផ្ទៀងផ្ទាត់ទស្សន៍ទាយ និងសំយោគ", align="C")],
        "c2": _B("ចូលរួមទាញបញ្ញត្តិ និងផ្ទៀងផ្ទាត់"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("បិទផ្ទាំងបញ្ញត្តិ និងឱ្យសិស្សអាន"),
        "c1": [
            _T("បញ្ញត្តិ / វិធាន", align="C", bold=True, underline=True),
            _T(s3["math_rule_concept"], align="L", boxed=True),
        ],
        "c2": _B("អានផ្ទាំងបញ្ញត្តិឮៗ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("លើកសរសើរសិស្សដែលធ្វើបានល្អ"),
        "c1": [_T("លើកទឹកចិត្តសិស្ស", align="C")],
        "c2": _B("ទះដៃអបអរ"),
    })

    # --- ជំហានទី៤ (ពង្រឹងចំណេះដឹង) ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [
            _T("ជំហានទី៤", align="C", underline=True, moul=True),
            _T("(ពង្រឹងចំណេះដឹង)", align="C", bold=True, underline=True),
        ],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(f"ល្បែងសិក្សា\u00A0៖ {s4['game_name']}"),
        "c1": [_T(s4["game_desc"], align="C")],
        "c2": _B("ចូលរួមលេងល្បែងសិក្សា"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សកត់មេរៀនសង្ខេបចូលសៀវភៅ"),
        "c1": [_T("កត់មេរៀនសង្ខេប", align="C")],
        "c2": _B("កត់មេរៀនចូលសៀវភៅ"),
    })

    # --- ជំហានទី៥ កិច្ចការផ្ទះ និងបណ្តាំផ្ញើ ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [
            _T("ជំហានទី៥", align="C", underline=True, moul=True),
            _T("កិច្ចការផ្ទះ និងបណ្តាំផ្ញើ", align="C", bold=True, underline=True),
        ],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ដាក់លំហាត់កិច្ចការផ្ទះឱ្យសិស្សធ្វើនៅផ្ទះ"),
        "c1": [_T(s5["homework_ref"], align="C", bold=True)],
        "c2": _B("កត់ត្រាកិច្ចការផ្ទះ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(f"បណ្តាំផ្ញើ\u00A0៖ {s5['advice_teacher']}"),
        "c1": [_T(s5["advice_content"], align="C")],
        "c2": _B("ស្តាប់ និងអនុវត្តតាមបណ្តាំផ្ញើ"),
    })

    return rows


# ---------------------------------------------------------------------------
# Word (.docx) Generator — Exact Mathematics Layout
# ---------------------------------------------------------------------------

def generate_math_lesson_docx(
    lesson_data: Dict[str, Any],
    output_path: Optional[str] = None,
    textbook_image_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Generates an editable Word `.docx` matching the official Mathematics lesson plan layout:
    - Running Header (`school_name` left | `កិច្ចតែងការបង្រៀន` right)
    - Running Footer (`teacher_credit` left | `គណិតវិទ្យាថ្នាក់ទី...` + `PAGE` field right)
    - `I. វត្ថុបំណង`, `II. សម្ភារឧបទ្ទេស`, `III. ដំណើរការបង្រៀន`
    - 3-column table (`w:tblHeader`, `w:cantSplit`, clear Step-3 textbook diagram).
    """
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt

    d = lesson_data
    doc = Document()

    sec = doc.sections[0]
    sec.page_width = Inches(8.27)
    sec.page_height = Inches(11.69)
    sec.top_margin = Inches(0.50)
    sec.bottom_margin = Inches(0.48)
    sec.left_margin = Inches(0.55)
    sec.right_margin = Inches(0.55)
    sec.header_distance = Inches(0.24)
    sec.footer_distance = Inches(0.24)

    # Header: school_name (left) | កិច្ចតែងការបង្រៀន (right)
    hdr = sec.header
    _docx_clear_first_p(hdr)
    htbl = hdr.add_table(rows=1, cols=2, width=Inches(7.16))
    htbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _docx_remove_table_borders(htbl)
    htbl.rows[0].cells[0].width = Inches(4.50)
    htbl.rows[0].cells[1].width = Inches(2.66)
    _docx_clear_first_p(htbl.rows[0].cells[0])
    _docx_clear_first_p(htbl.rows[0].cells[1])
    _docx_add_p(
        htbl.rows[0].cells[0],
        d["school_name"],
        font_name="Khmer OS Moul Light",
        size_pt=10.5,
        align=WD_ALIGN_PARAGRAPH.LEFT,
        space_after=0.0,
    )
    _docx_add_p(
        htbl.rows[0].cells[1],
        "កិច្ចតែងការបង្រៀន",
        font_name="Khmer OS Moul Light",
        size_pt=10.5,
        align=WD_ALIGN_PARAGRAPH.RIGHT,
        space_after=0.0,
    )

    # Footer: teacher_credit (left) | subject + PAGE field (right)
    ftr = sec.footer
    _docx_clear_first_p(ftr)
    ftbl = ftr.add_table(rows=1, cols=2, width=Inches(7.16))
    ftbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _docx_remove_table_borders(ftbl)
    ftbl.rows[0].cells[0].width = Inches(4.20)
    ftbl.rows[0].cells[1].width = Inches(2.96)
    _docx_clear_first_p(ftbl.rows[0].cells[0])
    _docx_clear_first_p(ftbl.rows[0].cells[1])
    _docx_add_p(
        ftbl.rows[0].cells[0],
        d["teacher_credit"],
        font_name="Khmer OS Moul Light",
        size_pt=10.0,
        align=WD_ALIGN_PARAGRAPH.LEFT,
        space_after=0.0,
    )
    fp_r = ftbl.rows[0].cells[1].add_paragraph()
    fp_r.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    fp_r.paragraph_format.space_before = Pt(0)
    fp_r.paragraph_format.space_after = Pt(0)
    lbl_run = fp_r.add_run(f"គណិតវិទ្យា{d['grade_label']}  •  ")
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    lbl_run.font.name = "Khmer OS Battambang"
    lbl_run.font.size = Pt(9.8)
    _rpr = lbl_run._r.get_or_add_rPr()
    _rf = OxmlElement("w:rFonts")
    for k in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        _rf.set(qn(k), "Khmer OS Battambang")
    _rpr.insert(0, _rf)
    _docx_add_page_number_field(fp_r, font_name="Khmer OS Battambang", size_pt=10.0)

    # Title
    _docx_add_p(
        doc,
        "កិច្ចតែងការបង្រៀន",
        font_name="Khmer OS Moul Light",
        size_pt=12.0,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=1.0,
        space_after=3.0,
        keep_with_next=True,
    )

    # Metadata
    _docx_add_kv_rows(
        doc,
        [
            ("• កាលបរិច្ឆេទ", d["date_khmer"]),
            ("• មុខវិជ្ជា", d["subject_name"]),
            (f"• {d['lesson_num']}", d["lesson_title"]),
            ("• ខ្លឹមសារ", d["sub_content"]),
            ("• ដកស្រង់", d["reference"]),
            ("• រយៈពេល", d["duration"]),
        ],
        col_widths_in=(1.42, 0.22, 5.52),
        indent_in=0.0,
        size_pt=9.8,
    )

    # I. វត្ថុបំណង
    obj = d["objectives"]
    _docx_add_p(doc, "I. វត្ថុបំណង", size_pt=10.2, bold=True, space_before=3.0, space_after=1.5, keep_with_next=True)
    _docx_add_kv_rows(
        doc,
        [
            ("• វិជ្ជាសម្បទា", obj["knowledge"]),
            ("• បំណិនសម្បទា", obj["skills"]),
            ("• ចរិយាសម្បទា", obj["attitude"]),
        ],
        col_widths_in=(1.35, 0.22, 5.31),
        indent_in=0.28,
        size_pt=9.8,
    )

    # II. សម្ភារឧបទ្ទេស
    mat = d["materials"]
    _docx_add_p(doc, "II. សម្ភារឧបទ្ទេស", size_pt=10.2, bold=True, space_before=2.5, space_after=1.5, keep_with_next=True)
    _docx_add_kv_rows(
        doc,
        [
            ("• ចំពោះគ្រូ", mat["teacher"]),
            ("• ចំពោះសិស្ស", mat["student"]),
        ],
        col_widths_in=(1.35, 0.22, 5.31),
        indent_in=0.28,
        size_pt=9.8,
    )

    # III. ដំណើរការបង្រៀន
    _docx_add_p(doc, "III. ដំណើរការបង្រៀន", size_pt=10.2, bold=True, space_before=3.0, space_after=2.0, keep_with_next=True)

    col_w = (2.00, 3.16, 2.00)
    tbl = doc.add_table(rows=1, cols=3)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _docx_set_table_borders(tbl, color="222222", sz="6")

    hdr_row = tbl.rows[0]
    _docx_set_row_header(hdr_row)
    _docx_set_row_cant_split(hdr_row)
    for i, htxt in enumerate(("សកម្មភាពគ្រូ", "ខ្លឹមសារមេរៀន", "សកម្មភាពសិស្ស")):
        cell = hdr_row.cells[i]
        cell.width = Inches(col_w[i])
        _docx_set_cell_shading(cell, "EEF2F6")
        _docx_set_cell_margins(cell, top=55, bottom=55, left=95, right=95)
        _docx_clear_first_p(cell)
        _docx_add_p(
            cell,
            htxt,
            size_pt=10.2,
            bold=True,
            underline=True,
            align=WD_ALIGN_PARAGRAPH.CENTER,
            space_before=0.0,
            space_after=0.0,
            keep_with_next=True,
        )

    illus_bytes, illus_path = _resolve_lesson_illustration(d, textbook_image_bytes=textbook_image_bytes)
    spec_rows = _build_math_table_rows(d, textbook_thumb=illus_bytes, illustration_path=illus_path)

    def _render_blocks_into_cell(cell: Any, blocks: List[Dict[str, Any]], keep_next: bool) -> None:
        if not blocks:
            _docx_add_p(cell, "", size_pt=4.0, space_before=0.0, space_after=0.0, keep_with_next=keep_next)
            return
        for b_idx, blk in enumerate(blocks):
            if "image_bytes" in blk or "image_path" in blk:
                try:
                    img_p = blk.get("image_path")
                    img_b = blk.get("image_bytes")
                    img_src: Any = (
                        img_p if (isinstance(img_p, str) and os.path.isfile(img_p)) else io.BytesIO(img_b)
                    )
                    w_in, h_in = _fit_image_box(
                        img_p if isinstance(img_src, str) else img_b,
                        max_w=2.4,
                        max_h=2.2,
                        fallback=(2.2, 1.6),
                    )
                    p_img = cell.add_paragraph()
                    p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    p_img.paragraph_format.space_before = Pt(2)
                    p_img.paragraph_format.space_after = Pt(1)
                    p_img.paragraph_format.keep_with_next = keep_next
                    p_img.add_run().add_picture(img_src, width=Inches(w_in), height=Inches(h_in))
                except Exception:
                    pass
                continue
            font_nm = "Khmer OS Moul Light" if blk.get("moul") else "Khmer OS Battambang"
            sz = 9.0 if blk.get("caption") else (9.4 if blk.get("moul") else 9.6)
            al = WD_ALIGN_PARAGRAPH.CENTER if blk.get("align") == "C" else WD_ALIGN_PARAGRAPH.LEFT
            is_last = (b_idx == len(blocks) - 1)
            _docx_add_p(
                cell,
                blk["text"],
                font_name=font_nm,
                size_pt=sz,
                bold=bool(blk.get("bold", False)),
                underline=bool(blk.get("underline", False)),
                italic=bool(blk.get("italic", False)),
                align=al,
                space_before=0.0,
                space_after=0.0 if is_last else 2.0,
                line_spacing=1.12,
                keep_with_next=keep_next,
                boxed=bool(blk.get("boxed", False)),
            )

    for rspec in spec_rows:
        row = tbl.add_row()
        _docx_set_row_cant_split(row)
        keep_next = bool(rspec.get("keep_with_next", False))
        step_start = bool(rspec.get("step_start", False))

        for ci, ckey in enumerate(("c0", "c1", "c2")):
            cell = row.cells[ci]
            cell.width = Inches(col_w[ci])
            _docx_set_cell_margins(cell, top=55, bottom=55, left=95, right=95)
            if step_start:
                _docx_set_cell_top_border(cell, color="222222", sz="6")
            _docx_clear_first_p(cell)
            _render_blocks_into_cell(cell, rspec[ckey], keep_next=keep_next)

    out_buf = io.BytesIO()
    doc.save(out_buf)
    raw_bytes = out_buf.getvalue()
    if output_path:
        with open(output_path, "wb") as fh:
            fh.write(raw_bytes)
    return raw_bytes


# ---------------------------------------------------------------------------
# PDF (.pdf) Generator — Granular fpdf2 + Math-Glyph Fallback Safety
# ---------------------------------------------------------------------------

def generate_math_lesson_pdf(
    lesson_data: Dict[str, Any],
    output_path: Optional[str] = None,
    textbook_image_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Generates an A4 Khmer-shaped PDF matching the Mathematics Word layout 100% using
    `fpdf2` + `uharfbuzz`, registering `MathFallback` (`KhmerOSBattambang.ttf`) so
    all math operators (`+-×÷=≈≤≥≠°²³√π%`) render crisply even inside Bold headings.
    """
    from fpdf import FPDF

    fonts = resolve_font_paths()
    if not fonts["regular"]:
        raise RuntimeError("មិនអាចរកឃើញ Font ខ្មែរ (KhmerOSBattambang.ttf) ក្នុង assets/fonts/ ទេ។")

    d = lesson_data
    obj = d["objectives"]
    mat = d["materials"]

    LEFT_M = 14.0
    RIGHT_M = 14.0
    TOP_M = 19.5
    BOTTOM_M = 16.5
    CONTENT_W = 210.0 - LEFT_M - RIGHT_M  # 182.0 mm
    COL_W = (CONTENT_W * 0.28, CONTENT_W * 0.44, CONTENT_W * 0.28)
    PAGE_BOTTOM_Y = 297.0 - BOTTOM_M

    class _MathPDF(FPDF):
        def header(self) -> None:
            self.set_y(7.0)
            self.set_font("KhMoul", "", 10.5)
            self.set_text_color(15, 15, 15)
            self.set_x(LEFT_M)
            self.cell(CONTENT_W * 0.60, 6.2, sanitize_pdf_math_text(d["school_name"]), align="L")
            self.cell(CONTENT_W * 0.40, 6.2, "កិច្ចតែងការបង្រៀន", align="R", new_x="LMARGIN", new_y="NEXT")
            y_line = self.get_y() + 0.8
            self.set_draw_color(140, 140, 140)
            self.set_line_width(0.24)
            self.line(LEFT_M, y_line, LEFT_M + CONTENT_W, y_line)
            self.set_draw_color(34, 34, 34)
            self.set_y(TOP_M)

        def footer(self) -> None:
            self.set_y(-12.5)
            self.set_font("KhMoul", "", 10.0)
            self.set_text_color(15, 15, 15)
            self.set_x(LEFT_M)
            self.cell(CONTENT_W * 0.55, 6.0, sanitize_pdf_math_text(d["teacher_credit"]), align="L")
            self.set_font("KhBat", "", 9.8)
            self.cell(CONTENT_W * 0.45, 6.0, sanitize_pdf_math_text(f"គណិតវិទ្យា{d['grade_label']}   {self.page_no()}"), align="R")

    pdf = _MathPDF(orientation="P", unit="mm", format="A4")
    pdf.set_margins(LEFT_M, TOP_M, RIGHT_M)
    pdf.set_auto_page_break(auto=False, margin=BOTTOM_M)
    pdf.set_text_shaping(True)

    pdf.add_font("KhBat", "", fonts["regular"])
    pdf.add_font("KhBat", "B", fonts["bold"] or fonts["regular"])
    pdf.add_font("KhMoul", "", fonts["moul"] or fonts["regular"])
    pdf.add_font("KhMoul", "B", fonts["moul_bold"] or fonts["moul"] or fonts["regular"])
    # Ensure bold text missing `≈ ≤ ≥ ≠ √ π` falls back seamlessly to KhmerOSBattambang!
    pdf.add_font("MathFallback", "", fonts["regular"])
    try:
        pdf.set_fallback_fonts(["MathFallback"])
    except Exception:
        pass

    pdf.add_page()

    # Main Title
    pdf.set_font("KhMoul", "", 12.0)
    pdf.set_x(LEFT_M)
    pdf.cell(CONTENT_W, 7.0, "កិច្ចតែងការបង្រៀន", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(0.8)

    def _draw_kv_block(items: List[Tuple[str, str]], x_start: float, label_w: float, colon_w: float = 5.5, font_sz: float = 9.4) -> None:
        val_w = (LEFT_M + CONTENT_W) - (x_start + label_w + colon_w)
        line_h = 4.9
        pdf.set_font("KhBat", "", font_sz)
        for lbl, val in items:
            y0 = pdf.get_y()
            pdf.set_xy(x_start, y0)
            pdf.cell(label_w, line_h, sanitize_pdf_math_text(lbl), align="L")
            pdf.set_xy(x_start + label_w, y0)
            pdf.cell(colon_w, line_h, "៖", align="C")
            pdf.set_xy(x_start + label_w + colon_w, y0)
            pdf.multi_cell(val_w, line_h, sanitize_pdf_math_text(val), align="L")
            pdf.set_y(max(y0 + line_h, pdf.get_y()) + 0.3)

    _draw_kv_block(
        [
            ("• កាលបរិច្ឆេទ", d["date_khmer"]),
            ("• មុខវិជ្ជា", d["subject_name"]),
            (f"• {d['lesson_num']}", d["lesson_title"]),
            ("• ខ្លឹមសារ", d["sub_content"]),
            ("• ដកស្រង់", d["reference"]),
            ("• រយៈពេល", d["duration"]),
        ],
        x_start=LEFT_M + 2.0,
        label_w=36.0,
        font_sz=9.4,
    )

    pdf.ln(0.6)
    pdf.set_font("KhBat", "B", 9.8)
    pdf.set_x(LEFT_M + 4.0)
    pdf.cell(CONTENT_W - 4.0, 5.2, "I. វត្ថុបំណង", new_x="LMARGIN", new_y="NEXT")
    _draw_kv_block(
        [
            ("• វិជ្ជាសម្បទា", obj["knowledge"]),
            ("• បំណិនសម្បទា", obj["skills"]),
            ("• ចរិយាសម្បទា", obj["attitude"]),
        ],
        x_start=LEFT_M + 8.0,
        label_w=34.0,
        font_sz=9.3,
    )

    pdf.ln(0.5)
    pdf.set_font("KhBat", "B", 9.8)
    pdf.set_x(LEFT_M + 4.0)
    pdf.cell(CONTENT_W - 4.0, 5.2, "II. សម្ភារឧបទ្ទេស", new_x="LMARGIN", new_y="NEXT")
    _draw_kv_block(
        [
            ("• ចំពោះគ្រូ", mat["teacher"]),
            ("• ចំពោះសិស្ស", mat["student"]),
        ],
        x_start=LEFT_M + 8.0,
        label_w=34.0,
        font_sz=9.3,
    )

    pdf.ln(0.6)
    pdf.set_font("KhBat", "B", 9.8)
    pdf.set_x(LEFT_M + 4.0)
    pdf.cell(CONTENT_W - 4.0, 5.4, "III. ដំណើរការបង្រៀន", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(0.4)

    PAD_X = 1.8
    PAD_Y = 1.15
    BLOCK_GAP = 0.65

    def _pdf_font_spec(blk: Dict[str, Any]) -> Tuple[str, str, float, float]:
        if blk.get("moul"):
            st = "U" if blk.get("underline") else ""
            return "KhMoul", st, 8.8, 4.7
        if blk.get("caption"):
            return "KhBat", "", 8.0, 3.8
        st = ("B" if blk.get("bold") else "") + ("U" if blk.get("underline") else "")
        return "KhBat", st, 8.8, 4.35

    def _img_size_mm(img_src: Any, max_w_mm: float = 62.0, max_h_mm: float = 56.0) -> Tuple[float, float]:
        return _fit_image_box(img_src, max_w=max_w_mm, max_h=max_h_mm, fallback=(52.0, 38.0))

    def _measure_blocks(blocks: List[Dict[str, Any]], cell_w: float) -> float:
        if not blocks:
            return 2 * PAD_Y + 2.0
        inner_w = max(8.0, cell_w - 2 * PAD_X)
        h = PAD_Y
        for idx_b, blk in enumerate(blocks):
            if "image_bytes" in blk or "image_path" in blk:
                src = blk.get("image_path") if (isinstance(blk.get("image_path"), str) and os.path.isfile(blk["image_path"])) else blk.get("image_bytes")
                _, ih = _img_size_mm(src, max_w_mm=min(inner_w, 62.0), max_h_mm=56.0)
                h += ih
            else:
                fam, st, sz, lh = _pdf_font_spec(blk)
                boxed = bool(blk.get("boxed", False))
                txt_w = inner_w - (3.2 if boxed else 0.0)
                pdf.set_font(fam, st, sz)
                lines = pdf.multi_cell(txt_w, lh, blk["text"], dry_run=True, output="LINES")
                h += max(1, len(lines)) * lh + (2.6 if boxed else 0.0)
            if idx_b < len(blocks) - 1:
                h += BLOCK_GAP
        return h + PAD_Y

    def _measure_row(rspec: Dict[str, Any]) -> float:
        return max(
            _measure_blocks(rspec["c0"], COL_W[0]),
            _measure_blocks(rspec["c1"], COL_W[1]),
            _measure_blocks(rspec["c2"], COL_W[2]),
            5.6,
        )

    def _draw_blocks(blocks: List[Dict[str, Any]], x: float, y: float, cell_w: float) -> None:
        if not blocks:
            return
        inner_w = max(8.0, cell_w - 2 * PAD_X)
        cur_y = y + PAD_Y
        for idx_b, blk in enumerate(blocks):
            if "image_bytes" in blk or "image_path" in blk:
                p_src = blk.get("image_path")
                b_src = blk.get("image_bytes")
                use_src: Any = p_src if (isinstance(p_src, str) and os.path.isfile(p_src)) else b_src
                iw, ih = _img_size_mm(use_src, max_w_mm=min(inner_w, 62.0), max_h_mm=56.0)
                try:
                    img_arg: Any = use_src if isinstance(use_src, str) else io.BytesIO(use_src)
                    pdf.image(img_arg, x=x + (cell_w - iw) / 2.0, y=cur_y, w=iw, h=ih)
                except Exception:
                    pass
                cur_y += ih
            else:
                fam, st, sz, lh = _pdf_font_spec(blk)
                align = blk.get("align", "L")
                boxed = bool(blk.get("boxed", False))
                is_cap = bool(blk.get("caption", False))
                pdf.set_font(fam, st, sz)
                if is_cap:
                    pdf.set_text_color(80, 88, 98)
                if boxed:
                    bx = x + PAD_X + 0.4
                    bw = inner_w - 0.8
                    tw = bw - 2.4
                    lines = pdf.multi_cell(tw, lh, blk["text"], dry_run=True, output="LINES")
                    bh = max(1, len(lines)) * lh + 2.4
                    pdf.set_draw_color(40, 40, 40)
                    pdf.set_line_width(0.28)
                    try:
                        pdf.rect(bx, cur_y, bw, bh, round_corners=True, corner_radius=1.8)
                    except TypeError:
                        pdf.rect(bx, cur_y, bw, bh)
                    pdf.set_xy(bx + 1.2, cur_y + 1.2)
                    pdf.multi_cell(tw, lh, blk["text"], align=align)
                    cur_y += bh
                else:
                    pdf.set_xy(x + PAD_X, cur_y)
                    pdf.multi_cell(inner_w, lh, blk["text"], align=align)
                    cur_y = pdf.get_y()
                if is_cap:
                    pdf.set_text_color(0, 0, 0)
            if idx_b < len(blocks) - 1:
                cur_y += BLOCK_GAP

    def _draw_table_header() -> None:
        hdr_h = 7.2
        y0 = pdf.get_y()
        pdf.set_fill_color(238, 242, 246)
        pdf.set_draw_color(34, 34, 34)
        pdf.set_line_width(0.28)
        pdf.set_font("KhBat", "BU", 9.5)
        cx = LEFT_M
        for w, title in zip(COL_W, ("សកម្មភាពគ្រូ", "ខ្លឹមសារមេរៀន", "សកម្មភាពសិស្ស")):
            pdf.rect(cx, y0, w, hdr_h, style="DF")
            pdf.set_xy(cx, y0 + 1.2)
            pdf.cell(w, hdr_h - 2.4, title, align="C")
            cx += w
        pdf.set_y(y0 + hdr_h)

    illus_bytes, illus_path = _resolve_lesson_illustration(d, textbook_image_bytes=textbook_image_bytes)
    spec_rows = _build_math_table_rows(d, textbook_thumb=illus_bytes, illustration_path=illus_path)
    row_heights = [_measure_row(r) for r in spec_rows]

    if pdf.get_y() + 7.2 + sum(row_heights[:2]) > PAGE_BOTTOM_Y:
        pdf.add_page()
    _draw_table_header()

    for r_idx, rspec in enumerate(spec_rows):
        rh = row_heights[r_idx]
        needed_h = rh
        if rspec.get("keep_with_next") and (r_idx + 1) < len(row_heights):
            needed_h += row_heights[r_idx + 1]

        if pdf.get_y() + needed_h > PAGE_BOTTOM_Y:
            pdf.add_page()
            _draw_table_header()

        y0 = pdf.get_y()
        is_last_row = (r_idx == len(spec_rows) - 1)
        next_step_start = (not is_last_row) and bool(spec_rows[r_idx + 1].get("step_start", False))

        cx = LEFT_M
        for w, ckey in zip(COL_W, ("c0", "c1", "c2")):
            _draw_blocks(rspec[ckey], cx, y0, w)
            cx += w

        pdf.set_draw_color(34, 34, 34)
        pdf.set_line_width(0.28)
        for vx in (LEFT_M, LEFT_M + COL_W[0], LEFT_M + COL_W[0] + COL_W[1], LEFT_M + CONTENT_W):
            pdf.line(vx, y0, vx, y0 + rh)

        if rspec.get("step_start"):
            pdf.set_draw_color(34, 34, 34)
            pdf.set_line_width(0.28)
        else:
            pdf.set_draw_color(208, 215, 222)
            pdf.set_line_width(0.18)
        pdf.line(LEFT_M, y0, LEFT_M + CONTENT_W, y0)

        next_needed = 0.0
        if not is_last_row:
            next_needed = row_heights[r_idx + 1]
            if spec_rows[r_idx + 1].get("keep_with_next") and (r_idx + 2) < len(row_heights):
                next_needed += row_heights[r_idx + 2]
        will_break_after = (not is_last_row) and (y0 + rh + next_needed > PAGE_BOTTOM_Y)
        if is_last_row or next_step_start or will_break_after:
            pdf.set_draw_color(34, 34, 34)
            pdf.set_line_width(0.28)
            pdf.line(LEFT_M, y0 + rh, LEFT_M + CONTENT_W, y0 + rh)

        pdf.set_y(y0 + rh)

    pdf_bytes = bytes(pdf.output())
    if output_path:
        with open(output_path, "wb") as fh:
            fh.write(pdf_bytes)
    return pdf_bytes


# ---------------------------------------------------------------------------
# Parallel File Delivery & Telegram Bot Handlers
# ---------------------------------------------------------------------------

def _send_math_lesson_files(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    lesson_data: Dict[str, Any],
    textbook_image_bytes: Optional[bytes] = None,
    model_used: str = "",
    is_blank: bool = False,
    stage_cb: Optional[Any] = None,
    full_res_img: Optional[Any] = None,
) -> Tuple[bool, str]:
    """
    Extracts & enhances Step-3 diagram once (`/tmp/lesson_illus_<uid>.png`), generates `.docx` and `.pdf`
    in parallel (`10s` render timeout), deletes all `/tmp/` files in `finally:`, and uploads Word + PDF.
    """
    if stage_cb:
        stage_cb("3/4 បង្កើត Word & PDF")
    docx_name = build_math_filename(lesson_data, ext="docx", is_blank=is_blank)
    pdf_name = build_math_filename(lesson_data, ext="pdf", is_blank=is_blank)
    ascii_docx = build_ascii_lesson_filename("Math_Lesson", lesson_data.get("grade_label"), "docx", is_blank=is_blank)
    ascii_pdf = build_ascii_lesson_filename("Math_Lesson", lesson_data.get("grade_label"), "pdf", is_blank=is_blank)
    tmp_dir = _temp_state_dir()
    uid = f"{chat_id}_{int(time.time() * 1000)}"
    tmp_docx = os.path.join(tmp_dir, f"math_{uid}.docx")
    tmp_pdf = os.path.join(tmp_dir, f"math_{uid}.pdf")
    tmp_illus = os.path.join(tmp_dir, f"lesson_illus_{uid}.png")

    render_data = dict(lesson_data)
    try:
        if not is_blank and lesson_data.get("illustration_bbox"):
            illus_bytes, illus_path = _resolve_lesson_illustration(
                lesson_data,
                textbook_image_bytes=textbook_image_bytes,
                full_res_img=full_res_img,
                out_png_path=tmp_illus,
            )
            if illus_bytes:
                render_data["_illustration_bytes"] = illus_bytes
                if illus_path:
                    render_data["_illustration_path"] = illus_path

        docx_bytes, pdf_bytes, docx_err, pdf_err = _render_docx_and_pdf_parallel(
            generate_math_lesson_docx,
            generate_math_lesson_pdf,
            render_data,
            tmp_docx,
            tmp_pdf,
            textbook_image_bytes,
            timeout=DOC_RENDER_TIMEOUT_SEC,
        )

        if not docx_bytes and not pdf_bytes:
            return False, f"DOCX={docx_err or 'none'} | PDF={pdf_err or 'none'}"

        if stage_cb:
            stage_cb("4/4 ផ្ញើឯកសារ")
        title_line = f"{lesson_data.get('lesson_num', '')}៖ {lesson_data.get('lesson_title', '')} ({lesson_data.get('grade_label', '')})"
        model_note = f"\n🤖 ម៉ូដែលវិភាគ៖ {model_used}" if model_used else ""

        sent_any = False
        upload_errs: List[str] = []

        if docx_bytes:
            cap_docx = (
                "📄 <b>គម្រូទទេ កិច្ចតែងការបង្រៀនគណិតវិទ្យា (.docx)</b>\n"
                "• លំនាំគម្រូ ១០០% (អាចកែសម្រួលក្នុង Word បានភ្លាមៗ)"
                if is_blank
                else f"📘 <b>កិច្ចតែងការបង្រៀនគណិតវិទ្យា (Word .docx)</b>\n"
                     f"• {title_line}\n"
                     f"• លំនាំគម្រូ ៥ ជំហានពេញលេញ{model_note}"
            )
            try:
                _tg_send_document_fast(
                    bot=bot,
                    chat_id=chat_id,
                    file_bytes=docx_bytes,
                    filename=docx_name,
                    mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    caption=cap_docx,
                    reply_to_message_id=message_id,
                    ascii_fallback=ascii_docx,
                )
                sent_any = True
            except Exception as ue:
                upload_errs.append(f"DOCX upload: {ue}")

        if pdf_bytes:
            cap_pdf = (
                "📑 <b>គម្រូទទេ កិច្ចតែងការបង្រៀនគណិតវិទ្យា (.pdf)</b>\n"
                "• រៀបប្លង់ A4 ស្អាត មិនបែកជើងអក្សរខ្មែរ រួចរាល់សម្រាប់ព្រីន"
                if is_blank
                else f"📕 <b>កិច្ចតែងការបង្រៀនគណិតវិទ្យា (PDF .pdf)</b>\n"
                     f"• {title_line}\n"
                     f"• រៀបប្លង់ A4 ១០០% ដូចគម្រូដើម រួចរាល់សម្រាប់ព្រីន"
            )
            try:
                _tg_send_document_fast(
                    bot=bot,
                    chat_id=chat_id,
                    file_bytes=pdf_bytes,
                    filename=pdf_name,
                    mime_type="application/pdf",
                    caption=cap_pdf,
                    reply_to_message_id=message_id,
                    ascii_fallback=ascii_pdf,
                )
                sent_any = True
            except Exception as ue:
                upload_errs.append(f"PDF upload: {ue}")

        err_summary = " | ".join(x for x in (docx_err, pdf_err, *upload_errs) if x)
        return sent_any, err_summary
    finally:
        for p in (tmp_docx, tmp_pdf, tmp_illus):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


def _send_math_prompt_menu(bot: Any, chat_id: int, message_id: Optional[int]) -> None:
    prefs = get_user_science_prefs(chat_id)
    set_math_session_active(chat_id, True)
    kb = {
        "inline_keyboard": [
            [{"text": "📄 ទាញយកគម្រូគណិតវិទ្យាទទេ (.docx + .pdf)", "callback_data": f"{MATH_CALLBACK_PREFIX}blank_template"}],
        ]
    }
    guide = (
        f"<b>{MATH_FORCE_REPLY_MARKER}</b>\n\n"
        "📸 <b>របៀបប្រើប្រាស់ងាយៗ ២ របៀប៖</b>\n"
        "១. <b>រហ័សបំផុត (១ ជំហាន)៖</b> ផ្ញើរូបភាពទំព័រមេរៀនគណិតវិទ្យា ដោយដាក់ Caption ថា <code>/math</code> "
        "(គាំទ្រ <code>/mt</code>, <code>/konit</code> — ឧ. <code>/math ថ្នាក់ទី៦</code> ឬ <code>/math ថ្នាក់ទី៨ ៥០នាទី</code>)\n"
        "២. <b>Reply សារនេះផ្ទាល់៖</b> ផ្ញើរូបភាពទំព័រមេរៀន ឬវាយចំណងជើង/ខ្លឹមសារមេរៀនមកឥឡូវនេះ "
        "(គាំទ្រគ្រប់កម្រិត <b>ថ្នាក់ទី១ ដល់ ថ្នាក់ទី១២</b>)\n\n"
        f"🏫 <b>ការកំណត់បច្ចុប្បន្ន (<code>/math_setup</code> — រួមជាមួយ <code>/science_setup</code>)៖</b>\n"
        f"• សាលា៖ {prefs['school_name']}\n"
        f"• គ្រូបង្រៀន៖ {prefs['teacher_credit']}\n"
        f"• រយៈពេល៖ {prefs['default_duration'] or 'ស្វ័យប្រវត្តិ (៤០/៥០ នាទី)'}"
    )
    bot.send_message(
        chat_id,
        guide,
        reply_to_message_id=message_id,
        parse_mode="HTML",
        reply_markup={"force_reply": True, "selective": True, "inline_keyboard": kb["inline_keyboard"]},
    )


def dispatch_math_setup_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str,
) -> None:
    m = _MATH_SETUP_RE.match((raw_text or "").strip())
    args = (m.group(1) or "").strip() if m else ""
    if not args:
        prefs = get_user_science_prefs(chat_id)
        bot.send_message(
            chat_id,
            "⚙️ <b>កំណត់ឈ្មោះសាលា និងគ្រូ (រួមជាមួយ <code>/science_setup</code>, <code>/khmer_setup</code>, <code>/social_setup</code>)</b>\n\n"
            "សូមវាយតាមទម្រង់៖\n"
            "<code>/math_setup ឈ្មោះសាលា | ឈ្មោះគ្រូ | រយៈពេល</code>\n\n"
            "ឧទាហរណ៍៖\n"
            "<code>/math_setup សាលាបឋមសិក្សាព្រះនរោត្តម | បង្រៀនដោយអ្នកគ្រូ ដារ៉ា | ៤០ នាទី</code>\n\n"
            f"📌 <b>កំពុងប្រើ៖</b>\n• {prefs['school_name']}\n• {prefs['teacher_credit']}",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return

    parts = [p.strip() for p in args.split("|")]
    school = parts[0] if len(parts) >= 1 else ""
    teacher = parts[1] if len(parts) >= 2 else ""
    dur = parts[2] if len(parts) >= 3 else ""
    updated = set_user_science_prefs(chat_id, school_name=school, teacher_credit=teacher, default_duration=dur)
    bot.send_message(
        chat_id,
        "✅ <b>បានរក្សាទុកព័ត៌មានកិច្ចតែងការបង្រៀនរួចរាល់!</b>\n"
        f"• សាលា៖ {updated['school_name']}\n"
        f"• គ្រូបង្រៀន៖ {updated['teacher_credit']}\n"
        f"• រយៈពេល៖ {updated['default_duration'] or 'ស្វ័យប្រវត្តិ'}\n\n"
        "👉 ផ្ញើរូបភាពមេរៀនគណិតវិទ្យាដោយដាក់ Caption ថា <code>/math</code> ដើម្បីបង្កើត Word + PDF ភ្លាមៗ!",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def dispatch_math_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    from_force_reply: bool = False,
    update_id: Optional[int] = None,
    extra_args: Optional[str] = None,
) -> None:
    """
    Main entry point for `/math`, `/mt`, `/konit`:
    - Stateless ForceReply & 1-step photo caption workflow
    - Webhook retry dedup guard `(chat_id, message_id)` / `update_id`
    - Continuous `TypingIndicator` until Word + PDF are sent
    - Clear Stage error reporting via `editMessageText` on failure.
    """
    hint = (
        extra_args.strip()
        if extra_args is not None
        else (raw_text.strip() if from_force_reply else extract_math_command_args(raw_text))
    )
    file_id = _extract_image_file_id(photo=photo, document=document, reply_to_msg=reply_to_msg)

    if not file_id and not hint:
        _send_math_prompt_menu(bot, chat_id, message_id)
        return

    if not _claim_math_message_once(chat_id, message_id, update_id=update_id):
        print(f"[MathLesson Dedup] Skipping duplicate retry chat={chat_id} msg={message_id}")
        return

    t_start = time.monotonic()
    set_math_session_active(chat_id, False)

    with TypingIndicator(chat_id=chat_id, session=_HTTP_SESSION, bot=bot, interval_sec=4.0):
        status_msg_id: Optional[int] = None
        current_stage = "1/4 ទាញរូបភាព"
        try:
            image_bytes: Optional[bytes] = None
            if file_id:
                image_bytes = _tg_get_file_bytes_fast(bot, file_id, timeout=TELEGRAM_FILE_DOWNLOAD_TIMEOUT_SEC)
                if not image_bytes:
                    bot.send_message(
                        chat_id,
                        "❌ មិនអាចទាញយករូបភាពមេរៀនគណិតវិទ្យាបានទេ។ សូមព្យាយាមផ្ញើរូបភាពម្ដងទៀតដោយដាក់ Caption <code>/math</code>។",
                        reply_to_message_id=message_id,
                        parse_mode="HTML",
                    )
                    return

            status_msg_id = _tg_send_status_message(
                bot,
                chat_id,
                "📐 កំពុងវិភាគមេរៀនគណិតវិទ្យា ផ្ទៀងផ្ទាត់ការគណនា និងរៀបចំកិច្ចតែងការបង្រៀន ១០០% (.docx + .pdf) សូមរង់ចាំបន្តិច...",
                reply_to_message_id=message_id,
            )

            current_stage = "2/4 វិភាគ Gemini Vision"
            prefs = get_user_science_prefs(chat_id)
            full_res_img, vision_bytes = prepare_transposed_lesson_image(image_bytes, max_side=880, quality=78)
            lesson_data, model_or_err = analyze_math_lesson_with_gemini(
                image_bytes=vision_bytes or image_bytes,
                hint_text=hint,
                user_prefs=prefs,
                pre_optimized=bool(full_res_img is not None and vision_bytes),
            )
            if not lesson_data:
                err_txt = f"❌ មានបញ្ហានៅជំហាន [{current_stage}]: {str(model_or_err)[:200]}"
                if status_msg_id:
                    _tg_edit_status_message(bot, chat_id, status_msg_id, err_txt)
                else:
                    bot.send_message(chat_id, err_txt, reply_to_message_id=message_id)
                return

            def _set_stage(st: str) -> None:
                nonlocal current_stage
                current_stage = st

            ok_sent, err_detail = _send_math_lesson_files(
                bot=bot,
                chat_id=chat_id,
                message_id=message_id,
                lesson_data=lesson_data,
                textbook_image_bytes=image_bytes,
                model_used=model_or_err,
                is_blank=False,
                stage_cb=_set_stage,
                full_res_img=full_res_img,
            )
            if not ok_sent:
                raise RuntimeError(err_detail or "Failed to generate or upload DOCX/PDF")

            elapsed_s = time.monotonic() - t_start
            if status_msg_id:
                _tg_edit_status_message(
                    bot,
                    chat_id,
                    status_msg_id,
                    f"✅ បានបង្កើតកិច្ចតែងការបង្រៀនគណិតវិទ្យារួចរាល់! (ប្រើពេល {elapsed_s:.1f}s)",
                )
        except BaseException as exc:
            err_msg = f"❌ មានបញ្ហានៅជំហាន [{current_stage}]: {type(exc).__name__}: {str(exc)[:200]}"
            print(f"[MathLesson Dispatch Error] {err_msg}")
            if status_msg_id:
                _tg_edit_status_message(bot, chat_id, status_msg_id, err_msg)
            else:
                try:
                    bot.send_message(chat_id, err_msg, reply_to_message_id=message_id)
                except Exception:
                    pass


def handle_math_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
) -> bool:
    if not data.startswith(MATH_CALLBACK_PREFIX):
        return False
    action = data[len(MATH_CALLBACK_PREFIX):].strip().lower()
    if action == "blank_template":
        bot.answer_callback_query(cq_id, text="📄 កំពុងបង្កើតគម្រូគណិតវិទ្យាទទេ (.docx + .pdf)...")
        with TypingIndicator(chat_id=chat_id, session=_HTTP_SESSION, bot=bot, interval_sec=4.0):
            prefs = get_user_science_prefs(chat_id)
            blank_data = get_blank_math_template_data(prefs)
            _send_math_lesson_files(
                bot=bot,
                chat_id=chat_id,
                message_id=message_id,
                lesson_data=blank_data,
                textbook_image_bytes=None,
                is_blank=True,
            )
        return True
    if action == "start":
        bot.answer_callback_query(cq_id, text="📐 បើកមុខងារកិច្ចតែងការបង្រៀនគណិតវិទ្យា")
        _send_math_prompt_menu(bot, chat_id, message_id)
        return True
    return False

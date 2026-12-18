"""
khmer_reading_engine.py - Exact Inquiry-Based Khmer Reading Lesson Plan Generator
----------------------------------------------------------------------------------
Generates official Cambodian Inquiry-Based Khmer Reading lesson plans
(កិច្ចតែងការបង្រៀនភាសាខ្មែរ — អំណាន តាមបែបរិះរក) for ALL grade levels (Grades 1–12)
from a textbook page photo (or text lesson topic), exporting BOTH Word (`.docx`)
and Khmer-shaped PDF (`.pdf`) directly in Telegram.

Shares battle-tested utilities from `science_lesson_engine.py` & `gemini_key_manager.py`:
- Continuous `TypingIndicator` (daemon `sendChatAction("typing")` every 4s)
- `clean_khmer_text`, `sanitize_khmer_filename`, `resolve_font_paths`
- `get_user_science_prefs` / `set_user_science_prefs` (shared school/teacher/duration settings)
- Shared HTTP Keep-Alive `_HTTP_SESSION`, Vision model ranking (`gemini-3.7-flash -> 3.6 -> 3.5 -> 3.5-lite`),
  `thinkingBudget: 0` + `safetySettings: BLOCK_NONE`, and parallel `.docx` / `.pdf` generation.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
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

try:
    import gemini_key_manager as _gkm
except Exception:
    _gkm = None  # type: ignore

import science_lesson_engine as _sci
from science_lesson_engine import (
    DEFAULT_SCHOOL_NAME,
    DEFAULT_TEACHER_CREDIT,
    GEMINI_API_BASE_V1BETA,
    GEMINI_VISION_TIMEOUT_SEC,
    TypingIndicator,
    _HTTP_SESSION,
    _KEY_MODEL_429_UNTIL,
    _MODEL_LOCK,
    _blacklist_model,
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
    _docx_set_run_font,
    _docx_set_table_borders,
    _extract_image_file_id,
    _extract_json_from_text,
    _format_bullet_line,
    _get_ordered_keys,
    _is_model_blacklisted,
    _load_json_file,
    _make_thumbnail_bytes,
    _optimize_image_for_vision,
    _parse_grade_number,
    _save_json_file,
    _short_hash,
    _temp_state_dir,
    _tg_edit_status_message,
    _tg_send_document_fast,
    _tg_send_status_message,
    _to_khmer_digits,
    clean_khmer_text,
    discover_active_vision_models,
    get_user_science_prefs,
    resolve_font_paths,
    safe_khmer_filename,
    sanitize_khmer_filename,
    set_user_science_prefs,
)


# ---------------------------------------------------------------------------
# Constants, Session/Dedup State & Command Patterns
# ---------------------------------------------------------------------------

KHMER_FORCE_REPLY_MARKER = "📖 កិច្ចតែងការបង្រៀនភាសាខ្មែរ — អំណាន (លំនាំរិះរក ១០០%)"
KHMER_CALLBACK_PREFIX = "khmer:"
KHMER_SESSION_TTL_SECONDS = 5 * 60
KHMER_DEDUP_TTL_SECONDS = 5 * 60

DEFAULT_KHMER_DATE_TEMPLATE = (
    "ថ្ងៃ ...... ខែ ...... ឆ្នាំ ...... ព.ស ...... ត្រូវនឹងថ្ងៃទី ... ខែ ... ឆ្នាំ ..."
)

_KHMER_CMD_RE = re.compile(r"^/(?:khmer|kh|omnan|reading)(?:@[A-Za-z0-9_]+)?(?:\s+([\s\S]*))?$", re.IGNORECASE)
_KHMER_SETUP_RE = re.compile(r"^/khmer_setup(?:@[A-Za-z0-9_]+)?(?:\s+([\s\S]*))?$", re.IGNORECASE)

_KH_DEDUP_LOCK = threading.Lock()
_KH_DEDUP_MEM: Dict[str, float] = {}

_SAFETY_BLOCK_NONE: List[Dict[str, str]] = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
]


def _sessions_file_path() -> str:
    return os.path.join(_temp_state_dir(), "khmer_reading_sessions.json")


def _dedup_file_path() -> str:
    return os.path.join(_temp_state_dir(), "khmer_reading_dedup.json")


def _claim_khmer_message_once(chat_id: int, message_id: Optional[int], update_id: Optional[int] = None) -> bool:
    """
    Deduplicates webhook retries for `(chat_id, message_id)` or `update_id`.
    Returns True if newly claimed, False if duplicate.
    """
    keys_to_check: List[str] = []
    if message_id:
        keys_to_check.append(f"msg:{chat_id}:{message_id}")
    if update_id:
        keys_to_check.append(f"upd:{update_id}")
    if not keys_to_check:
        return True

    now = time.time()
    with _KH_DEDUP_LOCK:
        for dk in [k for k, exp in list(_KH_DEDUP_MEM.items()) if exp <= now]:
            _KH_DEDUP_MEM.pop(dk, None)
        if any(k in _KH_DEDUP_MEM for k in keys_to_check):
            return False

        disk_map = _load_json_file(_dedup_file_path())
        disk_clean = {k: v for k, v in disk_map.items() if isinstance(v, (int, float)) and v > now}
        if any(k in disk_clean for k in keys_to_check):
            for k in keys_to_check:
                if k in disk_clean:
                    _KH_DEDUP_MEM[k] = float(disk_clean[k])
            return False

        exp = now + KHMER_DEDUP_TTL_SECONDS
        for k in keys_to_check:
            _KH_DEDUP_MEM[k] = exp
            disk_clean[k] = exp
        _save_json_file(_dedup_file_path(), disk_clean)
        return True


def set_khmer_session_active(chat_id: int, active: bool = True) -> None:
    sessions = _load_json_file(_sessions_file_path())
    now = time.time()
    sessions = {k: v for k, v in sessions.items() if isinstance(v, (int, float)) and v > now}
    if active:
        sessions[str(chat_id)] = now + KHMER_SESSION_TTL_SECONDS
        # Avoid colliding with any older /science prompt session in this chat
        try:
            _sci.set_science_session_active(chat_id, False)
        except Exception:
            pass
    else:
        sessions.pop(str(chat_id), None)
    _save_json_file(_sessions_file_path(), sessions)


def is_khmer_session_active(chat_id: int) -> bool:
    sessions = _load_json_file(_sessions_file_path())
    until = sessions.get(str(chat_id), 0)
    if not isinstance(until, (int, float)) or float(until) <= time.time():
        return False
    # Respect /science if user started a newer /science session afterwards
    try:
        sci_sessions = _load_json_file(_sci._sessions_file_path())
        sci_until = sci_sessions.get(str(chat_id), 0)
        if isinstance(sci_until, (int, float)) and float(sci_until) > float(until):
            return False
    except Exception:
        pass
    return True


# ---------------------------------------------------------------------------
# Command & Filename Helpers
# ---------------------------------------------------------------------------

def is_khmer_command(text: str) -> bool:
    return bool(_KHMER_CMD_RE.match((text or "").strip()))


def extract_khmer_command_args(text: str) -> str:
    m = _KHMER_CMD_RE.match((text or "").strip())
    return (m.group(1) or "").strip() if m else ""


def is_khmer_setup_command(text: str) -> bool:
    return bool(_KHMER_SETUP_RE.match((text or "").strip()))


def extract_khmer_setup_args(text: str) -> str:
    m = _KHMER_SETUP_RE.match((text or "").strip())
    return (m.group(1) or "").strip() if m else ""


def is_khmer_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    """Stateless ForceReply detection resilient to Vercel cold starts."""
    if not isinstance(reply_to_msg, dict):
        return False
    from_obj = reply_to_msg.get("from") or {}
    if not from_obj.get("is_bot"):
        return False
    replied_text = str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "")
    return KHMER_FORCE_REPLY_MARKER in replied_text


def build_khmer_filename(lesson_data: Dict[str, Any], ext: str = "docx", is_blank: bool = False) -> str:
    """
    Preserves ALL Khmer vowels & Coeng subscripts in filenames, e.g.:
    `កិច្ចតែងការបង្រៀន_ភាសាខ្មែរ_អំណាន_ថ្នាក់ទី៦.docx` & `.pdf`.
    """
    clean_ext = ext.lstrip(".").lower()
    if is_blank:
        stem = safe_khmer_filename("គម្រូទទេ_កិច្ចតែងការបង្រៀន_ភាសាខ្មែរ_អំណាន")
    else:
        raw_grade = str(lesson_data.get("grade_label") or "ថ្នាក់ទី៦").strip()
        compact_grade = re.sub(r"ថ្នាក់ទី\s+", "ថ្នាក់ទី", raw_grade)
        grade_part = safe_khmer_filename(compact_grade)
        stem = safe_khmer_filename(f"កិច្ចតែងការបង្រៀន_ភាសាខ្មែរ_អំណាន_{grade_part}")
    return f"{stem}.{clean_ext}"


# ---------------------------------------------------------------------------
# Sample & Blank Template Data (100% Exact Reference PDF Structure)
# ---------------------------------------------------------------------------

def get_grade6_reading_sample_data(user_prefs: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """
    Exact Grade 6 Khmer Reading sample matching the official demonstration PDF:
    មេរៀនទី១០៖ សេចក្តីថ្លៃថ្នូរ — អំណាន៖ « ក្តីស្រមៃ » (ទំព័រ១២៦).
    """
    prefs = user_prefs or {}
    return {
        "grade_label": "ថ្នាក់ទី ៦",
        "school_name": prefs.get("school_name") or "សាលាបឋមសិក្សា បាន្លួង",
        "teacher_credit": prefs.get("teacher_credit") or "បង្រៀនដោយអ្នកគ្រូ លី ស្រីនូ",
        "date_khmer": "ថ្ងៃ ព្រហស្បតិ៍ ១៤ កើត ខែភទ្របទ ឆ្នាំថោះ បញ្ចស័ក ព.ស ២៥៦៧ ត្រូវនឹងថ្ងៃទី ២៨ ខែ កញ្ញា ឆ្នាំ ២០២៣",
        "lesson_number": "មេរៀនទី១០",
        "lesson_theme": "សេចក្តីថ្លៃថ្នូរ",
        "reading_title": "អំណាន ៖ « ក្តីស្រមៃ »",
        "duration": prefs.get("default_duration") or "៤០ នាទី",
        "page_number": "១២៦",
        "reference": "សៀវភៅសិស្សភាសាខ្មែរថ្នាក់ទី ៦ ទំព័រទី១២៦",
        "passage_excerpt": "អត្ថបទទំព័រ១២៦ (ស៊ីថាជា..........នឿយហត់ឡើយ)",
        "objectives": {
            "knowledge": "សិស្សប្រាប់បានពីការពន្យល់ពាក្យ អានអត្ថបទតាមអក្ខរាវិរុទ្ធបានត្រឹមត្រូវតាមរយៈការណែនាំ និងសំណួរបំផុសរបស់គ្រូ\u00A0។",
            "skills": "សិស្សចេះពន្យល់ពាក្យ និងចេះអានអត្ថបទតាមអក្ខរាវិរុទ្ធបានត្រឹមត្រូវតាមរយៈការអានជាបុគ្គល ដៃគូ និងក្រុមតូច\u00A0។",
            "attitude": "បណ្តុះស្មារតីសិស្សឱ្យមានក្តីស្រមៃ ចេះស្រលាញ់ល្អ និងស្គាល់ពីតម្លៃរបស់ខ្លួន\u00A0។",
        },
        "materials": {
            "teacher": "សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ ប័ណ្ណសង្ខេបរឿងគំរូ..........\u00A0។",
            "student": "សៀវភៅសិស្ស សម្ភារៈសិក្សា ...",
            "method": "តាមបែបរិះរក",
        },
        "step2_review": {
            "prev_reading_title": "អំណាន រឿង បឹងយក្សឡោម",
            "review_q1": "តើអំណានយើងកាលពីថ្ងៃមុនរៀនពីអ្វី?",
            "review_a1": "អំណាន រឿង បឹងយក្សឡោម",
            "review_q2": "តើស្រះយក្សឡោមស្ថិតនៅក្នុងខេត្តណា?",
            "review_a2": "ស្រះយក្សឡោមស្ថិតនៅក្នុងខេត្តរតនគិរី",
            "bridge_q": "តើនៅពេលធំឡើងប្អូនចង់ប្រកបមុខរបរអ្វី?",
            "bridge_a": "គ្រូពេទ្យ គ្រូបង្រៀន ប៉ូលិស ទាហាន កសិករ..................",
        },
        "step3_reading": {
            "pic_obs_q1": "តើប្អូនឃើញអ្វីខ្លះនៅក្នុងរូបភាព?",
            "pic_obs_a1": "មានស្ត្រីពីរនាក់",
            "pic_obs_q2": "តើស្ត្រីនៅក្នុងរូបនេះកំពុងធ្វើអ្វី?",
            "pic_obs_content2": "ស្ត្រីទាំងពីរពិភាក្សាអំពីក្តីស្រមៃការងារនាពេលអនាគត",
            "pic_obs_a2": "ស្ត្រីក្នុងរូបកំពុងនិយាយគ្នា",
            "key_question": "ចូរប្អូនអានអត្ថបទនេះ តើមានពាក្យអ្វីខ្លះដែលប្អូនមិនចេះអាន និងមិនយល់ន័យ?",
            "vocab_list": [
                {
                    "word": "សមរម្យ",
                    "pos": "(កិ)",
                    "definition_full": "ដែលបែបត្រូវ ត្រូវទំនង មិនទាស់ភ្នែក\u00A0។",
                    "definition_short": "សមរម្យ (កិ) ដែល.......ទាស់ភ្នែក\u00A0។",
                },
                {
                    "word": "អនាគត",
                    "pos": "(ន)",
                    "definition_full": "ពេលខាងមុខ ឬកាលមិនទាន់មកដល់\u00A0។",
                    "definition_short": "អនាគត (ន) ពេល.......មកដល់\u00A0។",
                },
                {
                    "word": "អាណិត",
                    "pos": "(កិ)",
                    "definition_full": "នឹកអាសូរ មានករុណា អាណោច ចង់ជួយសង្គ្រោះ\u00A0។",
                    "definition_short": "អាណិត (កិ) នឹក.......សង្គ្រោះ\u00A0។",
                },
            ],
            "group_questions": "១. តើរឿងនេះមានតួអង្គណាខ្លះ?\n២. តើសុភាពមានបំណងដូចម្តេច?",
            "group_answers": "១. រឿងនេះមានតួអង្គ ស៊ីថា និង សុភាព\u00A0។\n២. សុភាពមានបំណងចង់ទៅធ្វើការនៅភ្នំពេញ\u00A0។",
        },
        "step5_homework": {
            "homework_question": "ហេតុអ្វីបានជាយើងត្រូវមានក្តីស្រមៃ?",
            "advice_content": "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង\u00A0។",
            "advice_teacher": "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
        },
    }


def get_blank_khmer_template_data(user_prefs: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Generates a clean blank Inquiry-Based Khmer Reading lesson plan template."""
    prefs = user_prefs or {}
    return {
        "grade_label": "ថ្នាក់ទី...",
        "school_name": prefs.get("school_name") or DEFAULT_SCHOOL_NAME,
        "teacher_credit": prefs.get("teacher_credit") or DEFAULT_TEACHER_CREDIT,
        "date_khmer": DEFAULT_KHMER_DATE_TEMPLATE,
        "lesson_number": "មេរៀនទី...",
        "lesson_theme": "..................................................",
        "reading_title": "អំណាន ៖ « .................................................. »",
        "duration": prefs.get("default_duration") or "៤០ នាទី",
        "page_number": "...",
        "reference": "សៀវភៅសិស្សភាសាខ្មែរថ្នាក់ទី... ទំព័រទី...",
        "passage_excerpt": "អត្ថបទទំព័រ... (................ ................)",
        "objectives": {
            "knowledge": "សិស្សប្រាប់បានពីការពន្យល់ពាក្យ អានអត្ថបទតាមអក្ខរាវិរុទ្ធបានត្រឹមត្រូវតាមរយៈការណែនាំ និងសំណួរបំផុសរបស់គ្រូ\u00A0។",
            "skills": "សិស្សចេះពន្យល់ពាក្យ និងចេះអានអត្ថបទតាមអក្ខរាវិរុទ្ធបានត្រឹមត្រូវតាមរយៈការអានជាបុគ្គល ដៃគូ និងក្រុមតូច\u00A0។",
            "attitude": "បណ្តុះស្មារតីសិស្សឱ្យ..................................................\u00A0។",
        },
        "materials": {
            "teacher": "សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ ប័ណ្ណសង្ខេបរឿងគំរូ..........\u00A0។",
            "student": "សៀវភៅសិស្ស សម្ភារៈសិក្សា ...",
            "method": "តាមបែបរិះរក",
        },
        "step2_review": {
            "prev_reading_title": "អំណាន ..................................................",
            "review_q1": "តើអំណានយើងកាលពីថ្ងៃមុនរៀនពីអ្វី?",
            "review_a1": "អំណាន ..................................................",
            "review_q2": "តើ..................................................?",
            "review_a2": "..................................................",
            "bridge_q": "តើ..................................................?",
            "bridge_a": "..................................................",
        },
        "step3_reading": {
            "pic_obs_q1": "តើប្អូនឃើញអ្វីខ្លះនៅក្នុងរូបភាព?",
            "pic_obs_a1": "..................................................",
            "pic_obs_q2": "តើមនុស្ស/តួអង្គនៅក្នុងរូបនេះកំពុងធ្វើអ្វី?",
            "pic_obs_content2": "..................................................",
            "pic_obs_a2": "..................................................",
            "key_question": "ចូរប្អូនអានអត្ថបទនេះ តើមានពាក្យអ្វីខ្លះដែលប្អូនមិនចេះអាន និងមិនយល់ន័យ?",
            "vocab_list": [
                {
                    "word": "ពាក្យទី១",
                    "pos": "(ន)",
                    "definition_full": "..................................................\u00A0។",
                    "definition_short": "ពាក្យទី១ (ន) ..........\u00A0។",
                },
                {
                    "word": "ពាក្យទី២",
                    "pos": "(កិ)",
                    "definition_full": "..................................................\u00A0។",
                    "definition_short": "ពាក្យទី២ (កិ) ..........\u00A0។",
                },
                {
                    "word": "ពាក្យទី៣",
                    "pos": "(គុ)",
                    "definition_full": "..................................................\u00A0។",
                    "definition_short": "ពាក្យទី៣ (គុ) ..........\u00A0។",
                },
            ],
            "group_questions": "១. តើ..................................................?\n២. តើ..................................................?",
            "group_answers": "១. ..................................................\u00A0។\n២. ..................................................\u00A0។",
        },
        "step5_homework": {
            "homework_question": "តើ..................................................?",
            "advice_content": "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង\u00A0។",
            "advice_teacher": "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
        },
    }


def _normalize_vocab_item(item: Any, idx: int) -> Optional[Dict[str, str]]:
    if not isinstance(item, dict):
        return None
    word = clean_khmer_text(item.get("word"), "")
    if not word:
        return None
    pos = clean_khmer_text(item.get("pos"), "(ន)")
    if not pos.startswith("("):
        pos = f"({pos})"
    def_full = clean_khmer_text(item.get("definition_full"), "មានន័យត្រឹមត្រូវតាមវចនានុក្រមខ្មែរ\u00A0។")
    def_short = clean_khmer_text(item.get("definition_short"), "")
    if not def_short:
        tokens = [t for t in def_full.replace("\u00A0។", "").split() if t]
        if len(tokens) >= 2:
            def_short = f"{word} {pos} {tokens[0]}.......{tokens[-1]}\u00A0។"
        else:
            def_short = f"{word} {pos} {def_full}"
    return {
        "word": word,
        "pos": pos,
        "definition_full": def_full,
        "definition_short": def_short,
    }


def _format_numbered_block(val: Any, default_str: str) -> str:
    if isinstance(val, list):
        lines = [clean_khmer_text(x, "") for x in val]
        joined = "\n".join(x for x in lines if x)
        return joined or default_str
    return clean_khmer_text(val, default_str)


def normalize_khmer_reading_data(
    raw: Dict[str, Any],
    user_prefs: Optional[Dict[str, str]] = None,
    hint_text: str = "",
) -> Dict[str, Any]:
    """
    Normalizes & validates Gemini JSON output for the 100%-exact Inquiry-Based Khmer Reading schema,
    enforcing consistent `page_number` across the entire document and MoEYS spelling hygiene.
    """
    prefs = user_prefs or {}
    base = get_blank_khmer_template_data(prefs)
    if not isinstance(raw, dict):
        return base

    hint = (hint_text or "").strip()
    hint_grade_match = re.search(r"ថ្នាក់ទី\s*([០-៩0-9]{1,2})", hint)
    hint_dur_match = re.search(r"([០-៩0-9]{2,3})\s*នាទី", hint)

    grade_label = clean_khmer_text(raw.get("grade_label"), "")
    if hint_grade_match:
        grade_label = f"ថ្នាក់ទី {_to_khmer_digits(hint_grade_match.group(1))}"
    if not grade_label:
        grade_label = "ថ្នាក់ទី ៦"
    elif not grade_label.startswith("ថ្នាក់"):
        grade_label = f"ថ្នាក់ទី {_to_khmer_digits(grade_label)}"
    else:
        grade_label = _to_khmer_digits(grade_label)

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

    lesson_number = _to_khmer_digits(clean_khmer_text(raw.get("lesson_number"), "មេរៀនទី១"))
    lesson_theme = clean_khmer_text(raw.get("lesson_theme"), "អំណានភាសាខ្មែរ")
    reading_title = clean_khmer_text(raw.get("reading_title"), f"អំណាន\u00A0៖ « {lesson_theme} »")
    if "អំណាន" not in reading_title:
        reading_title = f"អំណាន\u00A0៖ « {reading_title} »"

    date_khmer = clean_khmer_text(raw.get("date_khmer"), DEFAULT_KHMER_DATE_TEMPLATE)

    # Consistent `page_number` across reference & all `passage_excerpt` occurrences!
    raw_page = _to_khmer_digits(clean_khmer_text(raw.get("page_number"), ""))
    if not raw_page:
        ref_try = _to_khmer_digits(str(raw.get("reference") or ""))
        pm = re.search(r"ទំព័រ(?:ទី)?\s*([០-៩]+)", ref_try)
        raw_page = pm.group(1) if pm else "..."
    page_number = raw_page.lstrip("ទំព័រទី").strip() or "..."

    reference = clean_khmer_text(raw.get("reference"), "")
    if not reference or ("..." in page_number and not reference):
        reference = f"សៀវភៅសិស្សភាសាខ្មែរ{grade_label} ទំព័រទី{page_number}"
    elif page_number != "...":
        reference = re.sub(r"ទំព័រ(?:ទី)?\s*[០-៩0-9]+", f"ទំព័រទី{page_number}", _to_khmer_digits(reference))

    passage_excerpt = clean_khmer_text(raw.get("passage_excerpt"), f"អត្ថបទទំព័រ{page_number} (..........)")
    if page_number != "...":
        passage_excerpt = re.sub(r"អត្ថបទទំព័រ\s*[០-៩0-9]+", f"អត្ថបទទំព័រ{page_number}", _to_khmer_digits(passage_excerpt))
        if "អត្ថបទទំព័រ" not in passage_excerpt:
            passage_excerpt = f"អត្ថបទទំព័រ{page_number} ({passage_excerpt})"

    obj_raw = raw.get("objectives") if isinstance(raw.get("objectives"), dict) else {}
    mat_raw = raw.get("materials") if isinstance(raw.get("materials"), dict) else {}
    s2_raw = raw.get("step2_review") if isinstance(raw.get("step2_review"), dict) else {}
    s3_raw = raw.get("step3_reading") if isinstance(raw.get("step3_reading"), dict) else {}
    s5_raw = raw.get("step5_homework") if isinstance(raw.get("step5_homework"), dict) else {}

    vocab_list: List[Dict[str, str]] = []
    raw_vocab = s3_raw.get("vocab_list")
    if isinstance(raw_vocab, list):
        for idx, item in enumerate(raw_vocab[:5]):
            norm_v = _normalize_vocab_item(item, idx)
            if norm_v:
                vocab_list.append(norm_v)
    if not vocab_list:
        vocab_list = base["step3_reading"]["vocab_list"]

    prev_title = clean_khmer_text(s2_raw.get("prev_reading_title"), base["step2_review"]["prev_reading_title"])
    rev_a1 = clean_khmer_text(s2_raw.get("review_a1"), prev_title)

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
        "lesson_number": lesson_number,
        "lesson_theme": lesson_theme,
        "reading_title": reading_title,
        "duration": duration,
        "page_number": page_number,
        "reference": reference,
        "passage_excerpt": passage_excerpt,
        "objectives": {
            "knowledge": clean_khmer_text(obj_raw.get("knowledge"), base["objectives"]["knowledge"]),
            "skills": clean_khmer_text(obj_raw.get("skills"), base["objectives"]["skills"]),
            "attitude": clean_khmer_text(obj_raw.get("attitude"), base["objectives"]["attitude"]),
        },
        "materials": {
            "teacher": clean_khmer_text(mat_raw.get("teacher"), base["materials"]["teacher"]),
            "student": clean_khmer_text(mat_raw.get("student"), base["materials"]["student"]),
            "method": "តាមបែបរិះរក",
        },
        "step2_review": {
            "prev_reading_title": prev_title,
            "review_q1": clean_khmer_text(s2_raw.get("review_q1"), "តើអំណានយើងកាលពីថ្ងៃមុនរៀនពីអ្វី?"),
            "review_a1": rev_a1,
            "review_q2": clean_khmer_text(s2_raw.get("review_q2"), base["step2_review"]["review_q2"]),
            "review_a2": clean_khmer_text(s2_raw.get("review_a2"), base["step2_review"]["review_a2"]),
            "bridge_q": clean_khmer_text(s2_raw.get("bridge_q"), base["step2_review"]["bridge_q"]),
            "bridge_a": clean_khmer_text(s2_raw.get("bridge_a"), base["step2_review"]["bridge_a"]),
        },
        "step3_reading": {
            "pic_obs_q1": clean_khmer_text(s3_raw.get("pic_obs_q1"), "តើប្អូនឃើញអ្វីខ្លះនៅក្នុងរូបភាព?"),
            "pic_obs_a1": clean_khmer_text(s3_raw.get("pic_obs_a1"), "សិស្សរៀបរាប់តាមរូបភាពជាក់ស្ដែង"),
            "pic_obs_q2": clean_khmer_text(s3_raw.get("pic_obs_q2"), "តើមនុស្ស/តួអង្គនៅក្នុងរូបនេះកំពុងធ្វើអ្វី?"),
            "pic_obs_content2": clean_khmer_text(s3_raw.get("pic_obs_content2"), "សកម្មភាពសំខាន់ក្នុងរូបភាពមេរៀន"),
            "pic_obs_a2": clean_khmer_text(s3_raw.get("pic_obs_a2"), "កំពុងអនុវត្តសកម្មភាពក្នុងរូបភាព"),
            "key_question": clean_khmer_text(
                s3_raw.get("key_question"),
                "ចូរប្អូនអានអត្ថបទនេះ តើមានពាក្យអ្វីខ្លះដែលប្អូនមិនចេះអាន និងមិនយល់ន័យ?",
            ),
            "vocab_list": vocab_list,
            "group_questions": _format_numbered_block(s3_raw.get("group_questions"), base["step3_reading"]["group_questions"]),
            "group_answers": _format_numbered_block(s3_raw.get("group_answers"), base["step3_reading"]["group_answers"]),
        },
        "step5_homework": {
            "homework_question": clean_khmer_text(s5_raw.get("homework_question"), base["step5_homework"]["homework_question"]),
            "advice_content": clean_khmer_text(
                s5_raw.get("advice_content"),
                "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង\u00A0។",
            ),
            "advice_teacher": advice_teacher,
        },
    }


# ---------------------------------------------------------------------------
# Gemini Vision Prompt & Analyzer (`gemini-3.7-flash -> 3.6 -> 3.5 -> lite`)
# ---------------------------------------------------------------------------

KHMER_READING_VISION_PROMPT = """អ្នកគឺជាគ្រូជំនាញគរុកោសល្យភាសាខ្មែរ (អំណាន) នៃក្រសួងអប់រំ យុវជន និងកីឡា កម្ពុជា។
សូមអានរូបភាពទំព័រសៀវភៅសិក្សាភាសាខ្មែរ (ផ្នែកអំណាន) ឬប្រធានបទអំណានដែលអ្នកប្រើផ្ដល់ជូន យ៉ាងល្អិតល្អន់ រួចបង្កើត «កិច្ចតែងការបង្រៀនភាសាខ្មែរ — អំណាន តាមបែបរិះរក (Inquiry-Based Khmer Reading Lesson Plan)» ជាទម្រង់ Strict JSON សុទ្ធ (ហាមដាក់ Markdown ឬអត្ថបទក្រៅ JSON និងហាមលាយអក្សរថៃដាច់ខាត)។

ច្បាប់ដាច់ខាត៖
1. **អក្ខរាវិរុទ្ធតាមវចនានុក្រមសម្ដេចជួនណាត ១០០%៖** ត្រូវពិនិត្យពាក្យនីមួយៗឱ្យត្រឹមត្រូវឥតខ្ចោះ ឧ. `សម្ភារឧបទ្ទេស`, `ក្តីស្រមៃ`, `អក្ខរាវិរុទ្ធ`, `សណ្តាប់ធ្នាប់`, `រំឭក`, `បណ្តាំផ្ញើ`, `ទាហាន`, `វិជ្ជាសម្បទា`, `បំណិនសម្បទា`, `ចរិយាសម្បទា`, `សេចក្តីថ្លៃថ្នូរ`។
2. **លេខទំព័រដូចគ្នា ១០០% គ្រប់កន្លែង៖** ត្រូវអាន `page_number` ជាលេខខ្មែរពិតប្រាកដពីរូបភាព (ឧ. `១២៦`) ហើយប្រើលេខទំព័រដដែលនោះទាំងក្នុង `reference` និង `passage_excerpt` (ហាមសរសេរច្រឡំដូច `ទំព័រ១២៦` ទៅ `ទំព័រ២១` ដាច់ខាត)។
3. **`vocab_list` (៣ ទៅ ៥ ពាក្យ)៖** ដកស្រង់ពាក្យពិបាកពិតប្រាកដចេញពីអត្ថបទអំណានក្នុងរូបភាព ដោយពាក្យនីមួយៗមាន `word`, `pos` (`(ន)`, `(កិ)`, `(គុ)`, `(កិ.វិ)`), `definition_full` (ពន្យល់ពេញតាមវចនានុក្រមខ្មែរ) និង `definition_short` (ទម្រង់កាត់សម្រាប់សិស្សសរសេរ ឧ. `សមរម្យ (កិ) ដែល.......ទាស់ភ្នែក ។`)។
4. **`group_questions` & `group_answers`:** បង្កើតសំណួរយល់ដឹងអត្ថបទ ២ ទៅ ៣ សំណួរ (`១. ...?\\n២. ...?`) ផ្អែកលើខ្លឹមសារពិតក្នុងអត្ថបទអំណាន ភ្ជាប់ចម្លើយត្រឹមត្រូវ (`១. ... ។\\n២. ... ។`)។
5. ប្រើលេខខ្មែរ `០១២៣៤៥៦៧៨៩` ជានិច្ច; `materials.method` ត្រូវតែជា `"តាមបែបរិះរក"`; កាលបរិច្ឆេទលំនាំដើមគឺ `"ថ្ងៃ ...... ខែ ...... ឆ្នាំ ...... ព.ស ...... ត្រូវនឹងថ្ងៃទី ... ខែ ... ឆ្នាំ ..."`។

ត្រូវបញ្ជូនត្រឡប់តែ JSON តាម Schema ខាងក្រោមនេះគត់៖
{
  "grade_label": "ថ្នាក់ទី ៦",
  "date_khmer": "ថ្ងៃ ...... ខែ ...... ឆ្នាំ ...... ព.ស ...... ត្រូវនឹងថ្ងៃទី ... ខែ ... ឆ្នាំ ...",
  "lesson_number": "មេរៀនទី១០",
  "lesson_theme": "ចំណងជើងមេរៀនធំ (ឧ. សេចក្តីថ្លៃថ្នូរ)",
  "reading_title": "អំណាន ៖ « ចំណងជើងអំណាន »",
  "duration": "៤០ នាទី (បឋម) ឬ ៥០ នាទី (មធ្យម)",
  "page_number": "១២៦",
  "reference": "សៀវភៅសិស្សភាសាខ្មែរថ្នាក់ទី ៦ ទំព័រទី១២៦",
  "passage_excerpt": "អត្ថបទទំព័រ១២៦ (ពាក្យដើម..........ពាក្យចុងអត្ថបទ)",
  "objectives": {
    "knowledge": "សិស្សប្រាប់បានពីការពន្យល់ពាក្យ អានអត្ថបទតាមអក្ខរាវិរុទ្ធបានត្រឹមត្រូវតាមរយៈការណែនាំ និងសំណួរបំផុសរបស់គ្រូ ។",
    "skills": "សិស្សចេះពន្យល់ពាក្យ និងចេះអានអត្ថបទតាមអក្ខរាវិរុទ្ធបានត្រឹមត្រូវតាមរយៈការអានជាបុគ្គល ដៃគូ និងក្រុមតូច ។",
    "attitude": "បណ្តុះស្មារតីសិស្សឱ្យ... (ចំតម្លៃអប់រំនៃអត្ថបទ) ។"
  },
  "materials": {
    "teacher": "សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ ប័ណ្ណសង្ខេបរឿងគំរូ..........។",
    "student": "សៀវភៅសិស្ស សម្ភារៈសិក្សា ...",
    "method": "តាមបែបរិះរក"
  },
  "step2_review": {
    "prev_reading_title": "អំណាន រឿង ...",
    "review_q1": "តើអំណានយើងកាលពីថ្ងៃមុនរៀនពីអ្វី?",
    "review_a1": "អំណាន រឿង ...",
    "review_q2": "សំណួររំឭកទី២ ពីអំណានមុន?",
    "review_a2": "ចម្លើយរំឭកទី២",
    "bridge_q": "សំណួរទំនាក់ទំនងចូលមេរៀនអំណានថ្មី?",
    "bridge_a": "ចម្លើយទំនាក់ទំនងមេរៀនថ្មី"
  },
  "step3_reading": {
    "pic_obs_q1": "តើប្អូនឃើញអ្វីខ្លះនៅក្នុងរូបភាព?",
    "pic_obs_a1": "អ្វីដែលឃើញក្នុងរូបភាពពិត",
    "pic_obs_q2": "សំណួរទី២ ពីសកម្មភាពក្នុងរូបភាព?",
    "pic_obs_content2": "ខ្លឹមសារសង្ខេបនៃសកម្មភាពក្នុងរូបភាព",
    "pic_obs_a2": "ចម្លើយសិស្សពីសកម្មភាពក្នុងរូបភាព",
    "key_question": "ចូរប្អូនអានអត្ថបទនេះ តើមានពាក្យអ្វីខ្លះដែលប្អូនមិនចេះអាន និងមិនយល់ន័យ?",
    "vocab_list": [
      {
        "word": "ពាក្យពិបាក",
        "pos": "(ន)",
        "definition_full": "ការពន្យល់ន័យពេញលេញត្រឹមត្រូវតាមវចនានុក្រម ។",
        "definition_short": "ពាក្យពិបាក (ន) ពាក្យដើម.......ពាក្យចុង ។"
      }
    ],
    "group_questions": "១. សំណួរយល់ដឹងទី១?\n២. សំណួរយល់ដឹងទី២?",
    "group_answers": "១. ចម្លើយត្រឹមត្រូវទី១ ។\n២. ចម្លើយត្រឹមត្រូវទី២ ។"
  },
  "step5_homework": {
    "homework_question": "សំណួរគិតពិចារណាពីតម្លៃអប់រំនៃអំណាន?",
    "advice_content": "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង ។",
    "advice_teacher": "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ"
  }
}"""


def analyze_khmer_reading_with_gemini(
    image_bytes: Optional[bytes] = None,
    hint_text: str = "",
    user_prefs: Optional[Dict[str, str]] = None,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Analyzes a Khmer Reading textbook page via Gemini Vision REST API with:
    - Model ranking `gemini-3.7-flash -> 3.6-flash -> 3.5-flash -> 3.5-flash-lite`
    - `thinkingBudget: 0` + `safetySettings: BLOCK_NONE` + `responseMimeType: application/json`
    - Shared HTTP Keep-Alive session & multi-key 429 cooldown rotation.
    """
    keys = _get_ordered_keys()
    if not keys:
        return None, "មិនទាន់បានកំណត់ GEMINI_API_KEY ទេ។"

    models_to_try = list(discover_active_vision_models(keys, force=False))
    parts: List[Dict[str, Any]] = []
    if image_bytes:
        opt_bytes, mime = _optimize_image_for_vision(image_bytes, max_side=1280)
        parts.append({
            "inline_data": {
                "mime_type": mime,
                "data": base64.b64encode(opt_bytes).decode("ascii"),
            }
        })

    user_note = f"\n\nព័ត៌មានបន្ថែមពីគ្រូ៖ {hint_text.strip()}" if (hint_text or "").strip() else ""
    parts.append({"text": KHMER_READING_VISION_PROMPT + user_note})

    last_err = ""
    did_rediscover = False
    idx = 0
    while idx < len(models_to_try):
        model_name = models_to_try[idx]
        idx += 1
        if _is_model_blacklisted(model_name):
            continue

        gen_cfg: Dict[str, Any] = {
            "temperature": 0.2,
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        }
        if "2.0" in model_name.lower():
            gen_cfg.pop("thinkingConfig", None)

        now = time.time()
        for key in keys:
            kh = _short_hash(key)
            with _MODEL_LOCK:
                if _KEY_MODEL_429_UNTIL.get((kh, model_name), 0.0) > now:
                    continue
            url = f"{GEMINI_API_BASE_V1BETA}/models/{model_name}:generateContent?key={key}"
            headers = {
                "Content-Type": "application/json; charset=utf-8",
                "x-goog-api-key": key,
            }
            payload: Dict[str, Any] = {
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": dict(gen_cfg),
                "safetySettings": _SAFETY_BLOCK_NONE,
            }
            try:
                resp = _HTTP_SESSION.post(url, json=payload, headers=headers, timeout=GEMINI_VISION_TIMEOUT_SEC)
                if resp.status_code == 400 and "thinkingConfig" in payload["generationConfig"]:
                    payload["generationConfig"].pop("thinkingConfig", None)
                    resp = _HTTP_SESSION.post(url, json=payload, headers=headers, timeout=GEMINI_VISION_TIMEOUT_SEC)
                if resp.status_code == 400 and "responseMimeType" in payload["generationConfig"]:
                    payload["generationConfig"].pop("responseMimeType", None)
                    resp = _HTTP_SESSION.post(url, json=payload, headers=headers, timeout=GEMINI_VISION_TIMEOUT_SEC)

                if resp.status_code == 200:
                    cands = (resp.json() or {}).get("candidates") or []
                    if cands:
                        out_parts = (cands[0].get("content") or {}).get("parts") or []
                        raw_txt = "".join(
                            p.get("text", "")
                            for p in out_parts
                            if isinstance(p, dict) and p.get("text") and not p.get("thought")
                        ).strip()
                        parsed = _extract_json_from_text(raw_txt)
                        if parsed:
                            return normalize_khmer_reading_data(parsed, user_prefs=user_prefs, hint_text=hint_text), model_name
                    last_err = f"{model_name}: Empty/invalid JSON output"
                    continue

                if resp.status_code == 404:
                    _blacklist_model(model_name)
                    if not did_rediscover:
                        did_rediscover = True
                        for dm in discover_active_vision_models(keys, force=True):
                            if dm not in models_to_try and not _is_model_blacklisted(dm):
                                models_to_try.append(dm)
                    break

                if resp.status_code == 429:
                    with _MODEL_LOCK:
                        _KEY_MODEL_429_UNTIL[(kh, model_name)] = time.time() + 90.0
                    last_err = f"{model_name}: HTTP 429"
                    continue

                if resp.status_code in (401, 403) and _gkm is not None:
                    _gkm.report_key_error(key, status_code=resp.status_code, error_text=resp.text or "")
                last_err = f"{model_name}: HTTP {resp.status_code}"
            except Exception as exc:
                last_err = f"{model_name}: {type(exc).__name__}: {exc}"
                continue

    return None, last_err or "មិនអាចភ្ជាប់ទៅ Gemini Vision បានទេ"


# ---------------------------------------------------------------------------
# Granular Row-by-Row Khmer Reading Table Builder (>= 25 Compact Rows!)
# ---------------------------------------------------------------------------

def _build_khmer_reading_table_rows(
    lesson_data: Dict[str, Any],
    textbook_thumb: Optional[bytes] = None,
) -> List[Dict[str, Any]]:
    """
    Constructs the granular row-by-row 3-column Inquiry-Based Khmer Reading table matching
    the exact reference PDF sequence across all 5 steps:
    - Step headings & subheadings use `keep_with_next=True`
    - Vocabulary explanations split 1 word per compact row so Page 1 & Page 2 pack tightly
      with ZERO large blank gaps.
    """
    d = lesson_data
    s2 = d["step2_review"]
    s3 = d["step3_reading"]
    s5 = d["step5_homework"]
    excerpt = clean_khmer_text(d["passage_excerpt"])

    def _T(text: str, align: str = "L", bold: bool = False, underline: bool = False, moul: bool = False) -> Dict[str, Any]:
        return {
            "text": clean_khmer_text(text),
            "align": align,
            "bold": bold,
            "underline": underline,
            "moul": moul,
        }

    def _B(text: str) -> List[Dict[str, Any]]:
        return [_T(_format_bullet_line(text), align="L")]

    rows: List[Dict[str, Any]] = []

    # --- ជំហានទី១ រដ្ឋបាលថ្នាក់ ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [_T("ជំហានទី១ រដ្ឋបាលថ្នាក់", align="C", underline=True, moul=True)],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ត្រួតពិនិត្យ វត្តមាន អនាម័យ សណ្តាប់ធ្នាប់"),
        "c1": [_T("វត្តមាន អនាម័យ សណ្តាប់ធ្នាប់", align="C")],
        "c2": _B("ប្រធានថ្នាក់រាយការណ៍"),
    })

    # --- ជំហានទី២ កែកិច្ចការចាស់ ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [_T("ជំហានទី២ កែកិច្ចការចាស់", align="C", underline=True, moul=True)],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សប្រមូលសៀវភៅដាក់កែ"),
        "c1": [_T("កិច្ចការផ្ទះ", align="C")],
        "c2": _B("ប្រមូលដាក់កែ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": True,
        "c0": [],
        "c1": [_T("រំឭកមេរៀនចាស់", align="C", bold=True, underline=True)],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s2["review_q1"]),
        "c1": [_T(s2["review_a1"], align="C")],
        "c2": _B(s2["review_a1"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s2["review_q2"]),
        "c1": [_T(s2["review_a2"], align="C")],
        "c2": _B(s2["review_a2"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": True,
        "c0": [],
        "c1": [_T("ទំនាក់ទំនងមេរៀនថ្មី", align="C", bold=True, underline=True)],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s2["bridge_q"]),
        "c1": [_T(s2["bridge_a"], align="C")],
        "c2": _B(s2["bridge_a"]),
    })

    # --- ជំហានទី៣ មេរៀនថ្មី ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [
            _T("ជំហានទី៣ មេរៀនថ្មី", align="C", underline=True, moul=True),
            _T(f"{d['lesson_number']}\u00A0៖ {d['lesson_theme']}", align="C", bold=True, underline=True),
            _T(d["reading_title"], align="C", bold=True),
        ],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": [
            _T(_format_bullet_line("សរសេរចំណងជើងដាក់លើក្តារខៀន និងឱ្យសិស្សអានចំណងជើងមេរៀន"), align="L"),
            _T(_format_bullet_line("គ្រូបង្ហាញវត្ថុបំណង និងអានវត្ថុបំណង"), align="L"),
        ],
        "c1": [_T("បិទវត្ថុបំណងលើក្តារខៀន", align="C")],
        "c2": [
            _T(_format_bullet_line("សង្កេតដោយយកចិត្តទុកដាក់ និងអាន"), align="L"),
            _T(_format_bullet_line("ស្តាប់"), align="L"),
        ],
    })
    img_center: List[Dict[str, Any]] = (
        [{"image_bytes": textbook_thumb}] if textbook_thumb else [_T("រូបភាពក្នុងទំព័រមេរៀន", align="C")]
    )
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("បង្ហាញរូបភាពឱ្យសិស្សសង្កេត"),
        "c1": img_center,
        "c2": _B("សង្កេតរូបភាព"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s3["pic_obs_q1"]),
        "c1": [],
        "c2": _B(s3["pic_obs_a1"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s3["pic_obs_q2"]),
        "c1": [_T(s3["pic_obs_content2"], align="C")],
        "c2": _B(s3["pic_obs_a2"]),
    })

    # Merged Key Question Banner (`keep_with_next=True`)
    rows.append({
        "kind": "banner",
        "step_start": True,
        "keep_with_next": True,
        "title": "សំណួរគន្លឹះ\u00A0៖",
        "subtitle": clean_khmer_text(s3["key_question"]),
    })

    # Silent Reading #1
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("គ្រូឱ្យសិស្សអានអត្ថបទស្ងាត់លើកទី១"),
        "c1": [_T(excerpt, align="C")],
        "c2": _B("អានស្ងាត់"),
    })

    # Vocabulary Explanation Header + Granular 1-word-per-row entries
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": True,
        "c0": _B("ឱ្យសិស្សសរសេរពាក្យពិបាកដាក់លើក្តារខៀន និងពន្យល់ពាក្យជាមួយគ្រូ"),
        "c1": [_T("ការពន្យល់ពាក្យពិបាក", align="C", bold=True, underline=True)],
        "c2": _B("សរសេរ និងពន្យល់ជាមួយគ្រូ"),
    })
    for v in s3["vocab_list"]:
        full_entry = f"➢ {v['word']} {v['pos']} {v['definition_full']}"
        rows.append({
            "kind": "3col",
            "step_start": False,
            "keep_with_next": False,
            "c0": [],
            "c1": [_T(full_entry, align="L")],
            "c2": [_T(v["definition_short"], align="L")],
        })

    # Silent Reading #2 (exact same page_number in passage_excerpt!)
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សអានអត្ថបទស្ងាត់លើកទី២"),
        "c1": [_T(excerpt, align="C")],
        "c2": _B("អានស្ងាត់"),
    })

    # 4 Groups & Reading Comprehension Q&A
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": [
            _T(_format_bullet_line("គ្រូចែកសិស្សជាបួនក្រុម និងចែកផ្ទាំងសំណួរដល់ក្រុមសិស្ស"), align="L"),
            _T(s3["group_questions"], align="L"),
        ],
        "c1": [
            _T("ចម្លើយ", align="C", bold=True, underline=True),
            _T(s3["group_answers"], align="L"),
        ],
        "c2": _B("ចូលក្រុមពិភាក្សា"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": True,
        "c0": [],
        "c1": [_T("ចម្លើយក្រុមសិស្ស", align="C", bold=True, underline=True)],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យក្រុមសិស្សឡើងបិទចម្លើយ និងអានលើក្តារខៀន"),
        "c1": [_T(s3["group_answers"], align="L")],
        "c2": _B("បិទចម្លើយ និងអាន"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": [
            _T(_format_bullet_line("គ្រូសំយោគចម្លើយក្រុមសិស្ស"), align="L"),
            _T(_format_bullet_line("ឱ្យសិស្សអានអត្ថបទឮ ២ ឬ ៣ នាក់"), align="L"),
        ],
        "c1": [_T(excerpt, align="C")],
        "c2": [
            _T(_format_bullet_line("ស្តាប់តាមការណែនាំរបស់គ្រូ"), align="L"),
            _T(_format_bullet_line("អានឮ"), align="L"),
        ],
    })

    # --- ជំហានទី៤ ពង្រឹងពុទ្ធិ ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [_T("ជំហានទី៤ ពង្រឹងពុទ្ធិ", align="C", underline=True, moul=True)],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("គ្រូនាំសិស្សលេងល្បែង"),
        "c1": [_T("លេងល្បែងជាមួយគ្រូ", align="C")],
        "c2": _B("លេងល្បែងជាមួយគ្រូ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សអានបណ្តាក់គ្នា"),
        "c1": [_T(excerpt, align="C")],
        "c2": _B("អានបណ្តាក់គ្នា"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សអានប្រណាំងគ្នា"),
        "c1": [_T(excerpt, align="C")],
        "c2": _B("អានប្រណាំងគ្នា"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សកត់មេរៀន"),
        "c1": [_T("ពន្យល់ពាក្យពិបាក និងសង្ខេបខ្លឹមសារមេរៀន", align="C")],
        "c2": _B("សិស្សកត់មេរៀន"),
    })

    # --- ជំហានទី៥ កិច្ចការផ្ទះ ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [_T("ជំហានទី៥ កិច្ចការផ្ទះ", align="C", underline=True, moul=True)],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("គ្រូដាក់កិច្ចការផ្ទះឱ្យសិស្សធ្វើ"),
        "c1": [_T(s5["homework_question"], align="C")],
        "c2": _B("កត់ត្រា"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": True,
        "c0": [],
        "c1": [_T("បណ្តាំផ្ញើ", align="C", bold=True, underline=True)],
        "c2": [],
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": [],
        "c1": [_T(s5["advice_content"], align="C")],
        "c2": _B("បាទ/ចាស!"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s5["advice_teacher"]),
        "c1": [],
        "c2": _B("ស្តាប់ និងចងចាំ"),
    })

    return rows


# ---------------------------------------------------------------------------
# Word (.docx) Generator — Exact Khmer Reading Layout
# ---------------------------------------------------------------------------

def generate_khmer_reading_docx(
    lesson_data: Dict[str, Any],
    output_path: Optional[str] = None,
    textbook_image_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Generates an official A4 Word (`.docx`) Inquiry-Based Khmer Reading Lesson Plan matching
    the demonstration PDF 100%, with granular row-by-row 3-column layout, repeating header row,
    `keep_with_next` headings, `w:cantSplit` compact rows, and genuine Khmer OS fonts.
    """
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Mm, Pt

    d = lesson_data
    obj = d["objectives"]
    mat = d["materials"]

    doc = Document()
    section = doc.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Inches(0.62)
    section.bottom_margin = Inches(0.55)
    section.left_margin = Inches(0.55)
    section.right_margin = Inches(0.55)
    section.header_distance = Inches(0.22)
    section.footer_distance = Inches(0.22)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Khmer OS Battambang"
    normal_style.font.size = Pt(9.8)

    # Running Header (exact match: `កិច្ចតែងការបង្រៀនភាសាខ្មែរថ្នាក់ទី ...` + School Name, no underline border)
    header = section.header
    if header.paragraphs:
        header.paragraphs[0]._element.getparent().remove(header.paragraphs[0]._element)
    htbl = header.add_table(rows=1, cols=2, width=Inches(7.16))
    htbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    htbl.autofit = False
    _docx_remove_table_borders(htbl)

    hc0, hc1 = htbl.rows[0].cells[0], htbl.rows[0].cells[1]
    hc0.width = Inches(4.46)
    hc1.width = Inches(2.70)
    _docx_set_cell_margins(hc0, top=0, bottom=24, left=0, right=40)
    _docx_set_cell_margins(hc1, top=0, bottom=24, left=40, right=0)

    hp0 = hc0.paragraphs[0]
    hp0.alignment = WD_ALIGN_PARAGRAPH.LEFT
    hp0.paragraph_format.space_after = Pt(0)
    _docx_set_run_font(hp0.add_run(f"កិច្ចតែងការបង្រៀនភាសាខ្មែរ{d['grade_label']}"), "Khmer OS Moul Light", 11.0)

    hp1 = hc1.paragraphs[0]
    hp1.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hp1.paragraph_format.space_after = Pt(0)
    _docx_set_run_font(hp1.add_run(d["school_name"]), "Khmer OS Moul Light", 11.0)

    # Running Footer (Teacher Credit + Arabic Page Number)
    footer = section.footer
    if footer.paragraphs:
        footer.paragraphs[0]._element.getparent().remove(footer.paragraphs[0]._element)
    ftbl = footer.add_table(rows=1, cols=2, width=Inches(7.16))
    ftbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    ftbl.autofit = False
    _docx_remove_table_borders(ftbl)
    fc0, fc1 = ftbl.rows[0].cells[0], ftbl.rows[0].cells[1]
    fc0.width = Inches(5.96)
    fc1.width = Inches(1.20)
    _docx_set_cell_margins(fc0, top=18, bottom=0, left=0, right=20)
    _docx_set_cell_margins(fc1, top=18, bottom=0, left=20, right=0)

    fp0 = fc0.paragraphs[0]
    fp0.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fp0.paragraph_format.space_after = Pt(0)
    _docx_set_run_font(fp0.add_run(d["teacher_credit"]), "Khmer OS Moul Light", 10.5)

    fp1 = fc1.paragraphs[0]
    fp1.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    fp1.paragraph_format.space_after = Pt(0)
    _docx_add_page_number_field(fp1, font_name="Khmer OS Battambang", size_pt=10.5)

    # Main Title
    _docx_add_p(
        doc,
        "កិច្ចតែងការបង្រៀន",
        font_name="Khmer OS Moul Light",
        size_pt=12.0,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=0.0,
        space_after=3.0,
    )

    # Metadata Block
    _docx_add_kv_rows(
        doc,
        [
            ("❖ កាលបរិច្ឆេទ", d["date_khmer"]),
            (f"❖ {d['lesson_number']}", d["lesson_theme"]),
            ("❖ ចំណងជើងមេរៀន", d["reading_title"]),
            ("❖ រយៈពេល", d["duration"]),
            ("❖ ឯកសារយោង", d["reference"]),
        ],
        col_widths_in=(1.62, 0.22, 5.22),
        indent_in=0.10,
        size_pt=9.8,
    )

    # 1. វត្ថុបំណង
    _docx_add_p(doc, "1. វត្ថុបំណង", size_pt=10.2, bold=True, space_before=3.0, space_after=1.0, keep_with_next=True)
    _docx_add_kv_rows(
        doc,
        [
            ("➢ វិជ្ជាសម្បទា", obj["knowledge"]),
            ("➢ បំណិនសម្បទា", obj["skills"]),
            ("➢ ចរិយាសម្បទា", obj["attitude"]),
        ],
        col_widths_in=(1.40, 0.22, 5.24),
        indent_in=0.28,
        size_pt=9.8,
    )

    # 2. សម្ភារឧបទ្ទេស
    _docx_add_p(doc, "2. សម្ភារឧបទ្ទេស", size_pt=10.2, bold=True, space_before=3.0, space_after=1.0, keep_with_next=True)
    _docx_add_kv_rows(
        doc,
        [
            ("➢ ចំពោះគ្រូ", mat["teacher"]),
            ("➢ ចំពោះសិស្ស", mat["student"]),
            ("➢ វិធីសាស្ត្របង្រៀន", mat["method"]),
        ],
        col_widths_in=(1.40, 0.22, 5.24),
        indent_in=0.28,
        size_pt=9.8,
    )

    # 3. ដំណើរការបង្រៀន
    _docx_add_p(doc, "3. ដំណើរការបង្រៀន", size_pt=10.2, bold=True, space_before=3.0, space_after=2.0, keep_with_next=True)

    # 3-Column Table (28% | 44% | 28% = 2.00" | 3.16" | 2.00" = 7.16")
    col_w = (2.00, 3.16, 2.00)
    tbl = doc.add_table(rows=1, cols=3)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _docx_set_table_borders(tbl, color="222222", sz="6")

    # Repeating Table Header Row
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

    thumb = _make_thumbnail_bytes(textbook_image_bytes) if textbook_image_bytes else None
    spec_rows = _build_khmer_reading_table_rows(d, textbook_thumb=thumb)

    def _render_blocks_into_cell(cell: Any, blocks: List[Dict[str, Any]], keep_next: bool) -> None:
        if not blocks:
            _docx_add_p(cell, "", size_pt=4.0, space_before=0.0, space_after=0.0, keep_with_next=keep_next)
            return
        for b_idx, blk in enumerate(blocks):
            if "image_bytes" in blk:
                p_img = cell.add_paragraph()
                p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p_img.paragraph_format.space_before = Pt(1)
                p_img.paragraph_format.space_after = Pt(1)
                p_img.paragraph_format.keep_with_next = keep_next
                p_img.add_run().add_picture(io.BytesIO(blk["image_bytes"]), width=Inches(1.75))
                continue
            font_nm = "Khmer OS Moul Light" if blk.get("moul") else "Khmer OS Battambang"
            sz = 9.4 if blk.get("moul") else 9.6
            al = WD_ALIGN_PARAGRAPH.CENTER if blk.get("align") == "C" else WD_ALIGN_PARAGRAPH.LEFT
            is_last = (b_idx == len(blocks) - 1)
            _docx_add_p(
                cell,
                blk["text"],
                font_name=font_nm,
                size_pt=sz,
                bold=bool(blk.get("bold", False)),
                underline=bool(blk.get("underline", False)),
                align=al,
                space_before=0.0,
                space_after=0.0 if is_last else 2.0,
                line_spacing=1.12,
                keep_with_next=keep_next,
            )

    for rspec in spec_rows:
        row = tbl.add_row()
        _docx_set_row_cant_split(row)
        keep_next = bool(rspec.get("keep_with_next", False))
        step_start = bool(rspec.get("step_start", False))

        if rspec["kind"] == "banner":
            merged = row.cells[0].merge(row.cells[2])
            merged.width = Inches(sum(col_w))
            _docx_set_cell_shading(merged, "F8FAFC")
            _docx_set_cell_margins(merged, top=55, bottom=55, left=95, right=95)
            _docx_set_cell_top_border(merged, color="222222", sz="6")
            _docx_clear_first_p(merged)
            _docx_add_p(
                merged,
                rspec["title"],
                size_pt=9.8,
                bold=True,
                underline=True,
                align=WD_ALIGN_PARAGRAPH.CENTER,
                space_before=0.0,
                space_after=1.5,
                keep_with_next=True,
            )
            _docx_add_p(
                merged,
                rspec["subtitle"],
                size_pt=10.0,
                bold=True,
                align=WD_ALIGN_PARAGRAPH.CENTER,
                space_before=0.0,
                space_after=0.0,
                keep_with_next=True,
            )
            continue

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
# PDF (.pdf) Generator — Granular fpdf2 + uharfbuzz (Khmer Shaping)
# ---------------------------------------------------------------------------

def generate_khmer_reading_pdf(
    lesson_data: Dict[str, Any],
    output_path: Optional[str] = None,
    textbook_image_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Generates an A4 Khmer-shaped PDF matching the granular Word layout 100% using `fpdf2` +
    `uharfbuzz` (`pdf.set_text_shaping(True)`) and bundled `assets/fonts/` Khmer TTF fonts.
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
    TOP_M = 18.0
    BOTTOM_M = 16.0
    CONTENT_W = 210.0 - LEFT_M - RIGHT_M  # 182.0 mm
    COL_W = (CONTENT_W * 0.28, CONTENT_W * 0.44, CONTENT_W * 0.28)
    PAGE_BOTTOM_Y = 297.0 - BOTTOM_M

    class _KhmerReadingPDF(FPDF):
        def header(self) -> None:
            self.set_y(7.0)
            self.set_font("KhMoul", "", 10.5)
            self.set_text_color(15, 15, 15)
            self.set_x(LEFT_M)
            self.cell(CONTENT_W * 0.60, 6.2, f"កិច្ចតែងការបង្រៀនភាសាខ្មែរ{d['grade_label']}", align="L")
            self.cell(CONTENT_W * 0.40, 6.2, d["school_name"], align="R", new_x="LMARGIN", new_y="NEXT")
            self.set_draw_color(34, 34, 34)
            self.set_y(TOP_M)

        def footer(self) -> None:
            self.set_y(-12.5)
            self.set_font("KhMoul", "", 10.0)
            self.set_text_color(15, 15, 15)
            self.set_x(LEFT_M)
            self.cell(CONTENT_W * 0.85, 6.0, d["teacher_credit"], align="L")
            self.set_font("KhBat", "", 10.0)
            self.cell(CONTENT_W * 0.15, 6.0, str(self.page_no()), align="R")

    pdf = _KhmerReadingPDF(orientation="P", unit="mm", format="A4")
    pdf.set_margins(LEFT_M, TOP_M, RIGHT_M)
    pdf.set_auto_page_break(auto=False, margin=BOTTOM_M)
    pdf.set_text_shaping(True)

    pdf.add_font("KhBat", "", fonts["regular"])
    pdf.add_font("KhBat", "B", fonts["bold"] or fonts["regular"])
    pdf.add_font("KhMoul", "", fonts["moul"] or fonts["regular"])
    pdf.add_font("KhMoul", "B", fonts["moul_bold"] or fonts["moul"] or fonts["regular"])

    pdf.add_page()

    # Main Title
    pdf.set_font("KhMoul", "", 12.0)
    pdf.set_x(LEFT_M)
    pdf.cell(CONTENT_W, 7.0, "កិច្ចតែងការបង្រៀន", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(0.6)

    def _draw_kv_block(items: List[Tuple[str, str]], x_start: float, label_w: float, colon_w: float = 5.5, font_sz: float = 9.4) -> None:
        val_w = (LEFT_M + CONTENT_W) - (x_start + label_w + colon_w)
        line_h = 4.9
        pdf.set_font("KhBat", "", font_sz)
        for lbl, val in items:
            y0 = pdf.get_y()
            pdf.set_xy(x_start, y0)
            pdf.cell(label_w, line_h, lbl, align="L")
            pdf.set_xy(x_start + label_w, y0)
            pdf.cell(colon_w, line_h, "៖", align="C")
            pdf.set_xy(x_start + label_w + colon_w, y0)
            pdf.multi_cell(val_w, line_h, clean_khmer_text(val), align="L")
            pdf.set_y(max(y0 + line_h, pdf.get_y()) + 0.3)

    _draw_kv_block(
        [
            ("• កាលបរិច្ឆេទ", d["date_khmer"]),
            (f"• {d['lesson_number']}", d["lesson_theme"]),
            ("• ចំណងជើងមេរៀន", d["reading_title"]),
            ("• រយៈពេល", d["duration"]),
            ("• ឯកសារយោង", d["reference"]),
        ],
        x_start=LEFT_M + 2.0,
        label_w=38.0,
        font_sz=9.4,
    )

    pdf.ln(0.6)
    pdf.set_font("KhBat", "B", 9.8)
    pdf.set_x(LEFT_M + 5.0)
    pdf.cell(CONTENT_W - 5.0, 5.2, "1. វត្ថុបំណង", new_x="LMARGIN", new_y="NEXT")
    _draw_kv_block(
        [
            ("> វិជ្ជាសម្បទា", obj["knowledge"]),
            ("> បំណិនសម្បទា", obj["skills"]),
            ("> ចរិយាសម្បទា", obj["attitude"]),
        ],
        x_start=LEFT_M + 9.0,
        label_w=34.0,
        font_sz=9.3,
    )

    pdf.ln(0.5)
    pdf.set_font("KhBat", "B", 9.8)
    pdf.set_x(LEFT_M + 5.0)
    pdf.cell(CONTENT_W - 5.0, 5.2, "2. សម្ភារឧបទ្ទេស", new_x="LMARGIN", new_y="NEXT")
    _draw_kv_block(
        [
            ("> ចំពោះគ្រូ", mat["teacher"]),
            ("> ចំពោះសិស្ស", mat["student"]),
            ("> វិធីសាស្ត្របង្រៀន", mat["method"]),
        ],
        x_start=LEFT_M + 9.0,
        label_w=34.0,
        font_sz=9.3,
    )

    pdf.ln(0.6)
    pdf.set_font("KhBat", "B", 9.8)
    pdf.set_x(LEFT_M + 5.0)
    pdf.cell(CONTENT_W - 5.0, 5.4, "3. ដំណើរការបង្រៀន", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(0.4)

    PAD_X = 1.8
    PAD_Y = 1.15
    BLOCK_GAP = 0.65

    def _pdf_font_spec(blk: Dict[str, Any]) -> Tuple[str, str, float, float]:
        if blk.get("moul"):
            st = "U" if blk.get("underline") else ""
            return "KhMoul", st, 8.8, 4.7
        st = ("B" if blk.get("bold") else "") + ("U" if blk.get("underline") else "")
        return "KhBat", st, 8.8, 4.35

    def _img_size_mm(img_bytes: bytes, max_w_mm: float = 40.0, max_h_mm: float = 20.0) -> Tuple[float, float]:
        try:
            from PIL import Image
            ti = Image.open(io.BytesIO(img_bytes))
            aspect = ti.height / float(max(1, ti.width))
            w = max_w_mm
            h = w * aspect
            if h > max_h_mm:
                h = max_h_mm
                w = h / max(0.05, aspect)
            return w, h
        except Exception:
            return 34.0, 18.0

    def _measure_blocks(blocks: List[Dict[str, Any]], cell_w: float) -> float:
        if not blocks:
            return 2 * PAD_Y + 2.0
        inner_w = max(8.0, cell_w - 2 * PAD_X)
        h = PAD_Y
        for idx_b, blk in enumerate(blocks):
            if "image_bytes" in blk:
                _, ih = _img_size_mm(blk["image_bytes"], max_w_mm=min(inner_w, 42.0), max_h_mm=20.0)
                h += ih
            else:
                fam, st, sz, lh = _pdf_font_spec(blk)
                pdf.set_font(fam, st, sz)
                lines = pdf.multi_cell(inner_w, lh, blk["text"], dry_run=True, output="LINES")
                h += max(1, len(lines)) * lh
            if idx_b < len(blocks) - 1:
                h += BLOCK_GAP
        return h + PAD_Y

    def _measure_row(rspec: Dict[str, Any]) -> float:
        if rspec["kind"] == "banner":
            blks = [
                {"text": rspec["title"], "bold": True, "underline": True},
                {"text": rspec["subtitle"], "bold": True},
            ]
            return max(_measure_blocks(blks, CONTENT_W), 9.5)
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
            if "image_bytes" in blk:
                iw, ih = _img_size_mm(blk["image_bytes"], max_w_mm=min(inner_w, 42.0), max_h_mm=20.0)
                try:
                    pdf.image(io.BytesIO(blk["image_bytes"]), x=x + (cell_w - iw) / 2.0, y=cur_y, w=iw, h=ih)
                except Exception:
                    pass
                cur_y += ih
            else:
                fam, st, sz, lh = _pdf_font_spec(blk)
                align = blk.get("align", "L")
                pdf.set_font(fam, st, sz)
                pdf.set_xy(x + PAD_X, cur_y)
                pdf.multi_cell(inner_w, lh, blk["text"], align=align)
                cur_y = pdf.get_y()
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

    thumb = _make_thumbnail_bytes(textbook_image_bytes) if textbook_image_bytes else None
    spec_rows = _build_khmer_reading_table_rows(d, textbook_thumb=thumb)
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

        if rspec["kind"] == "banner":
            pdf.set_fill_color(248, 250, 252)
            pdf.set_draw_color(34, 34, 34)
            pdf.set_line_width(0.28)
            pdf.rect(LEFT_M, y0, CONTENT_W, rh, style="DF")
            _draw_blocks(
                [
                    {"text": rspec["title"], "align": "C", "bold": True, "underline": True},
                    {"text": rspec["subtitle"], "align": "C", "bold": True},
                ],
                LEFT_M,
                y0,
                CONTENT_W,
            )
            pdf.set_y(y0 + rh)
            continue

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

def _send_khmer_lesson_files(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    lesson_data: Dict[str, Any],
    textbook_image_bytes: Optional[bytes] = None,
    model_used: str = "",
    is_blank: bool = False,
) -> bool:
    """
    Generates `.docx` and `.pdf` in parallel (`ThreadPoolExecutor(max_workers=2)`), writes
    temp files strictly inside `/tmp/` and deletes them in `finally:`, then sends Word first
    and PDF second with full Khmer Unicode filenames intact.
    """
    docx_name = build_khmer_filename(lesson_data, ext="docx", is_blank=is_blank)
    pdf_name = build_khmer_filename(lesson_data, ext="pdf", is_blank=is_blank)
    tmp_dir = _temp_state_dir()
    uid = f"{chat_id}_{int(time.time() * 1000)}"
    tmp_docx = os.path.join(tmp_dir, f"kh_{uid}.docx")
    tmp_pdf = os.path.join(tmp_dir, f"kh_{uid}.pdf")

    try:
        docx_bytes: Optional[bytes] = None
        pdf_bytes: Optional[bytes] = None
        docx_err = ""
        pdf_err = ""

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_docx = pool.submit(generate_khmer_reading_docx, lesson_data, tmp_docx, textbook_image_bytes)
            fut_pdf = pool.submit(generate_khmer_reading_pdf, lesson_data, tmp_pdf, textbook_image_bytes)

            try:
                docx_bytes = fut_docx.result()
            except Exception as e:
                docx_err = f"{type(e).__name__}: {e}"
                print(f"[KhmerReading DOCX Error] {docx_err}")

            try:
                pdf_bytes = fut_pdf.result()
            except Exception as e:
                pdf_err = f"{type(e).__name__}: {e}"
                print(f"[KhmerReading PDF Error] {pdf_err}")

        title_line = f"{lesson_data.get('lesson_number', '')} — {lesson_data.get('reading_title', '')} ({lesson_data.get('grade_label', '')})"
        model_note = f"\n🤖 ម៉ូដែលវិភាគ៖ {model_used}" if model_used else ""

        sent_any = False
        if docx_bytes:
            cap_docx = (
                "📄 <b>គម្រូទទេ កិច្ចតែងការបង្រៀនភាសាខ្មែរ — អំណាន (.docx)</b>\n"
                "• វិធីសាស្ត្រ៖ តាមបែបរិះរក (អាចកែសម្រួលក្នុង Word បានភ្លាមៗ)"
                if is_blank
                else f"📘 <b>កិច្ចតែងការបង្រៀនភាសាខ្មែរ — អំណាន (Word .docx)</b>\n"
                     f"• {title_line}\n"
                     f"• វិធីសាស្ត្រ៖ តាមបែបរិះរក (៥ ជំហានពេញលេញ){model_note}"
            )
            _tg_send_document_fast(
                bot=bot,
                chat_id=chat_id,
                file_bytes=docx_bytes,
                filename=docx_name,
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                caption=cap_docx,
                reply_to_message_id=message_id,
            )
            sent_any = True

        if pdf_bytes:
            cap_pdf = (
                "📑 <b>គម្រូទទេ កិច្ចតែងការបង្រៀនភាសាខ្មែរ — អំណាន (.pdf)</b>\n"
                "• រៀបប្លង់ A4 ស្អាត មិនបែកជើងអក្សរខ្មែរ រួចរាល់សម្រាប់ព្រីន"
                if is_blank
                else f"📕 <b>កិច្ចតែងការបង្រៀនភាសាខ្មែរ — អំណាន (PDF .pdf)</b>\n"
                     f"• {title_line}\n"
                     f"• រៀបប្លង់ A4 ១០០% ដូចគម្រូដើម រួចរាល់សម្រាប់ព្រីន"
            )
            _tg_send_document_fast(
                bot=bot,
                chat_id=chat_id,
                file_bytes=pdf_bytes,
                filename=pdf_name,
                mime_type="application/pdf",
                caption=cap_pdf,
                reply_to_message_id=message_id,
            )
            sent_any = True

        if not sent_any:
            bot.send_message(
                chat_id,
                f"⚠️ មិនអាចបង្កើតឯកសារកិច្ចតែងការអំណានបានទេ (DOCX: {docx_err} | PDF: {pdf_err})",
                reply_to_message_id=message_id,
            )
        return sent_any
    finally:
        for p in (tmp_docx, tmp_pdf):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


def _send_khmer_prompt_menu(bot: Any, chat_id: int, message_id: Optional[int]) -> None:
    prefs = get_user_science_prefs(chat_id)
    set_khmer_session_active(chat_id, True)
    kb = {
        "inline_keyboard": [
            [{"text": "📄 ទាញយកគម្រូអំណានទទេ (.docx + .pdf)", "callback_data": f"{KHMER_CALLBACK_PREFIX}blank_template"}],
        ]
    }
    guide = (
        f"<b>{KHMER_FORCE_REPLY_MARKER}</b>\n\n"
        "📸 <b>របៀបប្រើប្រាស់ងាយៗ ២ របៀប៖</b>\n"
        "១. <b>រហ័សបំផុត (១ ជំហាន)៖</b> ផ្ញើរូបភាពទំព័រមេរៀនអំណានភាសាខ្មែរ ដោយដាក់ Caption ថា <code>/khmer</code> "
        "(គាំទ្រ <code>/kh</code>, <code>/omnan</code>, <code>/reading</code> — ឧ. <code>/khmer ថ្នាក់ទី៤ ៤០នាទី</code>)\n"
        "២. <b>Reply សារនេះផ្ទាល់៖</b> ផ្ញើរូបភាពទំព័រមេរៀនអំណាន ឬវាយចំណងជើង/អត្ថបទអំណានមកឥឡូវនេះ "
        "(គាំទ្រគ្រប់កម្រិត <b>ថ្នាក់ទី១ ដល់ ថ្នាក់ទី១២</b>)\n\n"
        f"🏫 <b>ការកំណត់បច្ចុប្បន្ន (<code>/khmer_setup</code> — រួមជាមួយ <code>/science_setup</code>)៖</b>\n"
        f"• សាលា៖ {prefs['school_name']}\n"
        f"• គ្រូបង្រៀន៖ {prefs['teacher_credit']}\n"
        f"• រយៈពេលលំនាំដើម៖ {prefs['default_duration'] or 'ស្វ័យប្រវត្តិ (៤០ នាទី បឋម / ៥០ នាទី មធ្យម)'}\n"
        "<i>ឧទាហរណ៍កែឈ្មោះសាលា/គ្រូ៖</i>\n"
        "<code>/khmer_setup សាលាបឋមសិក្សា បាន្លួង | បង្រៀនដោយអ្នកគ្រូ លី ស្រីនូ | ៤០ នាទី</code>"
    )
    bot.send_message(
        chat_id,
        guide,
        reply_to_message_id=message_id,
        parse_mode="HTML",
        reply_markup=kb,
    )
    bot.send_message(
        chat_id,
        f"{KHMER_FORCE_REPLY_MARKER}\n👇 សូម <b>Reply សារនេះដោយរូបភាពទំព័រមេរៀនអំណានភាសាខ្មែរ</b> (ឬវាយឈ្មោះមេរៀន និងថ្នាក់) ដើម្បីបង្កើត Word (.docx) + PDF (.pdf) ភ្លាមៗ!",
        parse_mode="HTML",
        reply_markup={"force_reply": True, "selective": True, "input_field_placeholder": "ផ្ញើរូបភាពអំណាន ឬវាយ ថ្នាក់ទី... មេរៀនទី..."},
    )


def dispatch_khmer_setup_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str,
) -> None:
    args = extract_khmer_setup_args(raw_text)
    if not args:
        prefs = get_user_science_prefs(chat_id)
        bot.send_message(
            chat_id,
            "⚙️ <b>កំណត់ព័ត៌មានក្បាល/ជើងទំព័រ កិច្ចតែងការអំណានភាសាខ្មែរ (រួមជាមួយ /science_setup)</b>\n\n"
            f"• សាលាបច្ចុប្បន្ន៖ {prefs['school_name']}\n"
            f"• គ្រូបង្រៀនបច្ចុប្បន្ន៖ {prefs['teacher_credit']}\n"
            f"• រយៈពេលលំនាំដើម៖ {prefs['default_duration'] or 'ស្វ័យប្រវត្តិ (៤០/៥០ នាទី)'}\n\n"
            "📝 <b>របៀបកំណត់៖</b>\n"
            "<code>/khmer_setup សាលាបឋមសិក្សា បាន្លួង | បង្រៀនដោយអ្នកគ្រូ លី ស្រីនូ | ៤០ នាទី</code>",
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
        "✅ <b>បានរក្សាទុកព័ត៌មានកិច្ចតែងការអំណានភាសាខ្មែរ និងវិទ្យាសាស្ត្ររួចរាល់!</b>\n"
        f"• សាលា (ក្បាលទំព័រ)៖ {updated['school_name']}\n"
        f"• គ្រូបង្រៀន (ជើងទំព័រ)៖ {updated['teacher_credit']}\n"
        f"• រយៈពេលលំនាំដើម៖ {updated['default_duration'] or 'ស្វ័យប្រវត្តិ'}\n\n"
        "👉 ឥឡូវនេះសូមផ្ញើរូបភាពមេរៀនអំណាន ដោយដាក់ Caption ថា <code>/khmer</code> ដើម្បីបង្កើត Word + PDF ភ្លាមៗ!",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def dispatch_khmer_command(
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
    Main entry point for `/khmer`, `/kh`, `/omnan`, `/reading`:
    - Stateless ForceReply & 1-step photo caption workflow
    - Webhook retry dedup guard `(chat_id, message_id)` / `update_id`
    - Continuous `TypingIndicator` until Word + PDF are sent
    - Status message edited cleanly with elapsed seconds (`✅ រួចរាល់! ... វិនាទី`) or clear error.
    """
    hint = (
        extra_args.strip()
        if extra_args is not None
        else (raw_text.strip() if from_force_reply else extract_khmer_command_args(raw_text))
    )
    file_id = _extract_image_file_id(photo=photo, document=document, reply_to_msg=reply_to_msg)

    if not file_id and not hint:
        _send_khmer_prompt_menu(bot, chat_id, message_id)
        return

    if not _claim_khmer_message_once(chat_id, message_id, update_id=update_id):
        print(f"[KhmerReading Dedup] Skipping duplicate retry chat={chat_id} msg={message_id}")
        return

    t_start = time.monotonic()
    set_khmer_session_active(chat_id, False)

    with TypingIndicator(chat_id=chat_id, session=_HTTP_SESSION, bot=bot, interval_sec=4.0):
        status_msg_id: Optional[int] = None
        try:
            image_bytes: Optional[bytes] = None
            if file_id:
                image_bytes = bot.get_file_bytes(file_id)
                if not image_bytes:
                    bot.send_message(
                        chat_id,
                        "❌ មិនអាចទាញយករូបភាពមេរៀនអំណានបានទេ។ សូមព្យាយាមផ្ញើរូបភាពម្ដងទៀតដោយដាក់ Caption <code>/khmer</code>។",
                        reply_to_message_id=message_id,
                        parse_mode="HTML",
                    )
                    return

            status_msg_id = _tg_send_status_message(
                bot,
                chat_id,
                "📖 កំពុងវិភាគអត្ថបទអំណានភាសាខ្មែរ និងរៀបចំកិច្ចតែងការបង្រៀនតាមបែបរិះរក ១០០% (.docx + .pdf) សូមរង់ចាំបន្តិច...",
                reply_to_message_id=message_id,
            )

            prefs = get_user_science_prefs(chat_id)
            lesson_data, model_or_err = analyze_khmer_reading_with_gemini(
                image_bytes=image_bytes,
                hint_text=hint,
                user_prefs=prefs,
            )
            if not lesson_data:
                err_txt = f"⚠️ មិនអាចវិភាគមេរៀនអំណានបានទេនៅពេលនេះ ({model_or_err})។ សូមផ្ញើរូបភាពច្បាស់ជាងមុន ឬព្យាយាមម្ដងទៀត!"
                if status_msg_id:
                    _tg_edit_status_message(bot, chat_id, status_msg_id, err_txt)
                else:
                    bot.send_message(chat_id, err_txt, reply_to_message_id=message_id)
                return

            ok_sent = _send_khmer_lesson_files(
                bot=bot,
                chat_id=chat_id,
                message_id=message_id,
                lesson_data=lesson_data,
                textbook_image_bytes=image_bytes,
                model_used=model_or_err,
                is_blank=False,
            )
            elapsed_s = time.monotonic() - t_start
            if ok_sent and status_msg_id:
                _tg_edit_status_message(
                    bot,
                    chat_id,
                    status_msg_id,
                    f"✅ រួចរាល់! បានបង្កើតកិច្ចតែងការបង្រៀនភាសាខ្មែរ (អំណាន Word + PDF) ជោគជ័យ (ប្រើពេល {elapsed_s:.1f} វិនាទី)",
                )
        except Exception as exc:
            err_msg = f"⚠️ មានបញ្ហាក្នុងការបង្កើតកិច្ចតែងការអំណាន ({type(exc).__name__}: {str(exc)[:180]})"
            print(f"[KhmerReading Dispatch Error] {err_msg}")
            if status_msg_id:
                _tg_edit_status_message(bot, chat_id, status_msg_id, err_msg)
            else:
                try:
                    bot.send_message(chat_id, err_msg, reply_to_message_id=message_id)
                except Exception:
                    pass


def handle_khmer_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
) -> bool:
    if not data.startswith(KHMER_CALLBACK_PREFIX):
        return False
    action = data[len(KHMER_CALLBACK_PREFIX):].strip().lower()
    if action == "blank_template":
        bot.answer_callback_query(cq_id, text="📄 កំពុងបង្កើតគម្រូអំណានទទេ (.docx + .pdf)...")
        with TypingIndicator(chat_id=chat_id, session=_HTTP_SESSION, bot=bot, interval_sec=4.0):
            prefs = get_user_science_prefs(chat_id)
            blank_data = get_blank_khmer_template_data(prefs)
            _send_khmer_lesson_files(
                bot=bot,
                chat_id=chat_id,
                message_id=message_id,
                lesson_data=blank_data,
                textbook_image_bytes=None,
                is_blank=True,
            )
        return True
    if action == "start":
        bot.answer_callback_query(cq_id, text="📖 បើកមុខងារកិច្ចតែងការអំណានភាសាខ្មែរ")
        _send_khmer_prompt_menu(bot, chat_id, message_id)
        return True
    return False

"""
science_lesson_engine.py - Inquiry-Based Science Lesson Plan Generator (100% Exact Layout)
------------------------------------------------------------------------------------------
Generates official Cambodian Inquiry-Based Science lesson plans (កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ
តាមបែបរិះរក) for ALL grade levels (Grades 1–12) from a textbook page photo (or text topic),
exporting BOTH Word (`.docx`) and Khmer-shaped PDF (`.pdf`) directly in Telegram.

Architecture & Vercel Serverless Guarantees:
- Path-safe imports & Khmer TTF font resolution (`assets/fonts/*.ttf`).
- Uses `gemini_key_manager.py` + dynamic `ListModels` active Vision model discovery
  (excludes retired 404 `gemini-2.5-flash` and zero-quota `omni` models; uses `thinkingBudget: 0`).
- Strictly writes any temporary files only under `/tmp/` (or OS tempdir) and deletes them in `finally:`.
- Stateless ForceReply support + 1-step photo caption (`/science`, `/sci`, `/ktk_sci`) so Vercel
  cold starts never break user flow and normal photos sent to the bot remain 100% untouched.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import requests

_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if _ENGINE_DIR and _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

try:
    import gemini_key_manager as _gkm
except Exception:
    _gkm = None  # type: ignore


# ---------------------------------------------------------------------------
# Constants & Markers
# ---------------------------------------------------------------------------

SCIENCE_FORCE_REPLY_MARKER = "🔬 កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (លំនាំរិះរក ១០០%)"
SCIENCE_CALLBACK_PREFIX = "science:"
SCIENCE_SESSION_TTL_SECONDS = 5 * 60

GEMINI_API_BASE_V1BETA = "https://generativelanguage.googleapis.com/v1beta"
MODEL_DISCOVERY_CACHE_TTL_SEC = 6.0 * 3600.0
MODEL_DISCOVERY_TIMEOUT_SEC = 6.0
MODEL_404_BLACKLIST_TTL_SEC = 30.0 * 60.0
GEMINI_VISION_TIMEOUT_SEC = 20.0

PREFERRED_VISION_MODELS: Tuple[str, ...] = (
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
)

_EXCLUDED_MODEL_TOKENS: Tuple[str, ...] = (
    "omni", "embedding", "aqa", "imagen", "veo", "tts", "audio", "robotics",
    "computer-use", "image", "live", "native-audio", "lyria", "gemma",
    "learnlm", "deep-research", "bisection", "tuning", "exp",
)
_EXCLUDED_EXACT_MODELS: Set[str] = {
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
}

_MODEL_LOCK = threading.Lock()
_DISCOVERED_MODELS: List[str] = []
_DISCOVERED_MODELS_TS: float = 0.0
_MODEL_404_UNTIL: Dict[str, float] = {}
_KEY_MODEL_429_UNTIL: Dict[Tuple[str, str], float] = {}

_KHMER_DIGITS_MAP = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
_ARABIC_DIGITS_MAP = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")

DEFAULT_SCHOOL_NAME = "សាលាបឋមសិក្សា ......................"
DEFAULT_TEACHER_CREDIT = "បង្រៀនដោយលោកគ្រូ/អ្នកគ្រូ ......................"
DEFAULT_DATE_TEMPLATE = (
    "ថ្ងៃ .......... ខែ .......... ឆ្នាំ .......... ព.ស .......... "
    "ត្រូវនឹងថ្ងៃទី ..... ខែ .......... ឆ្នាំ .........."
)

_SCIENCE_CMD_RE = re.compile(r"^/(?:science|sci|ktk_sci)(?:@[A-Za-z0-9_]+)?(?:\s+([\s\S]*))?$", re.IGNORECASE)
_SCIENCE_SETUP_RE = re.compile(r"^/science_setup(?:@[A-Za-z0-9_]+)?(?:\s+([\s\S]*))?$", re.IGNORECASE)
_THAI_CHAR_RE = re.compile(r"[\u0E00-\u0E7F]+")


# ---------------------------------------------------------------------------
# Path-Safe Khmer Font & Temp State Helpers
# ---------------------------------------------------------------------------

def _temp_state_dir() -> str:
    if os.name != "nt" and os.path.isdir("/tmp"):
        return "/tmp"
    return tempfile.gettempdir()


def _prefs_file_path() -> str:
    return os.path.join(_temp_state_dir(), "science_lesson_prefs.json")


def _sessions_file_path() -> str:
    return os.path.join(_temp_state_dir(), "science_lesson_sessions.json")


def resolve_font_paths() -> Dict[str, Optional[str]]:
    """
    Locates bundled Khmer `.ttf` fonts cleanly across Windows local & Vercel Serverless (`/var/task`).
    Returns dict with keys: `regular`, `bold`, `moul`, `moul_bold`.
    """
    search_dirs = [
        os.path.join(_ENGINE_DIR, "assets", "fonts"),
        os.path.join(os.getcwd(), "assets", "fonts"),
        "/var/task/assets/fonts",
        r"C:\Windows\Fonts",
    ]

    def _find_first(names: Tuple[str, ...]) -> Optional[str]:
        for d in search_dirs:
            if not d or not os.path.isdir(d):
                continue
            for fn in names:
                cand = os.path.join(d, fn)
                if os.path.isfile(cand):
                    return cand
        return None

    regular = _find_first(("KhmerOSBattambang.ttf", "KhmerOSbattambang.ttf", "Battambang-Regular.ttf", "KhmerOS.ttf"))
    bold = _find_first(("KhmerUIBold.ttf", "KhmerUIb.ttf", "Battambang-Bold.ttf", "KhmerOSBattambang.ttf", "KhmerOSbattambang.ttf"))
    moul = _find_first(("KhmerOSMoulLight.ttf", "KhmerOSmuollight.ttf", "Moul-Regular.ttf", "KhmerOSMoul.ttf", "KhmerOSmuol.ttf"))
    moul_bold = _find_first(("KhmerOSMoul.ttf", "KhmerOSmuol.ttf", "KhmerOSMoulLight.ttf", "KhmerOSmuollight.ttf"))

    return {
        "regular": regular,
        "bold": bold or regular,
        "moul": moul or bold or regular,
        "moul_bold": moul_bold or moul or bold or regular,
    }


def _load_json_file(path: str) -> Dict[str, Any]:
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_json_file(path: str, data: Dict[str, Any]) -> None:
    try:
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def get_user_science_prefs(chat_id: int) -> Dict[str, str]:
    all_prefs = _load_json_file(_prefs_file_path())
    entry = all_prefs.get(str(chat_id))
    if not isinstance(entry, dict):
        return {
            "school_name": DEFAULT_SCHOOL_NAME,
            "teacher_credit": DEFAULT_TEACHER_CREDIT,
            "default_duration": "",
        }
    return {
        "school_name": str(entry.get("school_name") or DEFAULT_SCHOOL_NAME).strip() or DEFAULT_SCHOOL_NAME,
        "teacher_credit": str(entry.get("teacher_credit") or DEFAULT_TEACHER_CREDIT).strip() or DEFAULT_TEACHER_CREDIT,
        "default_duration": str(entry.get("default_duration") or "").strip(),
    }


def set_user_science_prefs(
    chat_id: int,
    school_name: str = "",
    teacher_credit: str = "",
    default_duration: str = "",
) -> Dict[str, str]:
    all_prefs = _load_json_file(_prefs_file_path())
    cur = get_user_science_prefs(chat_id)
    if school_name.strip():
        cur["school_name"] = school_name.strip()
    if teacher_credit.strip():
        cur["teacher_credit"] = teacher_credit.strip()
    if default_duration.strip():
        cur["default_duration"] = default_duration.strip()
    all_prefs[str(chat_id)] = cur
    _save_json_file(_prefs_file_path(), all_prefs)
    return cur


def set_science_session_active(chat_id: int, active: bool = True) -> None:
    sessions = _load_json_file(_sessions_file_path())
    now = time.time()
    # Prune expired
    sessions = {k: v for k, v in sessions.items() if isinstance(v, (int, float)) and v > now}
    if active:
        sessions[str(chat_id)] = now + SCIENCE_SESSION_TTL_SECONDS
    else:
        sessions.pop(str(chat_id), None)
    _save_json_file(_sessions_file_path(), sessions)


def is_science_session_active(chat_id: int) -> bool:
    sessions = _load_json_file(_sessions_file_path())
    until = sessions.get(str(chat_id), 0)
    return isinstance(until, (int, float)) and float(until) > time.time()


# ---------------------------------------------------------------------------
# Command & ForceReply Detection
# ---------------------------------------------------------------------------

def is_science_command(text: str) -> bool:
    return bool(_SCIENCE_CMD_RE.match((text or "").strip()))


def extract_science_command_args(text: str) -> str:
    m = _SCIENCE_CMD_RE.match((text or "").strip())
    return (m.group(1) or "").strip() if m else ""


def is_science_setup_command(text: str) -> bool:
    return bool(_SCIENCE_SETUP_RE.match((text or "").strip()))


def extract_science_setup_args(text: str) -> str:
    m = _SCIENCE_SETUP_RE.match((text or "").strip())
    return (m.group(1) or "").strip() if m else ""


def is_science_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    """Stateless ForceReply detection (100% resilient to Vercel Serverless cold starts)."""
    if not isinstance(reply_to_msg, dict):
        return False
    from_obj = reply_to_msg.get("from") or {}
    if not from_obj.get("is_bot"):
        return False
    replied_text = str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "")
    return SCIENCE_FORCE_REPLY_MARKER in replied_text


def _to_khmer_digits(s: str) -> str:
    return (s or "").translate(_KHMER_DIGITS_MAP)


def _clean_khmer_text(val: Any, default: str = "") -> str:
    if val is None:
        return default
    txt = str(val).strip()
    if not txt:
        return default
    txt = _THAI_CHAR_RE.sub("", txt)
    # Strip stray markdown markers
    txt = txt.replace("**", "").replace("__", "").replace("```", "").replace("`", "")
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip() or default


def _parse_grade_number(grade_label: str) -> int:
    m = re.search(r"(\d+)", (grade_label or "").translate(_ARABIC_DIGITS_MAP))
    if m:
        try:
            g = int(m.group(1))
            if 1 <= g <= 12:
                return g
        except ValueError:
            pass
    return 3


# ---------------------------------------------------------------------------
# Sample & Blank Template Data (100% Exact Structure)
# ---------------------------------------------------------------------------

def get_grade3_sample_data() -> Dict[str, Any]:
    """Exact Grade 3 sample matching the official PDF screenshot (មេរៀនទី៣៖ សូរសំឡេងនិងតន្ត្រី)."""
    return {
        "grade_label": "ថ្នាក់ទី៣",
        "school_name": "សាលាបឋមសិក្សា បាន្លួង",
        "teacher_credit": "បង្រៀនដោយលោកគ្រូ លី មករា",
        "date_khmer": "ថ្ងៃ ព្រហស្បតិ៍ ៦កើត ខែ ស្រាពណ៍ ឆ្នាំម្សាញ់ សប្តស័ក ព.ស ២៥៦៩ ត្រូវនឹងថ្ងៃទី ៣១ ខែ កក្កដា ឆ្នាំ ២០២៥",
        "lesson_number_label": "មេរៀនទី៣",
        "lesson_title": "សូរសំឡេងនិងតន្ត្រី",
        "lesson_number_title": "មេរៀនទី៣ ៖ សូរសំឡេងនិងតន្ត្រី",
        "sub_title": "ក. សូរសំឡេងផ្សេងៗនៅតាមមូលដ្ឋាន",
        "duration": "៤០ នាទី",
        "reference": "សៀវភៅសិស្សវិទ្យាសាស្ត្រ សិក្សាសង្គម ថ្នាក់ទី៣ទំព័រទី៩៦",
        "objectives": {
            "knowledge": "សិស្សប្រាប់បានពីសូរសំឡេងផ្សេងៗនៅតាមមូលដ្ឋានរយៈការណែនាំ និង សំណួរបំផុសរបស់គ្រូ ។",
            "skills": "សិស្សកំណត់បានពីសូរសំឡេងផ្សេងៗនៅតាមមូលដ្ឋាន បានត្រឹមត្រូវតាមរយៈការងារក្រុម ។",
            "attitude": "បណ្តុះស្មារតីសិស្សឱ្យស្គាល់ពីសូរសំឡេងផ្សេងៗនៅតាមមូលដ្ឋាន ។",
        },
        "materials": {
            "teacher": "សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ.........។",
            "student": "សៀវភៅសិស្ស សម្ភារៈសិក្សា ...",
            "method": "តាមបែបរិះរក",
        },
        "step2_review": {
            "prev_lesson_title": "ខ. ឥទ្ធិពលនៃកម្ដៅ",
            "review_q": "តើកម្ដៅអាចធ្វើឱ្យទឹកប្រែប្រួលដូចម្តេចខ្លះ?",
            "review_answer": "កម្ដៅធ្វើឱ្យទឹកប្តូរពីរឹងទៅរាវ ពីរាវទៅឧស្ម័ន និង ពីរាវទៅរឹង",
            "review_student_answer": "កម្ដៅធ្វើឱ្យទឹកប្តូរពីរឹងទៅរាវ ពីរាវទៅឧស្ម័ន និង ពីរាវទៅរឹង។",
            "hook_teacher": "ឱ្យសិស្សទះដៃ រួចសួរថា តើពេលប្អូនទះដៃមានអ្វីកើតឡើង ?",
            "hook_answer": "សំឡេងទះដៃ",
            "hook_student_answer": "សំឡេងទះដៃ",
        },
        "step3_new_lesson": {
            "image_obs_q": "តើប្អូនឃើញអ្វីខ្លះនៅក្នុងរូបភាព?",
            "image_obs_items": "ឡាន ម៉ូតូ សិស្ស សាលារៀន ផ្ទះ ដើមឈើ.........",
            "key_question": "តើប្អូនធ្លាប់ឮសូរសំឡេងអ្វីខ្លះ ?",
            "student_predictions": "សំឡេងឡាន ម៉ូតូ ភ្លេង ចម្រៀង ...............",
            "group_question": "តើប្អូនធ្លាប់ឮសូរសំឡេងអ្វីខ្លះ ?",
            "group_answers": "ឮសំឡេងដូចជា ៖ ឡាន ម៉ូតូ ភ្លេង ចម្រៀង សំឡេងស្រែក សំឡេងជួង សំឡេងសត្វស្រែក ( មាន់ ទា ឆ្កែ....)សំឡេងស្គរ",
            "teacher_synthesis": "ឮសំឡេងដូចជា ៖ ឡាន ម៉ូតូ ភ្លេង ចម្រៀង សំឡេងស្រែក សំឡេងជួង សំឡេងសត្វស្រែក ( មាន់ ទា ឆ្កែ....)សំឡេងស្គរ",
            "conclusion": "ឮសំឡេងដូចជា ៖ ឡាន ម៉ូតូ ភ្លេង ចម្រៀង សំឡេងស្រែក សំឡេងជួង សំឡេងសត្វស្រែក ( មាន់ ទា ឆ្កែ....)សំឡេងស្គរ",
        },
        "step4_reinforcement": {
            "game_activity": "លេងល្បែងជាមួយគ្រូ",
            "read_activity": "សេចក្តីសន្និដ្ឋាន",
            "copy_activity": "សេចក្តីសន្និដ្ឋាន",
        },
        "step5_homework": {
            "homework_task": "ចូរប្អូនរកសំឡេងពីវត្ថុផ្សេងៗដែលនៅជុំវិញខ្លួនឱ្យបាន១០ ។",
            "advice_teacher": "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
            "advice_content": "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និង ឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង ។",
        },
    }


def get_blank_science_template_data(user_prefs: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Generates a clean blank Inquiry-Based Science Lesson Plan template ready for teachers to fill."""
    prefs = user_prefs or {}
    return {
        "grade_label": "ថ្នាក់ទី...",
        "school_name": prefs.get("school_name") or DEFAULT_SCHOOL_NAME,
        "teacher_credit": prefs.get("teacher_credit") or DEFAULT_TEACHER_CREDIT,
        "date_khmer": DEFAULT_DATE_TEMPLATE,
        "lesson_number_label": "មេរៀនទី...",
        "lesson_title": "..................................................",
        "lesson_number_title": "មេរៀនទី... ៖ ..................................................",
        "sub_title": "ក. ..................................................",
        "duration": prefs.get("default_duration") or "៤០ នាទី",
        "reference": "សៀវភៅសិស្សវិទ្យាសាស្ត្រ ថ្នាក់ទី... ទំព័រទី...",
        "objectives": {
            "knowledge": "សិស្សប្រាប់បានពី.................................................. តាមរយៈការណែនាំ និងសំណួរបំផុសរបស់គ្រូ ។",
            "skills": "សិស្សកំណត់បានពី.................................................. បានត្រឹមត្រូវតាមរយៈការងារក្រុម ។",
            "attitude": "បណ្តុះស្មារតីសិស្សឱ្យ.................................................. ។",
        },
        "materials": {
            "teacher": "សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ ......................... ។",
            "student": "សៀវភៅសិស្ស សម្ភារៈសិក្សា .........................",
            "method": "តាមបែបរិះរក",
        },
        "step2_review": {
            "prev_lesson_title": "..................................................",
            "review_q": "តើ..................................................?",
            "review_answer": "..................................................",
            "review_student_answer": "..................................................",
            "hook_teacher": "គ្រូបង្ហាញឧបករណ៍/សកម្មភាពខ្លី រួចសួរថា ..................................................?",
            "hook_answer": "..................................................",
            "hook_student_answer": "..................................................",
        },
        "step3_new_lesson": {
            "image_obs_q": "តើប្អូនឃើញអ្វីខ្លះនៅក្នុងរូបភាព?",
            "image_obs_items": "..................................................",
            "key_question": "តើ.................................................. ?",
            "student_predictions": "..................................................",
            "group_question": "តើ.................................................. ?",
            "group_answers": "....................................................................................................",
            "teacher_synthesis": "....................................................................................................",
            "conclusion": "....................................................................................................",
        },
        "step4_reinforcement": {
            "game_activity": "លេងល្បែងជាមួយគ្រូ",
            "read_activity": "សេចក្តីសន្និដ្ឋាន",
            "copy_activity": "សេចក្តីសន្និដ្ឋាន",
        },
        "step5_homework": {
            "homework_task": "ចូរប្អូន.................................................. ។",
            "advice_teacher": "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
            "advice_content": "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង ។",
        },
    }


def normalize_lesson_data(
    raw: Dict[str, Any],
    user_prefs: Optional[Dict[str, str]] = None,
    hint_text: str = "",
) -> Dict[str, Any]:
    """Normalizes & validates Gemini JSON output against the 100% exact Inquiry-Based Science schema."""
    prefs = user_prefs or {}
    base = get_blank_science_template_data(prefs)
    if not isinstance(raw, dict):
        return base

    # Detect explicit grade/duration from hint_text if provided
    hint = (hint_text or "").strip()
    hint_grade_match = re.search(r"ថ្នាក់ទី\s*([០-៩0-9]{1,2})", hint)
    hint_dur_match = re.search(r"([០-៩0-9]{2,3})\s*នាទី", hint)

    grade_label = _clean_khmer_text(raw.get("grade_label"), "")
    if hint_grade_match:
        grade_label = f"ថ្នាក់ទី{_to_khmer_digits(hint_grade_match.group(1))}"
    if not grade_label:
        grade_label = "ថ្នាក់ទី៣"
    elif not grade_label.startswith("ថ្នាក់"):
        grade_label = f"ថ្នាក់ទី{_to_khmer_digits(grade_label)}"
    else:
        grade_label = _to_khmer_digits(grade_label)

    grade_num = _parse_grade_number(grade_label)

    default_school = prefs.get("school_name") or (
        "សាលាបឋមសិក្សា ......................" if grade_num <= 6 else "អនុវិទ្យាល័យ/វិទ្យាល័យ ......................"
    )
    school_name = _clean_khmer_text(raw.get("school_name"), "")
    if prefs.get("school_name") and prefs["school_name"] != DEFAULT_SCHOOL_NAME:
        school_name = prefs["school_name"]
    elif not school_name:
        school_name = default_school

    teacher_credit = prefs.get("teacher_credit") or _clean_khmer_text(raw.get("teacher_credit"), DEFAULT_TEACHER_CREDIT)

    duration = _clean_khmer_text(raw.get("duration"), "")
    if hint_dur_match:
        duration = f"{_to_khmer_digits(hint_dur_match.group(1))} នាទី"
    elif prefs.get("default_duration"):
        duration = prefs["default_duration"]
    elif not duration:
        duration = "៤០ នាទី" if grade_num <= 6 else "៥០ នាទី"

    lesson_num_title = _clean_khmer_text(raw.get("lesson_number_title"), "")
    lesson_num_label = _clean_khmer_text(raw.get("lesson_number_label"), "")
    lesson_title = _clean_khmer_text(raw.get("lesson_title"), "")

    if lesson_num_title and (not lesson_num_label or not lesson_title):
        parts = re.split(r"\s*[៖:]\s*", lesson_num_title, maxsplit=1)
        if len(parts) == 2:
            lesson_num_label = lesson_num_label or parts[0].strip()
            lesson_title = lesson_title or parts[1].strip()
        else:
            lesson_num_label = lesson_num_label or "មេរៀនទី១"
            lesson_title = lesson_title or lesson_num_title
    if not lesson_num_label:
        lesson_num_label = "មេរៀនទី១"
    if not lesson_title:
        lesson_title = "មេរៀនវិទ្យាសាស្ត្រ"
    if not lesson_num_title:
        lesson_num_title = f"{lesson_num_label} ៖ {lesson_title}"

    sub_title = _clean_khmer_text(raw.get("sub_title"), f"ក. {lesson_title}")
    date_khmer = _clean_khmer_text(raw.get("date_khmer"), DEFAULT_DATE_TEMPLATE)
    reference = _clean_khmer_text(raw.get("reference"), f"សៀវភៅសិស្សវិទ្យាសាស្ត្រ {grade_label}")

    obj_raw = raw.get("objectives") if isinstance(raw.get("objectives"), dict) else {}
    mat_raw = raw.get("materials") if isinstance(raw.get("materials"), dict) else {}
    s2_raw = raw.get("step2_review") if isinstance(raw.get("step2_review"), dict) else {}
    s3_raw = raw.get("step3_new_lesson") if isinstance(raw.get("step3_new_lesson"), dict) else {}
    s4_raw = raw.get("step4_reinforcement") if isinstance(raw.get("step4_reinforcement"), dict) else {}
    s5_raw = raw.get("step5_homework") if isinstance(raw.get("step5_homework"), dict) else {}

    group_ans = _clean_khmer_text(s3_raw.get("group_answers"), base["step3_new_lesson"]["group_answers"])
    teacher_syn = _clean_khmer_text(s3_raw.get("teacher_synthesis"), group_ans)
    conclusion = _clean_khmer_text(s3_raw.get("conclusion"), teacher_syn)
    key_q = _clean_khmer_text(s3_raw.get("key_question"), f"តើ{lesson_title}មានលក្ខណៈដូចម្តេចខ្លះ ?")
    group_q = _clean_khmer_text(s3_raw.get("group_question"), key_q)

    rev_ans = _clean_khmer_text(s2_raw.get("review_answer"), "សិស្សរំឭកខ្លឹមសារសំខាន់ៗនៃមេរៀនមុន")
    rev_stu = _clean_khmer_text(s2_raw.get("review_student_answer"), rev_ans)
    hook_ans = _clean_khmer_text(s2_raw.get("hook_answer"), lesson_title)
    hook_stu = _clean_khmer_text(s2_raw.get("hook_student_answer"), hook_ans)

    advice_teacher = _clean_khmer_text(
        s5_raw.get("advice_teacher"),
        "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
    )
    if advice_teacher and not advice_teacher.startswith("-"):
        advice_teacher = f"- {advice_teacher}"

    return {
        "grade_label": grade_label,
        "school_name": school_name,
        "teacher_credit": teacher_credit,
        "date_khmer": date_khmer,
        "lesson_number_label": lesson_num_label,
        "lesson_title": lesson_title,
        "lesson_number_title": lesson_num_title,
        "sub_title": sub_title,
        "duration": duration,
        "reference": reference,
        "objectives": {
            "knowledge": _clean_khmer_text(obj_raw.get("knowledge"), base["objectives"]["knowledge"]),
            "skills": _clean_khmer_text(obj_raw.get("skills"), base["objectives"]["skills"]),
            "attitude": _clean_khmer_text(obj_raw.get("attitude"), base["objectives"]["attitude"]),
        },
        "materials": {
            "teacher": _clean_khmer_text(mat_raw.get("teacher"), "សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ.........។"),
            "student": _clean_khmer_text(mat_raw.get("student"), "សៀវភៅសិស្ស សម្ភារៈសិក្សា ..."),
            "method": "តាមបែបរិះរក",  # Strictly fixed per Inquiry-Based Science template
        },
        "step2_review": {
            "prev_lesson_title": _clean_khmer_text(s2_raw.get("prev_lesson_title"), "មេរៀនមុនពាក់ព័ន្ធ"),
            "review_q": _clean_khmer_text(s2_raw.get("review_q"), "តើមេរៀនថ្ងៃមុនមានខ្លឹមសារសំខាន់អ្វីខ្លះ?"),
            "review_answer": rev_ans,
            "review_student_answer": rev_stu,
            "hook_teacher": _clean_khmer_text(
                s2_raw.get("hook_teacher"),
                "គ្រូបង្ហាញឧទាហរណ៍ជាក់ស្ដែង រួចសួរសំណួរបំផុសភ្ជាប់ទៅមេរៀនថ្មី?",
            ),
            "hook_answer": hook_ans,
            "hook_student_answer": hook_stu,
        },
        "step3_new_lesson": {
            "image_obs_q": _clean_khmer_text(s3_raw.get("image_obs_q"), "តើប្អូនឃើញអ្វីខ្លះនៅក្នុងរូបភាព?"),
            "image_obs_items": _clean_khmer_text(s3_raw.get("image_obs_items"), "រូបភាពនិងវត្ថុផ្សេងៗក្នុងមេរៀន........."),
            "key_question": key_q,
            "student_predictions": _clean_khmer_text(s3_raw.get("student_predictions"), "ចម្លើយប៉ាន់ស្មានផ្សេងៗរបស់សិស្ស ..............."),
            "group_question": group_q,
            "group_answers": group_ans,
            "teacher_synthesis": teacher_syn,
            "conclusion": conclusion,
        },
        "step4_reinforcement": {
            "game_activity": _clean_khmer_text(s4_raw.get("game_activity"), "លេងល្បែងជាមួយគ្រូ"),
            "read_activity": _clean_khmer_text(s4_raw.get("read_activity"), "សេចក្តីសន្និដ្ឋាន"),
            "copy_activity": _clean_khmer_text(s4_raw.get("copy_activity"), "សេចក្តីសន្និដ្ឋាន"),
        },
        "step5_homework": {
            "homework_task": _clean_khmer_text(s5_raw.get("homework_task"), f"ចូរប្អូនសង្ខេបខ្លឹមសារសំខាន់នៃ{lesson_title} និងរកឧទាហរណ៍ជុំវិញខ្លួន ។"),
            "advice_teacher": advice_teacher,
            "advice_content": _clean_khmer_text(
                s5_raw.get("advice_content"),
                "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង ។",
            ),
        },
    }


# ---------------------------------------------------------------------------
# Dynamic Gemini Vision Model Discovery & Key-Safe REST Call
# ---------------------------------------------------------------------------

def _get_ordered_keys() -> List[str]:
    if _gkm is not None:
        try:
            return _gkm.get_ordered_keys(advance_rotation=True)
        except Exception:
            pass
    raw = (os.environ.get("GEMINI_API_KEYS") or os.environ.get("GEMINI_API_KEY") or "").strip()
    return [k.strip() for k in re.split(r"[\s,;]+", raw) if k.strip()]


def _short_hash(k: str) -> str:
    return hashlib.sha256((k or "").encode("utf-8")).hexdigest()[:16]


def _is_model_excluded(name: str) -> bool:
    low = (name or "").strip().lower().removeprefix("models/")
    if not low or low in _EXCLUDED_EXACT_MODELS:
        return True
    if any(tok in low for tok in _EXCLUDED_MODEL_TOKENS):
        return True
    return False


def _rank_vision_model(name: str) -> Optional[Tuple[int, float, str]]:
    low = (name or "").strip().lower().removeprefix("models/")
    if not low.startswith("gemini-") or _is_model_excluded(low):
        return None
    if low in PREFERRED_VISION_MODELS:
        return (0, float(PREFERRED_VISION_MODELS.index(low)), low)
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", low)
    ver = float(m.group(1)) if m else 0.0
    if 0.0 < ver < 2.0:
        return None
    if "flash" in low:
        return (1, -ver, low)
    if "pro" in low:
        return (2, -ver, low)
    return None


def _is_model_blacklisted(name: str) -> bool:
    clean = (name or "").strip().removeprefix("models/")
    if _is_model_excluded(clean):
        return True
    now = time.time()
    with _MODEL_LOCK:
        until = _MODEL_404_UNTIL.get(clean, 0.0)
        if until <= now:
            _MODEL_404_UNTIL.pop(clean, None)
            return False
        return True


def _blacklist_model(name: str, ttl: float = MODEL_404_BLACKLIST_TTL_SEC) -> None:
    clean = (name or "").strip().removeprefix("models/")
    if not clean:
        return
    with _MODEL_LOCK:
        _MODEL_404_UNTIL[clean] = time.time() + ttl


def discover_active_vision_models(keys: List[str], force: bool = False) -> List[str]:
    global _DISCOVERED_MODELS, _DISCOVERED_MODELS_TS
    now = time.time()
    with _MODEL_LOCK:
        if not force and _DISCOVERED_MODELS and (now - _DISCOVERED_MODELS_TS) < MODEL_DISCOVERY_CACHE_TTL_SEC:
            return [m for m in _DISCOVERED_MODELS if not _is_model_blacklisted(m)]

    for key in keys[:2]:
        try:
            url = f"{GEMINI_API_BASE_V1BETA}/models?key={key}&pageSize=200"
            resp = requests.get(
                url,
                headers={"Content-Type": "application/json", "x-goog-api-key": key},
                timeout=MODEL_DISCOVERY_TIMEOUT_SEC,
            )
            if resp.status_code == 200:
                scored: List[Tuple[Tuple[int, float, str], str]] = []
                seen: Set[str] = set()
                for item in (resp.json() or {}).get("models") or []:
                    if not isinstance(item, dict):
                        continue
                    if "generateContent" not in (item.get("supportedGenerationMethods") or []):
                        continue
                    nm = str(item.get("name") or "").strip().removeprefix("models/")
                    if not nm or nm in seen:
                        continue
                    rk = _rank_vision_model(nm)
                    if rk is not None:
                        seen.add(nm)
                        scored.append((rk, nm))
                scored.sort(key=lambda x: x[0])
                ranked = [nm for _, nm in scored]
                if ranked:
                    with _MODEL_LOCK:
                        _DISCOVERED_MODELS = ranked
                        _DISCOVERED_MODELS_TS = time.time()
                    return [m for m in ranked if not _is_model_blacklisted(m)] or ranked
            elif resp.status_code in (401, 403) and _gkm is not None:
                _gkm.report_key_error(key, status_code=resp.status_code, error_text=resp.text or "")
        except Exception:
            continue

    active = [m for m in PREFERRED_VISION_MODELS if not _is_model_blacklisted(m)]
    return active or list(PREFERRED_VISION_MODELS)


def _optimize_image_for_vision(image_bytes: bytes, max_side: int = 1600) -> Tuple[bytes, str]:
    """Resizes oversized camera photos cleanly in RAM for fast Gemini Vision analysis under Vercel timeout."""
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(image_bytes))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        w, h = img.size
        if max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85, optimize=True)
        return buf.getvalue(), "image/jpeg"
    except Exception:
        return image_bytes, "image/jpeg"


def _extract_json_from_text(raw_text: str) -> Optional[Dict[str, Any]]:
    txt = (raw_text or "").strip()
    if not txt:
        return None
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt).strip()
    try:
        obj = json.loads(txt)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", txt)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


SCIENCE_VISION_PROMPT = """អ្នកគឺជាអ្នកជំនាញគរុកោសល្យវិទ្យាសាស្ត្រក្រសួងអប់រំ យុវជន និងកីឡា កម្ពុជា។
សូមអានរូបភាពទំព័រសៀវភៅមេរៀនវិទ្យាសាស្ត្រ (ឬខ្លឹមសារមេរៀនដែលអ្នកប្រើផ្ដល់ជូន) យ៉ាងល្អិតល្អន់ រួចបង្កើត «កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រតាមបែបរិះរក (Inquiry-Based Science Lesson Plan)» ជាទម្រង់ Strict JSON សុទ្ធ (ហាមដាក់ Markdown ឬអត្ថបទក្រៅ JSON និងហាមលាយអក្សរថៃដាច់ខាត)។

ច្បាប់សំខាន់ៗ៖
1. ដកស្រង់ព័ត៌មានពិតប្រាកដពីរូបភាពមេរៀន៖ កម្រិតថ្នាក់ (ថ្នាក់ទី១ ដល់ ថ្នាក់ទី១២ ជាលេខខ្មែរ), មេរៀនទី, ចំណងជើងមេរៀន, ចំណងជើងរង (ឧ. ក. ...), លេខទំព័រ, វត្ថុ/រូបភាពជាក់ស្ដែងដែលឃើញក្នុងទំព័រសៀវភៅ, និងខ្លឹមសារវិទ្យាសាស្ត្រត្រឹមត្រូវតាមកម្រិតថ្នាក់។
2. `materials.method` ត្រូវតែជា `"តាមបែបរិះរក"` ជានិច្ច។
3. ប្រើភាសាខ្មែរផ្លូវការសម្រាប់កិច្ចតែងការបង្រៀន (ប្រើលេខខ្មែរ ០១២៣៤៥៦៧៨៩)។
4. ប្រសិនបើអ្នកប្រើមិនបានបញ្ជាក់កាលបរិច្ឆេទ សូមដាក់ `"ថ្ងៃ .......... ខែ .......... ឆ្នាំ .......... ព.ស .......... ត្រូវនឹងថ្ងៃទី ..... ខែ .......... ឆ្នាំ .........."`។
5. `step3_new_lesson.teacher_synthesis` និង `step3_new_lesson.conclusion` ត្រូវសង្ខេបខ្លឹមសារវិទ្យាសាស្ត្រស្នូលឱ្យច្បាស់លាស់ ត្រឹមត្រូវ ងាយឱ្យសិស្សអាននិងកត់ត្រា។

ត្រូវបញ្ជូនត្រឡប់តែ JSON តាម Schema ខាងក្រោមនេះគត់៖
{
  "grade_label": "ថ្នាក់ទី...",
  "date_khmer": "ថ្ងៃ .......... ខែ .......... ឆ្នាំ .......... ព.ស .......... ត្រូវនឹងថ្ងៃទី ..... ខែ .......... ឆ្នាំ ..........",
  "lesson_number_label": "មេរៀនទី...",
  "lesson_title": "ចំណងជើងមេរៀនធំ",
  "lesson_number_title": "មេរៀនទី... ៖ ចំណងជើងមេរៀនធំ",
  "sub_title": "ក. ចំណងជើងរងមេរៀន",
  "duration": "៤០ នាទី (បឋម) ឬ ៥០ នាទី (មធ្យម)",
  "reference": "សៀវភៅសិស្សវិទ្យាសាស្ត្រ ... ថ្នាក់ទី... ទំព័រទី...",
  "objectives": {
    "knowledge": "សិស្សប្រាប់បាន/ពន្យល់បានពី... តាមរយៈការណែនាំ និងសំណួរបំផុសរបស់គ្រូ ។",
    "skills": "សិស្សកំណត់បាន/ប្រៀបធៀបបាន/អនុវត្តបានពី... បានត្រឹមត្រូវតាមរយៈការងារក្រុម ។",
    "attitude": "បណ្តុះស្មារតីសិស្សឱ្យ... ។"
  },
  "materials": {
    "teacher": "សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ ... ។",
    "student": "សៀវភៅសិស្ស សម្ភារៈសិក្សា ...",
    "method": "តាមបែបរិះរក"
  },
  "step2_review": {
    "prev_lesson_title": "ចំណងជើងមេរៀនមុនពាក់ព័ន្ធ",
    "review_q": "សំណួររំឭកមេរៀនចាស់ ១–២ សំណួរ?",
    "review_answer": "ចម្លើយសង្ខេបខ្លឹមសាររំឭក",
    "review_student_answer": "ចម្លើយសិស្សឆ្លើយតប",
    "hook_teacher": "សកម្មភាព ឬសំណួរទំនាក់ទំនងមេរៀនថ្មី?",
    "hook_answer": "ចម្លើយទំនាក់ទំនងខ្លី",
    "hook_student_answer": "ចម្លើយសិស្ស"
  },
  "step3_new_lesson": {
    "image_obs_q": "តើប្អូនឃើញអ្វីខ្លះនៅក្នុងរូបភាព?",
    "image_obs_items": "វត្ថុ/រូបភាពពិតដែលឃើញក្នុងទំព័រសៀវភៅ...",
    "key_question": "សំណួរគន្លឹះចំខ្លឹមសារមេរៀន ?",
    "student_predictions": "ចម្លើយប៉ាន់ស្មានសំណួរគន្លឹះរបស់សិស្ស ...",
    "group_question": "សំណួរក្រុមសម្រាប់សិស្សពិភាក្សា ?",
    "group_answers": "ចម្លើយក្រុមសិស្សលម្អិតត្រឹមត្រូវតាមខ្លឹមសារមេរៀន",
    "teacher_synthesis": "ខ្លឹមសារគ្រូសំយោគចម្លើយក្រុមសិស្សឱ្យត្រឹមត្រូវ",
    "conclusion": "សេចក្តីសន្និដ្ឋានស្នូលនៃមេរៀន"
  },
  "step4_reinforcement": {
    "game_activity": "លេងល្បែងជាមួយគ្រូ (ឬសំណួរពង្រឹងខ្លី)",
    "read_activity": "សេចក្តីសន្និដ្ឋាន",
    "copy_activity": "សេចក្តីសន្និដ្ឋាន"
  },
  "step5_homework": {
    "homework_task": "កិច្ចការផ្ទះជាក់ស្ដែងទាក់ទងនឹងមេរៀន ។",
    "advice_teacher": "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
    "advice_content": "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង ។"
  }
}"""


def analyze_science_lesson_with_gemini(
    image_bytes: Optional[bytes] = None,
    hint_text: str = "",
    user_prefs: Optional[Dict[str, str]] = None,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Analyzes a science textbook photo (and/or text lesson request) via Gemini Vision REST API
    using `gemini_key_manager` and active auto-discovered fast models (`thinkingBudget: 0`).
    Returns `(normalized_lesson_data, model_used_or_error)`.
    """
    keys = _get_ordered_keys()
    if not keys:
        return None, "មិនទាន់បានកំណត់ GEMINI_API_KEY ទេ។"

    models_to_try = list(discover_active_vision_models(keys, force=False))
    parts: List[Dict[str, Any]] = []
    if image_bytes:
        opt_bytes, mime = _optimize_image_for_vision(image_bytes)
        parts.append({
            "inline_data": {
                "mime_type": mime,
                "data": base64.b64encode(opt_bytes).decode("ascii"),
            }
        })

    user_note = f"\n\nព័ត៌មានបន្ថែមពីគ្រូ៖ {hint_text.strip()}" if (hint_text or "").strip() else ""
    parts.append({"text": SCIENCE_VISION_PROMPT + user_note})

    last_err = ""
    did_rediscover = False
    idx = 0
    while idx < len(models_to_try):
        model_name = models_to_try[idx]
        idx += 1
        if _is_model_blacklisted(model_name):
            continue

        gen_cfg: Dict[str, Any] = {
            "temperature": 0.25,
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
            }
            try:
                resp = requests.post(url, json=payload, headers=headers, timeout=GEMINI_VISION_TIMEOUT_SEC)
                if resp.status_code == 400 and "thinkingConfig" in payload["generationConfig"]:
                    payload["generationConfig"].pop("thinkingConfig", None)
                    resp = requests.post(url, json=payload, headers=headers, timeout=GEMINI_VISION_TIMEOUT_SEC)
                if resp.status_code == 400 and "responseMimeType" in payload["generationConfig"]:
                    payload["generationConfig"].pop("responseMimeType", None)
                    resp = requests.post(url, json=payload, headers=headers, timeout=GEMINI_VISION_TIMEOUT_SEC)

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
                            return normalize_lesson_data(parsed, user_prefs=user_prefs, hint_text=hint_text), model_name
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
# Word (.docx) Generator — 100% Exact Inquiry-Based Science Layout
# ---------------------------------------------------------------------------

def _docx_set_run_font(
    run: Any,
    font_name: str,
    size_pt: float,
    bold: bool = False,
    underline: bool = False,
) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt

    run.bold = bold
    run.underline = underline
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:ascii"), font_name)
    rFonts.set(qn("w:hAnsi"), font_name)
    rFonts.set(qn("w:cs"), font_name)
    rFonts.set(qn("w:eastAsia"), font_name)

    sz_half = str(int(round(size_pt * 2)))
    for tag in ("w:sz", "w:szCs"):
        el = rPr.find(qn(tag))
        if el is None:
            el = OxmlElement(tag)
            rPr.append(el)
        el.set(qn("w:val"), sz_half)


def _docx_remove_table_borders(table: Any) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tblPr = table._tbl.tblPr
    borders = tblPr.find(qn("w:tblBorders"))
    if borders is not None:
        tblPr.remove(borders)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "none")
        borders.append(el)
    tblPr.append(borders)


def _docx_set_table_borders(table: Any, color: str = "222222", sz: str = "6") -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tblPr = table._tbl.tblPr
    borders = tblPr.find(qn("w:tblBorders"))
    if borders is not None:
        tblPr.remove(borders)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), sz)
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tblPr.append(borders)


def _docx_set_cell_shading(cell: Any, fill_hex: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tcPr = cell._tc.get_or_add_tcPr()
    shd = tcPr.find(qn("w:shd"))
    if shd is not None:
        tcPr.remove(shd)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tcPr.append(shd)


def _docx_set_cell_margins(cell: Any, top: int = 55, bottom: int = 55, left: int = 85, right: int = 85) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = tcPr.find(qn("w:tcMar"))
    if tcMar is not None:
        tcPr.remove(tcMar)
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def _docx_set_row_cant_split(row: Any) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    trPr = row._tr.get_or_add_trPr()
    if trPr.find(qn("w:cantSplit")) is None:
        trPr.append(OxmlElement("w:cantSplit"))


def _docx_set_row_header(row: Any) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    trPr = row._tr.get_or_add_trPr()
    if trPr.find(qn("w:tblHeader")) is None:
        trPr.append(OxmlElement("w:tblHeader"))


def _docx_add_page_number_field(paragraph: Any, font_name: str = "Khmer OS Battambang", size_pt: float = 10.5) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    r_begin = paragraph.add_run()
    _docx_set_run_font(r_begin, font_name, size_pt)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    r_begin._r.append(fld_begin)

    r_instr = paragraph.add_run()
    _docx_set_run_font(r_instr, font_name, size_pt)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    r_instr._r.append(instr)

    r_sep = paragraph.add_run()
    _docx_set_run_font(r_sep, font_name, size_pt)
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    r_sep._r.append(fld_sep)

    r_end = paragraph.add_run()
    _docx_set_run_font(r_end, font_name, size_pt)
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    r_end._r.append(fld_end)


def _docx_add_p(
    container: Any,
    text: str,
    font_name: str = "Khmer OS Battambang",
    size_pt: float = 10.0,
    bold: bool = False,
    underline: bool = False,
    align: Any = None,
    space_before: float = 0.0,
    space_after: float = 2.0,
    boxed: bool = False,
) -> Any:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt

    p = container.add_paragraph()
    if align is not None:
        p.alignment = align
    pf = p.paragraph_format
    pf.space_before = Pt(space_before)
    pf.space_after = Pt(space_after)
    pf.line_spacing = 1.15

    if boxed:
        pPr = p._p.get_or_add_pPr()
        pBdr = OxmlElement("w:pBdr")
        for edge in ("top", "left", "bottom", "right"):
            b = OxmlElement(f"w:{edge}")
            b.set(qn("w:val"), "single")
            b.set(qn("w:sz"), "6")
            b.set(qn("w:space"), "4")
            b.set(qn("w:color"), "222222")
            pBdr.append(b)
        pPr.append(pBdr)

    run = p.add_run(text)
    _docx_set_run_font(run, font_name, size_pt, bold=bold, underline=underline)
    return p


def _docx_clear_first_p(cell: Any) -> None:
    if cell.paragraphs:
        p0 = cell.paragraphs[0]
        p0._element.getparent().remove(p0._element)


def _docx_add_kv_rows(
    doc: Any,
    rows_data: List[Tuple[str, str]],
    col_widths_in: Tuple[float, float, float],
    indent_in: float = 0.0,
    size_pt: float = 10.0,
) -> None:
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches

    tbl = doc.add_table(rows=len(rows_data), cols=3)
    tbl.alignment = WD_TABLE_ALIGNMENT.LEFT
    tbl.autofit = False
    _docx_remove_table_borders(tbl)

    if indent_in > 0:
        tblPr = tbl._tbl.tblPr
        tblInd = OxmlElement("w:tblInd")
        tblInd.set(qn("w:w"), str(int(round(indent_in * 1440))))
        tblInd.set(qn("w:type"), "dxa")
        tblPr.append(tblInd)

    for r_idx, (label, value) in enumerate(rows_data):
        row = tbl.rows[r_idx]
        _docx_set_row_cant_split(row)
        vals = (label, "៖", value)
        for c_idx, txt in enumerate(vals):
            cell = row.cells[c_idx]
            cell.width = Inches(col_widths_in[c_idx])
            _docx_set_cell_margins(cell, top=18, bottom=18, left=25, right=25)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = 0
            p.paragraph_format.space_after = 0
            p.paragraph_format.line_spacing = 1.15
            run = p.add_run(txt)
            _docx_set_run_font(run, "Khmer OS Battambang", size_pt)


def _make_thumbnail_bytes(image_bytes: bytes, max_w: int = 360, max_h: int = 190) -> Optional[bytes]:
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(image_bytes))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82, optimize=True)
        return buf.getvalue()
    except Exception:
        return None


def generate_science_lesson_docx(
    lesson_data: Dict[str, Any],
    output_path: Optional[str] = None,
    textbook_image_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Generates an official A4 Word (`.docx`) Inquiry-Based Science Lesson Plan
    matching the 100% exact layout (Khmer OS Moul Light + Khmer OS Battambang,
    Running Header & Footer with PAGE field, aligned `៖` metadata/objectives/materials,
    3-column 5-step table with repeating header row, `cantSplit`, and bordered Conclusion boxes).
    """
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Mm, Pt

    d = lesson_data
    obj = d["objectives"]
    mat = d["materials"]
    s2 = d["step2_review"]
    s3 = d["step3_new_lesson"]
    s4 = d["step4_reinforcement"]
    s5 = d["step5_homework"]

    doc = Document()

    # A4 page setup with clean margins matching the template
    section = doc.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Inches(0.65)
    section.bottom_margin = Inches(0.62)
    section.left_margin = Inches(0.58)
    section.right_margin = Inches(0.58)
    section.header_distance = Inches(0.24)
    section.footer_distance = Inches(0.24)

    # Set default Normal style font to Khmer OS Battambang
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Khmer OS Battambang"
    normal_style.font.size = Pt(10)

    # --- Running Header (every page) ---
    header = section.header
    if header.paragraphs:
        header.paragraphs[0]._element.getparent().remove(header.paragraphs[0]._element)
    htbl = header.add_table(rows=1, cols=2, width=Inches(7.10))
    htbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    htbl.autofit = False
    _docx_remove_table_borders(htbl)
    # Add subtle bottom border under header row
    htbl_pr = htbl._tbl.tblPr
    hbdr = htbl_pr.find(qn("w:tblBorders"))
    if hbdr is not None:
        b_el = hbdr.find(qn("w:bottom"))
        if b_el is not None:
            b_el.set(qn("w:val"), "single")
            b_el.set(qn("w:sz"), "4")
            b_el.set(qn("w:color"), "888888")

    hc0, hc1 = htbl.rows[0].cells[0], htbl.rows[0].cells[1]
    hc0.width = Inches(4.30)
    hc1.width = Inches(2.80)
    _docx_set_cell_margins(hc0, top=0, bottom=40, left=0, right=40)
    _docx_set_cell_margins(hc1, top=0, bottom=40, left=40, right=0)

    hp0 = hc0.paragraphs[0]
    hp0.alignment = WD_ALIGN_PARAGRAPH.LEFT
    hp0.paragraph_format.space_after = Pt(0)
    hr0 = hp0.add_run(f"កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ{d['grade_label']}")
    _docx_set_run_font(hr0, "Khmer OS Moul Light", 11.0, bold=False)

    hp1 = hc1.paragraphs[0]
    hp1.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hp1.paragraph_format.space_after = Pt(0)
    hr1 = hp1.add_run(d["school_name"])
    _docx_set_run_font(hr1, "Khmer OS Moul Light", 11.0, bold=False)

    # --- Running Footer (every page) ---
    footer = section.footer
    if footer.paragraphs:
        footer.paragraphs[0]._element.getparent().remove(footer.paragraphs[0]._element)
    ftbl = footer.add_table(rows=1, cols=2, width=Inches(7.10))
    ftbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    ftbl.autofit = False
    _docx_remove_table_borders(ftbl)
    fc0, fc1 = ftbl.rows[0].cells[0], ftbl.rows[0].cells[1]
    fc0.width = Inches(5.90)
    fc1.width = Inches(1.20)
    _docx_set_cell_margins(fc0, top=20, bottom=0, left=0, right=20)
    _docx_set_cell_margins(fc1, top=20, bottom=0, left=20, right=0)

    fp0 = fc0.paragraphs[0]
    fp0.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fp0.paragraph_format.space_after = Pt(0)
    fr0 = fp0.add_run(d["teacher_credit"])
    _docx_set_run_font(fr0, "Khmer OS Moul Light", 10.5, bold=False)

    fp1 = fc1.paragraphs[0]
    fp1.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    fp1.paragraph_format.space_after = Pt(0)
    _docx_add_page_number_field(fp1, font_name="Khmer OS Battambang", size_pt=10.5)

    # --- Main Document Title ---
    _docx_add_p(
        doc,
        "កិច្ចតែងការបង្រៀន",
        font_name="Khmer OS Moul Light",
        size_pt=12.0,
        bold=False,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=2.0,
        space_after=4.0,
    )

    # --- Metadata Block (aligned `៖`) ---
    _docx_add_kv_rows(
        doc,
        [
            ("❖ កាលបរិច្ឆេទ", d["date_khmer"]),
            (f"❖ {d['lesson_number_label']}", d["lesson_title"]),
            ("❖ ចំណងជើងមេរៀន", d["sub_title"]),
            ("❖ រយៈពេល", d["duration"]),
            ("❖ ឯកសារយោង", d["reference"]),
        ],
        col_widths_in=(1.65, 0.22, 5.23),
        indent_in=0.10,
        size_pt=10.0,
    )

    # --- 1. វត្ថុបំណង ---
    _docx_add_p(
        doc,
        "1. វត្ថុបំណង",
        font_name="Khmer OS Battambang",
        size_pt=10.5,
        bold=True,
        space_before=4.0,
        space_after=1.0,
    )
    _docx_add_kv_rows(
        doc,
        [
            ("➢ វិជ្ជាសម្បទា", obj["knowledge"]),
            ("➢ បំណិនសម្បទា", obj["skills"]),
            ("➢ ចរិយាសម្បទា", obj["attitude"]),
        ],
        col_widths_in=(1.42, 0.22, 5.16),
        indent_in=0.30,
        size_pt=10.0,
    )

    # --- 2. សម្ភារឧបទ្ទេស ---
    _docx_add_p(
        doc,
        "2. សម្ភារឧបទ្ទេស",
        font_name="Khmer OS Battambang",
        size_pt=10.5,
        bold=True,
        space_before=4.0,
        space_after=1.0,
    )
    _docx_add_kv_rows(
        doc,
        [
            ("➢ ចំពោះគ្រូ", mat["teacher"]),
            ("➢ ចំពោះសិស្ស", mat["student"]),
            ("➢ វិធីសាស្ត្របង្រៀន", mat["method"]),
        ],
        col_widths_in=(1.42, 0.22, 5.16),
        indent_in=0.30,
        size_pt=10.0,
    )

    # --- 3. ដំណើរការបង្រៀន ---
    _docx_add_p(
        doc,
        "3. ដំណើរការបង្រៀន",
        font_name="Khmer OS Battambang",
        size_pt=10.5,
        bold=True,
        space_before=4.0,
        space_after=3.0,
    )

    # 3-Column Table (28% | 44% | 28% = 1.99" | 3.12" | 1.99" -> 7.10")
    col_w = (1.99, 3.12, 1.99)
    tbl = doc.add_table(rows=1, cols=3)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _docx_set_table_borders(tbl, color="222222", sz="6")

    # Header Row (repeating across pages)
    hdr_row = tbl.rows[0]
    _docx_set_row_header(hdr_row)
    _docx_set_row_cant_split(hdr_row)
    for i, htxt in enumerate(("សកម្មភាពគ្រូ", "ខ្លឹមសារមេរៀន", "សកម្មភាពសិស្ស")):
        cell = hdr_row.cells[i]
        cell.width = Inches(col_w[i])
        _docx_set_cell_shading(cell, "EEF2F6")
        _docx_set_cell_margins(cell, top=55, bottom=55, left=70, right=70)
        _docx_clear_first_p(cell)
        _docx_add_p(
            cell,
            htxt,
            font_name="Khmer OS Battambang",
            size_pt=10.5,
            bold=True,
            underline=True,
            align=WD_ALIGN_PARAGRAPH.CENTER,
            space_after=0.0,
        )

    def _new_3col_row() -> Tuple[Any, Any, Any]:
        row = tbl.add_row()
        _docx_set_row_cant_split(row)
        cells = (row.cells[0], row.cells[1], row.cells[2])
        for ci, c in enumerate(cells):
            c.width = Inches(col_w[ci])
            _docx_set_cell_margins(c, top=55, bottom=55, left=75, right=75)
            _docx_clear_first_p(c)
        return cells

    def _add_lines(cell: Any, lines: List[str], align: Any = WD_ALIGN_PARAGRAPH.LEFT) -> None:
        for ln in lines:
            _docx_add_p(cell, ln, size_pt=9.8, align=align, space_after=3.0)

    # --- STEP 1: រដ្ឋបាលថ្នាក់ ---
    c0, c1, c2 = _new_3col_row()
    _add_lines(c0, ["- ត្រួតពិនិត្យ វត្តមាន អនាម័យ សណ្តាប់ធ្នាប់"])
    _docx_add_p(c1, "ជំហានទី១ រដ្ឋបាលថ្នាក់", font_name="Khmer OS Moul Light", size_pt=9.5, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, "វត្តមាន អនាម័យ សណ្តាប់ធ្នាប់", size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=0.0)
    _add_lines(c2, ["-ប្រធានថ្នាក់រាយការណ៍"])

    # --- STEP 2: កែកិច្ចការចាស់ ---
    c0, c1, c2 = _new_3col_row()
    _add_lines(c0, [
        "-ឱ្យសិស្សប្រមូលសៀវភៅដាក់កែ",
        "-តើមេរៀនថ្ងៃមុនយើងរៀនពីអ្វី?",
        f"-{s2['review_q'].lstrip('- ')}",
        f"- {s2['hook_teacher'].lstrip('- ')}",
    ])
    _docx_add_p(c1, "ជំហានទី២ កែកិច្ចការចាស់", font_name="Khmer OS Moul Light", size_pt=9.5, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, "កិច្ចការផ្ទះ", size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=3.0)
    _docx_add_p(c1, "រំឭកមេរៀនចាស់", font_name="Khmer OS Battambang", size_pt=9.8, bold=True, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s2["prev_lesson_title"], size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s2["review_answer"], size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=5.0)
    _docx_add_p(c1, "ទំនាក់ទំនងមេរៀនថ្មី", font_name="Khmer OS Battambang", size_pt=9.8, bold=True, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s2["hook_answer"], size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=0.0)
    _add_lines(c2, [
        "-ប្រមូលដាក់កែ",
        f"-{s2['prev_lesson_title'].lstrip('- ')}",
        f"-{s2['review_student_answer'].lstrip('- ')}",
        f"-{s2['hook_student_answer'].lstrip('- ')}",
    ])

    # --- STEP 3 (Part 1): មេរៀនថ្មី + សង្កេតរូបភាព ---
    c0, c1, c2 = _new_3col_row()
    _add_lines(c0, [
        "-សរសេរចំណងជើងដាក់លើក្តារខៀន និង ឱ្យសិស្សអានចំណងជើងមេរៀន",
        "-គ្រូបង្ហាញវត្ថុបំណង និង អានវត្ថុបំណង",
        "-បង្ហាញរូបភាពឱ្យសិស្សសង្កេត",
        f"-{s3['image_obs_q'].lstrip('- ')}",
    ])
    _docx_add_p(c1, "ជំហានទី៣ មេរៀនថ្មី", font_name="Khmer OS Moul Light", size_pt=9.5, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, d["lesson_number_title"], font_name="Khmer OS Battambang", size_pt=9.8, bold=True, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=1.0)
    _docx_add_p(c1, d["sub_title"], font_name="Khmer OS Battambang", size_pt=9.8, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, "បិទវត្ថុបំណងលើក្តារខៀន", size_pt=9.6, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=3.0)
    if textbook_image_bytes:
        thumb = _make_thumbnail_bytes(textbook_image_bytes, max_w=320, max_h=140)
        if thumb:
            p_img = c1.add_paragraph()
            p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_img.paragraph_format.space_before = Pt(2)
            p_img.paragraph_format.space_after = Pt(3)
            p_img.add_run().add_picture(io.BytesIO(thumb), width=Inches(1.85))
    _docx_add_p(c1, s3["image_obs_items"], size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=0.0)
    _add_lines(c2, [
        "-សង្កេតដោយយកចិត្តទុកដាក់ និង អាន",
        "-ស្តាប់",
        "-សង្កេតរូបភាព",
        f"-{s3['image_obs_items'].lstrip('- ')}",
    ])

    # --- STEP 3 KEY QUESTION BANNER (Full-width merged row matching Page 2 top) ---
    banner_row = tbl.add_row()
    _docx_set_row_cant_split(banner_row)
    merged_cell = banner_row.cells[0].merge(banner_row.cells[2])
    merged_cell.width = Inches(sum(col_w))
    _docx_set_cell_shading(merged_cell, "F8FAFC")
    _docx_set_cell_margins(merged_cell, top=50, bottom=50, left=80, right=80)
    _docx_clear_first_p(merged_cell)
    _docx_add_p(merged_cell, "សំណួរគន្លឹះ៖", font_name="Khmer OS Battambang", size_pt=10.0, bold=True, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(merged_cell, s3["key_question"], font_name="Khmer OS Battambang", size_pt=10.2, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=0.0)

    # --- STEP 3 (Part 2): ដំណើរការរិះរក (Inquiry Cycle) ---
    c0, c1, c2 = _new_3col_row()
    _add_lines(c0, [
        "-ឱ្យសិស្សអានសំណួរគន្លឹះ ២ ឬ ៣ នាក់",
        "-ឱ្យសិស្សប៉ាន់ស្មានសំណួរគន្លឹះ",
        "-គ្រូចែកសិស្សជាបួនក្រុម និង ចែកផ្ទាំងសំណួរដល់ក្រុមសិស្ស",
        "-ឱ្យក្រុមសិស្សឡើងបិទចម្លើយ និង អានលើក្តារខៀន",
        "-គ្រូសំយោគចម្លើយក្រុមសិស្ស",
        "-ឱ្យសិស្សអានសេចក្តីសន្និដ្ឋានឮ ២ ឬ ៣ នាក់",
    ])
    _docx_add_p(c1, s3["key_question"], font_name="Khmer OS Battambang", size_pt=9.8, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=4.0)
    _docx_add_p(c1, s3["student_predictions"], size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=5.0)
    _docx_add_p(c1, "សំណួរក្រុម", font_name="Khmer OS Battambang", size_pt=9.8, bold=True, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=1.0)
    _docx_add_p(c1, s3["group_question"], font_name="Khmer OS Battambang", size_pt=9.8, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=5.0)
    _docx_add_p(c1, "ចម្លើយក្រុមសិស្ស", font_name="Khmer OS Battambang", size_pt=9.8, bold=True, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s3["group_answers"], size_pt=9.6, align=WD_ALIGN_PARAGRAPH.LEFT, space_after=6.0)
    _docx_add_p(c1, "សេចក្តីសន្និដ្ឋាន", font_name="Khmer OS Battambang", size_pt=9.8, bold=True, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s3["teacher_synthesis"], size_pt=9.6, align=WD_ALIGN_PARAGRAPH.LEFT, space_after=6.0, boxed=True)
    _docx_add_p(c1, "សេចក្តីសន្និដ្ឋាន", font_name="Khmer OS Battambang", size_pt=9.8, bold=True, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s3["conclusion"], size_pt=9.6, align=WD_ALIGN_PARAGRAPH.LEFT, space_after=2.0, boxed=True)

    _add_lines(c2, [
        "-អាន",
        f"-{s3['student_predictions'].lstrip('- ')}",
        "-ចូលក្រុមពិភាក្សា",
        f"-{s3['group_answers'].lstrip('- ')}",
        "-ស្តាប់តាមការណែនាំរបស់គ្រូ",
        "-អានឮ",
    ])

    # --- STEP 4: ពង្រឹងពុទ្ធិ ---
    c0, c1, c2 = _new_3col_row()
    _add_lines(c0, [
        "-គ្រូនាំសិស្សលេងល្បែង",
        "-ឱ្យសិស្សអានប្រណាំងគ្នា",
        "-ឱ្យសិស្សកត់មេរៀន",
    ])
    _docx_add_p(c1, "ជំហានទី៤ ពង្រឹងពុទ្ធិ", font_name="Khmer OS Moul Light", size_pt=9.5, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s4["game_activity"], size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s4["read_activity"], size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s4["copy_activity"], size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=0.0)
    _add_lines(c2, [
        f"-{s4['game_activity'].lstrip('- ')}",
        "-អានប្រណាំងគ្នា",
        "-សិស្សកត់មេរៀន",
    ])

    # --- STEP 5: កិច្ចការផ្ទះ & បណ្តាំផ្ញើ ---
    c0, c1, c2 = _new_3col_row()
    _add_lines(c0, [
        "-គ្រូដាក់កិច្ចការផ្ទះឱ្យសិស្សធ្វើ",
        s5["advice_teacher"],
    ])
    _docx_add_p(c1, "ជំហានទី៥ កិច្ចការផ្ទះ", font_name="Khmer OS Moul Light", size_pt=9.5, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s5["homework_task"], size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=4.0)
    _docx_add_p(c1, "បណ្តាំផ្ញើ", font_name="Khmer OS Battambang", size_pt=9.8, bold=True, underline=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2.0)
    _docx_add_p(c1, s5["advice_content"], size_pt=9.8, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=0.0)
    _add_lines(c2, [
        "-កត់ត្រា",
        "-បាទ/ចាស!",
    ])

    out_buf = io.BytesIO()
    doc.save(out_buf)
    raw_bytes = out_buf.getvalue()
    if output_path:
        with open(output_path, "wb") as fh:
            fh.write(raw_bytes)
    return raw_bytes


# ---------------------------------------------------------------------------
# PDF (.pdf) Generator — fpdf2 + uharfbuzz (Khmer Text Shaping 100% Intact)
# ---------------------------------------------------------------------------

def generate_science_lesson_pdf(
    lesson_data: Dict[str, Any],
    output_path: Optional[str] = None,
    textbook_image_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Generates an A4 PDF matching the Word layout 100% using `fpdf2` + `uharfbuzz`
    (`pdf.set_text_shaping(True)`) with genuine bundled Khmer OS TTF fonts, Running Header,
    Running Footer + page number, aligned `៖` Metadata/Objectives/Materials, and 3-column
    5-step Inquiry table with repeating header row across page breaks & bordered Conclusion boxes.
    """
    from fpdf import FPDF

    fonts = resolve_font_paths()
    if not fonts["regular"]:
        raise RuntimeError("មិនអាចរកឃើញ Font ខ្មែរ (KhmerOSBattambang.ttf) ក្នុង assets/fonts/ ទេ។")

    d = lesson_data
    obj = d["objectives"]
    mat = d["materials"]
    s2 = d["step2_review"]
    s3 = d["step3_new_lesson"]
    s4 = d["step4_reinforcement"]
    s5 = d["step5_homework"]

    LEFT_M = 14.0
    RIGHT_M = 14.0
    TOP_M = 20.0
    BOTTOM_M = 18.0
    CONTENT_W = 210.0 - LEFT_M - RIGHT_M  # 182.0 mm
    COL_W = (CONTENT_W * 0.28, CONTENT_W * 0.44, CONTENT_W * 0.28)  # (50.96, 80.08, 50.96)

    class _SciencePDF(FPDF):
        def header(self) -> None:
            self.set_y(7.5)
            self.set_font("KhMoul", "", 10.5)
            self.set_text_color(15, 15, 15)
            self.set_x(LEFT_M)
            self.cell(CONTENT_W * 0.60, 6.5, f"កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ{d['grade_label']}", align="L")
            self.cell(CONTENT_W * 0.40, 6.5, d["school_name"], align="R", new_x="LMARGIN", new_y="NEXT")
            # Subtle divider line under running header
            y_line = self.get_y() + 1.0
            self.set_draw_color(140, 140, 140)
            self.set_line_width(0.25)
            self.line(LEFT_M, y_line, LEFT_M + CONTENT_W, y_line)
            self.set_draw_color(34, 34, 34)
            self.set_y(TOP_M)

        def footer(self) -> None:
            self.set_y(-13.5)
            self.set_font("KhMoul", "", 10.0)
            self.set_text_color(15, 15, 15)
            self.set_x(LEFT_M)
            self.cell(CONTENT_W * 0.85, 6.5, d["teacher_credit"], align="L")
            self.set_font("KhBat", "", 10.0)
            self.cell(CONTENT_W * 0.15, 6.5, str(self.page_no()), align="R")

    pdf = _SciencePDF(orientation="P", unit="mm", format="A4")
    pdf.set_margins(LEFT_M, TOP_M, RIGHT_M)
    pdf.set_auto_page_break(auto=False, margin=BOTTOM_M)
    pdf.set_text_shaping(True)

    pdf.add_font("KhBat", "", fonts["regular"])
    pdf.add_font("KhBat", "B", fonts["bold"] or fonts["regular"])
    pdf.add_font("KhMoul", "", fonts["moul"] or fonts["regular"])
    pdf.add_font("KhMoul", "B", fonts["moul_bold"] or fonts["moul"] or fonts["regular"])

    pdf.add_page()
    PAGE_BOTTOM_Y = 297.0 - BOTTOM_M

    # --- Main Title ---
    pdf.set_font("KhMoul", "", 12.0)
    pdf.set_x(LEFT_M)
    pdf.cell(CONTENT_W, 7.5, "កិច្ចតែងការបង្រៀន", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1.2)

    def _draw_kv_block(items: List[Tuple[str, str]], x_start: float, label_w: float, colon_w: float = 5.5, font_sz: float = 9.8) -> None:
        val_w = (LEFT_M + CONTENT_W) - (x_start + label_w + colon_w)
        line_h = 5.3
        pdf.set_font("KhBat", "", font_sz)
        for lbl, val in items:
            y0 = pdf.get_y()
            pdf.set_xy(x_start, y0)
            pdf.cell(label_w, line_h, lbl, align="L")
            pdf.set_xy(x_start + label_w, y0)
            pdf.cell(colon_w, line_h, "៖", align="C")
            pdf.set_xy(x_start + label_w + colon_w, y0)
            pdf.multi_cell(val_w, line_h, val, align="L")
            y_end = max(y0 + line_h, pdf.get_y())
            pdf.set_y(y_end + 0.4)

    # --- Metadata ---
    _draw_kv_block(
        [
            ("• កាលបរិច្ឆេទ", d["date_khmer"]),
            (f"• {d['lesson_number_label']}", d["lesson_title"]),
            ("• ចំណងជើងមេរៀន", d["sub_title"]),
            ("• រយៈពេល", d["duration"]),
            ("• ឯកសារយោង", d["reference"]),
        ],
        x_start=LEFT_M + 2.0,
        label_w=38.0,
        font_sz=9.6,
    )

    # --- 1. វត្ថុបំណង ---
    pdf.ln(1.0)
    pdf.set_font("KhBat", "B", 10.0)
    pdf.set_x(LEFT_M + 6.0)
    pdf.cell(CONTENT_W - 6.0, 5.5, "1. វត្ថុបំណង", new_x="LMARGIN", new_y="NEXT")
    _draw_kv_block(
        [
            ("> វិជ្ជាសម្បទា", obj["knowledge"]),
            ("> បំណិនសម្បទា", obj["skills"]),
            ("> ចរិយាសម្បទា", obj["attitude"]),
        ],
        x_start=LEFT_M + 10.0,
        label_w=34.0,
        font_sz=9.5,
    )

    # --- 2. សម្ភារឧបទ្ទេស ---
    pdf.ln(0.8)
    pdf.set_font("KhBat", "B", 10.0)
    pdf.set_x(LEFT_M + 6.0)
    pdf.cell(CONTENT_W - 6.0, 5.5, "2. សម្ភារឧបទ្ទេស", new_x="LMARGIN", new_y="NEXT")
    _draw_kv_block(
        [
            ("> ចំពោះគ្រូ", mat["teacher"]),
            ("> ចំពោះសិស្ស", mat["student"]),
            ("> វិធីសាស្ត្របង្រៀន", mat["method"]),
        ],
        x_start=LEFT_M + 10.0,
        label_w=34.0,
        font_sz=9.5,
    )

    # --- 3. ដំណើរការបង្រៀន ---
    pdf.ln(1.0)
    pdf.set_font("KhBat", "B", 10.0)
    pdf.set_x(LEFT_M + 6.0)
    pdf.cell(CONTENT_W - 6.0, 5.8, "3. ដំណើរការបង្រៀន", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(0.5)

    # Rich cell block helper: each item is a dict:
    #   {"text": str, "font": "KhBat"|"KhMoul", "style": ""|"B"|"U"|"BU", "size": float, "align": "L"|"C", "boxed": bool, "gap": float}
    #   or {"image_bytes": bytes, "img_w": float, "img_h": float, "gap": float}
    CELL_PAD_X = 2.2
    CELL_PAD_Y = 2.0

    def _measure_block_height(blocks: List[Dict[str, Any]], cell_w: float) -> float:
        inner_w = max(10.0, cell_w - 2 * CELL_PAD_X)
        total_h = CELL_PAD_Y
        for blk in blocks:
            if "image_bytes" in blk:
                total_h += float(blk.get("img_h", 20.0)) + float(blk.get("gap", 1.5))
                continue
            font_fam = blk.get("font", "KhBat")
            style = blk.get("style", "")
            sz = float(blk.get("size", 9.0))
            lh = float(blk.get("lh", 4.7))
            boxed = bool(blk.get("boxed", False))
            txt_w = inner_w - (4.0 if boxed else 0.0)
            pdf.set_font(font_fam, style, sz)
            lines = pdf.multi_cell(txt_w, lh, blk.get("text", ""), dry_run=True, output="LINES")
            n_lines = max(1, len(lines))
            block_h = n_lines * lh + (3.2 if boxed else 0.0)
            total_h += block_h + float(blk.get("gap", 1.2))
        return total_h + CELL_PAD_Y

    def _draw_cell_blocks(blocks: List[Dict[str, Any]], x: float, y: float, cell_w: float) -> None:
        inner_w = max(10.0, cell_w - 2 * CELL_PAD_X)
        cur_y = y + CELL_PAD_Y
        for blk in blocks:
            if "image_bytes" in blk:
                img_w = min(inner_w, float(blk.get("img_w", 36.0)))
                img_h = float(blk.get("img_h", 20.0))
                img_x = x + (cell_w - img_w) / 2.0
                try:
                    pdf.image(io.BytesIO(blk["image_bytes"]), x=img_x, y=cur_y, w=img_w, h=img_h)
                except Exception:
                    pass
                cur_y += img_h + float(blk.get("gap", 1.5))
                continue

            font_fam = blk.get("font", "KhBat")
            style = blk.get("style", "")
            sz = float(blk.get("size", 9.0))
            lh = float(blk.get("lh", 4.7))
            align = blk.get("align", "L")
            boxed = bool(blk.get("boxed", False))
            pdf.set_font(font_fam, style, sz)

            if boxed:
                box_x = x + CELL_PAD_X + 0.5
                box_w = inner_w - 1.0
                txt_w = box_w - 3.0
                lines = pdf.multi_cell(txt_w, lh, blk.get("text", ""), dry_run=True, output="LINES")
                box_h = max(1, len(lines)) * lh + 3.0
                pdf.set_draw_color(40, 40, 40)
                pdf.set_line_width(0.30)
                try:
                    pdf.rect(box_x, cur_y, box_w, box_h, round_corners=True, corner_radius=2.0)
                except TypeError:
                    pdf.rect(box_x, cur_y, box_w, box_h)
                pdf.set_xy(box_x + 1.5, cur_y + 1.5)
                pdf.multi_cell(txt_w, lh, blk.get("text", ""), align=align)
                cur_y += box_h + float(blk.get("gap", 1.5))
            else:
                pdf.set_xy(x + CELL_PAD_X, cur_y)
                pdf.multi_cell(inner_w, lh, blk.get("text", ""), align=align)
                cur_y = pdf.get_y() + float(blk.get("gap", 1.2))

    def _draw_table_header_row() -> None:
        hdr_h = 7.8
        y0 = pdf.get_y()
        pdf.set_fill_color(238, 242, 246)
        pdf.set_draw_color(34, 34, 34)
        pdf.set_line_width(0.30)
        pdf.set_font("KhBat", "BU", 9.8)
        cx = LEFT_M
        for w, title in zip(COL_W, ("សកម្មភាពគ្រូ", "ខ្លឹមសារមេរៀន", "សកម្មភាពសិស្ស")):
            pdf.rect(cx, y0, w, hdr_h, style="DF")
            pdf.set_xy(cx, y0 + 1.5)
            pdf.cell(w, hdr_h - 3.0, title, align="C")
            cx += w
        pdf.set_y(y0 + hdr_h)

    def _draw_3col_row(b0: List[Dict[str, Any]], b1: List[Dict[str, Any]], b2: List[Dict[str, Any]]) -> None:
        h0 = _measure_block_height(b0, COL_W[0])
        h1 = _measure_block_height(b1, COL_W[1])
        h2 = _measure_block_height(b2, COL_W[2])
        row_h = max(h0, h1, h2, 8.0)

        if pdf.get_y() + row_h > PAGE_BOTTOM_Y:
            pdf.add_page()
            _draw_table_header_row()

        y0 = pdf.get_y()
        pdf.set_draw_color(34, 34, 34)
        pdf.set_line_width(0.28)
        cx = LEFT_M
        for w, blks in zip(COL_W, (b0, b1, b2)):
            pdf.rect(cx, y0, w, row_h)
            _draw_cell_blocks(blks, cx, y0, w)
            cx += w
        pdf.set_y(y0 + row_h)

    def _draw_merged_banner(title: str, subtitle: str) -> None:
        blks = [
            {"text": title, "font": "KhBat", "style": "BU", "size": 9.8, "align": "C", "gap": 1.0},
            {"text": subtitle, "font": "KhBat", "style": "B", "size": 10.0, "align": "C", "gap": 0.4},
        ]
        row_h = max(_measure_block_height(blks, CONTENT_W), 11.0)
        if pdf.get_y() + row_h > PAGE_BOTTOM_Y:
            pdf.add_page()
            _draw_table_header_row()
        y0 = pdf.get_y()
        pdf.set_fill_color(248, 250, 252)
        pdf.set_draw_color(34, 34, 34)
        pdf.set_line_width(0.28)
        pdf.rect(LEFT_M, y0, CONTENT_W, row_h, style="DF")
        _draw_cell_blocks(blks, LEFT_M, y0, CONTENT_W)
        pdf.set_y(y0 + row_h)

    def _L(lines: List[str], gap: float = 1.6) -> List[Dict[str, Any]]:
        return [{"text": ln, "font": "KhBat", "style": "", "size": 8.9, "lh": 4.6, "align": "L", "gap": gap} for ln in lines]

    # Draw Table Header
    _draw_table_header_row()

    # Step 1
    _draw_3col_row(
        _L(["- ត្រួតពិនិត្យ វត្តមាន អនាម័យ សណ្តាប់ធ្នាប់"]),
        [
            {"text": "ជំហានទី១ រដ្ឋបាលថ្នាក់", "font": "KhMoul", "style": "U", "size": 9.0, "lh": 5.0, "align": "C", "gap": 1.0},
            {"text": "វត្តមាន អនាម័យ សណ្តាប់ធ្នាប់", "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 0.4},
        ],
        _L(["-ប្រធានថ្នាក់រាយការណ៍"]),
    )

    # Step 2
    _draw_3col_row(
        _L([
            "-ឱ្យសិស្សប្រមូលសៀវភៅដាក់កែ",
            "-តើមេរៀនថ្ងៃមុនយើងរៀនពីអ្វី?",
            f"-{s2['review_q'].lstrip('- ')}",
            f"- {s2['hook_teacher'].lstrip('- ')}",
        ], gap=2.0),
        [
            {"text": "ជំហានទី២ កែកិច្ចការចាស់", "font": "KhMoul", "style": "U", "size": 9.0, "lh": 5.0, "align": "C", "gap": 0.8},
            {"text": "កិច្ចការផ្ទះ", "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 1.4},
            {"text": "រំឭកមេរៀនចាស់", "font": "KhBat", "style": "BU", "size": 9.2, "lh": 4.8, "align": "C", "gap": 0.8},
            {"text": s2["prev_lesson_title"], "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 0.8},
            {"text": s2["review_answer"], "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 2.4},
            {"text": "ទំនាក់ទំនងមេរៀនថ្មី", "font": "KhBat", "style": "BU", "size": 9.2, "lh": 4.8, "align": "C", "gap": 0.8},
            {"text": s2["hook_answer"], "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 0.4},
        ],
        _L([
            "-ប្រមូលដាក់កែ",
            f"-{s2['prev_lesson_title'].lstrip('- ')}",
            f"-{s2['review_student_answer'].lstrip('- ')}",
            f"-{s2['hook_student_answer'].lstrip('- ')}",
        ], gap=2.0),
    )

    # Step 3 Part 1 (New Lesson + Observation)
    s3_center_p1: List[Dict[str, Any]] = [
        {"text": "ជំហានទី៣ មេរៀនថ្មី", "font": "KhMoul", "style": "U", "size": 9.0, "lh": 5.0, "align": "C", "gap": 0.8},
        {"text": d["lesson_number_title"], "font": "KhBat", "style": "BU", "size": 9.2, "lh": 4.8, "align": "C", "gap": 0.6},
        {"text": d["sub_title"], "font": "KhBat", "style": "B", "size": 9.0, "lh": 4.6, "align": "C", "gap": 1.0},
        {"text": "បិទវត្ថុបំណងលើក្តារខៀន", "font": "KhBat", "style": "", "size": 8.9, "lh": 4.5, "align": "C", "gap": 1.4},
    ]
    if textbook_image_bytes:
        thumb = _make_thumbnail_bytes(textbook_image_bytes, max_w=300, max_h=140)
        if thumb:
            try:
                from PIL import Image
                ti = Image.open(io.BytesIO(thumb))
                tw_mm = 42.0
                th_mm = min(22.0, tw_mm * (ti.height / float(max(1, ti.width))))
                s3_center_p1.append({"image_bytes": thumb, "img_w": tw_mm, "img_h": th_mm, "gap": 1.5})
            except Exception:
                pass
    s3_center_p1.append({"text": s3["image_obs_items"], "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 0.4})

    _draw_3col_row(
        _L([
            "-សរសេរចំណងជើងដាក់លើក្តារខៀន និង ឱ្យសិស្សអានចំណងជើងមេរៀន",
            "-គ្រូបង្ហាញវត្ថុបំណង និង អានវត្ថុបំណង",
            "-បង្ហាញរូបភាពឱ្យសិស្សសង្កេត",
            f"-{s3['image_obs_q'].lstrip('- ')}",
        ], gap=2.0),
        s3_center_p1,
        _L([
            "-សង្កេតដោយយកចិត្តទុកដាក់ និង អាន",
            "-ស្តាប់",
            "-សង្កេតរូបភាព",
            f"-{s3['image_obs_items'].lstrip('- ')}",
        ], gap=2.0),
    )

    # Step 3 Key Question Full-Width Banner
    _draw_merged_banner("សំណួរគន្លឹះ៖", s3["key_question"])

    # Step 3 Part 2 (Inquiry Cycle split cleanly into compact sub-rows so every row fits comfortably on A4!)
    _draw_3col_row(
        _L([
            "-ឱ្យសិស្សអានសំណួរគន្លឹះ ២ ឬ ៣ នាក់",
            "-ឱ្យសិស្សប៉ាន់ស្មានសំណួរគន្លឹះ",
            "-គ្រូចែកសិស្សជាបួនក្រុម និង ចែកផ្ទាំងសំណួរដល់ក្រុមសិស្ស",
        ], gap=2.4),
        [
            {"text": s3["key_question"], "font": "KhBat", "style": "B", "size": 9.2, "lh": 4.8, "align": "C", "gap": 2.0},
            {"text": s3["student_predictions"], "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 2.6},
            {"text": "សំណួរក្រុម", "font": "KhBat", "style": "BU", "size": 9.2, "lh": 4.8, "align": "C", "gap": 0.8},
            {"text": s3["group_question"], "font": "KhBat", "style": "B", "size": 9.2, "lh": 4.8, "align": "C", "gap": 0.4},
        ],
        _L([
            "-អាន",
            f"-{s3['student_predictions'].lstrip('- ')}",
            "-ចូលក្រុមពិភាក្សា",
        ], gap=2.4),
    )

    _draw_3col_row(
        _L(["-ឱ្យក្រុមសិស្សឡើងបិទចម្លើយ និង អានលើក្តារខៀន"]),
        [
            {"text": "ចម្លើយក្រុមសិស្ស", "font": "KhBat", "style": "BU", "size": 9.2, "lh": 4.8, "align": "C", "gap": 1.0},
            {"text": s3["group_answers"], "font": "KhBat", "style": "", "size": 8.9, "lh": 4.6, "align": "L", "gap": 0.4},
        ],
        _L([f"-{s3['group_answers'].lstrip('- ')}"]),
    )

    _draw_3col_row(
        _L(["-គ្រូសំយោគចម្លើយក្រុមសិស្ស"]),
        [
            {"text": "សេចក្តីសន្និដ្ឋាន", "font": "KhBat", "style": "BU", "size": 9.2, "lh": 4.8, "align": "C", "gap": 1.2},
            {"text": s3["teacher_synthesis"], "font": "KhBat", "style": "", "size": 8.9, "lh": 4.6, "align": "L", "boxed": True, "gap": 0.6},
        ],
        _L(["-ស្តាប់តាមការណែនាំរបស់គ្រូ"]),
    )

    _draw_3col_row(
        _L(["-ឱ្យសិស្សអានសេចក្តីសន្និដ្ឋានឮ ២ ឬ ៣ នាក់"]),
        [
            {"text": "សេចក្តីសន្និដ្ឋាន", "font": "KhBat", "style": "BU", "size": 9.2, "lh": 4.8, "align": "C", "gap": 1.2},
            {"text": s3["conclusion"], "font": "KhBat", "style": "", "size": 8.9, "lh": 4.6, "align": "L", "boxed": True, "gap": 0.6},
        ],
        _L(["-អានឮ"]),
    )

    # Step 4: Reinforcement
    _draw_3col_row(
        _L([
            "-គ្រូនាំសិស្សលេងល្បែង",
            "-ឱ្យសិស្សអានប្រណាំងគ្នា",
            "-ឱ្យសិស្សកត់មេរៀន",
        ], gap=1.8),
        [
            {"text": "ជំហានទី៤ ពង្រឹងពុទ្ធិ", "font": "KhMoul", "style": "U", "size": 9.0, "lh": 5.0, "align": "C", "gap": 1.0},
            {"text": s4["game_activity"], "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 0.8},
            {"text": s4["read_activity"], "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 0.8},
            {"text": s4["copy_activity"], "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 0.4},
        ],
        _L([
            f"-{s4['game_activity'].lstrip('- ')}",
            "-អានប្រណាំងគ្នា",
            "-សិស្សកត់មេរៀន",
        ], gap=1.8),
    )

    # Step 5: Homework & Advice
    _draw_3col_row(
        _L([
            "-គ្រូដាក់កិច្ចការផ្ទះឱ្យសិស្សធ្វើ",
            s5["advice_teacher"],
        ], gap=2.2),
        [
            {"text": "ជំហានទី៥ កិច្ចការផ្ទះ", "font": "KhMoul", "style": "U", "size": 9.0, "lh": 5.0, "align": "C", "gap": 1.0},
            {"text": s5["homework_task"], "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 1.8},
            {"text": "បណ្តាំផ្ញើ", "font": "KhBat", "style": "BU", "size": 9.2, "lh": 4.8, "align": "C", "gap": 0.8},
            {"text": s5["advice_content"], "font": "KhBat", "style": "", "size": 9.0, "lh": 4.6, "align": "C", "gap": 0.4},
        ],
        _L([
            "-កត់ត្រា",
            "-បាទ/ចាស!",
        ], gap=2.4),
    )

    pdf_bytes = bytes(pdf.output())
    if output_path:
        with open(output_path, "wb") as fh:
            fh.write(pdf_bytes)
    return pdf_bytes


# ---------------------------------------------------------------------------
# Fail-Safe Delivery & Telegram Bot Handlers
# ---------------------------------------------------------------------------

def _build_safe_filename_stem(lesson_data: Dict[str, Any], is_blank: bool = False) -> str:
    if is_blank:
        return "គម្រូទទេ_កិច្ចតែងការបង្រៀន_វិទ្យាសាស្ត្រ"
    grade = re.sub(r"[^\w\u1780-\u17FF]+", "_", str(lesson_data.get("grade_label") or "ថ្នាក់ទី")).strip("_")
    return f"កិច្ចតែងការបង្រៀន_វិទ្យាសាស្ត្រ_{grade}"


def _send_lesson_files(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    lesson_data: Dict[str, Any],
    textbook_image_bytes: Optional[bytes] = None,
    model_used: str = "",
    is_blank: bool = False,
) -> None:
    """
    Generates `.docx` and `.pdf` (writing temp files strictly under `/tmp/` if needed and deleting
    immediately in `finally:`), sending Word FIRST then PDF (fail-safe delivery).
    """
    stem = _build_safe_filename_stem(lesson_data, is_blank=is_blank)
    docx_name = f"{stem}.docx"
    pdf_name = f"{stem}.pdf"
    tmp_dir = _temp_state_dir()
    uid = f"{chat_id}_{int(time.time() * 1000)}"
    tmp_docx = os.path.join(tmp_dir, f"sci_{uid}.docx")
    tmp_pdf = os.path.join(tmp_dir, f"sci_{uid}.pdf")

    try:
        docx_bytes: Optional[bytes] = None
        pdf_bytes: Optional[bytes] = None
        docx_err = ""
        pdf_err = ""

        try:
            docx_bytes = generate_science_lesson_docx(
                lesson_data,
                output_path=tmp_docx,
                textbook_image_bytes=textbook_image_bytes,
            )
        except Exception as e:
            docx_err = f"{type(e).__name__}: {e}"
            print(f"[ScienceLesson DOCX Error] {docx_err}")

        try:
            pdf_bytes = generate_science_lesson_pdf(
                lesson_data,
                output_path=tmp_pdf,
                textbook_image_bytes=textbook_image_bytes,
            )
        except Exception as e:
            pdf_err = f"{type(e).__name__}: {e}"
            print(f"[ScienceLesson PDF Error] {pdf_err}")

        title_line = f"{lesson_data.get('lesson_number_title', '')} ({lesson_data.get('grade_label', '')})"
        model_note = f"\n🤖 ម៉ូដែលវិភាគ៖ {model_used}" if model_used else ""

        sent_any = False
        if docx_bytes:
            bot.send_chat_action(chat_id, "upload_document")
            cap_docx = (
                f"📄 <b>គម្រូទទេ កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (.docx)</b>\n"
                f"• វិធីសាស្ត្រ៖ តាមបែបរិះរក (អាចកែសម្រួលក្នុង Word បានភ្លាមៗ)"
                if is_blank
                else f"📘 <b>កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (Word .docx)</b>\n"
                     f"• {title_line}\n"
                     f"• វិធីសាស្ត្រ៖ តាមបែបរិះរក (៥ ជំហានពេញលេញ){model_note}"
            )
            bot.send_document(
                chat_id,
                docx_bytes,
                filename=docx_name,
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                caption=cap_docx,
                reply_to_message_id=message_id,
            )
            sent_any = True

        if pdf_bytes:
            bot.send_chat_action(chat_id, "upload_document")
            cap_pdf = (
                f"📑 <b>គម្រូទទេ កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (.pdf)</b>\n"
                f"• រៀបប្លង់ A4 ស្អាត មិនបែកជើងអក្សរខ្មែរ រួចរាល់សម្រាប់ព្រីន"
                if is_blank
                else f"📕 <b>កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (PDF .pdf)</b>\n"
                     f"• {title_line}\n"
                     f"• រៀបប្លង់ A4 ១០០% ដូចគម្រូដើម រួចរាល់សម្រាប់ព្រីន"
            )
            bot.send_document(
                chat_id,
                pdf_bytes,
                filename=pdf_name,
                mime_type="application/pdf",
                caption=cap_pdf,
                reply_to_message_id=message_id,
            )
            sent_any = True

        if not sent_any:
            bot.send_message(
                chat_id,
                f"⚠️ មិនអាចបង្កើតឯកសារកិច្ចតែងការបង្រៀនបានទេ (DOCX: {docx_err} | PDF: {pdf_err})",
                reply_to_message_id=message_id,
            )
    finally:
        for p in (tmp_docx, tmp_pdf):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


def _extract_image_file_id(
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    if isinstance(photo, list) and photo:
        return photo[-1].get("file_id")
    if isinstance(document, dict):
        mime = str(document.get("mime_type") or "").lower()
        if mime.startswith("image/"):
            return document.get("file_id")
    if isinstance(reply_to_msg, dict):
        r_photo = reply_to_msg.get("photo")
        if isinstance(r_photo, list) and r_photo:
            return r_photo[-1].get("file_id")
        r_doc = reply_to_msg.get("document")
        if isinstance(r_doc, dict) and str(r_doc.get("mime_type") or "").lower().startswith("image/"):
            return r_doc.get("file_id")
    return None


def _send_science_prompt_menu(bot: Any, chat_id: int, message_id: Optional[int]) -> None:
    prefs = get_user_science_prefs(chat_id)
    set_science_session_active(chat_id, True)
    kb = {
        "inline_keyboard": [
            [{"text": "📄 ទាញយកគម្រូទទេ (.docx + .pdf)", "callback_data": f"{SCIENCE_CALLBACK_PREFIX}blank_template"}],
        ]
    }
    guide = (
        f"<b>{SCIENCE_FORCE_REPLY_MARKER}</b>\n\n"
        "📸 <b>របៀបប្រើប្រាស់ងាយៗ ២ របៀប៖</b>\n"
        "១. <b>រហ័សបំផុត (១ ជំហាន)៖</b> ផ្ញើរូបភាពទំព័រមេរៀនវិទ្យាសាស្ត្រ ដោយដាក់ Caption ថា <code>/science</code> "
        "(ឧ. <code>/science ថ្នាក់ទី៤ ៤០នាទី</code>)\n"
        "២. <b>Reply សារនេះផ្ទាល់៖</b> ផ្ញើរូបភាពទំព័រមេរៀនវិទ្យាសាស្ត្រ ឬវាយចំណងជើងមេរៀនមកឥឡូវនេះ "
        "(គាំទ្រគ្រប់កម្រិត <b>ថ្នាក់ទី១ ដល់ ថ្នាក់ទី១២</b>)\n\n"
        f"🏫 <b>ការកំណត់បច្ចុប្បន្ន (<code>/science_setup</code>)៖</b>\n"
        f"• សាលា៖ {prefs['school_name']}\n"
        f"• គ្រូបង្រៀន៖ {prefs['teacher_credit']}\n"
        f"• រយៈពេលលំនាំដើម៖ {prefs['default_duration'] or 'ស្វ័យប្រវត្តិ (៤០ នាទី បឋម / ៥០ នាទី មធ្យម)'}\n"
        "<i>ឧទាហរណ៍កែឈ្មោះសាលា/គ្រូ៖</i>\n"
        "<code>/science_setup សាលាបឋមសិក្សា បាន្លួង | បង្រៀនដោយលោកគ្រូ លី មករា | ៤០ នាទី</code>"
    )
    bot.send_message(
        chat_id,
        guide,
        reply_to_message_id=message_id,
        parse_mode="HTML",
        reply_markup=kb,
    )
    # Also send a compact ForceReply prompt carrying the stateless marker so user can simply Reply a photo
    bot.send_message(
        chat_id,
        f"{SCIENCE_FORCE_REPLY_MARKER}\n👇 សូម <b>Reply សារនេះដោយរូបភាពទំព័រមេរៀនវិទ្យាសាស្ត្រ</b> (ឬវាយឈ្មោះមេរៀន និងថ្នាក់) ដើម្បីបង្កើត Word (.docx) + PDF (.pdf) ភ្លាមៗ!",
        parse_mode="HTML",
        reply_markup={"force_reply": True, "selective": True, "input_field_placeholder": "ផ្ញើរូបភាពមេរៀន ឬវាយ ថ្នាក់ទី... មេរៀនទី..."},
    )


def dispatch_science_setup_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str,
) -> None:
    args = extract_science_setup_args(raw_text)
    if not args:
        prefs = get_user_science_prefs(chat_id)
        bot.send_message(
            chat_id,
            "⚙️ <b>កំណត់ព័ត៌មានក្បាល/ជើងទំព័រ កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ</b>\n\n"
            f"• សាលាបច្ចុប្បន្ន៖ {prefs['school_name']}\n"
            f"• គ្រូបង្រៀនបច្ចុប្បន្ន៖ {prefs['teacher_credit']}\n"
            f"• រយៈពេលលំនាំដើម៖ {prefs['default_duration'] or 'ស្វ័យប្រវត្តិ (៤០/៥០ នាទី)'}\n\n"
            "📝 <b>របៀបកំណត់៖</b>\n"
            "<code>/science_setup សាលាបឋមសិក្សា បាន្លួង | បង្រៀនដោយលោកគ្រូ លី មករា | ៤០ នាទី</code>",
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
        "✅ <b>បានរក្សាទុកព័ត៌មានកិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្ររួចរាល់!</b>\n"
        f"• សាលា (ក្បាលទំព័រ)៖ {updated['school_name']}\n"
        f"• គ្រូបង្រៀន (ជើងទំព័រ)៖ {updated['teacher_credit']}\n"
        f"• រយៈពេលលំនាំដើម៖ {updated['default_duration'] or 'ស្វ័យប្រវត្តិ'}\n\n"
        "👉 ឥឡូវនេះសូមផ្ញើរូបភាពមេរៀនវិទ្យាសាស្ត្រ ដោយដាក់ Caption ថា <code>/science</code> ដើម្បីបង្កើត Word + PDF ភ្លាមៗ!",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def dispatch_science_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    from_force_reply: bool = False,
) -> None:
    """
    Main entry point for `/science` / `/sci` / `/ktk_sci` (both 1-step photo caption,
    ForceReply photo/text reply, and bare `/science` menu).
    """
    hint = raw_text.strip() if from_force_reply else extract_science_command_args(raw_text)
    file_id = _extract_image_file_id(photo=photo, document=document, reply_to_msg=reply_to_msg)

    if not file_id and not hint:
        _send_science_prompt_menu(bot, chat_id, message_id)
        return

    # Clear active session once processing begins so subsequent normal photos stay untouched
    set_science_session_active(chat_id, False)
    bot.send_chat_action(chat_id, "typing")

    image_bytes: Optional[bytes] = None
    if file_id:
        image_bytes = bot.get_file_bytes(file_id)
        if not image_bytes:
            bot.send_message(
                chat_id,
                "❌ មិនអាចទាញយករូបភាពមេរៀនបានទេ។ សូមព្យាយាមផ្ញើរូបភាពម្ដងទៀតដោយដាក់ Caption <code>/science</code>។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return

    bot.send_message(
        chat_id,
        "🔬 កំពុងវិភាគមេរៀនវិទ្យាសាស្ត្រ និងរៀបចំកិច្ចតែងការបង្រៀនតាមបែបរិះរក ១០០% (.docx + .pdf) សូមរង់ចាំបន្តិច...",
        reply_to_message_id=message_id,
    )

    prefs = get_user_science_prefs(chat_id)
    lesson_data, model_or_err = analyze_science_lesson_with_gemini(
        image_bytes=image_bytes,
        hint_text=hint,
        user_prefs=prefs,
    )
    if not lesson_data:
        bot.send_message(
            chat_id,
            f"⚠️ មិនអាចវិភាគមេរៀនវិទ្យាសាស្ត្របានទេនៅពេលនេះ ({model_or_err})។ សូមផ្ញើរូបភាពច្បាស់ជាងមុន ឬព្យាយាមម្ដងទៀត!",
            reply_to_message_id=message_id,
        )
        return

    _send_lesson_files(
        bot=bot,
        chat_id=chat_id,
        message_id=message_id,
        lesson_data=lesson_data,
        textbook_image_bytes=image_bytes,
        model_used=model_or_err,
        is_blank=False,
    )


def handle_science_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
) -> bool:
    if not data.startswith(SCIENCE_CALLBACK_PREFIX):
        return False
    action = data[len(SCIENCE_CALLBACK_PREFIX):].strip().lower()
    if action == "blank_template":
        bot.answer_callback_query(cq_id, text="📄 កំពុងបង្កើតគម្រូទទេ (.docx + .pdf)...")
        prefs = get_user_science_prefs(chat_id)
        blank_data = get_blank_science_template_data(prefs)
        _send_lesson_files(
            bot=bot,
            chat_id=chat_id,
            message_id=message_id,
            lesson_data=blank_data,
            textbook_image_bytes=None,
            is_blank=True,
        )
        return True
    if action == "start":
        bot.answer_callback_query(cq_id, text="🔬 បើកមុខងារកិច្ចតែងការវិទ្យាសាស្ត្រ")
        _send_science_prompt_menu(bot, chat_id, message_id)
        return True
    return False

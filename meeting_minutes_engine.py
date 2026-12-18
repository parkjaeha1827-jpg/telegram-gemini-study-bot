"""
meeting_minutes_engine.py - Exact Administrative Meeting Minutes & Attendance Sheet (.docx) Generator
-----------------------------------------------------------------------------------------------------
Generates 100%-exact Cambodian School Administrative Meeting Minutes + 7-Column Attendance Sheet
(កំណត់ហេតុប្រជុំ និងបញ្ជីវត្តមានសមាជិកចូលរួមប្រជុំ — លំនាំគម្រូ សាលាបឋមសិក្សា បាន្លូង) in Word `.docx`
from EITHER:
1) Direct text agendas (`/meeting ១. ... ២. ...`) — ultra-fast <5s
2) Agenda/notes photo(s) (`/meeting` caption on photo/album/reply)
3) Bare `/meeting` interactive ForceReply menu + Blank `.docx` template button

Reuses battle-tested utilities from `science_lesson_engine.py` & `gemini_key_manager.py`, and
declares `BOT_CAPABILITIES` for automatic discovery in `help_registry.py` (`/help` & `/sync_menu`).
"""

from __future__ import annotations

import base64
import datetime
import io
import os
import re
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if _ENGINE_DIR and _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from science_lesson_engine import (
    TypingIndicator,
    _HTTP_SESSION,
    _docx_add_p,
    _docx_clear_first_p,
    _docx_remove_table_borders,
    _docx_set_cell_margins,
    _docx_set_cell_shading,
    _docx_set_row_cant_split,
    _docx_set_row_header,
    _docx_set_run_font,
    _docx_set_table_borders,
    _extract_image_file_id,
    _load_json_file,
    _optimize_image_for_vision,
    _save_json_file,
    _temp_state_dir,
    _tg_edit_status_message,
    _tg_get_file_bytes_fast,
    _tg_send_document_fast,
    _tg_send_status_message,
    _to_khmer_digits,
    call_gemini_vision_json_with_budget,
    clean_khmer_text,
    prepare_transposed_lesson_image,
    safe_khmer_filename,
)


# ---------------------------------------------------------------------------
# Constants, Capability Auto-Registration & Default Banloung Staff Data
# ---------------------------------------------------------------------------

MEETING_FORCE_REPLY_MARKER = "📝 កំណត់ហេតុប្រជុំ & បញ្ជីវត្តមាន (.docx លំនាំរដ្ឋបាលសាលា)"
MEETING_CALLBACK_PREFIX = "meeting:"
MEETING_SESSION_TTL_SECONDS = 5 * 60
MEETING_DEDUP_TTL_SECONDS = 5 * 60

BOT_CAPABILITIES = [
    {
        "category": "media",
        "command": "/meeting",
        "aliases": ["/meet", "/minute", "/knh"],
        "setup_cmd": "/meeting_setup",
        "short_desc": "បង្កើតកំណត់ហេតុប្រជុំ & បញ្ជីវត្តមាន (.docx លំនាំរដ្ឋបាលសាលា)",
        "usage": "វាយ /meeting <របៀបវារៈ...> ឬផ្ញើរូបភាពរបៀបវារៈ + Caption /meeting",
        "example": "/meeting ១. ពិនិត្យការងារបង្រៀនប្រចាំខែ ២. រៀបចំការប្រឡងឆមាស ៣. បញ្ហាផ្សេងៗ",
        "menu_visible": True,
        "priority": 38,
    },
    {
        "category": "media",
        "command": "/meeting_setup",
        "aliases": [],
        "short_desc": "កំណត់ឈ្មោះសាលា ប្រធាន នាយករង និងលេខាកត់ត្រាសម្រាប់ /meeting",
        "usage": "/meeting_setup សាលា=... | ប្រធាន=... | នាយករង=... | លេខា=...",
        "example": "/meeting_setup សាលា=សាលាបឋមសិក្សា បាន្លូង | លេខា=លី មករា",
        "menu_visible": True,
        "priority": 39,
    },
]

DEFAULT_MEETING_PREFS: Dict[str, Any] = {
    "school_name": "សាលាបឋមសិក្សា បាន្លូង",
    "chairperson": "លោកគ្រូ កែម ផល្លា",
    "chair_role": "នាយកសាលាបឋមសិក្សា បាន្លូង",
    "chairperson_short": "លោក កែម ផល្លា",
    "deputy": "លោកគ្រូ ផាន ផុស (នាយករង ទទួលបន្ទុកជំនួសនាយកសាលា)",
    "secretary": "លោកគ្រូ លី មករា",
    "secretary_short": "លី មករា",
    "start_time_words": "ប្រាំបួននិងសាមសិបនាទី ព្រឹក",
    "end_time": "១១:០០ នាទីព្រឹក",
}

DEFAULT_STAFF_LIST: List[Tuple[str, str, str, str, str]] = [
    ("១", "កែម ផល្លា", "ប្រុស", "នាយកសាលា", "០៩៦ ៦៣០ ៧៧៦៦"),
    ("២", "ផន ច័ន្ទតារា", "ប្រុស", "បណ្ណារក្ស", "០៩៦ ៤៧ ២៩ ៨៣៤"),
    ("៣", "ផាន ផុស", "ប្រុស", "គ្រូប្រចាំថ្នាក់ទី១", "០៩២ ៦២ ៨៦ ០៣"),
    ("៤", "លី មករា", "ប្រុស", "គ្រូប្រចាំថ្នាក់ទី២", ""),
    ("៥", "ក្មួយ ចាន់ធារ៉ា", "ស្រី", "គ្រូប្រចាំថ្នាក់ទី៣", ""),
    ("៦", "សុខ ស្រីនាង", "ស្រី", "គ្រូប្រចាំថ្នាក់ទី៤", ""),
    ("៧", "ញឹម ស៊ីវថា", "ស្រី", "គ្រូប្រចាំថ្នាក់ទី៥", ""),
    ("៨", "ង៉ែត សារុន", "ប្រុស", "គ្រូប្រចាំថ្នាក់ទី៦", ""),
    ("៩", "លី ស្រីនូ", "ស្រី", "គ្រូប្រចាំថ្នាក់មត្តេយ្យ", ""),
]

_KH_MONTH_NAMES: Dict[int, str] = {
    1: "មករា",
    2: "កុម្ភៈ",
    3: "មីនា",
    4: "មេសា",
    5: "ឧសភា",
    6: "មិថុនា",
    7: "កក្កដា",
    8: "សីហា",
    9: "កញ្ញា",
    10: "តុលា",
    11: "វិច្ឆិកា",
    12: "ធ្នូ",
}

_KH_WEEKDAYS: Dict[int, str] = {
    0: "ចន្ទ",
    1: "អង្គារ",
    2: "ពុធ",
    3: "ព្រហស្បតិ៍",
    4: "សុក្រ",
    5: "សៅរ៍",
    6: "អាទិត្យ",
}

_KH_WORD_ONES: List[str] = [
    "សូន្យ", "មួយ", "ពីរ", "បី", "បួន", "ប្រាំ", "ប្រាំមួយ", "ប្រាំពីរ", "ប្រាំបី", "ប្រាំបួន"
]
_KH_WORD_TENS: Dict[int, str] = {
    10: "ដប់",
    20: "ម្ភៃ",
    30: "សាមសិប",
    40: "សែសិប",
    50: "ហាសិប",
    60: "ហុកសិប",
    70: "ចិតសិប",
    80: "ប៉ែតសិប",
    90: "កៅសិប",
}

_MEETING_CMD_RE = re.compile(r"^/(?:meeting|meet|minute|knh)(?:@[A-Za-z0-9_]+)?(?:\s+([\s\S]*))?$", re.IGNORECASE)
_MEETING_SETUP_RE = re.compile(r"^/meeting_setup(?:@[A-Za-z0-9_]+)?(?:\s+([\s\S]*))?$", re.IGNORECASE)

_MEETING_DEDUP_LOCK = threading.Lock()
_MEETING_DEDUP_MEM: Dict[str, float] = {}

_SAFETY_BLOCK_NONE: List[Dict[str, str]] = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
]


# ---------------------------------------------------------------------------
# Khmer Number / Word / Calendar Helpers & State Storage
# ---------------------------------------------------------------------------

def _khmer_num_to_words(n: int) -> str:
    val = max(0, min(99, int(n)))
    if val < 10:
        return _KH_WORD_ONES[val]
    tens = (val // 10) * 10
    rem = val % 10
    base = _KH_WORD_TENS.get(tens, "")
    return base if rem == 0 else f"{base}{_KH_WORD_ONES[rem]}"


def _khmer_year_to_words(year: int) -> str:
    # e.g., 2026 -> ពីរពាន់ម្ភៃប្រាំមួយ
    y = int(year)
    if 2000 <= y <= 2099:
        rem = y - 2000
        return "ពីរពាន់" if rem == 0 else f"ពីរពាន់{_khmer_num_to_words(rem)}"
    return _to_khmer_digits(str(y))


def _to_two_digit_khmer(n: int) -> str:
    v = max(0, int(n))
    return _to_khmer_digits(f"{v:02d}")


def _get_cambodia_date_defaults() -> Tuple[str, str]:
    """Returns (date_words, date_numerals) anchored to current Cambodia time (UTC+7)."""
    tz_kh = datetime.timezone(datetime.timedelta(hours=7))
    now = datetime.datetime.now(tz_kh)
    wd = _KH_WEEKDAYS.get(now.weekday(), "......")
    mo_name = _KH_MONTH_NAMES.get(now.month, "......")
    day_words = _khmer_num_to_words(now.day)
    year_words = _khmer_year_to_words(now.year)
    day_km = _to_khmer_digits(str(now.day))
    year_km = _to_khmer_digits(str(now.year))
    ps_year_km = _to_khmer_digits(str(now.year + 543))

    date_words = (
        f"ថ្ងៃ{wd} ... កើត/រោច ខែ...... ឆ្នាំ...... ...ស័ក ព.ស. ពីរពាន់ប្រាំរយ... "
        f"ត្រូវនឹងថ្ងៃទី{day_words} ខែ{mo_name} ឆ្នាំ{year_words}"
    )
    date_numerals = (
        f"ថ្ងៃ{wd} ..... ខែ ...... ឆ្នាំ ...... ព.ស {ps_year_km} "
        f"ត្រូវថ្ងៃទី {day_km} ខែ {mo_name} ឆ្នាំ {year_km}"
    )
    return date_words, date_numerals


def _prefs_file_path(chat_id: int) -> str:
    return os.path.join(_temp_state_dir(), f"meeting_prefs_{chat_id}.json")


def _sessions_file_path() -> str:
    return os.path.join(_temp_state_dir(), "meeting_sessions.json")


def _dedup_file_path() -> str:
    return os.path.join(_temp_state_dir(), "meeting_dedup.json")


def get_user_meeting_prefs(chat_id: int) -> Dict[str, Any]:
    prefs = dict(DEFAULT_MEETING_PREFS)
    saved = _load_json_file(_prefs_file_path(chat_id))
    if isinstance(saved, dict):
        for k, v in saved.items():
            if isinstance(v, str) and v.strip():
                prefs[k] = v.strip()
    return prefs


def set_user_meeting_prefs(chat_id: int, updates: Dict[str, str]) -> Dict[str, Any]:
    cur = get_user_meeting_prefs(chat_id)
    for k, v in (updates or {}).items():
        if k in DEFAULT_MEETING_PREFS and isinstance(v, str) and v.strip():
            cur[k] = v.strip()
    if "secretary" in updates and "secretary_short" not in updates:
        sec_clean = re.sub(r"^(?:លោកគ្រូ|អ្នកគ្រូ|លោក|អ្នកស្រី|កញ្ញា)\s+", "", cur["secretary"]).strip()
        cur["secretary_short"] = sec_clean or cur["secretary"]
    if "chairperson" in updates and "chairperson_short" not in updates:
        ch_clean = re.sub(r"^(?:លោកគ្រូ|អ្នកគ្រូ)\s+", "លោក ", cur["chairperson"]).strip()
        cur["chairperson_short"] = ch_clean or cur["chairperson"]
    _save_json_file(_prefs_file_path(chat_id), cur)
    return cur


def _is_duplicate_request(chat_id: int, message_id: Optional[int], update_id: Optional[int]) -> bool:
    if not message_id and not update_id:
        return False
    key = f"{chat_id}:{message_id or 0}"
    now = time.time()
    with _MEETING_DEDUP_LOCK:
        for k in [k0 for k0, ts in _MEETING_DEDUP_MEM.items() if now - ts > MEETING_DEDUP_TTL_SECONDS]:
            _MEETING_DEDUP_MEM.pop(k, None)
        if key in _MEETING_DEDUP_MEM:
            return True
        disk = _load_json_file(_dedup_file_path())
        cleaned = {k0: float(ts) for k0, ts in disk.items() if isinstance(ts, (int, float)) and now - float(ts) <= MEETING_DEDUP_TTL_SECONDS}
        if key in cleaned:
            _MEETING_DEDUP_MEM[key] = cleaned[key]
            return True
        _MEETING_DEDUP_MEM[key] = now
        cleaned[key] = now
        _save_json_file(_dedup_file_path(), cleaned)
        return False


def set_meeting_session_active(chat_id: int, active: bool = True) -> None:
    data = _load_json_file(_sessions_file_path())
    now = time.time()
    cleaned = {
        k: v for k, v in data.items()
        if isinstance(v, (int, float)) and float(v) > now
    }
    if active:
        cleaned[str(chat_id)] = now + MEETING_SESSION_TTL_SECONDS
    else:
        cleaned.pop(str(chat_id), None)
    _save_json_file(_sessions_file_path(), cleaned)


def is_meeting_session_active(chat_id: int) -> bool:
    data = _load_json_file(_sessions_file_path())
    until = data.get(str(chat_id), 0)
    return isinstance(until, (int, float)) and float(until) > time.time()


def is_meeting_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(reply_to_msg, dict):
        return False
    txt = str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "")
    return MEETING_FORCE_REPLY_MARKER in txt


def build_meeting_filename(
    meeting_data: Optional[Dict[str, Any]] = None,
    is_blank: bool = False,
) -> str:
    """Preserves all Khmer vowels & Coeng subscripts: e.g. `កំណត់ហេតុប្រជុំ_សាលាបឋមសិក្សាបាន្លូង.docx`."""
    school = (meeting_data or {}).get("school_name") or DEFAULT_MEETING_PREFS["school_name"]
    compact_school = re.sub(r"\s+", "", str(school).strip())
    school_part = safe_khmer_filename(compact_school) or "សាលាបឋមសិក្សាបាន្លូង"
    if is_blank:
        stem = safe_khmer_filename(f"គម្រូទទេ_កំណត់ហេតុប្រជុំ_{school_part}")
    else:
        stem = safe_khmer_filename(f"កំណត់ហេតុប្រជុំ_{school_part}")
    return f"{stem}.docx"


# ---------------------------------------------------------------------------
# Sample Data, Blank Template & Normalization
# ---------------------------------------------------------------------------

def get_banloung_sample_meeting_data(user_prefs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Verified 100% Banloung Primary School reference sample (Pages 1–3)."""
    prefs = dict(DEFAULT_MEETING_PREFS)
    if user_prefs:
        prefs.update({k: v for k, v in user_prefs.items() if v})
    return {
        **prefs,
        "meeting_subject": "ការងារបច្ចេកទេសបង្រៀន កិច្ចការរដ្ឋបាល និងវិន័យសីលធម៌",
        "date_words": (
            "ថ្ងៃសុក្រ ៤ រោច ខែមាឃ ឆ្នាំម្សាញ់ សប្តស័ក ព.ស. ពីរពាន់ប្រាំរយហុកសិបប្រាំបួន "
            "ត្រូវនឹងថ្ងៃទីប្រាំមួយ ខែកុម្ភៈ ឆ្នាំពីរពាន់ម្ភៃប្រាំមួយ"
        ),
        "date_numerals": "ថ្ងៃសុក្រ ៤ រោច ខែ មាឃ ឆ្នាំ ម្សាញ់ សប្តស័ក ព.ស ២៥៦៩ ត្រូវថ្ងៃទី ៦ ខែ កុម្ភៈ ឆ្នាំ ២០២៦",
        "staff_list": list(DEFAULT_STAFF_LIST),
        "agendas": [
            {
                "title": "ការងាររៀន និងបង្រៀន",
                "points": [
                    "លោកប្រធានអង្គប្រជុំបានជំរុញឱ្យលោកគ្រូ អ្នកគ្រូយកចិត្តទុកដាក់លើការបង្រៀនឱ្យទាន់កម្មវិធីសិក្សា និងពង្រឹងការបង្រៀនសិស្សដែលរៀនយឺត\u00A0។",
                    "ត្រូវប្រើប្រាស់សម្ភារឧបទ្ទេសឱ្យបានច្រើន ដើម្បីជួយឱ្យសិស្សងាយយល់មេរៀន\u00A0។",
                    "ការដាក់កិច្ចការផ្ទះឱ្យសិស្សជាប្រចាំ ហើយឱ្យមានព័ត៌មានត្រឡប់ពីមាតាបិតា អាណាព្យាបាលសិស្សផង\u00A0។",
                    "ការចុះអធិការកិច្ចប្រចាំខែ\u00A0។",
                ],
            },
            {
                "title": "កិច្ចការរដ្ឋបាលគ្រូ",
                "points": [
                    "ពិនិត្យ និងតាមដានការរៀបចំសៀវភៅកិច្ចតែងការបង្រៀន (Lesson Plan) ឱ្យបានរាល់ថ្ងៃ និងមានគុណភាព\u00A0។",
                    "ត្រូវបំពេញបញ្ជីហៅវត្តមានសិស្សឱ្យបានទៀងទាត់\u00A0។",
                    "ធ្វើបញ្ជីរាយនាមសិស្សខ្សោយ យកពីនិទ្ទេស D E F\u00A0។",
                    "ធ្វើកិច្ចព្រមព្រៀង (ជាមួយនាយកសាលា មាតាបិតាសិស្ស ផែនការសិស្សម្នាក់ៗ ....)\u00A0។",
                    "ធ្វើគណៈកម្មការគ្រប់គ្រងថ្នាក់រៀន (គ.គ.ថ) និងប្រជុំផ្សព្វផ្សាយពីតួនាទី (គ.គ.ថ)\u00A0។",
                ],
            },
            {
                "title": "ការប្រឡងតេស្តស្តង់ដា",
                "points": [
                    "លោកប្រធានបានណែនាំឱ្យត្រៀមលក្ខណៈបច្ចេកទេសសម្រាប់យុទ្ធនាការប្រឡងតេស្តស្តង់ដាដែលនឹងមកដល់នាពេលខាងមុខ\u00A0។",
                    "ត្រូវរៀបចំការប្រឡងសាកល្បងក្នុងថ្នាក់ ដើម្បីឱ្យសិស្សស៊ាំនឹងទម្រង់វិញ្ញាសា\u00A0។",
                    "ការធ្វើតេស្តស្តង់ដាអំណានតាមថ្នាក់\u00A0។",
                    "ការធ្វើតេស្តស្តង់ដាប្រចាំខែ\u00A0។",
                ],
            },
            {
                "title": "វិន័យ និងសីលធម៌",
                "points": [
                    "ពង្រឹងវិន័យសិស្សលើការស្លៀកពាក់ឯកសណ្ឋានសាលា និងការគោរពទង់ជាតិ\u00A0។",
                    "លោកគ្រូ អ្នកគ្រូត្រូវធ្វើជាគំរូដ៏ល្អសម្រាប់សិស្សានុសិស្ស ទាំងពាក្យសម្តី និងកាយវិការ\u00A0។",
                ],
            },
            {
                "title": "បរិស្ថាន និងអនាម័យ",
                "points": [
                    "ជំរុញឱ្យមានការសម្អាតតាមថ្នាក់រៀន និងទីធ្លាសាលាជាប្រចាំ\u00A0។",
                    "អនុវត្តកម្មវិធី «សាលារៀនគ្មានប្លាស្ទិក» និងការដាំដើមឈើបន្ថែមដើម្បីបង្កើនសោភ័ណភាព\u00A0។",
                    "បន្ទប់ទឹកត្រូវស្អាត មានទឹករាល់ថ្ងៃ\u00A0។",
                    "កន្លែងលាងដៃ បន្ទប់ទឹកតាមថ្នាក់ទិញសាប៊ូរៀងខ្លួនដើម្បីការពារ និងសម្អាត\u00A0។",
                ],
            },
            {
                "title": "បញ្ហាផ្សេងៗ",
                "points": [
                    "មតិយោបល់ពិភាក្សា និងសំណូមពរពីសំណាក់លោកគ្រូ អ្នកគ្រូ\u00A0។",
                ],
            },
        ],
    }


def get_blank_meeting_template_data(user_prefs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Blank customizable administrative Word template with Banloung staff list pre-filled."""
    prefs = dict(DEFAULT_MEETING_PREFS)
    if user_prefs:
        prefs.update({k: v for k, v in user_prefs.items() if v})
    return {
        **prefs,
        "meeting_subject": "................................................................................",
        "date_words": "ថ្ងៃ.......... ... កើត/រោច ខែ.......... ឆ្នាំ.......... ...ស័ក ព.ស. ពីរពាន់ប្រាំរយ.......... ត្រូវនឹងថ្ងៃទី ...... ខែ .......... ឆ្នាំ ពីរពាន់..........",
        "date_numerals": "ថ្ងៃ.......... ..... ខែ .......... ឆ្នាំ .......... ព.ស .......... ត្រូវថ្ងៃទី ..... ខែ .......... ឆ្នាំ ..........",
        "staff_list": list(DEFAULT_STAFF_LIST),
        "agendas": [
            {
                "title": "............................................................",
                "points": [
                    "....................................................................................................",
                    "....................................................................................................",
                ],
            },
            {
                "title": "............................................................",
                "points": [
                    "....................................................................................................",
                    "....................................................................................................",
                ],
            },
            {
                "title": "បញ្ហាផ្សេងៗ",
                "points": [
                    "មតិយោបល់ពិភាក្សា និងសំណូមពរពីសំណាក់លោកគ្រូ អ្នកគ្រូ\u00A0។",
                ],
            },
        ],
    }


def normalize_meeting_data(
    raw: Optional[Dict[str, Any]],
    user_prefs: Optional[Dict[str, Any]] = None,
    hint_text: str = "",
) -> Dict[str, Any]:
    prefs = dict(DEFAULT_MEETING_PREFS)
    if user_prefs:
        prefs.update({k: v for k, v in user_prefs.items() if v})

    src = raw if isinstance(raw, dict) else {}
    def_words, def_nums = _get_cambodia_date_defaults()

    subject = clean_khmer_text(src.get("meeting_subject") or hint_text, "ការងាររៀន និងបង្រៀន និងកិច្ចការរដ្ឋបាលប្រចាំខែ")
    subject = re.sub(r"^ស្តីពី\s*", "", subject).strip()
    date_words = clean_khmer_text(src.get("date_words"), def_words)
    date_numerals = clean_khmer_text(src.get("date_numerals"), def_nums)
    start_time_words = clean_khmer_text(src.get("start_time_words"), prefs["start_time_words"])
    end_time = clean_khmer_text(src.get("end_time"), prefs["end_time"])

    agendas_out: List[Dict[str, Any]] = []
    raw_agendas = src.get("agendas")
    if isinstance(raw_agendas, list):
        for item in raw_agendas[:10]:
            if isinstance(item, str):
                t = clean_khmer_text(item, "")
                if t:
                    agendas_out.append({
                        "title": t,
                        "points": [f"លោកប្រធានអង្គប្រជុំ និងសមាជិកបានពិភាក្សា និងឯកភាពអនុវត្តលើ {t}\u00A0។"],
                    })
                continue
            if not isinstance(item, dict):
                continue
            title = clean_khmer_text(item.get("title"), "")
            title = re.sub(r"^[០-៩0-9]+\s*[.\)]\s*", "", title).strip()
            if not title:
                continue
            raw_pts = item.get("points") or []
            if isinstance(raw_pts, str):
                raw_pts = [p for p in raw_pts.split("\n") if p.strip()]
            pts_out: List[str] = []
            for p in raw_pts[:6]:
                cp = clean_khmer_text(p, "")
                cp = re.sub(r"^[•\-\*]+\s*", "", cp).strip()
                if cp:
                    pts_out.append(cp)
            if not pts_out:
                pts_out = [f"ពិភាក្សា និងដាក់ផែនការអនុវត្តលើ {title}\u00A0។"]
            agendas_out.append({"title": title, "points": pts_out})

    if not agendas_out:
        agendas_out = get_banloung_sample_meeting_data(prefs)["agendas"]

    return {
        **prefs,
        "meeting_subject": subject,
        "date_words": date_words,
        "date_numerals": date_numerals,
        "start_time_words": start_time_words,
        "end_time": end_time,
        "staff_list": list(DEFAULT_STAFF_LIST),
        "agendas": agendas_out,
    }


# ---------------------------------------------------------------------------
# Fast Gemini Prompt & Compact JSON Extractor (Text-only & Vision)
# ---------------------------------------------------------------------------

def _build_meeting_gemini_prompt(agenda_text: str = "", has_image: bool = False) -> str:
    def_words, def_nums = _get_cambodia_date_defaults()
    src_note = (
        "អានរូបភាពក្រដាសរបៀបវារៈ ឬកំណត់ត្រាប្រជុំ រួចបំប្លែងជាកំណត់ហេតុប្រជុំរដ្ឋបាលសាលារៀន"
        if has_image
        else "អានរបៀបវារៈប្រជុំខាងក្រោម រួចពង្រីកជាកំណត់ហេតុប្រជុំរដ្ឋបាលសាលារៀន"
    )
    user_block = f"\nរបៀបវារៈ/ព័ត៌មានពីអ្នកប្រើ៖\n{agenda_text.strip()}\n" if agenda_text.strip() else ""
    return (
        f"អ្នកគឺជាលេខាធិការរដ្ឋបាលសាលាបឋមសិក្សានៅកម្ពុជា។\n"
        f"{src_note} ជា Compact JSON សុទ្ធ (ហាម Markdown ហាមលាយអក្សរថៃ)។\n"
        f"{user_block}\n"
        f"ច្បាប់ដាច់ខាត៖\n"
        f"1. អក្ខរាវិរុទ្ធខ្មែរត្រឹមត្រូវតាមវចនានុក្រមសម្ដេចជួនណាត (សម្ភារឧបទ្ទេស, សណ្តាប់ធ្នាប់, ប្តេជ្ញាចិត្ត, អនុវត្ត, ឱ្យ)។\n"
        f"2. `agendas`: រក្សាលំដាប់របៀបវារៈដែលអ្នកប្រើផ្ដល់ឱ្យ (ចំណងជើងខ្លីច្បាស់ + ៣–៥ ចំណុចខ្លឹមសារពិភាក្សា, ការណែនាំរបស់ប្រធាន និងផែនការអនុវត្តជាក់ស្ដែង)។\n"
        f"3. បើអ្នកប្រើមិនបានបញ្ជាក់ថ្ងៃប្រជុំទេ ប្រើកាលបរិច្ឆេទលំនាំ៖\n"
        f"   - `date_words`: \"{def_words}\"\n"
        f"   - `date_numerals`: \"{def_nums}\"\n"
        f"4. បើអ្នកប្រើមិនបានបញ្ជាក់ម៉ោងទេ ប្រើ `start_time_words`: \"ប្រាំបួននិងសាមសិបនាទី ព្រឹក\" និង `end_time`: \"១១:០០ នាទីព្រឹក\"។\n\n"
        f"បញ្ជូនតែ Compact JSON តាមទម្រង់នេះគត់៖\n"
        f'{{\n'
        f'  "meeting_subject": "ចំណងជើងខ្លីសម្រាប់ដាក់ក្រោយ ស្តីពី...",\n'
        f'  "date_words": "...",\n'
        f'  "date_numerals": "...",\n'
        f'  "start_time_words": "ប្រាំបួននិងសាមសិបនាទី ព្រឹក",\n'
        f'  "end_time": "១១:០០ នាទីព្រឹក",\n'
        f'  "agendas": [\n'
        f'    {{"title": "ចំណងជើងរបៀបវារៈទី១", "points": ["ចំណុច១...", "ចំណុច២...", "ចំណុច៣..."]}}\n'
        f'  ]\n'
        f'}}'
    )


def analyze_meeting_with_gemini(
    agenda_text: str = "",
    image_bytes: Optional[bytes] = None,
    user_prefs: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Extracts/expands meeting agendas via Wave-1 Fast Model Racing + SSE Streaming.
    Text-only calls finish in ~2-5s; photo calls resize to <= 900px cleanly.
    """
    prompt = _build_meeting_gemini_prompt(agenda_text=agenda_text, has_image=bool(image_bytes))
    parts: List[Dict[str, Any]] = [{"text": prompt}]
    if image_bytes:
        opt_bytes, mime = _optimize_image_for_vision(image_bytes, max_side=900)
        b64 = base64.b64encode(opt_bytes).decode("ascii")
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    raw_json, model_or_err = call_gemini_vision_json_with_budget(
        parts=parts,
        total_budget_sec=35.0,
        per_attempt_sec=16.0,
        safety_settings=_SAFETY_BLOCK_NONE,
    )
    if raw_json is None:
        return None, model_or_err
    norm = normalize_meeting_data(raw_json, user_prefs=user_prefs, hint_text=agenda_text)
    return norm, model_or_err


# ---------------------------------------------------------------------------
# 100%-Exact Word (.docx) Generator (Pages 1-2 Minutes + Page 3 Attendance)
# ---------------------------------------------------------------------------

def _add_indented_bullet(
    doc: Any,
    text: str,
    left_in: float = 0.50,
    hanging_in: float = 0.22,
    size_pt: float = 11.0,
    space_after: float = 1.5,
) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches

    p = _docx_add_p(
        doc,
        f"•\t{clean_khmer_text(text)}",
        font_name="Khmer OS Battambang",
        size_pt=size_pt,
        align=WD_ALIGN_PARAGRAPH.JUSTIFY,
        space_before=0.0,
        space_after=space_after,
        line_spacing=1.15,
    )
    p.paragraph_format.left_indent = Inches(left_in)
    p.paragraph_format.first_line_indent = Inches(-hanging_in)


def _add_national_header_block(doc: Any, school_name: str) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    _docx_add_p(
        doc,
        "ព្រះរាជាណាចក្រកម្ពុជា",
        font_name="Khmer OS Moul Light",
        size_pt=12.0,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=0.0,
        space_after=1.0,
        line_spacing=1.15,
    )
    _docx_add_p(
        doc,
        "ជាតិ សាសនា ព្រះមហាក្សត្រ",
        font_name="Khmer OS Moul Light",
        size_pt=12.0,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=0.0,
        space_after=2.0,
        line_spacing=1.15,
    )
    _docx_add_p(
        doc,
        "──────────",
        font_name="Khmer OS Battambang",
        size_pt=9.0,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=0.0,
        space_after=3.0,
        line_spacing=1.0,
    )
    _docx_add_p(
        doc,
        school_name,
        font_name="Khmer OS Moul Light",
        size_pt=11.0,
        align=WD_ALIGN_PARAGRAPH.LEFT,
        space_before=0.0,
        space_after=3.0,
        line_spacing=1.15,
    )


def _add_two_col_signature_table(
    doc: Any,
    left_lines: List[str],
    right_lines: List[str],
    right_name: str,
) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches

    tbl = doc.add_table(rows=1, cols=2)
    tbl.autofit = False
    _docx_remove_table_borders(tbl)
    row = tbl.rows[0]
    _docx_set_row_cant_split(row)

    for col_idx, cell_lines in enumerate((left_lines, right_lines)):
        cell = row.cells[col_idx]
        cell.width = Inches(3.38)
        _docx_clear_first_p(cell)
        for line in cell_lines:
            _docx_add_p(
                cell,
                line,
                font_name="Khmer OS Battambang",
                size_pt=11.0,
                bold=False,
                align=WD_ALIGN_PARAGRAPH.CENTER,
                space_before=0.0,
                space_after=3.0,
                line_spacing=1.15,
            )
        if col_idx == 1 and right_name:
            # Signature gap + Secretary name
            _docx_add_p(cell, "", font_name="Khmer OS Battambang", size_pt=11.0, space_after=14.0)
            _docx_add_p(
                cell,
                right_name,
                font_name="Khmer OS Battambang",
                size_pt=11.0,
                align=WD_ALIGN_PARAGRAPH.CENTER,
                space_before=0.0,
                space_after=0.0,
            )


def generate_meeting_minutes_docx(
    meeting_data: Dict[str, Any],
    output_path: Optional[str] = None,
) -> bytes:
    """
    Generates 100%-exact 3-page Cambodian School Meeting Minutes + 7-Column Attendance Sheet (.docx).
    Returns bytes and optionally writes to `output_path`.
    """
    from docx import Document
    from docx.enum.table import WD_ALIGN_VERTICAL, WD_ROW_HEIGHT_RULE
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches

    d = meeting_data
    school_name = str(d.get("school_name") or DEFAULT_MEETING_PREFS["school_name"])
    chairperson = str(d.get("chairperson") or DEFAULT_MEETING_PREFS["chairperson"])
    chair_role = str(d.get("chair_role") or f"នាយក{school_name}")
    chairperson_short = str(d.get("chairperson_short") or DEFAULT_MEETING_PREFS["chairperson_short"])
    deputy = str(d.get("deputy") or DEFAULT_MEETING_PREFS["deputy"])
    secretary = str(d.get("secretary") or DEFAULT_MEETING_PREFS["secretary"])
    secretary_short = str(d.get("secretary_short") or DEFAULT_MEETING_PREFS["secretary_short"])

    staff_list = list(d.get("staff_list") or DEFAULT_STAFF_LIST)
    total_cnt = len(staff_list)
    female_cnt = sum(1 for row in staff_list if len(row) >= 3 and "ស្រី" in str(row[2]))
    total_words = _khmer_num_to_words(total_cnt)
    female_words = _khmer_num_to_words(female_cnt)

    doc = Document()
    sec = doc.sections[0]
    sec.page_width = Inches(8.27)
    sec.page_height = Inches(11.69)
    sec.top_margin = Inches(0.65)
    sec.bottom_margin = Inches(0.60)
    sec.left_margin = Inches(0.80)
    sec.right_margin = Inches(0.70)

    # ------------------------------------------------------------------
    # PAGE 1–2: កំណត់ហេតុប្រជុំ
    # ------------------------------------------------------------------
    _add_national_header_block(doc, school_name)

    _docx_add_p(
        doc,
        "កំណត់ហេតុប្រជុំ",
        font_name="Khmer OS Moul Light",
        size_pt=11.0,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=2.0,
        space_after=2.0,
        line_spacing=1.15,
    )
    _docx_add_p(
        doc,
        clean_khmer_text(f"ស្តីពី{d['meeting_subject']}"),
        font_name="Khmer OS Battambang",
        size_pt=11.0,
        bold=True,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=0.0,
        space_after=5.0,
        line_spacing=1.15,
    )

    opening_text = clean_khmer_text(
        f"{d['date_words']} វេលាម៉ោង {d['start_time_words']} នៅ{school_name} ក្រោមអធិបតីភាព "
        f"{chairperson} ជា{chair_role} {deputy} និងលេខាកត់ត្រា {secretary}\u00A0។ "
        f"សមាសភាពចូលរួម៖ លោកគ្រូ អ្នកគ្រូ បុគ្គលិកអប់រំ សរុបចំនួន {total_words} នាក់ ស្រី {female_words} នាក់\u00A0។ "
        f"(ដូចមានក្នុងបញ្ជីវត្តមានជូនភ្ជាប់)"
    )
    p_open = _docx_add_p(
        doc,
        opening_text,
        font_name="Khmer OS Battambang",
        size_pt=11.0,
        align=WD_ALIGN_PARAGRAPH.JUSTIFY,
        space_before=0.0,
        space_after=5.0,
        line_spacing=1.20,
    )
    p_open.paragraph_format.first_line_indent = Inches(0.40)

    _docx_add_p(
        doc,
        "របៀបវារៈនៃការប្រជុំ",
        font_name="Khmer OS Moul Light",
        size_pt=11.0,
        underline=True,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=2.0,
        space_after=4.0,
        line_spacing=1.15,
        keep_with_next=True,
    )

    agendas = list(d.get("agendas") or [])
    for idx, ag in enumerate(agendas, start=1):
        km_idx = _to_khmer_digits(str(idx))
        p_sum = _docx_add_p(
            doc,
            f"{km_idx}. {clean_khmer_text(ag['title'])}",
            font_name="Khmer OS Battambang",
            size_pt=11.0,
            align=WD_ALIGN_PARAGRAPH.LEFT,
            space_before=0.0,
            space_after=1.5,
            line_spacing=1.15,
        )
        p_sum.paragraph_format.left_indent = Inches(0.50)

    p_trans = _docx_add_p(
        doc,
        clean_khmer_text(
            f"ក្រោយពីជួបជុំសំណេះសំណាលគ្នាសមគួរហើយនោះ{chairperson_short} ជាប្រធានអង្គប្រជុំបានប្រកាស"
            f"បើកសម័យប្រជុំតាមរបៀបវារៈដែលបានគ្រោងទុកជាបន្តបន្ទាប់\u00A0។"
        ),
        font_name="Khmer OS Battambang",
        size_pt=11.0,
        align=WD_ALIGN_PARAGRAPH.JUSTIFY,
        space_before=4.0,
        space_after=4.0,
        line_spacing=1.20,
    )
    p_trans.paragraph_format.first_line_indent = Inches(0.50)

    for idx, ag in enumerate(agendas, start=1):
        km_idx = _to_khmer_digits(str(idx))
        _docx_add_p(
            doc,
            f"{km_idx}. {clean_khmer_text(ag['title'])}",
            font_name="Khmer OS Battambang",
            size_pt=11.0,
            bold=True,
            align=WD_ALIGN_PARAGRAPH.LEFT,
            space_before=4.0,
            space_after=2.0,
            line_spacing=1.15,
            keep_with_next=True,
        )
        for pt_line in ag.get("points") or []:
            _add_indented_bullet(doc, pt_line, left_in=0.50, hanging_in=0.22, size_pt=11.0, space_after=1.5)

    p_c1 = _docx_add_p(
        doc,
        clean_khmer_text(
            "អង្គប្រជុំបានឯកភាពគ្នាខ្ពស់លើចំណុចដែលបានលើកឡើងខាងលើ និងប្តេជ្ញាចិត្តអនុវត្តឱ្យមានប្រសិទ្ធភាពបំផុត\u00A0។"
        ),
        font_name="Khmer OS Battambang",
        size_pt=11.0,
        align=WD_ALIGN_PARAGRAPH.JUSTIFY,
        space_before=6.0,
        space_after=3.0,
        line_spacing=1.20,
    )
    p_c1.paragraph_format.first_line_indent = Inches(0.40)

    p_c2 = _docx_add_p(
        doc,
        clean_khmer_text(
            f"អង្គប្រជុំបានបញ្ចប់នៅថ្ងៃខែឆ្នាំដដែល វេលាម៉ោង {d['end_time']} ក្រោមបរិយាកាសរីករាយ និងយោគយល់គ្នា\u00A0។"
        ),
        font_name="Khmer OS Battambang",
        size_pt=11.0,
        align=WD_ALIGN_PARAGRAPH.JUSTIFY,
        space_before=0.0,
        space_after=10.0,
        line_spacing=1.20,
    )
    p_c2.paragraph_format.first_line_indent = Inches(0.40)

    _add_two_col_signature_table(
        doc,
        left_lines=["បានឃើញ និងឯកភាព", "ប្រធានអង្គប្រជុំ"],
        right_lines=["លេខាកត់ត្រា"],
        right_name=secretary_short,
    )

    # ------------------------------------------------------------------
    # PAGE 3: បញ្ជីវត្តមានសមាជិកចូលរួមប្រជុំ (Page Break)
    # ------------------------------------------------------------------
    doc.add_page_break()
    _add_national_header_block(doc, school_name)

    _docx_add_p(
        doc,
        "បញ្ជីវត្តមានសមាជិកចូលរួមប្រជុំស្តីពី",
        font_name="Khmer OS Moul Light",
        size_pt=11.0,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=2.0,
        space_after=2.0,
        line_spacing=1.15,
    )
    _docx_add_p(
        doc,
        clean_khmer_text(d["meeting_subject"]),
        font_name="Khmer OS Battambang",
        size_pt=11.0,
        bold=True,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=0.0,
        space_after=2.0,
        line_spacing=1.15,
    )
    _docx_add_p(
        doc,
        clean_khmer_text(d["date_numerals"]),
        font_name="Khmer OS Battambang",
        size_pt=10.5,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_before=0.0,
        space_after=6.0,
        line_spacing=1.15,
    )

    # 7-column bordered table (total width = 6.77 inches = 7% / 23% / 9% / 23% / 16% / 12% / 10%)
    col_widths_in = (0.47, 1.56, 0.61, 1.56, 1.08, 0.81, 0.68)
    headers = ("ល.រ", "គោត្តនាម និង នាម", "ភេទ", "តួនាទី/ភារកិច្ច", "លេខទូរសព្ទ", "ហត្ថលេខា", "ផ្សេងៗ")

    att_tbl = doc.add_table(rows=1 + len(staff_list), cols=7)
    att_tbl.autofit = False
    _docx_set_table_borders(att_tbl, color="222222", sz="6")

    # Header Row
    hdr_row = att_tbl.rows[0]
    _docx_set_row_header(hdr_row)
    _docx_set_row_cant_split(hdr_row)
    hdr_row.height = Inches(0.34)
    hdr_row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
    for c_idx, h_text in enumerate(headers):
        cell = hdr_row.cells[c_idx]
        cell.width = Inches(col_widths_in[c_idx])
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _docx_set_cell_shading(cell, "EEF4FB")
        _docx_set_cell_margins(cell, top=60, bottom=60, left=60, right=60)
        _docx_clear_first_p(cell)
        _docx_add_p(
            cell,
            h_text,
            font_name="Khmer OS Battambang",
            size_pt=10.5,
            bold=True,
            align=WD_ALIGN_PARAGRAPH.CENTER,
            space_before=0.0,
            space_after=0.0,
            line_spacing=1.1,
        )

    # Data Rows (each >= 0.35in height for handwritten signature)
    for r_idx, member in enumerate(staff_list, start=1):
        row = att_tbl.rows[r_idx]
        _docx_set_row_cant_split(row)
        row.height = Inches(0.35)
        row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
        vals = (
            member[0] if len(member) > 0 else _to_khmer_digits(str(r_idx)),
            member[1] if len(member) > 1 else "",
            member[2] if len(member) > 2 else "",
            member[3] if len(member) > 3 else "",
            member[4] if len(member) > 4 else "",
            "",
            "",
        )
        for c_idx, val_txt in enumerate(vals):
            cell = row.cells[c_idx]
            cell.width = Inches(col_widths_in[c_idx])
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _docx_set_cell_margins(cell, top=55, bottom=55, left=70, right=70)
            _docx_clear_first_p(cell)
            align = WD_ALIGN_PARAGRAPH.LEFT if c_idx in (1, 3) else WD_ALIGN_PARAGRAPH.CENTER
            _docx_add_p(
                cell,
                val_txt,
                font_name="Khmer OS Battambang",
                size_pt=10.5,
                align=align,
                space_before=0.0,
                space_after=0.0,
                line_spacing=1.1,
            )

    _docx_add_p(
        doc,
        f"បញ្ឈប់បញ្ជីត្រឹមចំនួន {_to_two_digit_khmer(total_cnt)} នាក់ ស្រី {_to_two_digit_khmer(female_cnt)} នាក់\u00A0។",
        font_name="Khmer OS Battambang",
        size_pt=11.0,
        align=WD_ALIGN_PARAGRAPH.LEFT,
        space_before=8.0,
        space_after=12.0,
        line_spacing=1.15,
    )

    _add_two_col_signature_table(
        doc,
        left_lines=["បានឃើញ និង ឯកភាព", "ប្រធានអង្គប្រជុំ"],
        right_lines=["អ្នកស្រង់វត្តមាន"],
        right_name=secretary_short,
    )

    buf = io.BytesIO()
    doc.save(buf)
    docx_bytes = buf.getvalue()
    if output_path:
        with open(output_path, "wb") as f:
            f.write(docx_bytes)
    return docx_bytes


# ---------------------------------------------------------------------------
# Telegram Dispatch, Interactive Menu, /meeting_setup & Callback Handler
# ---------------------------------------------------------------------------

def _send_meeting_prompt_menu(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
) -> None:
    set_meeting_session_active(chat_id, True)
    menu_text = (
        f"{MEETING_FORCE_REPLY_MARKER}\n\n"
        "សូម Reply <b>សាររបៀបវារៈប្រជុំ</b> ឬ <b>រូបភាពក្រដាសរបៀបវារៈ</b> មកទីនេះ៖\n"
        "• ឧទាហរណ៍៖ <code>១. ការងារបង្រៀនប្រចាំខែ ២. រៀបចំការប្រឡង ៣. បញ្ហាផ្សេងៗ</code>\n"
        "• ឬផ្ញើរូបភាពរបៀបវារៈជាមួយ Caption <code>/meeting</code> ដើម្បីទទួលបានឯកសារ Word (<code>.docx</code>)\n"
        "• អាចកំណត់ឈ្មោះសាលា/ប្រធាន/លេខា តាម <code>/meeting_setup</code>"
    )
    reply_markup = {
        "force_reply": True,
        "selective": True,
        "input_field_placeholder": "វាយរបៀបវារៈប្រជុំ ១. ... ២. ... ឬផ្ញើរូបភាព",
        "inline_keyboard": [
            [{"text": "📄 ទាញយកគម្រូកំណត់ហេតុប្រជុំទទេ (.docx)", "callback_data": f"{MEETING_CALLBACK_PREFIX}blank_template"}],
        ],
    }
    bot.send_message(
        chat_id,
        menu_text,
        reply_to_message_id=message_id,
        reply_markup=reply_markup,
        parse_mode="HTML",
    )


def _send_meeting_docx(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    meeting_data: Dict[str, Any],
    model_used: str = "",
    is_blank: bool = False,
) -> Tuple[bool, str]:
    filename = build_meeting_filename(meeting_data, is_blank=is_blank)
    tmp_path = os.path.join(
        tempfile.gettempdir(),
        f"meeting_doc_{chat_id}_{int(time.time() * 1000)}.docx",
    )
    try:
        docx_bytes = generate_meeting_minutes_docx(meeting_data, output_path=tmp_path)
        if not docx_bytes or not docx_bytes.startswith(b"PK"):
            return False, "Generated DOCX invalid"

        import html as _html
        caption = (
            f"📄 <b>គម្រូកំណត់ហេតុប្រជុំ &amp; បញ្ជីវត្តមានទទេ</b> ({_html.escape(meeting_data['school_name'])})"
            if is_blank
            else f"📝 <b>កំណត់ហេតុប្រជុំ &amp; បញ្ជីវត្តមាន៖</b> {_html.escape(meeting_data['meeting_subject'][:120])}"
        )
        ok = _tg_send_document_fast(
            bot=bot,
            chat_id=chat_id,
            file_bytes=docx_bytes,
            filename=filename,
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            caption=caption,
            reply_to_message_id=message_id,
            ascii_fallback="meeting_minutes_banloung.docx",
        )
        return (ok, "" if ok else "Telegram upload failed")
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def dispatch_meeting_setup_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "/meeting_setup",
) -> None:
    m = _MEETING_SETUP_RE.match((raw_text or "").strip())
    arg = (m.group(1) or "").strip() if m else ""
    if not arg:
        cur = get_user_meeting_prefs(chat_id)
        msg = (
            "⚙️ <b>ការកំណត់លំនាំដើមកំណត់ហេតុប្រជុំ (<code>/meeting_setup</code>)</b>\n\n"
            f"• <b>សាលា៖</b> {cur['school_name']}\n"
            f"• <b>ប្រធានអង្គប្រជុំ៖</b> {cur['chairperson']} ({cur['chair_role']})\n"
            f"• <b>នាយករង៖</b> {cur['deputy']}\n"
            f"• <b>លេខាកត់ត្រា៖</b> {cur['secretary']}\n\n"
            "💡 <i>របៀបកែ៖</i>\n"
            "<code>/meeting_setup សាលា=សាលាបឋមសិក្សា បាន្លូង | ប្រធាន=លោកគ្រូ កែម ផល្លា | លេខា=លោកគ្រូ លី មករា</code>"
        )
        bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")
        return

    updates: Dict[str, str] = {}
    key_map = {
        "សាលា": "school_name", "school": "school_name",
        "ប្រធាន": "chairperson", "chair": "chairperson",
        "តួនាទីប្រធាន": "chair_role", "role": "chair_role",
        "នាយករង": "deputy", "deputy": "deputy",
        "លេខា": "secretary", "secretary": "secretary",
        "ម៉ោងចាប់ផ្ដើម": "start_time_words", "start": "start_time_words",
        "ម៉ោងបញ្ចប់": "end_time", "end": "end_time",
    }
    for segment in re.split(r"[|\n]+", arg):
        if "=" not in segment:
            continue
        k_raw, v_raw = segment.split("=", 1)
        mapped = key_map.get(k_raw.strip().lower())
        if mapped and v_raw.strip():
            updates[mapped] = v_raw.strip()

    if not updates:
        bot.send_message(
            chat_id,
            "⚠️ ទម្រង់មិនត្រឹមត្រូវ។ សូមប្រើ៖ <code>/meeting_setup សាលា=... | ប្រធាន=... | លេខា=...</code>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return

    updated = set_user_meeting_prefs(chat_id, updates)
    bot.send_message(
        chat_id,
        f"✅ បានរក្សាទុកការកំណត់រួចរាល់!\n• សាលា៖ {updated['school_name']}\n• ប្រធាន៖ {updated['chairperson']}\n• លេខា៖ {updated['secretary']}",
        reply_to_message_id=message_id,
    )


def dispatch_meeting_command(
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
) -> None:
    """
    Main entry point for `/meeting` (`/meet`, `/minute`, `/knh`) supporting:
    - Text agendas directly after command
    - Agenda photo(s) / replied photo / image document
    - Bare `/meeting` interactive prompt + blank `.docx` callback button
    """
    if _is_duplicate_request(chat_id, message_id, update_id):
        print(f"[MeetingMinutes Dedup] Skipping duplicate retry chat={chat_id} msg={message_id}")
        return

    cleaned_arg = (extra_args or "").strip()
    if not cleaned_arg:
        raw_s = (raw_text or "").strip()
        m = _MEETING_CMD_RE.match(raw_s)
        if m:
            cleaned_arg = (m.group(1) or "").strip()
        elif from_force_reply and not raw_s.startswith("/"):
            cleaned_arg = raw_s

    img_file_id = _extract_image_file_id(photo=photo, document=document, reply_to_msg=reply_to_msg)

    # Mode 3: Bare `/meeting` without agenda text or photo -> Interactive menu + Blank template button
    if not cleaned_arg and not img_file_id:
        _send_meeting_prompt_menu(bot, chat_id, message_id)
        return

    set_meeting_session_active(chat_id, False)
    status_msg_id = _tg_send_status_message(
        bot,
        chat_id,
        "📝 កំពុងវិភាគរបៀបវារៈ និងរៀបចំកំណត់ហេតុប្រជុំ (.docx)...",
        reply_to_message_id=message_id,
    )
    current_stage = "Init"
    t_start = time.monotonic()

    with TypingIndicator(chat_id=chat_id, session=_HTTP_SESSION, bot=bot, interval_sec=4.0):
        try:
            prefs = get_user_meeting_prefs(chat_id)
            image_bytes: Optional[bytes] = None
            if img_file_id:
                current_stage = "DownloadPhoto"
                raw_bytes = _tg_get_file_bytes_fast(bot, img_file_id)
                if not raw_bytes:
                    raise RuntimeError("មិនអាចទាញយករូបភាពពី Telegram បានទេ")
                _, image_bytes = prepare_transposed_lesson_image(raw_bytes)

            current_stage = "GeminiAnalyze"
            meeting_data, model_or_err = analyze_meeting_with_gemini(
                agenda_text=cleaned_arg,
                image_bytes=image_bytes,
                user_prefs=prefs,
            )
            if not meeting_data:
                raise RuntimeError(model_or_err or "Gemini មិនអាចវិភាគរបៀបវារៈបានទេ")

            current_stage = "BuildAndSendDocx"
            ok_sent, err_detail = _send_meeting_docx(
                bot=bot,
                chat_id=chat_id,
                message_id=message_id,
                meeting_data=meeting_data,
                model_used=model_or_err,
                is_blank=False,
            )
            if not ok_sent:
                raise RuntimeError(err_detail or "Failed to generate or upload DOCX")

            elapsed_s = time.monotonic() - t_start
            if status_msg_id:
                _tg_edit_status_message(
                    bot,
                    chat_id,
                    status_msg_id,
                    f"✅ បានបង្កើតកំណត់ហេតុប្រជុំ & បញ្ជីវត្តមាន (.docx) រួចរាល់! (ប្រើពេល {elapsed_s:.1f}s)",
                )
        except BaseException as exc:
            err_msg = f"❌ មានបញ្ហានៅជំហាន [{current_stage}]: {type(exc).__name__}: {str(exc)[:200]}"
            print(f"[MeetingMinutes Dispatch Error] {err_msg}")
            if status_msg_id:
                _tg_edit_status_message(bot, chat_id, status_msg_id, err_msg)
            else:
                try:
                    bot.send_message(chat_id, err_msg, reply_to_message_id=message_id)
                except Exception:
                    pass


def handle_meeting_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
) -> bool:
    if not data.startswith(MEETING_CALLBACK_PREFIX):
        return False
    action = data[len(MEETING_CALLBACK_PREFIX):].strip().lower()
    if action == "blank_template":
        bot.answer_callback_query(cq_id, text="📄 កំពុងបង្កើតគម្រូកំណត់ហេតុប្រជុំទទេ (.docx)...")
        with TypingIndicator(chat_id=chat_id, session=_HTTP_SESSION, bot=bot, interval_sec=4.0):
            prefs = get_user_meeting_prefs(chat_id)
            blank_data = get_blank_meeting_template_data(prefs)
            _send_meeting_docx(
                bot=bot,
                chat_id=chat_id,
                message_id=message_id,
                meeting_data=blank_data,
                is_blank=True,
            )
        return True
    if action == "start":
        bot.answer_callback_query(cq_id, text="📝 បើកមុខងារកំណត់ហេតុប្រជុំ")
        _send_meeting_prompt_menu(bot, chat_id, message_id)
        return True
    return False

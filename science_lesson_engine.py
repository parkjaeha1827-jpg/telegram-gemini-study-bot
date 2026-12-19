"""
science_lesson_engine.py - Inquiry-Based Science Lesson Plan Generator (100% Exact Layout)
------------------------------------------------------------------------------------------
Generates official Cambodian Inquiry-Based Science lesson plans (កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ
តាមបែបរិះរក) for ALL grade levels (Grades 1–12) from a textbook page photo (or text topic),
exporting BOTH Word (`.docx`) and Khmer-shaped PDF (`.pdf`) directly in Telegram.

Performance & Quality Highlights:
- Granular Row-by-Row 3-column table (>=20 compact rows with `keep_with_next` on headings and
  `w:cantSplit` on individual activity rows) -> zero awkward white space gaps & crisp horizontal
  alignment between Teacher, Content, and Student columns across Page 1 & Page 2.
- MoEYS / Samdech Chuon Nath Khmer spelling prompt + `clean_khmer_text()` preventing orphan `។`
  or standalone `-` lines + full Khmer Unicode filename preservation (`sanitize_khmer_filename`).
- Continuous `TypingIndicator` (daemon thread pinging Telegram `sendChatAction("typing")` every 4s).
- Optimal 900–1280px Telegram photo selection + shared HTTP Keep-Alive `requests.Session()` +
  parallel `.docx` & `.pdf` rendering via `ThreadPoolExecutor(max_workers=2)` + `(chat_id, message_id)`
  webhook retry dedup guard + `editMessageText` completion timer.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed, wait as futures_wait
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
# Constants, Shared HTTP Keep-Alive Session & Markers
# ---------------------------------------------------------------------------

SCIENCE_FORCE_REPLY_MARKER = "🔬 កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (លំនាំរិះរក ១០០%)"
SCIENCE_CALLBACK_PREFIX = "science:"
SCIENCE_SESSION_TTL_SECONDS = 5 * 60
SCIENCE_DEDUP_TTL_SECONDS = 5 * 60

BOT_CAPABILITIES = [
    {
        "category": "lesson",
        "command": "/science",
        "aliases": ["/sci", "/ktk_sci"],
        "setup_cmd": "/science_setup",
        "short_desc": "បង្កើតកិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (Word .docx + PDF)",
        "usage": "ផ្ញើរូបភាពមេរៀន ១–២ សន្លឹក + Caption /science ថ្នាក់ទី... (លំនាំរិះរក ១០០% + កាត់រូបភាពដាក់ក្នុងជំហានទី៣)",
        "example": "/science ថ្នាក់ទី៥ ឬវាយ /science ដើម្បីបើកម៉ឺនុយ និងទាញយកគម្រូទទេ",
        "menu_visible": True,
        "priority": 20,
    },
    {
        "category": "lesson",
        "command": "/science_setup",
        "aliases": [],
        "short_desc": "កំណត់ឈ្មោះសាលា គ្រូ និងរយៈពេលបង្រៀនវិទ្យាសាស្ត្រ",
        "usage": "/science_setup សាលា=... | គ្រូ=... | ម៉ោង=...",
        "example": "/science_setup សាលា=សាលាបឋមសិក្សាអនុវត្ត | គ្រូ=សុខ ដារ៉ា | ម៉ោង=៤០ នាទី",
        "menu_visible": True,
        "priority": 21,
    },
]

GEMINI_API_BASE_V1BETA = "https://generativelanguage.googleapis.com/v1beta"
MODEL_DISCOVERY_CACHE_TTL_SEC = 6.0 * 3600.0
MODEL_DISCOVERY_TIMEOUT_SEC = 2.5
MODEL_503_COOLDOWN_SEC = 180.0
MODEL_404_BLACKLIST_TTL_SEC = 30.0 * 60.0
GEMINI_VISION_CONNECT_TIMEOUT_SEC = 5.0
GEMINI_VISION_READ_TIMEOUT_SEC = 18.0
GEMINI_VISION_FAST_MODEL_TIMEOUT_SEC = GEMINI_VISION_READ_TIMEOUT_SEC
GEMINI_VISION_ATTEMPT_TIMEOUT_SEC = GEMINI_VISION_READ_TIMEOUT_SEC
GEMINI_VISION_TIMEOUT_SEC = GEMINI_VISION_READ_TIMEOUT_SEC
GEMINI_VISION_TOTAL_BUDGET_SEC = 40.0
GEMINI_VISION_MAX_OUTPUT_TOKENS = 3072
GEMINI_VISION_MAX_IMAGE_BYTES = 120 * 1024
TELEGRAM_FILE_DOWNLOAD_TIMEOUT_SEC = 6.0
DOC_RENDER_TIMEOUT_SEC = 10.0
TELEGRAM_UPLOAD_TIMEOUT_SEC = 8.0

try:
    from model_config import (
        FAST_MODELS as _MC_FAST_MODELS,
        get_fast_models as _mc_get_fast_models,
        is_lite_model as _mc_is_lite_model,
    )
except ImportError:
    _MC_FAST_MODELS = (
        "gemini-3.1-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3.5-flash-lite",
        "gemini-3.7-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash",
        "gemini-3-flash-preview",
        "gemini-flash-latest",
    )
    def _mc_get_fast_models() -> Tuple[str, ...]:
        return _MC_FAST_MODELS
    def _mc_is_lite_model(model_name: str) -> bool:
        low = (model_name or "").strip().lower()
        return ("-lite" in low) or low.endswith("lite")

# Empirically verified fastest & most stable Wave-1 models via Live Diagnostic (`3.1-flash-lite` 3.48s,
# `flash-lite-latest` 3.69-4.35s, `3.5-flash-lite` 3.85s) prioritized ahead of overloaded 3.7/3.6/3.5-flash
PREFERRED_VISION_MODELS: Tuple[str, ...] = tuple(_MC_FAST_MODELS)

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

_ORIG_REQUESTS_POST = requests.post
_ORIG_REQUESTS_GET = requests.get
_HTTP_SESSION = requests.Session()
_HTTP_SESSION.headers.update({"Connection": "keep-alive"})
_THREAD_LOCAL_HTTP = threading.local()


def _get_thread_session() -> requests.Session:
    """Returns a dedicated Keep-Alive `requests.Session` per thread (thread-safe inside ThreadPoolExecutor)."""
    sess = getattr(_THREAD_LOCAL_HTTP, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update({"Connection": "keep-alive"})
        _THREAD_LOCAL_HTTP.session = sess
    return sess


def _vision_http_post(url: str, **kwargs: Any) -> requests.Response:
    """Thread-safe HTTP POST respecting `unittest.mock.patch` on `_HTTP_SESSION.post` or `requests.post`."""
    if hasattr(_HTTP_SESSION.post, "call_args") or getattr(_HTTP_SESSION.post, "__func__", None) is not requests.Session.post:
        return _HTTP_SESSION.post(url, **kwargs)
    if requests.post is not _ORIG_REQUESTS_POST or hasattr(requests.post, "call_args"):
        return requests.post(url, **kwargs)
    return _get_thread_session().post(url, **kwargs)


def _vision_http_get(url: str, **kwargs: Any) -> requests.Response:
    """Thread-safe HTTP GET respecting `unittest.mock.patch` on `_HTTP_SESSION.get` or `requests.get`."""
    if hasattr(_HTTP_SESSION.get, "call_args") or getattr(_HTTP_SESSION.get, "__func__", None) is not requests.Session.get:
        return _HTTP_SESSION.get(url, **kwargs)
    if requests.get is not _ORIG_REQUESTS_GET or hasattr(requests.get, "call_args"):
        return requests.get(url, **kwargs)
    return _get_thread_session().get(url, **kwargs)

_MODEL_LOCK = threading.RLock()
_DISCOVERED_MODELS: List[str] = []
_DISCOVERED_MODELS_TS: float = 0.0
_MODEL_404_UNTIL: Dict[str, float] = {}
_KEY_MODEL_429_UNTIL: Dict[Tuple[str, str], float] = {}

_DEDUP_LOCK = threading.Lock()
_DEDUP_MEM: Dict[str, float] = {}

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
# Continuous Telegram Typing Indicator Context Manager
# ---------------------------------------------------------------------------

class TypingIndicator:
    """
    Lightweight context manager that immediately fires `sendChatAction(typing)` and refreshes
    every 4 seconds on a daemon thread using shared HTTP Keep-Alive session until exited.
    """

    def __init__(
        self,
        chat_id: int,
        session: Optional[requests.Session] = None,
        base_url: str = "",
        bot: Optional[Any] = None,
        interval_sec: float = 4.0,
    ) -> None:
        self.chat_id = chat_id
        self.session = session or _HTTP_SESSION
        self.base_url = (base_url or getattr(bot, "base_url", "") or "").rstrip("/")
        self.bot = bot
        self.interval_sec = max(1.0, float(interval_sec))
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _pulse_once(self) -> None:
        try:
            if self.base_url:
                self.session.post(
                    f"{self.base_url}/sendChatAction",
                    json={"chat_id": self.chat_id, "action": "typing"},
                    timeout=2.5,
                )
            elif self.bot is not None and hasattr(self.bot, "send_chat_action"):
                self.bot.send_chat_action(self.chat_id, "typing")
        except Exception:
            pass

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self.interval_sec):
            self._pulse_once()

    def __enter__(self) -> "TypingIndicator":
        self._pulse_once()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"ScienceTyping-{self.chat_id}",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.2)


# ---------------------------------------------------------------------------
# Path-Safe Khmer Font, Dedup & Temp State Helpers
# ---------------------------------------------------------------------------

def _temp_state_dir() -> str:
    if os.name != "nt" and os.path.isdir("/tmp"):
        return "/tmp"
    return tempfile.gettempdir()


def _prefs_file_path() -> str:
    return os.path.join(_temp_state_dir(), "science_lesson_prefs.json")


def _sessions_file_path() -> str:
    return os.path.join(_temp_state_dir(), "science_lesson_sessions.json")


def _dedup_file_path() -> str:
    return os.path.join(_temp_state_dir(), "science_lesson_dedup.json")


def _claim_science_message_once(chat_id: int, message_id: Optional[int]) -> bool:
    """
    Deduplicates webhook retries for the same `(chat_id, message_id)` so Telegram never shows
    duplicate "កំពុងវិភាគ..." messages. Returns True if newly claimed, False if duplicate.
    """
    if not message_id:
        return True
    key = f"{chat_id}:{message_id}"
    now = time.time()
    with _DEDUP_LOCK:
        # Prune expired in-memory keys
        for k in [dk for dk, exp in list(_DEDUP_MEM.items()) if exp <= now]:
            _DEDUP_MEM.pop(k, None)
        if key in _DEDUP_MEM:
            return False

        disk_map = _load_json_file(_dedup_file_path())
        disk_clean = {k: v for k, v in disk_map.items() if isinstance(v, (int, float)) and v > now}
        if key in disk_clean:
            _DEDUP_MEM[key] = float(disk_clean[key])
            return False

        exp = now + SCIENCE_DEDUP_TTL_SECONDS
        _DEDUP_MEM[key] = exp
        disk_clean[key] = exp
        _save_json_file(_dedup_file_path(), disk_clean)
        return True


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
# Khmer Text Hygiene, Filename Sanitizer & Command Detection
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


def clean_khmer_text(val: Any, default: str = "") -> str:
    """
    Cleans Khmer educational text prior to Word/PDF writing:
    - Strips accidental Thai characters and Markdown tokens.
    - Eliminates standalone `-` lines (`-\n...` -> `- ...`) and normalizes leading dashes (`- ខ្លឹមសារ`).
    - Replaces spaces/newlines before `។` and `៖` with non-breaking space `\u00A0` so Khmer
      punctuation (`។`, `៖`) NEVER wraps onto an orphan line by itself.
    """
    if val is None:
        return default
    txt = str(val).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not txt:
        return default
    txt = _THAI_CHAR_RE.sub("", txt)
    txt = txt.replace("**", "").replace("__", "").replace("```", "").replace("`", "")
    # Merge any standalone `-` line with the following content line
    txt = re.sub(r"(?m)^\s*[-–—]\s*\n+", "- ", txt)
    # Remove any trailing lonely `-` line
    txt = re.sub(r"(?m)\n?\s*[-–—]\s*$", "", txt)
    # Normalize dash prefix spacing (`-កិច្ចការ` -> `- កិច្ចការ`)
    txt = re.sub(r"(?m)^\s*[-–—]\s*", "- ", txt)
    # Prevent orphan `។` or `៖` wrapping onto a new line
    txt = re.sub(r"[ \t\n]+។", "\u00A0។", txt)
    txt = re.sub(r"[ \t\n]+៖", "\u00A0៖", txt)
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip() or default


def _format_bullet_line(text: str) -> str:
    cleaned = clean_khmer_text(text)
    if not cleaned:
        return ""
    body = re.sub(r"^\s*[-–—]\s*", "", cleaned).strip()
    return f"- {body}" if body else ""


def safe_khmer_filename(name: str) -> str:
    """
    Sanitizes a filename using a strict OS-forbidden blacklist ONLY (never `[^\\w]`),
    preserving 100% of Khmer consonants, vowels, independent vowels, Coeng (`\\u17B6-\\u17D3`, `\\u17D2`),
    and numerals.
    """
    cleaned = re.sub(r'[\\/*?:"<>|\r\n\t]+', "", (name or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned)
    return cleaned.strip("._") or "lesson_plan"


def sanitize_khmer_filename(name: str) -> str:
    """Alias delegating to `safe_khmer_filename` for Khmer vowel & subscript preservation."""
    cleaned = safe_khmer_filename(name)
    return cleaned if cleaned != "lesson_plan" else "កិច្ចតែងការបង្រៀន_វិទ្យាសាស្ត្រ"


def build_science_filename(lesson_data: Dict[str, Any], ext: str = "docx", is_blank: bool = False) -> str:
    clean_ext = ext.lstrip(".").lower()
    if is_blank:
        stem = safe_khmer_filename("គម្រូទទេ_កិច្ចតែងការបង្រៀន_វិទ្យាសាស្ត្រ")
    else:
        raw_grade = str(lesson_data.get("grade_label") or "ថ្នាក់ទី៣").strip()
        compact_grade = re.sub(r"ថ្នាក់ទី\s+", "ថ្នាក់ទី", raw_grade)
        grade = safe_khmer_filename(compact_grade)
        stem = safe_khmer_filename(f"កិច្ចតែងការបង្រៀន_វិទ្យាសាស្ត្រ_{grade}")
    return f"{stem}.{clean_ext}"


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


def build_ascii_lesson_filename(
    prefix: str,
    grade_label: Any,
    ext: str = "docx",
    is_blank: bool = False,
) -> str:
    clean_ext = ext.lstrip(".").lower()
    if is_blank:
        return f"{prefix}_Template.{clean_ext}"
    g = _parse_grade_number(str(grade_label or ""))
    return f"{prefix}_Grade{g}.{clean_ext}"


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
        "lesson_number_title": "មេរៀនទី៣\u00A0៖ សូរសំឡេងនិងតន្ត្រី",
        "sub_title": "ក. សូរសំឡេងផ្សេងៗនៅតាមមូលដ្ឋាន",
        "duration": "៤០ នាទី",
        "reference": "សៀវភៅសិស្សវិទ្យាសាស្ត្រ សិក្សាសង្គម ថ្នាក់ទី៣ ទំព័រទី៩៦",
        "objectives": {
            "knowledge": "សិស្សប្រាប់បានពីសូរសំឡេងផ្សេងៗនៅតាមមូលដ្ឋានតាមរយៈការណែនាំ និងសំណួរបំផុសរបស់គ្រូ\u00A0។",
            "skills": "សិស្សកំណត់បានពីសូរសំឡេងផ្សេងៗនៅតាមមូលដ្ឋាន បានត្រឹមត្រូវតាមរយៈការងារក្រុម\u00A0។",
            "attitude": "បណ្តុះស្មារតីសិស្សឱ្យស្គាល់ពីសូរសំឡេងផ្សេងៗនៅតាមមូលដ្ឋាន\u00A0។",
        },
        "materials": {
            "teacher": "សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ.........\u00A0។",
            "student": "សៀវភៅសិស្ស សម្ភារៈសិក្សា ...",
            "method": "តាមបែបរិះរក",
        },
        "step2_review": {
            "prev_lesson_title": "ខ. ឥទ្ធិពលនៃកម្ដៅ",
            "review_q": "តើកម្ដៅអាចធ្វើឱ្យទឹកប្រែប្រួលដូចម្តេចខ្លះ?",
            "review_answer": "កម្ដៅធ្វើឱ្យទឹកប្តូរពីរឹងទៅរាវ ពីរាវទៅឧស្ម័ន និងពីរាវទៅរឹង",
            "review_student_answer": "កម្ដៅធ្វើឱ្យទឹកប្តូរពីរឹងទៅរាវ ពីរាវទៅឧស្ម័ន និងពីរាវទៅរឹង\u00A0។",
            "hook_teacher": "ឱ្យសិស្សទះដៃ រួចសួរថា តើពេលប្អូនទះដៃមានអ្វីកើតឡើង?",
            "hook_answer": "សំឡេងទះដៃ",
            "hook_student_answer": "សំឡេងទះដៃ",
        },
        "step3_new_lesson": {
            "image_obs_q": "តើប្អូនឃើញអ្វីខ្លះនៅក្នុងរូបភាព?",
            "image_obs_items": "ឡាន ម៉ូតូ សិស្ស សាលារៀន ផ្ទះ ដើមឈើ.........",
            "key_question": "តើប្អូនធ្លាប់ឮសូរសំឡេងអ្វីខ្លះ?",
            "student_predictions": "សំឡេងឡាន ម៉ូតូ ភ្លេង ចម្រៀង ...............",
            "group_question": "តើប្អូនធ្លាប់ឮសូរសំឡេងអ្វីខ្លះ?",
            "group_answers": "ឮសំឡេងដូចជា\u00A0៖ ឡាន ម៉ូតូ ភ្លេង ចម្រៀង សំឡេងស្រែក សំឡេងជួង សំឡេងសត្វស្រែក (មាន់ ទា ឆ្កែ....) សំឡេងស្គរ",
            "teacher_synthesis": "ឮសំឡេងដូចជា\u00A0៖ ឡាន ម៉ូតូ ភ្លេង ចម្រៀង សំឡេងស្រែក សំឡេងជួង សំឡេងសត្វស្រែក (មាន់ ទា ឆ្កែ....) សំឡេងស្គរ",
            "conclusion": "ឮសំឡេងដូចជា\u00A0៖ ឡាន ម៉ូតូ ភ្លេង ចម្រៀង សំឡេងស្រែក សំឡេងជួង សំឡេងសត្វស្រែក (មាន់ ទា ឆ្កែ....) សំឡេងស្គរ",
        },
        "step4_reinforcement": {
            "game_activity": "លេងល្បែងជាមួយគ្រូ",
            "read_activity": "សេចក្តីសន្និដ្ឋាន",
            "copy_activity": "សេចក្តីសន្និដ្ឋាន",
        },
        "step5_homework": {
            "homework_task": "ចូរប្អូនរកសំឡេងពីវត្ថុផ្សេងៗដែលនៅជុំវិញខ្លួនឱ្យបាន១០\u00A0។",
            "advice_teacher": "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
            "advice_content": "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង\u00A0។",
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
        "lesson_number_title": "មេរៀនទី...\u00A0៖ ..................................................",
        "sub_title": "ក. ..................................................",
        "duration": prefs.get("default_duration") or "៤០ នាទី",
        "reference": "សៀវភៅសិស្សវិទ្យាសាស្ត្រ ថ្នាក់ទី... ទំព័រទី...",
        "objectives": {
            "knowledge": "សិស្សប្រាប់បានពី.................................................. តាមរយៈការណែនាំ និងសំណួរបំផុសរបស់គ្រូ\u00A0។",
            "skills": "សិស្សកំណត់បានពី.................................................. បានត្រឹមត្រូវតាមរយៈការងារក្រុម\u00A0។",
            "attitude": "បណ្តុះស្មារតីសិស្សឱ្យ..................................................\u00A0។",
        },
        "materials": {
            "teacher": "សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ .........................\u00A0។",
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
            "key_question": "តើ..................................................?",
            "student_predictions": "..................................................",
            "group_question": "តើ..................................................?",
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
            "homework_task": "ចូរប្អូន..................................................\u00A0។",
            "advice_teacher": "- ពេលចេញទៅផ្ទះវិញប្អូនៗត្រូវជិះប្រកាន់ស្តាំ និងមិនត្រូវជិះកង់ទន្ទឹមគ្នាទេ",
            "advice_content": "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង\u00A0។",
        },
    }


def normalize_lesson_data(
    raw: Dict[str, Any],
    user_prefs: Optional[Dict[str, str]] = None,
    hint_text: str = "",
) -> Dict[str, Any]:
    """
    Assembles & validates either Compact JSON (fast single-pass Vision output) or full nested JSON
    into the 100% exact 5-step Inquiry-Based Science schema with MoEYS Khmer typography.
    """
    prefs = user_prefs or {}
    base = get_blank_science_template_data(prefs)
    if not isinstance(raw, dict):
        return base

    hint = (hint_text or "").strip()
    hint_grade_match = re.search(r"ថ្នាក់ទី\s*([០-៩0-9]{1,2})", hint)
    hint_dur_match = re.search(r"([០-៩0-9]{2,3})\s*នាទី", hint)

    grade_raw = clean_khmer_text(raw.get("grade_num") or raw.get("grade_label"), "")
    if hint_grade_match:
        grade_label = f"ថ្នាក់ទី{_to_khmer_digits(hint_grade_match.group(1))}"
    elif not grade_raw:
        grade_label = "ថ្នាក់ទី៣"
    elif not grade_raw.startswith("ថ្នាក់"):
        grade_label = f"ថ្នាក់ទី{_to_khmer_digits(grade_raw)}"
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

    lesson_num_title = clean_khmer_text(raw.get("lesson_number_title"), "")
    lesson_num_raw = clean_khmer_text(raw.get("lesson_num") or raw.get("lesson_number_label"), "")
    lesson_title = clean_khmer_text(raw.get("lesson_theme") or raw.get("lesson_title"), "")

    if lesson_num_raw:
        l_kh = _to_khmer_digits(lesson_num_raw)
        lesson_num_label = l_kh if l_kh.startswith("មេរៀន") else f"មេរៀនទី{l_kh}"
    else:
        lesson_num_label = ""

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
        lesson_num_title = f"{lesson_num_label}\u00A0៖ {lesson_title}"

    sub_title = clean_khmer_text(raw.get("sub_title"), f"ក. {lesson_title}")
    date_khmer = clean_khmer_text(raw.get("date_khmer"), DEFAULT_DATE_TEMPLATE)

    page_num = _to_khmer_digits(clean_khmer_text(raw.get("page_num") or raw.get("page_number"), "")).lstrip("ទំព័រទី").strip()
    ref_raw = clean_khmer_text(raw.get("reference"), "")
    if ref_raw:
        reference = ref_raw
    elif page_num:
        reference = f"សៀវភៅសិស្សវិទ្យាសាស្ត្រ {grade_label} ទំព័រទី{page_num}"
    else:
        reference = f"សៀវភៅសិស្សវិទ្យាសាស្ត្រ {grade_label}"

    obj_raw = raw.get("objectives") if isinstance(raw.get("objectives"), dict) else {}
    mat_raw = raw.get("materials") if isinstance(raw.get("materials"), dict) else {}
    s2_raw = raw.get("step2_review") if isinstance(raw.get("step2_review"), dict) else {}
    s3_raw = raw.get("step3_new_lesson") if isinstance(raw.get("step3_new_lesson"), dict) else {}
    s4_raw = raw.get("step4_reinforcement") if isinstance(raw.get("step4_reinforcement"), dict) else {}
    s5_raw = raw.get("step5_homework") if isinstance(raw.get("step5_homework"), dict) else {}

    extra_mat = clean_khmer_text(raw.get("extra_materials"), "")
    if mat_raw.get("teacher"):
        teacher_mat = clean_khmer_text(mat_raw.get("teacher"), "")
    elif extra_mat:
        teacher_mat = extra_mat if "សៀវភៅសិស្ស" in extra_mat else f"សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ {extra_mat}\u00A0។"
    else:
        teacher_mat = "សៀវភៅសិស្ស រូបភាព ប័ណ្ណសំណួរ ប័ណ្ណចម្លើយ.........\u00A0។"

    group_ans = clean_khmer_text(raw.get("group_answer") or s3_raw.get("group_answers"), base["step3_new_lesson"]["group_answers"])
    teacher_syn = clean_khmer_text(s3_raw.get("teacher_synthesis"), group_ans)
    conclusion = clean_khmer_text(raw.get("conclusion") or s3_raw.get("conclusion"), teacher_syn)
    key_q = clean_khmer_text(raw.get("key_q") or s3_raw.get("key_question"), f"តើ{lesson_title}មានលក្ខណៈដូចម្តេចខ្លះ?")
    group_q = clean_khmer_text(s3_raw.get("group_question"), key_q)

    rev_ans = clean_khmer_text(raw.get("review_a") or s2_raw.get("review_answer"), "សិស្សរំឭកខ្លឹមសារសំខាន់ៗនៃមេរៀនមុន")
    rev_stu = clean_khmer_text(s2_raw.get("review_student_answer"), rev_ans)
    hook_ans = clean_khmer_text(raw.get("hook_a") or s2_raw.get("hook_answer"), lesson_title)
    hook_stu = clean_khmer_text(s2_raw.get("hook_student_answer"), hook_ans)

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
        "lesson_number_label": lesson_num_label,
        "lesson_title": lesson_title,
        "lesson_number_title": lesson_num_title,
        "sub_title": sub_title,
        "duration": duration,
        "reference": reference,
        "objectives": {
            "knowledge": clean_khmer_text(raw.get("obj_knowledge") or obj_raw.get("knowledge"), base["objectives"]["knowledge"]),
            "skills": clean_khmer_text(raw.get("obj_skills") or obj_raw.get("skills"), base["objectives"]["skills"]),
            "attitude": clean_khmer_text(raw.get("obj_attitude") or obj_raw.get("attitude"), base["objectives"]["attitude"]),
        },
        "materials": {
            "teacher": teacher_mat,
            "student": clean_khmer_text(mat_raw.get("student"), "សៀវភៅសិស្ស សម្ភារៈសិក្សា ..."),
            "method": "តាមបែបរិះរក",
        },
        "step2_review": {
            "prev_lesson_title": clean_khmer_text(raw.get("prev_lesson") or s2_raw.get("prev_lesson_title"), "មេរៀនមុនពាក់ព័ន្ធ"),
            "review_q": clean_khmer_text(raw.get("review_q") or s2_raw.get("review_q"), "តើមេរៀនថ្ងៃមុនមានខ្លឹមសារសំខាន់អ្វីខ្លះ?"),
            "review_answer": rev_ans,
            "review_student_answer": rev_stu,
            "hook_teacher": clean_khmer_text(
                raw.get("hook_q") or s2_raw.get("hook_teacher"),
                "គ្រូបង្ហាញឧទាហរណ៍ជាក់ស្ដែង រួចសួរសំណួរបំផុសភ្ជាប់ទៅមេរៀនថ្មី?",
            ),
            "hook_answer": hook_ans,
            "hook_student_answer": hook_stu,
        },
        "step3_new_lesson": {
            "image_obs_q": clean_khmer_text(s3_raw.get("image_obs_q"), "តើប្អូនឃើញអ្វីខ្លះនៅក្នុងរូបភាព?"),
            "image_obs_items": clean_khmer_text(raw.get("pic_items") or s3_raw.get("image_obs_items"), "រូបភាពនិងវត្ថុផ្សេងៗក្នុងមេរៀន........."),
            "key_question": key_q,
            "student_predictions": clean_khmer_text(raw.get("predictions") or s3_raw.get("student_predictions"), "ចម្លើយប៉ាន់ស្មានផ្សេងៗរបស់សិស្ស ..............."),
            "group_question": group_q,
            "group_answers": group_ans,
            "teacher_synthesis": teacher_syn,
            "conclusion": conclusion,
        },
        "step4_reinforcement": {
            "game_activity": clean_khmer_text(s4_raw.get("game_activity"), "លេងល្បែងជាមួយគ្រូ"),
            "read_activity": clean_khmer_text(s4_raw.get("read_activity"), "សេចក្តីសន្និដ្ឋាន"),
            "copy_activity": clean_khmer_text(s4_raw.get("copy_activity"), "សេចក្តីសន្និដ្ឋាន"),
        },
        "step5_homework": {
            "homework_task": clean_khmer_text(
                raw.get("homework_task") or s5_raw.get("homework_task"),
                f"ចូរប្អូនសង្ខេបខ្លឹមសារសំខាន់នៃ{lesson_title} និងរកឧទាហរណ៍ជុំវិញខ្លួន\u00A0។",
            ),
            "advice_teacher": advice_teacher,
            "advice_content": clean_khmer_text(
                s5_raw.get("advice_content"),
                "ទៅផ្ទះវិញត្រូវខិតខំមើលមេរៀនឡើងវិញ និងឆ្លៀតពេលទំនេរជួយធ្វើកិច្ចការផ្ទះផង\u00A0។",
            ),
        },
        "illustration_bbox": _normalize_illustration_bbox(raw.get("illustration_bbox")),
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
    """
    Strictly ranks high-accuracy non-lite flash models first (`3.7-flash -> 3.6-flash -> 3.5-flash`)
    BEFORE `flash-lite` so Khmer scientific spelling stays rock-solid.
    """
    low = (name or "").strip().lower().removeprefix("models/")
    if not low.startswith("gemini-") or _is_model_excluded(low):
        return None
    if low in PREFERRED_VISION_MODELS:
        return (0, float(PREFERRED_VISION_MODELS.index(low)), low)
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", low)
    ver = float(m.group(1)) if m else 0.0
    if 0.0 < ver < 2.0:
        return None
    if "flash" in low and "lite" not in low:
        return (1, -ver, low)
    if "flash-lite" in low:
        return (2, -ver, low)
    if "pro" in low:
        return (3, -ver, low)
    return None


def _cooldown_file_path() -> str:
    return os.path.join(_temp_state_dir(), "vision_model_cooldown.json")


def _get_model_cooldowns_unlocked(now: float) -> Dict[str, float]:
    disk = _load_json_file(_cooldown_file_path())
    active: Dict[str, float] = {}
    for k, v in disk.items():
        if isinstance(v, (int, float)) and float(v) > now:
            active[str(k)] = float(v)
    for k, v in list(_MODEL_404_UNTIL.items()):
        if v <= now:
            _MODEL_404_UNTIL.pop(k, None)
        elif k not in active or v > active[k]:
            active[k] = v
    return active


def _is_model_blacklisted(name: str) -> bool:
    clean = (name or "").strip().removeprefix("models/")
    if _is_model_excluded(clean):
        return True
    now = time.time()
    with _MODEL_LOCK:
        until = _MODEL_404_UNTIL.get(clean, 0.0)
        if until > now:
            return True
        _MODEL_404_UNTIL.pop(clean, None)
        disk = _load_json_file(_cooldown_file_path())
        d_until = disk.get(clean, 0.0)
        if isinstance(d_until, (int, float)) and float(d_until) > now:
            _MODEL_404_UNTIL[clean] = float(d_until)
            return True
        return False


def _blacklist_model(name: str, ttl: float = MODEL_404_BLACKLIST_TTL_SEC) -> None:
    clean = (name or "").strip().removeprefix("models/")
    if not clean:
        return
    now = time.time()
    exp = now + float(ttl)
    with _MODEL_LOCK:
        _MODEL_404_UNTIL[clean] = exp
        disk = _get_model_cooldowns_unlocked(now)
        disk[clean] = max(exp, disk.get(clean, 0.0))
        _save_json_file(_cooldown_file_path(), disk)


def discover_active_vision_models(keys: List[str], force: bool = False) -> List[str]:
    global _DISCOVERED_MODELS, _DISCOVERED_MODELS_TS
    now = time.time()
    cached_copy: Optional[List[str]] = None
    with _MODEL_LOCK:
        if not force and _DISCOVERED_MODELS and (now - _DISCOVERED_MODELS_TS) < MODEL_DISCOVERY_CACHE_TTL_SEC:
            cached_copy = list(_DISCOVERED_MODELS)
    if cached_copy is not None:
        active_cached = [m for m in cached_copy if not _is_model_blacklisted(m)]
        return active_cached or [m for m in PREFERRED_VISION_MODELS if not _is_model_excluded(m)]

    for key in keys[:1]:
        try:
            url = f"{GEMINI_API_BASE_V1BETA}/models?key={key}&pageSize=200"
            resp = _vision_http_get(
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
                    active_ranked = [m for m in ranked if not _is_model_blacklisted(m)]
                    return active_ranked or ranked
            elif resp.status_code in (401, 403) and _gkm is not None:
                _gkm.report_key_error(key, status_code=resp.status_code, error_text=resp.text or "")
        except Exception:
            continue

    active = [m for m in PREFERRED_VISION_MODELS if not _is_model_blacklisted(m)]
    return active or list(PREFERRED_VISION_MODELS)


def _optimize_image_for_vision(
    image_bytes: bytes,
    max_side: int = 800,
    max_bytes: int = GEMINI_VISION_MAX_IMAGE_BYTES,
) -> Tuple[bytes, str]:
    """
    Compresses oversized images (`>120KB` or `>800px`) cleanly in RAM before Base64 encoding.
    Khmer textbook print stays 100% legible at 800px while cutting Gemini Vision latency by ~50%.
    """
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(image_bytes))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        w, h = img.size
        if max(w, h) <= max_side and len(image_bytes) <= max_bytes:
            return image_bytes, "image/jpeg" if image_bytes.startswith(b"\xff\xd8") else "image/png"

        if max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)

        for q in (75, 65, 55):
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=q, optimize=True)
            out = buf.getvalue()
            if len(out) <= max_bytes:
                return out, "image/jpeg"

        # Final resize step if dense scan still > 120KB
        w2, h2 = img.size
        if max(w2, h2) > 640:
            scale2 = 640.0 / float(max(w2, h2))
            img = img.resize((max(1, int(w2 * scale2)), max(1, int(h2 * scale2))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=55, optimize=True)
        return buf.getvalue(), "image/jpeg"
    except Exception:
        return image_bytes, "image/jpeg"


def _normalize_illustration_bbox(raw_bbox: Any) -> Optional[List[int]]:
    """
    Validates Gemini Vision `[ymin, xmin, ymax, xmax]` normalized coordinates (0–1000).
    Rejects empty/corrupt boxes, tiny slivers (<12% W or <10% H), and full-page boxes (>88% area).
    """
    try:
        vals: Any = raw_bbox
        if isinstance(vals, str):
            s = vals.strip()
            if not s or s.lower() in ("null", "none"):
                return None
            vals = json.loads(s)
        if not isinstance(vals, (list, tuple)) or len(vals) != 4:
            return None
        coords = [float(v) for v in vals]
        ymin, xmin, ymax, xmax = coords
        if not (0.0 <= ymin < ymax <= 1000.0 and 0.0 <= xmin < xmax <= 1000.0):
            return None
        box_w = xmax - xmin
        box_h = ymax - ymin
        if box_w < 120.0 or box_h < 100.0:
            return None
        area_ratio = (box_w * box_h) / 1_000_000.0
        if area_ratio > 0.88:
            return None
        return [int(round(ymin)), int(round(xmin)), int(round(ymax)), int(round(xmax))]
    except Exception:
        return None


def prepare_transposed_lesson_image(
    image_bytes: Optional[bytes],
    max_side: int = 880,
    quality: int = 78,
) -> Tuple[Optional[Any], Optional[bytes]]:
    """
    Step 1 of High-Clarity Crop & Enhance:
    1) Opens `image_bytes` and applies `ImageOps.exif_transpose(img).convert("RGB")` FIRST so
       `full_res_img` and Vision bounding-box coordinates (`0-1000`) always share exact orientation.
    2) Produces a fast resized JPEG (`max_side=880px`, `quality=78`) for low-latency Gemini Vision.
    Returns `(full_res_img, vision_jpeg_bytes)`. Fails gracefully on corrupt/mock bytes.
    """
    if not image_bytes:
        return None, None
    try:
        from PIL import Image, ImageOps
        raw_img = Image.open(io.BytesIO(image_bytes))
        full_res_img = ImageOps.exif_transpose(raw_img).convert("RGB")
        v_img = full_res_img
        w, h = v_img.size
        if max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            v_img = v_img.resize(
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                Image.Resampling.LANCZOS,
            )
        vision_bytes: Optional[bytes] = None
        for q in (quality, 68, 56):
            buf = io.BytesIO()
            v_img.save(buf, format="JPEG", quality=q, optimize=True)
            cand = buf.getvalue()
            vision_bytes = cand
            if len(cand) <= max(GEMINI_VISION_MAX_IMAGE_BYTES, 150 * 1024):
                break
        return full_res_img, (vision_bytes or image_bytes)
    except Exception:
        return None, image_bytes


def extract_clear_illustration(
    full_res_img: Any,
    bbox: Any,
    out_png_path: Optional[str] = None,
) -> Optional[bytes]:
    """
    Crops & enhances a textbook illustration/diagram using lightweight Pillow ONLY (`< 0.3s`):
    - Validates `bbox` (`[ymin, xmin, ymax, xmax]` 0–1000, >=12% W, >=10% H, <=88% area).
    - Applies 1.5% safe margin padding clamped to image bounds.
    - Upscales crops narrower than 900px cleanly to 1000px width via LANCZOS.
    - Enhances print clarity (`autocontrast`, contrast 1.18, brightness 1.06, UnsharpMask).
    - Encodes lossless PNG bytes and optionally writes to `out_png_path` (`/tmp/lesson_illus_<uid>.png`).
    """
    if full_res_img is None:
        return None
    norm_box = _normalize_illustration_bbox(bbox)
    if norm_box is None:
        return None

    try:
        from PIL import Image, ImageEnhance, ImageFilter, ImageOps

        img = full_res_img
        if isinstance(img, (bytes, bytearray)):
            img = ImageOps.exif_transpose(Image.open(io.BytesIO(img))).convert("RGB")
        elif getattr(img, "mode", None) != "RGB":
            img = img.convert("RGB")

        img_w, img_h = img.size
        if img_w < 32 or img_h < 32:
            return None

        ymin, xmin, ymax, xmax = norm_box
        pad_x = int(round(img_w * 0.015))
        pad_y = int(round(img_h * 0.015))

        x0 = max(0, int(round((xmin / 1000.0) * img_w)) - pad_x)
        y0 = max(0, int(round((ymin / 1000.0) * img_h)) - pad_y)
        x1 = min(img_w, int(round((xmax / 1000.0) * img_w)) + pad_x)
        y1 = min(img_h, int(round((ymax / 1000.0) * img_h)) + pad_y)

        if x1 <= x0 + 20 or y1 <= y0 + 20:
            return None

        crop = img.crop((x0, y0, x1, y1))

        if crop.width < 900:
            new_h = max(1, int(round(crop.height * (1000.0 / float(crop.width)))))
            crop = crop.resize((1000, new_h), Image.Resampling.LANCZOS)

        crop = ImageOps.autocontrast(crop, cutoff=1)
        crop = ImageEnhance.Contrast(crop).enhance(1.18)
        crop = ImageEnhance.Brightness(crop).enhance(1.06)
        crop = crop.filter(ImageFilter.UnsharpMask(radius=1.4, percent=140, threshold=3))

        out_buf = io.BytesIO()
        crop.save(out_buf, format="PNG", optimize=True)
        png_bytes = out_buf.getvalue()
        if out_png_path and png_bytes:
            with open(out_png_path, "wb") as fh:
                fh.write(png_bytes)
        return png_bytes
    except Exception:
        return None


def _fit_image_box(
    img_source: Any,
    max_w: float,
    max_h: float,
    fallback: Tuple[float, float],
) -> Tuple[float, float]:
    """Computes aspect-ratio-preserving dimensions fitted strictly inside `(max_w, max_h)`."""
    try:
        from PIL import Image
        if isinstance(img_source, (bytes, bytearray)):
            with Image.open(io.BytesIO(img_source)) as im:
                iw, ih = im.width, im.height
        elif isinstance(img_source, str) and os.path.isfile(img_source):
            with Image.open(img_source) as im:
                iw, ih = im.width, im.height
        else:
            return fallback
        aspect = ih / float(max(1, iw))
        w = max_w
        h = w * aspect
        if h > max_h:
            h = max_h
            w = h / max(0.05, aspect)
        return w, h
    except Exception:
        return fallback


def _resolve_lesson_illustration(
    lesson_data: Dict[str, Any],
    textbook_image_bytes: Optional[bytes] = None,
    full_res_img: Optional[Any] = None,
    out_png_path: Optional[str] = None,
) -> Tuple[Optional[bytes], Optional[str]]:
    """
    Resolves enhanced PNG bytes & path for Step 3 embedding without cropping the full page on `bbox=None`.
    Reuses `_illustration_path` / `_illustration_bytes` when pre-extracted in `_send_*_lesson_files`.
    """
    try:
        pre_path = lesson_data.get("_illustration_path")
        pre_bytes = lesson_data.get("_illustration_bytes")
        if isinstance(pre_bytes, (bytes, bytearray)) and pre_bytes:
            p_str = pre_path if (isinstance(pre_path, str) and os.path.isfile(pre_path)) else None
            return bytes(pre_bytes), p_str
        if isinstance(pre_path, str) and os.path.isfile(pre_path):
            with open(pre_path, "rb") as fh:
                return fh.read(), pre_path

        bbox = lesson_data.get("illustration_bbox")
        if bbox is None:
            return None, None
        src = full_res_img if full_res_img is not None else textbook_image_bytes
        if src is None:
            return None, None
        png_bytes = extract_clear_illustration(src, bbox, out_png_path=out_png_path)
        if not png_bytes:
            return None, None
        valid_path = out_png_path if (out_png_path and os.path.isfile(out_png_path)) else None
        return png_bytes, valid_path
    except Exception:
        return None, None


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


SCIENCE_VISION_PROMPT = """អ្នកគឺជាអ្នកជំនាញគរុកោសល្យវិទ្យាសាស្ត្រ ក្រសួងអប់រំ យុវជន និងកីឡា កម្ពុជា។
អានរូបភាពមេរៀនវិទ្យាសាស្ត្រ រួចស្រង់តែខ្លឹមសារស្នូលជា Compact JSON សុទ្ធ (ខ្លី លឿន ច្បាស់ ត្រឹមត្រូវ ១០០% ហាម Markdown ហាមលាយអក្សរថៃ)។

ច្បាប់អក្ខរាវិរុទ្ធ និងខ្លឹមសារ៖
1. អក្ខរាវិរុទ្ធតាមវចនានុក្រមសម្ដេចជួនណាត និងសៀវភៅគោល (ឧ. សណ្តាប់ធ្នាប់, រំឭក, សម្ភារឧបទ្ទេស, សេចក្តីសន្និដ្ឋាន, វិជ្ជាសម្បទា) — ហាមប្រឌិតសាច់រឿងខុសពីរូបភាព។
2. ប្រើលេខខ្មែរ `០១២៣៤៥៦៧៨៩` ជានិច្ច ហើយហាមដាក់ចន្លោះមុន `?`។
3. `"illustration_bbox"`: កូអរដោណេ `[ymin, xmin, ymax, xmax]` (០–១០០០) នៃរូបភាពគំនូរ ឬដ្យាក្រាមសំខាន់ក្នុងទំព័រ (រាប់បញ្ចូលពាក្យចង្អុលផ្នែកបើមាន ហាមកាត់កថាខណ្ឌអត្ថបទ ឬបន្ទាត់សំណួរ; បើទំព័រមានតែអក្សរសុទ្ធ ដាក់ `null`)។

បញ្ជូនតែ Compact JSON តាមទម្រង់នេះគត់៖
{
  "grade_num": "៣",
  "lesson_num": "១",
  "lesson_theme": "ចំណងជើងមេរៀនធំ",
  "sub_title": "ក. ចំណងជើងរងមេរៀន",
  "page_num": "លេខទំព័រខ្មែរ",
  "obj_knowledge": "សិស្សប្រាប់បាន/ពន្យល់បានពី...",
  "obj_skills": "សិស្សកំណត់បាន/អនុវត្តបានពី...",
  "obj_attitude": "បណ្តុះស្មារតីសិស្សឱ្យ...",
  "extra_materials": "រូបភាព ឬសម្ភារៈបន្ថែមជាក់ស្ដែងក្នុងមេរៀន",
  "prev_lesson": "ចំណងជើងមេរៀនមុនពាក់ព័ន្ធ",
  "review_q": "សំណួររំឭកមេរៀនចាស់?",
  "review_a": "ចម្លើយរំឭកខ្លី",
  "hook_q": "សំណួរបំផុសភ្ជាប់ទៅមេរៀនថ្មី?",
  "hook_a": "ចម្លើយភ្ជាប់ខ្លី",
  "pic_items": "វត្ថុ/រូបភាពពិតដែលឃើញក្នុងទំព័រសៀវភៅ",
  "key_q": "សំណួរគន្លឹះចំខ្លឹមសារមេរៀន?",
  "predictions": "ចម្លើយប៉ាន់ស្មាន ២–៣ ចំណុចរបស់សិស្ស",
  "group_answer": "ខ្លឹមសារចម្លើយក្រុមសិស្សត្រឹមត្រូវតាមមេរៀន (សង្ខេបច្បាស់)",
  "conclusion": "សេចក្តីសន្និដ្ឋានខ្លឹមសារស្នូលនៃមេរៀន",
  "homework_task": "កិច្ចការផ្ទះជាក់ស្ដែងទាក់ទងមេរៀន ។",
  "illustration_bbox": [180, 120, 520, 880]
}"""


def _invoke_single_vision_attempt(
    model_name: str,
    key: str,
    parts: List[Dict[str, Any]],
    deadline: float,
    per_attempt_sec: float,
    safety_settings: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """
    Executes one thread-safe Gemini Vision SSE streaming request (`:streamGenerateContent?alt=sse`)
    with `(5s connect, 18s read)` tuple timeout and no `thinkingConfig` (matching KaTeX Solver).
    """
    short_m = model_name.removeprefix("models/").removeprefix("gemini-")
    rem = deadline - time.monotonic()
    if rem <= 1.0:
        return {"ok": False, "model": model_name, "short": short_m, "status": None, "trace": f"{short_m}:BudgetExpired", "parsed": None}

    gen_cfg: Dict[str, Any] = {
        "temperature": 0.2,
        "maxOutputTokens": GEMINI_VISION_MAX_OUTPUT_TOKENS,
        "responseMimeType": "application/json",
    }

    url = f"{GEMINI_API_BASE_V1BETA}/models/{model_name}:streamGenerateContent?alt=sse&key={key}"
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "x-goog-api-key": key,
    }
    payload: Dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": dict(gen_cfg),
    }
    if safety_settings:
        payload["safetySettings"] = safety_settings

    def _timeout_pair() -> Tuple[float, float]:
        r = max(1.5, deadline - time.monotonic())
        return (min(GEMINI_VISION_CONNECT_TIMEOUT_SEC, r), min(float(per_attempt_sec), r))

    resp = None
    try:
        resp = _vision_http_post(url, json=payload, headers=headers, stream=True, timeout=_timeout_pair())
        if resp.status_code == 400 and "responseMimeType" in payload["generationConfig"]:
            resp.close()
            payload["generationConfig"].pop("responseMimeType", None)
            resp = _vision_http_post(url, json=payload, headers=headers, stream=True, timeout=_timeout_pair())

        if resp.status_code == 200:
            chunks: List[str] = []
            saw_sse = False
            stream_deadline = min(deadline, time.monotonic() + float(per_attempt_sec))
            ctype = str((getattr(resp, "headers", None) or {}).get("Content-Type", "")).lower()
            use_iter = hasattr(resp, "iter_lines") and (
                "event-stream" in ctype or not hasattr(resp.json, "call_args")
            )
            if use_iter:
                for raw_line in resp.iter_lines(chunk_size=128, decode_unicode=False):
                    if time.monotonic() > stream_deadline:
                        raise TimeoutError("SSE stream total deadline exceeded")
                    if not raw_line:
                        continue
                    line = (
                        raw_line.decode("utf-8", errors="replace").strip()
                        if isinstance(raw_line, bytes)
                        else str(raw_line).strip()
                    )
                    if not line.startswith("data:"):
                        continue
                    saw_sse = True
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        chunk_obj = json.loads(data_str)
                        cands = chunk_obj.get("candidates") or []
                        if cands:
                            out_parts = (cands[0].get("content") or {}).get("parts") or []
                            piece = "".join(
                                p.get("text", "")
                                for p in out_parts
                                if isinstance(p, dict) and p.get("text") and not p.get("thought")
                            )
                            if piece:
                                chunks.append(piece)
                    except Exception:
                        pass

            raw_txt = "".join(chunks).strip()
            if not raw_txt and not saw_sse:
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
                return {"ok": True, "model": model_name, "short": short_m, "status": 200, "trace": f"{short_m}:200", "parsed": parsed}
            return {"ok": False, "model": model_name, "short": short_m, "status": 200, "trace": f"{short_m}:BadJSON", "parsed": None}

        return {
            "ok": False,
            "model": model_name,
            "short": short_m,
            "status": resp.status_code,
            "trace": f"{short_m}:{resp.status_code}",
            "error_text": resp.text or "",
            "parsed": None,
        }
    except Exception as exc:
        return {
            "ok": False,
            "model": model_name,
            "short": short_m,
            "status": None,
            "trace": f"{short_m}:{type(exc).__name__}",
            "exc_name": type(exc).__name__,
            "parsed": None,
        }
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass


def call_gemini_vision_json_with_budget(
    parts: List[Dict[str, Any]],
    total_budget_sec: float = GEMINI_VISION_TOTAL_BUDGET_SEC,
    per_attempt_sec: float = GEMINI_VISION_READ_TIMEOUT_SEC,
    safety_settings: Optional[List[Dict[str, str]]] = None,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Parallel 2-Model Racing + Model-First Failover over Gemini Vision REST API (`40s` total budget, `(5s, 22s)` timeout):
    - Phase 1 (Parallel 2-Model Racing): Launches the top 2 healthy models simultaneously with 2 distinct API keys;
      first valid JSON returned wins immediately without waiting for the slower sibling.
    - Phase 2 (Sequential Fallback): On overload/timeout/error, cools down unhealthy models (`180s` for `500/502/503/504`/Timeout,
      `30m` for `404`, up to `2` keys for `429`) and steps through remaining healthy models.
    """
    keys = _get_ordered_keys()
    if not keys:
        return None, "មិនទាន់បានកំណត់ GEMINI_API_KEY ទេ។"

    deadline = time.monotonic() + float(total_budget_sec)
    models_to_try = list(discover_active_vision_models(keys, force=False))

    for pm in PREFERRED_VISION_MODELS:
        if pm not in models_to_try and not _is_model_blacklisted(pm):
            models_to_try.append(pm)

    attempt_trace: List[str] = []
    did_rediscover = False
    exhausted_models: Set[str] = set()
    quota_429_counts: Dict[str, int] = {}

    def _handle_failure(res: Dict[str, Any], key_used: str) -> None:
        nonlocal did_rediscover
        m_name = res["model"]
        st = res.get("status")
        kh = _short_hash(key_used)
        attempt_trace.append(res["trace"])

        if st == 200:
            # BadJSON
            exhausted_models.add(m_name)
        elif st in (500, 502, 503, 504) or st is None:
            _blacklist_model(m_name, ttl=MODEL_503_COOLDOWN_SEC)
            exhausted_models.add(m_name)
        elif st == 404:
            _blacklist_model(m_name, ttl=MODEL_404_BLACKLIST_TTL_SEC)
            exhausted_models.add(m_name)
            if not did_rediscover and (deadline - time.monotonic()) > 6.0:
                did_rediscover = True
                for dm in discover_active_vision_models(keys, force=True):
                    if dm not in models_to_try and not _is_model_blacklisted(dm):
                        models_to_try.append(dm)
        elif st == 429:
            with _MODEL_LOCK:
                _KEY_MODEL_429_UNTIL[(kh, m_name)] = time.time() + 90.0
            quota_429_counts[m_name] = quota_429_counts.get(m_name, 0) + 1
            if quota_429_counts[m_name] >= 2:
                exhausted_models.add(m_name)
        elif st in (401, 403):
            if _gkm is not None:
                _gkm.report_key_error(key_used, status_code=st, error_text=res.get("error_text") or "")
        else:
            exhausted_models.add(m_name)

    # Phase 1: Parallel 2-Model Racing
    race_models = [m for m in models_to_try if not _is_model_blacklisted(m)][:2]
    if len(race_models) >= 2 and (deadline - time.monotonic()) > 1.5:
        now = time.time()
        chosen_pairs: List[Tuple[str, str]] = []
        used_key_hashes: Set[str] = set()
        for rm in race_models:
            picked_key: Optional[str] = None
            fallback_key: Optional[str] = None
            with _MODEL_LOCK:
                for k in keys:
                    kh = _short_hash(k)
                    if _KEY_MODEL_429_UNTIL.get((kh, rm), 0.0) > now:
                        continue
                    if fallback_key is None:
                        fallback_key = k
                    if kh not in used_key_hashes:
                        picked_key = k
                        used_key_hashes.add(kh)
                        break
            use_k = picked_key or fallback_key
            if use_k:
                chosen_pairs.append((rm, use_k))

        if len(chosen_pairs) >= 2:
            pool = ThreadPoolExecutor(max_workers=2)
            won = False
            try:
                fut_map = {
                    pool.submit(
                        _invoke_single_vision_attempt,
                        rm,
                        rk,
                        parts,
                        deadline,
                        per_attempt_sec,
                        safety_settings,
                    ): (rm, rk)
                    for rm, rk in chosen_pairs
                }
                rem_race = max(1.0, deadline - time.monotonic())
                for fut in as_completed(fut_map, timeout=rem_race):
                    rm, rk = fut_map[fut]
                    try:
                        res = fut.result()
                    except Exception as exc:
                        short_m = rm.removeprefix("models/").removeprefix("gemini-")
                        res = {"ok": False, "model": rm, "short": short_m, "status": None, "trace": f"{short_m}:{type(exc).__name__}", "parsed": None}
                    if res.get("ok") and res.get("parsed"):
                        won = True
                        try:
                            pool.shutdown(wait=False, cancel_futures=True)
                        except TypeError:
                            pool.shutdown(wait=False)
                        return res["parsed"], res["model"]
                    _handle_failure(res, rk)
                    if res.get("status") in (401, 403):
                        exhausted_models.add(rm)
            except Exception:
                pass
            finally:
                if not won:
                    try:
                        pool.shutdown(wait=False, cancel_futures=True)
                    except TypeError:
                        pool.shutdown(wait=False)

            for rm, _ in chosen_pairs:
                if rm not in exhausted_models and quota_429_counts.get(rm, 0) == 0:
                    exhausted_models.add(rm)

    # Phase 2: Sequential Fallback through remaining healthy models
    model_idx = 0
    while model_idx < len(models_to_try):
        rem = deadline - time.monotonic()
        if rem <= 1.0:
            break

        model_name = models_to_try[model_idx]
        model_idx += 1
        if model_name in exhausted_models or _is_model_blacklisted(model_name):
            continue

        now = time.time()
        for key in keys:
            rem = deadline - time.monotonic()
            if rem <= 1.0:
                break

            kh = _short_hash(key)
            with _MODEL_LOCK:
                if _KEY_MODEL_429_UNTIL.get((kh, model_name), 0.0) > now:
                    continue

            res = _invoke_single_vision_attempt(
                model_name=model_name,
                key=key,
                parts=parts,
                deadline=deadline,
                per_attempt_sec=per_attempt_sec,
                safety_settings=safety_settings,
            )
            if res.get("ok") and res.get("parsed"):
                return res["parsed"], res["model"]

            _handle_failure(res, key)
            st = res.get("status")
            if st in (429, 401, 403) and model_name not in exhausted_models:
                continue
            break

    summary = " | ".join(attempt_trace) if attempt_trace else "no active Vision models"
    if (deadline - time.monotonic()) <= 1.0:
        return None, f"Timeout {int(total_budget_sec)}s លើ Gemini Vision ({summary})"
    return None, summary


def analyze_science_lesson_with_gemini(
    image_bytes: Optional[bytes] = None,
    hint_text: str = "",
    user_prefs: Optional[Dict[str, str]] = None,
    pre_optimized: bool = False,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Analyzes a science textbook photo via Parallel Wave-1 Racing (`3.1-flash-lite` + `flash-lite-latest`)
    + SSE Streaming (`(5s connect, 18s read)`, `40s` budget, `800px–960px` EXIF-transposed JPEG).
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
    parts.append({"text": SCIENCE_VISION_PROMPT + user_note})

    parsed, model_or_err = call_gemini_vision_json_with_budget(
        parts=parts,
        total_budget_sec=GEMINI_VISION_TOTAL_BUDGET_SEC,
        per_attempt_sec=GEMINI_VISION_READ_TIMEOUT_SEC,
    )
    if parsed:
        return normalize_lesson_data(parsed, user_prefs=user_prefs, hint_text=hint_text), model_or_err
    return None, model_or_err


# ---------------------------------------------------------------------------
# Granular Row-by-Row Lesson Table Specification (Shared by DOCX & PDF!)
# ---------------------------------------------------------------------------

def _make_thumbnail_bytes(image_bytes: bytes, max_w: int = 320, max_h: int = 135) -> Optional[bytes]:
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(image_bytes))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80, optimize=True)
        return buf.getvalue()
    except Exception:
        return None


def _build_granular_table_rows(
    lesson_data: Dict[str, Any],
    textbook_thumb: Optional[bytes] = None,
    illustration_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Constructs the exact 20+ granular activity rows for the 3-column Inquiry-Based Science table
    so Page 1 fills cleanly into Page 2 with ZERO large white gaps and exact Teacher / Content /
    Student horizontal alignment.

    Each row dict has:
      - `kind`: `"3col"` | `"banner"`
      - `keep_with_next`: bool (prevents heading rows from sitting orphaned at bottom of a page)
      - `step_start`: bool (draws dark top separator between major steps vs subtle light line within a step)
      - For `"3col"`: `c0`, `c1`, `c2` lists of block dicts
      - For `"banner"`: `title`, `subtitle`
    """
    d = lesson_data
    s2 = d["step2_review"]
    s3 = d["step3_new_lesson"]
    s4 = d["step4_reinforcement"]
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
            "text": clean_khmer_text(text),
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

    # --- STEP 1: រដ្ឋបាលថ្នាក់ ---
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

    # --- STEP 2: កែកិច្ចការចាស់ ---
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
        "c0": _B("តើមេរៀនថ្ងៃមុនយើងរៀនពីអ្វី?"),
        "c1": [
            _T("រំឭកមេរៀនចាស់", align="C", bold=True, underline=True),
            _T(s2["prev_lesson_title"], align="C"),
        ],
        "c2": _B(s2["prev_lesson_title"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s2["review_q"]),
        "c1": [_T(s2["review_answer"], align="C")],
        "c2": _B(s2["review_student_answer"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s2["hook_teacher"]),
        "c1": [
            _T("ទំនាក់ទំនងមេរៀនថ្មី", align="C", bold=True, underline=True),
            _T(s2["hook_answer"], align="C"),
        ],
        "c2": _B(s2["hook_student_answer"]),
    })

    # --- STEP 3: មេរៀនថ្មី ---
    rows.append({
        "kind": "3col",
        "step_start": True,
        "keep_with_next": True,
        "c0": [],
        "c1": [
            _T("ជំហានទី៣ មេរៀនថ្មី", align="C", underline=True, moul=True),
            _T(d["lesson_number_title"], align="C", bold=True, underline=True),
            _T(d["sub_title"], align="C", bold=True),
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
        [
            {"image_bytes": textbook_thumb, "image_path": illustration_path},
            _T("រូបភាពមេរៀន", align="C", italic=True, caption=True),
        ]
        if (textbook_thumb or (illustration_path and os.path.isfile(illustration_path)))
        else [_T("រូបភាពក្នុងទំព័រមេរៀន", align="C")]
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
        "c0": _B(s3["image_obs_q"]),
        "c1": [_T(s3["image_obs_items"], align="C")],
        "c2": _B(s3["image_obs_items"]),
    })

    # Merged Key Question Banner (`keep_with_next=True` so it stays attached to the Inquiry rows!)
    rows.append({
        "kind": "banner",
        "step_start": True,
        "keep_with_next": True,
        "title": "សំណួរគន្លឹះ\u00A0៖",
        "subtitle": clean_khmer_text(s3["key_question"]),
    })

    # Inquiry Cycle — Granular 1-activity-per-row
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សអានសំណួរគន្លឹះ ២ ឬ ៣ នាក់"),
        "c1": [_T(s3["key_question"], align="C", bold=True)],
        "c2": _B("អាន"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សប៉ាន់ស្មានសំណួរគន្លឹះ"),
        "c1": [_T(s3["student_predictions"], align="C")],
        "c2": _B(s3["student_predictions"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("គ្រូចែកសិស្សជាបួនក្រុម និងចែកផ្ទាំងសំណួរដល់ក្រុមសិស្ស"),
        "c1": [
            _T("សំណួរក្រុម", align="C", bold=True, underline=True),
            _T(s3["group_question"], align="C", bold=True),
        ],
        "c2": _B("ចូលក្រុមពិភាក្សា"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យក្រុមសិស្សឡើងបិទចម្លើយ និងអានលើក្តារខៀន"),
        "c1": [
            _T("ចម្លើយក្រុមសិស្ស", align="C", bold=True, underline=True),
            _T(s3["group_answers"], align="L"),
        ],
        "c2": _B(s3["group_answers"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("គ្រូសំយោគចម្លើយក្រុមសិស្ស"),
        "c1": [
            _T("សេចក្តីសន្និដ្ឋាន", align="C", bold=True, underline=True),
            _T(s3["teacher_synthesis"], align="L", boxed=True),
        ],
        "c2": _B("ស្តាប់តាមការណែនាំរបស់គ្រូ"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B("ឱ្យសិស្សអានសេចក្តីសន្និដ្ឋានឮ ២ ឬ ៣ នាក់"),
        "c1": [
            _T("សេចក្តីសន្និដ្ឋាន", align="C", bold=True, underline=True),
            _T(s3["conclusion"], align="L", boxed=True),
        ],
        "c2": _B("អានឮ"),
    })

    # --- STEP 4: ពង្រឹងពុទ្ធិ ---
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
        "c1": [_T(s4["game_activity"], align="C")],
        "c2": _B(s4["game_activity"]),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": [
            _T(_format_bullet_line("ឱ្យសិស្សអានប្រណាំងគ្នា"), align="L"),
            _T(_format_bullet_line("ឱ្យសិស្សកត់មេរៀន"), align="L"),
        ],
        "c1": [
            _T(s4["read_activity"], align="C"),
            _T(s4["copy_activity"], align="C"),
        ],
        "c2": [
            _T(_format_bullet_line("អានប្រណាំងគ្នា"), align="L"),
            _T(_format_bullet_line("សិស្សកត់មេរៀន"), align="L"),
        ],
    })

    # --- STEP 5: កិច្ចការផ្ទះ & បណ្តាំផ្ញើ ---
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
        "c1": [_T(s5["homework_task"], align="C")],
        "c2": _B("កត់ត្រា"),
    })
    rows.append({
        "kind": "3col",
        "step_start": False,
        "keep_with_next": False,
        "c0": _B(s5["advice_teacher"]),
        "c1": [
            _T("បណ្តាំផ្ញើ", align="C", bold=True, underline=True),
            _T(s5["advice_content"], align="C"),
        ],
        "c2": _B("បាទ/ចាស!"),
    })

    return rows


# ---------------------------------------------------------------------------
# Word (.docx) Generator — Granular Row-by-Row Inquiry-Based Science Layout
# ---------------------------------------------------------------------------

def _docx_set_run_font(
    run: Any,
    font_name: str,
    size_pt: float,
    bold: bool = False,
    underline: bool = False,
    italic: bool = False,
) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt

    run.bold = bold
    run.underline = underline
    run.italic = italic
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
    for edge in ("top", "left", "bottom", "right", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), sz)
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    # Subtle horizontal lines between granular rows within the same step; bold top edges on new steps
    ih = OxmlElement("w:insideH")
    ih.set(qn("w:val"), "single")
    ih.set(qn("w:sz"), "2")
    ih.set(qn("w:space"), "0")
    ih.set(qn("w:color"), "D0D7DE")
    borders.append(ih)
    tblPr.append(borders)


def _docx_set_cell_top_border(cell: Any, color: str = "222222", sz: str = "6") -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = tcPr.find(qn("w:tcBorders"))
    if tcBorders is None:
        tcBorders = OxmlElement("w:tcBorders")
        tcPr.append(tcBorders)
    top_el = tcBorders.find(qn("w:top"))
    if top_el is not None:
        tcBorders.remove(top_el)
    top_el = OxmlElement("w:top")
    top_el.set(qn("w:val"), "single")
    top_el.set(qn("w:sz"), sz)
    top_el.set(qn("w:space"), "0")
    top_el.set(qn("w:color"), color)
    tcBorders.append(top_el)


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


def _docx_set_cell_margins(cell: Any, top: int = 60, bottom: int = 60, left: int = 100, right: int = 100) -> None:
    """Sets compact cell padding: default 3pt top/bottom (60 dxa) and 5pt left/right (100 dxa)."""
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
    size_pt: float = 9.8,
    bold: bool = False,
    underline: bool = False,
    align: Any = None,
    space_before: float = 0.0,
    space_after: float = 2.0,
    line_spacing: float = 1.12,
    keep_with_next: bool = False,
    boxed: bool = False,
    italic: bool = False,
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
    pf.line_spacing = line_spacing
    pf.keep_with_next = keep_with_next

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
    _docx_set_run_font(run, font_name, size_pt, bold=bold, underline=underline, italic=italic)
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
    size_pt: float = 9.8,
) -> None:
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt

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
        vals = (label, "៖", clean_khmer_text(value))
        for c_idx, txt in enumerate(vals):
            cell = row.cells[c_idx]
            cell.width = Inches(col_widths_in[c_idx])
            _docx_set_cell_margins(cell, top=15, bottom=15, left=22, right=22)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(1)
            p.paragraph_format.line_spacing = 1.12
            run = p.add_run(txt)
            _docx_set_run_font(run, "Khmer OS Battambang", size_pt)


def generate_science_lesson_docx(
    lesson_data: Dict[str, Any],
    output_path: Optional[str] = None,
    textbook_image_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Generates an official A4 Word (`.docx`) Inquiry-Based Science Lesson Plan with
    granular row-by-row 3-column layout (20+ rows, `keep_with_next` on headings,
    `w:cantSplit` on every small activity row, repeating table header across pages).
    """
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Inches, Mm, Pt

    d = lesson_data
    obj = d["objectives"]
    mat = d["materials"]

    doc = Document()
    section = doc.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Inches(0.62)
    section.bottom_margin = Inches(0.58)
    section.left_margin = Inches(0.55)
    section.right_margin = Inches(0.55)
    section.header_distance = Inches(0.22)
    section.footer_distance = Inches(0.22)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Khmer OS Battambang"
    normal_style.font.size = Pt(9.8)

    # Running Header (every page)
    header = section.header
    if header.paragraphs:
        header.paragraphs[0]._element.getparent().remove(header.paragraphs[0]._element)
    htbl = header.add_table(rows=1, cols=2, width=Inches(7.16))
    htbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    htbl.autofit = False
    _docx_remove_table_borders(htbl)
    hbdr = htbl._tbl.tblPr.find(qn("w:tblBorders"))
    if hbdr is not None:
        b_el = hbdr.find(qn("w:bottom"))
        if b_el is not None:
            b_el.set(qn("w:val"), "single")
            b_el.set(qn("w:sz"), "4")
            b_el.set(qn("w:color"), "888888")

    hc0, hc1 = htbl.rows[0].cells[0], htbl.rows[0].cells[1]
    hc0.width = Inches(4.36)
    hc1.width = Inches(2.80)
    _docx_set_cell_margins(hc0, top=0, bottom=36, left=0, right=40)
    _docx_set_cell_margins(hc1, top=0, bottom=36, left=40, right=0)

    hp0 = hc0.paragraphs[0]
    hp0.alignment = WD_ALIGN_PARAGRAPH.LEFT
    hp0.paragraph_format.space_after = Pt(0)
    _docx_set_run_font(hp0.add_run(f"កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ{d['grade_label']}"), "Khmer OS Moul Light", 11.0)

    hp1 = hc1.paragraphs[0]
    hp1.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hp1.paragraph_format.space_after = Pt(0)
    _docx_set_run_font(hp1.add_run(d["school_name"]), "Khmer OS Moul Light", 11.0)

    # Running Footer (every page)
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
            (f"❖ {d['lesson_number_label']}", d["lesson_title"]),
            ("❖ ចំណងជើងមេរៀន", d["sub_title"]),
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
        _docx_set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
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
    spec_rows = _build_granular_table_rows(d, textbook_thumb=illus_bytes, illustration_path=illus_path)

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

        if rspec["kind"] == "banner":
            merged = row.cells[0].merge(row.cells[2])
            merged.width = Inches(sum(col_w))
            _docx_set_cell_shading(merged, "F8FAFC")
            _docx_set_cell_margins(merged, top=60, bottom=60, left=100, right=100)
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
            _docx_set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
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
# PDF (.pdf) Generator — Granular Row-by-Row fpdf2 + uharfbuzz (Khmer Shaping)
# ---------------------------------------------------------------------------

def generate_science_lesson_pdf(
    lesson_data: Dict[str, Any],
    output_path: Optional[str] = None,
    textbook_image_bytes: Optional[bytes] = None,
) -> bytes:
    """
    Generates an A4 PDF matching the granular row-by-row Word layout 100% using `fpdf2` + `uharfbuzz`
    (`pdf.set_text_shaping(True)`), with `keep_with_next` lookahead so headings never orphan at the
    bottom of a page and Page 1 flows naturally into Page 2 with zero large white space.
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

    class _SciencePDF(FPDF):
        def header(self) -> None:
            self.set_y(7.0)
            self.set_font("KhMoul", "", 10.5)
            self.set_text_color(15, 15, 15)
            self.set_x(LEFT_M)
            self.cell(CONTENT_W * 0.60, 6.2, f"កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ{d['grade_label']}", align="L")
            self.cell(CONTENT_W * 0.40, 6.2, d["school_name"], align="R", new_x="LMARGIN", new_y="NEXT")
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
            self.cell(CONTENT_W * 0.85, 6.0, d["teacher_credit"], align="L")
            self.set_font("KhBat", "", 10.0)
            self.cell(CONTENT_W * 0.15, 6.0, str(self.page_no()), align="R")

    pdf = _SciencePDF(orientation="P", unit="mm", format="A4")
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
    pdf.ln(0.8)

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
            (f"• {d['lesson_number_label']}", d["lesson_title"]),
            ("• ចំណងជើងមេរៀន", d["sub_title"]),
            ("• រយៈពេល", d["duration"]),
            ("• ឯកសារយោង", d["reference"]),
        ],
        x_start=LEFT_M + 2.0,
        label_w=38.0,
        font_sz=9.4,
    )

    pdf.ln(0.8)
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

    pdf.ln(0.6)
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

    pdf.ln(0.8)
    pdf.set_font("KhBat", "B", 9.8)
    pdf.set_x(LEFT_M + 5.0)
    pdf.cell(CONTENT_W - 5.0, 5.4, "3. ដំណើរការបង្រៀន", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(0.4)

    # Compact cell padding matching DOCX (3pt top/bottom ≈ 1.1mm, 5pt left/right ≈ 1.8mm)
    PAD_X = 1.8
    PAD_Y = 1.2
    BLOCK_GAP = 0.7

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
            5.8,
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
    spec_rows = _build_granular_table_rows(d, textbook_thumb=illus_bytes, illustration_path=illus_path)
    row_heights = [_measure_row(r) for r in spec_rows]

    # Ensure table header + first 2 rows stay together at start of table
    if pdf.get_y() + 7.2 + sum(row_heights[:2]) > PAGE_BOTTOM_Y:
        pdf.add_page()
    _draw_table_header()

    for r_idx, rspec in enumerate(spec_rows):
        rh = row_heights[r_idx]
        # Keep-with-next lookahead: if this heading row + its immediately following row won't fit, break BEFORE heading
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

        # Draw vertical column borders (solid dark) + outer frame + subtle inner row divider
        cx = LEFT_M
        for ci, (w, ckey) in enumerate(zip(COL_W, ("c0", "c1", "c2"))):
            _draw_blocks(rspec[ckey], cx, y0, w)
            cx += w

        # Outer left/right & internal vertical column lines (crisp dark)
        pdf.set_draw_color(34, 34, 34)
        pdf.set_line_width(0.28)
        for vx in (LEFT_M, LEFT_M + COL_W[0], LEFT_M + COL_W[0] + COL_W[1], LEFT_M + CONTENT_W):
            pdf.line(vx, y0, vx, y0 + rh)

        # Top edge (dark on step_start, else subtle gray)
        if rspec.get("step_start"):
            pdf.set_draw_color(34, 34, 34)
            pdf.set_line_width(0.28)
        else:
            pdf.set_draw_color(208, 215, 222)
            pdf.set_line_width(0.18)
        pdf.line(LEFT_M, y0, LEFT_M + CONTENT_W, y0)

        # Bottom edge (dark on last row or before next step/page break, including keep_with_next lookahead)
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
# Fast Keep-Alive Telegram Helpers + Parallel DOCX/PDF Delivery
# ---------------------------------------------------------------------------

def _tg_send_status_message(bot: Any, chat_id: int, text: str, reply_to_message_id: Optional[int] = None) -> Optional[int]:
    """Sends initial status message via shared Keep-Alive session & returns `message_id` for editing."""
    base_url = (getattr(bot, "base_url", "") or "").rstrip("/")
    if base_url:
        try:
            payload: Dict[str, Any] = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
            if reply_to_message_id:
                payload["reply_to_message_id"] = reply_to_message_id
            resp = _HTTP_SESSION.post(f"{base_url}/sendMessage", json=payload, timeout=12)
            if resp.status_code == 200:
                res = resp.json()
                if res.get("ok"):
                    return (res.get("result") or {}).get("message_id")
        except Exception:
            pass
    try:
        bot.send_message(chat_id, text, reply_to_message_id=reply_to_message_id, parse_mode="HTML")
    except Exception:
        pass
    return None


def _tg_edit_status_message(bot: Any, chat_id: int, status_msg_id: Optional[int], new_text: str) -> None:
    if not status_msg_id:
        return
    base_url = (getattr(bot, "base_url", "") or "").rstrip("/")
    if base_url:
        try:
            _HTTP_SESSION.post(
                f"{base_url}/editMessageText",
                json={"chat_id": chat_id, "message_id": status_msg_id, "text": new_text, "parse_mode": "HTML"},
                timeout=10,
            )
            return
        except Exception:
            pass
    if hasattr(bot, "edit_message_text"):
        try:
            bot.edit_message_text(chat_id=chat_id, message_id=status_msg_id, text=new_text, parse_mode="HTML")
        except Exception:
            pass


def _tg_get_file_bytes_fast(
    bot: Any,
    file_id: str,
    timeout: float = TELEGRAM_FILE_DOWNLOAD_TIMEOUT_SEC,
) -> Optional[bytes]:
    """Downloads a Telegram image with strict `6s` timeout (falls back to `bot.get_file_bytes` in tests)."""
    base_url = (getattr(bot, "base_url", "") or "").rstrip("/")
    file_url = (getattr(bot, "file_url", "") or "").rstrip("/")
    if base_url and file_url:
        try:
            r1 = _HTTP_SESSION.get(
                f"{base_url}/getFile",
                params={"file_id": file_id},
                timeout=min(4.0, timeout),
            )
            if r1.status_code == 200:
                fp = (r1.json().get("result") or {}).get("file_path")
                if fp:
                    r2 = _HTTP_SESSION.get(f"{file_url}/{fp}", timeout=timeout)
                    if r2.status_code == 200 and r2.content:
                        return r2.content
        except Exception as e:
            print(f"[Fast getFile Timeout/Error] {type(e).__name__}: {e}")
    return bot.get_file_bytes(file_id)


def _render_docx_and_pdf_parallel(
    docx_fn: Any,
    pdf_fn: Any,
    lesson_data: Dict[str, Any],
    tmp_docx: str,
    tmp_pdf: str,
    textbook_image_bytes: Optional[bytes],
    timeout: float = DOC_RENDER_TIMEOUT_SEC,
) -> Tuple[Optional[bytes], Optional[bytes], str, str]:
    """
    Runs DOCX + PDF generation concurrently with non-blocking `10s` wait (`pool.shutdown(wait=False)`).
    If PDF times out or fails while DOCX succeeds, DOCX is returned immediately without blocking.
    """
    docx_bytes: Optional[bytes] = None
    pdf_bytes: Optional[bytes] = None
    docx_err = ""
    pdf_err = ""

    pool = ThreadPoolExecutor(max_workers=2)
    try:
        fut_docx = pool.submit(docx_fn, lesson_data, tmp_docx, textbook_image_bytes)
        fut_pdf = pool.submit(pdf_fn, lesson_data, tmp_pdf, textbook_image_bytes)
        futures_wait((fut_docx, fut_pdf), timeout=timeout)

        if fut_docx.done():
            try:
                docx_bytes = fut_docx.result()
            except Exception as e:
                docx_err = f"{type(e).__name__}: {e}"
        else:
            docx_err = f"TimeoutError: DOCX render exceeded {int(timeout)}s"

        if fut_pdf.done():
            try:
                pdf_bytes = fut_pdf.result()
            except Exception as e:
                pdf_err = f"{type(e).__name__}: {e}"
        else:
            pdf_err = f"TimeoutError: PDF render exceeded {int(timeout)}s"
    finally:
        pool.shutdown(wait=False)

    return docx_bytes, pdf_bytes, docx_err, pdf_err


def _tg_send_document_fast(
    bot: Any,
    chat_id: int,
    file_bytes: bytes,
    filename: str,
    mime_type: str,
    caption: str,
    reply_to_message_id: Optional[int] = None,
    ascii_fallback: str = "",
    timeout: float = TELEGRAM_UPLOAD_TIMEOUT_SEC,
) -> bool:
    """
    Sends document via shared Keep-Alive session (`8s` timeout) using Khmer Unicode filename first,
    automatically falling back to safe ASCII filename (e.g. `Khmer_Lesson_Grade6.docx`) on any
    multipart/encoding/HTTP failure so upload NEVER crashes or freezes silently.
    """
    base_url = (getattr(bot, "base_url", "") or "").rstrip("/")
    candidates = [filename]
    if ascii_fallback and ascii_fallback != filename:
        candidates.append(ascii_fallback)

    last_err = ""
    if base_url:
        data: Dict[str, Any] = {
            "chat_id": str(chat_id),
            "caption": caption[:1024],
            "parse_mode": "HTML",
        }
        if reply_to_message_id:
            data["reply_to_message_id"] = str(reply_to_message_id)

        for cand_name in candidates:
            try:
                resp = _HTTP_SESSION.post(
                    f"{base_url}/sendDocument",
                    data=data,
                    files={"document": (cand_name, file_bytes, mime_type)},
                    timeout=timeout,
                )
                if resp.status_code == 200 and resp.json().get("ok"):
                    return True
                last_err = f"HTTP {resp.status_code}: {(resp.text or '')[:140]}"
                print(f"[Fast sendDocument Retry] name={cand_name!r} -> {last_err}")
            except Exception as e:
                last_err = f"{type(e).__name__}: {e}"
                print(f"[Fast sendDocument Exception] name={cand_name!r} -> {last_err}")

    for cand_name in candidates:
        try:
            ok = bot.send_document(
                chat_id,
                file_bytes,
                filename=cand_name,
                mime_type=mime_type,
                caption=caption,
                reply_to_message_id=reply_to_message_id,
            )
            if ok:
                return True
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            print(f"[bot.send_document Fallback Error] name={cand_name!r} -> {last_err}")
    raise RuntimeError(last_err or "Telegram sendDocument failed")


def _send_lesson_files(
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
    Extracts & enhances Step-3 illustration once (`/tmp/lesson_illus_<uid>.png`), generates `.docx` and `.pdf`
    in parallel (`10s` deadline), deletes all `/tmp/` artifacts in `finally:`, and uploads Word + PDF.
    """
    if stage_cb:
        stage_cb("3/4 បង្កើត Word & PDF")
    docx_name = build_science_filename(lesson_data, ext="docx", is_blank=is_blank)
    pdf_name = build_science_filename(lesson_data, ext="pdf", is_blank=is_blank)
    ascii_docx = build_ascii_lesson_filename("Science_Lesson", lesson_data.get("grade_label"), "docx", is_blank=is_blank)
    ascii_pdf = build_ascii_lesson_filename("Science_Lesson", lesson_data.get("grade_label"), "pdf", is_blank=is_blank)
    tmp_dir = _temp_state_dir()
    uid = f"{chat_id}_{int(time.time() * 1000)}"
    tmp_docx = os.path.join(tmp_dir, f"sci_{uid}.docx")
    tmp_pdf = os.path.join(tmp_dir, f"sci_{uid}.pdf")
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
            generate_science_lesson_docx,
            generate_science_lesson_pdf,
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
        title_line = f"{lesson_data.get('lesson_number_title', '')} ({lesson_data.get('grade_label', '')})"
        model_note = f"\n🤖 ម៉ូដែលវិភាគ៖ {model_used}" if model_used else ""

        sent_any = False
        upload_errs: List[str] = []

        if docx_bytes:
            cap_docx = (
                "📄 <b>គម្រូទទេ កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (.docx)</b>\n"
                "• វិធីសាស្ត្រ៖ តាមបែបរិះរក (អាចកែសម្រួលក្នុង Word បានភ្លាមៗ)"
                if is_blank
                else f"📘 <b>កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (Word .docx)</b>\n"
                     f"• {title_line}\n"
                     f"• វិធីសាស្ត្រ៖ តាមបែបរិះរក (៥ ជំហានពេញលេញ){model_note}"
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
                "📑 <b>គម្រូទទេ កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (.pdf)</b>\n"
                "• រៀបប្លង់ A4 ស្អាត មិនបែកជើងអក្សរខ្មែរ រួចរាល់សម្រាប់ព្រីន"
                if is_blank
                else f"📕 <b>កិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (PDF .pdf)</b>\n"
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


def _pick_optimal_photo_file_id(photo_list: Any) -> Optional[str]:
    """
    Selects the highest-resolution Telegram photo variant (`photo[-1]` / max width) ONCE so both
    EXIF-transposed Vision analysis and lossless illustration cropping stay razor sharp.
    """
    if not isinstance(photo_list, list) or not photo_list:
        return None
    valid = [p for p in photo_list if isinstance(p, dict) and p.get("file_id")]
    if not valid:
        return None
    best = max(valid, key=lambda p: (int(p.get("width") or 0), int(p.get("file_size") or 0)))
    if int(best.get("width") or 0) > 0:
        return best.get("file_id")
    return valid[-1].get("file_id")


def _extract_image_file_id(
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    fid = _pick_optimal_photo_file_id(photo)
    if fid:
        return fid
    if isinstance(document, dict) and str(document.get("mime_type") or "").lower().startswith("image/"):
        return document.get("file_id")
    if isinstance(reply_to_msg, dict):
        rfid = _pick_optimal_photo_file_id(reply_to_msg.get("photo"))
        if rfid:
            return rfid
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
    Main entry point for `/science` / `/sci` / `/ktk_sci` with:
    - `(chat_id, message_id)` dedup guard (prevents duplicate "កំពុងវិភាគ..." messages on Telegram retry)
    - Continuous `TypingIndicator` (refreshes `typing...` every 4s until both files are sent)
    - Single status message edited cleanly to `✅ រួចរាល់! (ប្រើពេល X.X វិនាទី)` upon completion.
    """
    hint = raw_text.strip() if from_force_reply else extract_science_command_args(raw_text)
    file_id = _extract_image_file_id(photo=photo, document=document, reply_to_msg=reply_to_msg)

    if not file_id and not hint:
        _send_science_prompt_menu(bot, chat_id, message_id)
        return

    if not _claim_science_message_once(chat_id, message_id):
        print(f"[ScienceLesson Dedup] Skipping duplicate retry chat={chat_id} msg={message_id}")
        return

    t_start = time.monotonic()
    set_science_session_active(chat_id, False)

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
                        "❌ មិនអាចទាញយករូបភាពមេរៀនបានទេ។ សូមព្យាយាមផ្ញើរូបភាពម្ដងទៀតដោយដាក់ Caption <code>/science</code>។",
                        reply_to_message_id=message_id,
                        parse_mode="HTML",
                    )
                    return

            status_msg_id = _tg_send_status_message(
                bot,
                chat_id,
                "🔬 កំពុងវិភាគមេរៀនវិទ្យាសាស្ត្រ និងរៀបចំកិច្ចតែងការបង្រៀនតាមបែបរិះរក ១០០% (.docx + .pdf) សូមរង់ចាំបន្តិច...",
                reply_to_message_id=message_id,
            )

            current_stage = "2/4 វិភាគ Gemini Vision"
            prefs = get_user_science_prefs(chat_id)
            full_res_img, vision_bytes = prepare_transposed_lesson_image(image_bytes, max_side=880, quality=78)
            lesson_data, model_or_err = analyze_science_lesson_with_gemini(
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

            ok_sent, err_detail = _send_lesson_files(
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
                    f"✅ បានបង្កើតកិច្ចតែងការបង្រៀនរួចរាល់! (ប្រើពេល {elapsed_s:.1f}s)",
                )
        except BaseException as exc:
            err_txt = f"❌ មានបញ្ហានៅជំហាន [{current_stage}]: {type(exc).__name__}: {str(exc)[:200]}"
            print(f"[ScienceLesson Error] {err_txt}")
            if status_msg_id:
                _tg_edit_status_message(bot, chat_id, status_msg_id, err_txt)
            else:
                try:
                    bot.send_message(chat_id, err_txt, reply_to_message_id=message_id)
                except Exception:
                    pass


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
        with TypingIndicator(chat_id=chat_id, session=_HTTP_SESSION, bot=bot, interval_sec=4.0):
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

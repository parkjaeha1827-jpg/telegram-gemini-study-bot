"""
cambodia_calendar.py - Cambodia Calendar, Official Public Holidays & Morning Briefing
=====================================================================================
Standalone, zero-bloat module (Python stdlib + lightweight Upstash Redis REST & HTTP)
for Cambodia (`Asia/Phnom_Penh`, `UTC+7`) dates, official fixed + movable holidays,
user-customizable weekend settings (`/weekend`), and `/today` & `/holidays` commands.

Layers:
- Layer 1 (100% Offline Built-in): All official fixed Cambodia public holidays.
- Layer 2 (Dynamic Movable Holidays — cached 30 days in Upstash Redis `cal:kh:holidays:{year}`):
  Fetches Google Public Cambodia Holidays ICS (`timeout=4s`) or Nager.Date API fallback
  for lunar/movable holidays (Visak Bochea, Royal Plowing Ceremony, Pchum Ben, Water Festival),
  maps English names into official Khmer names, and falls back gracefully offline with zero crashes.
"""

from __future__ import annotations

import datetime
import html
import json
import os
import re
import threading
import time
import unicodedata
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple


# ---------------------------------------------------------------------------
# Auto-Discovery Metadata for `help_registry.py` (`/help` & `/sync_menu`)
# ---------------------------------------------------------------------------

BOT_CAPABILITIES: List[Dict[str, Any]] = [
    {
        "category": "system",
        "command": "/today",
        "aliases": ["/calendar"],
        "short_desc": "មើលប្រតិទិនកម្ពុជា និងស្ថានភាពថ្ងៃឈប់សម្រាកថ្ងៃនេះ",
        "usage": "/today",
        "example": "/today",
        "menu_visible": True,
        "priority": 36,
    },
    {
        "category": "system",
        "command": "/holidays",
        "aliases": [],
        "short_desc": "មើលបញ្ជីថ្ងៃឈប់សម្រាកផ្លូវការកម្ពុជាដែលនៅសល់ក្នុងឆ្នាំនេះ",
        "usage": "/holidays [ឆ្នាំ]",
        "example": "/holidays",
        "menu_visible": True,
        "priority": 37,
    },
    {
        "category": "system",
        "command": "/weekend",
        "aliases": [],
        "short_desc": "កំណត់ថ្ងៃឈប់សម្រាកចុងសប្ដាហ៍ផ្ទាល់ខ្លួន (អាទិត្យ ឬ សៅរ៍-អាទិត្យ)",
        "usage": "/weekend",
        "example": "/weekend",
        "menu_visible": True,
        "priority": 38,
    },
]


# ---------------------------------------------------------------------------
# Constants, Timezone & Official Khmer Holiday Tables
# ---------------------------------------------------------------------------

KHCAL_CALLBACK_PREFIX = "khcal:"
GOOGLE_KH_ICS_URL = (
    "https://calendar.google.com/calendar/ical/"
    "en.kh%23holiday%40group.v.calendar.google.com/public/basic.ics"
)
NAGER_KH_API_URL_TMPL = "https://date.nager.at/api/v3/PublicHolidays/{year}/KH"
HOLIDAY_FETCH_TIMEOUT_SEC = 4.0
HOLIDAY_REDIS_TTL_SEC = 30 * 86400  # 30 days
HOLIDAY_MEM_TTL_SEC = 6 * 3600      # 6 hours in warm Vercel container

DEFAULT_WEEKEND_MODE = "sun"        # Sunday only (ideal for Saturday workers; toggleable via /weekend)
WEEKEND_MODES: Dict[str, Tuple[int, ...]] = {
    "sun": (6,),                    # Sunday only
    "sat,sun": (5, 6),              # Saturday & Sunday
}

KHMER_DIGITS_TRANS = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")

KHMER_WEEKDAYS: Tuple[str, ...] = (
    "ចន្ទ",
    "អង្គារ",
    "ពុធ",
    "ព្រហស្បតិ៍",
    "សុក្រ",
    "សៅរ៍",
    "អាទិត្យ",
)

KHMER_MONTHS: Tuple[str, ...] = (
    "",
    "មករា",
    "កុម្ភៈ",
    "មីនា",
    "មេសា",
    "ឧសភា",
    "មិថុនា",
    "កក្កដា",
    "សីហា",
    "កញ្ញា",
    "តុលា",
    "វិច្ឆិកា",
    "ធ្នូ",
)

# Layer 1: Built-in Official Fixed Cambodia Public Holidays (100% offline-guaranteed)
FIXED_KH_HOLIDAYS: Tuple[Tuple[int, int, str], ...] = (
    (1, 1, "ទិវាចូលឆ្នាំសកល"),
    (1, 7, "ទិវាជ័យជម្នះលើរបបប្រល័យពូជសាសន៍"),
    (3, 8, "ទិវាអន្តរជាតិនារី"),
    (4, 14, "ពិធីបុណ្យចូលឆ្នាំថ្មី ប្រពៃណីជាតិ"),
    (4, 15, "ពិធីបុណ្យចូលឆ្នាំថ្មី ប្រពៃណីជាតិ"),
    (4, 16, "ពិធីបុណ្យចូលឆ្នាំថ្មី ប្រពៃណីជាតិ"),
    (5, 1, "ទិវាពលកម្មអន្តរជាតិ"),
    (5, 14, "ព្រះរាជពិធីបុណ្យចម្រើនព្រះជន្ម ព្រះមហាក្សត្រ"),
    (6, 18, "ព្រះរាជពិធីបុណ្យចម្រើនព្រះជន្ម សម្ដេចម៉ែ"),
    (9, 24, "ទិវាប្រកាសរដ្ឋធម្មនុញ្ញ"),
    (10, 15, "ទិវាគោរពព្រះវិញ្ញាណក្ខន្ធ ព្រះបរមរតនកោដ្ឋ"),
    (10, 29, "ព្រះរាជពិធីគ្រងព្រះបរមរាជសម្បត្តិ"),
    (11, 9, "ពិធីបុណ្យឯករាជ្យជាតិ"),
    (12, 29, "ទិវាសន្តិភាពនៅកម្ពុជា"),
)

# Offline fallback table for official Cambodia lunar/movable holidays when both ICS & Nager fail
_VISAK_KH = "ពិធីបុណ្យពិសាខបូជា"
_PLOWING_KH = "ព្រះរាជពិធីច្រត់ព្រះនង្គ័ល"
_PCHUM_BEN_KH = "ពិធីបុណ្យភ្ជុំបិណ្ឌ"
_WATER_FEST_KH = "ព្រះរាជពិធីបុណ្យអុំទូក បណ្ដែតប្រទីប និងសំពះព្រះខែ អកអំបុក"

MOVABLE_KH_OFFICIAL_NAMES: frozenset = frozenset({
    _VISAK_KH,
    _PLOWING_KH,
    _PCHUM_BEN_KH,
    _WATER_FEST_KH,
})

FALLBACK_MOVABLE_HOLIDAYS_BY_YEAR: Dict[int, Tuple[Tuple[int, int, str], ...]] = {
    2025: (
        (5, 11, _VISAK_KH),
        (5, 15, _PLOWING_KH),
        (9, 21, _PCHUM_BEN_KH),
        (9, 22, _PCHUM_BEN_KH),
        (9, 23, _PCHUM_BEN_KH),
        (11, 4, _WATER_FEST_KH),
        (11, 5, _WATER_FEST_KH),
        (11, 6, _WATER_FEST_KH),
    ),
    2026: (
        (5, 1, _VISAK_KH),
        (5, 5, _PLOWING_KH),
        (10, 10, _PCHUM_BEN_KH),
        (10, 11, _PCHUM_BEN_KH),
        (10, 12, _PCHUM_BEN_KH),
        (11, 23, _WATER_FEST_KH),
        (11, 24, _WATER_FEST_KH),
        (11, 25, _WATER_FEST_KH),
    ),
    2027: (
        (5, 20, _VISAK_KH),
        (5, 24, _PLOWING_KH),
        (9, 29, _PCHUM_BEN_KH),
        (9, 30, _PCHUM_BEN_KH),
        (10, 1, _PCHUM_BEN_KH),
        (11, 12, _WATER_FEST_KH),
        (11, 13, _WATER_FEST_KH),
        (11, 14, _WATER_FEST_KH),
    ),
    2028: (
        (5, 8, _VISAK_KH),
        (5, 12, _PLOWING_KH),
        (9, 17, _PCHUM_BEN_KH),
        (9, 18, _PCHUM_BEN_KH),
        (9, 19, _PCHUM_BEN_KH),
        (10, 31, _WATER_FEST_KH),
        (11, 1, _WATER_FEST_KH),
        (11, 2, _WATER_FEST_KH),
    ),
}

_CACHE_LOCK = threading.Lock()
_MEM_HOLIDAYS_CACHE: Dict[int, Tuple[float, Dict[str, str]]] = {}
_MEM_WEEKEND_CACHE: Dict[str, str] = {}


def reset_calendar_caches() -> None:
    """Clears in-memory caches (useful for deterministic unit tests)."""
    with _CACHE_LOCK:
        _MEM_HOLIDAYS_CACHE.clear()
        _MEM_WEEKEND_CACHE.clear()


# ---------------------------------------------------------------------------
# Timezone & Khmer Date Formatting Helpers (Always Asia/Phnom_Penh, UTC+7)
# ---------------------------------------------------------------------------

def _nfc(text: Any) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


def get_cambodia_tz() -> datetime.tzinfo:
    """Returns `Asia/Phnom_Penh` timezone (`UTC+7`), with fixed UTC+7 fallback."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Asia/Phnom_Penh")
    except Exception:
        return datetime.timezone(datetime.timedelta(hours=7))


def get_cambodia_now(dt: Optional[Any] = None) -> datetime.datetime:
    """
    Returns a timezone-aware `datetime` in `Asia/Phnom_Penh` (`UTC+7`).
    - If `dt` is None: current time in Cambodia.
    - If `dt` is a tz-aware `datetime` (e.g. UTC): converts to Cambodia `UTC+7`.
    - If `dt` is a naive `datetime`: attaches Cambodia `UTC+7`.
    - If `dt` is a `datetime.date`: converts to `07:00:00+07:00` on that date.
    """
    tz = get_cambodia_tz()
    if dt is None:
        return datetime.datetime.now(tz)
    if isinstance(dt, datetime.datetime):
        if dt.tzinfo is None:
            return dt.replace(tzinfo=tz)
        return dt.astimezone(tz)
    if isinstance(dt, datetime.date):
        return datetime.datetime(dt.year, dt.month, dt.day, 7, 0, 0, tzinfo=tz)
    return datetime.datetime.now(tz)


def to_khmer_digits(value: Any) -> str:
    """Converts ASCII digits `0-9` into Khmer numerals `០-៩`."""
    return str(value).translate(KHMER_DIGITS_TRANS)


def format_khmer_date(dt: Optional[Any] = None, use_khmer_digits: bool = True) -> str:
    """
    Formats a date/datetime in `Asia/Phnom_Penh` as full Khmer calendar date,
    e.g. `ថ្ងៃសៅរ៍ ទី០២ ខែមករា ឆ្នាំ២០២៧`.
    """
    local_dt = get_cambodia_now(dt)
    wd = KHMER_WEEKDAYS[local_dt.weekday()]
    mo = KHMER_MONTHS[local_dt.month]
    day_str = f"{local_dt.day:02d}"
    yr_str = str(local_dt.year)
    if use_khmer_digits:
        day_str = to_khmer_digits(day_str)
        yr_str = to_khmer_digits(yr_str)
    return _nfc(f"ថ្ងៃ{wd} ទី{day_str} ខែ{mo} ឆ្នាំ{yr_str}")


def format_khmer_short_date(d: datetime.date, use_khmer_digits: bool = True) -> str:
    """Formats a short Khmer day-month string, e.g. `ទី០៧ ខែមករា`."""
    mo = KHMER_MONTHS[d.month]
    day_str = to_khmer_digits(f"{d.day:02d}") if use_khmer_digits else f"{d.day:02d}"
    return _nfc(f"ទី{day_str} ខែ{mo}")


# ---------------------------------------------------------------------------
# Upstash Redis REST Helpers (Lazy, Safe, Zero Crashes When Unconfigured)
# ---------------------------------------------------------------------------

def _get_redis_config() -> Tuple[str, str]:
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


def _redis_get(key: str) -> Optional[str]:
    url, tok = _get_redis_config()
    if not (url and tok):
        return None
    try:
        from http_client import http_get
        resp = http_get(
            f"{url}/get/{key}",
            headers={"Authorization": f"Bearer {tok}"},
            timeout=(1.2, 2.0),
        )
        if getattr(resp, "status_code", 0) == 200:
            body = resp.json()
            if isinstance(body, dict) and not body.get("error"):
                val = body.get("result")
                if val is not None:
                    return str(val)
    except Exception as exc:
        print(f"[CambodiaCalendar Redis GET Warning] {type(exc).__name__}")
    return None


def _redis_set(key: str, value: str, ex_sec: Optional[int] = None) -> bool:
    url, tok = _get_redis_config()
    if not (url and tok):
        return False
    try:
        from http_client import http_post
        if ex_sec and int(ex_sec) > 0:
            cmd = [["SET", key, value, "EX", int(ex_sec)]]
            resp = http_post(
                f"{url}/pipeline",
                headers={
                    "Authorization": f"Bearer {tok}",
                    "Content-Type": "application/json",
                },
                json=cmd,
                timeout=(1.2, 2.5),
            )
            return getattr(resp, "status_code", 0) == 200
        resp = http_post(
            f"{url}/set/{key}",
            headers={"Authorization": f"Bearer {tok}"},
            data=str(value).encode("utf-8"),
            timeout=(1.2, 2.5),
        )
        return getattr(resp, "status_code", 0) == 200
    except Exception as exc:
        print(f"[CambodiaCalendar Redis SET Warning] {type(exc).__name__}")
        return False


# ---------------------------------------------------------------------------
# Weekend Preferences (`sun` default vs `sat,sun`, stored per chat_id)
# ---------------------------------------------------------------------------

def normalize_weekend_mode(raw: Any) -> str:
    """Normalizes weekend preference string/iterable into `'sun'` or `'sat,sun'`."""
    if isinstance(raw, (set, list, tuple)):
        norm_set = {int(x) for x in raw if str(x).isdigit()}
        if 5 in norm_set and 6 in norm_set:
            return "sat,sun"
        return "sun"
    s = str(raw or "").strip().lower().replace(" ", "")
    if s in ("sat,sun", "sat_sun", "satsun", "sat-sun", "5,6", "weekend", "both", "2"):
        return "sat,sun"
    return "sun"


def weekend_mode_to_weekdays(weekend_days: Any) -> Set[int]:
    """Converts weekend mode (`'sun'`, `'sat,sun'`, or iterable of ints 0..6) to weekday int set."""
    if isinstance(weekend_days, (set, list, tuple)):
        vals = {int(x) for x in weekend_days if isinstance(x, int) or str(x).isdigit()}
        if vals:
            return vals
    mode = normalize_weekend_mode(weekend_days)
    return set(WEEKEND_MODES.get(mode, (6,)))


def get_user_weekend_mode(chat_id: Any) -> str:
    """Reads user's weekend setting (`'sun'` or `'sat,sun'`) from warm cache or Upstash Redis."""
    cid = str(chat_id or "").strip()
    if not cid:
        return DEFAULT_WEEKEND_MODE
    with _CACHE_LOCK:
        cached = _MEM_WEEKEND_CACHE.get(cid)
    if cached in WEEKEND_MODES:
        return cached
    remote = _redis_get(f"cal:kh:weekend:{cid}")
    if remote:
        mode = normalize_weekend_mode(remote)
        with _CACHE_LOCK:
            _MEM_WEEKEND_CACHE[cid] = mode
        return mode
    return DEFAULT_WEEKEND_MODE


def set_user_weekend_mode(chat_id: Any, mode: str) -> str:
    """Persists user's weekend preference (`'sun'` or `'sat,sun'`) to cache + Upstash Redis."""
    norm = normalize_weekend_mode(mode)
    cid = str(chat_id or "").strip()
    if not cid:
        return norm
    with _CACHE_LOCK:
        _MEM_WEEKEND_CACHE[cid] = norm
    _redis_set(f"cal:kh:weekend:{cid}", norm)
    return norm


# ---------------------------------------------------------------------------
# Layer 1 & Layer 2 Official Cambodia Holidays (ICS / Nager + Offline Fallback)
# ---------------------------------------------------------------------------

def get_fixed_holidays_for_year(year: int) -> Dict[str, str]:
    """Layer 1: Returns `{ 'YYYY-MM-DD': '<Khmer official name>' }` for all fixed holidays."""
    out: Dict[str, str] = {}
    for month, day, name_kh in FIXED_KH_HOLIDAYS:
        iso = f"{int(year):04d}-{month:02d}-{day:02d}"
        out[iso] = _nfc(name_kh)
    return out


def get_fallback_movable_holidays_for_year(year: int) -> Dict[str, str]:
    """Offline fallback movable holidays (Visak Bochea, Royal Plowing, Pchum Ben, Water Festival)."""
    out: Dict[str, str] = {}
    for month, day, name_kh in FALLBACK_MOVABLE_HOLIDAYS_BY_YEAR.get(int(year), ()):
        iso = f"{int(year):04d}-{month:02d}-{day:02d}"
        out[iso] = _nfc(name_kh)
    return out


def map_english_holiday_to_khmer(raw_summary: str, movable_only: bool = False) -> str:
    """
    Maps English holiday titles from Google Cambodia ICS or Nager.Date API into clean official
    Khmer holiday names. Non-official observances return `""` so they never pollute public holidays.
    """
    s = re.sub(r"\s+", " ", str(raw_summary or "").strip()).lower()
    if not s:
        return ""

    # Official movable / lunar Cambodia public holidays
    if any(k in s for k in ("visak", "vesak", "visaka", "visakha", "buddha's birthday")):
        return _VISAK_KH
    if any(k in s for k in ("plowing", "ploughing", "nongkal", "nongkoal")):
        return _PLOWING_KH
    if any(k in s for k in ("pchum ben", "phchum ben", "pjum ben", "ancestors' day", "ancestors day")):
        return _PCHUM_BEN_KH
    if any(k in s for k in ("water festival", "bon om touk", "om touk", "boat racing")):
        return _WATER_FEST_KH

    if movable_only:
        return ""

    # Official fixed Cambodia public holidays (mapped for deduplication)
    if "khmer new year" in s or "cambodian new year" in s or "chaul chnam" in s:
        return "ពិធីបុណ្យចូលឆ្នាំថ្មី ប្រពៃណីជាតិ"
    if "new year" in s and not any(k in s for k in ("chinese", "lunar", "eve", "khmer", "cambodian")):
        return "ទិវាចូលឆ្នាំសកល"
    if "victory over genocide" in s or "genocide" in s:
        return "ទិវាជ័យជម្នះលើរបបប្រល័យពូជសាសន៍"
    if "women" in s and "international" in s:
        return "ទិវាអន្តរជាតិនារី"
    if "labour day" in s or "labor day" in s or "workers' day" in s:
        return "ទិវាពលកម្មអន្តរជាតិ"
    if "queen mother" in s or "monineath" in s:
        return "ព្រះរាជពិធីបុណ្យចម្រើនព្រះជន្ម សម្ដេចម៉ែ"
    if ("king" in s and "birthday" in s) or "sihamoni" in s:
        return "ព្រះរាជពិធីបុណ្យចម្រើនព្រះជន្ម ព្រះមហាក្សត្រ"
    if "constitution" in s:
        return "ទិវាប្រកាសរដ្ឋធម្មនុញ្ញ"
    if "king father" in s or "sihanouk" in s or "commemoration day" in s:
        return "ទិវាគោរពព្រះវិញ្ញាណក្ខន្ធ ព្រះបរមរតនកោដ្ឋ"
    if "coronation" in s:
        return "ព្រះរាជពិធីគ្រងព្រះបរមរាជសម្បត្តិ"
    if "independence" in s:
        return "ពិធីបុណ្យឯករាជ្យជាតិ"
    if "peace day" in s or "peace in cambodia" in s:
        return "ទិវាសន្តិភាពនៅកម្ពុជា"
    return ""


def _parse_ics_ymd(raw_val: str) -> Optional[datetime.date]:
    m = re.search(r"(\d{4})(\d{2})(\d{2})", str(raw_val or ""))
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_google_kh_ics(ics_text: str, year: int) -> Dict[str, str]:
    """
    Pure-stdlib RFC 5545 ICS parser extracting official movable Cambodia holidays for `year`.
    Handles line unfolding, `DTSTART`/`DTEND` multi-day spans (exclusive `DTEND`), and Khmer mapping.
    """
    if not ics_text or "BEGIN:VEVENT" not in ics_text:
        return {}

    # RFC 5545 line unfolding (CRLF/LF followed by single space or tab)
    unfolded = re.sub(r"\r?\n[ \t]", "", str(ics_text))
    found: Dict[str, str] = {}

    for block in unfolded.split("BEGIN:VEVENT")[1:]:
        ev_body = block.split("END:VEVENT", 1)[0]
        dtstart: Optional[datetime.date] = None
        dtend: Optional[datetime.date] = None
        summary = ""
        for raw_line in ev_body.splitlines():
            line = raw_line.strip()
            if not line or ":" not in line:
                continue
            prop, val = line.split(":", 1)
            prop_name = prop.split(";", 1)[0].strip().upper()
            if prop_name == "DTSTART":
                dtstart = _parse_ics_ymd(val)
            elif prop_name == "DTEND":
                dtend = _parse_ics_ymd(val)
            elif prop_name == "SUMMARY":
                summary = val.replace("\\,", ",").replace("\\n", " ").strip()

        if dtstart is None or not summary:
            continue
        kh_name = map_english_holiday_to_khmer(summary, movable_only=True)
        if not kh_name:
            continue

        # ICS all-day DTEND is exclusive; clamp multi-day span safely to <= 5 days
        if dtend is not None and dtend > dtstart:
            span_days = min(5, (dtend - dtstart).days)
        else:
            span_days = 1

        for offset in range(span_days):
            cur = dtstart + datetime.timedelta(days=offset)
            if cur.year == int(year):
                iso = cur.isoformat()
                if iso not in found:
                    found[iso] = kh_name

    return found


def parse_nager_kh_json(payload: Any, year: int) -> Dict[str, str]:
    """Parses `https://date.nager.at/api/v3/PublicHolidays/{year}/KH` JSON array for movable holidays."""
    if not isinstance(payload, list):
        return {}
    found: Dict[str, str] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        iso = str(item.get("date") or "").strip()
        if not iso.startswith(f"{int(year):04d}-"):
            continue
        raw_name = str(item.get("name") or item.get("localName") or "").strip()
        kh_name = map_english_holiday_to_khmer(raw_name, movable_only=True)
        if kh_name and iso not in found:
            found[iso] = kh_name
    return found


def fetch_dynamic_movable_holidays(
    year: int,
    http_get_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, str]:
    """
    Layer 2 fetcher: queries Google Public Cambodia Holidays ICS first (`timeout=4s`),
    then Nager.Date API fallback (`timeout=4s`). Never raises on network errors.
    """
    getter = http_get_fn
    if getter is None:
        from http_client import http_get
        getter = http_get

    # 1) Primary: Google Public Cambodia Holidays ICS
    try:
        resp = getter(
            GOOGLE_KH_ICS_URL,
            headers={"Accept": "text/calendar, text/plain;q=0.9, */*;q=0.1"},
            timeout=(2.0, HOLIDAY_FETCH_TIMEOUT_SEC),
        )
        if getattr(resp, "status_code", 0) == 200:
            ics_txt = getattr(resp, "text", "") or ""
            parsed = parse_google_kh_ics(ics_txt, year)
            if parsed:
                return parsed
    except Exception as exc:
        print(f"[CambodiaCalendar ICS Fallback] year={year} err={type(exc).__name__}")

    # 2) Fallback: Nager.Date Public Holidays API
    try:
        url = NAGER_KH_API_URL_TMPL.format(year=int(year))
        resp = getter(
            url,
            headers={"Accept": "application/json"},
            timeout=(2.0, HOLIDAY_FETCH_TIMEOUT_SEC),
        )
        if getattr(resp, "status_code", 0) == 200:
            parsed_nager = parse_nager_kh_json(resp.json(), year)
            if parsed_nager:
                return parsed_nager
    except Exception as exc:
        print(f"[CambodiaCalendar Nager Fallback] year={year} err={type(exc).__name__}")

    return {}


def _merge_fixed_and_movable(fixed: Dict[str, str], movable: Dict[str, str]) -> Dict[str, str]:
    """
    Merges Layer 1 fixed holidays with Layer 2 movable holidays.
    Layer 1 official Khmer names keep priority; if a distinct movable holiday falls on the
    exact same date (e.g. Visak Bochea on May 1 Labour Day), joins cleanly without duplication.
    """
    merged = dict(fixed)
    for iso, m_name in sorted((movable or {}).items()):
        clean_m = _nfc(m_name).strip()
        if not clean_m:
            continue
        existing = merged.get(iso)
        if not existing:
            merged[iso] = clean_m
        elif clean_m not in existing:
            merged[iso] = f"{existing} / {clean_m}"
    return dict(sorted(merged.items()))


def get_cambodia_holidays_for_year(
    year: int,
    allow_network: bool = True,
    http_get_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, str]:
    """
    Returns complete official Cambodia public holidays `{ 'YYYY-MM-DD': '<Khmer name>' }` for `year`:
    1) Checks warm in-memory cache (`HOLIDAY_MEM_TTL_SEC`).
    2) Checks Upstash Redis 30-day cache (`cal:kh:holidays:{year}`).
    3) Fetches Layer 2 dynamic movable holidays (Google ICS -> Nager.Date, timeout `4s`)
       and caches movable map in Redis for 30 days.
    4) If network disabled or unavailable, falls back to `FALLBACK_MOVABLE_HOLIDAYS_BY_YEAR[year]`.
    5) Always merges with Layer 1 `FIXED_KH_HOLIDAYS` so fixed holidays are 100% guaranteed.
    """
    yr = int(year)
    now_ts = time.time()

    if http_get_fn is None:
        with _CACHE_LOCK:
            cached = _MEM_HOLIDAYS_CACHE.get(yr)
            if cached and (now_ts - cached[0]) < HOLIDAY_MEM_TTL_SEC:
                return dict(cached[1])

    fixed = get_fixed_holidays_for_year(yr)
    movable: Dict[str, str] = {}
    redis_key = f"cal:kh:holidays:{yr}"

    # Check 30-day Redis cache first (unless custom http_get_fn is injected for testing)
    if http_get_fn is None:
        raw_redis = _redis_get(redis_key)
        if raw_redis:
            try:
                parsed_r = json.loads(raw_redis)
                if isinstance(parsed_r, dict) and parsed_r:
                    movable = {str(k): _nfc(v) for k, v in parsed_r.items() if str(k).startswith(f"{yr:04d}-")}
            except Exception:
                movable = {}

    if not movable and allow_network:
        movable = fetch_dynamic_movable_holidays(yr, http_get_fn=http_get_fn)
        if movable and http_get_fn is None:
            _redis_set(redis_key, json.dumps(movable, ensure_ascii=False), ex_sec=HOLIDAY_REDIS_TTL_SEC)

    if not movable:
        movable = get_fallback_movable_holidays_for_year(yr)

    merged = _merge_fixed_and_movable(fixed, movable)
    if http_get_fn is None:
        with _CACHE_LOCK:
            _MEM_HOLIDAYS_CACHE[yr] = (now_ts, dict(merged))
    return merged


# ---------------------------------------------------------------------------
# Calendar Status Evaluation & Khmer Briefing Formatter
# ---------------------------------------------------------------------------

def _get_holiday_streak(
    target_date: datetime.date,
    holidays_map: Dict[str, str],
) -> Tuple[str, int, int]:
    """
    Returns `(holiday_name, day_index_1based, total_consecutive_days)` for `target_date`.
    Returns `("", 0, 0)` if `target_date` is not an official public holiday.
    """
    iso = target_date.isoformat()
    name = holidays_map.get(iso, "")
    if not name:
        return "", 0, 0

    # Walk backward and forward while consecutive dates carry the same primary holiday name
    start_d = target_date
    while holidays_map.get((start_d - datetime.timedelta(days=1)).isoformat()) == name:
        start_d -= datetime.timedelta(days=1)

    end_d = target_date
    while holidays_map.get((end_d + datetime.timedelta(days=1)).isoformat()) == name:
        end_d += datetime.timedelta(days=1)

    total = (end_d - start_d).days + 1
    idx = (target_date - start_d).days + 1
    return name, idx, total


def find_next_official_holiday(
    target_date: datetime.date,
    holidays_map: Optional[Dict[str, str]] = None,
    allow_network: bool = True,
) -> Optional[Dict[str, Any]]:
    """
    Finds the next upcoming official Cambodia public holiday strictly AFTER `target_date`
    (checking `year` and `year + 1`, skipping remaining consecutive days of an ongoing holiday).
    """
    if holidays_map is not None:
        combined = dict(holidays_map)
        # Ensure Jan 1 of next year is always available for late-December countdowns
        next_jan1 = f"{target_date.year + 1:04d}-01-01"
        combined.setdefault(next_jan1, "ទិវាចូលឆ្នាំសកល")
    else:
        combined = get_cambodia_holidays_for_year(target_date.year, allow_network=allow_network)
        next_yr_map = get_cambodia_holidays_for_year(target_date.year + 1, allow_network=allow_network)
        combined = {**combined, **next_yr_map}

    today_iso = target_date.isoformat()
    today_name = combined.get(today_iso, "")

    for iso_key in sorted(combined.keys()):
        if iso_key <= today_iso:
            continue
        try:
            cand_date = datetime.date.fromisoformat(iso_key)
        except ValueError:
            continue
        cand_name = combined[iso_key]
        # Skip Day 2 / Day 3 of the exact same ongoing multi-day holiday we are ALREADY celebrating today
        if today_name and cand_name == today_name and (cand_date - target_date).days <= 3:
            continue
        days_left = (cand_date - target_date).days
        return {
            "date": iso_key,
            "name": cand_name,
            "days_left": days_left,
            "short_date_kh": format_khmer_short_date(cand_date),
        }
    return None


def get_day_calendar_status(
    dt: Optional[Any] = None,
    weekend_days: Any = None,
    holidays_map: Optional[Dict[str, str]] = None,
    allow_network: bool = True,
) -> Dict[str, Any]:
    """
    Evaluates the full Cambodia calendar status for `dt` (converted to `Asia/Phnom_Penh` UTC+7):
    - `kind`: `'holiday'` | `'weekend'` | `'workday'`
    - `is_day_off`: True for `'holiday'` or `'weekend'`
    - `khmer_date`: e.g. `'ថ្ងៃសៅរ៍ ទី០២ ខែមករា ឆ្នាំ២០២៧'`
    - `holiday_name`, `holiday_day_index`, `holiday_day_total`
    - `next_holiday`: dict with `date`, `name`, `days_left`, `short_date_kh`
    """
    local_dt = get_cambodia_now(dt)
    today_date = local_dt.date()
    wk_mode = normalize_weekend_mode(weekend_days if weekend_days is not None else DEFAULT_WEEKEND_MODE)
    wk_set = weekend_mode_to_weekdays(weekend_days if weekend_days is not None else wk_mode)

    hmap = holidays_map if holidays_map is not None else get_cambodia_holidays_for_year(
        today_date.year, allow_network=allow_network
    )
    h_name, h_idx, h_total = _get_holiday_streak(today_date, hmap)

    if h_name:
        kind = "holiday"
    elif today_date.weekday() in wk_set:
        kind = "weekend"
    else:
        kind = "workday"

    next_h = find_next_official_holiday(today_date, holidays_map=hmap, allow_network=allow_network)

    return {
        "date_iso": today_date.isoformat(),
        "khmer_date": format_khmer_date(local_dt),
        "kind": kind,
        "is_day_off": kind in ("holiday", "weekend"),
        "holiday_name": h_name,
        "holiday_day_index": h_idx,
        "holiday_day_total": h_total,
        "weekend_mode": wk_mode,
        "next_holiday": next_h,
    }


def format_khmer_calendar_briefing(
    dt: Optional[Any] = None,
    weekend_days: Any = None,
    holidays_map: Optional[Dict[str, str]] = None,
    allow_network: bool = True,
) -> str:
    """
    Formats the concise, clean `📅 ប្រតិទិនថ្ងៃនេះ` block appended to the 7:00 AM morning message
    and displayed by `/today`:
    - Case 1 (Official Holiday): `🎉 ស្ថានភាព៖ ឈប់សម្រាក! (ថ្ងៃឈប់សម្រាកផ្លូវការ)` + `🎊 ពិធីបុណ្យ៖ ...`
    - Case 2 (Weekend):          `🛋️ ស្ថានភាព៖ ឈប់សម្រាកចុងសប្ដាហ៍!`
    - Case 3 (Workday):          `💼 ស្ថានភាព៖ ថ្ងៃធ្វើការធម្មតា`
    - Plus 1 countdown line for the next upcoming official Cambodia holiday.
    """
    st = get_day_calendar_status(
        dt=dt,
        weekend_days=weekend_days,
        holidays_map=holidays_map,
        allow_network=allow_network,
    )
    lines: List[str] = [f"📅 ប្រតិទិនថ្ងៃនេះ៖ {st['khmer_date']}"]

    if st["kind"] == "holiday":
        lines.append("🎉 ស្ថានភាព៖ ឈប់សម្រាក! (ថ្ងៃឈប់សម្រាកផ្លូវការ)")
        h_label = st["holiday_name"]
        if st["holiday_day_total"] > 1:
            day_i_kh = to_khmer_digits(st["holiday_day_index"])
            day_t_kh = to_khmer_digits(st["holiday_day_total"])
            h_label = f"{h_label} (ថ្ងៃទី {day_i_kh}/{day_t_kh})"
        lines.append(f"🎊 ពិធីបុណ្យ៖ {h_label}")
    elif st["kind"] == "weekend":
        lines.append("🛋️ ស្ថានភាព៖ ឈប់សម្រាកចុងសប្ដាហ៍!")
    else:
        lines.append("💼 ស្ថានភាព៖ ថ្ងៃធ្វើការធម្មតា")

    nh = st.get("next_holiday")
    if isinstance(nh, dict) and nh.get("name"):
        days_left = int(nh.get("days_left") or 0)
        if days_left == 1:
            lines.append(f"🎉 ស្អែកឈប់សម្រាក៖ {nh['name']}!")
        elif days_left > 1:
            lines.append(
                f"⏳ ថ្ងៃឈប់បន្ទាប់៖ នៅសល់ {days_left} ថ្ងៃទៀត — {nh['name']} ({nh['short_date_kh']})"
            )

    return _nfc("\n".join(lines))


def build_morning_greeting_base(
    day_status: Optional[Dict[str, Any]] = None,
    language: str = "km",
) -> str:
    """
    Produces a lively, day-aware morning greeting matching holiday / weekend / workday tone:
    - Holiday: playful «ថ្ងៃនេះឈប់សម្រាក... ដេកលេងបន្តិចទៀតក៏បានដែរ!»
    - Weekend: playful «ថ្ងៃនេះឈប់សម្រាកចុងសប្ដាហ៍ ដេកលេងបន្តិចទៀតក៏បានដែរ!»
    - Workday: classic wake-up-for-work caring partner greeting!
    """
    st = day_status or {}
    kind = str(st.get("kind") or "workday")
    h_name = str(st.get("holiday_name") or "").strip()

    if language == "en":
        if kind == "holiday":
            return (
                f"Good morning ❤️ Today is an official public holiday ({h_name})! "
                "You can sleep in a little longer today — hope you slept well last night!"
            )
        if kind == "weekend":
            return (
                "Good morning ❤️ It's the weekend! You can sleep in a bit longer and relax today — "
                "hope you had a restful night!"
            )
        return "Good morning ❤️ Time to wake up for work! It's bright already — hope you slept well last night."

    if kind == "holiday":
        if h_name:
            return (
                f"អរុណសួស្ដី ❤️ ថ្ងៃនេះឈប់សម្រាកផ្លូវការ ({h_name}) ដេកលេងបន្តិចទៀតក៏បានដែរ មិនបាច់ប្រញាប់ទេ! "
                "តើគេងលក់ស្រួលទេយប់មិញ?"
            )
        return "អរុណសួស្ដី ❤️ ថ្ងៃនេះឈប់សម្រាក ដេកលេងបន្តិចទៀតក៏បានដែរ មិនបាច់ប្រញាប់ទេ! តើគេងលក់ស្រួលទេយប់មិញ?"

    if kind == "weekend":
        return (
            "អរុណសួស្ដី ❤️ ថ្ងៃនេះឈប់សម្រាកចុងសប្ដាហ៍ ដេកលេងបន្តិចទៀតក៏បានដែរ មិនបាច់ប្រញាប់ទៅធ្វើការទេ! "
            "តើគេងលក់ស្រួលទេយប់មិញ?"
        )

    return "អរុណសួស្ដី ❤️ ក្រោកឡើងណា៎ មេឃភ្លឺហើយ នៅគេងដល់ណាទៀតហ្នឹង? ប្រញាប់ងើបទៅធ្វើការណា៎ តើគេងលក់ស្រួលទេយប់មិញ?"


def format_remaining_holidays_list(
    dt: Optional[Any] = None,
    year: Optional[int] = None,
    holidays_map: Optional[Dict[str, str]] = None,
    allow_network: bool = True,
) -> str:
    """
    Formats the remaining official Cambodia public holidays for the current year (or full list
    when a specific `year` is requested), grouping multi-day festivals neatly into single lines.
    """
    local_dt = get_cambodia_now(dt)
    today_date = local_dt.date()
    target_year = int(year) if year is not None else today_date.year
    show_all = (year is not None and target_year != today_date.year)

    hmap = holidays_map if holidays_map is not None else get_cambodia_holidays_for_year(
        target_year, allow_network=allow_network
    )

    # Group consecutive dates sharing the same holiday name
    entries: List[Tuple[datetime.date, datetime.date, str]] = []
    for iso_k in sorted(hmap.keys()):
        if not iso_k.startswith(f"{target_year:04d}-"):
            continue
        try:
            d_obj = datetime.date.fromisoformat(iso_k)
        except ValueError:
            continue
        name = hmap[iso_k]
        if entries and entries[-1][2] == name and (d_obj - entries[-1][1]).days == 1:
            entries[-1] = (entries[-1][0], d_obj, name)
        else:
            entries.append((d_obj, d_obj, name))

    if not show_all:
        filtered = [e for e in entries if e[1] >= today_date]
    else:
        filtered = entries

    yr_kh = to_khmer_digits(target_year)
    if not filtered:
        return _nfc(
            f"🗓️ <b>ថ្ងៃឈប់សម្រាកផ្លូវការកម្ពុជា ឆ្នាំ{yr_kh}</b>\n\n"
            "មិនមានថ្ងៃឈប់សម្រាកនៅសល់ក្នុងឆ្នាំនេះទេ។ វាយ <code>/holidays "
            f"{target_year + 1}</code> ដើម្បីមើលឆ្នាំក្រោយ!"
        )

    header = (
        f"🗓️ <b>បញ្ជីថ្ងៃឈប់សម្រាកផ្លូវការកម្ពុជា ឆ្នាំ{yr_kh}</b>"
        if show_all
        else f"🗓️ <b>ថ្ងៃឈប់សម្រាកផ្លូវការកម្ពុជាដែលនៅសល់ ឆ្នាំ{yr_kh}</b>"
    )
    lines: List[str] = [header, ""]
    total_days = 0
    for s_d, e_d, h_name in filtered:
        span = (e_d - s_d).days + 1
        total_days += span
        if s_d == e_d:
            date_lbl = format_khmer_short_date(s_d)
        elif s_d.month == e_d.month:
            date_lbl = f"ទី{to_khmer_digits(f'{s_d.day:02d}')}–{to_khmer_digits(f'{e_d.day:02d}')} ខែ{KHMER_MONTHS[s_d.month]}"
        else:
            date_lbl = f"{format_khmer_short_date(s_d)} – {format_khmer_short_date(e_d)}"

        suffix = ""
        if s_d <= today_date <= e_d:
            suffix = " ✨ <i>(ថ្ងៃនេះ!)</i>"
        elif span > 1:
            suffix = f" ({to_khmer_digits(span)} ថ្ងៃ)"
        lines.append(f"• <b>{date_lbl}</b> — {html.escape(h_name, quote=False)}{suffix}")

    lines.append("")
    lines.append(f"📌 <i>សរុប៖ {len(filtered)} ពិធីបុណ្យ ({total_days} ថ្ងៃ)</i>")
    return _nfc("\n".join(lines))


# ---------------------------------------------------------------------------
# Inline Keyboards & Telegram Command / Callback Handlers
# ---------------------------------------------------------------------------

def build_weekend_keyboard(current_mode: str = DEFAULT_WEEKEND_MODE) -> Dict[str, Any]:
    """Builds the 2-button Inline Keyboard for `/weekend` preference selection."""
    norm = normalize_weekend_mode(current_mode)
    sun_lbl = "☀️ ឈប់តែថ្ងៃអាទិត្យ ✅" if norm == "sun" else "☀️ ឈប់តែថ្ងៃអាទិត្យ"
    both_lbl = "🛋️ ឈប់ថ្ងៃសៅរ៍ និងអាទិត្យ ✅" if norm == "sat,sun" else "🛋️ ឈប់ថ្ងៃសៅរ៍ និងអាទិត្យ"
    return {
        "inline_keyboard": [
            [{"text": sun_lbl, "callback_data": f"{KHCAL_CALLBACK_PREFIX}wk:sun"}],
            [{"text": both_lbl, "callback_data": f"{KHCAL_CALLBACK_PREFIX}wk:sat_sun"}],
        ]
    }


def build_today_quick_keyboard() -> Dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "🗓️ ថ្ងៃឈប់ឆ្នាំនេះ", "callback_data": f"{KHCAL_CALLBACK_PREFIX}holidays"},
                {"text": "⚙️ ថ្ងៃឈប់ចុងសប្ដាហ៍", "callback_data": f"{KHCAL_CALLBACK_PREFIX}open_wk"},
            ]
        ]
    }


def _weekend_mode_kh_label(mode: str) -> str:
    return "ឈប់ថ្ងៃសៅរ៍ និងអាទិត្យ" if normalize_weekend_mode(mode) == "sat,sun" else "ឈប់តែថ្ងៃអាទិត្យ"


def handle_today_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int] = None,
    dt: Optional[Any] = None,
    allow_network: bool = True,
) -> bool:
    """Handles `/today` and `/calendar`: previews today's Cambodia calendar & holiday briefing."""
    wk_mode = get_user_weekend_mode(chat_id)
    st = get_day_calendar_status(dt=dt, weekend_days=wk_mode, allow_network=allow_network)
    greeting = build_morning_greeting_base(st, language="km")
    briefing = format_khmer_calendar_briefing(dt=dt, weekend_days=wk_mode, allow_network=allow_network)
    wk_lbl = _weekend_mode_kh_label(wk_mode)

    msg = (
        f"{html.escape(greeting, quote=False)}\n\n"
        f"{html.escape(briefing, quote=False)}\n\n"
        f"⚙️ <i>ថ្ងៃឈប់ចុងសប្ដាហ៍របស់អ្នក៖ {wk_lbl} (ប្ដូរតាម /weekend)</i>"
    )
    bot.send_message(
        chat_id,
        msg,
        reply_to_message_id=message_id,
        reply_markup=build_today_quick_keyboard(),
        parse_mode="HTML",
    )
    return True


def handle_holidays_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int] = None,
    raw_text: str = "",
    dt: Optional[Any] = None,
    allow_network: bool = True,
) -> bool:
    """Handles `/holidays [year]`: shows remaining official Cambodia public holidays."""
    req_year: Optional[int] = None
    m_yr = re.search(r"\b(20\d{2})\b", str(raw_text or ""))
    if m_yr:
        req_year = int(m_yr.group(1))
    text_out = format_remaining_holidays_list(dt=dt, year=req_year, allow_network=allow_network)
    bot.send_message(
        chat_id,
        text_out,
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )
    return True


def handle_weekend_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int] = None,
) -> bool:
    """Handles `/weekend`: lets the user toggle between Sunday-only and Sat-Sun weekends."""
    cur_mode = get_user_weekend_mode(chat_id)
    cur_lbl = _weekend_mode_kh_label(cur_mode)
    msg = (
        "⚙️ <b>កំណត់ថ្ងៃឈប់សម្រាកចុងសប្ដាហ៍ផ្ទាល់ខ្លួន</b>\n\n"
        f"📌 ការកំណត់បច្ចុប្បន្ន៖ <b>{cur_lbl}</b>\n"
        "👇 <i>សូមជ្រើសរើសថ្ងៃឈប់ចុងសប្ដាហ៍របស់អ្នកសម្រាប់សាររំលឹកម៉ោង 7:00 AM និង /today៖</i>"
    )
    bot.send_message(
        chat_id,
        msg,
        reply_to_message_id=message_id,
        reply_markup=build_weekend_keyboard(cur_mode),
        parse_mode="HTML",
    )
    return True


def dispatch_calendar_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
) -> bool:
    """Unified command router for `/today`, `/calendar`, `/holidays`, `/weekend`."""
    tok = (raw_text or "").strip().split()[0].lower().split("@", 1)[0] if (raw_text or "").strip() else ""
    if tok in ("/today", "/calendar"):
        return handle_today_command(bot, chat_id=chat_id, message_id=message_id)
    if tok == "/holidays":
        return handle_holidays_command(bot, chat_id=chat_id, message_id=message_id, raw_text=raw_text)
    if tok == "/weekend":
        return handle_weekend_command(bot, chat_id=chat_id, message_id=message_id)
    return False


def handle_calendar_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
) -> bool:
    """Handles `khcal:` inline callbacks (`khcal:wk:sun`, `khcal:wk:sat_sun`, `khcal:holidays`, `khcal:open_wk`)."""
    raw = str(data or "").strip()
    if not raw.startswith(KHCAL_CALLBACK_PREFIX):
        return False

    action = raw[len(KHCAL_CALLBACK_PREFIX):]
    if action in ("wk:sun", "wk:sat_sun"):
        target_mode = "sat,sun" if action == "wk:sat_sun" else "sun"
        saved = set_user_weekend_mode(chat_id, target_mode)
        lbl = _weekend_mode_kh_label(saved)
        if hasattr(bot, "answer_callback_query"):
            try:
                bot.answer_callback_query(cq_id, f"✅ បានកំណត់៖ {lbl}")
            except Exception:
                pass

        briefing = format_khmer_calendar_briefing(weekend_days=saved)
        updated_txt = (
            "✅ <b>បានរក្សាទុកការកំណត់ថ្ងៃឈប់ចុងសប្ដាហ៍រួចរាល់!</b>\n"
            f"📌 ការកំណត់បច្ចុប្បន្ន៖ <b>{lbl}</b>\n\n"
            f"{html.escape(briefing, quote=False)}"
        )
        edited = False
        if message_id and hasattr(bot, "edit_message_text"):
            try:
                edited = bool(
                    bot.edit_message_text(
                        chat_id,
                        message_id,
                        updated_txt,
                        reply_markup=build_weekend_keyboard(saved),
                        parse_mode="HTML",
                    )
                )
            except Exception:
                edited = False
        if not edited:
            bot.send_message(
                chat_id,
                updated_txt,
                reply_markup=build_weekend_keyboard(saved),
                parse_mode="HTML",
            )
        return True

    if hasattr(bot, "answer_callback_query"):
        try:
            bot.answer_callback_query(cq_id)
        except Exception:
            pass

    if action == "open_wk":
        return handle_weekend_command(bot, chat_id=chat_id, message_id=None)
    if action == "holidays":
        return handle_holidays_command(bot, chat_id=chat_id, message_id=None)
    return True

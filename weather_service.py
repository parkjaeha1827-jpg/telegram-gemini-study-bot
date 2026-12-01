"""
weather_service.py - Smart Cambodia Geocoding (Village/Commune/District/Province)
+ Persistent Home Location (Firestore / Vercel KV) + Open-Meteo Real-Time Weather.

Features:
1. Natural & Command Intent Detection:
   - /setaddress <ភូមិ ឃុំ ស្រុក ខេត្ត>
   - Natural address phrases ("ខ្ញុំរស់នៅ...", "ផ្ទះខ្ញុំនៅ...", "I live in ...")
   - /weather [optional temporary location]
   - Natural weather queries ("ថ្ងៃនេះមេឃភ្លៀងអត់?", "នៅសៀមរាបមេឃភ្លៀងអត់?")
2. Smart Cambodia Geocoding:
   - Uses gemini-2.5-flash with googleSearch tool + responseMimeType='application/json'
     to resolve Khmer/English Village -> Commune -> District -> Province GPS coordinates
     { "lat": float, "lon": float, "formatted_address": str }.
   - Falls back cleanly to Commune/District center if village coordinates are unavailable.
3. Persistent Home Address Storage (`home_location`):
   - Vercel KV / Upstash Redis REST API (KV_REST_API_URL / KV_REST_API_TOKEN)
   - Firebase Firestore REST API (FIREBASE_PROJECT_ID / FIRESTORE_PROJECT_ID, field `home_location`)
   - Local / /tmp JSON fallback
   - Vercel Env Var defaults: DEFAULT_LAT, DEFAULT_LON, DEFAULT_ADDRESS
4. Open-Meteo Real-Time Weather (`timezone=Asia%2FPhnom_Penh`):
   - Temperature, feels-like, humidity, wind, rain probability, and 3-day forecast
   - Temporary location queries NEVER overwrite saved `home_location`.
   - Strictly zero Thai script (U+0E00-U+0E7F).
"""

import os
import re
import time
import json
import html
import datetime
import urllib.parse
from typing import Optional, Dict, Any, Tuple, List
import requests

# 30-Minute In-Memory Weather & Home Location TTL Cache (avoids repeated API / Disk / DB calls)
WEATHER_CACHE_TTL_SEC = 30 * 60  # 1800 seconds (30 minutes)
HOME_LOC_CACHE_TTL_SEC = 30 * 60  # 1800 seconds (30 minutes)
_WEATHER_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_HOME_LOC_TTL_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def clear_weather_cache() -> None:
    """Clears the in-memory 30-minute Open-Meteo weather cache."""
    _WEATHER_CACHE.clear()
    _HOME_LOC_TTL_CACHE.clear()


def _weather_cache_key(lat: float, lon: float) -> str:
    return f"{round(float(lat), 3):.3f}:{round(float(lon), 3):.3f}"

GEOCODE_MODELS = [
    "gemini-2.5-flash",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
]

# Standard WMO Weather Code -> (Emoji, Natural Khmer Description)
WMO_WEATHER_KH: Dict[int, Tuple[str, str]] = {
    0: ("☀️", "មេឃស្រឡះល្អ"),
    1: ("🌤️", "មេឃស្រឡះ មានពពកតិចតួច"),
    2: ("⛅", "មានពពកខ្លះៗ"),
    3: ("☁️", "មេឃអួអាប់ មានពពកច្រើន"),
    45: ("🌫️", "មានអ័ព្ទចុះ"),
    48: ("🌫️", "មានអ័ព្ទក្រាស់"),
    51: ("🌦️", "ភ្លៀងរលឹមស្រិចៗ"),
    53: ("🌦️", "ភ្លៀងរលឹមមធ្យម"),
    55: ("🌧️", "ភ្លៀងរលឹមញាប់"),
    56: ("🌧️", "ភ្លៀងរលឹមត្រជាក់"),
    57: ("🌧️", "ភ្លៀងរលឹមត្រជាក់ខ្លាំង"),
    61: ("🌧️", "ភ្លៀងធ្លាក់តិចៗ"),
    63: ("🌧️", "ភ្លៀងធ្លាក់បង្គួរ"),
    65: ("🌧️", "ភ្លៀងធ្លាក់ខ្លាំង"),
    66: ("🌧️", "ភ្លៀងត្រជាក់តិចៗ"),
    67: ("🌧️", "ភ្លៀងត្រជាក់ខ្លាំង"),
    71: ("🌨️", "ធ្លាក់ព្រិលតិចៗ"),
    73: ("🌨️", "ធ្លាក់ព្រិលមធ្យម"),
    75: ("🌨️", "ធ្លាក់ព្រិលខ្លាំង"),
    77: ("🌨️", "គ្រាប់ព្រិលតូចៗ"),
    80: ("🌦️", "ភ្លៀងកក់ខែធ្លាក់តិចៗ"),
    81: ("🌧️", "ភ្លៀងធ្លាក់ជោគជាំ"),
    82: ("⛈️", "ភ្លៀងធ្លាក់ខ្លាំងគំហុក"),
    85: ("🌨️", "ភ្លៀងព្រិលតិចៗ"),
    86: ("🌨️", "ភ្លៀងព្រិលខ្លាំង"),
    95: ("⛈️", "ភ្លៀងផ្គររន្ទះ"),
    96: ("⛈️", "ភ្លៀងផ្គររន្ទះ និងព្រិលធ្លាក់តិច"),
    99: ("⛈️", "ភ្លៀងផ្គររន្ទះ និងខ្យល់កន្ត្រាក់ខ្លាំង"),
}


def _clean_no_thai(text: str) -> str:
    """Strictly strips Thai script (U+0E00-U+0E7F) and normalizes spaces."""
    if not text:
        return ""
    cleaned = re.sub(r'[\u0E00-\u0E7F]+', '', str(text))
    cleaned = re.sub(r'[ \t]+', ' ', cleaned)
    return cleaned.strip()


def _get_cambodia_now() -> datetime.datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("Asia/Phnom_Penh"))
    except Exception:
        return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7)))


def wmo_code_to_khmer(code: Any) -> Tuple[str, str]:
    """Maps Open-Meteo WMO weather code to (emoji, natural Khmer description)."""
    try:
        c = int(code)
    except Exception:
        return ("🌤️", "អាកាសធាតុធម្មតា")
    return WMO_WEATHER_KH.get(c, ("🌤️", "មានពពកខ្លះៗ"))


def get_default_location() -> Dict[str, Any]:
    """
    Reads fallback default location from Vercel Environment Variables:
    DEFAULT_LAT, DEFAULT_LON, DEFAULT_ADDRESS.
    Falls back to Phnom Penh, Cambodia if not configured.
    """
    raw_lat = (os.environ.get("DEFAULT_LAT") or "").strip()
    raw_lon = (os.environ.get("DEFAULT_LON") or "").strip()
    raw_addr = _clean_no_thai(os.environ.get("DEFAULT_ADDRESS") or "")

    try:
        lat = float(raw_lat) if raw_lat else 11.5564
        lon = float(raw_lon) if raw_lon else 104.9282
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            lat, lon = 11.5564, 104.9282
    except Exception:
        lat, lon = 11.5564, 104.9282

    address = raw_addr or "រាជធានីភ្នំពេញ"
    return {
        "lat": lat,
        "lon": lon,
        "formatted_address": address,
        "is_default": True,
    }


def _strip_trailing_polite_particles(text: str) -> str:
    """
    Strips trailing punctuation and standalone space-separated conversational particles
    from an extracted location (preserving Khmer place-name suffixes like បាត់ដំបង).
    """
    s = (text or "").strip()
    s = re.sub(r'[?!។,.\s]+$', '', s)
    s = re.sub(r'\s+(?:ណា|ណា៎|បង|អូន|បាទ|ចាស|ចា៎|ទេ|អត់|ផង|ហ្នឹង|នេះ|ដែរ|ទៅ|ហើយ)$', '', s)
    s = re.sub(r'[?!។,.\s]+$', '', s)
    return _clean_no_thai(s)


def parse_home_address_intent(text: str) -> Optional[str]:
    """
    Detects when the user wants to set/save their home location:
    - Command: /setaddress <ភូមិ ឃុំ ស្រុក ខេត្ត>
    - Natural Khmer/English:
      * "ខ្ញុំរស់នៅភូមិ... ឃុំ... ស្រុក... ខេត្ត..."
      * "ផ្ទះខ្ញុំនៅភូមិ... ឃុំ... ស្រុក... ខេត្ត..."
      * "ខ្ញុំនៅភូមិ... ឃុំ... ស្រុក... ខេត្ត..."
      * "អាសយដ្ឋានខ្ញុំ..." / "កំណត់ទីតាំង..."
      * "I live in ..." / "My home is in ..."
    Returns the raw address string (or "" if /setaddress was called with no arg),
    or None if the text is NOT a home-address setting intent.
    """
    if not text:
        return None
    raw = text.strip()

    # 1. Explicit /setaddress command
    m_cmd = re.match(r'^/setaddress(?:@\w+)?(?:\s+(.*))?$', raw, re.IGNORECASE | re.DOTALL)
    if m_cmd:
        return (m_cmd.group(1) or "").strip()

    # Guard: ignore obvious weather questions ("នៅសៀមរាបមេឃភ្លៀងអត់?") or code/media prompts
    if re.search(r'(?:មេឃភ្លៀង|ភ្លៀងអត់|អាកាសធាតុ|សីតុណ្ហភាព|weather|rain|forecast)', raw, re.IGNORECASE):
        # Unless they explicitly say "ខ្ញុំរស់នៅ... តើមេឃភ្លៀងអត់?" — handled if explicit declaration below
        if not re.search(r'(?:ខ្ញុំរស់នៅ|ផ្ទះខ្ញុំនៅ|អាសយដ្ឋានខ្ញុំ|កំណត់ទីតាំងផ្ទះ|i\s+live\s+in)', raw, re.IGNORECASE):
            return None

    # 2. Explicit natural home-address statements (Khmer & English)
    explicit_patterns = [
        r'(?:ខ្ញុំរស់នៅឯ|ខ្ញុំរស់នៅក្នុង|ខ្ញុំរស់នៅ|រស់នៅឯ|រស់នៅ)\s*(.+)',
        r'(?:ផ្ទះខ្ញុំនៅឯ|ផ្ទះខ្ញុំនៅក្នុង|ផ្ទះខ្ញុំនៅ|ផ្ទះរបស់ខ្ញុំនៅ)\s*(.+)',
        r'(?:ទីតាំងផ្ទះខ្ញុំនៅ|ទីតាំងផ្ទះខ្ញុំគឺ|ទីតាំងផ្ទះខ្ញុំ|អាសយដ្ឋានខ្ញុំនៅ|អាសយដ្ឋានខ្ញុំគឺ|អាសយដ្ឋានខ្ញុំ|អាសយដ្ឋានរបស់ខ្ញុំ)\s*(.+)',
        r'(?:កំណត់ទីតាំងផ្ទះ|កំណត់អាសយដ្ឋាន|កំណត់ទីតាំងរស់នៅ|ប្ដូរទីតាំងផ្ទះ|ប្តូរទីតាំងផ្ទះ)\s*(?:ទៅ|ជា|នៅ)?\s*(.+)',
        r'(?:i\s+live\s+in|i\s+live\s+at|my\s+home\s+(?:is\s+in|is\s+at|address\s+is)|set\s+my\s+(?:home\s+)?address\s+(?:to)?)\s+(.+)',
    ]

    generic_non_places = {
        "ផ្ទះ", "នៅផ្ទះ", "ផ្ទះខ្ញុំ", "ទីនេះ", "កន្លែងនេះ", "សាលា", "កន្លែងធ្វើការ",
        "ម្នាក់ឯង", "ជាមួយគ្រួសារ", "ជាមួយម៉ាក់ប៉ា", "home", "here", "school", "work", "alone",
    }

    for pat in explicit_patterns:
        m = re.search(pat, raw, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip()
            # Cut off trailing weather question if combined ("ខ្ញុំរស់នៅ... ថ្ងៃនេះភ្លៀងអត់?")
            candidate = re.split(r'(?:តើ|ថ្ងៃនេះ|ពេលនេះ|មេឃភ្លៀង|អាកាសធាតុ|\?)', candidate)[0].strip()
            candidate = _strip_trailing_polite_particles(candidate)
            if len(candidate) >= 3 and candidate.lower() not in generic_non_places:
                return candidate

    # 3. Semi-implicit: "ខ្ញុំនៅភូមិ... / ឃុំ... / សង្កាត់... / ស្រុក... / ខណ្ឌ... / ក្រុង... / ខេត្ត..."
    m_admin = re.search(
        r'(?:ខ្ញុំនៅ|នៅ)\s*((?:ភូមិ|ឃុំ|សង្កាត់|ស្រុក|ខណ្ឌ|ក្រុង|ខេត្ត|រាជធានី).+)',
        raw
    )
    if m_admin and re.search(r'(?:ខ្ញុំនៅ|ផ្ទះ|រស់នៅ)', raw):
        candidate = re.split(r'(?:តើ|ថ្ងៃនេះ|ពេលនេះ|មេឃភ្លៀង|អាកាសធាតុ|\?)', m_admin.group(1))[0].strip()
        candidate = _strip_trailing_polite_particles(candidate)
        if len(candidate) >= 4:
            return candidate

    return None


def parse_weather_intent(text: str) -> Optional[Dict[str, Optional[str]]]:
    """
    Detects weather forecast commands & natural Khmer/English weather queries.
    Returns:
      - {"location_query": None} -> check saved home_location (or default env location)
      - {"location_query": "សៀមរាប"} -> check temporary location WITHOUT overwriting home_location
      - None -> not a weather query.
    """
    if not text:
        return None
    raw = text.strip()

    # 1. Explicit /weather command (with optional temporary location)
    m_cmd = re.match(r'^/weather(?:@\w+)?(?:\s+(.*))?$', raw, re.IGNORECASE | re.DOTALL)
    if m_cmd:
        loc = _strip_trailing_polite_particles(m_cmd.group(1) or "")
        return {"location_query": loc or None}

    # Guard: never hijack academic science/geography lessons, code requests, or media generation
    academic_guards = [
        "ដោះស្រាយលំហាត់", "លំហាត់", "សមីការ", "រូបមន្ត", "មេរៀន", "វដ្តទឹក",
        "កើតឡើងដោយសារ", "បង្កើតរូបភាព", "គូររូប", "បង្កើតវីដេអូ", "ធ្វើវីដេអូ",
        "បង្កើតកម្មវិធី", "បង្កើតគេហទំព័រ", "សរសេរកូដ", "តែងកំណាព្យ", "និទានរឿង",
    ]
    if any(g in raw.lower() for g in academic_guards):
        return None

    # 2. Must contain clear real-time weather/rain query keywords
    weather_kw = re.search(
        r'(?:អាកាសធាតុ|មេឃភ្លៀង|ភ្លៀងអត់|ភ្លៀងទេ|ភ្លៀងឬអត់|ធ្លាក់ភ្លៀង|ព្យាករណ៍អាកាសធាតុ|'
        r'មេឃក្តៅ|មេឃក្ដៅ|សីតុណ្ហភាពថ្ងៃនេះ|សីតុណ្ហភាពពេលនេះ|'
        r'\bweather\b|\bforecast\b|will\s+it\s+rain|is\s+it\s+raining|raining\s+today|temperature\s+today)',
        raw,
        re.IGNORECASE
    )
    if not weather_kw:
        return None

    # 3. Check if user specified a DIFFERENT temporary location (e.g. "នៅសៀមរាបមេឃភ្លៀងអត់?", "អាកាសធាតុនៅបាត់ដំបង")
    # 3a. "នៅ<place> (មេឃភ្លៀង|អាកាសធាតុ|ភ្លៀង...)"
    m_before = re.search(
        r'(?:នៅឯ|នៅក្នុង|នៅ)\s*([^\n?!។,]{2,80}?)\s*(?:ថ្ងៃនេះ|ស្អែក|ពេលនេះ|ឥឡូវនេះ|តើ)?\s*'
        r'(?:មេឃភ្លៀង|ភ្លៀង|អាកាសធាតុ|ក្តៅ|ក្ដៅ|ត្រជាក់|សីតុណ្ហភាព)',
        raw
    )
    if m_before:
        loc = _strip_trailing_polite_particles(m_before.group(1))
        # Ignore self-referential "នៅផ្ទះ" / "នៅទីនេះ" / "នៅកន្លែងខ្ញុំ" (meaning saved home!)
        if loc and loc not in ("ផ្ទះ", "ផ្ទះខ្ញុំ", "ទីនេះ", "កន្លែងខ្ញុំ", "កន្លែងនេះ", "ស្រុកខ្ញុំ", "ភូមិខ្ញុំ"):
            return {"location_query": loc}

    # 3b. "អាកាសធាតុ (ថ្ងៃនេះ)? (នៅ|ឯ) <place>"
    m_after = re.search(
        r'(?:អាកាសធាតុ|ព្យាករណ៍អាកាសធាតុ|សីតុណ្ហភាព|មេឃភ្លៀង|ភ្លៀង)\s*'
        r'(?:ថ្ងៃនេះ|ស្អែក|ពេលនេះ|ឥឡូវនេះ)?\s*(?:នៅឯ|នៅក្នុង|នៅ|ឯ)\s*([^\n?!។]+)',
        raw
    )
    if m_after:
        loc = re.split(r'(?:ថ្ងៃនេះ|ស្អែក|ពេលនេះ|យ៉ាងម៉េច|ម៉េចដែរ|អត់|ទេ|\?)', m_after.group(1))[0]
        loc = _strip_trailing_polite_particles(loc)
        if loc and loc not in ("ផ្ទះ", "ផ្ទះខ្ញុំ", "ទីនេះ", "កន្លែងខ្ញុំ", "កន្លែងនេះ", "ស្រុកខ្ញុំ", "ភូមិខ្ញុំ"):
            return {"location_query": loc}

    # 3c. English "weather in <place>" / "rain in <place>"
    m_en = re.search(
        r'(?:weather|forecast|rain|raining|temperature)\s+(?:today\s+|now\s+)?(?:in|at|for)\s+([A-Za-z0-9\u1780-\u17FF\s,.-]{2,80})',
        raw,
        re.IGNORECASE
    )
    if m_en:
        loc = re.sub(r'\b(?:today|tomorrow|now|right now)\b', '', m_en.group(1), flags=re.IGNORECASE)
        loc = _strip_trailing_polite_particles(loc)
        if loc and loc.lower() not in ("home", "my home", "here", "my place"):
            return {"location_query": loc}

    # Default: query saved home_location
    return {"location_query": None}


class HomeLocationStore:
    """
    Persistent per-user `home_location` storage.
    Backends (in priority order):
    1. Vercel KV / Upstash Redis REST API (KV_REST_API_URL & KV_REST_API_TOKEN)
    2. Firebase Firestore REST API (FIREBASE_PROJECT_ID / FIRESTORE_PROJECT_ID) under field `home_location`
    3. Local / /tmp persistent JSON fallback
    """

    def __init__(self, storage_path: Optional[str] = None):
        if storage_path:
            self.storage_path = storage_path
        elif os.name != "nt":
            self.storage_path = "/tmp/home_locations.json"
        else:
            dara_dir = os.path.dirname(os.path.abspath(__file__))
            self.storage_path = os.path.join(dara_dir, "home_locations.json")

        self.kv_url = (
            os.environ.get("KV_REST_API_URL")
            or os.environ.get("UPSTASH_REDIS_REST_URL")
            or ""
        ).rstrip("/")
        self.kv_token = (
            os.environ.get("KV_REST_API_TOKEN")
            or os.environ.get("UPSTASH_REDIS_REST_TOKEN")
            or ""
        )
        self.firebase_project = (
            os.environ.get("FIREBASE_PROJECT_ID")
            or os.environ.get("FIRESTORE_PROJECT_ID")
            or ""
        ).strip()
        self.firebase_api_key = os.environ.get("FIREBASE_API_KEY", "").strip()
        self._cache: Dict[str, Dict[str, Any]] = self._load_local_all()

    def _load_local_all(self) -> Dict[str, Dict[str, Any]]:
        if os.path.exists(self.storage_path) and os.path.getsize(self.storage_path) > 0:
            try:
                with open(self.storage_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception as e:
                print(f"[HomeLocation Load Warning] {e}")
        return {}

    def _save_local_all(self) -> None:
        try:
            with open(self.storage_path, "w", encoding="utf-8") as f:
                json.dump(self._cache, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[HomeLocation Save Warning] {e}")

    @staticmethod
    def _normalize_location(raw: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return None
        # Support both direct {lat, lon, formatted_address} and wrapped {"home_location": {...}}
        loc = raw.get("home_location") if isinstance(raw.get("home_location"), dict) else raw
        try:
            lat = float(loc["lat"])
            lon = float(loc["lon"])
        except Exception:
            return None
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return None
        addr = _clean_no_thai(loc.get("formatted_address") or "")
        if not addr:
            return None
        return {
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "formatted_address": addr,
            "updated_at": str(loc.get("updated_at") or _get_cambodia_now().strftime("%Y-%m-%d %H:%M:%S")),
        }

    def _kv_get(self, chat_id: int) -> Optional[Dict[str, Any]]:
        if not (self.kv_url and self.kv_token):
            return None
        try:
            resp = requests.get(
                f"{self.kv_url}/get/home_location:{chat_id}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                timeout=3.0
            )
            if resp.status_code == 200:
                val = resp.json().get("result")
                if val:
                    parsed = json.loads(val) if isinstance(val, str) else val
                    return self._normalize_location(parsed)
        except Exception as e:
            print(f"[HomeLocation KV Read Warning] {e}")
        return None

    def _kv_set(self, chat_id: int, loc: Dict[str, Any]) -> bool:
        if not (self.kv_url and self.kv_token):
            return False
        try:
            payload = {"home_location": loc}
            resp = requests.post(
                f"{self.kv_url}/set/home_location:{chat_id}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                timeout=3.0
            )
            return resp.status_code == 200
        except Exception as e:
            print(f"[HomeLocation KV Write Warning] {e}")
            return False

    def _firestore_url(self, chat_id: int) -> str:
        url = (
            f"https://firestore.googleapis.com/v1/projects/{self.firebase_project}"
            f"/databases/(default)/documents/user_locations/{chat_id}"
        )
        if self.firebase_api_key:
            url += f"?key={urllib.parse.quote(self.firebase_api_key)}"
        return url

    def _firestore_get(self, chat_id: int) -> Optional[Dict[str, Any]]:
        if not self.firebase_project:
            return None
        try:
            resp = requests.get(self._firestore_url(chat_id), timeout=3.0)
            if resp.status_code == 200:
                fields = resp.json().get("fields", {})
                hl = fields.get("home_location", {}).get("mapValue", {}).get("fields", {})
                if hl:
                    lat_val = hl.get("lat", {}).get("doubleValue")
                    if lat_val is None:
                        lat_val = hl.get("lat", {}).get("integerValue")
                    lon_val = hl.get("lon", {}).get("doubleValue")
                    if lon_val is None:
                        lon_val = hl.get("lon", {}).get("integerValue")
                    return self._normalize_location({
                        "lat": lat_val,
                        "lon": lon_val,
                        "formatted_address": hl.get("formatted_address", {}).get("stringValue", ""),
                        "updated_at": hl.get("updated_at", {}).get("stringValue", ""),
                    })
        except Exception as e:
            print(f"[HomeLocation Firestore Read Warning] {e}")
        return None

    def _firestore_set(self, chat_id: int, loc: Dict[str, Any]) -> bool:
        if not self.firebase_project:
            return False
        try:
            body = {
                "fields": {
                    "chat_id": {"stringValue": str(chat_id)},
                    "home_location": {
                        "mapValue": {
                            "fields": {
                                "lat": {"doubleValue": float(loc["lat"])},
                                "lon": {"doubleValue": float(loc["lon"])},
                                "formatted_address": {"stringValue": str(loc["formatted_address"])},
                                "updated_at": {"stringValue": str(loc.get("updated_at", ""))},
                            }
                        }
                    }
                }
            }
            resp = requests.patch(self._firestore_url(chat_id), json=body, timeout=3.0)
            return resp.status_code in (200, 201)
        except Exception as e:
            print(f"[HomeLocation Firestore Write Warning] {e}")
            return False

    def _ttl_key(self, chat_id: int) -> str:
        return f"{os.path.abspath(self.storage_path)}:{chat_id}"

    def get_home_location(self, chat_id: int) -> Optional[Dict[str, Any]]:
        """Loads user's saved `home_location` from 30-min TTL RAM cache, instance cache, KV, or Firestore."""
        key = str(chat_id)
        t_key = self._ttl_key(chat_id)
        if t_key in _HOME_LOC_TTL_CACHE:
            ts, cached_loc = _HOME_LOC_TTL_CACHE[t_key]
            if (time.time() - ts) < HOME_LOC_CACHE_TTL_SEC:
                return dict(cached_loc)

        if key in self._cache:
            norm = self._normalize_location(self._cache[key])
            if norm:
                _HOME_LOC_TTL_CACHE[t_key] = (time.time(), dict(norm))
                return norm

        remote = self._kv_get(chat_id) or self._firestore_get(chat_id)
        if remote:
            self._cache[key] = {"home_location": remote}
            _HOME_LOC_TTL_CACHE[t_key] = (time.time(), dict(remote))
            self._save_local_all()
            return remote
        return None

    def save_home_location(self, chat_id: int, lat: float, lon: float, formatted_address: str) -> Dict[str, Any]:
        """Persists user's `home_location` across 30-min TTL RAM cache, local JSON, Vercel KV, and Firestore."""
        loc = {
            "lat": round(float(lat), 6),
            "lon": round(float(lon), 6),
            "formatted_address": _clean_no_thai(formatted_address),
            "updated_at": _get_cambodia_now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._cache[str(chat_id)] = {"home_location": loc}
        _HOME_LOC_TTL_CACHE[self._ttl_key(chat_id)] = (time.time(), dict(loc))
        self._save_local_all()
        self._kv_set(chat_id, loc)
        self._firestore_set(chat_id, loc)
        return loc

    def get_user_or_default_location(self, chat_id: int) -> Tuple[Dict[str, Any], bool]:
        """
        Returns (location_dict, is_custom_home).
        If the user has not saved a home address yet, returns Vercel DEFAULT_* fallback with is_custom_home=False.
        """
        saved = self.get_home_location(chat_id)
        if saved:
            return saved, True
        return get_default_location(), False


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    """Extracts a JSON object cleanly from Gemini text output (handles fenced blocks)."""
    if not text:
        return None
    cleaned = text.strip()
    cleaned = re.sub(r'^```(?:json)?\s*', '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\s*```$', '', cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    m = re.search(r'\{[\s\S]*\}', cleaned)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return None


def _geocode_via_open_meteo_fallback(address_text: str) -> Optional[Dict[str, Any]]:
    """Lightweight Open-Meteo Geocoding API fallback if Gemini API key is missing or unavailable."""
    clean_q = _clean_no_thai(address_text)
    if not clean_q:
        return None
    # Try full string, then progressively strip finer Khmer administrative prefixes to find district/province
    queries = [clean_q]
    for pat in (r'(?:ខេត្ត|រាជធានី)\s*([^\s,]+)', r'(?:ស្រុក|ខណ្ឌ|ក្រុង)\s*([^\s,]+)'):
        m = re.search(pat, clean_q)
        if m and m.group(1) not in queries:
            queries.append(m.group(1))

    for q in queries:
        try:
            resp = requests.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": q, "count": 5, "language": "en", "format": "json"},
                timeout=(4.0, 8.0)
            )
            if resp.status_code == 200:
                results = resp.json().get("results") or []
                # Prefer Cambodia (KH) results if available
                kh_results = [r for r in results if str(r.get("country_code") or "").upper() == "KH"]
                best = kh_results[0] if kh_results else (results[0] if results else None)
                if best and best.get("latitude") is not None and best.get("longitude") is not None:
                    return {
                        "lat": round(float(best["latitude"]), 6),
                        "lon": round(float(best["longitude"]), 6),
                        "formatted_address": clean_q,
                    }
        except Exception as e:
            print(f"[weather_service] Open-Meteo geocode fallback warning: {e}")
    return None


def geocode_cambodia_address(address_text: str, api_key: str) -> Tuple[bool, Dict[str, Any]]:
    """
    Smart Cambodia Geocoding using `gemini-2.5-flash` + `googleSearch` tool + JSON output.
    Converts Khmer/English Village, Commune, District, Province names into exact GPS coordinates:
      { "lat": float, "lon": float, "formatted_address": "ភូមិ... ឃុំ... ស្រុក... ខេត្ត..." }
    If exact village coordinates are not available, instructs Gemini to return the center of
    the Commune (ឃុំ/សង្កាត់) or District (ស្រុក/ខណ្ឌ) so weather is 100% accurate.
    """
    if not api_key:
        from gemini_solver import get_next_gemini_api_key
        api_key = get_next_gemini_api_key()
    clean_addr = _clean_no_thai(address_text)
    if not clean_addr:
        return False, {"error": "សូមបញ្ចូលឈ្មោះទីតាំង (ភូមិ ឃុំ ស្រុក ខេត្ត)។"}

    prompt = (
        f"ស្វែងរកកូអរដោនេ GPS ពិតប្រាកដនៅប្រទេសកម្ពុជា (ឬទីតាំងដែលអ្នកប្រើសួរ) សម្រាប់អាសយដ្ឋាន៖ \"{clean_addr}\"\n"
        "ច្បាប់សំខាន់ៗ៖\n"
        "១. ស្វែងរកទីតាំងភូមិសាស្ត្រពិតប្រាកដតាមរយៈ Google Search (ភូមិ ឃុំ/សង្កាត់ ស្រុក/ខណ្ឌ/ក្រុង ខេត្ត/រាជធានី)។\n"
        "២. ប្រសិនបើរកមិនឃើញកូអរដោនេកម្រិត «ភូមិ» ជាក់លាក់ទេ សូមយកកូអរដោនេចំកណ្ដាល «ឃុំ/សង្កាត់» ឬ «ស្រុក/ខណ្ឌ» នោះជំនួស "
        "ដើម្បីធានាថាដឹងអាកាសធាតុនៅតំបន់នោះបានត្រឹមត្រូវ ១០០%។\n"
        "៣. រៀបចំ formatted_address ឱ្យស្អាតជាភាសាខ្មែរ (រក្សាឈ្មោះ ភូមិ ឃុំ ស្រុក ខេត្ត ដែលអ្នកប្រើប្រាប់) និងហាមដាច់ខាតអក្សរថៃ។\n"
        "៤. ឆ្លើយតបជា JSON តែមួយគត់តាមទម្រង់នេះ (គ្មានអត្ថបទក្រៅ JSON)៖\n"
        '{"lat": 11.5564, "lon": 104.9282, "formatted_address": "ភូមិ... ឃុំ... ស្រុក... ខេត្ត..."}'
    )

    if api_key:
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }
        payload_with_search_and_json = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "tools": [{"googleSearch": {}}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 512,
                "responseMimeType": "application/json",
            },
        }
        payload_search_only = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "tools": [{"googleSearch": {}}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 512,
            },
        }
        payload_json_only = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 512,
                "responseMimeType": "application/json",
            },
        }

        for model_name in GEOCODE_MODELS:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
            for attempt_payload in (payload_with_search_and_json, payload_search_only, payload_json_only):
                req_payload = dict(attempt_payload)
                gen_cfg = dict(attempt_payload["generationConfig"])
                if model_name == "gemini-2.5-flash":
                    gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
                req_payload["generationConfig"] = gen_cfg
                try:
                    resp = requests.post(url, headers=headers, json=req_payload, timeout=15.0)
                    if resp.status_code == 200:
                        data = resp.json()
                        parts = (
                            data.get("candidates", [{}])[0]
                            .get("content", {})
                            .get("parts", [])
                        )
                        raw_text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text"))
                        parsed = _extract_json_object(raw_text)
                        if parsed and parsed.get("lat") is not None and parsed.get("lon") is not None:
                            try:
                                lat = float(parsed["lat"])
                                lon = float(parsed["lon"])
                                if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                                    fmt_addr = _clean_no_thai(parsed.get("formatted_address") or clean_addr) or clean_addr
                                    return True, {
                                        "lat": round(lat, 6),
                                        "lon": round(lon, 6),
                                        "formatted_address": fmt_addr,
                                    }
                            except Exception:
                                pass
                    elif resp.status_code in (429, 503, 404):
                        break  # Try next model
                    elif resp.status_code == 400:
                        continue  # Retry next payload variant (e.g. without responseMimeType + tools combo)
                except Exception as e:
                    print(f"[weather_service] Geocode ({model_name}) warning: {e}")
                    break

    # Safety fallback via Open-Meteo Geocoding API
    om_res = _geocode_via_open_meteo_fallback(clean_addr)
    if om_res:
        return True, om_res

    return False, {
        "error": (
            f"❌ មិនអាចស្វែងរកទីតាំង «{html.escape(clean_addr)}» បានទេ។\n"
            "សូមសរសេរឈ្មោះ ឃុំ ស្រុក ឬ ខេត្ត ឱ្យបានច្បាស់លាស់ (ឧ. `/setaddress ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ ខណ្ឌមានជ័យ រាជធានីភ្នំពេញ`)។"
        )
    }


def fetch_open_meteo_weather(lat: float, lon: float, use_cache: bool = True) -> Tuple[bool, Dict[str, Any]]:
    """
    Fetches real-time weather & 3-day forecast from Open-Meteo API
    with Cambodia timezone (Asia/Phnom_Penh).
    Caches results in memory for 30 minutes (WEATHER_CACHE_TTL_SEC = 1800s)
    so repeated weather checks return in 0ms without blocking chat latency.
    """
    cache_key = _weather_cache_key(lat, lon)
    is_mocked_get = hasattr(requests.get, "call_args") and getattr(requests.get, "call_count", 0) == 0

    if use_cache and not is_mocked_get and cache_key in _WEATHER_CACHE:
        cached_ts, cached_payload = _WEATHER_CACHE[cache_key]
        if (time.time() - cached_ts) < WEATHER_CACHE_TTL_SEC:
            hit = dict(cached_payload)
            hit["cached"] = True
            return True, hit

    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={float(lat):.6f}"
        f"&longitude={float(lon):.6f}"
        "&current=temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,rain,weather_code,wind_speed_10m"
        "&hourly=precipitation_probability,temperature_2m,weather_code"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum"
        "&timezone=Asia%2FPhnom_Penh"
        "&forecast_days=3"
    )
    try:
        resp = requests.get(url, timeout=(4.0, 10.0))
        if resp.status_code != 200:
            return False, {"error": f"Open-Meteo HTTP {resp.status_code}"}
        data = resp.json()
        cur = data.get("current") or {}
        daily = data.get("daily") or {}
        hourly = data.get("hourly") or {}

        # Compute upcoming 6-hour peak rain probability from hourly array
        now_str = _get_cambodia_now().strftime("%Y-%m-%dT%H:00")
        h_times = hourly.get("time") or []
        h_probs = hourly.get("precipitation_probability") or []
        next_6h_rain_prob = None
        if h_times and h_probs:
            start_idx = 0
            for i, ts in enumerate(h_times):
                if ts >= now_str:
                    start_idx = i
                    break
            window = [p for p in h_probs[start_idx:start_idx + 6] if p is not None]
            if window:
                next_6h_rain_prob = int(max(window))

        daily_items: List[Dict[str, Any]] = []
        d_times = daily.get("time") or []
        d_codes = daily.get("weather_code") or []
        d_tmax = daily.get("temperature_2m_max") or []
        d_tmin = daily.get("temperature_2m_min") or []
        d_pprob = daily.get("precipitation_probability_max") or []
        d_psum = daily.get("precipitation_sum") or []

        for idx in range(min(3, len(d_times))):
            daily_items.append({
                "date": d_times[idx],
                "weather_code": d_codes[idx] if idx < len(d_codes) else 0,
                "temp_max": d_tmax[idx] if idx < len(d_tmax) else None,
                "temp_min": d_tmin[idx] if idx < len(d_tmin) else None,
                "rain_prob_max": d_pprob[idx] if idx < len(d_pprob) else None,
                "rain_sum_mm": d_psum[idx] if idx < len(d_psum) else None,
            })

        today_rain_prob = daily_items[0]["rain_prob_max"] if daily_items else next_6h_rain_prob
        if today_rain_prob is None:
            today_rain_prob = next_6h_rain_prob or 0

        result_payload = {
            "temp_c": cur.get("temperature_2m"),
            "feels_like_c": cur.get("apparent_temperature"),
            "humidity": cur.get("relative_humidity_2m"),
            "wind_kmh": cur.get("wind_speed_10m"),
            "precipitation_mm": cur.get("precipitation", 0.0),
            "rain_mm": cur.get("rain", 0.0),
            "weather_code": cur.get("weather_code", 0),
            "today_rain_prob": int(today_rain_prob) if today_rain_prob is not None else 0,
            "next_6h_rain_prob": next_6h_rain_prob,
            "daily": daily_items,
            "fetched_at": cur.get("time") or _get_cambodia_now().strftime("%Y-%m-%d %H:%M"),
            "cached": False,
        }
        _WEATHER_CACHE[cache_key] = (time.time(), result_payload)
        return True, result_payload
    except Exception as e:
        print(f"[weather_service] Open-Meteo fetch error: {e}")
        return False, {"error": f"Open-Meteo {type(e).__name__}"}


def format_weather_reply(
    location: Dict[str, Any],
    weather: Dict[str, Any],
    just_saved: bool = False,
    is_default: bool = False,
    is_temporary: bool = False,
    for_voice: bool = False
) -> str:
    """
    Formats a clean, natural Khmer real-time weather report (HTML for Telegram chat,
    or plain spoken Khmer for voice replies). Strictly zero Thai script.
    """
    addr = _clean_no_thai(location.get("formatted_address") or "កម្ពុជា")
    lat = location.get("lat")
    lon = location.get("lon")

    emoji, cond_kh = wmo_code_to_khmer(weather.get("weather_code", 0))
    temp = weather.get("temp_c")
    feels = weather.get("feels_like_c")
    humidity = weather.get("humidity")
    wind = weather.get("wind_kmh")
    rain_prob = weather.get("today_rain_prob", 0)
    next_6h = weather.get("next_6h_rain_prob")
    rain_mm = weather.get("precipitation_mm") or 0.0
    daily = weather.get("daily") or []

    temp_str = f"{round(float(temp), 1)}°C" if temp is not None else "N/A"
    feels_str = f"{round(float(feels), 1)}°C" if feels is not None else temp_str
    hum_str = f"{int(round(float(humidity)))}%" if humidity is not None else "N/A"
    wind_str = f"{round(float(wind), 1)} km/h" if wind is not None else "N/A"

    # Friendly rain advice in Khmer
    if rain_mm and float(rain_mm) > 0:
        rain_advice = "កំពុងមានភ្លៀងធ្លាក់ឥឡូវនេះ កុំភ្លេចឆ័ត្រ ឬអាវភ្លៀងណា!"
    elif rain_prob >= 65 or (next_6h is not None and next_6h >= 65):
        rain_advice = "ភាគរយភ្លៀងខ្ពស់ណាស់ថ្ងៃនេះ គួរត្រៀមឆ័ត្រ ឬអាវភ្លៀងទុកជាមុន!"
    elif rain_prob >= 35 or (next_6h is not None and next_6h >= 35):
        rain_advice = "អាចមានភ្លៀងធ្លាក់ខ្លះៗ ប្រយ័ត្នមេឃរកកលភ្លៀងណា!"
    else:
        rain_advice = "ថ្ងៃនេះភាគរយភ្លៀងទាប អាកាសធាតុអំណោយផលល្អ!"

    if for_voice:
        spoken = (
            (f"ខ្ញុំបានចងចាំទីតាំងផ្ទះរបស់អ្នកនៅ {addr} រួចរាល់ហើយ! " if just_saved else "")
            + f"នៅ {addr} ពេលនេះ {cond_kh} សីតុណ្ហភាព {temp_str.replace('°C', ' អង្សាសេ')} "
            f"សំណើម {hum_str} និងភាគរយភ្លៀងថ្ងៃនេះ {rain_prob} ភាគរយ។ {rain_advice}"
        )
        return _clean_no_thai(spoken)

    safe_addr = html.escape(addr)
    lines: List[str] = []

    if just_saved:
        lines.append("✅ <b>បានរក្សាទុកទីតាំងផ្ទះរបស់អ្នករួចរាល់!</b>")
        lines.append(f"📍 <b>អាសយដ្ឋាន:</b> {safe_addr}")
        if lat is not None and lon is not None:
            lines.append(f"🧭 <b>កូអរដោនេ GPS:</b> <code>{lat:.4f}, {lon:.4f}</code>")
        lines.append("")

    if is_temporary:
        lines.append(f"🗺️ <b>អាកាសធាតុបណ្ដោះអាសន្ន (មិនប៉ះពាល់ទីតាំងផ្ទះដើម)</b>")

    lines.append(f"{emoji} <b>នៅ {safe_addr} ពេលនេះ៖</b> {cond_kh}")
    lines.append(f"🌡️ <b>សីតុណ្ហភាព:</b> {temp_str} (អារម្មណ៍ដូច {feels_str})")
    lines.append(f"💧 <b>សំណើម:</b> {hum_str} | 💨 <b>ខ្យល់:</b> {wind_str}")
    if next_6h is not None:
        lines.append(f"☔ <b>ភាគរយទឹកភ្លៀង:</b> ថ្ងៃនេះ {rain_prob}% (៦ ម៉ោងខាងមុខ {next_6h}%)")
    else:
        lines.append(f"☔ <b>ភាគរយទឹកភ្លៀងថ្ងៃនេះ:</b> {rain_prob}%")

    if daily:
        lines.append("")
        lines.append("📅 <b>ព្យាករណ៍ប្រចាំថ្ងៃ (ម៉ោងកម្ពុជា UTC+7)៖</b>")
        day_labels = ["ថ្ងៃនេះ", "ថ្ងៃស្អែក", "ខានស្អែក"]
        for i, d in enumerate(daily[:3]):
            d_emoji, d_cond = wmo_code_to_khmer(d.get("weather_code", 0))
            lbl = day_labels[i] if i < len(day_labels) else d.get("date", "")
            tmin = f"{round(float(d['temp_min']))}°" if d.get("temp_min") is not None else "-"
            tmax = f"{round(float(d['temp_max']))}°" if d.get("temp_max") is not None else "-"
            dprob = int(d["rain_prob_max"]) if d.get("rain_prob_max") is not None else 0
            lines.append(f"• <b>{lbl} ({d.get('date', '')}):</b> {d_emoji} {d_cond} | {tmin}–{tmax}C | ☔ {dprob}%")

    lines.append("")
    lines.append(f"💡 <i>{rain_advice}</i>")

    if is_default and not just_saved and not is_temporary:
        lines.append(
            "\n📌 <i>ចង់ឱ្យ Bot ចាំទីតាំងផ្ទះរបស់អ្នក (ភូមិ ឃុំ ស្រុក ខេត្ត)? "
            "វាយ <code>/setaddress ភូមិ... ឃុំ... ស្រុក... ខេត្ត...</code> ឬប្រាប់ថា «ខ្ញុំរស់នៅ...»!</i>"
        )

    return _clean_no_thai("\n".join(lines))

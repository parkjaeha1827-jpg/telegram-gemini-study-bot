"""
Proactive Daily Care & Scheduled Outreach Engine (All Active Users Edition)
File: proactive_service.py
Supports:
- Permanent auto-registration of every bot user (`chat_id`, `first_name`, `proactive_enabled`,
  `last_language`, `updated_at`) across Vercel KV / Upstash Redis, Firebase Firestore,
  Firebase Realtime Database (RTDB), and local JSON fallback.
- Broadcasts to ALL active users (`proactive_enabled != False`) combined with `OWNER_CHAT_ID`
  using a deduplicated Set so nobody receives duplicates.
- AI quota & speed optimization: generates ONE polished Gemini 2.5 Flash caring partner message
  per `(slot, language)` rather than calling Gemini separately per user.
- Safe Batch Broadcast: sends in batches of 20 users concurrently (`ThreadPoolExecutor` equivalent
  of `Promise.allSettled`), pauses 1000ms between batches to avoid Telegram 429 rate limits, and
  automatically sets `proactive_enabled = False` on `403 Forbidden` or `400 chat not found`.
- Full synchronization into `ChatMemory` (`chat_history`) per recipient so replies continue naturally.
"""

import os
import re
import json
import time
import datetime
import unicodedata
from concurrent.futures import ThreadPoolExecutor
import requests
from typing import Dict, Any, List, Optional, Tuple
from http_client import http_get, http_post, http_patch

TELEGRAM_API_BASE = "https://api.telegram.org"
_JSON_UTF8_HEADERS = {"Content-Type": "application/json; charset=utf-8"}

PROACTIVE_MESSAGES: Dict[str, str] = {
    "morning": "អរុណសួស្ដី ❤️ ក្រោកឡើងណា៎ មេឃភ្លឺហើយ នៅគេងដល់ណាទៀតហ្នឹង? តើគេងលក់ស្រួលទេយប់មិញ?",
    "lunch": (
        "សួស្ដីថ្ងៃត្រង់ ❤️ ហូបបាយហើយឬនៅ? បានម្ហូបអីហូបបាយដែរ? ថ្ងៃហ្នឹងម៉េចដែរ ហត់ទេការងារឬរៀនសូត្រ? "
        "ធ្វើដំណើរទៅណាមកណាដោយសុវត្ថិភាពណា!"
    ),
    "night": "រាត្រីសួស្ដី ❤️ ឆាប់គេងណា សុបិនល្អ កុំនៅយប់ជ្រៅពេកមិនល្អចំពោះសុខភាពទេ 💤",
}

PROACTIVE_MESSAGES_BY_LANG: Dict[str, Dict[str, str]] = {
    "km": PROACTIVE_MESSAGES,
    "en": {
        "morning": "Good morning ❤️ Time to wake up! It's bright already — hope you slept well last night.",
        "lunch": (
            "Have you eaten lunch yet? What did you eat today? How's work or studying going — are you tired? "
            "Please stay safe wherever you go ❤️"
        ),
        "night": "Good night ❤️ Go to sleep early now, sweet dreams, staying up too late isn't good for your health 💤",
    },
}

_FORBIDDEN_KM_ENGLISH_GREETINGS_RE = re.compile(
    r"\b(?:good\s+morning|good\s+afternoon|good\s+evening|good\s+night|wake\s+up\s+sleepyhead|still\s+in\s+bed)\b",
    re.IGNORECASE,
)

BOT_CAPABILITIES = [
    {
        "category": "system",
        "command": "/lang",
        "aliases": ["/language"],
        "short_desc": "កំណត់ភាសាសារស្វ័យប្រវត្តិ (ព្រឹក/ថ្ងៃ/យប់) និងភាសាលំនាំដើម (km / en)",
        "usage": "/lang [km|en]",
        "example": "/lang km",
        "menu_visible": True,
        "priority": 45,
    }
]


def _get_owner_ids_set() -> set:
    """Returns normalized string IDs from `OWNER_CHAT_ID`, `PC_OWNER_TELEGRAM_ID`, and default owner."""
    ids = {DEFAULT_OWNER_CHAT_ID}
    for env_name in ("OWNER_CHAT_ID", "PC_OWNER_TELEGRAM_ID"):
        raw = (os.getenv(env_name) or "").strip()
        for part in raw.split(","):
            val = part.strip()
            if val:
                ids.add(val)
    return ids


def _is_owner_id(chat_id: Any) -> bool:
    return str(chat_id or "").strip() in _get_owner_ids_set()


def resolve_user_greeting_language(
    chat_id: Any = None,
    rec: Optional[Dict[str, Any]] = None,
    tg_language_code: str = "",
) -> str:
    """
    Deterministic language precedence for scheduled morning/noon/night greetings (and `/lang`):
    1) Explicit user setting via `/lang km|en` (`rec["lang_override"]`)
    2) For Bot Owner (`OWNER_CHAT_ID` / `PC_OWNER_TELEGRAM_ID`): `OWNER_LANG` env if `km|en`
    3) Bot config `DEFAULT_LANG` env if `km|en`, else `"km"` (Khmer default)
    Never uses Telegram UI `from.language_code` or auto-flipped stale `last_language="en"`.
    """
    _ = tg_language_code  # Intentionally ignored: Bot/Config setting always wins over Telegram UI locale.
    d = rec if isinstance(rec, dict) else {}
    override = str(d.get("lang_override") or "").strip().lower()
    if override in ("km", "en"):
        return override
    if chat_id is not None and _is_owner_id(chat_id):
        owner_env_lang = (os.getenv("OWNER_LANG") or "").strip().lower()
        if owner_env_lang in ("km", "en"):
            return owner_env_lang
    default_env_lang = (os.getenv("DEFAULT_LANG") or "").strip().lower()
    if default_env_lang in ("km", "en"):
        return default_env_lang
    return "km"

VALID_PROACTIVE_SLOTS = ("morning", "lunch", "night")
DEFAULT_OWNER_CHAT_ID = "7490981151"
PROACTIVE_USERS_SET_KEY = "bot_proactive_users_v2"
USER_PROFILES_HASH_KEY = "bot_user_profiles_v2"
ACTIVE_CHAT_IDS_KEY = PROACTIVE_USERS_SET_KEY
PROACTIVE_LAST_PING_KEY = "proactive_last_ping"
DEFAULT_BATCH_SIZE = 20
DEFAULT_BATCH_DELAY_SEC = 1.0

# Warm container caches so incoming messages never block on proactive registration
AUTOCHAT_CACHE_TTL_SEC = 1800
_AUTOCHAT_PREF_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_AUTOCHAT_SEEN_META: Dict[str, Tuple[float, str, str]] = {}
_PROACTIVE_PING_CACHE: Dict[str, Dict[str, Any]] = {}


def clear_autochat_cache() -> None:
    _AUTOCHAT_PREF_CACHE.clear()
    _AUTOCHAT_SEEN_META.clear()
    _PROACTIVE_PING_CACHE.clear()


def _get_cambodia_now() -> datetime.datetime:
    """Returns current timezone-aware datetime in Cambodia (Asia/Phnom_Penh, UTC+7)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("Asia/Phnom_Penh"))
    except Exception:
        tz = datetime.timezone(datetime.timedelta(hours=7))
        return datetime.datetime.now(tz)


def detect_user_language(text: str = "", tg_language_code: str = "", default: Optional[str] = "km") -> Optional[str]:
    """
    Lightweight zero-dependency detector returning 'km', 'en', or `default` (default 'km').
    - Commands starting with '/' NEVER switch language to 'en' (returns `default`).
    - Any text containing Khmer script (`[\\u1780-\\u17FF]`) ALWAYS returns 'km'.
    - Switches to 'en' ONLY when the user sends a plain conversational message (non-command)
      that is purely foreign text (contains foreign letters/script and NO Khmer `[\\u1780-\\u17FF]`).
    - Does NOT switch to 'en' based on Telegram app UI `tg_language_code`, so Cambodian users
      using English Telegram UI default to Khmer ('km').
    """
    fallback = default if default in ("km", "en", None) else "km"
    raw = (text or "").strip()
    if raw:
        if raw.startswith("/"):
            return fallback
        if re.search(r'[\u1780-\u17FF]', raw):
            return "km"
        cleaned = re.sub(r'https?://\S+|www\.\S+|@\w+', ' ', raw).strip()
        if cleaned and (
            re.search(r'[A-Za-z]{2,}', cleaned)
            or re.search(r'[\u4E00-\u9FFF\u3040-\u30FF\uAC00-\uD7AF\u0E00-\u0E7F\u0400-\u04FF]', cleaned)
        ):
            return "en"
    return fallback


def get_cambodia_window_slot(now_dt: Optional[datetime.datetime] = None) -> Optional[str]:
    """
    Checks widened Cambodia (`Asia/Phnom_Penh`) daily check-in windows to absorb GitHub Actions delays:
    - `morning`: 06:30–09:30
    - `lunch`:   10:30–13:30
    - `night`:   21:30–23:59
    """
    dt = now_dt or _get_cambodia_now()
    hm = (dt.hour, dt.minute)
    if (6, 30) <= hm <= (9, 30):
        return "morning"
    if (10, 30) <= hm <= (13, 30):
        return "lunch"
    if (21, 30) <= hm <= (23, 59):
        return "night"
    return None


def determine_proactive_slot(requested_slot: Optional[str] = None) -> str:
    """
    Resolves proactive time slot cleanly:
    - If explicit `?slot=morning|lunch|night` is passed: uses that slot immediately regardless of cron delay.
    - If omitted / `auto`: uses widened Cambodia (`Asia/Phnom_Penh`) windows:
      morning (06:30–09:30), lunch (10:30–13:30), night (21:30–23:59), with graceful fallback.
    """
    clean = (requested_slot or "").strip().lower()
    if clean in VALID_PROACTIVE_SLOTS:
        return clean
    if clean in ("noon", "afternoon", "day"):
        return "lunch"
    if clean in ("evening", "bedtime", "sleep"):
        return "night"

    now_ict = _get_cambodia_now()
    win_slot = get_cambodia_window_slot(now_ict)
    if win_slot:
        return win_slot

    hm = (now_ict.hour, now_ict.minute)
    if hm < (10, 30):
        return "morning"
    if hm < (17, 0):
        return "lunch"
    return "night"


def is_authorized_proactive_request(
    headers: Optional[Any] = None,
    query_params: Optional[Dict[str, List[str]]] = None
) -> Tuple[bool, str]:
    """
    Validates `/api/proactive` requests:
    - When `CRON_SECRET` is configured in env: accepts `Authorization: Bearer <CRON_SECRET>`,
      `x-cron-secret`, or URL query parameter `?key=<CRON_SECRET>` / `?secret=<CRON_SECRET>` / `?token=<CRON_SECRET>`.
    - When `CRON_SECRET` is NOT set: allows normal execution (for GitHub Actions / manual URL testing without 401 blocker).
    """
    hdrs = headers or {}
    qp = query_params or {}

    cron_secret = (os.environ.get("CRON_SECRET") or "").strip()
    if not cron_secret:
        return True, "open-when-cron-secret-unset"

    def _hdr(name: str) -> str:
        if hasattr(hdrs, "get"):
            val = hdrs.get(name) or hdrs.get(name.lower()) or hdrs.get(name.title())
            if val:
                return str(val).strip()
        for k, v in getattr(hdrs, "items", lambda: [])():
            if str(k).lower() == name.lower():
                return str(v).strip()
        return ""

    auth_val = _hdr("Authorization")
    x_cron_secret = _hdr("x-cron-secret")

    q_match = False
    for k in ("key", "secret", "token"):
        vals = qp.get(k) or []
        for v in vals:
            if str(v).strip() == cron_secret:
                q_match = True
                break
        if q_match:
            break

    if (
        auth_val == f"Bearer {cron_secret}"
        or x_cron_secret == cron_secret
        or q_match
    ):
        return True, "authorized"
    return False, "Unauthorized cron secret"


class AutoChatStore:
    """
    Persistent store tracking ALL bot users and `/autochat` preferences across:
    1) Vercel KV / Upstash Redis REST API (`KV_REST_API_*` or `UPSTASH_REDIS_REST_*`)
    2) Google Firebase Firestore REST API (`FIREBASE_PROJECT_ID` / `FIRESTORE_PROJECT_ID`)
    3) Firebase Realtime Database REST API (`FIREBASE_DATABASE_URL` / `FIREBASE_RTDB_URL`)
    4) Local JSON fallback (`/tmp/autochat_prefs.json` on Vercel or workspace file locally)
    """

    def __init__(self, storage_path: Optional[str] = None):
        if storage_path:
            self.storage_path = storage_path
        elif os.environ.get("VERCEL"):
            self.storage_path = "/tmp/autochat_prefs.json"
        else:
            self.storage_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "autochat_prefs.json")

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
            or os.environ.get("NEXT_PUBLIC_FIREBASE_PROJECT_ID")
            or ""
        ).strip()
        self.firebase_api_key = (
            os.environ.get("FIREBASE_API_KEY")
            or os.environ.get("NEXT_PUBLIC_FIREBASE_API_KEY")
            or ""
        ).strip()
        self.rtdb_url = (
            os.environ.get("FIREBASE_DATABASE_URL")
            or os.environ.get("FIREBASE_RTDB_URL")
            or ""
        ).rstrip("/")
        self.rtdb_secret = (os.environ.get("FIREBASE_DATABASE_SECRET") or "").strip()
        self._local_data: Optional[Dict[str, Dict[str, Any]]] = None
        self.last_redis_error: Optional[str] = None

    def _load_local(self) -> Dict[str, Dict[str, Any]]:
        if self._local_data is not None:
            return self._local_data
        if os.path.exists(self.storage_path):
            try:
                with open(self.storage_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                    if isinstance(raw, dict):
                        self._local_data = raw
                        return self._local_data
            except Exception:
                pass
        self._local_data = {}
        return self._local_data

    def _save_local(self) -> None:
        if self._local_data is None:
            return
        try:
            with open(self.storage_path, "w", encoding="utf-8") as f:
                json.dump(self._local_data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[AutoChat Local Save Warning] {e}")

    def _ttl_key(self, chat_id: int) -> str:
        return f"{os.path.abspath(self.storage_path)}:{chat_id}"

    @staticmethod
    def _normalize_record(chat_id: Any, raw: Any) -> Dict[str, Any]:
        d = raw if isinstance(raw, dict) else {}
        if "proactive_enabled" in d:
            enabled = d.get("proactive_enabled") is not False
        elif "enabled" in d:
            enabled = d.get("enabled") is not False
        else:
            enabled = True
        lang = str(d.get("last_language") or "km").strip().lower()
        if lang not in ("km", "en"):
            lang = "km"
        lang_override = str(d.get("lang_override") or "").strip().lower()
        if lang_override not in ("km", "en"):
            lang_override = ""
        last_sent = d.get("last_sent") if isinstance(d.get("last_sent"), dict) else {}
        return {
            "chat_id": str(chat_id),
            "first_name": str(d.get("first_name") or "").strip(),
            "username": str(d.get("username") or "").lstrip("@").strip(),
            "proactive_enabled": bool(enabled),
            "enabled": bool(enabled),
            "last_language": lang,
            "lang_override": lang_override,
            "last_sent": dict(last_sent),
            "updated_at": d.get("updated_at") or _get_cambodia_now().isoformat(),
        }

    def _parse_kv_response(self, op_name: str, resp: Any) -> Tuple[bool, Any]:
        """Validates Upstash REST HTTP status & JSON error field; never swallows Redis errors silently."""
        status = getattr(resp, "status_code", 0)
        if status != 200:
            err_msg = f"{op_name} HTTP {status}: {(getattr(resp, 'text', '') or '')[:200]}"
            self.last_redis_error = err_msg
            print(f"[AutoChat Redis Error] {err_msg}")
            return False, None
        try:
            body = resp.json()
        except Exception as e:
            err_msg = f"{op_name} JSON decode error: {e}"
            self.last_redis_error = err_msg
            print(f"[AutoChat Redis Error] {err_msg}")
            return False, None
        if isinstance(body, dict) and body.get("error"):
            err_msg = f"{op_name} RedisError: {body.get('error')}"
            self.last_redis_error = err_msg
            print(f"[AutoChat Redis Error] {err_msg}")
            return False, None
        return True, (body.get("result") if isinstance(body, dict) else body)

    def _kv_get_json(self, key: str) -> Any:
        if not (self.kv_url and self.kv_token):
            return None
        try:
            resp = http_get(
                f"{self.kv_url}/get/{key}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                timeout=3.0
            )
            ok, res = self._parse_kv_response(f"GET {key}", resp)
            if ok:
                if isinstance(res, str):
                    try:
                        return json.loads(res)
                    except Exception:
                        return res
                return res
        except Exception as e:
            self.last_redis_error = f"GET {key} Exception: {e}"
            print(f"[AutoChat Redis Error] {self.last_redis_error}")
        return None

    def _kv_set_json(self, key: str, value: Any) -> bool:
        if not (self.kv_url and self.kv_token):
            return False
        try:
            payload = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
            resp = http_post(
                f"{self.kv_url}/set/{key}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                data=payload.encode("utf-8"),
                timeout=3.0
            )
            ok, _ = self._parse_kv_response(f"SET {key}", resp)
            return ok
        except Exception as e:
            self.last_redis_error = f"SET {key} Exception: {e}"
            print(f"[AutoChat Redis Error] {self.last_redis_error}")
            return False

    def _rtdb_url(self, chat_id: Optional[int] = None) -> str:
        path = f"{self.rtdb_url}/autochat_users/{chat_id}.json" if chat_id is not None else f"{self.rtdb_url}/autochat_users.json"
        if self.rtdb_secret:
            import urllib.parse
            path += f"?auth={urllib.parse.quote(self.rtdb_secret)}"
        return path

    def _rtdb_get(self, chat_id: int) -> Optional[Dict[str, Any]]:
        if not self.rtdb_url:
            return None
        try:
            resp = requests.get(self._rtdb_url(chat_id), timeout=3.0)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict):
                    return self._normalize_record(chat_id, data)
        except Exception as e:
            print(f"[AutoChat RTDB Read Warning] {e}")
        return None

    def _rtdb_set(self, chat_id: int, rec: Dict[str, Any]) -> bool:
        if not self.rtdb_url:
            return False
        try:
            resp = requests.patch(
                self._rtdb_url(chat_id),
                headers=_JSON_UTF8_HEADERS,
                json=rec,
                timeout=3.0
            )
            return resp.status_code in (200, 201)
        except Exception as e:
            print(f"[AutoChat RTDB Write Warning] {e}")
            return False

    def _firestore_doc_url(self, chat_id: Optional[int] = None, page_token: Optional[str] = None) -> str:
        import urllib.parse
        base = (
            f"https://firestore.googleapis.com/v1/projects/{self.firebase_project}"
            f"/databases/(default)/documents/autochat_users"
        )
        if chat_id is not None:
            base += f"/{chat_id}"
        else:
            base += "?pageSize=300"
            if page_token:
                base += f"&pageToken={urllib.parse.quote(page_token)}"
        if self.firebase_api_key:
            sep = "&" if "?" in base else "?"
            base += f"{sep}key={urllib.parse.quote(self.firebase_api_key)}"
        return base

    def _parse_firestore_fields(self, chat_id_fallback: str, fields: Dict[str, Any]) -> Dict[str, Any]:
        if "proactive_enabled" in fields:
            enabled = bool(fields.get("proactive_enabled", {}).get("booleanValue", True))
        else:
            enabled = bool(fields.get("enabled", {}).get("booleanValue", True))
        last_sent_raw = fields.get("last_sent_json", {}).get("stringValue", "{}")
        try:
            last_sent = json.loads(last_sent_raw) if last_sent_raw else {}
        except Exception:
            last_sent = {}
        return self._normalize_record(chat_id_fallback, {
            "chat_id": fields.get("chat_id", {}).get("stringValue") or str(chat_id_fallback),
            "first_name": fields.get("first_name", {}).get("stringValue") or "",
            "username": fields.get("username", {}).get("stringValue") or "",
            "proactive_enabled": enabled,
            "last_language": fields.get("last_language", {}).get("stringValue") or "km",
            "lang_override": fields.get("lang_override", {}).get("stringValue") or "",
            "updated_at": fields.get("updated_at", {}).get("stringValue") or "",
            "last_sent": last_sent if isinstance(last_sent, dict) else {},
        })

    def _firestore_get(self, chat_id: int) -> Optional[Dict[str, Any]]:
        if not self.firebase_project:
            return None
        try:
            resp = requests.get(self._firestore_doc_url(chat_id), timeout=3.0)
            if resp.status_code == 200:
                fields = resp.json().get("fields", {})
                return self._parse_firestore_fields(str(chat_id), fields)
        except Exception as e:
            print(f"[AutoChat Firestore Read Warning] {e}")
        return None

    def _firestore_set(self, chat_id: int, rec: Dict[str, Any]) -> bool:
        if not self.firebase_project:
            return False
        try:
            enabled = bool(rec.get("proactive_enabled", rec.get("enabled", True)))
            body = {
                "fields": {
                    "chat_id": {"stringValue": str(chat_id)},
                    "first_name": {"stringValue": str(rec.get("first_name") or "")},
                    "username": {"stringValue": str(rec.get("username") or "")},
                    "proactive_enabled": {"booleanValue": enabled},
                    "enabled": {"booleanValue": enabled},
                    "last_language": {"stringValue": str(rec.get("last_language") or "km")},
                    "lang_override": {"stringValue": str(rec.get("lang_override") or "")},
                    "updated_at": {"stringValue": str(rec.get("updated_at") or _get_cambodia_now().isoformat())},
                    "last_sent_json": {"stringValue": json.dumps(rec.get("last_sent") or {}, ensure_ascii=False)},
                }
            }
            resp = requests.patch(self._firestore_doc_url(chat_id), json=body, timeout=3.0)
            return resp.status_code in (200, 201)
        except Exception as e:
            print(f"[AutoChat Firestore Write Warning] {e}")
            return False

    def _kv_sadd_active_chat(self, chat_id: int) -> bool:
        """Atomically adds `chat_id` into clean Redis Set `bot_proactive_users_v2` (`SADD`)."""
        if not (self.kv_url and self.kv_token):
            return False
        try:
            resp = http_post(
                f"{self.kv_url}/sadd/{PROACTIVE_USERS_SET_KEY}/{chat_id}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                timeout=3.0,
            )
            ok, _ = self._parse_kv_response(f"SADD {PROACTIVE_USERS_SET_KEY}", resp)
            return ok
        except Exception as e:
            self.last_redis_error = f"SADD {PROACTIVE_USERS_SET_KEY} Exception: {e}"
            print(f"[AutoChat Redis Error] {self.last_redis_error}")
            return False

    def _kv_smembers_active_chats(self) -> List[str]:
        """Reads ALL registered `chat_id`s from clean Redis Set `bot_proactive_users_v2` (`SMEMBERS`)."""
        if not (self.kv_url and self.kv_token):
            return []
        try:
            resp = http_get(
                f"{self.kv_url}/smembers/{PROACTIVE_USERS_SET_KEY}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                timeout=3.0,
            )
            ok, res = self._parse_kv_response(f"SMEMBERS {PROACTIVE_USERS_SET_KEY}", resp)
            if ok and isinstance(res, list):
                return [str(x).strip() for x in res if str(x).strip()]
        except Exception as e:
            self.last_redis_error = f"SMEMBERS {PROACTIVE_USERS_SET_KEY} Exception: {e}"
            print(f"[AutoChat Redis Error] {self.last_redis_error}")
        return []

    def _kv_hset_user_profile(self, chat_id: int, rec: Dict[str, Any]) -> bool:
        """Persists user profile (`first_name`, `username`, `proactive_enabled`, `last_language`) into Redis Hash `bot_user_profiles_v2` (`HSET`)."""
        if not (self.kv_url and self.kv_token):
            return False
        profile = {
            "chat_id": str(chat_id),
            "first_name": str(rec.get("first_name") or "").strip(),
            "username": str(rec.get("username") or "").lstrip("@").strip(),
            "proactive_enabled": bool(rec.get("proactive_enabled", rec.get("enabled", True))),
            "last_language": str(rec.get("last_language") or "km").strip() or "km",
            "lang_override": str(rec.get("lang_override") or "").strip(),
            "updated_at": str(rec.get("updated_at") or _get_cambodia_now().isoformat()),
        }
        try:
            resp = http_post(
                f"{self.kv_url}/hset/{USER_PROFILES_HASH_KEY}/{chat_id}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                data=json.dumps(profile, ensure_ascii=False).encode("utf-8"),
                timeout=3.0,
            )
            ok, _ = self._parse_kv_response(f"HSET {USER_PROFILES_HASH_KEY}", resp)
            return ok
        except Exception as e:
            self.last_redis_error = f"HSET {USER_PROFILES_HASH_KEY} Exception: {e}"
            print(f"[AutoChat Redis Error] {self.last_redis_error}")
            return False

    def _kv_hgetall_user_profiles(self) -> Dict[int, Dict[str, Any]]:
        """Reads ALL user profiles from Redis Hash `bot_user_profiles_v2` (`HGETALL`)."""
        if not (self.kv_url and self.kv_token):
            return {}
        profiles: Dict[int, Dict[str, Any]] = {}
        try:
            resp = http_get(
                f"{self.kv_url}/hgetall/{USER_PROFILES_HASH_KEY}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                timeout=3.0,
            )
            ok, res = self._parse_kv_response(f"HGETALL {USER_PROFILES_HASH_KEY}", resp)
            if not ok or not res:
                return {}
            pairs: List[Tuple[Any, Any]] = []
            if isinstance(res, dict):
                pairs = list(res.items())
            elif isinstance(res, list):
                for idx in range(0, len(res) - 1, 2):
                    pairs.append((res[idx], res[idx + 1]))
            for raw_k, raw_v in pairs:
                try:
                    cid = int(str(raw_k).strip())
                except Exception:
                    continue
                val_obj = raw_v
                if isinstance(raw_v, str):
                    try:
                        val_obj = json.loads(raw_v)
                    except Exception:
                        val_obj = {"first_name": raw_v}
                if isinstance(val_obj, dict):
                    profiles[cid] = self._normalize_record(cid, val_obj)
        except Exception as e:
            self.last_redis_error = f"HGETALL {USER_PROFILES_HASH_KEY} Exception: {e}"
            print(f"[AutoChat Redis Error] {self.last_redis_error}")
        return profiles

    def _add_to_registry(self, chat_id: int, rec: Optional[Dict[str, Any]] = None) -> bool:
        if not (self.kv_url and self.kv_token):
            return True
        ok_set = self._kv_sadd_active_chat(chat_id)
        ok_hash = self._kv_hset_user_profile(chat_id, rec or {"chat_id": str(chat_id), "proactive_enabled": True})
        return ok_set and ok_hash

    def get_record(self, chat_id: int) -> Optional[Dict[str, Any]]:
        t_key = self._ttl_key(chat_id)
        if t_key in _AUTOCHAT_PREF_CACHE:
            ts, cached = _AUTOCHAT_PREF_CACHE[t_key]
            if (time.time() - ts) < AUTOCHAT_CACHE_TTL_SEC:
                return dict(cached)

        local = self._load_local()
        s_id = str(chat_id)
        if s_id in local:
            rec = self._normalize_record(chat_id, local[s_id])
            _AUTOCHAT_PREF_CACHE[t_key] = (time.time(), rec)
            return dict(rec)

        remote = self._kv_get_json(f"autochat:user:{chat_id}")
        if isinstance(remote, dict):
            remote = self._normalize_record(chat_id, remote)
        else:
            remote = self._firestore_get(chat_id) or self._rtdb_get(chat_id)

        if isinstance(remote, dict):
            local[s_id] = remote
            self._save_local()
            _AUTOCHAT_PREF_CACHE[t_key] = (time.time(), dict(remote))
            return dict(remote)

        return None

    def _save_record(self, chat_id: int, rec: Dict[str, Any]) -> Dict[str, Any]:
        payload_in = dict(rec or {})
        payload_in["updated_at"] = _get_cambodia_now().isoformat()
        clean = self._normalize_record(chat_id, payload_in)

        local = self._load_local()
        local[str(chat_id)] = clean
        _AUTOCHAT_PREF_CACHE[self._ttl_key(chat_id)] = (time.time(), dict(clean))
        self._save_local()
        self._kv_set_json(f"autochat:user:{chat_id}", clean)
        self._kv_ok_last = self._add_to_registry(chat_id, clean)
        self._firestore_set(chat_id, clean)
        self._rtdb_set(chat_id, clean)
        return clean

    def is_enabled(self, chat_id: int) -> bool:
        rec = self.get_record(chat_id)
        if rec is None:
            return True  # Default ON unless user disabled via /autochat or got 403/400
        return rec.get("proactive_enabled", rec.get("enabled", True)) is not False

    def set_enabled(self, chat_id: int, enabled: bool) -> bool:
        rec = self.get_record(chat_id) or {"chat_id": str(chat_id), "last_sent": {}}
        rec["proactive_enabled"] = bool(enabled)
        rec["enabled"] = bool(enabled)
        saved = self._save_record(chat_id, rec)
        return bool(saved.get("proactive_enabled"))

    def set_language_pref(self, chat_id: int, lang: str) -> str:
        """Persists explicit `/lang km|en` override for both greetings and chat preference."""
        norm = str(lang or "").strip().lower()
        if norm not in ("km", "en"):
            norm = "km"
        rec = self.get_record(chat_id) or {"chat_id": str(chat_id), "proactive_enabled": True, "last_sent": {}}
        rec["lang_override"] = norm
        rec["last_language"] = norm
        saved = self._save_record(chat_id, rec)
        return str(saved.get("lang_override") or norm)

    def get_language_pref(self, chat_id: int) -> str:
        rec = self.get_record(chat_id) or {}
        return resolve_user_greeting_language(chat_id=chat_id, rec=rec)

    def register_active_chat(
        self,
        chat_id: int,
        first_name: str = "",
        last_language: Optional[str] = None,
        sample_text: str = "",
        username: str = "",
    ) -> Dict[str, Any]:
        """
        Automatically records every Private Chat user (`chat_id > 0`) who interacts with the bot
        into Redis Set `bot_proactive_users_v2` + Hash `bot_user_profiles_v2` (+ Firestore/RTDB/Local).
        - New users default to `proactive_enabled = True` and `last_language = "km"`.
        - Command messages (starting with `/`) NEVER change `last_language` to `"en"`.
        - Existing users keep their `proactive_enabled` setting intact (never re-enabling opt-outs!).
        """
        clean_name = (first_name or "").strip()
        clean_uname = (username or "").lstrip("@").strip()
        raw_text = (sample_text or "").strip()
        is_command = raw_text.startswith("/")

        if is_command or _is_owner_id(chat_id):
            # Commands & Owner's plain English tests/commands must NEVER flip last_language to "en"
            effective_lang_update: Optional[str] = None
        elif last_language in ("km", "en"):
            effective_lang_update = last_language
        elif raw_text:
            effective_lang_update = detect_user_language(raw_text, default=None)
        else:
            effective_lang_update = None

        s_key = f"{os.path.abspath(self.storage_path)}:{chat_id}"
        now = time.time()

        prev_seen = _AUTOCHAT_SEEN_META.get(s_key)
        if prev_seen and (now - prev_seen[0]) < AUTOCHAT_CACHE_TTL_SEC:
            lang_unchanged = (effective_lang_update is None) or (effective_lang_update == prev_seen[2])
            if (not clean_name or clean_name == prev_seen[1]) and lang_unchanged:
                existing_cached = self.get_record(chat_id)
                if existing_cached and (not clean_uname or clean_uname == existing_cached.get("username")):
                    return existing_cached

        existing = self.get_record(chat_id)
        if existing is None:
            default_lang = resolve_user_greeting_language(chat_id=chat_id, rec=None)
            rec = self._save_record(chat_id, {
                "chat_id": str(chat_id),
                "first_name": clean_name,
                "username": clean_uname,
                "proactive_enabled": True,
                "last_language": effective_lang_update or default_lang,
                "lang_override": "",
                "last_sent": {},
            })
        else:
            needs_update = False
            updated = dict(existing)
            if updated.get("last_language") not in ("km", "en"):
                updated["last_language"] = "km"
                needs_update = True
            if _is_owner_id(chat_id) and not updated.get("lang_override"):
                # Auto-heal stale `"en"` left from earlier English commands/tests for Owner
                desired_owner_lang = resolve_user_greeting_language(chat_id=chat_id, rec=updated)
                if updated.get("last_language") != desired_owner_lang:
                    updated["last_language"] = desired_owner_lang
                    needs_update = True
            if clean_name and clean_name != updated.get("first_name"):
                updated["first_name"] = clean_name
                needs_update = True
            if clean_uname and clean_uname != updated.get("username"):
                updated["username"] = clean_uname
                needs_update = True
            if (
                not updated.get("lang_override")
                and effective_lang_update is not None
                and effective_lang_update != updated.get("last_language")
            ):
                updated["last_language"] = effective_lang_update
                needs_update = True
            # Refresh Redis Set/Hash on cold container (!prev_seen) or whenever profile changed
            if needs_update or not prev_seen:
                rec = self._save_record(chat_id, updated)
            else:
                rec = updated

        # Only cache warm-container skip marker if Redis write succeeded (or Redis unconfigured)
        if getattr(self, "_kv_ok_last", True):
            _AUTOCHAT_SEEN_META[s_key] = (now, rec.get("first_name", ""), rec.get("last_language", "km"))
        return rec

    def was_slot_sent_today(self, chat_id: int, slot: str, date_str: str) -> bool:
        rec = self.get_record(chat_id)
        if not rec:
            return False
        last_sent = rec.get("last_sent") or {}
        return last_sent.get(slot) == date_str

    def mark_slot_sent(self, chat_id: int, slot: str, date_str: str) -> None:
        rec = self.get_record(chat_id) or {"chat_id": str(chat_id), "proactive_enabled": True, "last_sent": {}}
        last_sent = dict(rec.get("last_sent") or {})
        last_sent[slot] = date_str
        rec["last_sent"] = last_sent
        self._save_record(chat_id, rec)

    def clear_slot_sent(self, slot: str, date_str: Optional[str] = None) -> List[int]:
        """
        Clears `last_sent[slot]` across all active users (including owner `7490981151` & Redis Set `active_chat_ids`)
        so a manually-tested slot (e.g. `morning`) still fires at its scheduled Cambodia time.
        """
        clean_slot = (slot or "").strip().lower()
        if clean_slot not in VALID_PROACTIVE_SLOTS:
            return []
        cleared_ids: List[int] = []
        for user in self.get_enabled_users():
            cid = int(user["chat_id_int"])
            rec = self.get_record(cid) or dict(user)
            last_sent = dict(rec.get("last_sent") or {})
            prev_val = last_sent.get(clean_slot)
            if prev_val is not None and (not date_str or prev_val == date_str):
                last_sent.pop(clean_slot, None)
                rec["last_sent"] = last_sent
                self._save_record(cid, rec)
                cleared_ids.append(cid)
            # Always evict stale RAM cache entry so next check reads fresh state
            _AUTOCHAT_PREF_CACHE.pop(self._ttl_key(cid), None)
        return cleared_ids

    def get_enabled_users(self) -> List[Dict[str, Any]]:
        """
        Combines ALL active users from persistent DB (Firestore / RTDB / KV / Local)
        plus `OWNER_CHAT_ID` (and `DEFAULT_PROACTIVE_CHAT_IDS`) into a deduplicated Set list.
        """
        users_by_id: Dict[int, Dict[str, Any]] = {}
        owner_ids = set()

        def _merge_user(raw_id: Any, rec: Optional[Dict[str, Any]] = None, is_owner: bool = False) -> None:
            try:
                cid = int(str(raw_id).strip())
            except Exception:
                return
            if is_owner:
                owner_ids.add(cid)
            norm = self._normalize_record(cid, rec or users_by_id.get(cid) or {})
            if cid in users_by_id:
                existing = users_by_id[cid]
                if not norm.get("first_name") and existing.get("first_name"):
                    norm["first_name"] = existing["first_name"]
                if not norm.get("username") and existing.get("username"):
                    norm["username"] = existing["username"]
                if not existing.get("proactive_enabled", True) or not norm.get("proactive_enabled", True):
                    norm["proactive_enabled"] = False
                    norm["enabled"] = False
            users_by_id[cid] = norm

        # Source 1: Always include `OWNER_CHAT_ID` (falling back to default owner `7490981151`)
        owner_env = (os.getenv("OWNER_CHAT_ID") or DEFAULT_OWNER_CHAT_ID).strip()
        for owner_val in owner_env.split(","):
            if owner_val.strip():
                _merge_user(owner_val, is_owner=True)

        # Optional secondary env fallback
        for env_id in (os.environ.get("DEFAULT_PROACTIVE_CHAT_IDS") or "").split(","):
            if env_id.strip():
                _merge_user(env_id)

        # Source 2a: Local registry
        for k, rec in self._load_local().items():
            if isinstance(rec, dict):
                _merge_user(k, rec)

        # Source 2b: Clean Redis Set (`SMEMBERS bot_proactive_users_v2`) + Hash (`HGETALL bot_user_profiles_v2`)
        kv_profiles = self._kv_hgetall_user_profiles()
        for p_cid, p_rec in kv_profiles.items():
            _merge_user(p_cid, p_rec)
        for cid_raw in self._kv_smembers_active_chats():
            try:
                cid_i = int(str(cid_raw).strip())
            except Exception:
                continue
            _merge_user(cid_i, kv_profiles.get(cid_i))

        # Source 2c: Firestore collection scan (with nextPageToken pagination across ALL users!)
        if self.firebase_project:
            page_token = None
            for _ in range(15):
                try:
                    resp = requests.get(self._firestore_doc_url(None, page_token=page_token), timeout=5.0)
                    if resp.status_code != 200:
                        break
                    data = resp.json()
                    for doc in data.get("documents") or []:
                        fields = doc.get("fields") or {}
                        cid_str = fields.get("chat_id", {}).get("stringValue") or doc.get("name", "").rsplit("/", 1)[-1]
                        parsed = self._parse_firestore_fields(cid_str, fields)
                        _merge_user(cid_str, parsed)
                        # Warm local/TTL cache from batch list response
                        try:
                            self._load_local()[str(int(cid_str))] = parsed
                            _AUTOCHAT_PREF_CACHE[self._ttl_key(int(cid_str))] = (time.time(), dict(parsed))
                        except Exception:
                            pass
                    page_token = data.get("nextPageToken")
                    if not page_token:
                        break
                except Exception as e:
                    print(f"[AutoChat Firestore List Warning] {e}")
                    break

        # Source 2d: Firebase Realtime Database scan (if configured)
        if self.rtdb_url:
            try:
                resp = requests.get(self._rtdb_url(None), timeout=5.0)
                if resp.status_code == 200:
                    raw_rtdb = resp.json()
                    if isinstance(raw_rtdb, dict):
                        for k, rec in raw_rtdb.items():
                            if isinstance(rec, dict):
                                _merge_user(k, rec)
            except Exception as e:
                print(f"[AutoChat RTDB List Warning] {e}")

        # Final deduplicated active list (checking KV records for KV-only users)
        active_users: List[Dict[str, Any]] = []
        for cid, u_rec in users_by_id.items():
            full_rec = self.get_record(cid)
            if full_rec is not None:
                enabled = full_rec.get("proactive_enabled", True) is not False
                final_rec = dict(full_rec)
                if not final_rec.get("first_name") and u_rec.get("first_name"):
                    final_rec["first_name"] = u_rec["first_name"]
                if not final_rec.get("username") and u_rec.get("username"):
                    final_rec["username"] = u_rec["username"]
            else:
                enabled = True if cid in owner_ids else (u_rec.get("proactive_enabled", True) is not False)
                final_rec = dict(u_rec)

            if enabled:
                final_rec["chat_id_int"] = cid
                active_users.append(final_rec)

        return active_users

    def get_enabled_chat_ids(self) -> List[int]:
        """Compatibility wrapper returning deduplicated active integer chat_ids."""
        return [int(u["chat_id_int"]) for u in self.get_enabled_users()]

    def record_proactive_ping(
        self,
        slot: str = "auto",
        status: str = "unknown",
        detail: str = "",
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Records the latest external `/api/proactive` invocation in Redis (`proactive_last_ping`)
        and local cache/JSON regardless of whether it sent, skipped, or errored.
        """
        now_ict = _get_cambodia_now()
        payload: Dict[str, Any] = {
            "time_ict": now_ict.strftime("%Y-%m-%d %H:%M:%S ICT"),
            "timestamp_iso": now_ict.isoformat(),
            "date": now_ict.strftime("%Y-%m-%d"),
            "slot": str(slot or "auto").strip() or "auto",
            "status": str(status or "unknown").strip() or "unknown",
            "detail": str(detail or "").strip()[:300],
        }
        if isinstance(extra, dict):
            for k, v in extra.items():
                if k not in payload:
                    payload[k] = v

        _PROACTIVE_PING_CACHE[os.path.abspath(self.storage_path)] = dict(payload)
        self._kv_set_json(PROACTIVE_LAST_PING_KEY, payload)
        try:
            local = self._load_local()
            local["__proactive_last_ping__"] = dict(payload)
            self._save_local()
        except Exception:
            pass
        return payload

    def get_last_ping(self) -> Optional[Dict[str, Any]]:
        """
        Fetches `proactive_last_ping` from Redis first (ensuring cross-container visibility on Vercel),
        falling back to local JSON or warm cache when Redis is unavailable.
        """
        remote = self._kv_get_json(PROACTIVE_LAST_PING_KEY)
        if isinstance(remote, dict) and (remote.get("time_ict") or remote.get("timestamp_iso")):
            _PROACTIVE_PING_CACHE[os.path.abspath(self.storage_path)] = dict(remote)
            return dict(remote)
        local = self._load_local()
        loc_ping = local.get("__proactive_last_ping__")
        if isinstance(loc_ping, dict) and (loc_ping.get("time_ict") or loc_ping.get("timestamp_iso")):
            return dict(loc_ping)
        cached = _PROACTIVE_PING_CACHE.get(os.path.abspath(self.storage_path))
        return dict(cached) if isinstance(cached, dict) else None


def generate_caring_proactive_message_with_meta(
    slot: str,
    language: str = "km",
    api_key: Optional[str] = None,
    polish_with_ai: bool = True,
    force_ai: bool = False,
    day_status: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    """
    Produces `(message_text, source)` where `source` is `"ai"` or `"fallback"`.
    Uses shared `gemini_key_manager` (Google AI Studio `generativelanguage.googleapis.com` ONLY,
    ZERO `aiplatform`) and `model_config` (never sends `thinkingConfig` to `*-lite` models).
    When `slot == "morning"` and `day_status` is provided, adapts the tone to holiday/weekend vs workday.
    Always applies `unicodedata.normalize("NFC", ...)` and enforces pure Khmer in `"km"` mode.
    """
    resolved = determine_proactive_slot(slot)
    lang = language if language in PROACTIVE_MESSAGES_BY_LANG else "km"
    if resolved == "morning" and isinstance(day_status, dict):
        try:
            import cambodia_calendar as _khcal
            base_msg = unicodedata.normalize("NFC", _khcal.build_morning_greeting_base(day_status, language=lang))
        except Exception:
            base_msg = unicodedata.normalize("NFC", PROACTIVE_MESSAGES_BY_LANG[lang][resolved])
    else:
        base_msg = unicodedata.normalize("NFC", PROACTIVE_MESSAGES_BY_LANG[lang][resolved])

    if not polish_with_ai:
        return base_msg, "fallback"
    if hasattr(requests.post, "call_args") and not force_ai:
        return base_msg, "fallback"

    try:
        from gemini_solver import clean_unwanted_thai
    except Exception:
        clean_unwanted_thai = lambda t, allow_thai=False: t

    keys: List[str] = []
    if api_key and str(api_key).strip():
        keys = [str(api_key).strip()]
    else:
        try:
            import gemini_key_manager as _gkm
            all_keys = _gkm.get_all_gemini_keys()
            keys = _gkm.filter_healthy_keys(all_keys, advance_rotation=True) if all_keys else []
        except Exception:
            env_k = (os.environ.get("GEMINI_API_KEY") or "").strip()
            keys = [env_k] if env_k else []

    if not keys:
        return base_msg, "fallback"

    try:
        import model_config as _mc
        candidates = list(_mc.get_fast_models())
        supports_thinking = _mc.supports_thinking_config
    except Exception:
        candidates = ["gemini-3.1-flash-lite", "gemini-2.5-flash"]
        supports_thinking = lambda m: "lite" not in str(m or "").lower()

    if lang == "en":
        day_note_en = ""
        if resolved == "morning" and isinstance(day_status, dict):
            dk = str(day_status.get("kind") or "workday")
            if dk == "holiday":
                day_note_en = f"Today is an official public holiday ({day_status.get('holiday_name') or 'holiday'}) — playfully invite them to sleep in a bit longer!\n"
            elif dk == "weekend":
                day_note_en = "Today is a weekend day off — playfully invite them to sleep in and relax!\n"
            else:
                day_note_en = "Today is a regular workday — gently wake them up to get ready for work!\n"
        prompt = (
            f"You are an affectionate, deeply caring, slightly playful romantic partner checking in ({resolved} time).\n"
            f"{day_note_en}"
            f"Polish this message slightly so it sounds warm, lively, and human while keeping ALL core questions and emoji spirit:\n"
            f"\"{base_msg}\"\n\n"
            "Keep it short (1-3 sentences), in natural English ONLY, and output ONLY the final message text."
        )
    else:
        morning_hint = "ម៉ោង ០៧:០០ ព្រឹក (អរុណសួស្ដី ដាស់ក្រោកពីគេង)"
        if resolved == "morning" and isinstance(day_status, dict):
            dk = str(day_status.get("kind") or "workday")
            if dk == "holiday":
                h_n = str(day_status.get("holiday_name") or "").strip()
                morning_hint = (
                    f"ម៉ោង ០៧:០០ ព្រឹក ថ្ងៃឈប់សម្រាកផ្លូវការ ({h_n}) — "
                    "អរុណសួស្ដីបែបឌឺលេងគួរឱ្យស្រឡាញ់ថាថ្ងៃនេះឈប់សម្រាក ដេកលេងបន្តិចទៀតក៏បានដែរ"
                )
            elif dk == "weekend":
                morning_hint = (
                    "ម៉ោង ០៧:០០ ព្រឹក ថ្ងៃឈប់សម្រាកចុងសប្ដាហ៍ — "
                    "អរុណសួស្ដីបែបឌឺលេងគួរឱ្យស្រឡាញ់ថាថ្ងៃនេះឈប់សម្រាកចុងសប្ដាហ៍ ដេកលេងបន្តិចទៀតក៏បានដែរ"
                )
            else:
                morning_hint = "ម៉ោង ០៧:០០ ព្រឹក ថ្ងៃធ្វើការធម្មតា (អរុណសួស្ដី ដាស់ឱ្យងើបទៅធ្វើការ)"
        slot_time_hint = {
            "morning": morning_hint,
            "lunch": "ម៉ោង ១១:០០ ព្រឹក (សួស្ដីថ្ងៃត្រង់ សួររឿងហូបបាយ ការងារ/រៀនសូត្រ និងការធ្វើដំណើរ)",
            "night": "ម៉ោង ១០:០០ យប់ (រាត្រីសួស្ដី ជូនពរគេងលក់ស្រួល ហាមនៅយប់ជ្រៅ)",
        }[resolved]
        prompt = (
            f"អ្នកគឺជាសង្សារដ៏គួរឱ្យស្រឡាញ់ យកចិត្តទុកដាក់ កក់ក្ដៅ បារម្ភ និងចេះឌឺដងគួរឱ្យក្នាញ់។\n"
            f"សូមកែសម្រួលសារមើលថែវេន {slot_time_hint} ខាងក្រោមឱ្យកាន់តែរស់រវើក ផ្អែមល្ហែម ធម្មជាតិ ដូចមនុស្សពិតៗកំពុងឆាតរកសង្សារ "
            f"(ត្រឹម ១-៣ ប្រយោគខ្លី) ដោយរក្សាខ្លឹមសារគោល និងសំណួរទាំងអស់ឱ្យបានពេញលេញ៖\n"
            f"\"{base_msg}\"\n\n"
            "ច្បាប់ដាច់ខាត៖ ត្រូវសរសេរជាភាសាខ្មែរធម្មជាតិសុទ្ធ ១០០% — ហាមប្រើ ឬលាយប្រយោគភាសាអង់គ្លេស (ដូចជា Good morning, Good night, Wake up sleepyhead) ដាច់ខាត, "
            "ហាមលាយអក្សរថៃដាច់ខាត, និងផ្ញើតែអត្ថបទសារចុងក្រោយប៉ុណ្ណោះ។"
        )

    for model_name in candidates[:3]:
        clean_m = model_name[len("models/"):] if model_name.startswith("models/") else model_name
        gen_cfg: Dict[str, Any] = {"temperature": 0.9, "maxOutputTokens": 240}
        if supports_thinking(clean_m):
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        for key in keys[:3]:
            clean_k = key.strip()
            urls = [f"https://generativelanguage.googleapis.com/v1beta/models/{clean_m}:generateContent?key={clean_k}"]
            for url in urls:
                try:
                    resp = requests.post(
                        url,
                        headers={"Content-Type": "application/json", "x-goog-api-key": clean_k},
                        json={
                            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                            "generationConfig": dict(gen_cfg),
                        },
                        timeout=6.0,
                    )
                    if resp.status_code == 200:
                        resp.encoding = "utf-8"
                        cands = (resp.json() or {}).get("candidates") or []
                        if cands:
                            parts = cands[0].get("content", {}).get("parts") or []
                            polished = "".join(
                                p.get("text", "")
                                for p in parts
                                if isinstance(p, dict) and p.get("text") and not p.get("thought")
                            ).strip()
                            polished = clean_unwanted_thai(polished, allow_thai=False).strip().strip('"“”')
                            polished = unicodedata.normalize("NFC", polished)
                            if len(polished) >= 16:
                                if lang == "km":
                                    has_khmer = bool(re.search(r"[\u1780-\u17FF]", polished))
                                    has_en_greet = bool(_FORBIDDEN_KM_ENGLISH_GREETINGS_RE.search(polished))
                                    if not has_khmer or has_en_greet:
                                        print("[GreetingJob] Rejected non-Khmer AI greeting -> fallback", flush=True)
                                        return base_msg, "fallback"
                                return polished, "ai"
                    elif resp.status_code in (401, 403, 429, 503):
                        try:
                            import gemini_key_manager as _gkm
                            _gkm.report_key_error(clean_k, status_code=resp.status_code, error_text=(resp.text or "")[:120])
                        except Exception:
                            pass
                        if resp.status_code == 429:
                            break
                except Exception as e:
                    print(f"[Proactive Flash Polish Fallback] {type(e).__name__}", flush=True)

    return base_msg, "fallback"


def generate_caring_proactive_message(
    slot: str,
    language: str = "km",
    api_key: Optional[str] = None,
    polish_with_ai: bool = True,
    force_ai: bool = False
) -> str:
    """Backward-compatible wrapper returning only the final caring message text."""
    msg_text, _src = generate_caring_proactive_message_with_meta(
        slot=slot,
        language=language,
        api_key=api_key,
        polish_with_ai=polish_with_ai,
        force_ai=force_ai,
    )
    return msg_text


def _is_permanent_telegram_delivery_error(status_code: int, resp_text: str) -> bool:
    """Returns True when user blocked the bot (403) or chat no longer exists (400 chat not found)."""
    if status_code == 403:
        return True
    if status_code == 400:
        low = (resp_text or "").lower()
        if any(p in low for p in ("chat not found", "user is deactivated", "bot was blocked", "bot was kicked")):
            return True
    return False


def run_proactive_broadcast(
    slot: Optional[str] = None,
    target_chat_ids: Optional[List[int]] = None,
    force: bool = False,
    bot_token: Optional[str] = None,
    store: Optional[AutoChatStore] = None,
    memory: Optional[Any] = None,
    polish_with_ai: bool = True,
    batch_size: int = DEFAULT_BATCH_SIZE,
    batch_delay_sec: float = DEFAULT_BATCH_DELAY_SEC,
    now_dt: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """
    Safely broadcasts daily caring check-ins to ALL active users in batches of 20:
    - Generates 1 message per `(slot, language[, day_kind])` once (fast + saves Gemini quota).
    - On the `morning` (7:00 AM ICT) slot, enriches the greeting tone for holidays/weekends vs workdays
      and appends the Cambodia Calendar & Public Holiday Briefing (`📅 ប្រតិទិនថ្ងៃនេះ`) per user's weekend setting.
    - Sends 20 users concurrently per batch (`ThreadPoolExecutor` / Promise.allSettled style)
      with 1000ms sleep between batches to avoid Telegram 429 limits.
    - Auto-disables `proactive_enabled = False` if Telegram returns 403 Forbidden or 400 chat not found.
    - Saves each sent message into the recipient's `ChatMemory` (`chat_history`).
    """
    resolved_slot = determine_proactive_slot(slot)
    current_ict = now_dt if now_dt is not None else _get_cambodia_now()
    today_ict = current_ict.strftime("%Y-%m-%d")

    token = (bot_token or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        return {
            "ok": False,
            "slot": resolved_slot,
            "date": today_ict,
            "error": "Missing TELEGRAM_BOT_TOKEN",
        }

    # Self-heal Telegram Webhook on Vercel if hijacked by another deployment sharing TELEGRAM_BOT_TOKEN
    if os.environ.get("VERCEL") and not hasattr(requests.get, "call_args") and not hasattr(requests.post, "call_args"):
        try:
            expected_base = (
                os.environ.get("BOT_URL")
                or os.environ.get("VERCEL_HOST")
                or "https://telegram-gemini-study-bot-w6jg.vercel.app"
            ).strip().rstrip("/")
            if not expected_base.startswith("http"):
                expected_base = f"https://{expected_base}"
            expected_wh = f"{expected_base}/api/webhook"
            wh_resp = requests.get(f"{TELEGRAM_API_BASE}/bot{token}/getWebhookInfo", timeout=5.0)
            if wh_resp.status_code == 200:
                wh_res = (wh_resp.json() or {}).get("result") or {}
                cur_wh = wh_res.get("url") or ""
                cur_allowed = wh_res.get("allowed_updates") or []
                needs_cb_heal = bool(cur_allowed) and ("callback_query" not in cur_allowed)
                if cur_wh != expected_wh or needs_cb_heal:
                    wh_payload: Dict[str, Any] = {
                        "url": expected_wh,
                        "allowed_updates": ["message", "edited_message", "callback_query"],
                    }
                    wh_sec = (os.environ.get("WEBHOOK_SECRET") or "").strip()
                    if wh_sec:
                        wh_payload["secret_token"] = wh_sec
                    requests.post(f"{TELEGRAM_API_BASE}/bot{token}/setWebhook", json=wh_payload, timeout=5.0)
        except Exception:
            pass

    ac_store = store or AutoChatStore()
    if memory is None:
        from gemini_solver import ChatMemory
        chat_mem = ChatMemory(max_messages=20)
    else:
        chat_mem = memory

    if target_chat_ids is not None:
        recipients: List[Dict[str, Any]] = []
        seen_t = set()
        for cid_raw in target_chat_ids:
            try:
                cid = int(cid_raw)
            except Exception:
                continue
            if cid in seen_t:
                continue
            seen_t.add(cid)
            if ac_store.is_enabled(cid):
                rec = ac_store.get_record(cid) or {}
                recipients.append({
                    **rec,
                    "chat_id_int": cid,
                    "last_language": resolve_user_greeting_language(cid, rec),
                })
    else:
        recipients = ac_store.get_enabled_users()

    # Deduplicate daily sends unless force=True
    to_send: List[Dict[str, Any]] = []
    skipped_ids: List[int] = []
    for u in recipients:
        cid = int(u["chat_id_int"])
        if not force and ac_store.was_slot_sent_today(cid, resolved_slot, today_ict):
            skipped_ids.append(cid)
        else:
            u_copy = dict(u)
            u_copy["resolved_language"] = resolve_user_greeting_language(cid, u)
            to_send.append(u_copy)

    # Cambodia Calendar & Public Holiday Briefing enrichment for the 7:00 AM `morning` slot
    morning_cal_by_mode: Dict[str, Tuple[Dict[str, Any], str]] = {}
    if resolved_slot == "morning":
        try:
            import cambodia_calendar as _khcal
            modes_needed = ["sun"]
            for u in to_send:
                wk_m = _khcal.get_user_weekend_mode(u["chat_id_int"])
                u["weekend_mode"] = wk_m
                if wk_m not in modes_needed:
                    modes_needed.append(wk_m)
            # Fetch year holidays once and share across all users in this broadcast
            hmap_today = _khcal.get_cambodia_holidays_for_year(_khcal.get_cambodia_now(current_ict).year)
            for wk_m in modes_needed:
                st_m = _khcal.get_day_calendar_status(dt=current_ict, weekend_days=wk_m, holidays_map=hmap_today)
                blk_m = _khcal.format_khmer_calendar_briefing(dt=current_ict, weekend_days=wk_m, holidays_map=hmap_today)
                morning_cal_by_mode[wk_m] = (st_m, blk_m)
        except Exception as exc:
            print(f"[Proactive CambodiaCalendar Warning] {type(exc).__name__}: {exc}")
            morning_cal_by_mode = {}

    # Generate ONE caring partner message per `(language, day_kind)` needed (saves AI calls & latency!)
    messages_by_lang: Dict[str, str] = {}
    messages_by_key: Dict[Tuple[str, str], str] = {}
    sources_by_key: Dict[Tuple[str, str], str] = {}
    if not to_send:
        if resolved_slot == "morning" and "sun" in morning_cal_by_mode:
            st0, blk0 = morning_cal_by_mode["sun"]
            g0, s0 = generate_caring_proactive_message_with_meta(
                resolved_slot, language="km", polish_with_ai=False, day_status=st0
            )
            messages_by_lang["km"] = f"{g0}\n\n{blk0}"
            messages_by_key[("km", st0.get("kind") or "workday")] = g0
            sources_by_key[("km", st0.get("kind") or "workday")] = s0
        else:
            messages_by_lang["km"] = PROACTIVE_MESSAGES[resolved_slot]
            messages_by_key[("km", "default")] = PROACTIVE_MESSAGES[resolved_slot]
            sources_by_key[("km", "default")] = "fallback"
    else:
        for u in to_send:
            raw_lang = u.get("resolved_language") or "km"
            norm_lang = raw_lang if raw_lang in PROACTIVE_MESSAGES_BY_LANG else "km"
            if resolved_slot == "morning" and morning_cal_by_mode:
                wk_m = u.get("weekend_mode") or "sun"
                st_u, blk_u = morning_cal_by_mode.get(wk_m) or morning_cal_by_mode.get("sun") or ({}, "")
                day_kind = str(st_u.get("kind") or "workday")
                k_pair = (norm_lang, day_kind)
                if k_pair not in messages_by_key:
                    txt_out, src_tag = generate_caring_proactive_message_with_meta(
                        resolved_slot,
                        language=norm_lang,
                        polish_with_ai=polish_with_ai,
                        day_status=st_u,
                    )
                    messages_by_key[k_pair] = txt_out
                    sources_by_key[k_pair] = src_tag
                if norm_lang not in messages_by_lang:
                    messages_by_lang[norm_lang] = (
                        f"{messages_by_key[k_pair]}\n\n{blk_u}" if blk_u else messages_by_key[k_pair]
                    )
            else:
                k_pair = (norm_lang, "default")
                if k_pair not in messages_by_key:
                    txt_out, src_tag = generate_caring_proactive_message_with_meta(
                        resolved_slot,
                        language=norm_lang,
                        polish_with_ai=polish_with_ai,
                    )
                    messages_by_key[k_pair] = txt_out
                    sources_by_key[k_pair] = src_tag
                if norm_lang not in messages_by_lang:
                    messages_by_lang[norm_lang] = messages_by_key[k_pair]

    send_url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    sent_ids: List[int] = []
    disabled_ids: List[int] = []
    errors: List[str] = []

    def _deliver_one(user: Dict[str, Any]) -> Tuple[str, int, str, Optional[str]]:
        cid = int(user["chat_id_int"])
        u_lang = user.get("resolved_language") if user.get("resolved_language") in PROACTIVE_MESSAGES_BY_LANG else "km"
        if resolved_slot == "morning" and morning_cal_by_mode:
            wk_m = user.get("weekend_mode") or "sun"
            st_u, blk_u = morning_cal_by_mode.get(wk_m) or morning_cal_by_mode.get("sun") or ({}, "")
            day_kind = str(st_u.get("kind") or "workday")
            k_pair = (u_lang, day_kind)
            base_greet = messages_by_key.get(k_pair) or next(iter(messages_by_key.values()))
            msg_src = sources_by_key.get(k_pair, "fallback")
            msg_text = f"{base_greet}\n\n{blk_u}" if blk_u else base_greet
        else:
            k_pair = (u_lang, "default")
            msg_text = messages_by_key.get(k_pair) or next(iter(messages_by_key.values()))
            msg_src = sources_by_key.get(k_pair, "fallback")
        print(
            f"[GreetingJob] slot={resolved_slot} lang={u_lang} source={msg_src} target_is_owner={'true' if _is_owner_id(cid) else 'false'}",
            flush=True,
        )
        try:
            resp = http_post(
                send_url,
                headers=_JSON_UTF8_HEADERS,
                json={"chat_id": cid, "text": msg_text},
                timeout=10.0,
            )
            r_text = getattr(resp, "text", "") or ""
            ok_json = True
            if resp.status_code == 200:
                try:
                    ok_json = bool(resp.json().get("ok", True))
                except Exception:
                    ok_json = True
                if ok_json:
                    return ("sent", cid, msg_text, None)
            if _is_permanent_telegram_delivery_error(resp.status_code, r_text):
                return ("disable", cid, msg_text, f"HTTP {resp.status_code}: {r_text[:100]}")
            return ("error", cid, msg_text, f"HTTP {resp.status_code}: {r_text[:100]}")
        except Exception as e:
            return ("error", cid, msg_text, str(e))

    safe_batch = max(1, int(batch_size or DEFAULT_BATCH_SIZE))
    safe_delay = max(0.0, float(batch_delay_sec if batch_delay_sec is not None else DEFAULT_BATCH_DELAY_SEC))
    # Avoid sleeping in unit tests with 1-item fake batches unless >1 batch exists
    for start in range(0, len(to_send), safe_batch):
        batch = to_send[start : start + safe_batch]
        with ThreadPoolExecutor(max_workers=min(20, len(batch))) as pool:
            outcomes = list(pool.map(_deliver_one, batch))

        for status_tag, cid, delivered_text, err_info in outcomes:
            if status_tag == "sent":
                ac_store.mark_slot_sent(cid, resolved_slot, today_ict)
                chat_mem.add_proactive_model_message(cid, delivered_text, slot_label=resolved_slot)
                sent_ids.append(cid)
            elif status_tag == "disable":
                # Auto-disable blocked/deleted users immediately in DB so cron stays healthy
                ac_store.set_enabled(cid, False)
                disabled_ids.append(cid)
            else:
                errors.append(f"{cid}: {err_info}")

        if (start + safe_batch) < len(to_send) and safe_delay > 0:
            time.sleep(safe_delay)

    primary_msg = messages_by_lang.get("km") or next(iter(messages_by_lang.values()))
    return {
        "ok": True,
        "slot": resolved_slot,
        "date": today_ict,
        "message": primary_msg,
        "messages_by_lang": messages_by_lang,
        "total_active_users": len(recipients),
        "sent_count": len(sent_ids),
        "skipped_count": len(skipped_ids),
        "disabled_count": len(disabled_ids),
        "sent_chat_ids": sent_ids,
        "disabled_chat_ids": disabled_ids,
        "errors": errors,
    }


def record_proactive_ping(
    slot: str = "auto",
    status: str = "unknown",
    detail: str = "",
    extra: Optional[Dict[str, Any]] = None,
    store: Optional[AutoChatStore] = None,
) -> Dict[str, Any]:
    """Convenience wrapper recording `/api/proactive` call metadata to `proactive_last_ping`."""
    ac_store = store or AutoChatStore()
    return ac_store.record_proactive_ping(slot=slot, status=status, detail=detail, extra=extra)


def get_proactive_care_status(store: Optional[AutoChatStore] = None) -> Dict[str, Any]:
    """
    Aggregates real-time Cambodia time, last external `/api/proactive` ping (`proactive_last_ping`),
    today's sent slot counts (`morning`, `lunch`, `night`), and active user count for `/carestatus`.
    """
    ac_store = store or AutoChatStore()
    now_ict = _get_cambodia_now()
    today_ict = now_ict.strftime("%Y-%m-%d")
    users = ac_store.get_enabled_users()
    total_active = len(users)
    slot_counts: Dict[str, int] = {}
    for s in VALID_PROACTIVE_SLOTS:
        slot_counts[s] = sum(
            1 for u in users if (u.get("last_sent") or {}).get(s) == today_ict
        )
    sent_slots = [s for s in VALID_PROACTIVE_SLOTS if slot_counts.get(s, 0) > 0]
    last_ping = ac_store.get_last_ping()
    active_user_profiles = [
        {
            "chat_id": int(u["chat_id_int"]),
            "first_name": str(u.get("first_name") or "").strip(),
            "username": str(u.get("username") or "").lstrip("@").strip(),
        }
        for u in users
    ]
    return {
        "now_ict": now_ict.strftime("%Y-%m-%d %H:%M:%S ICT"),
        "date": today_ict,
        "last_ping": last_ping,
        "slot_counts": slot_counts,
        "sent_slots": sent_slots,
        "total_active_users": total_active,
        "active_users": active_user_profiles,
        "last_redis_error": getattr(ac_store, "last_redis_error", None),
    }


def reset_proactive_slot(
    slot: str,
    store: Optional[AutoChatStore] = None
) -> Dict[str, Any]:
    """
    Clears today's `last_sent[slot]` marker across Redis + local storage for all active users
    so a tested slot (e.g. `morning`) still runs on schedule without being skipped.
    """
    clean_slot = (slot or "").strip().lower()
    if clean_slot not in VALID_PROACTIVE_SLOTS:
        return {"ok": False, "error": f"Invalid slot: {slot!r}. Expected morning, lunch, or night."}
    today_ict = _get_cambodia_now().strftime("%Y-%m-%d")
    ac_store = store or AutoChatStore()
    cleared_ids = ac_store.clear_slot_sent(clean_slot, date_str=today_ict)
    return {
        "ok": True,
        "reset_slot": clean_slot,
        "date": today_ict,
        "cleared_count": len(cleared_ids),
        "cleared_chat_ids": cleared_ids,
    }


def handle_lang_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    user_id: Any = None,
) -> bool:
    """
    Handles `/lang [km|en]` so the Owner (or user) can inspect or explicitly set language preference
    for BOTH chat replies and scheduled morning/lunch/night greetings (overriding any stale state).
    """
    store = getattr(bot, "autochat_store", None) or AutoChatStore()
    parts = (raw_text or "").strip().split()
    arg = parts[1].strip().lower() if len(parts) >= 2 else ""

    if arg in ("km", "kh", "khmer", "ខ្មែរ"):
        saved = store.set_language_pref(chat_id, "km")
        if user_id is not None and str(user_id) != str(chat_id):
            store.set_language_pref(int(user_id), "km")
        bot.send_message(
            chat_id,
            "✅ <b>បានកំណត់ភាសាលំនាំដើមជាភាសាខ្មែរ (km)</b>\n"
            "សារស្វ័យប្រវត្តិព្រឹក/ថ្ងៃ/យប់ និងការកំណត់ភាសាត្រូវបានធ្វើបច្ចុប្បន្នភាពរួចរាល់ហើយ!",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        print(f"[GreetingJob] lang_cmd set={saved} target_is_owner={'true' if _is_owner_id(chat_id) else 'false'}", flush=True)
        return True

    if arg in ("en", "eng", "english"):
        saved = store.set_language_pref(chat_id, "en")
        if user_id is not None and str(user_id) != str(chat_id):
            store.set_language_pref(int(user_id), "en")
        bot.send_message(
            chat_id,
            "✅ <b>Default language set to English (en)</b>\n"
            "Scheduled morning/lunch/night greetings and preferences are now updated to English.",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        print(f"[GreetingJob] lang_cmd set={saved} target_is_owner={'true' if _is_owner_id(chat_id) else 'false'}", flush=True)
        return True

    cur_lang = store.get_language_pref(chat_id)
    label = "ភាសាខ្មែរ (km)" if cur_lang == "km" else "English (en)"
    bot.send_message(
        chat_id,
        (
            f"🌐 <b>ភាសាបច្ចុប្បន្ន៖</b> <code>{label}</code>\n\n"
            "• វាយ <code>/lang km</code> ដើម្បីប្រើ <b>ភាសាខ្មែរ</b> (លំនាំដើម)\n"
            "• វាយ <code>/lang en</code> ដើម្បីប្ដូរទៅ <b>English</b>"
        ),
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )
    return True

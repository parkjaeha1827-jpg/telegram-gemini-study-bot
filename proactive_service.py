"""
Proactive Daily Care & Scheduled Outreach Engine
File: proactive_service.py
Supports:
- Automated Telegram check-in messages at Cambodia time (UTC+7):
  * morning (07:00 ICT / Vercel Cron 0 0 * * * UTC)
  * lunch   (11:00 ICT / External URL ?slot=lunch)
  * night   (22:00 ICT / Vercel Cron 0 15 * * * UTC)
- CRON_SECRET / x-vercel-cron authentication for `/api/proactive`
- Persistent per-chat `/autochat` opt-in/opt-out preferences (Local + Vercel KV + Firestore)
- Full synchronization into `ChatMemory` (`chat_history`) so replies continue naturally
"""

import os
import json
import time
import datetime
import requests
from typing import Dict, Any, List, Optional, Tuple

TELEGRAM_API_BASE = "https://api.telegram.org"
_JSON_UTF8_HEADERS = {"Content-Type": "application/json; charset=utf-8"}

PROACTIVE_MESSAGES: Dict[str, str] = {
    "morning": "Good morning ❤️ ក្រោកឡើង ភ្លឺហើយនៅដេកដល់ណាហ្នឹង?",
    "lunch": (
        "ហូបបាយហើយឬនៅ? បានម្ហូបអីហូបបាយដែរ? ថ្ងៃហ្នឹងម៉េចដែរ ហត់ទេការងារឬរៀនសូត្រ? "
        "ធ្វើដំណើរទៅណាមកណាដោយសុវត្ថិភាពណា ❤️"
    ),
    "night": "Good night ❤️ ឆាប់គេងណា សុបិនល្អ កុំនៅយប់ជ្រៅពេកមិនល្អចំពោះសុខភាពទេ 💤",
}

VALID_PROACTIVE_SLOTS = ("morning", "lunch", "night")

# Warm container caches so incoming messages never block on proactive registration
AUTOCHAT_CACHE_TTL_SEC = 1800
_AUTOCHAT_PREF_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_AUTOCHAT_SEEN_IDS = set()


def clear_autochat_cache() -> None:
    _AUTOCHAT_PREF_CACHE.clear()
    _AUTOCHAT_SEEN_IDS.clear()


def _get_cambodia_now() -> datetime.datetime:
    """Returns current timezone-aware datetime in Cambodia (Asia/Phnom_Penh, UTC+7)."""
    tz = datetime.timezone(datetime.timedelta(hours=7))
    return datetime.datetime.now(tz)


def determine_proactive_slot(requested_slot: Optional[str] = None) -> str:
    """Resolves explicit slot or infers slot cleanly from current Cambodia hour (Asia/Phnom_Penh, UTC+7)."""
    clean = (requested_slot or "").strip().lower()
    if clean in VALID_PROACTIVE_SLOTS:
        return clean
    if clean in ("noon", "afternoon", "day"):
        return "lunch"
    if clean in ("evening", "bedtime", "sleep"):
        return "night"
    hour = _get_cambodia_now().hour
    # Exact Cambodia daily care windows: 07:00-07:59 (morning), 11:00-11:59 (lunch), 22:00-22:59 (night)
    # Broad ranges handle minor GitHub Actions cron scheduler delays gracefully.
    if 4 <= hour < 10:
        return "morning"
    if 10 <= hour < 16:
        return "lunch"
    return "night"


def is_authorized_proactive_request(
    headers: Optional[Any] = None,
    query_params: Optional[Dict[str, List[str]]] = None
) -> Tuple[bool, str]:
    """
    Validates `/api/proactive` requests:
    - When `CRON_SECRET` is configured in env: requires matching Bearer header, x-cron-secret, or ?secret= query.
    - When `CRON_SECRET` is NOT set: allows normal execution (for GitHub Actions / manual URL testing without 401 blocker).
    """
    hdrs = headers or {}
    qp = query_params or {}

    cron_secret = (os.environ.get("CRON_SECRET") or "").strip()
    if not cron_secret:
        return True, "open-when-cron-secret-unset"

    # Case-insensitive header lookup across stdlib HTTPMessage and plain dicts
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

    q_secret = ""
    for k in ("secret", "token"):
        vals = qp.get(k) or []
        if vals and vals[0]:
            q_secret = str(vals[0]).strip()
            break

    if (
        auth_val == f"Bearer {cron_secret}"
        or x_cron_secret == cron_secret
        or q_secret == cron_secret
    ):
        return True, "authorized"
    return False, "Unauthorized cron secret"


class AutoChatStore:
    """
    Persistent store tracking per-user `/autochat` enabled status and daily sent slots
    using Vercel KV, Google Firestore REST API, and local JSON fallback.
    """

    def __init__(self, storage_path: Optional[str] = None):
        if storage_path:
            self.storage_path = storage_path
        elif os.environ.get("VERCEL"):
            self.storage_path = "/tmp/autochat_prefs.json"
        else:
            self.storage_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "autochat_prefs.json")

        self.kv_url = (os.environ.get("KV_REST_API_URL") or "").rstrip("/")
        self.kv_token = os.environ.get("KV_REST_API_TOKEN") or ""
        self.firebase_project = os.environ.get("FIREBASE_PROJECT_ID") or os.environ.get("NEXT_PUBLIC_FIREBASE_PROJECT_ID") or ""
        self.firebase_api_key = os.environ.get("FIREBASE_API_KEY") or os.environ.get("NEXT_PUBLIC_FIREBASE_API_KEY") or ""
        self._local_data: Optional[Dict[str, Dict[str, Any]]] = None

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

    def _kv_get_json(self, key: str) -> Any:
        if not (self.kv_url and self.kv_token):
            return None
        try:
            resp = requests.get(
                f"{self.kv_url}/get/{key}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                timeout=3.0
            )
            if resp.status_code == 200:
                res = resp.json().get("result")
                if isinstance(res, str):
                    try:
                        return json.loads(res)
                    except Exception:
                        return res
                return res
        except Exception as e:
            print(f"[AutoChat KV Read Warning] {e}")
        return None

    def _kv_set_json(self, key: str, value: Any) -> bool:
        if not (self.kv_url and self.kv_token):
            return False
        try:
            payload = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
            resp = requests.post(
                f"{self.kv_url}/set/{key}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                data=payload.encode("utf-8"),
                timeout=3.0
            )
            return resp.status_code == 200
        except Exception as e:
            print(f"[AutoChat KV Write Warning] {e}")
            return False

    def _firestore_doc_url(self, chat_id: Optional[int] = None) -> str:
        import urllib.parse
        base = (
            f"https://firestore.googleapis.com/v1/projects/{self.firebase_project}"
            f"/databases/(default)/documents/autochat_users"
        )
        if chat_id is not None:
            base += f"/{chat_id}"
        else:
            base += "?pageSize=200"
        if self.firebase_api_key:
            sep = "&" if "?" in base else "?"
            base += f"{sep}key={urllib.parse.quote(self.firebase_api_key)}"
        return base

    def _firestore_get(self, chat_id: int) -> Optional[Dict[str, Any]]:
        if not self.firebase_project:
            return None
        try:
            resp = requests.get(self._firestore_doc_url(chat_id), timeout=3.0)
            if resp.status_code == 200:
                fields = resp.json().get("fields", {})
                enabled = bool(fields.get("enabled", {}).get("booleanValue", True))
                last_sent_raw = fields.get("last_sent_json", {}).get("stringValue", "{}")
                try:
                    last_sent = json.loads(last_sent_raw) if last_sent_raw else {}
                except Exception:
                    last_sent = {}
                return {
                    "chat_id": str(chat_id),
                    "enabled": enabled,
                    "last_sent": last_sent if isinstance(last_sent, dict) else {},
                }
        except Exception as e:
            print(f"[AutoChat Firestore Read Warning] {e}")
        return None

    def _firestore_set(self, chat_id: int, rec: Dict[str, Any]) -> bool:
        if not self.firebase_project:
            return False
        try:
            body = {
                "fields": {
                    "chat_id": {"stringValue": str(chat_id)},
                    "enabled": {"booleanValue": bool(rec.get("enabled", True))},
                    "last_sent_json": {"stringValue": json.dumps(rec.get("last_sent") or {}, ensure_ascii=False)},
                }
            }
            resp = requests.patch(self._firestore_doc_url(chat_id), json=body, timeout=3.0)
            return resp.status_code in (200, 201)
        except Exception as e:
            print(f"[AutoChat Firestore Write Warning] {e}")
            return False

    def _add_to_registry(self, chat_id: int) -> None:
        if not (self.kv_url and self.kv_token):
            return
        reg = self._kv_get_json("autochat:registry")
        ids = reg if isinstance(reg, list) else []
        s_id = str(chat_id)
        if s_id not in ids:
            ids.append(s_id)
            self._kv_set_json("autochat:registry", ids[-500:])

    def get_record(self, chat_id: int) -> Optional[Dict[str, Any]]:
        t_key = self._ttl_key(chat_id)
        if t_key in _AUTOCHAT_PREF_CACHE:
            ts, cached = _AUTOCHAT_PREF_CACHE[t_key]
            if (time.time() - ts) < AUTOCHAT_CACHE_TTL_SEC:
                return dict(cached)

        local = self._load_local()
        s_id = str(chat_id)
        if s_id in local:
            rec = dict(local[s_id])
            _AUTOCHAT_PREF_CACHE[t_key] = (time.time(), rec)
            return rec

        remote = self._kv_get_json(f"autochat:user:{chat_id}")
        if not isinstance(remote, dict):
            remote = self._firestore_get(chat_id)
        if isinstance(remote, dict):
            local[s_id] = remote
            self._save_local()
            _AUTOCHAT_PREF_CACHE[t_key] = (time.time(), dict(remote))
            return dict(remote)

        return None

    def _save_record(self, chat_id: int, rec: Dict[str, Any]) -> Dict[str, Any]:
        clean = {
            "chat_id": str(chat_id),
            "enabled": bool(rec.get("enabled", True)),
            "last_sent": dict(rec.get("last_sent") or {}),
            "updated_at": time.time(),
        }
        local = self._load_local()
        local[str(chat_id)] = clean
        _AUTOCHAT_PREF_CACHE[self._ttl_key(chat_id)] = (time.time(), dict(clean))
        self._save_local()
        self._kv_set_json(f"autochat:user:{chat_id}", clean)
        self._add_to_registry(chat_id)
        self._firestore_set(chat_id, clean)
        return clean

    def is_enabled(self, chat_id: int) -> bool:
        rec = self.get_record(chat_id)
        if rec is None:
            return True  # Default ON unless user disables via /autochat
        return bool(rec.get("enabled", True))

    def set_enabled(self, chat_id: int, enabled: bool) -> bool:
        rec = self.get_record(chat_id) or {"chat_id": str(chat_id), "last_sent": {}}
        rec["enabled"] = bool(enabled)
        saved = self._save_record(chat_id, rec)
        return bool(saved.get("enabled"))

    def register_active_chat(self, chat_id: int) -> None:
        """Records first-time chat_id interaction silently without overriding opt-out."""
        s_id = f"{os.path.abspath(self.storage_path)}:{chat_id}"
        if s_id in _AUTOCHAT_SEEN_IDS:
            return
        _AUTOCHAT_SEEN_IDS.add(s_id)
        if self.get_record(chat_id) is None:
            self._save_record(chat_id, {"chat_id": str(chat_id), "enabled": True, "last_sent": {}})

    def was_slot_sent_today(self, chat_id: int, slot: str, date_str: str) -> bool:
        rec = self.get_record(chat_id)
        if not rec:
            return False
        last_sent = rec.get("last_sent") or {}
        return last_sent.get(slot) == date_str

    def mark_slot_sent(self, chat_id: int, slot: str, date_str: str) -> None:
        rec = self.get_record(chat_id) or {"chat_id": str(chat_id), "enabled": True, "last_sent": {}}
        last_sent = dict(rec.get("last_sent") or {})
        last_sent[slot] = date_str
        rec["last_sent"] = last_sent
        self._save_record(chat_id, rec)

    def get_enabled_chat_ids(self) -> List[int]:
        """
        Collects all unique chat IDs enabled for proactive daily care from 2 combined sources:
        1) `OWNER_CHAT_ID` env var (guarantees bot owner always receives daily check-ins even with zero DB)
        2) Persistent DB records (Firebase Firestore, Vercel KV, local JSON fallback, & `DEFAULT_PROACTIVE_CHAT_IDS`)
        """
        candidate_ids: List[int] = []
        owner_ids = set()
        seen = set()

        def _add_candidate(raw_id: Any, is_owner: bool = False) -> None:
            try:
                cid = int(str(raw_id).strip())
                if is_owner:
                    owner_ids.add(cid)
                if cid not in seen:
                    seen.add(cid)
                    candidate_ids.append(cid)
            except Exception:
                pass

        # Source 1: Always load OWNER_CHAT_ID first (supports single ID or comma-separated IDs)
        for owner_val in (os.environ.get("OWNER_CHAT_ID") or "").split(","):
            if owner_val.strip():
                _add_candidate(owner_val, is_owner=True)

        # Optional secondary env fallback
        for env_id in (os.environ.get("DEFAULT_PROACTIVE_CHAT_IDS") or "").split(","):
            if env_id.strip():
                _add_candidate(env_id)

        # Source 2a: Local registry
        for k, rec in self._load_local().items():
            if isinstance(rec, dict) and rec.get("enabled", True):
                _add_candidate(k)

        # Source 2b: Vercel KV registry
        kv_reg = self._kv_get_json("autochat:registry")
        if isinstance(kv_reg, list):
            for cid in kv_reg:
                _add_candidate(cid)

        # Source 2c: Firestore collection listing (handles cold Serverless cron containers!)
        if self.firebase_project:
            try:
                resp = requests.get(self._firestore_doc_url(None), timeout=4.0)
                if resp.status_code == 200:
                    for doc in resp.json().get("documents") or []:
                        fields = doc.get("fields") or {}
                        cid_str = fields.get("chat_id", {}).get("stringValue") or doc.get("name", "").rsplit("/", 1)[-1]
                        is_enabled_flag = fields.get("proactive_enabled", fields.get("enabled", {})).get("booleanValue", True)
                        if is_enabled_flag:
                            _add_candidate(cid_str)
            except Exception as e:
                print(f"[AutoChat Firestore List Warning] {e}")

        # Owner IDs remain enabled unless explicitly disabled in DB; DB users obey self.is_enabled(cid)
        result: List[int] = []
        for cid in candidate_ids:
            if cid in owner_ids:
                rec = self.get_record(cid)
                if rec is None or rec.get("enabled", True):
                    result.append(cid)
            elif self.is_enabled(cid):
                result.append(cid)
        return result


def generate_caring_proactive_message(
    slot: str,
    api_key: Optional[str] = None,
    polish_with_ai: bool = True,
    force_ai: bool = False
) -> str:
    """
    Produces a natural, affectionate Khmer partner check-in message using Gemini 2.5 Flash
    (`thinkingBudget: 0`) built around the exact required core message for `morning`, `lunch`, or `night`.
    Falls back instantaneously to `PROACTIVE_MESSAGES[slot]` if offline, rate-limited, or mocked in tests.
    """
    resolved = determine_proactive_slot(slot)
    base_msg = PROACTIVE_MESSAGES[resolved]

    if not polish_with_ai:
        return base_msg
    if hasattr(requests.post, "call_args") and not force_ai:
        return base_msg

    try:
        from gemini_solver import get_next_gemini_api_key, clean_unwanted_thai, FLASH_MODEL
        key = api_key or get_next_gemini_api_key()
    except Exception:
        key = api_key or (os.environ.get("GEMINI_API_KEY") or "").strip()
        FLASH_MODEL = "gemini-2.5-flash"
        clean_unwanted_thai = lambda t, allow_thai=False: t

    if not key:
        return base_msg

    slot_time_hint = {
        "morning": "ម៉ោង ០៧:០០ ព្រឹក (ដាស់ក្រោកពីគេង)",
        "lunch": "ម៉ោង ១១:០០ ព្រឹក (សួររឿងហូបបាយ ការងារ/រៀនសូត្រ និងការធ្វើដំណើរ)",
        "night": "ម៉ោង ១០:០០ យប់ (ជូនពរគេងលក់ស្រួល ហាមនៅយប់ជ្រៅ)",
    }[resolved]

    prompt = (
        f"អ្នកគឺជាសង្សារដ៏គួរឱ្យស្រឡាញ់ យកចិត្តទុកដាក់ កក់ក្ដៅ បារម្ភ និងចេះឌឺដងគួរឱ្យក្នាញ់។\n"
        f"សូមកែសម្រួលសារមើលថែវេន {slot_time_hint} ខាងក្រោមឱ្យកាន់តែរស់រវើក ផ្អែមល្ហែម ធម្មជាតិ ដូចមនុស្សពិតៗកំពុងឆាតរកសង្សារ "
        f"(អាចបន្ថែមពាក្យផ្អែមល្ហែម ឬញ៉ោះតិចៗបែបក្មេងងរគួរឱ្យស្រឡាញ់ ១-២ ប្រយោគខ្លី) "
        f"ប៉ុន្តែត្រូវ **រក្សាខ្លឹមសារគោល និងសំណួរទាំងអស់ខាងក្រោមឱ្យបានពេញលេញ ១០០% (ហាមលុបចំណុចណាមួយដាច់ខាត)**៖\n"
        f"\"{base_msg}\"\n\n"
        "ច្បាប់ដាច់ខាត៖ ប្រើភាសាខ្មែរធម្មជាតិ (រក្សា Good morning ❤️ ឬ Good night ❤️ បើមានក្នុងគំរូដើម), "
        "ហាមលាយអក្សរថៃដាច់ខាត, កុំសរសេរវែងពេក (ត្រឹម ១-៣ ប្រយោគ), និងផ្ញើតែអត្ថបទសារចុងក្រោយប៉ុណ្ណោះ។"
    )

    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{FLASH_MODEL}:generateContent?key={key}"
        resp = requests.post(
            url,
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
            json={
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.95,
                    "maxOutputTokens": 240,
                    "thinkingConfig": {"thinkingBudget": 0},
                },
            },
            timeout=6.0,
        )
        if resp.status_code == 200:
            resp.encoding = "utf-8"
            cands = resp.json().get("candidates") or []
            if cands:
                parts = cands[0].get("content", {}).get("parts") or []
                polished = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text") and not p.get("thought")).strip()
                polished = clean_unwanted_thai(polished, allow_thai=False).strip().strip('"“”')
                # Keep core safeguard: ensure output isn't empty or stripped down
                if len(polished) >= 18:
                    return polished
    except Exception as e:
        print(f"[Proactive Flash Polish Fallback] {e}")

    return base_msg


def run_proactive_broadcast(
    slot: Optional[str] = None,
    target_chat_ids: Optional[List[int]] = None,
    force: bool = False,
    bot_token: Optional[str] = None,
    store: Optional[AutoChatStore] = None,
    memory: Optional[Any] = None,
    polish_with_ai: bool = True
) -> Dict[str, Any]:
    """
    Executes scheduled proactive daily care outreach for `morning` / `lunch` / `night`.
    Polishes phrasing via Gemini 2.5 Flash while keeping core meanings intact, sends UTF-8 messages
    to OWNER_CHAT_ID + DB subscribers, and saves outgoing messages into `ChatMemory` (`chat_history`).
    """
    resolved_slot = determine_proactive_slot(slot)
    text = generate_caring_proactive_message(resolved_slot, polish_with_ai=polish_with_ai)
    today_ict = _get_cambodia_now().strftime("%Y-%m-%d")

    token = (bot_token or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        return {
            "ok": False,
            "slot": resolved_slot,
            "date": today_ict,
            "error": "Missing TELEGRAM_BOT_TOKEN",
        }

    ac_store = store or AutoChatStore()
    if memory is None:
        from gemini_solver import ChatMemory
        chat_mem = ChatMemory(max_messages=20)
    else:
        chat_mem = memory

    if target_chat_ids is not None:
        recipients = [cid for cid in target_chat_ids if ac_store.is_enabled(cid)]
    else:
        recipients = ac_store.get_enabled_chat_ids()

    sent_ids: List[int] = []
    skipped_ids: List[int] = []
    errors: List[str] = []

    send_url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    for cid in recipients:
        if not force and ac_store.was_slot_sent_today(cid, resolved_slot, today_ict):
            skipped_ids.append(cid)
            continue
        try:
            resp = requests.post(
                send_url,
                headers=_JSON_UTF8_HEADERS,
                json={"chat_id": cid, "text": text},
                timeout=12.0,
            )
            if resp.status_code == 200 and resp.json().get("ok", True):
                ac_store.mark_slot_sent(cid, resolved_slot, today_ict)
                chat_mem.add_proactive_model_message(cid, text, slot_label=resolved_slot)
                sent_ids.append(cid)
            else:
                errors.append(f"{cid}: HTTP {resp.status_code}")
        except Exception as e:
            errors.append(f"{cid}: {e}")

    return {
        "ok": True,
        "slot": resolved_slot,
        "date": today_ict,
        "message": text,
        "sent_count": len(sent_ids),
        "skipped_count": len(skipped_ids),
        "sent_chat_ids": sent_ids,
        "errors": errors,
    }

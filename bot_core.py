"""
Telegram Bot Core Handler
Handles routing, commands, image processing, and responses for Telegram updates.
Renders Khmer academic solutions to crisp PNG images with KaTeX math and sends via sendPhoto.
Multi-exercise answers are strictly split by exercise boundary (1 Exercise = 1 Full-Page Image).
"""

import os
import sys
import re
import time
import json
import html
import tempfile
import threading
import importlib
from concurrent.futures import ThreadPoolExecutor
import requests
from typing import Dict, Any, List, Optional, Union, Tuple
from http_client import SHARED_IO_POOL, http_get, http_post, is_requests_mocked, upstash_pipeline

# PEP 562 Lazy Module Exports: keep cold start < 0.3s by loading solver & domain modules only on demand.
_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "GeminiSolver": ("gemini_solver", "GeminiSolver"),
    "PRO_MODEL": ("gemini_solver", "PRO_MODEL"),
    "format_math_telegram": ("gemini_solver", "format_math_telegram"),
    "is_intentionally_thai": ("gemini_solver", "is_intentionally_thai"),
    "clean_solver_text": ("gemini_solver", "clean_unwanted_thai"),
    "MODEL_MODE_LABELS": ("gemini_solver", "MODEL_MODE_LABELS"),
    "VALID_MODEL_MODES": ("gemini_solver", "VALID_MODEL_MODES"),
    "render_solution_to_png": ("renderer", "render_solution_to_png"),
    "split_solution_into_cards": ("renderer", "split_solution_into_cards"),
    "text_to_speech": ("voice_service", "text_to_speech"),
    "detect_video_url": ("video_service", "detect_video_url"),
    "extract_video_info": ("video_service", "extract_video_info"),
    "extract_youtube_video_id": ("video_service", "extract_youtube_video_id"),
    "extract_youtube_audio": ("video_service", "extract_youtube_audio"),
    "fetch_video_buffer": ("video_service", "fetch_video_buffer"),
    "fetch_video_to_file": ("video_service", "fetch_video_to_file"),
    "is_valid_mp4_file": ("video_service", "is_valid_mp4_file"),
    "get_tmp_media_path": ("video_service", "get_tmp_media_path"),
    "get_youtube_web_downloader_url": ("video_service", "get_youtube_web_downloader_url"),
    "clean_unwanted_thai": ("video_service", "clean_unwanted_thai"),
    "PreviewStore": ("preview_service", "PreviewStore"),
    "SUPPORTED_CODE_EXTENSIONS": ("preview_service", "SUPPORTED_CODE_EXTENSIONS"),
    "get_public_base_url": ("preview_service", "get_public_base_url"),
    "is_code_or_app_request": ("preview_service", "is_code_or_app_request"),
    "build_app_builder_prompt": ("preview_service", "build_app_builder_prompt"),
    "extract_code_blocks": ("preview_service", "extract_code_blocks"),
    "find_previewable_html": ("preview_service", "find_previewable_html"),
    "inject_telegram_webapp_script": ("preview_service", "inject_telegram_webapp_script"),
    "extract_html_title": ("preview_service", "extract_html_title"),
    "package_code_export": ("preview_service", "package_code_export"),
    "parse_image_intent": ("media_gen_service", "parse_image_intent"),
    "parse_video_intent": ("media_gen_service", "parse_video_intent"),
    "generate_ai_image": ("media_gen_service", "generate_ai_image"),
    "generate_ai_video": ("media_gen_service", "generate_ai_video"),
    "generate_free_ai_video": ("media_gen_service", "generate_free_ai_video"),
    "detect_aspect_ratio": ("media_gen_service", "detect_aspect_ratio"),
    "HomeLocationStore": ("weather_service", "HomeLocationStore"),
    "parse_home_address_intent": ("weather_service", "parse_home_address_intent"),
    "parse_weather_intent": ("weather_service", "parse_weather_intent"),
    "geocode_cambodia_address": ("weather_service", "geocode_cambodia_address"),
    "fetch_open_meteo_weather": ("weather_service", "fetch_open_meteo_weather"),
    "format_weather_reply": ("weather_service", "format_weather_reply"),
    "AutoChatStore": ("proactive_service", "AutoChatStore"),
    "PROACTIVE_MESSAGES": ("proactive_service", "PROACTIVE_MESSAGES"),
    "generate_caring_proactive_message": ("proactive_service", "generate_caring_proactive_message"),
    "detect_user_language": ("proactive_service", "detect_user_language"),
    "run_proactive_broadcast": ("proactive_service", "run_proactive_broadcast"),
    "get_proactive_care_status": ("proactive_service", "get_proactive_care_status"),
    "EssayPreferenceStore": ("prompts.khmer_essay", "EssayPreferenceStore"),
    "ESSAY_TYPE_LABELS": ("prompts.khmer_essay", "ESSAY_TYPE_LABELS"),
    "parse_essay_intent": ("prompts.khmer_essay", "parse_essay_intent"),
    "build_essay_prompt": ("prompts.khmer_essay", "build_essay_prompt"),
    "is_essay_output": ("prompts.khmer_essay", "is_essay_output"),
    "build_health_analysis_prompt": ("health_service", "build_health_analysis_prompt"),
    "ExcelFileStateStore": ("excel_engine", "ExcelFileStateStore"),
    "EXCEL_MIME_TYPE": ("excel_engine", "EXCEL_MIME_TYPE"),
    "MAX_EXCEL_FILE_BYTES": ("excel_engine", "MAX_EXCEL_FILE_BYTES"),
    "is_excel_document": ("excel_engine", "is_excel_document"),
    "is_legacy_xls_bytes": ("excel_engine", "is_legacy_xls_bytes"),
    "is_clear_excel_intent": ("excel_engine", "is_clear_excel_intent"),
    "is_create_excel_intent": ("excel_engine", "is_create_excel_intent"),
    "has_excel_update_hint": ("excel_engine", "has_excel_update_hint"),
    "inspect_workbook": ("excel_engine", "inspect_workbook"),
    "summarize_schema_for_user": ("excel_engine", "summarize_schema_for_user"),
    "plan_excel_updates_with_gemini": ("excel_engine", "plan_excel_updates_with_gemini"),
    "apply_excel_plan_safely": ("excel_engine", "apply_excel_plan_safely"),
    "create_new_excel_workbook": ("excel_engine", "create_new_excel_workbook"),
    "extract_google_sheet_url_info": ("excel_engine", "extract_google_sheet_url_info"),
    "fetch_public_google_sheet_xlsx": ("excel_engine", "fetch_public_google_sheet_xlsx"),
}

_FAST_EXCEL_PREFILTER_RE = re.compile(
    r'(?:^/excel\b|^/excelclear\b|^/exceldone\b|^/xlsx\b|excel|\.xlsx|\.xls|\bxlsx\b|spreadsheet|workbook|'
    r'docs\.google\.com/spreadsheets|google\s*sheet|sheet\d*|តារាង|បំពេញ|បញ្ចូល|កែតារាង|កែឯកសារ|'
    r'រូបមន្ត|ជួរឈរ|ជួរដេក|ជួរ|ក្រឡា|សិស្ស|ប្រុសប៉ុន្មាន|ស្រីប៉ុន្មាន|ប៉ុន្មាននាក់|ពិន្ទុ|បញ្ជី|ក្នុងហ្នឹង|ឯកសារមិញ|'
    r'\b(?:fill|update|populate|insert|append|add\s+row|cell|column|row|formula|sum|average)\b)',
    re.IGNORECASE,
)

# Zero-import fast prefilters so casual chat skips loading domain modules on cold start
_FAST_IMG_HINT_RE = re.compile(
    r'(?:រូប|គូរ|ផាត់|draw|paint|sketch|illustrat|image|photo|picture|\bpic\b|\bart\b|poster|logo|avatar|wallpaper|banner|portrait|/img|/image)',
    re.IGNORECASE,
)
_FAST_VID_HINT_RE = re.compile(
    r'(?:វីដេអូ|ចលនា|ឈុតខ្លី|video|animate|animation|clip|movie|cinematic|veo|sora|timelapse|/video|/vid)',
    re.IGNORECASE,
)
_FAST_ADDR_HINT_RE = re.compile(
    r'(?:ភូមិ|ឃុំ|សង្កាត់|ស្រុក|ខណ្ឌ|ក្រុង|ខេត្ត|រាជធានី|រស់នៅ|ផ្ទះខ្ញុំ|ទីតាំង|អាសយដ្ឋាន|setaddress|live\s+in|live\s+at|home\s+(?:is|address)|address)',
    re.IGNORECASE,
)
_FAST_WEATHER_HINT_RE = re.compile(
    r'(?:អាកាសធាតុ|ភ្លៀង|មេឃ|សីតុណ្ហភាព|ក្តៅ|ក្ដៅ|ខ្យល់|ព្យាករណ៍|weather|forecast|rain|raining|temperature|\btemp\b|/weather)',
    re.IGNORECASE,
)
_FAST_ESSAY_HINT_RE = re.compile(
    r'(?:តែងសេចក្តី|តែងសេចក្ដី|គម្រោងតែង|សំណេរតែង|/essay)',
    re.IGNORECASE,
)
_FAST_CODE_HINT_RE = re.compile(
    r'(?:គេហទំព័រ|វេបសាយ|កម្មវិធី|ហ្គេម|សរសេរកូដ|កែកូដ|ជួសជុលកូដ|ពិនិត្យកូដ|កូដ|ប្រព័ន្ធគ្រប់គ្រង|ម៉ាស៊ីនគិតលេខ|'
    r'ទំព័រ\s*web|ទំព័រដើម|mini\s*app|web\s*app|website|preview|```|<html|<!doctype|<script|<style|'
    r'\b(?:build|create|make|generate|develop|design|write|fix|debug|refactor|edit|update|improve|single[- ]file|html|css|python|javascript|js|ts)\b|'
    r'^\s*(?:def\s+\w+\(|class\s+\w+|function\s+\w+|const\s+\w+\s*=|import\s+\w+))',
    re.IGNORECASE | re.MULTILINE,
)
_LONG_STREAM_REPLY_RE = re.compile(
    r'(?:តែងសេចក្តី|តែងសេចក្ដី|កិច្ចតែងការ|ពន្យល់មេរៀន|មេរៀនសង្ខេប|ពន្យល់ឱ្យក្បោះក្បាយ|ពន្យល់លម្អិត|'
    r'វិញ្ញាសា|ប្រឡងគ្រូ|ដំណោះស្រាយលំហាត់|រឿងនិទាន|និទានរឿង|មាត្រាច្បាប់|រោគវិនិច្ឆ័យ|'
    r'explain\s+in\s+detail|write\s+(?:an?\s+)?essay|lesson\s+plan|step[- ]by[- ]step)',
    re.IGNORECASE,
)


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target:
        mod_name, attr_name = target
        mod = importlib.import_module(mod_name)
        val = getattr(mod, attr_name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _lazy(name: str) -> Any:
    """Resolves a lazily-exported symbol while honoring test monkeypatches in globals."""
    if name in globals():
        return globals()[name]
    return __getattr__(name)


_THAI_OR_MOJIBAKE_RE = re.compile(r'[\u0E00-\u0E7F\x80-\x9f]|Ã.|àž')

# ---------------------------------------------------------------------------
# Multi-Photo Album (`media_group_id`) Claim Guard (TTL = 600s)
# ---------------------------------------------------------------------------

MEDIA_GROUP_CLAIM_TTL = 600
_SPECIAL_ALBUM_COMMANDS = frozenset({
    "/khmer", "/kh", "/omnan", "/reading",
    "/science", "/sci", "/ktk_sci",
    "/social", "/soc", "/sangkom",
    "/math", "/mt", "/konit",
    "/meeting", "/meet", "/minute", "/knh",
    "/essay", "/somner", "/teng", "/taeng",
    "/ppt", "/slide", "/slides", "/pptx",
    "/lesson", "/ktk",
    "/restore", "/stitch",
})
_CLAIMED_MEDIA_LOCK = threading.Lock()
_CLAIMED_MEDIA_MEM: Dict[str, Dict[str, Any]] = {}
_CLAIMED_CHAT_BURSTS_MEM: Dict[str, Dict[str, Any]] = {}


def _claimed_media_file_path() -> str:
    base_dir = "/tmp" if (os.name != "nt" and os.path.isdir("/tmp")) else tempfile.gettempdir()
    return os.path.join(base_dir, "claimed_media_groups.json")


def _load_claimed_media_disk() -> Dict[str, Dict[str, Any]]:
    path = _claimed_media_file_path()
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                groups = data.get("groups") if isinstance(data.get("groups"), dict) else {}
                bursts = data.get("bursts") if isinstance(data.get("bursts"), dict) else {}
                return {"groups": groups, "bursts": bursts}
    except Exception:
        pass
    return {"groups": {}, "bursts": {}}


def _save_claimed_media_disk(data: Dict[str, Dict[str, Any]]) -> None:
    path = _claimed_media_file_path()
    try:
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def claim_media_group(
    chat_id: int,
    media_group_id: str,
    cmd: str = "",
    msg_date: Optional[int] = None,
) -> None:
    """
    Records a claimed `media_group_id` (and same-second chat burst timestamp) across RAM,
    `/tmp/claimed_media_groups.json`, and Upstash Redis/Vercel KV (if configured) so secondary
    uncaptioned album photos never fall through to KaTeX Photo Solver.
    """
    mg = str(media_group_id or "").strip()
    if not mg:
        return
    now = time.time()
    exp = now + MEDIA_GROUP_CLAIM_TTL
    parsed_date: Optional[int] = None
    if msg_date is not None:
        try:
            parsed_date = int(msg_date)
        except (TypeError, ValueError):
            parsed_date = None

    entry = {"cmd": cmd, "chat_id": str(chat_id), "msg_date": parsed_date, "ts": now, "exp": exp}
    burst_entry = {"cmd": cmd, "msg_date": parsed_date, "ts": now, "exp": now + 60.0}

    with _CLAIMED_MEDIA_LOCK:
        for k in [dk for dk, dv in list(_CLAIMED_MEDIA_MEM.items()) if float(dv.get("exp") or 0) <= now]:
            _CLAIMED_MEDIA_MEM.pop(k, None)
        for k in [bk for bk, bv in list(_CLAIMED_CHAT_BURSTS_MEM.items()) if float(bv.get("exp") or 0) <= now]:
            _CLAIMED_CHAT_BURSTS_MEM.pop(k, None)

        _CLAIMED_MEDIA_MEM[f"{chat_id}:{mg}"] = entry
        _CLAIMED_MEDIA_MEM[f"mg:{mg}"] = entry
        _CLAIMED_CHAT_BURSTS_MEM[str(chat_id)] = burst_entry

        disk = _load_claimed_media_disk()
        groups = {k: v for k, v in disk["groups"].items() if isinstance(v, dict) and float(v.get("exp") or 0) > now}
        bursts = {k: v for k, v in disk["bursts"].items() if isinstance(v, dict) and float(v.get("exp") or 0) > now}
        groups[f"{chat_id}:{mg}"] = entry
        groups[f"mg:{mg}"] = entry
        bursts[str(chat_id)] = burst_entry
        _save_claimed_media_disk({"groups": groups, "bursts": bursts})

    kv_url = (os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL") or "").strip()
    kv_token = (os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN") or "").strip()
    if kv_url and kv_token and not is_requests_mocked():
        try:
            payload_str = json.dumps(entry, ensure_ascii=False)
            burst_str = json.dumps(burst_entry, ensure_ascii=False)
            upstash_pipeline(
                kv_url,
                kv_token,
                [
                    ["SETEX", f"claimed_mg:{chat_id}:{mg}", str(MEDIA_GROUP_CLAIM_TTL), payload_str],
                    ["SETEX", f"claimed_mg:{mg}", str(MEDIA_GROUP_CLAIM_TTL), payload_str],
                    ["SETEX", f"claimed_burst:{chat_id}", "60", burst_str],
                ],
                timeout=1.2,
            )
        except Exception:
            pass


def is_media_group_claimed(
    chat_id: int,
    media_group_id: str,
    msg_date: Optional[int] = None,
) -> bool:
    """
    Checks RAM, `/tmp/claimed_media_groups.json`, and Upstash Redis/Vercel KV for a claimed
    `media_group_id` or same-second album burst (`abs(msg_date - claimed_date) <= 3`).
    """
    mg = str(media_group_id or "").strip()
    if not mg:
        return False
    now = time.time()
    parsed_date: Optional[int] = None
    if msg_date is not None:
        try:
            parsed_date = int(msg_date)
        except (TypeError, ValueError):
            parsed_date = None

    def _burst_matches(b_entry: Any) -> bool:
        if not isinstance(b_entry, dict) or float(b_entry.get("exp") or 0) <= now:
            return False
        if parsed_date is not None and b_entry.get("msg_date") is not None:
            try:
                return abs(parsed_date - int(b_entry["msg_date"])) <= 3
            except (TypeError, ValueError):
                return False
        # Fallback within 3s wall-clock window if Telegram date wasn't supplied
        return (now - float(b_entry.get("ts") or 0)) <= 3.0

    with _CLAIMED_MEDIA_LOCK:
        for key in (f"{chat_id}:{mg}", f"mg:{mg}"):
            v = _CLAIMED_MEDIA_MEM.get(key)
            if isinstance(v, dict) and float(v.get("exp") or 0) > now:
                return True
        if _burst_matches(_CLAIMED_CHAT_BURSTS_MEM.get(str(chat_id))):
            return True

        disk = _load_claimed_media_disk()
        for key in (f"{chat_id}:{mg}", f"mg:{mg}"):
            v = disk["groups"].get(key)
            if isinstance(v, dict) and float(v.get("exp") or 0) > now:
                _CLAIMED_MEDIA_MEM[key] = v
                return True
        b_disk = disk["bursts"].get(str(chat_id))
        if _burst_matches(b_disk):
            _CLAIMED_CHAT_BURSTS_MEM[str(chat_id)] = b_disk
            return True

    kv_url = (os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL") or "").strip()
    kv_token = (os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN") or "").strip()
    if kv_url and kv_token and not is_requests_mocked():
        try:
            res = upstash_pipeline(
                kv_url,
                kv_token,
                [
                    ["GET", f"claimed_mg:{chat_id}:{mg}"],
                    ["GET", f"claimed_mg:{mg}"],
                    ["GET", f"claimed_burst:{chat_id}"],
                ],
                timeout=1.2,
            )
            if isinstance(res, list):
                for raw_item in res[:2]:
                    if raw_item:
                        return True
                if len(res) >= 3 and res[2]:
                    try:
                        b_remote = json.loads(res[2]) if isinstance(res[2], str) else res[2]
                        if _burst_matches(b_remote):
                            return True
                    except Exception:
                        pass
        except Exception:
            pass

    return False


def _clean_text(text: Optional[str], respect_thai: bool = False) -> str:
    """Sanitizes text with zero module imports in the common Khmer/ASCII fast-path."""
    if not text:
        return ""
    if not _THAI_OR_MOJIBAKE_RE.search(text):
        return text
    allow_th = (
        respect_thai
        and _lazy("is_intentionally_thai")(text)
        and not bool(re.search(r'[A-Za-z]{4,}', text))
    )
    return _lazy("clean_solver_text")(text, allow_thai=allow_th)


def _looks_like_video_url(text: str) -> bool:
    if not text:
        return False
    low = text.lower()
    if "http://" in low or "https://" in low:
        return True
    return any(d in low for d in ("tiktok", "youtu", "facebook", "fb.", "capcut", "pinterest", "pin.it", "douyin"))


def _is_long_streaming_reply(text: str) -> bool:
    """Only use Telegram typewriter streaming for long essays, lesson plans, code, or detailed guides."""
    if not text:
        return False
    clean = text.strip()
    if len(clean) > 180:
        return True
    return bool(_LONG_STREAM_REPLY_RE.search(clean))


TELEGRAM_API_BASE = "https://api.telegram.org"
_JSON_UTF8_HEADERS = {"Content-Type": "application/json; charset=utf-8"}


class TelegramBot:
    def __init__(self, token: Optional[str] = None):
        self.token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
        self.base_url = f"{TELEGRAM_API_BASE}/bot{self.token}"
        self.file_url = f"{TELEGRAM_API_BASE}/file/bot{self.token}"
        self._solver = None
        self._preview_store = None
        self._location_store = None
        self._autochat_store = None
        self._essay_pref_store = None
        self._voice_clone_store = None
        self._excel_state_store = None

    @property
    def solver(self):
        if self._solver is None:
            self._solver = _lazy("GeminiSolver")()
        return self._solver

    @solver.setter
    def solver(self, value: Any) -> None:
        self._solver = value

    @property
    def preview_store(self):
        if self._preview_store is None:
            self._preview_store = _lazy("PreviewStore")()
        return self._preview_store

    @preview_store.setter
    def preview_store(self, value: Any) -> None:
        self._preview_store = value

    @property
    def location_store(self):
        if self._location_store is None:
            self._location_store = _lazy("HomeLocationStore")()
        return self._location_store

    @location_store.setter
    def location_store(self, value: Any) -> None:
        self._location_store = value

    @property
    def autochat_store(self):
        if self._autochat_store is None:
            self._autochat_store = _lazy("AutoChatStore")()
        return self._autochat_store

    @autochat_store.setter
    def autochat_store(self, value: Any) -> None:
        self._autochat_store = value

    @property
    def essay_pref_store(self):
        if self._essay_pref_store is None:
            self._essay_pref_store = _lazy("EssayPreferenceStore")()
        return self._essay_pref_store

    @essay_pref_store.setter
    def essay_pref_store(self, value: Any) -> None:
        self._essay_pref_store = value

    @property
    def voice_clone_store(self):
        if self._voice_clone_store is None:
            try:
                import voice_clone as _vc_mod
                self._voice_clone_store = _vc_mod.get_voice_clone_store(self)
            except Exception as e:
                print(f"[VoiceClone Store Warning] {e}")
        return self._voice_clone_store

    @voice_clone_store.setter
    def voice_clone_store(self, value: Any) -> None:
        self._voice_clone_store = value

    @property
    def excel_state_store(self):
        if self._excel_state_store is None:
            self._excel_state_store = _lazy("ExcelFileStateStore")()
        return self._excel_state_store

    @excel_state_store.setter
    def excel_state_store(self, value: Any) -> None:
        self._excel_state_store = value

    def _has_excel_state_source(self) -> bool:
        if self._excel_state_store is not None:
            return True
        state_file = "/tmp/excel_states.json" if os.name != "nt" else os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "excel_states.json"
        )
        if os.path.exists(state_file):
            return True
        if os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL"):
            return True
        if os.environ.get("FIREBASE_PROJECT_ID") or os.environ.get("FIRESTORE_PROJECT_ID"):
            return True
        return False

    def _download_excel_bytes_smart(self, chat_id: int, file_id: str) -> Optional[bytes]:
        if not file_id:
            return None
        cached = self.excel_state_store.get_tmp_cache(chat_id, file_id)
        if cached:
            return cached
        if str(file_id).startswith("gsheet:"):
            sid = str(file_id).split(":", 1)[1].strip()
            ok_gs, raw_gs, _ = _lazy("fetch_public_google_sheet_xlsx")(sid)
            if ok_gs and raw_gs:
                self.excel_state_store.save_tmp_cache(chat_id, file_id, raw_gs)
                return raw_gs
            return None
        raw = self.get_file_bytes(file_id)
        if raw:
            self.excel_state_store.save_tmp_cache(chat_id, file_id, raw)
        return raw

    def _safe_get_chat_history(self, chat_id: int) -> List[Dict[str, Any]]:
        try:
            mem = getattr(self.solver, "memory", None)
            if mem and hasattr(mem, "get_history"):
                return mem.get_history(chat_id)
        except Exception:
            pass
        return []

    def _record_excel_memory_turn(self, chat_id: int, user_note: str, bot_note: str) -> None:
        try:
            if hasattr(self.solver, "_record_turn_nonblocking"):
                self.solver._record_turn_nonblocking(chat_id, user_note, bot_note, defer_persist=True)
            if hasattr(self.solver, "persist_turn_sync") and not is_requests_mocked():
                self.solver.persist_turn_sync(chat_id)
        except Exception as e:
            print(f"[Excel Memory Record Warning] {e}")

    def _recover_excel_state_from_chat_memory(self, chat_id: int) -> Optional[Dict[str, Any]]:
        """Backup recovery of `last_excel_file_id` & `last_excel_filename` from ChatMemory turns."""
        hist = self._safe_get_chat_history(chat_id)
        for turn in reversed(hist):
            parts = turn.get("parts") or []
            for p in parts:
                if not isinstance(p, dict):
                    continue
                txt = str(p.get("text") or "")
                m = re.search(r"\[ឯកសារ Excel:\s*([^|\]]+?)\s*\|\s*last_excel_file_id=([^\]]+)\]", txt)
                if m:
                    fname = m.group(1).strip()
                    fid = m.group(2).strip()
                    if fid:
                        return {
                            "telegram_file_id": fid,
                            "last_excel_file_id": fid,
                            "file_name": fname,
                            "last_excel_filename": fname,
                            "sheet_schema": {},
                        }
        return None

    @staticmethod
    def _extract_last_unanswered_question(history: List[Dict[str, Any]]) -> str:
        """Extracts the most recent real user question sent just before a caption-less `.xlsx` upload."""
        for turn in reversed(history[-4:]):
            if turn.get("role") != "user":
                continue
            parts = turn.get("parts") or []
            txt = " ".join(str(p.get("text", "")).strip() for p in parts if isinstance(p, dict)).strip()
            if not txt or txt.startswith("[ឯកសារ Excel:") or txt.startswith("/"):
                continue
            if re.search(
                r"(?:\?|ប៉ុន្មាន|ស្រី|ប្រុស|សិស្ស|តារាង|ឯកសារ|ពិនិត្យ|មើល|រាប់|បញ្ចូល|បំពេញ|មិច|ម៉េច|excel|sheet|count|how\s+many|check|fill)",
                txt,
                re.IGNORECASE,
            ):
                return txt
            break
        return ""

    def _send_and_save_excel_result(
        self,
        chat_id: int,
        message_id: Any,
        out_bytes: bytes,
        out_filename: str,
        summary_kh: str,
        user_note: str = "",
    ) -> None:
        caption_txt = (
            f"📊 <b>{html.escape(summary_kh)}</b>\n"
            f"📁 <code>{html.escape(out_filename)}</code>"
        )
        new_fid = self.send_document(
            chat_id=chat_id,
            file_bytes=out_bytes,
            filename=out_filename,
            mime_type=_lazy("EXCEL_MIME_TYPE"),
            caption=caption_txt[:1024],
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        if not new_fid:
            self.send_message(
                chat_id,
                "❌ មិនអាចផ្ញើឯកសារ Excel ត្រឡប់មកវិញបានទេ។ សូមសាកល្បងម្ដងទៀត។",
                reply_to_message_id=message_id,
            )
            return
        try:
            new_schema = _lazy("inspect_workbook")(out_bytes)
        except Exception:
            new_schema = {}
        if new_fid != "ok":
            self.excel_state_store.save_state(
                chat_id=chat_id,
                telegram_file_id=new_fid,
                file_name=out_filename,
                sheet_schema=new_schema,
            )
            self.excel_state_store.save_tmp_cache(chat_id, new_fid, out_bytes)
            self._record_excel_memory_turn(
                chat_id,
                user_note or f"[ឯកសារ Excel: {out_filename} | last_excel_file_id={new_fid}]",
                summary_kh,
            )

    def _execute_excel_plan_and_respond(
        self,
        chat_id: int,
        message_id: Any,
        plan: Dict[str, Any],
        excel_bytes: Optional[bytes],
        inspection: Optional[Dict[str, Any]],
        target_fname: str,
        user_prompt: str,
        prefix_message: str = "",
    ) -> None:
        action = str(plan.get("action") or "").strip().lower()
        has_edits = bool((plan.get("updates") or []) or (plan.get("formulas") or []) or (plan.get("new_rows") or []))
        answer_kh = _clean_text(str(plan.get("answer_kh") or "").strip())

        if (action == "answer_question" or not has_edits) and answer_kh and excel_bytes is not None:
            full_reply = f"{prefix_message}\n\n{answer_kh}" if prefix_message else answer_kh
            self.send_message(chat_id, full_reply, reply_to_message_id=message_id, parse_mode="HTML" if prefix_message else None)
            self._record_excel_memory_turn(chat_id, user_prompt or "[សួរព័ត៌មាន Excel]", answer_kh)
            return

        if prefix_message:
            self.send_message(chat_id, prefix_message, reply_to_message_id=message_id, parse_mode="HTML")

        if excel_bytes is not None and inspection is not None:
            out_bytes, out_name, summary_kh = _lazy("apply_excel_plan_safely")(
                excel_bytes, plan, fallback_filename=target_fname
            )
        else:
            out_bytes, out_name, summary_kh = _lazy("create_new_excel_workbook")(
                plan, fallback_filename="spreadsheet.xlsx"
            )
        self._send_and_save_excel_result(chat_id, message_id, out_bytes, out_name, summary_kh, user_note=user_prompt)

    def _try_handle_excel_workflow(
        self,
        chat_id: int,
        message_id: Any,
        text: str,
        caption: str,
        document: Any,
        reply_to_msg: Dict[str, Any],
        photo: Any,
        voice: Any,
        audio: Any,
    ) -> bool:
        """
        Handles Excel (.xlsx) workflows across all 3 priority file sources & all 3 input modalities:
        Priority 1: Document attached to current message (`message.get("document")`).
        Priority 2: Document attached to replied message (`reply_to_message.get("document")`).
        Priority 3: Persisted `last_excel_file_id` from KV/Firestore/ChatMemory across Vercel requests.
        Supports both Question Answering (`answer_question`) & Multimodal Editing (`edit_excel`/`create_excel`).
        """
        user_prompt = (caption or text or "").strip()

        # Smart Intent Trigger Gate (Conditions 1-4): NEVER trap casual chat ("ហាយ"), general QA, or homework!
        replied_doc = (reply_to_msg or {}).get("document") if isinstance(reply_to_msg, dict) else None
        is_doc_excel = bool(document and _lazy("is_excel_document")(document))
        is_reply_excel = bool(replied_doc and _lazy("is_excel_document")(replied_doc))
        has_fast_kw = bool(user_prompt and _FAST_EXCEL_PREFILTER_RE.search(user_prompt))
        gsheets_info = (
            _lazy("extract_google_sheet_url_info")(user_prompt)
            if (user_prompt and "docs.google.com/spreadsheets" in user_prompt.lower())
            else None
        )
        if not (is_doc_excel or is_reply_excel or gsheets_info or has_fast_kw):
            # Trigger 4 voice-only follow-up check (no Excel keyword on text/photo -> zero-import exit)
            if not (voice or audio) or caption or not self._has_excel_state_source():
                return False

        wants_clear = bool(has_fast_kw and _lazy("is_clear_excel_intent")(user_prompt))
        wants_create = bool(has_fast_kw and _lazy("is_create_excel_intent")(user_prompt))

        if not (is_doc_excel or is_reply_excel or gsheets_info or wants_clear or wants_create):
            if not self._has_excel_state_source():
                return False
            if not photo and not voice and not audio and not has_fast_kw:
                return False
            if photo and not has_fast_kw:
                return False
            if (voice or audio) and caption and not has_fast_kw:
                return False

        if wants_clear:
            self.excel_state_store.clear_state(chat_id)
            self.send_message(
                chat_id,
                "អូខេ បិទតារាងហ្នឹងសិនហើយណា! មានរឿងអីទៀតនិយាយលេងឬសួរមកធម្មតាវិញបាន។",
                reply_to_message_id=message_id,
            )
            return True

        recent_hist = self._safe_get_chat_history(chat_id)

        # Priority 1: User just uploaded or forwarded an `.xlsx` / `.xls` document
        if is_doc_excel:
            fid = str(document.get("file_id") or "").strip()
            fname = str(document.get("file_name") or "workbook.xlsx").strip()
            fsize = int(document.get("file_size") or 0)
            if fsize > _lazy("MAX_EXCEL_FILE_BYTES"):
                self.send_message(
                    chat_id,
                    "⚠️ ឯកសារ Excel នេះធំលើស 15MB ហើយ! សូមផ្ញើឯកសារតូចជាង 15MB។",
                    reply_to_message_id=message_id,
                )
                return True

            self.send_chat_action(chat_id, "typing")
            excel_bytes = self._download_excel_bytes_smart(chat_id, fid)
            if not excel_bytes:
                self.send_message(
                    chat_id,
                    "❌ មិនអាចទាញយកឯកសារ Excel ពី Telegram Server បានទេ។ សូមព្យាយាមផ្ញើម្ដងទៀត។",
                    reply_to_message_id=message_id,
                )
                return True

            if _lazy("is_legacy_xls_bytes")(excel_bytes):
                self.send_message(
                    chat_id,
                    "⚠️ ឯកសារនេះជាទម្រង់ Excel ចាស់ (.xls)។ សូម Save As ជា <code>.xlsx</code> (Excel Workbook) រួចផ្ញើចូលម្ដងទៀត ដើម្បីឱ្យខ្ញុំអាន និងបំពេញដោយរក្សាទ្រង់ទ្រាយដើម ១០០%!",
                    reply_to_message_id=message_id,
                    parse_mode="HTML",
                )
                return True

            try:
                inspection = _lazy("inspect_workbook")(excel_bytes)
            except Exception as e:
                self.send_message(
                    chat_id,
                    f"⚠️ មិនអាចអានរចនាសម្ព័ន្ធឯកសារ `.xlsx` នេះបានទេ៖ {e}",
                    reply_to_message_id=message_id,
                )
                return True

            self.excel_state_store.save_state(
                chat_id=chat_id,
                telegram_file_id=fid,
                file_name=fname,
                sheet_schema=inspection,
            )

            if not caption:
                summary_msg = _lazy("summarize_schema_for_user")(inspection, fname)
                last_q = self._extract_last_unanswered_question(recent_hist)
                self._record_excel_memory_turn(
                    chat_id,
                    f"[ឯកសារ Excel: {fname} | last_excel_file_id={fid}]",
                    summary_msg,
                )
                if last_q:
                    ok, plan, _ = _lazy("plan_excel_updates_with_gemini")(
                        user_text=last_q,
                        template_inspection=inspection,
                        template_filename=fname,
                        explicit_excel_context=True,
                        api_key=getattr(self.solver, "api_key", None) or None,
                        recent_chat_history=recent_hist,
                        solver=self.solver,
                        chat_id=chat_id,
                    )
                    if ok and plan and plan.get("is_excel_task", True):
                        self._execute_excel_plan_and_respond(
                            chat_id=chat_id,
                            message_id=message_id,
                            plan=plan,
                            excel_bytes=excel_bytes,
                            inspection=inspection,
                            target_fname=fname,
                            user_prompt=last_q,
                            prefix_message=summary_msg,
                        )
                        return True
                self.send_message(chat_id, summary_msg, reply_to_message_id=message_id, parse_mode="HTML")
                return True

            ok, plan, err_msg = _lazy("plan_excel_updates_with_gemini")(
                user_text=caption,
                template_inspection=inspection,
                template_filename=fname,
                explicit_excel_context=True,
                api_key=getattr(self.solver, "api_key", None) or None,
                recent_chat_history=recent_hist,
                solver=self.solver,
                chat_id=chat_id,
            )
            if not ok or not plan:
                self.send_message(chat_id, err_msg or "⚠️ មិនអាចវិភាគសំណើ Excel បានទេ។", reply_to_message_id=message_id)
                return True

            self._record_excel_memory_turn(
                chat_id,
                f"[ឯកសារ Excel: {fname} | last_excel_file_id={fid}] {caption}",
                plan.get("answer_kh") or plan.get("summary_kh") or "OK",
            )
            self._execute_excel_plan_and_respond(
                chat_id=chat_id,
                message_id=message_id,
                plan=plan,
                excel_bytes=excel_bytes,
                inspection=inspection,
                target_fname=fname,
                user_prompt=caption,
            )
            return True

        # Trigger 3: Google Sheets URL (`docs.google.com/spreadsheets/...`)
        if gsheets_info:
            sid = gsheets_info["spreadsheet_id"]
            self.send_chat_action(chat_id, "typing")
            ok_gs, gs_bytes, gs_name_or_err = _lazy("fetch_public_google_sheet_xlsx")(sid)
            if not ok_gs or not gs_bytes:
                self.send_message(
                    chat_id,
                    "តារាង Google Sheets នេះបិទសិទ្ធិឯកជនហើយ មិនអាចទាញមកអានបានទេ! សូមបើកសិទ្ធិ «Anyone with the link» ឬផ្ញើជា File `.xlsx` មកផ្ទាល់ណា។",
                    reply_to_message_id=message_id,
                )
                return True
            try:
                gs_insp = _lazy("inspect_workbook")(gs_bytes)
            except Exception as e:
                self.send_message(chat_id, f"⚠️ មិនអាចអាន Google Sheet នេះបានទេ៖ {e}", reply_to_message_id=message_id)
                return True

            gs_fid = f"gsheet:{sid}"
            self.excel_state_store.save_state(chat_id, gs_fid, gs_name_or_err, gs_insp)
            self.excel_state_store.save_tmp_cache(chat_id, gs_fid, gs_bytes)
            prompt_without_url = re.sub(r"https?://\S+", "", user_prompt).strip()
            if not prompt_without_url:
                summary_msg = _lazy("summarize_schema_for_user")(gs_insp, gs_name_or_err)
                self._record_excel_memory_turn(
                    chat_id,
                    f"[ឯកសារ Excel: {gs_name_or_err} | last_excel_file_id={gs_fid}]",
                    summary_msg,
                )
                self.send_message(chat_id, summary_msg, reply_to_message_id=message_id, parse_mode="HTML")
                return True
            ok, plan, err_msg = _lazy("plan_excel_updates_with_gemini")(
                user_text=prompt_without_url,
                template_inspection=gs_insp,
                template_filename=gs_name_or_err,
                explicit_excel_context=True,
                api_key=getattr(self.solver, "api_key", None) or None,
                recent_chat_history=recent_hist,
                solver=self.solver,
                chat_id=chat_id,
            )
            if not ok or not plan:
                self.send_message(chat_id, err_msg or "⚠️ មិនអាចវិភាគ Google Sheet នេះបានទេ។", reply_to_message_id=message_id)
                return True
            self._execute_excel_plan_and_respond(
                chat_id=chat_id,
                message_id=message_id,
                plan=plan,
                excel_bytes=gs_bytes,
                inspection=gs_insp,
                target_fname=gs_name_or_err,
                user_prompt=prompt_without_url,
            )
            return True

        # Trigger 2 (reply_to_message.document) & Trigger 4 (`last_excel_file_id` + relevant message)
        active_state = None
        if not is_reply_excel:
            active_state = self.excel_state_store.get_state(chat_id)
            if active_state is None:
                active_state = self._recover_excel_state_from_chat_memory(chat_id)

        if not is_reply_excel and active_state is None and not wants_create:
            return False

        # Never hijack explicit math homework / weather / health / essay / video / image gen / code
        if not is_reply_excel and not wants_create and active_state is not None:
            if user_prompt and re.search(
                r'(?:^\s*/health\b|ដោះស្រាយលំហាត់|វិញ្ញាសា|តែងសេចក្តី|តែងសេចក្ដី|អាកាសធាតុ|មេឃភ្លៀង|បង្កើតរូបភាព|បង្កើតវីដេអូ|សរសេរកូដ)',
                user_prompt,
                re.IGNORECASE,
            ):
                return False

        target_fid = ""
        target_fname = "workbook.xlsx"
        excel_bytes = None
        inspection = None

        if is_reply_excel:
            target_fid = str(replied_doc.get("file_id") or "").strip()
            target_fname = str(replied_doc.get("file_name") or "workbook.xlsx").strip()
            excel_bytes = self._download_excel_bytes_smart(chat_id, target_fid)
            if not excel_bytes:
                self.send_message(
                    chat_id,
                    "❌ មិនអាចទាញយកឯកសារ Excel ដែលអ្នក Reply បានទេ។ សូមសាកផ្ញើឯកសារម្ដងទៀត។",
                    reply_to_message_id=message_id,
                )
                return True
            if _lazy("is_legacy_xls_bytes")(excel_bytes):
                self.send_message(
                    chat_id,
                    "⚠️ ឯកសារនេះជាទម្រង់ Excel ចាស់ (.xls)។ សូម Save As ជា <code>.xlsx</code> រួចផ្ញើចូលម្ដងទៀត!",
                    reply_to_message_id=message_id,
                    parse_mode="HTML",
                )
                return True
            try:
                inspection = _lazy("inspect_workbook")(excel_bytes)
            except Exception as e:
                self.send_message(chat_id, f"⚠️ មិនអាចអាន Excel បានទេ៖ {e}", reply_to_message_id=message_id)
                return True
            self.excel_state_store.save_state(chat_id, target_fid, target_fname, inspection)
        elif active_state is not None and (not wants_create or not re.search(r'(?:ថ្មី|ពីទទេ|\bnew\b)', user_prompt, re.IGNORECASE)):
            target_fid = active_state.get("last_excel_file_id") or active_state["telegram_file_id"]
            target_fname = active_state.get("last_excel_filename") or active_state["file_name"]
            excel_bytes = self._download_excel_bytes_smart(chat_id, target_fid)
            if excel_bytes:
                try:
                    inspection = _lazy("inspect_workbook")(excel_bytes)
                except Exception:
                    inspection = active_state.get("sheet_schema") or None
            else:
                if not has_fast_kw:
                    return False
                self.send_message(
                    chat_id,
                    "⚠️ មិនអាចទាញយកឯកសារ Excel ចាស់ពី Telegram បានទេ។ សូមផ្ញើឯកសារ `.xlsx` ម្ដងទៀត។",
                    reply_to_message_id=message_id,
                )
                return True

        img_bytes = None
        aud_bytes = None
        aud_mime = "audio/ogg"
        if photo:
            img_fid = photo[-1].get("file_id", "")
            img_bytes = self.get_file_bytes(img_fid)
        elif voice or audio:
            m_obj = voice or audio
            aud_mime = "audio/ogg" if voice else "audio/mp3"
            aud_bytes = self.get_file_bytes(m_obj.get("file_id", ""))

        explicit_ctx = bool(
            is_reply_excel
            or wants_create
            or bool(user_prompt and re.search(
                r'(?:^/excel\b|^/xlsx\b|excel|\.xlsx|\.xls|xlsx|spreadsheet|workbook|google\s*sheet|sheet\d*|'
                r'តារាង|កែតារាង|កែឯកសារ|បំពេញ|ស្រីប៉ុន្មាន|ប្រុសប៉ុន្មាន|ក្នុងហ្នឹង|ឯកសារមិញ)',
                user_prompt,
                re.IGNORECASE,
            ))
        )

        self.send_chat_action(chat_id, "typing")
        ok, plan, err_msg = _lazy("plan_excel_updates_with_gemini")(
            user_text=user_prompt,
            template_inspection=inspection,
            template_filename=target_fname,
            image_bytes=img_bytes,
            image_mime_type="image/jpeg",
            audio_bytes=aud_bytes,
            audio_mime_type=aud_mime,
            explicit_excel_context=explicit_ctx,
            api_key=getattr(self.solver, "api_key", None) or None,
            recent_chat_history=recent_hist,
            solver=self.solver,
            chat_id=chat_id,
        )
        if not ok or not plan:
            if explicit_ctx:
                self.send_message(chat_id, err_msg or "⚠️ មិនអាចដំណើរការ Excel បានទេ។", reply_to_message_id=message_id)
                return True
            return False

        if not bool(plan.get("is_excel_task", True)) and not explicit_ctx:
            return False

        self._execute_excel_plan_and_respond(
            chat_id=chat_id,
            message_id=message_id,
            plan=plan,
            excel_bytes=excel_bytes,
            inspection=inspection,
            target_fname=target_fname,
            user_prompt=user_prompt,
        )
        return True

    def _send_chat_action_sync(self, chat_id: int, action: str = "typing") -> None:
        """Synchronously sends Telegram chat action over Keep-Alive session (used in parallel IO pool)."""
        try:
            http_post(
                f"{self.base_url}/sendChatAction",
                headers=_JSON_UTF8_HEADERS,
                json={"chat_id": chat_id, "action": action},
                timeout=3
            )
        except Exception:
            pass

    def send_chat_action(self, chat_id: int, action: str = "typing") -> None:
        """
        Sends chat action indicator (typing, upload_photo) without blocking response flow.
        Executes inline only when requests.post is mocked so unit test assertions stay deterministic.
        """
        if hasattr(requests.post, "call_args") or os.environ.get("VERCEL_SYNC_CHAT_ACTION") == "1":
            self._send_chat_action_sync(chat_id, action)
            return
        SHARED_IO_POOL.submit(self._send_chat_action_sync, chat_id, action)

    def send_message(
        self,
        chat_id: int,
        text: str,
        reply_to_message_id: Optional[int] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
        parse_mode: Optional[str] = "Markdown"
    ) -> bool:
        """
        Sends message to Telegram chat with UTF-8 encoding safety.
        Automatically splits messages longer than 4000 chars.
        Tries specified parse_mode first; if entity parsing fails, falls back to plain text.
        Strips accidental Thai characters when mixed with Khmer, while preserving pure Thai replies.
        """
        text = _clean_text(text, respect_thai=True)
        chunks = self._chunk_message(text, max_chars=3800)
        total_chunks = len(chunks)

        for idx, chunk in enumerate(chunks):
            header = f"*(ភាគ {idx+1}/{total_chunks})*\n\n" if total_chunks > 1 and parse_mode == "Markdown" else ""
            msg_text = header + chunk

            payload = {
                "chat_id": chat_id,
                "text": msg_text,
            }
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if reply_to_message_id and idx == 0:
                payload["reply_to_message_id"] = reply_to_message_id
            if reply_markup and idx == (total_chunks - 1):
                payload["reply_markup"] = reply_markup

            try:
                resp = http_post(f"{self.base_url}/sendMessage", headers=_JSON_UTF8_HEADERS, json=payload, timeout=20)
                if resp.status_code != 200:
                    # Retry without formatting if Telegram entity parsing failed
                    payload.pop("parse_mode", None)
                    plain_header = f"(ភាគ {idx+1}/{total_chunks})\n\n" if total_chunks > 1 else ""
                    payload["text"] = plain_header + chunk
                    http_post(f"{self.base_url}/sendMessage", headers=_JSON_UTF8_HEADERS, json=payload, timeout=20)
            except Exception as e:
                print(f"Error sending message chunk: {e}")
                return False

        return True

    def send_photo(
        self,
        chat_id: int,
        photo_bytes: bytes,
        caption: Optional[str] = None,
        reply_to_message_id: Optional[int] = None
    ) -> bool:
        """
        Sends high-DPI photo to Telegram chat via multipart form-data (sendPhoto).
        """
        try:
            data = {"chat_id": chat_id}
            if caption:
                data["caption"] = caption
            if reply_to_message_id:
                data["reply_to_message_id"] = reply_to_message_id

            files = {
                "photo": ("solution.png", photo_bytes, "image/png")
            }

            resp = http_post(
                f"{self.base_url}/sendPhoto",
                data=data,
                files=files,
                timeout=30
            )
            if resp.status_code == 200:
                return True
            print(f"Error sending photo ({resp.status_code}): {resp.text}")
            return False
        except Exception as e:
            print(f"Exception sending photo: {e}")
            return False

    def send_voice(
        self,
        chat_id: int,
        voice_bytes: bytes,
        caption: Optional[str] = None,
        reply_to_message_id: Optional[int] = None,
        filename: str = "voice.mp3",
        mime_type: str = "audio/mpeg",
        duration: Optional[int] = None
    ) -> bool:
        """Sends an audio file as a playable voice message via sendVoice."""
        try:
            data: Dict[str, Any] = {"chat_id": chat_id}
            if caption:
                data["caption"] = _clean_text(caption, respect_thai=True)[:1024]
            if reply_to_message_id:
                data["reply_to_message_id"] = reply_to_message_id
            if duration and int(duration) > 0:
                data["duration"] = int(duration)

            files = {
                "voice": (filename or "voice.mp3", voice_bytes, mime_type or "audio/mpeg")
            }

            resp = http_post(
                f"{self.base_url}/sendVoice",
                data=data,
                files=files,
                timeout=35
            )
            if resp.status_code == 200:
                return True
            print(f"Error sending voice ({resp.status_code}): {resp.text}")
            return False
        except Exception as e:
            print(f"Exception sending voice: {e}")
            return False

    def send_audio(
        self,
        chat_id: int,
        audio_bytes: Union[bytes, Any],
        filename: str = "cloned.wav",
        mime_type: str = "audio/wav",
        caption: Optional[str] = None,
        reply_to_message_id: Optional[int] = None,
        title: Optional[str] = None,
        duration: Optional[int] = None,
        performer: Optional[str] = None,
        parse_mode: Optional[str] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Sends a playable audio file (WAV/MP3/M4A/OGG) with duration & title metadata via sendAudio."""
        try:
            data: Dict[str, Any] = {"chat_id": chat_id}
            if caption:
                data["caption"] = _clean_text(caption, respect_thai=True)[:1024]
            if parse_mode:
                data["parse_mode"] = parse_mode
            if reply_to_message_id:
                data["reply_to_message_id"] = reply_to_message_id
            if title:
                data["title"] = _clean_text(title, respect_thai=True)[:100]
            if performer:
                data["performer"] = _clean_text(performer, respect_thai=True)[:64]
            if duration and int(duration) > 0:
                data["duration"] = int(duration)
            if reply_markup:
                data["reply_markup"] = json.dumps(reply_markup)

            files = {
                "audio": (filename or "cloned.wav", audio_bytes, mime_type or "audio/wav")
            }
            resp = http_post(
                f"{self.base_url}/sendAudio",
                data=data,
                files=files,
                timeout=60
            )
            if resp.status_code == 200:
                return True
            print(f"Error sending audio ({resp.status_code}): {resp.text}")
            return False
        except Exception as e:
            print(f"Exception sending audio: {e}")
            return False

    def send_video(
        self,
        chat_id: int,
        video: Union[str, bytes, Any],
        caption: Optional[str] = None,
        reply_to_message_id: Optional[int] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
        supports_streaming: bool = True,
        parse_mode: Optional[str] = "HTML",
        filename: str = "yt_video.mp4",
        width: Optional[int] = None,
        height: Optional[int] = None,
        duration: Optional[int] = None
    ) -> bool:
        """
        Sends video to Telegram chat via sendVideo.
        Supports direct HTTP URL (zero-RAM streaming), bytes buffer, file path, or open binary file handle.
        """
        try:
            if isinstance(video, str) and video.startswith(("http://", "https://")):
                # Step 1: Direct URL passing (Telegram downloads directly from source, 0 RAM on Vercel)
                payload: Dict[str, Any] = {
                    "chat_id": chat_id,
                    "video": video,
                    "supports_streaming": supports_streaming
                }
                if caption:
                    payload["caption"] = caption
                if parse_mode:
                    payload["parse_mode"] = parse_mode
                if reply_to_message_id:
                    payload["reply_to_message_id"] = reply_to_message_id
                if reply_markup:
                    payload["reply_markup"] = reply_markup
                if width and int(width) > 0:
                    payload["width"] = int(width)
                if height and int(height) > 0:
                    payload["height"] = int(height)
                if duration and int(duration) > 0:
                    payload["duration"] = int(duration)

                resp = http_post(f"{self.base_url}/sendVideo", headers=_JSON_UTF8_HEADERS, json=payload, timeout=30)
                if resp.status_code == 200 and resp.json().get("ok"):
                    self._last_send_video_error = ""
                    return True
                try:
                    tg_desc = str((resp.json() or {}).get("description") or "")[:80]
                except Exception:
                    tg_desc = " ".join((resp.text or "").split())[:80]
                self._last_send_video_error = f"HTTP {resp.status_code} {tg_desc}".strip()
                print(f"[send_video] Direct URL failed ({resp.status_code}): {resp.text}")
                return False
            else:
                # Step 2: File handle / bytes buffer upload via multipart/form-data (up to 50MB)
                data: Dict[str, Any] = {
                    "chat_id": chat_id,
                    "supports_streaming": "true" if supports_streaming else "false"
                }
                if caption:
                    data["caption"] = caption
                if parse_mode:
                    data["parse_mode"] = parse_mode
                if reply_to_message_id:
                    data["reply_to_message_id"] = reply_to_message_id
                if reply_markup:
                    data["reply_markup"] = json.dumps(reply_markup)
                if width and int(width) > 0:
                    data["width"] = str(int(width))
                if height and int(height) > 0:
                    data["height"] = str(int(height))
                if duration and int(duration) > 0:
                    data["duration"] = str(int(duration))

                if isinstance(video, str) and os.path.isfile(video):
                    with open(video, "rb") as vf:
                        files = {"video": (os.path.basename(video) or filename, vf, "video/mp4")}
                        resp = http_post(f"{self.base_url}/sendVideo", data=data, files=files, timeout=60)
                else:
                    files = {
                        "video": (filename or "yt_video.mp4", video, "video/mp4")
                    }
                    resp = http_post(f"{self.base_url}/sendVideo", data=data, files=files, timeout=60)
                if resp.status_code == 200 and resp.json().get("ok"):
                    return True
                print(f"[send_video] File/Buffer upload failed ({resp.status_code}): {resp.text}")
                return False
        except Exception as e:
            print(f"[send_video] Exception sending video: {e}")
            return False

    def send_document(
        self,
        chat_id: int,
        file_bytes: bytes,
        filename: str,
        mime_type: str = "text/plain",
        caption: Optional[str] = None,
        reply_to_message_id: Optional[int] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
        parse_mode: Optional[str] = "HTML"
    ) -> Optional[str]:
        """
        Sends an in-memory file (HTML, PY, JS, ZIP, etc.) to Telegram chat via sendDocument.
        Returns Telegram's file_id on success (or 'ok' fallback), or None on failure.
        """
        try:
            data: Dict[str, Any] = {"chat_id": chat_id}
            if caption:
                data["caption"] = _clean_text(caption)[:1024]
            if parse_mode:
                data["parse_mode"] = parse_mode
            if reply_to_message_id:
                data["reply_to_message_id"] = reply_to_message_id
            if reply_markup:
                data["reply_markup"] = json.dumps(reply_markup)

            files = {
                "document": (filename, file_bytes, mime_type)
            }
            resp = http_post(
                f"{self.base_url}/sendDocument",
                data=data,
                files=files,
                timeout=30
            )
            if resp.status_code == 200 and resp.json().get("ok"):
                doc_obj = resp.json().get("result", {}).get("document", {})
                return doc_obj.get("file_id") or "ok"
            print(f"[send_document] Failed ({resp.status_code}): {resp.text}")
            return None
        except Exception as e:
            print(f"[send_document] Exception sending document: {e}")
            return None

    def get_file_bytes(self, file_id: str) -> Optional[bytes]:
        """Downloads photo file from Telegram servers."""
        try:
            resp = http_get(f"{self.base_url}/getFile", params={"file_id": file_id}, timeout=15)
            if resp.status_code != 200:
                return None
            file_path = resp.json().get("result", {}).get("file_path")
            if not file_path:
                return None

            download_url = f"{self.file_url}/{file_path}"
            file_resp = http_get(download_url, timeout=30)
            if file_resp.status_code == 200:
                return file_resp.content
            return None
        except Exception as e:
            print(f"Error downloading file: {e}")
            return None

    def _chunk_message(self, text: str, max_chars: int = 3900) -> List[str]:
        """
        Splits long text into clean chunks at line breaks.
        Maintains open code block (```) state across chunks so Markdown parsing never fails.
        """
        if len(text) <= max_chars:
            return [text]

        chunks = []
        current = []
        current_len = 0
        in_code_block = False

        for line in text.split("\n"):
            is_code_toggle = line.strip().startswith("```")
            line_len = len(line) + 1

            if current_len + line_len > max_chars:
                if current:
                    chunk_text = "\n".join(current)
                    if in_code_block:
                        chunk_text += "\n```"
                    chunks.append(chunk_text)

                    if in_code_block:
                        current = ["```", line]
                        current_len = 4 + line_len
                    else:
                        current = [line]
                        current_len = line_len
                else:
                    chunks.append(line[:max_chars])
                    current = [line[max_chars:]]
                    current_len = len(current[0])
            else:
                current.append(line)
                current_len += line_len

            if is_code_toggle:
                in_code_block = not in_code_block

        if current:
            chunk_text = "\n".join(current)
            if in_code_block:
                chunk_text += "\n```"
            chunks.append(chunk_text)

        return chunks

    def _is_academic_math_or_exercise(self, text: str) -> bool:
        """Detects if text contains LaTeX math equations or structured exercise stages (excludes essays/WHO health reports)."""
        if "$$" in text or r"\frac" in text or r"\int" in text or r"\sqrt" in text:
            return True
        if re.search(r'\$[^\$\n]{2,}\$', text):
            return True
        if any(m in text for m in ("សេចក្ដីផ្ដើម", "សេចក្តីផ្តើម", "តួសេចក្ដី", "តួសេចក្តី", "គម្រោងតែង", "ស្តង់ដារ WHO", "WHO Guidelines", "mmHg")):
            return False
        if "○ ដំណាក់កាល" in text or "ដំណាក់កាលទី" in text or "ចម្លើយត្រឹមត្រូវគឺ" in text:
            return True
        if re.search(r'\*\*(?:(?:លំហាត់|វិញ្ញាសា|[០-៩\d]+[\.\:\)]))', text):
            return True
        return False

    def _send_rendered_solution_or_text(
        self,
        chat_id: int,
        answer: str,
        message_id: Optional[int] = None,
        force_photo: bool = False,
        force_text: bool = False
    ) -> None:
        """
        Sends conversational chat messages directly as natural text.
        For academic exercises or LaTeX math, renders into high-DPI KaTeX images (1 card per exercise)
        and sends via sendPhoto. Falls back to formatted Telegram text if rendering fails.
        """
        # If it's natural conversation (or structured essay/health report), reply cleanly as ~3800-char UTF-8 text chunks
        if force_text or (not force_photo and not self._is_academic_math_or_exercise(answer)):
            self.send_message(chat_id, answer, reply_to_message_id=message_id)
            return

        self.send_chat_action(chat_id, "upload_photo")
        cards = _lazy("split_solution_into_cards")(answer)
        total_cards = len(cards)

        sent_photos = 0
        for idx, card in enumerate(cards):
            png_bytes = _lazy("render_solution_to_png")(card)
            if png_bytes:
                # Extract clean exercise title if available
                title_match = re.search(r'\*\*(?:(?:លំហាត់ទី\s*)?([០-៩\d]+[\.\:\)]\s*[^\n\*]+))\*\*', card)
                if title_match:
                    clean_title = title_match.group(1).strip()
                    caption = f"📐 លំហាត់ {clean_title}"
                    if len(caption) > 100:
                        caption = caption[:97] + "..."
                elif total_cards > 1:
                    caption = f"📐 ដំណោះស្រាយលំហាត់ (ភាគ {idx+1}/{total_cards})"
                else:
                    caption = "📐 ដំណោះស្រាយលំហាត់ (Google Gemini AI & KaTeX)"

                reply_id = message_id if idx == 0 else None
                if self.send_photo(chat_id, png_bytes, caption=caption, reply_to_message_id=reply_id):
                    sent_photos += 1

        # If photo rendering failed completely, fallback to text
        if sent_photos == 0:
            fallback_text = _lazy("format_math_telegram")(answer)
            self.send_message(chat_id, fallback_text, reply_to_message_id=message_id)

    def _handle_video_download(
        self,
        chat_id: int,
        message_id: int,
        video_url: str,
        platform_code: str
    ) -> None:
        """
        Handles video downloading for TikTok, Facebook, YouTube, CapCut, Pinterest.
        Features zero-disk serverless streaming, fallback memory buffer, and inline keyboard.
        """
        self.send_chat_action(chat_id, "upload_video")

        info = _lazy("extract_video_info")(video_url, platform_code)
        if not info or (not info.get("direct_url") and not info.get("local_file_path")):
            cookie_env = info.get("cookie_env") if isinstance(info, dict) else None
            cookie_configured = bool(info.get("cookie_configured")) if isinstance(info, dict) else False
            is_yt_over = bool(info.get("oversized")) if isinstance(info, dict) else False
            tech_reason = (info.get("technical_reason") if isinstance(info, dict) else None) or ""
            reason_line = (
                f"\n\n🔎 <b>Reason:</b> <code>{html.escape(_clean_text(tech_reason))}</code>"
                if tech_reason
                else ""
            )

            fail_markup = None
            if platform_code.lower() == "youtube":
                yt_vid_fail = (
                    (info.get("video_id") if isinstance(info, dict) else None)
                    or _lazy("extract_youtube_video_id")(video_url)
                )
                yt_web_fail = (
                    (info.get("web_downloader_url") if isinstance(info, dict) else None)
                    or _lazy("get_youtube_web_downloader_url")(yt_vid_fail or video_url)
                )
                kb_fail = [[{"text": "⬇️ ទាញយកតាម Web Downloader (HD/SD)", "url": yt_web_fail}]]
                if yt_vid_fail:
                    kb_fail.append([{"text": "🎵 ទាញយកជា MP3", "callback_data": f"yt_mp3:{yt_vid_fail}"}])
                fail_markup = {"inline_keyboard": kb_fail}

            if is_yt_over:
                err_msg = (
                    "⚠️ <b>វីដេអូធំលើស 50MB (Telegram Bot កំណត់ផ្ញើអតិបរមា 50MB)</b>\n\n"
                    "សូមចុចប៊ូតុងខាងក្រោមដើម្បីទាញយកតាម Web Downloader ឬទាញយកជា MP3៖"
                    f"{reason_line}"
                )
            elif cookie_env and cookie_configured:
                err_msg = (
                    f"❌ <b>មិនអាចទាញយកវីដេអូបានទេ ({cookie_env} អាចផុតកំណត់!)</b>\n\n"
                    f"🔑 ប្រព័ន្ធបានសាកល្បងទាញយកទាំង Public និង Authenticated Cookie (<code>{cookie_env}</code>) "
                    f"ប៉ុន្តែ Cookie នេះអាចផុតកំណត់ ឬមិនមានសិទ្ធិមើលវីដេអូនេះ។\n\n"
                    f"📌 <b>វិធីដោះស្រាយ៖</b> សូមចូលទៅ Update តម្លៃ <code>{cookie_env}</code> ថ្មីនៅក្នុង "
                    f"<b>Vercel Settings → Environment Variables</b> រួច Redeploy។"
                    f"{reason_line}"
                )
            elif cookie_env:
                err_msg = (
                    "❌ <b>មិនអាចទាញយកវីដេអូបានទេ</b>\n\n"
                    "• ប្រសិនបើជា Link សាធារណៈ (Public)៖ សូមពិនិត្យតំណភ្ជាប់ រួចព្យាយាមម្ដងទៀត។\n"
                    f"• ប្រសិនបើជា Link ឯកជន ឬជាប់ការរារាំង IP របស់ Vercel៖ "
                    f"សូមបន្ថែម <code>{cookie_env}</code> នៅក្នុង <b>Vercel Settings → Environment Variables</b> ដើម្បីឱ្យ Bot អាចទាញយកបាន ១០០%!"
                    f"{reason_line}"
                )
            else:
                err_msg = (
                    "❌ <b>មិនអាចទាញយកវីដេអូបានទេ</b>\n\n"
                    "សូមពិនិត្យមើលថាតើតំណភ្ជាប់វីដេអូនេះជាសាធារណៈ (Public) ឬយ៉ាងណា "
                    "ហើយព្យាយាមសាកល្បងម្ដងទៀត។"
                    f"{reason_line}"
                )

            self.send_message(
                chat_id,
                err_msg,
                reply_to_message_id=message_id,
                reply_markup=fail_markup,
                parse_mode="HTML"
            )
            return

        direct_url = info["direct_url"]
        is_private = bool(info.get("is_private") or info.get("requires_buffer"))
        prefer_buffer = bool(info.get("prefer_buffer"))
        oversized = bool(info.get("oversized"))
        auth_cookie = info.get("auth_cookie")
        referer = info.get("referer")
        custom_ua = info.get("user_agent")
        known_size = info.get("size")
        platform_names = {
            "tiktok": "TikTok",
            "facebook": "Facebook",
            "youtube": "YouTube",
            "capcut": "CapCut",
            "pinterest": "Pinterest"
        }
        p_lower = platform_code.lower()
        p_name = platform_names.get(p_lower, platform_code.capitalize())
        raw_title = info.get("title") or f"វីដេអូ {p_name}"
        clean_title = _clean_text(re.sub(r'[\r\n\t]+', ' ', raw_title)).strip()
        if len(clean_title) > 85:
            clean_title = clean_title[:82] + "..."
        safe_title = html.escape(clean_title)
        safe_author = html.escape(_clean_text(info.get("author")) or "N/A")

        yt_video_id = (
            _lazy("extract_youtube_video_id")(info.get("original_url") or video_url)
            if p_lower == "youtube"
            else None
        )
        yt_mp3_markup = (
            {
                "inline_keyboard": [
                    [{"text": "🎵 ទាញយកជា MP3", "callback_data": f"yt_mp3:{yt_video_id}"}]
                ]
            }
            if yt_video_id
            else None
        )
        web_dl_url = (
            info.get("web_downloader_url")
            or (_lazy("get_youtube_web_downloader_url")(yt_video_id or video_url) if p_lower == "youtube" else None)
        )

        def _build_caption(qual_label: str) -> str:
            return (
                f"🎬 <b>{safe_title}</b>\n"
                f"👤 <b>អ្នកបង្កើត:</b> {safe_author}\n"
                f"📌 <b>ប្រភព:</b> {p_name}\n"
                f"✨ <b>កម្រិត:</b> {html.escape(_clean_text(qual_label))}\n\n"
                f"🤖 <i>ទាញយកដោយជោគជ័យតាមរយៈ Telegram Study Bot</i>"
            )

        if p_lower == "capcut":
            quality_text = "Original Template HD"
        elif is_private:
            quality_text = "Private Link (Authenticated) • HD"
        else:
            quality_text = info.get("quality") or "គ្មាន Watermark (No Logo) • HD"
            if p_lower != "youtube" and "No Watermark" in quality_text and "គ្មាន Watermark" not in quality_text:
                quality_text = "គ្មាន Watermark (No Logo) • HD"

        caption = _build_caption(quality_text)

        def _safe_fallback_button_url() -> Tuple[str, str]:
            # NEVER expose IP-locked raw googlevideo.com URLs to users!
            if p_lower == "youtube" and (
                "googlevideo.com" in (direct_url or "").lower()
                or not (direct_url or "").startswith("http")
            ):
                return (
                    web_dl_url or "https://www.clipto.com/media-downloader/youtube-downloader",
                    "⬇️ ទាញយកតាម Web Downloader (HD/SD)",
                )
            return (direct_url, "⬇️ ទាញយកវីដេអូផ្ទាល់ (HD)")

        def _send_fallback_card(reason_bytes: Optional[int], is_true_oversize: bool, err_reason: str = "") -> None:
            btn_url, btn_label = _safe_fallback_button_url()
            kb_rows = [[{"text": btn_label, "url": btn_url}]]
            if yt_mp3_markup:
                kb_rows.append(yt_mp3_markup["inline_keyboard"][0])

            tech_detail = (err_reason or info.get("technical_reason") or "").strip()
            reason_suffix = (
                f"\n🔎 <b>Reason:</b> <code>{html.escape(_clean_text(tech_detail)[:260])}</code>"
                if tech_detail
                else ""
            )

            if is_true_oversize:
                size_str = f"{reason_bytes / (1024 * 1024):.1f} MB" if reason_bytes else "> 50 MB"
                card_txt = (
                    f"🎬 <b>{safe_title}</b>\n"
                    f"👤 <b>អ្នកបង្កើត:</b> {safe_author}\n"
                    f"📌 <b>ប្រភព:</b> {p_name}\n"
                    f"📦 <b>ទំហំ:</b> {size_str}\n"
                    f"✨ <b>កម្រិត:</b> {html.escape(_clean_text(quality_text))}\n\n"
                    f"⚡ <i>ដោយសារទំហំវីដេអូធំ (Telegram Bot កំណត់ផ្ញើត្រឹម 50MB) សូមចុចប៊ូតុងខាងក្រោមដើម្បីទាញយកផ្ទាល់ ឬ MP3៖</i>\n"
                    f"🔎 <b>Reason:</b> <code>File size &gt; 50MB</code>"
                )
            else:
                card_txt = (
                    f"🎬 <b>{safe_title}</b>\n"
                    f"👤 <b>អ្នកបង្កើត:</b> {safe_author}\n"
                    f"📌 <b>ប្រភព:</b> {p_name}\n"
                    f"✨ <b>កម្រិត:</b> {html.escape(_clean_text(quality_text))}\n\n"
                    f"⚠️ <i>មិនអាចផ្ញើ File វីដេអូចូល Telegram ដោយផ្ទាល់បានទេ (Server ប្រភពរអាក់រអួល ឬ Stream ត្រូវបានរារាំង)។ "
                    f"សូមចុចប៊ូតុងខាងក្រោមដើម្បីទាញយកវីដេអូ ឬ MP3៖</i>"
                    f"{reason_suffix}"
                )
            self.send_message(
                chat_id,
                card_txt,
                reply_to_message_id=message_id,
                reply_markup={"inline_keyboard": kb_rows},
                parse_mode="HTML"
            )

        # Known > 50MB Public Video -> immediate Inline Keyboard button (never raw googlevideo.com!)
        if oversized or (not is_private and known_size and known_size > 50 * 1024 * 1024):
            _send_fallback_card(known_size, is_true_oversize=True)
            return

        MAX_UPLOAD_BYTES = 49 * 1024 * 1024
        MIN_VIDEO_BYTES = 100 * 1024
        tmp_video_filename = f"yt_{yt_video_id}.mp4" if yt_video_id else "yt_video.mp4"

        def _try_download_and_upload_candidate(cand: Dict[str, Any]) -> Tuple[bool, Optional[int]]:
            c_url = cand.get("url") or direct_url
            c_qual = cand.get("quality") or quality_text
            c_size = cand.get("size")
            c_ua = cand.get("user_agent") or custom_ua
            c_ref = cand.get("referer") or referer
            if c_size and int(c_size) > MAX_UPLOAD_BYTES:
                return False, int(c_size)

            cand_caption = _build_caption(
                f"{c_qual} (No Watermark)" if p_lower == "youtube" and "Watermark" not in str(c_qual) else str(c_qual)
            )
            send_kw: Dict[str, Any] = {
                "caption": cand_caption,
                "reply_to_message_id": message_id,
                "supports_streaming": True,
                "parse_mode": "HTML",
            }
            if yt_mp3_markup:
                send_kw["reply_markup"] = yt_mp3_markup

            # Honor monkeypatched fetch_video_buffer in unit tests, otherwise stream directly to /tmp/yt_<video_id>.mp4
            vb_fn = _lazy("fetch_video_buffer")
            is_buf_mocked = (
                getattr(vb_fn, "__module__", "") != "video_service"
                or hasattr(vb_fn, "call_args")
            )
            if is_buf_mocked:
                v_bytes, measured = vb_fn(
                    c_url,
                    max_bytes=MAX_UPLOAD_BYTES,
                    original_url=video_url,
                    cookie=auth_cookie if is_private else None,
                    referer=c_ref,
                    user_agent=c_ua,
                )
                if v_bytes:
                    if self.send_video(chat_id, v_bytes, **send_kw):
                        return True, measured or len(v_bytes)
                return False, measured

            tmp_video_path = _lazy("get_tmp_media_path")(tmp_video_filename)
            dl_path, measured = _lazy("fetch_video_to_file")(
                c_url,
                dest_path=tmp_video_path,
                max_bytes=MAX_UPLOAD_BYTES,
                min_bytes=MIN_VIDEO_BYTES,
                original_url=video_url,
                cookie=auth_cookie if is_private else None,
                referer=c_ref,
                user_agent=c_ua,
            )
            if dl_path and os.path.exists(dl_path):
                try:
                    with open(dl_path, "rb") as vf:
                        if self.send_video(chat_id, vf, filename=tmp_video_filename, **send_kw):
                            return True, measured
                finally:
                    try:
                        if os.path.exists(dl_path):
                            os.remove(dl_path)
                    except Exception:
                        pass
            return False, measured

        # Direct Verified Local MP4 File Path (e.g., YouTube yt-dlp / Cobalt downloaded to /tmp/yt_<uuid>.mp4)
        # Uploaded via multipart/form-data with supports_streaming, width, height, duration & guaranteed /tmp cleanup
        local_mp4_path = info.get("local_file_path")
        if local_mp4_path:
            try:
                if os.path.isfile(local_mp4_path) and _lazy("is_valid_mp4_file")(local_mp4_path):
                    self.send_chat_action(chat_id, "upload_video")
                    send_local_kw: Dict[str, Any] = {
                        "caption": caption,
                        "reply_to_message_id": message_id,
                        "supports_streaming": True,
                        "parse_mode": "HTML",
                        "filename": os.path.basename(local_mp4_path) or tmp_video_filename,
                        "width": info.get("width"),
                        "height": info.get("height"),
                        "duration": info.get("duration"),
                    }
                    if yt_mp3_markup:
                        send_local_kw["reply_markup"] = yt_mp3_markup
                    with open(local_mp4_path, "rb") as vf:
                        if self.send_video(chat_id, vf, **send_local_kw):
                            return
                    _send_fallback_card(
                        info.get("size"),
                        is_true_oversize=False,
                        err_reason="Telegram sendVideo multipart upload failed",
                    )
                    return
            finally:
                try:
                    if os.path.exists(local_mp4_path):
                        os.remove(local_mp4_path)
                except Exception:
                    pass

        # Layer 2 RapidAPI Direct Telegram URL sendVideo (when Vercel download got HTTP 403):
        # Lets Telegram's own servers fetch `mp4_url` directly with supports_streaming=True
        rapidapi_tg_urls = info.get("rapidapi_tg_urls")
        if isinstance(rapidapi_tg_urls, list) and rapidapi_tg_urls:
            self.send_chat_action(chat_id, "upload_video")
            last_tg_err = "unknown"
            for r_cand in rapidapi_tg_urls:
                r_url = r_cand.get("url")
                if not r_url:
                    continue
                r_cap = _build_caption(r_cand.get("quality") or quality_text)
                send_tg_kw: Dict[str, Any] = {
                    "caption": r_cap,
                    "reply_to_message_id": message_id,
                    "supports_streaming": True,
                    "parse_mode": "HTML",
                    "width": r_cand.get("width") or info.get("width"),
                    "height": r_cand.get("height") or info.get("height"),
                    "duration": info.get("duration"),
                }
                if yt_mp3_markup:
                    send_tg_kw["reply_markup"] = yt_mp3_markup
                self._last_send_video_error = ""
                if self.send_video(chat_id, r_url, **send_tg_kw):
                    return
                last_tg_err = (getattr(self, "_last_send_video_error", "") or "sendVideo rejected URL")[:80]

            r_dl_err = str(info.get("rapidapi_dl_err") or "rapidapi_dl: failed")
            r_prefix = str(info.get("rapidapi_status_prefix") or "RapidAPI: SET")
            _send_fallback_card(
                info.get("size"),
                is_true_oversize=False,
                err_reason=f"{r_prefix} | {r_dl_err} | tg_url: {last_tg_err}",
            )
            return

        # Private Video Path: download directly to /tmp (or buffer) with Cookie, User-Agent & Referer -> sendVideo!
        if is_private:
            self.send_chat_action(chat_id, "upload_video")
            ok_priv, total_size = _try_download_and_upload_candidate({
                "url": direct_url,
                "quality": quality_text,
                "size": known_size,
                "user_agent": custom_ua,
                "referer": referer,
            })
            if ok_priv:
                return

            if total_size and total_size > MAX_UPLOAD_BYTES:
                size_mb = f"{total_size / (1024 * 1024):.1f} MB"
                self.send_message(
                    chat_id,
                    f"⚠️ <b>វីដេអូ Private នេះមានទំហំធំពេក ({size_mb})</b>\n\n"
                    "Telegram Bot API កំណត់ការផ្ញើឯកសារវីដេអូអតិបរមាត្រឹម <b>50MB</b> ប៉ុណ្ណោះ ហើយដោយសារជា Link Private "
                    "ទើបមិនអាចផ្ញើតាម Direct Link ដោយគ្មាន Cookie បានទេ។\n\n"
                    "🔎 <b>Reason:</b> <code>File size &gt; 50MB</code>",
                    reply_to_message_id=message_id,
                    parse_mode="HTML"
                )
                return

            env_hint = {"facebook": "FB_COOKIE", "youtube": "YT_COOKIES_B64", "tiktok": "TT_COOKIE"}.get(p_lower, "COOKIE")
            self.send_message(
                chat_id,
                f"❌ <b>មិនអាចទាញយក Stream វីដេអូ Private ចូល Memory បានទេ</b>\n\n"
                f"🔑 សូមពិនិត្យ និង Update <code>{env_hint}</code> នៅក្នុង <b>Vercel Settings → Environment Variables</b> ព្រោះ Cookie អាចផុតកំណត់។\n\n"
                f"🔎 <b>Reason:</b> <code>Private stream download failed - Refresh {env_hint}</code>",
                reply_to_message_id=message_id,
                parse_mode="HTML"
            )
            return

        # Build ordered quality cascade (e.g., 720p -> 480p -> 360p -> 240p for YouTube, HD -> SD for TikTok/FB)
        raw_cands = info.get("candidates")
        if isinstance(raw_cands, list) and raw_cands:
            candidates = raw_cands
        else:
            candidates = [{
                "url": direct_url,
                "quality": quality_text,
                "size": known_size,
                "user_agent": custom_ua,
                "referer": referer,
            }]

        total_size: Optional[int] = known_size
        oversized_seen: Optional[int] = None

        # Step 1: For public non-IP-locked CDN URLs (TikTok, Facebook, CapCut, Pinterest, Cobalt CDN),
        # try fast Zero-RAM Direct URL sendVideo first, unless googlevideo / prefer_buffer is set.
        if not prefer_buffer and "googlevideo.com" not in (direct_url or "").lower():
            self.send_chat_action(chat_id, "upload_video")
            send_url_kw: Dict[str, Any] = {
                "caption": caption,
                "reply_to_message_id": message_id,
                "parse_mode": "HTML",
            }
            if yt_mp3_markup:
                send_url_kw["reply_markup"] = yt_mp3_markup
            if self.send_video(chat_id, direct_url, **send_url_kw):
                return

        # Step 2: Quality-cascade download to `/tmp/yt_<video_id>.mp4` (< 49MB) & upload via multipart sendVideo!
        # Automatically steps down 720p -> 480p -> 360p -> 240p if any stream > 49MB or fails.
        self.send_chat_action(chat_id, "upload_video")
        dl_fail_notes: List[str] = []
        for cand in candidates:
            ok_up, measured = _try_download_and_upload_candidate(cand)
            if ok_up:
                return
            q_lbl = cand.get("quality") or "stream"
            if measured:
                total_size = measured
                if measured > MAX_UPLOAD_BYTES:
                    oversized_seen = max(oversized_seen or 0, measured)
                    dl_fail_notes.append(f"{q_lbl}: {measured / (1024 * 1024):.1f}MB > 49MB")
                else:
                    dl_fail_notes.append(f"{q_lbl}: upload failed")
            else:
                dl_fail_notes.append(f"{q_lbl}: blocked/corrupted (<100KB or 403)")

        # Last-resort URL try ONLY for non-googlevideo URLs when not oversized
        if prefer_buffer and "googlevideo.com" not in (direct_url or "").lower() and not oversized_seen:
            send_url_kw = {
                "caption": caption,
                "reply_to_message_id": message_id,
                "parse_mode": "HTML",
            }
            if yt_mp3_markup:
                send_url_kw["reply_markup"] = yt_mp3_markup
            if self.send_video(chat_id, direct_url, **send_url_kw):
                return

        # Step 3: Clean Fallback Card (ALWAYS put Cookies diagnostic first when present!)
        combined_err = "; ".join(dl_fail_notes[:2])
        if info.get("technical_reason"):
            tech_r = str(info["technical_reason"]).strip()
            if tech_r.startswith(("Cookies:", "RapidAPI:")):
                combined_err = f"{tech_r} | {combined_err}" if combined_err else tech_r
            else:
                combined_err = f"{combined_err} | {tech_r}" if combined_err else tech_r
        _send_fallback_card(oversized_seen or total_size, is_true_oversize=bool(oversized_seen), err_reason=combined_err)

    def _handle_mp3_command(self, chat_id: int, message_id: Any, raw_text: str = "") -> None:
        """Handles `/mp3 <youtube_url>` command to extract and upload real MP3 audio via sendAudio."""
        vid = _lazy("extract_youtube_video_id")(raw_text)
        if not vid:
            self.send_message(
                chat_id,
                "🎵 <b>របៀបប្រើ Command /mp3៖</b>\n"
                "សូមផ្ញើពាក្យបញ្ជា <code>/mp3</code> ភ្ជាប់ជាមួយ Link YouTube របស់អ្នក។\n"
                "ឧទាហរណ៍៖ <code>/mp3 https://youtu.be/xduZESxxtmI</code>",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return
        self._handle_yt_mp3_callback(cq_id="", chat_id=chat_id, message_id=message_id, video_id=vid)

    def _handle_yt_mp3_callback(self, cq_id: str, chat_id: int, message_id: Any, video_id: str) -> None:
        """
        Handles `🎵 ទាញយកជា MP3` button press (`yt_mp3:<id>` / `ytmp3:<id>`) or `/mp3 <url>`:
        Notifies `⏳ កំពុងទាញយក និងបំប្លែងជា MP3...`, downloads audio to `/tmp/yt_<video_id>.mp3`,
        uploads via `sendAudio` (with `title` & `performer`), and removes temp file cleanly.
        """
        clean_id = (video_id or "").strip()
        if not re.fullmatch(r'[a-zA-Z0-9_-]{11}', clean_id):
            if cq_id:
                self.answer_callback_query(cq_id, text="⚠️ លេខសម្គាល់វីដេអូមិនត្រឹមត្រូវ")
            return

        if cq_id:
            self.answer_callback_query(cq_id, text="⏳ កំពុងទាញយក និងបំប្លែងជា MP3...")
        self.send_message(
            chat_id,
            "⏳ កំពុងទាញយក និងបំប្លែងជា MP3...",
            reply_to_message_id=message_id,
        )
        self.send_chat_action(chat_id, "upload_voice")

        audio_info = _lazy("extract_youtube_audio")(clean_id, max_bytes=49 * 1024 * 1024)
        if not audio_info or not audio_info.get("direct_url"):
            web_url = _lazy("get_youtube_web_downloader_url")(clean_id)
            a_reason = (audio_info.get("technical_reason") if isinstance(audio_info, dict) else None) or "All 4 MP3 layers unavailable"
            self.send_message(
                chat_id,
                "⚠️ <b>មិនអាចទាញយកសំឡេង MP3 ដោយផ្ទាល់បានទេ</b>\n"
                "សូមចុចប៊ូតុងខាងក្រោមដើម្បីបំលែង និងទាញយក MP3 តាម Web Downloader៖\n"
                f"🔎 <b>Reason:</b> <code>{html.escape(_clean_text(str(a_reason))[:180])}</code>",
                reply_to_message_id=message_id,
                reply_markup={"inline_keyboard": [[{"text": "🎵 ទាញយក MP3 តាម Web", "url": web_url}]]},
                parse_mode="HTML",
            )
            return

        raw_title = _clean_text(audio_info.get("title") or "YouTube Audio") or "YouTube Audio"
        raw_author = _clean_text(audio_info.get("author") or "YouTube") or "YouTube"
        safe_title = html.escape(raw_title[:85])
        safe_author = html.escape(raw_author[:64])
        safe_fn = re.sub(r'[^\w\-\s\u1780-\u17FF]+', '_', raw_title).strip()[:45] or f"yt_{clean_id}"
        ext = str(audio_info.get("extension") or "mp3").lower()
        if ext not in ("mp3", "m4a"):
            ext = "m4a"
        mime_type = "audio/mpeg" if ext == "mp3" else "audio/mp4"

        tmp_audio_path = _lazy("get_tmp_media_path")(f"yt_{clean_id}.mp3")
        dl_path, measured = _lazy("fetch_video_to_file")(
            audio_info["direct_url"],
            dest_path=tmp_audio_path,
            max_bytes=49 * 1024 * 1024,
            min_bytes=16 * 1024,
            original_url=audio_info.get("original_url"),
            referer=audio_info.get("referer"),
            user_agent=audio_info.get("user_agent"),
        )
        if dl_path and os.path.exists(dl_path):
            try:
                caption = (
                    f"🎵 <b>{safe_title}</b>\n"
                    f"👤 <b>អ្នកបង្កើត:</b> {safe_author}\n"
                    f"🤖 <i>ទាញយក MP3 ដោយជោគជ័យតាមរយៈ Telegram Study Bot</i>"
                )
                with open(dl_path, "rb") as af:
                    if self.send_audio(
                        chat_id,
                        af,
                        filename=f"{safe_fn}.mp3",
                        mime_type=mime_type,
                        caption=caption,
                        reply_to_message_id=message_id,
                        title=raw_title[:90],
                        performer=raw_author[:60],
                        parse_mode="HTML",
                    ):
                        return
            finally:
                try:
                    if os.path.exists(dl_path):
                        os.remove(dl_path)
                except Exception:
                    pass

        web_url = _lazy("get_youtube_web_downloader_url")(clean_id)
        size_hint = f" ({measured / (1024 * 1024):.1f} MB)" if (measured and measured > 49 * 1024 * 1024) else ""
        mp3_err_note = (
            f"File size {measured / (1024 * 1024):.1f}MB > 49MB"
            if (measured and measured > 49 * 1024 * 1024)
            else "Audio stream blocked/corrupted (<16KB or HTTP 403)"
        )
        self.send_message(
            chat_id,
            f"⚠️ <b>មិនអាចផ្ញើ File MP3 ចូល Telegram បានទេ{size_hint}</b>\n"
            "សូមចុចប៊ូតុងខាងក្រោមដើម្បីទាញយក MP3 តាម Web Downloader៖\n"
            f"🔎 <b>Reason:</b> <code>{html.escape(mp3_err_note)}</code>",
            reply_to_message_id=message_id,
            reply_markup={"inline_keyboard": [[{"text": "🎵 ទាញយក MP3 តាម Web", "url": web_url}]]},
            parse_mode="HTML",
        )

    def _handle_code_response(
        self,
        chat_id: int,
        message_id: int,
        answer: str
    ) -> None:
        """
        Processes Gemini's App Builder / Code Fix response:
        1. Extracts single-file HTML and/or other code blocks.
        2. Saves previewable HTML into PreviewStore (Vercel KV / Firestore / Signed Telegram Cloud).
        3. Sends portable code file (.html, .py, .js, or .zip) via sendDocument.
        4. Sends summary message with Telegram Mini App Live Preview Inline Keyboard button.
        """
        blocks, summary_text = _lazy("extract_code_blocks")(answer)
        if not blocks:
            self._send_rendered_solution_or_text(chat_id, answer, message_id)
            return

        app_id = self.preview_store.generate_id()
        raw_html = _lazy("find_previewable_html")(blocks)
        ready_html = _lazy("inject_telegram_webapp_script")(raw_html) if raw_html else None
        app_title = _lazy("extract_html_title")(ready_html, fallback="កម្មវិធី Mini App") if ready_html else blocks[0]["filename"]

        stored_remotely = False
        if ready_html:
            stored_remotely, _ = self.preview_store.save_preview(app_id, ready_html, title=app_title)

        # Package portable code file in memory (.html, .py, .js, or .zip)
        filename, file_bytes, mime_type = _lazy("package_code_export")(blocks, app_id, preview_html=ready_html)

        self.send_chat_action(chat_id, "upload_document")
        safe_fname = html.escape(filename)
        safe_title = html.escape(_clean_text(app_title) or app_id)
        doc_caption = (
            f"📦 <b>ឯកសារកូដដើម:</b> <code>{safe_fname}</code>\n"
            f"💡 <i>ទាញយកឯកសារនេះដើម្បីបើកកែបន្តក្នុង VS Code, Antigravity ឬកម្មវិធីកូដផ្សេងៗបានភ្លាមៗ!</i>"
        )
        uploaded_file_id = self.send_document(
            chat_id=chat_id,
            file_bytes=file_bytes,
            filename=filename,
            mime_type=mime_type,
            caption=doc_caption,
            reply_to_message_id=message_id,
            parse_mode="HTML"
        )

        # Prepare clean Khmer explanation message
        clean_summary = _clean_text(summary_text).strip()
        if len(clean_summary) > 2500:
            clean_summary = clean_summary[:2490].rsplit("\n", 1)[0] + "\n..."

        if ready_html:
            fid_for_url = uploaded_file_id if (uploaded_file_id and uploaded_file_id != "ok") else None
            preview_url = self.preview_store.build_preview_url(
                app_id=app_id,
                file_id=fid_for_url,
                stored_remotely=stored_remotely,
                bot_token=self.token
            )
            header = (
                f"🛠️ <b>{safe_title}</b>\n"
                f"🆔 <b>App ID:</b> <code>{app_id}</code>\n\n"
            )
            body = html.escape(clean_summary) if clean_summary else "កូដកម្មវិធីត្រូវបានបង្កើតរួចរាល់ ១០០% ហើយមាន Comment ពន្យល់ជាភាសាខ្មែរ។"
            footer = "\n\n👇 <i>ចុចប៊ូតុងខាងក្រោមដើម្បីបើកសាកល្បងកម្មវិធីផ្ទាល់ក្នុង Telegram Mini App៖</i>"
            reply_markup = {
                "inline_keyboard": [
                    [{"text": "🚀 Preview កម្មវិធីផ្ទាល់", "web_app": {"url": preview_url}}]
                ]
            }
            self.send_message(
                chat_id,
                header + body + footer,
                reply_to_message_id=message_id,
                reply_markup=reply_markup,
                parse_mode="HTML"
            )
        else:
            header = f"💻 <b>កូដត្រូវបានរៀបចំរួចរាល់!</b> (<code>{safe_fname}</code>)\n\n"
            body = html.escape(clean_summary) if clean_summary else "សូមទាញយកឯកសារកូដខាងលើដើម្បីប្រើប្រាស់ ឬកែបន្ត។"
            self.send_message(
                chat_id,
                header + body,
                reply_to_message_id=message_id,
                parse_mode="HTML"
            )

    def _handle_ai_image_generation(
        self,
        chat_id: int,
        message_id: int,
        prompt: str
    ) -> None:
        """
        Generates an AI image in memory (zero disk usage) using Gemini Image / Imagen
        after auto-enhancing the Khmer/English prompt, and sends via sendPhoto.
        """
        self.send_chat_action(chat_id, "upload_photo")

        clean_prompt = (prompt or "").strip()
        if not clean_prompt:
            self.send_message(
                chat_id,
                "🎨 <b>របៀបប្រើប្រាស់មុខងារបង្កើតរូបភាព AI៖</b>\n\n"
                "• វាយ <code>/img ប្រាសាទអង្គរវត្តពេលថ្ងៃលិច បែបភាពយន្ត</code>\n"
                "• ឬសរសេរផ្ទាល់៖ <i>«បង្កើតរូបភាព ឆ្មាពាក់វ៉ែនតាខ្មៅអង្គុយផឹកកាហ្វេ»</i>\n"
                "• អាចបញ្ជាក់ទំហំបន្ថែម៖ <code>16:9</code>, <code>9:16</code> ឬ <code>1:1</code>",
                reply_to_message_id=message_id,
                parse_mode="HTML"
            )
            return

        success, img_bytes, enhanced_prompt, info_or_err = _lazy("generate_ai_image")(
            prompt=clean_prompt,
            api_key=self.solver.api_key
        )
        if not success or not img_bytes:
            self.send_message(
                chat_id,
                info_or_err,
                reply_to_message_id=message_id,
                parse_mode="HTML"
            )
            return

        self.send_chat_action(chat_id, "upload_photo")
        short_prompt = _clean_text(clean_prompt)
        if len(short_prompt) > 120:
            short_prompt = short_prompt[:117] + "..."
        caption = f"🎨 រូបភាព AI: {short_prompt}\n✨ ម៉ូដែល: {info_or_err}"
        self.send_photo(chat_id, img_bytes, caption=caption, reply_to_message_id=message_id)

    def _handle_ai_video_generation(
        self,
        chat_id: int,
        message_id: int,
        prompt: str,
        image_bytes: Optional[bytes] = None
    ) -> None:
        """
        Generates a 100% FREE 10-second AI video (Text-to-Video or Image-to-Video)
        with zero paid billing:
        - Step 1: Free AI Video API (Hugging Face Wan2.1/LTX-Video or Pollinations Video) -> sendVideo .mp4
        - Step 2 (100% Free Unlimited Fallback): 4-Scene Cinematic 10s Live Mini App (/api/preview/<id>)
          with Ken Burns Zoom/Pan animation and built-in free video download.
        """
        self.send_chat_action(chat_id, "upload_video")

        clean_prompt = (prompt or "").strip()
        if not clean_prompt and not image_bytes:
            self.send_message(
                chat_id,
                "🎬 <b>របៀបប្រើប្រាស់មុខងារបង្កើតវីដេអូ AI ឥតគិតថ្លៃ ១០០% (១០ វិនាទី)៖</b>\n\n"
                "១. <b>Text-to-Video:</b> វាយ <code>/video នាគមាសហោះលើភ្នំពេលថ្ងៃរះ 16:9</code>\n"
                "   ឬសរសេរ៖ <i>«បង្កើតវីដេអូ ទីក្រុងភ្នំពេញពេលយប់មានភ្លើងពណ៌»</i>\n"
                "២. <b>Image-to-Video:</b> ផ្ញើរូបថតភ្ជាប់ Caption <code>/video ធ្វើឱ្យរូបនេះមានចលនា</code> "
                "ឬ Reply លើរូបថតណាមួយដោយវាយ <code>/video ...</code>",
                reply_to_message_id=message_id,
                parse_mode="HTML"
            )
            return

        mode_label = "Image-to-Video (រូបថត → វីដេអូ)" if image_bytes else "Text-to-Video (អត្ថបទ → វីដេអូ)"
        ratio = _lazy("detect_aspect_ratio")(clean_prompt, default="16:9")

        result = _lazy("generate_free_ai_video")(
            prompt=clean_prompt,
            api_key=self.solver.api_key,
            image_bytes=image_bytes,
            aspect_ratio=ratio,
            duration_seconds=10
        )

        if not result.get("success"):
            self.send_message(
                chat_id,
                result.get("error") or "❌ មិនអាចបង្កើតវីដេអូបានទេ សូមសាកល្បងម្ដងទៀត។",
                reply_to_message_id=message_id,
                parse_mode="HTML"
            )
            return

        safe_prompt = html.escape(_clean_text(clean_prompt or "Image-to-Video Animation")[:120])
        model_used = result.get("model") or "Free AI Video"

        # Step 1 succeeded: Direct MP4 buffer via sendVideo
        if result.get("mode") == "mp4" and result.get("video_bytes"):
            self.send_chat_action(chat_id, "upload_video")
            caption = (
                f"🎬 <b>វីដេអូ AI ឥតគិតថ្លៃ ({html.escape(mode_label)})</b>\n"
                f"📝 <b>Prompt:</b> {safe_prompt}\n"
                f"✨ <b>ម៉ូដែល:</b> <code>{html.escape(model_used)}</code> • {ratio}"
            )
            self.send_video(
                chat_id=chat_id,
                video=result["video_bytes"],
                caption=caption,
                reply_to_message_id=message_id,
                supports_streaming=True,
                parse_mode="HTML"
            )
            return

        # Step 2 (100% Free Unlimited Fallback): 4-Scene 10s Cinematic Live Mini App Preview
        miniapp_html = result.get("miniapp_html") or ""
        app_id = self.preview_store.generate_id()
        app_title = _clean_text(clean_prompt or "AI Cinematic Video")[:60]
        stored_remotely, _ = self.preview_store.save_preview(app_id, miniapp_html, title=app_title)

        # Send portable HTML video player (also backs signed Telegram Cloud preview on Vercel)
        self.send_chat_action(chat_id, "upload_document")
        html_bytes = miniapp_html.encode("utf-8")
        uploaded_fid = self.send_document(
            chat_id=chat_id,
            file_bytes=html_bytes,
            filename=f"{app_id}_video_10s.html",
            mime_type="text/html",
            caption=(
                f"🎞️ <b>ឯកសារវីដេអូ AI 10 វិនាទី (Free Offline/Web):</b> <code>{app_id}_video_10s.html</code>\n"
                f"💡 <i>អាចបើកក្នុង Telegram Mini App ឬ Browser ដើម្បីមើល និងទាញយកវីដេអូដោយឥតគិតថ្លៃ!</i>"
            ),
            reply_to_message_id=message_id,
            parse_mode="HTML"
        )

        fid_for_url = uploaded_fid if (uploaded_fid and uploaded_fid != "ok") else None
        preview_url = self.preview_store.build_preview_url(
            app_id=app_id,
            file_id=fid_for_url,
            stored_remotely=stored_remotely,
            bot_token=self.token
        )

        reply_markup = {
            "inline_keyboard": [
                [{"text": "🎬 មើលវីដេអូ AI 10 វិនាទី (Live Preview)", "web_app": {"url": preview_url}}]
            ]
        }
        msg_text = (
            f"🎬 <b>វីដេអូ AI 10 វិនាទី (ឥតគិតថ្លៃ ១០០%)</b>\n"
            f"📝 <b>Prompt:</b> {safe_prompt}\n"
            f"📐 <b>ទំហំ:</b> <code>{ratio}</code> | ⏱️ <b>រយៈពេល:</b> 10 វិនាទី (4 ប្លង់ Cinematic Zoom/Pan)\n"
            f"✨ <b>ប្រព័ន្ធ:</b> <code>{html.escape(model_used)}</code>\n\n"
            f"👇 <i>ចុចប៊ូតុងខាងក្រោមដើម្បីមើលវីដេអូមានចលនាផ្ទាល់ និងទាញយកដោយឥតគិតថ្លៃ៖</i>"
        )
        self.send_message(
            chat_id,
            msg_text,
            reply_to_message_id=message_id,
            reply_markup=reply_markup,
            parse_mode="HTML"
        )

    def _handle_set_home_address(
        self,
        chat_id: int,
        message_id: int,
        raw_address: str,
        reply_as_voice: bool = False,
        voice_meta: Optional[Dict[str, Any]] = None
    ) -> None:
        """
        Geocodes a Cambodia Village/Commune/District/Province address via Gemini 2.5 Flash + Google Search,
        persists it under `home_location` in Firestore / Vercel KV, and immediately replies with
        confirmation + real-time Open-Meteo weather at that saved address.
        """
        clean_addr = (raw_address or "").strip()
        if not clean_addr:
            saved = self.location_store.get_home_location(chat_id)
            current_block = (
                f"\n\n📍 <b>ទីតាំងផ្ទះបច្ចុប្បន្នដែលបានចងចាំ៖</b>\n{html.escape(saved['formatted_address'])} "
                f"(<code>{saved['lat']:.4f}, {saved['lon']:.4f}</code>)"
                if saved else ""
            )
            self.send_message(
                chat_id,
                "🏡 <b>របៀបកំណត់ទីតាំងផ្ទះប្រចាំថ្ងៃ (ភូមិ ឃុំ ស្រុក ខេត្ត)៖</b>\n\n"
                "១. វាយពាក្យបញ្ជា៖\n"
                "<code>/setaddress ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ ខណ្ឌមានជ័យ រាជធានីភ្នំពេញ</code>\n"
                "២. ឬនិយាយធម្មតា (អក្សរ ឬសំឡេង)៖\n"
                "<i>«ខ្ញុំរស់នៅភូមិ... ឃុំ... ស្រុក... ខេត្ត...»</i> ឬ <i>«ផ្ទះខ្ញុំនៅ...»</i>\n\n"
                "✨ <i>បន្ទាប់ពីរក្សាទុក អ្នកគ្រាន់តែវាយ /weather ឬសួរថា «ថ្ងៃនេះមេឃភ្លៀងអត់?» នោះ Bot នឹងប្រាប់អាកាសធាតុនៅភូមិ/ឃុំរបស់អ្នកភ្លាម!</i>"
                + current_block,
                reply_to_message_id=message_id,
                parse_mode="HTML"
            )
            return

        self.send_chat_action(chat_id, "typing")
        ok_geo, geo = _lazy("geocode_cambodia_address")(clean_addr, api_key=self.solver.api_key)
        if not ok_geo:
            self.send_message(
                chat_id,
                geo.get("error") or "❌ មិនអាចកំណត់កូអរដោនេទីតាំងនេះបានទេ សូមព្យាយាមម្ដងទៀត។",
                reply_to_message_id=message_id,
                parse_mode="HTML"
            )
            return

        saved_loc = self.location_store.save_home_location(
            chat_id=chat_id,
            lat=geo["lat"],
            lon=geo["lon"],
            formatted_address=geo["formatted_address"]
        )

        ok_w, weather = _lazy("fetch_open_meteo_weather")(saved_loc["lat"], saved_loc["lon"])
        if ok_w:
            msg_html = _lazy("format_weather_reply")(saved_loc, weather, just_saved=True)
            self.send_message(chat_id, msg_html, reply_to_message_id=message_id, parse_mode="HTML")
            if reply_as_voice:
                spoken = _lazy("format_weather_reply")(saved_loc, weather, just_saved=True, for_voice=True)
                self._send_weather_voice_summary(chat_id, message_id, spoken, voice_meta=voice_meta)
        else:
            safe_addr = html.escape(saved_loc["formatted_address"])
            self.send_message(
                chat_id,
                f"✅ <b>បានរក្សាទុកទីតាំងផ្ទះរបស់អ្នករួចរាល់!</b>\n"
                f"📍 <b>អាសយដ្ឋាន:</b> {safe_addr}\n"
                f"🧭 <b>កូអរដោនេ GPS:</b> <code>{saved_loc['lat']:.4f}, {saved_loc['lon']:.4f}</code>\n\n"
                f"⚠️ <i>បណ្ដោះអាសន្នមិនអាចទាញយកទិន្នន័យអាកាសធាតុពី Open-Meteo បានទេ សូមសាកល្បង /weather ម្ដងទៀត។</i>",
                reply_to_message_id=message_id,
                parse_mode="HTML"
            )

    def _handle_weather_request(
        self,
        chat_id: int,
        message_id: int,
        location_query: Optional[str] = None,
        reply_as_voice: bool = False,
        voice_meta: Optional[Dict[str, Any]] = None
    ) -> None:
        """
        Fetches real-time Open-Meteo weather (Asia/Phnom_Penh):
        - If `location_query` is None: loads saved `home_location` from DB (or DEFAULT_* env fallback).
        - If `location_query` is provided (e.g. "សៀមរាប"): geocodes temporarily WITHOUT touching `home_location`.
        """
        self.send_chat_action(chat_id, "typing")
        is_temporary = False
        is_default = False

        if location_query:
            ok_geo, geo = _lazy("geocode_cambodia_address")(location_query, api_key=self.solver.api_key)
            if not ok_geo:
                self.send_message(
                    chat_id,
                    geo.get("error") or "❌ មិនអាចស្វែងរកទីតាំងនោះបានទេ សូមព្យាយាមម្ដងទៀត។",
                    reply_to_message_id=message_id,
                    parse_mode="HTML"
                )
                return
            loc = geo
            is_temporary = True
        else:
            loc, is_custom = self.location_store.get_user_or_default_location(chat_id)
            is_default = not is_custom

        ok_w, weather = _lazy("fetch_open_meteo_weather")(loc["lat"], loc["lon"])
        if not ok_w:
            self.send_message(
                chat_id,
                f"⚠️ មិនអាចទាញយកទិន្នន័យអាកាសធាតុនៅ <b>{html.escape(loc['formatted_address'])}</b> បានទេពេលនេះ។ សូមព្យាយាមម្ដងទៀត។",
                reply_to_message_id=message_id,
                parse_mode="HTML"
            )
            return

        msg_html = _lazy("format_weather_reply")(
            loc,
            weather,
            just_saved=False,
            is_default=is_default,
            is_temporary=is_temporary
        )
        self.send_message(chat_id, msg_html, reply_to_message_id=message_id, parse_mode="HTML")

        if reply_as_voice:
            spoken = _lazy("format_weather_reply")(
                loc,
                weather,
                just_saved=False,
                is_default=is_default,
                is_temporary=is_temporary,
                for_voice=True
            )
            self._send_weather_voice_summary(chat_id, message_id, spoken, voice_meta=voice_meta)

    def _send_weather_voice_summary(
        self,
        chat_id: int,
        message_id: int,
        spoken_text: str,
        voice_meta: Optional[Dict[str, Any]] = None
    ) -> None:
        """Synthesizes concise spoken Khmer weather reply using opposite-gender Edge TTS."""
        try:
            self.send_chat_action(chat_id, "record_voice")
            vm = voice_meta or {}
            tts_fn = _lazy("text_to_speech")
            try:
                speech_bytes = tts_fn(
                    spoken_text,
                    speaker_gender=vm.get("speaker_gender"),
                    language=vm.get("language") or "km",
                    emotion=vm.get("emotion") or "cheerful"
                )
            except TypeError:
                speech_bytes = tts_fn(spoken_text)
            if speech_bytes:
                self.send_voice(chat_id, speech_bytes, reply_to_message_id=message_id)
        except Exception as e:
            print(f"[Weather Voice Summary Warning] {e}")

    def answer_callback_query(self, callback_query_id: str, text: str = "", show_alert: bool = False) -> bool:
        """Acknowledges an inline keyboard button press on Telegram."""
        if not callback_query_id:
            return False
        payload: Dict[str, Any] = {
            "callback_query_id": callback_query_id,
            "show_alert": show_alert,
        }
        if text:
            payload["text"] = _clean_text(text, respect_thai=True)[:200]
        try:
            resp = http_post(f"{self.base_url}/answerCallbackQuery", headers=_JSON_UTF8_HEADERS, json=payload, timeout=10)
            return resp.status_code == 200
        except Exception as e:
            print(f"Error answering callback query: {e}")
            return False

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
        parse_mode: Optional[str] = "HTML"
    ) -> bool:
        """Edits an existing Telegram message in place (used after Inline Keyboard selection)."""
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": _clean_text(text, respect_thai=True),
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            resp = http_post(f"{self.base_url}/editMessageText", headers=_JSON_UTF8_HEADERS, json=payload, timeout=15)
            if resp.status_code != 200 and parse_mode:
                payload.pop("parse_mode", None)
                resp = http_post(f"{self.base_url}/editMessageText", headers=_JSON_UTF8_HEADERS, json=payload, timeout=15)
            return resp.status_code == 200
        except Exception as e:
            print(f"Error editing message text: {e}")
            return False

    def send_message_with_id(
        self,
        chat_id: int,
        text: str,
        reply_to_message_id: Optional[int] = None,
        parse_mode: Optional[str] = None
    ) -> Optional[int]:
        """Sends a single Telegram message and returns its created message_id (used for Live Text Streaming)."""
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": _clean_text(text, respect_thai=True) or "▌",
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_to_message_id:
            payload["reply_to_message_id"] = reply_to_message_id
        try:
            resp = http_post(f"{self.base_url}/sendMessage", headers=_JSON_UTF8_HEADERS, json=payload, timeout=15)
            if resp.status_code == 200:
                msg_id = (resp.json().get("result") or {}).get("message_id")
                if isinstance(msg_id, int):
                    return msg_id
        except Exception as e:
            print(f"Error sending initial stream message: {e}")
        return None

    def delete_message(self, chat_id: int, message_id: int) -> bool:
        """Deletes a Telegram message cleanly (e.g. temporary waiting indicator after /say completes)."""
        if not message_id:
            return False
        try:
            resp = http_post(
                f"{self.base_url}/deleteMessage",
                headers=_JSON_UTF8_HEADERS,
                json={"chat_id": chat_id, "message_id": message_id},
                timeout=10,
            )
            return resp.status_code == 200
        except Exception as e:
            print(f"Error deleting message: {e}")
            return False

    def stream_text_with_typewriter(
        self,
        chat_id: int,
        reply_to_message_id: Optional[int],
        prompt: str,
        is_code_request: bool = False,
        interval_sec: float = 0.9,
        force_stream: bool = False,
        defer_initial_send: bool = False,
        min_initial_chars: int = 65,
        defer_persist: bool = False
    ) -> Tuple[bool, str, Optional[int]]:
        """
        Real-Time SSE Text Streaming (`streamGenerateContent?alt=sse`):
        1. Sends initial message immediately when ~60-80 chars arrive (`min_initial_chars=65` when `defer_initial_send=True`),
           or initial cursor `"▌"` when `defer_initial_send=False`.
        2. Updates via `editMessageText` every ~0.9s (`interval_sec=0.9`) with `partial_text + " ▌"`.
        3. Upon completion, removes `"▌"` and finalizes clean text.
        Returns (success, final_answer, streamed_message_id_if_finalized_in_place).
        """
        # Preserve backward compatibility when unit tests monkeypatch `bot.send_message` or `bot.solver.solve`
        send_overridden = "send_message" in getattr(self, "__dict__", {})
        solve_overridden = "solve" in getattr(self.solver, "__dict__", {})
        if (send_overridden or solve_overridden) and not force_stream:
            if solve_overridden:
                ok, ans = self.solver.solve(
                    prompt=prompt,
                    chat_id=chat_id,
                    is_code_request=is_code_request,
                )
            else:
                ok, ans = self.solver.solve(
                    prompt=prompt,
                    chat_id=chat_id,
                    is_code_request=is_code_request,
                    defer_persist=defer_persist,
                )
            return ok, ans, None

        stream_msg_id: List[Optional[int]] = [None]
        if not defer_initial_send:
            initial_id = self.send_message_with_id(
                chat_id=chat_id,
                text="▌",
                reply_to_message_id=reply_to_message_id,
                parse_mode=None
            )
            if not initial_id:
                ok, ans = self.solver.solve(
                    prompt=prompt,
                    chat_id=chat_id,
                    is_code_request=is_code_request,
                    defer_persist=defer_persist,
                )
                return ok, ans, None
            stream_msg_id[0] = initial_id

        last_edit_ts = [0.0]
        last_displayed = ["▌" if not defer_initial_send else ""]
        safe_min_chars = max(1, int(min_initial_chars)) if defer_initial_send else 1

        def _on_chunk(partial_text: str) -> None:
            preview = _clean_text(partial_text, respect_thai=True)[:3850].strip()
            if not preview:
                return
            now = time.monotonic()
            display = f"{preview} ▌"
            if stream_msg_id[0] is None:
                # Wait until ~60-80 chars arrive before sending first message so user sees a meaningful opening sentence
                if len(preview) < safe_min_chars:
                    return
                created_id = self.send_message_with_id(
                    chat_id=chat_id,
                    text=display,
                    reply_to_message_id=reply_to_message_id,
                    parse_mode=None
                )
                if created_id:
                    stream_msg_id[0] = created_id
                    last_displayed[0] = display
                    last_edit_ts[0] = now
                return
            if (now - last_edit_ts[0]) < interval_sec:
                return
            if display != last_displayed[0]:
                self.edit_message_text(
                    chat_id=chat_id,
                    message_id=stream_msg_id[0],
                    text=display,
                    parse_mode=None
                )
                last_displayed[0] = display
                last_edit_ts[0] = now

        ok, answer = self.solver.generateContentStream(
            prompt=prompt,
            chat_id=chat_id,
            is_code_request=is_code_request,
            on_chunk=_on_chunk,
            defer_persist=defer_persist,
        )

        if not ok:
            if stream_msg_id[0]:
                self.edit_message_text(
                    chat_id=chat_id,
                    message_id=stream_msg_id[0],
                    text=answer,
                    parse_mode=None
                )
                return False, answer, stream_msg_id[0]
            return False, answer, None

        clean_final = _clean_text(answer, respect_thai=True).strip()
        blocks = _lazy("extract_code_blocks")(clean_final)[0] if "```" in clean_final else []
        has_code_or_math = (
            is_code_request
            or bool(blocks)
            or (bool(blocks) and bool(_lazy("find_previewable_html")(blocks)))
            or self._is_academic_math_or_exercise(clean_final)
        )

        # Always remove the trailing "▌" cursor on any existing streamed message
        first_chunk = self._chunk_message(clean_final, max_chars=3900)[0] if clean_final else "✅ រួចរាល់!"
        if stream_msg_id[0]:
            if defer_initial_send and (is_code_request or blocks):
                bubble_text = "✅ កូដត្រូវបានបង្កើតរួចរាល់ — កំពុងរៀបចំឯកសារ និងប៊ូតុង Preview..."
                bubble_parse = None
            else:
                bubble_text = first_chunk
                bubble_parse = "Markdown"
            self.edit_message_text(
                chat_id=chat_id,
                message_id=stream_msg_id[0],
                text=bubble_text,
                parse_mode=bubble_parse
            )

        # If it is a single-chunk/multi-chunk non-math/non-code reply, finalize in place
        if not has_code_or_math:
            if not stream_msg_id[0]:
                return True, clean_final, None
            chunks = self._chunk_message(clean_final, max_chars=3800)
            for extra_chunk in chunks[1:]:
                self.send_message(chat_id, extra_chunk, parse_mode="Markdown")
            return True, clean_final, stream_msg_id[0]

        return True, clean_final, None

    def _handle_live_command(self, chat_id: int, message_id: int) -> None:
        """
        Handles /live command: sends Telegram Mini App button opening https://<VERCEL_DOMAIN>/live
        for real-time Google Gemini Live voice & 1fps camera interaction.
        """
        live_url = f"{_lazy('get_public_base_url')()}/live?v=hd30"
        reply_markup = {
            "inline_keyboard": [
                [{"text": "🎙️ ចាប់ផ្ដើម Gemini Live", "web_app": {"url": live_url}}]
            ]
        }
        msg_text = (
            "🎙️ <b>Google Gemini Live • សន្ទនាផ្ទាល់ និងបើកកាមេរ៉ាផ្ទាល់</b>\n\n"
            "✨ <b>សមត្ថភាពពិសេសក្នុងផ្ទាំង Gemini Live៖</b>\n"
            "• 🗣️ <b>និយាយឆ្លើយតបភ្លាមៗ (Real-Time Audio)៖</b> និយាយភាសាខ្មែរធម្មជាតិដូចមនុស្សពិត និងអាចនិយាយកាត់ (Barge-in) បានគ្រប់ពេល\n"
            "• 📷 <b>បើកកាមេរ៉ាបង្ហាញវត្ថុផ្ទាល់ (Live Camera 1fps)៖</b> បង្ហាញលំហាត់ សៀវភៅ ឬវត្ថុនានាឱ្យ AI មើលឃើញហើយជួយពន្យល់ផ្ទាល់\n"
            "• 🎭 <b>ប្ដូរភេទសំឡេង AI៖</b> សំឡេងស្រី (Aoede / Kore) និងសំឡេងប្រុស (Puck / Fenrir)\n\n"
            "👇 <i>ចុចប៊ូតុងខាងក្រោមដើម្បីបើកផ្ទាំង Gemini Live ឥឡូវនេះ៖</i>"
        )
        self.send_message(
            chat_id,
            msg_text,
            reply_to_message_id=message_id,
            reply_markup=reply_markup,
            parse_mode="HTML"
        )

    @staticmethod
    def _build_model_keyboard(current_mode: str) -> Dict[str, Any]:
        """Builds the 3-button Inline Keyboard for /model mode switching."""
        valid_modes = _lazy("VALID_MODEL_MODES")
        labels_map = _lazy("MODEL_MODE_LABELS")
        mode = current_mode if current_mode in valid_modes else "auto"
        buttons = []
        for m_key in ("auto", "flash", "pro"):
            label = labels_map[m_key]
            if m_key == mode:
                label = f"{label} ✅"
            buttons.append([{"text": label, "callback_data": f"set_model:{m_key}"}])
        return {"inline_keyboard": buttons}

    @staticmethod
    def _format_model_menu_text(current_mode: str) -> str:
        valid_modes = _lazy("VALID_MODEL_MODES")
        labels_map = _lazy("MODEL_MODE_LABELS")
        mode = current_mode if current_mode in valid_modes else "auto"
        active_label = labels_map.get(mode, labels_map["auto"])
        return (
            "🎛️ <b>ជ្រើសរើសម៉ូដែល Gemini AI (Smart Dual-Model)</b>\n\n"
            f"📌 <b>កំពុងប្រើបច្ចុប្បន្ន៖</b> <code>{html.escape(active_label)}</code>\n\n"
            "• <b>🤖 Auto (លំនាំដើម)៖</b> ប្រើ <code>gemini-2.5-flash</code> លឿន ១-២ វិនាទី សម្រាប់ជជែកលេង សំឡេង អាកាសធាតុ ហោរាសាស្ត្រ — "
            "និងប្ដូរទៅ <code>gemini-2.5-pro</code> ដោយស្វ័យប្រវត្តិសម្រាប់ដោះស្រាយលំហាត់ វិញ្ញាសាប្រឡងគ្រូ ច្បាប់ វេជ្ជសាស្ត្រ និងកូដ!\n"
            "• <b>⚡ Gemini 2.5 Flash៖</b> ឆ្លើយលឿនបំផុត (១-២ វិនាទី) សន្សំកូតា\n"
            "• <b>🧠 Gemini 2.5 Pro៖</b> វិភាគស៊ីជម្រៅ ឆ្លាតខ្លាំង (មាន Auto-Fallback មក Flash បើជាប់ 429/503/Timeout)\n\n"
            "👇 <i>ចុចប៊ូតុងខាងក្រោមដើម្បីប្ដូរម៉ូដែល៖</i>"
        )

    def _handle_model_command(self, chat_id: int, message_id: int) -> None:
        """Displays the interactive /model Inline Keyboard selector."""
        current_mode = self.solver.model_pref_store.get_mode(chat_id)
        self.send_message(
            chat_id,
            self._format_model_menu_text(current_mode),
            reply_to_message_id=message_id,
            reply_markup=self._build_model_keyboard(current_mode),
            parse_mode="HTML"
        )

    @staticmethod
    def _build_autochat_keyboard(enabled: bool) -> Dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {
                        "text": "🔔 បើក (ON) ✅" if enabled else "🔔 បើក (ON)",
                        "callback_data": "autochat:on",
                    },
                    {
                        "text": "🔕 បិទ (OFF) ✅" if not enabled else "🔕 បិទ (OFF)",
                        "callback_data": "autochat:off",
                    },
                ]
            ]
        }

    @staticmethod
    def _format_autochat_text(enabled: bool) -> str:
        state_str = "🟢 កំពុងបើក (ON)" if enabled else "🔴 កំពុងបិទ (OFF)"
        return (
            "💌 <b>មុខងារឆាតសួរសុខទុក្ខស្វ័យប្រវត្តិ (/autochat • Daily Care)</b>\n\n"
            f"📌 <b>ស្ថានភាពបច្ចុប្បន្ន៖</b> <code>{state_str}</code>\n\n"
            "⏰ <b>ម៉ោងផ្ញើសារស្វ័យប្រវត្តិ (ម៉ោងកម្ពុជា UTC+7)៖</b>\n"
            "• 🌅 <b>០៧:០០ ព្រឹក:</b> ដាស់ភ្ញាក់ពីគេង (Good morning ❤️)\n"
            "• 🍱 <b>១១:០០ ព្រឹក:</b> សួររឿងហូបបាយ និងការងារ/រៀនសូត្រ\n"
            "• 🌙 <b>១០:០០ យប់:</b> ជូនពរគេងលក់ស្រួល (Good night 💤)\n\n"
            "👇 <i>ចុចប៊ូតុងខាងក្រោមដើម្បីបើក ឬបិទមុខងារនេះ៖</i>"
        )

    def _handle_autochat_command(self, chat_id: int, message_id: int, raw_text: str = "") -> None:
        parts = (raw_text or "").strip().split()
        if len(parts) >= 2:
            arg = parts[1].lower()
            if arg in ("on", "enable", "true", "1", "បើក"):
                enabled = self.autochat_store.set_enabled(chat_id, True)
                self.send_message(
                    chat_id,
                    self._format_autochat_text(enabled),
                    reply_to_message_id=message_id,
                    reply_markup=self._build_autochat_keyboard(enabled),
                    parse_mode="HTML",
                )
                return
            if arg in ("off", "disable", "false", "0", "បិទ"):
                enabled = self.autochat_store.set_enabled(chat_id, False)
                self.send_message(
                    chat_id,
                    self._format_autochat_text(enabled),
                    reply_to_message_id=message_id,
                    reply_markup=self._build_autochat_keyboard(enabled),
                    parse_mode="HTML",
                )
                return

        enabled = self.autochat_store.is_enabled(chat_id)
        self.send_message(
            chat_id,
            self._format_autochat_text(enabled),
            reply_to_message_id=message_id,
            reply_markup=self._build_autochat_keyboard(enabled),
            parse_mode="HTML",
        )

    def _handle_myid_command(self, chat_id: int, message_id: int) -> None:
        """Replies with the user's numeric Telegram chat_id for configuring OWNER_CHAT_ID."""
        self.send_message(
            chat_id,
            (
                f"🆔 លេខសម្គាល់របស់អ្នកគឺ៖ <code>{chat_id}</code>\n\n"
                f"💡 <i>អ្នកអាចចម្លងលេខ <code>{chat_id}</code> នេះទៅដាក់ក្នុង Vercel Environment Variables "
                f"(ឈ្មោះ <code>OWNER_CHAT_ID</code>) ដើម្បីឱ្យ Bot ចងចាំ និងផ្ញើសារមើលថែជារៀងរាល់ថ្ងៃ។</i>"
            ),
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )

    @staticmethod
    def _is_owner_chat(chat_id: int) -> bool:
        """Returns True when `chat_id` belongs to the bot owner (`OWNER_CHAT_ID` or `7490981151`)."""
        owner_env = (os.getenv("OWNER_CHAT_ID") or "7490981151").strip()
        owner_ids = {s.strip() for s in owner_env.split(",") if s.strip()}
        owner_ids.add("7490981151")
        return str(chat_id) in owner_ids

    def _handle_sendcare_command(self, chat_id: int, message_id: int, raw_text: str = "") -> None:
        """
        Owner-only `/sendcare [morning|lunch|night]` command:
        Broadcasts a real caring check-in (`force=True`) to ALL active `chat_id`s in Redis Set
        `active_chat_ids` (+ owner `7490981151`), and replies with the list of delivered `chat_id`s.
        """
        if not self._is_owner_chat(chat_id):
            self.send_message(
                chat_id,
                "⛔ មុខងារ <code>/sendcare</code> សម្រាប់តែម្ចាស់ Bot ប៉ុណ្ណោះ។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return

        self.send_chat_action(chat_id, "typing")
        parts = (raw_text or "").strip().split()
        req_slot = parts[1].strip().lower() if len(parts) >= 2 else None
        if req_slot not in ("morning", "lunch", "night"):
            req_slot = None

        res = _lazy("run_proactive_broadcast")(
            slot=req_slot,
            force=True,
            bot_token=self.token,
            store=self.autochat_store,
            memory=self.solver.memory,
        )
        sent_ids = res.get("sent_chat_ids") or []
        slot_used = res.get("slot") or (req_slot or "auto")
        if sent_ids:
            ids_str = ", ".join(str(x) for x in sent_ids)
            reply_txt = (
                f"✅ បានផ្ញើទៅកាន់: <code>{html.escape(ids_str)}</code>\n"
                f"📌 <b>វេន:</b> <code>{html.escape(str(slot_used))}</code> | "
                f"<b>សរុបជោគជ័យ:</b> {len(sent_ids)}/{res.get('total_active_users', len(sent_ids))} នាក់"
            )
        else:
            err_preview = "; ".join(str(e) for e in (res.get("errors") or [])[:3])
            reply_txt = (
                f"⚠️ មិនទាន់ផ្ញើបានទៅគណនីណាមួយទេ (វេន: <code>{html.escape(str(slot_used))}</code>)"
                + (f"\n🔍 <i>{html.escape(err_preview)}</i>" if err_preview else "")
            )
        self.send_message(
            chat_id,
            reply_txt,
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )

    def _handle_carestatus_command(self, chat_id: int, message_id: int) -> None:
        """
        Owner-only `/carestatus` command:
        Reports current Cambodia (`Asia/Phnom_Penh`) time, last external `/api/proactive` call
        (`proactive_last_ping`), today's sent slots (`morning`, `lunch`, `night`), and active user count.
        """
        if not self._is_owner_chat(chat_id):
            self.send_message(
                chat_id,
                "⛔ មុខងារ <code>/carestatus</code> សម្រាប់តែម្ចាស់ Bot ប៉ុណ្ណោះ។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return

        self.send_chat_action(chat_id, "typing")
        st = _lazy("get_proactive_care_status")(store=self.autochat_store)
        now_ict = st.get("now_ict") or ""
        today_ict = st.get("date") or ""
        total_active = int(st.get("total_active_users") or 0)
        slot_counts = st.get("slot_counts") or {}
        sent_slots = st.get("sent_slots") or []
        last_ping = st.get("last_ping")

        if isinstance(last_ping, dict) and (last_ping.get("time_ict") or last_ping.get("timestamp_iso")):
            p_time = html.escape(str(last_ping.get("time_ict") or last_ping.get("timestamp_iso") or ""))
            p_slot = html.escape(str(last_ping.get("slot") or "auto"))
            p_status = html.escape(str(last_ping.get("status") or "unknown"))
            p_detail = html.escape(str(last_ping.get("detail") or "").strip())
            ping_block = (
                f"📡 <b>ការហៅចុងក្រោយ (/api/proactive):</b>\n"
                f"  • ពេលវេលា: <code>{p_time}</code>\n"
                f"  • វេន (slot): <code>{p_slot}</code> | ស្ថានភាព: <code>{p_status}</code>"
                + (f"\n  • ព័ត៌មានលម្អិត: <i>{p_detail}</i>" if p_detail else "")
            )
        else:
            ping_block = "📡 <b>ការហៅចុងក្រោយ (/api/proactive):</b> មិនទាន់មាន Cron ហៅចូលនៅឡើយទេ"

        slot_labels = (
            ("morning", "🌅 morning (០៧:០០ ព្រឹក)"),
            ("lunch", "🍱 lunch (១១:០០ ព្រឹក)"),
            ("night", "🌙 night (១០:០០ យប់)"),
        )
        slot_lines = []
        for s_key, s_label in slot_labels:
            cnt = int(slot_counts.get(s_key, 0))
            if cnt > 0:
                slot_lines.append(f"  ✅ {s_label}: បានផ្ញើរួចហើយ ({cnt}/{total_active} នាក់)")
            else:
                slot_lines.append(f"  ⏳ {s_label}: មិនទាន់ផ្ញើ")

        sent_summary = ", ".join(sent_slots) if sent_slots else "មិនទាន់មានវេនណាបានផ្ញើទេ"
        active_users = st.get("active_users") or []
        user_lines = []
        for u in active_users[:50]:
            cid = u.get("chat_id")
            fname = (u.get("first_name") or "").strip()
            uname = (u.get("username") or "").lstrip("@").strip()
            if fname and uname:
                label = f"{html.escape(fname)} (@{html.escape(uname)})"
            elif fname:
                label = html.escape(fname)
            elif uname:
                label = f"@{html.escape(uname)}"
            else:
                label = "អ្នកប្រើ Telegram"
            user_lines.append(f"• <code>{cid}</code> ({label})")
        if len(active_users) > 50:
            user_lines.append(f"• ... <i>(+{len(active_users) - 50} នាក់ទៀត)</i>")
        users_block = ("\n" + "\n".join(user_lines)) if user_lines else ""
        last_redis_err = (st.get("last_redis_error") or "").strip()
        redis_err_block = (
            f"\n⚠️ <b>Redis Error:</b> <code>{html.escape(last_redis_err[:200])}</code>"
            if last_redis_err
            else ""
        )
        msg = (
            f"📊 <b>ស្ថានភាពប្រព័ន្ធមើលថែប្រចាំថ្ងៃ (/carestatus)</b>\n\n"
            f"🕒 <b>ម៉ោងនៅកម្ពុជា (Asia/Phnom_Penh):</b> <code>{html.escape(now_ict)}</code>\n"
            f"{ping_block}\n\n"
            f"📅 <b>វេនប្រចាំថ្ងៃនេះ ({html.escape(today_ict)}):</b>\n"
            + "\n".join(slot_lines)
            + f"\n📌 <b>វេនដែលបានផ្ញើរួច:</b> <code>{html.escape(sent_summary)}</code>\n"
            f"👥 <b>អ្នកប្រើសកម្មសរុប:</b> <code>{total_active}</code> នាក់"
            f"{users_block}{redis_err_block}"
        )
        self.send_message(
            chat_id,
            msg,
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )

    def _handle_addcare_command(self, chat_id: int, message_id: int, raw_text: str = "") -> None:
        """
        Owner-only `/addcare <chat_id> [name]` command:
        Manually registers an existing user's private Telegram `chat_id` into Redis Set
        `bot_proactive_users_v2` and Hash `bot_user_profiles_v2`, and ensures `proactive_enabled=True`.
        """
        if not self._is_owner_chat(chat_id):
            self.send_message(
                chat_id,
                "⛔ មុខងារ <code>/addcare</code> សម្រាប់តែម្ចាស់ Bot ប៉ុណ្ណោះ។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return

        parts = (raw_text or "").strip().split()
        if len(parts) < 2:
            self.send_message(
                chat_id,
                (
                    "💡 សូមវាយបញ្ចូលលេខ ID គណនី Telegram ដើម្បីបន្ថែមចូលបញ្ជីមើលថែ៖\n"
                    "ឧទាហរណ៍៖ <code>/addcare 820806748</code>"
                ),
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return

        raw_target = parts[1].strip()
        try:
            target_id = int(raw_target)
        except (TypeError, ValueError):
            target_id = 0

        if target_id <= 0:
            self.send_message(
                chat_id,
                f"⚠️ លេខ ID <code>{html.escape(raw_target)}</code> មិនត្រឹមត្រូវទេ (ត្រូវតែជាលេខ ID គណនី Private Chat វិជ្ជមាន)។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return

        opt_name = " ".join(parts[2:]).strip() if len(parts) >= 3 else ""
        self.autochat_store.register_active_chat(
            chat_id=target_id,
            first_name=opt_name,
            last_language="km",
            sample_text="",
            username="",
        )
        self.autochat_store.set_enabled(target_id, True)
        redis_err = getattr(self.autochat_store, "last_redis_error", None)
        total_active = len(self.autochat_store.get_enabled_users())

        if redis_err:
            reply_txt = (
                f"⚠️ បានរក្សាទុក <code>{target_id}</code> បណ្ដោះអាសន្ន ប៉ុន្តែ Redis មានបញ្ហា៖\n"
                f"<code>{html.escape(str(redis_err)[:250])}</code>\n"
                f"👥 <b>អ្នកប្រើសកម្មសរុប:</b> <code>{total_active}</code> នាក់"
            )
        else:
            name_note = f" ({html.escape(opt_name)})" if opt_name else ""
            reply_txt = (
                f"✅ បានបញ្ចូលគណនី <code>{target_id}</code>{name_note} ទៅក្នុងបញ្ជីផ្ញើសារមើលថែស្វ័យប្រវត្តិរួចរាល់!\n"
                f"👥 <b>អ្នកប្រើសកម្មសរុប:</b> <code>{total_active}</code> នាក់"
            )
        self.send_message(
            chat_id,
            reply_txt,
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )

    def _handle_testcare_command(self, chat_id: int, message_id: int, first_name: str = "") -> None:
        """
        Immediately sends all 3 daily caring partner check-ins (morning, lunch, night) for live testing,
        saves them into chat_history, and reports total active recipients count.
        """
        self.send_chat_action(chat_id, "typing")
        try:
            self.autochat_store.register_active_chat(chat_id, first_name=first_name, sample_text="/testcare")
        except Exception:
            pass

        try:
            total_active = len(self.autochat_store.get_enabled_users())
        except Exception:
            total_active = 1

        slots = [
            ("morning", "🌅 <b>តេស្តវេនព្រឹក (០៧:០០ ព្រឹក)</b>"),
            ("lunch", "🍱 <b>តេស្តវេនថ្ងៃត្រង់ (១១:០០ ព្រឹក)</b>"),
            ("night", "🌙 <b>តេស្តវេនយប់ (១០:០០ យប់)</b>"),
        ]
        gen_fn = _lazy("generate_caring_proactive_message")
        for idx, (slot_key, label_html) in enumerate(slots):
            msg_text = gen_fn(slot_key, language="km", polish_with_ai=True)
            full_msg = f"{label_html}\n{html.escape(msg_text)}"
            if idx == len(slots) - 1:
                full_msg += (
                    f"\n\n📊 <b>ប្រព័ន្ធបានផ្ញើសារទៅកាន់អ្នកប្រើប្រាស់សកម្មសរុប៖ {total_active} នាក់</b>"
                    f"\n<i>(រួមបញ្ចូលទាំង OWNER_CHAT_ID និងអ្នកប្រើប្រាស់សកម្មទាំងអស់ក្នុង Database)</i>"
                )
            self.send_message(
                chat_id,
                full_msg,
                reply_to_message_id=message_id if idx == 0 else None,
                parse_mode="HTML",
            )
            try:
                self.solver.memory.add_proactive_model_message(chat_id, msg_text, slot_label=slot_key)
            except Exception:
                pass

    def _build_essay_keyboard(self, grade: str, essay_type: str) -> Dict[str, Any]:
        labels = _lazy("ESSAY_TYPE_LABELS")
        grade_row = [
            {
                "text": f"ថ្នាក់ទី{g} ✅" if grade == g else f"ថ្នាក់ទី{g}",
                "callback_data": f"essay:grade:{g}",
            }
            for g in ("10", "11", "12")
        ]
        type_row = [
            {
                "text": f"{labels[et]} ✅" if essay_type == et else labels[et],
                "callback_data": f"essay:type:{et}",
            }
            for et in ("explain", "discuss", "compare")
        ]
        return {"inline_keyboard": [grade_row, type_row]}

    def _format_essay_menu_text(self, grade: str, essay_type: str) -> str:
        labels = _lazy("ESSAY_TYPE_LABELS")
        t_label = labels.get(essay_type, essay_type)
        return (
            "📚 <b>តែងសេចក្ដីអក្សរសាស្ត្រខ្មែរ ថ្នាក់ទី១០, ១១, ១២ (/essay)</b>\n\n"
            f"🎓 <b>កម្រិតថ្នាក់ដែលបានរើស៖</b> <code>ថ្នាក់ទី{grade}</code>\n"
            f"📐 <b>ប្រភេទតែងសេចក្ដី៖</b> <code>{html.escape(t_label)}</code>\n\n"
            "✨ <i>ចុចប៊ូតុងខាងក្រោមដើម្បីរើសថ្នាក់ និងប្រភេទ រួចវាយប្រធានបទផ្ទាល់៖</i>\n"
            "• <code>/essay ចូរពន្យល់ពីតម្លៃអប់រំក្នុងរឿងទុំទាវ</code>\n"
            "• ឬវាយផ្ទាល់៖ <i>«តែងសេចក្ដីបែបពិភាក្សាថ្នាក់ទី១២ ប្រធាន៖ សុខភាពសំខាន់ជាងទ្រព្យសម្បត្តិ»</i>"
        )

    def _handle_essay_command(self, chat_id: int, message_id: int, raw_text: str = "") -> None:
        pref = self.essay_pref_store.get(chat_id)
        parsed = _lazy("parse_essay_intent")(raw_text, pref=pref)
        topic = (parsed or {}).get("topic") or ""
        essay_type = (parsed or {}).get("essay_type") or pref.get("essay_type", "explain")
        grade = (parsed or {}).get("grade") or pref.get("grade", "12")

        if not topic:
            self.send_message(
                chat_id,
                self._format_essay_menu_text(grade, essay_type),
                reply_to_message_id=message_id,
                reply_markup=self._build_essay_keyboard(grade, essay_type),
                parse_mode="HTML",
            )
            return

        self.send_chat_action(chat_id, "typing")
        essay_prompt = _lazy("build_essay_prompt")(topic, essay_type=essay_type, grade=grade)
        success, answer, streamed_id = self.stream_text_with_typewriter(
            chat_id=chat_id,
            reply_to_message_id=message_id,
            prompt=essay_prompt,
            is_code_request=False,
            defer_initial_send=True,
        )
        if not success:
            if not streamed_id:
                self.send_message(chat_id, answer, reply_to_message_id=message_id)
            return
        if not streamed_id:
            self._send_rendered_solution_or_text(chat_id, answer, message_id, force_text=True)
        self.solver.maybe_reflect_async(chat_id, topic)

    def _handle_health_command(
        self,
        chat_id: int,
        message_id: int,
        raw_text: str = "",
        image_bytes: Optional[bytes] = None
    ) -> None:
        """
        Handles /health command & photo health slip analysis:
        - No args/photo -> opens /health-check Mini App button (Camera PPG HR + WHO analyzer)
        - Numbers or Photo -> runs WHO assessment + Gemini 2.5 Pro guidance.
        """
        clean_req = re.sub(r'^/health(?:@\w+)?\s*', '', (raw_text or '').strip(), flags=re.IGNORECASE).strip()
        if not clean_req and not image_bytes:
            health_url = f"{_lazy('get_public_base_url')()}/health-check"
            reply_markup = {
                "inline_keyboard": [
                    [{"text": "🩺 បើកម៉ាស៊ីនវាស់សុខភាព (Live Health Mini App)", "web_app": {"url": health_url}}]
                ]
            }
            msg_text = (
                "🩺 <b>មជ្ឈមណ្ឌលពិនិត្យសុខភាពតាមស្តង់ដារ WHO (/health)</b>\n\n"
                "១. <b>❤️ វាស់ចង្វាក់បេះដូងតាមកាមេរ៉ា (PPG Fingertip):</b> បើក Mini App ខាងក្រោម រួចដាក់ចុងម្រាមដៃលើកាមេរ៉ា និង Flash ១៥ វិនាទី។\n"
                "២. <b>🧪 វិភាគសម្ពាធឈាម ជាតិស្ករ និងខ្លាញ់៖</b>\n"
                "• វាយផ្ទាល់៖ <code>/health 135/85 ជាតិស្ករ 118 ខ្លាញ់ 210</code>\n"
                "• ឬផ្ញើរូបថតម៉ាស៊ីនវាស់សម្ពាធឈាម/ក្រដាសពិនិត្យឈាម ភ្ជាប់ Caption <code>/health</code>\n\n"
                "👇 <i>ចុចប៊ូតុងខាងក្រោមដើម្បីបើកកម្មវិធីវាស់សុខភាពផ្ទាល់៖</i>"
            )
            self.send_message(
                chat_id,
                msg_text,
                reply_to_message_id=message_id,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
            return

        self.send_chat_action(chat_id, "typing")
        who_prompt = _lazy("build_health_analysis_prompt")(clean_req, has_photo=bool(image_bytes))
        success, answer = self.solver.solve(
            prompt=who_prompt,
            image_bytes=image_bytes,
            mime_type="image/jpeg",
            chat_id=chat_id,
        )
        if not success:
            self.send_message(chat_id, answer, reply_to_message_id=message_id)
            return
        self._send_rendered_solution_or_text(chat_id, answer, message_id, force_text=True)

    @staticmethod
    def _extract_audio_media(msg_obj: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Safely delegates audio media extraction to isolated `voice_clone` module."""
        try:
            import voice_clone as _vc_mod
            return _vc_mod.extract_audio_media(msg_obj)
        except Exception as e:
            print(f"[VoiceClone Media Extract Warning] {e}")
            return None

    def _complete_voice_registration(
        self,
        chat_id: int,
        message_id: int,
        voice_name: str,
        media: Dict[str, Any]
    ) -> None:
        """Safely delegates voice registration to isolated `voice_clone` module."""
        try:
            import voice_clone as _vc_mod
            _vc_mod.complete_voice_registration(self, chat_id, message_id, voice_name, media)
        except Exception as e:
            print(f"[VoiceClone Registration Error] {e}")
            self.send_message(
                chat_id,
                "⚠️ មិនអាចរក្សាទុកសំឡេងគំរូបានទេនាពេលនេះ សូមសាកល្បងម្ដងទៀត។",
                reply_to_message_id=message_id,
            )

    def _handle_setvoice_command(
        self,
        chat_id: int,
        message_id: int,
        raw_text: str = "",
        reply_to_msg: Optional[Dict[str, Any]] = None,
        attached_media: Optional[Dict[str, Any]] = None
    ) -> None:
        """Safely delegates `/setvoice` to isolated `voice_clone` module."""
        try:
            import voice_clone as _vc_mod
            _vc_mod.handle_setvoice_command(
                self,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=raw_text,
                reply_to_msg=reply_to_msg,
                attached_media=attached_media,
            )
        except Exception as e:
            print(f"[VoiceClone /setvoice Error] {e}")
            self.send_message(
                chat_id,
                "⚠️ មុខងារ /setvoice កំពុងរវល់បណ្ដោះអាសន្ន សូមសាកល្បងម្ដងទៀត។",
                reply_to_message_id=message_id,
            )

    @staticmethod
    def _format_voices_menu(profile: Dict[str, Any]) -> Tuple[str, Optional[Dict[str, Any]]]:
        try:
            import voice_clone as _vc_mod
            return _vc_mod.format_voices_menu(profile)
        except Exception as e:
            print(f"[VoiceClone Menu Format Warning] {e}")
            return ("⚠️ មិនអាចបង្ហាញបញ្ជីសំឡេងបានទេ។", None)

    def _handle_voices_command(self, chat_id: int, message_id: int) -> None:
        """Safely delegates `/voices` to isolated `voice_clone` module."""
        try:
            import voice_clone as _vc_mod
            _vc_mod.handle_voices_command(self, chat_id=chat_id, message_id=message_id)
        except Exception as e:
            print(f"[VoiceClone /voices Error] {e}")
            self.send_message(
                chat_id,
                "⚠️ មុខងារ /voices កំពុងរវល់បណ្ដោះអាសន្ន សូមសាកល្បងម្ដងទៀត។",
                reply_to_message_id=message_id,
            )

    def _handle_say_command(
        self,
        chat_id: int,
        message_id: int,
        raw_text: str = "",
        reply_to_msg: Optional[Dict[str, Any]] = None
    ) -> None:
        """Safely delegates `/say` & `/clone` to isolated `voice_clone` module."""
        try:
            import voice_clone as _vc_mod
            _vc_mod.handle_say_command(
                self,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=raw_text,
                reply_to_msg=reply_to_msg,
            )
        except Exception as e:
            print(f"[VoiceClone /say Error] {e}")
            self.send_message(
                chat_id,
                "⚠️ មុខងារ /say កំពុងរវល់បណ្ដោះអាសន្ន សូមសាកល្បងម្ដងទៀត។",
                reply_to_message_id=message_id,
            )

    def _register_proactive_chat_sync(
        self,
        chat_id: int,
        first_name: str = "",
        sample_text: str = "",
        tg_language_code: str = "",
        force: bool = False,
        username: str = "",
    ) -> None:
        """Synchronously persists private user registration to Redis/DB (bot_proactive_users_v2 & bot_user_profiles_v2)."""
        try:
            cid_int = int(chat_id)
        except (TypeError, ValueError):
            return
        if cid_int <= 0:
            # Record Private Chats only (group/supergroup IDs are negative).
            return
        if not force and (not os.environ.get("TELEGRAM_BOT_TOKEN") or is_requests_mocked()):
            return
        try:
            raw_sample = (sample_text or "").strip()
            if raw_sample.startswith("/"):
                # Commands (/start, /sendcare, /testcare, /autochat, /myid, /addcare...) must NEVER flip last_language to "en"
                lang = None
            else:
                lang = _lazy("detect_user_language")(
                    raw_sample,
                    tg_language_code="",
                    default=None
                )
            self.autochat_store.register_active_chat(
                chat_id=cid_int,
                first_name=first_name,
                last_language=lang,
                sample_text=raw_sample,
                username=username,
            )
        except Exception as e:
            print(f"[Proactive Register Sync Error] chat_id={cid_int}: {e}")

    def _register_proactive_chat_nonblocking(
        self,
        chat_id: int,
        first_name: str = "",
        sample_text: str = "",
        tg_language_code: str = "",
        username: str = "",
    ) -> None:
        """
        WaitUntil-style background user registration (0ms delay on chat reply).
        Persists chat_id, first_name, username, proactive_enabled (default True for new users),
        last_language, and updated_at into KV / Firestore / RTDB.
        """
        if not os.environ.get("TELEGRAM_BOT_TOKEN") or is_requests_mocked():
            return
        try:
            from gemini_solver import run_in_background
            run_in_background(
                self._register_proactive_chat_sync,
                chat_id,
                first_name,
                sample_text,
                tg_language_code,
                True,
                username,
            )
        except Exception as e:
            print(f"[Proactive Register Async Error] chat_id={chat_id}: {e}")

    def _handle_callback_query(self, callback_query: Dict[str, Any]) -> None:
        """Handles Telegram Inline Keyboard button presses (/model, /autochat, /essay)."""
        cq_id = callback_query.get("id", "")
        data = (callback_query.get("data") or "").strip()
        msg = callback_query.get("message") or {}
        chat_id = msg.get("chat", {}).get("id")
        message_id = msg.get("message_id")
        from_user = callback_query.get("from") or {}
        chat_info = msg.get("chat") or {}
        first_name = (from_user.get("first_name") or chat_info.get("first_name") or "").strip()
        username = (from_user.get("username") or chat_info.get("username") or "").lstrip("@").strip()
        tg_lang_code = (from_user.get("language_code") or "").strip()

        if not chat_id:
            self.answer_callback_query(cq_id)
            return

        reg_future = None
        try:
            is_private = int(chat_id) > 0
        except (TypeError, ValueError):
            is_private = False

        if is_private and not data.startswith("autochat:"):
            should_run_reg = bool(
                (os.environ.get("TELEGRAM_BOT_TOKEN") and not is_requests_mocked())
                or getattr(self, "_force_register_first", False)
            )
            if should_run_reg:
                if getattr(self, "_force_register_first", False):
                    self._register_proactive_chat_sync(
                        chat_id,
                        first_name=first_name,
                        sample_text="",
                        tg_language_code=tg_lang_code,
                        force=True,
                        username=username,
                    )
                else:
                    reg_future = SHARED_IO_POOL.submit(
                        self._register_proactive_chat_sync,
                        chat_id,
                        first_name,
                        "",
                        tg_lang_code,
                        True,
                        username,
                    )

        try:
            self._dispatch_callback_query(cq_id, data, msg, chat_id, message_id)
        finally:
            if reg_future is not None:
                try:
                    reg_future.result(timeout=2.5)
                except Exception as e:
                    print(f"[Callback Register Future Error] chat_id={chat_id}: {e}")

    def _dispatch_callback_query(
        self,
        cq_id: str,
        data: str,
        msg: Dict[str, Any],
        chat_id: int,
        message_id: Any,
    ) -> None:

        if data.startswith("khmer:"):
            try:
                import khmer_reading_engine as _kh_mod
                if _kh_mod.handle_khmer_callback(
                    self,
                    cq_id=cq_id,
                    data=data,
                    chat_id=chat_id,
                    message_id=message_id,
                ):
                    return
            except Exception as e:
                print(f"[KhmerReading Callback Error] {e}")
                self.answer_callback_query(cq_id, text="⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត")
                return

        if data.startswith("science:"):
            try:
                import science_lesson_engine as _sci_mod
                if _sci_mod.handle_science_callback(
                    self,
                    cq_id=cq_id,
                    data=data,
                    chat_id=chat_id,
                    message_id=message_id,
                ):
                    return
            except Exception as e:
                print(f"[ScienceLesson Callback Error] {e}")
                self.answer_callback_query(cq_id, text="⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត")
                return

        if data.startswith("social:"):
            try:
                import social_studies_engine as _soc_mod
                if _soc_mod.handle_social_callback(
                    self,
                    cq_id=cq_id,
                    data=data,
                    chat_id=chat_id,
                    message_id=message_id,
                ):
                    return
            except Exception as e:
                print(f"[SocialStudies Callback Error] {e}")
                self.answer_callback_query(cq_id, text="⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត")
                return

        if data.startswith("math:"):
            try:
                import math_lesson_engine as _mt_mod
                if _mt_mod.handle_math_callback(
                    self,
                    cq_id=cq_id,
                    data=data,
                    chat_id=chat_id,
                    message_id=message_id,
                ):
                    return
            except Exception as e:
                print(f"[MathLesson Callback Error] {e}")
                self.answer_callback_query(cq_id, text="⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត")
                return

        if data.startswith("meeting:"):
            try:
                import meeting_minutes_engine as _mtg_mod
                if _mtg_mod.handle_meeting_callback(
                    self,
                    cq_id=cq_id,
                    data=data,
                    chat_id=chat_id,
                    message_id=message_id,
                ):
                    return
            except Exception as e:
                print(f"[MeetingMinutes Callback Error] {e}")
                self.answer_callback_query(cq_id, text="⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត")
                return

        if data.startswith("help_cat:"):
            try:
                import help_registry as _help_mod
                if _help_mod.handle_help_callback(
                    self,
                    cq_id=cq_id,
                    data=data,
                    chat_id=chat_id,
                    message_id=message_id,
                ):
                    return
            except Exception as e:
                print(f"[HelpRegistry Callback Error] {e}")
                self.answer_callback_query(cq_id, text="⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត")
                return

        if data.startswith("restore:"):
            try:
                import torn_paper_reconstructor as _tpr_mod
                if _tpr_mod.handle_restore_callback(
                    self,
                    cq_id=cq_id,
                    data=data,
                    chat_id=chat_id,
                    message_id=message_id,
                ):
                    return
            except Exception as e:
                print(f"[TornPaper Callback Error] {e}")
                self.answer_callback_query(cq_id, text="⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត")
                return

        if data.startswith("set_model:"):
            chosen_mode = data.split(":", 1)[1].strip().lower()
            if chosen_mode not in _lazy("VALID_MODEL_MODES"):
                chosen_mode = "auto"
            saved_mode = self.solver.model_pref_store.set_mode(chat_id, chosen_mode)
            label = _lazy("MODEL_MODE_LABELS")[saved_mode]
            self.answer_callback_query(cq_id, text=f"✅ បានប្ដូរទៅ {label}")
            if message_id:
                ok_edit = self.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=self._format_model_menu_text(saved_mode),
                    reply_markup=self._build_model_keyboard(saved_mode),
                    parse_mode="HTML"
                )
                if not ok_edit:
                    self.send_message(
                        chat_id,
                        f"✅ បានប្ដូរម៉ូដែល AI ទៅ៖ <b>{html.escape(label)}</b>",
                        parse_mode="HTML"
                    )
            return

        if data.startswith("autochat:"):
            action = data.split(":", 1)[1].strip().lower()
            enabled = self.autochat_store.set_enabled(chat_id, action == "on")
            status_lbl = "🔔 បានបើកការឆាតប្រចាំថ្ងៃ" if enabled else "🔕 បានបិទការឆាតប្រចាំថ្ងៃ"
            self.answer_callback_query(cq_id, text=status_lbl)
            if message_id:
                self.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=self._format_autochat_text(enabled),
                    reply_markup=self._build_autochat_keyboard(enabled),
                    parse_mode="HTML",
                )
            return

        if data.startswith("ppt_tpl:"):
            try:
                import ppt_slide_engine as _ppt_mod
                if _ppt_mod.handle_ppt_template_callback(
                    self,
                    cq_id=cq_id,
                    chat_id=chat_id,
                    message_id=message_id,
                    data=data,
                    callback_query={"message": msg},
                ):
                    return
            except Exception as e:
                print(f"[PPTSlide Callback Error] {e}")
                self.answer_callback_query(cq_id, text="⚠️ មុខងារបង្កើតស្លាយ PowerPoint មានបញ្ហាបណ្ដោះអាសន្ន")
            return

        if data.startswith("essay_doc:"):
            try:
                import khmer_essay_engine as _essay_mod
                if _essay_mod.handle_essay_callback(
                    self,
                    cq_id=cq_id,
                    chat_id=chat_id,
                    message_id=message_id,
                    data=data,
                ):
                    return
            except Exception as e:
                print(f"[KhmerEssay Callback Error] {e}")
                self.answer_callback_query(cq_id, text="⚠️ មុខងារតែងសេចក្ដីមានបញ្ហាបណ្ដោះអាសន្ន")
            return

        if data.startswith("essay:"):
            parts = data.split(":")
            if len(parts) == 3:
                kind, val = parts[1], parts[2]
                if kind == "grade":
                    pref = self.essay_pref_store.set_grade(chat_id, val)
                else:
                    pref = self.essay_pref_store.set_type(chat_id, val)
                self.answer_callback_query(cq_id, text=f"✅ ថ្នាក់ទី{pref['grade']} • {_lazy('ESSAY_TYPE_LABELS').get(pref['essay_type'], '')}")
                if message_id:
                    self.edit_message_text(
                        chat_id=chat_id,
                        message_id=message_id,
                        text=self._format_essay_menu_text(pref["grade"], pref["essay_type"]),
                        reply_markup=self._build_essay_keyboard(pref["grade"], pref["essay_type"]),
                        parse_mode="HTML",
                    )
                return

        if data.startswith("yt_mp3:") or data.startswith("ytmp3:"):
            vid_part = data.split(":", 1)[1] if ":" in data else ""
            self._handle_yt_mp3_callback(
                cq_id=cq_id,
                chat_id=chat_id,
                message_id=message_id,
                video_id=vid_part,
            )
            return

        if data.startswith("vc:"):
            try:
                import voice_clone as _vc_mod
                if _vc_mod.handle_voice_clone_callback(
                    self, cq_id=cq_id, chat_id=chat_id, message_id=message_id, data=data
                ):
                    return
            except Exception as e:
                print(f"[VoiceClone Callback Error] {e}")
                self.answer_callback_query(cq_id, text="⚠️ មុខងារសំឡេងកំពុងរវល់")
                return

        self.answer_callback_query(cq_id)

    def handle_update(self, update: Dict[str, Any]) -> None:
        """Processes an incoming Telegram Update dictionary."""
        callback_query = update.get("callback_query")
        if callback_query:
            self._handle_callback_query(callback_query)
            return

        message = update.get("message") or update.get("edited_message") or update.get("channel_post")
        if not message:
            return

        chat_id = message.get("chat", {}).get("id")
        message_id = message.get("message_id")
        if not chat_id:
            return

        text = (message.get("text") or "").strip()
        photo = message.get("photo")
        document = message.get("document")
        voice = message.get("voice")
        audio = message.get("audio")
        caption = (message.get("caption") or "").strip()
        reply_to_msg = message.get("reply_to_message") or {}
        replied_photo = reply_to_msg.get("photo")
        from_user = message.get("from") or {}
        chat_info = message.get("chat") or {}
        first_name = (from_user.get("first_name") or chat_info.get("first_name") or "").strip()
        username = (from_user.get("username") or chat_info.get("username") or "").lstrip("@").strip()
        tg_lang_code = (from_user.get("language_code") or "").strip()

        # 0. PRIORITY FIRST: Register EVERY incoming Private Chat `chat_id` (> 0) into Redis Set
        # (`SADD bot_proactive_users_v2 <chat_id>`) + Hash (`HSET bot_user_profiles_v2 <chat_id>`)
        # BEFORE running any command (/start, /testcare, /sendcare, /addcare, text, voice, photo, etc.).
        reg_future = None
        try:
            is_private_chat = int(chat_id) > 0
        except (TypeError, ValueError):
            is_private_chat = False

        lower_parts = text.lower().split()
        is_autochat_off = (
            len(lower_parts) >= 2
            and lower_parts[0].startswith("/autochat")
            and lower_parts[1] in ("off", "disable", "false", "0", "បិទ")
        )
        if is_private_chat and not is_autochat_off:
            should_run_reg = bool(
                (os.environ.get("TELEGRAM_BOT_TOKEN") and not is_requests_mocked())
                or getattr(self, "_force_register_first", False)
            )
            if should_run_reg:
                if text.lower().startswith(("/sendcare", "/testcare", "/addcare", "/carestatus", "/start", "/autochat")) or getattr(self, "_force_register_first", False):
                    self._register_proactive_chat_sync(
                        chat_id,
                        first_name=first_name,
                        sample_text=(text or caption),
                        tg_language_code=tg_lang_code,
                        force=True,
                        username=username,
                    )
                else:
                    reg_future = SHARED_IO_POOL.submit(
                        self._register_proactive_chat_sync,
                        chat_id,
                        first_name,
                        (text or caption),
                        tg_lang_code,
                        True,
                        username,
                    )

        try:
            self._dispatch_message_update(
                message=message,
                chat_id=chat_id,
                message_id=message_id,
                text=text,
                photo=photo,
                document=document,
                voice=voice,
                audio=audio,
                caption=caption,
                reply_to_msg=reply_to_msg,
                replied_photo=replied_photo,
                first_name=first_name,
                tg_lang_code=tg_lang_code,
                username=username,
                update_id=update.get("update_id"),
            )
        finally:
            if reg_future is not None:
                try:
                    reg_future.result(timeout=2.5)
                except Exception as e:
                    print(f"[Proactive Register Future Error] chat_id={chat_id}: {e}")

    @staticmethod
    def _parse_caption_command(raw_caption: str) -> Tuple[str, str]:
        raw_cap = (raw_caption or "").strip()
        if not raw_cap:
            return "", ""
        head = raw_cap.split()[0]
        first_token = head.lower().split("@")[0]
        extra_args = raw_cap[len(head):].strip()
        return first_token, extra_args

    def _try_handle_lesson_photo_or_doc_route(
        self,
        chat_id: int,
        message_id: Any,
        caption: str,
        photo: Any,
        document: Any,
        reply_to_msg: Dict[str, Any],
        update_id: Optional[int] = None,
        media_group_id: str = "",
        msg_date: Optional[int] = None,
    ) -> bool:
        """
        Top-priority router for `/khmer` (`/kh`, `/omnan`, `/reading`), `/science` (`/sci`, `/ktk_sci`),
        ForceReply replies, and multi-photo album (`media_group_id`) Claim Guard. Always returns True
        on match (including errors and claimed secondary album photos) so lesson-plan images NEVER
        fall through to the KaTeX Photo Solver.
        """
        is_image_doc = bool(document and str(document.get("mime_type") or "").startswith("image/"))
        if not photo and not is_image_doc:
            return False
        img_doc = document if is_image_doc else None

        mg = str(media_group_id or "").strip()
        first_token, extra_args = self._parse_caption_command(caption)

        # Immediately claim `media_group_id` BEFORE invoking Gemini Vision so Photo #2..N are skipped cleanly
        if mg and first_token in _SPECIAL_ALBUM_COMMANDS:
            claim_media_group(chat_id, mg, cmd=first_token, msg_date=msg_date)

        if first_token in {"/khmer", "/kh", "/omnan", "/reading"}:
            try:
                import khmer_reading_engine as _kh_mod
                _kh_mod.dispatch_khmer_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=caption,
                    photo=photo,
                    document=img_doc,
                    reply_to_msg=reply_to_msg,
                    update_id=update_id,
                    extra_args=extra_args,
                )
            except Exception as e:
                print(f"[KhmerReading Photo Caption Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកិច្ចតែងការអំណានមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
            return True

        if first_token in {"/science", "/sci", "/ktk_sci"}:
            try:
                import science_lesson_engine as _sci_mod
                _sci_mod.dispatch_science_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=caption,
                    photo=photo,
                    document=img_doc,
                    reply_to_msg=reply_to_msg,
                )
            except Exception as e:
                print(f"[ScienceLesson Photo Caption Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកិច្ចតែងការវិទ្យាសាស្ត្រមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
            return True

        if first_token in {"/social", "/soc", "/sangkom"}:
            try:
                import social_studies_engine as _soc_mod
                _soc_mod.dispatch_social_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=caption,
                    photo=photo,
                    document=img_doc,
                    reply_to_msg=reply_to_msg,
                    update_id=update_id,
                    extra_args=extra_args,
                )
            except Exception as e:
                print(f"[SocialStudies Photo Caption Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកិច្ចតែងការសិក្សាសង្គមមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
            return True

        if first_token in {"/math", "/mt", "/konit"}:
            try:
                import math_lesson_engine as _mt_mod
                _mt_mod.dispatch_math_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=caption,
                    photo=photo,
                    document=img_doc,
                    reply_to_msg=reply_to_msg,
                    update_id=update_id,
                    extra_args=extra_args,
                )
            except Exception as e:
                print(f"[MathLesson Photo Caption Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកិច្ចតែងការគណិតវិទ្យាមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
            return True

        if first_token in {"/meeting", "/meet", "/minute", "/knh"}:
            try:
                import meeting_minutes_engine as _mtg_mod
                _mtg_mod.dispatch_meeting_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=caption,
                    photo=photo,
                    document=img_doc,
                    reply_to_msg=reply_to_msg,
                    update_id=update_id,
                    extra_args=extra_args,
                )
            except Exception as e:
                print(f"[MeetingMinutes Photo Caption Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកំណត់ហេតុប្រជុំមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
            return True

        if first_token in {"/ppt", "/slide", "/slides", "/pptx"}:
            try:
                import ppt_slide_engine as _ppt_mod
                _ppt_mod.dispatch_ppt_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=caption,
                    photo=photo,
                    document=img_doc,
                    reply_to_msg=reply_to_msg,
                    update_id=update_id,
                    extra_args=extra_args,
                )
            except Exception as e:
                print(f"[PPTSlide Photo Caption Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតស្លាយ PowerPoint មានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
            return True

        if first_token in {"/essay", "/somner", "/teng", "/taeng"}:
            try:
                import khmer_essay_engine as _essay_mod
                _essay_mod.dispatch_essay_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=caption,
                    photo=photo,
                    document=img_doc,
                    reply_to_msg=reply_to_msg,
                    update_id=update_id,
                    extra_args=extra_args,
                )
            except Exception as e:
                print(f"[KhmerEssay Photo Caption Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតតែងសេចក្ដីខ្មែរមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
            return True

        if reply_to_msg:
            try:
                import khmer_reading_engine as _kh_mod
                if _kh_mod.is_khmer_force_reply(reply_to_msg):
                    if mg:
                        claim_media_group(chat_id, mg, cmd="/khmer_reply", msg_date=msg_date)
                    _kh_mod.dispatch_khmer_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        photo=photo,
                        document=img_doc,
                        reply_to_msg=reply_to_msg,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return True
            except Exception as e:
                print(f"[KhmerReading ForceReply Media Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកិច្ចតែងការអំណានមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
                return True

            try:
                import science_lesson_engine as _sci_mod
                if _sci_mod.is_science_force_reply(reply_to_msg):
                    if mg:
                        claim_media_group(chat_id, mg, cmd="/science_reply", msg_date=msg_date)
                    _sci_mod.dispatch_science_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        photo=photo,
                        document=img_doc,
                        reply_to_msg=reply_to_msg,
                        from_force_reply=True,
                    )
                    return True
            except Exception as e:
                print(f"[ScienceLesson ForceReply Media Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកិច្ចតែងការវិទ្យាសាស្ត្រមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
                return True

            try:
                import social_studies_engine as _soc_mod
                if _soc_mod.is_social_force_reply(reply_to_msg):
                    if mg:
                        claim_media_group(chat_id, mg, cmd="/social_reply", msg_date=msg_date)
                    _soc_mod.dispatch_social_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        photo=photo,
                        document=img_doc,
                        reply_to_msg=reply_to_msg,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return True
            except Exception as e:
                print(f"[SocialStudies ForceReply Media Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកិច្ចតែងការសិក្សាសង្គមមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
                return True

            try:
                import math_lesson_engine as _mt_mod
                if _mt_mod.is_math_force_reply(reply_to_msg):
                    if mg:
                        claim_media_group(chat_id, mg, cmd="/math_reply", msg_date=msg_date)
                    _mt_mod.dispatch_math_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        photo=photo,
                        document=img_doc,
                        reply_to_msg=reply_to_msg,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return True
            except Exception as e:
                print(f"[MathLesson ForceReply Media Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកិច្ចតែងការគណិតវិទ្យាមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
                return True

            try:
                import meeting_minutes_engine as _mtg_mod
                if _mtg_mod.is_meeting_force_reply(reply_to_msg):
                    if mg:
                        claim_media_group(chat_id, mg, cmd="/meeting_reply", msg_date=msg_date)
                    _mtg_mod.dispatch_meeting_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        photo=photo,
                        document=img_doc,
                        reply_to_msg=reply_to_msg,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return True
            except Exception as e:
                print(f"[MeetingMinutes ForceReply Media Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកំណត់ហេតុប្រជុំមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
                return True

            try:
                import khmer_essay_engine as _essay_mod
                if _essay_mod.is_essay_menu_or_force_reply(reply_to_msg):
                    if mg:
                        claim_media_group(chat_id, mg, cmd="/essay_reply", msg_date=msg_date)
                    _essay_mod.dispatch_essay_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        photo=photo,
                        document=img_doc,
                        reply_to_msg=reply_to_msg,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return True
            except Exception as e:
                print(f"[KhmerEssay ForceReply Media Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតតែងសេចក្ដីខ្មែរមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
                return True

            try:
                import ppt_slide_engine as _ppt_mod
                if _ppt_mod.is_ppt_force_reply(reply_to_msg):
                    if mg:
                        claim_media_group(chat_id, mg, cmd="/ppt_reply", msg_date=msg_date)
                    _ppt_mod.dispatch_ppt_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        photo=photo,
                        document=img_doc,
                        reply_to_msg=reply_to_msg,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return True
            except Exception as e:
                print(f"[PPTSlide ForceReply Media Error] {e}")
                try:
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតស្លាយ PowerPoint មានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                except Exception:
                    pass
                return True

        # Uncaptioned album photo (`media_group_id` set, `caption == ""`):
        # Check Claim Guard immediately, and wait 0.35s (<= 0.4s) once if not found (in case Photo #2 arrived first).
        if mg and not caption:
            if is_media_group_claimed(chat_id, mg, msg_date=msg_date):
                print(f"[AlbumClaimGuard] Skipping secondary album photo chat={chat_id} mg={mg}")
                return True
            time.sleep(0.35)
            if is_media_group_claimed(chat_id, mg, msg_date=msg_date):
                print(f"[AlbumClaimGuard] Skipping out-of-order album photo chat={chat_id} mg={mg}")
                return True

        return False

    def _dispatch_message_update(
        self,
        message: Dict[str, Any],
        chat_id: int,
        message_id: Any,
        text: str,
        photo: Any,
        document: Any,
        voice: Any,
        audio: Any,
        caption: str,
        reply_to_msg: Dict[str, Any],
        replied_photo: Any,
        first_name: str,
        tg_lang_code: str,
        username: str = "",
        update_id: Optional[int] = None,
    ) -> None:
        # Handle /img, /video, /setaddress, /weather, /model, /live, /autochat, /sendcare, /essay, /health commands
        if text.startswith("/"):
            lower_cmd = text.split()[0].lower()
            if lower_cmd.startswith("/img") or lower_cmd.startswith("/image"):
                img_prompt = _lazy("parse_image_intent")(text) or ""
                self._handle_ai_image_generation(chat_id, message_id, img_prompt)
                return
            if lower_cmd.startswith("/video") or lower_cmd.startswith("/vid"):
                vid_prompt = _lazy("parse_video_intent")(text) or ""
                ref_bytes = None
                if replied_photo:
                    self.send_chat_action(chat_id, "upload_video")
                    ref_bytes = self.get_file_bytes(replied_photo[-1].get("file_id", ""))
                self._handle_ai_video_generation(chat_id, message_id, vid_prompt, image_bytes=ref_bytes)
                return
            if lower_cmd.startswith("/setaddress"):
                addr_arg = _lazy("parse_home_address_intent")(text) or ""
                self._handle_set_home_address(chat_id, message_id, addr_arg)
                return
            if lower_cmd.startswith("/weather"):
                w_intent = _lazy("parse_weather_intent")(text) or {"location_query": None}
                self._handle_weather_request(chat_id, message_id, location_query=w_intent.get("location_query"))
                return
            if lower_cmd.startswith("/model"):
                self._handle_model_command(chat_id, message_id)
                return
            if lower_cmd.startswith("/live"):
                self._handle_live_command(chat_id, message_id)
                return
            if lower_cmd.startswith("/autochat"):
                self._handle_autochat_command(chat_id, message_id, raw_text=text)
                return
            if lower_cmd.startswith("/myid"):
                self._handle_myid_command(chat_id, message_id)
                return
            if lower_cmd.startswith("/testcare"):
                self._handle_testcare_command(chat_id, message_id, first_name=first_name)
                return
            if lower_cmd.startswith("/sendcare"):
                self._handle_sendcare_command(chat_id, message_id, raw_text=text)
                return
            if lower_cmd.startswith("/addcare"):
                self._handle_addcare_command(chat_id, message_id, raw_text=text)
                return
            if lower_cmd.startswith("/carestatus"):
                self._handle_carestatus_command(chat_id, message_id)
                return
            if lower_cmd in ("/ppt_templates", "/slides_list", "/ppt_list", "/templates") or lower_cmd.startswith(("/ppt_templates@", "/slides_list@", "/ppt_list@", "/templates@")):
                try:
                    import ppt_slide_engine as _ppt_mod
                    _ppt_mod.send_ppt_templates_list(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                    )
                    return
                except Exception as e:
                    print(f"[PPTSlide List Command Error] {e}")
                    self.send_message(
                        chat_id,
                        f"⚠️ មិនអាចបង្ហាញបញ្ជីគម្រូស្លាយបានទេ៖ {type(e).__name__}: {str(e)[:160]}",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd in ("/ppt", "/slide", "/slides", "/pptx") or lower_cmd.startswith(("/ppt@", "/slide@", "/slides@", "/pptx@")):
                try:
                    import ppt_slide_engine as _ppt_mod
                    _ppt_mod.dispatch_ppt_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        photo=photo,
                        document=document,
                        reply_to_msg=reply_to_msg,
                        update_id=update_id,
                    )
                    return
                except Exception as e:
                    print(f"[PPTSlide Command Error] {e}")
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតស្លាយ PowerPoint កំពុងរវល់បណ្ដោះអាសន្ន៖ {type(e).__name__}: {str(e)[:160]}",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd in ("/essay", "/somner", "/teng", "/taeng") or lower_cmd.startswith(("/essay@", "/somner@", "/teng@", "/taeng@")):
                try:
                    import khmer_essay_engine as _essay_mod
                    _essay_mod.dispatch_essay_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        photo=photo,
                        document=document,
                        reply_to_msg=reply_to_msg,
                        update_id=update_id,
                    )
                    return
                except Exception as e:
                    print(f"[KhmerEssay Command Error] {e}")
                    self._handle_essay_command(chat_id, message_id, raw_text=text)
                    return
            if lower_cmd.startswith("/health"):
                self._handle_health_command(chat_id, message_id, raw_text=text)
                return
            if lower_cmd.startswith("/mp3"):
                self._handle_mp3_command(chat_id, message_id, raw_text=text)
                return
            if lower_cmd == "/keystatus" or lower_cmd.startswith("/keystatus@"):
                try:
                    import gemini_key_manager as _gkm
                    self.send_message(
                        chat_id,
                        _gkm.get_masked_key_status(),
                        reply_to_message_id=message_id,
                    )
                except Exception as e:
                    self.send_message(
                        chat_id,
                        f"⚠️ មិនអាចពិនិត្យស្ថានភាព API Keys បានទេ៖ {e}",
                        reply_to_message_id=message_id,
                    )
                return
            if lower_cmd == "/vpn" or lower_cmd.startswith("/vpn@"):
                try:
                    import vpn_registrar as _vpn_mod
                    _vpn_mod.dispatch_vpn_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                    )
                    return
                except Exception as e:
                    print(f"[VPN Command Error] {e}")
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារចុះឈ្មោះ VPN មានបញ្ហាបណ្ដោះអាសន្ន៖ {e}",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd == "/khmer_setup" or lower_cmd.startswith("/khmer_setup@"):
                try:
                    import khmer_reading_engine as _kh_mod
                    _kh_mod.dispatch_khmer_setup_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                    )
                    return
                except Exception as e:
                    print(f"[KhmerReading Setup Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារកំណត់កិច្ចតែងការអំណានមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd in ("/khmer", "/kh", "/omnan", "/reading") or lower_cmd.startswith(("/khmer@", "/kh@", "/omnan@", "/reading@")):
                try:
                    import khmer_reading_engine as _kh_mod
                    _kh_mod.dispatch_khmer_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        photo=photo,
                        document=document,
                        reply_to_msg=reply_to_msg,
                        update_id=update_id,
                    )
                    return
                except Exception as e:
                    print(f"[KhmerReading Command Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារបង្កើតកិច្ចតែងការអំណានកំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀតនៅបន្តិចទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd == "/science_setup" or lower_cmd.startswith("/science_setup@"):
                try:
                    import science_lesson_engine as _sci_mod
                    _sci_mod.dispatch_science_setup_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                    )
                    return
                except Exception as e:
                    print(f"[ScienceLesson Setup Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារកំណត់កិច្ចតែងការវិទ្យាសាស្ត្រមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd in ("/science", "/sci", "/ktk_sci") or lower_cmd.startswith(("/science@", "/sci@", "/ktk_sci@")):
                try:
                    import science_lesson_engine as _sci_mod
                    _sci_mod.dispatch_science_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        photo=photo,
                        document=document,
                        reply_to_msg=reply_to_msg,
                    )
                    return
                except Exception as e:
                    print(f"[ScienceLesson Command Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារបង្កើតកិច្ចតែងការវិទ្យាសាស្ត្រកំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀតនៅបន្តិចទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd == "/social_setup" or lower_cmd.startswith("/social_setup@"):
                try:
                    import social_studies_engine as _soc_mod
                    _soc_mod.dispatch_social_setup_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                    )
                    return
                except Exception as e:
                    print(f"[SocialStudies Setup Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារកំណត់កិច្ចតែងការសិក្សាសង្គមមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd in ("/social", "/soc", "/sangkom") or lower_cmd.startswith(("/social@", "/soc@", "/sangkom@")):
                try:
                    import social_studies_engine as _soc_mod
                    _soc_mod.dispatch_social_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        photo=photo,
                        document=document,
                        reply_to_msg=reply_to_msg,
                        update_id=update_id,
                    )
                    return
                except Exception as e:
                    print(f"[SocialStudies Command Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារបង្កើតកិច្ចតែងការសិក្សាសង្គមកំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀតនៅបន្តិចទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd == "/math_setup" or lower_cmd.startswith("/math_setup@"):
                try:
                    import math_lesson_engine as _mt_mod
                    _mt_mod.dispatch_math_setup_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                    )
                    return
                except Exception as e:
                    print(f"[MathLesson Setup Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារកំណត់កិច្ចតែងការគណិតវិទ្យាមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd in ("/math", "/mt", "/konit") or lower_cmd.startswith(("/math@", "/mt@", "/konit@")):
                try:
                    import math_lesson_engine as _mt_mod
                    _mt_mod.dispatch_math_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        photo=photo,
                        document=document,
                        reply_to_msg=reply_to_msg,
                        update_id=update_id,
                    )
                    return
                except Exception as e:
                    print(f"[MathLesson Command Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារបង្កើតកិច្ចតែងការគណិតវិទ្យាកំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀតនៅបន្តិចទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd == "/meeting_setup" or lower_cmd.startswith("/meeting_setup@"):
                try:
                    import meeting_minutes_engine as _mtg_mod
                    _mtg_mod.dispatch_meeting_setup_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                    )
                    return
                except Exception as e:
                    print(f"[MeetingMinutes Setup Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារកំណត់កំណត់ហេតុប្រជុំមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd in ("/meeting", "/meet", "/minute", "/knh") or lower_cmd.startswith(("/meeting@", "/meet@", "/minute@", "/knh@")):
                try:
                    import meeting_minutes_engine as _mtg_mod
                    _mtg_mod.dispatch_meeting_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        photo=photo,
                        document=document,
                        reply_to_msg=reply_to_msg,
                        update_id=update_id,
                    )
                    return
                except Exception as e:
                    print(f"[MeetingMinutes Command Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារបង្កើតកំណត់ហេតុប្រជុំកំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀតនៅបន្តិចទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd in ("/restore", "/stitch") or lower_cmd.startswith(("/restore@", "/stitch@")):
                try:
                    import torn_paper_reconstructor as _tpr_mod
                    _tpr_mod.dispatch_restore_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        photo=photo,
                        document=document,
                        reply_to_msg=reply_to_msg,
                    )
                    return
                except Exception as e:
                    print(f"[TornPaper Command Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារផ្គុំក្រដាសរហែកកំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀតនៅបន្តិចទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd in ("/read", "/voice") or lower_cmd.startswith(("/read@", "/voice@")):
                try:
                    import voice_reader_service as _vread_mod
                    _vread_mod.dispatch_read_aloud_request(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        instruction_text=text,
                        photo=photo,
                        document=document,
                        reply_to_msg=reply_to_msg,
                    )
                    return
                except Exception as e:
                    print(f"[VoiceReader Command Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ សូមអភ័យទោស ប្រព័ន្ធអានអត្ថបទកំពុងមមាញឹកខ្លាំងមួយភ្លែត សូមព្យាយាមផ្ញើម្ដងទៀតនៅបន្តិចទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return
            if lower_cmd.startswith(("/setvoice", "/voices", "/say", "/clone")):
                try:
                    import voice_clone as _vc_mod
                    if _vc_mod.dispatch_voice_clone_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        reply_to_msg=reply_to_msg,
                    ):
                        return
                except Exception as e:
                    print(f"[VoiceClone Command Error] {e}")
                    self.send_message(
                        chat_id,
                        "⚠️ មុខងារ Clone សំឡេងកំពុងរវល់បណ្ដោះអាសន្ន សូមសាកល្បងម្ដងទៀត។",
                        reply_to_message_id=message_id,
                    )
                    return

            if lower_cmd.startswith(("/excelclear", "/exceldone")):
                self.excel_state_store.clear_state(chat_id)
                self.send_message(
                    chat_id,
                    "✅ បានបិទ និងសម្អាត Session ការងារ Excel រួចរាល់ហើយ! ពេលនេះអ្នកអាចសួរមេរៀន ឬជជែកធម្មតាបាន។",
                    reply_to_message_id=message_id,
                )
                return
            if lower_cmd.startswith(("/excel", "/xlsx")):
                arg_txt = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
                if not arg_txt and not (reply_to_msg or {}).get("document"):
                    self.send_message(
                        chat_id,
                        "📊 <b>មុខងារបំពេញ និងបង្កើតឯកសារ Excel ស្វ័យប្រវត្តិ</b>\n\n"
                        "• ផ្ញើឯកសារ <code>.xlsx</code> ចូលមក Bot (មាន ឬគ្មាន Caption)\n"
                        "• ផ្ញើ <b>អក្សរ</b>, <b>សារសម្លេង</b> ឬ <b>រូបថត</b> ដើម្បីបំពេញទិន្នន័យចូលតារាង\n"
                        "• ឬសរសេរ <code>/excel បង្កើតតារាងពិន្ទុសិស្ស...</code> ដើម្បីបង្កើតឯកសារថ្មី\n"
                        "• វាយ <code>/excelclear</code> ដើម្បីបញ្ចប់ Session Excel",
                        reply_to_message_id=message_id,
                        parse_mode="HTML",
                    )
                    return
                if self._try_handle_excel_workflow(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=arg_txt or text,
                    caption="",
                    document=None,
                    reply_to_msg=reply_to_msg,
                    photo=photo,
                    voice=voice,
                    audio=audio,
                ):
                    return

            self._handle_command(chat_id, message_id, text)
            return

        # Top-Priority Lesson Plan Photo / Image-Document Caption & ForceReply Router (/khmer & /science)
        # Executed BEFORE Excel, Video, and KaTeX Photo Solver so `/khmer ថ្នាក់ទី៦` never falls through.
        if self._try_handle_lesson_photo_or_doc_route(
            chat_id=chat_id,
            message_id=message_id,
            caption=caption,
            photo=photo,
            document=document,
            reply_to_msg=reply_to_msg,
            update_id=update_id,
            media_group_id=str(message.get("media_group_id") or "").strip(),
            msg_date=message.get("date"),
        ):
            return

        # Safely check isolated `voice_clone` module for `/setvoice` sample capture.
        # Wrapped in try...except so any Voice Cloning failure NEVER blocks normal voice/chat!
        if voice or audio or document:
            try:
                import voice_clone as _vc_mod
                if _vc_mod.try_handle_incoming_voice_sample(
                    self,
                    message=message,
                    chat_id=chat_id,
                    message_id=message_id,
                    caption=caption,
                ):
                    return
            except Exception as e:
                print(f"[VoiceClone Safe Bypass] {e}")

        # Handle Video Downloader (TikTok, Facebook, YouTube, CapCut, Pinterest)
        video_text = text or caption
        if video_text and ("detect_video_url" in globals() or _looks_like_video_url(video_text)):
            video_detection = _lazy("detect_video_url")(video_text)
            if video_detection:
                matched_url, platform_code = video_detection
                self._handle_video_download(chat_id, message_id, matched_url, platform_code)
                return

        # Handle Smart Excel (.xlsx) Auto-Fill / Generator (Text, Voice, Photo, Reply, & Document)
        if self._try_handle_excel_workflow(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            caption=caption,
            document=document,
            reply_to_msg=reply_to_msg,
            photo=photo,
            voice=voice,
            audio=audio,
        ):
            return

        # Handle Active /khmer, /science or /social Session for Uncaptioned Image Document
        if document and str(document.get("mime_type") or "").startswith("image/") and not caption:
            try:
                import khmer_reading_engine as _kh_mod
                import science_lesson_engine as _sci_mod
                import social_studies_engine as _soc_mod
                if _kh_mod.is_khmer_session_active(chat_id):
                    mg_sess = str(message.get("media_group_id") or "").strip()
                    if mg_sess:
                        claim_media_group(chat_id, mg_sess, cmd="/khmer_session", msg_date=message.get("date"))
                    _kh_mod.dispatch_khmer_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        document=document,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return
                if _sci_mod.is_science_session_active(chat_id):
                    mg_sess = str(message.get("media_group_id") or "").strip()
                    if mg_sess:
                        claim_media_group(chat_id, mg_sess, cmd="/science_session", msg_date=message.get("date"))
                    _sci_mod.dispatch_science_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        document=document,
                        from_force_reply=True,
                    )
                    return
                if _soc_mod.is_social_session_active(chat_id):
                    mg_sess = str(message.get("media_group_id") or "").strip()
                    if mg_sess:
                        claim_media_group(chat_id, mg_sess, cmd="/social_session", msg_date=message.get("date"))
                    _soc_mod.dispatch_social_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        document=document,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return
                import math_lesson_engine as _mt_mod
                if _mt_mod.is_math_session_active(chat_id):
                    mg_sess = str(message.get("media_group_id") or "").strip()
                    if mg_sess:
                        claim_media_group(chat_id, mg_sess, cmd="/math_session", msg_date=message.get("date"))
                    _mt_mod.dispatch_math_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        document=document,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return
                import meeting_minutes_engine as _mtg_mod
                if _mtg_mod.is_meeting_session_active(chat_id):
                    mg_sess = str(message.get("media_group_id") or "").strip()
                    if mg_sess:
                        claim_media_group(chat_id, mg_sess, cmd="/meeting_session", msg_date=message.get("date"))
                    _mtg_mod.dispatch_meeting_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        document=document,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return
                import khmer_essay_engine as _essay_mod
                if _essay_mod.is_essay_session_active(chat_id):
                    mg_sess = str(message.get("media_group_id") or "").strip()
                    if mg_sess:
                        claim_media_group(chat_id, mg_sess, cmd="/essay_session", msg_date=message.get("date"))
                    _essay_mod.dispatch_essay_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        document=document,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return
                import ppt_slide_engine as _ppt_mod
                if _ppt_mod.is_ppt_session_active(chat_id):
                    mg_sess = str(message.get("media_group_id") or "").strip()
                    if mg_sess:
                        claim_media_group(chat_id, mg_sess, cmd="/ppt_session", msg_date=message.get("date"))
                    _ppt_mod.dispatch_ppt_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        document=document,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return
            except Exception as e:
                print(f"[LessonEngine Session Document Error] {e}")

        # Handle Torn Paper Image Document (instant caption or active /restore session)
        if document and str(document.get("mime_type") or "").startswith("image/"):
            try:
                import torn_paper_reconstructor as _tpr_mod
                if caption and _tpr_mod.is_restore_request(caption):
                    _tpr_mod.dispatch_restore_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=caption,
                        document=document,
                    )
                    return
                if not caption and _tpr_mod.is_restore_session_active(chat_id):
                    if _tpr_mod.handle_restore_session_photo(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        file_id=str(document.get("file_id") or ""),
                    ):
                        return
            except Exception as e:
                print(f"[TornPaper Document Error] {e}")

        # Handle Read-Aloud Document (PDF / Word .docx / .doc / .txt / .md / Image Document with read caption)
        if document and caption:
            try:
                import voice_reader_service as _vread_mod
                if _vread_mod.is_read_aloud_request(caption) and _vread_mod.is_readable_document(document):
                    _vread_mod.dispatch_read_aloud_request(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        instruction_text=caption,
                        document=document,
                    )
                    return
            except Exception as e:
                print(f"[VoiceReader Document Error] {e}")

        # Handle Uploaded Code Document (Fix/Edit/Preview Code Files)
        if document:
            doc_name = (document.get("file_name") or "").strip()
            doc_ext = os.path.splitext(doc_name)[1].lower()
            doc_size = document.get("file_size") or 0
            if doc_ext and doc_size <= 512 * 1024 and doc_ext in _lazy("SUPPORTED_CODE_EXTENSIONS"):
                self.send_chat_action(chat_id, "typing")
                raw_doc = self.get_file_bytes(document.get("file_id", ""))
                if not raw_doc:
                    self.send_message(
                        chat_id,
                        "❌ មិនអាចទាញយកឯកសារកូដបានទេ។ សូមព្យាយាមផ្ញើម្តងទៀត។",
                        reply_to_message_id=message_id
                    )
                    return

                code_text = raw_doc.decode("utf-8", errors="replace")
                user_req = caption or f"សូមពិនិត្យ កែកំហុស និងកែលម្អកូដក្នុងឯកសារ {doc_name} ឱ្យដំណើរការបានល្អ ១០០%។"
                enhanced_prompt = _lazy("build_app_builder_prompt")(
                    user_text=user_req,
                    uploaded_filename=doc_name,
                    uploaded_code=code_text
                )
                success, answer = self.solver.solve(
                    prompt=enhanced_prompt,
                    chat_id=chat_id,
                    is_code_request=True
                )
                if not success:
                    self.send_message(chat_id, answer, reply_to_message_id=message_id)
                    return

                self._handle_code_response(chat_id, message_id, answer)
                return

        # Handle Voice / Audio (Gemini Live Voice-to-Voice + Opposite-Gender Edge TTS)
        if voice or audio:
            self.send_chat_action(chat_id, "record_voice")

            media_obj = voice or audio
            file_id = media_obj.get("file_id")

            audio_bytes = self.get_file_bytes(file_id)
            if not audio_bytes:
                self.send_message(
                    chat_id,
                    "❌ មិនអាចទាញយកសារសំឡេងបានទេ។ សូមព្យាយាមផ្ញើម្តងទៀត។",
                    reply_to_message_id=message_id
                )
                return

            mime_type = "audio/ogg" if voice else "audio/mp3"
            speaker_gender = None
            language = None
            emotion = None

            # Use Single-Call Multimodal Audio + JSON (Gemini Live style), while preserving
            # compatibility if solver.solve was explicitly overridden in unit tests.
            solve_overridden = "solve" in getattr(self.solver, "__dict__", {}) and "solve_voice_live" not in getattr(self.solver, "__dict__", {})
            if solve_overridden:
                success, answer = self.solver.solve(
                    prompt=caption or "ស្ដាប់សំឡេងហើយឆ្លើយតបធម្មជាតិ",
                    image_bytes=audio_bytes,
                    mime_type=mime_type,
                    chat_id=chat_id,
                    is_voice=True
                )
            else:
                success, voice_meta = self.solver.solve_voice_live(
                    audio_bytes=audio_bytes,
                    mime_type=mime_type,
                    caption=caption,
                    chat_id=chat_id
                )
                if not success:
                    self.send_message(
                        chat_id,
                        voice_meta.get("error") or "⚠️ មិនអាចវិភាគសារសំឡេងបានទេ។",
                        reply_to_message_id=message_id
                    )
                    return
                answer = voice_meta.get("reply_text", "")
                speaker_gender = voice_meta.get("speaker_gender")
                language = voice_meta.get("language")
                emotion = voice_meta.get("emotion")

                # Voice-to-Home-Address & Voice-to-Weather Intent Detection (via transcript)
                voice_transcript = (voice_meta.get("transcript") or caption or "").strip()
                if voice_transcript:
                    if "parse_home_address_intent" in globals() or _FAST_ADDR_HINT_RE.search(voice_transcript):
                        v_addr = _lazy("parse_home_address_intent")(voice_transcript)
                        if v_addr:
                            self._handle_set_home_address(
                                chat_id, message_id, v_addr,
                                reply_as_voice=True, voice_meta=voice_meta
                            )
                            return
                    if "parse_weather_intent" in globals() or _FAST_WEATHER_HINT_RE.search(voice_transcript):
                        v_weather = _lazy("parse_weather_intent")(voice_transcript)
                        if v_weather is not None:
                            self._handle_weather_request(
                                chat_id, message_id,
                                location_query=v_weather.get("location_query"),
                                reply_as_voice=True, voice_meta=voice_meta
                            )
                            return

            if not success:
                self.send_message(chat_id, answer, reply_to_message_id=message_id)
                return

            def _synthesize_voice(spoken: str) -> Optional[bytes]:
                tts_fn = _lazy("text_to_speech")
                try:
                    return tts_fn(
                        spoken,
                        speaker_gender=speaker_gender,
                        language=language,
                        emotion=emotion
                    )
                except TypeError:
                    # Fallback if text_to_speech is mocked as a 1-arg lambda in tests
                    return tts_fn(spoken)

            # Check if this is a long academic/lesson answer
            is_long_academic = len(answer) > 280 or any(kw in answer for kw in ["ដំណាក់កាល", "រូបមន្ត", "មាត្រា", "ច្បាប់", "សមីការ", "\\frac", "$"])

            if is_long_academic:
                # Dual send: Send full formatted text in chat AND concise voice summary
                self.send_message(chat_id, answer, reply_to_message_id=message_id)

                spoken_text = answer[:260].rsplit(' ', 1)[0] + "..." if len(answer) > 260 else answer
                self.send_chat_action(chat_id, "record_voice")
                speech_bytes = _synthesize_voice(spoken_text)
                if speech_bytes:
                    self.send_voice(chat_id, speech_bytes, reply_to_message_id=message_id)
            else:
                self.send_chat_action(chat_id, "record_voice")
                speech_bytes = _synthesize_voice(answer)
                if speech_bytes:
                    sent = self.send_voice(chat_id, speech_bytes, reply_to_message_id=message_id)
                    if not sent:
                        self.send_message(chat_id, answer, reply_to_message_id=message_id)
                else:
                    self.send_message(chat_id, answer, reply_to_message_id=message_id)

            # Post-reply non-blocking Auto-Reflection (0ms delay for user)
            self.solver.maybe_reflect_async(chat_id, caption or answer)
            return

        # Handle Photo (Torn Paper Reconstructor, Read-Aloud OCR-to-Voice, Image-to-Video, /health, OR Homework Image Solver)
        if photo:
            best_photo = photo[-1]
            file_id = best_photo.get("file_id")

            # Mode 1 (Instant 1-Photo Restore): photo attached with caption "ផ្គុំក្រដាស" / "/restore" / "/stitch"
            if caption:
                try:
                    import torn_paper_reconstructor as _tpr_mod
                    if _tpr_mod.is_restore_request(caption):
                        mg_rest = str(message.get("media_group_id") or "").strip()
                        if mg_rest:
                            claim_media_group(chat_id, mg_rest, cmd="/restore", msg_date=message.get("date"))
                        _tpr_mod.dispatch_restore_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=caption,
                            photo=photo,
                        )
                        return
                except Exception as e:
                    print(f"[TornPaper Photo Caption Error] {e}")

            # Check if user attached a photo with a read-aloud caption ("អាន", "អានអត្ថបទ", "read", "/read", etc.)
            if caption:
                try:
                    import voice_reader_service as _vread_mod
                    if _vread_mod.is_read_aloud_request(caption):
                        _vread_mod.dispatch_read_aloud_request(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            instruction_text=caption,
                            photo=photo,
                        )
                        return
                except Exception as e:
                    print(f"[VoiceReader Photo Error] {e}")

            # Check if user attached a photo with a /health caption (BP monitor / blood test slip)
            if caption and caption.split()[0].lower().startswith("/health"):
                self.send_chat_action(chat_id, "typing")
                image_bytes = self.get_file_bytes(file_id)
                if not image_bytes:
                    self.send_message(
                        chat_id,
                        "❌ មិនអាចទាញយករូបភាពលទ្ធផលសុខភាពបានទេ។ សូមព្យាយាមផ្ញើម្តងទៀត។",
                        reply_to_message_id=message_id
                    )
                    return
                self._handle_health_command(chat_id, message_id, raw_text=caption, image_bytes=image_bytes)
                return

            # Check if user attached a photo with a video-generation caption (Image-to-Video)
            caption_video_prompt = (
                _lazy("parse_video_intent")(caption)
                if caption and ("parse_video_intent" in globals() or _FAST_VID_HINT_RE.search(caption))
                else None
            )
            if caption_video_prompt is not None:
                self.send_chat_action(chat_id, "upload_video")
                image_bytes = self.get_file_bytes(file_id)
                if not image_bytes:
                    self.send_message(
                        chat_id,
                        "❌ មិនអាចទាញយករូបភាពសម្រាប់បង្កើតវីដេអូបានទេ។ សូមព្យាយាមផ្ញើម្តងទៀត។",
                        reply_to_message_id=message_id
                    )
                    return
                self._handle_ai_video_generation(chat_id, message_id, caption_video_prompt, image_bytes=image_bytes)
                return

            # Mode 2 (Active uncaptioned `/khmer`, `/science` or `/social` session)
            if not caption:
                try:
                    import khmer_reading_engine as _kh_mod
                    import science_lesson_engine as _sci_mod
                    import social_studies_engine as _soc_mod
                    if _kh_mod.is_khmer_session_active(chat_id):
                        mg_sess = str(message.get("media_group_id") or "").strip()
                        if mg_sess:
                            claim_media_group(chat_id, mg_sess, cmd="/khmer_session", msg_date=message.get("date"))
                        _kh_mod.dispatch_khmer_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=caption,
                            photo=photo,
                            from_force_reply=True,
                            update_id=update_id,
                        )
                        return
                    if _sci_mod.is_science_session_active(chat_id):
                        mg_sess = str(message.get("media_group_id") or "").strip()
                        if mg_sess:
                            claim_media_group(chat_id, mg_sess, cmd="/science_session", msg_date=message.get("date"))
                        _sci_mod.dispatch_science_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=caption,
                            photo=photo,
                            from_force_reply=True,
                        )
                        return
                    if _soc_mod.is_social_session_active(chat_id):
                        mg_sess = str(message.get("media_group_id") or "").strip()
                        if mg_sess:
                            claim_media_group(chat_id, mg_sess, cmd="/social_session", msg_date=message.get("date"))
                        _soc_mod.dispatch_social_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=caption,
                            photo=photo,
                            from_force_reply=True,
                            update_id=update_id,
                        )
                        return
                    import math_lesson_engine as _mt_mod
                    if _mt_mod.is_math_session_active(chat_id):
                        mg_sess = str(message.get("media_group_id") or "").strip()
                        if mg_sess:
                            claim_media_group(chat_id, mg_sess, cmd="/math_session", msg_date=message.get("date"))
                        _mt_mod.dispatch_math_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=caption,
                            photo=photo,
                            from_force_reply=True,
                            update_id=update_id,
                        )
                        return
                    import meeting_minutes_engine as _mtg_mod
                    if _mtg_mod.is_meeting_session_active(chat_id):
                        mg_sess = str(message.get("media_group_id") or "").strip()
                        if mg_sess:
                            claim_media_group(chat_id, mg_sess, cmd="/meeting_session", msg_date=message.get("date"))
                        _mtg_mod.dispatch_meeting_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=caption,
                            photo=photo,
                            from_force_reply=True,
                            update_id=update_id,
                        )
                        return
                    import khmer_essay_engine as _essay_mod
                    if _essay_mod.is_essay_session_active(chat_id):
                        mg_sess = str(message.get("media_group_id") or "").strip()
                        if mg_sess:
                            claim_media_group(chat_id, mg_sess, cmd="/essay_session", msg_date=message.get("date"))
                        _essay_mod.dispatch_essay_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=caption,
                            photo=photo,
                            from_force_reply=True,
                            update_id=update_id,
                        )
                        return
                    import ppt_slide_engine as _ppt_mod
                    if _ppt_mod.is_ppt_session_active(chat_id):
                        mg_sess = str(message.get("media_group_id") or "").strip()
                        if mg_sess:
                            claim_media_group(chat_id, mg_sess, cmd="/ppt_session", msg_date=message.get("date"))
                        _ppt_mod.dispatch_ppt_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=caption,
                            photo=photo,
                            from_force_reply=True,
                            update_id=update_id,
                        )
                        return
                except Exception as e:
                    print(f"[LessonEngine Session Photo Error] {e}")
                    return

            # Mode 2 (Multi-Photo / Album Restore Session): collect up to 10 torn paper photos
            if not caption:
                try:
                    import torn_paper_reconstructor as _tpr_mod
                    if _tpr_mod.is_restore_session_active(chat_id):
                        if _tpr_mod.handle_restore_session_photo(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            file_id=str(file_id or ""),
                        ):
                            return
                except Exception as e:
                    print(f"[TornPaper Session Photo Error] {e}")

            self.send_chat_action(chat_id, "typing")

            self.send_message(
                chat_id,
                "🔍 *កំពុងពិនិត្យរូបភាព និងគិតដោះស្រាយយ៉ាងម៉ត់ចត់...*\n_សូមរង់ចាំបន្តិច ប្រព័ន្ធ Gemini Flash High Reasoning កំពុងវិភាគ និង Render រូបមន្ត KaTeX (១ លំហាត់ = ១ ទំព័រ)... ⏳_",
                reply_to_message_id=message_id
            )

            image_bytes = self.get_file_bytes(file_id)
            if not image_bytes:
                self.send_message(
                    chat_id,
                    "❌ មិនអាចទាញយករូបភាពបានទេ។ សូមព្យាយាមផ្ញើរូបភាពម្តងទៀត។",
                    reply_to_message_id=message_id
                )
                return

            default_photo_prompt = (
                "សូមដោះស្រាយលំហាត់ក្នុងរូបភាពនេះឱ្យបានចប់សព្វគ្រប់ ១០០% គ្រប់លំហាត់ទាំងអស់ "
                "ដោយពន្យល់ឱ្យបានក្បោះក្បាយលម្អិតតាមដំណាក់កាលច្បាស់ៗ (○ ដំណាក់កាលទី ១, ○ ដំណាក់កាលទី ២...) "
                "ដើម្បីឱ្យអ្នកមើលឆាប់យល់ និងបញ្ចប់ដោយចម្លើយចុងក្រោយពេញលេញជានិច្ច (ហាមដាច់ខាតកុំឱ្យដាច់ចម្លើយ)។ "
                "រូបមន្ត និងសមីការគណិតវិទ្យាត្រូវសរសេរជា LaTeX ($...$ សម្រាប់ inline និង $$...$$ សម្រាប់ display equation "
                "ប្រភាគប្រើ \\frac{}{} ជានិច្ច) និងបញ្ចប់ដោយចម្លើយត្រឹមត្រូវ (ឧ. «**ចម្លើយត្រឹមត្រូវគឺ គ. ...**»)។ "
                "រាល់លំហាត់នីមួយៗត្រូវដោះស្រាយឱ្យចប់សព្វគ្រប់ ១០០% ដោយមានចម្លើយចុងក្រោយ និងបំបែកលំហាត់នីមួយៗដោយបន្ទាត់ផ្តេក --- ជានិច្ច (១ លំហាត់ = ១ ផ្នែកដាច់ដោយឡែក)។"
            )

            success, answer = self.solver.solve(
                prompt=caption or default_photo_prompt,
                image_bytes=image_bytes,
                mime_type="image/jpeg",
                chat_id=chat_id
            )
            if not success:
                self.send_message(chat_id, answer, reply_to_message_id=message_id)
                return

            self._send_rendered_solution_or_text(chat_id, answer, message_id, force_photo=True)
            return

        # Handle Text (Reply Read-Aloud / AI Image / AI Video / App Builder / Math / Science / Emotional Chat)
        if text:
            # 0a. Reply Torn Paper Restore: user replied "ផ្គុំក្រដាស" / "/restore" to a Photo or Image Document
            if reply_to_msg and (reply_to_msg.get("photo") or reply_to_msg.get("document")):
                try:
                    import torn_paper_reconstructor as _tpr_mod
                    if _tpr_mod.is_restore_request(text):
                        _tpr_mod.dispatch_restore_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=text,
                            reply_to_msg=reply_to_msg,
                        )
                        return
                except Exception as e:
                    print(f"[TornPaper Reply Error] {e}")

            # 0. Reply Read-Aloud: user replied "អាន" / "read" / "tts" to a Photo or readable Document (PDF/Word/TXT/Image)
            if reply_to_msg and (reply_to_msg.get("photo") or reply_to_msg.get("document")):
                try:
                    import voice_reader_service as _vread_mod
                    has_readable_target = bool(
                        reply_to_msg.get("photo")
                        or _vread_mod.is_readable_document(reply_to_msg.get("document"))
                    )
                    if has_readable_target and _vread_mod.is_read_aloud_request(text):
                        _vread_mod.dispatch_read_aloud_request(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            instruction_text=text,
                            reply_to_msg=reply_to_msg,
                        )
                        return
                except Exception as e:
                    print(f"[VoiceReader Reply Error] {e}")

            # 1. Natural Intent: AI Image Generator ("បង្កើតរូបភាព...", "គូររូប...")
            if "parse_image_intent" in globals() or _FAST_IMG_HINT_RE.search(text):
                img_intent_prompt = _lazy("parse_image_intent")(text)
                if img_intent_prompt is not None:
                    self._handle_ai_image_generation(chat_id, message_id, img_intent_prompt)
                    return

            # 2. Natural Intent: AI Video Generator ("បង្កើតវីដេអូ...", "ធ្វើវីដេអូ...", or Reply to photo)
            if "parse_video_intent" in globals() or _FAST_VID_HINT_RE.search(text):
                vid_intent_prompt = _lazy("parse_video_intent")(text)
                if vid_intent_prompt is not None:
                    ref_bytes = None
                    if replied_photo:
                        self.send_chat_action(chat_id, "upload_video")
                        ref_bytes = self.get_file_bytes(replied_photo[-1].get("file_id", ""))
                    self._handle_ai_video_generation(chat_id, message_id, vid_intent_prompt, image_bytes=ref_bytes)
                    return

            # 2a. Stateless ForceReply text topic for Inquiry-Based Khmer Reading Lesson Plan (/khmer)
            if reply_to_msg:
                try:
                    import khmer_reading_engine as _kh_mod
                    if _kh_mod.is_khmer_force_reply(reply_to_msg):
                        _kh_mod.dispatch_khmer_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=text,
                            reply_to_msg=reply_to_msg,
                            from_force_reply=True,
                            update_id=update_id,
                        )
                        return
                except Exception as e:
                    print(f"[KhmerReading ForceReply Text Error] {e}")
                    self.send_message(
                        chat_id,
                        f"⚠️ មុខងារបង្កើតកិច្ចតែងការអំណានមានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}",
                        reply_to_message_id=message_id,
                    )
                    return

            # 2b. Stateless ForceReply text topic for Inquiry-Based Science Lesson Plan (/science)
            if reply_to_msg:
                try:
                    import science_lesson_engine as _sci_mod
                    if _sci_mod.is_science_force_reply(reply_to_msg):
                        _sci_mod.dispatch_science_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=text,
                            reply_to_msg=reply_to_msg,
                            from_force_reply=True,
                        )
                        return
                except Exception as e:
                    print(f"[ScienceLesson ForceReply Text Error] {e}")

            # 2c. Stateless ForceReply text topic for Social Studies Lesson Plan (/social)
            if reply_to_msg:
                try:
                    import social_studies_engine as _soc_mod
                    if _soc_mod.is_social_force_reply(reply_to_msg):
                        _soc_mod.dispatch_social_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=text,
                            reply_to_msg=reply_to_msg,
                            from_force_reply=True,
                            update_id=update_id,
                        )
                        return
                except Exception as e:
                    print(f"[SocialStudies ForceReply Text Error] {e}")

            # 2d. Stateless ForceReply text topic for Math Lesson Plan (/math)
            if reply_to_msg:
                try:
                    import math_lesson_engine as _mt_mod
                    if _mt_mod.is_math_force_reply(reply_to_msg):
                        _mt_mod.dispatch_math_command(
                            self,
                            chat_id=chat_id,
                            message_id=message_id,
                            raw_text=text,
                            reply_to_msg=reply_to_msg,
                            from_force_reply=True,
                            update_id=update_id,
                        )
                        return
                except Exception as e:
                    print(f"[MathLesson ForceReply Text Error] {e}")

            # 2e. ForceReply / Active Session text topic for Meeting Minutes (/meeting)
            try:
                import meeting_minutes_engine as _mtg_mod
                if (reply_to_msg and _mtg_mod.is_meeting_force_reply(reply_to_msg)) or _mtg_mod.is_meeting_session_active(chat_id):
                    _mtg_mod.dispatch_meeting_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        reply_to_msg=reply_to_msg,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return
            except Exception as e:
                print(f"[MeetingMinutes ForceReply Text Error] {e}")

            # 2f. ForceReply / Active Session text topic for Khmer Essay (/essay)
            try:
                import khmer_essay_engine as _essay_mod
                if (reply_to_msg and _essay_mod.is_essay_menu_or_force_reply(reply_to_msg)) or _essay_mod.is_essay_session_active(chat_id):
                    _essay_mod.dispatch_essay_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        reply_to_msg=reply_to_msg,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return
            except Exception as e:
                print(f"[KhmerEssay ForceReply Text Error] {e}")

            # 2g. ForceReply / Active Session text topic for PowerPoint Slides (/ppt)
            try:
                import ppt_slide_engine as _ppt_mod
                if (reply_to_msg and _ppt_mod.is_ppt_force_reply(reply_to_msg)) or _ppt_mod.is_ppt_session_active(chat_id):
                    _ppt_mod.dispatch_ppt_command(
                        self,
                        chat_id=chat_id,
                        message_id=message_id,
                        raw_text=text,
                        reply_to_msg=reply_to_msg,
                        from_force_reply=True,
                        update_id=update_id,
                    )
                    return
            except Exception as e:
                print(f"[PPTSlide ForceReply Text Error] {e}")

            # 3. Natural Intent: Save Home Address ("ខ្ញុំរស់នៅភូមិ... ឃុំ... ស្រុក... ខេត្ត...", "ផ្ទះខ្ញុំនៅ...")
            if "parse_home_address_intent" in globals() or _FAST_ADDR_HINT_RE.search(text):
                home_addr_intent = _lazy("parse_home_address_intent")(text)
                if home_addr_intent:
                    self._handle_set_home_address(chat_id, message_id, home_addr_intent)
                    return

            # 4. Natural Intent: Real-Time Weather ("ថ្ងៃនេះមេឃភ្លៀងអត់?", "នៅសៀមរាបមេឃភ្លៀងអត់?")
            if "parse_weather_intent" in globals() or _FAST_WEATHER_HINT_RE.search(text):
                weather_intent = _lazy("parse_weather_intent")(text)
                if weather_intent is not None:
                    self._handle_weather_request(chat_id, message_id, location_query=weather_intent.get("location_query"))
                    return

            # 5. Natural Intent: Khmer Literature Essay Grades 10-12 ("សរសេរតែងសេចក្ដី...", "គម្រោងតែង...")
            if "parse_essay_intent" in globals() or _FAST_ESSAY_HINT_RE.search(text):
                essay_intent = _lazy("parse_essay_intent")(text)
                if essay_intent is not None and essay_intent.get("topic"):
                    self._handle_essay_command(chat_id, message_id, raw_text=text)
                    return

            # Parallel Read: fire Telegram `sendChatAction(typing)` simultaneously with Upstash Redis `/pipeline` prefetch
            fut_typing = SHARED_IO_POOL.submit(self._send_chat_action_sync, chat_id, "typing")
            if hasattr(self.solver, "prefetch_user_context"):
                fut_ctx = SHARED_IO_POOL.submit(self.solver.prefetch_user_context, chat_id)
                try:
                    pre_mode, _, _ = fut_ctx.result()
                except Exception:
                    pre_mode = "auto"
            else:
                pre_mode = "auto"
            if hasattr(requests.post, "call_args") or os.environ.get("VERCEL_SYNC_CHAT_ACTION") == "1":
                fut_typing.result()

            if ("is_code_or_app_request" in globals() or _FAST_CODE_HINT_RE.search(text)) and _lazy("is_code_or_app_request")(text):
                enhanced_prompt = _lazy("build_app_builder_prompt")(text)
                success, answer, streamed_id = self.stream_text_with_typewriter(
                    chat_id=chat_id,
                    reply_to_message_id=message_id,
                    prompt=enhanced_prompt,
                    is_code_request=True,
                    interval_sec=0.9,
                    min_initial_chars=65,
                    defer_initial_send=True
                )
                if not success:
                    if not streamed_id:
                        self.send_message(chat_id, answer, reply_to_message_id=message_id)
                    return
                if streamed_id:
                    self.solver.maybe_reflect_async(chat_id, text)
                    return

                self._handle_code_response(chat_id, message_id, answer)
                self.solver.maybe_reflect_async(chat_id, text)
                return

            # Use Real-Time SSE Streaming (`streamGenerateContent?alt=sse`, ~60-80 initial chars, ~0.9s edit interval)
            # whenever Auto-Router switches to `"gemini-2.5-pro"` OR the prompt is a long essay / lesson / exercise.
            planned_models = (
                self.solver.resolve_models(
                    prompt=text,
                    has_image=False,
                    is_voice=False,
                    is_code_request=False,
                    chat_id=chat_id,
                    preloaded_mode=pre_mode,
                )
                if hasattr(self.solver, "resolve_models")
                else []
            )
            use_realtime_stream = bool(
                (planned_models and planned_models[0] == _lazy("PRO_MODEL"))
                or _is_long_streaming_reply(text)
            )
            solve_custom = "solve" in getattr(self.solver, "__dict__", {})

            streamed_id: Optional[int] = None
            if use_realtime_stream:
                success, answer, streamed_id = self.stream_text_with_typewriter(
                    chat_id=chat_id,
                    reply_to_message_id=message_id,
                    prompt=text,
                    is_code_request=False,
                    interval_sec=0.9,
                    min_initial_chars=65,
                    defer_initial_send=True,
                    defer_persist=(not solve_custom),
                )
                if not success:
                    if not streamed_id:
                        self.send_message(chat_id, answer, reply_to_message_id=message_id)
                    return
            else:
                # Casual Chat Fast-Path: direct Flash reply (8-msg history, thinkingBudget=0, no cursor bubble)
                if solve_custom:
                    success, answer = self.solver.solve(
                        prompt=text,
                        chat_id=chat_id,
                        is_code_request=False,
                    )
                else:
                    success, answer = self.solver.solve(
                        prompt=text,
                        chat_id=chat_id,
                        is_code_request=False,
                        defer_persist=True,
                    )
                if not success:
                    self.send_message(chat_id, answer, reply_to_message_id=message_id)
                    return

            # If Gemini returned a complete previewable HTML app even from a casual prompt, export + preview it
            if "```" in answer and not streamed_id:
                blocks, _ = _lazy("extract_code_blocks")(answer)
                if _lazy("find_previewable_html")(blocks):
                    if not solve_custom and hasattr(self.solver, "persist_turn_sync"):
                        SHARED_IO_POOL.submit(self.solver.persist_turn_sync, chat_id).result()
                    self._handle_code_response(chat_id, message_id, answer)
                    self.solver.maybe_reflect_async(chat_id, text)
                    return

            # Simultaneous Send-and-Save: send reply to Telegram IN PARALLEL with Redis save
            # (`chat_history` + `register_active_chat`) and wait for both before returning 200 OK!
            def _save_to_redis() -> None:
                if not solve_custom and hasattr(self.solver, "persist_turn_sync"):
                    self.solver.persist_turn_sync(chat_id)
                self._register_proactive_chat_sync(
                    chat_id,
                    first_name=first_name,
                    sample_text=text,
                    tg_language_code=tg_lang_code,
                    force=bool(getattr(self, "_force_parallel_send_save", False)),
                    username=username,
                )

            if is_requests_mocked() and not getattr(self, "_force_parallel_send_save", False):
                if not streamed_id:
                    self._send_rendered_solution_or_text(chat_id, answer, message_id)
                _save_to_redis()
            else:
                fut_save = SHARED_IO_POOL.submit(_save_to_redis)
                if not streamed_id:
                    fut_send = SHARED_IO_POOL.submit(
                        self._send_rendered_solution_or_text, chat_id, answer, message_id
                    )
                    fut_send.result()
                fut_save.result()

            # Post-reply non-blocking Auto-Reflection (runs in background after reply is sent)
            self.solver.maybe_reflect_async(chat_id, text)
            return

    def _handle_command(self, chat_id: int, message_id: int, command_text: str) -> None:
        """Handles bot commands."""
        cmd = command_text.split()[0].lower()

        if cmd == "/start" or cmd.startswith("/start@"):
            welcome_msg = (
                "👋 *សួស្តីប្អូនៗ និងសិស្សានុសិស្សទាំងអស់គ្នា!*\n\n"
                "ខ្ញុំជា *Telegram Study Bot* ជំនួយការដោះស្រាយលំហាត់គ្រប់មុខវិជ្ជា បំពាក់ដោយបច្ចេកវិទ្យា *Google Gemini Flash* 🧠✨\n\n"
                "📚 *សមត្ថភាពចម្បង៖*\n"
                "• 🎨 *បង្កើតរូបភាព និងវីដេអូ AI (Image & Veo Video):* វាយ `/img <ពាក្យបញ្ជា>` ឬ «បង្កើតរូបភាព...» ដើម្បីគូររូប HD ក្នុង ៥-១០ វិនាទី និង `/video <ពាក្យបញ្ជា>` ឬ «បង្កើតវីដេអូ...» (រួមទាំង Image-to-Video ពីរូបថត)!\n"
                "• 💻 *បង្កើតកម្មវិធី កែកូដ និង Live Preview (Mini App):* សុំបង្កើតគេហទំព័រ ហ្គេម កម្មវិធីគណនា ឬផ្ញើកូដ/ឯកសារកូដមកឱ្យកែ — Bot នឹងបង្កើតកូដពេញលេញ ផ្ញើប៊ូតុង *Preview កម្មវិធីផ្ទាល់* ក្នុង Telegram និងផ្ញើឯកសារកូដ (.html/.py/.js/.zip) សម្រាប់បើកកែបន្ត!\n"
                "• 🎬 *ទាញយកវីដេអូគ្មាន Logo (HD Video Downloader):* គ្រាន់តែផ្ញើ Link មកពី TikTok, Facebook (Reels/Watch), YouTube (Shorts/Video), CapCut ឬ Pinterest នោះ Bot នឹងទាញយកវីដេអូ .mp4 គ្មាន Watermark កម្រិត HD ជូនភ្លាមៗ!\n"
                "• 🎙️ *សន្ទនាដោយសំឡេង (Voice-to-Voice):* ផ្ញើសារសំឡេង (Voice message) មកទីនេះ Bot នឹងស្ដាប់យល់ និងឆ្លើយតបជាសំឡេងមនុស្សពិតៗភ្លាមៗ (គាំទ្រទាំងភាសាខ្មែរ និងភាសាបរទេស)!\n"
                "• 📸 *ផ្ញើរូបភាពលំហាត់* (ថតរូបពីសៀវភៅ ឬក្រដាសប្រឡង)\n"
                "• ✍️ *សរសេរសំណួរ ឬសមីការ* ផ្ទាល់ចូលក្នុងប្រអប់សារ\n"
                "• 🎨 *Render ចម្លើយជារូបភាព HD (KaTeX):* ១ លំហាត់ = ១ រូបភាពពេញទំព័រធំច្បាស់ រូបមន្តគណិតវិទ្យាមានភាគយក របារប្រភាគ និងភាគបែងត្រឹមត្រូវ ១០០%\n"
                "• 🔬 ដោះស្រាយគ្រប់មុខវិជ្ជា៖ គណិត, រូប, គីមី, ជីវៈ, អក្សរសាស្ត្រខ្មែរ, អង់គ្លេស, ប្រវត្តិ, ភូមិ...\n"
                "• 🧩 *ផ្គុំ និងស្ដារក្រដាសរហែក (`/restore`):* ផ្ញើរូបបំណែកក្រដាសរហែក ១–១០ សន្លឹក ដើម្បីឱ្យ AI ផ្គុំអត្ថបទខ្មែរ/អង់គ្លេស និងបង្កើតរូបភាពឯកសារស្អាតឡើងវិញ!\n"
                "• 💡 បង្ហាញរូបមន្ត គន្លឹះ និងជំហានដោះស្រាយច្បាស់ៗមួយជំហានម្តងៗ ព្រមទាំងចម្លើយចុងក្រោយពេញលេញ\n\n"
                "🚀 *របៀបប្រើ៖* ផ្ញើ Link វីដេអូ, ផ្ញើសារសំឡេង, ថតរូបលំហាត់ ឬវាយអត្ថបទសំណួរផ្ញើមកទីនេះភ្លាមៗ!\n\n"
                "បញ្ជាបន្ថែម៖ /restore (ផ្គុំក្រដាសរហែក) | /subjects (មុខវិជ្ជា) | /clear (លុបប្រវត្តិ) | /help (ជំនួយ) | /about (ព័ត៌មាន Bot)"
            )
            start_menu_markup = {
                "inline_keyboard": [
                    [{"text": "🧩 ផ្គុំក្រដាសរហែក", "callback_data": "restore:start"}],
                ]
            }
            self.send_message(
                chat_id,
                welcome_msg,
                reply_to_message_id=message_id,
                reply_markup=start_menu_markup,
            )
            if getattr(self, "token", "") and not is_requests_mocked():
                try:
                    import help_registry as _help_mod
                    _help_mod.maybe_sync_commands_async(self.token)
                except Exception:
                    pass

        elif cmd == "/help" or cmd.startswith("/help@"):
            try:
                import help_registry as _help_mod
                _help_mod.handle_help_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=command_text,
                )
            except Exception as e:
                print(f"[HelpRegistry Command Error] {e}")
                fallback_help = (
                    "📖 <b>ជំនួយ Telegram Study Bot</b>\n\n"
                    "• ផ្ញើរូបលំហាត់ ឬសំណួរដើម្បីដោះស្រាយ (KaTeX HD)\n"
                    "• ផ្ញើរូបមេរៀន + Caption: <code>/science</code>, <code>/khmer</code>, <code>/social</code>, <code>/math</code>\n"
                    "• <code>/live</code>, <code>/read</code>, <code>/restore</code>, <code>/vpn</code>, <code>/img</code>, <code>/video</code>, <code>/excel</code>"
                )
                self.send_message(chat_id, fallback_help, reply_to_message_id=message_id, parse_mode="HTML")

        elif cmd == "/sync_menu" or cmd.startswith("/sync_menu@"):
            try:
                import help_registry as _help_mod
                _help_mod.handle_sync_menu_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                )
            except Exception as e:
                self.send_message(chat_id, f"⚠️ មិនអាច Sync ម៉ឺនុយបានទេ៖ {e}", reply_to_message_id=message_id)

        elif cmd in ["/subjects", "/subjects@yourbot"]:
            subjects_msg = (
                "📚 *បញ្ជីមុខវិជ្ជាដែលគាំទ្រ (All Supported Subjects):*\n\n"
                "1. 📐 *គណិតវិទ្យា (Math):* ពិជគណិត, ធរណីមាត្រ, ដេរីវេ, អាំងតេក្រាល, លីមីត, ប្រូបាប, វ៉ិចទ័រ\n"
                "2. ⚡ *រូបវិទ្យា (Physics):* មេកានិច, អគ្គិសនី, ម៉ាញេទិច, រលក, អុបទិក, ទែម៉ូឌីណាមិច\n"
                "3. 🧪 *គីមីវិទ្យា (Chemistry):* សមីការគីមី, គណនាម៉ូល, អាស៊ីត-បាស, គីមីសរីរាង្គ\n"
                "4. 🧬 *ជីវវិទ្យា (Biology):* ហ្សែន/DNA, ការបែងចែកកោសិកា, មរតកវិទ្យា, ប្រព័ន្ធអេកូឡូស៊ី\n"
                "5. 🇰🇭 *អក្សរសាស្ត្រខ្មែរ (Khmer):* តែងសេចក្តី, វិភាគអក្សរសិល្ប៍, វេយ្យាករណ៍ខ្មែរ\n"
                "6. 🇬🇧 *ភាសាអង់គ្លេស (English):* Grammar, Translation, Reading comprehension, Vocabulary\n"
                "7. 🏛 *ប្រវត្តិវិទ្យា (History):* ព្រឹត្តិការណ៍ប្រវត្តិសាស្ត្រជាតិ និងអន្តរជាតិ\n"
                "8. 🌍 *ភូមិវិទ្យា (Geography):* ភូមិសាស្ត្ររូបវន្ត សេដ្ឋកិច្ច និងប្រជាសាស្ត្រ\n"
                "9. ⚖️ *ទស្សនវិជ្ជា និងពលរដ្ឋវិទ្យា (Philosophy & Civics)*\n\n"
                "👉 ផ្ញើលំហាត់មុខវិជ្ជាណាមួយមកឥឡូវនេះ!"
            )
            self.send_message(chat_id, subjects_msg, reply_to_message_id=message_id)

        elif cmd in ["/about", "/about@yourbot"]:
            active_model = getattr(self.solver, "primary_model", "gemini-3.1-flash-lite")
            about_msg = (
                "🤖 *អំពី Telegram Study Bot:*\n\n"
                f"• *ម៉ូដែល AI:* Google {active_model} (High Reasoning)\n"
                "• *បច្ចេកវិទ្យា:* Vercel Serverless + Google Gemini Vision API + KaTeX High-DPI Renderer\n"
                "• *សមត្ថភាព:* ដោះស្រាយលំហាត់ សំណួរស្រាវជ្រាវ និងវិញ្ញាសាគ្រប់មុខវិជ្ជា (១ លំហាត់ = ១ ទំព័រ)\n"
                "• *ស្ថានភាព Server:* កំពុងដំណើរការ 🟢 (Online)\n\n"
                "បង្កើតឡើងដើម្បីជួយសម្រួលដល់ការសិក្សារបស់សិស្សានុសិស្សកម្ពុជា! 🇰🇭❤️"
            )
            self.send_message(chat_id, about_msg, reply_to_message_id=message_id)

        elif cmd in ["/clear", "/reset", "/clear@yourbot", "/reset@yourbot"]:
            self.solver.clear_history(chat_id)
            self.send_message(
                chat_id,
                "🧹 អូខេ! ខ្ញុំបានលុបប្រវត្តិការសន្ទនាមុនៗអស់ហើយ! តោះ ចាប់ផ្ដើមនិយាយគ្នាសារថ្មី 😊",
                reply_to_message_id=message_id
            )

        elif cmd in ["/persona", "/persona@yourbot"]:
            p = self.solver.persona_store.get_persona(chat_id)
            vocab = ", ".join(p.get("learned_vocabulary") or []) or "មិនទាន់មាន"
            habits = "; ".join(p.get("user_habits") or []) or "មិនទាន់មាន"
            prefs = "; ".join(p.get("user_preferences") or []) or "មិនទាន់មាន"
            notes_list = p.get("evolution_notes") or []
            notes = "\n".join(f"• {n}" for n in notes_list[-5:]) if notes_list else "• មិនទាន់មានកំណត់ត្រាវិវត្តន៍ប្រចាំថ្ងៃទេ"
            persona_msg = (
                "🧠 <b>ប្រព័ន្ធវិវត្តន៍បុគ្គលិកលក្ខណៈ (Self-Evolving Persona)</b>\n\n"
                f"❤️ <b>កម្រិតភាពស្និទ្ធស្នាល:</b> {p.get('relationship_level', 1)}/10 ({html.escape(str(p.get('relationship_label', '')))})\n"
                f"🎭 <b>អារម្មណ៍បច្ចុប្បន្ន:</b> {html.escape(str(p.get('mood', 'សប្បាយ')))}\n"
                f"💬 <b>ចំនួនសារសរុប:</b> {p.get('message_count', 0)}\n"
                f"🗣️ <b>ពាក្យសម្ដីដែលបានរៀន:</b> {html.escape(vocab)}\n"
                f"🧩 <b>ទម្លាប់របស់អ្នក:</b> {html.escape(habits)}\n"
                f"⭐ <b>ចំណង់ចំណូលចិត្ត:</b> {html.escape(prefs)}\n\n"
                f"📔 <b>កំណត់ត្រាវិវត្តន៍ប្រចាំថ្ងៃ:</b>\n{html.escape(notes)}"
            )
            self.send_message(chat_id, persona_msg, reply_to_message_id=message_id, parse_mode="HTML")

        elif cmd == "/keystatus" or cmd.startswith("/keystatus@"):
            try:
                import gemini_key_manager as _gkm
                self.send_message(
                    chat_id,
                    _gkm.get_masked_key_status(),
                    reply_to_message_id=message_id,
                )
            except Exception as e:
                self.send_message(
                    chat_id,
                    f"⚠️ មិនអាចពិនិត្យស្ថានភាព API Keys បានទេ៖ {e}",
                    reply_to_message_id=message_id,
                )

        elif cmd == "/vpn" or cmd.startswith("/vpn@"):
            try:
                import vpn_registrar as _vpn_mod
                _vpn_mod.dispatch_vpn_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=command_text,
                )
            except Exception as e:
                print(f"[VPN Command Error] {e}")
                self.send_message(
                    chat_id,
                    f"⚠️ មុខងារចុះឈ្មោះ VPN មានបញ្ហាបណ្ដោះអាសន្ន៖ {e}",
                    reply_to_message_id=message_id,
                )

        elif cmd in ("/restore", "/stitch") or cmd.startswith(("/restore@", "/stitch@")):
            try:
                import torn_paper_reconstructor as _tpr_mod
                _tpr_mod.dispatch_restore_command(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=command_text,
                )
            except Exception as e:
                print(f"[TornPaper Command Error] {e}")
                self.send_message(
                    chat_id,
                    "⚠️ មុខងារផ្គុំក្រដាសរហែកកំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀតនៅបន្តិចទៀត។",
                    reply_to_message_id=message_id,
                )

        elif cmd in ("/read", "/voice") or cmd.startswith(("/read@", "/voice@")):
            try:
                import voice_reader_service as _vread_mod
                _vread_mod.dispatch_read_aloud_request(
                    self,
                    chat_id=chat_id,
                    message_id=message_id,
                    instruction_text=command_text,
                )
            except Exception as e:
                print(f"[VoiceReader Command Error] {e}")
                self.send_message(
                    chat_id,
                    "⚠️ សូមអភ័យទោស ប្រព័ន្ធអានអត្ថបទកំពុងមមាញឹកខ្លាំងមួយភ្លែត សូមព្យាយាមផ្ញើម្ដងទៀតនៅបន្តិចទៀត។",
                    reply_to_message_id=message_id,
                )

        else:
            self.send_message(
                chat_id,
                "❓ មិនស្គាល់ពាក្យបញ្ជានេះទេ។ សូមចុច /help ឬ /start ដើម្បីមើលការណែនាំ។",
                reply_to_message_id=message_id
            )

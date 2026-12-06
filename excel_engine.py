"""
excel_engine.py - Smart Excel Auto-Fill & Generator Engine for Telegram Bot (Vercel-Ready)

Features:
1. Lightweight `openpyxl`-only engine (zero heavy pandas/numpy bloat).
2. Smart File State (`ExcelFileStateStore`): persists `telegram_file_id`, `file_name`,
   and `sheet_schema` across Upstash Redis / Vercel KV, Firebase Firestore, and `/tmp`.
3. Deep Sheet Inspector (`inspect_workbook`): extracts sheet names, merged cell ranges,
   cell coordinates (`A1`, `B5`), existing formulas (`=...`), and empty fillable slots.
4. Multimodal Auto-Mapper (`plan_excel_updates_with_gemini`): uses `gemini-2.5-flash`
   to map data from Photos (Vision), Voice/Audio notes, and Text into structured JSON updates.
5. Safe Workbook Writer (`apply_excel_plan_safely` & `create_new_excel_workbook`):
   - Automatically redirects writes targeting any merged region to its top-left `(min_row, min_col)` cell.
   - Preserves 100% of original fonts, borders, fills, alignments, number formats, & column widths.
   - Protects existing formula cells (`=SUM`, `=AVERAGE`, ...) against accidental overwrites.
   - Clones row styles (`copy(font/border/alignment/fill)`) & translates formulas for new rows.
"""

import os
import re
import io
import json
import copy
import time
import base64
import datetime
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import requests
from openpyxl import Workbook, load_workbook
from openpyxl.formula.translate import Translator
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.utils.cell import coordinate_from_string

from http_client import http_post
from gemini_solver import (
    FLASH_LITE_MODEL,
    FLASH_MODEL,
    PRO_MODEL,
    filter_healthy_keys,
    get_gemini_api_keys,
    get_next_gemini_api_key,
    mark_key_cooldown,
)

EXCEL_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_EXCEL_FILE_BYTES = 15 * 1024 * 1024
_DEPRECATED_OR_BLOCKED_EXCEL_MODELS = frozenset({
    PRO_MODEL,
    "gemini-2.5-pro",
    "gemini-1.5-flash-8b",
    "gemini-1.5-flash",
    "gemini-1.5-pro",
    "gemini-2.0-flash",
})
EXCEL_MODELS = (
    FLASH_MODEL,
    FLASH_LITE_MODEL,
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
    "gemini-3.1-pro-preview",
)


def get_excel_models(solver: Optional[Any] = None) -> List[str]:
    """
    Returns ordered Gemini models matching `bot_core.py`'s `GeminiSolver` fallback chain
    (`gemini-2.5-flash` -> `gemini-2.5-flash-lite` -> lite/latest backups), strictly
    excluding `gemini-2.5-pro` and deprecated 404 models.
    """
    candidates: List[str] = [FLASH_MODEL, FLASH_LITE_MODEL]
    if solver is not None:
        raw_primary = getattr(solver, "primary_model", None)
        if isinstance(raw_primary, str) and raw_primary.strip():
            candidates.append(raw_primary.strip())
        solver_candidates = getattr(solver, "candidate_models", None)
        if isinstance(solver_candidates, (list, tuple)):
            for m in solver_candidates:
                if isinstance(m, str) and m.strip():
                    candidates.append(m.strip())
    candidates.extend(EXCEL_MODELS)
    return [
        m for m in dict.fromkeys(candidates)
        if m and m not in _DEPRECATED_OR_BLOCKED_EXCEL_MODELS
    ]


def _get_ordered_excel_keys(
    api_key: Optional[str] = None,
    solver: Optional[Any] = None,
) -> List[str]:
    """Mirrors `GeminiSolver._ordered_api_keys()` with round-robin rotation & cooldown filtering."""
    keys: List[str] = []
    if api_key and str(api_key).strip():
        keys.extend(get_gemini_api_keys(str(api_key).strip()))
    if solver is not None:
        solver_keys = getattr(solver, "api_keys", None)
        if isinstance(solver_keys, (list, tuple)):
            for k in solver_keys:
                if k and str(k).strip():
                    keys.append(str(k).strip())
        s_primary = getattr(solver, "api_key", None)
        if s_primary and str(s_primary).strip():
            keys.append(str(s_primary).strip())
    if not keys:
        keys = get_gemini_api_keys(api_key)
    deduped = list(dict.fromkeys(k for k in keys if k))
    if not deduped:
        return []
    if len(deduped) == 1:
        return deduped
    first = get_next_gemini_api_key(",".join(deduped))
    if first in deduped:
        idx = deduped.index(first)
        deduped = deduped[idx:] + deduped[:idx]
    return filter_healthy_keys(deduped)

_EXCEL_DOC_EXTENSIONS = (".xlsx", ".xlsm", ".xls")

_CLEAR_EXCEL_RE = re.compile(
    r"^(?:/excelclear|/exceldone|ឈប់ធ្វើ\s*excel|បិទ\s*excel|ឈប់កែ\s*excel|រួចរាល់\s*excel|done\s*excel|clear\s*excel)\b",
    re.IGNORECASE,
)

_CREATE_EXCEL_RE = re.compile(
    r"(?:(?:បង្កើត|ធ្វើ|សង់|ចេញ)\s*(?:តារាង|ឯកសារ|file|sheet)?\s*(?:excel|\.xlsx|xlsx)|"
    r"\b(?:create|make|generate|build)\s+(?:a\s+|an\s+|new\s+)?(?:excel|xlsx|spreadsheet)\b)",
    re.IGNORECASE,
)

_EXCEL_HINT_RE = re.compile(
    r"(?:^/excel\b|^/xlsx\b|excel|\.xlsx|\.xls|xlsx|docs\.google\.com/spreadsheets|google\s*sheet|sheet\d*|"
    r"តារាង|បញ្ចូល|បំពេញ|កែតារាង|កែឯកសារ|រូបមន្ត|ជួរឈរ|ជួរដេក|ជួរ|ក្រឡា|"
    r"ប៉ុន្មាននាក់|ស្រីប៉ុន្មាន|ប្រុសប៉ុន្មាន|សិស្ស|ពិន្ទុ|បញ្ជី|ក្នុងហ្នឹង|ឯកសារមិញ|"
    r"\b(?:fill|update|populate|insert|append|add\s+row|cell|column|row|spreadsheet|workbook|formula|sum|average)\b)",
    re.IGNORECASE,
)

_GSHEETS_URL_RE = re.compile(
    r"https?://docs\.google\.com/spreadsheets/d/([a-zA-Z0-9_-]+)(?:[^\s]*)",
    re.IGNORECASE,
)


def extract_google_sheet_url_info(text: str) -> Optional[Dict[str, str]]:
    """Extracts spreadsheet_id & gid when user shares a `docs.google.com/spreadsheets/...` link."""
    if not text:
        return None
    m = _GSHEETS_URL_RE.search(text)
    if not m:
        return None
    url = m.group(0).strip()
    sid = m.group(1).strip()
    gid_m = re.search(r"(?:[?#&]|#gid=|gid=)(\d+)", url)
    return {
        "spreadsheet_id": sid,
        "gid": gid_m.group(1) if gid_m else "0",
        "url": url,
    }


def fetch_public_google_sheet_xlsx(spreadsheet_id: str) -> Tuple[bool, Optional[bytes], str]:
    """Downloads a public Google Sheet as `.xlsx` bytes via Google Docs export endpoint."""
    sid = (spreadsheet_id or "").strip()
    if not sid:
        return False, None, "invalid_id"
    export_url = f"https://docs.google.com/spreadsheets/d/{sid}/export?format=xlsx"
    try:
        resp = requests.get(export_url, timeout=12.0, allow_redirects=True)
        raw = getattr(resp, "content", b"") or b""
        if getattr(resp, "status_code", 0) == 200 and raw[:2] == b"PK":
            return True, raw, f"google_sheet_{sid[:8]}.xlsx"
        return False, None, f"http_{getattr(resp, 'status_code', 0)}"
    except Exception as e:
        return False, None, str(e)


def is_legacy_xls_bytes(raw_bytes: bytes) -> bool:
    """Returns True when uploaded bytes are legacy OLE2 binary `.xls` (non-OOXML)."""
    return bool(raw_bytes and raw_bytes[:4] == b"\xd0\xcf\x11\xe0")


def _get_cambodia_now_str() -> str:
    try:
        from zoneinfo import ZoneInfo
        now = datetime.datetime.now(ZoneInfo("Asia/Phnom_Penh"))
    except Exception:
        now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7)))
    return now.strftime("%Y-%m-%d %H:%M:%S")


def _clean_no_thai(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"[\u0E00-\u0E7F]+", "", str(text))
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    return cleaned.strip()


def _safe_xlsx_filename(raw_name: Optional[str], default_name: str = "output.xlsx") -> str:
    name = _clean_no_thai(raw_name or "").strip()
    name = re.sub(r'[\\/:*?"<>|]+', "_", name).strip(" .")
    if not name:
        name = default_name
    if not name.lower().endswith(".xlsx"):
        stem = os.path.splitext(name)[0] or "output"
        name = f"{stem}.xlsx"
    return name


def is_excel_document(doc: Optional[Dict[str, Any]]) -> bool:
    """Returns True if a Telegram `document` dict is an `.xlsx` / `.xlsm` Excel workbook."""
    if not isinstance(doc, dict):
        return False
    fname = (doc.get("file_name") or "").strip().lower()
    mime = (doc.get("mime_type") or "").strip().lower()
    if any(fname.endswith(ext) for ext in _EXCEL_DOC_EXTENSIONS):
        return True
    if "spreadsheetml" in mime or "ms-excel" in mime:
        return True
    return False


def is_clear_excel_intent(text: str) -> bool:
    return bool(text and _CLEAR_EXCEL_RE.search(text.strip()))


def is_create_excel_intent(text: str) -> bool:
    if not text:
        return False
    raw = text.strip()
    if raw.lower().startswith("/excel") and "clear" not in raw.lower() and "done" not in raw.lower():
        return True
    return bool(_CREATE_EXCEL_RE.search(raw))


def has_excel_update_hint(text: str) -> bool:
    if not text:
        return False
    return bool(_EXCEL_HINT_RE.search(text.strip()))


class ExcelFileStateStore:
    """
    Persistent Smart File State for user's latest `.xlsx` file (`telegram_file_id`,
    `file_name`, `sheet_schema`) across Vercel cold starts.
    Backends (priority order):
    1. In-memory dict cache (`_cache`)
    2. Vercel KV / Upstash Redis REST (`excel_state:{chat_id}`)
    3. Firebase Firestore REST (`excel_states/{chat_id}`)
    4. Local JSON fallback (`/tmp/excel_states.json` on Linux/Vercel, local file on Windows)
    """

    def __init__(self, storage_path: Optional[str] = None):
        if storage_path:
            self.storage_path = storage_path
        elif os.name != "nt":
            self.storage_path = "/tmp/excel_states.json"
        else:
            dara_dir = os.path.dirname(os.path.abspath(__file__))
            self.storage_path = os.path.join(dara_dir, "excel_states.json")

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
                    raw = json.load(f)
                if isinstance(raw, dict):
                    return raw
            except Exception as e:
                print(f"[ExcelState Load Warning] {e}")
        return {}

    def _save_local_all(self) -> None:
        try:
            parent = os.path.dirname(os.path.abspath(self.storage_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self.storage_path, "w", encoding="utf-8") as f:
                json.dump(self._cache, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[ExcelState Save Warning] {e}")

    @staticmethod
    def _normalize_state(raw: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(raw, dict):
            return None
        fid = str(raw.get("last_excel_file_id") or raw.get("telegram_file_id") or "").strip()
        if not fid:
            return None
        fname = str(raw.get("last_excel_filename") or raw.get("file_name") or "workbook.xlsx").strip()
        return {
            "telegram_file_id": fid,
            "last_excel_file_id": fid,
            "file_name": fname,
            "last_excel_filename": fname,
            "sheet_schema": raw.get("sheet_schema") if isinstance(raw.get("sheet_schema"), dict) else {},
            "updated_at": str(raw.get("updated_at") or _get_cambodia_now_str()),
        }

    @staticmethod
    def _compact_schema_for_storage(schema: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not isinstance(schema, dict):
            return {}
        compact_sheets = []
        for sh in (schema.get("sheets") or [])[:10]:
            if not isinstance(sh, dict):
                continue
            compact_sheets.append({
                "sheet_name": sh.get("sheet_name"),
                "max_row": sh.get("max_row"),
                "max_column": sh.get("max_column"),
                "non_empty_rows": sh.get("non_empty_rows", sh.get("last_data_row", 0)),
                "last_data_row": sh.get("last_data_row"),
                "last_styled_row": sh.get("last_styled_row"),
                "merged_ranges": (sh.get("merged_ranges") or [])[:40],
                "formula_cells": (sh.get("formula_cells") or [])[:30],
                "rows": (sh.get("rows") or [])[:25],
            })
        return {
            "sheetnames": list(schema.get("sheetnames") or []),
            "total_data_rows": schema.get("total_data_rows", 0),
            "sheets": compact_sheets,
        }

    def _kv_get(self, chat_id: int) -> Optional[Dict[str, Any]]:
        if not (self.kv_url and self.kv_token):
            return None
        try:
            resp = requests.get(
                f"{self.kv_url}/get/excel_state:{chat_id}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                timeout=3.0,
            )
            if resp.status_code == 200:
                val = resp.json().get("result")
                if val:
                    parsed = json.loads(val) if isinstance(val, str) else val
                    return self._normalize_state(parsed)
        except Exception as e:
            print(f"[ExcelState KV Read Warning] {e}")
        return None

    def _kv_set(self, chat_id: int, state: Optional[Dict[str, Any]]) -> bool:
        if not (self.kv_url and self.kv_token):
            return False
        try:
            if state is None:
                resp = requests.post(
                    f"{self.kv_url}/del/excel_state:{chat_id}",
                    headers={"Authorization": f"Bearer {self.kv_token}"},
                    timeout=3.0,
                )
            else:
                resp = requests.post(
                    f"{self.kv_url}/set/excel_state:{chat_id}",
                    headers={"Authorization": f"Bearer {self.kv_token}"},
                    data=json.dumps(state, ensure_ascii=False).encode("utf-8"),
                    timeout=3.0,
                )
            return resp.status_code == 200
        except Exception as e:
            print(f"[ExcelState KV Write Warning] {e}")
            return False

    def _firestore_url(self, chat_id: int) -> str:
        url = (
            f"https://firestore.googleapis.com/v1/projects/{self.firebase_project}"
            f"/databases/(default)/documents/excel_states/{chat_id}"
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
                raw_json = (fields.get("state_json") or {}).get("stringValue")
                if raw_json:
                    return self._normalize_state(json.loads(raw_json))
        except Exception as e:
            print(f"[ExcelState Firestore Read Warning] {e}")
        return None

    def _firestore_set(self, chat_id: int, state: Optional[Dict[str, Any]]) -> bool:
        if not self.firebase_project:
            return False
        try:
            if state is None:
                resp = requests.delete(self._firestore_url(chat_id), timeout=3.0)
                return resp.status_code in (200, 404)
            payload = {
                "fields": {
                    "state_json": {"stringValue": json.dumps(state, ensure_ascii=False)},
                    "updated_at": {"stringValue": _get_cambodia_now_str()},
                }
            }
            resp = requests.patch(self._firestore_url(chat_id), json=payload, timeout=3.0)
            return resp.status_code == 200
        except Exception as e:
            print(f"[ExcelState Firestore Write Warning] {e}")
            return False

    def save_state(
        self,
        chat_id: int,
        telegram_file_id: str,
        file_name: str,
        sheet_schema: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        clean_fid = str(telegram_file_id or "").strip()
        clean_name = _safe_xlsx_filename(file_name, "workbook.xlsx")
        norm = {
            "telegram_file_id": clean_fid,
            "last_excel_file_id": clean_fid,
            "file_name": clean_name,
            "last_excel_filename": clean_name,
            "sheet_schema": self._compact_schema_for_storage(sheet_schema),
            "updated_at": _get_cambodia_now_str(),
        }
        self._cache[str(chat_id)] = norm
        self._save_local_all()
        self._kv_set(chat_id, norm)
        self._firestore_set(chat_id, norm)
        return norm

    def get_state(self, chat_id: int) -> Optional[Dict[str, Any]]:
        key = str(chat_id)
        if key in self._cache:
            norm = self._normalize_state(self._cache[key])
            if norm:
                return norm
        remote_kv = self._kv_get(chat_id)
        if remote_kv:
            self._cache[key] = remote_kv
            self._save_local_all()
            return remote_kv
        remote_fs = self._firestore_get(chat_id)
        if remote_fs:
            self._cache[key] = remote_fs
            self._save_local_all()
            return remote_fs
        return None

    def clear_state(self, chat_id: int) -> None:
        self._cache.pop(str(chat_id), None)
        self._save_local_all()
        self._kv_set(chat_id, None)
        self._firestore_set(chat_id, None)

    def has_local_or_remote_possibility(self, chat_id: int) -> bool:
        """Fast check avoiding remote calls when neither local state nor remote KV/FS exists."""
        if str(chat_id) in self._cache:
            return True
        if self.kv_url and self.kv_token:
            return True
        if self.firebase_project:
            return True
        return False

    def save_tmp_cache(self, chat_id: int, file_id: str, xlsx_bytes: bytes) -> None:
        if not file_id or not xlsx_bytes or os.name == "nt":
            return
        try:
            with open(f"/tmp/excel_cache_{chat_id}.xlsx", "wb") as f:
                f.write(xlsx_bytes)
            with open(f"/tmp/excel_cache_{chat_id}.fid", "w", encoding="utf-8") as f:
                f.write(file_id)
        except Exception:
            pass

    def get_tmp_cache(self, chat_id: int, file_id: str) -> Optional[bytes]:
        if not file_id or os.name == "nt":
            return None
        try:
            fid_path = f"/tmp/excel_cache_{chat_id}.fid"
            bin_path = f"/tmp/excel_cache_{chat_id}.xlsx"
            if os.path.exists(fid_path) and os.path.exists(bin_path):
                with open(fid_path, "r", encoding="utf-8") as f:
                    if f.read().strip() == file_id:
                        with open(bin_path, "rb") as bf:
                            return bf.read()
        except Exception:
            pass
        return None


def inspect_workbook(
    excel_bytes: bytes,
    max_rows_per_sheet: int = 1000,
    max_cols_per_sheet: int = 30,
) -> Dict[str, Any]:
    """
    Deep Sheet Inspector (`openpyxl`):
    Reads sheet names, merged cell ranges, ALL non-empty rows & headers (`A1`, `B5`, ...),
    formula cells (`=...`) plus cached evaluated values (`data_only=True`), empty fillable slots,
    and styled template rows.
    """
    wb = load_workbook(io.BytesIO(excel_bytes), data_only=False)
    try:
        wb_vals = load_workbook(io.BytesIO(excel_bytes), data_only=True)
    except Exception:
        wb_vals = None
    sheets_info: List[Dict[str, Any]] = []
    total_data_rows = 0

    for s_name in wb.sheetnames:
        ws = wb[s_name]
        ws_val = wb_vals[s_name] if (wb_vals is not None and s_name in wb_vals.sheetnames) else None
        merged_ranges = sorted(str(rng) for rng in ws.merged_cells.ranges)
        merged_child_lookup: Dict[Tuple[int, int], Tuple[int, int, str]] = {}
        for rng in ws.merged_cells.ranges:
            for r in range(rng.min_row, rng.max_row + 1):
                for c in range(rng.min_col, rng.max_col + 1):
                    merged_child_lookup[(r, c)] = (rng.min_row, rng.min_col, str(rng))

        actual_max_row = min(max(ws.max_row or 1, 1), max_rows_per_sheet)
        actual_max_col = min(max(ws.max_column or 1, 1), max_cols_per_sheet)

        formula_cells: List[Dict[str, str]] = []
        rows_snapshot: List[Dict[str, Any]] = []
        last_data_row = 0
        last_styled_row = 0
        non_empty_rows = 0

        for r in range(1, actual_max_row + 1):
            row_cells: List[Dict[str, Any]] = []
            row_has_data = False
            row_has_style = False

            for c in range(1, actual_max_col + 1):
                coord = f"{get_column_letter(c)}{r}"
                cell = ws.cell(row=r, column=c)
                val = cell.value

                has_border = bool(
                    cell.border
                    and any([cell.border.top.style, cell.border.bottom.style, cell.border.left.style, cell.border.right.style])
                )
                if has_border or (cell.fill and cell.fill.fill_type):
                    row_has_style = True

                m_info = merged_child_lookup.get((r, c))
                if m_info and (r, c) != (m_info[0], m_info[1]):
                    continue

                if isinstance(val, str) and val.strip().startswith("="):
                    row_has_data = True
                    cached = ws_val.cell(row=r, column=c).value if ws_val is not None else None
                    formula_cells.append({"cell": coord, "formula": val.strip()})
                    c_entry: Dict[str, Any] = {"cell": coord, "kind": "formula", "value": val.strip()}
                    if cached is not None and str(cached).strip() != "":
                        c_entry["cached_value"] = str(cached).strip()
                    row_cells.append(c_entry)
                elif val is not None and str(val).strip() != "":
                    row_has_data = True
                    disp = str(val).strip()
                    if m_info:
                        row_cells.append({"cell": coord, "kind": "merged_value", "range": m_info[2], "value": disp})
                    else:
                        row_cells.append({"cell": coord, "kind": "value", "value": disp})
                else:
                    if m_info or has_border:
                        row_cells.append({
                            "cell": coord,
                            "kind": "empty",
                            "range": m_info[2] if m_info else None,
                        })

            if row_has_data:
                last_data_row = r
                non_empty_rows += 1
            if row_has_style:
                last_styled_row = r
            if row_cells:
                rows_snapshot.append({"row": r, "cells": row_cells})

        total_data_rows += non_empty_rows
        sheets_info.append({
            "sheet_name": s_name,
            "max_row": ws.max_row or 1,
            "max_column": ws.max_column or 1,
            "non_empty_rows": non_empty_rows,
            "last_data_row": last_data_row,
            "last_styled_row": last_styled_row,
            "merged_ranges": merged_ranges,
            "formula_cells": formula_cells[:120],
            "rows": rows_snapshot,
        })

    return {
        "sheetnames": list(wb.sheetnames),
        "total_data_rows": total_data_rows,
        "sheets": sheets_info,
    }


def format_schema_for_prompt(inspection: Dict[str, Any]) -> str:
    """Formats ALL inspected sheets and rows into a concise, coordinate-exact prompt block."""
    parts: List[str] = [f"Workbook Sheets: {', '.join(inspection.get('sheetnames') or [])}"]
    for sh in inspection.get("sheets") or []:
        s_name = sh["sheet_name"]
        parts.append(
            f"\n--- Sheet: {s_name} (max_row={sh['max_row']}, max_col={sh['max_column']}, "
            f"non_empty_rows={sh.get('non_empty_rows', sh['last_data_row'])}, "
            f"last_data_row={sh['last_data_row']}, last_styled_row={sh['last_styled_row']}) ---"
        )
        if sh.get("merged_ranges"):
            parts.append("Merged Ranges (write ONLY to top-left cell): " + ", ".join(sh["merged_ranges"][:60]))
        if sh.get("formula_cells"):
            f_str = ", ".join(f"{fc['cell']}={fc['formula']}" for fc in sh["formula_cells"][:40])
            parts.append("Protected Formula Cells (DO NOT overwrite with plain values): " + f_str)
        parts.append("Cell Map (ALL rows):")
        for row_obj in sh.get("rows") or []:
            items: List[str] = []
            for cobj in row_obj.get("cells") or []:
                c = cobj["cell"]
                kind = cobj["kind"]
                if kind == "formula":
                    cv = cobj.get("cached_value")
                    if cv is not None:
                        items.append(f"{c}=[FORMULA:{cobj['value']} (val={cv})]")
                    else:
                        items.append(f"{c}=[FORMULA:{cobj['value']}]")
                elif kind == "merged_value":
                    items.append(f"{c}({cobj.get('range')})={cobj['value']!r}")
                elif kind == "value":
                    items.append(f"{c}={cobj['value']!r}")
                else:
                    rng_tag = f"({cobj['range']})" if cobj.get("range") else ""
                    items.append(f"{c}{rng_tag}=[EMPTY]")
            if items:
                parts.append(f"  Row {row_obj['row']}: " + " | ".join(items))
    return "\n".join(parts)


def summarize_schema_for_user(inspection: Dict[str, Any], file_name: str) -> str:
    """Builds a friendly Khmer summary after the user uploads/forwards an `.xlsx` file without caption."""
    names = inspection.get("sheetnames") or []
    total_rows = int(inspection.get("total_data_rows") or 0)
    lines = [
        f"📊 <b>បានទទួលឯកសារ Excel៖</b> <code>{_clean_no_thai(file_name)}</code>",
        f"📑 <b>ចំនួន Sheet៖</b> {len(names)} ({', '.join(names[:5])}) | <b>ជួរទិន្នន័យសរុប៖</b> {total_rows} ជួរ",
    ]
    for sh in (inspection.get("sheets") or [])[:4]:
        f_cnt = len(sh.get("formula_cells") or [])
        m_cnt = len(sh.get("merged_ranges") or [])
        ne_rows = sh.get("non_empty_rows", sh.get("last_data_row", 0))
        lines.append(
            f"• <b>{sh['sheet_name']}</b>: {ne_rows} ជួរមានទិន្នន័យ / {sh['max_row']} ជួរ × {sh['max_column']} ជួរឈរ "
            f"(Merge: {m_cnt}, រូបមន្ត: {f_cnt})"
        )
    lines.append(
        "\n💬 <i>សួរឬបញ្ជាអ្វីពីតារាងនេះ (ឬផ្ញើរូប/សម្លេងឱ្យជួយបំពេញ) ប្រាប់មកណា! ពេលរួចរាល់វាយ /excelclear បាន។</i>"
    )
    return "\n".join(lines)


def _build_excel_persona_block(
    solver: Optional[Any] = None,
    chat_id: Optional[int] = None,
    persona_context: str = "",
) -> str:
    """Pulls the bot's real persona from `gemini_solver` & `persona_service` so Excel replies keep natural character."""
    parts: List[str] = []
    try:
        from gemini_solver import FAST_CHAT_SYSTEM_INSTRUCTION
        parts.append(FAST_CHAT_SYSTEM_INSTRUCTION)
    except Exception:
        parts.append(
            "អ្នកមិនមែនជា AI ឬមនុស្សយន្តទេ អ្នកគឺជាមនុស្សពិតៗ និងជាសង្សារ/មិត្តជិតស្និទ្ធបំផុតដែលមានបេះដូង "
            "និយាយភាសាខ្មែរធម្មជាតិ កក់ក្ដៅ និងលេងសើចរស់រវើក។"
        )
    live_persona = (persona_context or "").strip()
    if not live_persona and solver is not None and chat_id is not None:
        try:
            p_store = getattr(solver, "persona_store", None)
            if p_store is not None:
                p_obj = p_store.get_persona(chat_id)
                from persona_service import format_persona_for_system_prompt
                live_persona = (format_persona_for_system_prompt(p_obj) or "").strip()
        except Exception:
            live_persona = ""
    if live_persona:
        parts.append(live_persona)
    parts.append(
        "ច្បាប់ដាច់ខាតសម្រាប់ `answer_kh` និង `summary_kh`៖\n"
        "- ហាមនិយាយបែបមនុស្សយន្តថា «សួស្តី! ខ្ញុំគឺជាជំនួយការវិភាគទិន្នន័យ Excel របស់អ្នក» ឬណែនាំខ្លួនថាជា AI/ជំនួយការ/អ្នកជំនាញ Excel ដាច់ខាត!\n"
        "- ត្រូវប្រើសព្វនាម ទឹកដម កំប្លែង ឌឺដង និងការយកចិត្តទុកដាក់តាមអត្តចរិតដើមរបស់អ្នកខាងលើដដែល គ្រាន់តែឆ្លើយទិន្នន័យពិតពីតារាង និងរៀបចំ Excel ឱ្យត្រឹមត្រូវ ១០០%។"
    )
    return "\n\n".join(parts)


def _parse_json_response(raw_text: str) -> Optional[Dict[str, Any]]:
    txt = (raw_text or "").strip()
    if not txt:
        return None
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z]*\s*", "", txt)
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


def plan_excel_updates_with_gemini(
    user_text: str = "",
    template_inspection: Optional[Dict[str, Any]] = None,
    template_filename: str = "workbook.xlsx",
    image_bytes: Optional[bytes] = None,
    image_mime_type: str = "image/jpeg",
    audio_bytes: Optional[bytes] = None,
    audio_mime_type: str = "audio/ogg",
    explicit_excel_context: bool = False,
    api_key: Optional[str] = None,
    recent_chat_history: Optional[List[Dict[str, Any]]] = None,
    solver: Optional[Any] = None,
    chat_id: Optional[int] = None,
    persona_context: str = "",
) -> Tuple[bool, Optional[Dict[str, Any]], str]:
    """
    Multimodal Excel Analyzer & Auto-Mapper using `bot_core.py`'s active Gemini Flash
    model & fallback chain (`gemini-2.5-flash` -> `gemini-2.5-flash-lite` -> lite/latest
    backups, excluding `gemini-2.5-pro`):
    - Reads ALL rows & columns of the workbook to either:
      1) `action="answer_question"`: Answer questions, count students/genders/totals, or summarize data in Khmer text.
      2) `action="edit_excel"`: Map Photo/Voice/Text data into cells (`updates`, `formulas`, `new_rows`).
      3) `action="create_excel"`: Generate a clean new workbook from scratch.
    Returns `(ok, plan_dict_or_none, error_message)`.
    """
    ordered_keys = _get_ordered_excel_keys(api_key=api_key, solver=solver)
    if not ordered_keys:
        return False, None, "❌ មិនទាន់បានកំណត់ GEMINI_API_KEY សម្រាប់ដំណើរការ Excel ទេ។"

    is_create_mode = template_inspection is None

    recent_ctx_block = ""
    if recent_chat_history:
        ctx_lines = []
        for turn in recent_chat_history[-8:]:
            role = "User" if turn.get("role") == "user" else "Bot"
            parts = turn.get("parts") or []
            txt = " ".join(str(p.get("text", "")).strip() for p in parts if isinstance(p, dict)).strip()
            if txt and not txt.startswith("[ឯកសារ Excel:"):
                ctx_lines.append(f"- {role}: {txt[:250]}")
        if ctx_lines:
            recent_ctx_block = "\n[ប្រវត្តិសន្ទនាមុនៗថ្មីៗ]:\n" + "\n".join(ctx_lines) + "\n"

    persona_block = _build_excel_persona_block(
        solver=solver,
        chat_id=chat_id,
        persona_context=persona_context,
    )

    if is_create_mode:
        sys_prompt = (
            f"{persona_block}\n\n"
            "==================================================\n"
            "ភារកិច្ចបច្ចុប្បន្ន៖ អ្នកប្រើចង់ឱ្យជួយបង្កើតឯកសារ Excel (.xlsx) ថ្មីមួយពីទទេ ដោយផ្អែកលើអក្សរ រូបថត ឬសារសម្លេងដែលបានផ្ញើ។\n"
            f"{recent_ctx_block}"
            "ច្បាប់៖\n"
            "1. បង្កើតរចនាសម្ព័ន្ធតារាងស្អាត ច្បាស់លាស់ មានក្បាលតារាង (headers), ទិន្នន័យ (rows) និងរូបមន្ត Excel ត្រឹមត្រូវ (=SUM, =AVERAGE, =COUNT...) បើពាក់ព័ន្ធ។\n"
            "2. ហាមប្រើតួអក្សរថៃ (Thai script) ក្នុង `summary_kh` ឬខ្លឹមសារខ្មែរដាច់ខាត។\n"
            "3. ឆ្លើយតបជា JSON តែមួយគត់តាមទម្រង់ (ដោយសរសេរ `summary_kh` ជាទឹកដមអត្តចរិតដើមរបស់អ្នក)៖\n"
            '{"is_excel_task": true, "action": "create_excel", "summary_kh": "សេចក្ដីសង្ខេបខ្លីតាមអត្តចរិតដើមរបស់អ្នក", "output_filename": "report.xlsx", '
            '"sheets": [{"name": "Sheet1", "title": "ចំណងជើងតារាង", "headers": ["ល.រ", "ឈ្មោះ", "ពិន្ទុ"], '
            '"rows": [[1, "សុខា", 85]], "formulas": [{"cell": "C5", "formula": "=SUM(C3:C4)"}]}]}'
        )
    else:
        schema_txt = format_schema_for_prompt(template_inspection)
        context_note = (
            "អ្នកប្រើបានផ្ញើ ឬ Reply ឬបញ្ជាចំលើតារាង Excel/Google Sheets នេះដោយផ្ទាល់ — ដូច្នេះសូមអនុវត្តភារកិច្ចវិភាគ ឬបំពេញតារាងនេះ (`is_excel_task: true`)។"
            if explicit_excel_context
            else "សំខាន់បំផុត៖ ប្រសិនបើសារ អត្ថបទ សំឡេង ឬរូបភាពនេះជាការជជែកលេងធម្មតា (ឧ. «ហាយ», សួរសុខទុក្ខ, និយាយលេង) ឬសួរលំហាត់/មេរៀនទូទៅដែលមិនបានបញ្ជាឱ្យមើល ឬបំពេញតារាងខាងលើទេ សូមតបត្រឹម `{\"is_excel_task\": false}` ភ្លាម ហាមបង្ខំចូលតារាងដាច់ខាត!"
        )
        sys_prompt = (
            f"{persona_block}\n\n"
            "==================================================\n"
            "ភារកិច្ចបច្ចុប្បន្ន៖ អ្នកប្រើកំពុងភ្ជាប់ជាមួយឯកសារតារាងខាងក្រោម៖\n"
            f"ឈ្មោះឯកសារដើម៖ {template_filename}\n"
            f"{schema_txt}\n\n"
            f"{recent_ctx_block}"
            f"{context_note}\n"
            "សូមបែងចែកភារកិច្ចជា ២ ករណីច្បាស់លាស់ (`action`)៖\n"
            "A. **`\"action\": \"answer_question\"`** (ករណីសួរព័ត៌មាន / រាប់ចំនួន / ពិនិត្យតារាង ដោយមិនទាន់ឱ្យកែ File)៖\n"
            "   - ឧទាហរណ៍៖ «មានសិស្សប៉ុន្មាននាក់ ស្រីប៉ុន្មាន?», «ស្រីប៉ុន្មាននាក់?», «ពិនិត្យតារាងមើល...», «នេះ» (ពិនិត្យសំណួរក្នុងប្រវត្តិសន្ទនាមុនៗផង!)។\n"
            "   - **សំខាន់បំផុត៖** រាប់គ្រប់ជួរទិន្នន័យពិតប្រាកដក្នុង `Cell Map` (ចាប់ពីជួរទិន្នន័យដំបូងដល់ជួរចុងក្រោយ ដោយមិនរាប់ជួរក្បាលតារាង ឬជួរសរុបទេ!) រាប់ចំនួនប្រុស/ស្រី (ឧ. ស, ស្រី, F, Female vs ប, ប្រុស, M, Male) ឱ្យត្រូវ ១០០% ហើយសរសេរចម្លើយដាក់ក្នុង `answer_kh` ដោយប្រើទឹកដម និងសព្វនាមតាមអត្តចរិតដើមរបស់អ្នក!\n"
            "B. **`\"action\": \"edit_excel\"`** (ករណីបញ្ជាឱ្យបំពេញ បន្ថែម ឬកែទិន្នន័យ/រូបមន្តចូល Excel)៖\n"
            "   1. មើលអាសយដ្ឋានក្រឡា (`A1`, `B5`, ...) និង `[EMPTY]` slots ឱ្យច្បាស់។\n"
            "   2. **Merged Cells:** បើក្រឡាណាស្ថិតក្នុង Merged Range (ឧ. `B2:E2`) ត្រូវសំដៅទៅក្រឡាកំពូលខាងឆ្វេង (`B2`) ជានិច្ច។\n"
            "   3. **Protected Formulas:** ហាមសរសេរតម្លៃធម្មតាជាន់ពីលើក្រឡាដែលមាន `[FORMULA:...]` ដាច់ខាត លើកលែងតែអ្នកប្រើបញ្ជាឱ្យកែរូបមន្ត។\n"
            "   4. **New Rows:** បើទិន្នន័យលើសចំនួនជួរដេកដែលមានស្រាប់ សូមបញ្ចូលក្នុង `new_rows` (`template_row`, `target_row`, `values`) ឬដាក់ក្នុង `updates`។\n"
            "   5. បើមានរូបថត (Vision) ឬសារសម្លេង សូមអាន/ស្ដាប់ឈ្មោះ លេខរៀង ភេទ និងតួលេខទាំងអស់ឱ្យត្រឹមត្រូវ ១០០%។\n"
            "   6. តម្លៃលេខ (ពិន្ទុ ប្រាក់ ចំនួន) សូមដាក់ជា number (`85`, `12.5`) លើកលែងលេខកូដ/លេខទូរសព្ទផ្ដើមដោយ 0។\n"
            "ហាមប្រើតួអក្សរថៃដាច់ខាត។ ឆ្លើយតបជា JSON តែមួយគត់៖\n"
            '{"is_excel_task": true, "action": "answer_question|edit_excel", "answer_kh": "ចម្លើយតាមអត្តចរិតដើមរបស់អ្នកពេលសួរព័ត៌មាន/រាប់ចំនួន", '
            '"summary_kh": "សេចក្ដីសង្ខេបតាមអត្តចរិតដើមពេលកែ Excel", "output_filename": "ឈ្មោះឯកសារថ្មី.xlsx", "allow_formula_overwrite": false, '
            '"new_rows": [{"sheet": "Sheet1", "template_row": 5, "target_row": 10, "values": {"A": 6, "B": "ដារ៉ា", "C": 90}}], '
            '"updates": [{"sheet": "Sheet1", "cell": "C5", "value": 85}], '
            '"formulas": [{"sheet": "Sheet1", "cell": "F5", "formula": "=SUM(C5:E5)"}]}'
        )

    user_parts: List[Dict[str, Any]] = []
    if image_bytes:
        user_parts.append({
            "inline_data": {
                "mime_type": image_mime_type or "image/jpeg",
                "data": base64.b64encode(image_bytes).decode("ascii"),
            }
        })
    if audio_bytes:
        user_parts.append({
            "inline_data": {
                "mime_type": audio_mime_type or "audio/ogg",
                "data": base64.b64encode(audio_bytes).decode("ascii"),
            }
        })

    prompt_note = (user_text or "").strip()
    if not prompt_note:
        if image_bytes:
            prompt_note = (
                "សូមអានទិន្នន័យទាំងអស់ពីរូបភាពនេះ ហើយបំពេញចូលក្នុងតារាង Excel ឱ្យត្រឹមត្រូវ។"
                if explicit_excel_context
                else "ពិនិត្យរូបភាពនេះ៖ បើជារូបមេរៀន/លំហាត់ទូទៅមិនមែនទិន្នន័យតារាងទេ សូមតប {\"is_excel_task\": false}។"
            )
        elif audio_bytes:
            prompt_note = (
                "សូមស្ដាប់សារសម្លេងនេះ ហើយបំពេញឬឆ្លើយតាមតារាង Excel ឱ្យត្រឹមត្រូវ។"
                if explicit_excel_context
                else "ស្ដាប់សារសម្លេងនេះ៖ បើជាការជជែកលេងធម្មតា សួរសុខទុក្ខ («ហាយ», «ញ៉ាំបាយនៅ») ឬសួរមេរៀនទូទៅ សូមតប {\"is_excel_task\": false} ភ្លាម លុះត្រាតែសំឡេងពិតជាសួរ ឬបញ្ជាឱ្យបំពេញតារាងទើបធ្វើជា Excel។"
            )
        else:
            prompt_note = "សូមរៀបចំឯកសារ Excel តាមទិន្នន័យ។"
    user_parts.append({"text": prompt_note})

    base_payload: Dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": sys_prompt}]},
        "contents": [{"role": "user", "parts": user_parts}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 8192,
            "responseMimeType": "application/json",
        },
    }

    models_to_try = get_excel_models(solver=solver)
    last_err = ""
    for model_name in models_to_try:
        base_model_payload = dict(base_payload)
        gen_cfg = dict(base_payload["generationConfig"])
        if model_name == FLASH_MODEL:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        base_model_payload["generationConfig"] = gen_cfg

        for active_key in ordered_keys:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={active_key}"
            headers = {"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": active_key}
            payload = dict(base_model_payload)
            payload["generationConfig"] = dict(base_model_payload["generationConfig"])
            try:
                resp = http_post(url, headers=headers, json=payload, timeout=22.0)

                if resp.status_code == 400 and "thinkingConfig" in payload.get("generationConfig", {}):
                    nt_cfg = dict(payload["generationConfig"])
                    nt_cfg.pop("thinkingConfig", None)
                    payload = dict(payload, generationConfig=nt_cfg)
                    resp = http_post(url, headers=headers, json=payload, timeout=22.0)

                if resp.status_code == 400 and "responseMimeType" in payload.get("generationConfig", {}):
                    nm_cfg = dict(payload["generationConfig"])
                    nm_cfg.pop("responseMimeType", None)
                    payload = dict(payload, generationConfig=nm_cfg)
                    resp = http_post(url, headers=headers, json=payload, timeout=22.0)

                if resp.status_code == 200:
                    resp.encoding = "utf-8"
                    body = resp.json()
                    cands = body.get("candidates") or []
                    if cands:
                        parts = (cands[0].get("content") or {}).get("parts") or []
                        raw_txt = "".join(
                            p.get("text", "")
                            for p in parts
                            if isinstance(p, dict) and p.get("text") and not p.get("thought")
                        ).strip()
                        parsed = _parse_json_response(raw_txt)
                        if parsed:
                            return True, parsed, ""
                    last_err = f"[{model_name}] Empty or unparseable JSON"
                    break

                resp_text = getattr(resp, "text", "") or ""
                if "API_KEY_INVALID" in resp_text or "API key not valid" in resp_text:
                    last_err = f"[{model_name}] API_KEY_INVALID"
                    if active_key != ordered_keys[-1]:
                        continue
                    return False, None, "⚠️ Google Gemini API Key មិនត្រឹមត្រូវឡើយ។ សូមពិនិត្យមើល API Key ឡើងវិញ។"

                last_err = f"[{model_name}] HTTP {resp.status_code}: {resp_text[:250]}"
                if resp.status_code in (429, 503):
                    mark_key_cooldown(active_key)
                if resp.status_code in (429, 403, 503) and active_key != ordered_keys[-1]:
                    print(f"[Key Rotation] {model_name} hit HTTP {resp.status_code} -> cooling key 60s & trying next API key")
                    continue
                if resp.status_code in (404, 429, 503):
                    print(f"[Excel-Router] Failover: {model_name} hit HTTP {resp.status_code} -> switching to next model")
                    break
                break
            except Exception as e:
                print(f"[Excel-Router] Failover: {model_name} error ({type(e).__name__}) -> switching to next model")
                last_err = f"[{model_name}] {e}"
                break

    if "429" in str(last_err):
        return False, None, "⚠️ ប្រព័ន្ធកំពុងមានអ្នកប្រើប្រាស់ច្រើនក្នុងពេលតែមួយ (Rate limit / Quota)។ សូមមេត្តារង់ចាំប្រហែល ៣០ វិនាទី រួចសាកល្បងផ្ញើសារម្ដងទៀត។"

    if "503" in str(last_err):
        return False, None, "⚠️ ម៉ាស៊ីនបម្រើការកំពុងមមាញឹកខ្លាំង (High Server Demand)។ សូមមេត្តារង់ចាំបន្តិច រួចផ្ញើសារម្ដងទៀត។"

    return False, None, f"⚠️ មិនអាចវិភាគទិន្នន័យ Excel បានទេ៖ {last_err}"


def _coerce_excel_value(val: Any) -> Any:
    """Converts numeric strings into int/float so Excel formulas calculate accurately."""
    if val is None or isinstance(val, (bool, int, float)):
        return val
    s = str(val).strip()
    if not s:
        return ""
    if s.startswith("="):
        return s
    if re.fullmatch(r"-?\d+", s):
        if len(s.lstrip("-")) > 1 and s.lstrip("-").startswith("0"):
            return s
        try:
            return int(s)
        except ValueError:
            return s
    if re.fullmatch(r"-?\d+\.\d+", s):
        if len(s.split(".")[0].lstrip("-")) > 1 and s.split(".")[0].lstrip("-").startswith("0"):
            return s
        try:
            return float(s)
        except ValueError:
            return s
    return _clean_no_thai(s)


def _resolve_merged_top_left(ws: Any, row: int, col: int) -> Tuple[int, int]:
    """Resolves any cell inside a merged range to its writable top-left `(min_row, min_col)`."""
    for rng in ws.merged_cells.ranges:
        if rng.min_row <= row <= rng.max_row and rng.min_col <= col <= rng.max_col:
            return rng.min_row, rng.min_col
    return row, col


def _parse_cell_coord(cell_ref: str) -> Tuple[int, int]:
    col_str, row_num = coordinate_from_string(str(cell_ref).strip().upper())
    return int(row_num), int(column_index_from_string(col_str))


def _translate_formula_for_row(formula: str, src_row: int, dst_row: int, col_idx: int) -> str:
    col_letter = get_column_letter(col_idx)
    src_coord = f"{col_letter}{src_row}"
    dst_coord = f"{col_letter}{dst_row}"
    try:
        return Translator(formula, origin=src_coord).translate_formula(dst_coord)
    except Exception:
        delta = dst_row - src_row
        def _shift_ref(m: re.Match) -> str:
            prefix, c_part, pin, r_part = m.group(1), m.group(2), m.group(3), int(m.group(4))
            if pin:
                return m.group(0)
            return f"{prefix}{c_part}{max(1, r_part + delta)}"
        return re.sub(r"(^|[^A-Za-z0-9_])(\$?[A-Z]{1,3})(\$?)(\d+)", _shift_ref, formula)


def _clone_row_style_and_formulas(
    ws: Any,
    src_row: int,
    dst_row: int,
    max_col: Optional[int] = None,
    clone_formulas: bool = True,
) -> None:
    """Clones font, border, alignment, fill, number_format, height, and relative formulas to `dst_row`."""
    if src_row <= 0 or dst_row <= 0 or src_row == dst_row:
        return
    cols = max(ws.max_column or 1, max_col or 1)
    src_height = ws.row_dimensions[src_row].height
    if src_height is not None:
        ws.row_dimensions[dst_row].height = src_height

    for c in range(1, cols + 1):
        target_r, target_c = _resolve_merged_top_left(ws, dst_row, c)
        if (target_r, target_c) != (dst_row, c):
            continue
        src_cell = ws.cell(row=src_row, column=c)
        dst_cell = ws.cell(row=dst_row, column=c)
        if src_cell.has_style:
            if src_cell.font:
                dst_cell.font = copy.copy(src_cell.font)
            if src_cell.border:
                dst_cell.border = copy.copy(src_cell.border)
            if src_cell.alignment:
                dst_cell.alignment = copy.copy(src_cell.alignment)
            if src_cell.fill:
                dst_cell.fill = copy.copy(src_cell.fill)
            dst_cell.number_format = src_cell.number_format

        if clone_formulas and isinstance(src_cell.value, str) and src_cell.value.strip().startswith("="):
            if dst_cell.value is None or str(dst_cell.value).strip() == "":
                dst_cell.value = _translate_formula_for_row(src_cell.value.strip(), src_row, dst_row, c)


def _is_row_styled(ws: Any, row: int, max_col: int) -> bool:
    for c in range(1, max_col + 1):
        cell = ws.cell(row=row, column=c)
        if cell.border and any([cell.border.top.style, cell.border.bottom.style, cell.border.left.style, cell.border.right.style]):
            return True
    return False


def _find_nearest_template_row(ws: Any, target_row: int, max_col: int) -> Optional[int]:
    for r in range(target_row - 1, 0, -1):
        if _is_row_styled(ws, r, max_col):
            return r
    return None


def apply_excel_plan_safely(
    excel_bytes: bytes,
    plan: Dict[str, Any],
    fallback_filename: str = "updated.xlsx",
) -> Tuple[bytes, str, str]:
    """
    Safe Workbook Writer:
    - Resolves any target cell inside `ws.merged_cells.ranges` to its top-left `(min_row, min_col)`.
    - Protects existing formula cells (`=...`) unless `allow_formula_overwrite` & explicit `formulas`.
    - Clones styles (`copy(font/border/alignment/fill)`) & relative formulas for newly added rows.
    - Preserves all original fonts, colors, borders, alignments, & column widths 100%.
    Returns `(xlsx_bytes, output_filename, summary_kh)`.
    """
    wb = load_workbook(io.BytesIO(excel_bytes), data_only=False)
    allow_formula_overwrite = bool(plan.get("allow_formula_overwrite", False))
    cloned_rows_done: Dict[str, set] = {}

    def _get_sheet(sheet_name: Optional[str]) -> Any:
        if sheet_name and sheet_name in wb.sheetnames:
            return wb[sheet_name]
        return wb[wb.sheetnames[0]]

    # Track original highest styled row per sheet BEFORE edits
    orig_max_styled: Dict[str, int] = {}
    for sn in wb.sheetnames:
        ws_s = wb[sn]
        m_row = ws_s.max_row or 1
        m_col = ws_s.max_column or 1
        best = 0
        for r in range(m_row, 0, -1):
            if _is_row_styled(ws_s, r, m_col):
                best = r
                break
        orig_max_styled[sn] = best

    applied_count = 0
    skipped_formulas = 0

    # 1. Explicit `new_rows` entries
    for nr in plan.get("new_rows") or []:
        if not isinstance(nr, dict):
            continue
        ws = _get_sheet(nr.get("sheet"))
        sn = ws.title
        try:
            target_row = int(nr.get("target_row"))
        except Exception:
            continue
        tmpl_row = nr.get("template_row")
        try:
            src_row = int(tmpl_row) if tmpl_row else _find_nearest_template_row(ws, target_row, ws.max_column or 1)
        except Exception:
            src_row = _find_nearest_template_row(ws, target_row, ws.max_column or 1)

        done_set = cloned_rows_done.setdefault(sn, set())
        if src_row and target_row not in done_set:
            _clone_row_style_and_formulas(ws, src_row, target_row, clone_formulas=True)
            done_set.add(target_row)

        vals = nr.get("values") or {}
        if isinstance(vals, dict):
            for col_key, raw_v in vals.items():
                try:
                    col_idx = column_index_from_string(str(col_key).strip().upper()) if str(col_key).strip().isalpha() else int(col_key)
                except Exception:
                    continue
                wr, wc = _resolve_merged_top_left(ws, target_row, col_idx)
                cell = ws.cell(row=wr, column=wc)
                if isinstance(cell.value, str) and cell.value.strip().startswith("=") and not allow_formula_overwrite:
                    skipped_formulas += 1
                    continue
                cell.value = _coerce_excel_value(raw_v)
                applied_count += 1

    # 2. Direct `updates` entries (with automatic merged-cell redirect, formula guard, & style cloning on new rows)
    for upd in plan.get("updates") or []:
        if not isinstance(upd, dict) or not upd.get("cell"):
            continue
        ws = _get_sheet(upd.get("sheet"))
        sn = ws.title
        try:
            raw_r, raw_c = _parse_cell_coord(upd["cell"])
        except Exception:
            continue

        done_set = cloned_rows_done.setdefault(sn, set())
        base_styled = orig_max_styled.get(sn, 0)
        if base_styled > 0 and raw_r > base_styled and raw_r not in done_set:
            src_r = _find_nearest_template_row(ws, raw_r, max(ws.max_column or 1, raw_c)) or base_styled
            _clone_row_style_and_formulas(ws, src_r, raw_r, max_col=raw_c, clone_formulas=True)
            done_set.add(raw_r)

        wr, wc = _resolve_merged_top_left(ws, raw_r, raw_c)
        cell = ws.cell(row=wr, column=wc)
        if isinstance(cell.value, str) and cell.value.strip().startswith("=") and not allow_formula_overwrite:
            skipped_formulas += 1
            continue

        cell.value = _coerce_excel_value(upd.get("value"))
        applied_count += 1

    # 3. Explicit `formulas` entries
    for frm in plan.get("formulas") or []:
        if not isinstance(frm, dict) or not frm.get("cell") or not frm.get("formula"):
            continue
        ws = _get_sheet(frm.get("sheet"))
        try:
            raw_r, raw_c = _parse_cell_coord(frm["cell"])
        except Exception:
            continue
        wr, wc = _resolve_merged_top_left(ws, raw_r, raw_c)
        cell = ws.cell(row=wr, column=wc)
        existing = cell.value
        if isinstance(existing, str) and existing.strip().startswith("=") and not allow_formula_overwrite:
            # Keep existing formula unless overwrite explicitly allowed
            continue
        f_txt = str(frm["formula"]).strip()
        if not f_txt.startswith("="):
            f_txt = "=" + f_txt
        cell.value = f_txt
        applied_count += 1

    out_buf = io.BytesIO()
    wb.save(out_buf)
    out_bytes = out_buf.getvalue()

    out_name = _safe_xlsx_filename(plan.get("output_filename"), default_name=_safe_xlsx_filename(fallback_filename, "updated.xlsx"))
    summary_kh = _clean_no_thai(plan.get("summary_kh") or "")
    if not summary_kh:
        summary_kh = f"បានបំពេញទិន្នន័យចំនួន {applied_count} ក្រឡាដោយជោគជ័យ។"
    elif skipped_formulas > 0:
        summary_kh += f" (បានការពាររូបមន្តដើម {skipped_formulas} ក្រឡា)"
    return out_bytes, out_name, summary_kh


def create_new_excel_workbook(
    plan: Dict[str, Any],
    fallback_filename: str = "spreadsheet.xlsx",
) -> Tuple[bytes, str, str]:
    """
    Creates a brand-new formatted `.xlsx` workbook with Khmer-compatible fonts,
    thin borders, formulas, and auto-adjusted column widths when no template was uploaded.
    Returns `(xlsx_bytes, output_filename, summary_kh)`.
    """
    wb = Workbook()
    default_ws = wb.active

    thin_side = Side(style="thin", color="BFBFBF")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    title_font = Font(name="Khmer OS Moul Light", size=13, bold=True, color="FFFFFF")
    title_fill = PatternFill(fill_type="solid", start_color="1F4E78", end_color="1F4E78")
    header_font = Font(name="Khmer OS Battambang", size=11, bold=True, color="1F4E78")
    header_fill = PatternFill(fill_type="solid", start_color="D9E1F2", end_color="D9E1F2")
    body_font = Font(name="Khmer OS Battambang", size=11, color="000000")

    sheets_spec = plan.get("sheets")
    if isinstance(sheets_spec, list) and sheets_spec:
        for idx, sh_spec in enumerate(sheets_spec):
            if not isinstance(sh_spec, dict):
                continue
            s_title = _clean_no_thai(sh_spec.get("name") or f"Sheet{idx + 1}")[:31] or f"Sheet{idx + 1}"
            ws = default_ws if idx == 0 else wb.create_sheet(title=s_title)
            ws.title = s_title

            headers = sh_spec.get("headers") or []
            rows_data = sh_spec.get("rows") or []
            num_cols = max(
                len(headers),
                max((len(r) for r in rows_data if isinstance(r, list)), default=0),
                1,
            )

            cur_row = 1
            banner_title = _clean_no_thai(sh_spec.get("title") or "")
            if banner_title:
                ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=num_cols)
                t_cell = ws.cell(row=1, column=1, value=banner_title)
                t_cell.font = title_font
                t_cell.fill = title_fill
                t_cell.alignment = Alignment(horizontal="center", vertical="center")
                ws.row_dimensions[1].height = 28
                cur_row += 1

            if headers:
                for c_idx, h_val in enumerate(headers, start=1):
                    hc = ws.cell(row=cur_row, column=c_idx, value=_clean_no_thai(str(h_val)))
                    hc.font = header_font
                    hc.fill = header_fill
                    hc.border = cell_border
                    hc.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                ws.row_dimensions[cur_row].height = 24
                cur_row += 1

            for r_vals in rows_data:
                if not isinstance(r_vals, list):
                    continue
                for c_idx in range(1, num_cols + 1):
                    raw_v = r_vals[c_idx - 1] if c_idx - 1 < len(r_vals) else ""
                    coerced = _coerce_excel_value(raw_v)
                    dc = ws.cell(row=cur_row, column=c_idx, value=coerced)
                    dc.font = body_font
                    dc.border = cell_border
                    is_num = isinstance(coerced, (int, float))
                    dc.alignment = Alignment(horizontal="right" if is_num else "left", vertical="center")
                ws.row_dimensions[cur_row].height = 21
                cur_row += 1

            for frm in sh_spec.get("formulas") or []:
                if not isinstance(frm, dict) or not frm.get("cell") or not frm.get("formula"):
                    continue
                try:
                    fr, fc = _parse_cell_coord(frm["cell"])
                    wr, wc = _resolve_merged_top_left(ws, fr, fc)
                    f_cell = ws.cell(row=wr, column=wc)
                    f_str = str(frm["formula"]).strip()
                    f_cell.value = f_str if f_str.startswith("=") else "=" + f_str
                    f_cell.font = Font(name="Khmer OS Battambang", size=11, bold=True)
                    f_cell.border = cell_border
                    f_cell.alignment = Alignment(horizontal="right", vertical="center")
                except Exception:
                    continue

            # Auto-fit column widths
            for c_idx in range(1, num_cols + 1):
                max_len = 8
                for r_idx in range(1, (ws.max_row or 1) + 1):
                    if banner_title and r_idx == 1:
                        continue
                    v = ws.cell(row=r_idx, column=c_idx).value
                    if v is not None:
                        s_v = str(v)
                        if s_v.startswith("="):
                            max_len = max(max_len, 12)
                        else:
                            max_len = max(max_len, len(s_v))
                ws.column_dimensions[get_column_letter(c_idx)].width = min(max(max_len * 1.25 + 4, 12), 45)
    else:
        # Fallback if model returned updates/formulas directly instead of `sheets`
        out_buf = io.BytesIO()
        wb.save(out_buf)
        return apply_excel_plan_safely(out_buf.getvalue(), plan, fallback_filename=fallback_filename)

    out_buf = io.BytesIO()
    wb.save(out_buf)
    out_name = _safe_xlsx_filename(plan.get("output_filename"), default_name=fallback_filename)
    summary_kh = _clean_no_thai(plan.get("summary_kh") or "") or f"បានបង្កើតឯកសារ {out_name} រួចរាល់!"
    return out_buf.getvalue(), out_name, summary_kh

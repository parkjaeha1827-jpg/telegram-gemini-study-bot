"""
pc_agent/office_presets.py - Khmer Prompt Presets, Command History & Safe Paths
===============================================================================
Provides:
  - Quick Khmer prompt presets for Word, Excel, and PowerPoint (pre-fill only,
    never auto-send)
  - Persistent last-20 command history in `pc_agent/command_history.json`
    (resilient to missing/corrupt JSON)
  - Safe Windows filename sanitizer & non-overwriting path helper inside
    `PC_ALLOWED_DIRS`
"""

from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple


DEFAULT_COMMAND_HISTORY_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "command_history.json"
)
MAX_COMMAND_HISTORY = 20

_INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


# ---------------------------------------------------------------------------
# Quick Khmer Prompt Presets (click pre-fills composer, NEVER auto-sends)
# ---------------------------------------------------------------------------

WORD_PRESETS: List[Tuple[str, str]] = [
    (
        "របាយការណ៍",
        "សូមបង្កើតរបាយការណ៍ផ្លូវការ Word ស្ដីពី «[ប្រធានបទ]» ដោយមានចំណងជើង ក្បាលលិខិត "
        "សេចក្ដីផ្ដើម ចំណុចសំខាន់ៗ តារាងសង្ខេប សេចក្ដីសន្និដ្ឋាន និងប្រអប់ហត្ថលេខា/កាលបរិច្ឆេទ។",
    ),
    (
        "កិច្ចតែងការបង្រៀន",
        "សូមបង្កើតកិច្ចតែងការបង្រៀន Word មុខវិជ្ជា «[មុខវិជ្ជា]» ថ្នាក់ទី [កម្រិត] មេរៀន «[ចំណងជើង]» "
        "រួមមាន វត្ថុបំណង សម្ភារៈឧបទេស តារាងជំហានបង្រៀន (ជំហាន ១-៥) និងកិច្ចការផ្ទះ។",
    ),
    (
        "លិខិតផ្លូវការ",
        "សូមសរសេរលិខិតរដ្ឋបាលផ្លូវការ Word ស្ដីពី «[សំណើ/កម្មវត្ថុ]» គោរពជូន «[អ្នកទទួល]» "
        "ដោយមាន កម្មវត្ថុ យោង ខ្លឹមសារសំណើ កាលបរិច្ឆេទ និងប្លុកហត្ថលេខាត្រឹមត្រូវ។",
    ),
    (
        "សង្ខេប/ស្រាវជ្រាវ",
        "សូមបង្កើតអត្ថបទសង្ខេប និងស្រាវជ្រាវ Word ស្ដីពី «[ប្រធានបទ]» មានសេចក្ដីផ្ដើម "
        "ចំណងជើងរង ចំណុចសំខាន់ៗ តារាងប្រៀបធៀប និងសេចក្ដីសន្និដ្ឋាន។",
    ),
]

EXCEL_PRESETS: List[Tuple[str, str]] = [
    (
        "តារាងពិន្ទុសិស្ស (រូបមន្ត+ចំណាត់ថ្នាក់)",
        "សូមបង្កើតតារាងពិន្ទុសិស្ស Excel ចំនួន 10 នាក់ មានមុខវិជ្ជា គណិត ខ្មែរ អង់គ្លេស វិទ្យាសាស្ត្រ "
        "ដោយប្រើរូបមន្តថាមវន្ត =SUM, =AVERAGE, =RANK, =IF (ជាប់/ធ្លាក់) និងជួរសង្ខេប KPI ព្រមទាំងក្រាហ្វ។",
    ),
    (
        "តារាងចំណូល-ចំណាយ",
        "សូមបង្កើតតារាងគ្រប់គ្រងចំណូល-ចំណាយប្រចាំខែ Excel មាន កាលបរិច្ឆេទ បរិយាយ ប្រភេទ ចំណូល ចំណាយ "
        "សមតុល្យ (=SUM, =IF) ទម្រង់រូបិយប័ណ្ណ និងក្រាហ្វប្រៀបធៀប។",
    ),
    (
        "តារាងវត្តមានប្រចាំខែ",
        "សូមបង្កើតតារាងវត្តមានសិស្ស/បុគ្គលិកប្រចាំខែ Excel ដោយមាន លេខរៀង ឈ្មោះ ថ្ងៃ 1-10 "
        "និងរូបមន្ត =COUNTIF រាប់វត្តមាន អវត្តមាន ច្បាប់ ព្រមទាំងភាគរយវត្តមាន។",
    ),
]

PPT_PRESETS: List[Tuple[str, str]] = [
    (
        "ស្លាយមេរៀន (មានរូបភាព)",
        "សូមបង្កើតស្លាយបង្រៀន PowerPoint 8 ស្លាយ ស្ដីពី «[ប្រធានបទមេរៀន]» ជាភាសាខ្មែរ "
        "មានរូបភាពពិតពីអ៊ីនធឺណិត ប្លង់ចម្រុះ និង Speaker Notes គ្រប់ស្លាយ។",
    ),
    (
        "ស្លាយបទបង្ហាញគម្រោង",
        "សូមបង្កើតស្លាយបទបង្ហាញគម្រោង PowerPoint 8 ស្លាយ ស្ដីពី «[ឈ្មោះគម្រោង]» "
        "មាន ទិដ្ឋភាពទូទៅ គោលបំណង ផែនការសកម្មភាព ថវិកា/ធនធាន និងសេចក្ដីសន្និដ្ឋាន។",
    ),
    (
        "ស្លាយសង្ខេបរបាយការណ៍",
        "សូមបង្កើតស្លាយសង្ខេបរបាយការណ៍ PowerPoint 7 ស្លាយ ស្ដីពី «[ឈ្មោះរបាយការណ៍]» "
        "មានលទ្ធផលសំខាន់ៗ ការប្រៀបធៀប បញ្ហាប្រឈម និងទិសដៅបន្ត។",
    ),
]

TELEGRAM_PRESETS: List[Tuple[str, str]] = [
    (
        "សារសួរសុខទុក្ខ",
        "ផ្ញើសារតេលេក្រាមទៅ [ឈ្មោះ/@username] សួរសុខទុក្ខដោយសុភាព និងរួសរាយ។",
    ),
    (
        "សារការងារ/ផ្លូវការ",
        "ផ្ញើសារតេលេក្រាមផ្លូវការទៅ [ឈ្មោះ/@username] ស្ដីពី «[ប្រធានបទការងារ]» ដោយប្រើភាសាសុភាព។",
    ),
    (
        "សារជូនពរ",
        "ផ្ញើសារតេលេក្រាមជូនពរទៅ [ឈ្មោះ/@username] ឱ្យមានសុខភាពល្អ និងជោគជ័យក្នុងការងារ។",
    ),
    (
        "សរសេរបន្តក្នុងឆាតនេះ",
        "បន្ថែមប្រយោគថា «[សារបន្ត]» នៅក្នុងឆាតតេលេក្រាមដែលកំពុងបើក។",
    ),
]

PC_PRESETS: List[Tuple[str, str]] = [
    (
        "បើកកម្មវិធី",
        "បើកកម្មវិធី [ឈ្មោះកម្មវិធី ឧ. Chrome / Notepad / Calculator / VS Code]",
    ),
    (
        "បើកវេបសាយ",
        "បើកវេបសាយ https://www.google.com ឬស្វែងរក «[ពាក្យគន្លឹះ]» លើ Chrome",
    ),
    (
        "រៀបចំ Window",
        "រៀបចំបង្អួចកំពុងបើកទៅខាងឆ្វេង (Snap Left / Maximize / Minimize)",
    ),
    (
        "សម្អាត/រៀប File",
        "រាយបញ្ជី ឬបង្កើតថតថ្មីឈ្មោះ «[ឈ្មោះថត]» នៅលើ Desktop",
    ),
    (
        "ព័ត៌មានម៉ាស៊ីន",
        "បង្ហាញស្ថានភាពកុំព្យូទ័រ (CPU, RAM, Disk, ថ្ម)",
    ),
]

PRESETS_BY_APP: Dict[str, List[Tuple[str, str]]] = {
    "word": WORD_PRESETS,
    "excel": EXCEL_PRESETS,
    "powerpoint": PPT_PRESETS,
    "telegram": TELEGRAM_PRESETS,
    "pc": PC_PRESETS,
    "auto": [WORD_PRESETS[0], EXCEL_PRESETS[0], PPT_PRESETS[0], PC_PRESETS[0]],
}

EDIT_QUICK_CHIPS: List[Tuple[str, str]] = [
    (
        "ផ្ទៀងផ្ទាត់ PDF",
        "សូមផ្ទៀងផ្ទាត់ឯកសារកំពុងបើកជាមួយ PDF/រូបគម្រូដើម រួចបំពេញចំណុចដែលខ្វះ ឬកែកន្លែងខុស។",
    ),
    (
        "បន្ថែមផ្នែកខ្វះ",
        "សូមបន្ថែមផ្នែក កថាខណ្ឌ ឬជួរតារាងដែលខ្វះពី PDF/រូបគម្រូដើម ចូលក្នុងឯកសារនេះ។",
    ),
    (
        "កែពាក្យ/អក្ខរាវិរុទ្ធ",
        "សូមកែពាក្យ «[ពាក្យចាស់]» ទៅជា «[ពាក្យថ្មី]» ទូទាំងឯកសារ (ទាំងក្នុងអត្ថបទ និងតារាង)។",
    ),
    (
        "កែតារាង",
        "សូមកែតារាងទី 1៖ [បញ្ជាក់ ឧ. បន្ថែមជួរ / ដូរក្រឡា / ដូរទទឹងជួរឈរ / ដកស៊ុម / បញ្ចូលក្រឡា]។",
    ),
    (
        "កែទម្រង់/ពណ៌/Font",
        "សូមកែទម្រង់ឯកសារ៖ Font Khmer OS Battambang ទំហំ 11.5 ពណ៌ខ្មៅ តម្រឹម [justify/center/left] ដោយមិនលុបអត្ថបទ។",
    ),
]


def get_edit_quick_chips() -> List[Tuple[str, str]]:
    """Returns iterative post-creation edit quick chips (pre-fill only, never auto-send!)."""
    return list(EDIT_QUICK_CHIPS)


def get_presets_for_app(target_app: str = "auto") -> List[Tuple[str, str]]:
    """Returns quick Khmer presets for `auto`/`word`/`excel`/`powerpoint`/`telegram`."""
    key = str(target_app or "auto").strip().lower()
    if key in ("ppt", "pptx", "slides"):
        key = "powerpoint"
    elif key in ("doc", "docx"):
        key = "word"
    elif key in ("xls", "xlsx"):
        key = "excel"
    elif key in ("tg", "tele", "telegram"):
        key = "telegram"
    return list(PRESETS_BY_APP.get(key, PRESETS_BY_APP["auto"]))


# ---------------------------------------------------------------------------
# Persistent Command History (last 20 items, crash-safe JSON)
# ---------------------------------------------------------------------------

def load_command_history(history_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Loads persisted command history (max 20 items); never crashes on missing/corrupt JSON."""
    path = os.path.abspath(history_path or DEFAULT_COMMAND_HISTORY_PATH)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, list):
            return []
        cleaned: List[Dict[str, Any]] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            txt = unicodedata.normalize("NFC", str(item.get("text") or "").strip())
            if not txt:
                continue
            cleaned.append({
                "text": txt,
                "target_app": str(item.get("target_app") or "auto").strip().lower(),
                "doc_mode": "edit" if str(item.get("doc_mode") or "new").strip().lower() == "edit" else "new",
                "speed_mode": "fast" if str(item.get("speed_mode") or "human").strip().lower() == "fast" else "human",
                "ts": str(item.get("ts") or ""),
                "attachments": list(item.get("attachments") or []) if isinstance(item.get("attachments"), list) else [],
            })
        return cleaned[:MAX_COMMAND_HISTORY]
    except Exception:
        return []


def append_command_history(
    text: str,
    target_app: str = "auto",
    doc_mode: str = "new",
    speed_mode: str = "human",
    history_path: Optional[str] = None,
    max_items: int = MAX_COMMAND_HISTORY,
    attachments: Optional[Sequence[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Prepends command to history, deduplicates identical text, caps at `max_items` (20)."""
    clean_txt = unicodedata.normalize("NFC", str(text or "").strip())
    if not clean_txt:
        return load_command_history(history_path=history_path)

    cap = max(1, min(MAX_COMMAND_HISTORY, int(max_items or MAX_COMMAND_HISTORY)))
    existing = load_command_history(history_path=history_path)
    norm_app = str(target_app or "auto").strip().lower()
    norm_doc = "edit" if str(doc_mode or "new").strip().lower() == "edit" else "new"
    norm_speed = "fast" if str(speed_mode or "human").strip().lower() == "fast" else "human"

    safe_atts: List[Dict[str, Any]] = []
    for att in list(attachments or [])[:7]:
        if not isinstance(att, dict):
            continue
        name = unicodedata.normalize("NFC", os.path.basename(str(att.get("name") or att.get("path") or "")))
        if not name:
            continue
        # STRICT: store metadata ONLY — NEVER base64 bytes or inlineData!
        safe_atts.append({
            "name": name,
            "path": "" if att.get("is_temp") else str(att.get("path") or ""),
            "kind": str(att.get("kind") or "file"),
            "size_bytes": int(att.get("size_bytes") or 0),
            "source": str(att.get("source") or "file"),
        })

    entry: Dict[str, Any] = {
        "text": clean_txt[:2000],
        "target_app": norm_app,
        "doc_mode": norm_doc,
        "speed_mode": norm_speed,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if safe_atts:
        entry["attachments"] = safe_atts
    deduped = [entry] + [
        item for item in existing
        if not (
            item.get("text") == entry["text"]
            and item.get("target_app") == entry["target_app"]
            and item.get("doc_mode") == entry["doc_mode"]
        )
    ]
    trimmed = deduped[:cap]

    path = os.path.abspath(history_path or DEFAULT_COMMAND_HISTORY_PATH)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp_path = f"{path}.tmp_{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(trimmed, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception:
        pass
    return trimmed


# ---------------------------------------------------------------------------
# Safe Filename & Non-Overwriting Path Helpers
# ---------------------------------------------------------------------------

def sanitize_office_filename(raw_name: str, default_stem: str = "document", ext: str = ".docx") -> str:
    """Strips Windows invalid characters `\\/:*?\"<>|` and preserves valid Khmer Unicode."""
    norm = unicodedata.normalize("NFC", str(raw_name or "").strip())
    clean_ext = ext if str(ext or "").startswith(".") else f".{ext}"
    if clean_ext and norm.lower().endswith(clean_ext.lower()):
        norm = norm[: -len(clean_ext)]
    norm = _INVALID_WIN_CHARS_RE.sub("_", norm)
    norm = re.sub(r"\s+", " ", norm).strip(" ._-")
    if not norm:
        norm = f"{default_stem}_{time.strftime('%Y%m%d_%H%M%S')}"
    # Keep stem bounded so full Windows path stays well under MAX_PATH
    norm = norm[:85].rstrip(" ._-") or default_stem
    return f"{norm}{clean_ext}"


def ensure_unique_path(filepath: str) -> str:
    """Prevents overwriting an existing file by appending `_HHMMSS` or `_N` counter."""
    target = os.path.abspath(str(filepath or ""))
    if not target or not os.path.exists(target):
        return target
    stem, ext = os.path.splitext(target)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    cand = f"{stem}_{stamp}{ext}"
    if not os.path.exists(cand):
        return cand
    for idx in range(2, 200):
        c2 = f"{stem}_{stamp}_{idx}{ext}"
        if not os.path.exists(c2):
            return c2
    return f"{stem}_{int(time.time() * 1000)}{ext}"


def get_default_output_folder(allowed_dirs: Optional[Sequence[str]] = None) -> str:
    """Returns the primary existing directory inside `PC_ALLOWED_DIRS`."""
    if allowed_dirs:
        candidates = [
            os.path.realpath(os.path.abspath(os.path.expandvars(os.path.expanduser(d))))
            for d in allowed_dirs if d
        ]
    else:
        raw = os.environ.get("PC_ALLOWED_DIRS", "%USERPROFILE%\\Desktop;%USERPROFILE%\\Documents")
        candidates = [
            os.path.realpath(os.path.abspath(os.path.expandvars(os.path.expanduser(p.strip()))))
            for p in raw.split(";") if p.strip()
        ]
    for d in candidates:
        if os.path.isdir(d):
            return d
    if candidates:
        try:
            os.makedirs(candidates[0], exist_ok=True)
            return candidates[0]
        except Exception:
            pass
    fallback = os.path.realpath(os.path.abspath(os.path.expanduser("~/Desktop")))
    try:
        os.makedirs(fallback, exist_ok=True)
    except Exception:
        pass
    return fallback

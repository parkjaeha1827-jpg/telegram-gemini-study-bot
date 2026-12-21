"""
pc_agent/app_catalog.py - Full Windows App Auto-Indexer, Phonetic Alias & Fuzzy Resolver
======================================================================================
Automatically indexes all real applications installed on this Windows PC into
`pc_agent/installed_apps.json` across:
  1. Start Menu & Desktop shortcuts (`.lnk`, `.url`)
  2. Windows Registry (`App Paths` & `Uninstall` across HKLM / WOW6432Node / HKCU)
  3. Microsoft Store / UWP Apps (`Get-StartApps` via UTF-8 PowerShell JSON)
  4. Core Windows built-ins & `apps_allowlist.json`

Provides:
  - Khmer/English Bilingual Alias + Phonetic Mishearing Map (e.g. "ទាក់ទាំដ្រាម" -> telegram)
  - 5-stage `resolve_installed_app(query)` using stdlib `difflib` & token scoring
  - Candidate disambiguation instead of guessing wrong apps on low/tied scores
  - Safe no-shell launcher (`Popen` list args / `shell:AppsFolder\\<AppID>` / verified `.lnk`)
  - Compact `get_installed_apps_summary()` for Gemini STT prompt grounding & Telegram sync
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple


DEFAULT_CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "installed_apps.json")
DEFAULT_ALLOWLIST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apps_allowlist.json")
DEFAULT_GLOSSARY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_glossary.txt")

_JUNK_APP_TOKENS: Tuple[str, ...] = (
    "uninstall",
    "unins000",
    "updater",
    "update tool",
    "redistributable",
    "vcredist",
    "runtime",
    "sdk ",
    "driver",
    "crash reporter",
    "repair",
    "maintenance",
    "help manual",
    "documentation",
    "release notes",
    "website",
)

_PROTECTED_SYSTEM_PROCS = frozenset({
    "system",
    "registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "winlogon.exe",
    "dwm.exe",
    "svchost.exe",
    "explorer.exe",
    "taskmgr.exe",
    "sihost.exe",
    "fontdrvhost.exe",
    "ctfmon.exe",
})

# Canonical key -> bilingual + phonetic mishearing aliases (Khmer + English)
PHONETIC_APP_ALIASES: Dict[str, Tuple[str, ...]] = {
    "telegram": (
        "telegram", "telegram desktop", "តេលេក្រាម", "តេឡេក្រាម", "តេឡេ",
        "ទាក់ទាំដ្រាម", "ទាក់ទាមដ្រាម", "តេលេក្រាម៉", "តេលេ", "tg", "tele",
    ),
    "chrome": (
        "chrome", "google chrome", "ក្រូម", "ក្រោម", "គូហ្គលក្រូម",
        "ហ្គូហ្គលក្រូម", "browser", "ប្រោស័រ",
    ),
    "word": (
        "word", "microsoft word", "ms word", "winword", "វើដ", "វើត",
        "វ៉ើដ", "ម៉ៃក្រូសហ្វវើដ", "វើតផេត",
    ),
    "excel": (
        "excel", "microsoft excel", "ms excel", "អ៊ិចសែល", "អុិចសែល",
        "អេចសែល", "អិចសែល", "អិកសែល", "តារាងអ៊ិចសែល",
    ),
    "powerpoint": (
        "powerpoint", "microsoft powerpoint", "ms powerpoint", "powerpnt",
        "ppt", "pptx", "ផៅវើភ័ញ", "ផៅវើផ័ញ", "ផៅវើផញ", "ស្លាយ",
    ),
    "vscode": (
        "vscode", "vs code", "visual studio code", "វីអេសកូដ", "កូដ",
    ),
    "capcut": (
        "capcut", "cap cut", "ខេបខាត់", "ខាប់ខាត់", "ខែបខាត់", "កាត់វីដេអូ",
    ),
    "notepad": (
        "notepad", "note", "ណូតផេត", "ណូតផាត", "ណូតផែដ",
    ),
    "calculator": (
        "calculator", "calc", "ម៉ាស៊ីនគិតលេខ", "ខាលឃ្យូឡេធ័រ", "គិតលេខ",
    ),
    "settings": (
        "settings", "windows settings", "ការកំណត់", "សេតធីង",
    ),
    "explorer": (
        "explorer", "file explorer", "my computer", "this pc", "ហ្វាល់", "ថតឯកសារ",
    ),
    "edge": (
        "edge", "microsoft edge", "msedge", "អេដជ៍", "អេច", "អេត",
    ),
    "firefox": ("firefox", "mozilla firefox", "ហ្វាយអឺហ្វក់", "ហ្វាយហ្វក់"),
    "brave": ("brave", "brave browser", "ប្រេវ"),
    "photoshop": ("photoshop", "adobe photoshop", "ហ្វូតូស្ហប", "ហ្វូតូសប", "ps"),
    "canva": ("canva", "ខេនវ៉ា", "ខាន់វ៉ា"),
    "vlc": ("vlc", "vlc media player", "វីអិលស៊ី"),
    "obs": ("obs", "obs studio", "អូប៊ីអេស"),
    "zoom": ("zoom", "zoom workplace", "ហ្ស៊ូម"),
    "discord": ("discord", "ឌីស្កដ", "ឌីសខដ"),
    "messenger": ("messenger", "ម៉េសសេនជឺ", "ម៉េសេនជ័រ"),
    "whatsapp": ("whatsapp", "វ៉ាត់ស្អាប់", "វ៉ាតអាប់"),
    "paint": ("paint", "mspaint", "ផេន", "គូររូប"),
    "cmd": ("cmd", "command prompt", "ខមិនប្រម"),
    "powershell": ("powershell", "windows powershell", "ផៅវើសែល"),
    "terminal": ("terminal", "windows terminal", "ធើមីណល"),
    "photos": ("photos", "microsoft photos", "រូបភាព"),
    "camera": ("camera", "កាមេរ៉ា"),
    "snipping tool": ("snipping tool", "snip", "ស្ក្រីនសត"),
}

_BUILTIN_FALLBACK_ENTRIES: Tuple[Dict[str, Any], ...] = (
    {"canonical": "settings", "name": "Settings", "uri": "ms-settings:", "source": "builtin"},
    {"canonical": "calculator", "name": "Calculator", "exe_path": "calc.exe", "source": "builtin"},
    {"canonical": "notepad", "name": "Notepad", "exe_path": "notepad.exe", "source": "builtin"},
    {"canonical": "explorer", "name": "File Explorer", "exe_path": "explorer.exe", "source": "builtin"},
    {"canonical": "paint", "name": "Paint", "exe_path": "mspaint.exe", "source": "builtin"},
    {"canonical": "cmd", "name": "Command Prompt", "exe_path": "cmd.exe", "source": "builtin"},
    {"canonical": "powershell", "name": "Windows PowerShell", "exe_path": "powershell.exe", "source": "builtin"},
)

_CLEAN_VER_RE = re.compile(r"\b(?:v?\d+(?:\.\d+)+|x64|x86|64-bit|32-bit)\b", re.IGNORECASE)
_SPACE_PUNCT_RE = re.compile(r"[\s\-_.:,;!?/\\()\[\]{}\"']+")


_APP_PARAM_KEYS: Tuple[str, ...] = (
    "app_key",
    "app_name",
    "app",
    "name",
    "target",
    "program",
    "application",
    "query",
)

_OPEN_CMD_PREFIX_RE = re.compile(
    r"^(?:(?:សូម|ជួយ|អាច|មេត្តា)\s*)*(?:ចូលទៅកាន់|ចូលកម្មវិធី|បើកកម្មវិធី|ចូលទៅ|បើក|ចូល|(?:please\s+|can\s+you\s+|could\s+you\s+)*(?:open|launch|start|run)(?:\s+the)?(?:\s+(?:app|application|program))?(?=\s|$))",
    re.IGNORECASE,
)
_CLOSE_CMD_PREFIX_RE = re.compile(
    r"^(?:(?:សូម|ជួយ|អាច|មេត្តា)\s*)*(?:បិទកម្មវិធី|បិទ|(?:please\s+|can\s+you\s+)*(?:close|quit|exit)(?:\s+the)?(?:\s+(?:app|application|program))?(?=\s|$))",
    re.IGNORECASE,
)
_KH_LEADING_FILLER_RE = re.compile(
    r"^(?:កម្មវិធី|ប្រូក្រាម|app|application|program|ឱ្យខ្ញុំ|ឲ្យខ្ញុំ|ទៅ|មើល|នូវ|the|a|an)\b\s*|^(?:កម្មវិធី|ប្រូក្រាម)\s*",
    re.IGNORECASE,
)
_TRAILING_FILLER_RE = re.compile(
    r"(?:\s*(?:ផង|មើល|ទៅ|ឱ្យខ្ញុំ|ឲ្យខ្ញុំ|ឱ្យផង|ឲ្យផង|លើកុំព្យូទ័រ|លើម៉ាស៊ីន|ម៉ោ|មក|ណា|ហ្នឹង|ដែរ|បន្តិច|ភ្លាម|កម្មវិធី)|\s+\b(?:please|now|for me|thanks|thank you|app|application|program)\b)+[\s.!?,។៕៖\"']*$",
    re.IGNORECASE,
)
_MULTISTEP_HINT_RE = re.compile(
    r"(?:រួច|ហើយ|ស្វែងរក|សរសេរ|បង្កើត|ផ្ញើសារ|search|create|write|send\s+message|and\s+then)",
    re.IGNORECASE,
)


def extract_app_param(params: Optional[Dict[str, Any]]) -> str:
    """Reads app target uniformly across `app_key`, `app_name`, `app`, `name`, `target`, `program`, etc."""
    if not isinstance(params, dict):
        return ""
    for k in _APP_PARAM_KEYS:
        val = params.get(k)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _strip_polite_app_tokens(raw_tail: str) -> str:
    s = str(raw_tail or "").strip(" \t\r\n.,!?:;។៕\"'")
    for _ in range(4):
        prev = s
        s = _KH_LEADING_FILLER_RE.sub("", s).strip(" \t\r\n.,!?:;។៕\"'")
        s = _TRAILING_FILLER_RE.sub("", s).strip(" \t\r\n.,!?:;។៕\"'")
        if s == prev:
            break
    return s


def extract_app_from_command(text: str, allow_multistep: bool = False) -> Tuple[str, str]:
    """
    Deterministically extracts `(verb, app_name)` (`verb` in `'open' | 'close' | ''`) from
    Khmer/English transcripts like `'សូមបើក PowerPoint'`, `'បើកកម្មវិធី Word ផង'`, `'open Chrome'`, `'បិទ Notepad'`.
    Returns `('', '')` when the sentence is multi-step (unless `allow_multistep=True`) or unrelated.
    """
    clean = " ".join(str(text or "").strip().split())
    if not clean:
        return "", ""
    if not allow_multistep and _MULTISTEP_HINT_RE.search(clean):
        return "", ""

    m_open = _OPEN_CMD_PREFIX_RE.match(clean)
    if m_open:
        tail = clean[m_open.end():].strip()
        app = _strip_polite_app_tokens(tail)
        return "open", app

    m_close = _CLOSE_CMD_PREFIX_RE.match(clean)
    if m_close:
        tail = clean[m_close.end():].strip()
        app = _strip_polite_app_tokens(tail)
        return "close", app

    return "", ""


def normalize_app_token(text: str) -> str:
    s = str(text or "").strip().lower()
    s = _CLEAN_VER_RE.sub(" ", s)
    s = _SPACE_PUNCT_RE.sub(" ", s).strip()
    return s


def compact_app_token(text: str) -> str:
    return normalize_app_token(text).replace(" ", "")


def _is_junk_app_name(name: str, path_hint: str = "") -> bool:
    low = f" {name} {path_hint} ".lower()
    if any(tok in low for tok in _JUNK_APP_TOKENS):
        return True
    base = os.path.basename(path_hint).lower() if path_hint else ""
    if base.startswith(("unins", "setup", "update", "vcredist")):
        return True
    return False


def _load_custom_aliases_from_glossary(glossary_path: Optional[str] = None) -> Dict[str, List[str]]:
    """Parses optional `canonical = alias1, alias2` lines from `voice_glossary.txt`."""
    path = os.path.abspath(glossary_path or DEFAULT_GLOSSARY_PATH)
    out: Dict[str, List[str]] = {}
    if not os.path.isfile(path):
        return out
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                canon, rhs = s.split("=", 1)
                c_key = normalize_app_token(canon)
                if not c_key:
                    continue
                aliases = [a.strip() for a in rhs.split(",") if a.strip()]
                if aliases:
                    out.setdefault(c_key, []).extend(aliases)
    except Exception:
        pass
    return out


def build_alias_lookup(glossary_path: Optional[str] = None) -> Dict[str, str]:
    """Builds `{compact_normalized_alias: canonical_app_key}` lookup map."""
    lookup: Dict[str, str] = {}
    for canon, aliases in PHONETIC_APP_ALIASES.items():
        lookup[compact_app_token(canon)] = canon
        for al in aliases:
            cp = compact_app_token(al)
            if cp:
                lookup[cp] = canon
    for canon, aliases in _load_custom_aliases_from_glossary(glossary_path).items():
        for al in aliases:
            cp = compact_app_token(al)
            if cp:
                lookup[cp] = canon
    return lookup


def _infer_canonical_key(name: str, path_hint: str = "") -> str:
    low_n = compact_app_token(name)
    low_b = compact_app_token(os.path.splitext(os.path.basename(path_hint or ""))[0])
    for canon, aliases in PHONETIC_APP_ALIASES.items():
        c_comp = compact_app_token(canon)
        if low_n == c_comp or low_b == c_comp:
            return canon
        for al in aliases:
            ac = compact_app_token(al)
            if ac and (low_n == ac or low_b == ac):
                return canon
    # Partial checks for major suite names (keep Chrome PWAs out unless chrome.exe)
    if "telegram" in low_n or "telegram" in low_b:
        return "telegram"
    if low_n in ("chrome", "googlechrome") or low_b == "chrome":
        return "chrome"
    if "microsoftword" in low_n or low_b == "winword":
        return "word"
    if "microsoftexcel" in low_n or low_b == "excel":
        return "excel"
    if "microsoftpowerpoint" in low_n or low_b == "powerpnt":
        return "powerpoint"
    if "visualstudiocode" in low_n or low_b == "code":
        return "vscode"
    if "capcut" in low_n or "capcut" in low_b:
        return "capcut"
    return normalize_app_token(name)


def _scan_shortcuts() -> List[Dict[str, Any]]:
    if sys.platform != "win32":
        return []
    dirs: List[str] = []
    for raw in (
        r"%APPDATA%\Microsoft\Windows\Start Menu\Programs",
        r"%ProgramData%\Microsoft\Windows\Start Menu\Programs",
        r"%USERPROFILE%\Desktop",
        r"%PUBLIC%\Desktop",
    ):
        exp = os.path.expandvars(raw)
        if os.path.isdir(exp):
            dirs.append(exp)

    lnk_files: List[Tuple[str, str]] = []
    for d in dirs:
        try:
            for root, _subs, files in os.walk(d):
                for fn in files:
                    ext = os.path.splitext(fn)[1].lower()
                    if ext in (".lnk", ".url"):
                        full = os.path.join(root, fn)
                        stem = os.path.splitext(fn)[0].strip()
                        if stem and not _is_junk_app_name(stem, full):
                            lnk_files.append((stem, full))
        except Exception:
            continue

    # Batch-resolve .lnk targets quickly in 1 PowerShell call (no UI, safe JSON)
    target_map: Dict[str, str] = {}
    lnk_only = [p for _s, p in lnk_files if p.lower().endswith(".lnk")]
    if lnk_only:
        try:
            ps_script = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "$ws = New-Object -ComObject WScript.Shell; "
                "$in = [Console]::In.ReadToEnd() | ConvertFrom-Json; "
                "$out = @{}; "
                "foreach ($p in $in) { try { $sc = $ws.CreateShortcut($p); $out[$p] = $sc.TargetPath } catch {} }; "
                "$out | ConvertTo-Json -Compress"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
                input=json.dumps(lnk_only[:350], ensure_ascii=False),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=12,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                parsed = json.loads(proc.stdout.strip())
                if isinstance(parsed, dict):
                    target_map = {str(k): str(v) for k, v in parsed.items() if v}
        except Exception:
            target_map = {}

    results: List[Dict[str, Any]] = []
    for stem, full in lnk_files:
        tgt = str(target_map.get(full) or "").strip()
        if _is_junk_app_name(stem, tgt):
            continue
        exe_path = tgt if (tgt and tgt.lower().endswith(".exe") and os.path.isfile(tgt)) else ""
        results.append({
            "name": stem,
            "canonical": _infer_canonical_key(stem, exe_path or full),
            "exe_path": exe_path,
            "lnk_path": full,
            "app_id": "",
            "source": "shortcut",
        })
    return results


def _clean_reg_icon_path(raw_val: str) -> str:
    s = str(raw_val or "").strip()
    if not s:
        return ""
    if s.startswith('"') and '"' in s[1:]:
        s = s[1:s.index('"', 1)]
    elif "," in s:
        s = s.split(",", 1)[0]
    s = os.path.expandvars(s.strip().strip('"'))
    return s if (s.lower().endswith(".exe") and os.path.isfile(s)) else ""


def _scan_registry_apps() -> List[Dict[str, Any]]:
    if sys.platform != "win32":
        return []
    results: List[Dict[str, Any]] = []
    try:
        import winreg
    except Exception:
        return results

    # 1) App Paths
    app_paths_key = r"Software\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, app_paths_key) as root_k:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(root_k, i)
                        i += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root_k, sub) as sk:
                            val, _ = winreg.QueryValueEx(sk, "")
                        exe = os.path.expandvars(str(val or "").strip().strip('"'))
                        if exe and os.path.isfile(exe):
                            stem = os.path.splitext(sub)[0].strip()
                            if stem and not _is_junk_app_name(stem, exe):
                                results.append({
                                    "name": stem,
                                    "canonical": _infer_canonical_key(stem, exe),
                                    "exe_path": exe,
                                    "lnk_path": "",
                                    "app_id": "",
                                    "source": "registry_app_paths",
                                })
                    except OSError:
                        continue
        except OSError:
            continue

    # 2) Uninstall entries
    uninstall_roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, reg_path in uninstall_roots:
        try:
            with winreg.OpenKey(hive, reg_path) as uk:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(uk, i)
                        i += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(uk, sub) as item_k:
                            dname = ""
                            dicon = ""
                            inst_loc = ""
                            try:
                                dname = str(winreg.QueryValueEx(item_k, "DisplayName")[0] or "").strip()
                            except OSError:
                                continue
                            if not dname or _is_junk_app_name(dname):
                                continue
                            try:
                                dicon = str(winreg.QueryValueEx(item_k, "DisplayIcon")[0] or "")
                            except OSError:
                                pass
                            try:
                                inst_loc = os.path.expandvars(str(winreg.QueryValueEx(item_k, "InstallLocation")[0] or "").strip().strip('"'))
                            except OSError:
                                pass
                            exe = _clean_reg_icon_path(dicon)
                            if not exe and inst_loc and os.path.isdir(inst_loc):
                                # Check top-level matching exe cleanly
                                for fn in os.listdir(inst_loc):
                                    if fn.lower().endswith(".exe") and not _is_junk_app_name(fn, fn):
                                        cand = os.path.join(inst_loc, fn)
                                        if os.path.isfile(cand):
                                            exe = cand
                                            break
                            if exe and not _is_junk_app_name(dname, exe):
                                results.append({
                                    "name": dname,
                                    "canonical": _infer_canonical_key(dname, exe),
                                    "exe_path": exe,
                                    "lnk_path": "",
                                    "app_id": "",
                                    "source": "registry_uninstall",
                                })
                    except OSError:
                        continue
        except OSError:
            continue

    return results


def _scan_uwp_start_apps() -> List[Dict[str, Any]]:
    if sys.platform != "win32":
        return []
    results: List[Dict[str, Any]] = []
    try:
        ps_cmd = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Depth 2"
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return results
        raw = json.loads(proc.stdout.strip())
        items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
        for it in items:
            if not isinstance(it, dict):
                continue
            name = str(it.get("Name") or "").strip()
            app_id = str(it.get("AppID") or "").strip()
            if not name or not app_id or _is_junk_app_name(name):
                continue
            # Direct exe paths from Get-StartApps vs UWP AppUserModelID (`!` inside AppID)
            is_exe = app_id.lower().endswith(".exe") and os.path.isfile(os.path.expandvars(app_id))
            results.append({
                "name": name,
                "canonical": _infer_canonical_key(name, app_id),
                "exe_path": os.path.expandvars(app_id) if is_exe else "",
                "lnk_path": "",
                "app_id": app_id,
                "source": "uwp_startapps",
            })
    except Exception:
        pass
    return results


def _load_allowlist_entries(allowlist_path: Optional[str] = None) -> List[Dict[str, Any]]:
    path = allowlist_path or DEFAULT_ALLOWLIST_PATH
    out: List[Dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            for k, spec in data.items():
                if not isinstance(spec, dict):
                    continue
                label = str(spec.get("label") or k).strip()
                exe_found = ""
                for cmd in spec.get("commands") or []:
                    exp = os.path.expandvars(str(cmd or "").strip())
                    if os.path.isfile(exp):
                        exe_found = exp
                        break
                    hit = shutil.which(exp) or shutil.which(os.path.basename(exp))
                    if hit:
                        exe_found = hit
                        break
                out.append({
                    "name": label,
                    "canonical": normalize_app_token(k),
                    "exe_path": exe_found,
                    "lnk_path": "",
                    "app_id": "",
                    "uri": str(spec.get("uri_fallback") or "").strip(),
                    "window_keywords": list(spec.get("window_keywords") or []),
                    "source": "allowlist",
                })
    except Exception:
        pass
    for b in _BUILTIN_FALLBACK_ENTRIES:
        out.append({
            "name": b["name"],
            "canonical": b["canonical"],
            "exe_path": shutil.which(b["exe_path"]) or b.get("exe_path", "") if b.get("exe_path") else "",
            "lnk_path": "",
            "app_id": "",
            "uri": b.get("uri", ""),
            "source": "builtin",
        })
    return out


def _dedupe_catalog_entries(raw_entries: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    source_rank = {
        "allowlist": 5,
        "shortcut": 4,
        "registry_app_paths": 3,
        "uwp_startapps": 2,
        "registry_uninstall": 2,
        "builtin": 1,
    }
    merged: Dict[str, Dict[str, Any]] = {}
    for entry in raw_entries:
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        canon = str(entry.get("canonical") or _infer_canonical_key(name)).strip()
        exe = str(entry.get("exe_path") or "").strip()
        lnk = str(entry.get("lnk_path") or "").strip()
        app_id = str(entry.get("app_id") or "").strip()
        uri = str(entry.get("uri") or "").strip()
        if not any((exe, lnk, app_id, uri)):
            continue

        dedupe_key = f"{canon}|{compact_app_token(name)}"
        cur = merged.get(dedupe_key)
        new_rec = {
            "name": name,
            "canonical": canon,
            "exe_path": exe,
            "lnk_path": lnk,
            "app_id": app_id,
            "uri": uri,
            "window_keywords": list(entry.get("window_keywords") or []),
            "aliases": list(dict.fromkeys([name, canon, *PHONETIC_APP_ALIASES.get(canon, ())])),
            "source": str(entry.get("source") or "unknown"),
        }
        if cur is None:
            merged[dedupe_key] = new_rec
            continue
        # Merge missing paths and prefer higher-confidence source
        for fld in ("exe_path", "lnk_path", "app_id", "uri"):
            if not cur.get(fld) and new_rec.get(fld):
                cur[fld] = new_rec[fld]
        if new_rec.get("window_keywords") and not cur.get("window_keywords"):
            cur["window_keywords"] = new_rec["window_keywords"]
        if source_rank.get(new_rec["source"], 0) > source_rank.get(cur["source"], 0):
            cur["source"] = new_rec["source"]

    items = sorted(merged.values(), key=lambda x: (x["name"].lower(), x["canonical"]))
    return items


def scan_installed_apps(
    catalog_path: Optional[str] = None,
    allowlist_path: Optional[str] = None,
    include_system_scans: bool = True,
) -> Dict[str, Any]:
    """
    Scans Start Menu/Desktop `.lnk`, Windows Registry (`App Paths` + `Uninstall`),
    UWP `Get-StartApps`, and `apps_allowlist.json`, saving to `pc_agent/installed_apps.json`.
    """
    raw: List[Dict[str, Any]] = []
    raw.extend(_load_allowlist_entries(allowlist_path))
    if include_system_scans and sys.platform == "win32":
        raw.extend(_scan_shortcuts())
        raw.extend(_scan_registry_apps())
        raw.extend(_scan_uwp_start_apps())

    apps = _dedupe_catalog_entries(raw)
    payload: Dict[str, Any] = {
        "version": 1,
        "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scanned_ts": time.time(),
        "count": len(apps),
        "apps": apps,
    }
    target = os.path.abspath(catalog_path or DEFAULT_CATALOG_PATH)
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = f"{target}.tmp_{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
    except Exception:
        pass
    return payload


def load_installed_apps_catalog(
    catalog_path: Optional[str] = None,
    auto_scan_if_missing: bool = False,
) -> List[Dict[str, Any]]:
    target = os.path.abspath(catalog_path or DEFAULT_CATALOG_PATH)
    if os.path.isfile(target):
        try:
            with open(target, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("apps"), list):
                return [a for a in data["apps"] if isinstance(a, dict)]
        except Exception:
            pass
    if auto_scan_if_missing:
        res = scan_installed_apps(catalog_path=target)
        return list(res.get("apps") or [])
    return _dedupe_catalog_entries(_load_allowlist_entries())


def get_installed_apps_summary(
    catalog_path: Optional[str] = None,
    max_apps: int = 120,
) -> List[str]:
    """Returns compact unique installed app display names for Gemini prompt grounding & Telegram sync."""
    apps = load_installed_apps_catalog(catalog_path=catalog_path, auto_scan_if_missing=False)
    names: List[str] = []
    seen = set()
    # Put popular canonical apps first so they never get truncated
    priority_order = ("telegram", "chrome", "word", "excel", "powerpoint", "vscode", "capcut", "edge", "explorer", "calculator", "notepad")
    ordered = sorted(
        apps,
        key=lambda a: (
            0 if a.get("canonical") in priority_order else 1,
            priority_order.index(a["canonical"]) if a.get("canonical") in priority_order else 999,
            str(a.get("name") or "").lower(),
        ),
    )
    for app in ordered:
        nm = str(app.get("name") or "").strip()
        low = nm.lower()
        if nm and low not in seen:
            seen.add(low)
            names.append(nm)
            if len(names) >= max(10, int(max_apps)):
                break
    return names


def _score_candidate(q_norm: str, q_comp: str, entry: Dict[str, Any]) -> Tuple[float, str]:
    name = str(entry.get("name") or "")
    canon = str(entry.get("canonical") or "")
    n_norm = normalize_app_token(name)
    n_comp = compact_app_token(name)
    c_comp = compact_app_token(canon)

    if q_comp and (q_comp == n_comp or q_comp == c_comp):
        return 1.0, "exact"

    for al in entry.get("aliases") or []:
        al_comp = compact_app_token(al)
        if q_comp and al_comp == q_comp:
            return 0.98, "phonetic_alias"

    if q_comp and len(q_comp) >= 3:
        if n_comp.startswith(q_comp) or q_comp in n_comp:
            ratio = len(q_comp) / float(max(1, len(n_comp)))
            return min(0.95, 0.78 + 0.17 * ratio), "substring"
        if n_comp in q_comp and len(n_comp) >= 3:
            return 0.86, "query_contains"

    q_tokens = set(q_norm.split())
    n_tokens = set(n_norm.split())
    tok_overlap = (len(q_tokens & n_tokens) / float(max(1, len(q_tokens | n_tokens)))) if (q_tokens and n_tokens) else 0.0

    seq_name = difflib.SequenceMatcher(None, q_comp, n_comp).ratio() if (q_comp and n_comp) else 0.0
    best_alias_seq = 0.0
    for al in (entry.get("aliases") or [])[:15]:
        ac = compact_app_token(al)
        if ac:
            s = difflib.SequenceMatcher(None, q_comp, ac).ratio()
            if s > best_alias_seq:
                best_alias_seq = s

    score = max(seq_name, best_alias_seq, (0.55 * tok_overlap + 0.45 * seq_name))
    return round(score, 4), "fuzzy"


def resolve_installed_app(
    query: str,
    catalog: Optional[Sequence[Dict[str, Any]]] = None,
    running_windows: Optional[Sequence[str]] = None,
    glossary_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    5-stage Smart App Resolver:
      1) Exact catalog name / canonical alias
      2) Bilingual & phonetic mishearing alias (`ទាក់ទាំដ្រាម` -> `telegram`)
      3) Token & `difflib.SequenceMatcher` fuzzy match (case & version normalized)
      4) Running window title match
      5) Disambiguation returning `candidates` (2-3 names) instead of opening wrong app
    """
    raw_q = str(query or "").strip()
    if not raw_q:
        return {
            "ok": False,
            "match": None,
            "canonical": "",
            "score": 0.0,
            "match_type": "empty",
            "candidates": [],
            "ambiguous": False,
            "message_kh": "សូមបញ្ជាក់ឈ្មោះកម្មវិធីដែលត្រូវបើក (ឈ្មោះកម្មវិធីទទេ)។",
        }

    apps = list(catalog) if catalog is not None else load_installed_apps_catalog(auto_scan_if_missing=False)
    alias_map = build_alias_lookup(glossary_path=glossary_path)
    q_norm = normalize_app_token(raw_q)
    q_comp = compact_app_token(raw_q)

    # Check phonetic/alias map first -> promotes canonical matching entries cleanly
    mapped_canon = alias_map.get(q_comp) or alias_map.get(q_norm)
    if not mapped_canon:
        for al_comp, tgt in alias_map.items():
            if len(al_comp) >= 3 and al_comp in q_comp:
                mapped_canon = tgt
                break

    if mapped_canon:
        canon_hits = [a for a in apps if normalize_app_token(a.get("canonical") or "") == normalize_app_token(mapped_canon)]
        if canon_hits:
            # Prefer allowlist / shortcut / exe entry over bare builtin
            best = max(
                canon_hits,
                key=lambda e: (1 if e.get("exe_path") else 0, 1 if e.get("lnk_path") else 0, 1 if e.get("source") == "allowlist" else 0),
            )
            return {
                "ok": True,
                "match": best,
                "canonical": str(best.get("canonical") or mapped_canon),
                "score": 0.99,
                "match_type": "alias_canonical",
                "candidates": [best],
                "ambiguous": False,
                "message_kh": f"ស្គាល់កម្មវិធី៖ {best.get('name')}",
            }

    scored: List[Tuple[float, str, Dict[str, Any]]] = []
    for entry in apps:
        sc, mtype = _score_candidate(q_norm, q_comp, entry)
        if sc >= 0.45:
            scored.append((sc, mtype, entry))
    scored.sort(key=lambda item: (item[0], 1 if item[2].get("exe_path") else 0), reverse=True)

    # Check running window titles if no high-confidence catalog hit
    if (not scored or scored[0][0] < 0.72) and running_windows is not None:
        for wt in running_windows:
            w_str = str(wt or "").strip()
            if w_str and q_norm and q_norm in normalize_app_token(w_str):
                return {
                    "ok": True,
                    "match": {"name": w_str, "canonical": q_norm, "window_title": w_str, "source": "running_window"},
                    "canonical": q_norm,
                    "score": 0.85,
                    "match_type": "running_window",
                    "candidates": [],
                    "ambiguous": False,
                    "message_kh": f"រកឃើញបង្អួចកំពុងបើក៖ {w_str[:50]}",
                }

    if not scored:
        return {
            "ok": False,
            "match": None,
            "canonical": mapped_canon or q_norm,
            "score": 0.0,
            "match_type": "not_found",
            "candidates": [],
            "ambiguous": False,
            "message_kh": f"រកមិនឃើញកម្មវិធី «{raw_q}» ក្នុងបញ្ជីកម្មវិធីលើម៉ាស៊ីនទេ។",
        }

    top_score, top_type, top_entry = scored[0]
    distinct_cands: List[Dict[str, Any]] = []
    seen_cnames = set()
    for _sc, _mt, ent in scored:
        nm_low = str(ent.get("name") or "").lower()
        if nm_low not in seen_cnames:
            seen_cnames.add(nm_low)
            distinct_cands.append(ent)
            if len(distinct_cands) >= 3:
                break

    if top_score < 0.72:
        names_preview = ", ".join(str(c.get("name") or "") for c in distinct_cands)
        return {
            "ok": False,
            "match": None,
            "canonical": str(top_entry.get("canonical") or q_norm),
            "score": top_score,
            "match_type": "ambiguous_low",
            "candidates": distinct_cands,
            "ambiguous": True,
            "message_kh": f"មិនប្រាកដថាអ្នកចង់បើកកម្មវិធីមួយណា៖ {names_preview}?",
        }

    if len(scored) >= 2:
        sec_score, _st, sec_entry = scored[1]
        if str(sec_entry.get("name") or "").lower() != str(top_entry.get("name") or "").lower():
            if top_score < 0.88 and (top_score - sec_score) < 0.07:
                names_preview = ", ".join(str(c.get("name") or "") for c in distinct_cands)
                return {
                    "ok": False,
                    "match": None,
                    "canonical": str(top_entry.get("canonical") or q_norm),
                    "score": top_score,
                    "match_type": "ambiguous_tie",
                    "candidates": distinct_cands,
                    "ambiguous": True,
                    "message_kh": f"មានកម្មវិធីស្រដៀងគ្នាច្រើន៖ {names_preview} — តើអ្នកចង់បើកមួយណា?",
                }

    return {
        "ok": True,
        "match": top_entry,
        "canonical": str(top_entry.get("canonical") or q_norm),
        "score": top_score,
        "match_type": top_type,
        "candidates": distinct_cands,
        "ambiguous": False,
        "message_kh": f"ស្គាល់កម្មវិធី៖ {top_entry.get('name')}",
    }


def is_safe_verified_shortcut(lnk_path: str) -> bool:
    """Allows `.lnk` execution ONLY inside Start Menu or Desktop folders."""
    raw = str(lnk_path or "").strip()
    if not raw or not raw.lower().endswith(".lnk") or not os.path.isfile(raw):
        return False
    real = os.path.realpath(os.path.abspath(raw))
    allowed_roots = []
    for base_env in (
        r"%APPDATA%\Microsoft\Windows\Start Menu\Programs",
        r"%ProgramData%\Microsoft\Windows\Start Menu\Programs",
        r"%USERPROFILE%\Desktop",
        r"%PUBLIC%\Desktop",
    ):
        exp = os.path.expandvars(base_env)
        if exp and "%" not in exp:
            allowed_roots.append(os.path.realpath(os.path.abspath(exp)))
    for root in allowed_roots:
        try:
            if os.path.commonpath([real, root]) == root:
                return True
        except ValueError:
            continue
    return False


def launch_catalog_entry(
    entry: Dict[str, Any],
    dry_run: bool = False,
    popen_fn: Callable[..., Any] = subprocess.Popen,
) -> Dict[str, Any]:
    """
    Launches ONLY verified catalog entries (`exe_path`, `app_id`, `lnk_path`, or safe `uri`)
    using safe argument lists (`shell=False`) — NEVER passes arbitrary user strings to shell.
    """
    if not isinstance(entry, dict):
        return {"ok": False, "mode": "invalid", "result": "គ្មានទិន្នន័យកម្មវិធី"}
    label = str(entry.get("name") or entry.get("canonical") or "App").strip()
    exe_path = str(entry.get("exe_path") or "").strip()
    app_id = str(entry.get("app_id") or "").strip()
    lnk_path = str(entry.get("lnk_path") or "").strip()
    uri = str(entry.get("uri") or "").strip()

    if exe_path:
        resolved_exe = exe_path if os.path.isfile(exe_path) else (shutil.which(exe_path) or "")
        if resolved_exe:
            if not dry_run:
                popen_fn([resolved_exe], shell=False)
            return {"ok": True, "mode": "catalog_exe", "exe": resolved_exe, "result": f"បានបើក {label}"}

    if app_id:
        safe_id = "".join(ch for ch in app_id if ch not in '<>"|&;`$()')
        if safe_id:
            if not dry_run:
                popen_fn(["explorer.exe", f"shell:AppsFolder\\{safe_id}"], shell=False)
            return {"ok": True, "mode": "catalog_uwp", "app_id": safe_id, "result": f"បានបើក {label}"}

    if lnk_path and is_safe_verified_shortcut(lnk_path):
        if not dry_run and hasattr(os, "startfile"):
            os.startfile(lnk_path)  # type: ignore[attr-defined]
        return {"ok": True, "mode": "catalog_lnk", "lnk": lnk_path, "result": f"បានបើក {label}"}

    if uri and uri.lower().startswith(("ms-settings:", "tg://")):
        if not dry_run and hasattr(os, "startfile"):
            os.startfile(uri)  # type: ignore[attr-defined]
        return {"ok": True, "mode": "catalog_uri", "result": f"បានបើក {label}"}

    return {"ok": False, "mode": "not_launchable", "result": f"មិនអាចបើកកម្មវិធី {label} បានទេ"}


def is_protected_system_process(proc_name: str) -> bool:
    return os.path.basename(str(proc_name or "")).strip().lower() in _PROTECTED_SYSTEM_PROCS


if __name__ == "__main__":
    res = scan_installed_apps(include_system_scans=True)
    print(f"Indexed {res.get('count', 0)} installed Windows apps -> {DEFAULT_CATALOG_PATH}")
    sample = get_installed_apps_summary(max_apps=25)
    print("Top apps:", ", ".join(sample))

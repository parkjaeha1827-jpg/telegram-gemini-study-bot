"""
pc_agent/app_launcher.py - Windows App Auto-Discovery, Alias Mapping & Focus Launcher
====================================================================================
Discovers real Windows executable paths (`Program Files`, `LocalAppData`, `AppData`,
Registry `App Paths`, and `shutil.which`) for Khmer/English app commands and focuses
already-open windows cleanly via `pygetwindow` before launching a new instance.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional


APP_ALIASES: Dict[str, str] = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "ក្រូម": "chrome",
    "ហ្គូហ្គលក្រូម": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "msedge": "edge",
    "word": "word",
    "ms word": "word",
    "microsoft word": "word",
    "winword": "word",
    "វើដ": "word",
    "excel": "excel",
    "ms excel": "excel",
    "microsoft excel": "excel",
    "អ៊ិចសែល": "excel",
    "អុិចសែល": "excel",
    "powerpoint": "powerpoint",
    "ms powerpoint": "powerpoint",
    "microsoft powerpoint": "powerpoint",
    "powerpnt": "powerpoint",
    "ppt": "powerpoint",
    "ផៅវើភ័ញ": "powerpoint",
    "ផៅវើផញ": "powerpoint",
    "telegram": "telegram",
    "telegram desktop": "telegram",
    "តេលេក្រាម": "telegram",
    "តេឡេក្រាម": "telegram",
    "notepad": "notepad",
    "ណូតផែដ": "notepad",
    "calculator": "calculator",
    "calc": "calculator",
    "ម៉ាស៊ីនគិតលេខ": "calculator",
    "explorer": "explorer",
    "file explorer": "explorer",
    "this pc": "explorer",
    "vscode": "vscode",
    "vs code": "vscode",
    "visual studio code": "vscode",
    "កូដ": "vscode",
}

_DEFAULT_WINDOW_KEYWORDS: Dict[str, List[str]] = {
    "chrome": ["google chrome", "chrome"],
    "edge": ["microsoft edge", "edge"],
    "word": ["word", ".docx", ".doc"],
    "excel": ["excel", ".xlsx", ".xls"],
    "powerpoint": ["powerpoint", ".pptx", ".ppt"],
    "telegram": ["telegram"],
    "notepad": ["notepad"],
    "calculator": ["calculator"],
    "explorer": ["file explorer"],
    "vscode": ["visual studio code"],
}

_REG_EXE_NAMES: Dict[str, List[str]] = {
    "chrome": ["chrome.exe"],
    "edge": ["msedge.exe"],
    "word": ["WINWORD.EXE", "winword.exe"],
    "excel": ["EXCEL.EXE", "excel.exe"],
    "powerpoint": ["POWERPNT.EXE", "powerpnt.exe"],
    "telegram": ["Telegram.exe"],
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "vscode": ["Code.exe", "code.cmd"],
}


def load_apps_allowlist(json_path: Optional[str] = None) -> Dict[str, Any]:
    path = json_path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "apps_allowlist.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_app_key(raw_name: str) -> str:
    """Maps Khmer or English app names/aliases (`វើដ`, `អ៊ិចសែល`, `ក្រូម`, `តេលេក្រាម`) to canonical allowlist keys."""
    clean = " ".join(str(raw_name or "").strip().lower().split())
    if not clean:
        return ""
    if clean in APP_ALIASES:
        return APP_ALIASES[clean]
    for alias, target in APP_ALIASES.items():
        if alias in clean:
            return target
    return clean


def _lookup_registry_app_path(exe_name: str) -> Optional[str]:
    if sys.platform != "win32":
        return None
    try:
        import winreg
        subkey = f"Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\{exe_name}"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, subkey) as k:
                    val, _ = winreg.QueryValueEx(k, "")
                    if val:
                        cleaned = os.path.expandvars(str(val).strip().strip('"'))
                        if os.path.isfile(cleaned):
                            return cleaned
            except OSError:
                continue
    except Exception:
        pass
    return None


def _expand_win_path(raw: str) -> str:
    expanded = os.path.expandvars(str(raw or "").strip())
    # Expand common Windows env vars manually if process env omits them in tests
    for var_name in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData", "AppData", "USERPROFILE"):
        token = f"%{var_name}%"
        if token.lower() in expanded.lower() and os.environ.get(var_name):
            idx = expanded.lower().index(token.lower())
            expanded = expanded[:idx] + os.environ[var_name] + expanded[idx + len(token):]
    return expanded


def discover_app_executable(
    app_key: str,
    allowlist: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """
    Auto-discovers real executable path across allowlist candidates, `Program Files`,
    `LocalAppData`, `AppData`, Windows Registry `App Paths`, and `shutil.which`.
    """
    canon = resolve_app_key(app_key)
    allow = allowlist if allowlist is not None else load_apps_allowlist()
    entry = allow.get(canon) if isinstance(allow, dict) else None

    candidates: List[str] = []
    if isinstance(entry, dict):
        candidates.extend(str(c) for c in (entry.get("commands") or []) if c)
    candidates.extend(_REG_EXE_NAMES.get(canon, []))

    for cand in candidates:
        expanded = _expand_win_path(cand)
        if os.path.isfile(expanded):
            return expanded
        found = shutil.which(expanded) or shutil.which(os.path.basename(expanded))
        if found:
            return found

    for exe in _REG_EXE_NAMES.get(canon, []):
        reg_hit = _lookup_registry_app_path(exe)
        if reg_hit:
            return reg_hit

    return None


def focus_existing_window(
    app_key: str,
    pygetwindow_mod: Any = None,
    allowlist: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Restores and activates an existing window matching `app_key` via `pygetwindow`."""
    canon = resolve_app_key(app_key)
    allow = allowlist if allowlist is not None else load_apps_allowlist()
    entry = allow.get(canon) if isinstance(allow, dict) else None
    keywords = (
        list(entry.get("window_keywords") or [])
        if isinstance(entry, dict) and entry.get("window_keywords")
        else list(_DEFAULT_WINDOW_KEYWORDS.get(canon, [canon]))
    )
    if not keywords:
        return None

    if pygetwindow_mod is None:
        try:
            import pygetwindow as pygetwindow_mod  # type: ignore
        except Exception:
            return None

    try:
        windows = pygetwindow_mod.getAllWindows()
    except Exception:
        return None

    for win in windows:
        title = str(getattr(win, "title", "") or "").strip()
        if not title:
            continue
        low_title = title.lower()
        if any(kw.lower() in low_title for kw in keywords):
            try:
                if getattr(win, "isMinimized", False):
                    win.restore()
                win.activate()
                time.sleep(0.35)
                return title
            except Exception:
                continue
    return None


def focus_or_launch_app(
    app_name_or_key: str,
    wait_sec: float = 1.0,
    pygetwindow_mod: Any = None,
    allowlist: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Focuses an open window for `app_name_or_key` if present, otherwise auto-discovers
    the Windows executable (or Telegram `tg://` URI fallback) and launches it cleanly.
    """
    canon = resolve_app_key(app_name_or_key)
    allow = allowlist if allowlist is not None else load_apps_allowlist()
    entry = allow.get(canon) if isinstance(allow, dict) else None
    if not entry and canon not in _REG_EXE_NAMES:
        return {"ok": False, "app_key": canon, "mode": "denied", "result": f"កម្មវិធី `{app_name_or_key}` មិនស្ថិតក្នុង apps_allowlist.json ទេ"}

    label = str((entry or {}).get("label") or canon)
    focused_title = focus_existing_window(canon, pygetwindow_mod=pygetwindow_mod, allowlist=allow)
    if focused_title:
        return {
            "ok": True,
            "app_key": canon,
            "mode": "focused",
            "result": f"បានទាញផ្ទាំង {label} ({focused_title[:50]}) មកខាងមុខ",
        }

    exe_path = discover_app_executable(canon, allowlist=allow)
    if exe_path:
        subprocess.Popen([exe_path], shell=False)
        if wait_sec > 0:
            time.sleep(min(4.0, float(wait_sec)))
        return {"ok": True, "app_key": canon, "mode": "launched", "exe": exe_path, "result": f"បានបើក {label}"}

    uri_fb = str((entry or {}).get("uri_fallback") or "").strip()
    if uri_fb and hasattr(os, "startfile"):
        try:
            os.startfile(uri_fb)  # type: ignore[attr-defined]
            if wait_sec > 0:
                time.sleep(min(4.0, float(wait_sec)))
            return {"ok": True, "app_key": canon, "mode": "uri_launched", "result": f"បានបើក {label} ({uri_fb})"}
        except Exception:
            pass

    return {"ok": False, "app_key": canon, "mode": "not_found", "result": f"រកមិនឃើញកម្មវិធី {label} លើកុំព្យូទ័រនេះ"}

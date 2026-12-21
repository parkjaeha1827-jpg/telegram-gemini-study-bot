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
from typing import Any, Dict, List, Optional, Sequence

try:
    import app_catalog as _ac  # type: ignore
except Exception:
    _ac = None  # type: ignore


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
    """Maps Khmer/English app names & phonetic mishearings (`ទាក់ទាំដ្រាម`, `វើដ`, `អ៊ិចសែល`, `ក្រូម`) to canonical keys."""
    clean = " ".join(str(raw_name or "").strip().lower().split())
    if not clean:
        return ""
    if clean in APP_ALIASES:
        return APP_ALIASES[clean]
    if _ac is not None:
        al_map = _ac.build_alias_lookup()
        comp = _ac.compact_app_token(clean)
        if comp in al_map:
            return al_map[comp]
        for al_comp, target in al_map.items():
            if len(al_comp) >= 3 and al_comp in comp:
                return target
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


def _sanitize_search_app_name(raw_name: str) -> str:
    clean = " ".join(str(raw_name or "").strip().split())
    clean = "".join(ch for ch in clean if ch not in '<>"|&;`$()\\/*?:' and ord(ch) >= 32)
    return clean[:60].strip()


def open_via_windows_search(
    app_name: str,
    wait_sec: float = 0.8,
    pyautogui_mod: Any = None,
    type_fn: Any = None,
    sleep_fn: Any = None,
) -> Dict[str, Any]:
    """
    Launches any desktop application via Windows Start Search (`Win` -> paste name -> `0.6s` -> `Enter`),
    enabling CapCut, Canva, Photoshop, Discord, VLC, etc. without needing hardcoded paths.
    """
    clean_name = _sanitize_search_app_name(app_name)
    if not clean_name:
        return {"ok": False, "app_key": "", "mode": "invalid_name", "result": "ឈ្មោះកម្មវិធីមិនត្រឹមត្រូវ"}

    sleep = sleep_fn or time.sleep
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore

    typer = type_fn
    if typer is None:
        try:
            import desktop_agent as _da
            typer = _da.type_unicode_text
        except Exception:
            typer = None

    gui.press("win")
    sleep(0.35)
    if typer is not None:
        typer(clean_name, press_enter=False)
    elif hasattr(gui, "write"):
        gui.write(clean_name, interval=0.02)
    sleep(0.6)
    gui.press("enter")
    if wait_sec and float(wait_sec) > 0:
        sleep(min(4.0, float(wait_sec)))

    return {
        "ok": True,
        "app_key": clean_name.lower(),
        "mode": "windows_search",
        "result": f"បានបើកកម្មវិធី `{clean_name}` តាម Windows Search",
    }


def focus_or_launch_app(
    app_name_or_key: str,
    wait_sec: float = 1.0,
    pygetwindow_mod: Any = None,
    allowlist: Optional[Dict[str, Any]] = None,
    pyautogui_mod: Any = None,
    type_fn: Any = None,
    sleep_fn: Any = None,
    catalog: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Focuses an open window for `app_name_or_key` if present, otherwise resolves against the
    full installed Windows App Catalog (`app_catalog.py`), launches safely (`shell=False`),
    asks disambiguation on low/tied matches, or falls back cleanly to Windows Search.
    """
    raw_req = str(app_name_or_key or "").strip()
    if not raw_req:
        return {"ok": False, "app_key": "", "mode": "empty", "result": "សូមបញ្ជាក់ឈ្មោះកម្មវិធីដែលត្រូវបើក។"}

    canon = resolve_app_key(raw_req)
    allow = allowlist if allowlist is not None else load_apps_allowlist()
    entry = allow.get(canon) if isinstance(allow, dict) else None
    label = str((entry or {}).get("label") or raw_req or canon).strip()

    focused_title = focus_existing_window(canon, pygetwindow_mod=pygetwindow_mod, allowlist=allow)
    if focused_title:
        return {
            "ok": True,
            "app_key": canon,
            "mode": "focused",
            "result": f"បានទាញផ្ទាំង {label} ({focused_title[:50]}) មកខាងមុខ",
        }

    # Resolve across full installed Windows App Catalog (unless unit test passed explicit empty allowlist={})
    cat_entries: Optional[Sequence[Dict[str, Any]]] = catalog
    if cat_entries is None and _ac is not None and not (allowlist is not None and len(allowlist) == 0):
        cat_entries = _ac.load_installed_apps_catalog(auto_scan_if_missing=False)

    if _ac is not None and cat_entries:
        cat_res = _ac.resolve_installed_app(raw_req, catalog=cat_entries)
        if cat_res.get("ambiguous") and cat_res.get("candidates"):
            cands = [str(c.get("name") or "") for c in cat_res["candidates"] if c.get("name")]
            return {
                "ok": False,
                "app_key": str(cat_res.get("canonical") or canon),
                "mode": "ambiguous",
                "candidates": cands,
                "result": str(cat_res.get("message_kh") or ""),
            }
        if cat_res.get("ok") and isinstance(cat_res.get("match"), dict):
            matched = cat_res["match"]
            m_canon = str(matched.get("canonical") or canon)
            m_label = str(matched.get("name") or label)
            focused_m = focus_existing_window(m_canon or m_label, pygetwindow_mod=pygetwindow_mod, allowlist=allow)
            if focused_m:
                return {
                    "ok": True,
                    "app_key": m_canon,
                    "mode": "focused",
                    "result": f"បានទាញផ្ទាំង {m_label} ({focused_m[:50]}) មកខាងមុខ",
                }
            launched = _ac.launch_catalog_entry(matched)
            if launched.get("ok"):
                if wait_sec > 0:
                    (sleep_fn or time.sleep)(min(4.0, float(wait_sec)))
                return {
                    "ok": True,
                    "app_key": m_canon,
                    "mode": str(launched.get("mode") or "catalog"),
                    "exe": launched.get("exe", ""),
                    "result": str(launched.get("result") or f"បានបើក {m_label}"),
                }

    if entry or canon in _REG_EXE_NAMES:
        exe_path = discover_app_executable(canon, allowlist=allow)
        if exe_path:
            subprocess.Popen([exe_path], shell=False)
            if wait_sec > 0:
                (sleep_fn or time.sleep)(min(4.0, float(wait_sec)))
            return {"ok": True, "app_key": canon, "mode": "launched", "exe": exe_path, "result": f"បានបើក {label}"}

        uri_fb = str((entry or {}).get("uri_fallback") or "").strip()
        if uri_fb and hasattr(os, "startfile"):
            try:
                os.startfile(uri_fb)  # type: ignore[attr-defined]
                if wait_sec > 0:
                    (sleep_fn or time.sleep)(min(4.0, float(wait_sec)))
                return {"ok": True, "app_key": canon, "mode": "uri_launched", "result": f"បានបើក {label} ({uri_fb})"}
            except Exception:
                pass
    else:
        safe_cmd = _sanitize_search_app_name(raw_req)
        if safe_cmd:
            direct_hit = shutil.which(safe_cmd) or shutil.which(f"{safe_cmd}.exe")
            if direct_hit:
                subprocess.Popen([direct_hit], shell=False)
                if wait_sec > 0:
                    (sleep_fn or time.sleep)(min(4.0, float(wait_sec)))
                return {"ok": True, "app_key": canon, "mode": "launched", "exe": direct_hit, "result": f"បានបើក {label}"}

    # Fallback: Windows Start Search works for ANY desktop app (CapCut, Canva, Photoshop, Discord, VLC, etc.)
    if _sanitize_search_app_name(raw_req or label):
        return open_via_windows_search(
            str(raw_req or label),
            wait_sec=max(0.5, float(wait_sec)),
            pyautogui_mod=pyautogui_mod,
            type_fn=type_fn,
            sleep_fn=sleep_fn,
        )

    return {"ok": False, "app_key": canon, "mode": "not_found", "result": f"រកមិនឃើញកម្មវិធី {label} លើកុំព្យូទ័រនេះ"}


def close_app_window(
    app_name_or_key: str,
    pygetwindow_mod: Any = None,
    allowlist: Optional[Dict[str, Any]] = None,
    catalog: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Gently closes matching application window(s) via `pygetwindow` (`win.close()`),
    strictly blocking protected Windows system processes.
    """
    raw_req = str(app_name_or_key or "").strip()
    if not raw_req:
        return {"ok": False, "result": "សូមបញ្ជាក់ឈ្មោះកម្មវិធីដែលត្រូវបិទ។"}

    canon = resolve_app_key(raw_req)
    if _ac is not None and _ac.is_protected_system_process(canon):
        return {"ok": False, "result": f"⛔ មិនអនុញ្ញាតឱ្យបិទដំណើរការប្រព័ន្ធ ({raw_req}) ឡើយ!"}

    allow = allowlist if allowlist is not None else load_apps_allowlist()
    entry = allow.get(canon) if isinstance(allow, dict) else None
    keywords: List[str] = []
    if isinstance(entry, dict) and entry.get("window_keywords"):
        keywords.extend(str(k) for k in entry["window_keywords"] if k)
    keywords.extend(_DEFAULT_WINDOW_KEYWORDS.get(canon, []))

    cat_entries = catalog
    if cat_entries is None and _ac is not None:
        cat_entries = _ac.load_installed_apps_catalog(auto_scan_if_missing=False)
    if _ac is not None and cat_entries:
        res = _ac.resolve_installed_app(raw_req, catalog=cat_entries)
        if res.get("ok") and isinstance(res.get("match"), dict):
            m = res["match"]
            if _ac.is_protected_system_process(str(m.get("exe_path") or "")):
                return {"ok": False, "result": f"⛔ មិនអនុញ្ញាតឱ្យបិទដំណើរការប្រព័ន្ធ ({m.get('name')}) ឡើយ!"}
            if m.get("name"):
                keywords.append(str(m["name"]))
            for wk in m.get("window_keywords") or []:
                keywords.append(str(wk))

    keywords.extend([canon, raw_req])
    clean_kws = list(dict.fromkeys(k.strip().lower() for k in keywords if k and k.strip()))

    if pygetwindow_mod is None:
        try:
            import pygetwindow as pygetwindow_mod  # type: ignore
        except Exception:
            return {"ok": False, "result": "មិនអាចផ្ទុក pygetwindow ដើម្បីបិទបង្អួចបានទេ"}

    closed_titles: List[str] = []
    try:
        for win in pygetwindow_mod.getAllWindows():
            title = str(getattr(win, "title", "") or "").strip()
            if not title:
                continue
            low_t = title.lower()
            if any(kw in low_t for kw in clean_kws):
                try:
                    win.close()
                    closed_titles.append(title[:50])
                except Exception:
                    continue
    except Exception as exc:
        return {"ok": False, "result": f"បរាជ័យក្នុងការបិទកម្មវិធី៖ {type(exc).__name__}"}

    if closed_titles:
        return {"ok": True, "closed": closed_titles, "result": f"បានបិទផ្ទាំង៖ {', '.join(closed_titles[:3])}"}
    return {"ok": False, "result": f"មិនឃើញបង្អួចកម្មវិធី «{raw_req}» កំពុងបើកលើអេក្រង់ទេ"}


def _window_op(
    op_name: str,
    app_name_or_key: str = "",
    pygetwindow_mod: Any = None,
    allowlist: Optional[Dict[str, Any]] = None,
    catalog: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Shared safe window helper for `minimize_app`, `maximize_app`, and `close_active_window`."""
    gw = pygetwindow_mod
    if gw is None:
        try:
            import pygetwindow as gw  # type: ignore
        except Exception:
            return {"ok": False, "result": "មិនអាចផ្ទុក pygetwindow ដើម្បីគ្រប់គ្រងបង្អួចបានទេ"}

    raw_req = str(app_name_or_key or "").strip()
    targets = []
    try:
        if raw_req:
            canon = resolve_app_key(raw_req)
            if op_name == "close" and _ac is not None and _ac.is_protected_system_process(canon):
                return {"ok": False, "result": f"⛔ មិនអនុញ្ញាតឱ្យបិទដំណើរការប្រព័ន្ធ ({raw_req}) ឡើយ!"}
            allow = allowlist if allowlist is not None else load_apps_allowlist()
            entry = allow.get(canon) if isinstance(allow, dict) else None
            kws: List[str] = []
            if isinstance(entry, dict) and entry.get("window_keywords"):
                kws.extend(str(k) for k in entry["window_keywords"] if k)
            kws.extend(_DEFAULT_WINDOW_KEYWORDS.get(canon, []))
            kws.extend([canon, raw_req])
            clean_kws = list(dict.fromkeys(k.strip().lower() for k in kws if k and k.strip()))
            for win in gw.getAllWindows():
                title = str(getattr(win, "title", "") or "").strip()
                if title and any(kw in title.lower() for kw in clean_kws):
                    targets.append(win)
        else:
            aw = gw.getActiveWindow() if hasattr(gw, "getActiveWindow") else None
            if aw is not None:
                targets.append(aw)
    except Exception as exc:
        return {"ok": False, "result": f"បរាជ័យក្នុងការស្វែងរកបង្អួច៖ {type(exc).__name__}"}

    if not targets:
        return {"ok": False, "result": f"មិនឃើញបង្អួច{' «' + raw_req + '»' if raw_req else ''} កំពុងសកម្មទេ"}

    done_titles: List[str] = []
    for win in targets[:3]:
        title = str(getattr(win, "title", "") or "").strip()
        try:
            if op_name == "minimize" and hasattr(win, "minimize"):
                win.minimize()
            elif op_name == "maximize" and hasattr(win, "maximize"):
                win.maximize()
            elif op_name == "close" and hasattr(win, "close"):
                if _ac is not None and _ac.is_protected_system_process(title):
                    continue
                win.close()
            done_titles.append(title[:50] or (raw_req or "Window"))
        except Exception:
            continue

    if not done_titles:
        return {"ok": False, "result": f"មិនអាច{op_name}បង្អួចបានទេ"}
    verb_kh = {"minimize": "បង្រួម", "maximize": "ពង្រីក", "close": "បិទ"}.get(op_name, op_name)
    return {"ok": True, "result": f"បាន{verb_kh}បង្អួច៖ {', '.join(done_titles)}"}


def minimize_app_window(app_name_or_key: str = "", **kw: Any) -> Dict[str, Any]:
    return _window_op("minimize", app_name_or_key, **kw)


def maximize_app_window(app_name_or_key: str = "", **kw: Any) -> Dict[str, Any]:
    return _window_op("maximize", app_name_or_key, **kw)


def close_active_window(**kw: Any) -> Dict[str, Any]:
    return _window_op("close", "", **kw)


def close_tab_shortcut(pyautogui_mod: Any = None) -> Dict[str, Any]:
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore
    gui.hotkey("ctrl", "w")
    return {"ok": True, "result": "បានបិទ Tab បច្ចុប្បន្ន (Ctrl+W)"}

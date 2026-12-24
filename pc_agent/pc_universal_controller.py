"""
pc_agent/pc_universal_controller.py - Universal Windows PC & All-Apps Controller
================================================================================
Provides safe, fast 3-Tier control across ALL Windows applications:
  - Auto-Discovery (`~60s` RAM cache): Start Menu `.lnk` (user + common), Desktop `.lnk`,
    Registry `App Paths`, and running visible windows (`win32gui.EnumWindows`)
  - Tier 1: Office COM Fast Path (`word`, `excel`, `powerpoint` -> `office_bridge` / `live_office`)
  - Tier 2: Instant OS & Window Actions (zero screenshot): open/focus/close/snap apps,
            URLs/web search, allowed-dir file ops, volume/media, screenshot, UTF-16LE
            `CF_UNICODETEXT` clipboard, system info (CPU/RAM/Disk/Battery), safe shell
            (strictly blacklisted + mandatory confirmation bar before running)
  - Tier 3: Universal GUI Vision Loop (`max_steps = 12`, window screenshot <= 1280px,
            Gemini REST JSON `thinking_budget=0`, Khmer-safe `type_human_unicode`,
            instant `TaskAbortedError` stop, immediate `ask_user` on password/2FA/CAPTCHA/UAC)
"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import webbrowser
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    import app_catalog as _ac
    import app_launcher as _al
    import desktop_agent as _da
    import human_actions as _ha
except ImportError:
    from pc_agent import app_catalog as _ac  # type: ignore
    from pc_agent import app_launcher as _al  # type: ignore
    from pc_agent import desktop_agent as _da  # type: ignore
    from pc_agent import human_actions as _ha  # type: ignore


APP_CACHE_TTL_SEC = 60.0
TIER3_MAX_STEPS = 12
SHELL_TIMEOUT_SEC = 20

_APP_CACHE_LOCK = threading.Lock()
_APP_CACHE_DATA: List[Dict[str, str]] = []
_APP_CACHE_EXPIRES_AT: float = 0.0

# Hard-blocked destructive / security-bypass shell patterns (NEVER allowed even if confirmed!)
_DANGEROUS_SHELL_RE = re.compile(
    r"(?i)("
    r"\bformat\s+[a-z]:|\bdiskpart\b|\bbcdedit\b|\breg\s+delete\b|\bregedit\s+/s|"
    r"\brm\s+-rf\s+/|\brd\s+/s\s+/q\s+c:\\|\brmdir\s+/s\s+/q\s+c:\\|"
    r"remove-item\b[^\n]*(c:\\windows|c:\\program\s*files|\bc:\\\s*$|-recurse\s+-force\s+c:\\)|"
    r"\bmimikatz\b|\blsass\b|\bcredential\b|\bdump\s*password|\bsekurlsa\b|"
    r"\bnet\s+user\b|\bnet\s+localgroup\s+administrators\b|\bshutdown\s+/s\s+/t\s+0|"
    r"\bbypass\s+uac|\bdisable-windowsdefender|\bset-mppreference[^\n]*disablerealtime|"
    r"\btakeown\s+/f\s+c:\\windows|\bicacls\s+c:\\windows"
    r")"
)

_SENSITIVE_SCREEN_RE = re.compile(
    r"(?i)(password|passcode|otp|2fa|two[- ]factor|verification code|captcha|"
    r"i am not a robot|recaptcha|hcaptcha|user account control|\buac\b|bank|credit card|"
    r"cvv|pin code|ពាក្យសម្ងាត់|លេខកូដ|ធនាគារ|ផ្ទៀងផ្ទាត់អត្តសញ្ញាណ)"
)

_URL_RE = re.compile(r"(https?://[^\s\"'<>]+)", re.IGNORECASE)
_SHELL_TRIGGER_RE = re.compile(
    r"(?i)(?:^|\s)(?:powershell|cmd|command|terminal|shell|run command|រត់ពាក្យបញ្ជា|ពាក្យបញ្ជា cmd|បញ្ជា powershell)\s*[:：]\s*(.+)$"
)


# ---------------------------------------------------------------------------
# App Auto-Discovery & 60s RAM Cache
# ---------------------------------------------------------------------------

def clear_app_cache() -> None:
    global _APP_CACHE_DATA, _APP_CACHE_EXPIRES_AT
    with _APP_CACHE_LOCK:
        _APP_CACHE_DATA = []
        _APP_CACHE_EXPIRES_AT = 0.0


def _scan_lnk_dirs() -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if sys.platform != "win32":
        return out
    roots = [
        os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%PROGRAMDATA%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%USERPROFILE%\Desktop"),
        os.path.expandvars(r"%PUBLIC%\Desktop"),
    ]
    seen_names: set[str] = set()
    for base in roots:
        if not base or not os.path.isdir(base):
            continue
        for cur_root, _dirs, files in os.walk(base):
            for fn in files:
                if not fn.lower().endswith(".lnk"):
                    continue
                stem = os.path.splitext(fn)[0].strip()
                low = stem.lower()
                if not stem or low in seen_names or "uninstall" in low:
                    continue
                seen_names.add(low)
                out.append({
                    "name": stem,
                    "path": os.path.join(cur_root, fn),
                    "source": "shortcut",
                })
    return out


def _scan_registry_app_paths() -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if sys.platform != "win32":
        return out
    try:
        import winreg  # type: ignore
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                key = winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths")
            except Exception:
                continue
            try:
                idx = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(key, idx)
                    except OSError:
                        break
                    idx += 1
                    try:
                        sk = winreg.OpenKey(key, sub_name)
                        val, _t = winreg.QueryValueEx(sk, "")
                        winreg.CloseKey(sk)
                        exe_p = str(val or "").strip().strip('"')
                        if exe_p:
                            out.append({
                                "name": os.path.splitext(sub_name)[0],
                                "path": exe_p,
                                "source": "registry",
                            })
                    except Exception:
                        continue
            finally:
                try:
                    winreg.CloseKey(key)
                except Exception:
                    pass
    except Exception:
        pass
    return out


def _scan_running_windows() -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if sys.platform != "win32":
        return out
    try:
        import win32gui  # type: ignore

        def _enum(hwnd: int, _extra: Any) -> bool:
            try:
                if win32gui.IsWindowVisible(hwnd):
                    title = str(win32gui.GetWindowText(hwnd) or "").strip()
                    if title:
                        out.append({"name": title, "path": "", "hwnd": str(hwnd), "source": "window"})
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_enum, None)
    except Exception:
        pass
    return out


def discover_windows_apps(
    refresh: bool = False,
    include_running: bool = True,
    scanner_override: Optional[Callable[[], List[Dict[str, str]]]] = None,
) -> List[Dict[str, str]]:
    """Returns discovered Windows apps & shortcuts cached in RAM for `~60s`."""
    global _APP_CACHE_DATA, _APP_CACHE_EXPIRES_AT
    now = time.monotonic()
    with _APP_CACHE_LOCK:
        if not refresh and _APP_CACHE_DATA and now < _APP_CACHE_EXPIRES_AT:
            return list(_APP_CACHE_DATA)

    if scanner_override is not None:
        items = list(scanner_override() or [])
    else:
        merged: List[Dict[str, str]] = []
        seen: set[str] = set()
        for entry in _scan_lnk_dirs() + _scan_registry_app_paths():
            k = str(entry.get("name") or "").strip().lower()
            if k and k not in seen:
                seen.add(k)
                merged.append(entry)
        try:
            for it in _ac.load_installed_apps_catalog() or []:
                if isinstance(it, dict):
                    nm = str(it.get("name") or "").strip()
                    if nm and nm.lower() not in seen:
                        seen.add(nm.lower())
                        merged.append({"name": nm, "path": str(it.get("path") or ""), "source": "catalog"})
        except Exception:
            pass
        if include_running:
            for win_it in _scan_running_windows():
                nm = str(win_it.get("name") or "").strip()
                if nm:
                    merged.append(win_it)
        items = merged

    with _APP_CACHE_LOCK:
        _APP_CACHE_DATA = list(items)
        _APP_CACHE_EXPIRES_AT = now + APP_CACHE_TTL_SEC
    return list(items)


def find_best_app_match(query: str, apps: Optional[Sequence[Dict[str, str]]] = None) -> Optional[Dict[str, str]]:
    q = str(query or "").strip().lower()
    if not q:
        return None
    pool = list(apps) if apps is not None else discover_windows_apps()
    for it in pool:
        if str(it.get("name") or "").strip().lower() == q:
            return it
    for it in pool:
        if q in str(it.get("name") or "").strip().lower():
            return it
    return None


# ---------------------------------------------------------------------------
# Safety Checks (Hard Blacklist + Mandatory Confirmations)
# ---------------------------------------------------------------------------

def is_dangerous_shell_command(cmd: str) -> Tuple[bool, str]:
    s = str(cmd or "").strip()
    if not s:
        return True, "Empty command"
    if _DANGEROUS_SHELL_RE.search(s):
        return True, "⛔ បញ្ជានេះអាចបំផ្លាញប្រព័ន្ធ ឬបំពានសុវត្ថិភាព — ត្រូវបានបដិសេធជាដាច់ខាត!"
    return False, ""


def is_sensitive_screen_text(text: str) -> bool:
    return bool(_SENSITIVE_SCREEN_RE.search(str(text or "")))


def is_path_in_allowed_dirs(target_path: str, allowed_dirs: Optional[Sequence[str]] = None) -> bool:
    try:
        return bool(_da.is_path_allowed(target_path, allowed_dirs=allowed_dirs))
    except Exception:
        return False


def get_system_info_summary() -> Dict[str, Any]:
    """Reads basic RAM / Disk / CPU / Battery status using stdlib (+ optional `psutil`)."""
    info: Dict[str, Any] = {"platform": sys.platform}
    try:
        du = shutil.disk_usage(os.path.expandvars("%USERPROFILE%") or ".")
        info["disk_total_gb"] = round(du.total / (1024 ** 3), 1)
        info["disk_free_gb"] = round(du.free / (1024 ** 3), 1)
    except Exception:
        pass
    try:
        import psutil  # type: ignore
        vm = psutil.virtual_memory()
        info["ram_percent"] = round(float(vm.percent), 1)
        info["ram_used_gb"] = round(float(vm.used) / (1024 ** 3), 1)
        info["ram_total_gb"] = round(float(vm.total) / (1024 ** 3), 1)
        info["cpu_percent"] = round(float(psutil.cpu_percent(interval=0.1)), 1)
        bat = psutil.sensors_battery()
        if bat is not None:
            info["battery_percent"] = int(round(bat.percent))
            info["battery_plugged"] = bool(bat.power_plugged)
    except Exception:
        info["cpu_count"] = os.cpu_count() or 0
    parts = []
    if "cpu_percent" in info:
        parts.append(f"CPU {info['cpu_percent']}%")
    elif "cpu_count" in info:
        parts.append(f"CPU {info['cpu_count']} cores")
    if "ram_percent" in info:
        parts.append(f"RAM {info['ram_used_gb']}/{info['ram_total_gb']} GB ({info['ram_percent']}%)")
    if "disk_free_gb" in info:
        parts.append(f"Disk ទំនេរ {info['disk_free_gb']}/{info['disk_total_gb']} GB")
    if "battery_percent" in info:
        plug = " (កំពុងសាក)" if info.get("battery_plugged") else ""
        parts.append(f"ថ្ម {info['battery_percent']}%{plug}")
    info["summary_kh"] = " | ".join(parts) if parts else "ប្រព័ន្ធដំណើរការធម្មតា"
    return info


# ---------------------------------------------------------------------------
# UTF-16LE Clipboard (`CF_UNICODETEXT` ONLY — Never `CF_TEXT`)
# ---------------------------------------------------------------------------

def set_clipboard_unicode(text: str) -> bool:
    """Writes UTF-16LE `CF_UNICODETEXT` cleanly to Windows clipboard."""
    s = unicodedata.normalize("NFC", str(text or ""))
    if sys.platform == "win32":
        try:
            import win32clipboard  # type: ignore
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, s)
            finally:
                win32clipboard.CloseClipboard()
            return True
        except Exception:
            pass
    try:
        import pyperclip  # type: ignore
        pyperclip.copy(s)
        return True
    except Exception:
        return False


def get_clipboard_unicode() -> str:
    """Reads UTF-16LE `CF_UNICODETEXT` from Windows clipboard."""
    if sys.platform == "win32":
        try:
            import win32clipboard  # type: ignore
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                    return unicodedata.normalize("NFC", str(win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT) or ""))
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass
    try:
        import pyperclip  # type: ignore
        return unicodedata.normalize("NFC", str(pyperclip.paste() or ""))
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 3-Tier Command Classifier (Deterministic Fast Routing)
# ---------------------------------------------------------------------------

def infer_is_pc_command(prompt: str) -> bool:
    low = unicodedata.normalize("NFC", str(prompt or "")).strip().lower()
    if not low:
        return False
    pc_kw = (
        "https://", "http://", "www.", "powershell:", "cmd:", "terminal:",
        "volume", "mute", "សំឡេង", "បិទសំឡេង", "បង្កើនសំឡេង", "បន្ថយសំឡេង",
        "screenshot", "ថតអេក្រង់", "minimize", "maximize", "snap ", "រៀបចំបង្អួច",
        "បង្រួម", "ពង្រីក", "cpu", "ram", "disk", "ថ្ម", "ព័ត៌មានម៉ាស៊ីន",
        "បង្កើតថត", "បង្កើត folder", "លុបឯកសារ", "លុប file", "delete file",
        "open chrome", "open edge", "open notepad", "open calculator", "open vscode",
        "open word", "open excel", "open powerpoint", "launch word", "launch excel", "launch powerpoint",
        "បើក chrome", "បើក edge", "បើក notepad", "បើក calculator", "បើក vs code",
        "បើក word", "បើក excel", "បើក powerpoint", "បើកកម្មវិធី word", "បើកកម្មវិធី excel", "បើកកម្មវិធី powerpoint",
        "បើកកម្មវិធី", "បើកវេបសាយ", "ស្វែងរក youtube", "play music", "pause",
    )
    # Do NOT hijack genuine writing commands into PC open_app!
    if any(w in low for w in ("សរសេរ", "វាយ", "តែងសេចក្ដី", "និពន្ធ", "អំពី", "write ", "type ", "essay", "story")):
        if not any(k in low for k in ("powershell:", "cmd:", "terminal:", "https://", "http://", "www.")):
            return False
    return any(k in low for k in pc_kw)


def classify_pc_command(prompt: str) -> Dict[str, Any]:
    """
    Deterministically classifies a general PC/app request into Tier 2 (OS/Window action)
    or Tier 3 (Universal GUI Vision Loop). Returns dict with `tier`, `action`, `params`,
    `needs_confirm`, `confirm_summary_kh`, `blocked`, `reason_kh`.
    """
    raw = unicodedata.normalize("NFC", str(prompt or "").strip())
    low = raw.lower()

    # 1) Explicit Shell / PowerShell (BLACKLIST + MANDATORY CONFIRM!)
    m_sh = _SHELL_TRIGGER_RE.search(raw)
    if m_sh:
        cmd_str = m_sh.group(1).strip()
        bad, bad_msg = is_dangerous_shell_command(cmd_str)
        if bad:
            return {"tier": 2, "action": "run_shell", "params": {"command": cmd_str}, "blocked": True, "needs_confirm": False, "reason_kh": bad_msg}
        return {
            "tier": 2,
            "action": "run_shell",
            "params": {"command": cmd_str},
            "blocked": False,
            "needs_confirm": True,
            "confirm_summary_kh": f"តើអ្នកយល់ព្រមរត់ពាក្យបញ្ជានេះទេ?\n{cmd_str[:180]}",
        }

    # 2) System info (CPU/RAM/Disk/Battery)
    if any(k in low for k in ("cpu", "ram", "disk", "battery", "ព័ត៌មានម៉ាស៊ីន", "ស្ថានភាពកុំព្យូទ័រ", "ថ្ម")):
        return {"tier": 2, "action": "system_info", "params": {}, "blocked": False, "needs_confirm": False}

    # 3) URL / Website / Search
    m_url = _URL_RE.search(raw)
    if m_url:
        return {"tier": 2, "action": "open_url", "params": {"url": m_url.group(1).rstrip(").,;\"'")}, "blocked": False, "needs_confirm": False}
    if any(k in low for k in ("youtube", "យូធូប")) and any(k in low for k in ("ស្វែងរក", "search", "រក", "បើក")):
        q = re.sub(r"(?i)(បើក|ស្វែងរក|search|រក|youtube|យូធូប|លើ|នៅលើ|chrome)", " ", raw).strip(" «»\"'")
        return {"tier": 2, "action": "web_search", "params": {"engine": "youtube", "query": q or raw}, "blocked": False, "needs_confirm": False}
    if any(k in low for k in ("ស្វែងរក google", "search google", "google search")):
        q = re.sub(r"(?i)(ស្វែងរក|search|google|លើ|chrome)", " ", raw).strip(" «»\"'")
        return {"tier": 2, "action": "web_search", "params": {"engine": "google", "query": q or raw}, "blocked": False, "needs_confirm": False}

    # 4) Volume & Media controls
    if any(k in low for k in ("mute", "បិទសំឡេង")):
        return {"tier": 2, "action": "volume_mute", "params": {}, "blocked": False, "needs_confirm": False}
    if any(k in low for k in ("volume up", "បង្កើនសំឡេង", "ឡើងសំឡេង")):
        return {"tier": 2, "action": "volume_up", "params": {}, "blocked": False, "needs_confirm": False}
    if any(k in low for k in ("volume down", "បន្ថយសំឡេង", "ចុះសំឡេង")):
        return {"tier": 2, "action": "volume_down", "params": {}, "blocked": False, "needs_confirm": False}
    if any(k in low for k in ("play/pause", "pause", "play music", "ផ្អាកចម្រៀង", "ចាក់ចម្រៀង")):
        return {"tier": 2, "action": "media_play_pause", "params": {}, "blocked": False, "needs_confirm": False}
    if any(k in low for k in ("next track", "next song", "បទបន្ទាប់")):
        return {"tier": 2, "action": "media_next", "params": {}, "blocked": False, "needs_confirm": False}

    # 5) Screenshot
    if any(k in low for k in ("screenshot", "ថតអេក្រង់")):
        return {"tier": 2, "action": "take_screenshot", "params": {}, "blocked": False, "needs_confirm": False}

    # 6) Window Management (Minimize / Maximize / Restore / Snap Left-Right-Center)
    if any(k in low for k in ("snap left", "ទៅខាងឆ្វេង", "ផ្នែកឆ្វេង")):
        return {"tier": 2, "action": "window_action", "params": {"op": "snap_left"}, "blocked": False, "needs_confirm": False}
    if any(k in low for k in ("snap right", "ទៅខាងស្ដាំ", "ទៅខាងស្តាំ", "ផ្នែកស្ដាំ")):
        return {"tier": 2, "action": "window_action", "params": {"op": "snap_right"}, "blocked": False, "needs_confirm": False}
    if any(k in low for k in ("snap center", "កណ្ដាលអេក្រង់", "កណ្តាលអេក្រង់")):
        return {"tier": 2, "action": "window_action", "params": {"op": "snap_center"}, "blocked": False, "needs_confirm": False}
    if any(k in low for k in ("minimize", "បង្រួម")):
        return {"tier": 2, "action": "window_action", "params": {"op": "minimize"}, "blocked": False, "needs_confirm": False}
    if any(k in low for k in ("maximize", "ពង្រីកពេញ", "ពង្រីក")):
        return {"tier": 2, "action": "window_action", "params": {"op": "maximize"}, "blocked": False, "needs_confirm": False}

    # 7) Safe File Delete (MANDATORY CONFIRM!) & Folder Create
    m_del = re.search(r"(?i)(?:delete file|delete|លុបឯកសារ|លុប file|លុប)\s+[\"«']?([^\"»'\n]+?)[\"»']?$", raw)
    if m_del and any(k in low for k in ("delete file", "លុបឯកសារ", "លុប file")):
        tgt = m_del.group(1).strip()
        return {
            "tier": 2,
            "action": "delete_file",
            "params": {"path": tgt},
            "blocked": False,
            "needs_confirm": True,
            "confirm_summary_kh": f"តើអ្នកពិតជាចង់លុបឯកសារ/ថត «{tgt}» មែនទេ?",
        }
    m_mkdir = re.search(r"(?i)(?:create folder|new folder|បង្កើតថត|បង្កើត folder)\s*(?:ថ្មី|ឈ្មោះ)?\s*[\"«']?([^\"»'\n]+?)[\"»']?$", raw)
    if m_mkdir:
        return {"tier": 2, "action": "create_folder", "params": {"name": m_mkdir.group(1).strip()}, "blocked": False, "needs_confirm": False}

    # 8) Simple Open / Launch / Focus App
    m_open = re.match(r"(?i)^(?:សូម\s*)?(?:open|launch|focus|បើកកម្មវិធី|បើក)\s+([A-Za-z0-9_.+\- ]+|[^,;.!?]{2,40})$", raw)
    if m_open and not any(x in low for x in ("ហើយ", "and then", "រួច", "សរសេរ", "វាយ", "ចុច", "click")):
        app_nm = m_open.group(1).strip(" «»\"'")
        return {"tier": 2, "action": "open_app", "params": {"app_name": app_nm}, "blocked": False, "needs_confirm": False}

    # 9) Fallback: Tier 3 Universal GUI Vision Loop
    return {"tier": 3, "action": "vision_loop", "params": {"goal": raw}, "blocked": False, "needs_confirm": False}


# ---------------------------------------------------------------------------
# Tier 2 Executor (OS, Window, File, Media, Clipboard, Safe Shell)
# ---------------------------------------------------------------------------

def _apply_window_action(op: str) -> Tuple[bool, str]:
    if sys.platform != "win32":
        return False, "Window actions require Windows"
    try:
        import win32con  # type: ignore
        import win32gui  # type: ignore
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return False, "រកមិនឃើញបង្អួចសកម្មទេ"
        user32 = ctypes.windll.user32
        sw = int(user32.GetSystemMetrics(0))
        sh = int(user32.GetSystemMetrics(1)) - 48
        if op == "minimize":
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
        elif op == "maximize":
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        elif op == "restore":
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        elif op == "snap_left":
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.MoveWindow(hwnd, 0, 0, sw // 2, sh, True)
        elif op == "snap_right":
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.MoveWindow(hwnd, sw // 2, 0, sw // 2, sh, True)
        elif op == "snap_center":
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            cw, ch = int(sw * 0.72), int(sh * 0.78)
            win32gui.MoveWindow(hwnd, (sw - cw) // 2, (sh - ch) // 2, cw, ch, True)
        return True, f"✅ រៀបចំបង្អួច ({op}) រួចរាល់"
    except Exception as exc:
        return False, f"Window error: {exc}"


def execute_tier2_action(
    action: str,
    params: Optional[Dict[str, Any]] = None,
    confirmed: bool = False,
    allowed_dirs: Optional[Sequence[str]] = None,
    launcher_fn: Optional[Callable[[str], Dict[str, Any]]] = None,
    pyautogui_mod: Any = None,
    shell_runner: Optional[Callable[..., Any]] = None,
    url_opener: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    act = str(action or "").strip().lower()
    prms = dict(params or {})

    if act == "system_info":
        info = get_system_info_summary()
        return {"ok": True, "tier": 2, "action": act, "summary": f"💻 {info['summary_kh']}", "data": info}

    if act == "open_app":
        app_nm = str(prms.get("app_name") or "").strip()
        if not app_nm:
            return {"ok": False, "tier": 2, "action": act, "error": "សូមបញ្ជាក់ឈ្មោះកម្មវិធី"}
        lfn = launcher_fn or (lambda a: _al.focus_or_launch_app(a))
        res = lfn(app_nm)
        ok_r = bool(res.get("ok"))
        return {"ok": ok_r, "tier": 2, "action": act, "summary": f"✅ បានបើក {app_nm}" if ok_r else "", "error": "" if ok_r else str(res.get("result") or f"រកមិនឃើញ {app_nm}")}

    if act == "open_url":
        url = str(prms.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            return {"ok": False, "tier": 2, "action": act, "error": "URL ត្រូវចាប់ផ្ដើមដោយ http:// ឬ https://"}
        opener = url_opener or webbrowser.open
        opener(url)
        return {"ok": True, "tier": 2, "action": act, "summary": f"🌐 បានបើក {url}"}

    if act == "web_search":
        eng = str(prms.get("engine") or "google").lower()
        q = urllib.parse.quote_plus(str(prms.get("query") or "").strip())
        url = f"https://www.youtube.com/results?search_query={q}" if eng == "youtube" else f"https://www.google.com/search?q={q}"
        opener = url_opener or webbrowser.open
        opener(url)
        return {"ok": True, "tier": 2, "action": act, "summary": f"🔎 កំពុងស្វែងរកលើ {eng.capitalize()}..."}

    if act == "window_action":
        ok_w, msg_w = _apply_window_action(str(prms.get("op") or "restore"))
        return {"ok": ok_w, "tier": 2, "action": act, "summary": msg_w if ok_w else "", "error": "" if ok_w else msg_w}

    if act in ("volume_up", "volume_down", "volume_mute", "media_play_pause", "media_next", "media_prev"):
        key_map = {
            "volume_up": "volumeup",
            "volume_down": "volumedown",
            "volume_mute": "volumemute",
            "media_play_pause": "playpause",
            "media_next": "nexttrack",
            "media_prev": "prevtrack",
        }
        gui = pyautogui_mod
        if gui is None:
            import pyautogui as gui  # type: ignore
        gui.press(key_map[act])
        return {"ok": True, "tier": 2, "action": act, "summary": f"🔊 បានអនុវត្ត {act}"}

    if act == "take_screenshot":
        dirs = list(allowed_dirs or _da.get_allowed_dirs())
        out_dir = dirs[0] if dirs else os.path.expandvars(r"%USERPROFILE%\Desktop")
        os.makedirs(out_dir, exist_ok=True)
        out_fp = os.path.join(out_dir, f"dara_screen_{int(time.time())}.jpg")
        jpg, _w, _h = _da.capture_screen_jpeg()
        with open(out_fp, "wb") as fh:
            fh.write(jpg)
        return {"ok": True, "tier": 2, "action": act, "summary": f"📸 បានរក្សាទុក៖ {os.path.basename(out_fp)}", "filepath": out_fp}

    if act == "create_folder":
        dirs = list(allowed_dirs or _da.get_allowed_dirs())
        base_dir = dirs[0] if dirs else os.path.expandvars(r"%USERPROFILE%\Desktop")
        raw_nm = str(prms.get("name") or "NewFolder").strip()
        cand = raw_nm if os.path.isabs(raw_nm) else os.path.join(base_dir, re.sub(r'[<>:"/\\|?*]+', "_", raw_nm))
        if not is_path_in_allowed_dirs(cand, allowed_dirs=dirs):
            return {"ok": False, "tier": 2, "action": act, "error": "⛔ ផ្លូវនៅក្រៅ PC_ALLOWED_DIRS"}
        os.makedirs(cand, exist_ok=True)
        return {"ok": True, "tier": 2, "action": act, "summary": f"📁 បានបង្កើតថត៖ {os.path.basename(cand)}", "filepath": cand}

    if act == "delete_file":
        dirs = list(allowed_dirs or _da.get_allowed_dirs())
        raw_p = str(prms.get("path") or "").strip()
        cand = raw_p if os.path.isabs(raw_p) else os.path.join(dirs[0] if dirs else ".", raw_p)
        if not is_path_in_allowed_dirs(cand, allowed_dirs=dirs):
            return {"ok": False, "tier": 2, "action": act, "error": "⛔ ផ្លូវនៅក្រៅ PC_ALLOWED_DIRS"}
        if not confirmed:
            return {"ok": False, "tier": 2, "action": act, "needs_confirm": True, "confirm_summary_kh": f"តើអ្នកពិតជាចង់លុប «{cand}» មែនទេ?"}
        if os.path.isdir(cand):
            shutil.rmtree(cand)
        elif os.path.exists(cand):
            os.remove(cand)
        else:
            return {"ok": False, "tier": 2, "action": act, "error": f"រកមិនឃើញ៖ {cand}"}
        return {"ok": True, "tier": 2, "action": act, "summary": f"🗑️ បានលុប៖ {os.path.basename(cand)}"}

    if act == "clipboard_copy":
        txt = str(prms.get("text") or "")
        ok_c = set_clipboard_unicode(txt)
        return {"ok": ok_c, "tier": 2, "action": act, "summary": "📋 បានចម្លងអក្សរ Unicode"}

    if act == "clipboard_read":
        return {"ok": True, "tier": 2, "action": act, "summary": get_clipboard_unicode()[:400]}

    if act == "run_shell":
        cmd = str(prms.get("command") or "").strip()
        bad, bad_msg = is_dangerous_shell_command(cmd)
        if bad:
            return {"ok": False, "tier": 2, "action": act, "blocked": True, "error": bad_msg}
        if not confirmed:
            return {"ok": False, "tier": 2, "action": act, "needs_confirm": True, "confirm_summary_kh": f"តើអ្នកយល់ព្រមរត់ពាក្យបញ្ជា:\n{cmd[:180]}"}
        runner = shell_runner or subprocess.run
        proc = runner(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SHELL_TIMEOUT_SEC,
        )
        out = ((getattr(proc, "stdout", "") or "") + "\n" + (getattr(proc, "stderr", "") or "")).strip()[:400]
        ok_sh = int(getattr(proc, "returncode", 1)) == 0
        return {"ok": ok_sh, "tier": 2, "action": act, "summary": out or f"exit={proc.returncode}", "error": "" if ok_sh else (out or f"exit={proc.returncode}")}

    return {"ok": False, "tier": 2, "action": act, "error": f"Unknown Tier 2 action: {act}"}


# ---------------------------------------------------------------------------
# Tier 3 Universal GUI Vision Loop (max_steps=12, Khmer-Safe Unicode Typing)
# ---------------------------------------------------------------------------

_VISION_SYS_PROMPT = (
    "You are DARA Universal Desktop Vision Agent.\n"
    "Look at the screenshot and choose EXACTLY ONE next safe action to accomplish the goal.\n"
    "Return STRICT JSON ONLY:\n"
    '{"action": "click|double_click|right_click|type_unicode|hotkey|scroll|wait|done|ask_user|confirm_needed", '
    '"x": 500, "y": 500, "text": "", "keys": [], "amount": -3, "reason_kh": "", "sensitive_screen": false}\n'
    "Rules:\n"
    "- Coordinates x, y are normalized 0..1000.\n"
    "- If you see a Password, Login, OTP, 2FA, CAPTCHA, UAC, or Banking prompt, set sensitive_screen=true and action='ask_user' IMMEDIATELY!\n"
    "- Never execute destructive deletions/payments without action='confirm_needed'.\n"
    "- Respond in pure Cambodian Khmer (`km-KH`) in reason_kh."
)


def run_tier3_vision_loop(
    goal: str,
    max_steps: int = TIER3_MAX_STEPS,
    stop_event: Any = None,
    capture_fn: Optional[Callable[[], Tuple[bytes, int, int]]] = None,
    gemini_caller: Optional[Callable[..., Tuple[bool, Dict[str, Any], str]]] = None,
    pyautogui_mod: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    cap = capture_fn or _da.capture_screen_jpeg
    caller = gemini_caller or _da._call_gemini_rest_json
    limit = max(1, min(TIER3_MAX_STEPS, int(max_steps or TIER3_MAX_STEPS)))
    history: List[str] = []

    def _log(msg: str) -> None:
        if log_fn:
            try:
                log_fn(msg)
            except Exception:
                pass

    for step in range(1, limit + 1):
        try:
            _ha.ensure_not_aborted(stop_event)
        except _ha.TaskAbortedError:
            _log(f"[PcControl] tier=3 target=gui step={step} ok=false err=aborted")
            return {"ok": False, "aborted": True, "tier": 3, "steps": step - 1, "summary": "⏹ បានបញ្ឈប់តាមសំណើ"}

        if progress_fn:
            progress_fn(f"👁️ [Tier 3: {step}/{limit}] កំពុងមើលអេក្រង់...")

        jpg, sw, sh = cap()
        user_parts = [
            {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jpg).decode("ascii")}},
            {"text": f"Goal: {goal}\nStep: {step}/{limit}\nHistory: {' | '.join(history[-5:])}"},
        ]
        ok, plan, err = caller(
            system_instruction=_VISION_SYS_PROMPT,
            user_parts=user_parts,
            max_output_tokens=600,
            temperature=0.0,
            timeout_sec=(4.0, 15.0),
            thinking_budget=0,
        )
        if not ok or not isinstance(plan, dict):
            _log(f"[PcControl] tier=3 target=gui step={step} ok=false err={str(err)[:80]}")
            return {"ok": False, "tier": 3, "steps": step, "error": str(err or "Vision failed")}

        act = str(plan.get("action") or "ask_user").strip().lower()
        reason_kh = unicodedata.normalize("NFC", str(plan.get("reason_kh") or "").strip())
        if bool(plan.get("sensitive_screen")) or is_sensitive_screen_text(reason_kh):
            _log(f"[PcControl] tier=3 target=gui step={step} ok=false err=sensitive_screen")
            return {"ok": False, "tier": 3, "steps": step, "ask_user": True, "summary": f"🔐 សូមបញ្ចូលដោយខ្លួនឯង៖ {reason_kh or 'ផ្ទាំងសុវត្ថិភាព/Password/UAC/CAPTCHA'}"}

        if act == "done":
            _log(f"[PcControl] tier=3 target=gui step={step} ok=true err=")
            return {"ok": True, "tier": 3, "steps": step, "summary": f"✅ {reason_kh or 'រួចរាល់'}"}
        if act == "ask_user":
            return {"ok": False, "tier": 3, "steps": step, "ask_user": True, "summary": f"❓ {reason_kh or 'សូមបញ្ជាក់បន្ថែម'}"}
        if act == "confirm_needed":
            return {"ok": False, "tier": 3, "steps": step, "needs_confirm": True, "confirm_summary_kh": reason_kh or "តើអ្នកយល់ព្រមអនុវត្តសកម្មភាពនេះទេ?"}

        gui = pyautogui_mod
        if gui is None:
            import pyautogui as gui  # type: ignore

        try:
            _ha.ensure_not_aborted(stop_event)
            tx = int(round((float(plan.get("x", 500)) / 1000.0) * max(1, sw)))
            ty = int(round((float(plan.get("y", 500)) / 1000.0) * max(1, sh)))
            if act == "click":
                gui.click(tx, ty)
            elif act == "double_click":
                gui.doubleClick(tx, ty)
            elif act == "right_click":
                gui.rightClick(tx, ty)
            elif act == "type_unicode":
                txt = unicodedata.normalize("NFC", str(plan.get("text") or ""))
                # ALWAYS Khmer-safe `type_human_unicode` (CF_UNICODETEXT), NEVER `pyautogui.write` on Khmer!
                _ha.type_human_unicode(txt, stop_event=stop_event, pyautogui_mod=gui, chunk_mode=(len(txt) > 6))
            elif act == "hotkey":
                keys = [str(k).lower() for k in (plan.get("keys") or []) if str(k).strip()]
                if keys:
                    gui.hotkey(*keys)
            elif act == "scroll":
                gui.scroll(int(plan.get("amount", -3)))
            elif act == "wait":
                _ha.interruptible_sleep(0.5, stop_event=stop_event)
            history.append(f"{step}:{act}({reason_kh[:24]})")
            _log(f"[PcControl] tier=3 target=gui step={step} ok=true err=")
        except _ha.TaskAbortedError:
            return {"ok": False, "aborted": True, "tier": 3, "steps": step, "summary": "⏹ បានបញ្ឈប់តាមសំណើ"}
        except Exception as exc:
            _log(f"[PcControl] tier=3 target=gui step={step} ok=false err={type(exc).__name__}")
            return {"ok": False, "tier": 3, "steps": step, "error": f"{type(exc).__name__}: {exc}"}

    return {"ok": False, "tier": 3, "steps": limit, "summary": f"⏸ បានឈប់ក្រោយ {limit} ជំហាន — សូមពិនិត្យអេក្រង់"}


def run_pc_command(
    prompt: str,
    confirmed: bool = False,
    stop_event: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    log_fn: Optional[Callable[[str], None]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Unified Tier 2 -> Tier 3 entrypoint for Drawer `🖥️ PC`, `Auto`, and `F9` voice."""
    spec = classify_pc_command(prompt)
    tier = int(spec.get("tier") or 2)
    act = str(spec.get("action") or "")

    def _log(m: str) -> None:
        if log_fn:
            try:
                log_fn(m)
            except Exception:
                pass

    if spec.get("blocked"):
        _log(f"[PcControl] tier={tier} target={act} step=0 ok=false err=blocked_dangerous")
        return {"ok": False, "tier": tier, "action": act, "blocked": True, "error": str(spec.get("reason_kh") or "Blocked")}

    if spec.get("needs_confirm") and not confirmed:
        _log(f"[PcControl] tier={tier} target={act} step=0 ok=false err=needs_confirm")
        return {
            "ok": False,
            "tier": tier,
            "action": act,
            "params": spec.get("params") or {},
            "needs_confirm": True,
            "confirm_summary_kh": str(spec.get("confirm_summary_kh") or "យល់ព្រមអនុវត្ត?"),
        }

    if tier == 2:
        res = execute_tier2_action(
            action=act,
            params=spec.get("params") or {},
            confirmed=confirmed,
            **{k: v for k, v in kwargs.items() if k in ("allowed_dirs", "launcher_fn", "pyautogui_mod", "shell_runner", "url_opener")},
        )
        _log(f"[PcControl] tier=2 target={act} step=1 ok={str(bool(res.get('ok'))).lower()} err={str(res.get('error') or '')[:80]}")
        return res

    return run_tier3_vision_loop(
        goal=str((spec.get("params") or {}).get("goal") or prompt),
        stop_event=stop_event,
        progress_fn=progress_fn,
        log_fn=log_fn,
        **{k: v for k, v in kwargs.items() if k in ("max_steps", "capture_fn", "gemini_caller", "pyautogui_mod")},
    )

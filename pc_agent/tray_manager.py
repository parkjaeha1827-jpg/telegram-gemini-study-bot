"""
pc_agent/tray_manager.py - Optional Windows System Tray Controller (`pystray` + `Pillow`)
======================================================================================
Provides a minimal bottom-right Windows system tray icon showing live status
(`Online` / `Working` / `Paused`) with menu items:
  - Status indicator (read-only)
  - Open Log (`pc_agent/pc_agent.log`)
  - Pause / Resume
  - Exit PC Agent

Gracefully degrades to a silent no-op controller when `pystray` or `Pillow` is absent
or when running in headless tests / `--no-tray`.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from typing import Any, Callable, Dict, Optional


_STATUS_META: Dict[str, tuple] = {
    "online": ("Online", (34, 197, 94)),     # Green
    "working": ("Working", (59, 130, 246)),   # Blue
    "paused": ("Paused", (245, 158, 11)),     # Amber
    "offline": ("Offline", (107, 114, 128)),  # Gray
}


def build_tray_icon_image(status: str = "online") -> Any:
    """Draws a crisp 64x64 RGBA tray badge using `Pillow`."""
    from PIL import Image, ImageDraw

    _, rgb = _STATUS_META.get((status or "online").lower(), _STATUS_META["online"])
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, 60, 60], radius=14, fill=(15, 23, 42, 255), outline=(*rgb, 255), width=4)
    draw.ellipse([20, 18, 44, 42], fill=(*rgb, 255))
    draw.rectangle([18, 47, 46, 52], fill=(226, 232, 240, 255))
    return img


def open_log_file(log_path: str) -> bool:
    """Opens `pc_agent.log` cleanly using default Windows viewer or Notepad fallback."""
    target = os.path.abspath(str(log_path or ""))
    if not target:
        return False
    try:
        if not os.path.exists(target):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "a", encoding="utf-8"):
                pass
        if hasattr(os, "startfile"):
            os.startfile(target)  # type: ignore[attr-defined]
            return True
        if sys.platform == "win32":
            subprocess.Popen(["notepad.exe", target])
            return True
    except Exception:
        return False
    return False


class SystemTrayController:
    """Non-blocking system tray wrapper with automatic no-op fallback if `pystray` is unavailable."""

    def __init__(
        self,
        log_path: str,
        on_toggle_pause: Callable[[], bool],
        on_exit: Callable[[], None],
        initial_paused: bool = False,
        enabled: bool = True,
        on_toggle_widget: Optional[Callable[[], bool]] = None,
        on_toggle_hands_free: Optional[Callable[[], bool]] = None,
        initial_hands_free: bool = False,
        on_rescan_apps: Optional[Callable[[], None]] = None,
        on_toggle_live: Optional[Callable[[], bool]] = None,
        initial_live_active: bool = False,
        on_toggle_tts: Optional[Callable[[], bool]] = None,
        initial_tts_enabled: bool = False,
        on_toggle_office_sidebar: Optional[Callable[[], bool]] = None,
        initial_office_sidebar_enabled: bool = False,
        on_open_text_command: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.log_path = log_path
        self._on_toggle_pause = on_toggle_pause
        self._on_exit = on_exit
        self._on_toggle_widget = on_toggle_widget
        self._on_toggle_hands_free = on_toggle_hands_free
        self._on_rescan_apps = on_rescan_apps
        self._on_toggle_live = on_toggle_live
        self._on_toggle_tts = on_toggle_tts
        self._on_toggle_office_sidebar = on_toggle_office_sidebar
        self._office_sidebar_enabled = bool(initial_office_sidebar_enabled)
        self._on_open_text_command = on_open_text_command
        self._hands_free = bool(initial_hands_free)
        self._live_active = bool(initial_live_active)
        self._tts_enabled = bool(initial_tts_enabled)
        self._paused = bool(initial_paused)
        self._status = "paused" if self._paused else "online"
        self._enabled = bool(enabled)
        self._icon: Any = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return self._icon is not None

    def get_status_label(self) -> str:
        lbl, _ = _STATUS_META.get(self._status, _STATUS_META["online"])
        return f"Status: {lbl}"

    def _pause_menu_label(self, _item: Any = None) -> str:
        return "Resume Agent" if self._paused else "Pause Agent"

    def _hands_free_menu_label(self, _item: Any = None) -> str:
        return f"Hands-Free Voice: {'ON' if self._hands_free else 'OFF'}"

    def _live_menu_label(self, _item: Any = None) -> str:
        return f"Two-Way Live Chat (Opt-in): {'ON' if self._live_active else 'OFF'}"

    def _tts_menu_label(self, _item: Any = None) -> str:
        return f"AI Voice TTS: {'ON' if self._tts_enabled else 'OFF'}"

    def _status_menu_label(self, _item: Any = None) -> str:
        return self.get_status_label()

    def set_hands_free_state(self, enabled: bool) -> None:
        with self._lock:
            self._hands_free = bool(enabled)
            icon = self._icon
        if icon is not None:
            try:
                icon.update_menu()
            except Exception:
                pass

    def set_live_state(self, active: bool) -> None:
        with self._lock:
            self._live_active = bool(active)
            icon = self._icon
        if icon is not None:
            try:
                icon.update_menu()
            except Exception:
                pass

    def set_tts_state(self, enabled: bool) -> None:
        with self._lock:
            self._tts_enabled = bool(enabled)
            icon = self._icon
        if icon is not None:
            try:
                icon.update_menu()
            except Exception:
                pass

    def start(self) -> bool:
        if not self._enabled or sys.platform != "win32":
            return False
        try:
            import pystray  # type: ignore
            from PIL import Image  # noqa: F401
        except Exception:
            return False

        try:
            items = [
                pystray.MenuItem(self._status_menu_label, lambda _i, _it: None, enabled=False),
                pystray.Menu.SEPARATOR,
            ]
            if self._on_toggle_widget is not None:
                items.append(pystray.MenuItem("Show/Hide Voice Bar", self._handle_toggle_widget))
            if self._on_open_text_command is not None:
                items.append(pystray.MenuItem("Open Text Command Box", self._handle_open_text_command))
            if self._on_toggle_office_sidebar is not None:
                items.append(
                    pystray.MenuItem(
                        "Show/Hide Office AI Sidebar",
                        self._handle_toggle_office_sidebar,
                        checked=lambda _item: bool(self._office_sidebar_enabled),
                    )
                )
            if self._on_toggle_hands_free is not None:
                items.append(pystray.MenuItem(self._hands_free_menu_label, self._handle_toggle_hands_free))
            if self._on_toggle_live is not None:
                items.append(pystray.MenuItem(self._live_menu_label, self._handle_toggle_live))
            if self._on_toggle_tts is not None:
                items.append(pystray.MenuItem(self._tts_menu_label, self._handle_toggle_tts))
            if self._on_rescan_apps is not None:
                items.append(pystray.MenuItem("Rescan Installed Apps", self._handle_rescan_apps))
            if self._on_toggle_widget is not None or self._on_toggle_hands_free is not None or self._on_rescan_apps is not None:
                items.append(pystray.Menu.SEPARATOR)
            items.extend([
                pystray.MenuItem("Open Log", self._handle_open_log),
                pystray.MenuItem(self._pause_menu_label, self._handle_toggle_pause),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit PC Agent", self._handle_exit),
            ])
            menu = pystray.Menu(*items)
            icon = pystray.Icon(
                name="dara_pc_agent",
                icon=build_tray_icon_image(self._status),
                title=f"DARA PC Agent ({self._status.title()})",
                menu=menu,
            )
            self._icon = icon
            if hasattr(icon, "run_detached"):
                icon.run_detached()
            else:
                t = threading.Thread(target=icon.run, name="pc_agent_tray", daemon=True)
                t.start()
            return True
        except Exception:
            self._icon = None
            return False

    def set_status(self, status: str, paused: Optional[bool] = None) -> None:
        with self._lock:
            norm = (status or "online").strip().lower()
            if paused is not None:
                self._paused = bool(paused)
            if self._paused and norm == "online":
                norm = "paused"
            if norm not in _STATUS_META:
                norm = "online"
            if norm == self._status and paused is None:
                return
            self._status = norm
            icon = self._icon
        if icon is not None:
            try:
                icon.icon = build_tray_icon_image(norm)
                icon.title = f"DARA PC Agent ({_STATUS_META[norm][0]})"
                icon.update_menu()
            except Exception:
                pass

    def _handle_open_log(self, _icon: Any = None, _item: Any = None) -> None:
        open_log_file(self.log_path)

    def _handle_toggle_widget(self, _icon: Any = None, _item: Any = None) -> None:
        if self._on_toggle_widget is not None:
            try:
                self._on_toggle_widget()
            except Exception:
                pass

    def _handle_toggle_office_sidebar(self, _icon: Any = None, _item: Any = None) -> None:
        if self._on_toggle_office_sidebar is not None:
            try:
                res = bool(self._on_toggle_office_sidebar())
                with self._lock:
                    self._office_sidebar_enabled = res
                    icon = self._icon
                if icon is not None:
                    icon.update_menu()
            except Exception:
                pass

    def _handle_open_text_command(self, _icon: Any = None, _item: Any = None) -> None:
        if self._on_open_text_command is not None:
            try:
                self._on_open_text_command()
            except Exception:
                pass

    def _handle_toggle_hands_free(self, _icon: Any = None, _item: Any = None) -> None:
        if self._on_toggle_hands_free is not None:
            try:
                new_hf = bool(self._on_toggle_hands_free())
                self.set_hands_free_state(new_hf)
            except Exception:
                pass

    def _handle_rescan_apps(self, _icon: Any = None, _item: Any = None) -> None:
        if self._on_rescan_apps is not None:
            threading.Thread(target=self._on_rescan_apps, name="dara_tray_rescan", daemon=True).start()

    def _handle_toggle_live(self, _icon: Any = None, _item: Any = None) -> None:
        if self._on_toggle_live is not None:
            try:
                new_lv = bool(self._on_toggle_live())
                self.set_live_state(new_lv)
            except Exception:
                pass

    def _handle_toggle_tts(self, _icon: Any = None, _item: Any = None) -> None:
        if self._on_toggle_tts is not None:
            try:
                new_tts = bool(self._on_toggle_tts())
                self.set_tts_state(new_tts)
            except Exception:
                pass

    def _handle_toggle_pause(self, _icon: Any = None, _item: Any = None) -> None:
        try:
            new_paused = bool(self._on_toggle_pause())
            self.set_status("paused" if new_paused else "online", paused=new_paused)
        except Exception:
            pass

    def _handle_exit(self, _icon: Any = None, _item: Any = None) -> None:
        try:
            self._on_exit()
        finally:
            self.stop()

    def stop(self) -> None:
        icon = self._icon
        self._icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

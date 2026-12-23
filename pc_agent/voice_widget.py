"""
pc_agent/voice_widget.py - Built-in `tkinter` Always-on-Top Floating Voice Widget
=================================================================================
Compact, draggable floating pill widget for direct on-screen Khmer/English voice
commands with:
  - Status LED (`ready`, `listening`, `working`, `muted`)
  - Compact action buttons (`Speak`, `Stop`, `Auto`, `Hide`)
  - Auto-hiding Khmer subtitle drawer (collapses 6s after idle/completion)
  - On-Screen Confirmation Dialog (60s timeout, Default = Deny) for risky Local
    Voice actions without needing to switch to Telegram
  - Persistent corner/screen coordinates in `pc_agent/widget_pos.json`
  - Thread-safe queue architecture (never blocks `pc_agent` polling or tray)
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple


DEFAULT_WIDGET_POS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "widget_pos.json")
SUBTITLE_AUTO_HIDE_MS = 5000
CONFIRM_TIMEOUT_DEFAULT_SEC = 60.0

STATUS_META: Dict[str, Tuple[str, str]] = {
    "ready": ("🟢 រួចរាល់", "#22C55E"),
    "listening": ("🔴 កំពុងស្ដាប់...", "#EF4444"),
    "thinking": ("🔵 កំពុងវិភាគ...", "#3B82F6"),
    "speaking": ("🟣 កំពុងនិយាយ...", "#A855F7"),
    "working": ("🟡 កំពុងធ្វើតាមជំហាន...", "#F59E0B"),
    "muted": ("⚪ បានបញ្ឈប់ / កំហុស", "#94A3B8"),
}


def clamp_widget_position(
    x: int,
    y: int,
    screen_w: int,
    screen_h: int,
    width: int = 410,
    height: int = 56,
) -> Tuple[int, int]:
    """Clamps floating widget `(x, y)` strictly inside visible desktop bounds."""
    max_x = max(8, int(screen_w) - int(width) - 8)
    max_y = max(8, int(screen_h) - int(height) - 48)
    return max(8, min(max_x, int(x))), max(8, min(max_y, int(y)))


def load_widget_position(
    pos_path: Optional[str] = None,
    screen_w: int = 1920,
    screen_h: int = 1080,
) -> Tuple[int, int]:
    target = os.path.abspath(pos_path or DEFAULT_WIDGET_POS_PATH)
    default_x = max(20, int(screen_w) - 380)
    default_y = max(20, int(screen_h) - 140)
    if not os.path.isfile(target):
        return clamp_widget_position(default_x, default_y, screen_w, screen_h)
    try:
        with open(target, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        x = int(data.get("x", default_x))
        y = int(data.get("y", default_y))
        return clamp_widget_position(x, y, screen_w, screen_h)
    except Exception:
        return clamp_widget_position(default_x, default_y, screen_w, screen_h)


def save_widget_position(x: int, y: int, pos_path: Optional[str] = None) -> bool:
    target = os.path.abspath(pos_path or DEFAULT_WIDGET_POS_PATH)
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            json.dump({"x": int(x), "y": int(y)}, fh)
        return True
    except Exception:
        return False


class VoiceOverlayWidget:
    """
    Non-blocking `tkinter` floating voice bar + on-screen confirmation prompt.
    Degrades cleanly to a silent thread-safe no-op if disabled or headless.
    """

    def __init__(
        self,
        on_toggle_listen: Optional[Callable[[], None]] = None,
        on_stop_task: Optional[Callable[[], None]] = None,
        on_toggle_hands_free: Optional[Callable[[], bool]] = None,
        initial_hands_free: bool = False,
        hotkey_label: str = "F9",
        enabled: bool = True,
        pos_path: Optional[str] = None,
        on_toggle_live: Optional[Callable[[], bool]] = None,
        on_toggle_mode: Optional[Callable[[], str]] = None,
        on_toggle_tts: Optional[Callable[[], bool]] = None,
        initial_live_active: bool = False,
        initial_exec_mode: str = "human",
        initial_tts_enabled: bool = False,
        on_open_text_command: Optional[Callable[[], None]] = None,
    ) -> None:
        self._on_toggle_listen = on_toggle_listen
        self._on_stop_task = on_stop_task
        self._on_toggle_hands_free = on_toggle_hands_free
        self._on_toggle_live = on_toggle_live
        self._on_toggle_mode = on_toggle_mode
        self._on_toggle_tts = on_toggle_tts
        self._on_open_text_command = on_open_text_command
        self._hands_free = bool(initial_hands_free)
        self._live_active = bool(initial_live_active)
        self._exec_mode = "fast" if str(initial_exec_mode or "").lower() == "fast" else "human"
        self._tts_enabled = bool(initial_tts_enabled)
        self._hotkey_label = str(hotkey_label or "F9")
        self._enabled = bool(enabled)
        self._pos_path = pos_path or DEFAULT_WIDGET_POS_PATH

        self._queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._ready_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._active = False
        self._visible = False
        self._drawer_visible = False
        self._status = "ready"
        self.last_error = ""

        # Tkinter thread-owned objects
        self._root: Any = None
        self._dot_label: Any = None
        self._live_btn: Any = None
        self._listen_btn: Any = None
        self._mode_btn: Any = None
        self._tts_btn: Any = None
        self._stop_btn: Any = None
        self._auto_btn: Any = None
        self._sub_win: Any = None
        self._sub_title_lbl: Any = None
        self._sub_user_lbl: Any = None
        self._sub_body_lbl: Any = None
        self._hide_after_id: Any = None
        self._drag_offset = (0, 0)

    @property
    def active(self) -> bool:
        return self._active

    @property
    def visible(self) -> bool:
        return self._visible

    def start(self, wait_sec: float = 5.0) -> bool:
        if not self._enabled:
            return False
        if self._thread is not None and self._thread.is_alive():
            return self._active

        self._ready_event.clear()
        self._thread = threading.Thread(target=self._run_tk_thread, name="dara_voice_widget", daemon=True)
        self._thread.start()
        self._ready_event.wait(timeout=max(0.2, float(wait_sec)))
        return self._active

    def set_status(self, status: str, subtitle: Optional[str] = None, auto_hide: bool = False) -> None:
        norm = (status or "ready").strip().lower()
        if norm not in STATUS_META:
            norm = "ready"
        self._status = norm
        if self._active:
            self._queue.put(("status", (norm, subtitle, bool(auto_hide), None)))

    def set_chat_subtitle(
        self,
        status: str,
        user_text: str = "",
        ai_text: str = "",
        auto_hide: bool = False,
    ) -> None:
        """Updates the 2-line Mini Chat Subtitle (`អ្នក៖ ...` / `AI៖ ...`) safely."""
        norm = (status or self._status).strip().lower()
        if norm not in STATUS_META:
            norm = "ready"
        self._status = norm
        if self._active:
            self._queue.put(("status", (norm, ai_text, bool(auto_hide), user_text)))

    def set_live_active(self, active: bool) -> None:
        self._live_active = bool(active)
        if self._active:
            self._queue.put(("live_active", self._live_active))

    def set_execution_mode(self, mode: str) -> None:
        self._exec_mode = "fast" if str(mode or "").lower() == "fast" else "human"
        if self._active:
            self._queue.put(("exec_mode", self._exec_mode))

    def set_tts_enabled(self, enabled: bool) -> None:
        self._tts_enabled = bool(enabled)
        if self._active:
            self._queue.put(("tts_enabled", self._tts_enabled))

    def show_subtitle(self, text: str, status: Optional[str] = None, auto_hide: bool = False) -> None:
        st = (status or self._status).strip().lower()
        if st not in STATUS_META:
            st = "ready"
        self._status = st
        if self._active:
            self._queue.put(("status", (st, str(text or ""), bool(auto_hide), None)))

    def set_hands_free(self, enabled: bool) -> None:
        self._hands_free = bool(enabled)
        if self._active:
            self._queue.put(("hands_free", self._hands_free))

    def show(self) -> None:
        self._visible = True
        if self._active:
            self._queue.put(("show", None))

    def hide(self) -> None:
        self._visible = False
        if self._active:
            self._queue.put(("hide", None))

    def set_drawer_visible(self, visible: bool) -> None:
        """Suppresses floating bottom-right toast while `Ctrl+Alt+K` Drawer is open (prevents overlap)."""
        self._drawer_visible = bool(visible)
        if self._drawer_visible and self._active:
            self._queue.put(("hide_sub", None))

    def toggle_visible(self) -> bool:
        if self._visible:
            self.hide()
            return False
        self.show()
        return True

    def stop(self) -> None:
        if self._active:
            self._queue.put(("quit", None))
        self._active = False
        self._visible = False

    def request_confirmation(
        self,
        action: str,
        reason: str,
        timeout_sec: float = CONFIRM_TIMEOUT_DEFAULT_SEC,
        abort_check: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """
        Displays an Always-on-Top local Khmer confirmation dialog (`✅ យល់ព្រម` / `❌ បោះបង់`)
        with `timeout_sec` (default 60s, Default = Deny). Thread-safe for worker calls.
        """
        if not self._active:
            return False
        done_ev = threading.Event()
        result_box = {"approved": False}
        self._queue.put((
            "confirm",
            {
                "action": str(action or ""),
                "reason": str(reason or ""),
                "timeout_sec": max(5.0, float(timeout_sec)),
                "event": done_ev,
                "result": result_box,
            },
        ))
        deadline = time.monotonic() + max(5.0, float(timeout_sec)) + 1.5
        while not done_ev.is_set() and time.monotonic() < deadline:
            if not self._active:
                return False
            if abort_check is not None and abort_check():
                return False
            done_ev.wait(timeout=0.25)
        return bool(result_box.get("approved", False))

    # ------------------------------------------------------------------
    # Tkinter Thread Internals
    # ------------------------------------------------------------------

    def _run_tk_thread(self) -> None:
        try:
            import tkinter as tk  # type: ignore

            root = tk.Tk()
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._active = False
            self._ready_event.set()
            return

        self._root = root
        def _tk_err_hook(exc_t: Any, exc_v: Any, exc_tb: Any) -> None:
            import traceback
            self.last_error = f"{getattr(exc_t, '__name__', 'Error')}: {exc_v}"
            try:
                print(f"[VoiceWidget TkError] {''.join(traceback.format_exception(exc_t, exc_v, exc_tb, limit=6))}", flush=True)
            except Exception:
                pass
        root.report_callback_exception = _tk_err_hook
        try:
            root.title("DARA Voice")
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            try:
                root.attributes("-alpha", 0.96)
            except Exception:
                pass
            root.configure(bg="#0F172A")

            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()
            x, y = load_widget_position(self._pos_path, screen_w=sw, screen_h=sh)
            root.geometry(f"+{x}+{y}")

            outer = tk.Frame(
                root,
                bg="#0F172A",
                highlightbackground="#334155",
                highlightthickness=1,
                bd=0,
            )
            outer.pack(fill="both", expand=True)

            grip = tk.Label(
                outer,
                text="⠿",
                fg="#64748B",
                bg="#0F172A",
                font=("Segoe UI", 10),
                cursor="fleur",
                padx=5,
            )
            grip.pack(side="left", pady=4)

            dot_lbl = tk.Label(
                outer,
                text="●",
                fg="#22C55E",
                bg="#0F172A",
                font=("Segoe UI", 12, "bold"),
                cursor="fleur",
                padx=2,
            )
            dot_lbl.pack(side="left")
            self._dot_label = dot_lbl

            for drag_w in (outer, grip, dot_lbl):
                drag_w.bind("<ButtonPress-1>", self._start_drag)
                drag_w.bind("<B1-Motion>", self._on_drag)
                drag_w.bind("<ButtonRelease-1>", self._end_drag)

            status_lbl = tk.Label(
                outer,
                text="🟢 រួចរាល់",
                fg="#86EFAC",
                bg="#0F172A",
                font=("Khmer OS Battambang", 8, "bold"),
                padx=3,
            )
            status_lbl.pack(side="left", pady=4)
            self._status_pill_lbl = status_lbl
            status_lbl.bind("<ButtonPress-1>", self._start_drag)
            status_lbl.bind("<B1-Motion>", self._on_drag)
            status_lbl.bind("<ButtonRelease-1>", self._end_drag)

            listen_btn = tk.Button(
                outer,
                text=f"🎙️ និយាយ ({self._hotkey_label})",
                command=self._handle_listen_click,
                bg="#1D4ED8",
                fg="#F8FAFC",
                activebackground="#2563EB",
                activeforeground="#FFFFFF",
                relief="flat",
                bd=0,
                padx=8,
                pady=4,
                font=("Khmer OS Battambang", 8, "bold"),
                cursor="hand2",
            )
            listen_btn.pack(side="left", padx=2, pady=5)
            self._listen_btn = listen_btn

            type_btn = tk.Button(
                outer,
                text="⌨️ វាយបញ្ជា",
                command=self._handle_text_command_click,
                bg="#0F766E",
                fg="#F8FAFC",
                activebackground="#0D9488",
                activeforeground="#FFFFFF",
                relief="flat",
                bd=0,
                padx=7,
                pady=4,
                font=("Khmer OS Battambang", 8, "bold"),
                cursor="hand2",
            )
            type_btn.pack(side="left", padx=2, pady=5)
            self._type_btn = type_btn

            mode_btn = tk.Button(
                outer,
                text="⚡ Fast" if self._exec_mode == "fast" else "🚶 Human",
                command=self._handle_mode_click,
                bg="#1E293B",
                fg="#FACC15" if self._exec_mode == "fast" else "#38BDF8",
                activebackground="#334155",
                activeforeground="#FFFFFF",
                relief="flat",
                bd=0,
                padx=7,
                pady=4,
                font=("Segoe UI", 8, "bold"),
                cursor="hand2",
            )
            mode_btn.pack(side="left", padx=2, pady=5)
            self._mode_btn = mode_btn

            stop_btn = tk.Button(
                outer,
                text="⏹",
                command=self._handle_stop_click,
                bg="#334155",
                fg="#E2E8F0",
                activebackground="#DC2626",
                activeforeground="#FFFFFF",
                relief="flat",
                bd=0,
                padx=7,
                pady=4,
                font=("Segoe UI", 9, "bold"),
                cursor="hand2",
            )
            stop_btn.pack(side="left", padx=2, pady=5)
            self._stop_btn = stop_btn

            hide_btn = tk.Button(
                outer,
                text="×",
                command=self.hide,
                bg="#0F172A",
                fg="#94A3B8",
                activebackground="#1E293B",
                activeforeground="#F8FAFC",
                relief="flat",
                bd=0,
                padx=6,
                pady=2,
                font=("Segoe UI", 11, "bold"),
                cursor="hand2",
            )
            hide_btn.pack(side="left", padx=(1, 4), pady=4)

            # Mini Chat Subtitle drawer popup window (supports 2-line User / AI chat preview)
            sub_win = tk.Toplevel(root)
            sub_win.withdraw()
            sub_win.overrideredirect(True)
            sub_win.attributes("-topmost", True)
            sub_win.configure(bg="#1E293B")
            sub_frame = tk.Frame(
                sub_win,
                bg="#1E293B",
                highlightbackground="#3B82F6",
                highlightthickness=1,
                padx=10,
                pady=7,
            )
            sub_frame.pack(fill="both", expand=True)

            sub_title = tk.Label(
                sub_frame,
                text="🟢 Standby",
                fg="#86EFAC",
                bg="#1E293B",
                font=("Khmer OS Battambang", 9, "bold"),
                anchor="w",
                justify="left",
            )
            sub_title.pack(fill="x")
            sub_user = tk.Label(
                sub_frame,
                text="",
                fg="#93C5FD",
                bg="#1E293B",
                font=("Khmer OS Battambang", 9),
                wraplength=340,
                anchor="w",
                justify="left",
            )
            sub_body = tk.Label(
                sub_frame,
                text="",
                fg="#F1F5F9",
                bg="#1E293B",
                font=("Khmer OS Battambang", 9),
                wraplength=340,
                anchor="w",
                justify="left",
            )
            sub_body.pack(fill="x", pady=(2, 0))

            self._sub_win = sub_win
            self._sub_title_lbl = sub_title
            self._sub_user_lbl = sub_user
            self._sub_body_lbl = sub_body

            self._active = True
            self._visible = True
            self._ready_event.set()
            root.after(45, self._drain_queue)
            root.mainloop()
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._active = False
            self._ready_event.set()
        finally:
            self._active = False
            try:
                root.destroy()
            except Exception:
                pass

    def _start_drag(self, event: Any) -> None:
        try:
            self._drag_offset = (event.x_root - self._root.winfo_x(), event.y_root - self._root.winfo_y())
        except Exception:
            pass

    def _on_drag(self, event: Any) -> None:
        try:
            sw = self._root.winfo_screenwidth()
            sh = self._root.winfo_screenheight()
            nx = event.x_root - self._drag_offset[0]
            ny = event.y_root - self._drag_offset[1]
            cx, cy = clamp_widget_position(nx, ny, sw, sh, width=max(300, self._root.winfo_width()), height=max(48, self._root.winfo_height()))
            self._root.geometry(f"+{cx}+{cy}")
            self._reposition_subtitle()
        except Exception:
            pass

    def _end_drag(self, _event: Any) -> None:
        try:
            save_widget_position(self._root.winfo_x(), self._root.winfo_y(), self._pos_path)
        except Exception:
            pass

    def _reposition_subtitle(self) -> None:
        if not self._sub_win or not self._root:
            return
        try:
            self._root.update_idletasks()
            self._sub_win.update_idletasks()
            rx = self._root.winfo_x()
            ry = self._root.winfo_y()
            rw = max(320, self._root.winfo_width())
            rh = max(44, self._root.winfo_height())
            sw = self._root.winfo_screenwidth()
            sh = self._root.winfo_screenheight()
            sub_h = max(62, self._sub_win.winfo_reqheight())
            sub_w = max(rw, self._sub_win.winfo_reqwidth())

            sx = max(8, min(sw - sub_w - 8, rx))
            sy = (ry - sub_h - 6) if (ry - sub_h - 10) >= 8 else (ry + rh + 6)
            sy = max(8, min(sh - sub_h - 40, sy))
            self._sub_win.geometry(f"+{sx}+{sy}")
        except Exception:
            pass

    def _cancel_auto_hide(self) -> None:
        if self._hide_after_id is not None and self._root is not None:
            try:
                self._root.after_cancel(self._hide_after_id)
            except Exception:
                pass
            self._hide_after_id = None

    def _hide_subtitle(self) -> None:
        self._hide_after_id = None
        if self._sub_win is not None:
            try:
                self._sub_win.withdraw()
            except Exception:
                pass

    def _handle_live_click(self) -> None:
        if self._on_toggle_live is not None:
            def _toggle() -> None:
                res = bool(self._on_toggle_live())
                self.set_live_active(res)

            threading.Thread(target=_toggle, name="dara_widget_live", daemon=True).start()

    def _handle_listen_click(self) -> None:
        if self._on_toggle_listen is not None:
            threading.Thread(target=self._on_toggle_listen, name="dara_widget_listen", daemon=True).start()

    def _handle_text_command_click(self) -> None:
        if self._on_open_text_command is not None:
            threading.Thread(target=self._on_open_text_command, name="dara_widget_text_cmd", daemon=True).start()

    def _handle_mode_click(self) -> None:
        if self._on_toggle_mode is not None:
            def _toggle() -> None:
                res = str(self._on_toggle_mode() or "human")
                self.set_execution_mode(res)

            threading.Thread(target=_toggle, name="dara_widget_mode", daemon=True).start()

    def _handle_tts_click(self) -> None:
        if self._on_toggle_tts is not None:
            def _toggle() -> None:
                res = bool(self._on_toggle_tts())
                self.set_tts_enabled(res)

            threading.Thread(target=_toggle, name="dara_widget_tts", daemon=True).start()

    def _handle_stop_click(self) -> None:
        if self._on_stop_task is not None:
            threading.Thread(target=self._on_stop_task, name="dara_widget_stop", daemon=True).start()

    def _handle_auto_click(self) -> None:
        if self._on_toggle_hands_free is not None:
            def _toggle() -> None:
                res = bool(self._on_toggle_hands_free())
                self.set_hands_free(res)

            threading.Thread(target=_toggle, name="dara_widget_auto", daemon=True).start()

    def _apply_status_ui(self, status: str, subtitle: Optional[str], auto_hide: bool, user_text: Optional[str] = None) -> None:
        lbl_txt, color = STATUS_META.get(status, STATUS_META["ready"])
        try:
            self._dot_label.configure(fg=color)
            if getattr(self, "_status_pill_lbl", None) is not None:
                pill_map = {
                    "ready": ("🟢 រួចរាល់", "#86EFAC"),
                    "listening": ("🔴 ស្ដាប់...", "#FCA5A5"),
                    "thinking": ("🔵 វិភាគ...", "#93C5FD"),
                    "speaking": ("🟣 និយាយ...", "#D8B4FE"),
                    "working": ("🟡 ធ្វើការ...", "#FCD34D"),
                    "muted": ("⚪ បញ្ឈប់", "#CBD5E1"),
                }
                ptxt, pcol = pill_map.get(status, ("🟢 រួចរាល់", "#86EFAC"))
                self._status_pill_lbl.configure(text=ptxt, fg=pcol)
            if status == "listening":
                self._listen_btn.configure(text="🔴 បញ្ជូន (F9)", bg="#DC2626")
            elif status == "thinking":
                self._listen_btn.configure(text="🔵 វិភាគ...", bg="#2563EB")
            elif status == "speaking":
                self._listen_btn.configure(text="🟣 និយាយ...", bg="#7C3AED")
            elif status == "working":
                self._listen_btn.configure(text="⏳ កំពុងធ្វើ...", bg="#B45309")
            else:
                self._listen_btn.configure(text=f"🎙️ និយាយ ({self._hotkey_label})", bg="#1D4ED8")

            self._cancel_auto_hide()
            has_user = bool(user_text and str(user_text).strip())
            has_ai = bool(subtitle is not None and str(subtitle).strip())
            if (has_user or has_ai) and self._visible and not self._drawer_visible:
                self._sub_title_lbl.configure(text=lbl_txt, fg=color)
                if has_user:
                    self._sub_user_lbl.configure(text=f"អ្នក៖ {str(user_text).strip()[:160]}")
                    self._sub_user_lbl.pack(fill="x", pady=(2, 0), before=self._sub_body_lbl)
                else:
                    self._sub_user_lbl.pack_forget()
                if has_ai:
                    prefix = "ធ្វើ៖ " if has_user else ""
                    self._sub_body_lbl.configure(text=f"{prefix}{str(subtitle).strip()[:240]}")
                    self._sub_body_lbl.pack(fill="x", pady=(2, 0))
                else:
                    self._sub_body_lbl.pack_forget()
                self._reposition_subtitle()
                self._sub_win.deiconify()
                if auto_hide:
                    self._hide_after_id = self._root.after(SUBTITLE_AUTO_HIDE_MS, self._hide_subtitle)
            elif subtitle == "" and not has_user:
                self._hide_subtitle()
        except Exception:
            pass

    def _show_confirm_dialog(self, payload: Dict[str, Any]) -> None:
        import tkinter as tk  # type: ignore

        ev: threading.Event = payload["event"]
        res_box: Dict[str, Any] = payload["result"]
        timeout_sec = float(payload.get("timeout_sec") or CONFIRM_TIMEOUT_DEFAULT_SEC)
        action = str(payload.get("action") or "")
        reason = str(payload.get("reason") or "")

        try:
            dlg = tk.Toplevel(self._root)
            dlg.title("⚠️ បញ្ជាក់សកម្មភាព")
            dlg.attributes("-topmost", True)
            dlg.configure(bg="#0F172A")
            dlg.resizable(False, False)

            sw = self._root.winfo_screenwidth()
            sh = self._root.winfo_screenheight()
            w, h = 390, 215
            px = max(20, (sw - w) // 2)
            py = max(20, (sh - h) // 2)
            dlg.geometry(f"{w}x{h}+{px}+{py}")

            box = tk.Frame(dlg, bg="#0F172A", padx=16, pady=14)
            box.pack(fill="both", expand=True)

            rem_var = {"sec": int(timeout_sec)}
            hdr = tk.Label(
                box,
                text=f"⚠️ សូមបញ្ជាក់ជំហានហានិភ័យ ({rem_var['sec']}s)",
                fg="#FBBF24",
                bg="#0F172A",
                font=("Khmer OS Battambang", 10, "bold"),
                anchor="w",
            )
            hdr.pack(fill="x")

            act_lbl = tk.Label(
                box,
                text=f"សកម្មភាព៖ {action}",
                fg="#93C5FD",
                bg="#0F172A",
                font=("Consolas", 9, "bold"),
                anchor="w",
            )
            act_lbl.pack(fill="x", pady=(6, 2))

            rsn_lbl = tk.Label(
                box,
                text=reason[:220] or "ត្រូវការការអនុញ្ញាតពីម្ចាស់ម៉ាស៊ីន",
                fg="#E2E8F0",
                bg="#0F172A",
                font=("Khmer OS Battambang", 9),
                wraplength=355,
                justify="left",
                anchor="w",
            )
            rsn_lbl.pack(fill="x", pady=(0, 12))

            btn_row = tk.Frame(box, bg="#0F172A")
            btn_row.pack(fill="x", side="bottom")

            closed = {"done": False}

            def _finish(approved: bool) -> None:
                if closed["done"]:
                    return
                closed["done"] = True
                res_box["approved"] = bool(approved)
                ev.set()
                try:
                    dlg.destroy()
                except Exception:
                    pass

            tk.Button(
                btn_row,
                text="✅ យល់ព្រម",
                command=lambda: _finish(True),
                bg="#16A34A",
                fg="#FFFFFF",
                activebackground="#15803D",
                relief="flat",
                padx=14,
                pady=6,
                font=("Khmer OS Battambang", 9, "bold"),
                cursor="hand2",
            ).pack(side="left", padx=(0, 10))

            tk.Button(
                btn_row,
                text="❌ បោះបង់",
                command=lambda: _finish(False),
                bg="#DC2626",
                fg="#FFFFFF",
                activebackground="#B91C1C",
                relief="flat",
                padx=14,
                pady=6,
                font=("Khmer OS Battambang", 9, "bold"),
                cursor="hand2",
            ).pack(side="left")

            dlg.protocol("WM_DELETE_WINDOW", lambda: _finish(False))

            def _tick() -> None:
                if closed["done"]:
                    return
                rem_var["sec"] -= 1
                if rem_var["sec"] <= 0:
                    _finish(False)
                    return
                try:
                    hdr.configure(text=f"⚠️ សូមបញ្ជាក់ជំហានហានិភ័យ ({rem_var['sec']}s)")
                    dlg.after(1000, _tick)
                except Exception:
                    _finish(False)

            dlg.after(1000, _tick)
        except Exception:
            res_box["approved"] = False
            ev.set()

    def _drain_queue(self) -> None:
        if self._root is None:
            return
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "quit":
                    self._hide_subtitle()
                    self._root.quit()
                    return
                if kind == "status":
                    st, sub, auto_hide, u_txt = payload
                    self._apply_status_ui(st, sub, auto_hide, u_txt)
                elif kind == "live_active":
                    la = bool(payload)
                    self._live_active = la
                    if self._live_btn is not None:
                        self._live_btn.configure(
                            text="💬 Live ON" if la else "💬 Live",
                            bg="#7C3AED" if la else "#2563EB",
                        )
                elif kind == "exec_mode":
                    md = str(payload or "human")
                    self._exec_mode = md
                    if self._mode_btn is not None:
                        self._mode_btn.configure(
                            text="⚡ Fast" if md == "fast" else "🚶 Human",
                            fg="#FACC15" if md == "fast" else "#38BDF8",
                        )
                elif kind == "tts_enabled":
                    te = bool(payload)
                    self._tts_enabled = te
                    if self._tts_btn is not None:
                        self._tts_btn.configure(
                            text="🔊" if te else "🔇",
                            fg="#A78BFA" if te else "#64748B",
                        )
                elif kind == "hands_free":
                    hf = bool(payload)
                    self._hands_free = hf
                    if self._auto_btn is not None:
                        self._auto_btn.configure(
                            bg="#059669" if hf else "#1E293B",
                            fg="#FFFFFF" if hf else "#94A3B8",
                        )
                elif kind == "show":
                    self._visible = True
                    self._root.deiconify()
                    self._root.attributes("-topmost", True)
                elif kind == "hide":
                    self._visible = False
                    self._hide_subtitle()
                    self._root.withdraw()
                elif kind == "hide_sub":
                    self._hide_subtitle()
                elif kind == "confirm":
                    self._show_confirm_dialog(payload)
        except queue.Empty:
            pass
        except Exception:
            pass
        if self._root is not None:
            try:
                self._root.after(45, self._drain_queue)
            except Exception:
                pass

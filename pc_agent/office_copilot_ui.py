"""
pc_agent/office_copilot_ui.py - Auto-Docking Office AI Copilot Sidebar
========================================================================
Built-in `tkinter` + Win32 DPI-safe sidebar that docks smoothly to the right edge
of the active Microsoft Word, Excel, or PowerPoint window, collapsing to a slim
`🤖 AI` handle when minimized and auto-hiding when no Office window is active
(unless pinned via `📌`).

Thread Safety:
  - Runs its own Tk event loop in a daemon thread when started from `pc_agent.py`.
  - ALL AI planning, voice capture, and Win32 COM edits run on background worker
    threads communicating with Tk exclusively through `queue.Queue` + `root.after`.
  - Shares `EXECUTION_LOCK` with Telegram `/pc` and `F9` Voice Widget so mouse,
    keyboard, and Office COM edits never collide.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import desktop_agent as _da
    import live_office as _lo
    import office_bridge as _ob
    import office_copilot_engine as _oce
    import office_presets as _op
    import text_composer_ui as _tcu
    import voice_listener as _vl
    import win32_unicode_input as _wui
except ImportError:
    from pc_agent import desktop_agent as _da  # type: ignore
    from pc_agent import live_office as _lo  # type: ignore
    from pc_agent import office_bridge as _ob  # type: ignore
    from pc_agent import office_copilot_engine as _oce  # type: ignore
    from pc_agent import office_presets as _op  # type: ignore
    from pc_agent import text_composer_ui as _tcu  # type: ignore
    from pc_agent import voice_listener as _vl  # type: ignore
    from pc_agent import win32_unicode_input as _wui  # type: ignore


QUICK_CHIPS_BY_APP: Dict[str, List[Tuple[str, str]]] = {
    "word": [
        ("សង្ខេប", "សូមសង្ខេបអត្ថបទដែលបានជ្រើស ឬឯកសារនេះឱ្យខ្លីច្បាស់។"),
        ("កែអក្ខរាវិរុទ្ធ", "សូមកែអក្ខរាវិរុទ្ធ និងវេយ្យាករណ៍ខ្មែរ/អង់គ្លេសលើអត្ថបទដែលបានជ្រើស។"),
        ("បកប្រែអង់គ្លេស", "សូមបកប្រែអត្ថបទដែលបានជ្រើសទៅជាភាសាអង់គ្លេសធម្មជាតិ។"),
        ("បន្តសរសេរ", "សូមបន្តសរសេរកថាខណ្ឌបន្ទាប់ឱ្យស៊ីចង្វាក់នឹងអត្ថបទខាងលើ។"),
    ],
    "excel": [
        ("បង្កើតរូបមន្ត", "សូមបង្កើតរូបមន្ត Excel សមស្របសម្រាប់ទិន្នន័យដែលបានជ្រើស។"),
        ("វិភាគទិន្នន័យ", "សូមវិភាគទិន្នន័យក្នុងជួរក្រឡាដែលបានជ្រើស និងសង្ខេបចំណុចសំខាន់ៗ។"),
        ("រៀបតារាង", "សូមរៀបចំតារាងឱ្យស្អាត ដាក់ពណ៌ក្បាលតារាង និង AutoFit។"),
        ("បង្កើតក្រាហ្វ", "សូមបង្កើតក្រាហ្វ (Chart) ពីជួរក្រឡាដែលបានជ្រើស។"),
    ],
    "powerpoint": [
        ("កែស្លាយនេះ", "សូមកែសម្រួលអត្ថបទលើស្លាយបច្ចុប្បន្នឱ្យខ្លី ច្បាស់ និងទាក់ទាញ។"),
        ("បន្ថែមស្លាយថ្មី", "សូមបន្ថែមស្លាយថ្មីមួយទៀតដែលស៊ីចង្វាក់នឹងប្រធានបទបទបង្ហាញនេះ។"),
        ("Speaker Notes", "សូមសរសេរ Speaker Notes ជាភាសាខ្មែរសម្រាប់ស្លាយបច្ចុប្បន្ន។"),
        ("សង្ខេប Deck", "សូមសង្ខេបចំណុចសំខាន់ៗនៃបទបង្ហាញទាំងមូល។"),
    ],
}

DEFAULT_SIDEBAR_WIDTH = 370
COLLAPSED_TAB_WIDTH = 44
_APP_BADGE_ICONS = {"word": "📘 Word", "excel": "📗 Excel", "powerpoint": "📙 PowerPoint"}


def _pick_khmer_tk_font() -> str:
    return "Khmer OS Battambang"


def _init_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-monitor DPI aware
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class OfficeCopilotSidebar:
    """
    Non-blocking auto-docking Office AI Copilot Sidebar controller.
    Gracefully degrades to a no-op stub in headless/non-Windows environments or when disabled.
    """

    def __init__(
        self,
        exec_lock: Optional[threading.Lock] = None,
        enabled: bool = True,
        sidebar_width: int = DEFAULT_SIDEBAR_WIDTH,
        hotkey_spec: str = "<ctrl>+<alt>+space",
        initial_mode: str = "human",
        on_log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._exec_lock = exec_lock or threading.Lock()
        self._enabled = bool(enabled)
        self._width = max(300, min(520, int(sidebar_width or DEFAULT_SIDEBAR_WIDTH)))
        self._hotkey_spec = (hotkey_spec or "<ctrl>+<alt>+space").strip()
        self._mode = "fast" if str(initial_mode or "human").lower() == "fast" else "human"
        self._on_log = on_log

        self._tracker = _ob.OfficeWindowTracker()
        self._ui_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._stop_event = threading.Event()
        self._action_stop = threading.Event()
        self._history: List[Dict[str, str]] = []
        self._pending_confirm: Optional[Dict[str, Any]] = None
        self._last_context: Dict[str, Any] = {}
        self._active_kind: str = ""

        self._pinned = False
        self._collapsed = False
        self._force_visible = False
        self._include_screenshot_once = False
        self._doc_mode = "edit"  # Default inside Office Sidebar = edit active document
        self._busy = False
        self._listening = False

        self._root: Any = None
        self._tk_hwnd: int = 0
        self._thread: Optional[threading.Thread] = None
        self._hotkey_mgr: Any = None

    def _log(self, msg: str) -> None:
        if self._on_log is not None:
            try:
                self._on_log(msg)
            except Exception:
                pass

    def start(self) -> Dict[str, Any]:
        if not self._enabled or sys.platform != "win32":
            return {"ui": False, "hotkey": False, "hotkey_spec": self._hotkey_spec}
        if self._thread is not None and self._thread.is_alive():
            return {"ui": True, "hotkey": self._hotkey_mgr is not None, "hotkey_spec": self._hotkey_spec}

        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_tk_loop, name="dara_office_sidebar", daemon=True)
        self._thread.start()

        hk_ok = False
        try:
            self._hotkey_mgr = _vl.GlobalHotkeyManager(
                hotkey_spec=self._hotkey_spec,
                on_trigger=self.toggle_visible_and_focus,
            )
            hk_ok, hk_info = self._hotkey_mgr.start()
            if not hk_ok:
                self._log(f"[OfficeCopilot Hotkey Warning] {hk_info}")
        except Exception as exc:
            self._log(f"[OfficeCopilot Hotkey Warning] {exc}")
            hk_ok = False

        return {"ui": True, "hotkey": hk_ok, "hotkey_spec": self._hotkey_spec}

    def stop(self) -> None:
        self._stop_event.set()
        self._action_stop.set()
        if self._hotkey_mgr is not None:
            try:
                self._hotkey_mgr.stop()
            except Exception:
                pass
            self._hotkey_mgr = None
        self._ui_queue.put(("quit", None))

    def toggle_visible_and_focus(self) -> bool:
        """Toggles Sidebar open/hidden & focuses the chat box (used by hotkey & Tray menu)."""
        self._force_visible = not self._force_visible
        self._collapsed = False
        self._ui_queue.put(("toggle_focus", self._force_visible))
        return self._force_visible

    def request_stop_action(self) -> None:
        self._action_stop.set()
        self._ui_queue.put(("status", "⏹ កំពុងបញ្ឈប់..."))

    def _run_tk_loop(self) -> None:
        _init_windows_dpi_awareness()
        try:
            import tkinter as tk
        except Exception as exc:
            self._log(f"[OfficeCopilot UI Unavailable] {exc}")
            return

        root = tk.Tk()
        self._root = root
        def _tk_err_hook(exc_t: Any, exc_v: Any, exc_tb: Any) -> None:
            import traceback
            self._log(f"[OfficeSidebar TkError] {''.join(traceback.format_exception(exc_t, exc_v, exc_tb, limit=6))}")
        root.report_callback_exception = _tk_err_hook
        root.title("DARA Office AI Copilot")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg="#0F172A")

        font_fam = _tcu.pick_khmer_font(root)
        self._font_fam = font_fam
        f_title = (font_fam, 9, "bold")
        f_body = (font_fam, 9)
        f_small = (font_fam, 8)

        # Main container
        self._main_frame = tk.Frame(root, bg="#0F172A", highlightthickness=1, highlightbackground="#334155")
        self._collapsed_frame = tk.Frame(root, bg="#1E293B", highlightthickness=1, highlightbackground="#38BDF8")

        # Collapsed edge handle (`🤖 AI`)
        btn_expand = tk.Button(
            self._collapsed_frame,
            text="◀\n🤖\nA\nI",
            bg="#1E293B",
            fg="#38BDF8",
            activebackground="#334155",
            relief="flat",
            font=(font_fam, 8, "bold"),
            command=lambda: self._set_collapsed(False),
            cursor="hand2",
        )
        btn_expand.pack(fill="both", expand=True, padx=2, pady=8)

        # 1. Header
        hdr = tk.Frame(self._main_frame, bg="#1E293B", height=38)
        hdr.pack(fill="x", side="top")
        self._badge_var = tk.StringVar(value="🤖 Office AI Copilot")
        tk.Label(
            hdr,
            textvariable=self._badge_var,
            bg="#1E293B",
            fg="#F8FAFC",
            font=f_title,
            anchor="w",
            padx=8,
        ).pack(side="left", fill="x", expand=True)

        self._btn_pin = tk.Button(
            hdr, text="📌", bg="#1E293B", fg="#94A3B8", relief="flat", width=2,
            command=self._toggle_pin, cursor="hand2", font=f_small,
        )
        self._btn_pin.pack(side="right", padx=1)

        self._btn_mode = tk.Button(
            hdr, text="🚶", bg="#1E293B", fg="#38BDF8", relief="flat", width=2,
            command=self._toggle_mode, cursor="hand2", font=f_small,
        )
        self._btn_mode.pack(side="right", padx=1)

        tk.Button(
            hdr, text="▶", bg="#1E293B", fg="#CBD5E1", relief="flat", width=2,
            command=lambda: self._set_collapsed(True), cursor="hand2", font=f_small,
        ).pack(side="right", padx=1)

        tk.Button(
            hdr, text="×", bg="#1E293B", fg="#F87171", relief="flat", width=2,
            command=self._hide_manual, cursor="hand2", font=f_small,
        ).pack(side="right", padx=(1, 4))

        # 2. Quick Action Chips
        self._chips_frame = tk.Frame(self._main_frame, bg="#0F172A", pady=4, padx=6)
        self._chips_frame.pack(fill="x", side="top")
        self._rendered_chips_kind = ""
        self._rebuild_chips("word")

        # 3. Chat History Area + Toolbar
        chat_toolbar = tk.Frame(self._main_frame, bg="#0F172A", padx=6)
        chat_toolbar.pack(fill="x", side="top")
        self._status_var = tk.StringVar(value="រួចរាល់ (Word / Excel / PowerPoint)")
        tk.Label(chat_toolbar, textvariable=self._status_var, bg="#0F172A", fg="#94A3B8", font=f_small, anchor="w").pack(side="left", fill="x", expand=True)
        tk.Button(
            chat_toolbar, text="📋", bg="#0F172A", fg="#94A3B8", relief="flat", font=f_small,
            command=self._copy_last_reply, cursor="hand2",
        ).pack(side="right")
        tk.Button(
            chat_toolbar, text="🧹", bg="#0F172A", fg="#94A3B8", relief="flat", font=f_small,
            command=self._clear_chat, cursor="hand2",
        ).pack(side="right")

        chat_wrap = tk.Frame(self._main_frame, bg="#0F172A", padx=6, pady=2)
        chat_wrap.pack(fill="both", expand=True)
        self._chat_box = tk.Text(
            chat_wrap,
            wrap="word",
            bg="#0B1220",
            fg="#E2E8F0",
            insertbackground="#38BDF8",
            relief="flat",
            font=f_body,
            padx=8,
            pady=8,
            state="disabled",
        )
        sb = tk.Scrollbar(chat_wrap, command=self._chat_box.yview)
        self._chat_box.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._chat_box.pack(side="left", fill="both", expand=True)
        self._chat_box.tag_configure("user", foreground="#7DD3FC", font=f_title)
        self._chat_box.tag_configure("ai", foreground="#F1F5F9", font=f_body)
        self._chat_box.tag_configure("sys", foreground="#FBBF24", font=f_small)

        # 4. Inline Confirmation Bar (hidden unless `needs_confirm=True`)
        self._confirm_bar = tk.Frame(self._main_frame, bg="#451A03", padx=8, pady=6)
        self._confirm_lbl = tk.Label(
            self._confirm_bar, text="", bg="#451A03", fg="#FDE68A",
            font=f_small, wraplength=self._width - 36, justify="left", anchor="w",
        )
        self._confirm_lbl.pack(fill="x", pady=(0, 4))
        c_btns = tk.Frame(self._confirm_bar, bg="#451A03")
        c_btns.pack(fill="x")
        tk.Button(
            c_btns, text="✅ យល់ព្រម", bg="#15803D", fg="#FFFFFF", relief="flat",
            font=f_small, command=self._on_confirm_yes, cursor="hand2", padx=10,
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            c_btns, text="❌ បោះបង់", bg="#B91C1C", fg="#FFFFFF", relief="flat",
            font=f_small, command=self._on_confirm_no, cursor="hand2", padx=10,
        ).pack(side="left")

        # 5. Bottom Input Bar (Multi-line auto-grow 2-6 lines + Right-Click + Ctrl+V/C/X/A)
        in_frame = tk.Frame(self._main_frame, bg="#1E293B", padx=6, pady=6)
        in_frame.pack(fill="x", side="bottom")

        mode_row = tk.Frame(in_frame, bg="#1E293B")
        mode_row.pack(fill="x", pady=(0, 4))
        self._btn_doc_mode = tk.Button(
            mode_row,
            text="✏️ កែឯកសារនេះ",
            bg="#78350F",
            fg="#FDE68A",
            relief="flat",
            font=(font_fam, 7, "bold"),
            padx=6,
            pady=2,
            cursor="hand2",
            command=self._toggle_doc_mode,
        )
        self._btn_doc_mode.pack(side="left", padx=(0, 3))
        self._btn_presets = tk.Button(
            mode_row,
            text="📋 គម្រូ",
            bg="#334155",
            fg="#BAE6FD",
            relief="flat",
            font=(font_fam, 7),
            padx=5,
            pady=2,
            cursor="hand2",
            command=self._show_presets_menu,
        )
        self._btn_presets.pack(side="left", padx=(0, 3))
        self._btn_hist = tk.Button(
            mode_row,
            text="🕒",
            bg="#334155",
            fg="#E2E8F0",
            relief="flat",
            font=f_small,
            padx=5,
            pady=1,
            cursor="hand2",
            command=self._show_history_menu,
        )
        self._btn_hist.pack(side="left", padx=(0, 3))
        tk.Button(
            mode_row,
            text="📂",
            bg="#334155",
            fg="#E2E8F0",
            relief="flat",
            font=f_small,
            padx=5,
            pady=1,
            cursor="hand2",
            command=lambda: _tcu.open_folder_safe(),
        ).pack(side="left")

        self._in_frame = in_frame
        self._input_text = _wui.Win32UnicodeTextBox(
            in_frame,
            on_submit=self._on_send_click,
            font_family=font_fam,
            font_size_pt=10,
            bg_hex="#0F172A",
            fg_hex="#F8FAFC",
            border_hex="#334155",
            height_px=72,
        )
        self._input_text.pack(fill="x", pady=(0, 5))

        btn_row = tk.Frame(in_frame, bg="#1E293B")
        btn_row.pack(fill="x")
        self._btn_eye = tk.Button(
            btn_row, text="👁", bg="#334155", fg="#E2E8F0", relief="flat",
            font=f_small, command=self._toggle_screenshot_flag, cursor="hand2", padx=6,
        )
        self._btn_eye.pack(side="left", padx=(0, 4))
        self._btn_mic = tk.Button(
            btn_row, text="🎙️", bg="#334155", fg="#E2E8F0", relief="flat",
            font=f_small, command=self._on_mic_click, cursor="hand2", padx=6,
        )
        self._btn_mic.pack(side="left", padx=(0, 4))
        tk.Button(
            btn_row, text="⏹", bg="#7F1D1D", fg="#FECACA", relief="flat",
            font=f_small, command=self.request_stop_action, cursor="hand2", padx=6,
        ).pack(side="right", padx=(4, 0))
        tk.Button(
            btn_row, text="➤ ផ្ញើ", bg="#0284C7", fg="#FFFFFF", relief="flat",
            font=f_title, command=self._on_send_click, cursor="hand2", padx=10,
        ).pack(side="right")

        self._main_frame.pack(fill="both", expand=True)
        root.withdraw()
        try:
            root.update_idletasks()
            self._tk_hwnd = int(root.winfo_id())
            if root.winfo_toplevel():
                import win32gui  # type: ignore
                self._tk_hwnd = int(win32gui.GetParent(root.winfo_id()) or root.winfo_id())
        except Exception:
            self._tk_hwnd = 0

        self._append_chat("sys", "💡 ភ្ជាប់ជាមួយ Word / Excel / PowerPoint ដែលកំពុងបើក — វាយ ឬចុច 🎙️ ដើម្បីសួរ ឬបញ្ជា!")
        root.after(80, self._poll_ui_queue)
        root.after(300, self._poll_dock_position)
        try:
            root.mainloop()
        except Exception:
            pass
        finally:
            self._root = None

    def _rebuild_chips(self, kind: str) -> None:
        if kind == self._rendered_chips_kind:
            return
        self._rendered_chips_kind = kind
        for w in self._chips_frame.winfo_children():
            w.destroy()
        chips = QUICK_CHIPS_BY_APP.get(kind, QUICK_CHIPS_BY_APP["word"])
        import tkinter as tk
        for lbl, prompt_txt in chips:
            tk.Button(
                self._chips_frame,
                text=lbl,
                bg="#1E293B",
                fg="#BAE6FD",
                activebackground="#0284C7",
                relief="flat",
                font=(_pick_khmer_tk_font(), 7),
                padx=5,
                pady=2,
                cursor="hand2",
                command=lambda p=prompt_txt: self._submit_prompt(p),
            ).pack(side="left", padx=2)

    def _set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = bool(collapsed)
        if self._collapsed:
            self._main_frame.pack_forget()
            self._collapsed_frame.pack(fill="both", expand=True)
        else:
            self._collapsed_frame.pack_forget()
            self._main_frame.pack(fill="both", expand=True)
        self._poll_dock_position(once=True)

    def _toggle_pin(self) -> None:
        self._pinned = not self._pinned
        self._btn_pin.configure(fg="#38BDF8" if self._pinned else "#94A3B8")

    def _toggle_mode(self) -> None:
        self._mode = "fast" if self._mode == "human" else "human"
        self._btn_mode.configure(text="⚡" if self._mode == "fast" else "🚶")
        self._status_var.set("⚡ Fast Mode" if self._mode == "fast" else "🚶 Human Live Mode")

    def _toggle_doc_mode(self) -> None:
        self._doc_mode = "new" if self._doc_mode == "edit" else "edit"
        if self._doc_mode == "new":
            self._btn_doc_mode.configure(text="📄 បង្កើតថ្មី", bg="#14532D", fg="#BBF7D0")
            self._status_var.set("📄 របៀបបង្កើតឯកសារថ្មី (មិនកែឯកសារចាស់)")
        else:
            self._btn_doc_mode.configure(text="✏️ កែឯកសារនេះ", bg="#78350F", fg="#FDE68A")
            self._status_var.set("✏️ របៀបកែឯកសារកំពុងបើក")

    def _prefill_input(self, txt: str) -> None:
        try:
            self._input_text.set_text(txt)
            self._input_text.focus()
            self._status_var.set("📝 បានបំពេញគម្រូ — កែបន្ថែម រួចចុច «➤ ផ្ញើ»")
        except Exception:
            pass

    def _show_presets_menu(self) -> None:
        import tkinter as tk
        kind_now = self._active_kind or "word"
        menu = tk.Menu(self._root, tearoff=0, bg="#1E293B", fg="#F8FAFC", activebackground="#0284C7", font=(self._font_fam, 8))
        for lbl, tpl in _op.get_presets_for_app(kind_now):
            menu.add_command(label=lbl, command=lambda t=tpl: self._prefill_input(t))
        try:
            menu.tk_popup(self._btn_presets.winfo_rootx(), self._btn_presets.winfo_rooty() - 80)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _show_history_menu(self) -> None:
        import tkinter as tk
        hist = _op.load_command_history()
        menu = tk.Menu(self._root, tearoff=0, bg="#1E293B", fg="#F8FAFC", activebackground="#0284C7", font=(self._font_fam, 8))
        if not hist:
            menu.add_command(label="(មិនទាន់មានប្រវត្តិ)", state="disabled")
        else:
            for item in hist[:20]:
                t_str = str(item.get("text") or "")
                menu.add_command(
                    label=f"[{item.get('target_app', 'auto')}] {t_str[:42]}",
                    command=lambda s=t_str: self._prefill_input(s),
                )
        try:
            menu.tk_popup(self._btn_hist.winfo_rootx(), self._btn_hist.winfo_rooty() - 120)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _hide_manual(self) -> None:
        self._force_visible = False
        self._set_collapsed(True)

    def _toggle_screenshot_flag(self) -> None:
        self._include_screenshot_once = not self._include_screenshot_once
        self._btn_eye.configure(bg="#0284C7" if self._include_screenshot_once else "#334155")

    def _append_chat(self, tag: str, text: str) -> None:
        prefix = "អ្នក៖ " if tag == "user" else ("🤖 AI៖ " if tag == "ai" else "")
        self._chat_box.configure(state="normal")
        self._chat_box.insert("end", f"{prefix}{text}\n\n", tag)
        self._chat_box.see("end")
        self._chat_box.configure(state="disabled")

    def _clear_chat(self) -> None:
        self._history.clear()
        self._pending_confirm = None
        self._confirm_bar.pack_forget()
        self._chat_box.configure(state="normal")
        self._chat_box.delete("1.0", "end")
        self._chat_box.configure(state="disabled")
        self._status_var.set("🧹 បានសម្អាតប្រវត្តិឆាត")

    def _copy_last_reply(self) -> None:
        if not self._history:
            return
        last_ai = self._history[-1].get("ai") or ""
        if last_ai and self._root is not None:
            try:
                self._root.clipboard_clear()
                self._root.clipboard_append(last_ai)
                self._status_var.set("📋 បានចម្លងចម្លើយចុងក្រោយ!")
            except Exception:
                pass

    def _on_enter_key(self, ev: Any) -> Optional[str]:
        if ev.state & 0x0001:  # Shift+Enter inserts newline
            return None
        self._on_send_click()
        return "break"

    def _on_send_click(self) -> None:
        raw = self._input_text.get_text().strip()
        if not raw:
            return
        self._input_text.clear()
        self._submit_prompt(raw)

    def _on_confirm_yes(self) -> None:
        pending = self._pending_confirm
        self._pending_confirm = None
        self._confirm_bar.pack_forget()
        if not pending:
            return
        self._run_action_async(pending["kind"], pending["action"], pending["params"])

    def _on_confirm_no(self) -> None:
        self._pending_confirm = None
        self._confirm_bar.pack_forget()
        self._append_chat("sys", "❌ បានបោះបង់សកម្មភាពនេះហើយ។")

    def _on_mic_click(self) -> None:
        if self._listening or self._busy:
            return
        self._listening = True
        self._btn_mic.configure(bg="#DC2626")
        self._status_var.set("🔴 កំពុងស្ដាប់សំឡេង...")

        def _rec_worker() -> None:
            try:
                rec = _vl.LocalMicrophoneRecorder(max_seconds=15.0, silence_timeout_sec=1.2)
                ok_r, wav_bytes, err_r = rec.record_until_silence()
                if not ok_r or not wav_bytes:
                    self._ui_queue.put(("mic_done", (False, "", err_r or "ស្ដាប់មិនច្បាស់")))
                    return
                ok_g, goal_txt, _stt_err = _da.parse_audio_command_to_goal(wav_bytes)
                self._ui_queue.put(("mic_done", (ok_g, goal_txt or "", _stt_err or "")))
            except Exception as exc:
                self._ui_queue.put(("mic_done", (False, "", str(exc)[:100])))

        threading.Thread(target=_rec_worker, name="dara_sidebar_mic", daemon=True).start()

    def _submit_prompt(self, user_text: str) -> None:
        if self._busy:
            self._status_var.set("⏳ កំពុងដំណើរការ... សូមរង់ចាំ ឬចុច ⏹")
            return
        self._busy = True
        self._action_stop.clear()
        use_shot = self._include_screenshot_once
        self._include_screenshot_once = False
        self._btn_eye.configure(bg="#334155")
        self._append_chat("user", user_text)
        self._status_var.set("🧠 កំពុងគិត & អានឯកសារ...")

        kind_now = self._active_kind or (self._tracker.get_last_connected().get("kind") or "")
        doc_mode_now = self._doc_mode
        speed_mode_now = self._mode
        _op.append_command_history(user_text, target_app=kind_now or "auto", doc_mode=doc_mode_now, speed_mode=speed_mode_now)
        hist_copy = list(self._history[-6:])

        if doc_mode_now == "new":
            def _create_worker() -> None:
                t0 = time.monotonic()
                try:
                    plan = _oce.plan_document_from_wish(
                        prompt=user_text,
                        target_app=kind_now or "auto",
                        doc_mode="new",
                        preferences={"speed_mode": speed_mode_now},
                    )
                    plan_ms = int(round((time.monotonic() - t0) * 1000))
                    if not plan.get("ok") or not plan.get("jobs"):
                        self._ui_queue.put(("exec_done", {"ok": False, "error": plan.get("reply_kh") or "Planning failed"}))
                        return
                    if not self._exec_lock.acquire(timeout=2.5):
                        self._ui_queue.put(("exec_done", {"ok": False, "error": "⏳ ប្រព័ន្ធកំពុងជាប់ការងារផ្សេង — សូមរង់ចាំបន្តិច!"}))
                        return
                    try:
                        msgs: List[str] = []
                        for idx, job in enumerate(plan["jobs"], start=1):
                            res = _lo.run_office_create_job(
                                job=job,
                                execution_mode=speed_mode_now,
                                doc_mode="new",
                                goal=user_text,
                                stop_event=self._action_stop,
                                progress_fn=lambda m: self._ui_queue.put(("status", m)),
                                plan_ms=plan_ms if idx == 1 else 0,
                                log_fn=self._log,
                            )
                            if res.get("aborted"):
                                self._ui_queue.put(("exec_done", {"ok": False, "aborted": True}))
                                return
                            if not res.get("ok"):
                                self._ui_queue.put(("exec_done", {"ok": False, "error": res.get("result") or "Create failed"}))
                                return
                            msgs.append(str(res.get("result") or "OK"))
                        self._ui_queue.put(("exec_done", {"ok": True, "summary": " | ".join(msgs)}))
                    finally:
                        self._exec_lock.release()
                except Exception as exc:
                    self._ui_queue.put(("exec_done", {"ok": False, "error": str(exc)[:140]}))

            threading.Thread(target=_create_worker, name="dara_sidebar_create", daemon=True).start()
            return

        def _plan_worker() -> None:
            try:
                ctx = _ob.read_office_context(kind_now) if kind_now else {"kind": "", "ok": False}
                shot_bytes = None
                if use_shot:
                    try:
                        shot_bytes, _w, _h = _da.capture_screen_jpeg(max_width=1280, quality=72)
                    except Exception:
                        shot_bytes = None
                plan = _oce.plan_office_copilot_turn(
                    user_text=user_text,
                    context=ctx,
                    history=hist_copy,
                    screenshot_jpeg=shot_bytes,
                )
                self._ui_queue.put(("plan_done", (user_text, kind_now, ctx, plan)))
            except Exception as exc:
                self._ui_queue.put(("plan_done", (user_text, kind_now, {}, {
                    "ok": False, "reply_kh": f"⚠️ Error: {str(exc)[:120]}", "action": "answer", "params": {}, "needs_confirm": False,
                })))

        threading.Thread(target=_plan_worker, name="dara_sidebar_plan", daemon=True).start()

    def _run_action_async(self, kind: str, action: str, params: Dict[str, Any]) -> None:
        self._busy = True
        self._action_stop.clear()
        self._status_var.set(f"⚙️ កំពុងអនុវត្ត {action}...")

        def _exec_worker() -> None:
            if not self._exec_lock.acquire(timeout=2.0):
                self._ui_queue.put(("exec_done", {"ok": False, "error": "⏳ ប្រព័ន្ធកំពុងជាប់ការងារ Telegram /pc ឬ F9 — សូមរង់ចាំបន្តិច!"}))
                return
            try:
                res = _ob.execute_office_action(
                    kind=kind,
                    action=action,
                    params=params,
                    mode=self._mode,
                    stop_event=self._action_stop,
                )
                self._ui_queue.put(("exec_done", res))
            finally:
                self._exec_lock.release()

        threading.Thread(target=_exec_worker, name="dara_sidebar_exec", daemon=True).start()

    def _poll_ui_queue(self) -> None:
        if self._root is None or self._stop_event.is_set():
            if self._root is not None:
                try:
                    self._root.destroy()
                except Exception:
                    pass
            return
        try:
            while True:
                evt, payload = self._ui_queue.get_nowait()
                if evt == "quit":
                    self._root.destroy()
                    return
                if evt == "toggle_focus":
                    if payload:
                        self._set_collapsed(False)
                        self._root.deiconify()
                        self._root.lift()
                        try:
                            self._root.after(20, self._input_text.focus)
                        except Exception:
                            pass
                    else:
                        self._root.withdraw()
                elif evt == "status":
                    self._status_var.set(str(payload))
                elif evt == "mic_done":
                    self._listening = False
                    self._btn_mic.configure(bg="#334155")
                    ok_r, heard, err_r = payload
                    if ok_r and heard:
                        self._submit_prompt(heard)
                    else:
                        self._status_var.set(f"⚠️ {err_r or 'ស្ដាប់មិនច្បាស់'}")
                elif evt == "plan_done":
                    user_text, kind_now, ctx, plan = payload
                    self._last_context = ctx if isinstance(ctx, dict) else {}
                    reply_kh = str(plan.get("reply_kh") or "")
                    if reply_kh:
                        self._append_chat("ai", reply_kh)
                        self._history.append({"user": user_text, "ai": reply_kh})
                        self._history = self._history[-12:]
                    if plan.get("needs_confirm") and plan.get("action") != "answer":
                        self._busy = False
                        self._pending_confirm = {
                            "kind": kind_now,
                            "action": plan["action"],
                            "params": plan.get("params") or {},
                        }
                        self._confirm_lbl.configure(text=f"⚠️ {plan.get('confirm_summary_kh') or reply_kh}")
                        self._confirm_bar.pack(fill="x", side="bottom", before=self._in_frame)
                        self._status_var.set("រង់ចាំការបញ្ជាក់...")
                    elif plan.get("ok") and plan.get("action") and plan["action"] != "answer" and kind_now:
                        self._run_action_async(kind_now, plan["action"], plan.get("params") or {})
                    else:
                        self._busy = False
                        self._status_var.set("រួចរាល់")
                elif evt == "exec_done":
                    self._busy = False
                    res = payload or {}
                    if res.get("ok"):
                        self._status_var.set(f"✅ {res.get('summary') or 'រួចរាល់'}")
                    elif res.get("aborted"):
                        self._status_var.set("⏹ បានបញ្ឈប់")
                    else:
                        self._append_chat("sys", f"⚠️ {res.get('error') or 'Action failed'}")
                        self._status_var.set("⚠️ មានបញ្ហា")
        except queue.Empty:
            pass
        if self._root is not None:
            self._root.after(70, self._poll_ui_queue)

    def _poll_dock_position(self, once: bool = False) -> None:
        if self._root is None or self._stop_event.is_set():
            return
        own_ids = [self._tk_hwnd] if self._tk_hwnd else []
        info = self._tracker.poll(own_hwnds=own_ids)
        kind = info.get("kind") or ""
        alive = bool(info.get("alive"))
        visible_wanted = self._pinned or self._force_visible or bool(info.get("focused")) or bool(info.get("sidebar_focused"))

        if alive and kind and visible_wanted:
            self._active_kind = kind
            self._rebuild_chips(kind)
            lbl_prefix = _APP_BADGE_ICONS.get(kind, "🤖 Office")
            short_title = str(info.get("title") or "").split(" - ")[0][:24]
            self._badge_var.set(f"{lbl_prefix}: {short_title}" if short_title else lbl_prefix)

            l, t, r, b = info.get("rect") or (0, 0, 1280, 720)
            h = max(320, b - t - 42)
            w = COLLAPSED_TAB_WIDTH if self._collapsed else self._width
            x = max(0, r - w - 8)
            y = max(0, t + 34)
            try:
                self._root.geometry(f"{w}x{h}+{x}+{y}")
                self._root.deiconify()
            except Exception:
                pass
        elif not self._pinned and not self._force_visible:
            try:
                self._root.withdraw()
            except Exception:
                pass

        if not once and self._root is not None:
            self._root.after(300, self._poll_dock_position)

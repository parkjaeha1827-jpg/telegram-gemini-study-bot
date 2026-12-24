"""
pc_agent/text_composer_ui.py - Reusable Multi-Line Khmer Composer & Quick Drawer
================================================================================
Provides:
  - `pick_khmer_font(root)`: prefers `Khmer OS Battambang`, fallback `Leelawadee UI` -> `Segoe UI`
  - `attach_text_edit_bindings(widget, on_send, min_lines=2, max_lines=6)`:
      auto-grow 2-6 lines, `Ctrl+V/C/X/A`, right-click Cut/Copy/Paste menu,
      `Enter` sends, `Shift+Enter` newline
  - `open_folder_safe(folder_path)`: opens output folder inside `PC_ALLOWED_DIRS`
  - `StandaloneTextCommandDrawer`: Always-on-Top standalone Quick Text Command Drawer
    usable even when Microsoft Office is closed, sharing `EXECUTION_LOCK` with Telegram
    `/pc`, `F9` Voice Widget, and Office AI Copilot Sidebar.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import app_launcher as _al
    import attachment_loader as _aload
    import deep_writer as _dw
    import live_office as _lo
    import office_bridge as _ob
    import office_copilot_engine as _oce
    import office_presets as _op
    import pdf_importer as _pdfi
    import pc_universal_controller as _puc
    import telegram_desktop_controller as _tg
    import voice_listener as _vl
    import win32_unicode_input as _wui
except ImportError:
    from pc_agent import app_launcher as _al  # type: ignore
    from pc_agent import attachment_loader as _aload  # type: ignore
    from pc_agent import deep_writer as _dw  # type: ignore
    from pc_agent import live_office as _lo  # type: ignore
    from pc_agent import office_bridge as _ob  # type: ignore
    from pc_agent import office_copilot_engine as _oce  # type: ignore
    from pc_agent import office_presets as _op  # type: ignore
    from pc_agent import pdf_importer as _pdfi  # type: ignore
    from pc_agent import pc_universal_controller as _puc  # type: ignore
    from pc_agent import telegram_desktop_controller as _tg  # type: ignore
    from pc_agent import voice_listener as _vl  # type: ignore
    from pc_agent import win32_unicode_input as _wui  # type: ignore


FONT_CANDIDATES = ("Khmer OS Battambang", "Leelawadee UI", "Segoe UI")


def pick_khmer_font(root: Any = None) -> str:
    """Picks `Khmer OS Battambang` if available, falling back to `Leelawadee UI` / `Segoe UI`."""
    if root is not None:
        try:
            import tkinter.font as tkfont
            fams = {f.lower() for f in tkfont.families(root)}
            for cand in FONT_CANDIDATES:
                if cand.lower() in fams:
                    return cand
        except Exception:
            pass
    return FONT_CANDIDATES[0]


def open_folder_safe(folder_path: Optional[str] = None) -> bool:
    """Opens the configured output folder cleanly in Windows Explorer."""
    target = os.path.abspath(folder_path or _op.get_default_output_folder())
    try:
        os.makedirs(target, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(target)  # type: ignore[attr-defined]
            return True
        if sys.platform == "win32":
            subprocess.Popen(["explorer.exe", target])
            return True
    except Exception:
        return False
    return False


def attach_text_edit_bindings(
    text_widget: Any,
    on_send: Optional[Callable[[], None]] = None,
    min_lines: int = 2,
    max_lines: int = 6,
    font_family: str = "Khmer OS Battambang",
) -> None:
    """
    Enhances a `tkinter.Text` widget with:
      - Auto-grow height between `min_lines` and `max_lines`
      - Explicit `Ctrl+V / C / X / A` (handles lower/upper keysyms)
      - Right-click context menu (Cut / Copy / Paste / Select All)
      - `Enter` to send, `Shift+Enter` for newline
    """
    import tkinter as tk

    def _resize_height(_ev: Any = None) -> None:
        try:
            raw = text_widget.get("1.0", "end-1c")
            explicit_lines = raw.count("\n") + 1
            wrapped_est = sum(max(1, (len(line) // 42) + 1) for line in raw.split("\n"))
            desired = max(min_lines, min(max_lines, max(explicit_lines, wrapped_est)))
            text_widget.configure(height=desired)
        except Exception:
            pass

    def _do_select_all(_ev: Any = None) -> str:
        try:
            text_widget.tag_add("sel", "1.0", "end-1c")
            text_widget.mark_set("insert", "end-1c")
        except Exception:
            pass
        return "break"

    def _do_cut(_ev: Any = None) -> str:
        try:
            text_widget.event_generate("<<Cut>>")
            text_widget.after(10, _resize_height)
        except Exception:
            pass
        return "break"

    def _do_copy(_ev: Any = None) -> str:
        try:
            text_widget.event_generate("<<Copy>>")
        except Exception:
            pass
        return "break"

    def _do_paste(_ev: Any = None) -> str:
        try:
            text_widget.event_generate("<<Paste>>")
            text_widget.after(15, _resize_height)
        except Exception:
            pass
        return "break"

    def _on_return(ev: Any) -> Optional[str]:
        if ev.state & 0x0001:  # Shift+Enter inserts newline
            text_widget.after(10, _resize_height)
            return None
        if on_send is not None:
            on_send()
            text_widget.after(10, _resize_height)
            return "break"
        return None

    menu = tk.Menu(text_widget, tearoff=0, bg="#1E293B", fg="#F8FAFC", activebackground="#0284C7", font=(font_family, 9))
    menu.add_command(label="✂️ កាត់ (Cut)", command=_do_cut)
    menu.add_command(label="📋 ចម្លង (Copy)", command=_do_copy)
    menu.add_command(label="📥 បិទភ្ជាប់ (Paste)", command=_do_paste)
    menu.add_separator()
    menu.add_command(label="☑️ ជ្រើសទាំងអស់ (Select All)", command=_do_select_all)

    def _popup(ev: Any) -> None:
        try:
            menu.tk_popup(ev.x_root, ev.y_root)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    text_widget.bind("<Return>", _on_return)
    text_widget.bind("<KeyRelease>", _resize_height)
    text_widget.bind("<<Paste>>", lambda _e: text_widget.after(15, _resize_height), add="+")
    text_widget.bind("<Control-a>", _do_select_all)
    text_widget.bind("<Control-A>", _do_select_all)
    text_widget.bind("<Control-c>", _do_copy)
    text_widget.bind("<Control-C>", _do_copy)
    text_widget.bind("<Control-x>", _do_cut)
    text_widget.bind("<Control-X>", _do_cut)
    text_widget.bind("<Control-v>", _do_paste)
    text_widget.bind("<Control-V>", _do_paste)
    text_widget.bind("<Button-3>", _popup)
    _resize_height()


class StandaloneTextCommandDrawer:
    """
    Standalone Always-on-Top Quick Text Command Drawer usable even when NO Microsoft
    Office window is open. Supports:
      - Target App Pills: `🤖 Auto` | `📘 Word` | `📗 Excel` | `📙 PowerPoint`
      - Action Mode Toggle: `📄 បង្កើតថ្មី` (`new`) | `✏️ កែឯកសារកំពុងបើក` (`edit`)
      - Execution Speed: `🚶 Human` | `⚡ Fast`
      - Quick Khmer Presets (click pre-fills composer WITHOUT auto-sending)
      - Persistent last-20 command history (`pc_agent/command_history.json`)
      - Multi-file sequential execution under shared `EXECUTION_LOCK`
      - Global hotkey (`PC_TEXT_COMMAND_HOTKEY`, default `<ctrl>+<alt>+k`)
    """

    def __init__(
        self,
        exec_lock: Optional[threading.Lock] = None,
        enabled: bool = True,
        hotkey_spec: str = "<ctrl>+<alt>+k",
        initial_speed_mode: str = "human",
        history_path: Optional[str] = None,
        on_log: Optional[Callable[[str], None]] = None,
        on_status_change: Optional[Callable[[str, str], None]] = None,
        on_visibility_change: Optional[Callable[[bool], None]] = None,
    ) -> None:
        self._exec_lock = exec_lock or threading.Lock()
        self._enabled = bool(enabled)
        self._hotkey_spec = (hotkey_spec or "<ctrl>+<alt>+k").strip()
        self._speed_mode = "fast" if str(initial_speed_mode or "human").lower() == "fast" else "human"
        self._history_path = history_path
        self._on_log = on_log
        self._on_status_change = on_status_change
        self._on_visibility_change = on_visibility_change

        self._target_app = "auto"
        self._doc_mode = "new"  # Auto-switches to `edit` once an Office doc is created or detected!
        self._last_doc_name = ""
        self._last_target_app = ""
        self._selected_doc_name = ""
        self._open_docs: List[str] = []
        self._attachments: List[Dict[str, Any]] = []
        self._last_source_attachments: List[Dict[str, Any]] = []
        self._attachment_mode: str = "replica"  # Default: strict 1:1 verbatim replica!
        self._pdf_word_mode: str = "exact_image"    # "exact_image" (DEFAULT!) | "ai_editable" | "word_native_en" | "summary"
        self._pdf_excel_mode: str = "excel_tables"  # "excel_tables" | "summary"
        self._pdf_ppt_mode: str = "exact_image"     # "exact_image" (DEFAULT!) | "ai_editable"
        self._quality_mode: str = "deep"            # "deep" (🧠 គិតជ្រៅ & ពិត) | "fast"
        self._include_conclusion: bool = False      # Default OFF — NEVER force conclusion!
        self._quality_btn: Any = None
        self._conc_var: Any = None
        self._pending_pdf_conflict: Optional[Dict[str, Any]] = None
        self._pdf_conflict_bar: Any = None
        self._pdf_conflict_lbl: Any = None
        self._att_strip: Any = None
        self._att_btn: Any = None
        self._drop_target: Any = None
        self._pending_tg_confirm: Optional[Dict[str, Any]] = None
        self._pending_office_confirm: Optional[Dict[str, Any]] = None
        self._state_lock = threading.Lock()
        self._job_seq = 0
        self._busy = False
        self._visible = False

        self._stop_event = threading.Event()
        self._action_stop = threading.Event()
        self._ui_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._hotkey_mgr: Any = None
        self._root: Any = None
        self._status_bar: Any = None
        self._btn_row: Any = None
        self._doc_combo: Any = None
        self._doc_combo_var: Any = None
        self._office_confirm_bar: Any = None
        self._office_confirm_lbl: Any = None

    @property
    def visible(self) -> bool:
        return self._visible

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
        self._thread = threading.Thread(target=self._run_tk_loop, name="dara_text_drawer", daemon=True)
        self._thread.start()

        hk_ok = False
        try:
            self._hotkey_mgr = _vl.GlobalHotkeyManager(
                hotkey_spec=self._hotkey_spec,
                on_trigger=self.open_and_focus,
            )
            hk_ok, hk_info = self._hotkey_mgr.start()
            if not hk_ok:
                self._log(f"[TextDrawer Hotkey Warning] {hk_info}")
        except Exception as exc:
            self._log(f"[TextDrawer Hotkey Warning] {exc}")
            hk_ok = False

        return {"ui": True, "hotkey": hk_ok, "hotkey_spec": self._hotkey_spec}

    def stop(self) -> None:
        self._stop_event.set()
        self._action_stop.set()
        try:
            self.clear_attachments()
        except Exception:
            pass
        if self._hotkey_mgr is not None:
            try:
                self._hotkey_mgr.stop()
            except Exception:
                pass
            self._hotkey_mgr = None
        self._ui_queue.put(("quit", None))

    def open_and_focus(self) -> bool:
        self._visible = True
        self._ui_queue.put(("show_focus", None))
        return True

    def hide(self) -> None:
        self._visible = False
        self._ui_queue.put(("hide", None))

    def toggle(self) -> bool:
        if self._visible:
            self.hide()
            return False
        return self.open_and_focus()

    def _emit_ui(self, kind: str, payload: Any, job_seq: Optional[int] = None) -> bool:
        """Queues a UI update only if `job_seq` still matches the active request generation."""
        if job_seq is not None:
            with self._state_lock:
                if job_seq != self._job_seq:
                    return False
        self._ui_queue.put((kind, payload))
        return True

    def _drain_worker_ui_events(self) -> None:
        """Drops stale queued worker events while keeping lifecycle events (`quit`/`hide`/`show_focus`)."""
        keep: List[Tuple[str, Any]] = []
        worker_kinds = {"status", "done", "sticky_doc", "retain_source", "tg_confirm", "office_confirm", "worker_done"}
        while True:
            try:
                item = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if item[0] not in worker_kinds:
                keep.append(item)
        for item in keep:
            self._ui_queue.put(item)

    def _restore_send_button(self, busy: bool = False) -> None:
        try:
            btn = getattr(self, "_send_btn", None)
            if btn is None:
                return
            if busy:
                btn.configure(text="⏳ កំពុងធ្វើ...", state="disabled", bg="#0369A1")
            else:
                btn.configure(text="➤ បង្កើត/ផ្ញើ", state="normal", bg="#0284C7")
        except Exception:
            pass

    def request_stop_action(self) -> None:
        """Cancels current request instantly (`< 1s`), bumps `job_seq`, unlocks UI & drops stale events."""
        self._action_stop.set()
        msg = "⏹ បានបញ្ឈប់ — រួចរាល់សម្រាប់បញ្ជាថ្មី"
        with self._state_lock:
            self._job_seq += 1
            self._busy = False
            self._pending_office_confirm = None
            self._drain_worker_ui_events()
        if self._thread is not None and threading.current_thread() is self._thread:
            self._hide_office_confirm_bar()
            self._restore_send_button(busy=False)
            self._set_status(msg, "ready")
        else:
            self._ui_queue.put(("cancel_reset", msg))

    def _run_tk_loop(self) -> None:
        try:
            import tkinter as tk
            from tkinter import ttk
        except Exception as exc:
            self._log(f"[TextDrawer UI Unavailable] {exc}")
            return

        root = tk.Tk()
        self._root = root
        font_fam = pick_khmer_font(root)
        f_title = (font_fam, 10, "bold")
        f_body = (font_fam, 10)
        f_small = (font_fam, 8)
        f_small_b = (font_fam, 8, "bold")

        root.title("DARA — វាយបញ្ជាបង្កើតឯកសារ (Word / Excel / PowerPoint)")
        root.attributes("-topmost", True)
        root.configure(bg="#0F172A")
        root.resizable(True, True)
        root.minsize(790, 390)
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        w, h = 820, 445
        root.geometry(f"{w}x{h}+{max(20, (sw - w) // 2)}+{max(40, (sh - h) // 3)}")
        root.protocol("WM_DELETE_WINDOW", self.hide)

        # 0. ALWAYS-VISIBLE Status Bar — MUST be packed FIRST (`side="bottom"`) so Tk NEVER clips it!
        self._default_status_text = "🟢 រួចរាល់ — ជ្រើសកម្មវិធី ឬសរសេរបញ្ជាខាងលើ"
        self._status_var = tk.StringVar(value=self._default_status_text)
        status_bar = tk.Frame(
            root,
            bg="#0B1220",
            padx=4,
            pady=2,
            highlightbackground="#38BDF8",
            highlightthickness=1,
            bd=0,
        )
        status_bar.pack(fill="x", side="bottom")
        self._status_bar = status_bar
        self._status_lbl = tk.Label(
            status_bar,
            text=self._default_status_text,
            bg="#0B1220",
            fg="#E2E8F0",
            font=(font_fam, 9),
            height=2,
            anchor="w",
            wraplength=730,
            justify="left",
            padx=8,
            pady=4,
        )
        self._status_lbl.pack(fill="x", expand=True)
        status_bar.bind("<Configure>", lambda e: self._status_lbl.configure(wraplength=max(320, int(e.width) - 24)))

        # 0B. Inline Telegram Send Confirmation Bar (hidden unless `needs_send_confirm=True`)
        self._tg_confirm_bar = tk.Frame(
            root,
            bg="#1E3A8A",
            padx=10,
            pady=6,
            highlightbackground="#60A5FA",
            highlightthickness=1,
        )
        self._tg_confirm_lbl = tk.Label(
            self._tg_confirm_bar,
            text="",
            bg="#1E3A8A",
            fg="#F8FAFC",
            font=(font_fam, 8, "bold"),
            anchor="w",
            justify="left",
            wraplength=710,
        )
        self._tg_confirm_lbl.pack(fill="x", pady=(0, 4))
        tg_c_btns = tk.Frame(self._tg_confirm_bar, bg="#1E3A8A")
        tg_c_btns.pack(fill="x")
        tk.Button(
            tg_c_btns, text="✅ ផ្ញើសារឥឡូវ", bg="#16A34A", fg="#FFFFFF", relief="flat",
            padx=10, pady=3, font=f_small_b, cursor="hand2", command=self._on_tg_confirm_send,
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            tg_c_btns, text="🧹 សម្អាតប្រអប់សារ", bg="#334155", fg="#E2E8F0", relief="flat",
            padx=10, pady=3, font=f_small, cursor="hand2", command=self._on_tg_clear_box,
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            tg_c_btns, text="❌ បោះបង់", bg="#DC2626", fg="#FFFFFF", relief="flat",
            padx=10, pady=3, font=f_small_b, cursor="hand2", command=self._on_tg_cancel_send,
        ).pack(side="left")

        # 0C. Inline Office Destructive-Edit Confirmation Bar (Word replace_all_rich / overwrite confirms)
        self._office_confirm_bar = tk.Frame(
            root,
            bg="#78350F",
            padx=10,
            pady=6,
            highlightbackground="#FBBF24",
            highlightthickness=1,
        )
        self._office_confirm_lbl = tk.Label(
            self._office_confirm_bar,
            text="",
            bg="#78350F",
            fg="#FEF3C7",
            font=(font_fam, 8, "bold"),
            anchor="w",
            justify="left",
            wraplength=710,
        )
        self._office_confirm_lbl.pack(fill="x", pady=(0, 4))
        off_c_btns = tk.Frame(self._office_confirm_bar, bg="#78350F")
        off_c_btns.pack(fill="x")
        tk.Button(
            off_c_btns, text="✅ យល់ព្រមជំនួស", bg="#16A34A", fg="#FFFFFF", relief="flat",
            padx=10, pady=3, font=f_small_b, cursor="hand2", command=self._on_office_confirm_apply,
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            off_c_btns, text="❌ បោះបង់", bg="#DC2626", fg="#FFFFFF", relief="flat",
            padx=10, pady=3, font=f_small_b, cursor="hand2", command=self._on_office_confirm_cancel,
        ).pack(side="left")

        # 0D. Inline PDF New-vs-Append Conflict Bar (prevents accidental append onto open Document1!)
        self._pdf_conflict_bar = tk.Frame(
            root,
            bg="#312E81",
            padx=10,
            pady=6,
            highlightbackground="#818CF8",
            highlightthickness=1,
        )
        self._pdf_conflict_lbl = tk.Label(
            self._pdf_conflict_bar,
            text="",
            bg="#312E81",
            fg="#EEF2FF",
            font=(font_fam, 8, "bold"),
            anchor="w",
            justify="left",
            wraplength=710,
        )
        self._pdf_conflict_lbl.pack(fill="x", pady=(0, 4))
        pc_btns = tk.Frame(self._pdf_conflict_bar, bg="#312E81")
        pc_btns.pack(fill="x")
        tk.Button(
            pc_btns, text="📄 នាំចូលទៅឯកសារថ្មី", bg="#16A34A", fg="#FFFFFF", relief="flat",
            padx=9, pady=3, font=f_small_b, cursor="hand2", command=lambda: self._resolve_pdf_conflict("new"),
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            pc_btns, text="➕ បន្ថែមចូលឯកសារកំពុងបើក", bg="#B45309", fg="#FFFFFF", relief="flat",
            padx=9, pady=3, font=f_small_b, cursor="hand2", command=lambda: self._resolve_pdf_conflict("edit"),
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            pc_btns, text="❌ បោះបង់", bg="#DC2626", fg="#FFFFFF", relief="flat",
            padx=9, pady=3, font=f_small_b, cursor="hand2", command=lambda: self._resolve_pdf_conflict("cancel"),
        ).pack(side="left")

        # 1. Header (`side="top"`)
        hdr = tk.Frame(root, bg="#1E293B", padx=10, pady=5)
        hdr.pack(fill="x", side="top")
        self._hdr_bar = hdr
        tk.Label(
            hdr,
            text="⌨️ សរសេរបំណង ឬពាក្យបញ្ជា (Word / Excel / PowerPoint)",
            bg="#1E293B",
            fg="#F8FAFC",
            font=f_title,
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        tk.Label(hdr, text=self._hotkey_spec, bg="#0F172A", fg="#94A3B8", font=("Consolas", 8), padx=5, pady=2).pack(side="right", padx=(6, 0))

        # 2A. Selector Row 1: Target App Pills
        sel_row1 = tk.Frame(root, bg="#0F172A", padx=10)
        sel_row1.pack(fill="x", side="top", pady=(6, 3))
        self._sel_row1 = sel_row1

        self._app_btns: Dict[str, Any] = {}
        app_defs = [
            ("auto", "🤖 Auto"),
            ("word", "📘 Word"),
            ("excel", "📗 Excel"),
            ("powerpoint", "📙 PowerPoint"),
            ("telegram", "✈️ Telegram"),
            ("pc", "🖥️ PC"),
        ]
        for app_key, app_lbl in app_defs:
            btn = tk.Button(
                sel_row1,
                text=app_lbl,
                relief="flat",
                padx=8,
                pady=3,
                font=f_small_b,
                cursor="hand2",
                command=lambda k=app_key: self._set_target_app(k),
            )
            btn.pack(side="left", padx=(0, 5))
            self._app_btns[app_key] = btn

        # 2B. Selector Row 2: Action Mode Toggle + Open-Document Picker + Refresh + Speed Toggle (`Human / Fast`)
        sel_row2 = tk.Frame(root, bg="#0F172A", padx=10)
        sel_row2.pack(fill="x", side="top", pady=(2, 4))
        self._sel_row2 = sel_row2
        tk.Label(sel_row2, text="របៀប៖", bg="#0F172A", fg="#94A3B8", font=f_small).pack(side="left", padx=(0, 4))
        self._mode_new_btn = tk.Button(
            sel_row2,
            text="📄 បង្កើតថ្មី",
            relief="flat",
            padx=7,
            pady=3,
            font=f_small_b,
            cursor="hand2",
            command=lambda: self._set_doc_mode("new"),
        )
        self._mode_new_btn.pack(side="left", padx=(0, 4))
        self._mode_edit_btn = tk.Button(
            sel_row2,
            text="✏️ កែឯកសារកំពុងបើក",
            relief="flat",
            padx=7,
            pady=3,
            font=f_small_b,
            cursor="hand2",
            command=lambda: self._set_doc_mode("edit"),
        )
        self._mode_edit_btn.pack(side="left", padx=(0, 6))
        self._mode_btn = self._mode_new_btn  # Backward compat alias

        tk.Label(sel_row2, text="ឯកសារ៖", bg="#0F172A", fg="#94A3B8", font=f_small).pack(side="left", padx=(0, 3))
        self._doc_combo_var = tk.StringVar(value="(ស្វ័យប្រវត្តិ)")
        self._doc_combo = ttk.Combobox(
            sel_row2,
            textvariable=self._doc_combo_var,
            state="readonly",
            width=15,
            font=(font_fam, 8),
        )
        self._doc_combo["values"] = ["(ស្វ័យប្រវត្តិ)"]
        self._doc_combo.pack(side="left", padx=(0, 3))
        self._doc_combo.bind("<<ComboboxSelected>>", self._on_doc_combo_selected)
        tk.Button(
            sel_row2,
            text="🔄",
            bg="#1E293B",
            fg="#E2E8F0",
            activebackground="#334155",
            relief="flat",
            padx=5,
            pady=2,
            font=f_small_b,
            cursor="hand2",
            command=self._refresh_open_docs_async,
        ).pack(side="left", padx=(0, 4))

        self._speed_btn = tk.Button(
            sel_row2,
            text="⚡ Fast" if self._speed_mode == "fast" else "🚶 Human",
            relief="flat",
            width=9,
            padx=6,
            pady=3,
            font=f_small_b,
            cursor="hand2",
            command=self._toggle_speed_mode,
        )
        self._speed_btn.pack(side="right")

        # 3. Quick Khmer Presets Bar + Attach Image/PDF Button (click pre-fills ONLY, never auto-sends!)
        preset_wrap = tk.Frame(root, bg="#0F172A", padx=12)
        preset_wrap.pack(fill="x", side="top", pady=(0, 4))
        self._preset_wrap = preset_wrap
        tk.Label(preset_wrap, text="គម្រូ៖", bg="#0F172A", fg="#94A3B8", font=f_small).pack(side="left", padx=(0, 6))
        self._presets_frame = tk.Frame(preset_wrap, bg="#0F172A")
        self._presets_frame.pack(side="left", fill="x", expand=True)
        self._att_btn = tk.Button(
            preset_wrap,
            text="📎 ភ្ជាប់រូប/PDF",
            bg="#1E293B",
            fg="#7DD3FC",
            activebackground="#0284C7",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=7,
            pady=2,
            font=f_small_b,
            cursor="hand2",
            command=self._on_attach_click,
        )
        self._att_btn.pack(side="right", padx=(4, 0))

        self._conc_var = tk.BooleanVar(value=self._include_conclusion)
        tk.Checkbutton(
            preset_wrap,
            text="ដាក់សន្និដ្ឋាន",
            variable=self._conc_var,
            bg="#0F172A",
            fg="#CBD5E1",
            selectcolor="#1E293B",
            activebackground="#0F172A",
            activeforeground="#FFFFFF",
            font=(font_fam, 7),
            command=self._on_toggle_conclusion_cb,
        ).pack(side="right", padx=(2, 2))

        self._quality_btn = tk.Button(
            preset_wrap,
            text="🧠 គិតជ្រៅ & ពិត" if self._quality_mode == "deep" else "⚡ លឿន",
            bg="#1D4ED8" if self._quality_mode == "deep" else "#334155",
            fg="#FFFFFF",
            activebackground="#1E40AF",
            relief="flat",
            padx=6,
            pady=2,
            font=(font_fam, 7, "bold"),
            cursor="hand2",
            command=self._toggle_quality_mode,
        )
        self._quality_btn.pack(side="right", padx=(4, 2))

        # 3B. Attachment Chips Strip (hidden when empty; shown immediately when files attached!)
        self._att_strip = tk.Frame(root, bg="#0F172A", padx=12)
        # Packed dynamically by `_rebuild_attachment_strip()` right after `preset_wrap`

        # 4. Action Buttons Row — MUST be packed `side="bottom"` BEFORE `in_wrap` (`expand=True`) so Tk NEVER clips `➤`!
        btn_row = tk.Frame(root, bg="#0F172A", padx=12)
        btn_row.pack(fill="x", side="bottom", pady=(2, 6))
        self._btn_row = btn_row

        self._send_btn = tk.Button(
            btn_row,
            text="➤ បង្កើត/ផ្ញើ",
            bg="#0284C7",
            fg="#FFFFFF",
            activebackground="#0369A1",
            relief="flat",
            width=14,
            padx=8,
            pady=5,
            font=f_small_b,
            cursor="hand2",
            command=lambda: self._on_send_click(trigger="button"),
        )
        self._send_btn.pack(side="left", padx=(0, 6))

        self._stop_btn = tk.Button(
            btn_row,
            text="⏹ បញ្ឈប់",
            bg="#7F1D1D",
            fg="#FECACA",
            activebackground="#991B1B",
            relief="flat",
            padx=10,
            pady=5,
            font=f_small_b,
            cursor="hand2",
            command=self.request_stop_action,
        )
        self._stop_btn.pack(side="left", padx=(0, 6))

        self._hist_btn = tk.Button(
            btn_row,
            text="🕒 ប្រវត្តិ",
            bg="#1E293B",
            fg="#E2E8F0",
            activebackground="#334155",
            relief="flat",
            padx=10,
            pady=5,
            font=f_small,
            cursor="hand2",
            command=self._show_history_menu,
        )
        self._hist_btn.pack(side="left", padx=(0, 6))

        tk.Button(
            btn_row,
            text="📂 បើក Folder",
            bg="#1E293B",
            fg="#E2E8F0",
            activebackground="#334155",
            relief="flat",
            padx=10,
            pady=5,
            font=f_small,
            cursor="hand2",
            command=lambda: open_folder_safe(),
        ).pack(side="left")

        tk.Label(
            btn_row,
            text="Enter = ផ្ញើ | Shift+Enter = បន្ទាត់ថ្មី",
            bg="#0F172A",
            fg="#64748B",
            font=(font_fam, 8),
        ).pack(side="right")

        # 5. Native Win32 Unicode Multi-line Composer — packed LAST with `expand=True`!
        in_wrap = tk.Frame(root, bg="#1E293B", padx=10, pady=8)
        in_wrap.pack(fill="both", expand=True, padx=12, pady=(2, 6))
        self._input_text = _wui.Win32UnicodeTextBox(
            in_wrap,
            on_submit=lambda: self._on_send_click(trigger="enter"),
            font_family=font_fam,
            font_size_pt=11,
            bg_hex="#0B1220",
            fg_hex="#F8FAFC",
            border_hex="#334155",
            height_px=96,
            on_error=lambda m: self._log(m),
            on_paste_clipboard=self.handle_smart_paste_clipboard,
            on_drop_files=lambda paths: self._on_drop_files(paths),
        )
        self._input_text.pack(fill="both", expand=True)

        # Safe 64-bit Win32 Drag & Drop (`WM_DROPFILES`) on the Drawer window itself
        try:
            self._drop_target = _wui.Win32DropTarget(
                root,
                on_drop_files=lambda paths: self._on_drop_files(paths),
                on_error=lambda m: self._log(m),
            )
        except Exception as exc:
            self._log(f"[TextDrawer DropTarget Warn] {exc}")
            self._drop_target = None

        # Hide only on Escape or X button (never kill pc_agent, never auto-hide on Enter!)
        root.bind("<Escape>", lambda _e: self.hide())
        root.report_callback_exception = self._on_tk_callback_exception

        self._refresh_toggle_styles()
        self._rebuild_preset_chips(font_fam)
        self._rebuild_attachment_strip()
        # DPI-aware auto-fit width guard: guarantee ZERO right-edge clipping on 125%/150% displays!
        try:
            root.update_idletasks()
            req_widths = [
                int(fr.winfo_reqwidth())
                for fr in (self._hdr_bar, self._sel_row1, self._sel_row2, self._preset_wrap, self._btn_row)
                if fr is not None
            ]
            max_req = max(req_widths) if req_widths else w
            fit_w = min(max(w, max_req + 28), max(w, sw - 40))
            if fit_w > w:
                root.minsize(fit_w, 420)
                root.geometry(f"{fit_w}x{h}+{max(12, (sw - fit_w) // 2)}+{max(24, (sh - h) // 3)}")
        except Exception:
            pass
        root.withdraw()
        root.after(70, self._poll_ui_queue)
        try:
            root.mainloop()
        except Exception as exc:
            import traceback
            self._log(f"[TextDrawer MainLoop Error] {type(exc).__name__}: {exc}\n{traceback.format_exc(limit=6)}")
        finally:
            if self._drop_target is not None:
                try:
                    self._drop_target.destroy()
                except Exception:
                    pass
                self._drop_target = None
            self._root = None

    def _on_tk_callback_exception(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        import traceback
        tb_txt = "".join(traceback.format_exception(exc_type, exc_val, exc_tb, limit=6))
        self._log(f"[TextDrawer TkError] {tb_txt}")
        try:
            self._status_var.set(f"❌ កំហុស៖ {str(exc_val)[:120]}")
        except Exception:
            pass

    def _set_status(self, text: str, level: str = "ready") -> None:
        msg = str(text or "").strip() or getattr(self, "_default_status_text", "🟢 រួចរាល់")
        color_map = {"ready": "#E2E8F0", "ok": "#86EFAC", "working": "#FCD34D", "error": "#FCA5A5"}
        fg = color_map.get(level, "#E2E8F0")
        try:
            self._status_var.set(msg)
            if getattr(self, "_status_lbl", None) is not None:
                self._status_lbl.configure(text=msg, fg=fg)
        except Exception:
            pass
        if self._on_status_change is not None:
            try:
                self._on_status_change("ready" if level == "ok" else level, msg)
            except Exception:
                pass

    def _hide_tg_confirm_bar(self) -> None:
        self._pending_tg_confirm = None
        try:
            if getattr(self, "_tg_confirm_bar", None) is not None:
                self._tg_confirm_bar.pack_forget()
        except Exception:
            pass

    def _show_tg_confirm_bar(self, chat_title: str, prompt_text: str) -> None:
        self._hide_office_confirm_bar()
        self._pending_tg_confirm = {"chat_title": chat_title, "prompt": prompt_text}
        try:
            if getattr(self, "_tg_confirm_bar", None) is not None:
                self._tg_confirm_lbl.configure(text=f"✈️ ត្រៀមផ្ញើសារទៅ «{chat_title}» — សូមពិនិត្យក្នុង Telegram រួចបញ្ជាក់៖")
                anchor_bar = getattr(self, "_status_bar", None)
                if anchor_bar is not None:
                    self._tg_confirm_bar.pack(fill="x", side="bottom", after=anchor_bar)
                else:
                    self._tg_confirm_bar.pack(fill="x", side="bottom")
        except Exception:
            pass

    def _hide_office_confirm_bar(self) -> None:
        self._pending_office_confirm = None
        try:
            if getattr(self, "_office_confirm_bar", None) is not None:
                self._office_confirm_bar.pack_forget()
        except Exception:
            pass

    def _show_office_confirm_bar(self, payload: Dict[str, Any]) -> None:
        self._hide_tg_confirm_bar()
        self._pending_office_confirm = dict(payload)
        try:
            if getattr(self, "_office_confirm_bar", None) is not None:
                summary = str(payload.get("summary_kh") or f"ជំនួសអត្ថបទទាំងអស់ក្នុង {payload.get('doc_name') or 'ឯកសារ'}?")
                self._office_confirm_lbl.configure(text=f"⚠️ ត្រូវការបញ្ជាក់៖ {summary}")
                anchor_bar = getattr(self, "_status_bar", None)
                if anchor_bar is not None:
                    self._office_confirm_bar.pack(fill="x", side="bottom", after=anchor_bar)
                else:
                    self._office_confirm_bar.pack(fill="x", side="bottom")
        except Exception:
            pass

    def _on_office_confirm_apply(self) -> None:
        pending = self._pending_office_confirm
        self._hide_office_confirm_bar()
        if not pending:
            return
        with self._state_lock:
            self._job_seq += 1
            my_seq = self._job_seq
            self._busy = True
        self._action_stop.clear()
        self._restore_send_button(busy=True)
        dname = str(pending.get("doc_name") or "")
        is_pc_confirm = bool(pending.get("is_pc_command"))
        self._set_status(
            f"🖥️ កំពុងអនុវត្តបញ្ជា PC..." if is_pc_confirm else f"⌨️ កំពុងអនុវត្តក្នុង {dname or 'ឯកសារ'}...",
            "working",
        )

        def _do_apply() -> None:
            try:
                if not self._exec_lock.acquire(timeout=1.5):
                    self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ — ចុច ⏹ ឬរង់ចាំបន្តិច"), my_seq)
                    return
                try:
                    if is_pc_confirm:
                        res = _puc.run_pc_command(
                            prompt=str(pending.get("prompt") or ""),
                            confirmed=True,
                            stop_event=self._action_stop,
                            progress_fn=lambda m: self._emit_ui("status", m, my_seq),
                            log_fn=self._log,
                        )
                        if res.get("aborted"):
                            self._emit_ui("done", (False, "⏹ បានបញ្ឈប់តាមសំណើ"), my_seq)
                        elif res.get("ok"):
                            self._emit_ui("done", (True, str(res.get("summary") or "✅ រួចរាល់")), my_seq)
                        else:
                            self._emit_ui("done", (False, f"❌ {res.get('error') or res.get('summary') or 'PC command failed'}"), my_seq)
                        return
                    res = _ob.execute_office_action(
                        kind=str(pending.get("kind") or "word"),
                        action=str(pending.get("action") or ""),
                        params=pending.get("params") or {},
                        mode=str(pending.get("speed_mode") or self._speed_mode),
                        stop_event=self._action_stop,
                        doc_name=dname,
                    )
                    if res.get("aborted"):
                        self._emit_ui("done", (False, "⏹ បានបញ្ឈប់តាមសំណើ"), my_seq)
                    elif res.get("ok"):
                        resolved = str(res.get("doc_name") or dname)
                        self._log(f"[TextCmd] exec_done ok=True route=edit_confirm saved={resolved} err=")
                        self._emit_ui("sticky_doc", (str(pending.get("kind") or "word"), resolved), my_seq)
                        self._emit_ui("done", (True, f"✅ រួចរាល់ក្នុង {resolved} — {res.get('summary') or pending.get('reply_kh')}"), my_seq)
                    else:
                        err_a = str(res.get("error") or "Action failed")
                        self._log(f"[TextCmd] exec_done ok=False route=edit_confirm err={err_a[:120]}")
                        self._emit_ui("done", (False, f"❌ កំហុស៖ {err_a}"), my_seq)
                finally:
                    self._exec_lock.release()
            except Exception as exc:
                self._emit_ui("done", (False, f"❌ កំហុស៖ {str(exc)[:140]}"), my_seq)

        threading.Thread(target=_do_apply, name="dara_office_confirm_apply", daemon=True).start()

    def _on_office_confirm_cancel(self) -> None:
        self._hide_office_confirm_bar()
        self._set_status("✋ បានបោះបង់ការជំនួស — អត្ថបទដើមរក្សាទុកដដែល", "ready")

    def _refresh_open_docs_async(self) -> None:
        target = self._target_app
        if target in ("telegram", "pc"):
            return
        kinds = [target] if target in ("word", "excel", "powerpoint") else ["word", "excel", "powerpoint"]

        def _scan() -> None:
            com_ok = False
            pcom = None
            if sys.platform == "win32":
                try:
                    import pythoncom  # type: ignore
                    pcom = pythoncom
                    pcom.CoInitialize()
                    com_ok = True
                except Exception:
                    com_ok = False
            try:
                found: List[Tuple[str, str]] = []
                for k in kinds:
                    try:
                        for item in _ob.list_open_office_docs(k):
                            nm = str(item.get("name") or "").strip()
                            if nm:
                                found.append((k, nm))
                    except Exception:
                        continue
                self._ui_queue.put(("open_docs", found))
            finally:
                if com_ok and pcom is not None:
                    try:
                        pcom.CoUninitialize()
                    except Exception:
                        pass

        threading.Thread(target=_scan, name="dara_scan_open_docs", daemon=True).start()

    def _on_doc_combo_selected(self, _ev: Any = None) -> None:
        try:
            raw = str(self._doc_combo_var.get() or "").strip()
        except Exception:
            return
        if not raw or raw.startswith("("):
            self._selected_doc_name = ""
            return
        if ":" in raw:
            prefix, dname = raw.split(":", 1)
            p_low = prefix.strip().lower()
            d_clean = dname.strip()
            if p_low in ("word", "excel", "powerpoint"):
                self._last_target_app = p_low
            self._selected_doc_name = d_clean
            self._last_doc_name = d_clean
        else:
            self._selected_doc_name = raw
            self._last_doc_name = raw
        self._doc_mode = "edit"
        self._refresh_toggle_styles()
        self._set_status(f"✏️ ភ្ជាប់ជាមួយ៖ {self._selected_doc_name} — បញ្ជាបន្តនឹងធ្វើក្នុងឯកសារនេះ", "ready")

    def _apply_sticky_doc_to_dropdown(self, app_key: str, doc_name: str) -> None:
        """
        Synchronously writes `{App}: {doc_name}` into the `ឯកសារ:` Combobox so it is
        NEVER blank right after creating/appending to `Document1`!
        """
        dname = str(doc_name or "").strip()
        if not dname:
            return
        label_prefix = str(app_key or "word").strip().capitalize()
        target_lbl = f"{label_prefix}: {dname}"
        combo = getattr(self, "_doc_combo", None)
        var = getattr(self, "_doc_combo_var", None)
        if combo is None or var is None:
            return
        try:
            cur_vals = list(combo["values"] or [])
            if "(ស្វ័យប្រវត្តិ)" not in cur_vals:
                cur_vals.insert(0, "(ស្វ័យប្រវត្តិ)")
            if target_lbl not in cur_vals:
                cur_vals.append(target_lbl)
            combo["values"] = cur_vals
            var.set(target_lbl)
            if self._root is not None:
                self._root.update_idletasks()
        except Exception:
            pass

    def _apply_open_docs_list(self, found: List[Tuple[str, str]]) -> None:
        self._open_docs = [nm for _k, nm in found]
        combo = getattr(self, "_doc_combo", None)
        var = getattr(self, "_doc_combo_var", None)
        if combo is None or var is None:
            return
        labels = ["(ស្វ័យប្រវត្តិ)"] + [f"{k.capitalize()}: {nm}" for k, nm in found]
        preferred = self._selected_doc_name or self._last_doc_name
        if preferred and not any(lbl.endswith(f": {preferred}") for lbl in labels[1:]):
            # Keep last-known active document visible so dropdown NEVER turns blank!
            pref_app = (self._last_target_app or "word").capitalize()
            labels.append(f"{pref_app}: {preferred}")
        combo["values"] = labels
        if preferred:
            for lbl in labels[1:]:
                if lbl.endswith(f": {preferred}"):
                    var.set(lbl)
                    return
        if len(labels) == 2:
            var.set(labels[1])
            parts = labels[1].split(":", 1)
            self._last_target_app = parts[0].strip().lower()
            self._selected_doc_name = parts[1].strip()
            self._last_doc_name = self._selected_doc_name
        else:
            var.set(labels[0])

    def _on_tg_confirm_send(self) -> None:
        self._hide_tg_confirm_bar()
        self._set_status("✈️ កំពុងផ្ញើសារក្នុង Telegram...", "working")
        def _do_send() -> None:
            res = _tg.confirm_send_telegram_now()
            self._ui_queue.put(("done", (bool(res.get("ok")), str(res.get("result") or ""))))
        threading.Thread(target=_do_send, name="dara_tg_confirm_send", daemon=True).start()

    def _on_tg_clear_box(self) -> None:
        self._hide_tg_confirm_bar()
        self._set_status("🧹 កំពុងសម្អាតប្រអប់សារ Telegram...", "working")
        def _do_clear() -> None:
            res = _tg.clear_telegram_input_box()
            self._ui_queue.put(("done", (False, str(res.get("result") or "🧹 បានសម្អាត"))))
        threading.Thread(target=_do_clear, name="dara_tg_clear_box", daemon=True).start()

    def _on_tg_cancel_send(self) -> None:
        self._hide_tg_confirm_bar()
        self._set_status("✋ បានបោះបង់ការផ្ញើ — អត្ថបទនៅក្នុងប្រអប់ Telegram ដដែល", "ready")

    def _sync_sticky_mode_on_open(self) -> None:
        """Keeps `edit` sticky when an active Office document or recent session doc exists."""
        if self._target_app == "telegram":
            return
        if self._last_doc_name:
            self._doc_mode = "edit"
            self._refresh_toggle_styles()
            self._set_status(
                f"✏️ ភ្ជាប់ជាមួយ៖ {self._last_doc_name} ({self._last_target_app or self._target_app}) — បញ្ជាបន្តនឹងធ្វើក្នុងឯកសារនេះ",
                "ready",
            )
            return
        try:
            cands = [self._target_app] if self._target_app in ("word", "excel", "powerpoint") else ["word", "excel", "powerpoint"]
            for cand in cands:
                ctx = _ob.read_office_context(cand)
                if ctx.get("ok"):
                    dname = str(ctx.get("doc_name") or cand.capitalize())
                    self._last_doc_name = dname
                    self._last_target_app = cand
                    self._doc_mode = "edit"
                    self._refresh_toggle_styles()
                    self._set_status(
                        f"✏️ ភ្ជាប់ជាមួយ៖ {dname} ({cand.capitalize()}) — បញ្ជាបន្តនឹងធ្វើក្នុងឯកសារនេះ",
                        "ready",
                    )
                    return
        except Exception:
            pass

    def _refresh_toggle_styles(self) -> None:
        for k, btn in self._app_btns.items():
            active = (k == self._target_app)
            btn.configure(
                bg="#0284C7" if active else "#1E293B",
                fg="#FFFFFF" if active else "#CBD5E1",
            )
        is_new = (self._doc_mode == "new")
        if getattr(self, "_mode_new_btn", None) is not None:
            self._mode_new_btn.configure(
                bg="#15803D" if is_new else "#1E293B",
                fg="#FFFFFF" if is_new else "#CBD5E1",
            )
        if getattr(self, "_mode_edit_btn", None) is not None:
            self._mode_edit_btn.configure(
                bg="#B45309" if not is_new else "#1E293B",
                fg="#FFFFFF" if not is_new else "#CBD5E1",
            )
        if self._speed_mode == "fast":
            self._speed_btn.configure(text="⚡ Fast", bg="#334155", fg="#FACC15")
        else:
            self._speed_btn.configure(text="🚶 Human", bg="#334155", fg="#38BDF8")

    def _set_doc_mode(self, mode: str) -> None:
        new_mode = "edit" if str(mode or "").lower() == "edit" else "new"
        if self._busy:
            self.request_stop_action()
        self._doc_mode = new_mode
        self._hide_office_confirm_bar()
        self._refresh_toggle_styles()
        self._rebuild_preset_chips(pick_khmer_font(self._root))
        if new_mode == "edit":
            if self._last_doc_name:
                self._apply_sticky_doc_to_dropdown(self._last_target_app or self._target_app or "word", self._last_doc_name)
            self._refresh_open_docs_async()

    def _rebuild_preset_chips(self, font_fam: str) -> None:
        import tkinter as tk
        pf = getattr(self, "_presets_frame", None)
        if pf is None:
            return
        for w in pf.winfo_children():
            w.destroy()
        chips = (
            _op.get_edit_quick_chips()
            if (self._doc_mode == "edit" and self._target_app not in ("telegram", "pc"))
            else _op.get_presets_for_app(self._target_app)
        )
        for lbl, tpl_text in chips:
            short_lbl = lbl[:24] + ("…" if len(lbl) > 24 else "")
            tk.Button(
                pf,
                text=short_lbl,
                bg="#1E293B",
                fg="#BAE6FD" if self._doc_mode != "edit" else "#FDE68A",
                activebackground="#0284C7",
                activeforeground="#FFFFFF",
                relief="flat",
                font=(font_fam, 7),
                padx=6,
                pady=2,
                cursor="hand2",
                command=lambda t=tpl_text: self._prefill_input(t),
            ).pack(side="left", padx=(0, 4))

    def _prefill_input(self, template_text: str) -> None:
        """Pre-fills the composer WITHOUT auto-sending so user can customize first."""
        try:
            self._input_text.set_text(unicodedata.normalize("NFC", template_text))
            self._input_text.focus()
            self._status_var.set("📝 បានបំពេញគម្រូ — កែសម្រួលបន្ថែម រួចចុច «➤ បង្កើត/ផ្ញើ»!")
        except Exception:
            pass

    def _set_target_app(self, app_key: str) -> None:
        if self._busy:
            self.request_stop_action()
        self._target_app = app_key
        self._hide_office_confirm_bar()
        self._refresh_toggle_styles()
        self._rebuild_preset_chips(pick_khmer_font(self._root))
        if app_key != "telegram":
            self._refresh_open_docs_async()

    def _toggle_doc_mode(self) -> None:
        self._doc_mode = "edit" if self._doc_mode == "new" else "new"
        self._refresh_toggle_styles()

    def _toggle_speed_mode(self) -> None:
        self._speed_mode = "fast" if self._speed_mode == "human" else "human"
        self._refresh_toggle_styles()

    def _show_history_menu(self) -> None:
        import tkinter as tk
        hist = _op.load_command_history(history_path=self._history_path)
        menu = tk.Menu(self._root, tearoff=0, bg="#1E293B", fg="#F8FAFC", activebackground="#0284C7", font=(pick_khmer_font(self._root), 8))
        if not hist:
            menu.add_command(label="(មិនទាន់មានប្រវត្តិ)", state="disabled")
        else:
            for item in hist[:20]:
                txt = str(item.get("text") or "")
                preview = f"[{item.get('target_app', 'auto')}/{item.get('doc_mode', 'new')}] {txt[:48]}" + ("…" if len(txt) > 48 else "")
                menu.add_command(
                    label=preview,
                    command=lambda it=item: self._restore_history_item(it),
                )
        try:
            x = self._hist_btn.winfo_rootx()
            y = self._hist_btn.winfo_rooty() + self._hist_btn.winfo_height()
            menu.tk_popup(x, y)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _restore_history_item(self, item: Dict[str, Any]) -> None:
        self._target_app = str(item.get("target_app") or "auto")
        self._doc_mode = "edit" if item.get("doc_mode") == "edit" else "new"
        self._speed_mode = "fast" if item.get("speed_mode") == "fast" else "human"
        self._refresh_toggle_styles()
        self._rebuild_preset_chips(pick_khmer_font(self._root))
        self._prefill_input(str(item.get("text") or ""))

    # ------------------------------------------------------------------
    # Image & PDF Attachment Helpers (file picker, Ctrl+V, Drag & Drop)
    # ------------------------------------------------------------------

    def get_attachments(self) -> List[Dict[str, Any]]:
        """Returns a shallow copy of currently attached file metadata dicts."""
        return [dict(x) for x in self._attachments]

    def get_last_source_attachments(self) -> List[Dict[str, Any]]:
        """Returns a shallow copy of retained source PDF/image attachments for follow-up edits."""
        return [dict(x) for x in self._last_source_attachments]

    def get_attachment_mode(self) -> str:
        return self._attachment_mode

    def set_attachment_mode(self, mode: str) -> str:
        self._attachment_mode = "summary" if str(mode or "").strip().lower() == "summary" else "replica"
        self._rebuild_attachment_strip()
        return self._attachment_mode

    def toggle_attachment_mode(self) -> str:
        return self.set_attachment_mode("summary" if self._attachment_mode == "replica" else "replica")

    def retain_source_attachments(self, items: List[Dict[str, Any]]) -> None:
        """Retains source attachments after successful replica creation so follow-up verification works."""
        if not items:
            return
        # Clean up previous retained temp files only if they aren't reused
        new_paths = {str(x.get("path") or "") for x in items}
        stale = [x for x in self._last_source_attachments if str(x.get("path") or "") not in new_paths]
        if stale:
            _aload.cleanup_temp_attachments(stale)
        self._last_source_attachments = [dict(x) for x in items]
        self._rebuild_attachment_strip()

    def clear_last_source_attachments(self) -> int:
        old = list(self._last_source_attachments)
        self._last_source_attachments = []
        active_paths = {str(x.get("path") or "") for x in self._attachments}
        removable = [x for x in old if str(x.get("path") or "") not in active_paths]
        _aload.cleanup_temp_attachments(removable)
        self._rebuild_attachment_strip()
        return len(old)

    @staticmethod
    def resolve_submit_prompt(raw_text: str, attachments: Optional[List[Dict[str, Any]]] = None) -> Tuple[str, bool]:
        """
        Normalizes user prompt; if text is empty AND files are attached, substitutes the
        faithful recreation default intent! Returns `(prompt_text, used_default)`.
        """
        clean = unicodedata.normalize("NFC", str(raw_text or "").strip())
        if clean:
            return clean, False
        if attachments:
            return _aload.DEFAULT_ATTACHMENT_PROMPT, True
        return "", False

    def attach_file_paths(
        self,
        paths: List[str],
        source: str = "file",
        temp_paths: Optional[List[str]] = None,
    ) -> Tuple[int, List[str]]:
        """Validates and appends image/PDF files to the Drawer attachment strip."""
        before = len(self._attachments)
        updated, warnings = _aload.add_attachments(
            self._attachments,
            paths,
            source=source,
            temp_paths=temp_paths,
        )
        self._attachments = updated
        added = len(updated) - before
        self._rebuild_attachment_strip()
        if added > 0:
            self._log(_aload.format_attachments_log(self._attachments))
            notes = [str(x.get("note") or "") for x in updated[before:] if x.get("note")]
            st_msg = f"📎 បានភ្ជាប់ {added} ឯកសារ (សរុប {len(updated)})"
            if notes:
                st_msg = f"{st_msg} — {notes[0]}"
            self._set_status(st_msg, "ok")
        elif warnings:
            self._set_status(warnings[0], "error")
        return added, warnings

    def remove_attachment_at(self, index: int) -> bool:
        """Removes one attachment by index (and deletes its temp file if clipboard-created)."""
        if index < 0 or index >= len(self._attachments):
            return False
        removed = self._attachments.pop(index)
        _aload.cleanup_temp_attachments([removed])
        self._rebuild_attachment_strip()
        if not self._attachments:
            self._set_status("🧹 បានដកឯកសារភ្ជាប់ទាំងអស់", "ready")
        else:
            self._set_status(f"📎 នៅសល់ {len(self._attachments)} ឯកសារភ្ជាប់", "ready")
        return True

    def clear_attachments(self, update_status: bool = False) -> int:
        """Clears all active AND retained attachments and deletes any temporary clipboard files."""
        old = list(self._attachments)
        old_src = list(self._last_source_attachments)
        self._attachments = []
        self._last_source_attachments = []
        _aload.cleanup_temp_attachments(old + old_src)
        self._rebuild_attachment_strip()
        if update_status:
            self._set_status("🧹 បានលាងឯកសារភ្ជាប់រួច", "ready")
        return len(old)

    def _rebuild_attachment_strip(self) -> None:
        strip = getattr(self, "_att_strip", None)
        if strip is None:
            return
        try:
            import tkinter as tk
            for w in strip.winfo_children():
                w.destroy()
            if not self._attachments and not self._last_source_attachments:
                strip.pack_forget()
                return
            font_fam = pick_khmer_font(self._root)
            if self._attachments:
                for idx, item in enumerate(self._attachments):
                    chip = tk.Frame(
                        strip,
                        bg="#1E293B",
                        highlightbackground="#38BDF8",
                        highlightthickness=1,
                        bd=0,
                    )
                    chip.pack(side="left", padx=(0, 5), pady=2)
                    lbl_txt = _aload.format_chip_label(item, max_len=18)
                    tk.Label(
                        chip,
                        text=lbl_txt,
                        bg="#1E293B",
                        fg="#E0F2FE",
                        font=(font_fam, 8),
                        padx=5,
                        pady=1,
                    ).pack(side="left")
                    tk.Button(
                        chip,
                        text="×",
                        bg="#1E293B",
                        fg="#FCA5A5",
                        activebackground="#7F1D1D",
                        activeforeground="#FFFFFF",
                        relief="flat",
                        font=(font_fam, 8, "bold"),
                        padx=4,
                        pady=0,
                        cursor="hand2",
                        command=lambda i=idx: self.remove_attachment_at(i),
                    ).pack(side="left")
            elif self._last_source_attachments:
                first_src = _aload.normalize_filename(str(self._last_source_attachments[0].get("name") or "source"))
                if len(first_src) > 26:
                    first_src = first_src[:25] + "…"
                pin = tk.Frame(strip, bg="#172554", highlightbackground="#60A5FA", highlightthickness=1, bd=0)
                pin.pack(side="left", padx=(0, 5), pady=2)
                extra_cnt = f" +{len(self._last_source_attachments) - 1}" if len(self._last_source_attachments) > 1 else ""
                tk.Label(
                    pin,
                    text=f"📌 គម្រូ៖ {first_src}{extra_cnt}",
                    bg="#172554",
                    fg="#BFDBFE",
                    font=(font_fam, 8),
                    padx=6,
                    pady=1,
                ).pack(side="left")
                tk.Button(
                    pin,
                    text="×",
                    bg="#172554",
                    fg="#FCA5A5",
                    relief="flat",
                    font=(font_fam, 8, "bold"),
                    padx=4,
                    pady=0,
                    cursor="hand2",
                    command=self.clear_last_source_attachments,
                ).pack(side="left")

            tk.Button(
                strip,
                text="🧹 លាង",
                bg="#334155",
                fg="#E2E8F0",
                activebackground="#475569",
                relief="flat",
                font=(font_fam, 8),
                padx=7,
                pady=1,
                cursor="hand2",
                command=lambda: self.clear_attachments(update_status=True),
            ).pack(side="right", pady=2)

            if self._attachments:
                has_pdf = any(str(x.get("kind") or "").lower() == "pdf" for x in self._attachments)
                if has_pdf and self._target_app == "excel":
                    for mk, ml in (("excel_tables", "📊 ទាញតារាងពេញ"), ("summary", "📝 សង្ខេប")):
                        act = (self._pdf_excel_mode == mk)
                        tk.Button(
                            strip, text=ml, bg="#15803D" if act else "#1E293B", fg="#FFFFFF" if act else "#CBD5E1",
                            relief="flat", font=(font_fam, 7, "bold"), padx=6, pady=1, cursor="hand2",
                            command=lambda m=mk: self._set_pdf_excel_mode(m),
                        ).pack(side="right", padx=(0, 4), pady=2)
                elif has_pdf and self._target_app == "powerpoint":
                    for mk, ml in (("ai_editable", "✏️ ស្លាយកែអត្ថបទបាន"), ("exact_image", "🖼 ស្លាយដូច PDF ដើម")):
                        act = (self._pdf_ppt_mode == mk) or (mk == "exact_image" and self._pdf_ppt_mode == "ppt_image") or (mk == "ai_editable" and self._pdf_ppt_mode == "ppt_editable")
                        tk.Button(
                            strip, text=ml, bg="#B45309" if act else "#1E293B", fg="#FFFFFF" if act else "#CBD5E1",
                            relief="flat", font=(font_fam, 7, "bold"), padx=6, pady=1, cursor="hand2",
                            command=lambda m=mk: self._set_pdf_ppt_mode(m),
                        ).pack(side="right", padx=(0, 4), pady=2)
                elif has_pdf:
                    cur_wm = self._pdf_word_mode
                    for mk, ml in (("word_native_en", "⚡ Native (EN)"), ("ai_editable", "✏️ អក្សរអាចកែបាន"), ("exact_image", "🖼 ដូច PDF ដើម")):
                        act = (cur_wm == mk) or (mk == "ai_editable" and cur_wm == "ai_1to1") or (mk == "word_native_en" and cur_wm == "word_native")
                        tk.Button(
                            strip, text=ml, bg="#0284C7" if act else "#1E293B", fg="#FFFFFF" if act else "#CBD5E1",
                            relief="flat", font=(font_fam, 7, "bold"), padx=6, pady=1, cursor="hand2",
                            command=lambda m=mk: self._set_pdf_word_mode(m),
                        ).pack(side="right", padx=(0, 4), pady=2)
                else:
                    is_rep = (self._attachment_mode == "replica")
                    tk.Button(
                        strip,
                        text="📋 ចម្លងតាមគម្រូពេញ (1:1)" if is_rep else "📝 សង្ខេប",
                        bg="#0284C7" if is_rep else "#B45309",
                        fg="#FFFFFF",
                        activebackground="#0369A1" if is_rep else "#92400E",
                        relief="flat",
                        font=(font_fam, 7, "bold"),
                        padx=7,
                        pady=1,
                        cursor="hand2",
                        command=self.toggle_attachment_mode,
                    ).pack(side="right", padx=(0, 6), pady=2)

            anchor = getattr(self, "_preset_wrap", None)
            if anchor is not None:
                strip.pack(fill="x", side="top", after=anchor, pady=(0, 3))
            else:
                strip.pack(fill="x", side="top", pady=(0, 3))
        except Exception:
            pass

    def _on_attach_click(self) -> None:
        try:
            from tkinter import filedialog
            paths = filedialog.askopenfilenames(
                parent=self._root,
                title="ជ្រើសរូបភាព ឬឯកសារ PDF",
                filetypes=[
                    ("Images & PDF", "*.png *.jpg *.jpeg *.webp *.bmp *.pdf"),
                    ("Images", "*.png *.jpg *.jpeg *.webp *.bmp"),
                    ("PDF Documents", "*.pdf"),
                    ("All Files", "*.*"),
                ],
            )
            if paths:
                self.attach_file_paths(list(paths), source="file")
        except Exception as exc:
            self._set_status(f"❌ មិនអាចបើកឯកសារបានទេ៖ {str(exc)[:100]}", "error")

    def handle_smart_paste_clipboard(self, grab_fn: Any = None) -> bool:
        """
        Smart `Ctrl+V` handler (runs ONLY on Tk main thread via event queue!):
        attaches clipboard screenshot image or Explorer image/PDF paths and returns `True`;
        returns `False` when clipboard holds ordinary text so normal paste proceeds.
        """
        paths, temp_paths, status = _aload.load_attachments_from_clipboard(grab_fn=grab_fn)
        if status in ("files", "image") and paths:
            self.attach_file_paths(paths, source="clipboard", temp_paths=temp_paths)
            return True
        return False

    def _toggle_quality_mode(self) -> None:
        self._quality_mode = "fast" if self._quality_mode == "deep" else "deep"
        btn = getattr(self, "_quality_btn", None)
        if btn is not None:
            try:
                if self._quality_mode == "deep":
                    btn.configure(text="🧠 គិតជ្រៅ & ពិត", bg="#1D4ED8", fg="#FFFFFF")
                else:
                    btn.configure(text="⚡ លឿន", bg="#334155", fg="#FACC15")
            except Exception:
                pass

    def _on_toggle_conclusion_cb(self) -> None:
        var = getattr(self, "_conc_var", None)
        if var is not None:
            try:
                self._include_conclusion = bool(var.get())
            except Exception:
                self._include_conclusion = False

    def _set_pdf_word_mode(self, mode: str) -> None:
        norm = str(mode or "exact_image").strip().lower()
        if norm == "ai_1to1":
            norm = "ai_editable"
        elif norm == "word_native":
            norm = "word_native_en"
        self._pdf_word_mode = norm
        self._attachment_mode = "summary" if norm == "summary" else "replica"
        self._rebuild_attachment_strip()
        if norm == "exact_image":
            self._set_status("🖼 រក្សាក្បាច់/តារាង/អក្សរខ្មែរដូចដើមឥតដាច់ជើង (រូបភាពពេញទំព័រ)", "ready")
        elif norm == "ai_editable":
            self._set_status("✏️ អាចកែអត្ថបទ/តារាងបាន តែក្បាច់ស្មុគស្មាញអាចខុសដើមតិចតួច", "ready")
        elif norm == "word_native_en":
            self._set_status("⚠️ Word Native (EN): សម្រាប់ PDF អង់គ្លេសសាមញ្ញប៉ុណ្ណោះ — មិនស័ក្តិសមសម្រាប់ PDF ខ្មែរ!", "working")

    def _set_pdf_excel_mode(self, mode: str) -> None:
        self._pdf_excel_mode = str(mode or "excel_tables")
        self._attachment_mode = "summary" if mode == "summary" else "replica"
        self._rebuild_attachment_strip()

    def _set_pdf_ppt_mode(self, mode: str) -> None:
        norm = str(mode or "exact_image").strip().lower()
        if norm == "ppt_image":
            norm = "exact_image"
        elif norm == "ppt_editable":
            norm = "ai_editable"
        self._pdf_ppt_mode = norm
        self._rebuild_attachment_strip()
        if norm == "exact_image":
            self._set_status("🖼 ស្លាយដូច PDF ដើម 1:1 (គ្មាន Wikimedia, គ្មានទាញយឺតរូប)", "ready")
        else:
            self._set_status("✏️ ស្លាយកែអត្ថបទបាន (ប្រើ PNG ពី PDF ដើម + កាត់រូបភាពពិត, គ្មាន Wikimedia)", "ready")

    def _show_pdf_conflict_bar(self, payload: Dict[str, Any]) -> None:
        self._hide_tg_confirm_bar()
        self._hide_office_confirm_bar()
        self._pending_pdf_conflict = dict(payload)
        try:
            bar = getattr(self, "_pdf_conflict_bar", None)
            if bar is not None:
                dname = str(payload.get("doc_name") or "ឯកសារកំពុងបើក")
                self._pdf_conflict_lbl.configure(
                    text=f"📄 មាន PDF ភ្ជាប់ ខណៈ «{dname}» កំពុងបើក — ជ្រើសនាំចូល៖"
                )
                anchor_bar = getattr(self, "_status_bar", None)
                if anchor_bar is not None:
                    bar.pack(fill="x", side="bottom", after=anchor_bar)
                else:
                    bar.pack(fill="x", side="bottom")
        except Exception:
            pass

    def _hide_pdf_conflict_bar(self) -> None:
        self._pending_pdf_conflict = None
        try:
            bar = getattr(self, "_pdf_conflict_bar", None)
            if bar is not None:
                bar.pack_forget()
        except Exception:
            pass

    def _resolve_pdf_conflict(self, choice: str) -> None:
        pending = self._pending_pdf_conflict
        self._hide_pdf_conflict_bar()
        if not pending or choice == "cancel":
            self._set_status("✋ បានបោះបង់ការនាំចូល PDF", "ready")
            return
        with self._state_lock:
            self._job_seq += 1
            my_seq = self._job_seq
            self._busy = True
        self._action_stop.clear()
        self._restore_send_button(busy=True)
        self._set_status("⏳ កំពុងនាំចូល PDF...", "working")
        threading.Thread(
            target=self._run_request_worker,
            args=(
                pending["prompt"],
                pending["app_sel"],
                choice,  # "new" or "edit"
                pending["speed_mode"],
                my_seq,
                pending.get("selected_doc_name") or "",
                pending.get("attachments") or [],
                pending.get("attachment_mode") or "replica",
            ),
            name="dara_pdf_conflict_worker",
            daemon=True,
        ).start()

    def _on_drop_files(self, paths: List[str]) -> None:
        if paths:
            self.attach_file_paths(paths, source="drop")

    def _on_send_click(self, trigger: str = "button") -> None:
        """Handles BOTH `Enter` and `➤ បង្កើត/ផ្ញើ` WITHOUT closing or hiding the drawer."""
        # Immediate visible feedback BEFORE get_text(), lock acquisition, or AI call!
        if self._busy:
            self._log(f"[TextCmd] trigger={trigger} skipped=busy")
            self._set_status("⚠️ មានការងារផ្សេងកំពុងដំណើរការ — សូមរង់ចាំ ឬចុច ⏹ បញ្ឈប់", "working")
            return
        self._set_status("🟡 កំពុងអានបញ្ជា...", "working")
        raw_full = self._input_text.get_text()
        atts_snapshot = self.get_attachments()
        att_mode = self._attachment_mode
        raw, used_default = self.resolve_submit_prompt(raw_full, atts_snapshot)
        app_sel = self._target_app
        doc_mode = self._doc_mode
        speed_mode = self._speed_mode
        att_log = f" {_aload.format_attachments_log(atts_snapshot)} att_mode={att_mode}" if atts_snapshot else ""
        self._log(
            f"[TextCmd] trigger={trigger} raw_len={len(raw_full)} text_preview_len={len(raw)} "
            f"default_prompt={str(used_default).lower()} app={app_sel} doc_mode={doc_mode} speed={speed_mode}{att_log}"
        )
        if not raw:
            self._set_status("⚠️ មិនអាចអានអត្ថបទបាន ឬប្រអប់ទទេ", "error")
            return
        # PDF New-vs-Append Conflict Guard: never silently append a PDF onto open Document1!
        has_pdf_att = any(str(x.get("kind") or "").lower() == "pdf" for x in atts_snapshot)
        explicit_append_kw = any(k in raw.lower() for k in ("បន្ថែម", "append", "ជំនួស", "replace", "កែ", "edit", "ផ្ទៀងផ្ទាត់"))
        if has_pdf_att and doc_mode == "edit" and not explicit_append_kw and app_sel not in ("telegram", "pc"):
            self._show_pdf_conflict_bar({
                "prompt": raw,
                "app_sel": app_sel,
                "speed_mode": speed_mode,
                "selected_doc_name": self._selected_doc_name,
                "doc_name": self._selected_doc_name or self._last_doc_name or "Document1",
                "attachments": atts_snapshot,
                "attachment_mode": att_mode,
            })
            self._set_status("❓ ជ្រើស «📄 នាំចូលទៅឯកសារថ្មី» ឬ «➕ បន្ថែមចូលឯកសារកំពុងបើក»", "working")
            return
        _op.append_command_history(
            raw,
            target_app=app_sel,
            doc_mode=doc_mode,
            speed_mode=speed_mode,
            history_path=self._history_path,
            attachments=_aload.sanitize_attachment_metadata(atts_snapshot),
        )
        with self._state_lock:
            self._job_seq += 1
            my_seq = self._job_seq
            self._busy = True
        self._hide_office_confirm_bar()
        self._action_stop.clear()
        self._restore_send_button(busy=True)
        # Keep typed text & keep drawer VISIBLE while working!
        self._set_status(
            f"⏳ កំពុងអានឯកសារភ្ជាប់ ({len(atts_snapshot)}) [{ '1:1' if att_mode == 'replica' else 'សង្ខេប' }]..." if atts_snapshot else "⏳ កំពុងរៀបគម្រោង...",
            "working",
        )

        threading.Thread(
            target=self._run_request_worker,
            args=(raw, app_sel, doc_mode, speed_mode, my_seq, self._selected_doc_name, atts_snapshot, att_mode),
            name="dara_text_drawer_worker",
            daemon=True,
        ).start()

    def _run_request_worker(
        self,
        prompt: str,
        app_sel: str,
        doc_mode: str,
        speed_mode: str,
        job_seq: Optional[int] = None,
        selected_doc_name: str = "",
        attachments: Optional[List[Dict[str, Any]]] = None,
        attachment_mode: Optional[str] = None,
    ) -> None:
        com_inited = False
        pythoncom_mod = None
        if sys.platform == "win32":
            try:
                import pythoncom  # type: ignore
                pythoncom_mod = pythoncom
                pythoncom_mod.CoInitialize()
                com_inited = True
            except Exception:
                com_inited = False
        route_used = ""
        try:
            # 0) Strict 4-way Intent Guard (`open_app` ≠ `dictate_exact` ≠ `continue_append` ≠ `generate_deep`)!
            dw_intent = _dw.classify_word_or_app_intent(prompt, app_sel=app_sel)
            if dw_intent.get("intent") == "open_app" and not attachments:
                tgt_open = str(dw_intent.get("app") or (app_sel if app_sel in ("word", "excel", "powerpoint") else "word"))
                self._emit_ui("status", f"🚀 កំពុងបើកកម្មវិធី {tgt_open.capitalize()}...", job_seq)
                res_o = _al.focus_or_launch_app(tgt_open)
                if res_o.get("ok"):
                    self._emit_ui("done", (True, f"✅ បានបើកកម្មវិធី {tgt_open.capitalize()} រួចរាល់ (មិនបានវាយអត្ថបទ)"), job_seq)
                else:
                    self._emit_ui("done", (False, f"❌ មិនអាចបើកកម្មវិធី {tgt_open.capitalize()} បានទេ"), job_seq)
                return

            if dw_intent.get("intent") == "dictate_exact" and not attachments and app_sel in ("auto", "word"):
                exact_txt = str(dw_intent.get("text") or "")
                if not self._exec_lock.acquire(timeout=1.5):
                    self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ"), job_seq)
                    return
                try:
                    ctx_d = _ob.read_office_context("word", doc_name=str(selected_doc_name or self._selected_doc_name or ""))
                    if ctx_d.get("ok"):
                        r_d = _ob.execute_office_action("word", "word_append_paragraph", {"text": exact_txt}, mode=speed_mode, stop_event=self._action_stop, doc_name=str(ctx_d.get("doc_name") or ""))
                        dn = str(r_d.get("doc_name") or ctx_d.get("doc_name") or "Document1")
                    else:
                        import win32com.client  # type: ignore
                        w_app = win32com.client.Dispatch("Word.Application")
                        w_app.Visible = True
                        doc_new = w_app.Documents.Add()
                        dn = str(getattr(doc_new, "Name", "") or "Document1")
                        _ob.apply_word_font(w_app.Selection.Font, "Khmer OS Battambang", size_pt=11.5, bold=False, color_rgb=(0, 0, 0))
                        _ob._type_into_word(w_app.Selection, exact_txt, speed_mode, self._action_stop)
                    self._emit_ui("sticky_doc", ("word", dn), job_seq)
                    self._emit_ui("done", (True, f"✅ បានវាយតាមពាក្យពិត ១០០% ក្នុង {dn}"), job_seq)
                    return
                finally:
                    self._exec_lock.release()

            # 0B) Multi-pass long-form deep writing / seamless `continue_append` (no forced conclusion!)
            len_info = _dw.parse_requested_length(prompt)
            conc_mode = "on" if self._include_conclusion else "off"
            if (
                not attachments
                and app_sel in ("auto", "word")
                and (
                    dw_intent.get("intent") == "continue_append"
                    or (len_info.get("is_long_form") and _oce.infer_target_app(prompt, target_app=app_sel)[0] == "word")
                )
            ):
                is_cont = (dw_intent.get("intent") == "continue_append")
                ctx_c = _ob.read_office_context("word", doc_name=str(selected_doc_name or self._selected_doc_name or ""))
                tail_txt = str(ctx_c.get("preview_text") or "")[-800:] if (is_cont and ctx_c.get("ok")) else ""
                dw_res = _dw.generate_deep_document_parts(
                    prompt=prompt,
                    quality_mode=self._quality_mode,
                    include_conclusion=("off" if is_cont else conc_mode),
                    existing_tail_text=tail_txt,
                    is_continue=is_cont,
                    progress_fn=lambda m: self._emit_ui("status", m, job_seq),
                    stop_event=self._action_stop,
                )
                if not dw_res.get("ok"):
                    self._emit_ui("done", (False, str(dw_res.get("reply_kh") or "មិនអាចសរសេរអត្ថបទបានទេ")), job_seq)
                    return
                if not self._exec_lock.acquire(timeout=1.5):
                    self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ"), job_seq)
                    return
                try:
                    import win32com.client  # type: ignore
                    w_app = win32com.client.Dispatch("Word.Application")
                    w_app.Visible = True
                    target_doc = w_app.ActiveDocument if (is_cont and ctx_c.get("ok")) else w_app.Documents.Add()
                    dn_out = str(getattr(target_doc, "Name", "") or "Document1")
                    sel_w = w_app.Selection
                    if is_cont and ctx_c.get("ok"):
                        rng_end = target_doc.Content
                        rng_end.Collapse(0)
                        sel_w.SetRange(rng_end.End, rng_end.End)
                        sel_w.TypeParagraph()
                    undo_r = getattr(w_app, "UndoRecord", None)
                    if undo_r is not None:
                        try:
                            undo_r.StartCustomRecord("DARA Deep Writer")
                        except Exception:
                            undo_r = None
                    try:
                        for sec in dw_res["sections"]:
                            if sec.get("heading"):
                                _ob.apply_word_font(sel_w.Font, "Khmer OS Moul Light", size_pt=13.0, bold=True, color_rgb=(0, 0, 0))
                                _ob._type_into_word(sel_w, str(sec["heading"]), speed_mode, self._action_stop)
                                sel_w.TypeParagraph()
                            for p_t in sec.get("paragraphs") or []:
                                _ob.apply_word_font(sel_w.Font, "Khmer OS Battambang", size_pt=11.5, bold=False, color_rgb=(0, 0, 0))
                                _ob._type_into_word(sel_w, str(p_t), speed_mode, self._action_stop)
                                sel_w.TypeParagraph()
                    finally:
                        if undo_r is not None:
                            try:
                                undo_r.EndCustomRecord()
                            except Exception:
                                pass
                    self._emit_ui("sticky_doc", ("word", dn_out), job_seq)
                    self._emit_ui("done", (True, f"{dw_res['reply_kh']} ({dn_out})"), job_seq)
                    return
                finally:
                    self._exec_lock.release()

            # 0C) HIGHEST-PRIORITY PDF IMPORT GUARD (runs BEFORE Sticky `edit` mode & BEFORE `plan_document_from_wish`!)
            # Guarantees PDF->PowerPoint NEVER calls `fetch_wikimedia_image` and PDF->Word NEVER calls `Documents.Open(pdf)` by default!
            pdf_atts = [x for x in (attachments or []) if isinstance(x, dict) and str(x.get("kind") or "").lower() == "pdf" and x.get("path")]
            explicit_edit_pdf = (
                str(doc_mode or "").lower() == "edit"
                and any(k in prompt.lower() for k in ("ផ្ទៀងផ្ទាត់", "reconcile", "បន្ថែម", "append", "កែតារាង"))
            )
            if pdf_atts and app_sel != "telegram" and not explicit_edit_pdf:
                pdf_path = str(pdf_atts[0]["path"])
                inferred_pdf_app = _oce.infer_target_app(prompt, target_app=app_sel)[0]
                page_hint = _aload.parse_page_range_from_prompt(prompt)

                if inferred_pdf_app == "excel" and self._pdf_excel_mode != "summary":
                    self._emit_ui("status", "📊 កំពុងទាញតារាងពី PDF ចូល Excel...", job_seq)
                    x_plan = _pdfi.plan_pdf_to_excel(pdf_path, prompt=prompt, page_range=page_hint or None, progress_fn=lambda m: self._emit_ui("status", m, job_seq), stop_event=self._action_stop)
                    if not x_plan.get("ok"):
                        self._emit_ui("done", (False, str(x_plan.get("reply_kh") or "រកមិនឃើញតារាងក្នុង PDF")), job_seq)
                        return
                    if not self._exec_lock.acquire(timeout=1.5):
                        self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ"), job_seq)
                        return
                    try:
                        import win32com.client  # type: ignore
                        xl_app = win32com.client.Dispatch("Excel.Application")
                        xl_app.Visible = True
                        x_res = _pdfi.export_excel_sheets_com(x_plan["sheets"], com_app=xl_app, mode=speed_mode, stop_event=self._action_stop, progress_fn=lambda m: self._emit_ui("status", m, job_seq))
                        self._emit_ui("retain_source", list(attachments or []), job_seq)
                        self._emit_ui("sticky_doc", ("excel", str(x_res.get("doc_name") or "Book1")), job_seq)
                        self._emit_ui("done", (True, str(x_res.get("result") or "✅ នាំចូល PDF ចូល Excel រួចរាល់")), job_seq)
                        return
                    except Exception:
                        out_x = _op.ensure_unique_path(os.path.join(_op.get_default_output_folder(), _op.sanitize_office_filename(os.path.splitext(os.path.basename(pdf_path))[0], default_stem="pdf_tables", ext=".xlsx")))
                        _pdfi.export_excel_sheets_openpyxl(x_plan["sheets"], out_x)
                        self._emit_ui("retain_source", list(attachments or []), job_seq)
                        self._emit_ui("sticky_doc", ("excel", os.path.basename(out_x)), job_seq)
                        self._emit_ui("done", (True, f"✅ បានបង្កើត Excel៖ {os.path.basename(out_x)}"), job_seq)
                        return
                    finally:
                        self._exec_lock.release()

                if inferred_pdf_app == "powerpoint":
                    self._emit_ui("status", "📙 កំពុងនាំចូល PDF ចូល PowerPoint (គ្មាន Wikimedia)...", job_seq)
                    if not self._exec_lock.acquire(timeout=1.5):
                        self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ"), job_seq)
                        return
                    try:
                        import win32com.client  # type: ignore
                        ppt_app = win32com.client.Dispatch("PowerPoint.Application")
                        ppt_app.Visible = True
                        pr = _pdfi.import_pdf_to_powerpoint(
                            pdf_path,
                            mode=self._pdf_ppt_mode,
                            page_range=page_hint or None,
                            prompt=prompt,
                            com_app=ppt_app,
                            stop_event=self._action_stop,
                            progress_fn=lambda m: self._emit_ui("status", m, job_seq),
                        )
                        if not pr.get("ok"):
                            # ZERO SILENT FALLBACK to AI topic slides / Wikimedia!
                            self._emit_ui("done", (False, str(pr.get("error") or "❌ មិនអាចអាន/Render PDF ចូល PowerPoint បានទេ")), job_seq)
                            return
                        self._emit_ui("retain_source", list(attachments or []), job_seq)
                        self._emit_ui("sticky_doc", ("powerpoint", str(pr.get("doc_name") or "Presentation1")), job_seq)
                        done_p = str(pr.get("result") or f"✅ បាននាំចូល PDF ចូល PowerPoint ({pr.get('slides', 0)} ស្លាយ) — {pr.get('doc_name')}")
                        self._emit_ui("done", (True, done_p), job_seq)
                        return
                    except _ha.TaskAbortedError:
                        self._emit_ui("done", (False, "⏹ បានបញ្ឈប់តាមសំណើ"), job_seq)
                        return
                    except Exception as exc:
                        self._emit_ui("done", (False, f"❌ មិនអាចអាន/Render PDF ចូល PowerPoint បាន៖ {str(exc)[:140]}"), job_seq)
                        return
                    finally:
                        self._exec_lock.release()

                if inferred_pdf_app == "word" and (attachment_mode or self._attachment_mode) != "summary" and self._pdf_word_mode != "summary":
                    w_mode = self._pdf_word_mode
                    if w_mode in ("exact_image", "auto"):
                        if not self._exec_lock.acquire(timeout=1.5):
                            self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ"), job_seq)
                            return
                        try:
                            ex_res = _pdfi.import_pdf_to_word_exact_image(
                                pdf_path,
                                page_range=page_hint or None,
                                stop_event=self._action_stop,
                                progress_fn=lambda m: self._emit_ui("status", m, job_seq),
                            )
                            if not ex_res.get("ok"):
                                self._emit_ui("done", (False, str(ex_res.get("error") or "❌ មិនអាច Render PDF ចូល Word បានទេ")), job_seq)
                                return
                            self._emit_ui("retain_source", list(attachments or []), job_seq)
                            self._emit_ui("sticky_doc", ("word", str(ex_res.get("doc_name") or "Document1")), job_seq)
                            self._emit_ui("done", (True, str(ex_res.get("result") or "✅ នាំចូល PDF ដូចដើមរួចរាល់")), job_seq)
                            return
                        except _ha.TaskAbortedError:
                            self._emit_ui("done", (False, "⏹ បានបញ្ឈប់តាមសំណើ"), job_seq)
                            return
                        finally:
                            self._exec_lock.release()

                    if w_mode in ("word_native_en", "word_native"):
                        if not self._exec_lock.acquire(timeout=1.5):
                            self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ"), job_seq)
                            return
                        try:
                            nat_res = _pdfi.import_pdf_to_word_native(pdf_path, stop_event=self._action_stop, progress_fn=lambda m: self._emit_ui("status", m, job_seq), auto_guard=True)
                            if nat_res.get("ok"):
                                self._emit_ui("retain_source", list(attachments or []), job_seq)
                                self._emit_ui("sticky_doc", ("word", str(nat_res.get("doc_name") or "Document1")), job_seq)
                                self._emit_ui("done", (True, str(nat_res.get("result") or "✅ នាំចូល Word Native រួចរាល់")), job_seq)
                                return
                            # Refuse Khmer Word PDF Reflow -> fall back safely to exact_image!
                            self._emit_ui("status", f"⚠️ {nat_res.get('reason') or 'ប្ដូរទៅ 🖼 ដូច PDF ដើម...'}", job_seq)
                            ex_fb = _pdfi.import_pdf_to_word_exact_image(pdf_path, page_range=page_hint or None, stop_event=self._action_stop, progress_fn=lambda m: self._emit_ui("status", m, job_seq))
                            if ex_fb.get("ok"):
                                self._emit_ui("retain_source", list(attachments or []), job_seq)
                                self._emit_ui("sticky_doc", ("word", str(ex_fb.get("doc_name") or "Document1")), job_seq)
                                self._emit_ui("done", (True, str(ex_fb.get("result") or "✅ នាំចូល PDF ដូចដើមរួចរាល់")), job_seq)
                                return
                            self._emit_ui("done", (False, str(ex_fb.get("error") or "❌ មិនអាច Render PDF បានទេ")), job_seq)
                            return
                        finally:
                            self._exec_lock.release()

                    # `ai_editable`: Visual-only PNG page-by-page + auto-split + real cropped images!
                    plan_b = _pdfi.plan_pdf_to_word_ai_1to1(pdf_path, prompt=prompt, page_range=page_hint or None, progress_fn=lambda m: self._emit_ui("status", m, job_seq), stop_event=self._action_stop)
                    if not plan_b.get("ok") or not plan_b.get("jobs"):
                        self._emit_ui("done", (False, str(plan_b.get("reply_kh") or "❌ មិនអាចអាន PDF ជាអក្សរកែបានទេ")), job_seq)
                        return
                    if not self._exec_lock.acquire(timeout=1.5):
                        self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ"), job_seq)
                        return
                    try:
                        res_b = _lo.run_office_create_job(job=plan_b["jobs"][0], execution_mode=speed_mode, doc_mode="new", goal=prompt, stop_event=self._action_stop, progress_fn=lambda m: self._emit_ui("status", m, job_seq), log_fn=self._log)
                        if res_b.get("ok"):
                            nm_b = str(res_b.get("doc_name") or os.path.basename(str(res_b.get("filepath") or "")) or "Document1")
                            self._emit_ui("retain_source", list(attachments or []), job_seq)
                            self._emit_ui("sticky_doc", ("word", nm_b), job_seq)
                            self._emit_ui("done", (True, str(res_b.get("result") or plan_b["reply_kh"])), job_seq)
                            return
                        self._emit_ui("done", (False, f"❌ {res_b.get('result') or 'Import failed'}"), job_seq)
                        return
                    finally:
                        self._exec_lock.release()

            # 1) Telegram Desktop direct human-step messaging (`✈️ Telegram` pill OR `Auto` intent!)
            if app_sel == "telegram" or (app_sel == "auto" and _tg.infer_is_telegram_prompt(prompt)):
                self._log(f"[TextCmd] route_select=telegram mode={doc_mode}")
                if not self._exec_lock.acquire(timeout=1.5):
                    self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ — ចុច ⏹ ឬរង់ចាំបន្តិច"), job_seq)
                    return
                try:
                    same_chat_flag = (doc_mode == "edit")
                    tg_res = _tg.run_telegram_desktop_task(
                        prompt=prompt,
                        same_chat=same_chat_flag,
                        execution_mode=speed_mode,
                        stop_event=self._action_stop,
                        progress_fn=lambda m: self._emit_ui("status", m, job_seq),
                        log_fn=self._log,
                        attachments=attachments or None,
                    )
                    if tg_res.get("ok") and tg_res.get("needs_send_confirm"):
                        self._emit_ui("tg_confirm", (str(tg_res.get("chat_title") or ""), prompt, str(tg_res.get("result") or "")), job_seq)
                    elif tg_res.get("ok"):
                        self._emit_ui("done", (True, str(tg_res.get("result") or "✅ Telegram រួចរាល់")), job_seq)
                    else:
                        self._emit_ui("done", (False, str(tg_res.get("result") or "❌ Telegram Error")), job_seq)
                finally:
                    self._exec_lock.release()
                return

            # 1B) Universal PC & All-Apps Controller (`🖥️ PC` pill OR `Auto` general PC/app intent!)
            if app_sel == "pc" or (app_sel == "auto" and _puc.infer_is_pc_command(prompt)):
                t_pc0 = time.monotonic()
                self._log(f"[TextCmd] route_select=pc app={app_sel}")
                if not self._exec_lock.acquire(timeout=1.5):
                    self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ — ចុច ⏹ ឬរង់ចាំបន្តិច"), job_seq)
                    return
                try:
                    pc_res = _puc.run_pc_command(
                        prompt=prompt,
                        confirmed=False,
                        stop_event=self._action_stop,
                        progress_fn=lambda m: self._emit_ui("status", m, job_seq),
                        log_fn=self._log,
                    )
                    pc_ms = int(round((time.monotonic() - t_pc0) * 1000))
                    self._log(
                        f"[Perf] trigger=drawer app=pc mode=pc speed={speed_mode} "
                        f"stt_ms=0 plan_ms=0 com_ms=0 exec_ms={pc_ms} total_ms={pc_ms} calls=1 ok={str(bool(pc_res.get('ok'))).lower()}"
                    )
                    if pc_res.get("aborted"):
                        self._emit_ui("done", (False, "⏹ បានបញ្ឈប់តាមសំណើ"), job_seq)
                    elif pc_res.get("needs_confirm"):
                        self._emit_ui("office_confirm", {
                            "is_pc_command": True,
                            "prompt": prompt,
                            "doc_name": "PC",
                            "summary_kh": str(pc_res.get("confirm_summary_kh") or "យល់ព្រមអនុវត្តបញ្ជា PC?"),
                        }, job_seq)
                    elif pc_res.get("ask_user"):
                        self._emit_ui("done", (False, str(pc_res.get("summary") or "❓ សូមបញ្ជាក់បន្ថែម")), job_seq)
                    elif pc_res.get("ok"):
                        self._emit_ui("done", (True, str(pc_res.get("summary") or "✅ រួចរាល់")), job_seq)
                    else:
                        self._emit_ui("done", (False, f"❌ {pc_res.get('error') or pc_res.get('summary') or 'PC command failed'}"), job_seq)
                finally:
                    self._exec_lock.release()
                return

            # 2) Sticky Same-Document Mode check (`new` ONLY if explicit button / new-file words / no open doc!)
            active_doc_ctx: Dict[str, Any] = {"ok": False, "kind": ""}
            check_cands = [app_sel] if app_sel in ("word", "excel", "powerpoint") else (
                [self._last_target_app] if self._last_target_app in ("word", "excel", "powerpoint") else ["word", "excel", "powerpoint"]
            )
            want_doc = str(selected_doc_name or self._selected_doc_name or "").strip()
            if not _ob.detect_explicit_new_file_intent(prompt):
                for cand in check_cands:
                    try:
                        c_try = _ob.read_office_context(cand, doc_name=want_doc)
                    except TypeError:
                        c_try = _ob.read_office_context(cand)
                    if c_try.get("ok"):
                        active_doc_ctx = c_try
                        break
            effective_mode = _ob.resolve_effective_doc_mode(
                prompt=prompt,
                requested_mode=doc_mode,
                active_doc_exists=bool(active_doc_ctx.get("ok")),
            )

            if effective_mode == "edit":
                t_edit0 = time.monotonic()
                self._emit_ui("status", "📘 កំពុងអានឯកសារ Office ដែលកំពុងបើក...", job_seq)
                ctx = active_doc_ctx
                kind = str(ctx.get("kind") or "")
                dname = str(ctx.get("doc_name") or want_doc or kind.capitalize())
                if not kind or not ctx.get("ok"):
                    self._log("[TextCmd] exec_done ok=False route=edit err=no_open_office_doc")
                    self._emit_ui("done", (False, "❌ កំហុស៖ រកមិនឃើញឯកសារ Office កំពុងបើកទេ — សូមប្ដូរទៅ «📄 បង្កើតថ្មី»!"), job_seq)
                    return
                self._emit_ui("status", f"⏳ កំពុងវិភាគបញ្ជាសម្រាប់ {dname}...", job_seq)
                t_pl0 = time.monotonic()
                eff_edit_atts = attachments if attachments else list(self._last_source_attachments)
                if eff_edit_atts:
                    plan = _oce.plan_office_copilot_turn(user_text=prompt, context=ctx, attachments=eff_edit_atts)
                else:
                    plan = _oce.plan_office_copilot_turn(user_text=prompt, context=ctx)
                plan_ms_ed = int(round((time.monotonic() - t_pl0) * 1000))
                if not plan.get("ok"):
                    err_p = str(plan.get("reply_kh") or "Planning failed")
                    self._log(f"[TextCmd] exec_done ok=False route=edit err={err_p[:120]}")
                    self._emit_ui("done", (False, f"❌ កំហុស៖ {err_p}"), job_seq)
                    return
                if plan.get("action") == "answer":
                    self._log("[TextCmd] exec_done ok=True route=answer err=")
                    self._emit_ui("done", (True, f"✅ {plan.get('reply_kh') or 'រួចរាល់'}"), job_seq)
                    return
                if plan.get("needs_confirm"):
                    summary_kh = str(plan.get("confirm_summary_kh") or plan.get("reply_kh") or f"ជំនួសអត្ថបទទាំងអស់ក្នុង {dname}?")
                    self._log(f"[TextCmd] confirm_requested route=edit action={plan.get('action')} doc={dname}")
                    self._emit_ui("office_confirm", {
                        "kind": kind,
                        "doc_name": dname,
                        "action": plan["action"],
                        "params": plan.get("params") or {},
                        "reply_kh": str(plan.get("reply_kh") or ""),
                        "summary_kh": summary_kh,
                        "speed_mode": speed_mode,
                    }, job_seq)
                    return
                if not self._exec_lock.acquire(timeout=1.5):
                    self._log("[TextCmd] exec_done ok=False route=edit err=lock_busy")
                    self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ — សូមរង់ចាំ ឬចុច ⏹ បញ្ឈប់"), job_seq)
                    return
                try:
                    self._emit_ui("status", f"⌨️ កំពុងកែក្នុង {dname}...", job_seq)
                    t_ex0 = time.monotonic()
                    try:
                        res = _ob.execute_office_action(
                            kind=kind,
                            action=plan["action"],
                            params=plan.get("params") or {},
                            mode=speed_mode,
                            stop_event=self._action_stop,
                            doc_name=dname,
                        )
                    except TypeError:
                        res = _ob.execute_office_action(
                            kind=kind,
                            action=plan["action"],
                            params=plan.get("params") or {},
                            mode=speed_mode,
                            stop_event=self._action_stop,
                        )
                    ex_ms_ed = int(round((time.monotonic() - t_ex0) * 1000))
                    tot_ms_ed = int(round((time.monotonic() - t_edit0) * 1000))
                    ok_ed = bool(res.get("ok"))
                    self._log(
                        f"[Perf] trigger=drawer app={kind} mode=edit speed={speed_mode} "
                        f"stt_ms=0 plan_ms={plan_ms_ed} com_ms=0 exec_ms={ex_ms_ed} "
                        f"total_ms={tot_ms_ed} calls=1 ok={str(ok_ed).lower()}"
                    )
                    if ok_ed:
                        resolved_name = str(res.get("doc_name") or dname)
                        self._log(f"[TextCmd] exec_done ok=True route=edit saved={resolved_name} err=")
                        self._emit_ui("sticky_doc", (kind, resolved_name), job_seq)
                        self._emit_ui("done", (True, f"✅ រួចរាល់ក្នុង {resolved_name} — {res.get('summary') or plan.get('reply_kh')}"), job_seq)
                    else:
                        err_a = str(res.get("error") or "Action failed")
                        self._log(f"[TextCmd] exec_done ok=False route=edit err={err_a[:120]}")
                        self._emit_ui("done", (False, f"❌ កំហុស៖ {err_a}"), job_seq)
                finally:
                    self._exec_lock.release()
                return

            # Brand-new rich document(s) creation (single or multi-file `jobs[]`)
            t0 = time.monotonic()
            self._log("[TextCmd] plan_start")
            self._emit_ui("status", "⏳ កំពុងរៀបគម្រោង...", job_seq)
            if attachments:
                plan = _oce.plan_document_from_wish(
                    prompt=prompt,
                    target_app=app_sel,
                    doc_mode="new",
                    preferences={"speed_mode": speed_mode},
                    attachments=attachments,
                    attachment_mode=(attachment_mode or self._attachment_mode),
                    progress_fn=lambda m: self._emit_ui("status", m, job_seq),
                    stop_event=self._action_stop,
                )
            else:
                plan = _oce.plan_document_from_wish(
                    prompt=prompt,
                    target_app=app_sel,
                    doc_mode="new",
                    preferences={"speed_mode": speed_mode},
                )
            plan_ms = int(round((time.monotonic() - t0) * 1000))
            if not plan.get("ok") or not plan.get("jobs"):
                err_pl = str(plan.get("reply_kh") or "មិនអាចរៀបចំប្លង់បានទេ")
                self._log(f"[TextCmd] plan_done action=failed ms={plan_ms} err={err_pl[:120]}")
                self._log(f"[TextCmd] exec_done ok=False saved= err={err_pl[:120]}")
                self._emit_ui("done", (False, f"❌ កំហុស AI៖ {err_pl}"), job_seq)
                return

            jobs: List[Dict[str, Any]] = list(plan["jobs"])
            self._log(f"[TextCmd] plan_done action={jobs[0].get('action')} jobs={len(jobs)} ms={plan_ms}")
            lock_ok = self._exec_lock.acquire(timeout=1.5)
            self._log(f"[TextCmd] lock_acquired={str(lock_ok).lower()}")
            if not lock_ok:
                self._log("[TextCmd] exec_done ok=False saved= err=lock_busy")
                self._emit_ui("done", (False, "⚠️ មានការងារផ្សេងកំពុងដំណើរការ — ចុច ⏹ ឬរង់ចាំបន្តិច"), job_seq)
                return
            try:
                summaries: List[str] = []
                for idx, job in enumerate(jobs, start=1):
                    if self._action_stop.is_set() or self._stop_event.is_set():
                        self._log("[TextCmd] exec_done ok=False saved= err=aborted")
                        self._emit_ui("done", (False, "⏹ បានបញ្ឈប់តាមសំណើ"), job_seq)
                        return
                    app_name = str(job.get("app") or "word").capitalize()
                    if app_name.lower() == "word" and _dw.resolve_include_conclusion(prompt, toggle_mode=("on" if self._include_conclusion else "off")) == "off":
                        if isinstance(job.get("spec"), dict):
                            job["spec"].pop("conclusion", None)
                    self._log(f"[TextCmd] exec_start route={speed_mode} app={app_name.lower()} idx={idx}/{len(jobs)}")
                    self._emit_ui("status", f"📘 [{idx}/{len(jobs)}] កំពុងបើក {app_name}...", job_seq)
                    res = _lo.run_office_create_job(
                        job=job,
                        execution_mode=speed_mode,
                        doc_mode="new",
                        goal=prompt,
                        stop_event=self._action_stop,
                        progress_fn=lambda m: self._emit_ui("status", f"⌨️ {m}", job_seq),
                        plan_ms=plan_ms if idx == 1 else 0,
                        log_fn=self._log,
                    )
                    route_used = str(res.get("route") or route_used or speed_mode)
                    if res.get("aborted"):
                        self._log(f"[TextCmd] exec_done ok=False route={route_used} saved= err=aborted")
                        self._emit_ui("done", (False, "⏹ បានបញ្ឈប់តាមសំណើ"), job_seq)
                        return
                    if not res.get("ok"):
                        err_r = str(res.get("result") or "Create failed")
                        self._log(f"[TextCmd] exec_done ok=False route={route_used} saved= err={err_r[:120]}")
                        self._emit_ui("done", (False, f"❌ កំហុស៖ {err_r}"), job_seq)
                        return
                    saved_fp = str(res.get("filepath") or "")
                    doc_nm = str(res.get("doc_name") or "")
                    label = os.path.basename(saved_fp) or doc_nm or str(job.get("filename") or app_name)
                    if doc_nm or saved_fp:
                        # Auto-switch Drawer to sticky `edit` mode after creating a new document!
                        self._emit_ui("sticky_doc", (app_name.lower(), doc_nm or os.path.basename(saved_fp)), job_seq)
                    summaries.append(label)
                self._log(f"[TextCmd] exec_done ok=True route={route_used} saved={','.join(summaries)} err=")
                rep_meta = plan.get("meta") if isinstance(plan.get("meta"), dict) else None
                if attachments:
                    self._emit_ui("retain_source", list(attachments), job_seq)
                if rep_meta and rep_meta.get("attachment_mode") == "replica":
                    done_msg = (
                        f"✅ ចម្លងពេញលេញ — ទំព័រ {rep_meta.get('pages_read', 1)}/{rep_meta.get('pages_total', 1)} · "
                        f"កថាខណ្ឌ {rep_meta.get('paragraphs', 0)} · តារាង {rep_meta.get('tables', 0)} "
                        f"({', '.join(summaries)})"
                    )
                    if int(rep_meta.get("unclear_count") or 0) > 0:
                        done_msg += f" — មាន [មិនច្បាស់] {rep_meta['unclear_count']}"
                else:
                    done_msg = f"🟢 កំពុងភ្ជាប់៖ {', '.join(summaries)} — បញ្ជាបន្តនឹងធ្វើក្នុងឯកសារនេះ"
                self._emit_ui("done", (True, done_msg), job_seq)
            finally:
                self._exec_lock.release()
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {str(exc)[:140]}"
            self._log(f"[TextCmd] exec_done ok=False route={route_used or 'err'} err={err_msg}")
            self._emit_ui("done", (False, f"❌ កំហុស៖ {str(exc)[:140]}"), job_seq)
        finally:
            if job_seq is not None:
                with self._state_lock:
                    if job_seq == self._job_seq and self._busy:
                        self._busy = False
                        self._ui_queue.put(("worker_done", None))
            if com_inited and pythoncom_mod is not None:
                try:
                    pythoncom_mod.CoUninitialize()
                except Exception:
                    pass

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
                kind, payload = self._ui_queue.get_nowait()
                if kind == "quit":
                    self._root.destroy()
                    return
                if kind == "show_focus":
                    self._visible = True
                    if self._on_visibility_change is not None:
                        try:
                            self._on_visibility_change(True)
                        except Exception:
                            pass
                    self._root.deiconify()
                    self._root.lift()
                    self._root.attributes("-topmost", True)
                    self._sync_sticky_mode_on_open()
                    self._refresh_open_docs_async()
                    try:
                        self._root.after(20, self._input_text.focus)
                    except Exception:
                        pass
                elif kind == "hide":
                    self._visible = False
                    if self._on_visibility_change is not None:
                        try:
                            self._on_visibility_change(False)
                        except Exception:
                            pass
                    self._root.withdraw()
                elif kind == "cancel_reset":
                    self._hide_office_confirm_bar()
                    self._restore_send_button(busy=False)
                    self._set_status(str(payload), "ready")
                elif kind == "worker_done":
                    self._restore_send_button(busy=False)
                elif kind == "open_docs":
                    self._apply_open_docs_list(list(payload or []))
                elif kind == "sticky_doc":
                    sk_app, sk_name = payload
                    self._last_target_app = str(sk_app or "")
                    self._last_doc_name = str(sk_name or "")
                    self._selected_doc_name = str(sk_name or "")
                    self._doc_mode = "edit"
                    self._apply_sticky_doc_to_dropdown(self._last_target_app, self._last_doc_name)
                    self._refresh_toggle_styles()
                    self._rebuild_preset_chips(pick_khmer_font(self._root))
                    self._refresh_open_docs_async()
                elif kind == "retain_source":
                    self.retain_source_attachments(list(payload or []))
                elif kind == "tg_confirm":
                    c_title, p_txt, st_txt = payload
                    with self._state_lock:
                        self._busy = False
                    self._restore_send_button(busy=False)
                    self._set_status(st_txt, "ok")
                    self._show_tg_confirm_bar(c_title, p_txt)
                elif kind == "office_confirm":
                    with self._state_lock:
                        self._busy = False
                    self._restore_send_button(busy=False)
                    p_dict = dict(payload or {})
                    self._set_status(f"⚠️ ត្រូវការបញ្ជាក់៖ {p_dict.get('summary_kh') or ''}", "working")
                    self._show_office_confirm_bar(p_dict)
                elif kind == "status":
                    self._set_status(str(payload), "working")
                elif kind == "done":
                    with self._state_lock:
                        self._busy = False
                    ok_d, msg_d = payload
                    self._restore_send_button(busy=False)
                    self._set_status(str(msg_d), "ok" if ok_d else "error")
                    if ok_d:
                        try:
                            self._input_text.clear()
                        except Exception:
                            pass
                        # Clear active attachment queue WITHOUT deleting retained `last_source_attachments`!
                        self._attachments = []
                        self._rebuild_attachment_strip()
        except queue.Empty:
            pass
        if self._root is not None:
            self._root.after(70, self._poll_ui_queue)

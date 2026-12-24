"""
pc_agent/win32_unicode_input.py - Queue-Safe Native Win32 Unicode Khmer Input
=============================================================================
Embeds a native Win32 Unicode `RICHEDIT50W` (`Msftedit.dll`, fallback Unicode `EDIT`)
inside a `tkinter.Frame` container so typing Khmer Unicode (`U+1780..U+17FF`, NiDA /
Windows Khmer layout, subjoined `្`) works natively with ZERO `????`.

64-bit Safety & Zero Re-entrancy:
  - Uses explicit 64-bit ctypes types (`HWND = c_void_p`, `WPARAM = c_size_t`,
    `LPARAM = c_ssize_t`, `LRESULT = c_ssize_t`, `UINT_PTR = c_size_t`,
    `DWORD_PTR = c_size_t`) on EVERY Win32 call.
  - Prefers `comctl32.SetWindowSubclass` / `DefSubclassProc` / `RemoveWindowSubclass`
    (with `SetWindowLongPtrW` fallback).
  - NEVER calls any Tkinter method (`after`, `on_submit`, `withdraw`, `destroy`,
    `tk_popup`) inside `WndProc` / `SUBCLASSPROC`! Events are placed into a
    thread-safe `queue.Queue` and drained on the Tk main thread via `after(40, ...)`.
  - Entire `SUBCLASSPROC` / `WndProc` body is guarded by `try ... except BaseException`.
  - Graceful fallback to `tkinter.Text` on non-Windows or headless tests.
"""

from __future__ import annotations

import ctypes
import queue
import sys
import traceback
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Tuple


# Win32 constants
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_TABSTOP = 0x00010000
WS_VSCROLL = 0x00200000
ES_MULTILINE = 0x0004
ES_AUTOVSCROLL = 0x0040
ES_WANTRETURN = 0x1000
ES_LEFT = 0x0000

WM_SETFONT = 0x0030
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_SETTEXT = 0x000C
WM_KEYDOWN = 0x0100
WM_CHAR = 0x0102
WM_CTLCOLOREDIT = 0x0133
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_CUT = 0x0300
WM_COPY = 0x0301
WM_PASTE = 0x0302
WM_DROPFILES = 0x0233
WM_USER = 0x0400

EM_SETSEL = 0x00B1
EM_REPLACESEL = 0x00C2
EM_UNDO = 0x00C7
EM_SETMARGINS = 0x00D3
EC_LEFTMARGIN = 0x0001
EC_RIGHTMARGIN = 0x0002

EM_SETBKGNDCOLOR = WM_USER + 67
EM_SETCHARFORMAT = WM_USER + 68
EM_SETTEXTMODE = WM_USER + 89
SCF_DEFAULT = 0x0000
SCF_ALL = 0x0004
TM_PLAINTEXT = 1
TM_MULTILEVELUNDO = 8

CFM_FACE = 0x20000000
CFM_SIZE = 0x80000000
CFM_COLOR = 0x40000000
CFM_CHARSET = 0x08000000
DEFAULT_CHARSET = 1

GWLP_WNDPROC = -4
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
TRANSPARENT = 1

VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11

FW_NORMAL = 400
CLEARTYPE_QUALITY = 5
_POLL_INTERVAL_MS = 40


def hex_to_colorref(hex_color: str, fallback: int = 0x0020120B) -> int:
    """Converts `#RRGGBB` to Win32 `COLORREF` (`0x00BBGGRR`)."""
    s = str(hex_color or "").strip().lstrip("#")
    if len(s) != 6:
        return fallback
    try:
        r = int(s[0:2], 16)
        g = int(s[2:4], 16)
        b = int(s[4:6], 16)
        return (b << 16) | (g << 8) | r
    except Exception:
        return fallback


def normalize_win32_text(raw: str) -> str:
    """Normalizes CRLF/CR to LF and enforces Unicode NFC."""
    return unicodedata.normalize("NFC", str(raw or "").replace("\r\n", "\n").replace("\r", "\n"))


def to_win32_crlf(text: str) -> str:
    """Normalizes Unicode NFC and converts line endings to CRLF for Win32 controls."""
    return normalize_win32_text(text).replace("\n", "\r\n")


def decide_return_action(shift_down: bool, ctrl_down: bool = False, is_repeat: bool = False) -> str:
    """Determines Enter key action: `'newline'`, `'ignore'`, or `'submit'`."""
    if shift_down:
        return "newline"
    if ctrl_down or is_repeat:
        return "ignore"
    return "submit"


# ---------------------------------------------------------------------------
# Lazy 64-bit Safe Win32 API Binding
# ---------------------------------------------------------------------------

_W32: Optional[Dict[str, Any]] = None
_MSFTEDIT_HANDLE: Any = None
_NEXT_SUBCLASS_ID = 0xDA1A00


def _alloc_subclass_id() -> int:
    global _NEXT_SUBCLASS_ID
    _NEXT_SUBCLASS_ID += 1
    return _NEXT_SUBCLASS_ID


def _load_win32_api() -> Optional[Dict[str, Any]]:
    global _W32, _MSFTEDIT_HANDLE
    if sys.platform != "win32":
        return None
    if _W32 is not None:
        return _W32

    from ctypes import wintypes

    HWND = ctypes.c_void_p
    WPARAM = ctypes.c_size_t
    LPARAM = ctypes.c_ssize_t
    LRESULT = ctypes.c_ssize_t
    UINT_PTR = ctypes.c_size_t
    DWORD_PTR = ctypes.c_size_t
    LONG_PTR = ctypes.c_ssize_t

    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, wintypes.UINT, WPARAM, LPARAM)
    SUBCLASSPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, wintypes.UINT, WPARAM, LPARAM, UINT_PTR, DWORD_PTR)

    class CHARFORMAT2W(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("dwMask", wintypes.DWORD),
            ("dwEffects", wintypes.DWORD),
            ("yHeight", wintypes.LONG),
            ("yOffset", wintypes.LONG),
            ("crTextColor", wintypes.COLORREF),
            ("bCharSet", ctypes.c_ubyte),
            ("bPitchAndFamily", ctypes.c_ubyte),
            ("szFaceName", wintypes.WCHAR * 32),
            ("wWeight", wintypes.WORD),
            ("sSpacing", wintypes.SHORT),
            ("crBackColor", wintypes.COLORREF),
            ("lcid", wintypes.LCID),
            ("dwReserved", wintypes.DWORD),
            ("sStyle", wintypes.SHORT),
            ("wKerning", wintypes.WORD),
            ("bUnderlineType", ctypes.c_ubyte),
            ("bAnimation", ctypes.c_ubyte),
            ("bRevAuthor", ctypes.c_ubyte),
            ("bUnderlineColor", ctypes.c_ubyte),
        ]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    kernel32.LoadLibraryW.argtypes = [wintypes.LPCWSTR]
    kernel32.LoadLibraryW.restype = ctypes.c_void_p

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        HWND, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = HWND

    user32.IsWindow.argtypes = [HWND]
    user32.IsWindow.restype = wintypes.BOOL

    user32.DestroyWindow.argtypes = [HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    user32.SetWindowPos.argtypes = [
        HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL

    user32.SetFocus.argtypes = [HWND]
    user32.SetFocus.restype = HWND

    user32.SendMessageW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
    user32.SendMessageW.restype = LRESULT

    user32.CallWindowProcW.argtypes = [LONG_PTR, HWND, wintypes.UINT, WPARAM, LPARAM]
    user32.CallWindowProcW.restype = LRESULT

    set_ptr = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
    set_ptr.argtypes = [HWND, ctypes.c_int, LONG_PTR]
    set_ptr.restype = LONG_PTR

    user32.GetKeyState.argtypes = [ctypes.c_int]
    user32.GetKeyState.restype = ctypes.c_short

    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL

    if hasattr(user32, "GetDpiForWindow"):
        user32.GetDpiForWindow.argtypes = [HWND]
        user32.GetDpiForWindow.restype = wintypes.UINT

    gdi32.CreateFontW.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPCWSTR,
    ]
    gdi32.CreateFontW.restype = ctypes.c_void_p

    gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    gdi32.CreateSolidBrush.restype = ctypes.c_void_p

    gdi32.SetTextColor.argtypes = [ctypes.c_void_p, wintypes.COLORREF]
    gdi32.SetTextColor.restype = wintypes.COLORREF

    gdi32.SetBkColor.argtypes = [ctypes.c_void_p, wintypes.COLORREF]
    gdi32.SetBkColor.restype = wintypes.COLORREF

    gdi32.SetBkMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdi32.SetBkMode.restype = ctypes.c_int

    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteObject.restype = wintypes.BOOL

    # Optional comctl32 safe subclass API (preferred over SetWindowLongPtrW on 64-bit Windows)
    comctl32 = None
    has_subclass_api = False
    try:
        comctl32 = ctypes.WinDLL("comctl32", use_last_error=True)
        comctl32.SetWindowSubclass.argtypes = [HWND, SUBCLASSPROC, UINT_PTR, DWORD_PTR]
        comctl32.SetWindowSubclass.restype = wintypes.BOOL
        comctl32.DefSubclassProc.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
        comctl32.DefSubclassProc.restype = LRESULT
        comctl32.RemoveWindowSubclass.argtypes = [HWND, SUBCLASSPROC, UINT_PTR]
        comctl32.RemoveWindowSubclass.restype = wintypes.BOOL
        has_subclass_api = True
    except Exception:
        comctl32 = None
        has_subclass_api = False

    # Optional shell32 safe drag-and-drop API (`WM_DROPFILES`, 64-bit HDROP = c_void_p)
    shell32 = None
    has_drop_api = False
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.DragAcceptFiles.argtypes = [HWND, wintypes.BOOL]
        shell32.DragAcceptFiles.restype = None
        shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        shell32.DragQueryFileW.restype = wintypes.UINT
        shell32.DragFinish.argtypes = [ctypes.c_void_p]
        shell32.DragFinish.restype = None
        has_drop_api = True
    except Exception:
        shell32 = None
        has_drop_api = False

    try:
        _MSFTEDIT_HANDLE = kernel32.LoadLibraryW("Msftedit.dll")
    except Exception:
        _MSFTEDIT_HANDLE = None

    _W32 = {
        "user32": user32,
        "kernel32": kernel32,
        "gdi32": gdi32,
        "comctl32": comctl32,
        "has_subclass_api": has_subclass_api,
        "shell32": shell32,
        "has_drop_api": has_drop_api,
        "set_window_long_ptr": set_ptr,
        "HWND": HWND,
        "WPARAM": WPARAM,
        "LPARAM": LPARAM,
        "LRESULT": LRESULT,
        "LONG_PTR": LONG_PTR,
        "UINT_PTR": UINT_PTR,
        "DWORD_PTR": DWORD_PTR,
        "WNDPROC": WNDPROC,
        "SUBCLASSPROC": SUBCLASSPROC,
        "CHARFORMAT2W": CHARFORMAT2W,
        "has_msftedit": bool(_MSFTEDIT_HANDLE),
        "POINT": wintypes.POINT,
    }
    return _W32


def extract_hdrop_paths(shell32: Any, hdrop: Any) -> List[str]:
    """64-bit safe extraction of dropped file paths from a Win32 `HDROP` handle (always calls `DragFinish`)."""
    paths: List[str] = []
    if shell32 is None or not hdrop:
        return paths
    h_ptr = ctypes.c_void_p(int(hdrop))
    try:
        count = int(shell32.DragQueryFileW(h_ptr, 0xFFFFFFFF, None, 0) or 0)
        for idx in range(min(count, 32)):
            needed = int(shell32.DragQueryFileW(h_ptr, idx, None, 0) or 0)
            if needed <= 0:
                continue
            buf = ctypes.create_unicode_buffer(needed + 2)
            shell32.DragQueryFileW(h_ptr, idx, buf, needed + 2)
            val = unicodedata.normalize("NFC", buf.value.strip())
            if val:
                paths.append(val)
    except Exception:
        pass
    finally:
        try:
            shell32.DragFinish(h_ptr)
        except Exception:
            pass
    return paths


class Win32DropTarget:
    """
    64-bit safe `WM_DROPFILES` listener attached to any Tk window (`root.winfo_id()`).
    NEVER calls Tkinter inside `SUBCLASSPROC`; pushes dropped file paths into a callback on the main thread.
    """

    def __init__(self, tk_window: Any, on_drop_files: Callable[[List[str]], None], on_error: Optional[Callable[[str], None]] = None) -> None:
        self._tk_window = tk_window
        self._on_drop_files = on_drop_files
        self._on_error = on_error
        self._w32: Optional[Dict[str, Any]] = None
        self._hwnd: int = 0
        self._subclass_id: int = 0
        self._orig_proc: int = 0
        self._cb: Any = None
        self._mode: str = ""
        self._destroyed = False
        self._queue: "queue.Queue[List[str]]" = queue.Queue()
        self._after_id: Any = None
        if sys.platform == "win32":
            self._install()

    @property
    def active(self) -> bool:
        return bool(self._hwnd)

    def _install(self) -> None:
        w32 = _load_win32_api()
        if w32 is None or not w32.get("has_drop_api") or w32.get("shell32") is None:
            return
        shell32 = w32["shell32"]
        user32 = w32["user32"]
        try:
            self._tk_window.update_idletasks()
            hwnd = int(self._tk_window.winfo_id() or 0)
            if not hwnd:
                return
            self._w32 = w32
            self._hwnd = hwnd
            shell32.DragAcceptFiles(hwnd, True)

            if w32["has_subclass_api"] and w32["comctl32"] is not None:
                comctl32 = w32["comctl32"]
                SUBCLASSPROC = w32["SUBCLASSPROC"]
                sub_id = _alloc_subclass_id()

                def _drop_sub(h: Any, msg: int, wparam: int, lparam: int, _u: int, _r: int) -> int:
                    try:
                        if msg == WM_DROPFILES:
                            dropped = extract_hdrop_paths(shell32, wparam)
                            if dropped:
                                self._queue.put_nowait(dropped)
                            return 0
                    except BaseException:
                        pass
                    try:
                        return int(comctl32.DefSubclassProc(h, msg, wparam, lparam))
                    except Exception:
                        return 0

                cb = SUBCLASSPROC(_drop_sub)
                if comctl32.SetWindowSubclass(hwnd, cb, sub_id, 0):
                    self._cb = cb
                    self._subclass_id = sub_id
                    self._mode = "comctl32"
                    self._schedule_poll()
                    return

            set_ptr = w32["set_window_long_ptr"]
            WNDPROC = w32["WNDPROC"]
            LONG_PTR = w32["LONG_PTR"]

            def _drop_wnd(h: Any, msg: int, wparam: int, lparam: int) -> int:
                try:
                    if msg == WM_DROPFILES:
                        dropped = extract_hdrop_paths(shell32, wparam)
                        if dropped:
                            self._queue.put_nowait(dropped)
                        return 0
                except BaseException:
                    pass
                try:
                    return int(user32.CallWindowProcW(self._orig_proc, h, msg, wparam, lparam))
                except Exception:
                    return 0

            cb = WNDPROC(_drop_wnd)
            self._cb = cb
            cb_addr = ctypes.cast(cb, ctypes.c_void_p).value or 0
            self._orig_proc = int(set_ptr(hwnd, GWLP_WNDPROC, LONG_PTR(cb_addr)) or 0)
            self._mode = "gwlp"
            self._schedule_poll()
        except Exception as exc:
            if self._on_error is not None:
                try:
                    self._on_error(f"[Win32DropTarget] {type(exc).__name__}: {exc}")
                except Exception:
                    pass

    def _schedule_poll(self) -> None:
        if self._destroyed:
            return
        try:
            self._after_id = self._tk_window.after(60, self._poll)
        except Exception:
            self._after_id = None

    def _poll(self) -> None:
        self._after_id = None
        if self._destroyed:
            return
        try:
            while True:
                paths = self._queue.get_nowait()
                self._on_drop_files(paths)
        except queue.Empty:
            pass
        except Exception as exc:
            if self._on_error is not None:
                try:
                    self._on_error(f"[Win32DropTarget poll] {exc}")
                except Exception:
                    pass
        self._schedule_poll()

    def destroy(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        if self._after_id is not None:
            try:
                self._tk_window.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        w32 = self._w32
        if w32 is not None and self._hwnd:
            try:
                if w32["user32"].IsWindow(self._hwnd):
                    if w32.get("shell32") is not None:
                        w32["shell32"].DragAcceptFiles(self._hwnd, False)
                    if self._mode == "comctl32" and self._cb is not None and self._subclass_id:
                        w32["comctl32"].RemoveWindowSubclass(self._hwnd, self._cb, self._subclass_id)
                    elif self._mode == "gwlp" and self._orig_proc:
                        w32["set_window_long_ptr"](self._hwnd, GWLP_WNDPROC, w32["LONG_PTR"](self._orig_proc))
            except Exception:
                pass
        self._hwnd = 0
        self._cb = None


class Win32UnicodeTextBox:
    """
    Queue-safe native Win32 Unicode multiline text control (`RICHEDIT50W` / `EDIT`)
    embedded inside a `tkinter.Frame`, with automatic graceful fallback to `tkinter.Text`
    on non-Windows platforms or headless unit tests.
    """

    def __init__(
        self,
        parent_tk: Any,
        on_submit: Optional[Callable[[], None]] = None,
        font_family: str = "Khmer OS Battambang",
        font_size_pt: int = 11,
        bg_hex: str = "#0B1220",
        fg_hex: str = "#F8FAFC",
        border_hex: str = "#334155",
        height_px: int = 92,
        force_tk_fallback: bool = False,
        on_error: Optional[Callable[[str], None]] = None,
        on_paste_clipboard: Optional[Callable[[], bool]] = None,
        on_drop_files: Optional[Callable[[List[str]], None]] = None,
    ) -> None:
        import tkinter as tk

        self._on_submit = on_submit
        self._on_error = on_error
        self._on_paste_clipboard = on_paste_clipboard
        self._on_drop_files = on_drop_files
        self._bypass_paste_intercept = False
        self._font_family = str(font_family or "Khmer OS Battambang")
        self._font_size_pt = max(8, int(font_size_pt or 11))
        self._bg_hex = bg_hex
        self._fg_hex = fg_hex
        self._bg_ref = hex_to_colorref(bg_hex, 0x0020120B)
        self._fg_ref = hex_to_colorref(fg_hex, 0x00FCFAF8)
        self._destroyed = False

        # Queue bridges Win32 SUBCLASSPROC -> Tk main thread with ZERO re-entrancy!
        self._event_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._poll_after_id: Any = None

        self.frame = tk.Frame(
            parent_tk,
            bg=bg_hex,
            height=max(48, int(height_px)),
            highlightbackground=border_hex,
            highlightthickness=1,
            bd=0,
        )
        self.frame.pack_propagate(False)

        self._w32: Optional[Dict[str, Any]] = None
        self._hwnd: int = 0
        self._parent_hwnd: int = 0
        self._class_name: str = ""
        self._hfont: Any = None
        self._hbrush: Any = None

        # Subclass bookkeeping (keep strong refs so GC never frees callbacks!)
        self._subclass_mode: str = ""  # "comctl32" | "gwlp" | ""
        self._ctrl_subclass_id: int = 0
        self._parent_subclass_id: int = 0
        self._orig_wndproc: int = 0
        self._orig_parent_wndproc: int = 0
        self._wndproc_cb: Any = None
        self._parent_wndproc_cb: Any = None

        self._tk_text: Any = None
        self._ctx_menu: Any = None

        self._build_context_menu()
        if not force_tk_fallback and sys.platform == "win32":
            if self._try_create_native():
                self._schedule_event_poll()
                return
        self._create_tk_fallback()
        self._schedule_event_poll()

    @property
    def is_native_win32(self) -> bool:
        return bool(self._hwnd)

    @property
    def hwnd(self) -> int:
        return int(self._hwnd)

    @property
    def control_class(self) -> str:
        return self._class_name or "tkinter.Text"

    @property
    def subclass_mode(self) -> str:
        return self._subclass_mode

    def _report_error(self, context: str, exc: BaseException) -> None:
        msg = f"[Win32UnicodeTextBox] {context}: {type(exc).__name__}: {exc}\n{traceback.format_exc(limit=4)}"
        if self._on_error is not None:
            try:
                self._on_error(msg)
            except Exception:
                pass

    def pack(self, **kwargs: Any) -> None:
        self.frame.pack(**kwargs)
        self.frame.update_idletasks()
        self._resize_native()

    def grid(self, **kwargs: Any) -> None:
        self.frame.grid(**kwargs)
        self.frame.update_idletasks()
        self._resize_native()

    def _build_context_menu(self) -> None:
        import tkinter as tk
        menu = tk.Menu(
            self.frame,
            tearoff=0,
            bg="#1E293B",
            fg="#F8FAFC",
            activebackground="#0284C7",
            activeforeground="#FFFFFF",
            font=(self._font_family, 9),
        )
        menu.add_command(label="✂️ កាត់ (Cut)", command=lambda: self._send_edit_cmd(WM_CUT))
        menu.add_command(label="📋 ចម្លង (Copy)", command=lambda: self._send_edit_cmd(WM_COPY))
        menu.add_command(label="📥 បិទភ្ជាប់ (Paste)", command=self._handle_smart_paste_on_main_thread)
        menu.add_separator()
        menu.add_command(label="☑️ ជ្រើសទាំងអស់ (Select All)", command=self.select_all)
        menu.add_command(label="↩️ ត្រឡប់ក្រោយ (Undo)", command=lambda: self._send_edit_cmd(EM_UNDO))
        self._ctx_menu = menu

    def _schedule_event_poll(self) -> None:
        if self._destroyed:
            return
        try:
            self._poll_after_id = self.frame.after(_POLL_INTERVAL_MS, self._poll_input_events)
        except Exception:
            self._poll_after_id = None

    def _handle_smart_paste_on_main_thread(self) -> None:
        """
        Runs on the Tk main thread: lets `on_paste_clipboard` claim image/PDF clipboard data first;
        otherwise falls through safely to normal text paste without re-entering interception!
        """
        if self._on_paste_clipboard is not None:
            try:
                if bool(self._on_paste_clipboard()):
                    return
            except Exception as exc:
                self._report_error("on_paste_clipboard", exc)
        self._bypass_paste_intercept = True
        try:
            self._send_edit_cmd(WM_PASTE)
        finally:
            self._bypass_paste_intercept = False

    def poll_pending_events_now(self) -> int:
        """Drains queued Win32 input events safely on the Tk main thread."""
        handled = 0
        try:
            while True:
                evt, payload = self._event_queue.get_nowait()
                handled += 1
                if evt == "submit":
                    self._safe_submit()
                elif evt == "paste_clipboard":
                    self._handle_smart_paste_on_main_thread()
                elif evt == "drop_files":
                    if self._on_drop_files is not None and payload:
                        try:
                            self._on_drop_files(list(payload))
                        except Exception as exc:
                            self._report_error("on_drop_files", exc)
                elif evt == "ctx_menu":
                    x, y = payload
                    self._show_ctx_menu(int(x), int(y))
        except queue.Empty:
            pass
        return handled

    def _poll_input_events(self) -> None:
        self._poll_after_id = None
        if self._destroyed:
            return
        try:
            self.poll_pending_events_now()
        except Exception as exc:
            self._report_error("poll_input_events", exc)
        self._schedule_event_poll()

    def _try_create_native(self) -> bool:
        w32 = _load_win32_api()
        if w32 is None:
            return False
        user32 = w32["user32"]
        kernel32 = w32["kernel32"]
        gdi32 = w32["gdi32"]

        try:
            self.frame.update_idletasks()
            parent_hwnd = int(self.frame.winfo_id())
            if not parent_hwnd:
                return False
            init_w = max(80, int(self.frame.winfo_width() or 480))
            init_h = max(48, int(self.frame.winfo_height() or 92))
            hinst = kernel32.GetModuleHandleW(None)
            style = WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_VSCROLL | ES_MULTILINE | ES_AUTOVSCROLL | ES_WANTRETURN | ES_LEFT

            candidates = ("RICHEDIT50W", "EDIT") if w32["has_msftedit"] else ("EDIT",)
            hwnd = 0
            chosen_cls = ""
            for cls_name in candidates:
                h = user32.CreateWindowExW(
                    0, cls_name, "", style,
                    0, 0, init_w, init_h,
                    parent_hwnd, None, hinst, None,
                )
                if h:
                    hwnd = int(h)
                    chosen_cls = cls_name
                    break
            if not hwnd:
                return False

            self._w32 = w32
            self._hwnd = hwnd
            self._parent_hwnd = parent_hwnd
            self._class_name = chosen_cls

            dpi = 96
            if hasattr(user32, "GetDpiForWindow"):
                try:
                    d_val = int(user32.GetDpiForWindow(hwnd) or 0)
                    if d_val >= 72:
                        dpi = d_val
                except Exception:
                    pass
            lf_height = -int(round(self._font_size_pt * dpi / 72.0))
            self._hfont = gdi32.CreateFontW(
                lf_height, 0, 0, 0, FW_NORMAL,
                0, 0, 0, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0,
                self._font_family,
            )
            if self._hfont:
                user32.SendMessageW(hwnd, WM_SETFONT, int(self._hfont), 1)

            self._hbrush = gdi32.CreateSolidBrush(self._bg_ref)
            if chosen_cls == "RICHEDIT50W":
                user32.SendMessageW(hwnd, EM_SETTEXTMODE, TM_PLAINTEXT | TM_MULTILEVELUNDO, 0)
                user32.SendMessageW(hwnd, EM_SETBKGNDCOLOR, 0, self._bg_ref)
                cf = w32["CHARFORMAT2W"]()
                cf.cbSize = ctypes.sizeof(cf)
                cf.dwMask = CFM_FACE | CFM_SIZE | CFM_COLOR | CFM_CHARSET
                cf.yHeight = self._font_size_pt * 20
                cf.crTextColor = self._fg_ref
                cf.bCharSet = DEFAULT_CHARSET
                cf.szFaceName = self._font_family[:31]
                user32.SendMessageW(hwnd, EM_SETCHARFORMAT, SCF_DEFAULT, ctypes.addressof(cf))
                user32.SendMessageW(hwnd, EM_SETCHARFORMAT, SCF_ALL, ctypes.addressof(cf))
            else:
                self._install_parent_color_subclass()

            margins = (8 & 0xFFFF) | ((8 & 0xFFFF) << 16)
            user32.SendMessageW(hwnd, EM_SETMARGINS, EC_LEFTMARGIN | EC_RIGHTMARGIN, margins)

            self._install_ctrl_subclass()
            if self._on_drop_files is not None and w32.get("has_drop_api") and w32.get("shell32") is not None:
                try:
                    w32["shell32"].DragAcceptFiles(hwnd, True)
                except Exception:
                    pass
            self.frame.bind("<Configure>", lambda _e: self._resize_native())
            self.frame.bind("<Destroy>", self._on_frame_destroy, add="+")
            return True
        except Exception as exc:
            self._report_error("_try_create_native", exc)
            self.destroy()
            return False

    def _handle_ctrl_message(self, hwnd: Any, msg: int, wparam: int, lparam: int) -> Tuple[bool, int]:
        """
        Pure Win32 message handler with ZERO Tkinter calls!
        Returns `(handled, lresult)`.
        """
        w32 = self._w32
        if w32 is None:
            return False, 0
        user32 = w32["user32"]

        if msg == WM_KEYDOWN:
            vk = int(wparam) & 0xFF
            ctrl_down = bool(user32.GetKeyState(VK_CONTROL) & 0x8000)
            shift_down = bool(user32.GetKeyState(VK_SHIFT) & 0x8000)
            is_repeat = bool(int(lparam) & (1 << 30))
            if vk == VK_RETURN:
                action = decide_return_action(shift_down, ctrl_down, is_repeat)
                if action == "newline":
                    buf = ctypes.create_unicode_buffer("\r\n")
                    user32.SendMessageW(hwnd, EM_REPLACESEL, 1, ctypes.addressof(buf))
                    return True, 0
                if action == "submit":
                    self._event_queue.put_nowait(("submit", None))
                    return True, 0
                return True, 0
            if ctrl_down:
                if vk == 0x41:  # Ctrl+A
                    user32.SendMessageW(hwnd, EM_SETSEL, 0, -1)
                    return True, 0
                if vk == 0x43:  # Ctrl+C
                    user32.SendMessageW(hwnd, WM_COPY, 0, 0)
                    return True, 0
                if vk == 0x56:  # Ctrl+V (queue-safe smart image/PDF paste when handler attached!)
                    if self._on_paste_clipboard is not None and not self._bypass_paste_intercept:
                        self._event_queue.put_nowait(("paste_clipboard", None))
                        return True, 0
                    user32.SendMessageW(hwnd, WM_PASTE, 0, 0)
                    return True, 0
                if vk == 0x58:  # Ctrl+X
                    user32.SendMessageW(hwnd, WM_CUT, 0, 0)
                    return True, 0
                if vk == 0x5A:  # Ctrl+Z
                    user32.SendMessageW(hwnd, EM_UNDO, 0, 0)
                    return True, 0
        elif msg == WM_PASTE:
            if self._on_paste_clipboard is not None and not self._bypass_paste_intercept:
                self._event_queue.put_nowait(("paste_clipboard", None))
                return True, 0
        elif msg == WM_DROPFILES:
            if self._on_drop_files is not None and w32.get("shell32") is not None:
                dropped = extract_hdrop_paths(w32["shell32"], wparam)
                if dropped:
                    self._event_queue.put_nowait(("drop_files", dropped))
                return True, 0
        elif msg == WM_CHAR:
            if int(wparam) in (0x0D, 0x0A):
                shift_down = bool(user32.GetKeyState(VK_SHIFT) & 0x8000)
                if not shift_down:
                    return True, 0
        elif msg in (WM_RBUTTONUP, WM_CONTEXTMENU):
            pt = w32["POINT"]()
            user32.GetCursorPos(ctypes.byref(pt))
            self._event_queue.put_nowait(("ctx_menu", (int(pt.x), int(pt.y))))
            return True, 0
        return False, 0

    def _install_ctrl_subclass(self) -> None:
        w32 = self._w32
        assert w32 is not None
        user32 = w32["user32"]

        if w32["has_subclass_api"] and w32["comctl32"] is not None:
            comctl32 = w32["comctl32"]
            SUBCLASSPROC = w32["SUBCLASSPROC"]
            sub_id = _alloc_subclass_id()

            def _sub_proc(hwnd: Any, msg: int, wparam: int, lparam: int, _u_id: int, _ref: int) -> int:
                try:
                    handled, lres = self._handle_ctrl_message(hwnd, msg, wparam, lparam)
                    if handled:
                        return int(lres)
                except BaseException as exc:
                    self._report_error("sub_proc", exc)
                try:
                    return int(comctl32.DefSubclassProc(hwnd, msg, wparam, lparam))
                except Exception:
                    return 0

            cb = SUBCLASSPROC(_sub_proc)
            if comctl32.SetWindowSubclass(self._hwnd, cb, sub_id, 0):
                self._wndproc_cb = cb
                self._ctrl_subclass_id = sub_id
                self._subclass_mode = "comctl32"
                return

        # Fallback: SetWindowLongPtrW (strict 64-bit pointer types)
        set_ptr = w32["set_window_long_ptr"]
        WNDPROC = w32["WNDPROC"]
        LONG_PTR = w32["LONG_PTR"]

        def _ctrl_proc(hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
            try:
                handled, lres = self._handle_ctrl_message(hwnd, msg, wparam, lparam)
                if handled:
                    return int(lres)
            except BaseException as exc:
                self._report_error("ctrl_proc", exc)
            try:
                return int(user32.CallWindowProcW(self._orig_wndproc, hwnd, msg, wparam, lparam))
            except Exception:
                return 0

        cb = WNDPROC(_ctrl_proc)
        self._wndproc_cb = cb
        cb_addr = ctypes.cast(cb, ctypes.c_void_p).value or 0
        self._orig_wndproc = int(set_ptr(self._hwnd, GWLP_WNDPROC, LONG_PTR(cb_addr)) or 0)
        self._subclass_mode = "gwlp"

    def _install_parent_color_subclass(self) -> None:
        w32 = self._w32
        assert w32 is not None
        user32 = w32["user32"]
        gdi32 = w32["gdi32"]

        if w32["has_subclass_api"] and w32["comctl32"] is not None:
            comctl32 = w32["comctl32"]
            SUBCLASSPROC = w32["SUBCLASSPROC"]
            sub_id = _alloc_subclass_id()

            def _p_sub_proc(hwnd: Any, msg: int, wparam: int, lparam: int, _u_id: int, _ref: int) -> int:
                try:
                    if msg == WM_CTLCOLOREDIT and int(lparam) == self._hwnd and self._hbrush:
                        gdi32.SetTextColor(ctypes.c_void_p(int(wparam)), self._fg_ref)
                        gdi32.SetBkColor(ctypes.c_void_p(int(wparam)), self._bg_ref)
                        gdi32.SetBkMode(ctypes.c_void_p(int(wparam)), TRANSPARENT)
                        return int(self._hbrush)
                except BaseException:
                    pass
                try:
                    return int(comctl32.DefSubclassProc(hwnd, msg, wparam, lparam))
                except Exception:
                    return 0

            pcb = SUBCLASSPROC(_p_sub_proc)
            if comctl32.SetWindowSubclass(self._parent_hwnd, pcb, sub_id, 0):
                self._parent_wndproc_cb = pcb
                self._parent_subclass_id = sub_id
                return

        set_ptr = w32["set_window_long_ptr"]
        WNDPROC = w32["WNDPROC"]
        LONG_PTR = w32["LONG_PTR"]

        def _parent_proc(hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
            try:
                if msg == WM_CTLCOLOREDIT and int(lparam) == self._hwnd and self._hbrush:
                    gdi32.SetTextColor(ctypes.c_void_p(int(wparam)), self._fg_ref)
                    gdi32.SetBkColor(ctypes.c_void_p(int(wparam)), self._bg_ref)
                    gdi32.SetBkMode(ctypes.c_void_p(int(wparam)), TRANSPARENT)
                    return int(self._hbrush)
            except BaseException:
                pass
            try:
                return int(user32.CallWindowProcW(self._orig_parent_wndproc, hwnd, msg, wparam, lparam))
            except Exception:
                return 0

        pcb = WNDPROC(_parent_proc)
        self._parent_wndproc_cb = pcb
        pcb_addr = ctypes.cast(pcb, ctypes.c_void_p).value or 0
        self._orig_parent_wndproc = int(set_ptr(self._parent_hwnd, GWLP_WNDPROC, LONG_PTR(pcb_addr)) or 0)

    def _create_tk_fallback(self) -> None:
        import tkinter as tk

        txt = tk.Text(
            self.frame,
            wrap="word",
            bg=self._bg_hex,
            fg=self._fg_hex,
            insertbackground="#38BDF8",
            relief="flat",
            bd=0,
            font=(self._font_family, max(9, self._font_size_pt - 1)),
            padx=8,
            pady=6,
            undo=True,
        )
        txt.pack(fill="both", expand=True)

        def _on_ret(ev: Any) -> Optional[str]:
            if decide_return_action(bool(ev.state & 0x0001), bool(ev.state & 0x0004)) == "newline":
                return None
            if self._on_submit is not None:
                self._event_queue.put_nowait(("submit", None))
            return "break"

        txt.bind("<Return>", _on_ret)
        txt.bind("<Control-a>", lambda _e: (txt.tag_add("sel", "1.0", "end-1c"), "break")[1])
        txt.bind("<Control-A>", lambda _e: (txt.tag_add("sel", "1.0", "end-1c"), "break")[1])
        if self._on_paste_clipboard is not None:
            def _on_tk_paste(_e: Any) -> str:
                self._event_queue.put_nowait(("paste_clipboard", None))
                return "break"
            txt.bind("<Control-v>", _on_tk_paste)
            txt.bind("<Control-V>", _on_tk_paste)
        txt.bind("<Button-3>", lambda e: self._show_ctx_menu(e.x_root, e.y_root))
        self._tk_text = txt

    def _safe_submit(self) -> None:
        if self._on_submit is not None:
            try:
                self._on_submit()
            except Exception as exc:
                self._report_error("on_submit", exc)

    def _show_ctx_menu(self, x_root: int, y_root: int) -> None:
        if self._ctx_menu is None:
            return
        try:
            self._ctx_menu.tk_popup(x_root, y_root)
        finally:
            try:
                self._ctx_menu.grab_release()
            except Exception:
                pass

    def _send_edit_cmd(self, msg: int) -> None:
        if self._hwnd and self._w32 is not None and not self._destroyed:
            user32 = self._w32["user32"]
            if user32.IsWindow(self._hwnd):
                user32.SendMessageW(self._hwnd, msg, 0, 0)
            return
        if self._tk_text is not None:
            ev_map = {WM_CUT: "<<Cut>>", WM_COPY: "<<Copy>>", WM_PASTE: "<<Paste>>", EM_UNDO: "<<Undo>>"}
            ev_name = ev_map.get(msg)
            if ev_name:
                try:
                    self._tk_text.event_generate(ev_name)
                except Exception:
                    pass

    def _resize_native(self) -> None:
        if not self._hwnd or self._w32 is None or self._destroyed:
            return
        try:
            user32 = self._w32["user32"]
            if not user32.IsWindow(self._hwnd):
                return
            w = max(40, int(self.frame.winfo_width()))
            h = max(32, int(self.frame.winfo_height()))
            user32.SetWindowPos(self._hwnd, None, 0, 0, w, h, SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception:
            pass

    def _on_frame_destroy(self, ev: Any) -> None:
        if ev.widget is self.frame:
            self.destroy()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_text(self) -> str:
        """Reads full UTF-16 text from native Win32 control (or fallback) normalized to NFC."""
        if self._hwnd and self._w32 is not None and not self._destroyed:
            user32 = self._w32["user32"]
            if not user32.IsWindow(self._hwnd):
                return ""
            length = int(user32.SendMessageW(self._hwnd, WM_GETTEXTLENGTH, 0, 0))
            if length <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(length + 2)
            user32.SendMessageW(self._hwnd, WM_GETTEXT, length + 2, ctypes.addressof(buf))
            return normalize_win32_text(buf.value)
        if self._tk_text is not None:
            try:
                return normalize_win32_text(self._tk_text.get("1.0", "end-1c"))
            except Exception:
                return ""
        return ""

    def set_text(self, text: str) -> None:
        """Sets UTF-16 text (`WM_SETTEXT`) and places caret at the end (`EM_SETSEL`)."""
        clean_lf = normalize_win32_text(text)
        if self._hwnd and self._w32 is not None and not self._destroyed:
            user32 = self._w32["user32"]
            if not user32.IsWindow(self._hwnd):
                return
            crlf = to_win32_crlf(clean_lf)
            buf = ctypes.create_unicode_buffer(crlf)
            user32.SendMessageW(self._hwnd, WM_SETTEXT, 0, ctypes.addressof(buf))
            end_pos = len(crlf)
            user32.SendMessageW(self._hwnd, EM_SETSEL, end_pos, end_pos)
            return
        if self._tk_text is not None:
            try:
                self._tk_text.delete("1.0", "end")
                self._tk_text.insert("1.0", clean_lf)
                self._tk_text.mark_set("insert", "end")
            except Exception:
                pass

    def select_all(self) -> None:
        if self._hwnd and self._w32 is not None and not self._destroyed:
            user32 = self._w32["user32"]
            if user32.IsWindow(self._hwnd):
                user32.SendMessageW(self._hwnd, EM_SETSEL, 0, -1)
        elif self._tk_text is not None:
            try:
                self._tk_text.tag_add("sel", "1.0", "end-1c")
            except Exception:
                pass

    def clear(self) -> None:
        self.set_text("")

    def focus(self) -> None:
        if self._hwnd and self._w32 is not None and not self._destroyed:
            try:
                user32 = self._w32["user32"]
                if user32.IsWindow(self._hwnd):
                    user32.SetFocus(self._hwnd)
            except Exception:
                pass
            return
        if self._tk_text is not None:
            try:
                self._tk_text.focus_force()
            except Exception:
                pass

    def destroy(self) -> None:
        """Un-subclasses ONCE cleanly outside WndProc before destroying native handles."""
        if self._destroyed:
            return
        self._destroyed = True

        if self._poll_after_id is not None:
            try:
                self.frame.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None

        w32 = self._w32
        if w32 is not None:
            user32 = w32["user32"]
            gdi32 = w32["gdi32"]
            comctl32 = w32.get("comctl32")
            set_ptr = w32["set_window_long_ptr"]
            LONG_PTR = w32["LONG_PTR"]

            hwnd_alive = bool(self._hwnd and user32.IsWindow(self._hwnd))
            parent_alive = bool(self._parent_hwnd and user32.IsWindow(self._parent_hwnd))

            if self._subclass_mode == "comctl32" and comctl32 is not None:
                if hwnd_alive and self._wndproc_cb is not None and self._ctrl_subclass_id:
                    try:
                        comctl32.RemoveWindowSubclass(self._hwnd, self._wndproc_cb, self._ctrl_subclass_id)
                    except Exception:
                        pass
                if parent_alive and self._parent_wndproc_cb is not None and self._parent_subclass_id:
                    try:
                        comctl32.RemoveWindowSubclass(self._parent_hwnd, self._parent_wndproc_cb, self._parent_subclass_id)
                    except Exception:
                        pass
            else:
                if hwnd_alive and self._orig_wndproc:
                    try:
                        set_ptr(self._hwnd, GWLP_WNDPROC, LONG_PTR(self._orig_wndproc))
                    except Exception:
                        pass
                if parent_alive and self._orig_parent_wndproc:
                    try:
                        set_ptr(self._parent_hwnd, GWLP_WNDPROC, LONG_PTR(self._orig_parent_wndproc))
                    except Exception:
                        pass

            self._orig_wndproc = 0
            self._orig_parent_wndproc = 0
            self._ctrl_subclass_id = 0
            self._parent_subclass_id = 0

            if hwnd_alive:
                try:
                    user32.DestroyWindow(self._hwnd)
                except Exception:
                    pass
            self._hwnd = 0

            if self._hfont:
                try:
                    gdi32.DeleteObject(self._hfont)
                except Exception:
                    pass
                self._hfont = None
            if self._hbrush:
                try:
                    gdi32.DeleteObject(self._hbrush)
                except Exception:
                    pass
                self._hbrush = None

        self._wndproc_cb = None
        self._parent_wndproc_cb = None

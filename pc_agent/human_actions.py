"""
pc_agent/human_actions.py - Human-Like Desktop Mouse, Keyboard & Timing Engine
==============================================================================
Provides:
  - True character-by-character typing for English/numbers/Excel formulas (`=SUM(...)`)
  - Safe Khmer grapheme/syllable-cluster splitting (`split_khmer_human_units`) that NEVER
    splits `\u17d2` (coeng/subscript) or combining vowels/signs (`\u17b6-\u17d3`, `\u17dd`)
  - COM `Selection.TypeText` hook (`com_type_fn`) OR atomic clipboard/ASCII typing fallback
  - Smooth `easeInOutQuad` cursor movement (`move_and_click_human`, `PC_MOUSE_DURATION=0.30s`)
  - Instant `stop_event` / `abort_check_fn` & mouse corner failsafe interruption every unit/step
"""

from __future__ import annotations

import os
import random
import re
import struct
import time
import unicodedata
from typing import Any, Callable, List, Optional


DEFAULT_EXECUTION_MODE = "human"
DEFAULT_CHAR_DELAY_SEC = 0.035
DEFAULT_WORD_DELAY_SEC = 0.075
DEFAULT_HUMAN_CHUNK_DELAY_MS = 10.0
DEFAULT_CELL_DELAY_SEC = 0.18
DEFAULT_MOUSE_DURATION_SEC = 0.30
DEFAULT_STEP_DELAY_SEC = 0.25


class TaskAbortedError(InterruptedError):
    """Raised whenever the user clicks Stop (`⏹`), presses `F9`/cancel, or `stop_event` is set."""

_KHMER_CHAR_RE = re.compile(r"[\u1780-\u17FF\u19E0-\u19FF]")

_FAST_INTENT_HINTS: tuple[str, ...] = (
    "ធ្វើឱ្យលឿន",
    "ធ្វើឲ្យលឿន",
    "លឿនៗ",
    "ឲ្យលឿន",
    "ឱ្យលឿន",
    "fast mode",
    "super fast",
    "instant mode",
)


def _read_float_env(name: str, default: float, min_v: float = 0.0, max_v: float = 5.0) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(min_v, min(max_v, float(raw)))
    except Exception:
        return default


def get_execution_mode(explicit_mode: Optional[str] = None, goal_text: str = "") -> str:
    """
    Returns `'human'` (default) or `'fast'`.
    Uses `'fast'` only when explicitly configured (`PC_EXECUTION_MODE=fast` or `explicit_mode='fast'`)
    or when the spoken goal explicitly asks for fast mode (`ធ្វើឱ្យលឿន`).
    """
    if wants_fast_mode_from_text(goal_text):
        return "fast"
    cand = str(explicit_mode or os.environ.get("PC_EXECUTION_MODE") or DEFAULT_EXECUTION_MODE).strip().lower()
    return "fast" if cand == "fast" else "human"


def wants_fast_mode_from_text(text: str) -> bool:
    low = (text or "").strip().lower()
    if not low:
        return False
    return any(h in low for h in _FAST_INTENT_HINTS)


def get_char_delay(explicit_delay: Optional[float] = None) -> float:
    if explicit_delay is not None:
        return max(0.0, min(1.0, float(explicit_delay)))
    return _read_float_env("PC_CHAR_DELAY", DEFAULT_CHAR_DELAY_SEC, 0.0, 1.0)


def get_word_delay(explicit_delay: Optional[float] = None) -> float:
    if explicit_delay is not None:
        return max(0.0, min(1.5, float(explicit_delay)))
    return _read_float_env("PC_TYPING_WORD_DELAY", DEFAULT_WORD_DELAY_SEC, 0.0, 1.5)


def get_human_chunk_delay(explicit_delay_ms: Optional[float] = None) -> float:
    """Reads `PC_HUMAN_CHUNK_DELAY_MS` (default 10ms) and returns seconds."""
    if explicit_delay_ms is not None:
        return max(0.0, min(0.5, float(explicit_delay_ms) / 1000.0))
    ms = _read_float_env("PC_HUMAN_CHUNK_DELAY_MS", DEFAULT_HUMAN_CHUNK_DELAY_MS, 0.0, 500.0)
    return ms / 1000.0


def split_khmer_fast_chunks(text: str, target_len: int = 8) -> List[str]:
    """
    Groups Khmer grapheme clusters safely into snappy readable word/phrase chunks
    (~4-12 chars) while NEVER splitting `\\u17d2` coengs or dependent vowels.
    Cuts COM round-trips by 5x-10x while keeping live typing smooth and interruptible.
    """
    clusters = split_khmer_human_units(text)
    if not clusters:
        return []
    cap = max(2, int(target_len or 8))
    chunks: List[str] = []
    buf = ""
    for u in clusters:
        if u in ("\n", "\t"):
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(u)
            continue
        if buf and (len(buf) + len(u) > cap or u in (" ", "។", "៕")):
            if u == " ":
                buf += u
                chunks.append(buf)
                buf = ""
            else:
                chunks.append(buf)
                buf = u
            continue
        buf += u
    if buf:
        chunks.append(buf)
    return chunks


def get_cell_delay(explicit_delay: Optional[float] = None) -> float:
    if explicit_delay is not None:
        return max(0.0, min(2.0, float(explicit_delay)))
    return _read_float_env("PC_CELL_DELAY", DEFAULT_CELL_DELAY_SEC, 0.0, 2.0)


def get_mouse_duration(explicit_duration: Optional[float] = None) -> float:
    if explicit_duration is not None:
        return max(0.05, min(2.0, float(explicit_duration)))
    return _read_float_env("PC_MOUSE_DURATION", DEFAULT_MOUSE_DURATION_SEC, 0.05, 2.0)


def get_step_delay(explicit_delay: Optional[float] = None) -> float:
    if explicit_delay is not None:
        return max(0.0, min(2.0, float(explicit_delay)))
    return _read_float_env("PC_STEP_DELAY", DEFAULT_STEP_DELAY_SEC, 0.0, 2.0)


def is_abort_requested(
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
) -> bool:
    try:
        if stop_event is not None and bool(stop_event.is_set()):
            return True
    except Exception:
        pass
    if abort_check_fn is not None:
        try:
            if bool(abort_check_fn()):
                return True
        except Exception:
            pass
    return False


def ensure_not_aborted(
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
) -> None:
    if is_abort_requested(stop_event=stop_event, abort_check_fn=abort_check_fn):
        raise TaskAbortedError("បានបញ្ឈប់តាមសំណើរបស់អ្នកប្រើ")


def interruptible_sleep(
    seconds: float,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> None:
    """Sleeps in tiny slices so `⏹` / `F9` / `/pc_stop` aborts immediately."""
    total = max(0.0, float(seconds or 0.0))
    if total <= 0.0:
        ensure_not_aborted(stop_event, abort_check_fn)
        return
    slp = sleep_fn or time.sleep
    if sleep_fn is not None:
        ensure_not_aborted(stop_event, abort_check_fn)
        slp(total)
        ensure_not_aborted(stop_event, abort_check_fn)
        return
    deadline = time.monotonic() + total
    while True:
        ensure_not_aborted(stop_event, abort_check_fn)
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            break
        slp(min(0.03, rem))


def move_and_click_human(
    x: int,
    y: int,
    button: str = "left",
    clicks: int = 1,
    duration_sec: Optional[float] = None,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    pyautogui_mod: Any = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> bool:
    """
    Smoothly glides the mouse pointer to `(x, y)` using `easeInOutQuad` interpolation
    (`PC_MOUSE_DURATION=0.30s`) checking `stop_event`/`abort_check_fn` on every micro-step.
    """
    ensure_not_aborted(stop_event, abort_check_fn)
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore

    tx = int(x)
    ty = int(y)
    dur = get_mouse_duration(duration_sec)
    steps = max(4, min(18, int(round(dur / 0.022))))
    try:
        cur_pos = gui.position() if hasattr(gui, "position") else (tx, ty)
        sx, sy = int(cur_pos[0]), int(cur_pos[1])
    except Exception:
        sx, sy = tx, ty

    slp = sleep_fn or time.sleep
    step_wait = max(0.008, dur / float(steps))
    if abs(tx - sx) > 2 or abs(ty - sy) > 2:
        for idx in range(1, steps + 1):
            ensure_not_aborted(stop_event, abort_check_fn)
            t = idx / float(steps)
            # easeInOutQuad: slow start, smooth glide, soft settle
            ease = 2.0 * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 2) / 2.0
            nx = int(round(sx + (tx - sx) * ease))
            ny = int(round(sy + (ty - sy) * ease))
            gui.moveTo(nx, ny)
            slp(step_wait)
    else:
        gui.moveTo(tx, ty)

    ensure_not_aborted(stop_event, abort_check_fn)
    if clicks == 2 and hasattr(gui, "doubleClick"):
        gui.doubleClick(tx, ty)
    elif button == "right" and hasattr(gui, "rightClick"):
        gui.rightClick(tx, ty)
    else:
        gui.click(tx, ty, clicks=max(1, int(clicks)), button=button)
    return True


def _is_khmer_combining_mark(cp: int) -> bool:
    return (
        0x17B4 <= cp <= 0x17D1
        or cp == 0x17D3
        or cp == 0x17DD
        or cp in (0x200C, 0x200D)
        or 0xFE00 <= cp <= 0xFE0F
    )


def _is_khmer_subjoined_base(cp: int) -> bool:
    return 0x1780 <= cp <= 0x17B3


def split_khmer_human_units(text: str) -> List[str]:
    """
    Splits text into fine human typing units:
      - Newlines (`\\n`) & tabs (`\\t`) as single control units
      - English / numbers / symbols / Excel formulas (`=SUM(C2:C6)`): 1 character per unit
      - Khmer script (`\\u1780-\\u17FF`): safe grapheme/syllable clusters keeping base
        consonant + subscript coeng (`\\u17d2` + consonant) + dependent vowels/diacritics
        (`\\u17b6-\\u17d3`, `\\u17dd`) unbroken so subscript letters never tear apart.
    """
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw:
        return []

    units: List[str] = []
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        cp = ord(ch)

        if ch in ("\n", "\t"):
            units.append(ch)
            i += 1
            continue

        # Khmer base letter / independent vowel -> absorb all stacked coengs + combining marks
        if _is_khmer_subjoined_base(cp):
            j = i + 1
            while j < n:
                nxt = ord(raw[j])
                if nxt == 0x17D2:  # Coeng (subscript sign)
                    if j + 1 < n and _is_khmer_subjoined_base(ord(raw[j + 1])):
                        j += 2
                        continue
                    j += 1
                    continue
                if _is_khmer_combining_mark(nxt):
                    j += 1
                    continue
                break
            units.append(raw[i:j])
            i = j
            continue

        # Stray combining mark -> attach to previous cluster if possible
        if _is_khmer_combining_mark(cp) or (0x0300 <= cp <= 0x036F):
            if units and units[-1] not in ("\n", "\t", " "):
                units[-1] += ch
            else:
                units.append(ch)
            i += 1
            continue

        # Latin / digit / symbol / Khmer digit / punctuation -> 1 character (+ Unicode combining marks if any)
        j = i + 1
        while j < n and (0x0300 <= ord(raw[j]) <= 0x036F or ord(raw[j]) in (0xFE0F, 0x200D)):
            j += 1
        units.append(raw[i:j])
        i = j

    return units


# Backward-compatible helper alias
def split_human_typing_chunks(text: str, words_per_chunk: int = 1) -> List[str]:
    return split_khmer_human_units(text)


def _compute_unit_pause(
    unit: str,
    char_delay: float,
    word_delay: float,
    jitter: bool = True,
) -> float:
    if unit in ("\n", " ", ",", "។", "៕", ".", "!", "?"):
        base = max(char_delay, min(0.24, max(word_delay * 2.1, 0.16 if word_delay > 0.02 else word_delay)))
    elif _KHMER_CHAR_RE.search(unit):
        base = word_delay
    else:
        base = char_delay
    if base <= 0.0 or not jitter:
        return base
    delta = min(0.015, base * 0.32)
    return max(0.005, base + random.uniform(-delta, delta))


def _safe_clip_copy(clip: Any, val: str, slp: Any) -> None:
    """Copies `val` to clipboard with tiny retries to survive transient Windows OpenClipboard locks."""
    for attempt in range(4):
        try:
            clip.copy(val)
            return
        except Exception:
            if attempt >= 3:
                raise
            slp(0.025 * (attempt + 1))


def detect_utf8_latin1_mojibake(text: str) -> bool:
    """
    Detects classic UTF-8 Khmer bytes (`0xE1 0x9E/0x9F xx`) mistakenly decoded as
    ISO-8859-1 / Latin-1 (e.g. `á⍰¶` = `\\u00e1\\u009e\\u00b6` instead of `ា` `\\u17b6`).
    """
    s = str(text or "")
    return ("\u00e1\u009e" in s) or ("\u00e1\u009f" in s)


def log_voice_encoding_warn(stage: str, text: str) -> None:
    """Logs diagnostic hex codepoints (`flush=True`) without silently masking bugs."""
    s = str(text or "")
    sample_hex = " ".join(f"U+{ord(ch):04X}" for ch in s[:6])
    print(f"[VoiceEncodingWarn] stage={stage} len={len(s)} sample_hex={sample_hex}", flush=True)


def text_to_utf16le_units(text: str) -> List[int]:
    """Converts NFC-normalized text into exact UTF-16LE uint16 code units (for `KEYEVENTF_UNICODE`)."""
    raw = unicodedata.normalize("NFC", str(text or ""))
    data = raw.encode("utf-16-le")
    return [val for (val,) in struct.iter_unpack("<H", data)]


def type_human_unicode(
    text: str,
    press_enter: bool = False,
    char_delay: Optional[float] = None,
    word_delay: Optional[float] = None,
    chunk_delay: Optional[float] = None,  # Legacy alias for word/char scaling
    words_per_chunk: int = 1,             # Kept for backward signature compatibility
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    com_type_fn: Optional[Callable[[str], None]] = None,
    on_first_char: Optional[Callable[[], None]] = None,
    pyperclip_mod: Any = None,
    pyautogui_mod: Any = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
    chunk_mode: bool = False,
    chunk_target_len: int = 8,
) -> bool:
    """
    Types text visibly unit-by-unit (character-by-character for English/numbers/formulas,
    syllable-cluster-by-cluster for Khmer; or snappy `~4-12` char cluster-safe chunks when
    `chunk_mode=True`) via COM `Selection.TypeText` (`com_type_fn`) OR direct GUI typing /
    safe clipboard paste (`Ctrl+V` per chunk with clipboard restore).
    """
    ensure_not_aborted(stop_event, abort_check_fn)
    txt = unicodedata.normalize("NFC", str(text or ""))
    if detect_utf8_latin1_mojibake(txt):
        log_voice_encoding_warn("type", txt)
    if not txt and not press_enter:
        return True

    if chunk_mode:
        cd_def = get_human_chunk_delay()
        c_delay = get_char_delay(char_delay if char_delay is not None else cd_def)
        w_delay = get_word_delay(word_delay if word_delay is not None else cd_def)
        units = split_khmer_fast_chunks(txt, target_len=chunk_target_len)
    else:
        c_delay = get_char_delay(char_delay if char_delay is not None else chunk_delay)
        w_delay = get_word_delay(word_delay if word_delay is not None else chunk_delay)
        units = split_khmer_human_units(txt)
    slp = sleep_fn or time.sleep
    fired_first = False

    if com_type_fn is not None:
        for unit in units:
            ensure_not_aborted(stop_event, abort_check_fn)
            if not fired_first:
                fired_first = True
                if on_first_char is not None:
                    on_first_char()
            com_type_fn(unit)
            pause = _compute_unit_pause(unit, c_delay, w_delay, jitter=(sleep_fn is None))
            interruptible_sleep(pause, stop_event, abort_check_fn, sleep_fn=slp)
        if press_enter:
            ensure_not_aborted(stop_event, abort_check_fn)
            com_type_fn("\n")
        return True

    clip = pyperclip_mod
    if clip is None:
        import pyperclip as clip  # type: ignore
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore

    old_clip = None
    has_old = False
    try:
        old_clip = clip.paste()
        has_old = True
    except Exception:
        old_clip = None

    has_ascii_write = hasattr(gui, "write")
    try:
        for unit in units:
            ensure_not_aborted(stop_event, abort_check_fn)
            if not fired_first:
                fired_first = True
                if on_first_char is not None:
                    on_first_char()
            if unit == "\n":
                gui.press("enter")
            elif unit == "\t":
                gui.press("tab")
            elif has_ascii_write and len(unit) == 1 and unit.isascii() and unit.isprintable():
                gui.write(unit)
            else:
                _safe_clip_copy(clip, unit, slp)
                if sleep_fn is None:
                    slp(0.015)
                gui.hotkey("ctrl", "v")
                if sleep_fn is None:
                    slp(0.012)
            pause = _compute_unit_pause(unit, c_delay, w_delay, jitter=(sleep_fn is None))
            interruptible_sleep(pause, stop_event, abort_check_fn, sleep_fn=slp)

        if press_enter:
            ensure_not_aborted(stop_event, abort_check_fn)
            gui.press("enter")
        return True
    finally:
        if has_old and old_clip is not None:
            try:
                if sleep_fn is None:
                    slp(0.03)
                _safe_clip_copy(clip, old_clip, slp)
            except Exception:
                pass

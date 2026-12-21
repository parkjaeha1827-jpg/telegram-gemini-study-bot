"""
pc_agent/human_actions.py - Human-Like Desktop Mouse, Keyboard & Step-Delay Engine
==================================================================================
Provides smooth eased cursor movement (`move_and_click_human`), natural chunked
Khmer/English Unicode typing (`type_human_unicode`) with instant `stop_event` /
`abort_check_fn` & mouse corner failsafe interruption, and shared execution-mode helpers.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any, Callable, List, Optional, Sequence


DEFAULT_EXECUTION_MODE = "human"
DEFAULT_STEP_DELAY_SEC = 0.25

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


def get_step_delay(explicit_delay: Optional[float] = None) -> float:
    if explicit_delay is not None:
        return max(0.0, min(2.0, float(explicit_delay)))
    raw = (os.environ.get("PC_STEP_DELAY") or "").strip()
    if not raw:
        return DEFAULT_STEP_DELAY_SEC
    try:
        return max(0.0, min(2.0, float(raw)))
    except Exception:
        return DEFAULT_STEP_DELAY_SEC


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
        raise InterruptedError("បានបញ្ឈប់តាមសំណើរបស់អ្នកប្រើ")


def interruptible_sleep(
    seconds: float,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> None:
    """Sleeps in tiny 40ms slices so `⏹` / `F9` / `/pc_stop` aborts immediately."""
    total = max(0.0, float(seconds or 0.0))
    if total <= 0.0:
        ensure_not_aborted(stop_event, abort_check_fn)
        return
    slp = sleep_fn or time.sleep
    deadline = time.monotonic() + total
    while True:
        ensure_not_aborted(stop_event, abort_check_fn)
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            break
        slp(min(0.04, rem))


def move_and_click_human(
    x: int,
    y: int,
    button: str = "left",
    clicks: int = 1,
    duration_sec: float = 0.24,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    pyautogui_mod: Any = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> bool:
    """
    Smoothly glides the mouse pointer to `(x, y)` in small eased steps checking
    `stop_event` / `abort_check_fn` and PyAutoGUI failsafe, then performs click(s).
    """
    ensure_not_aborted(stop_event, abort_check_fn)
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore

    tx = int(x)
    ty = int(y)
    steps = max(3, min(14, int(round(max(0.08, float(duration_sec)) / 0.025))))
    try:
        cur_pos = gui.position() if hasattr(gui, "position") else (tx, ty)
        sx, sy = int(cur_pos[0]), int(cur_pos[1])
    except Exception:
        sx, sy = tx, ty

    slp = sleep_fn or time.sleep
    step_wait = max(0.01, float(duration_sec) / float(steps))
    if abs(tx - sx) > 2 or abs(ty - sy) > 2:
        for idx in range(1, steps + 1):
            ensure_not_aborted(stop_event, abort_check_fn)
            t = idx / float(steps)
            # Quadratic ease-out so cursor decelerates naturally onto target
            ease = 1.0 - (1.0 - t) * (1.0 - t)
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


def split_human_typing_chunks(text: str, words_per_chunk: int = 3) -> List[str]:
    """
    Splits Khmer/English text into short visible chunks while preserving spaces,
    tabs, and newlines (`\n` emitted as separate newline tokens for Enter).
    """
    raw = str(text or "")
    if not raw:
        return []
    out: List[str] = []
    lines = raw.splitlines(keepends=False)
    for li, line in enumerate(lines):
        if line:
            tokens = re.findall(r"\S+\s*", line)
            if not tokens:
                out.append(line)
            else:
                step = max(1, int(words_per_chunk))
                for i in range(0, len(tokens), step):
                    out.append("".join(tokens[i : i + step]))
        if li < len(lines) - 1:
            out.append("\n")
    return out


def type_human_unicode(
    text: str,
    press_enter: bool = False,
    chunk_delay: float = 0.06,
    words_per_chunk: int = 3,
    stop_event: Any = None,
    abort_check_fn: Optional[Callable[[], bool]] = None,
    pyperclip_mod: Any = None,
    pyautogui_mod: Any = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> bool:
    """
    Types arbitrary Khmer Unicode / UTF-8 text visibly word/phrase-by-phrase using
    safe clipboard paste (`Ctrl+V`), checking `stop_event`/`abort_check_fn` between chunks
    and always restoring the user's prior clipboard afterwards.
    """
    ensure_not_aborted(stop_event, abort_check_fn)
    clip = pyperclip_mod
    if clip is None:
        import pyperclip as clip  # type: ignore
    gui = pyautogui_mod
    if gui is None:
        import pyautogui as gui  # type: ignore

    txt = str(text or "")
    if not txt and not press_enter:
        return True

    slp = sleep_fn or time.sleep
    old_clip = None
    has_old = False
    try:
        old_clip = clip.paste()
        has_old = True
    except Exception:
        old_clip = None

    try:
        chunks = split_human_typing_chunks(txt, words_per_chunk=words_per_chunk)
        for ch in chunks:
            ensure_not_aborted(stop_event, abort_check_fn)
            if ch == "\n":
                gui.press("enter")
                interruptible_sleep(max(0.03, float(chunk_delay)), stop_event, abort_check_fn, sleep_fn=slp)
                continue
            clip.copy(ch)
            interruptible_sleep(0.03, stop_event, abort_check_fn, sleep_fn=slp)
            gui.hotkey("ctrl", "v")
            interruptible_sleep(max(0.03, float(chunk_delay)), stop_event, abort_check_fn, sleep_fn=slp)
        if press_enter:
            ensure_not_aborted(stop_event, abort_check_fn)
            gui.press("enter")
        return True
    finally:
        if has_old and old_clip is not None:
            try:
                slp(0.04)
                clip.copy(old_clip)
            except Exception:
                pass

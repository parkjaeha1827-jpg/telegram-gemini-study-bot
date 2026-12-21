"""
pc_agent/voice_speaker.py - Natural Khmer/English `edge-tts` Speaker & Echo-Safe Barge-In
==========================================================================================
Generates natural Khmer (`km-KH-PisethNeural` / `km-KH-SreymomNeural`) or English
(`en-US-AndrewNeural`) speech via `edge-tts` and plays MP3 on Windows using built-in
`winmm.dll` MCI with ZERO external `ffmpeg.exe` dependency. Supports instant barge-in
(`stop_speaking()`), `is_speaking` echo gating (`PC_HEADPHONES_MODE`), and clean temp cleanup.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import re
import sys
import tempfile
import threading
import time
from typing import Callable, Optional


DEFAULT_KHMER_TTS_VOICE = "km-KH-PisethNeural"
DEFAULT_ENGLISH_TTS_VOICE = "en-US-AndrewNeural"

_KHMER_CHAR_RE = re.compile(r"[\u1780-\u17FF\u19E0-\u19FF]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def has_khmer_text(text: str) -> bool:
    return bool(_KHMER_CHAR_RE.search(str(text or "")))


def choose_tts_voice(
    text: str,
    khmer_voice: Optional[str] = None,
    english_voice: str = DEFAULT_ENGLISH_TTS_VOICE,
) -> str:
    """Picks verified `km-KH` voice for Khmer/mixed text, or `en-US` fallback for pure English."""
    kh_v = (khmer_voice or os.environ.get("PC_TTS_VOICE") or DEFAULT_KHMER_TTS_VOICE).strip() or DEFAULT_KHMER_TTS_VOICE
    if has_khmer_text(text):
        return kh_v
    if _LATIN_WORD_RE.search(str(text or "")):
        return (english_voice or DEFAULT_ENGLISH_TTS_VOICE).strip()
    return kh_v


def normalize_text_for_tts(text: str, max_chars: int = 420) -> str:
    """Cleans markdown, HTML tags, emojis, and code backticks for natural speech synthesis."""
    s = _HTML_TAG_RE.sub(" ", str(text or ""))
    s = s.replace("**", " ").replace("__", " ").replace("`", " ")
    s = re.sub(r"[🔴🟢🟡🔵🟣⚪🎙️⏹🔁×💬🚶⚡🔊🔇⏳⚙️🤖✅❌⚠️🛑🧪📁📸🎤]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_chars:
        s = s[:max_chars].rsplit(" ", 1)[0].strip()
    return s


def should_suppress_mic_trigger(
    speaker_is_speaking: bool,
    headphones_mode: Optional[bool] = None,
) -> bool:
    """
    Prevents speaker-to-mic echo loop while AI is talking on speakers.
    Returns `False` (allowing human voice barge-in) when `PC_HEADPHONES_MODE=true`.
    """
    if not speaker_is_speaking:
        return False
    hp = _parse_bool_env("PC_HEADPHONES_MODE", default=False) if headphones_mode is None else bool(headphones_mode)
    return not hp


class VoiceSpeaker:
    """
    Thread-safe Khmer/English TTS speaker using `edge-tts` + zero-FFmpeg Windows MCI playback.
    Supports instant interruption (`interrupt=True` / `stop_speaking()`), `is_speaking` event
    for echo suppression, and error callback fallback without crashing `pc_agent`.
    """

    def __init__(
        self,
        enabled: Optional[bool] = None,
        voice: Optional[str] = None,
        english_voice: str = DEFAULT_ENGLISH_TTS_VOICE,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        if enabled is None:
            if os.environ.get("PC_TTS_ENABLED") is not None:
                self._enabled = _parse_bool_env("PC_TTS_ENABLED", default=False)
            else:
                self._enabled = _parse_bool_env("PC_VOICE_TTS", default=False)
        else:
            self._enabled = bool(enabled)

        self._khmer_voice = (voice or os.environ.get("PC_TTS_VOICE") or DEFAULT_KHMER_TTS_VOICE).strip() or DEFAULT_KHMER_TTS_VOICE
        self._english_voice = english_voice
        self._on_error = on_error

        self.is_speaking_event = threading.Event()
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._generation: int = 0
        self._active_alias: str = ""
        self._worker: Optional[threading.Thread] = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def is_speaking(self) -> bool:
        return self.is_speaking_event.is_set()

    def set_enabled(self, enabled: bool) -> bool:
        self._enabled = bool(enabled)
        if not self._enabled:
            self.stop_speaking()
        return self._enabled

    def toggle_enabled(self) -> bool:
        return self.set_enabled(not self._enabled)

    def stop_speaking(self) -> None:
        """Immediately interrupts any queued or active speech playback (Barge-In)."""
        with self._lock:
            self._generation += 1
            self._stop_event.set()
            alias = self._active_alias
        if alias and sys.platform == "win32":
            try:
                winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
                winmm.mciSendStringW(f"stop {alias}", None, 0, None)
                winmm.mciSendStringW(f"close {alias}", None, 0, None)
            except Exception:
                pass
        self.is_speaking_event.clear()

    def _synthesize_to_mp3(self, text: str, voice_name: str, out_path: str) -> None:
        import edge_tts  # type: ignore

        async def _synth() -> None:
            comm = edge_tts.Communicate(text, voice_name)
            await comm.save(out_path)

        asyncio.run(_synth())

    def _play_mp3_interruptible(self, mp3_path: str, my_gen: int) -> None:
        """Plays MP3 via built-in Windows `winmm.dll` MCI while polling for barge-in every 40ms."""
        if sys.platform != "win32" or not os.path.isfile(mp3_path):
            return
        winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
        alias = f"dara_live_tts_{os.getpid()}_{my_gen}"
        with self._lock:
            if self._generation != my_gen or self._stop_event.is_set():
                return
            self._active_alias = alias

        err_open = winmm.mciSendStringW(f'open "{mp3_path}" type mpegvideo alias {alias}', None, 0, None)
        if err_open != 0:
            raise OSError(f"winmm open failed code={err_open}")

        try:
            err_play = winmm.mciSendStringW(f"play {alias}", None, 0, None)
            if err_play != 0:
                raise OSError(f"winmm play failed code={err_play}")
            status_buf = ctypes.create_unicode_buffer(64)
            while True:
                if self._generation != my_gen or self._stop_event.is_set():
                    winmm.mciSendStringW(f"stop {alias}", None, 0, None)
                    break
                winmm.mciSendStringW(f"status {alias} mode", status_buf, 64, None)
                mode = (status_buf.value or "").strip().lower()
                if mode not in ("playing", "seeking", "paused"):
                    break
                time.sleep(0.04)
        finally:
            try:
                winmm.mciSendStringW(f"close {alias}", None, 0, None)
            except Exception:
                pass
            with self._lock:
                if self._active_alias == alias:
                    self._active_alias = ""

    def speak(
        self,
        text: str,
        interrupt: bool = True,
        wait: bool = False,
        on_start: Optional[Callable[[], None]] = None,
        on_done: Optional[Callable[[], None]] = None,
    ) -> bool:
        """
        Synthesizes and plays Khmer/English speech asynchronously (or blocks if `wait=True`).
        Set `interrupt=True` to barge in and cut any prior AI utterance immediately.
        """
        clean = normalize_text_for_tts(text)
        if not self._enabled or not clean:
            return False

        if interrupt:
            self.stop_speaking()

        with self._lock:
            self._stop_event.clear()
            self._generation += 1
            my_gen = self._generation

        voice_name = choose_tts_voice(clean, khmer_voice=self._khmer_voice, english_voice=self._english_voice)

        def _worker() -> None:
            tmp_path = os.path.join(
                tempfile.gettempdir(),
                f"dara_tts_{os.getpid()}_{my_gen}_{int(time.time() * 1000)}.mp3",
            )
            try:
                if self._generation != my_gen or self._stop_event.is_set():
                    return
                self.is_speaking_event.set()
                if on_start:
                    try:
                        on_start()
                    except Exception:
                        pass

                self._synthesize_to_mp3(clean, voice_name, tmp_path)
                if self._generation != my_gen or self._stop_event.is_set():
                    return
                if not os.path.isfile(tmp_path) or os.path.getsize(tmp_path) < 100:
                    raise RuntimeError("Empty TTS MP3 generated")
                self._play_mp3_interruptible(tmp_path, my_gen)
            except Exception as exc:
                err_msg = f"មិនអាចចាក់សំឡេង TTS ({type(exc).__name__}) — បង្ហាញជាអក្សរជំនួស"
                if self._on_error:
                    try:
                        self._on_error(err_msg)
                    except Exception:
                        pass
            finally:
                with self._lock:
                    if self._generation == my_gen:
                        self.is_speaking_event.clear()
                if on_done:
                    try:
                        on_done()
                    except Exception:
                        pass
                try:
                    if os.path.isfile(tmp_path):
                        os.remove(tmp_path)
                except Exception:
                    pass

        t = threading.Thread(target=_worker, name=f"dara_tts_{my_gen}", daemon=True)
        self._worker = t
        t.start()
        if wait:
            t.join(timeout=35.0)
        return True

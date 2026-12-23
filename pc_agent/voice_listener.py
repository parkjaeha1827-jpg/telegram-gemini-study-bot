"""
pc_agent/voice_listener.py - Local Microphone Listener, Hotkey, VAD & Feedback
===============================================================================
Provides Python 3.14 Windows-compatible direct voice capture (`sounddevice` +
stdlib `wave`), 16kHz mono PCM16 auto-silence stop (`1.2s-1.5s` silence or `25s`
cap), Global Hotkey (`F9` or `PC_VOICE_HOTKEY`), Optional Hands-Free wake-phrase
RMS monitor, `winsound` chimes, and optional `edge-tts` Khmer voice feedback.
"""

from __future__ import annotations

import array
import io
import math
import os
import re
import sys
import tempfile
import threading
import time
import wave
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple


DEFAULT_SAMPLE_RATE = 16000
DEFAULT_CHANNELS = 1
DEFAULT_FRAME_MS = 100
DEFAULT_SILENCE_STOP_SEC = 1.1
DEFAULT_MAX_RECORD_SEC = 25.0
DEFAULT_HANDS_FREE_MAX_SEC = 12.0
DEFAULT_HANDS_FREE_COOLDOWN_SEC = 4.0
DEFAULT_RMS_THRESHOLD = 320.0
LAST_VOICE_WAV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "last_voice.wav")
DEFAULT_WAKE_PHRASES: Tuple[str, ...] = (
    "សួស្ដីកុំព្យូទ័រ",
    "ហេ កុំព្យូទ័រ",
    "hey pc",
)

_CHIME_FREQS: Dict[str, Tuple[Tuple[int, int], ...]] = {
    "start": ((784, 75), (988, 90)),
    "done": ((659, 65), (880, 110)),
    "error": ((415, 110), (330, 150)),
    "stop": ((523, 95),),
}

_NON_WORD_CLEAN_RE = re.compile(r"[,.;:!?។៕៖\"'`~()\[\]{}\-_/\\]+")


def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def compute_pcm16_rms(pcm_bytes: bytes) -> float:
    """Computes RMS energy on little-endian 16-bit signed PCM bytes safely."""
    if not pcm_bytes or len(pcm_bytes) < 2:
        return 0.0
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    if n <= 0:
        return 0.0
    sq_sum = 0.0
    for s in samples:
        sq_sum += float(s) * float(s)
    return math.sqrt(sq_sum / float(n))


def encode_pcm16_wav(
    pcm_bytes: bytes,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    channels: int = DEFAULT_CHANNELS,
) -> bytes:
    """Encodes raw 16-bit PCM mono bytes into a standard WAV container in memory."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(int(channels))
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm_bytes or b"")
    return buf.getvalue()


def trim_wav_silence(
    wav_bytes: bytes,
    rms_threshold: float = 180.0,
    pad_ms: int = 120,
    frame_ms: int = 40,
) -> bytes:
    """
    Trims leading and trailing dead silence from a 16-bit PCM mono WAV buffer while
    preserving `pad_ms` natural padding so initial/final Khmer consonants are never clipped.
    Falls back cleanly to original `wav_bytes` if input is empty, invalid, or all-silence.
    """
    raw_wav = bytes(wav_bytes or b"")
    if len(raw_wav) < 44:
        return raw_wav
    try:
        with wave.open(io.BytesIO(raw_wav), "rb") as wf:
            n_ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            pcm = wf.readframes(wf.getnframes())
        if n_ch != 1 or sw != 2 or sr <= 0 or len(pcm) < 4:
            return raw_wav
        bytes_per_frame = max(2, int(round(sr * (frame_ms / 1000.0))) * 2)
        total_bytes = len(pcm) - (len(pcm) % 2)
        if total_bytes <= bytes_per_frame * 2:
            return raw_wav

        first_active = -1
        last_active = -1
        pos = 0
        while pos < total_bytes:
            chunk = pcm[pos:min(total_bytes, pos + bytes_per_frame)]
            if compute_pcm16_rms(chunk) >= rms_threshold:
                if first_active < 0:
                    first_active = pos
                last_active = min(total_bytes, pos + bytes_per_frame)
            pos += bytes_per_frame

        if first_active < 0 or last_active <= first_active:
            return raw_wav

        pad_bytes = max(0, int(round(sr * (pad_ms / 1000.0))) * 2)
        start_b = max(0, first_active - pad_bytes)
        end_b = min(total_bytes, last_active + pad_bytes)
        start_b -= start_b % 2
        end_b -= end_b % 2
        trimmed = pcm[start_b:end_b]
        if len(trimmed) >= total_bytes:
            return raw_wav
        return encode_pcm16_wav(trimmed, sample_rate=sr, channels=1)
    except Exception:
        return raw_wav


def preprocess_pcm16_audio(
    pcm_bytes: bytes,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    pad_tail_sec: float = 0.25,
) -> bytes:
    """
    Lightweight `numpy` audio cleanup for cleaner Khmer/English STT:
      1) Removes DC offset
      2) ~80Hz high-pass filter to reduce AC/fan rumble
      3) Safe soft-peak normalization (capped boost, no clipping/NaN)
      4) Appends trailing silence padding (`~0.25s`) so end syllables aren't clipped
    """
    raw = bytes(pcm_bytes or b"")
    usable = len(raw) - (len(raw) % 2)
    if usable < 2:
        return b""
    clean_raw = raw[:usable]

    try:
        import numpy as np  # type: ignore

        arr = np.frombuffer(clean_raw, dtype="<i2").astype(np.float64)
        arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
        if arr.size == 0:
            return clean_raw

        # 1) Remove DC offset
        arr = arr - float(np.mean(arr))

        # 2) Zero-phase high-pass (~80Hz) using fast C-level moving-average subtraction
        win_len = max(15, int(round(float(sample_rate) / 80.0)))
        if win_len % 2 == 0:
            win_len += 1
        if arr.size > win_len:
            kernel = np.ones(win_len, dtype=np.float64) / float(win_len)
            low_band = np.convolve(arr, kernel, mode="same")
            arr = arr - low_band

        # 3) Soft peak normalization only when non-trivial signal exists (never boost dead silence)
        rms = float(np.sqrt(np.mean(arr * arr))) if arr.size > 0 else 0.0
        peak = float(np.max(np.abs(arr))) if arr.size > 0 else 0.0
        if rms > 20.0 and peak > 100.0:
            gain = min(6.5, 23000.0 / peak)
            if gain > 1.05 or gain < 0.95:
                arr = arr * gain

        # 4) Soft limiter / strict int16 range clamp
        arr = np.clip(np.round(arr), -32767.0, 32767.0).astype("<i2")
        processed = arr.tobytes()
    except Exception:
        processed = clean_raw

    pad_samples = max(0, int(round(max(0.0, float(pad_tail_sec)) * float(sample_rate))))
    if pad_samples > 0:
        processed += b"\x00\x00" * pad_samples
    return processed


def save_debug_voice_wav(
    wav_bytes: bytes,
    path: Optional[str] = None,
    enabled: Optional[bool] = None,
) -> str:
    """Overwrites single debug file (`pc_agent/last_voice.wav`) when `PC_DEBUG_SAVE_AUDIO=true`."""
    is_on = _parse_bool_env("PC_DEBUG_SAVE_AUDIO", default=True) if enabled is None else bool(enabled)
    if not is_on or not wav_bytes:
        return ""
    target = os.path.abspath(path or LAST_VOICE_WAV_PATH)
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = f"{target}.tmp_{os.getpid()}"
        with open(tmp, "wb") as fh:
            fh.write(wav_bytes)
        os.replace(tmp, target)
        return target
    except Exception:
        return ""


def parse_wake_phrases(raw: Optional[str] = None) -> List[str]:
    src = raw if raw is not None else os.environ.get("PC_WAKE_PHRASES", "")
    if not (src or "").strip():
        return list(DEFAULT_WAKE_PHRASES)
    items = [p.strip() for p in re.split(r"[,;\n]+", str(src)) if p.strip()]
    return items or list(DEFAULT_WAKE_PHRASES)


def extract_app_from_command(text: str, allow_multistep: bool = False) -> Tuple[str, str]:
    """Extracts `(verb, app_name)` deterministically from Khmer/English voice commands."""
    import app_catalog as _ac

    return _ac.extract_app_from_command(text, allow_multistep=allow_multistep)


def _normalize_phrase_text(text: str) -> str:
    s = str(text or "").strip().lower()
    # Normalize Khmer subscript ta/da variation in "សួស្ដី" vs "សួស្តី"
    s = s.replace("\u17d2\u178f", "\u17d2\u178a")
    s = _NON_WORD_CLEAN_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def matches_wake_phrase(
    transcript: str,
    wake_phrases: Optional[Sequence[str]] = None,
) -> Tuple[bool, str]:
    """
    Checks whether `transcript` contains any configured wake phrase.
    Returns `(matched, remaining_command_text)` preserving original casing cleanly.
    """
    raw_txt = str(transcript or "").strip()
    if not raw_txt:
        return False, ""

    phrases = list(wake_phrases) if wake_phrases is not None else parse_wake_phrases()
    raw_norm = raw_txt.replace("\u17d2\u178f", "\u17d2\u178a")
    norm_txt = _normalize_phrase_text(raw_txt)
    if not norm_txt:
        return False, ""
    norm_compact = norm_txt.replace(" ", "")

    for p in phrases:
        np = _normalize_phrase_text(p)
        if not np:
            continue
        np_compact = np.replace(" ", "")
        if np_compact not in norm_compact and np not in norm_txt:
            continue
        # Strip matched wake phrase from original case-preserved text
        tokens = [t for t in np.split(" ") if t]
        if tokens:
            pat = r"[\s,.;:!?។៕\-]*".join(r"\s*".join(re.escape(ch) for ch in tok) for tok in tokens)
            m = re.search(pat, raw_norm, flags=re.IGNORECASE)
            if m:
                rem = (raw_norm[:m.start()] + " " + raw_norm[m.end():]).strip(" ,.;:!?។៕\t\n")
                rem = re.sub(r"\s+", " ", rem).strip()
                return True, rem
        if norm_compact == np_compact:
            return True, ""
        return True, raw_txt

    return False, raw_txt


class SilenceDetector:
    """
    Stateful frame-by-frame VAD / auto-silence stop tracker for 16kHz mono PCM16 audio.
    Stops cleanly after `silence_sec` (`1.2s-1.5s`) following speech onset, or at
    `max_duration_sec` (`25s`). Includes pre-roll frames so initial syllables aren't cut.
    """

    def __init__(
        self,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        frame_ms: int = DEFAULT_FRAME_MS,
        rms_threshold: float = DEFAULT_RMS_THRESHOLD,
        silence_sec: float = DEFAULT_SILENCE_STOP_SEC,
        max_duration_sec: float = DEFAULT_MAX_RECORD_SEC,
        min_speech_ms: int = 200,
        pre_roll_frames: int = 3,
        ignore_initial_ms: int = 120,
        adaptive: bool = True,
        ambient_calibration_ms: int = 0,
        noise_multiplier: float = 2.2,
    ) -> None:
        self.sample_rate = max(8000, int(sample_rate))
        self.frame_ms = max(20, int(frame_ms))
        self.rms_threshold = max(50.0, float(rms_threshold))
        self.silence_ms_limit = max(600.0, float(silence_sec) * 1000.0)
        self.max_duration_ms = max(1000.0, float(max_duration_sec) * 1000.0)
        self.min_speech_ms = max(50, int(min_speech_ms))
        self.pre_roll_frames = max(0, int(pre_roll_frames))
        self.ignore_initial_ms = max(0, int(ignore_initial_ms))
        self.adaptive = bool(adaptive)
        self.ambient_calibration_ms = max(0, int(ambient_calibration_ms))
        self.noise_multiplier = max(1.3, float(noise_multiplier))

        self.total_ms: float = 0.0
        self.speech_ms: float = 0.0
        self.silence_ms: float = 0.0
        self.heard_speech: bool = False
        self._noise_floor: float = 0.0
        self._noise_samples: int = 0
        self._pre_roll: List[bytes] = []
        self._captured: List[bytes] = []

    def _effective_threshold(self) -> float:
        if not self.adaptive or self._noise_samples == 0:
            return self.rms_threshold
        return max(self.rms_threshold, min(2200.0, self._noise_floor * self.noise_multiplier))

    def feed(self, pcm_chunk: bytes) -> Dict[str, Any]:
        chunk_bytes = bytes(pcm_chunk or b"")
        usable = len(chunk_bytes) - (len(chunk_bytes) % 2)
        n_samples = usable // 2
        dur_ms = (float(n_samples) / float(self.sample_rate)) * 1000.0 if n_samples > 0 else float(self.frame_ms)
        self.total_ms += dur_ms

        rms = compute_pcm16_rms(chunk_bytes)
        in_warmup = self.total_ms <= float(self.ignore_initial_ms)
        calib_end = float(self.ignore_initial_ms + self.ambient_calibration_ms)
        loud_override = rms >= max(900.0, self.rms_threshold * 3.0)

        if in_warmup or (self.ambient_calibration_ms > 0 and self.total_ms <= calib_end and not self.heard_speech and not loud_override):
            if not in_warmup and self.adaptive:
                self._noise_samples += 1
                alpha = min(0.35, 1.0 / float(self._noise_samples))
                self._noise_floor = ((1.0 - alpha) * self._noise_floor) + (alpha * rms)
            if not self.heard_speech and self.pre_roll_frames > 0:
                self._pre_roll.append(chunk_bytes)
                if len(self._pre_roll) > self.pre_roll_frames:
                    self._pre_roll.pop(0)
            done = self.total_ms >= self.max_duration_ms
            return {
                "rms": rms,
                "is_speech": False,
                "heard_speech": self.heard_speech,
                "done": done,
                "reason": "max_duration" if done else "",
            }

        thresh = self._effective_threshold()
        is_speech = rms >= thresh

        if not self.heard_speech:
            if is_speech:
                self.speech_ms += dur_ms
                if self._pre_roll:
                    self._captured.extend(self._pre_roll)
                    self._pre_roll.clear()
                self._captured.append(chunk_bytes)
                if self.speech_ms >= float(self.min_speech_ms):
                    self.heard_speech = True
                    self.silence_ms = 0.0
            else:
                if self.adaptive:
                    self._noise_samples += 1
                    alpha = min(0.3, 1.0 / float(self._noise_samples))
                    self._noise_floor = ((1.0 - alpha) * self._noise_floor) + (alpha * rms)
                self.speech_ms = max(0.0, self.speech_ms - dur_ms * 0.5)
                if self.pre_roll_frames > 0:
                    self._pre_roll.append(chunk_bytes)
                    if len(self._pre_roll) > self.pre_roll_frames:
                        self._pre_roll.pop(0)
        else:
            self._captured.append(chunk_bytes)
            if is_speech:
                self.speech_ms += dur_ms
                self.silence_ms = 0.0
            else:
                self.silence_ms += dur_ms

        done = False
        reason = ""
        if self.heard_speech and self.silence_ms >= self.silence_ms_limit:
            done = True
            reason = "silence"
        elif self.total_ms >= self.max_duration_ms:
            done = True
            reason = "max_duration"

        return {
            "rms": rms,
            "is_speech": is_speech,
            "heard_speech": self.heard_speech,
            "done": done,
            "reason": reason,
        }

    def get_audio_bytes(self, include_partial: bool = False) -> bytes:
        if self._captured:
            return b"".join(self._captured)
        if include_partial and self._pre_roll:
            return b"".join(self._pre_roll)
        return b""

    def get_wav_bytes(self) -> bytes:
        return encode_pcm16_wav(
            self.get_audio_bytes(),
            sample_rate=self.sample_rate,
            channels=DEFAULT_CHANNELS,
        )


def normalize_hotkey_spec(raw_hotkey: Optional[str] = None) -> str:
    """
    Normalizes env hotkey string like `'F9'` or `'Ctrl+Alt+Space'` into
    `pynput.keyboard.GlobalHotKeys` syntax (`'<f9>'`, `'<ctrl>+<alt>+<space>'`).
    """
    raw = str(raw_hotkey if raw_hotkey is not None else (os.environ.get("PC_VOICE_HOTKEY") or "F9")).strip()
    if not raw:
        return "<f9>"
    alias = {
        "ctrl": "<ctrl>",
        "control": "<ctrl>",
        "alt": "<alt>",
        "shift": "<shift>",
        "win": "<cmd>",
        "cmd": "<cmd>",
        "super": "<cmd>",
        "space": "<space>",
        "tab": "<tab>",
        "enter": "<enter>",
        "esc": "<esc>",
        "escape": "<esc>",
    }
    tokens = [t.strip().lower() for t in raw.split("+") if t.strip()]
    out: List[str] = []
    for tok in tokens:
        if tok.startswith("<") and tok.endswith(">"):
            out.append(tok)
        elif tok in alias:
            out.append(alias[tok])
        elif re.fullmatch(r"f(?:[1-9]|1[0-9]|2[0-4])", tok):
            out.append(f"<{tok}>")
        elif len(tok) == 1:
            out.append(tok)
        else:
            out.append(f"<{tok}>")
    return "+".join(out) if out else "<f9>"


def play_sound_chime(
    kind: str = "start",
    enabled: Optional[bool] = None,
    async_play: bool = True,
) -> bool:
    """Plays short non-blocking `winsound` feedback tones when `PC_VOICE_SOUNDS=true`."""
    is_on = _parse_bool_env("PC_VOICE_SOUNDS", default=True) if enabled is None else bool(enabled)
    if not is_on or sys.platform != "win32":
        return False

    seq = _CHIME_FREQS.get((kind or "start").lower(), _CHIME_FREQS["start"])

    def _runner() -> None:
        try:
            import winsound  # type: ignore

            for freq, dur in seq:
                winsound.Beep(int(freq), int(dur))
        except Exception:
            pass

    if async_play:
        threading.Thread(target=_runner, name=f"dara_chime_{kind}", daemon=True).start()
    else:
        _runner()
    return True


def _play_audio_file_windows(path: str) -> None:
    """Plays MP3 on Windows silently via built-in `winmm.dll` MCI (no external player)."""
    if sys.platform != "win32" or not os.path.isfile(path):
        return
    try:
        import ctypes

        winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
        alias = f"dara_tts_{os.getpid()}_{threading.get_ident()}"
        winmm.mciSendStringW(f'open "{path}" type mpegvideo alias {alias}', None, 0, None)
        try:
            winmm.mciSendStringW(f"play {alias} wait", None, 0, None)
        finally:
            winmm.mciSendStringW(f"close {alias}", None, 0, None)
    except Exception:
        pass


def speak_khmer_tts(
    text: str,
    enabled: Optional[bool] = None,
    voice: str = "km-KH-PisethNeural",
    on_start: Optional[Callable[[], None]] = None,
    on_end: Optional[Callable[[], None]] = None,
) -> bool:
    """
    Optional non-blocking Khmer TTS reply (`PC_VOICE_TTS=true`).
    Default is `false` for instant speed; cleans up temp audio file in `finally:`.
    """
    is_on = _parse_bool_env("PC_VOICE_TTS", default=False) if enabled is None else bool(enabled)
    clean_text = re.sub(r"[*_`<>]+", " ", str(text or "")).strip()[:260]
    if not is_on or not clean_text:
        return False

    def _worker() -> None:
        tmp_path = os.path.join(
            tempfile.gettempdir(),
            f"dara_pc_tts_{os.getpid()}_{int(time.time() * 1000)}.mp3",
        )
        try:
            if on_start:
                on_start()
            import asyncio
            import edge_tts  # type: ignore

            async def _synth() -> None:
                comm = edge_tts.Communicate(clean_text, voice)
                await comm.save(tmp_path)

            asyncio.run(_synth())
            _play_audio_file_windows(tmp_path)
        except Exception:
            pass
        finally:
            if on_end:
                try:
                    on_end()
                except Exception:
                    pass
            try:
                if os.path.isfile(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass

    threading.Thread(target=_worker, name="dara_voice_tts", daemon=True).start()
    return True


def _is_bluetooth_hfp_device(name: str, default_sr: float = 16000.0) -> bool:
    low = str(name or "").lower()
    if any(tok in low for tok in ("hands-free", "hands free", "ag audio", " hfp", " hsp", "bluetooth")):
        if "hands" in low or "ag audio" in low or "hfp" in low or "hsp" in low or float(default_sr or 16000) <= 12000:
            return True
    return float(default_sr or 16000) > 0 and float(default_sr) <= 12000


def list_input_microphones(sounddevice_mod: Any = None) -> List[Dict[str, Any]]:
    """Returns structured list of available input microphones safely."""
    out: List[Dict[str, Any]] = []
    try:
        sd = sounddevice_mod
        if sd is None:
            import sounddevice as sd  # type: ignore
        devices = sd.query_devices()
        default_in_idx: Optional[int] = None
        try:
            def_dev = sd.default.device
            if isinstance(def_dev, (list, tuple)) and len(def_dev) >= 1 and def_dev[0] is not None:
                default_in_idx = int(def_dev[0])
        except Exception:
            default_in_idx = None

        if isinstance(devices, dict):
            devices = [devices]
        for idx, dev in enumerate(devices):
            if not isinstance(dev, dict):
                continue
            ch = int(dev.get("max_input_channels") or 0)
            if ch <= 0:
                continue
            name = str(dev.get("name") or f"Mic {idx}").strip()
            sr = float(dev.get("default_samplerate") or 0.0)
            dev_idx = int(dev.get("index", idx))
            out.append({
                "index": dev_idx,
                "name": name,
                "channels": ch,
                "sample_rate": int(sr),
                "is_default": (default_in_idx == dev_idx),
                "is_bluetooth_hfp": _is_bluetooth_hfp_device(name, sr),
            })
    except Exception:
        pass
    return out


def resolve_mic_device(
    spec: Optional[str] = None,
    sounddevice_mod: Any = None,
) -> Tuple[Optional[int], str, bool]:
    """
    Resolves `PC_MIC_DEVICE` (empty=default, integer index, or name substring like `Realtek`).
    Returns `(device_index_or_None, device_name, is_bluetooth_hfp)`.
    """
    raw = str(spec if spec is not None else (os.environ.get("PC_MIC_DEVICE") or "")).strip()
    mics = list_input_microphones(sounddevice_mod=sounddevice_mod)
    if not raw:
        for m in mics:
            if m.get("is_default"):
                return int(m["index"]), str(m["name"]), bool(m["is_bluetooth_hfp"])
        if mics:
            return int(mics[0]["index"]), str(mics[0]["name"]), bool(mics[0]["is_bluetooth_hfp"])
        return None, "Default Input", False

    if raw.lstrip("-").isdigit():
        idx_req = int(raw)
        for m in mics:
            if int(m["index"]) == idx_req:
                return int(m["index"]), str(m["name"]), bool(m["is_bluetooth_hfp"])

    low_req = raw.lower()
    for m in mics:
        if low_req in str(m["name"]).lower():
            return int(m["index"]), str(m["name"]), bool(m["is_bluetooth_hfp"])

    for m in mics:
        if m.get("is_default"):
            return int(m["index"]), str(m["name"]), bool(m["is_bluetooth_hfp"])
    return None, raw, False


def check_microphone_available(sounddevice_mod: Any = None) -> Tuple[bool, str]:
    """
    Checks safely whether an input microphone is accessible without crashing.
    Returns `(ok, message_kh)`.
    """
    try:
        sd = sounddevice_mod
        if sd is None:
            import sounddevice as sd  # type: ignore
        devices = sd.query_devices()
        if isinstance(devices, dict):
            devices = [devices]
        has_input = any(int(d.get("max_input_channels") or 0) > 0 for d in devices if isinstance(d, dict))
        if not has_input:
            return False, "រកមិនឃើញមីក្រូហ្វូនលើម៉ាស៊ីននេះទេ (សូមពិនិត្យការតភ្ជាប់ Mic)"
        try:
            sd.query_devices(kind="input")
        except Exception as exc:
            return False, f"មិនអាចបើកមីក្រូហ្វូនលំនាំដើម ({type(exc).__name__}) — សូមពិនិត្យ Windows Microphone Permission"
        return True, "Microphone រួចរាល់"
    except ImportError:
        return False, "ខ្វះបណ្ណាល័យ sounddevice — សូមដំឡើង pc_agent/requirements_pc_agent.txt"
    except Exception as exc:
        return False, f"មីក្រូហ្វូនមានបញ្ហា ឬ Windows បិទសិទ្ធិ ({type(exc).__name__}: {str(exc)[:100]})"


class LocalMicrophoneRecorder:
    """
    Captures 16kHz mono 16-bit PCM WAV from the default microphone with Auto-Silence Stop.
    Handles missing mic or OS permission errors safely and emits clear Khmer errors.
    """

    def __init__(
        self,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        frame_ms: int = DEFAULT_FRAME_MS,
        rms_threshold: float = DEFAULT_RMS_THRESHOLD,
        silence_sec: float = DEFAULT_SILENCE_STOP_SEC,
        max_duration_sec: float = DEFAULT_MAX_RECORD_SEC,
        sounddevice_mod: Any = None,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.frame_ms = int(frame_ms)
        self.rms_threshold = float(rms_threshold)
        self.silence_sec = float(silence_sec)
        self.max_duration_sec = float(max_duration_sec)
        self._sd_override = sounddevice_mod

    def record_until_silence(
        self,
        manual_stop_event: Optional[threading.Event] = None,
        cancel_event: Optional[threading.Event] = None,
        on_level: Optional[Callable[[float, bool], None]] = None,
        max_duration_override: Optional[float] = None,
        silence_sec_override: Optional[float] = None,
        ambient_calibration_ms: int = 350,
        idle_no_speech_timeout_sec: Optional[float] = None,
        suppress_while_fn: Optional[Callable[[], bool]] = None,
        pre_roll_frames: int = 4,
    ) -> Tuple[bool, bytes, str, str]:
        """
        Records audio until silence (`1.2s-1.5s`), `max_duration_sec` (`25s`), idle no-speech
        timeout, manual stop, or cancellation. Supports adaptive ambient calibration and
        optional echo-suppression gating while AI speaks.
        Returns `(ok, wav_bytes, stop_reason, error_kh)`.
        """
        ok_mic, mic_msg = check_microphone_available(sounddevice_mod=self._sd_override)
        if not ok_mic:
            return False, b"", "mic_unavailable", mic_msg

        try:
            sd = self._sd_override
            if sd is None:
                import sounddevice as sd  # type: ignore
        except Exception as exc:
            return False, b"", "mic_unavailable", f"មិនអាចផ្ទុក sounddevice៖ {exc}"

        block_frames = max(160, int(round((self.sample_rate * self.frame_ms) / 1000.0)))
        env_sil = (os.environ.get("PC_SILENCE_TIMEOUT") or "").strip()
        default_sil = float(env_sil) if env_sil else self.silence_sec
        detector = SilenceDetector(
            sample_rate=self.sample_rate,
            frame_ms=self.frame_ms,
            rms_threshold=self.rms_threshold,
            silence_sec=default_sil if silence_sec_override is None else float(silence_sec_override),
            max_duration_sec=self.max_duration_sec if max_duration_override is None else float(max_duration_override),
            pre_roll_frames=max(4, int(pre_roll_frames)),
            ambient_calibration_ms=ambient_calibration_ms,
        )
        idle_limit_ms = (
            max(1000.0, float(idle_no_speech_timeout_sec) * 1000.0)
            if idle_no_speech_timeout_sec is not None
            else None
        )

        dev_idx, dev_name, is_bt_hfp = resolve_mic_device(sounddevice_mod=self._sd_override)
        if is_bt_hfp:
            print(
                f"[PC Voice Warning] មីក្រូហ្វូន '{dev_name}' គឺជា Bluetooth Hands-Free (8kHz/ទាប) "
                "— អាចធ្វើឱ្យ AI ស្ដាប់ខ្មែរខុស។ សូមប្ដូរទៅ Mic កុំព្យូទ័រ ឬ USB ក្នុង PC_MIC_DEVICE!",
                flush=True,
            )

        stop_reason = ""
        try:
            stream_kw: Dict[str, Any] = {
                "samplerate": self.sample_rate,
                "blocksize": block_frames,
                "channels": DEFAULT_CHANNELS,
                "dtype": "int16",
            }
            if dev_idx is not None:
                stream_kw["device"] = dev_idx
            with sd.RawInputStream(**stream_kw) as stream:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        return False, b"", "cancelled", ""
                    if manual_stop_event is not None and manual_stop_event.is_set():
                        stop_reason = "manual_stop"
                        break

                    raw_data, _overflow = stream.read(block_frames)
                    if suppress_while_fn is not None and suppress_while_fn():
                        continue
                    chunk = bytes(raw_data)
                    res = detector.feed(chunk)
                    if on_level is not None:
                        try:
                            on_level(float(res["rms"]), bool(res["is_speech"]))
                        except Exception:
                            pass
                    if res["done"]:
                        stop_reason = str(res["reason"] or "silence")
                        break
                    if idle_limit_ms is not None and not detector.heard_speech and detector.total_ms >= idle_limit_ms:
                        stop_reason = "idle_timeout"
                        break
        except Exception as exc:
            return False, b"", "mic_error", f"មិនអាចថតសំឡេងពីមីក្រូហ្វូន ({type(exc).__name__}: {str(exc)[:100]})"

        raw_pcm = detector.get_audio_bytes(include_partial=(stop_reason == "manual_stop"))
        if not detector.heard_speech:
            if stop_reason == "manual_stop" and raw_pcm and compute_pcm16_rms(raw_pcm) >= 60.0:
                pass
            else:
                return True, b"", stop_reason or "no_speech", ""

        clean_pcm = preprocess_pcm16_audio(raw_pcm, sample_rate=self.sample_rate, pad_tail_sec=0.25)
        wav_out = encode_pcm16_wav(clean_pcm, sample_rate=self.sample_rate, channels=DEFAULT_CHANNELS)
        save_debug_voice_wav(wav_out)
        return True, wav_out, stop_reason or "silence", ""


class GlobalHotkeyManager:
    """Thread-safe Global Hotkey listener (`F9` or `PC_VOICE_HOTKEY`) powered by `pynput`."""

    def __init__(
        self,
        hotkey_spec: Optional[str] = None,
        on_trigger: Optional[Callable[[], None]] = None,
        debounce_sec: float = 0.35,
    ) -> None:
        self.raw_spec = str(hotkey_spec if hotkey_spec is not None else (os.environ.get("PC_VOICE_HOTKEY") or "F9")).strip()
        self.normalized_spec = normalize_hotkey_spec(self.raw_spec)
        self._on_trigger = on_trigger
        self._debounce_sec = max(0.1, float(debounce_sec))
        self._last_trigger_ts: float = 0.0
        self._listener: Any = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return self._listener is not None

    def _fire(self) -> None:
        now = time.monotonic()
        with self._lock:
            if (now - self._last_trigger_ts) < self._debounce_sec:
                return
            self._last_trigger_ts = now
        if self._on_trigger is not None:
            threading.Thread(target=self._on_trigger, name="dara_hotkey_trigger", daemon=True).start()

    def start(self) -> Tuple[bool, str]:
        if sys.platform != "win32":
            return False, "Global Hotkey គាំទ្រតែលើ Windows"
        try:
            from pynput import keyboard  # type: ignore

            hotkeys = {self.normalized_spec: self._fire}
            listener = keyboard.GlobalHotKeys(hotkeys)
            listener.daemon = True
            listener.start()
            self._listener = listener
            return True, self.normalized_spec
        except Exception as exc:
            self._listener = None
            return False, f"Hotkey ({self.raw_spec}) មិនដំណើរការ៖ {type(exc).__name__}"

    def stop(self) -> None:
        lst = self._listener
        self._listener = None
        if lst is not None:
            try:
                lst.stop()
            except Exception:
                pass


class HandsFreeMonitor:
    """
    Optional low-CPU RMS Hands-Free Wake-Word Monitor (`PC_VOICE_HANDS_FREE=false` by default).
    Listens gently using RMS threshold and only records a short clip (`<= 12s`) when clear
    human speech exceeds threshold, with cooldown to protect API quota and ignore room noise.
    """

    def __init__(
        self,
        on_utterance: Callable[[bytes], None],
        is_busy_fn: Optional[Callable[[], bool]] = None,
        on_mic_error: Optional[Callable[[str], None]] = None,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        frame_ms: int = DEFAULT_FRAME_MS,
        rms_threshold: float = 420.0,
        cooldown_sec: float = DEFAULT_HANDS_FREE_COOLDOWN_SEC,
        sounddevice_mod: Any = None,
    ) -> None:
        self._on_utterance = on_utterance
        self._is_busy_fn = is_busy_fn or (lambda: False)
        self._on_mic_error = on_mic_error
        self.sample_rate = int(sample_rate)
        self.frame_ms = int(frame_ms)
        self.rms_threshold = float(rms_threshold)
        self.cooldown_sec = float(cooldown_sec)
        self._sd_override = sounddevice_mod

        self._enabled = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._cooldown_until: float = 0.0
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def trigger_cooldown(self, seconds: Optional[float] = None) -> None:
        sec = self.cooldown_sec if seconds is None else float(seconds)
        self._cooldown_until = max(self._cooldown_until, time.monotonic() + max(0.0, sec))

    def set_enabled(self, enabled: bool) -> bool:
        want = bool(enabled)
        with self._lock:
            self._enabled = want
            if want and (self._thread is None or not self._thread.is_alive()):
                self._stop_event.clear()
                self._thread = threading.Thread(
                    target=self._run_loop,
                    name="dara_hands_free_vad",
                    daemon=True,
                )
                self._thread.start()
        return self._enabled

    def stop(self) -> None:
        self._enabled = False
        self._stop_event.set()

    def _run_loop(self) -> None:
        block_frames = max(160, int(round((self.sample_rate * self.frame_ms) / 1000.0)))
        while not self._stop_event.is_set():
            if not self._enabled or self._is_busy_fn() or time.monotonic() < self._cooldown_until:
                self._stop_event.wait(timeout=0.25)
                continue

            ok_mic, err_mic = check_microphone_available(sounddevice_mod=self._sd_override)
            if not ok_mic:
                if self._on_mic_error is not None:
                    try:
                        self._on_mic_error(err_mic)
                    except Exception:
                        pass
                self._enabled = False
                break

            try:
                sd = self._sd_override
                if sd is None:
                    import sounddevice as sd  # type: ignore

                pre_roll: List[bytes] = []
                speech_streak = 0
                with sd.RawInputStream(
                    samplerate=self.sample_rate,
                    blocksize=block_frames,
                    channels=DEFAULT_CHANNELS,
                    dtype="int16",
                ) as stream:
                    while not self._stop_event.is_set() and self._enabled:
                        if self._is_busy_fn() or time.monotonic() < self._cooldown_until:
                            pre_roll.clear()
                            speech_streak = 0
                            time.sleep(0.2)
                            continue
                        raw_data, _ov = stream.read(block_frames)
                        chunk = bytes(raw_data)
                        rms = compute_pcm16_rms(chunk)
                        pre_roll.append(chunk)
                        if len(pre_roll) > 4:
                            pre_roll.pop(0)

                        if rms >= self.rms_threshold:
                            speech_streak += 1
                        else:
                            speech_streak = 0

                        if speech_streak >= 2:
                            # Speech started -> capture compact utterance until silence (<= 12s)
                            det = SilenceDetector(
                                sample_rate=self.sample_rate,
                                frame_ms=self.frame_ms,
                                rms_threshold=max(280.0, self.rms_threshold * 0.8),
                                silence_sec=1.2,
                                max_duration_sec=DEFAULT_HANDS_FREE_MAX_SEC,
                                min_speech_ms=150,
                                pre_roll_frames=0,
                                ignore_initial_ms=0,
                            )
                            for pr in pre_roll:
                                det.feed(pr)
                            while not self._stop_event.is_set() and self._enabled:
                                if self._is_busy_fn():
                                    break
                                r2, _ov2 = stream.read(block_frames)
                                st = det.feed(bytes(r2))
                                if st["done"]:
                                    break
                            pre_roll.clear()
                            speech_streak = 0
                            self.trigger_cooldown()
                            if det.heard_speech:
                                wav = det.get_wav_bytes()
                                if wav and self._enabled and not self._is_busy_fn():
                                    self._on_utterance(wav)
            except Exception as exc:
                if self._on_mic_error is not None:
                    try:
                        self._on_mic_error(f"Hands-Free Mic Error៖ {type(exc).__name__}")
                    except Exception:
                        pass
                self._stop_event.wait(timeout=1.5)

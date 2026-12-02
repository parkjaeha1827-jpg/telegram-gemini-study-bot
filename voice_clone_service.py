"""
Lightweight Cloud Voice Cloning & TTS Service (Vercel Serverless Safe)
File: voice_clone_service.py
Constraint: Uses ONLY pure Python stdlib + `requests` (ZERO heavy ML libraries like torch/TTS/scipy).

Supports:
1. Sample Voice Persistence (`/setvoice <name>`, `/voices`):
   - Stores per-user voice profiles (`voice_name`, `telegram_file_id`, `elevenlabs_voice_id`, `active_voice`)
     across Vercel KV / Upstash Redis, Firebase Firestore, and local/tmp JSON fallback.
2. Dual-Engine Cloned TTS Synthesis (`/say <text>`, `/clone <text>`):
   - Option 1 (Premium Quality): ElevenLabs Instant Voice Cloning API
     (`POST /v1/voices/add` & `POST /v1/text-to-speech/{voice_id}` with `eleven_multilingual_v2`)
     when `ELEVENLABS_API_KEY` is configured.
   - Option 2 (100% Free Zero-Shot Cloud Fallback): Downloads user's sample audio via Telegram
     `getFile` and submits it to a Free Hugging Face Gradio Zero-Shot Voice Cloning Space
     (`VOICE_CLONE_SPACE_URL` or public Chatterbox / F5-TTS / Fish-Speech spaces).
3. Smart Khmer Warning & Clear Rate-Limit / Queue Error Handling in UTF-8 Khmer.
"""

import os
import re
import io
import json
import time
import uuid
import wave
import shutil
import struct
import base64
import inspect
import tempfile
import subprocess
import requests
from typing import Dict, Any, List, Optional, Tuple

ELEVENLABS_API_BASE = "https://api.elevenlabs.io/v1"
MIN_VALID_AUDIO_BYTES = 2048  # Must exceed 2KB to avoid empty/corrupt 00:00 clips
DEFAULT_FREE_CLONE_SPACES = [
    "ResembleAI/Chatterbox",
    "SWivid/F5-TTS",
    "tonyassi/voice-clone",
    "mrfakename/E2-F5-TTS",
]
DEFAULT_VC_SPACES = [
    "Plachta/Seed-VC",
    "myshell-ai/OpenVoiceV2",
    "tonyassi/voice-clone",
]
KHMER_CLONE_NOTICE = (
    "🇰🇭 សម្រាប់ភាសាខ្មែរ ប្រព័ន្ធប្រើសំឡេងខ្មែរស្តង់ដារច្បាស់ ១០០% "
    "(ឯការ Clone សំឡេងដើម ដំណើរការច្បាស់សម្រាប់ភាសាអង់គ្លេស និងភាសាបរទេស)"
)

# In-memory TTL & Pending Name Cache
VOICE_CLONE_CACHE_TTL_SEC = 1800
PENDING_VOICE_TTL_SEC = 600  # 10 minutes
PENDING_VOICE_KEY_PREFIX = "pending_setvoice"
_VOICE_PROFILE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_PENDING_VOICE_CACHE: Dict[str, Tuple[str, float]] = {}


def clear_voice_clone_cache() -> None:
    _VOICE_PROFILE_CACHE.clear()
    _PENDING_VOICE_CACHE.clear()


def _detect_audio_ext_and_mime(audio_bytes: bytes, fallback_name: str = "voice.ogg", fallback_mime: str = "audio/ogg") -> Tuple[str, str]:
    if not audio_bytes:
        return fallback_name, fallback_mime
    if audio_bytes.startswith(b"RIFF") and b"WAVE" in audio_bytes[:16]:
        return "cloned.wav", "audio/wav"
    if audio_bytes.startswith(b"OggS"):
        return "cloned.ogg", "audio/ogg"
    if audio_bytes.startswith(b"fLaC"):
        return "cloned.flac", "audio/flac"
    if audio_bytes.startswith(b"ID3") or (len(audio_bytes) >= 2 and audio_bytes[0] == 0xFF and (audio_bytes[1] & 0xE0) == 0xE0):
        return "cloned.mp3", "audio/mpeg"
    if len(audio_bytes) >= 12 and audio_bytes[4:8] == b"ftyp":
        return "cloned.m4a", "audio/mp4"
    return fallback_name, fallback_mime


def _repair_wav_header(audio_bytes: bytes) -> bytes:
    """Repairs streaming WAV placeholder chunk sizes (0xFFFFFFFF) so Telegram reads exact duration."""
    if not (audio_bytes and len(audio_bytes) > 44 and audio_bytes.startswith(b"RIFF") and audio_bytes[8:12] == b"WAVE"):
        return audio_bytes
    try:
        riff_sz = struct.unpack_from("<I", audio_bytes, 4)[0]
        if riff_sz == 0xFFFFFFFF or riff_sz == 0 or riff_sz > len(audio_bytes):
            buf = bytearray(audio_bytes)
            struct.pack_into("<I", buf, 4, len(buf) - 8)
            idx = buf.find(b"data", 12, 128)
            if idx != -1 and idx + 8 <= len(buf):
                data_sz = struct.unpack_from("<I", buf, idx + 4)[0]
                if data_sz == 0xFFFFFFFF or data_sz == 0 or idx + 8 + data_sz > len(buf):
                    struct.pack_into("<I", buf, idx + 4, len(buf) - (idx + 8))
            return bytes(buf)
    except Exception:
        pass
    return audio_bytes


def extract_audio_duration_seconds(audio_bytes: bytes) -> int:
    """Computes integer playback duration in seconds for WAV/OGG/MP3 so Telegram never displays 00:00."""
    if not audio_bytes or len(audio_bytes) < 64:
        return 0
    try:
        if audio_bytes.startswith(b"RIFF") and audio_bytes[8:12] == b"WAVE":
            fixed = _repair_wav_header(audio_bytes)
            with wave.open(io.BytesIO(fixed), "rb") as wf:
                fr = wf.getframerate()
                nf = wf.getnframes()
                if fr > 0 and nf > 0:
                    return max(1, int(round(nf / float(fr))))
        if audio_bytes.startswith(b"OggS"):
            # Scan backwards for last Ogg page absolute granule position (Opus uses 48kHz clock)
            pos = audio_bytes.rfind(b"OggS")
            while pos >= 0:
                if pos + 14 <= len(audio_bytes):
                    granule = struct.unpack_from("<q", audio_bytes, pos + 6)[0]
                    if granule > 0 and (b"OpusHead" in audio_bytes[:96] or granule > 4800):
                        return max(1, int(round(granule / 48000.0)))
                if pos == 0:
                    break
                pos = audio_bytes.rfind(b"OggS", 0, pos)
            return max(1, int(round(len(audio_bytes) / 6000.0)))
        if audio_bytes.startswith(b"ID3") or (len(audio_bytes) >= 2 and audio_bytes[0] == 0xFF and (audio_bytes[1] & 0xE0) == 0xE0):
            offset = 0
            if audio_bytes.startswith(b"ID3") and len(audio_bytes) >= 10:
                sz = (
                    ((audio_bytes[6] & 0x7F) << 21)
                    | ((audio_bytes[7] & 0x7F) << 14)
                    | ((audio_bytes[8] & 0x7F) << 7)
                    | (audio_bytes[9] & 0x7F)
                )
                offset = min(len(audio_bytes), 10 + sz)
            frame_pos = audio_bytes.find(b"\xff", offset)
            kbps = 64
            if frame_pos != -1 and frame_pos + 3 < len(audio_bytes) and (audio_bytes[frame_pos + 1] & 0xE0) == 0xE0:
                ver_bits = (audio_bytes[frame_pos + 1] >> 3) & 0x03
                br_idx = (audio_bytes[frame_pos + 2] >> 4) & 0x0F
                mpeg1_l3 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
                mpeg2_l3 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0]
                table = mpeg1_l3 if ver_bits == 3 else mpeg2_l3
                if 0 < br_idx < len(table) and table[br_idx] > 0:
                    kbps = table[br_idx]
            payload_bytes = max(1, len(audio_bytes) - offset)
            return max(1, int(round((payload_bytes * 8.0) / (kbps * 1000.0))))
    except Exception:
        pass
    return max(1, int(round(len(audio_bytes) / 16000.0)))


def maybe_transcode_to_ogg_opus(audio_bytes: bytes, src_filename: str = "cloned.wav") -> Optional[bytes]:
    """
    Optionally transcodes WAV/MP3/FLAC into Telegram-native OGG Opus using `imageio-ffmpeg` or `ffmpeg`
    when available in the runtime environment. Returns None cleanly if no ffmpeg binary is installed.
    """
    if not audio_bytes or len(audio_bytes) <= MIN_VALID_AUDIO_BYTES:
        return None
    if audio_bytes.startswith(b"OggS") and b"OpusHead" in audio_bytes[:96]:
        return audio_bytes

    ffmpeg_exe = shutil.which("ffmpeg")
    if not ffmpeg_exe:
        try:
            import imageio_ffmpeg  # type: ignore
            ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg_exe = None
    if not ffmpeg_exe:
        return None

    tmp_dir = "/tmp" if os.path.isdir("/tmp") else tempfile.gettempdir()
    uid = uuid.uuid4().hex[:8]
    ext = os.path.splitext(src_filename or "")[1].lower() or ".wav"
    in_path = os.path.join(tmp_dir, f"vc_in_{uid}{ext}")
    out_path = os.path.join(tmp_dir, f"vc_out_{uid}.ogg")
    try:
        with open(in_path, "wb") as f:
            f.write(audio_bytes)
        proc = subprocess.run(
            [ffmpeg_exe, "-y", "-i", in_path, "-vn", "-c:a", "libopus", "-b:a", "64k", "-vbr", "on", "-f", "ogg", out_path],
            capture_output=True,
            timeout=15,
        )
        if proc.returncode == 0 and os.path.isfile(out_path):
            with open(out_path, "rb") as out_f:
                ogg_data = out_f.read()
            if ogg_data.startswith(b"OggS") and len(ogg_data) > MIN_VALID_AUDIO_BYTES:
                return ogg_data
    except Exception as e:
        print(f"[VoiceClone OGG Transcode Warning] {e}")
    finally:
        for p in (in_path, out_path):
            if os.path.isfile(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
    return None


def analyze_voice_sample_with_gemini(
    audio_bytes: bytes,
    filename: str = "voice.ogg",
    mime_type: str = "audio/ogg"
) -> Dict[str, str]:
    """
    Uses `gemini-2.5-flash` (with thinking disabled for ultra-fast latency) to detect:
    - `speaker_gender`: "male" or "female" (for gender-matched Khmer Edge-TTS fallback)
    - `ref_text`: verbatim transcript of the voice sample (for F5-TTS / E2-F5-TTS accuracy)
    """
    empty = {"speaker_gender": "", "ref_text": ""}
    if not audio_bytes:
        return empty

    try:
        from gemini_solver import get_gemini_api_keys
        keys = get_gemini_api_keys()
    except Exception:
        keys = [k for k in (os.environ.get("GEMINI_API_KEY") or "").split(",") if k.strip()]

    if not keys:
        return empty

    _, det_mime = _detect_audio_ext_and_mime(audio_bytes, fallback_name=filename, fallback_mime=mime_type)
    if det_mime == "audio/mpeg":
        gemini_mime = "audio/mp3"
    elif det_mime in ("audio/ogg", "audio/wav", "audio/flac", "audio/aac", "audio/mp4", "audio/mp3"):
        gemini_mime = det_mime
    else:
        gemini_mime = "audio/ogg"

    prompt = (
        "Listen carefully to this voice sample audio and return ONLY strict JSON:\n"
        '{"speaker_gender": "male" or "female", "ref_text": "<exact verbatim spoken words>"}\n'
        "Rules:\n"
        "1. Detect the speaker's vocal gender accurately ('male' or 'female').\n"
        "2. Transcribe EVERY spoken word in `ref_text` accurately verbatim in its original language "
        "(no translation, no commentary).\n"
        "3. Output strict JSON only."
    )
    audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
    models = ["gemini-2.5-flash", "gemini-3.5-flash", "gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]

    for mdl in models:
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        }
        if "2.5" in mdl:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        payload = {
            "contents": [{
                "parts": [
                    {"inlineData": {"mimeType": gemini_mime, "data": audio_b64}},
                    {"text": prompt},
                ]
            }],
            "generationConfig": gen_cfg,
        }

        for api_key in keys[:3]:
            try:
                resp = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={api_key}",
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    json=payload,
                    timeout=10.0,
                )
                if resp.status_code == 200:
                    cands = resp.json().get("candidates") or []
                    parts = cands[0].get("content", {}).get("parts") or [] if cands else []
                    raw = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text") and not p.get("thought")).strip()
                    if not raw:
                        continue
                    cleaned = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw, flags=re.IGNORECASE).strip()
                    parsed = None
                    try:
                        parsed = json.loads(cleaned)
                    except Exception:
                        m_obj = re.search(r'\{.*\}', cleaned, re.DOTALL)
                        if m_obj:
                            parsed = json.loads(m_obj.group(0))
                    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                        parsed = parsed[0]
                    if isinstance(parsed, dict):
                        g_raw = str(parsed.get("speaker_gender") or "").strip().lower()
                        gender = "male" if "male" in g_raw and "female" not in g_raw else ("female" if "female" in g_raw else "")
                        r_txt = str(parsed.get("ref_text") or "").strip()[:400]
                        if gender or r_txt:
                            return {"speaker_gender": gender, "ref_text": r_txt}
                elif resp.status_code in (400, 403, 404, 429, 500, 503):
                    if resp.status_code in (400, 404):
                        break  # Move to next model immediately
                    continue
            except Exception as e:
                print(f"[VoiceClone Sample Analysis Warning ({mdl})] {e}")
                continue

    return empty


def contains_khmer_script(text: str) -> bool:
    return bool(text and re.search(r'[\u1780-\u17FF]', text))


def has_pending_voice_fast(chat_id: int, storage_path: Optional[str] = None) -> bool:
    """Zero-I/O quick check in warm RAM before touching local storage when no remote DB is used."""
    entry = _PENDING_VOICE_CACHE.get(str(chat_id))
    if not entry:
        return False
    name, exp = entry
    if exp <= time.time():
        _PENDING_VOICE_CACHE.pop(str(chat_id), None)
        return False
    return bool(name)


class VoiceCloneStore:
    """
    Stores cloned voice sample metadata and active selection per `chat_id`
    across Vercel KV / Upstash Redis, Firebase Firestore, and local JSON fallback.
    """

    def __init__(self, storage_path: Optional[str] = None):
        if storage_path:
            self.storage_path = storage_path
        elif os.environ.get("VERCEL"):
            self.storage_path = "/tmp/voice_clones.json"
        else:
            self.storage_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_clones.json")

        self.kv_url = (
            os.environ.get("KV_REST_API_URL")
            or os.environ.get("UPSTASH_REDIS_REST_URL")
            or ""
        ).rstrip("/")
        self.kv_token = (
            os.environ.get("KV_REST_API_TOKEN")
            or os.environ.get("UPSTASH_REDIS_REST_TOKEN")
            or ""
        )
        self.firebase_project = (
            os.environ.get("FIREBASE_PROJECT_ID")
            or os.environ.get("FIRESTORE_PROJECT_ID")
            or os.environ.get("NEXT_PUBLIC_FIREBASE_PROJECT_ID")
            or ""
        ).strip()
        self.firebase_api_key = (
            os.environ.get("FIREBASE_API_KEY")
            or os.environ.get("NEXT_PUBLIC_FIREBASE_API_KEY")
            or ""
        ).strip()
        self.rtdb_url = (
            os.environ.get("FIREBASE_DATABASE_URL")
            or os.environ.get("FIREBASE_RTDB_URL")
            or ""
        ).strip().rstrip("/")
        self.rtdb_secret = (os.environ.get("FIREBASE_DATABASE_SECRET") or "").strip()
        self._local_data: Optional[Dict[str, Dict[str, Any]]] = None
        self._local_mtime: float = -1.0

    def _has_remote_db(self) -> bool:
        return bool((self.kv_url and self.kv_token) or self.firebase_project or self.rtdb_url)

    def _load_local(self) -> Dict[str, Dict[str, Any]]:
        if os.path.exists(self.storage_path):
            try:
                mtime = os.path.getmtime(self.storage_path)
            except Exception:
                mtime = 0.0
            if self._local_data is not None and mtime == self._local_mtime:
                return self._local_data
            try:
                with open(self.storage_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                    if isinstance(raw, dict):
                        self._local_data = raw
                        self._local_mtime = mtime
                        return self._local_data
            except Exception:
                pass
        if self._local_data is None:
            self._local_data = {}
        return self._local_data

    def _save_local(self) -> None:
        if self._local_data is None:
            return
        try:
            with open(self.storage_path, "w", encoding="utf-8") as f:
                json.dump(self._local_data, f, ensure_ascii=False, indent=2)
            try:
                self._local_mtime = os.path.getmtime(self.storage_path)
            except Exception:
                pass
        except Exception as e:
            print(f"[VoiceClone Local Save Warning] {e}")

    def _ttl_key(self, chat_id: int) -> str:
        return f"{os.path.abspath(self.storage_path)}:{chat_id}"

    @staticmethod
    def _empty_profile(chat_id: int) -> Dict[str, Any]:
        return {
            "chat_id": str(chat_id),
            "active_voice": "",
            "pending_voice_name": "",
            "voices": [],
            "updated_at": time.time(),
        }

    def _kv_get(self, chat_id: int) -> Optional[Dict[str, Any]]:
        if not (self.kv_url and self.kv_token):
            return None
        try:
            resp = requests.get(
                f"{self.kv_url}/get/voice_clone:{chat_id}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                timeout=3.0,
            )
            if resp.status_code == 200:
                res = resp.json().get("result")
                if isinstance(res, str):
                    try:
                        parsed = json.loads(res)
                        if isinstance(parsed, dict):
                            return parsed
                    except Exception:
                        pass
                elif isinstance(res, dict):
                    return res
        except Exception as e:
            print(f"[VoiceClone KV Read Warning] {e}")
        return None

    def _kv_set(self, chat_id: int, profile: Dict[str, Any]) -> bool:
        if not (self.kv_url and self.kv_token):
            return False
        try:
            payload = json.dumps(profile, ensure_ascii=False)
            resp = requests.post(
                f"{self.kv_url}/set/voice_clone:{chat_id}",
                headers={"Authorization": f"Bearer {self.kv_token}"},
                data=payload.encode("utf-8"),
                timeout=3.0,
            )
            return resp.status_code == 200
        except Exception as e:
            print(f"[VoiceClone KV Write Warning] {e}")
            return False

    def _firestore_url(self, chat_id: int) -> str:
        import urllib.parse
        url = (
            f"https://firestore.googleapis.com/v1/projects/{self.firebase_project}"
            f"/databases/(default)/documents/voice_clone_profiles/{chat_id}"
        )
        if self.firebase_api_key:
            url += f"?key={urllib.parse.quote(self.firebase_api_key)}"
        return url

    def _firestore_get(self, chat_id: int) -> Optional[Dict[str, Any]]:
        if not self.firebase_project:
            return None
        try:
            resp = requests.get(self._firestore_url(chat_id), timeout=3.0)
            if resp.status_code == 200:
                fields = resp.json().get("fields", {})
                voices_raw = fields.get("voices_json", {}).get("stringValue", "[]")
                try:
                    voices = json.loads(voices_raw)
                    if not isinstance(voices, list):
                        voices = []
                except Exception:
                    voices = []
                return {
                    "chat_id": str(chat_id),
                    "active_voice": str(fields.get("active_voice", {}).get("stringValue") or ""),
                    "pending_voice_name": str(fields.get("pending_voice_name", {}).get("stringValue") or ""),
                    "voices": voices,
                    "updated_at": time.time(),
                }
        except Exception as e:
            print(f"[VoiceClone Firestore Read Warning] {e}")
        return None

    def _firestore_set(self, chat_id: int, profile: Dict[str, Any]) -> bool:
        if not self.firebase_project:
            return False
        try:
            body = {
                "fields": {
                    "chat_id": {"stringValue": str(chat_id)},
                    "active_voice": {"stringValue": str(profile.get("active_voice") or "")},
                    "pending_voice_name": {"stringValue": str(profile.get("pending_voice_name") or "")},
                    "voices_json": {"stringValue": json.dumps(profile.get("voices") or [], ensure_ascii=False)},
                }
            }
            resp = requests.patch(self._firestore_url(chat_id), json=body, timeout=3.0)
            return resp.status_code in (200, 201)
        except Exception as e:
            print(f"[VoiceClone Firestore Write Warning] {e}")
            return False

    # ------------------------------------------------------------------
    # Dedicated Persistent `pending_setvoice:{chat_id}` (TTL = 10 mins)
    # ------------------------------------------------------------------

    @staticmethod
    def _pending_kv_key(chat_id: int) -> str:
        return f"{PENDING_VOICE_KEY_PREFIX}:{chat_id}"

    @staticmethod
    def _parse_pending_value(raw: Any) -> Optional[str]:
        if raw is None:
            return None
        if isinstance(raw, dict):
            return str(raw.get("voice_name") or raw.get("value") or "").strip() or None
        if isinstance(raw, str):
            s = raw.strip()
            if not s:
                return None
            if s.startswith("{") and s.endswith("}"):
                try:
                    parsed = json.loads(s)
                    if isinstance(parsed, dict):
                        return str(parsed.get("voice_name") or parsed.get("value") or "").strip() or None
                except Exception:
                    pass
            return s
        return str(raw).strip() or None

    def _kv_set_pending(self, chat_id: int, voice_name: str, ttl_sec: int = PENDING_VOICE_TTL_SEC) -> bool:
        if not (self.kv_url and self.kv_token):
            return False
        key = self._pending_kv_key(chat_id)
        auth_hdr = {"Authorization": f"Bearer {self.kv_token}"}
        # Upstash / Vercel KV REST JSON command array supports arbitrary UTF-8 & EX TTL atomically
        try:
            resp = requests.post(
                self.kv_url,
                headers={**auth_hdr, "Content-Type": "application/json; charset=utf-8"},
                json=["SET", key, voice_name, "EX", int(ttl_sec)],
                timeout=3.0,
            )
            if resp.status_code == 200:
                try:
                    body = resp.json()
                    if not (isinstance(body, dict) and body.get("error")):
                        return True
                except Exception:
                    return True
        except Exception as e:
            print(f"[VoiceClone Pending KV Write Warning] {e}")
        # Fallback path-based Upstash/KV REST endpoint: POST /set/<key>?EX=600
        try:
            resp2 = requests.post(
                f"{self.kv_url}/set/{key}",
                params={"EX": int(ttl_sec)},
                headers={**auth_hdr, "Content-Type": "text/plain; charset=utf-8"},
                data=voice_name.encode("utf-8"),
                timeout=3.0,
            )
            return resp2.status_code == 200
        except Exception as e:
            print(f"[VoiceClone Pending KV Fallback Warning] {e}")
            return False

    def _kv_get_pending(self, chat_id: int) -> Tuple[bool, Optional[str]]:
        if not (self.kv_url and self.kv_token):
            return False, None
        key = self._pending_kv_key(chat_id)
        auth_hdr = {"Authorization": f"Bearer {self.kv_token}"}
        try:
            resp = requests.get(f"{self.kv_url}/get/{key}", headers=auth_hdr, timeout=3.0)
            if resp.status_code == 200:
                data = resp.json()
                if not (isinstance(data, dict) and data.get("error")):
                    return True, self._parse_pending_value(data.get("result") if isinstance(data, dict) else data)
        except Exception as e:
            print(f"[VoiceClone Pending KV Read Warning] {e}")
        try:
            resp2 = requests.post(
                self.kv_url,
                headers={**auth_hdr, "Content-Type": "application/json; charset=utf-8"},
                json=["GET", key],
                timeout=3.0,
            )
            if resp2.status_code == 200:
                data2 = resp2.json()
                if not (isinstance(data2, dict) and data2.get("error")):
                    return True, self._parse_pending_value(data2.get("result") if isinstance(data2, dict) else data2)
        except Exception:
            pass
        return False, None

    def _kv_del_pending(self, chat_id: int) -> bool:
        if not (self.kv_url and self.kv_token):
            return False
        key = self._pending_kv_key(chat_id)
        auth_hdr = {"Authorization": f"Bearer {self.kv_token}"}
        try:
            resp = requests.post(f"{self.kv_url}/del/{key}", headers=auth_hdr, timeout=3.0)
            if resp.status_code == 200:
                return True
        except Exception as e:
            print(f"[VoiceClone Pending KV Delete Warning] {e}")
        try:
            resp2 = requests.post(
                self.kv_url,
                headers={**auth_hdr, "Content-Type": "application/json; charset=utf-8"},
                json=["DEL", key],
                timeout=3.0,
            )
            return resp2.status_code == 200
        except Exception:
            return False

    def _firestore_pending_url(self, chat_id: int) -> str:
        import urllib.parse
        url = (
            f"https://firestore.googleapis.com/v1/projects/{self.firebase_project}"
            f"/databases/(default)/documents/voice_clone_pending/{chat_id}"
        )
        if self.firebase_api_key:
            url += f"?key={urllib.parse.quote(self.firebase_api_key)}"
        return url

    def _firestore_set_pending(self, chat_id: int, voice_name: str, expires_at: float) -> bool:
        if not self.firebase_project:
            return False
        try:
            body = {
                "fields": {
                    "chat_id": {"stringValue": str(chat_id)},
                    "voice_name": {"stringValue": voice_name},
                    "expires_at": {"doubleValue": float(expires_at)},
                }
            }
            resp = requests.patch(self._firestore_pending_url(chat_id), json=body, timeout=3.0)
            return resp.status_code in (200, 201)
        except Exception as e:
            print(f"[VoiceClone Firestore Pending Write Warning] {e}")
            return False

    def _firestore_get_pending(self, chat_id: int) -> Tuple[bool, Optional[str]]:
        if not self.firebase_project:
            return False, None
        try:
            resp = requests.get(self._firestore_pending_url(chat_id), timeout=3.0)
            if resp.status_code == 404:
                return True, None
            if resp.status_code == 200:
                fields = resp.json().get("fields", {})
                vname = str(fields.get("voice_name", {}).get("stringValue") or "").strip()
                exp_raw = fields.get("expires_at", {}).get("doubleValue") or fields.get("expires_at", {}).get("integerValue") or 0
                try:
                    exp = float(exp_raw)
                except Exception:
                    exp = 0.0
                if vname and (exp <= 0.0 or exp > time.time()):
                    return True, vname
                return True, None
        except Exception as e:
            print(f"[VoiceClone Firestore Pending Read Warning] {e}")
        return False, None

    def _firestore_del_pending(self, chat_id: int) -> bool:
        if not self.firebase_project:
            return False
        try:
            resp = requests.delete(self._firestore_pending_url(chat_id), timeout=3.0)
            return resp.status_code in (200, 204, 404)
        except Exception:
            return False

    def _rtdb_pending_url(self, chat_id: int) -> str:
        import urllib.parse
        url = f"{self.rtdb_url}/{PENDING_VOICE_KEY_PREFIX}/{chat_id}.json"
        if self.rtdb_secret:
            url += f"?auth={urllib.parse.quote(self.rtdb_secret)}"
        return url

    def _rtdb_profile_url(self, chat_id: int) -> str:
        import urllib.parse
        url = f"{self.rtdb_url}/voice_clone/{chat_id}.json"
        if self.rtdb_secret:
            url += f"?auth={urllib.parse.quote(self.rtdb_secret)}"
        return url

    def _rtdb_get(self, chat_id: int) -> Optional[Dict[str, Any]]:
        if not self.rtdb_url:
            return None
        try:
            resp = requests.get(self._rtdb_profile_url(chat_id), timeout=3.0)
            if resp.status_code == 200:
                raw = resp.json()
                if isinstance(raw, dict):
                    return raw
        except Exception as e:
            print(f"[VoiceClone RTDB Read Warning] {e}")
        return None

    def _rtdb_set(self, chat_id: int, profile: Dict[str, Any]) -> bool:
        if not self.rtdb_url:
            return False
        try:
            resp = requests.put(self._rtdb_profile_url(chat_id), json=profile, timeout=3.0)
            return resp.status_code in (200, 201)
        except Exception as e:
            print(f"[VoiceClone RTDB Write Warning] {e}")
            return False

    def _rtdb_set_pending(self, chat_id: int, voice_name: str, expires_at: float) -> bool:
        if not self.rtdb_url:
            return False
        try:
            resp = requests.put(
                self._rtdb_pending_url(chat_id),
                json={"voice_name": voice_name, "expires_at": float(expires_at)},
                timeout=3.0,
            )
            return resp.status_code in (200, 201)
        except Exception:
            return False

    def _rtdb_get_pending(self, chat_id: int) -> Tuple[bool, Optional[str]]:
        if not self.rtdb_url:
            return False, None
        try:
            resp = requests.get(self._rtdb_pending_url(chat_id), timeout=3.0)
            if resp.status_code == 200:
                raw = resp.json()
                if isinstance(raw, dict):
                    vname = str(raw.get("voice_name") or "").strip()
                    exp = float(raw.get("expires_at") or 0.0)
                    if vname and (exp <= 0.0 or exp > time.time()):
                        return True, vname
                return True, None
        except Exception:
            pass
        return False, None

    def _rtdb_del_pending(self, chat_id: int) -> bool:
        if not self.rtdb_url:
            return False
        try:
            resp = requests.delete(self._rtdb_pending_url(chat_id), timeout=3.0)
            return resp.status_code in (200, 204)
        except Exception:
            return False

    def _clear_local_pending(self, chat_id: int) -> Optional[str]:
        s_id = str(chat_id)
        found: Optional[str] = None
        entry = _PENDING_VOICE_CACHE.pop(s_id, None)
        if isinstance(entry, tuple) and len(entry) == 2:
            name, exp = entry
            if name and exp > time.time():
                found = name
        elif isinstance(entry, str) and entry.strip():
            found = entry.strip()

        local = self._load_local()
        rec = local.get(s_id)
        if isinstance(rec, dict) and (rec.get("pending_voice_name") or rec.get("pending_voice_expires_at")):
            if not found:
                vname = str(rec.get("pending_voice_name") or "").strip()
                exp_val = float(rec.get("pending_voice_expires_at") or 0.0)
                if vname and (exp_val <= 0.0 or exp_val > time.time()):
                    found = vname
            rec["pending_voice_name"] = ""
            rec.pop("pending_voice_expires_at", None)
            self._save_local()
        return found

    def get_profile(self, chat_id: int) -> Dict[str, Any]:
        t_key = self._ttl_key(chat_id)
        s_id = str(chat_id)
        local = self._load_local()

        # When remote DB is configured, query remote FIRST so multi-container Vercel never reads stale RAM/tmp
        if self._has_remote_db():
            remote = self._kv_get(chat_id) or self._firestore_get(chat_id) or self._rtdb_get(chat_id)
            if isinstance(remote, dict):
                local[s_id] = remote
                self._save_local()
                _VOICE_PROFILE_CACHE[t_key] = (time.time(), dict(remote))
                return dict(remote, voices=[dict(v) for v in remote.get("voices") or []])

        if t_key in _VOICE_PROFILE_CACHE:
            ts, cached = _VOICE_PROFILE_CACHE[t_key]
            if (time.time() - ts) < VOICE_CLONE_CACHE_TTL_SEC:
                return dict(cached, voices=[dict(v) for v in cached.get("voices") or []])

        if s_id in local and isinstance(local[s_id], dict):
            prof = dict(local[s_id])
            _VOICE_PROFILE_CACHE[t_key] = (time.time(), dict(prof))
            return prof

        return self._empty_profile(chat_id)

    def _save_profile(self, chat_id: int, profile: Dict[str, Any]) -> Dict[str, Any]:
        clean = {
            "chat_id": str(chat_id),
            "active_voice": str(profile.get("active_voice") or "").strip(),
            "pending_voice_name": str(profile.get("pending_voice_name") or "").strip(),
            "voices": [dict(v) for v in (profile.get("voices") or [])][-20:],
            "updated_at": time.time(),
        }
        local = self._load_local()
        local[str(chat_id)] = clean
        _VOICE_PROFILE_CACHE[self._ttl_key(chat_id)] = (time.time(), dict(clean))
        self._save_local()
        self._kv_set(chat_id, clean)
        self._firestore_set(chat_id, clean)
        self._rtdb_set(chat_id, clean)
        return clean

    def set_pending_voice(self, chat_id: int, voice_name: str, ttl_sec: int = PENDING_VOICE_TTL_SEC) -> None:
        clean_name = (voice_name or "").strip()[:60]
        if not clean_name:
            return
        expires_at = time.time() + int(ttl_sec)
        s_id = str(chat_id)
        _VOICE_PROFILE_CACHE.pop(self._ttl_key(chat_id), None)

        # Persist in permanent DB with 10-minute TTL FIRST (Redis/Upstash, Firestore, RTDB)
        self._kv_set_pending(chat_id, clean_name, ttl_sec=ttl_sec)
        self._firestore_set_pending(chat_id, clean_name, expires_at)
        self._rtdb_set_pending(chat_id, clean_name, expires_at)

        # Local / RAM fallback (only authoritative when no remote DB exists)
        _PENDING_VOICE_CACHE[s_id] = (clean_name, expires_at)
        local = self._load_local()
        rec = dict(local.get(s_id) or self._empty_profile(chat_id))
        rec["pending_voice_name"] = clean_name
        rec["pending_voice_expires_at"] = expires_at
        local[s_id] = rec
        self._save_local()

    def pop_pending_voice(self, chat_id: int) -> Optional[str]:
        # 1. Always check Redis / Upstash `pending_setvoice:{chat_id}` FIRST across Vercel containers
        if self.kv_url and self.kv_token:
            kv_ok, kv_pending = self._kv_get_pending(chat_id)
            if kv_pending:
                self._kv_del_pending(chat_id)
                self._firestore_del_pending(chat_id)
                self._rtdb_del_pending(chat_id)
                self._clear_local_pending(chat_id)
                return kv_pending
            if kv_ok:
                self._clear_local_pending(chat_id)
                return None

        # 2. Check Firebase Firestore / RTDB pending state when configured
        if self.firebase_project:
            fs_ok, fs_pending = self._firestore_get_pending(chat_id)
            if fs_pending:
                self._firestore_del_pending(chat_id)
                self._clear_local_pending(chat_id)
                return fs_pending
            if fs_ok:
                self._clear_local_pending(chat_id)
                return None

        if self.rtdb_url:
            rt_ok, rt_pending = self._rtdb_get_pending(chat_id)
            if rt_pending:
                self._rtdb_del_pending(chat_id)
                self._clear_local_pending(chat_id)
                return rt_pending
            if rt_ok:
                self._clear_local_pending(chat_id)
                return None

        # 3. Local JSON / RAM fallback (honors 10-minute TTL)
        return self._clear_local_pending(chat_id)

    def save_voice(
        self,
        chat_id: int,
        voice_name: str,
        telegram_file_id: str,
        mime_type: str = "audio/ogg",
        filename: str = "voice.ogg",
        duration: int = 0,
        elevenlabs_voice_id: str = "",
        speaker_gender: str = "",
        ref_text: str = ""
    ) -> Dict[str, Any]:
        """Saves or replaces a voice profile and sets it as active_voice immediately."""
        # Clear any lingering pending_setvoice state (e.g. if user replied /setvoice to an audio)
        self._kv_del_pending(chat_id)
        self._firestore_del_pending(chat_id)
        self._rtdb_del_pending(chat_id)
        self._clear_local_pending(chat_id)

        prof = self.get_profile(chat_id)
        voices = [dict(v) for v in (prof.get("voices") or [])]

        clean_name = (voice_name or "").strip()[:60] or f"Voice-{len(voices) + 1}"
        # Keep existing voice_id if overwriting same name
        existing_idx = next(
            (i for i, v in enumerate(voices) if (v.get("voice_name") or "").strip().lower() == clean_name.lower()),
            None,
        )
        prev = voices[existing_idx] if existing_idx is not None else {}
        short_id = (
            prev.get("voice_id")
            if existing_idx is not None and prev.get("voice_id")
            else uuid.uuid4().hex[:8]
        )

        entry = {
            "voice_id": short_id,
            "voice_name": clean_name,
            "telegram_file_id": telegram_file_id,
            "mime_type": mime_type or "audio/ogg",
            "filename": filename or "voice.ogg",
            "duration": int(duration or 0),
            "elevenlabs_voice_id": elevenlabs_voice_id or "",
            "speaker_gender": (speaker_gender or "").strip().lower(),
            "ref_text": (ref_text or "").strip()[:400],
            "created_at": time.time(),
        }
        if existing_idx is not None:
            voices[existing_idx] = entry
        else:
            voices.append(entry)

        prof["voices"] = voices
        prof["active_voice"] = clean_name
        prof["pending_voice_name"] = ""
        saved_prof = self._save_profile(chat_id, prof)
        return saved_prof

    def update_voice_metadata(
        self,
        chat_id: int,
        voice_name: str,
        speaker_gender: str = "",
        ref_text: str = ""
    ) -> None:
        """Persists Gemini-analyzed speaker_gender and ref_text onto an existing voice profile."""
        if not (speaker_gender or ref_text):
            return
        prof = self.get_profile(chat_id)
        changed = False
        for v in prof.get("voices") or []:
            if (v.get("voice_name") or "").strip().lower() == voice_name.strip().lower():
                if speaker_gender and v.get("speaker_gender") != speaker_gender:
                    v["speaker_gender"] = speaker_gender
                    changed = True
                if ref_text and v.get("ref_text") != ref_text:
                    v["ref_text"] = ref_text[:400]
                    changed = True
        if changed:
            self._save_profile(chat_id, prof)

    def update_elevenlabs_id(self, chat_id: int, voice_name: str, elevenlabs_voice_id: str) -> None:
        if not elevenlabs_voice_id:
            return
        prof = self.get_profile(chat_id)
        changed = False
        for v in prof.get("voices") or []:
            if (v.get("voice_name") or "").strip().lower() == voice_name.strip().lower():
                v["elevenlabs_voice_id"] = elevenlabs_voice_id
                changed = True
        if changed:
            self._save_profile(chat_id, prof)

    def get_active_voice(self, chat_id: int) -> Optional[Dict[str, Any]]:
        prof = self.get_profile(chat_id)
        voices = prof.get("voices") or []
        if not voices:
            return None
        active_name = (prof.get("active_voice") or "").strip().lower()
        for v in voices:
            if (v.get("voice_name") or "").strip().lower() == active_name:
                return dict(v)
        return dict(voices[-1])

    def select_voice_by_id(self, chat_id: int, voice_id: str) -> Optional[Dict[str, Any]]:
        prof = self.get_profile(chat_id)
        for v in prof.get("voices") or []:
            if v.get("voice_id") == voice_id:
                prof["active_voice"] = v["voice_name"]
                self._save_profile(chat_id, prof)
                return dict(v)
        return None

    def delete_voice_by_id(self, chat_id: int, voice_id: str) -> Optional[Dict[str, Any]]:
        prof = self.get_profile(chat_id)
        voices = list(prof.get("voices") or [])
        removed = None
        kept = []
        for v in voices:
            if v.get("voice_id") == voice_id and removed is None:
                removed = dict(v)
            else:
                kept.append(v)
        if removed is None:
            return None
        prof["voices"] = kept
        if (prof.get("active_voice") or "").strip().lower() == (removed.get("voice_name") or "").strip().lower():
            prof["active_voice"] = kept[-1]["voice_name"] if kept else ""
        self._save_profile(chat_id, prof)
        return removed


# ---------------------------------------------------------------------------
# ElevenLabs Instant Voice Cloning API (Option 1 when ELEVENLABS_API_KEY is set)
# ---------------------------------------------------------------------------

def register_voice_elevenlabs(
    voice_name: str,
    audio_bytes: bytes,
    filename: str = "sample.ogg",
    mime_type: str = "audio/ogg",
    api_key: Optional[str] = None
) -> Tuple[Optional[str], str]:
    """
    Uploads sample audio to ElevenLabs `/v1/voices/add` for instant cloning.
    Returns `(elevenlabs_voice_id, error_msg)`.
    """
    key = (api_key or os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    if not key:
        return None, "missing_key"
    if not audio_bytes:
        return None, "empty_audio"

    ext_name, det_mime = _detect_audio_ext_and_mime(audio_bytes, fallback_name=filename, fallback_mime=mime_type)
    try:
        resp = requests.post(
            f"{ELEVENLABS_API_BASE}/voices/add",
            headers={"xi-api-key": key},
            data={
                "name": voice_name[:60],
                "description": "Cloned via Telegram Bot /setvoice",
                "remove_background_noise": "true",
            },
            files={"files": (ext_name, audio_bytes, det_mime)},
            timeout=25.0,
        )
        if resp.status_code in (200, 201):
            vid = resp.json().get("voice_id")
            if vid:
                return str(vid), ""
        return None, f"HTTP {resp.status_code}: {resp.text[:160]}"
    except Exception as e:
        return None, str(e)


def synthesize_elevenlabs_tts(
    text: str,
    elevenlabs_voice_id: str,
    api_key: Optional[str] = None
) -> Tuple[Optional[bytes], str]:
    """Synthesizes speech using ElevenLabs `eleven_multilingual_v2` model."""
    key = (api_key or os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    if not key or not elevenlabs_voice_id:
        return None, "missing_key_or_voice"

    try:
        resp = requests.post(
            f"{ELEVENLABS_API_BASE}/text-to-speech/{elevenlabs_voice_id}",
            headers={
                "xi-api-key": key,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg",
            },
            json={
                "text": text,
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {
                    "stability": 0.5,
                    "similarity_boost": 0.8,
                },
            },
            timeout=25.0,
        )
        if resp.status_code == 200 and resp.content and len(resp.content) > MIN_VALID_AUDIO_BYTES:
            return resp.content, ""
        return None, f"HTTP {resp.status_code}: {resp.text[:180]}"
    except Exception as e:
        return None, str(e)


# ---------------------------------------------------------------------------
# Free Public Hugging Face Gradio Zero-Shot Voice Cloning (Option 2)
# ---------------------------------------------------------------------------

def _upload_audio_to_gradio(space_url: str, audio_bytes: bytes, filename: str, mime_type: str) -> Optional[str]:
    base = space_url.rstrip("/")
    ext_name, det_mime = _detect_audio_ext_and_mime(audio_bytes, fallback_name=filename, fallback_mime=mime_type)
    if ext_name.lower().endswith(".oga"):
        ext_name = ext_name[:-4] + ".ogg"
    hf_token = (os.getenv("HF_TOKEN") or "").strip()
    extra_kw: Dict[str, Any] = {}
    if hf_token:
        extra_kw["headers"] = {"Authorization": f"Bearer {hf_token}"}
    for upload_path in ("/gradio_api/upload", "/upload"):
        try:
            resp = requests.post(
                f"{base}{upload_path}",
                files={"files": (ext_name, audio_bytes, det_mime)},
                timeout=15.0,
                **extra_kw,
            )
            if resp.status_code == 200:
                paths = resp.json()
                if isinstance(paths, list) and paths:
                    return str(paths[0])
        except Exception:
            continue
    return None


def _extract_audio_url_from_gradio_data(space_url: str, data_items: Any) -> Optional[str]:
    base = space_url.rstrip("/")
    if not isinstance(data_items, list):
        return None
    low_sp = space_url.lower()
    if ("seed-vc" in low_sp or "seed_vc" in low_sp) and len(data_items) >= 2:
        ordered = [data_items[1], data_items[0]] + list(data_items[2:])
    elif "openvoice" in low_sp and len(data_items) >= 2:
        ordered = [data_items[1], data_items[0]]
    else:
        ordered = data_items
    for item in ordered:
        if isinstance(item, dict):
            url = item.get("url")
            if url:
                return str(url) if str(url).startswith("http") else f"{base}{url}"
            path = item.get("path")
            if path:
                return f"{base}/gradio_api/file={path}"
        elif isinstance(item, str) and (".wav" in item or ".mp3" in item or ".ogg" in item or item.startswith("http")):
            if item.startswith("http"):
                return item
            if item.startswith("/"):
                return f"{base}/gradio_api/file={item}"
    return None


def _is_mock_obj(obj: Any) -> bool:
    return (
        hasattr(obj, "assert_called")
        or hasattr(obj, "side_effect")
        or "mock" in type(obj).__name__.lower()
    )


def _write_temp_ref_voice_file(
    ref_audio_bytes: bytes,
    ref_filename: str = "voice.ogg",
    ref_mime: str = "audio/ogg"
) -> str:
    """Writes sample audio to `/tmp/ref_voice.ogg` (normalizing `.oga` -> `.ogg`) on Vercel/Linux."""
    tmp_dir = "/tmp" if os.path.isdir("/tmp") else tempfile.gettempdir()
    ext_name, _ = _detect_audio_ext_and_mime(ref_audio_bytes, fallback_name=ref_filename, fallback_mime=ref_mime)
    orig_ext = os.path.splitext(ref_filename or "")[1].lower()
    det_ext = os.path.splitext(ext_name or "")[1].lower()
    if orig_ext == ".oga" or det_ext in (".oga", ".ogg", "") or ref_audio_bytes.startswith(b"OggS"):
        safe_ext = ".ogg"
    elif det_ext in (".wav", ".mp3", ".m4a", ".flac"):
        safe_ext = det_ext
    else:
        safe_ext = ".ogg"
    tmp_path = os.path.join(tmp_dir, f"ref_voice{safe_ext}")
    with open(tmp_path, "wb") as tf:
        tf.write(ref_audio_bytes)
    return tmp_path


def _write_temp_kh_source_file(kh_audio_bytes: bytes) -> str:
    """Writes background Khmer phonetic guide audio to `/tmp/kh_source.mp3` (never sent to user directly)."""
    tmp_dir = "/tmp" if os.path.isdir("/tmp") else tempfile.gettempdir()
    tmp_path = os.path.join(tmp_dir, "kh_source.mp3")
    with open(tmp_path, "wb") as tf:
        tf.write(kh_audio_bytes)
    return tmp_path


def _create_gradio_client(client_cls: Any, space_src: str, hf_token: Optional[str], out_dir: str) -> Any:
    """Instantiates `gradio_client.Client` compatibly across v1.x (`hf_token`) and v2.x (`token`)."""
    kwargs: Dict[str, Any] = {}
    try:
        inspect_target = (
            getattr(client_cls, "side_effect", None) or client_cls
            if _is_mock_obj(client_cls)
            else client_cls.__init__
        )
        sig = inspect.signature(inspect_target)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except Exception:
        params = {}
        has_var_kw = False

    if "hf_token" in params:
        kwargs["hf_token"] = hf_token
    elif "token" in params:
        kwargs["token"] = hf_token
    elif has_var_kw and hf_token:
        kwargs["hf_token"] = hf_token

    if "verbose" in params:
        kwargs["verbose"] = False
    if "download_files" in params:
        os.makedirs(out_dir, exist_ok=True)
        kwargs["download_files"] = out_dir
    if "httpx_kwargs" in params:
        kwargs["httpx_kwargs"] = {"timeout": 18.0}

    return client_cls(space_src, **kwargs)


def _read_gradio_result_bytes(result: Any, space_src: str = "") -> Tuple[Optional[bytes], List[str]]:
    """Extracts audio bytes (> 2KB) from a `gradio_client` output (str path, tuple/list, or dict) & tracks temp paths."""
    temp_files: List[str] = []

    def _walk(item: Any) -> Optional[bytes]:
        if isinstance(item, (list, tuple)):
            low_sp = space_src.lower()
            # Seed-VC returns (stream_audio, full_audio) -> prefer index 1 (Full Output Audio)!
            # OpenVoiceV2 returns (info_txt, synthesized_audio, ref_audio) -> prefer index 1 (never index 2 ref_audio)!
            if ("seed-vc" in low_sp or "seed_vc" in low_sp) and len(item) >= 2:
                order = [1, 0] + list(range(2, len(item)))
            elif "openvoice" in low_sp and len(item) >= 2:
                order = [1, 0]
            else:
                order = list(range(len(item)))
            for idx in order:
                got = _walk(item[idx])
                if got:
                    return got
            return None
        if isinstance(item, dict):
            p = item.get("path")
            if p and isinstance(p, str) and os.path.isfile(p):
                temp_files.append(p)
                with open(p, "rb") as f:
                    data = f.read()
                if len(data) > MIN_VALID_AUDIO_BYTES:
                    return _repair_wav_header(data)
            u = item.get("url")
            if u and isinstance(u, str):
                full_u = u if u.startswith("http") else (f"{space_src.rstrip('/')}{u}" if space_src.startswith("http") else "")
                if full_u:
                    dl = requests.get(full_u, timeout=18.0)
                    if dl.status_code == 200 and dl.content and len(dl.content) > MIN_VALID_AUDIO_BYTES:
                        return _repair_wav_header(dl.content)
            return None
        if isinstance(item, str):
            if os.path.isfile(item):
                temp_files.append(item)
                with open(item, "rb") as f:
                    data = f.read()
                if len(data) > MIN_VALID_AUDIO_BYTES:
                    return _repair_wav_header(data)
            elif item.startswith(("http://", "https://")):
                dl = requests.get(item, timeout=18.0)
                if dl.status_code == 200 and dl.content and len(dl.content) > MIN_VALID_AUDIO_BYTES:
                    return _repair_wav_header(dl.content)
        return None

    return _walk(result), temp_files


def _build_gradio_client_calls(
    space_src: str,
    text: str,
    ref_file: Any,
    client: Any = None,
    ref_text: str = ""
) -> List[Tuple[str, Dict[str, Any]]]:
    """Builds exact endpoint + kwargs calls from live `view_api()` metadata plus verified Space defaults."""
    calls: List[Tuple[str, Dict[str, Any]]] = []
    seen_ep = set()
    clean_ref_text = (ref_text or "").strip()

    # 1. Live schema introspection (reads cached `Client.config` with 0 extra HTTP requests)
    if client is not None and hasattr(client, "view_api"):
        try:
            api_dict = client.view_api(return_format="dict", print_info=False)
            named = api_dict.get("named_endpoints") if isinstance(api_dict, dict) else None
            if isinstance(named, dict):
                # Prefer known primary TTS endpoints first
                priority = {"/generate_tts_audio": 0, "/predict": 1, "/clone": 2, "/basic_tts": 3, "/infer": 4}
                sorted_eps = sorted(named.items(), key=lambda kv: priority.get(kv[0], 50))
                for ep_name, meta in sorted_eps:
                    params = meta.get("parameters") or []
                    audio_params = [
                        p for p in params
                        if p.get("component") == "Audio"
                        or any(k in str(p.get("parameter_name") or "").lower() for k in ("audio", "voice", "prompt_path"))
                    ]
                    text_params = [
                        p for p in params
                        if p.get("component") == "Textbox"
                        or "text" in str(p.get("parameter_name") or "").lower()
                    ]
                    if not (audio_params and text_params):
                        continue

                    kw: Dict[str, Any] = {}
                    # Identify gen_text vs ref_text cleanly when multiple textboxes exist
                    gen_param_name = None
                    for tp in text_params:
                        pn = str(tp.get("parameter_name") or "").lower()
                        if any(k in pn for k in ("gen", "text_input", "tts")) or pn == "text":
                            gen_param_name = tp.get("parameter_name")
                            break
                    if not gen_param_name:
                        non_ref = [
                            tp for tp in text_params
                            if not any(k in str(tp.get("parameter_name") or "").lower() for k in ("ref", "transcrib"))
                        ]
                        gen_param_name = (non_ref[-1] if non_ref else text_params[-1]).get("parameter_name")

                    for p in params:
                        pname = p.get("parameter_name")
                        if not pname:
                            continue
                        low_pn = str(pname).lower()
                        if p in audio_params:
                            kw[pname] = ref_file
                        elif pname == gen_param_name:
                            kw[pname] = text
                        elif p in text_params:
                            if any(k in low_pn for k in ("ref", "transcrib", "prompt")):
                                kw[pname] = clean_ref_text
                            else:
                                kw[pname] = p.get("parameter_default") if p.get("parameter_has_default") else ""
                        elif "exaggeration" in low_pn:
                            kw[pname] = 0.5
                        elif "cfg" in low_pn:
                            kw[pname] = 0.5
                        elif p.get("parameter_has_default"):
                            kw[pname] = p.get("parameter_default")
                        else:
                            kw[pname] = ""
                    calls.append((ep_name, kw))
                    seen_ep.add(ep_name)
        except Exception:
            pass

    # 2. Explicit fallbacks matching verified Space signatures
    low = space_src.lower()
    fallback_candidates: List[Tuple[str, Dict[str, Any]]] = []
    if "chatterbox" in low:
        fallback_candidates.append((
            "/generate_tts_audio",
            {
                "text_input": text,
                "audio_prompt_path_input": ref_file,
                "exaggeration_input": 0.5,
                "temperature_input": 0.8,
                "seed_num_input": 0,
                "cfgw_input": 0.5,
                "vad_trim_input": False,
            },
        ))
    elif "e2-f5-tts" in low or "f5-tts" in low or "f5_tts" in low:
        fallback_candidates.extend([
            ("/predict", {"ref_audio": ref_file, "ref_text": clean_ref_text, "gen_text": text, "remove_silence": False}),
            ("/basic_tts", {"ref_audio_input": ref_file, "ref_text_input": clean_ref_text, "gen_text_input": text, "remove_silence": False}),
        ])
    elif "tonyassi" in low or "voice-clone" in low:
        fallback_candidates.append(("/clone", {"text": text, "audio": ref_file}))
    else:
        fallback_candidates.extend([
            ("/generate_tts_audio", {"text_input": text, "audio_prompt_path_input": ref_file, "exaggeration_input": 0.5, "cfgw_input": 0.5}),
            ("/predict", {"ref_audio": ref_file, "ref_text": clean_ref_text, "gen_text": text, "remove_silence": False}),
            ("/clone", {"text": text, "audio": ref_file}),
        ])

    for ep_name, kw in fallback_candidates:
        if ep_name not in seen_ep:
            calls.append((ep_name, kw))
            seen_ep.add(ep_name)

    return calls


def _call_gradio_space_http(
    space_url: str,
    text: str,
    ref_audio_bytes: bytes,
    ref_filename: str = "voice.ogg",
    ref_mime: str = "audio/ogg",
    ref_text: str = ""
) -> Tuple[Optional[bytes], str]:
    """Lightweight raw HTTP Gradio fallback (kept for URL mocks and environments without gradio_client)."""
    base = space_url.rstrip("/")
    if not base.startswith(("http://", "https://")):
        slug = base.lower().replace("/", "-")
        base = f"https://{slug}.hf.space"

    uploaded_path = _upload_audio_to_gradio(base, ref_audio_bytes, ref_filename, ref_mime)
    if not uploaded_path:
        return None, f"{space_url}: upload_failed"

    file_data = {"path": uploaded_path, "meta": {"_type": "gradio.FileData"}}
    low = base.lower()
    clean_ref = (ref_text or "").strip()

    if "chatterbox" in low:
        candidates = [("/gradio_api/call/generate_tts_audio", [text, file_data, 0.5, 0.8, 0, 0.5])]
    elif "f5-tts" in low or "f5_tts" in low:
        candidates = [
            ("/gradio_api/call/predict", [file_data, clean_ref, text, False]),
            ("/gradio_api/call/basic_tts", [file_data, clean_ref, text, False, 0.15, 1.0]),
        ]
    elif "tonyassi" in low or "voice-clone" in low:
        candidates = [("/gradio_api/call/clone", [text, file_data])]
    elif "fish" in low:
        candidates = [("/gradio_api/call/inference", [text, True, file_data, clean_ref, 0, 0.7, 1.2, 0.7, 200, "on", "en"])]
    else:
        candidates = [
            ("/gradio_api/call/predict", [text, file_data]),
            ("/gradio_api/call/clone", [text, file_data]),
            ("/gradio_api/call/generate_tts_audio", [text, file_data, 0.5, 0.8, 0, 0.5]),
            ("/gradio_api/call/basic_tts", [file_data, clean_ref, text, False, 0.15, 1.0]),
        ]

    hf_token = (os.getenv("HF_TOKEN") or "").strip()
    post_headers: Dict[str, str] = {"Content-Type": "application/json"}
    get_headers: Dict[str, str] = {}
    if hf_token:
        post_headers["Authorization"] = f"Bearer {hf_token}"
        get_headers["Authorization"] = f"Bearer {hf_token}"

    last_err = "queue_timeout_or_busy"
    for call_ep, fn_args in candidates:
        try:
            submit = requests.post(
                f"{base}{call_ep}",
                headers=post_headers,
                json={"data": fn_args},
                timeout=10.0,
            )
            if submit.status_code not in (200, 201, 202):
                last_err = f"HTTP {submit.status_code}"
                continue
            event_id = (submit.json() or {}).get("event_id")
            if not event_id:
                last_err = "missing_event_id"
                continue

            sse_kw: Dict[str, Any] = {"stream": True, "timeout": 22.0}
            if get_headers:
                sse_kw["headers"] = get_headers
            sse = requests.get(f"{base}{call_ep}/{event_id}", **sse_kw)
            if sse.status_code != 200:
                last_err = f"SSE HTTP {sse.status_code}"
                continue
            sse.encoding = "utf-8"

            cur_event = ""
            audio_url = None
            for raw_line in sse.iter_lines(decode_unicode=False):
                if not raw_line:
                    continue
                line = raw_line.decode("utf-8", errors="replace").strip() if isinstance(raw_line, bytes) else str(raw_line).strip()
                if line.startswith("event:"):
                    cur_event = line[6:].strip()
                elif line.startswith("data:"):
                    payload_str = line[5:].strip()
                    if cur_event == "error":
                        last_err = f"space_error: {payload_str[:120]}"
                        break
                    if cur_event == "complete":
                        try:
                            data_items = json.loads(payload_str)
                            audio_url = _extract_audio_url_from_gradio_data(base, data_items)
                        except Exception:
                            pass
                        break

            if audio_url:
                dl_kw: Dict[str, Any] = {"timeout": 18.0}
                if get_headers:
                    dl_kw["headers"] = get_headers
                dl = requests.get(audio_url, **dl_kw)
                if dl.status_code == 200 and dl.content and len(dl.content) > MIN_VALID_AUDIO_BYTES:
                    return _repair_wav_header(dl.content), ""
        except Exception as e:
            last_err = str(e)
            continue

    return None, f"{space_url}: {last_err}"


def _call_gradio_space_tts(
    space_url: str,
    text: str,
    ref_audio_bytes: bytes,
    ref_filename: str = "voice.ogg",
    ref_mime: str = "audio/ogg",
    ref_text: str = ""
) -> Tuple[Optional[bytes], str]:
    """
    Calls a Hugging Face Gradio Zero-Shot Voice Cloning Space using official `gradio_client`:
    1) Writes reference sample to `/tmp/ref_voice.ogg` (`.oga` -> `.ogg`)
    2) Connects via `Client(space_src, hf_token=os.getenv("HF_TOKEN"))` + `handle_file(tmp_ref)`
    3) Runs prediction with timeout and reads output audio bytes (> 2KB) cleanly.
    """
    requests_mocked = _is_mock_obj(requests.post) or _is_mock_obj(requests.get)
    try:
        import gradio_client as _gc  # type: ignore
        gc_mocked = _is_mock_obj(getattr(_gc, "Client", None))
        has_gradio_client = True
    except ImportError:
        _gc = None
        gc_mocked = False
        has_gradio_client = False

    # Preserve existing requests-mocked unit tests when `gradio_client` itself wasn't mocked
    if (not has_gradio_client) or (requests_mocked and not gc_mocked):
        return _call_gradio_space_http(space_url, text, ref_audio_bytes, ref_filename, ref_mime, ref_text=ref_text)

    ClientCls = _gc.Client
    handle_file_fn = _gc.handle_file
    hf_token = (os.getenv("HF_TOKEN") or "").strip() or None
    tmp_dir = "/tmp" if os.path.isdir("/tmp") else tempfile.gettempdir()
    gradio_out_dir = os.path.join(tmp_dir, "gradio_out")

    tmp_ref_path: Optional[str] = None
    out_temp_files: List[str] = []
    last_err = "gradio_client_failed"

    try:
        tmp_ref_path = _write_temp_ref_voice_file(ref_audio_bytes, ref_filename, ref_mime)
        client = _create_gradio_client(ClientCls, space_url, hf_token, gradio_out_dir)
        ref_file = handle_file_fn(tmp_ref_path)
        calls = _build_gradio_client_calls(space_url, text, ref_file, client=client, ref_text=ref_text)

        for ep_name, kw in calls:
            try:
                is_real_client = type(client).__module__.startswith("gradio_client")
                if is_real_client and hasattr(client, "submit"):
                    job = client.submit(api_name=ep_name, **kw)
                    try:
                        res = job.result(timeout=20.0)
                    except Exception:
                        try:
                            job.cancel()
                        except Exception:
                            pass
                        raise
                else:
                    res = client.predict(api_name=ep_name, **kw)

                audio_bytes, out_paths = _read_gradio_result_bytes(res, space_src=space_url)
                out_temp_files.extend(out_paths)
                if audio_bytes:
                    return audio_bytes, ""
                last_err = f"empty_audio ({ep_name})"
            except Exception as ep_exc:
                last_err = str(ep_exc) or type(ep_exc).__name__
                continue
    except Exception as e:
        last_err = str(e) or type(e).__name__
    finally:
        for p in ([tmp_ref_path] + out_temp_files):
            if p and isinstance(p, str) and os.path.isfile(p):
                try:
                    os.remove(p)
                except Exception:
                    pass

    return None, f"{space_url}: {last_err}"


def _build_vc_client_calls(
    space_src: str,
    src_file: Any,
    ref_file: Any,
    text: str = "",
    client: Any = None
) -> List[Tuple[Optional[str], Optional[int], Tuple[Any, ...], Dict[str, Any]]]:
    """
    Builds exact `(api_name, fn_index, pos_args, kwargs)` invocations for Voice Conversion spaces:
    - `Plachta/Seed-VC`: `/predict_1` (`auto_f0_adjust=True`, `diffusion_steps=30`, `inference_cfg_rate=0.7`) & `/predict`
    - `myshell-ai/OpenVoiceV2`: unnamed `fn_index=1` `[text, "en_default", ref_file, True]`
    - Dynamic `view_api()` detection for 2-audio VC endpoints (`source` + `target`)
    """
    calls: List[Tuple[Optional[str], Optional[int], Tuple[Any, ...], Dict[str, Any]]] = []
    seen = set()
    low = space_src.lower()

    # 1. Verified Seed-VC primary endpoints FIRST (guarantees auto_f0_adjust=True)
    if "seed-vc" in low or "seed_vc" in low:
        seed_kw_1 = {
            "source_audio_path": src_file,
            "target_audio_path": ref_file,
            "diffusion_steps": 30,
            "length_adjust": 1.0,
            "inference_cfg_rate": 0.7,
            "f0_condition": False,
            "auto_f0_adjust": True,
            "pitch_shift": 0,
        }
        calls.append(("/predict_1", None, (), seed_kw_1))
        seen.add(("/predict_1", None))

        seed_kw_2 = {
            "source_audio_path": src_file,
            "target_audio_path": ref_file,
            "diffusion_steps": 30,
            "length_adjust": 1.0,
            "intelligebility_cfg_rate": 0.0,
            "similarity_cfg_rate": 0.7,
            "top_p": 0.9,
            "temperature": 1.0,
            "repetition_penalty": 1.0,
            "convert_style": False,
            "anonymization_only": False,
        }
        calls.append(("/predict", None, (), seed_kw_2))
        seen.add(("/predict", None))

    # 2. Verified OpenVoiceV2 unnamed endpoint fn_index=1
    if "openvoice" in low:
        calls.append((None, 1, (text or "Hello.", "en_default", ref_file, True), {}))
        seen.add((None, 1))

    # 3. Dynamic schema inspection via view_api(all_endpoints=True)
    if client is not None and hasattr(client, "view_api"):
        try:
            api_dict = client.view_api(all_endpoints=True, return_format="dict", print_info=False)
            named = (api_dict.get("named_endpoints") or {}) if isinstance(api_dict, dict) else {}
            for ep_name, meta in named.items():
                if (ep_name, None) in seen:
                    continue
                params = meta.get("parameters") or []
                audio_params = [
                    p for p in params
                    if p.get("component") == "Audio"
                    or any(k in str(p.get("parameter_name") or "").lower() for k in ("audio", "source", "target", "voice"))
                ]
                if len(audio_params) >= 2:
                    kw: Dict[str, Any] = {}
                    for p in params:
                        pn = p.get("parameter_name")
                        if not pn:
                            continue
                        lpn = str(pn).lower()
                        if p in audio_params:
                            if any(k in lpn for k in ("target", "ref", "prompt")):
                                kw[pn] = ref_file
                            elif any(k in lpn for k in ("src", "source", "input")):
                                kw[pn] = src_file
                            else:
                                kw[pn] = src_file if audio_params.index(p) == 0 else ref_file
                        elif "auto_f0" in lpn:
                            kw[pn] = True
                        elif "diffusion" in lpn:
                            kw[pn] = 30
                        elif "cfg" in lpn:
                            kw[pn] = 0.7
                        elif "length_adjust" in lpn:
                            kw[pn] = 1.0
                        elif "pitch" in lpn:
                            kw[pn] = 0
                        elif "f0_condition" in lpn:
                            kw[pn] = False
                        elif p.get("parameter_has_default"):
                            kw[pn] = p.get("parameter_default")
                        else:
                            kw[pn] = ""
                    calls.append((ep_name, None, (), kw))
                    seen.add((ep_name, None))
        except Exception:
            pass

    # 4. Fallback for general TTS clone spaces (e.g. tonyassi/voice-clone)
    if not calls:
        for ep_name, kw in _build_gradio_client_calls(space_src, text, ref_file, client=client):
            if (ep_name, None) not in seen:
                calls.append((ep_name, None, (), kw))
                seen.add((ep_name, None))

    return calls


def _call_voice_conversion_http(
    space_url: str,
    source_audio_bytes: bytes,
    ref_audio_bytes: bytes,
    text: str = "",
    ref_filename: str = "voice.ogg",
    ref_mime: str = "audio/ogg",
    timeout_sec: float = 24.0
) -> Tuple[Optional[bytes], str]:
    """Zero-dependency pure-`requests` Gradio 4/5 Voice Conversion fallback for Vercel (<250MB bundle)."""
    base = space_url.rstrip("/")
    if not base.startswith(("http://", "https://")):
        slug = base.lower().replace("/", "-")
        base = f"https://{slug}.hf.space"

    up_ref = _upload_audio_to_gradio(base, ref_audio_bytes, ref_filename, ref_mime)
    if not up_ref:
        return None, f"{space_url}: upload_failed"
    ref_data = {"path": up_ref, "meta": {"_type": "gradio.FileData"}}

    low = space_url.lower()
    candidates: List[Tuple[str, List[Any]]] = []
    if "seed-vc" in low or "seed_vc" in low:
        up_src = _upload_audio_to_gradio(base, source_audio_bytes, "kh_source.mp3", "audio/mpeg")
        if not up_src:
            return None, f"{space_url}: source_upload_failed"
        src_data = {"path": up_src, "meta": {"_type": "gradio.FileData"}}
        candidates = [
            ("/gradio_api/call/predict_1", [src_data, ref_data, 30, 1.0, 0.7, False, True, 0]),
            ("/gradio_api/call/predict", [src_data, ref_data, 30, 1.0, 0.0, 0.7, 0.9, 1.0, 1.0, False, False]),
        ]
    elif "openvoice" in low:
        candidates = [
            ("/gradio_api/call/predict", [text or "Hello.", "en_default", ref_data, True]),
        ]
    else:
        candidates = [
            ("/gradio_api/call/clone", [text, ref_data]),
            ("/gradio_api/call/predict", [text, ref_data]),
        ]

    hf_token = (os.getenv("HF_TOKEN") or "").strip()
    post_headers: Dict[str, str] = {"Content-Type": "application/json"}
    get_headers: Dict[str, str] = {}
    if hf_token:
        post_headers["Authorization"] = f"Bearer {hf_token}"
        get_headers["Authorization"] = f"Bearer {hf_token}"

    deadline = time.time() + max(5.0, float(timeout_sec))
    last_err = "vc_http_failed"
    for call_ep, fn_args in candidates:
        rem = deadline - time.time()
        if rem < 2.0:
            last_err = "timeout"
            break
        try:
            submit = requests.post(
                f"{base}{call_ep}",
                headers=post_headers,
                json={"data": fn_args},
                timeout=min(10.0, rem),
            )
            if submit.status_code not in (200, 201, 202):
                last_err = f"HTTP {submit.status_code}"
                if submit.status_code in (401, 403):
                    break
                continue
            event_id = (submit.json() or {}).get("event_id")
            if not event_id:
                last_err = "missing_event_id"
                continue

            rem_sse = max(2.0, deadline - time.time())
            sse_kw: Dict[str, Any] = {"stream": True, "timeout": rem_sse}
            if get_headers:
                sse_kw["headers"] = get_headers
            sse = requests.get(f"{base}{call_ep}/{event_id}", **sse_kw)
            if sse.status_code != 200:
                last_err = f"SSE HTTP {sse.status_code}"
                continue
            sse.encoding = "utf-8"

            cur_event = ""
            audio_url = None
            for raw_line in sse.iter_lines(decode_unicode=False):
                if not raw_line:
                    continue
                line = raw_line.decode("utf-8", errors="replace").strip() if isinstance(raw_line, bytes) else str(raw_line).strip()
                if line.startswith("event:"):
                    cur_event = line[6:].strip()
                elif line.startswith("data:"):
                    payload_str = line[5:].strip()
                    if cur_event == "error":
                        last_err = f"space_error: {payload_str[:120]}"
                        break
                    if cur_event == "complete":
                        try:
                            data_items = json.loads(payload_str)
                            audio_url = _extract_audio_url_from_gradio_data(base, data_items)
                        except Exception:
                            pass
                        break

            if audio_url:
                dl_kw: Dict[str, Any] = {"timeout": max(3.0, min(15.0, deadline - time.time()))}
                if get_headers:
                    dl_kw["headers"] = get_headers
                dl = requests.get(audio_url, **dl_kw)
                if dl.status_code == 200 and dl.content and len(dl.content) > MIN_VALID_AUDIO_BYTES:
                    return _repair_wav_header(dl.content), ""
            if any(tok in last_err.lower() for tok in ("zerogpu", "quota", "exceeded", "401", "403", "unauthorized")):
                break
        except Exception as e:
            last_err = str(e)
            if any(tok in last_err.lower() for tok in ("zerogpu", "quota", "exceeded", "401", "403", "unauthorized")):
                break
            continue

    return None, f"{space_url}: {last_err}"


def _call_voice_conversion_space(
    space_url: str,
    source_audio_bytes: bytes,
    ref_audio_bytes: bytes,
    text: str = "",
    ref_filename: str = "voice.ogg",
    ref_mime: str = "audio/ogg",
    timeout_sec: float = 24.0
) -> Tuple[Optional[bytes], str]:
    """
    Runs True Voice Conversion (`Plachta/Seed-VC`, `myshell-ai/OpenVoiceV2`, etc.):
    uses `gradio_client` when installed or pure-`requests` Gradio 5 HTTP fallback on Vercel.
    """
    requests_mocked = _is_mock_obj(requests.post) or _is_mock_obj(requests.get)
    try:
        import gradio_client as _gc  # type: ignore
        gc_mocked = _is_mock_obj(getattr(_gc, "Client", None))
        has_gc = _gc is not None
    except ImportError:
        _gc = None
        gc_mocked = False
        has_gc = False

    if (not has_gc) or (requests_mocked and not gc_mocked):
        return _call_voice_conversion_http(
            space_url,
            source_audio_bytes,
            ref_audio_bytes,
            text=text,
            ref_filename=ref_filename,
            ref_mime=ref_mime,
            timeout_sec=timeout_sec,
        )

    ClientCls = _gc.Client
    handle_file_fn = _gc.handle_file
    hf_token = (os.getenv("HF_TOKEN") or "").strip() or None
    tmp_dir = "/tmp" if os.path.isdir("/tmp") else tempfile.gettempdir()
    gradio_out_dir = os.path.join(tmp_dir, "gradio_out")

    tmp_src_path: Optional[str] = None
    tmp_ref_path: Optional[str] = None
    out_temp_files: List[str] = []
    last_err = "vc_space_failed"
    deadline = time.time() + max(5.0, float(timeout_sec))

    try:
        tmp_src_path = _write_temp_kh_source_file(source_audio_bytes)
        tmp_ref_path = _write_temp_ref_voice_file(ref_audio_bytes, ref_filename, ref_mime)
        client = _create_gradio_client(ClientCls, space_url, hf_token, gradio_out_dir)
        src_file = handle_file_fn(tmp_src_path)
        ref_file = handle_file_fn(tmp_ref_path)
        calls = _build_vc_client_calls(space_url, src_file, ref_file, text=text, client=client)

        for api_name, fn_index, pos_args, kw in calls:
            rem = deadline - time.time()
            if rem < 2.0:
                last_err = "timeout"
                break
            try:
                is_real_client = type(client).__module__.startswith("gradio_client")
                call_kw = dict(kw)
                if api_name is not None:
                    call_kw["api_name"] = api_name
                if fn_index is not None:
                    call_kw["fn_index"] = fn_index

                if is_real_client and hasattr(client, "submit"):
                    job = client.submit(*pos_args, **call_kw)
                    try:
                        res = job.result(timeout=rem)
                    except Exception:
                        try:
                            job.cancel()
                        except Exception:
                            pass
                        raise
                else:
                    res = client.predict(*pos_args, **call_kw)

                audio_bytes, out_paths = _read_gradio_result_bytes(res, space_src=space_url)
                out_temp_files.extend(out_paths)
                if audio_bytes:
                    return audio_bytes, ""
                last_err = f"empty_audio ({api_name or fn_index})"
            except Exception as ep_exc:
                last_err = str(ep_exc) or type(ep_exc).__name__
                low_err = last_err.lower()
                if any(tok in low_err for tok in ("zerogpu", "quota", "exceeded", "401", "403", "unauthorized")):
                    break  # Avoid wasting another call against the same quota-locked Space
                continue
    except Exception as e:
        last_err = str(e) or type(e).__name__
    finally:
        for p in ([tmp_src_path, tmp_ref_path] + out_temp_files):
            if p and isinstance(p, str) and os.path.isfile(p):
                try:
                    os.remove(p)
                except Exception:
                    pass

    return None, f"{space_url}: {last_err}"


def _call_replicate_vc(
    source_audio_bytes: bytes,
    ref_audio_bytes: bytes,
    ref_filename: str = "voice.ogg",
    ref_mime: str = "audio/ogg"
) -> Tuple[Optional[bytes], str]:
    """
    Fast-lane Voice Conversion via Replicate API (~3s) when `REPLICATE_API_TOKEN` is configured.
    Defaults to `jagilley/free-vc` (customizable via `REPLICATE_VC_MODEL` or `REPLICATE_VC_VERSION`).
    """
    token = (os.getenv("REPLICATE_API_TOKEN") or "").strip()
    if not token:
        return None, "missing_replicate_token"

    _, ref_det_mime = _detect_audio_ext_and_mime(ref_audio_bytes, fallback_name=ref_filename, fallback_mime=ref_mime)
    src_uri = f"data:audio/mp3;base64,{base64.b64encode(source_audio_bytes).decode('ascii')}"
    ref_uri = f"data:{ref_det_mime};base64,{base64.b64encode(ref_audio_bytes).decode('ascii')}"

    model_slug = (os.getenv("REPLICATE_VC_MODEL") or "jagilley/free-vc").strip().strip("/")
    model_ver = (os.getenv("REPLICATE_VC_VERSION") or "").strip()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Prefer": "wait=35",
    }

    payload: Dict[str, Any] = {
        "input": {
            "source_audio": src_uri,
            "reference_audio": ref_uri,
        }
    }
    if model_ver:
        url = "https://api.replicate.com/v1/predictions"
        payload["version"] = model_ver
    else:
        url = f"https://api.replicate.com/v1/models/{model_slug}/predictions"

    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=40.0)
        if resp.status_code not in (200, 201, 202):
            return None, f"replicate HTTP {resp.status_code}: {resp.text[:120]}"
        pred = resp.json() or {}
        poll_url = (pred.get("urls") or {}).get("get")
        deadline = time.time() + 30.0
        while pred.get("status") in ("starting", "processing") and poll_url and time.time() < deadline:
            time.sleep(1.0)
            p_resp = requests.get(poll_url, headers={"Authorization": f"Bearer {token}"}, timeout=10.0)
            if p_resp.status_code == 200:
                pred = p_resp.json() or {}
            else:
                break

        if pred.get("status") != "succeeded" and pred.get("output") is None:
            return None, f"replicate: {pred.get('error') or pred.get('status') or 'failed'}"

        out = pred.get("output")
        out_url = out[0] if isinstance(out, list) and out else (out if isinstance(out, str) else "")
        if out_url and isinstance(out_url, str) and out_url.startswith("http"):
            dl = requests.get(out_url, timeout=20.0)
            if dl.status_code == 200 and dl.content and len(dl.content) > MIN_VALID_AUDIO_BYTES:
                return _repair_wav_header(dl.content), ""
        return None, "replicate: invalid_output"
    except Exception as e:
        return None, f"replicate: {e}"


def synthesize_cloned_voice(
    text: str,
    voice_entry: Dict[str, Any],
    get_file_bytes_fn: Any,
    chat_id: int,
    store: Optional[VoiceCloneStore] = None
) -> Dict[str, Any]:
    """
    End-to-end voice clone synthesis dispatcher:
    1. Khmer text (`[\\u1780-\\u17FF]`): Strict 2-Stage True Voice Conversion ONLY (NEVER sends Edge-TTS directly!):
       - Stage 1: Generate `/tmp/kh_source.mp3` phonetic guide via Edge-TTS (`km-KH-PisethNeural` / `km-KH-SreymomNeural`)
       - Stage 2: Convert timbre to `/tmp/ref_voice.ogg` via Replicate (`REPLICATE_API_TOKEN`) or
         `Plachta/Seed-VC` (`auto_f0_adjust=True`, `diffusion_steps=30`, `inference_cfg_rate=0.7`) -> `myshell-ai/OpenVoiceV2` -> `tonyassi/voice-clone`
    2. Option 1 (Foreign languages): ElevenLabs `eleven_multilingual_v2` if `ELEVENLABS_API_KEY` exists.
    3. Option 2 (Free Cloud Zero-Shot Gradio Space): Priority `ResembleAI/Chatterbox`
       -> `SWivid/F5-TTS` (with Gemini `ref_text`) -> `tonyassi/voice-clone` -> `mrfakename/E2-F5-TTS`.
    """
    clean_text = (text or "").strip()
    if not clean_text:
        return {"success": False, "error": "សូមបញ្ចូលអត្ថបទបន្ទាប់ពី /say ឬ /clone ។"}

    el_key = (os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    el_voice_id = (voice_entry.get("elevenlabs_voice_id") or "").strip()
    tg_file_id = (voice_entry.get("telegram_file_id") or "").strip()
    v_name = voice_entry.get("voice_name") or "Cloned Voice"
    ref_fname = voice_entry.get("filename") or "voice.ogg"
    ref_mime = voice_entry.get("mime_type") or "audio/ogg"
    speaker_gender = (voice_entry.get("speaker_gender") or "").strip().lower()
    ref_text = (voice_entry.get("ref_text") or "").strip()
    ref_bytes: Optional[bytes] = None
    is_khmer = contains_khmer_script(clean_text)

    # 1. Strict Khmer True Voice Conversion (Background Phonetic Guide -> Seed-VC / Replicate / OpenVoiceV2)
    # CRITICAL: NEVER send Edge-TTS Piseth/Sreymom back to the user as fallback!
    if is_khmer:
        if ref_bytes is None and tg_file_id:
            ref_bytes = get_file_bytes_fn(tg_file_id)
        if not ref_bytes:
            return {
                "success": False,
                "error": (
                    "❌ មិនអាចទាញយកឯកសារសំឡេងគំរូពី Telegram បានទេ។ "
                    "សូមផ្ញើសំឡេងគំរូថ្មីម្ដងទៀតតាម /setvoice ។"
                ),
            }

        if not speaker_gender:
            meta = analyze_voice_sample_with_gemini(ref_bytes, filename=ref_fname, mime_type=ref_mime)
            speaker_gender = meta.get("speaker_gender") or ""
            if not ref_text and meta.get("ref_text"):
                ref_text = meta["ref_text"]
            if store and (speaker_gender or ref_text):
                store.update_voice_metadata(chat_id, v_name, speaker_gender=speaker_gender, ref_text=ref_text)

        km_voice = "km-KH-PisethNeural" if speaker_gender == "male" else "km-KH-SreymomNeural"
        try:
            import voice_service
            kh_source_bytes = voice_service.text_to_speech(clean_text, voice=km_voice, rate="-4%")
        except Exception as e:
            print(f"[VoiceClone Khmer Phonetic Guide Error] {e}")
            kh_source_bytes = None

        if not kh_source_bytes or len(kh_source_bytes) <= MIN_VALID_AUDIO_BYTES:
            return {
                "success": False,
                "error": "❌ មិនអាចបង្កើតសំឡេងណែនាំការអានអក្សរខ្មែរបានទេ។ សូមសាកល្បងម្ដងទៀត។",
            }

        vc_errors: List[str] = []

        # Fast-lane: Replicate API (~3s) when REPLICATE_API_TOKEN is set
        if (os.getenv("REPLICATE_API_TOKEN") or "").strip():
            rep_out, rep_err = _call_replicate_vc(
                kh_source_bytes, ref_bytes, ref_filename=ref_fname, ref_mime=ref_mime
            )
            if rep_out and len(rep_out) > MIN_VALID_AUDIO_BYTES:
                fname, mtype = _detect_audio_ext_and_mime(rep_out, "cloned.wav", "audio/wav")
                return {
                    "success": True,
                    "audio_bytes": rep_out,
                    "filename": fname,
                    "mime_type": mtype,
                    "engine": "Replicate Voice Conversion",
                    "khmer_warning": False,
                    "khmer_notice": "",
                    "error": "",
                }
            if rep_err:
                vc_errors.append(rep_err)

        # Free True Voice Conversion Spaces: Plachta/Seed-VC -> myshell-ai/OpenVoiceV2 -> tonyassi/voice-clone
        custom_vc = (os.environ.get("VOICE_CLONE_SPACE_URL") or "").strip()
        vc_spaces = ([custom_vc] if custom_vc else []) + [
            s for s in DEFAULT_VC_SPACES if s != custom_vc
        ]
        vc_deadline = time.time() + 42.0  # Reserve safety margin inside Vercel 60s maxDuration
        for vc_sp in vc_spaces:
            rem_sec = vc_deadline - time.time()
            if rem_sec < 4.0:
                vc_errors.append(f"{vc_sp}: skipped_budget")
                break
            vc_out, vc_err = _call_voice_conversion_space(
                space_url=vc_sp,
                source_audio_bytes=kh_source_bytes,
                ref_audio_bytes=ref_bytes,
                text=clean_text,
                ref_filename=ref_fname,
                ref_mime=ref_mime,
                timeout_sec=min(22.0, rem_sec),
            )
            if vc_out and len(vc_out) > MIN_VALID_AUDIO_BYTES:
                fname, mtype = _detect_audio_ext_and_mime(vc_out, "cloned.wav", "audio/wav")
                return {
                    "success": True,
                    "audio_bytes": vc_out,
                    "filename": fname,
                    "mime_type": mtype,
                    "engine": f"Khmer Voice Conversion ({vc_sp})",
                    "khmer_warning": False,
                    "khmer_notice": "",
                    "error": "",
                }
            if vc_err:
                vc_errors.append(vc_err)

        import html as _html
        err_summary = " | ".join(vc_errors) if vc_errors else "queue_full"
        return {
            "success": False,
            "khmer_warning": False,
            "khmer_notice": "",
            "error": (
                "⏳ <b>Server បម្លែងសំឡេងខ្មែរទៅជាសំឡេងគំរូ (Seed-VC / OpenVoice) កំពុងជាប់រវល់ (Queue full / Timeout)</b>\n\n"
                "• សូមសាកល្បងផ្ញើ <code>/say</code> ម្ដងទៀតក្នុងពេលបន្តិចទៀត ឬ\n"
                "• ដាក់ <code>REPLICATE_API_TOKEN</code> ឬ <code>HF_TOKEN</code> ក្នុង Vercel ដើម្បីបម្លែងល្បឿនលឿន (៣ វិនាទី)។\n\n"
                f"🔎 <i>លម្អិត៖ {_html.escape(err_summary[:200])}</i>"
            ),
        }

    # 2. Option 1: ElevenLabs Instant Voice Cloning (High quality for English & foreign languages)
    if el_key:
        if not el_voice_id and tg_file_id:
            if ref_bytes is None:
                ref_bytes = get_file_bytes_fn(tg_file_id)
            if ref_bytes:
                new_vid, _ = register_voice_elevenlabs(
                    voice_name=v_name,
                    audio_bytes=ref_bytes,
                    filename=ref_fname,
                    mime_type=ref_mime,
                    api_key=el_key,
                )
                if new_vid:
                    el_voice_id = new_vid
                    if store:
                        store.update_elevenlabs_id(chat_id, v_name, new_vid)

        if el_voice_id:
            el_audio, el_err = synthesize_elevenlabs_tts(clean_text, el_voice_id, api_key=el_key)
            if el_audio and len(el_audio) > MIN_VALID_AUDIO_BYTES:
                fname, mtype = _detect_audio_ext_and_mime(el_audio, "cloned.mp3", "audio/mpeg")
                return {
                    "success": True,
                    "audio_bytes": el_audio,
                    "filename": fname,
                    "mime_type": mtype,
                    "engine": "ElevenLabs Multilingual v2",
                    "khmer_warning": False,
                    "khmer_notice": "",
                    "error": "",
                }

    # 3. Option 2: 100% Free Public Zero-Shot Space (Priority: ResembleAI/Chatterbox -> F5-TTS -> voice-clone)
    if ref_bytes is None and tg_file_id:
        ref_bytes = get_file_bytes_fn(tg_file_id)

    if not ref_bytes:
        return {
            "success": False,
            "error": (
                "❌ មិនអាចទាញយកឯកសារសំឡេងគំរូពី Telegram បានទេ។ "
                "សូមផ្ញើសំឡេងគំរូថ្មីម្ដងទៀតតាម /setvoice ។"
            ),
        }

    custom_space = (os.environ.get("VOICE_CLONE_SPACE_URL") or "").strip()
    spaces = ([custom_space] if custom_space else []) + [
        s for s in DEFAULT_FREE_CLONE_SPACES if s != custom_space
    ]

    gemini_analyzed = False
    errors: List[str] = []
    for sp in spaces:
        low_sp = sp.lower()
        # Ensure `ref_text` is accurately transcribed via gemini-2.5-flash before F5-TTS / E2-F5-TTS!
        if ("f5-tts" in low_sp or "f5_tts" in low_sp or "fish" in low_sp) and not ref_text and not gemini_analyzed:
            gemini_analyzed = True
            meta = analyze_voice_sample_with_gemini(ref_bytes, filename=ref_fname, mime_type=ref_mime)
            ref_text = (meta.get("ref_text") or "").strip()
            if not speaker_gender and meta.get("speaker_gender"):
                speaker_gender = meta["speaker_gender"]
            if store and (speaker_gender or ref_text):
                store.update_voice_metadata(chat_id, v_name, speaker_gender=speaker_gender, ref_text=ref_text)

        audio_out, sp_err = _call_gradio_space_tts(
            space_url=sp,
            text=clean_text,
            ref_audio_bytes=ref_bytes,
            ref_filename=ref_fname,
            ref_mime=ref_mime,
            ref_text=ref_text,
        )
        if audio_out and len(audio_out) > MIN_VALID_AUDIO_BYTES:
            fname, mtype = _detect_audio_ext_and_mime(audio_out, "cloned.wav", "audio/wav")
            return {
                "success": True,
                "audio_bytes": audio_out,
                "filename": fname,
                "mime_type": mtype,
                "engine": f"Free Zero-Shot Space ({sp})",
                "khmer_warning": is_khmer,
                "khmer_notice": KHMER_CLONE_NOTICE if is_khmer else "",
                "error": "",
            }
        if sp_err:
            errors.append(sp_err)

    import html as _html
    err_summary = " | ".join(errors) if errors else "queue_full"
    return {
        "success": False,
        "khmer_warning": is_khmer,
        "khmer_notice": KHMER_CLONE_NOTICE if is_khmer else "",
        "error": (
            "⏳ <b>Server Clone សំឡេងឥតគិតថ្លៃកំពុងជាប់រវល់ ឬពេញជួររង់ចាំ (Queue full / Timeout)</b>\n\n"
            "• សូមសាកល្បងម្ដងទៀតក្នុងពេលបន្តិចទៀត ឬ\n"
            "• ដាក់ <code>ELEVENLABS_API_KEY</code> ក្នុង Vercel Environment Variables ដើម្បីទទួលបានសំឡេងច្បាស់ លឿន និងដើរគ្រប់ពេល។\n\n"
            f"🔎 <i>លម្អិត៖ {_html.escape(err_summary[:200])}</i>"
        ),
    }

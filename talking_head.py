"""
talking_head.py - Optional Real-Photo Talking-Head Video Adapter (D-ID / Simli)
===============================================================================
Standalone, zero-heavy-dependency adapter for Live AI Avatar custom human photos.
- Disabled by default unless `D_ID_API_KEY` or `SIMLI_API_KEY` is configured in Vercel env vars.
- When `D_ID_API_KEY` is set: uploads user photo + MP3/WAV audio to D-ID (`/images`, `/audios`,
  `/talks`) and polls for the finished `result_url` (`video_url`) with bounded timeouts.
- When `SIMLI_API_KEY` is set: exposes safe provider status/config for Simli talking-head sessions.
- Strict secret hygiene: NEVER logs, returns, or exposes raw API keys or Authorization headers.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple


D_ID_BASE_URL = "https://api.d-id.com"
D_ID_IMAGES_ENDPOINT = f"{D_ID_BASE_URL}/images"
D_ID_AUDIOS_ENDPOINT = f"{D_ID_BASE_URL}/audios"
D_ID_TALKS_ENDPOINT = f"{D_ID_BASE_URL}/talks"
D_ID_CREDITS_ENDPOINT = f"{D_ID_BASE_URL}/credits"
D_ID_IMAGE_CACHE_TTL_SEC = 7200  # 2 hours

_DID_LOCK = threading.Lock()
# Maps (key_hash, img_sha256) -> (expires_at, uploaded_url)
_DID_IMAGE_URL_CACHE: Dict[Tuple[str, str], Tuple[float, str]] = {}
# Remembers which auth variant succeeded for a given key_hash ("b64" or "raw")
_DID_AUTH_VARIANT_CACHE: Dict[str, str] = {}
_DID_SECRET_SCRUB_RE = re.compile(
    r"(Basic\s+[A-Za-z0-9+/=._\-:]{6,}|Bearer\s+\S+|AIza[0-9A-Za-z_\-]{10,}|gsk_[0-9A-Za-z_\-]{10,})",
    flags=re.IGNORECASE,
)


def reset_did_caches() -> None:
    """Clears in-memory D-ID image URL & auth variant caches (for unit tests)."""
    with _DID_LOCK:
        _DID_IMAGE_URL_CACHE.clear()
        _DID_AUTH_VARIANT_CACHE.clear()


def get_did_api_key() -> str:
    return (os.environ.get("D_ID_API_KEY") or "").strip().strip('"').strip("'").strip()


def get_simli_api_key() -> str:
    return (os.environ.get("SIMLI_API_KEY") or "").strip().strip('"').strip("'").strip()


def is_talking_head_enabled() -> bool:
    """Returns True ONLY when `D_ID_API_KEY` or `SIMLI_API_KEY` is explicitly configured."""
    return bool(get_did_api_key() or get_simli_api_key())


def get_talking_head_provider_name() -> str:
    if get_did_api_key():
        return "d-id"
    if get_simli_api_key():
        return "simli"
    return "none"


def get_talking_head_status() -> Dict[str, Any]:
    """Returns safe public capability metadata for the frontend (zero secrets)."""
    provider = get_talking_head_provider_name()
    return {
        "enabled": provider != "none",
        "provider": provider,
        "supports_photo_video": bool(get_did_api_key()),
        "supports_simli": bool(get_simli_api_key()),
    }


def _scrub_did_error(raw_text: str, max_len: int = 120) -> str:
    txt = str(raw_text or "").strip()
    if not txt:
        return ""
    extracted = ""
    try:
        j = json.loads(txt)
        if isinstance(j, dict):
            extracted = str(j.get("description") or j.get("message") or j.get("kind") or "").strip()
    except Exception:
        pass
    if not extracted:
        extracted = txt
    clean = _DID_SECRET_SCRUB_RE.sub("[REDACTED]", extracted)
    clean = re.sub(r"\s+", " ", clean).strip()
    if len(clean) > max_len:
        clean = clean[: max_len - 1].rstrip() + "…"
    return clean


def _did_key_hash(api_key: str) -> str:
    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()[:16]


def _build_did_auth_candidates(api_key: str) -> List[Tuple[str, str]]:
    """
    Returns ordered `(variant_name, Authorization_header)` pairs supporting both:
    - Standard RFC 7617 Basic auth (`Basic base64(user:pass)`)
    - D-ID Studio raw `<b64_email>:<secret>` format (`Basic <api_key>`)
    """
    clean = (api_key or "").strip().strip('"').strip("'").strip()
    if not clean:
        return []
    if clean.lower().startswith("basic "):
        return [("raw", clean)]
    if ":" in clean:
        b64_hdr = f"Basic {base64.b64encode(clean.encode('utf-8')).decode('ascii')}"
        raw_hdr = f"Basic {clean}"
        kh = _did_key_hash(clean)
        with _DID_LOCK:
            pref = _DID_AUTH_VARIANT_CACHE.get(kh, "")
        if pref == "raw":
            return [("raw", raw_hdr), ("b64", b64_hdr)]
        return [("b64", b64_hdr), ("raw", raw_hdr)]
    return [("raw", f"Basic {clean}")]


def _build_did_auth_header(api_key: str) -> str:
    cands = _build_did_auth_candidates(api_key)
    return cands[0][1] if cands else ""


def _remember_did_auth_variant(api_key: str, variant: str) -> None:
    kh = _did_key_hash(api_key)
    with _DID_LOCK:
        _DID_AUTH_VARIANT_CACHE[kh] = variant


def probe_did_credits(timeout_sec: float = 5.0) -> Dict[str, Any]:
    """
    Calls `GET https://api.d-id.com/credits` to verify real D-ID authentication & remaining credits.
    Returns sanitized status dict with ZERO secret leakage!
    """
    api_key = get_did_api_key()
    if not api_key:
        return {"ok": False, "enabled": False, "status": "NOT SET", "remaining": None, "latency_ms": 0, "label": "NOT SET"}

    import http_client as _hc

    t0 = time.monotonic()
    candidates = _build_did_auth_candidates(api_key)
    last_code = "HTTP503"
    last_reason = ""
    for variant, auth_hdr in candidates:
        try:
            resp = _hc.http_get(
                D_ID_CREDITS_ENDPOINT,
                headers={"Authorization": auth_hdr, "Accept": "application/json"},
                timeout=(2.5, float(timeout_sec)),
            )
            ms = max(1, int((time.monotonic() - t0) * 1000))
            if resp.status_code == 200:
                _remember_did_auth_variant(api_key, variant)
                j = resp.json() or {}
                rem = j.get("remaining")
                if rem is None and isinstance(j.get("credits"), list) and j["credits"]:
                    rem = j["credits"][0].get("remaining")
                if rem is not None:
                    return {
                        "ok": True,
                        "enabled": True,
                        "status": "OK",
                        "remaining": rem,
                        "latency_ms": ms,
                        "label": f"OK (remaining: {rem} credits, {ms}ms)",
                    }
                return {
                    "ok": True,
                    "enabled": True,
                    "status": "OK",
                    "remaining": None,
                    "latency_ms": ms,
                    "label": f"OK ({ms}ms)",
                }
            last_code = f"HTTP{resp.status_code}"
            last_reason = _scrub_did_error(str(getattr(resp, "text", "") or "")[:400])
            if resp.status_code == 401 and len(candidates) > 1:
                continue
            break
        except Exception as exc:
            ename = type(exc).__name__
            last_code = "timeout" if "timeout" in ename.lower() else ename[:20]
            last_reason = _scrub_did_error(ename, max_len=40)
            break

    ms_end = max(1, int((time.monotonic() - t0) * 1000))
    label = f"FAIL {last_code} ({last_reason}, {ms_end}ms)" if last_reason else f"FAIL {last_code} ({ms_end}ms)"
    return {
        "ok": False,
        "enabled": True,
        "status": f"FAIL {last_code}",
        "error_code": last_code,
        "error_reason": last_reason,
        "remaining": None,
        "latency_ms": ms_end,
        "label": label,
    }


def _encode_multipart_single_file(field_name: str, filename: str, content_type: str, data: bytes) -> Tuple[bytes, str]:
    boundary = f"----AntigravityDID{uuid.uuid4().hex}"
    parts = [
        f"--{boundary}\r\n".encode("ascii"),
        f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8"),
        f"Content-Type: {content_type}\r\n\r\n".encode("ascii"),
        data,
        f"\r\n--{boundary}--\r\n".encode("ascii"),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _upload_did_asset(
    endpoint: str,
    field_name: str,
    filename: str,
    content_type: str,
    raw_bytes: bytes,
    auth_header: str,
    timeout_sec: float = 8.0,
) -> Tuple[bool, str, str]:
    """Uploads an image or audio asset to D-ID and returns `(ok, asset_url, error_code)`."""
    import http_client as _hc

    body, mp_ct = _encode_multipart_single_file(field_name, filename, content_type, raw_bytes)
    try:
        resp = _hc.http_post(
            endpoint,
            headers={
                "Authorization": auth_header,
                "Content-Type": mp_ct,
                "Accept": "application/json",
            },
            data=body,
            timeout=(3.5, float(timeout_sec)),
        )
        if resp.status_code in (200, 201):
            j = resp.json() or {}
            url = str(j.get("url") or "").strip()
            if url.startswith("https://") or url.startswith("s3://"):
                return True, url, ""
            return False, "", "MissingAssetUrl"
        return False, "", f"HTTP{resp.status_code}"
    except Exception as exc:
        return False, "", type(exc).__name__


def create_did_talk_from_media(
    image_b64: str = "",
    image_mime: str = "image/jpeg",
    audio_b64: str = "",
    audio_mime: str = "audio/mpeg",
    source_image_url: str = "",
    audio_url: str = "",
    timeout_sec: float = 16.0,
    poll_interval_sec: float = 0.8,
) -> Tuple[bool, Dict[str, Any]]:
    """
    Creates a real human talking-head MP4 clip via D-ID `/talks` API from an uploaded photo
    (base64 or HTTPS URL) and synthesized audio (base64 or HTTPS URL).
    Returns `(ok, payload)` where `payload` contains `video_url` on success, or safe `error` on failure.
    Never leaks `D_ID_API_KEY`!
    """
    api_key = get_did_api_key()
    if not api_key:
        return False, {
            "ok": False,
            "enabled": False,
            "provider": get_talking_head_provider_name(),
            "error": "D_ID_API_KEY not configured",
        }

    auth_candidates = _build_did_auth_candidates(api_key)
    auth_header = auth_candidates[0][1]
    kh = _did_key_hash(api_key)
    deadline = time.monotonic() + max(4.0, float(timeout_sec))

    # 1) Resolve source_image_url (use image-hash cache to avoid re-uploading same portrait every turn!)
    src_url = str(source_image_url or "").strip()
    if not src_url.startswith("https://") and image_b64:
        clean_img_b64 = image_b64.split(",", 1)[1] if "," in image_b64 else image_b64
        try:
            img_bytes = base64.b64decode(clean_img_b64, validate=True)
        except Exception:
            return False, {"ok": False, "enabled": True, "provider": "d-id", "error": "InvalidImageBase64"}
        if not img_bytes or len(img_bytes) > 2 * 1024 * 1024:
            return False, {"ok": False, "enabled": True, "provider": "d-id", "error": "ImageSizeInvalid"}

        img_hash = hashlib.sha256(img_bytes).hexdigest()[:20]
        now_ts = time.time()
        with _DID_LOCK:
            cached_img = _DID_IMAGE_URL_CACHE.get((kh, img_hash))
            if cached_img and cached_img[0] > now_ts and cached_img[1]:
                src_url = cached_img[1]

        if not src_url:
            ext = "png" if "png" in (image_mime or "").lower() else "jpg"
            ok_img, uploaded_img, err_img = False, "", "AuthFailed"
            for variant, cand_hdr in auth_candidates:
                ok_img, uploaded_img, err_img = _upload_did_asset(
                    D_ID_IMAGES_ENDPOINT,
                    field_name="image",
                    filename=f"avatar.{ext}",
                    content_type="image/png" if ext == "png" else "image/jpeg",
                    raw_bytes=img_bytes,
                    auth_header=cand_hdr,
                    timeout_sec=min(6.0, max(2.0, deadline - time.monotonic())),
                )
                if ok_img:
                    auth_header = cand_hdr
                    _remember_did_auth_variant(api_key, variant)
                    with _DID_LOCK:
                        _DID_IMAGE_URL_CACHE[(kh, img_hash)] = (time.time() + float(D_ID_IMAGE_CACHE_TTL_SEC), uploaded_img)
                    break
                if err_img != "HTTP401":
                    break
            if not ok_img:
                return False, {"ok": False, "enabled": True, "provider": "d-id", "error": f"ImageUpload:{err_img}"}
            src_url = uploaded_img

    if not src_url:
        return False, {"ok": False, "enabled": True, "provider": "d-id", "error": "MissingSourceImage"}

    # 2) Resolve audio_url (upload base64 MP3/WAV if needed)
    aud_url = str(audio_url or "").strip()
    if not aud_url.startswith("https://") and audio_b64:
        try:
            aud_bytes = base64.b64decode(audio_b64, validate=True)
        except Exception:
            return False, {"ok": False, "enabled": True, "provider": "d-id", "error": "InvalidAudioBase64"}
        if not aud_bytes or len(aud_bytes) > 3 * 1024 * 1024:
            return False, {"ok": False, "enabled": True, "provider": "d-id", "error": "AudioSizeInvalid"}
        is_wav = "wav" in (audio_mime or "").lower()
        ok_aud, uploaded_aud, err_aud = False, "", "AuthFailed"
        tried_hdrs = [auth_header] + [h for _v, h in auth_candidates if h != auth_header]
        for cand_hdr in tried_hdrs:
            ok_aud, uploaded_aud, err_aud = _upload_did_asset(
                D_ID_AUDIOS_ENDPOINT,
                field_name="audio",
                filename="reply.wav" if is_wav else "reply.mp3",
                content_type="audio/wav" if is_wav else "audio/mpeg",
                raw_bytes=aud_bytes,
                auth_header=cand_hdr,
                timeout_sec=min(6.0, max(2.0, deadline - time.monotonic())),
            )
            if ok_aud:
                auth_header = cand_hdr
                break
            if err_aud != "HTTP401":
                break
        if not ok_aud:
            return False, {"ok": False, "enabled": True, "provider": "d-id", "error": f"AudioUpload:{err_aud}"}
        aud_url = uploaded_aud

    if not aud_url:
        return False, {"ok": False, "enabled": True, "provider": "d-id", "error": "MissingAudio"}

    # 3) Submit talk generation job
    import http_client as _hc

    headers = {
        "Authorization": auth_header,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = {
        "source_url": src_url,
        "script": {"type": "audio", "audio_url": aud_url},
        "config": {"fluent": True, "pad_audio": 0.0, "stitch": True},
    }
    try:
        resp = _hc.http_post(
            D_ID_TALKS_ENDPOINT,
            headers=headers,
            json=payload,
            timeout=(3.5, min(8.0, max(2.0, deadline - time.monotonic()))),
        )
        if resp.status_code not in (200, 201):
            return False, {"ok": False, "enabled": True, "provider": "d-id", "error": f"TalkCreateHTTP{resp.status_code}"}
        created = resp.json() or {}
        talk_id = str(created.get("id") or "").strip()
        direct_url = str(created.get("result_url") or "").strip()
        if direct_url.startswith("https://"):
            return True, {
                "ok": True,
                "enabled": True,
                "provider": "d-id",
                "talk_id": talk_id,
                "video_url": direct_url,
                "status": "done",
            }
        if not talk_id:
            return False, {"ok": False, "enabled": True, "provider": "d-id", "error": "MissingTalkId"}
    except Exception as exc:
        return False, {"ok": False, "enabled": True, "provider": "d-id", "error": f"TalkCreate:{type(exc).__name__}"}

    # 4) Poll until `result_url` is ready or deadline reached
    poll_url = f"{D_ID_TALKS_ENDPOINT}/{talk_id}"
    while time.monotonic() < deadline:
        try:
            rem = max(1.5, deadline - time.monotonic())
            p_resp = _hc.http_get(
                poll_url,
                headers={"Authorization": auth_header, "Accept": "application/json"},
                timeout=(2.5, min(4.0, rem)),
            )
            if p_resp.status_code == 200:
                pj = p_resp.json() or {}
                st = str(pj.get("status") or "").lower()
                r_url = str(pj.get("result_url") or "").strip()
                if st == "done" and r_url.startswith("https://"):
                    return True, {
                        "ok": True,
                        "enabled": True,
                        "provider": "d-id",
                        "talk_id": talk_id,
                        "video_url": r_url,
                        "status": "done",
                    }
                if st in ("error", "rejected"):
                    return False, {
                        "ok": False,
                        "enabled": True,
                        "provider": "d-id",
                        "talk_id": talk_id,
                        "error": f"TalkStatus:{st}",
                    }
        except Exception:
            pass
        if time.monotonic() + poll_interval_sec >= deadline:
            break
        time.sleep(min(poll_interval_sec, max(0.05, deadline - time.monotonic())))

    return False, {
        "ok": False,
        "enabled": True,
        "provider": "d-id",
        "talk_id": talk_id,
        "error": "TalkPollTimeout",
    }


def create_did_talk_clip(
    source_image_url: str,
    audio_url: str = "",
    script_text: str = "",
    timeout_sec: float = 12.0,
) -> Tuple[bool, Dict[str, Any]]:
    """Backward-compatible wrapper for direct HTTPS source_image_url + audio_url/script_text."""
    api_key = get_did_api_key()
    if not api_key:
        return False, {"ok": False, "error": "D_ID_API_KEY not configured", "enabled": False}
    src = str(source_image_url or "").strip()
    if not src.startswith("https://"):
        return False, {"ok": False, "error": "HTTPS source_image_url required"}

    if audio_url and audio_url.startswith("https://"):
        return create_did_talk_from_media(
            source_image_url=src,
            audio_url=audio_url,
            timeout_sec=timeout_sec,
        )
    if not script_text:
        return False, {"ok": False, "error": "Missing audio_url or script_text"}

    import http_client as _hc

    auth_header = _build_did_auth_header(api_key)
    try:
        resp = _hc.http_post(
            D_ID_TALKS_ENDPOINT,
            headers={"Authorization": auth_header, "Content-Type": "application/json", "Accept": "application/json"},
            json={
                "source_url": src,
                "script": {"type": "text", "input": str(script_text).strip()[:600]},
                "config": {"fluent": True, "pad_audio": 0.0},
            },
            timeout=(4.0, float(timeout_sec)),
        )
        if resp.status_code in (200, 201):
            data = resp.json() or {}
            return True, {
                "ok": True,
                "enabled": True,
                "provider": "d-id",
                "talk_id": str(data.get("id") or ""),
                "video_url": str(data.get("result_url") or ""),
                "status": str(data.get("status") or "created"),
            }
        return False, {"ok": False, "enabled": True, "provider": "d-id", "error": f"HTTP{resp.status_code}"}
    except Exception as exc:
        return False, {"ok": False, "enabled": True, "provider": "d-id", "error": type(exc).__name__}


def get_simli_session_config() -> Tuple[bool, Dict[str, Any]]:
    """Optional Simli hook active ONLY when `SIMLI_API_KEY` is configured (zero key leakage)."""
    if not get_simli_api_key():
        return False, {"ok": False, "enabled": False, "provider": "none", "error": "SIMLI_API_KEY not configured"}
    face_id = (os.environ.get("SIMLI_FACE_ID") or "tmp9i8bbq7c").strip()
    return True, {
        "ok": True,
        "enabled": True,
        "provider": "simli",
        "face_id": face_id,
    }

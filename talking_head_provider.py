"""
talking_head_provider.py - Optional Pluggable Real Human Talking-Head Hook (D-ID)
=================================================================================
Standalone, zero-heavy-dependency optional provider for Live AI Avatar custom photos.
- Disabled by default unless `D_ID_API_KEY` is configured in environment variables.
- Uses stdlib + lazy `http_client` only; never logs or exposes API keys.
"""

from __future__ import annotations

import base64
import os
from typing import Any, Dict, Optional, Tuple


D_ID_TALKS_ENDPOINT = "https://api.d-id.com/talks"


def is_talking_head_enabled() -> bool:
    """Returns True ONLY when `D_ID_API_KEY` is explicitly configured in environment."""
    return bool((os.environ.get("D_ID_API_KEY") or "").strip())


def get_talking_head_provider_name() -> str:
    return "d-id" if is_talking_head_enabled() else "none"


def create_did_talk_clip(
    source_image_url: str,
    audio_url: str = "",
    script_text: str = "",
    timeout_sec: float = 12.0,
) -> Tuple[bool, Dict[str, Any]]:
    """
    Optional hook to submit a D-ID Talks video-generation job when `D_ID_API_KEY` is present.
    Returns `(ok, payload)` safely without leaking credentials.
    """
    api_key = (os.environ.get("D_ID_API_KEY") or "").strip()
    if not api_key:
        return False, {"ok": False, "error": "D_ID_API_KEY not configured", "enabled": False}
    src = str(source_image_url or "").strip()
    if not src.startswith("https://"):
        return False, {"ok": False, "error": "HTTPS source_image_url required"}

    script: Dict[str, Any]
    if audio_url and audio_url.startswith("https://"):
        script = {"type": "audio", "audio_url": audio_url}
    elif script_text:
        script = {"type": "text", "input": str(script_text).strip()[:600]}
    else:
        return False, {"ok": False, "error": "Missing audio_url or script_text"}

    import http_client as _hc

    auth_token = base64.b64encode(api_key.encode("utf-8")).decode("ascii") if ":" in api_key else api_key
    headers = {
        "Authorization": f"Basic {auth_token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = {
        "source_url": src,
        "script": script,
        "config": {"fluent": True, "pad_audio": 0.0},
    }
    try:
        resp = _hc.http_post(D_ID_TALKS_ENDPOINT, headers=headers, json=payload, timeout=(4.0, float(timeout_sec)))
        if resp.status_code in (200, 201):
            data = resp.json() or {}
            return True, {
                "ok": True,
                "provider": "d-id",
                "talk_id": str(data.get("id") or ""),
                "status": str(data.get("status") or "created"),
            }
        return False, {"ok": False, "provider": "d-id", "error": f"HTTP{resp.status_code}"}
    except Exception as exc:
        return False, {"ok": False, "provider": "d-id", "error": type(exc).__name__}

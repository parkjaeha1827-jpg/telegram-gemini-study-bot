"""
pc_agent/gemini_live_bridge.py - Optional Experimental Native Gemini Live WebSocket Adapter
===========================================================================================
Default is DISABLED (`PC_LIVE_API_EXPERIMENTAL=false`).
Only active when BOTH `PC_LIVE_API_EXPERIMENTAL=true` AND an `AIza` AI Studio key is
available (`AQ.` Vertex Express keys are unsupported on this WebSocket endpoint and fall
back cleanly to the Smart Multi-Turn Live Chat Loop in `live_voice_chat.py`).
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional, Tuple


DEFAULT_EXPERIMENTAL_LIVE_MODEL = "gemini-2.5-flash-native-audio-preview-12-2025"


def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def is_native_live_supported(
    api_key: Optional[str] = None,
    experimental_flag: Optional[bool] = None,
) -> Tuple[bool, str]:
    """
    Validates prerequisites for optional Native Gemini Live API WebSocket mode.
    Returns `(supported, reason_code)`. Never alters default Live Chat flow unless enabled.
    """
    flag_on = _parse_bool_env("PC_LIVE_API_EXPERIMENTAL", default=False) if experimental_flag is None else bool(experimental_flag)
    if not flag_on:
        return False, "experimental_disabled"

    key = (api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        keys_raw = (os.environ.get("GEMINI_API_KEYS") or "").strip()
        for tok in keys_raw.split(","):
            if tok.strip().startswith("AIza"):
                key = tok.strip()
                break
    if not key:
        return False, "missing_aiza_key"
    if key.startswith("AQ."):
        return False, "aq_key_websocket_unsupported"
    if not key.startswith("AIza"):
        return False, "unsupported_key_format"
    return True, "ok"


class ExperimentalGeminiLiveBridge:
    """
    Lightweight adapter for experimental AI Studio Native Audio WebSocket sessions.
    Gracefully reports fallback whenever prerequisites aren't met or handshake fails.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        experimental_flag: Optional[bool] = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.model = (model or os.environ.get("PC_LIVE_MODEL") or DEFAULT_EXPERIMENTAL_LIVE_MODEL).strip()
        self.experimental_flag = experimental_flag

    def check_ready(self) -> Tuple[bool, str]:
        return is_native_live_supported(api_key=self.api_key, experimental_flag=self.experimental_flag)

    def build_ws_endpoint(self) -> Dict[str, Any]:
        ok, reason = self.check_ready()
        if not ok:
            return {"ok": False, "reason": reason, "fallback": "smart_live_chat"}
        url = (
            "wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.googleapis.com.v1alpha."
            f"GenerativeService.BidiGenerateContent?key={self.api_key}"
        )
        return {"ok": True, "url": url, "model": f"models/{self.model}"}

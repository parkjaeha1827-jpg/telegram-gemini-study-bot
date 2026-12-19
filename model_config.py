"""
model_config.py - Central Gemini Model Configuration & Environment Override
---------------------------------------------------------------------------
Single source of truth for active Gemini model lists across all Vercel Bot
engines (`/khmer`, `/science`, `/social`, `/math`, `/meeting`, `/essay`, `/ppt`,
`/live`, `/health-check`, KaTeX Solver, and voice/vision helpers).

1. Preserves 100% of current verified working default models and priorities.
2. Supports zero-deploy Vercel Environment Variable overrides (CSV strings):
   - `GEMINI_FAST_MODELS`  -> fast / lite models (lesson plans, minutes, slides, OCR)
   - `GEMINI_SMART_MODELS` -> smart / grounded models (essays, `/api/live-khmer-turn`, reasoning)
   - `GEMINI_LIVE_MODELS`  -> WebSocket Bidi Live models (`/live` Mini App)
3. Provides `is_lite_model(model_name)` & `supports_thinking_config(model_name)`
   so NO engine ever sends `thinkingConfig` to `*-lite` models (prevents HTTP 400).
4. Pure Python standard library only (< 1 ms import, zero Vercel cold-start impact).
"""

from __future__ import annotations

import os
from typing import Iterable, Optional, Tuple


# ---------------------------------------------------------------------------
# Verified Working Default Model Lists (100% Backward-Compatible Defaults)
# ---------------------------------------------------------------------------

DEFAULT_FAST_MODELS: Tuple[str, ...] = (
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.5-flash-lite",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
)

DEFAULT_HEALTH_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-flash-lite-latest",
)

DEFAULT_SMART_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
)

DEFAULT_ESSAY_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.7-flash",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
)

DEFAULT_LIVE_WS_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash-native-audio-preview-12-2025",
    "gemini-3.1-flash-live-preview",
    "gemini-4-live",
    "gemini-3.8-live",
)

DEFAULT_SOLVER_FLASH_MODEL: str = "gemini-2.5-flash"
DEFAULT_SOLVER_LITE_MODEL: str = "gemini-2.5-flash-lite"
DEFAULT_SOLVER_PRO_MODEL: str = "gemini-2.5-pro"

DEFAULT_SOLVER_CANDIDATES: Tuple[str, ...] = (
    DEFAULT_SOLVER_FLASH_MODEL,
    DEFAULT_SOLVER_LITE_MODEL,
    DEFAULT_SOLVER_PRO_MODEL,
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.1-pro-preview",
    "gemini-flash-latest",
)


# ---------------------------------------------------------------------------
# Environment CSV Parsing & Model Safety Helpers
# ---------------------------------------------------------------------------

def _parse_models_csv(raw_value: Optional[str], fallback: Iterable[str]) -> Tuple[str, ...]:
    txt = (raw_value or "").strip()
    if not txt:
        return tuple(fallback)
    out = []
    seen = set()
    for chunk in txt.replace("\n", ",").split(","):
        name = chunk.strip()
        if name.startswith("models/"):
            name = name[len("models/"):].strip()
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return tuple(out) if out else tuple(fallback)


def is_lite_model(model_name: str) -> bool:
    """
    Returns True for any `*-lite` Gemini model variant (e.g. `gemini-3.1-flash-lite`,
    `gemini-flash-lite-latest`, `gemini-2.5-flash-lite`).
    Callers MUST NOT attach `thinkingConfig` when `is_lite_model(model_name)` is True.
    """
    low = (model_name or "").strip().lower()
    return ("-lite" in low) or low.endswith("lite")


def supports_thinking_config(model_name: str) -> bool:
    """Returns True only when sending `generationConfig.thinkingConfig` is safe."""
    low = (model_name or "").strip().lower()
    if not low or is_lite_model(low) or "gemini-2.0-" in low:
        return False
    return True


def get_fast_models() -> Tuple[str, ...]:
    """Fast/Lite models for lesson plans, meeting minutes, PPT slides, and OCR (`GEMINI_FAST_MODELS`)."""
    return _parse_models_csv(os.environ.get("GEMINI_FAST_MODELS"), DEFAULT_FAST_MODELS)


def get_health_models() -> Tuple[str, ...]:
    """Fast models for `/health-check` OCR & analysis (respects `GEMINI_FAST_MODELS` if set)."""
    return _parse_models_csv(os.environ.get("GEMINI_FAST_MODELS"), DEFAULT_HEALTH_MODELS)


def get_smart_models() -> Tuple[str, ...]:
    """Smart/grounded models for `/api/live-khmer-turn` and reasoning (`GEMINI_SMART_MODELS`)."""
    return _parse_models_csv(os.environ.get("GEMINI_SMART_MODELS"), DEFAULT_SMART_MODELS)


def get_essay_models() -> Tuple[str, ...]:
    """Ordered essay models favoring grounded Flash ahead of lite (`GEMINI_SMART_MODELS`)."""
    return _parse_models_csv(os.environ.get("GEMINI_SMART_MODELS"), DEFAULT_ESSAY_MODELS)


def get_live_ws_models() -> Tuple[str, ...]:
    """Real-time Bidi WebSocket Live models for `/live` (`GEMINI_LIVE_MODELS`)."""
    return _parse_models_csv(os.environ.get("GEMINI_LIVE_MODELS"), DEFAULT_LIVE_WS_MODELS)


def get_solver_candidates() -> Tuple[str, ...]:
    """KaTeX & main chat solver failover candidates (inherits `GEMINI_FAST_MODELS` tail if set)."""
    fast_extra = _parse_models_csv(os.environ.get("GEMINI_FAST_MODELS"), ())
    merged = list(DEFAULT_SOLVER_CANDIDATES) + [m for m in fast_extra if m not in DEFAULT_SOLVER_CANDIDATES]
    return tuple(dict.fromkeys(merged))


# Module-level constants initialized at import for direct read-only inspection
FAST_MODELS: Tuple[str, ...] = get_fast_models()
SMART_MODELS: Tuple[str, ...] = get_smart_models()
LIVE_WS_MODELS: Tuple[str, ...] = get_live_ws_models()
HEALTH_MODELS: Tuple[str, ...] = get_health_models()
ESSAY_MODELS: Tuple[str, ...] = get_essay_models()

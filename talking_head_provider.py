"""
talking_head_provider.py - Backward-compatible shim re-exporting `talking_head.py`
"""

from talking_head import (  # noqa: F401
    D_ID_TALKS_ENDPOINT,
    create_did_talk_clip,
    create_did_talk_from_media,
    get_simli_session_config,
    get_talking_head_provider_name,
    get_talking_head_status,
    is_talking_head_enabled,
)

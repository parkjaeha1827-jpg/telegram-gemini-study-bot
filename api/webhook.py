"""
Vercel Serverless Function Handler for Telegram Webhook
Route: /api/webhook
"""

import os
import sys

current_dir = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.dirname(current_dir)
if parent_dir not in sys.path:
    sys.path.insert(0, parent_dir)

from api.index import handler

__all__ = ["handler"]

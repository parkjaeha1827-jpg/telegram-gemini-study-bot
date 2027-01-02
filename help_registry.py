"""
help_registry.py - Dynamic Auto-Help & Capability Registry for Telegram Bot
===========================================================================

មគ្គុទ្ទេសក៍សម្រាប់ការបន្ថែមមុខងារថ្មីៗនាពេលអនាគត (Developer Guide)
-------------------------------------------------------------------
រាល់ពេលបង្កើត Module ថ្មី (ឧ. `physics_engine.py`, `quiz_service.py` ។ល។)
ដើម្បីឱ្យមុខងារថ្មីលោតចូលក្នុង `/help` និងម៉ឺនុយ `/` របស់ Telegram ដោយស្វ័យប្រវត្តិ៖

1. គ្រាន់តែប្រកាស Constant `BOT_CAPABILITIES = [...]` នៅក្នុង Module ថ្មីនោះតាមទម្រង់ស្តង់ដារ៖
   ```python
   BOT_CAPABILITIES = [
       {
           "category": "ai",          # "lesson" | "ai" | "live" | "media" | "system" | "other"
           "command": "/myfeature",   # ពាក្យបញ្ជាគោល (ឬឈ្មោះសម្គាល់បើគ្មាន /)
           "aliases": ["/mf"],        # ពាក្យបញ្ជាជំនួស (ជម្រើស)
           "setup_cmd": "/mf_setup",  # ពាក្យបញ្ជាកំណត់បន្ថែម (ជម្រើស)
           "short_desc": "ការពិពណ៌នាខ្លី (៣–២៥៦ តួអក្សរ)",
           "usage": "/myfeature <ព័ត៌មាន>",
           "example": "/myfeature សាកល្បង",
           "menu_visible": True,      # True = បញ្ចូលក្នុងម៉ឺនុយ `/` របស់ Telegram
           "priority": 40,            # លេខតូចបង្ហាញមុន
       }
   ]
   ```
2. បើពាក្យបញ្ជា `/...` ថ្មីត្រូវបានបន្ថែមក្នុង Webhook (`bot_core.py`) ដោយមិនទាន់បានសរសេរ
   `BOT_CAPABILITIES` ក៏ដោយ Layer 2 Webhook Command Safety Scan នឹងចាប់យកវា
   ដោយស្វ័យប្រវត្តិទៅបង្ហាញក្នុងផ្នែក `✨ មុខងារថ្មីៗផ្សេងទៀត` ដើម្បីកុំឱ្យបាត់ពី `/help`។

ចំណាំ៖ Module នេះប្រើតែ Python standard library ១០០% (គ្មាន Library បន្ថែមឡើយ)។
"""

from __future__ import annotations

import hashlib
import html
import importlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple


# ---------------------------------------------------------------------------
# Constants & Category Definitions
# ---------------------------------------------------------------------------

HELP_CALLBACK_PREFIX = "help_cat:"
MAX_HELP_TEXT_CHARS = 3800
TELEGRAM_CMD_MENU_LIMIT = 100
SYNC_TIMEOUT_SEC = 3.0

_PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if _PROJECT_DIR and _PROJECT_DIR not in sys.path:
    sys.path.insert(0, _PROJECT_DIR)

CATEGORY_META: List[Tuple[str, str, str]] = [
    ("lesson", "📚 កិច្ចតែងការបង្រៀន (Word & PDF)", "📚 កិច្ចតែងការ"),
    ("ai", "🧠 ជំនួយការ AI & ដោះស្រាយលំហាត់រូបភាព (KaTeX)", "🧠 AI & លំហាត់"),
    ("live", "🎙️ សំឡេង & Gemini Live (/live)", "🎙️ សំឡេង & Live"),
    ("media", "🎬 ទាញយកវីដេអូ ឯកសារ & រូបភាព", "🎬 វីដេអូ & ឯកសារ"),
    ("system", "⚙️ ប្រព័ន្ធ & ការកំណត់", "⚙️ ប្រព័ន្ធ & កំណត់"),
    ("other", "✨ មុខងារថ្មីៗផ្សេងទៀត", "✨ មុខងារថ្មីៗ"),
]
CATEGORY_TITLES: Dict[str, str] = {k: title for k, title, _ in CATEGORY_META}
CATEGORY_SHORT_LABELS: Dict[str, str] = {k: btn for k, _, btn in CATEGORY_META}
CATEGORY_ORDER: Tuple[str, ...] = tuple(k for k, _, _ in CATEGORY_META)

# Candidate engine/service modules checked safely in Layer 1
KNOWN_CAPABILITY_MODULES: Tuple[str, ...] = (
    "lesson_plan_engine",
    "science_lesson_engine",
    "khmer_reading_engine",
    "social_studies_engine",
    "math_lesson_engine",
    "torn_paper_reconstructor",
    "voice_reader_service",
    "voice_clone",
    "vpn_registrar",
    "live_service",
    "media_gen_service",
    "weather_service",
    "excel_engine",
    "gsheets_engine",
    "health_service",
    "proactive_service",
    "code_sandbox_plugin",
    "pc_control_plugin",
    "access_control",
    "exercise_marker",
    "pdf_converter",
    "cambodia_calendar",
)

# Files never imported automatically during Layer 1 folder scan
_EXCLUDED_MODULE_FILES: Set[str] = {
    "help_registry.py",
    "bot_core.py",
    "bot_polling.py",
    "personal_userbot.py",
    "setup_webhook.py",
    "export_session_strings.py",
    "test_bot.py",
}

# Patterns that shouldn't be flagged as standalone Telegram slash commands in Layer 2
_IGNORED_SCAN_COMMANDS: Set[str] = {
    "/api",
    "/webhook",
    "/health-check",
    "/solution",
}

_TG_COMMAND_NAME_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_SAFE_TAG_PAIR_RE = re.compile(r"</?(b|i|code|u|s|pre)>", re.IGNORECASE)

_WEBHOOK_SCAN_CACHE: Optional[List[str]] = None
_SYNC_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Base Registry (100% Legacy + Current Built-in Capabilities)
# ---------------------------------------------------------------------------

BASE_CAPABILITIES: List[Dict[str, Any]] = [
    # --- Category: lesson ---
    {
        "category": "lesson",
        "command": "/lesson",
        "aliases": ["/ktk"],
        "setup_cmd": "/lesson_setup",
        "short_desc": "បង្កើតកិច្ចតែងការគ្រប់មុខវិជ្ជាតាមម៉ឺនុយ (.docx + .pdf)",
        "usage": "/lesson ឬផ្ញើរូបភាពមេរៀនតាមមុខវិជ្ជា (/science, /khmer, /social, /math)",
        "example": "/lesson ឬ /lesson_setup ដើម្បីកំណត់សាលា និងឈ្មោះគ្រូ",
        "menu_visible": False,
        "priority": 10,
    },
    {
        "category": "lesson",
        "command": "/science",
        "aliases": ["/sci", "/ktk_sci"],
        "setup_cmd": "/science_setup",
        "short_desc": "បង្កើតកិច្ចតែងការបង្រៀនវិទ្យាសាស្ត្រ (Word .docx + PDF)",
        "usage": "ផ្ញើរូបមេរៀនវិទ្យាសាស្ត្រ ១–២ សន្លឹក + Caption /science ថ្នាក់ទី...",
        "example": "/science ថ្នាក់ទី៥",
        "menu_visible": True,
        "priority": 20,
    },
    {
        "category": "lesson",
        "command": "/science_setup",
        "aliases": [],
        "short_desc": "កំណត់ឈ្មោះសាលា គ្រូ និងម៉ោងសម្រាប់កិច្ចតែងការវិទ្យាសាស្ត្រ",
        "usage": "/science_setup សាលា=... | គ្រូ=... | ម៉ោង=...",
        "example": "/science_setup សាលា=បឋមសិក្សាអនុវត្ត | គ្រូ=សុខ ដារ៉ា",
        "menu_visible": True,
        "priority": 21,
    },
    {
        "category": "lesson",
        "command": "/khmer",
        "aliases": ["/kh", "/omnan", "/reading"],
        "setup_cmd": "/khmer_setup",
        "short_desc": "បង្កើតកិច្ចតែងការបង្រៀនភាសាខ្មែរ — អំណាន (.docx + .pdf)",
        "usage": "ផ្ញើរូបមេរៀនអំណាន ១–២ សន្លឹក + Caption /khmer ថ្នាក់ទី...",
        "example": "/khmer ថ្នាក់ទី៦",
        "menu_visible": True,
        "priority": 22,
    },
    {
        "category": "lesson",
        "command": "/khmer_setup",
        "aliases": [],
        "short_desc": "កំណត់ឈ្មោះសាលា គ្រូ និងម៉ោងសម្រាប់កិច្ចតែងការអំណាន",
        "usage": "/khmer_setup សាលា=... | គ្រូ=... | ម៉ោង=...",
        "example": "/khmer_setup សាលា=បឋមសិក្សាអនុវត្ត | គ្រូ=សុខ ដារ៉ា",
        "menu_visible": True,
        "priority": 23,
    },
    {
        "category": "lesson",
        "command": "/social",
        "aliases": ["/soc", "/sangkom"],
        "setup_cmd": "/social_setup",
        "short_desc": "បង្កើតកិច្ចតែងការបង្រៀនសិក្សាសង្គម (.docx + .pdf)",
        "usage": "ផ្ញើរូបមេរៀនសិក្សាសង្គម ១–២ សន្លឹក + Caption /social ថ្នាក់ទី...",
        "example": "/social ថ្នាក់ទី៤",
        "menu_visible": True,
        "priority": 24,
    },
    {
        "category": "lesson",
        "command": "/social_setup",
        "aliases": [],
        "short_desc": "កំណត់ឈ្មោះសាលា គ្រូ និងម៉ោងសម្រាប់កិច្ចតែងការសិក្សាសង្គម",
        "usage": "/social_setup សាលា=... | គ្រូ=... | ម៉ោង=...",
        "example": "/social_setup សាលា=បឋមសិក្សាអនុវត្ត | គ្រូ=សុខ ដារ៉ា",
        "menu_visible": True,
        "priority": 25,
    },
    {
        "category": "lesson",
        "command": "/math",
        "aliases": ["/mt", "/konit"],
        "setup_cmd": "/math_setup",
        "short_desc": "បង្កើតកិច្ចតែងការបង្រៀនគណិតវិទ្យា (.docx + .pdf ផ្ទៀងផ្ទាត់លេខ)",
        "usage": "ផ្ញើរូបមេរៀនគណិតវិទ្យា ១–២ សន្លឹក + Caption /math ថ្នាក់ទី...",
        "example": "/math ថ្នាក់ទី៦",
        "menu_visible": True,
        "priority": 26,
    },
    {
        "category": "lesson",
        "command": "/math_setup",
        "aliases": [],
        "short_desc": "កំណត់ឈ្មោះសាលា គ្រូ និងម៉ោងសម្រាប់កិច្ចតែងការគណិតវិទ្យា",
        "usage": "/math_setup សាលា=... | គ្រូ=... | ម៉ោង=...",
        "example": "/math_setup សាលា=បឋមសិក្សាអនុវត្ត | គ្រូ=សុខ ដារ៉ា",
        "menu_visible": True,
        "priority": 27,
    },

    # --- Category: ai ---
    {
        "category": "ai",
        "command": "photo_solver",
        "aliases": ["📸 ផ្ញើរូបភាពលំហាត់"],
        "short_desc": "ដោះស្រាយលំហាត់ពីរូបភាព ➔ រូបភាព HD (KaTeX) ១ ទំព័រ",
        "usage": "ថតរូបលំហាត់ច្បាស់ៗផ្ញើផ្ទាល់ (គ្មាន Caption កិច្ចតែងការ) ឬថែម Caption «ដោះស្រាយតែលំហាត់លេខ ៣»",
        "example": "ផ្ញើរូបលំហាត់គណិត/រូប/គីមី -> ទទួលបានរូបមន្ត KaTeX ពេញទំព័រ",
        "menu_visible": False,
        "priority": 10,
    },
    {
        "category": "ai",
        "command": "text_solver",
        "aliases": ["✍️ សរសេរសំណួរ/កូដ"],
        "short_desc": "ឆ្លើយសំណួរ សមីការ និងសរសេរកូដ + Live Preview Mini App",
        "usage": "វាយប្រធានលំហាត់ សំណួរ ឬសុំសរសេរកូដ Web/Python ចូលប្រអប់សារផ្ទាល់",
        "example": "ដោះស្រាយ x^2 - 5x + 6 = 0 ឬ «បង្កើតគេហទំព័រគិតលេខ»",
        "menu_visible": False,
        "priority": 15,
    },
    {
        "category": "ai",
        "command": "/essay",
        "aliases": [],
        "short_desc": "សរសេរតែងសេចក្ដីភាសាខ្មែរតាមប្រភេទ និងកម្រិតថ្នាក់",
        "usage": "/essay [ប្រធានបទ] (ឬវាយ /essay ដើម្បីរើសថ្នាក់ និងប្រភេទ)",
        "example": "/essay ចូរពន្យល់ពីតម្លៃអប់រំក្នុងរឿងទុំទាវ",
        "menu_visible": True,
        "priority": 20,
    },
    {
        "category": "ai",
        "command": "/health",
        "aliases": [],
        "short_desc": "វិភាគសុខភាព + Mini App វាស់ជីពចរ (Camera PPG & WHO)",
        "usage": "/health ឬផ្ញើលេខសម្ពាធឈាម/រូបលទ្ធផលពិនិត្យសុខភាព",
        "example": "/health សម្ពាធឈាម 120/80 ជីពចរ 74",
        "menu_visible": True,
        "priority": 25,
    },
    {
        "category": "ai",
        "command": "/subjects",
        "aliases": [],
        "short_desc": "បង្ហាញបញ្ជីមុខវិជ្ជាទាំងអស់ដែល Bot គាំទ្រ",
        "usage": "/subjects",
        "example": "/subjects",
        "menu_visible": True,
        "priority": 30,
    },
    {
        "category": "ai",
        "command": "/persona",
        "aliases": [],
        "short_desc": "ស្ថានភាពបុគ្គលិកលក្ខណៈវិវត្តន៍ប្រចាំថ្ងៃ (Persona)",
        "usage": "/persona",
        "example": "/persona",
        "menu_visible": True,
        "priority": 35,
    },
    {
        "category": "ai",
        "command": "/clear",
        "aliases": ["/reset"],
        "short_desc": "លុបប្រវត្តិសន្ទនាចាស់ដើម្បីចាប់ផ្ដើមសន្ទនាថ្មី",
        "usage": "/clear ឬ /reset",
        "example": "/clear",
        "menu_visible": True,
        "priority": 40,
    },

    # --- Category: live ---
    {
        "category": "live",
        "command": "/live",
        "aliases": [],
        "short_desc": "បើកផ្ទាំង Gemini Live សំឡេង & កាមេរ៉ាផ្ទាល់",
        "usage": "/live រួចចុចប៊ូតុងបើក Mini App ដើម្បីនិយាយផ្ទាល់រហ័ស",
        "example": "/live",
        "menu_visible": True,
        "priority": 10,
    },
    {
        "category": "live",
        "command": "voice_chat",
        "aliases": ["🎙️ សន្ទនាសំឡេង Voice-to-Voice"],
        "short_desc": "ផ្ញើសារសំឡេង (Voice) សួរជាខ្មែរ/បរទេស ➔ ឆ្លើយជាសំឡេងវិញ",
        "usage": "ចុច Record Voice និយាយសំណួរ ឬជជែកលេងផ្ញើមកទីនេះ",
        "example": "ផ្ញើ Voice: «សូមពន្យល់ពីច្បាប់ញូតុន»",
        "menu_visible": False,
        "priority": 15,
    },
    {
        "category": "live",
        "command": "/read",
        "aliases": ["/voice"],
        "short_desc": "អានអត្ថបទ រូបភាព PDF ឬ Word (.docx) ជាសារសំឡេង",
        "usage": "/read <អត្ថបទ> ឬផ្ញើ Photo/PDF/.docx/.txt ភ្ជាប់ Caption «អាន» / «អានសង្ខេប» / «អាន ទំព័រទី ២» / «អាន ស្រី»",
        "example": "/read សួស្ដីអ្នកទាំងអស់គ្នា ឬ Reply «អាន» លើឯកសារ",
        "menu_visible": True,
        "priority": 20,
    },
    {
        "category": "live",
        "command": "/voices",
        "aliases": ["/setvoice", "/say", "/clone"],
        "short_desc": "ជ្រើសសំឡេងអាន & Clone សំឡេង (/voices, /setvoice, /say, /clone)",
        "usage": "/voices | /setvoice <ឈ្មោះ> | /say <អត្ថបទ> | /clone",
        "example": "/voices",
        "menu_visible": True,
        "priority": 25,
    },
    {
        "category": "live",
        "command": "/setvoice",
        "aliases": [],
        "short_desc": "កំណត់សំឡេងលំនាំដើមសម្រាប់ការអាន",
        "usage": "/setvoice <លេខកូដសំឡេង>",
        "example": "/setvoice female",
        "menu_visible": True,
        "priority": 26,
    },
    {
        "category": "live",
        "command": "/say",
        "aliases": [],
        "short_desc": "បញ្ជាឱ្យ Bot និយាយអត្ថបទជាសារសំឡេងភ្លាមៗ",
        "usage": "/say <អត្ថបទ>",
        "example": "/say សួស្តី! តើថ្ងៃនេះសុខសប្បាយជាទេ?",
        "menu_visible": True,
        "priority": 27,
    },
    {
        "category": "live",
        "command": "/clone",
        "aliases": [],
        "short_desc": "Clone សំឡេងពីសារសំឡេងគំរូ",
        "usage": "Reply /clone លើសារសំឡេង",
        "example": "/clone",
        "menu_visible": True,
        "priority": 28,
    },

    # --- Category: media ---
    {
        "category": "media",
        "command": "video_downloader",
        "aliases": ["🎬 ទាញយកវីដេអូគ្មាន Logo (HD)"],
        "short_desc": "ផ្ញើ Link TikTok, Facebook, YouTube, CapCut, Pinterest ➔ .mp4 HD",
        "usage": "ចម្លង Link វីដេអូផ្ញើចូលប្រអប់សារផ្ទាល់ (មិនបាច់ថែមពាក្យបញ្ជា)",
        "example": "https://www.tiktok.com/@.../video/...",
        "menu_visible": False,
        "priority": 10,
    },
    {
        "category": "media",
        "command": "/mp3",
        "aliases": [],
        "short_desc": "ទាញយកសំឡេង MP3 ពី Link វីដេអូ ឬស្វែងរកបទចម្រៀង",
        "usage": "/mp3 <YouTube Link ឬឈ្មោះបទ>",
        "example": "/mp3 https://youtu.be/...",
        "menu_visible": True,
        "priority": 15,
    },
    {
        "category": "media",
        "command": "/restore",
        "aliases": ["/stitch"],
        "short_desc": "ផ្គុំ និងស្ដារក្រដាសរហែក ១–១០ សន្លឹក ជារូបភាព & អត្ថបទស្អាត",
        "usage": "ផ្ញើរូបភាព + Caption «ផ្គុំក្រដាស» / /restore ឬវាយ /restore រួចផ្ញើ Album ១–១០ សន្លឹក",
        "example": "/restore",
        "menu_visible": True,
        "priority": 20,
    },
    {
        "category": "media",
        "command": "/img",
        "aliases": ["/image"],
        "short_desc": "បង្កើតរូបភាព AI កម្រិត HD ក្នុង ៥–១០ វិនាទី",
        "usage": "/img <ពាក្យបញ្ជាពិពណ៌នារូបភាព>",
        "example": "/img ប្រាសាទអង្គរវត្តពេលព្រឹកព្រលឹម",
        "menu_visible": True,
        "priority": 25,
    },
    {
        "category": "media",
        "command": "/video",
        "aliases": ["/vid"],
        "short_desc": "បង្កើតវីដេអូ AI (Veo / Image-to-Video)",
        "usage": "/video <ពាក្យបញ្ជា> (ឬ Reply លើរូបថត)",
        "example": "/video ទេសភាពថ្ងៃលិចលើសមុទ្រ",
        "menu_visible": True,
        "priority": 30,
    },
    {
        "category": "media",
        "command": "/excel",
        "aliases": ["/xlsx", "/excelclear", "/exceldone"],
        "short_desc": "បំពេញ និងបង្កើតតារាង Excel (.xlsx) ស្វ័យប្រវត្តិ",
        "usage": "ផ្ញើឯកសារ .xlsx ឬ /excel <ការពិពណ៌នា> (វាយ /excelclear ដើម្បីបញ្ចប់ Session)",
        "example": "/excel បង្កើតតារាងពិន្ទុសិស្ស ៥ នាក់",
        "menu_visible": True,
        "priority": 35,
    },
    {
        "category": "media",
        "command": "/excelclear",
        "aliases": ["/exceldone"],
        "short_desc": "បិទ និងសម្អាត Session ការងារ Excel បច្ចុប្បន្ន",
        "usage": "/excelclear ឬ /exceldone",
        "example": "/excelclear",
        "menu_visible": True,
        "priority": 36,
    },

    # --- Category: system ---
    {
        "category": "system",
        "command": "/start",
        "aliases": [],
        "short_desc": "ចាប់ផ្ដើម និងបង្ហាញការណែនាំសមត្ថភាពចម្បងរបស់ Bot",
        "usage": "/start",
        "example": "/start",
        "menu_visible": True,
        "priority": 10,
    },
    {
        "category": "system",
        "command": "/help",
        "aliases": [],
        "short_desc": "បង្ហាញម៉ឺនុយជំនួយ និងសមត្ថភាពទាំងអស់ (Dynamic Auto-Help)",
        "usage": "/help (រួមទាំងប៊ូតុងចុចមើលលម្អិតតាមផ្នែក)",
        "example": "/help",
        "menu_visible": True,
        "priority": 12,
    },
    {
        "category": "system",
        "command": "/model",
        "aliases": ["/mode"],
        "short_desc": "ប្ដូរម៉ូដែល AI (Auto / Flash / Thinking Pro)",
        "usage": "/model",
        "example": "/model",
        "menu_visible": True,
        "priority": 15,
    },
    {
        "category": "system",
        "command": "/vpn",
        "aliases": [],
        "short_desc": "ចុះឈ្មោះគណនី VPN ស្វ័យប្រវត្តិ និងស្រង់កូដ Config",
        "usage": "/vpn <link_server> [username] [password]",
        "example": "/vpn https://panel.example.com user123 pass123",
        "menu_visible": True,
        "priority": 20,
    },
    {
        "category": "system",
        "command": "/weather",
        "aliases": [],
        "short_desc": "ពិនិត្យព្យាករណ៍អាកាសធាតុតាមទីតាំង",
        "usage": "/weather [ឈ្មោះទីតាំង]",
        "example": "/weather ភ្នំពេញ",
        "menu_visible": True,
        "priority": 25,
    },
    {
        "category": "system",
        "command": "/setaddress",
        "aliases": [],
        "short_desc": "រក្សាទុកអាសយដ្ឋានផ្ទះសម្រាប់ពិនិត្យអាកាសធាតុ",
        "usage": "/setaddress <ឈ្មោះទីតាំង>",
        "example": "/setaddress សៀមរាប",
        "menu_visible": True,
        "priority": 26,
    },
    {
        "category": "system",
        "command": "/keystatus",
        "aliases": [],
        "short_desc": "ពិនិត្យស្ថានភាព Gemini API Keys & Cooldown Pool",
        "usage": "/keystatus",
        "example": "/keystatus",
        "menu_visible": True,
        "priority": 30,
    },
    {
        "category": "system",
        "command": "/myid",
        "aliases": [],
        "short_desc": "បង្ហាញលេខ Telegram Chat ID របស់អ្នក",
        "usage": "/myid",
        "example": "/myid",
        "menu_visible": True,
        "priority": 35,
    },
    {
        "category": "system",
        "command": "/autochat",
        "aliases": [],
        "short_desc": "បើក/បិទ ការសួរសុខទុក្ខប្រចាំថ្ងៃស្វ័យប្រវត្តិ (on/off)",
        "usage": "/autochat [on|off]",
        "example": "/autochat on",
        "menu_visible": True,
        "priority": 40,
    },
    {
        "category": "system",
        "command": "/carestatus",
        "aliases": ["/addcare", "/sendcare", "/testcare"],
        "short_desc": "គ្រប់គ្រង និងពិនិត្យប្រព័ន្ធផ្ញើសារសួរសុខទុក្ខ (/addcare, /sendcare, /testcare)",
        "usage": "/carestatus | /addcare <chat_id> | /sendcare | /testcare",
        "example": "/carestatus",
        "menu_visible": False,
        "priority": 45,
    },
    {
        "category": "system",
        "command": "/about",
        "aliases": [],
        "short_desc": "ព័ត៌មានអំពី Telegram Study Bot និងម៉ូដែលបច្ចុប្បន្ន",
        "usage": "/about",
        "example": "/about",
        "menu_visible": True,
        "priority": 50,
    },
    {
        "category": "system",
        "command": "/sync_menu",
        "aliases": [],
        "short_desc": "ធ្វើបច្ចុប្បន្នភាពម៉ឺនុយពាក្យបញ្ជា `/` របស់ Telegram ដោយផ្ទាល់",
        "usage": "/sync_menu",
        "example": "/sync_menu",
        "menu_visible": True,
        "priority": 55,
    },
]


# ---------------------------------------------------------------------------
# Normalization & Auto-Discovery (Layer 1 + Layer 2)
# ---------------------------------------------------------------------------

def _norm_cmd_key(cmd: str) -> str:
    txt = str(cmd or "").strip().lower()
    if txt.startswith("/"):
        txt = txt.split("@", 1)[0].split()[0]
    return txt


def _normalize_capability(
    item: Dict[str, Any],
    source: str = "base",
) -> Optional[Dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    raw_cmd = str(item.get("command") or "").strip()
    if not raw_cmd:
        return None
    cmd = raw_cmd.lower() if raw_cmd.startswith("/") else raw_cmd
    if cmd.startswith("/"):
        cmd = "/" + cmd.lstrip("/").split("@", 1)[0].split()[0]

    cat = str(item.get("category") or "other").strip().lower()
    if cat not in CATEGORY_TITLES:
        cat = "other"

    aliases_in = item.get("aliases") or []
    if isinstance(aliases_in, str):
        aliases_in = [aliases_in]
    aliases: List[str] = []
    for a in aliases_in:
        s = str(a or "").strip()
        if s and s.lower() != cmd.lower() and s not in aliases:
            aliases.append(s)

    setup_cmd = str(item.get("setup_cmd") or "").strip()
    if setup_cmd and setup_cmd.startswith("/"):
        setup_cmd = "/" + setup_cmd.lstrip("/").split("@", 1)[0].split()[0].lower()

    short_desc = str(item.get("short_desc") or "").strip() or f"ពាក្យបញ្ជា {cmd}"
    usage = str(item.get("usage") or "").strip() or cmd
    example = str(item.get("example") or "").strip() or cmd
    menu_visible = bool(item["menu_visible"]) if "menu_visible" in item else cmd.startswith("/")
    try:
        priority = int(item.get("priority", 50))
    except (TypeError, ValueError):
        priority = 50

    return {
        "category": cat,
        "command": cmd,
        "aliases": aliases,
        "setup_cmd": setup_cmd,
        "short_desc": short_desc,
        "usage": usage,
        "example": example,
        "menu_visible": menu_visible,
        "priority": priority,
        "source": source,
    }


def _file_declares_capabilities(file_path: str) -> bool:
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
        return "BOT_CAPABILITIES" in txt
    except Exception:
        return False


def discover_module_capabilities(
    extra_modules: Optional[Sequence[Any]] = None,
    base_dir: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Layer 1 Auto-Discovery:
    Safely inspects known & newly added Python modules for `BOT_CAPABILITIES = [...]`.
    Never crashes if any module is missing or raises during import.
    """
    discovered: List[Dict[str, Any]] = []
    seen_targets: Set[str] = set()
    scan_dir = base_dir or _PROJECT_DIR

    candidates: List[Any] = list(KNOWN_CAPABILITY_MODULES)

    # Dynamically discover any *.py file in workspace declaring BOT_CAPABILITIES
    if scan_dir and os.path.isdir(scan_dir):
        try:
            for fn in sorted(os.listdir(scan_dir)):
                if not fn.endswith(".py") or fn.startswith("_") or fn.startswith("test_"):
                    continue
                if fn in _EXCLUDED_MODULE_FILES:
                    continue
                mod_name = fn[:-3]
                if mod_name in KNOWN_CAPABILITY_MODULES:
                    continue
                fpath = os.path.join(scan_dir, fn)
                if _file_declares_capabilities(fpath):
                    candidates.append(mod_name)
        except Exception as e:
            print(f"[HelpRegistry DirScan Warning] {e}")

    if extra_modules:
        candidates.extend(extra_modules)

    for target in candidates:
        mod_obj = None
        mod_label = ""
        try:
            if isinstance(target, str):
                mod_label = target.strip()
                if not mod_label or mod_label in seen_targets:
                    continue
                seen_targets.add(mod_label)
                if mod_label in sys.modules:
                    mod_obj = sys.modules[mod_label]
                else:
                    mod_obj = importlib.import_module(mod_label)
            else:
                mod_obj = target
                mod_label = getattr(target, "__name__", f"custom_{id(target)}")
                if mod_label in seen_targets:
                    continue
                seen_targets.add(mod_label)
        except Exception:
            # Fail-safe: missing optional module (e.g. lesson_plan_engine) never breaks /help
            continue

        raw_caps = getattr(mod_obj, "BOT_CAPABILITIES", None)
        if not isinstance(raw_caps, (list, tuple)):
            continue
        for raw_item in raw_caps:
            norm = _normalize_capability(raw_item, source=f"module:{mod_label}")
            if norm:
                discovered.append(norm)

    return discovered


def scan_webhook_commands_from_source(bot_core_path: Optional[str] = None) -> List[str]:
    """
    Lightweight static extractor for `/command` handlers in `bot_core.py` (cached once per cold start).
    """
    global _WEBHOOK_SCAN_CACHE
    if bot_core_path is None and _WEBHOOK_SCAN_CACHE is not None:
        return list(_WEBHOOK_SCAN_CACHE)

    path = bot_core_path or os.path.join(_PROJECT_DIR, "bot_core.py")
    found: List[str] = []
    seen: Set[str] = set()
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            src = f.read()

        # Match explicit command checks: lower_cmd == "/...", lower_cmd.startswith("/..."), cmd in [...]
        patterns = (
            r'(?:lower_cmd|cmd)\s*(?:\.startswith\(|==|in\s*[\(\[])([^\n\):]+)',
            r'first_token\s*(?:==|in)\s*\{([^\}\n]+)\}',
        )
        cmd_literal_re = re.compile(r'["\'](/[a-z][a-z0-9_]{1,31})(?:@[^"\']*)?["\']')
        for pat in patterns:
            for match in re.finditer(pat, src):
                chunk = match.group(1)
                for lit in cmd_literal_re.findall(chunk):
                    if lit in _IGNORED_SCAN_COMMANDS or lit in seen:
                        continue
                    seen.add(lit)
                    found.append(lit)
    except Exception as e:
        print(f"[HelpRegistry WebhookScan Warning] {e}")

    if bot_core_path is None:
        _WEBHOOK_SCAN_CACHE = list(found)
    return found


def discover_webhook_commands(
    active_commands: Optional[Iterable[str]] = None,
    bot_core_path: Optional[str] = None,
) -> List[str]:
    """
    Layer 2 Safety Scan:
    Returns normalized active `/commands` from caller `active_commands` and/or `bot_core.py`.
    """
    raw_list: List[str] = []
    if active_commands is not None:
        raw_list.extend(str(c or "").strip() for c in active_commands)
    raw_list.extend(scan_webhook_commands_from_source(bot_core_path=bot_core_path))

    out: List[str] = []
    seen: Set[str] = set()
    for item in raw_list:
        cmd = _norm_cmd_key(item)
        if not cmd.startswith("/") or cmd in _IGNORED_SCAN_COMMANDS:
            continue
        bare = cmd[1:]
        if not _TG_COMMAND_NAME_RE.match(bare):
            continue
        if cmd not in seen:
            seen.add(cmd)
            out.append(cmd)
    return out


def build_capability_registry(
    active_commands: Optional[Iterable[str]] = None,
    extra_modules: Optional[Sequence[Any]] = None,
    base_dir: Optional[str] = None,
    bot_core_path: Optional[str] = None,
    include_webhook_scan: bool = True,
) -> List[Dict[str, Any]]:
    """
    Merges BASE_CAPABILITIES + Layer 1 (Module BOT_CAPABILITIES) + Layer 2 (Unregistered Webhook Commands).
    """
    merged_by_cmd: Dict[str, Dict[str, Any]] = {}

    for item in BASE_CAPABILITIES:
        norm = _normalize_capability(item, source="base")
        if norm:
            merged_by_cmd[_norm_cmd_key(norm["command"])] = norm

    # Layer 1 module declarations override/enrich matching base commands or add brand-new ones
    for mod_cap in discover_module_capabilities(extra_modules=extra_modules, base_dir=base_dir):
        key = _norm_cmd_key(mod_cap["command"])
        existing = merged_by_cmd.get(key)
        if existing:
            # Preserve merged aliases if any, prefer module's explicit text
            combined_aliases = list(mod_cap["aliases"])
            for al in existing.get("aliases", []):
                if al not in combined_aliases and al.lower() != mod_cap["command"].lower():
                    combined_aliases.append(al)
            mod_cap["aliases"] = combined_aliases
        merged_by_cmd[key] = mod_cap

    # Track every covered command, alias, and setup_cmd so Layer 2 catches only genuinely missing ones
    covered_cmds: Set[str] = set()
    for cap in merged_by_cmd.values():
        covered_cmds.add(_norm_cmd_key(cap["command"]))
        if cap.get("setup_cmd"):
            covered_cmds.add(_norm_cmd_key(cap["setup_cmd"]))
        for al in cap.get("aliases", []):
            if str(al).startswith("/"):
                covered_cmds.add(_norm_cmd_key(al))

    # Layer 2 auto-discovery of any active webhook command missing from registry
    if include_webhook_scan or active_commands is not None:
        scanned_cmds = (
            discover_webhook_commands(active_commands=active_commands, bot_core_path=bot_core_path)
            if include_webhook_scan
            else [_norm_cmd_key(c) for c in (active_commands or []) if _norm_cmd_key(c).startswith("/")]
        )
        for idx, cmd in enumerate(scanned_cmds):
            if cmd in covered_cmds:
                continue
            covered_cmds.add(cmd)
            merged_by_cmd[cmd] = {
                "category": "other",
                "command": cmd,
                "aliases": [],
                "setup_cmd": "",
                "short_desc": f"មុខងារថ្មី {cmd} (រកឃើញដោយស្វ័យប្រវត្តិពីប្រព័ន្ធ)",
                "usage": cmd,
                "example": cmd,
                "menu_visible": True,
                "priority": 100 + idx,
                "source": "webhook_scan",
            }

    caps = list(merged_by_cmd.values())
    cat_rank = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    caps.sort(key=lambda c: (cat_rank.get(c["category"], 99), c["priority"], c["command"]))
    return caps


# ---------------------------------------------------------------------------
# HTML Formatting & Safe Truncation (< 3800 chars, valid Telegram HTML)
# ---------------------------------------------------------------------------

def _fmt_cmd_badge(cap: Dict[str, Any], max_aliases: int = 3) -> str:
    cmd = cap["command"]
    all_aliases = list(cap.get("aliases") or [])
    setup_cmd = cap.get("setup_cmd") or ""
    if cmd.startswith("/"):
        slash_aliases = [a for a in all_aliases if str(a).startswith("/")]
        main_part = f"<code>{html.escape(cmd)}</code>"
        if slash_aliases and max_aliases > 0:
            al_str = ", ".join(f"<code>{html.escape(a)}</code>" for a in slash_aliases[:max_aliases])
            main_part += f" ({al_str})"
        if setup_cmd:
            main_part += f" + <code>{html.escape(setup_cmd)}</code>"
        return main_part
    # Non-slash core capability label
    label = all_aliases[0] if all_aliases else cmd
    return f"<b>{html.escape(label)}</b>"


def _close_open_html_tags(text: str) -> str:
    """Ensures every opened <b>, <i>, <code>, <u>, <s>, <pre> tag is closed properly."""
    stack: List[str] = []
    for match in _SAFE_TAG_PAIR_RE.finditer(text):
        full = match.group(0)
        tag = match.group(1).lower()
        if full.startswith("</"):
            if stack and stack[-1] == tag:
                stack.pop()
            elif tag in stack:
                idx = len(stack) - 1 - stack[::-1].index(tag)
                stack.pop(idx)
        else:
            stack.append(tag)
    closing = "".join(f"</{t}>" for t in reversed(stack))
    return text + closing


def ensure_safe_html_length(text: str, max_len: int = MAX_HELP_TEXT_CHARS) -> str:
    """
    Truncates Telegram HTML cleanly below `max_len` without breaking HTML entities or tags.
    """
    if len(text) <= max_len:
        return _close_open_html_tags(text)

    reserve = 48
    cutoff = max(100, max_len - reserve)
    # Walk backwards to nearest newline if close enough so we don't slice mid-line
    nl_pos = text.rfind("\n", 0, cutoff)
    if nl_pos > int(cutoff * 0.6):
        slice_txt = text[:nl_pos]
    else:
        slice_txt = text[:cutoff]

    # Do not leave dangling '<...' or '&...;' fragment
    last_lt = slice_txt.rfind("<")
    last_gt = slice_txt.rfind(">")
    if last_lt > last_gt:
        slice_txt = slice_txt[:last_lt]
    last_amp = slice_txt.rfind("&")
    last_semi = slice_txt.rfind(";")
    if last_amp > last_semi and (len(slice_txt) - last_amp) <= 10:
        slice_txt = slice_txt[:last_amp]

    closed = _close_open_html_tags(slice_txt.rstrip())
    suffix = "\n\n<i>... (ចុចប៊ូតុងតាមផ្នែកដើម្បីអានលម្អិត)</i>"
    if len(closed) + len(suffix) <= max_len:
        return closed + suffix
    return closed[:max_len]


def _group_by_category(registry: Sequence[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    grouped: Dict[str, List[Dict[str, Any]]] = {k: [] for k in CATEGORY_ORDER}
    for cap in registry:
        cat = cap.get("category", "other")
        grouped.setdefault(cat, []).append(cap)
    return grouped


def _compact_desc(text: str, limit: int = 58) -> str:
    t = re.sub(r"\s+", " ", str(text or "").strip())
    if len(t) <= limit:
        return t
    return t[: limit - 1].rstrip() + "…"


def _format_overview_block(
    grouped: Dict[str, List[Dict[str, Any]]],
    compact_limit: int = 62,
    max_non_lesson_aliases: int = 3,
) -> str:
    lines: List[str] = [
        "📖 <b>មជ្ឈមណ្ឌលជំនួយ និងសមត្ថភាពទាំងអស់របស់ Bot</b>",
        "",
        f"<b>1. {html.escape(CATEGORY_TITLES['lesson'])}</b>",
    ]
    for cap in grouped["lesson"]:
        if cap["command"].endswith("_setup") and any(
            c.get("setup_cmd") == cap["command"] for c in grouped["lesson"]
        ):
            continue
        desc = cap["short_desc"] if cap.get("source") != "base" else _compact_desc(cap["short_desc"], compact_limit)
        lines.append(f"• {_fmt_cmd_badge(cap)} — {html.escape(desc)}")
    lines.append(
        "💡 <i>ចំណាំ៖ ផ្ញើរូបមេរៀន ១–២ សន្លឹក + Caption ពាក្យបញ្ជាខាងលើ ដើម្បីទទួលបាន .docx + .pdf — រូបលំហាត់ធម្មតានឹងដោះស្រាយ KaTeX ដូចដើម។</i>"
    )

    summary_cats = [("2", "ai"), ("3", "live"), ("4", "media"), ("5", "system")]
    for num, ck in summary_cats:
        lines.append("")
        lines.append(f"<b>{num}. {html.escape(CATEGORY_TITLES[ck])}</b>")
        for cap in grouped[ck]:
            if ck == "live" and cap["command"] in ("/setvoice", "/say", "/clone"):
                continue
            if ck == "media" and cap["command"] in ("/excelclear", "/meeting_setup"):
                continue
            if ck == "system" and cap["command"] in ("/setaddress", "/carestatus", "/myid"):
                continue
            is_dynamic = cap.get("source") != "base"
            desc = _compact_desc(cap["short_desc"], compact_limit) if (not is_dynamic or compact_limit < 90) else cap["short_desc"]
            ma = 3 if cap["command"] in ("/restore", "/read", "/voices") else max_non_lesson_aliases
            lines.append(f"• {_fmt_cmd_badge(cap, max_aliases=ma)} — {html.escape(desc)}")

    if grouped["other"]:
        lines.append("")
        lines.append(f"<b>6. {html.escape(CATEGORY_TITLES['other'])}</b>")
        for cap in grouped["other"]:
            lines.append(f"• {_fmt_cmd_badge(cap)} — {html.escape(cap['short_desc'])}")

    lines.append("")
    lines.append("👇 <i>ចុចប៊ូតុងខាងក្រោមដើម្បីមើលឧទាហរណ៍ និងរបៀបប្រើលម្អិតតាមផ្នែក៖</i>")
    return "\n".join(lines)


def build_help_message(
    category: Optional[str] = None,
    active_commands: Optional[Iterable[str]] = None,
    extra_modules: Optional[Sequence[Any]] = None,
    base_dir: Optional[str] = None,
    bot_core_path: Optional[str] = None,
    include_webhook_scan: bool = True,
) -> str:
    """
    Builds HTML-formatted `/help` overview or category detail page strictly <= 3800 chars.
    """
    registry = build_capability_registry(
        active_commands=active_commands,
        extra_modules=extra_modules,
        base_dir=base_dir,
        bot_core_path=bot_core_path,
        include_webhook_scan=include_webhook_scan,
    )
    grouped = _group_by_category(registry)
    cat_key = (category or "home").strip().lower()

    if cat_key in ("home", "", "overview", "menu"):
        rendered = ""
        for lim, max_al in ((200, 3), (90, 3), (64, 3), (64, 1), (64, 0), (52, 0), (36, 0)):
            rendered = _format_overview_block(grouped, compact_limit=lim, max_non_lesson_aliases=max_al)
            if len(rendered) <= MAX_HELP_TEXT_CHARS:
                break
        return ensure_safe_html_length(rendered, max_len=MAX_HELP_TEXT_CHARS)

    if cat_key == "all":
        rendered_all = ""
        for lim, max_al in ((200, 3), (84, 3), (64, 2), (48, 1), (34, 0)):
            lines = ["📋 <b>បញ្ជីសមត្ថភាព និងពាក្យបញ្ជាទាំងអស់</b>"]
            for ck in CATEGORY_ORDER:
                items = grouped.get(ck) or []
                if not items:
                    continue
                lines.append("")
                lines.append(f"<b>{html.escape(CATEGORY_TITLES[ck])}</b>")
                for cap in items:
                    desc = _compact_desc(cap["short_desc"], lim) if lim < 180 else cap["short_desc"]
                    lines.append(f"• {_fmt_cmd_badge(cap, max_aliases=max_al)} — {html.escape(desc)}")
            rendered_all = "\n".join(lines)
            if len(rendered_all) <= MAX_HELP_TEXT_CHARS:
                return rendered_all
        return ensure_safe_html_length(rendered_all, max_len=MAX_HELP_TEXT_CHARS)

    if cat_key not in CATEGORY_TITLES:
        cat_key = "lesson"

    items = grouped.get(cat_key) or []
    title = CATEGORY_TITLES[cat_key]
    lines = [f"<b>{html.escape(title)}</b>", ""]
    if not items:
        lines.append("<i>មិនទាន់មានមុខងារក្នុងផ្នែកនេះនៅឡើយទេ។</i>")
    else:
        for cap in items:
            lines.append(f"▸ {_fmt_cmd_badge(cap)}")
            lines.append(f"  {html.escape(cap['short_desc'])}")
            lines.append(f"  • <b>របៀបប្រើ៖</b> {html.escape(cap['usage'])}")
            if cap.get("example") and cap["example"] != cap["command"]:
                lines.append(f"  • <b>ឧទាហរណ៍៖</b> <code>{html.escape(cap['example'])}</code>")
            lines.append("")
        if cat_key == "lesson":
            lines.append(
                "💡 <i>កំណត់ចំណាំ៖ ផ្ញើរូបភាពមេរៀន ១–២ សន្លឹកជាមួយ Caption ពាក្យបញ្ជាខាងលើ ដើម្បីទទួលបានទាំង .docx និង .pdf — រូបភាពលំហាត់ធម្មតានឹងដោះស្រាយលំហាត់ KaTeX ដូចដើម។</i>"
            )

    return ensure_safe_html_length("\n".join(lines), max_len=MAX_HELP_TEXT_CHARS)


def build_help_keyboard(
    category: Optional[str] = None,
    has_other: bool = False,
) -> Dict[str, Any]:
    """Builds Inline Keyboard markup with separate `help_cat:` prefix."""
    cat_key = (category or "home").strip().lower()
    if cat_key in ("home", "", "overview", "menu"):
        rows: List[List[Dict[str, str]]] = [
            [
                {"text": "📚 កិច្ចតែងការ", "callback_data": f"{HELP_CALLBACK_PREFIX}lesson"},
                {"text": "🧠 AI & លំហាត់", "callback_data": f"{HELP_CALLBACK_PREFIX}ai"},
            ],
            [
                {"text": "🎙️ សំឡេង & Live", "callback_data": f"{HELP_CALLBACK_PREFIX}live"},
                {"text": "🎬 វីដេអូ & ឯកសារ", "callback_data": f"{HELP_CALLBACK_PREFIX}media"},
            ],
            [
                {"text": "⚙️ ប្រព័ន្ធ & កំណត់", "callback_data": f"{HELP_CALLBACK_PREFIX}system"},
                {"text": "📋 បញ្ជីទាំងអស់", "callback_data": f"{HELP_CALLBACK_PREFIX}all"},
            ],
        ]
        if has_other:
            rows.append([{"text": "✨ មុខងារថ្មីៗផ្សេងទៀត", "callback_data": f"{HELP_CALLBACK_PREFIX}other"}])
        return {"inline_keyboard": rows}

    # Detail view navigation keyboard
    nav_buttons = [
        {"text": CATEGORY_SHORT_LABELS[k], "callback_data": f"{HELP_CALLBACK_PREFIX}{k}"}
        for k in ("lesson", "ai", "live", "media", "system")
        if k != cat_key
    ]
    rows = [nav_buttons[:2], nav_buttons[2:4]]
    if has_other and cat_key != "other":
        rows.append([{"text": "✨ មុខងារថ្មីៗ", "callback_data": f"{HELP_CALLBACK_PREFIX}other"}])
    rows.append([{"text": "⬅️ ត្រឡប់ទៅម៉ឺនុយ /help", "callback_data": f"{HELP_CALLBACK_PREFIX}home"}])
    return {"inline_keyboard": rows}


# ---------------------------------------------------------------------------
# Telegram Bot `/` Menu Auto-Sync (`setMyCommands`)
# ---------------------------------------------------------------------------

def _clean_tg_command_description(desc: str, cmd_name: str) -> str:
    txt = re.sub(r"\s+", " ", str(desc or "").strip())
    if len(txt) < 3:
        txt = f"ប្រើពាក្យបញ្ជា /{cmd_name}"
    if len(txt) > 256:
        txt = txt[:253].rstrip() + "..."
    return txt


def build_telegram_commands_payload(
    registry: Optional[Sequence[Dict[str, Any]]] = None,
    active_commands: Optional[Iterable[str]] = None,
    extra_modules: Optional[Sequence[Any]] = None,
    include_webhook_scan: bool = True,
) -> List[Dict[str, str]]:
    """
    Constructs valid Telegram `setMyCommands` JSON array (<= 100 entries, `[a-z0-9_]{1,32}`, desc 3..256).
    """
    caps = (
        list(registry)
        if registry is not None
        else build_capability_registry(
            active_commands=active_commands,
            extra_modules=extra_modules,
            include_webhook_scan=include_webhook_scan,
        )
    )

    commands_out: List[Dict[str, str]] = []
    seen_names: Set[str] = set()

    for cap in caps:
        if not cap.get("menu_visible", True):
            continue
        raw_cmd = str(cap.get("command") or "").strip()
        if not raw_cmd.startswith("/"):
            continue
        bare = raw_cmd.lstrip("/").split("@", 1)[0].split()[0].lower()
        if not _TG_COMMAND_NAME_RE.match(bare) or bare in seen_names:
            continue
        seen_names.add(bare)
        commands_out.append({
            "command": bare,
            "description": _clean_tg_command_description(cap.get("short_desc", ""), bare),
        })
        if len(commands_out) >= TELEGRAM_CMD_MENU_LIMIT:
            break

    return commands_out


def _sync_flag_path() -> str:
    return os.path.join(tempfile.gettempdir(), "commands_synced.flag")


def sync_telegram_commands(
    bot_token: str,
    active_commands: Optional[Iterable[str]] = None,
    extra_modules: Optional[Sequence[Any]] = None,
    force: bool = False,
    timeout: float = SYNC_TIMEOUT_SEC,
    flag_path: Optional[str] = None,
) -> Tuple[bool, int, str]:
    """
    Updates Telegram `/` bot command menu via `setMyCommands`.
    Caches payload SHA-256 hash in `/tmp/commands_synced.flag` so each cold-start/deploy
    only syncs once unless `force=True` or the command list changed.
    """
    token = str(bot_token or "").strip()
    if not token or token.upper().startswith("TEST"):
        return False, 0, "skipped_invalid_or_test_token"

    payload_cmds = build_telegram_commands_payload(
        active_commands=active_commands,
        extra_modules=extra_modules,
    )
    body_dict = {"commands": payload_cmds}
    body_bytes = json.dumps(body_dict, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    payload_hash = hashlib.sha256(body_bytes).hexdigest()
    fpath = flag_path or _sync_flag_path()

    with _SYNC_LOCK:
        if not force and os.path.exists(fpath):
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    cached = f.read().strip()
                if cached == payload_hash:
                    return True, len(payload_cmds), "cached_already_synced"
            except Exception:
                pass

        url = f"https://api.telegram.org/bot{token}/setMyCommands"
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
                raw_resp = resp.read().decode("utf-8", errors="ignore")
                parsed = json.loads(raw_resp or "{}")
                if parsed.get("ok"):
                    try:
                        with open(fpath, "w", encoding="utf-8") as f:
                            f.write(payload_hash)
                    except Exception:
                        pass
                    return True, len(payload_cmds), "synced"
                return False, len(payload_cmds), f"telegram_error:{parsed.get('description', raw_resp[:120])}"
        except Exception as e:
            return False, len(payload_cmds), f"http_error:{type(e).__name__}:{str(e)[:120]}"


def maybe_sync_commands_async(bot_token: str) -> None:
    """
    Triggers non-blocking background `setMyCommands` once per deployment/cold start.
    Safe against duplicate threads and test environments.
    """
    token = str(bot_token or "").strip()
    if not token or token.upper().startswith("TEST"):
        return

    fpath = _sync_flag_path()
    # Fast check without recomputing full registry when already synced in this container
    if os.path.exists(fpath):
        try:
            if time.time() - os.path.getmtime(fpath) < 3600.0:
                return
        except Exception:
            pass

    def _runner() -> None:
        try:
            sync_telegram_commands(token, force=False, timeout=SYNC_TIMEOUT_SEC, flag_path=fpath)
        except Exception as e:
            print(f"[HelpRegistry AsyncSync Warning] {e}")

    t = threading.Thread(target=_runner, name="tg-cmd-sync", daemon=True)
    t.start()


# ---------------------------------------------------------------------------
# Bot Webhook Dispatchers (`/help`, `/sync_menu`, `help_cat:` callback)
# ---------------------------------------------------------------------------

def handle_help_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "/help",
    active_commands: Optional[Iterable[str]] = None,
) -> None:
    """Handles `/help` cleanly with dynamic registry HTML + category buttons + lazy menu sync."""
    args = ""
    parts = (raw_text or "").strip().split(None, 1)
    if len(parts) > 1:
        args = parts[1].strip().lower()

    cat = args if args in CATEGORY_TITLES or args == "all" else "home"
    registry = build_capability_registry(active_commands=active_commands)
    has_other = any(c.get("category") == "other" for c in registry)
    msg_html = build_help_message(category=cat, active_commands=active_commands)
    kb = build_help_keyboard(category=cat, has_other=has_other)

    bot.send_message(
        chat_id,
        msg_html,
        reply_to_message_id=message_id,
        reply_markup=kb,
        parse_mode="HTML",
    )

    try:
        token = getattr(bot, "token", "") or os.environ.get("TELEGRAM_BOT_TOKEN", "")
        maybe_sync_commands_async(token)
    except Exception:
        pass


def handle_sync_menu_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    active_commands: Optional[Iterable[str]] = None,
) -> None:
    """Handles `/sync_menu` to force-update Telegram `/` menu commands and report status."""
    token = getattr(bot, "token", "") or os.environ.get("TELEGRAM_BOT_TOKEN", "")
    ok, count, detail = sync_telegram_commands(
        token,
        active_commands=active_commands,
        force=True,
        timeout=SYNC_TIMEOUT_SEC,
    )
    if ok:
        msg = (
            f"✅ បានធ្វើបច្ចុប្បន្នភាពម៉ឺនុយពាក្យបញ្ជា <code>/</code> របស់ Telegram ចំនួន <b>{count}</b> "
            f"ពាក្យបញ្ជាដោយជោគជ័យ! (<i>{html.escape(detail)}</i>)"
        )
    else:
        msg = (
            f"⚠️ មិនអាចធ្វើបច្ចុប្បន្នភាពម៉ឺនុយ <code>/</code> បានទេ ({count} ពាក្យបញ្ជា)៖ "
            f"<code>{html.escape(detail)}</code>"
        )
    bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")


def handle_help_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
    active_commands: Optional[Iterable[str]] = None,
) -> bool:
    """Handles `help_cat:<category>` inline button presses via editMessageText."""
    if not data.startswith(HELP_CALLBACK_PREFIX):
        return False

    cat = data[len(HELP_CALLBACK_PREFIX):].strip().lower() or "home"
    registry = build_capability_registry(active_commands=active_commands)
    has_other = any(c.get("category") == "other" for c in registry)
    msg_html = build_help_message(category=cat, active_commands=active_commands)
    kb = build_help_keyboard(category=cat, has_other=has_other)

    label = CATEGORY_SHORT_LABELS.get(cat, "📋 បញ្ជីទាំងអស់" if cat == "all" else "📖 ម៉ឺនុយ /help")
    bot.answer_callback_query(cq_id, text=label)

    if message_id:
        ok_edit = bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=msg_html,
            reply_markup=kb,
            parse_mode="HTML",
        )
        if not ok_edit:
            bot.send_message(chat_id, msg_html, reply_markup=kb, parse_mode="HTML")
    else:
        bot.send_message(chat_id, msg_html, reply_markup=kb, parse_mode="HTML")
    return True

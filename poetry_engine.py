"""
poetry_engine.py - Khmer Master Poetry Engine (10+ Meters + Telegram Quote Output)
=================================================================================
Standalone, zero-heavy-dependency module for the daily Vercel Telegram Bot (`C:\\Users\\PC\\DARA`).
Follows AGENTS.md strictly:
- Pure Python stdlib + lazy imports of `http_client`, `gemini_key_manager`, `model_config`,
  and `pc_queue_adapter` (fast cold start < 1ms).
- Declares `BOT_CAPABILITIES` for automatic discovery by `help_registry.py`.
- Pure Khmer Unicode (U+1780–U+17FF); blocks Lao, Thai, and Myanmar leakage.
- Zero `|` syllable markers ever emitted to Telegram.
- Uses `parse_mode="HTML"` with `html.escape()` and `<blockquote>...</blockquote>`.
- Never sends `thinkingConfig` to `*-lite` models.
- Never uses `exec()`/`eval()` and never logs/prints secrets or API keys.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import html as _html
import json
import os
import random
import re
import tempfile
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


# ---------------------------------------------------------------------------
# Auto-Discovery Metadata (`help_registry.py`) & Constants
# ---------------------------------------------------------------------------

POEM_CALLBACK_PREFIX = "poem:"
POEM_FORCE_REPLY_MARKER = "🪷 សូមវាយប្រធានបទកំណាព្យ"
ADDPOEM_FORCE_REPLY_MARKER = "📝 សូមផ្ញើគម្រូកំណាព្យថ្មី (/addpoem)"
CUSTOM_METERS_KV_PREFIX = "poetry:custom_meters:"
CUSTOM_METERS_TTL_SEC = 180 * 86400  # 180 days
MAX_CUSTOM_METERS_PER_CHAT = 12
MAX_STANZAS = 6
MIN_STANZAS = 1

BOT_CAPABILITIES = [
    {
        "category": "ai",
        "command": "/poem",
        "aliases": ["/poetry", "/kumnap", "/konap"],
        "short_desc": "តែងកំណាព្យខ្មែរ ១០+ បទតាមក្បួន (Telegram Quote)",
        "usage": "/poem <ឈ្មោះបទ> <ប្រធានបទ> [ចំនួនវគ្គ] ឬវាយ /poem ដើម្បីបើកម៉ឺនុយ",
        "example": "/poem បទពាក្យ៧ គុណម្ដាយ ២វគ្គ",
        "menu_visible": True,
        "priority": 25,
    },
    {
        "category": "ai",
        "command": "/poems",
        "aliases": ["/poemlist", "/poemrules", "/poem_meters", "/meters"],
        "short_desc": "មើលបញ្ជី ក្បួន និងគម្រូកំណាព្យខ្មែរទាំង ១០+ បទ",
        "usage": "/poems ឬ /poemrules [ឈ្មោះបទ]",
        "example": "/poems",
        "menu_visible": True,
        "priority": 26,
    },
    {
        "category": "ai",
        "command": "/poemdiag",
        "aliases": [],
        "short_desc": "ពិនិត្យស្ថានភាព Khmer Poetry Engine",
        "usage": "/poemdiag",
        "example": "/poemdiag",
        "menu_visible": False,
        "priority": 28,
    },
    {
        "category": "ai",
        "command": "/addpoem",
        "aliases": [],
        "short_desc": "រក្សាទុកគម្រូបទកំណាព្យផ្ទាល់ខ្លួនបន្ថែម",
        "usage": "/addpoem <ឈ្មោះបទ> | <កំណាព្យគម្រូ>",
        "example": "/addpoem បទកំណាព្យថ្មី | ឃ្លាទី១...",
        "menu_visible": False,
        "priority": 27,
    },
]

_KHMER_TO_ARABIC = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
_ARABIC_TO_KHMER = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
_ZW_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_KHMER_CHAR_RE = re.compile(r"[\u1780-\u17FF]")
_LAO_THAI_MYANMAR_RE = re.compile(r"[\u0E00-\u0E7F\u0E80-\u0EFF\u1000-\u109F]")
_PUNCT_STRIP_RE = re.compile(r"[។៕៖ៗ៘៙៚«»\"'“”‘’()\[\]{}.,!?;:~`—–\-_/\\|]+")
_KHMER_CHUNK_RE = re.compile(r"[\u1780-\u17FF]+")
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


# ---------------------------------------------------------------------------
# All 10 Khmer Traditional Poetry Meters (`POETRY_METERS`)
# ---------------------------------------------------------------------------

POETRY_METERS: Dict[str, Dict[str, Any]] = {
    "peak_bram_pi": {
        "key": "peak_bram_pi",
        "name_kh": "បទពាក្យ ៧",
        "aliases": ["ពាក្យ៧", "ពាក្យ ៧", "ពាក្យ7", "ពាក្យ 7", "peak 7", "peak7", "7"],
        "line_syllables": [7, 7, 7, 7],
        "rhythm": ["4-3", "4-3", "4-3", "4-3"],
        "rhyme_pairs": [(0, 6, 1, 3), (1, 6, 2, 6), (2, 6, 3, 3)],
        "cross_stanza_links": [(3, 6, 1, 6), (3, 6, 2, 6), (3, 6, 3, 3)],
        "rhyme_desc": "1.7↔2.4, 2.7↔3.7↔4.4 | ឆ្លងវគ្គ៖ 4.7↔2.7(វគ្គថ្មី)",
        "exemplar_title": "ពន្លឺនៃការសិក្សា",
        "exemplar": (
            "ខិតខំប្រឹងប្រែង ស្វះស្វែងរៀន\n"
            "វិជ្ជាដូចទៀន មានតម្លៃ\n"
            "សន្សំចំណេះ ចេះកែខៃ\n"
            "ជីវិតថ្លាថ្លៃ លូតលាស់ឡើង ។\n\n"
            "សិក្សាត្រិះរិះ ពិនិត្យគិត\n"
            "បំបាត់ងងឹត ពិតថ្កុំថ្កើង\n"
            "រៀនដឹងរៀនប្រឹង ជួយជាតិយើង\n"
            "មោះមុតឈានជើង ឆ្ពោះរុងរឿង ។"
        ),
        "note": "ទទួលស្គាល់ពាក្យពិសេស «តម្លៃ» ចុង -ai ជាមួយ «ខៃ/ថ្លៃ»។ ពេលតែងថ្មីសូមរក្សា register អ/អ៊ ឱ្យស៊ីសង្វាក់គ្នា។",
        "craft_note": "ចង្វាក់ 4-3 រលូន ផ្ទួន «រៀនដឹងរៀនប្រឹង» រណ្ដំ «ប្រឹងប្រែង/ស្វះស្វែង/ថ្លាថ្លៃ» អត្ថរូប «ទៀន/ពន្លឺ/ឈានជើង»។",
    },
    "kakakati": {
        "key": "kakakati",
        "name_kh": "បទកាកគតិ",
        "aliases": ["កាកគតិ", "កាក", "kakakati", "kakkati"],
        "line_syllables": [4, 4, 4, 4, 4, 4, 4],
        "rhythm": ["2-2", "2-2", "2-2", "2-2", "2-2", "2-2", "2-2"],
        "rhyme_pairs": [
            (0, 3, 1, 3),
            (1, 3, 2, 1),
            (2, 3, 4, 3),
            (4, 3, 5, 3),
            (5, 3, 6, 1),
            (3, 3, 4, 1),
        ],
        "cross_stanza_links": [(6, 3, 2, 3), (6, 3, 4, 3), (6, 3, 5, 3), (6, 3, 6, 1)],
        "rhyme_desc": "1.4↔2.4↔3.2, 3.4↔5.4↔6.4↔7.2, 4.4↔5.2 | ឆ្លងវគ្គ៖ 7.4↔3.4(វគ្គថ្មី)",
        "exemplar_title": "វិជ្ជាជួយប្រាណ",
        "exemplar": (
            "ត្រិះរិះពិនិត្យ\n"
            "ខិតខំផ្ចង់គិត\n"
            "ជីវិតថ្លាថ្លៃ\n"
            "រៀនសូត្រប្រឹងប្រែង\n"
            "ស្វះស្វែងកែខៃ\n"
            "លូតលាស់រាល់ថ្ងៃ\n"
            "ស្នាដៃសុសសាយ ។\n\n"
            "វិជ្ជាជួយប្រាណ\n"
            "នាំបានសុខសាន្ត\n"
            "ក្សេមក្សាន្តស្រស់ស្រាយ\n"
            "សន្សំចំណេះ\n"
            "មិនចេះនឿយណាយ\n"
            "ឈ្វេងយល់វែងឆ្ងាយ\n"
            "ប្រែក្លាយរុងរឿង ។"
        ),
        "note": "បទកាកគតិ ៧ ឃ្លា ក្នុង ១ វគ្គ ឃ្លានីមួយៗ ៤ ព្យាង្គ មានចួនណែងណងឆ្លងឃ្លាយ៉ាងពីរោះ។",
        "craft_note": "រណ្ដំ «ថ្លាថ្លៃ/ប្រឹងប្រែង/ស្វះស្វែង/សុខសាន្ត/ក្សេមក្សាន្ត/ស្រស់ស្រាយ/សុសសាយ»។",
    },
    "phuchong_lila": {
        "key": "phuchong_lila",
        "name_kh": "បទភុជង្គលីលា",
        "aliases": ["ភុជង្គលីលា", "ភុជង្គ", "phuchong", "phuchong_lila"],
        "line_syllables": [6, 4, 4],
        "rhythm": ["2-2-2", "2-2", "2-2"],
        "rhyme_pairs": [(0, 5, 1, 3), (1, 3, 2, 1)],
        "cross_stanza_links": [(2, 3, 0, 5), (2, 3, 1, 3), (2, 3, 2, 1)],
        "rhyme_desc": "1.6↔2.4↔3.2 | ឆ្លងវគ្គ៖ 3.4↔1.6↔2.4↔3.2(វគ្គថ្មី)",
        "exemplar_title": "មាគ៌ាបញ្ញា",
        "exemplar": (
            "សិក្សាឧស្សាហ៍ប្រឹងប្រែង\n"
            "រុករកស្វះស្វែង\n"
            "ឥតក្រែងនឿយណាយ ។\n\n"
            "បញ្ញាភ្លឺថ្លាត្រួសត្រាយ\n"
            "ជីវិតស្រស់ស្រាយ\n"
            "ប្រែក្លាយថ្កើងថ្កាន ។"
        ),
        "note": "បទភុជង្គលីលា ៣ ឃ្លា៖ [6, 4, 4] ព្យាង្គ ស្រាល រណ្ដំ ដូចដំណើរនាគរាជ។",
        "craft_note": "ចួនតគ្នាជាប់ជួន 1.6↔2.4↔3.2 និងឆ្លងវគ្គ 3.4↔1.6។",
    },
    "peak_bram_bei": {
        "key": "peak_bram_bei",
        "name_kh": "បទពាក្យ ៨",
        "aliases": ["ពាក្យ៨", "ពាក្យ ៨", "ពាក្យ8", "ពាក្យ 8", "peak 8", "peak8", "8"],
        "line_syllables": [8, 8, 8, 8],
        "rhythm": ["3-2-3", "3-2-3", "3-2-3", "3-2-3"],
        "rhyme_pairs": [(1, 7, 2, 7)],
        "rhyme_alt_pairs": [
            (0, 7, [(1, 2), (1, 4)]),
            (2, 7, [(3, 2), (3, 4)]),
        ],
        "cross_stanza_links": [(3, 7, 1, 7), (3, 7, 2, 7)],
        "rhyme_desc": "1.8↔2.3(ឬ2.5), 2.8↔3.8↔4.3(ឬ4.5) | ឆ្លងវគ្គ៖ 4.8↔2.8(វគ្គថ្មី)",
        "exemplar_title": "គុណតម្លៃនៃការសិក្សា",
        "exemplar": (
            "ពេលសិក្សា ផ្ចិតផ្ចង់ ត្រងត្រាប់ស្ដាប់\n"
            "តាមក្បួនច្បាប់ គ្រូប្រាប់ ត្រិះរិះគិត\n"
            "ខំសន្សំ ចំណេះ ចេះពិនិត្យ\n"
            "ជួយជីវិត លូតលាស់ ឱ្យភ្លឺស្វាង ។\n\n"
            "ស្វែងបញ្ញា ថ្លៃថ្លា ព្យាយាមប្រឹង\n"
            "ឈ្វេងយល់ដឹង ថ្លឹងថ្លែង ជាសំអាង\n"
            "ដើរលើផ្លូវ ត្រឹមត្រូវ ដ៏ស្រឡាង\n"
            "រួមកសាង ទឹកដី ឱ្យល្បីល្បាញ ។"
        ),
        "note": "ចង្វាក់ 3-2-3 សម្បូរចួនក្នុងឃ្លា (ច្បាប់↔ប្រាប់, ផ្លូវ↔ត្រូវ, ចំណេះ↔ចេះ)។",
        "craft_note": "រណ្ដំ «ផ្ចិតផ្ចង់/ត្រងត្រាប់/ត្រិះរិះ/ថ្លឹងថ្លែង/លូតលាស់/ល្បីល្បាញ»។",
    },
    "bathyavatt": {
        "key": "bathyavatt",
        "name_kh": "បទបឋ្យាវត្ត",
        "aliases": ["បឋ្យាវត្ត", "បឋ្យា", "bathyavatt", "bathyavat"],
        "line_syllables": [8, 8, 8, 8],
        "rhythm": ["4-4", "4-4", "4-4", "4-4"],
        "rhyme_pairs": [(0, 7, 1, 3), (1, 7, 2, 7), (2, 7, 3, 3)],
        "cross_stanza_links": [(3, 7, 1, 7), (3, 7, 2, 7), (3, 7, 3, 3)],
        "rhyme_desc": "1.8↔2.4, 2.8↔3.8↔4.4 | ឆ្លងវគ្គ៖ 4.8↔2.8(វគ្គថ្មី)",
        "exemplar_title": "ប្រទីបវិជ្ជា",
        "exemplar": (
            "សិក្សាត្រិះរិះ ប្រឹងប្រែងផ្ចិតផ្ចង់\n"
            "រៀនសូត្រស្មោះត្រង់ ស្វះស្វែងយល់ន័យ\n"
            "សន្សំចំណេះ ចេះដឹងគ្រប់វ័យ\n"
            "ទទួលជោគជ័យ ជីវិតសុខសាន្ត ។\n\n"
            "ប្រាជ្ញាថ្លៃថ្លា វែកញែកពិនិត្យ\n"
            "ថ្លឹងថ្លែងការពិត ជួយទ្រទ្រង់ប្រាណ\n"
            "មោះមុតកសាង ជាតិឱ្យថ្កើងថ្កាន\n"
            "ល្បីល្បាញសព្វស្ថាន លូតលាស់រុងរឿង ។"
        ),
        "note": "បទបឋ្យាវត្ត ៤ ឃ្លា × ៨ ព្យាង្គ ចង្វាក់ 4-4 រឹងមាំ ថ្លៃថ្នូរ។",
        "craft_note": "អត្ថរូប «ប្រទីប» រណ្ដំ «វែកញែក/ថ្លឹងថ្លែង/ទ្រទ្រង់/ថ្កើងថ្កាន/ល្បីល្បាញ»។",
    },
    "peak_buon": {
        "key": "peak_buon",
        "name_kh": "បទពាក្យ ៤",
        "aliases": ["ពាក្យ៤", "ពាក្យ ៤", "ពាក្យ4", "ពាក្យ 4", "peak 4", "peak4", "4"],
        "line_syllables": [4, 4, 4, 4],
        "rhythm": ["2-2", "2-2", "2-2", "2-2"],
        "rhyme_pairs": [(0, 3, 1, 1), (1, 3, 2, 3), (2, 3, 3, 1)],
        "cross_stanza_links": [(3, 3, 1, 3), (3, 3, 2, 3), (3, 3, 3, 1)],
        "rhyme_desc": "1.4↔2.2, 2.4↔3.4↔4.2 | ឆ្លងវគ្គ៖ 4.4↔2.4(វគ្គថ្មី)",
        "exemplar_title": "គ្រឹះនៃការសិក្សា",
        "exemplar": (
            "ត្រងត្រាប់ចងចាំ\n"
            "គ្រូផ្ដាំផ្ចង់គិត\n"
            "ត្រិះរិះពិនិត្យ\n"
            "ជីវិតថ្លាថ្លៃ ។\n\n"
            "សន្សំចំណេះ\n"
            "រៀនចេះកែច្នៃ\n"
            "វែកញែករាល់ថ្ងៃ\n"
            "ស្នាដៃរុងរឿង ។"
        ),
        "note": "បទពាក្យ ៤ ខ្លី ណែន មុតស្រួច ងាយចងចាំ។",
        "craft_note": "ចង្វាក់ 2-2 ឆាប់រហ័ស រណ្ដំ «ត្រងត្រាប់/ចងចាំ/ត្រិះរិះ/ថ្លាថ្លៃ/វែកញែក»។",
    },
    "peak_pram_muoy": {
        "key": "peak_pram_muoy",
        "name_kh": "បទពាក្យ ៦",
        "aliases": ["ពាក្យ៦", "ពាក្យ ៦", "ពាក្យ6", "ពាក្យ 6", "peak 6", "peak6", "6"],
        "line_syllables": [6, 6, 6, 6],
        "rhythm": ["2-2-2", "2-2-2", "2-2-2", "2-2-2"],
        "rhyme_pairs": [(0, 5, 1, 1), (1, 5, 2, 5), (2, 5, 3, 1)],
        "cross_stanza_links": [(3, 5, 1, 5), (3, 5, 2, 5), (3, 5, 3, 1)],
        "rhyme_desc": "1.6↔2.2, 2.6↔3.6↔4.2 | ឆ្លងវគ្គ៖ 4.6↔2.6(វគ្គថ្មី)",
        "exemplar_title": "គន្លងវិជ្ជា",
        "exemplar": (
            "សិក្សា ឧស្សាហ៍ ផ្ចិតផ្ចង់\n"
            "ស្មោះត្រង់ ត្រងត្រាប់ រិះគិត\n"
            "ស្វះស្វែង វែកញែក ពិនិត្យ\n"
            "ជីវិត លូតលាស់ ភ្លឺស្វាង ។\n\n"
            "ខិតខំ សន្សំ ចំណេះ\n"
            "រៀនចេះ ទុកជា សំអាង\n"
            "ឆ្ពោះទៅ ផ្លូវត្រូវ ស្រឡាង\n"
            "កសាង ស្នាដៃ ថ្លៃថ្លា ។"
        ),
        "note": "បទពាក្យ ៦ តាមទម្រង់ព្យាង្គពិត 2-2-2។",
        "craft_note": "ចួនក្នុងឃ្លា «ខំ↔សំ, ទៅ↔ផ្លូវ↔ត្រូវ» និងរណ្ដំ «ផ្ចិតផ្ចង់/ត្រងត្រាប់/ស្វះស្វែង/វែកញែក»។",
    },
    "peak_bram_buon": {
        "key": "peak_bram_buon",
        "name_kh": "បទពាក្យ ៩",
        "aliases": ["ពាក្យ៩", "ពាក្យ ៩", "ពាក្យ9", "ពាក្យ 9", "peak 9", "peak9", "9"],
        "line_syllables": [9, 9, 9, 9],
        "rhythm": ["3-3-3", "3-3-3", "3-3-3", "3-3-3"],
        "rhyme_pairs": [(0, 8, 1, 2), (1, 8, 2, 8), (2, 8, 3, 2)],
        "cross_stanza_links": [(3, 8, 1, 8), (3, 8, 2, 8), (3, 8, 3, 2)],
        "rhyme_desc": "1.9↔2.3, 2.9↔3.9↔4.3 | ឆ្លងវគ្គ៖ 4.9↔2.9(វគ្គថ្មី)",
        "exemplar_title": "មាគ៌ាពាក្យប្រាំបួន (គម្រូ 3-3-3)",
        "exemplar": (
            "ពេលព្រឹករះ ជះពន្លឺ សែនស្រស់ស្រាយ\n"
            "ខ្យល់បក់ឆ្ងាយ ដួងចិត្តគិត រិះពិនិត្យ\n"
            "ខំដើរទៅ លើផ្លូវត្រូវ តាមការពិត\n"
            "ជួយជីវិត ឱ្យប្រាណរីក រាយសុខសាន្ត ។\n\n"
            "រាល់ដំណើរ ដើរឆ្ពោះទៅ យ៉ាងស្មោះត្រង់\n"
            "ចិត្តផ្ចិតផ្ចង់ រួមកសាង ឱ្យថ្កើងថ្កាន\n"
            "ទោះនឿយហត់ ក៏តស៊ូ គ្រប់សព្វស្ថាន\n"
            "ឆ្លងផុតបាន នាំជីវិត ឱ្យរុងរឿង ។"
        ),
        "note": "បទពាក្យ ៩ ពិត 9 ព្យាង្គ/ឃ្លា ចង្វាក់ 3-3-3។ (ប្រសិនបើចង់បាន 6 ព្យាង្គ/ឃ្លា សូមហៅ «បទពាក្យ ៦»)",
        "craft_note": "រណ្ដំ 3-3-3 ស៊ីសង្វាក់ ចួនក្នុងឃ្លា «រះ↔ជះ, ទៅ↔ផ្លូវ↔ត្រូវ» និងរណ្ដំ «ផ្ចិតផ្ចង់/សុខសាន្ត/ថ្កើងថ្កាន/រុងរឿង»។",
    },
    "bantol_kak": {
        "key": "bantol_kak",
        "name_kh": "បទបន្ទោលកាក",
        "aliases": ["បន្ទោលកាក", "បន្ទោល", "bantol_kak", "bantol"],
        "line_syllables": [6, 4, 6, 4],
        "rhythm": ["2-2-2", "2-2", "2-2-2", "2-2"],
        "rhyme_pairs": [(0, 5, 1, 1), (1, 3, 2, 5), (2, 5, 3, 1)],
        "cross_stanza_links": [(3, 3, 1, 3), (3, 3, 2, 5), (3, 3, 3, 1)],
        "rhyme_desc": "1.6↔2.2, 2.4↔3.6↔4.2 | ឆ្លងវគ្គ៖ 4.4↔2.4(វគ្គថ្មី)",
        "exemplar_title": "ស្មារតីសិក្សា",
        "exemplar": (
            "សិក្សា ត្រងត្រាប់ ចងចាំ\n"
            "គ្រូផ្ដាំ ផ្ចង់គិត\n"
            "ត្រិះរិះ វែកញែក ពិនិត្យ\n"
            "ជីវិត ស្រស់ស្រាយ ។\n\n"
            "អំណត់ សន្សំ ចំណេះ\n"
            "រៀនចេះ ត្រួសត្រាយ\n"
            "ប្រឹងប្រែង ឈ្វេងយល់ វែងឆ្ងាយ\n"
            "ប្រែក្លាយ រុងរឿង ។"
        ),
        "note": "បទបន្ទោលកាក ៤ ឃ្លា៖ [6, 4, 6, 4] ចង្វាក់ 2-2-2 / 2-2 / 2-2-2 / 2-2។",
        "craft_note": "វែងខ្លីឆ្លាស់គ្នាទន់ភ្លន់ រណ្ដំ «ត្រងត្រាប់/ចងចាំ/វែកញែក/ស្រស់ស្រាយ/ត្រួសត្រាយ»។",
    },
    "pumnol": {
        "key": "pumnol",
        "name_kh": "បទពំនោល",
        "aliases": ["ពំនោល", "pumnol"],
        "line_syllables": [6, 4, 6],
        "rhythm": ["2-2-2", "2-2", "2-2-2"],
        "rhyme_pairs": [(0, 5, 1, 3), (1, 3, 2, 1)],
        "cross_stanza_links": [(2, 5, 0, 5), (2, 5, 1, 3), (2, 5, 2, 1)],
        "rhyme_desc": "1.6↔2.4↔3.2 | ឆ្លងវគ្គ៖ 3.6↔1.6↔2.4↔3.2(វគ្គថ្មី)",
        "exemplar_title": "ផ្លែផ្កានៃការសិក្សា",
        "exemplar": (
            "សិក្សា ឧស្សាហ៍ ផ្ចង់គិត\n"
            "ត្រិះរិះ ពិនិត្យ\n"
            "ជីវិត លូតលាស់ ស្រស់ស្រាយ ។\n\n"
            "ប្រឹងប្រែង ស្វះស្វែង ត្រួសត្រាយ\n"
            "ឈ្វេងយល់ វែងឆ្ងាយ\n"
            "ប្រែក្លាយ ទឹកដី ល្បីល្បាញ ។"
        ),
        "note": "បទពំនោល ៣ ឃ្លា៖ [6, 4, 6] ស័ក្តិសមសម្រាប់កំណាព្យអប់រំ ឬសង្ខេបខ្លឹមសារ។",
        "craft_note": "ចួនតគ្នារលូន 1.6↔2.4↔3.2 និងឆ្លងវគ្គ 3.6↔1.6↔2.4↔3.2។",
    },
}

# Explicit alias for strict 10-meter rhyme & syllable rule table
POETRY_RULES: Dict[str, Dict[str, Any]] = POETRY_METERS

METER_ORDER: Tuple[str, ...] = (
    "peak_bram_pi",
    "kakakati",
    "phuchong_lila",
    "peak_bram_bei",
    "bathyavatt",
    "peak_buon",
    "peak_pram_muoy",
    "peak_bram_buon",
    "bantol_kak",
    "pumnol",
)


# ---------------------------------------------------------------------------
# Pure Khmer Unicode & Text Cleaning Helpers
# ---------------------------------------------------------------------------

def has_unexpected_script(text: str) -> bool:
    """Returns True if Lao, Thai, or Myanmar characters leak into output."""
    return bool(_LAO_THAI_MYANMAR_RE.search(text or ""))


def clean_incoming_text(text: str) -> str:
    """
    Strips outer copy-paste wrappers around an incoming Telegram message BEFORE
    slash-command and natural-poetry intent detection:
    - `` `/poems` `` -> `/poems`
    - ```...``` -> ...
    - `"..."`, `'...'`, `“...”`, `‘...’`, `«...»` -> ...
    Does NOT strip inline backticks inside normal multi-sentence messages.
    """
    s = _ZW_RE.sub("", str(text or "")).strip()
    if not s:
        return ""
    for _ in range(4):
        prev = s
        if len(s) >= 6 and s.startswith("```") and s.endswith("```"):
            inner = s[3:-3].strip()
            # Drop optional single language tag line on fenced block
            if inner and "\n" in inner:
                first_ln, rest = inner.split("\n", 1)
                if re.fullmatch(r"[a-zA-Z0-9_-]{1,16}", first_ln.strip()):
                    inner = rest.strip()
            s = inner
        elif len(s) >= 2 and s[0] == "`" and s[-1] == "`":
            s = s[1:-1].strip()
        elif len(s) >= 2 and (s[0], s[-1]) in (
            ('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’"), ("«", "»"),
        ):
            s = s[1:-1].strip()
        if s == prev:
            break
    return s


def strip_syllable_markers(text: str) -> str:
    """Removes any accidental `|` markers and zero-width artifacts before Telegram delivery."""
    cleaned = _ZW_RE.sub("", str(text or ""))
    cleaned = cleaned.replace("|", " ")
    # Collapse excess spaces per line without breaking stanza blank lines
    out_lines: List[str] = []
    for ln in cleaned.splitlines():
        s = re.sub(r"[ \t]{2,}", " ", ln).strip()
        out_lines.append(s)
    # Collapse 3+ consecutive newlines to 2
    joined = "\n".join(out_lines).strip()
    return re.sub(r"\n{3,}", "\n\n", joined)


def _strip_khmer_word(word: str) -> str:
    return _PUNCT_STRIP_RE.sub("", _ZW_RE.sub("", word or "")).strip()


def apply_rhythm_spacing(line: str, rhythm_spec: str) -> str:
    """
    Ensures poetic rhythm spacing (e.g. `4-3`, `3-2-3`, `4-4`, `2-2-2`, `3-3-3`)
    when the line's syllable count matches the meter. Preserves trailing `។`.
    Never emits `|`.
    """
    clean = strip_syllable_markers(line).strip()
    if not clean:
        return ""
    has_khan = clean.endswith("។")
    body = re.sub(r"\s*។+\s*$", "", clean).strip()
    if not rhythm_spec or "-" not in rhythm_spec:
        return f"{body} ។" if has_khan else body

    try:
        groups = [int(g) for g in rhythm_spec.split("-") if g.strip().isdigit()]
    except Exception:
        return f"{body} ។" if has_khan else body
    if len(groups) <= 1 or sum(groups) <= 4:
        return f"{body} ។" if has_khan else body

    syls = split_khmer_syllables(body)
    if len(syls) != sum(groups):
        return f"{body} ។" if has_khan else body

    # If already spaced into exact number of groups with matching syllable counts, keep author's spacing
    parts = [p for p in body.split() if p]
    if len(parts) == len(groups) and [count_khmer_syllables(p) for p in parts] == groups:
        return f"{' '.join(parts)} ។" if has_khan else " ".join(parts)

    # Preserve explicit multi-segment spacing if mismatched so `validate_hemistich_segments` flags it
    if len(parts) >= 2:
        return f"{' '.join(parts)} ។" if has_khan else " ".join(parts)

    # Otherwise (unspaced single-chunk line with exact syllable count) insert rhythm caesuras cleanly
    spaced_groups: List[str] = []
    pos = 0
    for g in groups:
        spaced_groups.append("".join(syls[pos:pos + g]))
        pos += g
    spaced = " ".join(spaced_groups)
    return f"{spaced} ។" if has_khan else spaced


def normalize_stanza_punctuation(stanzas: List[List[str]], meter_key: Optional[str] = None) -> List[List[str]]:
    """
    Applies exact rhythm spacing per line and ensures every stanza ends with ` ។`
    while intermediate lines have no dangling `។` or duplicate `។ ។`.
    """
    meter = POETRY_METERS.get(meter_key or "") if meter_key else None
    rhythms: List[str] = list(meter.get("rhythm", [])) if meter else []
    out: List[List[str]] = []
    for st in stanzas:
        cleaned_st: List[str] = []
        valid_lines = [strip_syllable_markers(ln) for ln in st if strip_syllable_markers(ln)]
        for idx, ln in enumerate(valid_lines):
            base = re.sub(r"\s*។+\s*$", "", ln).strip()
            r_spec = rhythms[idx] if idx < len(rhythms) else ""
            formatted = apply_rhythm_spacing(base, r_spec) if r_spec else base
            if idx == len(valid_lines) - 1:
                formatted = re.sub(r"\s*។+\s*$", "", formatted).strip() + " ។"
            else:
                formatted = re.sub(r"\s*។+\s*$", "", formatted).strip()
            cleaned_st.append(formatted)
        if cleaned_st:
            out.append(cleaned_st)
    return out


# ---------------------------------------------------------------------------
# Khmer Syllable Counter (`COMMON_SYLLABLE_DICT` + Phonetic Splitter)
# ---------------------------------------------------------------------------

COMMON_SYLLABLE_DICT: Dict[str, List[str]] = {
    # All core words from the 10 exemplars + everyday poetic vocabulary
    "ខិតខំ": ["ខិត", "ខំ"],
    "ប្រឹងប្រែង": ["ប្រឹង", "ប្រែង"],
    "ស្វះស្វែង": ["ស្វះ", "ស្វែង"],
    "វិជ្ជា": ["វិជ", "ជា"],
    "តម្លៃ": ["ត", "ម្លៃ"],
    "សន្សំ": ["សន", "សំ"],
    "ចំណេះ": ["ចំ", "ណេះ"],
    "កែខៃ": ["កែ", "ខៃ"],
    "កែច្នៃ": ["កែ", "ច្នៃ"],
    "ជីវិត": ["ជី", "វិត"],
    "ថ្លាថ្លៃ": ["ថ្លា", "ថ្លៃ"],
    "ថ្លៃថ្លា": ["ថ្លៃ", "ថ្លា"],
    "លូតលាស់": ["លូត", "លាស់"],
    "សិក្សា": ["សិក", "សា"],
    "ត្រិះរិះ": ["ត្រិះ", "រិះ"],
    "ពិនិត្យ": ["ពិ", "និត្យ"],
    "បំបាត់": ["បំ", "បាត់"],
    "ងងឹត": ["ង", "ងឹត"],
    "ថ្កុំថ្កើង": ["ថ្កុំ", "ថ្កើង"],
    "មោះមុត": ["មោះ", "មុត"],
    "រុងរឿង": ["រុង", "រឿង"],
    "ផ្ចង់គិត": ["ផ្ចង់", "គិត"],
    "រៀនសូត្រ": ["រៀន", "សូត្រ"],
    "រាល់ថ្ងៃ": ["រាល់", "ថ្ងៃ"],
    "ស្នាដៃ": ["ស្នា", "ដៃ"],
    "សុសសាយ": ["សុស", "សាយ"],
    "សុខសាន្ត": ["សុខ", "សាន្ត"],
    "ក្សេមក្សាន្ត": ["ក្សេម", "ក្សាន្ត"],
    "ស្រស់ស្រាយ": ["ស្រស់", "ស្រាយ"],
    "នឿយណាយ": ["នឿយ", "ណាយ"],
    "ឈ្វេងយល់": ["ឈ្វេង", "យល់"],
    "វែងឆ្ងាយ": ["វែង", "ឆ្ងាយ"],
    "ប្រែក្លាយ": ["ប្រែ", "ក្លាយ"],
    "ឧស្សាហ៍": ["ឧស", "សាហ៍"],
    "រុករក": ["រុក", "រក"],
    "ឥតក្រែង": ["ឥត", "ក្រែង"],
    "បញ្ញា": ["បញ្", "ញា"],
    "ភ្លឺថ្លា": ["ភ្លឺ", "ថ្លា"],
    "ត្រួសត្រាយ": ["ត្រួស", "ត្រាយ"],
    "ថ្កើងថ្កាន": ["ថ្កើង", "ថ្កាន"],
    "ផ្ចិតផ្ចង់": ["ផ្ចិត", "ផ្ចង់"],
    "ត្រងត្រាប់": ["ត្រង", "ត្រាប់"],
    "ក្បួនច្បាប់": ["ក្បួន", "ច្បាប់"],
    "ភ្លឺស្វាង": ["ភ្លឺ", "ស្វាង"],
    "ព្យាយាម": ["ព្យា", "យាម"],
    "ថ្លឹងថ្លែង": ["ថ្លឹង", "ថ្លែង"],
    "សំអាង": ["សំ", "អាង"],
    "ត្រឹមត្រូវ": ["ត្រឹម", "ត្រូវ"],
    "ស្រឡាង": ["ស្រ", "ឡាង"],
    "កសាង": ["ក", "សាង"],
    "ទឹកដី": ["ទឹក", "ដី"],
    "ល្បីល្បាញ": ["ល្បី", "ល្បាញ"],
    "ស្មោះត្រង់": ["ស្មោះ", "ត្រង់"],
    "យល់ន័យ": ["យល់", "ន័យ"],
    "ទទួល": ["ទ", "ទួល"],
    "ជោគជ័យ": ["ជោគ", "ជ័យ"],
    "ប្រាជ្ញា": ["ប្រាជ", "ញា"],
    "វែកញែក": ["វែក", "ញែក"],
    "ការពិត": ["ការ", "ពិត"],
    "ទ្រទ្រង់": ["ទ្រ", "ទ្រង់"],
    "សព្វស្ថាន": ["សព្វ", "ស្ថាន"],
    "ចងចាំ": ["ចង", "ចាំ"],
    "អំណត់": ["អំ", "ណត់"],
    "មាគ៌ា": ["មា", "គ៌ា"],
    "ប្រទីប": ["ប្រ", "ទីប"],
    "គុណតម្លៃ": ["គុណ", "ត", "ម្លៃ"],
    "ព្រលឹម": ["ព្រ", "លឹម"],
    "សញ្ជឹង": ["សញ្", "ជឹង"],
    "ស្រមៃ": ["ស្រ", "មៃ"],
    "សម្លឹង": ["សម", "្លឹង"],
    "រស្មី": ["រស", "ស្មី"],
    "ពុះពារ": ["ពុះ", "ពារ"],
    "សំចៃ": ["សំ", "ចៃ"],
    "បំពេញ": ["បំ", "ពេញ"],
    "និស្ស័យ": ["និស", "ស័យ"],
    "ឧបសគ្គ": ["ឧ", "ប", "សគ្គ"],
    "ដំណក់": ["ដំ", "ណក់"],
    "ងាករេ": ["ងាក", "រេ"],
    "ជំហរ": ["ជំ", "ហរ"],
    "ស្មោះសរ": ["ស្មោះ", "សរ"],
    "ផ្សារភ្ជាប់": ["ផ្សារ", "ភ្ជាប់"],
    "ថ្នមថែ": ["ថ្នម", "ថែ"],
    "ផ្លែផ្កា": ["ផ្លែ", "ផ្កា"],
    "មាតា": ["មា", "តា"],
    "បិតា": ["បិ", "តា"],
    "ម្ដាយ": ["ម្ដាយ"],
    "ឪពុក": ["ឪ", "ពុក"],
    "ស្នេហា": ["ស្នេ", "ហា"],
    "មិត្តភាព": ["មិត្ត", "ភាព"],
    "ធម្មជាតិ": ["ធម្ម", "ជាតិ"],
    "កសិកម្ម": ["ក", "សិ", "កម្ម"],
    "កសិករ": ["ក", "សិ", "ករ"],
    "ប្រទេស": ["ប្រ", "ទេស"],
    "កម្ពុជា": ["កម្", "ពុ", "ជា"],
    "ស្រុកស្រែ": ["ស្រុក", "ស្រែ"],
    "ចំការ": ["ចំ", "ការ"],
    "សេចក្ដី": ["សេច", "ក្ដី"],
    "សេចក្តី": ["សេច", "ក្តី"],
    "សប្បាយ": ["សប", "បាយ"],
    "រីករាយ": ["រីក", "រាយ"],
    "អនាគត": ["អ", "នា", "គត"],
    "វប្បធម៌": ["វប្ប", "ធម៌"],
    "ប្រពៃណី": ["ប្រ", "ពៃ", "ណី"],
    "សន្តិភាព": ["សន", "តិ", "ភាព"],
    "សុភមង្គល": ["សុ", "ភ", "មង្", "គល"],
    "មនុស្ស": ["ម", "នុស្ស"],
    "ប្រជាជន": ["ប្រ", "ជា", "ជន"],
    "បរិស្ថាន": ["ប", "រិ", "ស្ថាន"],
    "កូនប្រុស": ["កូន", "ប្រុស"],
    "កូនស្រី": ["កូន", "ស្រី"],
    "ពន្លឺ": ["ពន", "្លឺ"],
    "កំដៅ": ["កំ", "ដៅ"],
    "ទឹកចិត្ត": ["ទឹក", "ចិត្ត"],
    "សប្បុរស": ["សប", "បុ", "រស"],
    "អត់ធ្មត់": ["អត់", "ធ្មត់"],
    "សង្វាត": ["សង", "្វាត"],
    "ឧស្សាហកម្ម": ["ឧស", "សា", "ហ", "កម្ម"],
    "គ្រូបង្រៀន": ["គ្រូ", "បង", "្រៀន"],
    "សាលារៀន": ["សា", "លា", "រៀន"],
    "អារម្មណ៍": ["អា", "រម្មណ៍"],
    "ជំងឺ": ["ជំ", "ងឺ"],
    "នារី": ["នា", "រី"],
    "បុរស": ["បុ", "រស"],
    "វាសនា": ["វា", "ស", "នា"],
    "និទាន": ["និ", "ទាន"],
    "កំណាព្យ": ["កំ", "ណាព្យ"],
    "រំភើប": ["រំ", "ភើប"],
    "អាណិត": ["អា", "ណិត"],
    "ស្រឡាញ់": ["ស្រ", "ឡាញ់"],
    "នឹករលឹក": ["នឹក", "រ", "លឹក"],
    "កតញ្ញូ": ["ក", "តញ្", "ញូ"],
    "មេត្តា": ["មេត", "តា"],
    "ករុណា": ["ក", "រុ", "ណា"],
    "ឧបការ": ["ឧ", "ប", "ការ"],
    "រស្មីថ្ងៃ": ["រស", "ស្មី", "ថ្ងៃ"],
    "សិរី": ["សិ", "រី"],
    "មង្គល": ["មង្", "គល"],
    "ប្រាំបួន": ["ប្រាំ", "បួន"],
    "ប្រាំមួយ": ["ប្រាំ", "មួយ"],
    "ប្រាំពីរ": ["ប្រាំ", "ពីរ"],
    "ប្រាំបី": ["ប្រាំ", "បី"],
    "ជួយជាតិ": ["ជួយ", "ជាតិ"],
    "ឈានជើង": ["ឈាន", "ជើង"],
    "សម្តី": ["សម", "្តី"],
    "សម្ដី": ["សម", "្ដី"],
    "សំដី": ["សំ", "ដី"],
    "ដំណើរ": ["ដំ", "ណើរ"],
    "កំណើត": ["កំ", "ណើត"],
    "ចម្រើន": ["ចំ", "រើន"],
    "ចំរើន": ["ចំ", "រើន"],
    "រឹងមាំ": ["រឹង", "មាំ"],
    "ខ្ពង់ខ្ពស់": ["ខ្ពង់", "ខ្ពស់"],
    "ភ្លឺរលោង": ["ភ្លឺ", "រ", "លោង"],
    "រួបរួម": ["រួប", "រួម"],
    "សាមគ្គី": ["សា", "មគ", "គី"],
    "តស៊ូ": ["ត", "ស៊ូ"],
    "ពុះពារទៅ": ["ពុះ", "ពារ", "ទៅ"],
    "មិនដែល": ["មិន", "ដែល"],
    "ដើរលើ": ["ដើរ", "លើ"],
    "ដើរថយ": ["ដើរ", "ថយ"],
    "មាត់ក្បែរ": ["មាត់", "ក្បែរ"],
    "គ្រប់វ័យ": ["គ្រប់", "វ័យ"],
    "ឥតល្ហែ": ["ឥត", "ល្ហែ"],
    "ញើសហូរ": ["ញើស", "ហូរ"],
    "ទោះជួប": ["ទោះ", "ជួប"],
    "រក្សា": ["រក", "សា"],
    "រៀនដឹង": ["រៀន", "ដឹង"],
    "រៀនប្រឹង": ["រៀន", "ប្រឹង"],
    "ដូចទៀន": ["ដូច", "ទៀន"],
    "ឱ្យ": ["ឱ្យ"],
    "ឲ្យ": ["ឲ្យ"],
    "ដ៏": ["ដ៏"],
    "ជា": ["ជា"],
    "នៃ": ["នៃ"],
    "ទៅ": ["ទៅ"],
    "នៅ": ["នៅ"],
    "លើ": ["លើ"],
    "តាម": ["តាម"],
    "ជួយ": ["ជួយ"],
    "មាន": ["មាន"],
    "ពិត": ["ពិត"],
    "ចេះ": ["ចេះ"],
    "យើង": ["យើង"],
    "ឆ្ពោះ": ["ឆ្ពោះ"],
    "គ្រូ": ["គ្រូ"],
    "ប្រាប់": ["ប្រាប់"],
    "ស្ដាប់": ["ស្ដាប់"],
    "ស្តាប់": ["ស្តាប់"],
    "ពេល": ["ពេល"],
    "ខំ": ["ខំ"],
    "ផ្លូវ": ["ផ្លូវ"],
    "ដើរ": ["ដើរ"],
    "រួម": ["រួម"],
    "ទុក": ["ទុក"],
    "ដឹង": ["ដឹង"],
    "ឈរ": ["ឈរ"],
    "ទើប": ["ទើប"],
    "រះ": ["រះ"],
    "ឡើង": ["ឡើង"],
    "ចិត្ត": ["ចិត្ត"],
    "ដោយ": ["ដោយ"],
    "ក៏": ["ក៏"],
    "ប្រែង": ["ប្រែង"],
    "ថ្លែង": ["ថ្លែង"],
    "ក្រែង": ["ក្រែង"],
    "ខែង": ["ខែង"],
    "ចែង": ["ចែង"],
    "សំដែង": ["សំ", "ដែង"],
    "ដួង": ["ដួង"],
    "ខ្យល់": ["ខ្យល់"],
    "បក់": ["បក់"],
    "ឆ្ងាយ": ["ឆ្ងាយ"],
    "ជះ": ["ជះ"],
    "រីក": ["រីក"],
    "រាយ": ["រាយ"],
    "យ៉ាង": ["យ៉ាង"],
    "ផុត": ["ផុត"],
    "ឆ្លង": ["ឆ្លង"],
    "ហត់": ["ហត់"],
    "នឿយ": ["នឿយ"],
    "គ្រប់": ["គ្រប់"],
    "សុំ": ["សុំ"],
    "ប្រែ": ["ប្រែ"],
    "ល្អ": ["ល្អ"],
    "ព្រឹក": ["ព្រឹក"],
    "រៀន": ["រៀន"],
    "នាំ": ["នាំ"],
    "បាន": ["បាន"],
    "ប្រាណ": ["ប្រាណ"],
    "មិន": ["មិន"],
    "ផ្ដាំ": ["ផ្ដាំ"],
    "ផ្តាំ": ["ផ្តាំ"],
    "ផ្ចង់": ["ផ្ចង់"],
    "គិត": ["គិត"],
    "ស្វែង": ["ស្វែង"],
    "រិះ": ["រិះ"],
    "ក្រែង": ["ក្រែង"],
    "ឥត": ["ឥត"],
    "ប៉ង": ["ប៉ង"],
    "ក្ដី": ["ក្ដី"],
    "ក្តី": ["ក្តី"],
    "ដី": ["ដី"],
    "ញើស": ["ញើស"],
    "ហូរ": ["ហូរ"],
    "ថយ": ["ថយ"],
    "មាត់": ["មាត់"],
    "ក្បែរ": ["ក្បែរ"],
    "ឈប់": ["ឈប់"],
    "ធ្លាក់": ["ធ្លាក់"],
    "ទោះ": ["ទោះ"],
    "ជួប": ["ជួប"],
    "ល្ហែ": ["ល្ហែ"],
    "សែន": ["សែន"],
    "សព្វ": ["សព្វ"],
    "ជាតិ": ["ជាតិ"],
    "ថែ": ["ថែ"],
    "សរ": ["សរ"],
    "ណេះ": ["ណេះ"],
    "ផ្ដល់": ["ផ្ដល់"],
    "ផ្តល់": ["ផ្តល់"],
    "ថ្នម": ["ថ្នម"],
    "ពពោះ": ["ព", "ពោះ"],
    "បំបៅ": ["បំ", "បៅ"],
    "ប្រៀន": ["ប្រៀន"],
    "ស្និទ្ធ": ["ស្និទ្ធ"],
    "សុខកាយ": ["សុខ", "កាយ"],
    "ផ្ទាល់ដៃ": ["ផ្ទាល់", "ដៃ"],
    "ផ្ទាល់": ["ផ្ទាល់"],
    "តបគុណ": ["តប", "គុណ"],
    "ស្ដាយ": ["ស្ដាយ"],
    "ស្តាយ": ["ស្តាយ"],
    "ក្រៃ": ["ក្រៃ"],
    "កាយ": ["កាយ"],
    "បី": ["បី"],
    "គុណ": ["គុណ"],
    "ម៉ែ": ["ម៉ែ"],
    "ធំ": ["ធំ"],
    "ចាំបាន": ["ចាំ", "បាន"],
    "កូនត្រូវ": ["កូន", "ត្រូវ"],
    "កូន": ["កូន"],
    "ពាក្យ": ["ពាក្យ"],
    "ពាក្យផ្ដាំ": ["ពាក្យ", "ផ្ដាំ"],
    "ជិត": ["ជិត"],
    "តប": ["តប"],
    "ស្រាយ": ["ស្រាយ"],
    "រាត្រី": ["រា", "ត្រី"],
    "រាល់": ["រាល់"],
    "កន្លង": ["កន", "្លង"],
    "ទុក្ខ": ["ទុក្ខ"],
    "ទុក្ខភ័យ": ["ទុក្ខ", "ភ័យ"],
    "រលាយ": ["រ", "លាយ"],
    "សោកា": ["សោ", "កា"],
    "មេត្តា": ["មេត", "តា"],
    "កតញ្ញូ": ["ក", "តញ្", "ញូ"],
    "ត្រី": ["ត្រី"],
    "រា": ["រា"],
    "រស់": ["រស់"],
    "ភ័យ": ["ភ័យ"],
    "ឆ្លង": ["ឆ្លង"],
    "សង": ["សង"],
    "រុង": ["រុង"],
    "រឿង": ["រឿង"],
    "ជ័យ": ["ជ័យ"],
    "ខាន": ["ខាន"],
    "បម": ["បម"],
    "បីបម": ["បី", "បម"],
    "សុខ": ["សុខ"],
    "សម": ["សម"],
    "សុខសម": ["សុខ", "សម"],
    "ទំនេរ": ["ទំ", "នេរ"],
    "រំលែក": ["រំ", "លែក"],
    "តបស្នង": ["តប", "ស្នង"],
    "រាយមាយ": ["រាយ", "មាយ"],
    "អប់រំ": ["អប់", "រំ"],
    "គោរព": ["គោ", "រព"],
    "រាល់ឆ្នាំ": ["រាល់", "ឆ្នាំ"],
    "ឆ្នាំ": ["ឆ្នាំ"],
    "សូម": ["សូម"],
    "មាយ": ["មាយ"],
    "នេរ": ["នេរ"],
    "លែក": ["លែក"],
    "ស្នង": ["ស្នង"],
    "នឹក": ["នឹក"],
    "វិសេស": ["វិ", "សេស"],
    "បង្រៀន": ["បង", "្រៀន"],
    "បង្ហាត់": ["បង", "្ហាត់"],
    "ប្រកប": ["ប្រ", "កប"],
    "តម្រង់": ["តម", "្រង់"],
    "សិស្សា": ["សិស", "្សា"],
    "សិស្ស": ["សិស្ស"],
    "កូនសិស្ស": ["កូន", "សិស្ស"],
    "ទូន្មាន": ["ទូន", "្មាន"],
    "កង្វល់": ["កង", "្វល់"],
    "អត្ថន័យ": ["អត", "្ថ", "ន័យ"],
    "អត្ថ": ["អត", "្ថ"],
    "កល្យាណ": ["កល", "្យាណ"],
    "កេរ្តិ៍ឈ្មោះ": ["កេរ្តិ៍", "ឈ្មោះ"],
    "កេរ្តិ៍": ["កេរ្តិ៍"],
    "ឈ្មោះ": ["ឈ្មោះ"],
    "សីលធម៌": ["សីល", "ធម៌"],
    "សីល": ["សីល"],
    "ធម៌": ["ធម៌"],
    "ហឫទ័យ": ["ហ", "ឫ", "ទ័យ"],
    "ទ័យ": ["ទ័យ"],
    "ប្រពៃ": ["ប្រ", "ពៃ"],
    "គុណគ្រូ": ["គុណ", "គ្រូ"],
    "លោកគ្រូ": ["លោក", "គ្រូ"],
    "លោក": ["លោក"],
    "ប្រសើរ": ["ប្រ", "សើរ"],
    "ប្រជា": ["ប្រ", "ជា"],
    "វឌ្ឍនភាព": ["វឌ", "ឍ", "ន", "ភាព"],
    "ដិតជាប់": ["ដិត", "ជាប់"],
    "ជាប់": ["ជាប់"],
    "ដិត": ["ដិត"],
    "ទាំង": ["ទាំង"],
    "ដោះស្រាយ": ["ដោះ", "ស្រាយ"],
    "ដោះ": ["ដោះ"],
    "ប្រៀបដូច": ["ប្រៀប", "ដូច"],
    "ប្រៀប": ["ប្រៀប"],
    "ដូច": ["ដូច"],
    "ក្នុង": ["ក្នុង"],
}

# Build longest-first lookup sorted by character length
_SORTED_DICT_KEYS: List[str] = sorted(COMMON_SYLLABLE_DICT.keys(), key=len, reverse=True)

_CONSONANTS = set("កខគឃងចឆជឈញដឋឌឍណតថទធនបផពភមយរលវសហឡអ")
_INDEP_VOWELS = set("ឥឦឧឨឩឪឫឬឭឮឯឰឱឲឳ")
_DEP_VOWELS = set("ាិីឹឺុូួើឿៀេែៃោៅ")
_ANUSVARA_VISARGA = set("ំះៈ")
_COENG = "្"
_BANTOC = "់"
_TOANDAKHIAT = "៍"
_ROBATT = "៌"
_SAMLOK = "័"
_MUUSIKATOAN = "៉"
_TRIISAP = "៊"
_AHSDA = "៏"
_KAKABAT = "៎"
_YUKOL = "ៈ"
_SILENT_TAIL_CLUSTERS = ("ន្ត", "ត្រ", "ទ្រ", "ជ្ញ", "រ្ត", "ត្ថ", "ន្ទ", "ន្ត្រ", "ត្យ", "ស្ស", "ព្យ", "គ្គ", "ត្ត", "ទ្ធ", "ដ្ឋ", "ណ្ឌ", "ក្ខ")


def _split_unknown_khmer_chunk(chunk: str) -> List[str]:
    """
    Phonetic Khmer syllable splitter for words not found in `COMMON_SYLLABLE_DICT`.
    Handles coeng subscript clusters, independent/dependent vowels, `ំ/ះ/ៈ`,
    `់` (bantoc), `៍` (toandakhiat), `៌` (robat), and common silent Sanskrit/Pali tails.
    """
    s = _strip_khmer_word(chunk)
    if not s:
        return []
    n = len(s)
    # Single short onset+vowel/coda heuristic
    if n <= 2:
        return [s]

    syllables: List[str] = []
    i = 0
    while i < n:
        ch = s[i]
        if ch in _INDEP_VOWELS:
            start = i
            i += 1
            # Attach trailing signs/coda if followed by consonant+vowel? Usually indep vowel + optional coda
            while i < n and s[i] in (_DEP_VOWELS | _ANUSVARA_VISARGA | {_BANTOC, _TOANDAKHIAT, _ROBATT, _AHSDA, _SAMLOK}):
                i += 1
            # Single trailing coda consonant before end or another consonant (without dep vowel)
            if i < n and s[i] in _CONSONANTS:
                next_ch = s[i + 1] if i + 1 < n else ""
                if next_ch == _COENG and i + 2 < n:
                    # Check if coeng cluster is a silent tail at end of word
                    tail = s[i:i + 3]
                    if i + 3 == n and tail in _SILENT_TAIL_CLUSTERS:
                        i += 3
                elif next_ch not in _DEP_VOWELS and next_ch not in _ANUSVARA_VISARGA and next_ch not in (_MUUSIKATOAN, _TRIISAP, _SAMLOK, _AHSDA):
                    if next_ch in (_BANTOC, _TOANDAKHIAT, _ROBATT):
                        i += 2
                    elif i + 1 == n or (i + 1 < n and s[i + 1] in _CONSONANTS):
                        # Only swallow coda if there's more consonants after or it's word-final
                        # Special case: `ឧស្សាហ៍` -> `ឧស` + `សាហ៍`
                        i += 1
            syllables.append(s[start:i])
            continue

        if ch not in _CONSONANTS:
            # Stray sign attaches to previous syllable
            if syllables:
                syllables[-1] += ch
            i += 1
            continue

        start = i
        i += 1
        # Consume consonant registers & coeng subscript chain
        while i < n:
            if s[i] in (_MUUSIKATOAN, _TRIISAP):
                i += 1
                continue
            if s[i] == _COENG and i + 1 < n and s[i + 1] in _CONSONANTS:
                i += 2
                continue
            break

        # Consume vowel / diacritic nucleus
        has_strict_open = False
        has_vowel = False
        while i < n and s[i] in (_DEP_VOWELS | _ANUSVARA_VISARGA | {_SAMLOK, _AHSDA, _ROBATT, _BANTOC, _TOANDAKHIAT, _KAKABAT}):
            if s[i] in "ៃៅំះៈ":
                has_strict_open = True
            if s[i] in (_DEP_VOWELS | _ANUSVARA_VISARGA | {_SAMLOK, _AHSDA}):
                has_vowel = True
            i += 1

        # If vowel is strictly open (`ៃ/ៅ/ំ/ះ/ៈ`), it cannot take a coda consonant (except `ាំង` like `ទាំង/ខ្លាំង`)
        if has_strict_open:
            if s[start:i].endswith("ាំ") and i < n and s[i] == "ង":
                nxt_after_ng = s[i + 1] if i + 1 < n else ""
                if nxt_after_ng not in (_DEP_VOWELS | _ANUSVARA_VISARGA | {_COENG, _MUUSIKATOAN, _TRIISAP, _SAMLOK, _AHSDA}):
                    i += 1
            syllables.append(s[start:i])
            continue

        # Look ahead for optional coda consonant
        if i < n and s[i] in _CONSONANTS:
            coda_pos = i
            next_ch = s[coda_pos + 1] if coda_pos + 1 < n else ""
            # Check silent/final subscript cluster (e.g. `ពិនិត្យ`, `សុខសាន្ត`, `សិស្ស`, `សគ្គ`)
            if next_ch == _COENG and coda_pos + 2 < n:
                pair_tail = s[coda_pos:coda_pos + 3]
                after_pair = s[coda_pos + 3] if coda_pos + 3 < n else ""
                if after_pair in (_BANTOC, _TOANDAKHIAT, _ROBATT):
                    i = coda_pos + 4
                elif pair_tail in _SILENT_TAIL_CLUSTERS and after_pair not in (_DEP_VOWELS | _ANUSVARA_VISARGA | {_COENG, _MUUSIKATOAN, _TRIISAP, _SAMLOK, _AHSDA}):
                    i = coda_pos + 3
                elif not has_vowel and coda_pos + 3 == n:
                    # Single syllable with trailing subscript e.g. `ស្ដាប់` already consumed above
                    i = coda_pos + 3
            elif next_ch in (_BANTOC, _TOANDAKHIAT, _ROBATT):
                # Marked coda (e.g. `ក់`, `ហ៍`, `ម៌`) always closes current syllable
                i = coda_pos + 2
                # Include optional second silent consonant with toandakhiat/robat (e.g. `៍`)
                while i < n and s[i] in (_TOANDAKHIAT, _ROBATT, _BANTOC):
                    i += 1
            elif next_ch in (_DEP_VOWELS | _ANUSVARA_VISARGA | {_SAMLOK, _AHSDA, _MUUSIKATOAN, _TRIISAP}):
                # Next consonant starts a NEW syllable with its own vowel/register!
                pass
            elif next_ch == "":
                # End of word: consonant closes current syllable
                i = coda_pos + 1
            else:
                # Two bare consonants in a row (`...C1 C2...`): C1 closes current syllable ONLY if
                # current syllable didn't already look like a short CV prefix in a 2-syllable word
                # e.g. `សិក្សា` -> `សិក` + `សា` (since `ក` + `សា`), `ពិនិត្យ` -> `ពិ` + `និត្យ` (here `ន` has `ិ`)
                if not has_vowel:
                    # e.g. `បង្ក`, `រក`, `ខំ` — consonant C1 closes implicit-a syllable
                    i = coda_pos + 1
                else:
                    # Check if remaining after coda has a vowel/consonant cluster
                    if coda_pos + 1 < n and s[coda_pos + 1] in _CONSONANTS:
                        # If `សា` has vowel and next is `...`, treat C1 as coda when C2 has vowel or is end
                        after_c2 = s[coda_pos + 2] if coda_pos + 2 < n else ""
                        if after_c2 in (_DEP_VOWELS | _ANUSVARA_VISARGA | {_COENG, _BANTOC, _SAMLOK}):
                            i = coda_pos + 1
                        elif s[coda_pos] in _CONSONANTS:
                            # Any Khmer consonant before another bare consonant onset closes CVC1 (e.g. `សុខសម` -> `សុខ`+`សម`)
                            i = coda_pos + 1

        syllables.append(s[start:i])

    return [syl for syl in syllables if syl]


def split_khmer_syllables(text: str) -> List[str]:
    """
    Splits Khmer text (word or full poetic line) into phonetic syllables using
    greedy longest-match `COMMON_SYLLABLE_DICT` + phonetic fallback splitter.
    Ignores punctuation like `។`, spaces, and zero-width chars.
    """
    clean = _ZW_RE.sub("", text or "")
    out: List[str] = []
    for chunk in _KHMER_CHUNK_RE.findall(clean):
        pos = 0
        clen = len(chunk)
        buf_start: Optional[int] = None
        while pos < clen:
            matched: Optional[str] = None
            if not (pos > 0 and chunk[pos - 1] == _COENG):
                for key in _SORTED_DICT_KEYS:
                    if chunk.startswith(key, pos):
                        end_pos = pos + len(key)
                        if end_pos < clen:
                            nxt = chunk[end_pos]
                            # Never split a dict prefix right before a vowel, diacritic, coeng, or lone trailing coda
                            if nxt in (_DEP_VOWELS | _ANUSVARA_VISARGA | {_COENG, _BANTOC, _TOANDAKHIAT, _ROBATT, _SAMLOK, _MUUSIKATOAN, _TRIISAP, _AHSDA}):
                                continue
                            if nxt in _CONSONANTS and len(key) <= 4:
                                after_nxt = chunk[end_pos + 1] if end_pos + 1 < clen else ""
                                if end_pos + 1 == clen or after_nxt in (_BANTOC, _TOANDAKHIAT, _ROBATT):
                                    continue
                        matched = key
                        break
            if matched is not None:
                if buf_start is not None:
                    out.extend(_split_unknown_khmer_chunk(chunk[buf_start:pos]))
                    buf_start = None
                out.extend(COMMON_SYLLABLE_DICT[matched])
                pos += len(matched)
            else:
                if buf_start is None:
                    buf_start = pos
                pos += 1
        if buf_start is not None:
            out.extend(_split_unknown_khmer_chunk(chunk[buf_start:clen]))
    return out


def count_khmer_syllables(line: str) -> int:
    return len(split_khmer_syllables(line))


# ---------------------------------------------------------------------------
# Khmer Register & Rhyme Key Engine (`khmer_rhyme_key`)
# ---------------------------------------------------------------------------

_SERIES_A = set("កខចឆដឋណតថបផសហឡអ")
_SERIES_O = set("គឃងជឈញឌឍទធនពភមយរលវ")

# Special pronunciation overrides for exact poetic rhyme matching
_SPECIAL_RHYME_OVERRIDES: Dict[str, Tuple[str, str, str]] = {
    "តម្លៃ": ("ai", "", "a"),
    "ថ្លៃ": ("ai", "", "a"),
    "ខៃ": ("ai", "", "a"),
    "ថ្ងៃ": ("ai", "", "a"),
    "ដៃ": ("ai", "", "a"),
    "ច្នៃ": ("ai", "", "a"),
    "ស្រមៃ": ("ai", "", "a"),
    "សំចៃ": ("ai", "", "a"),
    "ប្រពៃ": ("ai", "", "a"),
    "ន័យ": ("ai", "", "o"),
    "អត្ថន័យ": ("ai", "", "o"),
    "វ័យ": ("ai", "", "o"),
    "ជ័យ": ("ai", "", "o"),
    "ជោគជ័យ": ("ai", "", "o"),
    "ទ័យ": ("ai", "", "o"),
    "ហឫទ័យ": ("ai", "", "o"),
    "ដី": ("ii", "", "a"),
    "ថ្មី": ("ii", "", "a"),
    "សម្ដី": ("ii", "", "a"),
    "សម្តី": ("ii", "", "a"),
    "និស្ស័យ": ("ai", "", "a"),
    "ម្លៃ": ("ai", "", "a"),
    "បច្ច័យ": ("ai", "", "a"),
    "ភ័យ": ("ai", "", "o"),
    "អភ័យ": ("ai", "", "o"),
    "សម័យ": ("ai", "", "o"),
    "ទឹក": ("uk", "k", "o"),
    "ភ្លឺ": ("ue", "", "o"),
    "ប្រុស": ("oh", "s", "a"),
    "ល្អ": ("inherent", "", "a"),
    "ម្ដាយ": ("a", "y", "a"),
    "ម្តាយ": ("a", "y", "a"),
    "ស្រាយ": ("a", "y", "a"),
    "ស្ដាយ": ("a", "y", "a"),
    "ស្តាយ": ("a", "y", "a"),
    "ណាយ": ("a", "y", "a"),
    "ចិត្ត": ("i", "t", "o"),
    "ទឹកចិត្ត": ("i", "t", "o"),
    "មិត្ត": ("i", "t", "o"),
}

_CODA_NORMALIZE: Dict[str, str] = {
    "ក": "k", "ខ": "k", "គ": "k", "ឃ": "k",
    "ង": "ng",
    "ច": "ch", "ឆ": "ch", "ជ": "ch", "ឈ": "ch",
    "ញ": "nh",
    "ដ": "t", "ឋ": "t", "ឌ": "t", "ឍ": "t", "ត": "t", "ថ": "t", "ទ": "t", "ធ": "t",
    "ណ": "n", "ន": "n",
    "ប": "p", "ផ": "p", "ព": "p", "ភ": "p",
    "ម": "m",
    "យ": "y",
    "រ": "",
    "ល": "l",
    "វ": "v",
    "ស": "s", "ហ": "h",
}

_VOWEL_KEY_MAP: Dict[str, str] = {
    "ា": "a",
    "ិ": "i",
    "ី": "ii",
    "ឹ": "ue",
    "ឺ": "uee",
    "ុ": "u",
    "ូ": "uu",
    "ួ": "uo",
    "ើ": "oe",
    "ឿ": "oea",
    "ៀ": "ie",
    "េ": "e",
    "ែ": "ae",
    "ៃ": "ai",
    "ោ": "ao",
    "ៅ": "av",
    "ំ": "am",
    "ះ": "ah",
    "ៈ": "ak",
    "័": "a",
}


_SONORANTS_O = set("ងញនមយរលវ")


def get_consonant_register(syllable: str) -> str:
    """
    Returns `'a'` (ព្យញ្ជនៈពួក អ) or `'o'` (ព្យញ្ជនៈពួក អ៊) for a Khmer syllable,
    honoring `៉` (មូសិកទន្ត -> 'a'), `៊` (ត្រីស័ព្ទ -> 'o'), and Khmer subscript
    register pull (sonorant ពួក អ៊ `ង/ញ/ន/ម/យ/រ/ល/វ` + coeng ពួក អ -> `'a'`,
    e.g. `ម្ដាយ`, `ល្ហែ`, `ល្បី`, `ល្បាញ`, `ល្អ`, `ម្ចាស់`).
    """
    s = _strip_khmer_word(syllable).lstrip(_COENG)
    if not s:
        return "a"
    if _MUUSIKATOAN in s:
        return "a"
    if _TRIISAP in s:
        return "o"
    # Base onset consonant
    onset = ""
    onset_idx = -1
    for idx, ch in enumerate(s):
        if ch in _CONSONANTS:
            onset = ch
            onset_idx = idx
            break
    if not onset:
        return "a"
    if onset in _SERIES_A:
        return "a"
    if onset in _SONORANTS_O and onset_idx >= 0:
        j = onset_idx + 1
        while j + 1 < len(s) and s[j] == _COENG and s[j + 1] in _CONSONANTS:
            if s[j + 1] in _SERIES_A:
                return "a"
            j += 2
    if onset in _SERIES_O:
        return "o"
    return "a"


def _strip_silent_toandakhiat(syl: str) -> str:
    """Removes final consonant marked with `៍` (toandakhiat) or `៌` (robat) from rhyme extraction."""
    s = syl
    # Drop `C + ៍` or `C + ៌`
    s = re.sub(r"[\u1780-\u17A2][\u17CC\u17CD]", "", s)
    # Drop trailing subscript + toandakhiat e.g. `ន្ត៍`
    s = re.sub(r"\u17D2[\u1780-\u17A2][\u17CB\u17CC\u17CD]*$", "", s)
    return s


def khmer_rhyme_key(word: str, include_register: bool = True) -> Tuple[str, str, str]:
    """
    Computes `(vowel_group, coda_group, register)` for Khmer poetic rhyme matching.
    - Handles special pronunciation overrides (`តម្លៃ -> -ai`, `ន័យ/វ័យ/ជ័យ`, etc.).
    - Strips silent endings (`៍`, `៌`) and normalizes `់` (bantoc) vowel shortening.
    - Normalizes `៉` / `៊` register overrides.
    """
    clean = _strip_khmer_word(word)
    if not clean:
        return ("", "", "a")
    if clean in _SPECIAL_RHYME_OVERRIDES:
        v, c, r = _SPECIAL_RHYME_OVERRIDES[clean]
        return (v, c, r if include_register else "*")

    # Use last syllable if multi-syllable word is passed
    syls = split_khmer_syllables(clean)
    syl = syls[-1] if syls else clean
    if syl in _SPECIAL_RHYME_OVERRIDES:
        v, c, r = _SPECIAL_RHYME_OVERRIDES[syl]
        return (v, c, r if include_register else "*")

    reg = get_consonant_register(syl) if include_register else "*"
    core = _strip_silent_toandakhiat(syl).lstrip(_COENG)
    has_bantoc = _BANTOC in core
    core = core.replace(_BANTOC, "").replace(_MUUSIKATOAN, "").replace(_TRIISAP, "").replace(_AHSDA, "").replace(_KAKABAT, "")

    # Strip leading onset + coeng clusters to isolate vowel + coda
    i = 0
    while i < len(core) and core[i] in _CONSONANTS:
        i += 1
        while i < len(core) and core[i] == _COENG:
            i += 2
        break
    rest = core[i:] if i <= len(core) else ""

    vowel_ch = ""
    coda_chars: List[str] = []
    for ch in rest:
        if ch in _VOWEL_KEY_MAP and not vowel_ch:
            vowel_ch = ch
        elif ch in _ANUSVARA_VISARGA:
            if not vowel_ch:
                vowel_ch = ch
            else:
                coda_chars.append(ch)
        elif ch in _CONSONANTS:
            coda_chars.append(ch)
        elif ch == _COENG:
            # Skip silent trailing subscript inside rhyme key (e.g., `និត្យ` -> `ត`, `សាន្ត` -> `ន`)
            break

    vkey = _VOWEL_KEY_MAP.get(vowel_ch, "inherent")
    coda_raw = coda_chars[0] if coda_chars else ""
    if vowel_ch == _SAMLOK and coda_raw == "យ":
        # Khmer `-័យ` (`ន័យ`, `ជ័យ`, `ទ័យ`, `វ័យ`, `ភ័យ`, `ហឫទ័យ`) is always `-ai`, NEVER `-ay` (`-ាយ`)!
        vkey = "ai"
        coda_key = ""
    elif "ំ" in coda_chars:
        vkey = "am" if vkey in ("inherent", "a") else f"{vkey}m"
        coda_key = "m"
    elif "ះ" in coda_chars:
        vkey = f"{vkey}h" if vkey != "inherent" else "ah"
        coda_key = "h"
    else:
        coda_key = _CODA_NORMALIZE.get(coda_raw, "")
        if has_bantoc and vkey == "inherent":
            vkey = "a_short"
        elif has_bantoc and vkey == "a":
            vkey = "a_short"

    # Poetic equivalence: `ា` + `ន`/`ត` + `់` (`សាន្ត/ក្សាន្ត` with `ប្រាណ/ថ្កាន`)
    if vkey == "a_short" and coda_key == "n":
        vkey = "a"
    if coda_key == "l" and vkey in ("a", "a_short"):
        # e.g. `រាល់` vs `កាល` kept distinct unless same vowel
        pass
    # `៉`/`ំ`/`័` normalization: `ប្រាប់`/`ស្ដាប់`/`ច្បាប់`
    if vkey == "a" and coda_key == "p" and has_bantoc:
        vkey = "a"
    # `ត់`/`ិត`/`ឹត` keep vowel; `សុខ`/`សាន្ត` -> `ន`/`ណ` both 'n'
    return (vkey, coda_key, reg)


def rhymes_match(word1: str, word2: str, strict_register: bool = True) -> bool:
    """
    Returns True if two Khmer words rhyme by vowel+coda AND Khmer អ/អ៊ register
    (`strict_register=True` by default so `មាយ` [o] NEVER rhymes with `ណាយ/ស្រាយ/ស្ដាយ` [a]).
    Allows documented classical poetic equivalences (`តម្លៃ↔ខៃ↔ថ្លៃ`, `គិត↔ងឹត↔ចិត្ត`, `-ើង↔-ឿង`).
    """
    w1, w2 = _strip_khmer_word(word1), _strip_khmer_word(word2)
    if not w1 or not w2:
        return False
    # Exact vowel+coda+register check first
    k1 = khmer_rhyme_key(w1, include_register=True)
    k2 = khmer_rhyme_key(w2, include_register=True)
    if k1 == k2 and k1[0]:
        return True
    if not strict_register and k1[0] and k1[:2] == k2[:2]:
        return True
    # Only allow cross-register `ai` when strict_register is explicitly False
    if not strict_register and k1[0] == "ai" and k2[0] == "ai":
        return True
    # Khmer series-O short central vowel equivalence: `គិត` (-i-t, o) ↔ `ងឹត` (-ue-t, o)
    if k1[1] == k2[1] and k1[1] in ("t", "k", "p", "n", "ng", "m"):
        if {k1[0], k2[0]} == {"i", "ue"} and (not strict_register or k1[2] == k2[2]):
            return True
    # Classic Khmer poetic equivalence (transitive): `យើង/ជើង/ឡើង/ថ្កើង` (-oe-ng) ↔ `រឿង/គ្រឿង/លឿង` (-oea-ng)
    if k1[1] == "ng" and k2[1] == "ng" and k1[0] in ("oe", "oea") and k2[0] in ("oe", "oea"):
        return True
    return False


def is_register_only_mismatch(word1: str, word2: str) -> Tuple[bool, str, str]:
    """
    Returns `(True, reg1, reg2)` when `word1` and `word2` share the same vowel+coda
    skeleton but clash in Khmer consonant register (`ពួក អ` `'a'` vs `ពួក អ៊` `'o'`),
    such as `មាយ` (`o`) vs `ណាយ/ស្រាយ/ស្ដាយ` (`a`) or `ថ្លៃ` (`a`) vs `ជ័យ` (`o`).
    """
    w1, w2 = _strip_khmer_word(word1), _strip_khmer_word(word2)
    if not w1 or not w2:
        return (False, "", "")
    if rhymes_match(w1, w2, strict_register=True):
        return (False, "", "")
    if rhymes_match(w1, w2, strict_register=False):
        r1 = khmer_rhyme_key(w1, include_register=True)[2]
        r2 = khmer_rhyme_key(w2, include_register=True)[2]
        if r1 != r2:
            return (True, r1, r2)
    return (False, "", "")


# ---------------------------------------------------------------------------
# Curated Rhyme Families & Rhyme-Bank-First Skeleton Builder
# ---------------------------------------------------------------------------

WEAK_RHYME_ENDINGS = frozenset({"នៃ", "របស់", "ដែល", "និង", "ឬ", "ពី", "លើ", "ក្នុង", "ដោយ", "គឺ", "ជា", "នៅ", "ទៅ", "មក"})

CURATED_RHYME_FAMILIES: List[Dict[str, Any]] = [
    {"id": "ai_a", "register": "a", "words": ["ថ្លៃ", "ថ្ងៃ", "ដៃ", "ខៃ", "ច្នៃ", "សំចៃ", "ស្រមៃ", "តម្លៃ", "ក្រៃ", "ប្រពៃ"]},
    {"id": "ai_o", "register": "o", "words": ["ន័យ", "វ័យ", "ជ័យ", "ភ័យ", "អភ័យ", "សម័យ", "ហឫទ័យ"]},
    {"id": "ii_a", "register": "a", "words": ["ដី", "ក្ដី", "ល្បី", "ស្រី", "ប្ដី", "ថ្មី", "សម្ដី"]},
    {"id": "ii_o", "register": "o", "words": ["ទី", "នារី", "សាមគ្គី", "សេរី", "គី", "ជី"]},
    {"id": "ay_a", "register": "a", "words": ["ស្រាយ", "សាយ", "ឆ្ងាយ", "ស្ដាយ", "កាយ", "បាយ", "ណាយ", "ម្ដាយ", "ត្រាយ", "ក្លាយ"]},
    {"id": "ay_o", "register": "o", "words": ["រាយ", "មាយ", "លាយ", "ទាយ", "ងាយ", "រលាយ", "រីករាយ", "បរិយាយ"]},
    {"id": "it_o", "register": "o", "words": ["គិត", "ពិត", "ជិត", "ងងឹត", "ពិនិត្យ", "ជីវិត", "ទឹកចិត្ត", "ចិត្ត", "មិត្ត"]},
    {"id": "aeng_a", "register": "a", "words": ["ប្រែង", "ស្វែង", "ក្រែង", "ថ្លែង", "សំដែង", "ខែង", "ចែង"]},
    {"id": "an_a", "register": "a", "words": ["សាន្ត", "ក្សាន្ត", "ថ្កាន", "ស្ថាន", "បាន", "ដាន", "ប្រាណ", "ស្មាន", "ខាន"]},
    {"id": "ang_a", "register": "a", "words": ["ស្វាង", "ស្រឡាង", "កសាង", "សំអាង", "សំណាង", "ប៉ាង"]},
    {"id": "eh_a", "register": "a", "words": ["ចេះ", "ណេះ", "ចំណេះ", "ដេះ", "តេះ", "បេះ", "ផ្លេះ"]},
    {"id": "oeung_o", "register": "o", "words": ["រឿង", "យើង", "ជើង", "ឡើង", "ថ្កើង", "គ្រឿង", "លឿង"]},
    {"id": "ien_o", "register": "o", "words": ["រៀន", "ទៀន", "ពៀន", "លៀន", "ធៀន"]},
    {"id": "ung_a", "register": "a", "words": ["ប្រឹង", "ដឹង", "ថ្លឹង", "ខឹង", "តឹង", "បឹង"]},
    {"id": "ung_o", "register": "o", "words": ["រឹង", "ជឹង", "ពឹង", "សញ្ជឹង", "សម្លឹង"]},
    {"id": "ap_a", "register": "a", "words": ["ស្ដាប់", "ច្បាប់", "ប្រាប់", "ត្រាប់", "កាប់", "ចាប់", "ឆាប់"]},
    {"id": "anh_a", "register": "a", "words": ["បាញ់", "ស្រឡាញ់", "ចាញ់", "ខាញ់", "ប៉ាញ់", "ត្បាញ់"]},
    {"id": "ae_a", "register": "a", "words": ["ល្ហែ", "ប្រែ", "ថែ", "ក្បែរ", "ម៉ែ", "ស្រែ", "ខែ", "តែ", "កែ"]},
    {"id": "am_a", "register": "a", "words": ["ចាំ", "ផ្ដាំ", "ដាំ", "ណាំ", "ខាំ", "ឆ្នាំ", "ត្រាំ"]},
    {"id": "ong_a", "register": "a", "words": ["ផ្ចង់", "ត្រង់", "ស្ទង់", "ផ្គង់", "បង់", "ចង់"]},
    {"id": "orng_a", "register": "a", "words": ["ប៉ង", "សង", "ចង", "ផ្សង", "បង", "ផង", "ស្នង"]},
    {"id": "ov_a", "register": "a", "words": ["ផ្លូវ", "ត្រូវ", "ស្រូវ", "ឥឡូវ", "សត្រូវ", "អាស្រូវ"]},
    {"id": "av_a", "register": "a", "words": ["ដៅ", "ក្រៅ", "ក្ដៅ", "ហៅ", "សៅ", "បំបៅ"]},
    {"id": "or_a", "register": "a", "words": ["សរ", "ល្អ", "ករ", "ហរ", "អរ"]},
]

# Topic imagery & vocabulary hints (strictly NOT using study words when topic != study!)
_TOPIC_IMAGERY_BANK: Dict[str, List[str]] = {
    "mother": ["ទឹកដោះ", "បំពេរ", "អង្រឹង", "បីបម", "ថ្នមថែ", "កក់ក្ដៅ", "ព្រះរស់", "ដៃម្ដាយ", "ភ្នែកទឹក", "កតញ្ញូ"],
    "father": ["ខ្នងប៉ា", "ដំណក់ញើស", "ម្លប់ត្រជាក់", "កម្លាំងកាយ", "ជ្រកកោន", "មេត្តា", "គ្រឹះគ្រួសារ"],
    "love": ["ដួងចិត្ត", "រស្មីស្នេហ៍", "ស្នាមញញឹម", "ផ្កាឈូក", "នឹករលឹក", "ក្ដីស្រឡាញ់", "កក់ក្ដៅ", "ស្មោះស្ម័គ្រ"],
    "nature": ["ព្រៃភ្នំ", "ជលសា", "ខ្យល់ជំនោរ", "បក្សាបក្សី", "ផ្កាព្រៃ", "ពពក", "វាលស្រែ", "ទឹកជ្រោះ"],
    "farm": ["វាលស្រែ", "កួរស្រូវ", "ទឹកភ្លៀង", "ដីសម្បូរ", "ដំណក់ញើស", "កសិករ", "ផ្លែផ្កា", "ខ្យល់ស្រែ"],
    "friend": ["មិត្តភក្តិ", "ដៃគូ", "ស្មោះសរ", "ជួយគ្នា", "ស្នាមញញឹម", "អនុស្សាវរីយ៍", "ទំនុកចិត្ត"],
    "study": ["ទៀន", "ប្រទីប", "ពន្លឺ", "គន្លង", "វិជ្ជា", "សៀវភៅ", "ប៊ិច", "មាគ៌ា"],
}


def _detect_topic_domain(topic: str) -> str:
    low = (topic or "").lower()
    if any(k in low for k in ("ម្ដាយ", "ម្តាយ", "មាតា", "ម៉ែ", "mother", "mom")):
        return "mother"
    if any(k in low for k in ("ឪពុក", "បិតា", "ប៉ា", "father", "dad")):
        return "father"
    if any(k in low for k in ("ស្នេហា", "ស្នេហ៍", "ស្រឡាញ់", "សង្សារ", "love")):
        return "love"
    if any(k in low for k in ("ស្រុកស្រែ", "ស្រែ", "កសិកម្ម", "កសិករ", "ស្រូវ", "farm")):
        return "farm"
    if any(k in low for k in ("ធម្មជាតិ", "ព្រៃ", "ភ្នំ", "ទន្លេ", "បរិស្ថាន", "nature")):
        return "nature"
    if any(k in low for k in ("មិត្ត", "friend")):
        return "friend"
    if any(k in low for k in ("សិក្សា", "រៀន", "វិជ្ជា", "គ្រូ", "សាលា", "study")):
        return "study"
    return "general"


def build_rhyme_skeleton(
    meter_key: str,
    topic: str = "",
    num_stanzas: int = 2,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Rhyme-Bank-First skeleton builder.
    Assigns register-consistent rhyme families & distinct non-weak end-words to every
    rhyme group across `num_stanzas`, including cross-stanza linkage.
    """
    meter = POETRY_METERS.get(meter_key) or POETRY_METERS["peak_bram_pi"]
    rng = random.Random(seed)
    families = [f for f in CURATED_RHYME_FAMILIES if len(f["words"]) >= 4]
    rng.shuffle(families)

    # Disjoint-set union to group positions linked by intra-stanza rhyme pairs
    n_lines = len(meter["line_syllables"])
    stanzas = max(MIN_STANZAS, min(MAX_STANZAS, int(num_stanzas or 2)))
    parent: Dict[Tuple[int, int, int], Tuple[int, int, int]] = {}

    def find(x: Tuple[int, int, int]) -> Tuple[int, int, int]:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: Tuple[int, int, int], b: Tuple[int, int, int]) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for st in range(stanzas):
        for l1, s1, l2, s2 in meter["rhyme_pairs"]:
            if l1 < n_lines and l2 < n_lines:
                union((st, l1, s1), (st, l2, s2))
        for l1, s1, alt_targets in meter.get("rhyme_alt_pairs", []):
            if alt_targets and l1 < n_lines and alt_targets[0][0] < n_lines:
                union((st, l1, s1), (st, alt_targets[0][0], alt_targets[0][1]))
        if st > 0:
            for prev_l, prev_s, cur_l, cur_s in meter.get("cross_stanza_links", []):
                if prev_l < n_lines and cur_l < n_lines:
                    union((st - 1, prev_l, prev_s), (st, cur_l, cur_s))

    groups: Dict[Tuple[int, int, int], List[Tuple[int, int, int]]] = {}
    for node in list(parent.keys()):
        groups.setdefault(find(node), []).append(node)

    # Assign a distinct curated rhyme family to each equivalence group
    fam_idx = 0
    assignments: List[Dict[str, Any]] = []
    used_words: set = set()
    for root, members in sorted(groups.items()):
        fam = families[fam_idx % len(families)]
        fam_idx += 1
        words = [w for w in fam["words"] if w not in WEAK_RHYME_ENDINGS]
        rng.shuffle(words)
        member_labels = [f"វគ្គ{st + 1} ឃ្លា{ln + 1} ព្យាង្គ{sy + 1}" for st, ln, sy in sorted(members)]
        picked: Dict[str, str] = {}
        for lbl in member_labels:
            cand = next((w for w in words if w not in used_words), words[0] if words else "")
            if cand:
                used_words.add(cand)
                picked[lbl] = cand
        assignments.append({
            "family_id": fam["id"],
            "register": fam["register"],
            "positions": member_labels,
            "suggested_words": words[:6],
            "locked_slots": picked,
        })

    domain = _detect_topic_domain(topic)
    return {
        "meter_key": meter["key"],
        "meter_name": meter["name_kh"],
        "num_stanzas": stanzas,
        "topic_domain": domain,
        "imagery_hints": _TOPIC_IMAGERY_BANK.get(domain, []),
        "rhyme_groups": assignments,
    }


# Verified Meaning-First Benchmark for Kakakati (2 stanzas x 7 lines x 4 syllables)
KAKAKATI_MOTHER_BENCHMARK = (
    "ម្ដាយថ្នមបីប្រាណ\n"
    "ឱ្យកូនសុខសាន្ត\n"
    "ចាំបានគុណថ្លៃ\n"
    "ពពោះខំថែ\n"
    "ចិត្តម៉ែធំក្រៃ\n"
    "បំបៅរាល់ថ្ងៃ\n"
    "ផ្ទាល់ដៃមិនណាយ ។\n\n"
    "ម្ដាយខំរិះគិត\n"
    "ប្រៀនកូនស្និទ្ធជិត\n"
    "ជីវិតសុខកាយ\n"
    "កូនត្រូវចងចាំ\n"
    "ពាក្យផ្ដាំពីម្ដាយ\n"
    "តបគុណមិនស្ដាយ\n"
    "ស្រស់ស្រាយរុងរឿង ។"
)

# Verified Meaning-First Benchmark for Peak Bram Pi (Teacher / គុណគ្រូ, 2 stanzas x 4 lines x [4, 3])
PEAK_BRAM_PI_TEACHER_BENCHMARK = (
    "លោកគ្រូប្រៀបដូច ពន្លឺថ្ងៃ\n"
    "ផ្ដល់វិជ្ជាថ្លៃ មិននឿយណាយ\n"
    "បង្ហាត់បង្រៀន ជួយដោះស្រាយ\n"
    "ទាំងចិត្តទាំងកាយ ឥតស្ដាយប្រាណ ។\n\n"
    "កូនសិស្សចងចាំ គុណគ្រូពិត\n"
    "ត្រិះរិះផ្ចង់គិត រៀនឱ្យបាន\n"
    "រៀនដឹងរៀនចេះ ឱ្យថ្កើងថ្កាន\n"
    "ជីវិតសុខសាន្ត តបគុណគ្រូ ។"
)

# Known forced / nonsense phrases reported in real testing (blocked by validator)
_KNOWN_NONSENSE_PHRASES: Tuple[str, ...] = (
    "ពរពោះពាស",
    "ចិត្តល្អឥតអរ",
    "បីបមបបោរ",
    "ការពារកូនចេះ",
    "រក្សាចិត្តចង់",
    "ក្រែងក្រឡាស់រឿង",
    "ម្ល៉ៃ",
    "ចិត្តមេត្តាខាន",
    "កូនសោកាម្ដាយ",
    "រស់រាយកាយ",
    "សុខស្រាយ",
    "កូនត្រូវទំនេរ",
    "តបស្នងរាយមាយ",
    "រំលែកទុក្ខស្រាយ",
    "សព្វសាយសាយ",
)

# Redundant synonym pairs that waste syllables / feel unnatural
_REDUNDANT_SYNONYM_PAIRS: Tuple[str, ...] = (
    "មាតាម្ដាយ",
    "មាតាម្តាយ",
    "ម្ដាយមាតា",
    "ម្តាយមាតា",
    "បិតាឪពុក",
    "ឪពុកបិតា",
)

# Genuine Khmer doubled single syllables / words allowed without `ៗ`
_ALLOWED_DOUBLED_SYLLABLES = frozenset({
    "ក", "ខ", "គ", "ច", "ជ", "ត", "ទ", "ន", "ប", "ព", "ម", "ល", "រ", "វ", "ស",
    "កក", "តត", "នន", "មម", "លល", "ររ", "វវ", "សស", "បប", "ចច", "ហហ",
    "ពពក", "ពពោះ", "ងងឹត", "ទទួល", "សសរ",
})
_INLINE_DOUBLED_SYL_RE = re.compile(r"([\u1780-\u17FF]{2,6})\1")


def has_forced_word_doubling(lines: Sequence[str]) -> List[str]:
    """
    Detects forced consecutive doubled syllables/words without `ៗ` — BOTH standalone
    and glued inside a compound word (e.g. `សព្វសាយសាយ` -> `សាយសាយ`, `ថែថែ`,
    `ស្នងស្នង`, `ថ្ងៃថ្ងៃ`, `កូនកូន`) plus redundant synonym pairs (`មាតាម្ដាយ`).
    Honors genuine Khmer whitelist (`ពពក`, `ងងឹត`, `កក`, `តត`, `នន`, `បប`, `លល`, `ររ`, `មម`, `ៗ`).
    """
    hits: List[str] = []
    for raw_ln in lines:
        ln = strip_syllable_markers(str(raw_ln or ""))
        if not ln:
            continue
        for syn in _REDUNDANT_SYNONYM_PAIRS:
            if syn in ln and syn not in hits:
                hits.append(syn)
        # 1. Token-level scan catches glued doubling even mid/end of word (`សព្វសាយសាយ` -> `សាយសាយ`)
        for tok in _KHMER_CHUNK_RE.findall(ln):
            if "ៗ" in tok or tok in _ALLOWED_DOUBLED_SYLLABLES:
                continue
            for m in _INLINE_DOUBLED_SYL_RE.finditer(tok):
                # Never match starting inside a subscript cluster (`ត្រិះរិះ` -> `រិះរិះ`, `ព្យាយាម` -> `យាយា`)
                if m.start() > 0 and tok[m.start() - 1] == _COENG:
                    continue
                # Never match when the second copy continues into a vowel/coda (`ទ្រទ្រង់`, `ព្យាយាម`)
                if m.end() < len(tok):
                    nxt_ch = tok[m.end()]
                    if nxt_ch in (_DEP_VOWELS | _ANUSVARA_VISARGA | {_COENG, _BANTOC, _TOANDAKHIAT, _ROBATT, _SAMLOK, _MUUSIKATOAN, _TRIISAP, _AHSDA}):
                        continue
                    if nxt_ch in _CONSONANTS:
                        after_nxt = tok[m.end() + 1] if m.end() + 1 < len(tok) else ""
                        if m.end() + 1 == len(tok) or after_nxt in (_BANTOC, _TOANDAKHIAT, _ROBATT):
                            continue
                unit = m.group(1)
                pair_str = m.group(0)
                if unit in _ALLOWED_DOUBLED_SYLLABLES or pair_str in _ALLOWED_DOUBLED_SYLLABLES:
                    continue
                if "ៗ" in pair_str:
                    continue
                if pair_str not in hits:
                    hits.append(pair_str)
        # 2. Syllable-level consecutive scan catches space-separated or boundary-split doubling
        syls = split_khmer_syllables(ln)
        for i in range(len(syls) - 1):
            a = _strip_khmer_word(syls[i])
            b = _strip_khmer_word(syls[i + 1])
            if not a or a != b:
                continue
            if "ៗ" in a or a in _ALLOWED_DOUBLED_SYLLABLES or len(a) < 2:
                continue
            pair_str = a + b
            if pair_str not in hits:
                hits.append(pair_str)
    return hits


_LAST_DIAG_SCORE: Dict[str, Any] = {
    "score": None,
    "rule_score": None,
    "meaning_score": None,
    "meter": None,
    "last_model_used": "",
    "last_error_kind": "",
    "last_thinking_budget": 2048,
    "last_validation_errors_count": 0,
    "last_fallback_trace": "none",
}

LAST_DIAG_KV_KEY = "poetry:last_diag"


def _persist_last_diag() -> None:
    """Persists non-sensitive poetry diagnostic counters across serverless instances (zero secrets!)."""
    snap = {
        "score": _LAST_DIAG_SCORE.get("score"),
        "rule_score": _LAST_DIAG_SCORE.get("rule_score"),
        "meaning_score": _LAST_DIAG_SCORE.get("meaning_score"),
        "meter": _LAST_DIAG_SCORE.get("meter"),
        "last_model_used": str(_LAST_DIAG_SCORE.get("last_model_used") or ""),
        "last_thinking_budget": int(_LAST_DIAG_SCORE.get("last_thinking_budget") or 0),
        "last_validation_errors_count": int(_LAST_DIAG_SCORE.get("last_validation_errors_count") or 0),
        "last_fallback_trace": str(_LAST_DIAG_SCORE.get("last_fallback_trace") or "none"),
    }
    try:
        import pc_queue_adapter as _pqa
        _pqa._kv_set_json(LAST_DIAG_KV_KEY, snap, ttl_sec=3600)
    except Exception:
        pass


def _get_effective_last_diag() -> Dict[str, Any]:
    if _LAST_DIAG_SCORE.get("last_model_used"):
        return dict(_LAST_DIAG_SCORE)
    try:
        import pc_queue_adapter as _pqa
        rec = _pqa._kv_get_json(LAST_DIAG_KV_KEY)
        if isinstance(rec, dict) and rec.get("last_model_used"):
            merged = dict(_LAST_DIAG_SCORE)
            merged.update(rec)
            return merged
    except Exception:
        pass
    return dict(_LAST_DIAG_SCORE)


# Gemini-Web Native Mode Deep Thinking priority chain (balanced 2048 budget avoids timeout fallbacks to flash-lite!)
DEFAULT_POETRY_THINKING_CHAIN: Tuple[Tuple[str, Optional[int]], ...] = (
    ("gemini-2.5-pro", 2048),
    ("gemini-2.5-flash", 2048),
    ("gemini-2.5-flash", 0),
    ("gemini-2.5-flash-lite", None),
    ("gemini-2.0-flash", None),
)

DEFAULT_POETRY_MODEL_CHAIN: Tuple[str, ...] = (
    "gemini-2.5-pro",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-flash-latest",
)


def _model_supports_thinking(model_name: str) -> bool:
    low = (model_name or "").strip().lower()
    if "-lite" in low or low.endswith("lite"):
        return False
    if "gemini-2.0" in low or "gemini-1." in low:
        return False
    return True


def get_poetry_model_configs(default_thinking_budget: Optional[int] = None) -> List[Tuple[str, Optional[int]]]:
    """
    Returns ordered `(model_name, thinking_budget_or_None)` fallback tuples.
    Honors `POETRY_MODELS` env override if set; otherwise uses:
    `gemini-2.5-pro (4096)` -> `gemini-2.5-flash (4096)` -> `gemini-2.5-flash (0)` ->
    `gemini-2.5-flash-lite (None)` -> `gemini-2.0-flash (None)` -> extra fallback models.
    """
    env_raw = (os.environ.get("POETRY_MODELS") or "").strip()
    out: List[Tuple[str, Optional[int]]] = []
    if env_raw:
        for tok in env_raw.replace("\n", ",").split(","):
            nm = tok.strip().removeprefix("models/").strip()
            if not nm:
                continue
            tb: Optional[int] = None
            if _model_supports_thinking(nm):
                if default_thinking_budget is not None:
                    tb = int(default_thinking_budget)
                else:
                    tb = 2048
            pair = (nm, tb)
            if pair not in out:
                out.append(pair)
        return out

    for nm, tb in DEFAULT_POETRY_THINKING_CHAIN:
        eff_tb = tb
        if default_thinking_budget is not None and tb is not None and tb > 0:
            eff_tb = int(default_thinking_budget)
        pair = (nm, eff_tb)
        if pair not in out:
            out.append(pair)

    for nm in DEFAULT_POETRY_MODEL_CHAIN:
        if all(existing_nm != nm for existing_nm, _ in out):
            out.append((nm, None))
    return out


def is_critic_llm_enabled() -> bool:
    """Separate LLM semantic critic is OFF by default (`POETRY_CRITIC_LLM=false`) to save 50-75% quota."""
    return (os.environ.get("POETRY_CRITIC_LLM") or "false").strip().lower() in ("1", "true", "yes", "on")


def get_poetry_model_chain() -> List[str]:
    """
    Returns ordered multi-model fallback chain combining optional `POETRY_MODELS` env override,
    high-quota Flash/Lite defaults (`gemini-2.5-flash` -> `gemini-2.5-flash-lite` -> `gemini-2.0-flash` ...),
    and `model_config` defaults (deduplicated).
    """
    env_raw = (os.environ.get("POETRY_MODELS") or "").strip()
    out: List[str] = []
    if env_raw:
        for tok in env_raw.replace("\n", ",").split(","):
            nm = tok.strip().removeprefix("models/").strip()
            if nm and nm not in out:
                out.append(nm)
    for nm in DEFAULT_POETRY_MODEL_CHAIN:
        if nm not in out:
            out.append(nm)
    try:
        import model_config as _mc
        for nm in list(_mc.DEFAULT_FAST_MODELS) + list(_mc.DEFAULT_SMART_MODELS):
            if nm and nm not in out:
                out.append(nm)
    except Exception:
        pass
    return out


def classify_429_error(error_body: str = "", error_code: str = "") -> str:
    """
    Classifies a Gemini HTTP 429 error strictly without logging any keys/secrets:
    - `'daily'`: RPD / per-day / limit 0 exhausted
    - `'rpm'`: per-minute / rate-limit burst
    - `''`: non-429 or unknown
    """
    code_low = (error_code or "").lower()
    body_low = (error_body or "").lower()
    if "429" not in code_low and "resource_exhausted" not in body_low and "quota" not in body_low:
        return ""
    daily_markers = (
        "perday", "per day", "per_day", "daily", "rpd",
        "limit: 0", "limit\": 0", "generate_requests_per_model_per_day",
        "free_tier_requests", "billing", "exceeded your current quota",
    )
    if any(m in body_low or m in code_low for m in daily_markers):
        return "daily"
    return "rpm"


def classify_gemini_http_error(status_code: int, body_text: str = "") -> Dict[str, Any]:
    """
    Safely parses Google API error JSON/text (NEVER logs or returns any raw API key!)
    and classifies the failure into:
    - `scope`: `'key'` (cooldown key 1800s), `'model'` (skip model), `'quota'` (60s (key, model)), `'transient'`
    - `kind`: `'leaked'`, `'api_disabled'`, `'restricted'`, `'region_blocked'`, `'invalid_key'`,
              `'permission_denied'`, `'not_found'`, `'daily'`, `'rpm'`, `'overloaded'`, `'http_error'`
    """
    msg_parts: List[str] = []
    if body_text:
        try:
            obj = json.loads(body_text)
            err = obj.get("error") if isinstance(obj, dict) else None
            if isinstance(err, dict):
                if err.get("message"):
                    msg_parts.append(str(err["message"]))
                if err.get("status"):
                    msg_parts.append(str(err["status"]))
                for det in (err.get("details") or []):
                    if isinstance(det, dict) and det.get("reason"):
                        msg_parts.append(str(det["reason"]))
        except Exception:
            msg_parts.append(str(body_text)[:300])
    low = " ".join(msg_parts).lower()

    if status_code == 429:
        kind = classify_429_error(body_text, "HTTP429") or "rpm"
        return {"kind": kind, "scope": "quota", "cooldown_sec": 300.0 if kind == "daily" else 60.0}

    if status_code == 503:
        return {"kind": "overloaded", "scope": "quota", "cooldown_sec": 60.0}

    if status_code == 404:
        return {"kind": "not_found", "scope": "model", "cooldown_sec": 180.0}

    is_invalid_400 = (
        status_code == 400
        and any(m in low for m in ("api_key_invalid", "api key not valid", "invalid api key", "invalid_argument"))
        and ("key" in low)
    )
    if status_code in (401, 403) or is_invalid_400:
        if any(m in low for m in ("leaked", "compromised", "reported as leaked")):
            return {"kind": "leaked", "scope": "key", "cooldown_sec": 1800.0}
        if any(m in low for m in ("has not been used", "is disabled", "service_disabled", "api_disabled", "enable it by visiting")):
            return {"kind": "api_disabled", "scope": "key", "cooldown_sec": 1800.0}
        if any(m in low for m in ("location is not supported", "region", "country is not", "geo")):
            return {"kind": "region_blocked", "scope": "key", "cooldown_sec": 1800.0}
        if any(m in low for m in ("referrer", "referer", "ip address", "http_referrer_blocked", "ip_address_blocked", "restriction", "restricted", "blocked")):
            return {"kind": "restricted", "scope": "key", "cooldown_sec": 1800.0}
        if is_invalid_400 or status_code == 401 or any(m in low for m in ("api_key_invalid", "api key not valid", "invalid api key")):
            return {"kind": "invalid_key", "scope": "key", "cooldown_sec": 1800.0}
        return {"kind": "permission_denied", "scope": "key", "cooldown_sec": 1800.0}

    return {"kind": "http_error", "scope": "transient", "cooldown_sec": 30.0}


def format_poetry_error_message(error_code: str, error_kind: str = "") -> str:
    """Formats a clear user-facing Khmer error message (never exposes raw keys or prefixes)."""
    k = (error_kind or "").lower().strip()
    c = (error_code or "").lower()
    if k == "leaked" or "leaked" in c:
        return (
            "⚠️ API Key ត្រូវបាន Google ចាក់សោដោយសារធ្លាប់លេចធ្លាយ (403 leaked) — "
            "សូមបង្កើត Key ថ្មីក្នុង Google AI Studio ហើយដាក់ជំនួស!"
        )
    if k == "api_disabled" or "api_disabled" in c:
        return (
            "⚠️ Project មិនទាន់បើក Generative Language API (403 api_disabled) — "
            "សូមបង្កើត Key តាម Google AI Studio (aistudio.google.com) ឬបើក API ក្នុង Google Cloud!"
        )
    if k == "region_blocked" or "region_blocked" in c:
        return (
            "⚠️ API Key ឬតំបន់មិនត្រូវបានគាំទ្រ (403 region_blocked) — "
            "សូមពិនិត្យតំបន់គម្រោង Google AI Studio ឬបន្ថែម Key ថ្មី!"
        )
    if k in ("restricted", "permission_denied") or "restricted" in c or "permission_denied" in c:
        return (
            "⚠️ API Key គ្មានសិទ្ធិហៅម៉ូដែលនេះ (403 permission_denied) — "
            "សូមពិនិត្យ API Restrictions ឬបង្កើត Key ថ្មី!"
        )
    if k == "invalid_key" or "invalid_key" in c or "http401" in c:
        return (
            "⚠️ ទម្រង់ API Key មិនត្រឹមត្រូវ (400/401) — "
            "សូមពិនិត្យ <i>GEMINI_API_KEYS</i> កុំឱ្យមានចន្លោះ ឬសញ្ញាដកស្រង់!"
        )
    if k == "daily" or "429_daily" in c:
        return (
            "⚠️ កូតា Gemini API ប្រចាំថ្ងៃអស់ហើយ (429 Daily Quota) — "
            "សូមបន្ថែម API Key ថ្មីពី Google Cloud Project ផ្សេងក្នុង <i>GEMINI_API_KEYS</i>!"
        )
    if k == "rpm" or "429" in c:
        return "⚠️ កូតា API កំពុងមមាញឹក (429 RPM) សូមរង់ចាំ ១ នាទី រួចសាកម្ដងទៀត!"
    err_esc = _html.escape(str(error_code or "Error")[:80], quote=False)
    return f"⚠️ ការតែងកំណាព្យជួបបញ្ហាបណ្ដោះអាសន្ន (<code>{err_esc}</code>) សូមសាកម្ដងទៀត!"


def _score_rhyme_family_for_topic(fam: Dict[str, Any], topic_domain: str) -> int:
    hints = set(_TOPIC_IMAGERY_BANK.get(topic_domain, []))
    words = fam.get("words", [])
    score = sum(2 for w in words if any(w in h or h in w for h in hints))
    if topic_domain == "mother" and fam["id"] in ("ay_o", "ay_a", "an_a", "ai_a", "ae_o", "it_o", "am_a"):
        score += 3
    elif topic_domain == "farm" and fam["id"] in ("ae_o", "ov_a", "ay_a", "an_a", "ang_a", "it_o"):
        score += 3
    elif topic_domain == "love" and fam["id"] in ("ai_a", "anh_a", "it_o", "ae_o", "ay_o"):
        score += 3
    return score


def format_rhyme_skeleton_prompt(skeleton: Dict[str, Any]) -> str:
    """
    Meaning-First rhyme guidance: offers 5–6 topic-relevant register-pure rhyme families
    so Gemini CHOOSES words that fit the story naturally (never blindly forces random words!).
    """
    domain = skeleton.get("topic_domain", "general")
    ranked = sorted(
        CURATED_RHYME_FAMILIES,
        key=lambda f: _score_rhyme_family_for_topic(f, domain),
        reverse=True,
    )[:6]
    lines: List[str] = [
        "ជម្រើសក្រុមពាក្យចួន register-pure សម្រាប់រើសតាមអត្ថន័យពិត (រើសតែពាក្យណាស៊ីន័យ ១០០% នឹងប្រធានបទ — ហាមបង្ខំប្រើពាក្យអត់ន័យ!)៖"
    ]
    for idx, fam in enumerate(ranked, start=1):
        words = " / ".join(fam["words"][:8])
        lines.append(f"- ក្រុម {idx} ({fam['id']}, register {fam['register']}): {words}")
    lines.append("ហាមបញ្ចប់ឃ្លាដោយពាក្យខ្សោយ៖ នៃ, របស់, ដែល, និង, ឬ, ពី, លើ, ក្នុង, ដោយ។")
    if skeleton.get("imagery_hints"):
        lines.append("អត្ថរូប/វាក្យស័ព្ទសមនឹងប្រធាន៖ " + ", ".join(skeleton["imagery_hints"]))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Poem Validation & Poetic Craft Scoring
# ---------------------------------------------------------------------------

def _get_last_word(text: str) -> str:
    toks = [_strip_khmer_word(t) for t in (text or "").split()]
    toks = [t for t in toks if t]
    return toks[-1] if toks else ""


def _get_first_word(text: str) -> str:
    toks = [_strip_khmer_word(t) for t in (text or "").split()]
    toks = [t for t in toks if t]
    return toks[0] if toks else ""


def _get_syllable_word_at(line: str, syl_idx: int) -> str:
    syls = split_khmer_syllables(line)
    if 0 <= syl_idx < len(syls):
        return syls[syl_idx]
    return ""


def parse_poem_stanzas(raw_text: str) -> List[List[str]]:
    """Parses raw poem text into list of stanzas (each stanza is a list of cleaned lines)."""
    clean = strip_syllable_markers(raw_text)
    stanzas: List[List[str]] = []
    cur: List[str] = []
    for ln in clean.splitlines():
        s = ln.strip()
        # Drop stray markdown fences or bullets
        if s.startswith("```") or s.startswith("#"):
            continue
        if not s:
            if cur:
                stanzas.append(cur)
                cur = []
            continue
        cur.append(s)
    if cur:
        stanzas.append(cur)
    return stanzas


_STUDY_LEAK_WORDS = ("សិក្សា", "វិជ្ជា", "គ្រូផ្ដាំ", "គ្រូផ្តាំ", "សៀវភៅ", "រៀនសូត្រ", "ចំណេះ")
_CHAT_QUESTION_IN_POEM_RE = re.compile(
    r"([?？]|តើ\s*(?:បង|អ្នក|អូន|មិត្ត|យើង|ចង់|ធ្លាប់)|ធ្លាប់.*ទេ|ចង់.*ទេ|មែនទេ|យល់ទេ|អត់\s*$)",
    re.IGNORECASE,
)
_DOUBLED_WORD_TYPO_RE = re.compile(r"([\u1780-\u17FF]{4,})\1")


_HEMISTICH_SEGMENTS: Dict[str, List[List[int]]] = {
    "peak_bram_pi": [[4, 3], [4, 3], [4, 3], [4, 3]],
    "peak_bram_bei": [[3, 2, 3], [3, 2, 3], [3, 2, 3], [3, 2, 3]],
    "bathyavatt": [[4, 4], [4, 4], [4, 4], [4, 4]],
    "peak_pram_muoy": [[2, 2, 2], [2, 2, 2], [2, 2, 2], [2, 2, 2]],
    "peak_bram_buon": [[3, 3, 3], [3, 3, 3], [3, 3, 3], [3, 3, 3]],
    "bantol_kak": [[2, 2, 2], [2, 2], [2, 2, 2], [2, 2]],
    "pumnol": [[2, 2, 2], [2, 2], [2, 2, 2]],
}


def validate_hemistich_segments(meter_key: str, line: str, line_idx: int = 0) -> Optional[str]:
    """
    Validates per-segment syllable counts (hemistich caesura pauses) for meters that
    require rhythm breaks (`[4, 3]`, `[3, 2, 3]`, `[4, 4]`, `[2, 2, 2]`, `[3, 3, 3]`, etc.).
    Returns a `rhythm_segment_mismatch` error string when segments do not match, else `None`.
    """
    seg_table = _HEMISTICH_SEGMENTS.get(meter_key or "")
    if not seg_table:
        return None
    expected_segs = seg_table[line_idx % len(seg_table)]
    body = re.sub(r"\s*។+\s*$", "", strip_syllable_markers(line)).strip()
    if not body:
        return f"rhythm_segment_mismatch: ឃ្លាទទេ (ត្រូវ {expected_segs})"
    parts = [p for p in body.split() if p]
    actual_segs = [count_khmer_syllables(p) for p in parts]
    if len(parts) >= 2:
        if actual_segs != expected_segs:
            return f"rhythm_segment_mismatch: ចង្វាក់ផ្អាក {actual_segs} (ត្រូវ {expected_segs}) លើឃ្លា «{body}»"
        return None
    # Single unspaced line: fail if total syllables mismatch; allow exact total to be spaced on render
    if sum(actual_segs) != sum(expected_segs):
        return f"rhythm_segment_mismatch: ព្យាង្គសរុប {sum(actual_segs)} ខុសពីចង្វាក់ {expected_segs} លើឃ្លា «{body}»"
    return None


def validate_poem(
    stanzas: Any,
    meter_key: Any = "peak_bram_pi",
    topic: str = "",
    strict_register: bool = True,
) -> Dict[str, Any]:
    """
    Validates exact vertical line count (`line_count_mismatch` CRITICAL!), syllable counts,
    intra-stanza rhymes (all 10 meters + alternative targets like `peak_bram_bei` `2.3`/`2.5`),
    cross-stanza rhymes, strict Khmer អ/អ៊ register (`register_mismatch`), duplicate rhyme words
    within a stanza (`duplicate_rhyme_word_in_stanza`) & across stanzas, weak endings,
    unexpected scripts (Lao/Thai/Myanmar), chat-question leakage (`?`), forced word doubling,
    spelling/anachronism/nonsense phrases, and topic leakage from study exemplars.
    Accepts either `(stanzas, meter_key)` or `(meter_key, poem_text_or_stanzas)`.
    """
    if isinstance(stanzas, str) and stanzas in POETRY_METERS and not (
        isinstance(meter_key, str) and meter_key in POETRY_METERS and "\n" not in meter_key
    ):
        stanzas, meter_key = meter_key, stanzas

    m_key_str = str(meter_key or "peak_bram_pi")
    meter = POETRY_METERS.get(m_key_str) or POETRY_METERS["peak_bram_pi"]
    expected_syls: List[int] = list(meter["line_syllables"])
    expected_lines = len(expected_syls)

    if isinstance(stanzas, str):
        norm_stanzas: List[List[str]] = parse_poem_stanzas(stanzas)
    elif isinstance(stanzas, (list, tuple)) and stanzas and isinstance(stanzas[0], str):
        flat = [strip_syllable_markers(x) for x in stanzas if strip_syllable_markers(x)]
        if len(flat) > expected_lines and len(flat) % expected_lines == 0:
            norm_stanzas = [flat[i:i + expected_lines] for i in range(0, len(flat), expected_lines)]
        else:
            norm_stanzas = [flat] if flat else []
    elif isinstance(stanzas, (list, tuple)):
        norm_stanzas = [list(st) for st in stanzas if st]
    else:
        norm_stanzas = []
    stanzas = norm_stanzas

    errors: List[str] = []
    syl_errors: List[str] = []
    hemistich_errors: List[str] = []
    rhyme_errors: List[str] = []
    line_count_errors: List[str] = []
    cross_rhyme_errors: List[str] = []
    intra_rhyme_errors: List[str] = []
    register_errors: List[str] = []
    duplicate_rhyme_errors: List[str] = []
    nonsense_errors: List[str] = []
    craft_warnings: List[str] = []

    if not stanzas:
        msg = "គ្មានវគ្គកំណាព្យ"
        return {
            "ok": False,
            "errors": [msg],
            "syllable_errors": [msg],
            "hemistich_errors": [],
            "rhyme_errors": [],
            "line_count_errors": [msg],
            "cross_rhyme_errors": [],
            "intra_rhyme_errors": [],
            "register_errors": [],
            "duplicate_rhyme_errors": [],
            "nonsense_errors": [],
            "craft_warnings": [],
            "script_ok": True,
            "topic_leak": False,
            "has_chat_question": False,
        }

    full_text = "\n".join(ln for st in stanzas for ln in st)
    script_ok = not has_unexpected_script(full_text)
    if not script_ok:
        errors.append("មានអក្សរឡាវ ថៃ ឬភូមាលាយចូល")

    has_chat_question = bool(_CHAT_QUESTION_IN_POEM_RE.search(full_text))
    if has_chat_question:
        msg = "ហាមដាក់សំណួរ chat ឬសញ្ញា «?» ចូលក្នុងតួកំណាព្យ"
        errors.append(msg)
        nonsense_errors.append(msg)

    # Known forced / nonsense phrase detection
    for bad_ph in _KNOWN_NONSENSE_PHRASES:
        if bad_ph in full_text:
            msg = f"ឃ្លាបង្ខំចួនអត់ន័យ/ខុសភាសា៖ «{bad_ph}»"
            nonsense_errors.append(msg)
            errors.append(msg)

    # Forced consecutive word doubling (`ថែថែ`, `ស្នងស្នង`, `ថ្ងៃថ្ងៃ`, `មាតាម្ដាយ`)
    doubled_hits = has_forced_word_doubling([ln for st in stanzas for ln in st])
    for dh in doubled_hits:
        msg = f"ERROR: forced_word_doubling «{dh}»"
        nonsense_errors.append(msg)
        errors.append(msg)

    # Spelling & anachronism trap checks
    if re.search(r"ព័ត៌(?!មាន)", full_text):
        msg = "អក្ខរាវិរុទ្ធខុស៖ ប្រើ «ព័ត៌» ជំនួស «ពណ៌»"
        nonsense_errors.append(msg)
        errors.append(msg)
    dup_m = _DOUBLED_WORD_TYPO_RE.search(full_text)
    if dup_m:
        msg = f"ពាក្យវាយស្ទួនខុស៖ «{dup_m.group(0)}»"
        nonsense_errors.append(msg)
        errors.append(msg)

    topic_domain = _detect_topic_domain(topic)
    if topic_domain == "farm" and "វាលខ្សាច់" in full_text:
        msg = "រូបភាពខុសការពិត៖ ស្រុកស្រែ/ស្រូវ មិនគួរប្រើ «វាលខ្សាច់» ទេ"
        nonsense_errors.append(msg)
        errors.append(msg)

    topic_leak = False
    if topic and topic_domain not in ("study", "general"):
        leaks = [w for w in _STUDY_LEAK_WORDS if w in full_text]
        if leaks:
            topic_leak = True
            craft_warnings.append("ចម្លងពាក្យ «សិក្សា/វិជ្ជា» ពីគម្រូ៖ " + ", ".join(leaks))

    for st_i, st in enumerate(stanzas):
        if len(st) != expected_lines:
            msg = f"CRITICAL ERROR: line_count_mismatch វគ្គទី{st_i + 1} មាន {len(st)} ឃ្លា (ត្រូវការ exact {expected_lines} ឃ្លា)"
            line_count_errors.append(msg)
            errors.append(msg)
            continue

        st_internal_rhyme = 0
        st_allit = 0
        st_rep = 0

        for ln_i, line in enumerate(st):
            cnt = count_khmer_syllables(line)
            exp = expected_syls[ln_i]
            if cnt != exp:
                msg = f"វគ្គ{st_i + 1} ឃ្លា{ln_i + 1}: {cnt} ព្យាង្គ (ត្រូវ {exp})"
                syl_errors.append(msg)
                errors.append(msg)

            hem_err = validate_hemistich_segments(m_key_str, line, line_idx=ln_i)
            if hem_err:
                h_msg = f"វគ្គ{st_i + 1} ឃ្លា{ln_i + 1}: {hem_err}"
                hemistich_errors.append(h_msg)
                errors.append(h_msg)

            last_w = _get_last_word(line)
            if last_w in WEAK_RHYME_ENDINGS:
                msg = f"វគ្គ{st_i + 1} ឃ្លា{ln_i + 1} បញ្ចប់ដោយពាក្យខ្សោយ «{last_w}»"
                intra_rhyme_errors.append(msg)
                rhyme_errors.append(msg)
                errors.append(msg)

            # Forced word-chaining check (`...នាំ` / `នាំ...`)
            if ln_i > 0:
                prev_last = _get_last_word(st[ln_i - 1])
                cur_first = _get_first_word(line)
                if prev_last and cur_first and prev_last == cur_first and len(prev_last) >= 2:
                    craft_warnings.append(f"ចង្វាក់តពាក្យដដែល «{prev_last}» រវាងឃ្លា{ln_i}→{ln_i + 1}")

            # Per-stanza craft counters
            syls = split_khmer_syllables(line)
            seen_rk: Dict[Tuple[str, str], int] = {}
            for s_idx, sy in enumerate(syls):
                rk = khmer_rhyme_key(sy, include_register=False)[:2]
                if rk[0] and rk in seen_rk and syls[seen_rk[rk]] != sy:
                    st_internal_rhyme += 1
                seen_rk[rk] = s_idx
            for s_idx in range(len(syls) - 1):
                if syls[s_idx] == syls[s_idx + 1]:
                    continue
                c1 = next((c for c in syls[s_idx] if c in _CONSONANTS), "")
                c2 = next((c for c in syls[s_idx + 1] if c in _CONSONANTS), "")
                if c1 and c1 == c2:
                    st_allit += 1
            for s_idx in range(len(syls) - 2):
                if syls[s_idx] == syls[s_idx + 2] and syls[s_idx] not in ("នៃ", "ជា", "ដ៏"):
                    st_rep += 1

        if st_internal_rhyme < 1 and (st_allit + st_rep) < 2:
            craft_warnings.append(f"វគ្គ{st_i + 1} ខ្វះចួនក្នុងឃ្លា ឬរណ្ដំព្យញ្ជនៈ/ផ្ទួន (គួរបន្ថែមឱ្យពីរោះណែងណង)")

        active_rhyme_slots: Dict[Tuple[int, int], str] = {}
        reported_dup_pairs: set = set()

        # Intra-stanza mandatory rhyme pairs (NEVER silently skip short lines!)
        for l1, s1, l2, s2 in meter["rhyme_pairs"]:
            w1_exact = _get_syllable_word_at(st[l1], s1)
            w2_exact = _get_syllable_word_at(st[l2], s2)
            if w1_exact:
                active_rhyme_slots[(l1, s1)] = _strip_khmer_word(w1_exact)
            if w2_exact:
                active_rhyme_slots[(l2, s2)] = _strip_khmer_word(w2_exact)
            w1 = w1_exact
            w2 = w2_exact
            if not w1:
                syls1 = split_khmer_syllables(st[l1])
                w1 = syls1[-1] if syls1 else ""
            if not w2:
                syls2 = split_khmer_syllables(st[l2])
                w2 = syls2[-1] if syls2 else ""
            if not w1 or not w2:
                msg = f"វគ្គ{st_i + 1} ខ្វះព្យាង្គចួន {l1 + 1}.{s1 + 1}↔{l2 + 1}.{s2 + 1}"
                intra_rhyme_errors.append(msg)
                rhyme_errors.append(msg)
                errors.append(msg)
                continue
            if _strip_khmer_word(w1) == _strip_khmer_word(w2):
                pair_lbl = f"{l1 + 1}.{s1 + 1}↔{l2 + 1}.{s2 + 1}"
                reported_dup_pairs.add(pair_lbl)
                msg = f"duplicate_rhyme_word_in_stanza វគ្គ{st_i + 1} ប្រើពាក្យចួនដដែល «{w1}» ({pair_lbl})"
                duplicate_rhyme_errors.append(msg)
                intra_rhyme_errors.append(msg)
                rhyme_errors.append(msg)
                errors.append(msg)
            elif not rhymes_match(w1, w2, strict_register=strict_register):
                reg_only, r1, r2 = is_register_only_mismatch(w1, w2) if strict_register else (False, "", "")
                if reg_only:
                    msg = f"register_mismatch វគ្គ{st_i + 1} ខុសពួកសូរ អ/អ៊ {l1 + 1}.{s1 + 1}«{w1}»[{r1}]↔{l2 + 1}.{s2 + 1}«{w2}»[{r2}]"
                    register_errors.append(msg)
                else:
                    msg = f"វគ្គ{st_i + 1} មិនចួន {l1 + 1}.{s1 + 1}«{w1}»↔{l2 + 1}.{s2 + 1}«{w2}»"
                intra_rhyme_errors.append(msg)
                rhyme_errors.append(msg)
                errors.append(msg)

        # Alternative rhyme target pairs (e.g. `peak_bram_bei`: `1.8↔2.3 ឬ 2.5`, `3.8↔4.3 ឬ 4.5`)
        for l1, s1, alt_targets in meter.get("rhyme_alt_pairs", []):
            w1_exact = _get_syllable_word_at(st[l1], s1)
            if w1_exact:
                active_rhyme_slots[(l1, s1)] = _strip_khmer_word(w1_exact)
            w1 = w1_exact
            if not w1:
                syls1 = split_khmer_syllables(st[l1])
                w1 = syls1[-1] if syls1 else ""
            matched_alt: Optional[Tuple[int, int, str]] = None
            cand_infos: List[Tuple[int, int, str]] = []
            for l2, s2 in alt_targets:
                w2_exact = _get_syllable_word_at(st[l2], s2)
                w2 = w2_exact
                if not w2:
                    syls2 = split_khmer_syllables(st[l2])
                    w2 = syls2[-1] if syls2 else ""
                cand_infos.append((l2, s2, w2))
                if w1 and w2 and _strip_khmer_word(w1) != _strip_khmer_word(w2) and rhymes_match(w1, w2, strict_register=strict_register):
                    matched_alt = (l2, s2, w2_exact or w2)
                    break
            if matched_alt is not None:
                active_rhyme_slots[(matched_alt[0], matched_alt[1])] = _strip_khmer_word(matched_alt[2])
            elif cand_infos:
                same_cand = next(((l2, s2, w2) for l2, s2, w2 in cand_infos if w1 and _strip_khmer_word(w1) == _strip_khmer_word(w2)), None)
                if same_cand is not None:
                    l2, s2, w2 = same_cand
                    pair_lbl = f"{l1 + 1}.{s1 + 1}↔{l2 + 1}.{s2 + 1}"
                    reported_dup_pairs.add(pair_lbl)
                    msg = f"duplicate_rhyme_word_in_stanza វគ្គ{st_i + 1} ប្រើពាក្យចួនដដែល «{w1}» ({pair_lbl})"
                    duplicate_rhyme_errors.append(msg)
                    intra_rhyme_errors.append(msg)
                    rhyme_errors.append(msg)
                    errors.append(msg)
                else:
                    reg_hit = None
                    if strict_register:
                        for l2, s2, w2 in cand_infos:
                            ro, r1, r2 = is_register_only_mismatch(w1, w2)
                            if ro:
                                reg_hit = (l2, s2, w2, r1, r2)
                                break
                    if reg_hit is not None:
                        l2, s2, w2, r1, r2 = reg_hit
                        msg = f"register_mismatch វគ្គ{st_i + 1} ខុសពួកសូរ អ/អ៊ {l1 + 1}.{s1 + 1}«{w1}»[{r1}]↔{l2 + 1}.{s2 + 1}«{w2}»[{r2}]"
                        register_errors.append(msg)
                    else:
                        alt_lbl = " ឬ ".join(f"{l2 + 1}.{s2 + 1}«{w2}»" for l2, s2, w2 in cand_infos)
                        msg = f"វគ្គ{st_i + 1} មិនចួន {l1 + 1}.{s1 + 1}«{w1}»↔({alt_lbl})"
                    intra_rhyme_errors.append(msg)
                    rhyme_errors.append(msg)
                    errors.append(msg)

        # Include cross-stanza anchor slot of current stanza in active_rhyme_slots
        cross_links = meter.get("cross_stanza_links", [])
        if cross_links:
            pl0, ps0, cl0, cs0 = cross_links[0]
            if st_i + 1 < len(stanzas):
                w_out = _get_syllable_word_at(st[pl0], ps0)
                if w_out:
                    active_rhyme_slots[(pl0, ps0)] = _strip_khmer_word(w_out)
            if st_i > 0:
                w_in = _get_syllable_word_at(st[cl0], cs0)
                if w_in:
                    active_rhyme_slots[(cl0, cs0)] = _strip_khmer_word(w_in)

        # Full stanza-wide duplicate rhyme-word sweep (`duplicate_rhyme_word_in_stanza`, e.g. `3.4 ស្រាយ` & `7.2 ស្រាយ`)
        seen_stanza_rhyme_words: Dict[str, Tuple[int, int]] = {}
        for (l_idx, s_idx), w_clean in sorted(active_rhyme_slots.items()):
            if not w_clean:
                continue
            if w_clean in seen_stanza_rhyme_words:
                prev_l, prev_s = seen_stanza_rhyme_words[w_clean]
                pair_lbl = f"{prev_l + 1}.{prev_s + 1}↔{l_idx + 1}.{s_idx + 1}"
                if pair_lbl not in reported_dup_pairs:
                    reported_dup_pairs.add(pair_lbl)
                    msg = f"duplicate_rhyme_word_in_stanza វគ្គ{st_i + 1} ប្រើពាក្យចួនដដែល «{w_clean}» ({pair_lbl})"
                    duplicate_rhyme_errors.append(msg)
                    intra_rhyme_errors.append(msg)
                    rhyme_errors.append(msg)
                    errors.append(msg)
            else:
                seen_stanza_rhyme_words[w_clean] = (l_idx, s_idx)

        # Cross-stanza rhyme & register check (NEVER skip short lines: fall back to last syllable!)
        if st_i > 0 and len(stanzas[st_i - 1]) == expected_lines and cross_links:
            prev_st = stanzas[st_i - 1]
            pl, ps, cl, cs = cross_links[0]
            pw = _get_syllable_word_at(prev_st[pl], ps)
            if not pw:
                psyls = split_khmer_syllables(prev_st[pl])
                pw = psyls[-1] if psyls else ""
            cw = _get_syllable_word_at(st[cl], cs)
            if not cw:
                csyls = split_khmer_syllables(st[cl])
                cw = csyls[-1] if csyls else ""
            if pw and cw:
                if not rhymes_match(pw, cw, strict_register=strict_register):
                    reg_only, r1, r2 = is_register_only_mismatch(pw, cw) if strict_register else (False, "", "")
                    if reg_only:
                        msg = f"register_mismatch missing_cross_stanza_rhyme ឆ្លងវគ្គ {st_i}→{st_i + 1}: «{pw}»[{r1}]↔«{cw}»[{r2}]"
                        register_errors.append(msg)
                    else:
                        msg = f"missing_cross_stanza_rhyme ឆ្លងវគ្គ {st_i}→{st_i + 1}: «{pw}»↔«{cw}»"
                    cross_rhyme_errors.append(msg)
                    rhyme_errors.append(msg)
                    errors.append(msg)
                else:
                    # Also verify transitive cross-stanza targets against `pw` (catches `S1:7.4 ណាយ [a] ≠ S2:6.4 មាយ [o]`)
                    for pl2, ps2, cl2, cs2 in cross_links[1:]:
                        cw2 = _get_syllable_word_at(st[cl2], cs2)
                        if cw2 and not rhymes_match(pw, cw2, strict_register=strict_register):
                            ro2, r1b, r2b = is_register_only_mismatch(pw, cw2) if strict_register else (False, "", "")
                            if ro2:
                                msg = f"register_mismatch ឆ្លងវគ្គ {st_i}→{st_i + 1}: {pl2 + 1}.{ps2 + 1}«{pw}»[{r1b}]↔{cl2 + 1}.{cs2 + 1}«{cw2}»[{r2b}]"
                                register_errors.append(msg)
                                cross_rhyme_errors.append(msg)
                                rhyme_errors.append(msg)
                                errors.append(msg)

    # Ban duplicate end-rhyme words across different stanzas (`repeated_rhyme_word_across_stanzas`)
    seen_end_words: Dict[str, int] = {}
    for st_i, st in enumerate(stanzas):
        if len(st) != expected_lines:
            continue
        st_end_words = set()
        for ln in st:
            syls = split_khmer_syllables(ln)
            if syls:
                st_end_words.add(_strip_khmer_word(syls[-1]))
        for ew in sorted(st_end_words):
            if not ew or ew in WEAK_RHYME_ENDINGS:
                continue
            if ew in seen_end_words and seen_end_words[ew] != st_i:
                msg = f"repeated_rhyme_word_across_stanzas: ពាក្យចុងចួន «{ew}» ជាន់គ្នាក្នុងវគ្គទី{seen_end_words[ew] + 1} និងវគ្គទី{st_i + 1}"
                duplicate_rhyme_errors.append(msg)
                intra_rhyme_errors.append(msg)
                rhyme_errors.append(msg)
                errors.append(msg)
            else:
                seen_end_words[ew] = st_i

    return {
        "ok": len(errors) == 0 and not topic_leak,
        "errors": errors,
        "syllable_errors": syl_errors,
        "hemistich_errors": hemistich_errors,
        "rhyme_errors": rhyme_errors,
        "line_count_errors": line_count_errors,
        "cross_rhyme_errors": cross_rhyme_errors,
        "intra_rhyme_errors": intra_rhyme_errors,
        "register_errors": register_errors,
        "duplicate_rhyme_errors": duplicate_rhyme_errors,
        "nonsense_errors": nonsense_errors,
        "craft_warnings": craft_warnings,
        "script_ok": script_ok,
        "topic_leak": topic_leak,
        "has_chat_question": has_chat_question,
    }


def score_poetic_craft(
    stanzas: List[List[str]],
    meter_key: str,
    topic: str = "",
) -> Dict[str, Any]:
    """
    Strictly bounded `0.0 <= total_score <= 100.0` poetic rule & craft scorer.
    Heavy penalties ensure rule-breaking or nonsense poems always score < 60:
    - `line_count_mismatch`: -40
    - `missing_cross_stanza_rhyme`: -25
    - `missing_intra_rhyme`: -15
    - `hemistich_mismatch`: -12
    - `syllable_error`: -10
    - `nonsense_or_forced_phrase`: -25
    """
    val = validate_poem(stanzas, meter_key, topic=topic, strict_register=True)
    score = 100.0
    score -= len(val["line_count_errors"]) * 40.0
    score -= len(val["cross_rhyme_errors"]) * 25.0
    score -= len(val["intra_rhyme_errors"]) * 15.0
    score -= len(val.get("hemistich_errors", [])) * 12.0
    score -= len(val["syllable_errors"]) * 10.0
    score -= len(val["nonsense_errors"]) * 25.0
    score -= len(val["craft_warnings"]) * 6.0
    if not val["script_ok"]:
        score -= 60.0
    if val["topic_leak"]:
        score -= 30.0

    internal_rhymes = 0
    alliterations = 0
    repetitions = 0
    imagery_hits = 0

    all_lines = [ln for st in stanzas for ln in st]
    full_text = " ".join(all_lines)
    domain = _detect_topic_domain(topic)
    hints = _TOPIC_IMAGERY_BANK.get(domain, []) + [
        "ទៀន", "ពន្លឺ", "ផ្លូវ", "មាគ៌ា", "ប្រទីប", "ផ្កា", "រស្មី", "ទឹក", "ភ្នំ", "ម្លប់", "កួរស្រូវ", "ដួងចិត្ត", "ញើស",
    ]
    for h in dict.fromkeys(hints):
        if h in full_text:
            imagery_hits += 1

    for ln in all_lines:
        syls = split_khmer_syllables(ln)
        seen_rk: Dict[Tuple[str, str], int] = {}
        for idx, sy in enumerate(syls):
            rk = khmer_rhyme_key(sy, include_register=False)[:2]
            if rk[0] and rk in seen_rk and syls[seen_rk[rk]] != sy:
                internal_rhymes += 1
            seen_rk[rk] = idx
        for idx in range(len(syls) - 1):
            # NEVER award alliteration bonus for forced doubled syllables (`ថែថែ`, `ស្នងស្នង`)!
            if syls[idx] == syls[idx + 1]:
                continue
            c1 = next((c for c in syls[idx] if c in _CONSONANTS), "")
            c2 = next((c for c in syls[idx + 1] if c in _CONSONANTS), "")
            if c1 and c1 == c2:
                alliterations += 1
        for idx in range(len(syls) - 2):
            if syls[idx] == syls[idx + 2] and syls[idx] != syls[idx + 1] and syls[idx] not in ("នៃ", "ជា", "ដ៏"):
                repetitions += 1

    # Small bounded tie-breaker bonus ONLY when poem has zero critical structural/nonsense errors
    has_critical = bool(val["line_count_errors"] or val["nonsense_errors"] or not val["script_ok"])
    craft_bonus = 0.0
    if val["ok"]:
        craft_bonus = min(
            10.0,
            min(3.0, internal_rhymes * 1.0)
            + min(3.0, alliterations * 0.75)
            + min(2.0, repetitions * 1.0)
            + min(2.0, imagery_hits * 0.5),
        )
    raw_total = score + craft_bonus
    if has_critical:
        raw_total = min(raw_total, 55.0)
    total = round(max(0.0, min(100.0, raw_total)), 1)
    return {
        "total_score": total,
        "validation": val,
        "internal_rhymes": internal_rhymes,
        "alliterations": alliterations,
        "repetitions": repetitions,
        "parallel_repetitions": repetitions,
        "imagery_hits": imagery_hits,
    }


# ---------------------------------------------------------------------------
# Telegram Quote Formatter (`<blockquote>...</blockquote>` + HTML Escape)
# ---------------------------------------------------------------------------

def format_poem_telegram_html(
    title: str,
    meter_label: str,
    stanzas: List[List[str]],
    note: str = "",
    meter_key: Optional[str] = None,
) -> str:
    """
    Formats a Khmer poem cleanly for Telegram `parse_mode="HTML"` with
    `<b>Title (Meter)</b>` and `<blockquote>...</blockquote>`.
    Enforces rhythm spacing & ` ។` endings when `meter_key` is provided.
    Strictly escapes HTML entities and strips any accidental `|` markers.
    """
    clean_title = strip_syllable_markers(title or "កំណាព្យខ្មែរ").strip()
    clean_meter = strip_syllable_markers(meter_label or "").strip()
    header_txt = f"{clean_title} ({clean_meter})" if clean_meter and clean_meter not in clean_title else clean_title

    norm_stanzas = normalize_stanza_punctuation(stanzas, meter_key=meter_key) if meter_key else stanzas
    cleaned_stanzas: List[str] = []
    for st in norm_stanzas:
        lines = [strip_syllable_markers(ln) for ln in st if strip_syllable_markers(ln)]
        if lines:
            cleaned_stanzas.append("\n".join(lines))
    body_txt = "\n\n".join(cleaned_stanzas).strip()

    esc_header = _html.escape(header_txt, quote=False)
    esc_body = _html.escape(body_txt, quote=False)

    out = f"<b>{esc_header}</b>\n\n<blockquote>{esc_body}</blockquote>"
    if note:
        esc_note = _html.escape(strip_syllable_markers(note).strip(), quote=False)
        out += f"\n\n<i>{esc_note}</i>"
    return out


# ---------------------------------------------------------------------------
# Custom Exemplar Persistence (`/addpoem`) via `pc_queue_adapter` + Temp Fallback
# ---------------------------------------------------------------------------

_MEM_CUSTOM_LOCK = threading.RLock()
_MEM_CUSTOM_METERS: Dict[str, Dict[str, Dict[str, Any]]] = {}


def _custom_temp_path() -> str:
    return os.path.join(tempfile.gettempdir(), "dara_custom_poetry_meters.json")


def load_custom_meters(chat_id: int) -> Dict[str, Dict[str, Any]]:
    cid = str(chat_id)
    try:
        import pc_queue_adapter as _pqa
        val = _pqa._kv_get_json(f"{CUSTOM_METERS_KV_PREFIX}{cid}")
        if isinstance(val, dict):
            nested = val.get("meters")
            if isinstance(nested, dict):
                return {k: v for k, v in nested.items() if isinstance(v, dict)}
            return {k: v for k, v in val.items() if k != "_exp" and isinstance(v, dict)}
    except Exception:
        pass
    with _MEM_CUSTOM_LOCK:
        if cid in _MEM_CUSTOM_METERS:
            return dict(_MEM_CUSTOM_METERS[cid])
    try:
        p = _custom_temp_path()
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as fh:
                all_data = json.load(fh)
            if isinstance(all_data, dict) and isinstance(all_data.get(cid), dict):
                return all_data[cid]
    except Exception:
        pass
    return {}


def save_custom_meter(chat_id: int, name_kh: str, exemplar_text: str) -> Dict[str, Any]:
    cid = str(chat_id)
    clean_name = strip_syllable_markers(name_kh).strip()[:60]
    clean_ex = strip_syllable_markers(exemplar_text).strip()[:2000]
    stanzas = parse_poem_stanzas(clean_ex)
    if not clean_name or not stanzas:
        raise ValueError("ឈ្មោះបទ ឬកំណាព្យគម្រូមិនត្រឹមត្រូវ")
    if has_unexpected_script(clean_name + "\n" + clean_ex):
        raise ValueError("សូមប្រើតែអក្សរខ្មែរ Unicode សុទ្ធ (ហាមលាយអក្សរឡាវ/ថៃ/ភូមា)")

    key = "custom_" + re.sub(r"[^a-z0-9\u1780-\u17FF]+", "_", clean_name.lower()).strip("_")[:24]
    if not key or key == "custom_":
        key = f"custom_{int(time.time())}"
    line_syls = [count_khmer_syllables(ln) for ln in stanzas[0]]
    entry = {
        "key": key,
        "name_kh": clean_name,
        "aliases": [clean_name.lower()],
        "line_syllables": line_syls,
        "rhythm": [f"{c}" for c in line_syls],
        "rhyme_pairs": [],
        "cross_stanza_links": [],
        "rhyme_desc": f"គម្រូផ្ទាល់ខ្លួន ({len(line_syls)} ឃ្លា៖ {line_syls} ព្យាង្គ)",
        "exemplar_title": clean_name,
        "exemplar": "\n\n".join("\n".join(st) for st in stanzas[:2]),
        "note": "គម្រូបទកំណាព្យផ្ទាល់ខ្លួនដែលអ្នកបានរក្សាទុក។",
        "craft_note": "រក្សាទម្រង់ព្យាង្គ និងលំនាំដូចគម្រូដើម។",
        "is_custom": True,
    }

    existing = load_custom_meters(chat_id)
    if len(existing) >= MAX_CUSTOM_METERS_PER_CHAT and key not in existing:
        # Evict oldest custom meter
        oldest_key = next(iter(existing.keys()))
        existing.pop(oldest_key, None)
    existing[key] = entry

    with _MEM_CUSTOM_LOCK:
        _MEM_CUSTOM_METERS[cid] = dict(existing)

    try:
        import pc_queue_adapter as _pqa
        _pqa._kv_set_json(f"{CUSTOM_METERS_KV_PREFIX}{cid}", {"meters": existing}, ttl_sec=CUSTOM_METERS_TTL_SEC)
    except Exception:
        pass

    try:
        p = _custom_temp_path()
        all_data: Dict[str, Any] = {}
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                all_data = loaded
        all_data[cid] = existing
        tmp_p = f"{p}.{os.getpid()}.tmp"
        with open(tmp_p, "w", encoding="utf-8") as fh:
            json.dump(all_data, fh, ensure_ascii=False)
        os.replace(tmp_p, p)
    except Exception:
        pass

    return entry


def get_meter(meter_key: str, chat_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if meter_key in POETRY_METERS:
        return POETRY_METERS[meter_key]
    if chat_id is not None:
        return load_custom_meters(chat_id).get(meter_key)
    return None


# ---------------------------------------------------------------------------
# Intent Parsing & Argument Extraction
# ---------------------------------------------------------------------------

_METER_NAME_PATTERNS: List[Tuple[str, str]] = [
    ("peak_bram_buon", r"បទ\s*ពាក្យ\s*[៩9]|ពាក្យ\s*[៩9]"),
    ("peak_bram_bei", r"បទ\s*ពាក្យ\s*[៨8]|ពាក្យ\s*[៨8]"),
    ("peak_bram_pi", r"បទ\s*ពាក្យ\s*[៧7]|ពាក្យ\s*[៧7]"),
    ("peak_pram_muoy", r"បទ\s*ពាក្យ\s*[៦6]|ពាក្យ\s*[៦6]"),
    ("peak_buon", r"បទ\s*ពាក្យ\s*[៤4]|ពាក្យ\s*[៤4]"),
    ("kakakati", r"បទ\s*កាក\s*គតិ|កាក\s*គតិ"),
    ("phuchong_lila", r"បទ\s*ភុជង្គ\s*លីលា|ភុជង្គ\s*លីលា|ភុជង្គ"),
    ("bathyavatt", r"បទ\s*បឋ្យា\s*វត្ត|បឋ្យា\s*វត្ត|បឋ្យា"),
    ("bantol_kak", r"បទ\s*បន្ទោល\s*កាក|បន្ទោល\s*កាក"),
    ("pumnol", r"បទ\s*ពំនោល|ពំនោល"),
]

_NATURAL_POEM_START_RE = re.compile(
    r"^\s*(?:សូម\s*|ជួយ\s*)?(?:តែង|សរសេរ|បង្កើត|និពន្ធ)\s*(?:កំណាព្យ|កាព្យ)",
    re.IGNORECASE,
)
_QUESTION_GUARD_RE = re.compile(r"(?:បានអត់|កើតអត់|ចេះអត់|យ៉ាងម៉េច|តើ\s+.*(?:\?|អត់)|ជាអ្វី|មានប៉ុន្មាន)")


def resolve_meter_from_text(text: str, chat_id: Optional[int] = None) -> Tuple[Optional[str], str]:
    """
    Matches a meter key inside `text` and returns `(meter_key_or_None, remaining_text)`.
    """
    raw = (text or "").strip()
    if not raw:
        return None, ""
    for key, pat in _METER_NAME_PATTERNS:
        m = re.search(pat, raw, flags=re.IGNORECASE)
        if m:
            rem = (raw[:m.start()] + " " + raw[m.end():]).strip()
            return key, re.sub(r"\s{2,}", " ", rem)
    # Direct key match
    for key in POETRY_METERS:
        if key in raw.lower():
            rem = re.sub(re.escape(key), "", raw, flags=re.IGNORECASE).strip()
            return key, rem
    # Custom meters match
    if chat_id is not None:
        customs = load_custom_meters(chat_id)
        for key, entry in customs.items():
            nm = str(entry.get("name_kh") or "").strip()
            if nm and nm in raw:
                return key, raw.replace(nm, "").strip()
    return None, raw


def parse_poem_args(raw_args: str, chat_id: Optional[int] = None) -> Dict[str, Any]:
    """Extracts `(meter_key, topic, num_stanzas)` from `/poem` or natural-language input (strips outer wrappers first)."""
    text = clean_incoming_text(raw_args or "")
    num_stanzas = 2
    m_st = re.search(r"([១២៣៤៥៦1-6])\s*(?:វគ្គ|stanzas?)", text, flags=re.IGNORECASE)
    if m_st:
        num_stanzas = int(m_st.group(1).translate(_KHMER_TO_ARABIC))
        text = (text[:m_st.start()] + " " + text[m_st.end():]).strip()
    num_stanzas = max(MIN_STANZAS, min(MAX_STANZAS, num_stanzas))

    meter_key, rem = resolve_meter_from_text(text, chat_id=chat_id)
    # Remove leading filler verbs/prepositions
    rem = re.sub(
        r"^\s*(?:សូម\s*|ជួយ\s*)?(?:តែង|សរសេរ|បង្កើត|និពន្ធ)?\s*(?:កំណាព្យ|កាព្យ)?\s*(?:ខ្មែរ)?\s*(?:បទ)?\s*(?:អំពី|ពី|រឿង|ស្ដីពី|ស្តីពី|ប្រធានបទ|ប្រធាន)?\s*[:៖]?\s*",
        "",
        rem,
        flags=re.IGNORECASE,
    ).strip()
    rem = re.sub(r"\s{2,}", " ", rem)
    return {
        "meter_key": meter_key or "peak_bram_pi",
        "meter_explicit": meter_key is not None,
        "topic": rem,
        "num_stanzas": num_stanzas,
    }


def is_natural_poetry_trigger(text: str, chat_id: Optional[int] = None) -> bool:
    """
    Strict natural-language trigger (sanitizes outer backticks/quotes FIRST!)
    Matches:
    - Explicit compose verbs + `កំណាព្យ`/`កាព្យ` (e.g. `` `តែងកំណាព្យបទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ` ``)
    - Bare meter name + topic (e.g. `បទពាក្យ ៨ រឿងស្រុកស្រែ ២ វគ្គ`)
    Strictly excludes essays (`តែងសេចក្ដី`/`សំណេរ`) and normal questions (`បានអត់`, `តើ...?`).
    """
    s = clean_incoming_text(text)
    if not s or s.startswith("/"):
        return False
    if "តែងសេចក្ដី" in s or "តែងសេចក្តី" in s or "សំណេរ" in s:
        return False
    if _QUESTION_GUARD_RE.search(s):
        return False
    if _NATURAL_POEM_START_RE.search(s):
        return True
    # Bare meter + clear topic trigger (requires explicit `បទ` or meter name + >=4 chars topic)
    mkey, rem = resolve_meter_from_text(s, chat_id=chat_id)
    if mkey and not re.fullmatch(r"[0-9\s]+", s):
        # Avoid matching tiny bare numbers like "4" or "7" alone
        if re.search(r"[\u1780-\u17FF]{3,}", s):
            parsed = parse_poem_args(s, chat_id=chat_id)
            if parsed["topic"] and len(parsed["topic"]) >= 3:
                # Require explicit poetry/topic cue if meter alias was short
                if any(cue in s for cue in ("បទ", "រឿង", "អំពី", "ពី", "វគ្គ", "កំណាព្យ", "កាព្យ", "កាកគតិ", "ភុជង្គ", "បឋ្យាវត្ត", "បន្ទោលកាក", "ពំនោល")):
                    return True
    return False


# ---------------------------------------------------------------------------
# Gemini Multi-Key Best-of-N Generator + Targeted Repair
# ---------------------------------------------------------------------------

def _build_meter_rhyme_checklist_kh(meter: Dict[str, Any], num_stanzas: int) -> str:
    """Builds an explicit 1-indexed rhyme & register verification checklist for Gemini Thinking."""
    key = meter.get("key") or ""
    table_map = {
        "kakakati": "ក្នុងវគ្គនីមួយៗ៖ (ក) 1.4 = 2.4 = 3.2, (ខ) 3.4 = 5.4 = 6.4 = 7.2, (គ) 4.4 = 5.2 | ឆ្លងវគ្គ៖ វគ្គមុន 7.4 = វគ្គថ្មី 3.4 (= 5.4 = 6.4 = 7.2)",
        "peak_bram_pi": "ក្នុងវគ្គនីមួយៗ៖ (ក) 1.7 = 2.4, (ខ) 2.7 = 3.7 = 4.4 | ឆ្លងវគ្គ៖ វគ្គមុន 4.7 = វគ្គថ្មី 2.7 (= 3.7 = 4.4)",
        "peak_bram_bei": "ក្នុងវគ្គនីមួយៗ៖ (ក) 1.8 = 2.3 (ឬ 2.5), (ខ) 2.8 = 3.8 = 4.3 (ឬ 4.5) | ឆ្លងវគ្គ៖ វគ្គមុន 4.8 = វគ្គថ្មី 2.8 (= 3.8)",
        "bathyavatt": "ក្នុងវគ្គនីមួយៗ៖ (ក) 1.8 = 2.4, (ខ) 2.8 = 3.8 = 4.4 | ឆ្លងវគ្គ៖ វគ្គមុន 4.8 = វគ្គថ្មី 2.8 (= 3.8 = 4.4)",
        "peak_buon": "ក្នុងវគ្គនីមួយៗ៖ (ក) 1.4 = 2.2, (ខ) 2.4 = 3.4 = 4.2 | ឆ្លងវគ្គ៖ វគ្គមុន 4.4 = វគ្គថ្មី 2.4 (= 3.4 = 4.2)",
        "peak_pram_muoy": "ក្នុងវគ្គនីមួយៗ៖ (ក) 1.6 = 2.2, (ខ) 2.6 = 3.6 = 4.2 | ឆ្លងវគ្គ៖ វគ្គមុន 4.6 = វគ្គថ្មី 2.6 (= 3.6 = 4.2)",
        "peak_bram_buon": "ក្នុងវគ្គនីមួយៗ៖ (ក) 1.9 = 2.3, (ខ) 2.9 = 3.9 = 4.3 | ឆ្លងវគ្គ៖ វគ្គមុន 4.9 = វគ្គថ្មី 2.9 (= 3.9 = 4.3)",
        "phuchong_lila": "ក្នុងវគ្គនីមួយៗ៖ 1.6 = 2.4 = 3.2 | ឆ្លងវគ្គ៖ វគ្គមុន 3.4 = វគ្គថ្មី 1.6 (= 2.4 = 3.2)",
        "bantol_kak": "ក្នុងវគ្គនីមួយៗ៖ (ក) 1.6 = 2.2, (ខ) 2.4 = 3.6 = 4.2 | ឆ្លងវគ្គ៖ វគ្គមុន 4.4 = វគ្គថ្មី 2.4 (= 3.6 = 4.2)",
        "pumnol": "ក្នុងវគ្គនីមួយៗ៖ 1.6 = 2.4 = 3.2 | ឆ្លងវគ្គ៖ វគ្គមុន 3.6 = វគ្គថ្មី 1.6 (= 2.4 = 3.2)",
    }
    return table_map.get(key, f"លំនាំចួន៖ {meter.get('rhyme_desc', '')}")


def _build_poetry_system_prompt(
    meter: Dict[str, Any],
    topic: str,
    num_stanzas: int,
    skeleton: Dict[str, Any],
) -> str:
    syls_desc = ", ".join(str(x) for x in meter["line_syllables"])
    rhythm_desc = " / ".join(meter["rhythm"])
    n_lines = len(meter["line_syllables"])
    rhyme_checklist = _build_meter_rhyme_checklist_kh(meter, num_stanzas)
    rhyme_bank_hint = format_rhyme_skeleton_prompt(skeleton)
    extra_example = ""
    if meter.get("key") == "kakakati":
        extra_example = (
            f"\nគម្រូអត្ថន័យបន្ថែម (សម្រាប់រៀនរចនាសម្ព័ន្ធ និងរសជាតិអក្សរសិល្ប៍ប៉ុណ្ណោះ — សូមតែងថ្មី ហាមចម្លងពាក្យដដែលៗទាំងស្រុង!)៖\n"
            f"{KAKAKATI_MOTHER_BENCHMARK}\n"
        )
    elif meter.get("key") == "peak_bram_pi":
        extra_example = (
            f"\nគម្រូទី ២ «គុណគ្រូ (បទពាក្យ ៧)» (សម្រាប់រៀនរសជាតិអក្សរសិល្ប៍ ចួន-ផ្ទួន-រណ្ដំ-អត្ថរូប-អត្ថរស ប៉ុណ្ណោះ — សូមតែងថ្មី ហាមចម្លងពាក្យដដែលៗទាំងស្រុង!)៖\n"
            f"{PEAK_BRAM_PI_TEACHER_BENCHMARK}\n"
        )

    return (
        "អ្នកជាកវីនិពន្ធខ្មែរកម្រិតសាស្ត្រាចារ្យអក្សរសិល្ប៍ ដែលតែងកំណាព្យដូចកវីខ្មែរពិតៗ៖ "
        "មានអត្ថន័យជ្រាលជ្រៅ អត្ថរូបរស់រវើក អត្ថរសណែងណង និងគោរពក្បួនចំនួនព្យាង្គ ចង្វាក់ផ្អាក ចំណាប់ចុងចួនគ្រប់ទីតាំង និងពួកសូរ អ/អ៊ ១០០%។\n\n"
        f"បទកំណាព្យ៖ {meter['name_kh']} — exact {num_stanzas} វគ្គ, exact {n_lines} បន្ទាត់/វគ្គ, "
        f"ព្យាង្គ [{syls_desc}], ចង្វាក់ផ្អាក {rhythm_desc}។\n"
        f"តារាងទីតាំងចួនដាច់ខាត៖ {rhyme_checklist}។\n\n"
        f"គម្រូដើម («{meter['exemplar_title']}»)៖\n{meter['exemplar']}\n"
        f"{extra_example}\n"
        f"{rhyme_bank_hint}\n\n"
        "មុននឹងបញ្ចេញចម្លើយ ចូរប្រើការគិត (Thinking) អនុវត្ត ៤ ជំហានផ្ទៀងផ្ទាត់នេះជាដាច់ខាត៖\n"
        "ជំហានទី ១ (រៀបសាច់រឿង & ឃ្លាបិទចុងក្រោយ)៖ រៀបសាច់រឿងមានន័យពេញលេញ ស៊ីសង្វាក់គ្នាពីវគ្គទី ១ ដល់វគ្គចុងក្រោយឱ្យចំប្រធានបទពិត (ហាមចម្លងពាក្យ សិក្សា/វិជ្ជា ពីគម្រូ បើប្រធានបទខុស!)។ ៣–៤ ព្យាង្គចុងក្រោយនៃវគ្គចុងក្រោយ ត្រូវតែបិទសាច់រឿងឱ្យណែងណង និងតភ្ជាប់នឹងប្រធានបទ (ឧ. តបគុណគ្រូ, សងគុណម្ដាយ, ឆ្ពោះរុងរឿង) — ហាមដាក់ពាក្យបំពេញទទេដាច់ន័យដូច «ថ្លៃប្រពៃ» នៅចុងក្រោយ!\n"
        "ជំហានទី ២ (រាប់ព្យាង្គតាមផ្នែកផ្អាក)៖ រាប់ព្យាង្គគ្រប់ផ្នែកផ្អាកដាច់ដោយឡែក (`4 + 3`, `3 + 2 + 3`, `4 + 4`, `2 + 2 + 2`, `3 + 3 + 3`) ឱ្យគ្រប់ exact ១០០% មុនបញ្ចេញ `<poem>` (ហាមចេញ `5 + 3`, `5 + 2`, `6 + 3` ជាដាច់ខាត! ចំណាំ៖ លោកគ្រូ=២, ចំណេះ=២, បង្រៀន=២, បង្ហាត់=២, អត្ថន័យ=៣, ហឫទ័យ=៣, កតញ្ញូ=៣, ប្រពៃ=២, ជោគជ័យ=២)។\n"
        "ជំហានទី ៣ (ផ្ទៀងចួន និងពួកសូរ អ/អ៊)៖ ផ្ទៀងគ្រប់គូពាក្យចួនតាមតារាងខាងលើឱ្យត្រូវ ១០០%៖\n"
        "  • ពាក្យក្នុងក្រុមចួនតែមួយ ត្រូវតែមានស្រៈ+តួប្រកបដូចគ្នា និងពួកសូរ «អ» ឬ «អ៊» ដូចគ្នាដាច់ខាត៖ ដី/ថ្មី/សម្ដី (`-ី`) ≠ ន័យ/ជ័យ/ទ័យ (`-័យ` ពួក អ៊) ≠ ថ្ងៃ/ថ្លៃ/ប្រពៃ (`-ៃ` ពួក អ); កាយ/សាយ/ឆ្ងាយ/ណាយ/ម្ដាយ/ស្រាយ/ស្ដាយ (`-ាយ` ពួក អ) ≠ មាយ/រាយ/លាយ/ទាយ (`-ាយ` ពួក អ៊)!\n"
        "  • ហាមប្រើពាក្យចួនដដែលជាន់គ្នាក្នុងវគ្គតែមួយ និងហាមជាន់ពាក្យចុងចួនឆ្លងវគ្គ។\n"
        "ជំហានទី ៤ (សិល្បៈ ចួន-ផ្ទួន-រណ្ដំ & អត្ថន័យធម្មជាតិ)៖ យ៉ាងតិចក្នុង ១ វគ្គត្រូវមានផ្ទួនសិល្បៈ (`ទាំង...ទាំង`, `រៀន...រៀន`) ឬរណ្ដំព្យញ្ជនៈ (`នឿយណាយ`, `បង្ហាត់បង្រៀន`, `សុខសាន្ត`, `ថ្កើងថ្កាន`) ឬចួនក្នុងឃ្លា (`កាយ↔ស្ដាយ`, `ត្រិះ↔រិះ`) — ហាមដាច់ខាតពាក្យស្ទួនគ្មានន័យដូច `សព្វសាយសាយ` / `សាយសាយ` / `ថែថែ` / `ស្នងស្នង` និងលុបចោលភ្លាមឃ្លាឆ្គង/ផ្ទុយន័យ (ដូច `កូនត្រូវទំនេរ`, `តបស្នងរាយមាយ`, `រំលែកទុក្ខស្រាយ`)!\n"
        "ប្រើតែអក្សរខ្មែរ Unicode សុទ្ធ (គ្មានឡាវ/ថៃ/ភូមា, គ្មាន `|`, គ្មានសំណួរ `?`) និងបញ្ចប់វគ្គនីមួយៗដោយ « ។»។\n\n"
        "បន្ទាប់ពីផ្ទៀងត្រូវ ១០០% ហើយ សូមឆ្លើយតែទម្រង់ Plain-Text នេះប៉ុណ្ណោះ (គ្មាន JSON!)៖\n"
        "<title>ចំណងជើងកំណាព្យ</title>\n"
        "<poem>\n"
        "...តួកំណាព្យស្អាតតាមបទ និងដកឃ្លាចង្វាក់ដូចគម្រូ...\n"
        "</poem>"
    )


def _extract_json_poem(raw_txt: str) -> Tuple[str, str]:
    """
    Extracts `(title, poem_text)` from Gemini-Web Native Plain-Text `<title>...</title><poem>...</poem>`
    tags FIRST, with clean plain-text fallback and legacy JSON support for existing tests.
    """
    txt = (raw_txt or "").strip()
    if not txt:
        return "", ""

    # 1. Preferred Gemini-Web plain-text XML-like tags (`<title>` + `<poem>`)
    m_poem = re.search(r"<poem>\s*(.*?)\s*</poem>", txt, flags=re.DOTALL | re.IGNORECASE)
    if m_poem:
        m_title = re.search(r"<title>\s*(.*?)\s*</title>", txt, flags=re.DOTALL | re.IGNORECASE)
        title = strip_syllable_markers(m_title.group(1)).strip() if m_title else ""
        # Strip accidental `(បទ...)` duplicate suffix inside title if model added it
        title = re.sub(r"\s*\(បទ[^)]*\)\s*$", "", title).strip()
        poem = strip_syllable_markers(m_poem.group(1))
        return title, poem

    # 2. Legacy JSON compatibility (used by older unit tests / repair mocks)
    if "{" in txt and "}" in txt:
        m = re.search(r"\{.*\}", txt, flags=re.DOTALL)
        if m:
            try:
                obj = json.loads(m.group(0))
                if isinstance(obj, dict):
                    title = str(obj.get("title") or "").strip()
                    raw_st = obj.get("stanzas")
                    if isinstance(raw_st, list) and raw_st:
                        st_blocks: List[str] = []
                        for st in raw_st:
                            if isinstance(st, dict) and isinstance(st.get("lines_syllables"), list):
                                lines: List[str] = []
                                for syl_row in st["lines_syllables"]:
                                    if isinstance(syl_row, list):
                                        joined = strip_syllable_markers("".join(str(x).strip() for x in syl_row if str(x).strip()))
                                        if joined:
                                            lines.append(joined)
                                    elif isinstance(syl_row, str) and strip_syllable_markers(syl_row):
                                        lines.append(strip_syllable_markers(syl_row))
                                if lines:
                                    st_blocks.append("\n".join(lines))
                            elif isinstance(st, list):
                                lines = [strip_syllable_markers(str(ln)) for ln in st if strip_syllable_markers(str(ln))]
                                if lines:
                                    st_blocks.append("\n".join(lines))
                            elif isinstance(st, str) and strip_syllable_markers(st):
                                st_blocks.append(strip_syllable_markers(st))
                        if st_blocks:
                            return title, "\n\n".join(st_blocks)
                    if obj.get("poem"):
                        return title, strip_syllable_markers(str(obj.get("poem") or ""))
            except Exception:
                pass

    # 3. Clean plain-text fallback when model omits `<poem>` tags
    m_title = re.search(r"<title>\s*(.*?)\s*</title>", txt, flags=re.DOTALL | re.IGNORECASE)
    title = strip_syllable_markers(m_title.group(1)).strip() if m_title else ""
    body = re.sub(r"<title>.*?</title>", "", txt, flags=re.DOTALL | re.IGNORECASE)
    body = re.sub(r"</?poem>", "", body, flags=re.IGNORECASE)
    body = re.sub(r"```(?:text|markdown|poem)?|```", "", body)
    return title, strip_syllable_markers(body)


def evaluate_poem_meaning(
    stanzas: List[List[str]],
    topic: str,
    meter_key: str = "kakakati",
    llm_fn: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Fast Semantic Meaning Critic Gate (`temperature=0.1`, JSON output).
    Returns `{"meaning_score": 0..100, "naturalness_score": 0..100, "bad_phrases": [...], "verdict": "pass|revise"}`.
    Degrades gracefully if LLM critic is unavailable.
    """
    poem_txt = "\n\n".join("\n".join(st) for st in stanzas)
    critic_sys = (
        "អ្នកជាគ្រូអក្សរសាស្ត្រខ្មែរជំនាញត្រួតពិនិត្យអត្ថន័យ និងធម្មជាតិនៃកំណាព្យខ្មែរ។\n"
        "ចូរវាយតម្លៃតឹងរ៉ឹងរកពាក្យ/ឃ្លាបង្ខំចួនអត់ន័យ ផ្ទុយន័យ ឬមិនមែនជាភាសាខ្មែរធម្មជាតិ "
        "(ឧ. ពរពោះពាស, ចិត្តល្អឥតអរ, បីបមបបោរ, ការពារកូនចេះ, រក្សាចិត្តចង់, ក្រែងក្រឡាស់រឿង)។\n"
        "ឆ្លើយតែ JSON មួយប៉ុណ្ណោះ៖\n"
        '{"meaning_score": 0, "naturalness_score": 0, "bad_phrases": [{"line": "...", "phrase": "...", "reason": "..."}], "verdict": "pass"}'
    )
    critic_usr = f"ប្រធានបទ៖ «{topic}» (បទ៖ {meter_key})\n\nកំណាព្យ៖\n{poem_txt}"
    caller = llm_fn or (lambda sp, up, temperature=0.1: _call_gemini_text_once(sp, up, temperature=temperature, timeout_sec=(4.0, 9.0)))
    try:
        ok, raw, _err = caller(critic_sys, critic_usr, 0.1)
    except TypeError:
        try:
            ok, raw, _err = caller(critic_sys, critic_usr, temperature=0.1)
        except Exception:
            return {"meaning_score": 80.0, "naturalness_score": 80.0, "bad_phrases": [], "verdict": "pass", "evaluated": False}
    except Exception:
        return {"meaning_score": 80.0, "naturalness_score": 80.0, "bad_phrases": [], "verdict": "pass", "evaluated": False}

    if not ok or not raw:
        return {"meaning_score": 80.0, "naturalness_score": 80.0, "bad_phrases": [], "verdict": "pass", "evaluated": False}

    m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if not m:
        return {"meaning_score": 80.0, "naturalness_score": 80.0, "bad_phrases": [], "verdict": "pass", "evaluated": False}
    try:
        obj = json.loads(m.group(0))
        m_sc = max(0.0, min(100.0, float(obj.get("meaning_score", 80.0))))
        n_sc = max(0.0, min(100.0, float(obj.get("naturalness_score", m_sc))))
        bad_raw = obj.get("bad_phrases") or []
        bad_list = [b for b in bad_raw if isinstance(b, dict) and (b.get("phrase") or b.get("reason"))]
        verdict = str(obj.get("verdict") or ("revise" if (m_sc < 78.0 or bad_list) else "pass")).lower().strip()
        if m_sc < 78.0 or bad_list:
            verdict = "revise"
        return {
            "meaning_score": round(m_sc, 1),
            "naturalness_score": round(n_sc, 1),
            "bad_phrases": bad_list,
            "verdict": verdict,
            "evaluated": True,
        }
    except Exception:
        return {"meaning_score": 80.0, "naturalness_score": 80.0, "bad_phrases": [], "verdict": "pass", "evaluated": False}


POETRY_BUDGET_SEC = 48.0
POETRY_PRO_TIMEOUT_SEC = 25.0
POETRY_FLASH_TIMEOUT_SEC = 20.0
POETRY_PER_CALL_TIMEOUT_SEC = 25.0


def _short_model_tag(model_name: str, active_tb: Optional[int] = None) -> str:
    low = (model_name or "").strip().lower()
    if "2.5-pro" in low:
        return "pro"
    if "2.5-flash-lite" in low:
        return "lite"
    if "2.5-flash" in low:
        return "flash0" if active_tb == 0 else "flash"
    if "2.0-flash" in low:
        return "2.0-flash"
    return low[:16] or "model"


def _get_model_read_timeout(model_name: str, fallback_read: float) -> float:
    low = (model_name or "").strip().lower()
    if "pro" in low:
        return min(float(fallback_read), POETRY_PRO_TIMEOUT_SEC)
    return min(float(fallback_read), POETRY_FLASH_TIMEOUT_SEC)
PENDING_METER_KV_PREFIX = "poetry:pending:"
PENDING_METER_TTL_SEC = 1800

_PENDING_METER_LOCK = threading.RLock()
_PENDING_METER_MEM: Dict[str, str] = {}


def _save_pending_meter(chat_id: int, meter_key: str) -> None:
    cid = str(chat_id)
    with _PENDING_METER_LOCK:
        _PENDING_METER_MEM[cid] = meter_key
    try:
        import pc_queue_adapter as _pqa
        _pqa._kv_set_json(f"{PENDING_METER_KV_PREFIX}{cid}", {"meter_key": meter_key}, ttl_sec=PENDING_METER_TTL_SEC)
    except Exception:
        pass


def _load_pending_meter(chat_id: int, clear: bool = False) -> Optional[str]:
    cid = str(chat_id)
    val_key: Optional[str] = None
    with _PENDING_METER_LOCK:
        val_key = _PENDING_METER_MEM.pop(cid, None) if clear else _PENDING_METER_MEM.get(cid)
    if not val_key:
        try:
            import pc_queue_adapter as _pqa
            rec = _pqa._kv_get_json(f"{PENDING_METER_KV_PREFIX}{cid}")
            if isinstance(rec, dict) and rec.get("meter_key"):
                val_key = str(rec["meter_key"])
            if clear and val_key:
                _pqa._kv_set_json(f"{PENDING_METER_KV_PREFIX}{cid}", {"meter_key": ""}, ttl_sec=1)
        except Exception:
            pass
    return val_key or None


def _send_status_msg(bot: Any, chat_id: int, text: str, reply_to_message_id: Optional[int] = None) -> Optional[int]:
    """Sends a waiting status message and returns its message_id when available."""
    if hasattr(bot, "send_message_with_id"):
        try:
            mid = bot.send_message_with_id(chat_id, text, reply_to_message_id=reply_to_message_id, parse_mode="HTML")
            if isinstance(mid, int):
                return mid
        except Exception:
            pass
    try:
        res = bot.send_message(chat_id, text, reply_to_message_id=reply_to_message_id, parse_mode="HTML")
        if isinstance(res, dict) and isinstance(res.get("message_id"), int):
            return res["message_id"]
    except Exception:
        pass
    return None


def _deliver_or_edit_poem(
    bot: Any,
    chat_id: int,
    status_msg_id: Optional[int],
    reply_to_message_id: Optional[int],
    html_text: str,
    reply_markup: Optional[Dict[str, Any]] = None,
) -> None:
    """Updates status message in place with final poem, or falls back to delete+send_message."""
    if status_msg_id and hasattr(bot, "edit_message_text"):
        try:
            edited = bot.edit_message_text(
                chat_id,
                status_msg_id,
                html_text,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
            if edited is not False:
                return
        except Exception as edit_exc:
            print(f"[PoetryEngine EditWarning] {type(edit_exc).__name__}")
    if status_msg_id and hasattr(bot, "delete_message"):
        try:
            bot.delete_message(chat_id, status_msg_id)
        except Exception:
            pass
    bot.send_message(
        chat_id,
        html_text,
        reply_to_message_id=reply_to_message_id,
        parse_mode="HTML",
        reply_markup=reply_markup,
    )


def _call_gemini_text_once(
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.70,
    timeout_sec: Tuple[float, float] = (4.0, POETRY_PRO_TIMEOUT_SEC),
    deadline_ts: Optional[float] = None,
    max_attempts: int = 20,
    thinking_budget: Optional[int] = None,
    max_output_tokens: int = 4096,
    json_mode: bool = False,
) -> Tuple[bool, str, str]:
    """
    Gemini-Web Native Mode caller (Plain-Text generation by default — NO forced JSON!):
    - Balanced Deep Thinking across ALL healthy keys before any lite fallback:
      1) `gemini-2.5-pro (thinkingBudget: 2048, maxOutputTokens: 4096, timeout: 25s)`
      2) `gemini-2.5-flash (thinkingBudget: 2048, maxOutputTokens: 4096, timeout: 20s)`
      3) `gemini-2.5-flash (0)` -> `gemini-2.5-flash-lite` -> `gemini-2.0-flash`
    - Records non-secret `last_fallback_trace` (e.g. `pro:429->flash:ok` or `pro:ok`).
    - Strictly NEVER sends `thinkingConfig` to `*-lite` or `gemini-2.0-*` models!
    """
    import gemini_key_manager as _gkm
    import http_client as _hc
    import model_config as _mc

    keys = _gkm.get_ordered_keys()
    if not keys:
        return False, "", "NoGeminiKey"

    model_configs = get_poetry_model_configs(default_thinking_budget=thinking_budget)
    eff_max_attempts = max(int(max_attempts or 20), len(keys) * 6)
    last_err = ""
    last_err_kind = ""
    attempts = 0
    saw_429_count = 0
    dead_keys: set = set()
    dead_models: set = set()
    trace_steps: List[str] = []

    def _record_trace(tag: str, status: str) -> None:
        entry = f"{tag}:{status}"
        if not trace_steps or trace_steps[-1] != entry:
            trace_steps.append(entry)

    for model, model_tb in model_configs:
        if model in dead_models:
            continue
        if deadline_ts is not None and (deadline_ts - time.monotonic()) <= 1.5:
            last_err = last_err or "BudgetExhausted"
            break
        if attempts >= eff_max_attempts:
            break
        is_lite = _mc.is_lite_model(model) or (not _model_supports_thinking(model))
        eff_temp = 0.70 if ("pro" in model.lower() and temperature >= 0.70) else float(temperature)
        active_tb: Optional[int] = None
        if not is_lite and model_tb is not None:
            active_tb = int(model_tb)
        if active_tb and active_tb > 0:
            eff_max_out = max(4096, int(max_output_tokens or 4096), active_tb + 2048)
        else:
            eff_max_out = max(4096, int(max_output_tokens or 4096))
        m_tag = _short_model_tag(model, active_tb)
        model_read_cap = _get_model_read_timeout(model, float(timeout_sec[1]))
        gen_cfg: Dict[str, Any] = {
            "temperature": eff_temp,
            "topP": 0.90,
            "maxOutputTokens": eff_max_out,
        }
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        if active_tb is not None:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": active_tb}

        for k in keys:
            if k in dead_keys:
                continue
            if attempts >= eff_max_attempts:
                break
            if deadline_ts is not None and (deadline_ts - time.monotonic()) <= 1.5:
                last_err = last_err or "BudgetExhausted"
                break
            if _gkm.is_model_key_in_cooldown(model, k):
                continue
            # Use x-goog-api-key header (avoids leaking key in URLs/logs where possible)
            urls = [f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"]
            if k.startswith("AQ."):
                urls.append(f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent?key={k}")
            key_all_auth_failed = False
            for url_idx, url in enumerate(urls):
                if attempts >= eff_max_attempts:
                    break
                if deadline_ts is not None:
                    rem = deadline_ts - time.monotonic()
                    if rem <= 1.5:
                        last_err = last_err or "BudgetExhausted"
                        break
                    eff_read = min(model_read_cap, max(3.0, rem - 0.5))
                    eff_conn = min(float(timeout_sec[0]), 4.0, eff_read)
                    eff_timeout = (eff_conn, eff_read)
                else:
                    eff_timeout = (min(float(timeout_sec[0]), 4.0), model_read_cap)
                attempts += 1
                payload = {
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                    "generationConfig": dict(gen_cfg),
                }
                try:
                    resp = _hc.http_post(
                        url,
                        headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                        json=payload,
                        timeout=eff_timeout,
                    )
                    if resp.status_code == 400 and "thinkingConfig" in payload.get("generationConfig", {}):
                        payload["generationConfig"].pop("thinkingConfig", None)
                        resp = _hc.http_post(
                            url,
                            headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                            json=payload,
                            timeout=eff_timeout,
                        )
                    if resp.status_code != 200:
                        err_snippet = str(getattr(resp, "text", "") or "")[:400]
                        cls = classify_gemini_http_error(resp.status_code, err_snippet)
                        kind = cls["kind"]
                        scope = cls["scope"]

                        if scope == "key":
                            if url_idx + 1 >= len(urls):
                                dead_keys.add(k)
                                _gkm.mark_key_cooldown(k, seconds=cls["cooldown_sec"], reason=f"HTTP{resp.status_code}_{kind}")
                                key_all_auth_failed = True
                            last_err = f"{model}:HTTP{resp.status_code}_{kind}"
                            last_err_kind = kind
                            _record_trace(m_tag, str(resp.status_code))
                            continue

                        if scope == "model":
                            dead_models.add(model)
                            _gkm.report_model_key_error(model, k, status_code=resp.status_code, error_text=kind, cooldown_sec=cls["cooldown_sec"])
                            last_err = f"{model}:HTTP{resp.status_code}"
                            _record_trace(m_tag, str(resp.status_code))
                            break

                        # Quota / 429 / 503
                        _gkm.report_model_key_error(
                            model,
                            k,
                            status_code=resp.status_code,
                            error_text=kind,
                            cooldown_sec=cls["cooldown_sec"],
                        )
                        _record_trace(m_tag, str(resp.status_code))
                        if resp.status_code == 429:
                            saw_429_count += 1
                            if kind == "daily":
                                last_err_kind = "daily"
                            elif last_err_kind not in ("daily",):
                                last_err_kind = "rpm"
                            last_err = f"{model}:HTTP429_{kind}"
                            if kind == "rpm" and len(keys) == 1 and saw_429_count == 1:
                                if deadline_ts is None or (deadline_ts - time.monotonic()) > 6.0:
                                    time.sleep(1.0)
                        else:
                            last_err = f"{model}:HTTP{resp.status_code}"
                        continue

                    data = resp.json() or {}
                    parts = [
                        str(p["text"])
                        for c in (data.get("candidates") or [])
                        for p in ((c.get("content") or {}).get("parts") or [])
                        if isinstance(p, dict) and p.get("text") and not p.get("thought")
                    ]
                    text = "\n".join(parts).strip()
                    if text:
                        _record_trace(m_tag, "ok")
                        _LAST_DIAG_SCORE["last_model_used"] = model
                        _LAST_DIAG_SCORE["last_thinking_budget"] = active_tb if active_tb is not None else 0
                        _LAST_DIAG_SCORE["last_error_kind"] = ""
                        _LAST_DIAG_SCORE["last_fallback_trace"] = "->".join(trace_steps[-6:])
                        return True, text, ""
                    _record_trace(m_tag, "empty")
                    last_err = f"{model}:EmptyText"
                except Exception as exc:
                    exc_nm = type(exc).__name__
                    _record_trace(m_tag, "timeout" if "timeout" in exc_nm.lower() else exc_nm[:12])
                    last_err = f"{model}:{exc_nm}"
                    continue
            if key_all_auth_failed:
                continue
            if model in dead_models:
                break

    if trace_steps:
        _LAST_DIAG_SCORE["last_fallback_trace"] = "->".join(trace_steps[-6:])
    if last_err_kind:
        _LAST_DIAG_SCORE["last_error_kind"] = last_err_kind
    return False, "", last_err or "GeminiFailed"


def generate_poem(
    meter_key: str,
    topic: str,
    num_stanzas: int = 2,
    chat_id: Optional[int] = None,
    n_drafts: int = 1,
    llm_fn: Optional[Any] = None,
    max_repairs: int = 1,
    critic_fn: Optional[Any] = None,
    budget_sec: float = POETRY_BUDGET_SEC,
) -> Dict[str, Any]:
    """
    Gemini-Web Deep-Thinking Khmer Poetry Generator + Always-On 1-Pass Master Poet-Editor
    (2 LLM calls max within `POETRY_BUDGET_SEC = 48.0s`, per-call `24.0s`):
    - Call 1 (Draft): Plain-Text `<title>` + `<poem>` with Deep Thinking (`thinkingBudget: 4096`,
      `maxOutputTokens: 6144`, `temperature: 0.70`) trying `gemini-2.5-pro` then `gemini-2.5-flash`
      across all healthy keys before any lite fallback.
    - Python `validate_poem(strict_register=True)` (`0ms`) extracts exact syllable, rhyme-pair,
      register (`អ`/`អ៊`), duplicate-word, cross-stanza, and nonsense errors.
    - Call 2 (Always-On Master Khmer Poet-Editor, `thinkingBudget: 2048`, `temperature: 0.30`,
      `remaining_sec >= 14.0s`): fixes 100% of Python rule errors AND audits every line for natural,
      non-contradictory Khmer meaning & literary craft. Picks Draft 2 whenever `errors <= draft1_errors`;
      falls back to Draft 1 if Call 2 fails/times out (Never silent!).
    """
    deadline = time.monotonic() + max(5.0, float(budget_sec or POETRY_BUDGET_SEC))
    meter = get_meter(meter_key, chat_id=chat_id) or POETRY_METERS["peak_bram_pi"]
    clean_topic = strip_syllable_markers(clean_incoming_text(topic or "")).strip() or meter["exemplar_title"]
    stanzas_cnt = max(MIN_STANZAS, min(MAX_STANZAS, int(num_stanzas or 2)))
    skeleton = build_rhyme_skeleton(meter["key"], topic=clean_topic, num_stanzas=stanzas_cnt)
    sys_prompt = _build_poetry_system_prompt(meter, clean_topic, stanzas_cnt, skeleton)
    rhyme_checklist = _build_meter_rhyme_checklist_kh(meter, stanzas_cnt)
    user_prompt = (
        f"សូមតែងកំណាព្យ «{meter['name_kh']}» ចំនួន exact {stanzas_cnt} វគ្គ អំពីប្រធានបទ៖ «{clean_topic}»។\n"
        f"សូមផ្ទៀងតារាងចួន ({rhyme_checklist}) និងពួកសូរ អ/អ៊ ឱ្យត្រូវ ១០០% ដោយគ្មានពាក្យចួនជាន់គ្នាក្នុងវគ្គ ឬឆ្លងវគ្គ។\n"
        f"បញ្ចេញតែ <title>...</title> និង <poem>...</poem> ប៉ុណ្ណោះ (exact {len(meter['line_syllables'])} បន្ទាត់/វគ្គ, "
        f"ចង្វាក់ {' / '.join(meter['rhythm'])}, ហាមផ្ទួនពាក្យជាប់គ្នាដូច ថែថែ/ស្នងស្នង, គ្មាន «?», គ្មាន JSON)។"
    )

    llm_call_count = 0

    def _call_llm(
        sp: str,
        up: str,
        temperature: float,
        thinking_budget: Optional[int] = None,
        max_output_tokens: int = 4096,
    ) -> Tuple[bool, str, str]:
        nonlocal llm_call_count
        llm_call_count += 1
        if llm_fn is not None:
            try:
                return llm_fn(sp, up, temperature=temperature)
            except TypeError:
                return llm_fn(sp, up, temperature)
        try:
            return _call_gemini_text_once(
                sp,
                up,
                temperature=temperature,
                timeout_sec=(4.0, POETRY_PRO_TIMEOUT_SEC),
                deadline_ts=deadline,
                max_attempts=20,
                thinking_budget=thinking_budget,
                max_output_tokens=max_output_tokens,
                json_mode=False,
            )
        except TypeError:
            return _call_gemini_text_once(sp, up, temperature=temperature)

    eff_drafts = max(1, min(2, int(n_drafts or 1)))
    temps = [0.70, 0.65][:eff_drafts]

    candidates: List[Dict[str, Any]] = []
    last_err = ""

    if len(temps) > 1 and llm_fn is None:
        with ThreadPoolExecutor(max_workers=len(temps)) as pool:
            futs = [pool.submit(_call_llm, sys_prompt, user_prompt, t, 2048, 4096) for t in temps]
            for f in as_completed(futs, timeout=max(4.0, min(POETRY_PRO_TIMEOUT_SEC, deadline - time.monotonic()))):
                try:
                    ok, raw, err = f.result()
                except Exception as exc:
                    ok, raw, err = False, "", type(exc).__name__
                if not ok:
                    last_err = err
                    continue
                title, poem_txt = _extract_json_poem(raw)
                st_list = normalize_stanza_punctuation(parse_poem_stanzas(poem_txt), meter["key"])
                if st_list:
                    scored = score_poetic_craft(st_list, meter["key"], topic=clean_topic)
                    candidates.append({"title": title or clean_topic, "stanzas": st_list, "score": scored})
    else:
        for t in temps:
            ok, raw, err = _call_llm(sys_prompt, user_prompt, t, 2048, 4096)
            if not ok:
                last_err = err
                continue
            title, poem_txt = _extract_json_poem(raw)
            st_list = normalize_stanza_punctuation(parse_poem_stanzas(poem_txt), meter["key"])
            if st_list:
                scored = score_poetic_craft(st_list, meter["key"], topic=clean_topic)
                candidates.append({"title": title or clean_topic, "stanzas": st_list, "score": scored})

    if not candidates:
        return {
            "ok": False,
            "error": last_err or "មិនអាចតែងកំណាព្យបានទេនៅពេលនេះ",
            "meter": meter,
            "topic": clean_topic,
            "llm_calls": llm_call_count,
        }

    call1_model = str(_LAST_DIAG_SCORE.get("last_model_used") or "")
    call1_tb = int(_LAST_DIAG_SCORE.get("last_thinking_budget") or 0)
    call1_trace = str(_LAST_DIAG_SCORE.get("last_fallback_trace") or "")

    def _attach_combined_score(cand: Dict[str, Any], critic_res: Dict[str, Any]) -> Dict[str, Any]:
        rule_sc = float(cand["score"]["total_score"])
        m_sc = float(critic_res.get("meaning_score", 82.0))
        bad_ph = critic_res.get("bad_phrases") or []
        combined = 0.55 * rule_sc + 0.45 * m_sc if critic_res.get("evaluated") else rule_sc
        if bad_ph:
            combined -= min(25.0, len(bad_ph) * 12.0)
        if cand["score"]["validation"]["line_count_errors"] or cand["score"]["validation"]["nonsense_errors"]:
            combined = min(combined, 55.0)
        combined = round(max(0.0, min(100.0, combined)), 1)
        cand["score"]["rule_score"] = round(rule_sc, 1)
        cand["score"]["meaning_score"] = round(m_sc, 1)
        cand["score"]["total_score"] = combined
        cand["critic"] = critic_res
        return cand

    best = max(candidates, key=lambda c: c["score"]["total_score"])

    if critic_fn is not None:
        crit = critic_fn(best["stanzas"], clean_topic, meter["key"])
    elif is_critic_llm_enabled() and llm_fn is None and (deadline - time.monotonic()) >= 14.0:
        crit = evaluate_poem_meaning(best["stanzas"], clean_topic, meter["key"])
    else:
        crit = {"meaning_score": 82.0, "naturalness_score": 82.0, "bad_phrases": [], "verdict": "pass", "evaluated": False}
    best = _attach_combined_score(best, crit)

    # Call 2: Always-On 1-Pass "Master Khmer Poet-Editor" Review (2 Calls Max, `thinkingBudget: 2048`, `temp: 0.30`)
    # Skips ONLY if budget < 14s OR if a 429 quota storm degraded Call 1 down to a non-thinking `*-lite` model on a 0-error draft.
    eff_repairs = max(0, min(1, int(max_repairs if max_repairs is not None else 1)))
    for _rep_round in range(eff_repairs):
        rem_sec = deadline - time.monotonic()
        if rem_sec < 14.0 and llm_fn is None:
            print(f"[PoetryEngine] Skipping Master Poet-Editor review (remaining={rem_sec:.1f}s < 14s)")
            break
        val = best["score"]["validation"]
        crit_cur = best.get("critic") or {}
        bad_phrases = crit_cur.get("bad_phrases") or []
        m_score = float(crit_cur.get("meaning_score", 85.0))
        has_rule_or_meaning_issues = (not val["ok"]) or (m_score < 78.0) or (len(bad_phrases) > 0)
        degraded_to_lite_without_errors = (
            llm_fn is None
            and critic_fn is None
            and not has_rule_or_meaning_issues
            and bool(call1_model)
            and not _model_supports_thinking(call1_model)
        )
        if degraded_to_lite_without_errors:
            break

        prioritized = list(
            dict.fromkeys(
                list(val["line_count_errors"])
                + list(val.get("hemistich_errors", []))
                + list(val["cross_rhyme_errors"])
                + list(val.get("register_errors", []))
                + list(val.get("duplicate_rhyme_errors", []))
                + list(val["syllable_errors"])
                + list(val["nonsense_errors"])
                + list(val["intra_rhyme_errors"])
                + list(val["errors"])
            )
        )
        issue_lines = prioritized[:28] + list(val["craft_warnings"][:4])
        for bp in bad_phrases[:5]:
            issue_lines.append(f"ឃ្លាគ្មានន័យ/បង្ខំចួន «{bp.get('phrase', '')}» ({bp.get('line', '')}): {bp.get('reason', '')}")

        draft_text = "\n\n".join("\n".join(st) for st in best["stanzas"])
        errors_block = (
            "បញ្ជីកំហុសព្យាង្គ/ចង្វាក់ផ្អាក/ចួន/ពួកសូរ អ-អ៊/ពាក្យជាន់ ដែល Python Validator រកឃើញ (ត្រូវតែជួសជុលឱ្យអស់ ១០០%)៖\n"
            + "\n".join(f"- {it}" for it in issue_lines)
            if issue_lines
            else "Python Validator: ព្យាង្គ និងចួនត្រូវតាមក្បួនហើយ (0 rule errors) — សូមរក្សាទីតាំងចួន និងចង្វាក់ផ្អាកឱ្យនៅត្រូវ ១០០% ដដែល!"
        )
        repair_prompt = (
            f"អ្នកជា «Master Khmer Poet-Editor» កំពុងពិនិត្យ និងសម្រិតសម្រាំងកំណាព្យ «{meter['name_kh']}» "
            f"(exact {stanzas_cnt} វគ្គ, ចង្វាក់ផ្អាក {' / '.join(meter['rhythm'])}, ប្រធានបទ៖ «{clean_topic}» | តារាងចួន៖ {rhyme_checklist})។\n\n"
            f"{errors_block}\n\n"
            "សូមធ្វើការងារទាំង ៣ នេះព្រមគ្នា៖\n"
            "១. រាប់ព្យាង្គតាមផ្នែកផ្អាក (`4 + 3`, `3 + 2 + 3`, `4 + 4`) និងជួសជុលគ្រប់កំហុសចួន/ពួកសូរ អ-អ៊ (`-ី` ≠ `-័យ` ≠ `-ៃ`; ពួក អ ≠ ពួក អ៊) និងហាមពាក្យជាន់ក្នុងវគ្គ/ឆ្លងវគ្គឱ្យត្រូវ ១០០%។\n"
            "២. ត្រួតពិនិត្យអត្ថន័យភាសាខ្មែរគ្រប់ឃ្លា៖ លុបចោលភ្លាមរាល់ពាក្យផ្ទុយន័យ (`រាយមាយ`), ឃ្លាបង្ខំអត់ន័យ (`កូនត្រូវទំនេរ`, `រំលែកទុក្ខស្រាយ`), ឬពាក្យស្ទួនគ្មានន័យ (`សព្វសាយសាយ`, `សាយសាយ`, `ថែថែ`, `ស្នងស្នង`) ហើយដាក់ផ្ទួនសិល្បៈ (`ទាំង...ទាំង`, `រៀន...រៀន`), រណ្ដំព្យញ្ជនៈ, ឬចួនក្នុងឃ្លាឱ្យពីរោះ!\n"
            "៣. ឃ្លាបិទចុងក្រោយ៖ ៣–៤ ព្យាង្គចុងក្រោយនៃវគ្គចុងក្រោយត្រូវតែបិទសាច់រឿងឱ្យមានន័យពេញលេញ ណែងណង និងតភ្ជាប់ប្រធានបទ (ឧ. `តបគុណគ្រូ`, `សងគុណម្ដាយ`, `ឆ្ពោះរុងរឿង`) — ហាមដាក់ពាក្យបំពេញទទេដាច់ន័យដូច `ថ្លៃប្រពៃ`!\n\n"
            f"សេចក្ដីព្រាងទី ១៖\n{draft_text}\n\n"
            "សូមបញ្ចេញតែទម្រង់ Plain-Text នេះប៉ុណ្ណោះ (គ្មាន «?», គ្មាន JSON)៖\n"
            f"<title>{best['title']}</title>\n<poem>\n...\n</poem>"
        )
        try:
            ok_rep, raw_rep, _ = _call_llm(
                sys_prompt,
                repair_prompt,
                0.30,
                thinking_budget=2048,
                max_output_tokens=4096,
            )
        except Exception as rep_exc:
            print(f"[PoetryEngine] Master Poet-Editor failed ({type(rep_exc).__name__}), keeping Draft 1")
            break
        if not ok_rep:
            break
        rep_title, rep_poem = _extract_json_poem(raw_rep)
        rep_stanzas = normalize_stanza_punctuation(parse_poem_stanzas(rep_poem), meter["key"])
        if rep_stanzas:
            rep_cand = {
                "title": rep_title or best["title"],
                "stanzas": rep_stanzas,
                "score": score_poetic_craft(rep_stanzas, meter["key"], topic=clean_topic),
            }
            if critic_fn is not None:
                rep_crit = critic_fn(rep_stanzas, clean_topic, meter["key"])
            else:
                rep_crit = {"meaning_score": 85.0, "naturalness_score": 85.0, "bad_phrases": [], "verdict": "pass", "evaluated": False}
            rep_cand = _attach_combined_score(rep_cand, rep_crit)

            v1 = best["score"]["validation"]
            v2 = rep_cand["score"]["validation"]
            v1_errs = len(v1.get("errors", []))
            v2_errs = len(v2.get("errors", []))
            v2_bad_ph = len((rep_cand.get("critic") or {}).get("bad_phrases") or [])
            v1_bad_ph = len((best.get("critic") or {}).get("bad_phrases") or [])
            structural_ok = (
                (v2.get("script_ok", True) or not v1.get("script_ok", True))
                and len(v2.get("line_count_errors", [])) <= len(v1.get("line_count_errors", []))
            )
            # Pick Draft 2 whenever it has fewer or equal validation errors (`errors <= draft1_errors`)
            if structural_ok and v2_errs <= v1_errs and v2_bad_ph <= max(v1_bad_ph, 0):
                best = rep_cand

    # Preserve Call 1's deep-thinking budget & fallback trace when Call 1 ran on a thinking model
    if call1_model and call1_tb > int(_LAST_DIAG_SCORE.get("last_thinking_budget") or 0):
        _LAST_DIAG_SCORE["last_thinking_budget"] = call1_tb
    if call1_trace and not _LAST_DIAG_SCORE.get("last_fallback_trace"):
        _LAST_DIAG_SCORE["last_fallback_trace"] = call1_trace
    elif call1_trace and "->" in call1_trace and "->" not in str(_LAST_DIAG_SCORE.get("last_fallback_trace") or ""):
        _LAST_DIAG_SCORE["last_fallback_trace"] = call1_trace
    final_val = best["score"]["validation"]
    _LAST_DIAG_SCORE["last_validation_errors_count"] = len(final_val.get("errors", []))
    _LAST_DIAG_SCORE["score"] = best["score"]["total_score"]
    _LAST_DIAG_SCORE["rule_score"] = best["score"].get("rule_score", best["score"]["total_score"])
    _LAST_DIAG_SCORE["meaning_score"] = best["score"].get("meaning_score")
    _LAST_DIAG_SCORE["meter"] = meter["key"]
    _persist_last_diag()

    return {
        "ok": True,
        "title": best["title"],
        "meter": meter,
        "topic": clean_topic,
        "stanzas": best["stanzas"],
        "score": best["score"],
        "critic": best.get("critic", {}),
        "draft_count": len(candidates),
        "llm_calls": llm_call_count,
    }


# ---------------------------------------------------------------------------
# Telegram UI Builders & Isolated Handlers (`feature_router.py` Entry Points)
# ---------------------------------------------------------------------------

def _meter_menu_markup(chat_id: Optional[int] = None) -> Dict[str, Any]:
    rows: List[List[Dict[str, str]]] = []
    pair: List[Dict[str, str]] = []
    for k in METER_ORDER:
        m = POETRY_METERS[k]
        pair.append({"text": f"🪷 {m['name_kh']}", "callback_data": f"{POEM_CALLBACK_PREFIX}pick:{k}"})
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)
    if chat_id is not None:
        for ck, cm in list(load_custom_meters(chat_id).items())[:4]:
            rows.append([{"text": f"✨ {cm['name_kh']}", "callback_data": f"{POEM_CALLBACK_PREFIX}pick:{ck}"}])
    rows.append([
        {"text": "📖 មើលគម្រូទាំងអស់", "callback_data": f"{POEM_CALLBACK_PREFIX}rules:all"},
        {"text": "➕ បន្ថែមគម្រូ", "callback_data": f"{POEM_CALLBACK_PREFIX}add:open"},
    ])
    return {"inline_keyboard": rows}


_POEM_CACHE_LOCK = threading.RLock()
_POEM_CACHE_MEM: Dict[str, Dict[str, Any]] = {}


def _save_poem_copy_cache(title: str, meter_key: str, topic: str, num_stanzas: int, plain_text: str) -> str:
    import hashlib
    raw_id = f"{meter_key}|{topic}|{time.time():.3f}|{plain_text[:40]}"
    tok = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:10]
    payload = {
        "title": title,
        "meter_key": meter_key,
        "topic": topic,
        "num_stanzas": int(num_stanzas),
        "plain_text": plain_text,
    }
    with _POEM_CACHE_LOCK:
        if len(_POEM_CACHE_MEM) > 200:
            _POEM_CACHE_MEM.pop(next(iter(_POEM_CACHE_MEM.keys())), None)
        _POEM_CACHE_MEM[tok] = payload
    try:
        import pc_queue_adapter as _pqa
        _pqa._kv_set_json(f"poetry:copy:{tok}", payload, ttl_sec=3600)
    except Exception:
        pass
    return tok


def _load_poem_copy_cache(tok: str) -> Optional[Dict[str, Any]]:
    clean_tok = re.sub(r"[^a-z0-9]", "", (tok or "").lower())[:16]
    if not clean_tok:
        return None
    with _POEM_CACHE_LOCK:
        if clean_tok in _POEM_CACHE_MEM:
            return dict(_POEM_CACHE_MEM[clean_tok])
    try:
        import pc_queue_adapter as _pqa
        val = _pqa._kv_get_json(f"poetry:copy:{clean_tok}")
        if isinstance(val, dict) and val.get("plain_text"):
            return val
    except Exception:
        pass
    return None


def _get_deploy_commit_short() -> str:
    env_sha = (os.environ.get("VERCEL_GIT_COMMIT_SHA") or os.environ.get("GIT_COMMIT_SHA") or "").strip()
    if env_sha:
        return env_sha[:7]
    try:
        import subprocess
        out = subprocess.check_output(
            ["git", "-C", os.path.dirname(os.path.abspath(__file__)), "rev-parse", "--short", "HEAD"],
            text=True,
            timeout=1.5,
            stderr=subprocess.DEVNULL,
        ).strip()
        if out:
            return out[:12]
    except Exception:
        pass
    return "local"


def _poem_result_markup(meter_key: str, topic: str, copy_tok: str = "") -> Dict[str, Any]:
    tok = copy_tok or re.sub(r"[^a-zA-Z0-9]", "", topic or "")[:8]
    rows: List[List[Dict[str, str]]] = []
    if copy_tok:
        rows.append([
            {"text": "📋 ចម្លង 1-Tap", "callback_data": f"{POEM_CALLBACK_PREFIX}copy:{copy_tok}"},
            {"text": "🔁 តែងម្ដងទៀតឱ្យកាន់តែពីរោះ", "callback_data": f"{POEM_CALLBACK_PREFIX}regen:{meter_key}:{copy_tok}"},
        ])
    else:
        rows.append([
            {"text": "🔁 តែងម្ដងទៀតឱ្យកាន់តែពីរោះ", "callback_data": f"{POEM_CALLBACK_PREFIX}regen:{meter_key}:{tok}"},
        ])
    rows.append([
        {"text": "📖 ក្បួនបទនេះ", "callback_data": f"{POEM_CALLBACK_PREFIX}rules:{meter_key}"},
        {"text": "🪷 ជ្រើសបទផ្សេង", "callback_data": f"{POEM_CALLBACK_PREFIX}menu:all"},
    ])
    return {"inline_keyboard": rows}


def _send_poems_list_quote(bot: Any, chat_id: int, message_id: Optional[int]) -> None:
    lines: List[str] = []
    for idx, k in enumerate(METER_ORDER, start=1):
        m = POETRY_METERS[k]
        lines.append(f"{idx}. {m['name_kh']} — ព្យាង្គ {m['line_syllables']} ({' / '.join(m['rhythm'])})\n   ចួន៖ {m['rhyme_desc']}")
    customs = load_custom_meters(chat_id)
    if customs:
        lines.append("")
        for cm in customs.values():
            lines.append(f"• {cm['name_kh']} — ព្យាង្គ {cm['line_syllables']}")
    esc_body = _html.escape("\n".join(lines), quote=False)
    msg = (
        "<b>📚 បញ្ជីបទកំណាព្យខ្មែរទាំង ១០ បទ (Khmer Master Poetry Engine)</b>\n\n"
        f"<blockquote>{esc_body}</blockquote>\n\n"
        "<i>វាយ៖ /poem បទកាកគតិ គុណម្ដាយ ២វគ្គ ឬចុចប៊ូតុងខាងក្រោម</i>"
    )
    bot.send_message(
        chat_id,
        msg,
        reply_to_message_id=message_id,
        parse_mode="HTML",
        reply_markup=_meter_menu_markup(chat_id),
    )


def probe_gemini_keys_health(timeout_sec: float = 5.0) -> List[str]:
    """
    Lightweight live health check for every configured key (`key#1..key#N`).
    STRICT SECURITY: NEVER includes any character/prefix/suffix of any raw API key!
    """
    import gemini_key_manager as _gkm
    import http_client as _hc

    keys = _gkm.get_all_gemini_keys()
    if not keys:
        return ["(no keys configured)"]
    lines: List[str] = []
    for idx, k in enumerate(keys, start=1):
        try:
            resp = _hc.http_get(
                "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1",
                headers={"x-goog-api-key": k},
                timeout=(3.0, min(5.0, float(timeout_sec))),
            )
            if resp.status_code == 200:
                lines.append(f"key#{idx}: OK (gemini-2.5-flash)")
            else:
                body_s = str(getattr(resp, "text", "") or "")[:400]
                cls = classify_gemini_http_error(resp.status_code, body_s)
                lines.append(f"key#{idx}: FAIL HTTP{resp.status_code} ({cls['kind']})")
        except Exception as exc:
            lines.append(f"key#{idx}: FAIL {type(exc).__name__}")
    return lines


def _send_poem_diag(bot: Any, chat_id: int, message_id: Optional[int], run_check: bool = False) -> None:
    custom_cnt = len(load_custom_meters(chat_id))
    commit = _get_deploy_commit_short()
    try:
        import gemini_key_manager as _gkm
        keys_count = len(_gkm.get_all_gemini_keys())
    except Exception:
        keys_count = 0
    chain_preview = ",".join(get_poetry_model_chain()[:6])
    critic_state = "on" if is_critic_llm_enabled() else "off"
    diag_snap = _get_effective_last_diag()
    last_model = diag_snap.get("last_model_used") or "none"
    tb_val = diag_snap.get("last_thinking_budget", 2048)
    err_cnt = int(diag_snap.get("last_validation_errors_count") or 0)
    fb_trace = diag_snap.get("last_fallback_trace") or "none"
    last_sc = diag_snap.get("score")
    last_line = f"\nlast_score={last_sc}/100 (rule={diag_snap.get('rule_score')}, meaning={diag_snap.get('meaning_score')})" if last_sc is not None else ""
    check_block = ""
    if run_check:
        probe_lines = probe_gemini_keys_health(timeout_sec=5.0)
        check_block = "\n\n" + "\n".join(probe_lines)
    body = (
        f"poetry_engine=active\n"
        f"meters={len(POETRY_METERS)}\n"
        f"custom_meters={custom_cnt}\n"
        f"commit={commit}\n"
        f"keys_count={keys_count}\n"
        f"model_chain={chain_preview}\n"
        f"thinking_budget={tb_val}\n"
        f"last_thinking_budget={tb_val}\n"
        f"critic_llm={critic_state}\n"
        f"last_model_used={last_model}\n"
        f"last_fallback_trace={fb_trace}\n"
        f"last_validation_errors_count={err_cnt}\n"
        f"parse_mode=HTML\n"
        f"quote_mode=blockquote\n"
        f"score_clamp=0..100\n"
        f"sanitizer=clean_incoming_text{last_line}{check_block}"
    )
    msg = (
        "<b>🩺 Khmer Poetry Engine Diagnostic</b>\n\n"
        f"<blockquote>{_html.escape(body, quote=False)}</blockquote>"
    )
    bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")


def _send_meter_rules(bot: Any, chat_id: int, message_id: Optional[int], meter_key: Optional[str] = None) -> None:
    if meter_key:
        m = get_meter(meter_key, chat_id=chat_id)
        if m:
            stanzas = parse_poem_stanzas(m["exemplar"])
            html_msg = format_poem_telegram_html(
                f"{m['exemplar_title']}",
                m["name_kh"],
                stanzas,
                note=f"ព្យាង្គ៖ {m['line_syllables']} | ចង្វាក់៖ {' / '.join(m['rhythm'])}\nចួន៖ {m['rhyme_desc']}\n{m.get('note', '')}",
            )
            bot.send_message(
                chat_id,
                html_msg,
                reply_to_message_id=message_id,
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [{"text": f"✍️ តែង {m['name_kh']} ឥឡូវនេះ", "callback_data": f"{POEM_CALLBACK_PREFIX}pick:{m['key']}"}],
                        [{"text": "📚 មើលបទផ្សេងទៀត", "callback_data": f"{POEM_CALLBACK_PREFIX}rules:all"}],
                    ]
                },
            )
            return

    lines = ["<b>📚 ក្បួន និងបញ្ជីបទកំណាព្យខ្មែរ (១០ បទ)</b>", ""]
    for idx, k in enumerate(METER_ORDER, start=1):
        m = POETRY_METERS[k]
        lines.append(f"{idx}. <b>{_html.escape(m['name_kh'], quote=False)}</b> — ព្យាង្គ <code>{_html.escape(str(m['line_syllables']), quote=False)}</code> ({_html.escape(' / '.join(m['rhythm']), quote=False)})")
    customs = load_custom_meters(chat_id)
    if customs:
        lines.append("\n<b>✨ បទផ្ទាល់ខ្លួនរបស់អ្នក៖</b>")
        for cm in customs.values():
            lines.append(f"• <b>{_html.escape(cm['name_kh'], quote=False)}</b> — <code>{_html.escape(str(cm['line_syllables']), quote=False)}</code>")
    lines.append("\nចុចប៊ូតុងខាងក្រោម ឬវាយ <code>/poemrules &lt;ឈ្មោះបទ&gt;</code> ដើម្បីមើលគម្រូ។")
    bot.send_message(
        chat_id,
        "\n".join(lines),
        reply_to_message_id=message_id,
        parse_mode="HTML",
        reply_markup=_meter_menu_markup(chat_id),
    )


def is_poem_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    if not reply_to_msg:
        return False
    txt = str(reply_to_msg.get("text") or "")
    return POEM_FORCE_REPLY_MARKER in txt or ADDPOEM_FORCE_REPLY_MARKER in txt


def _run_and_send_poem(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    meter_key: str,
    topic: str,
    num_stanzas: int = 2,
) -> bool:
    meter = get_meter(meter_key, chat_id=chat_id) or POETRY_METERS["peak_bram_pi"]
    if hasattr(bot, "send_chat_action"):
        try:
            bot.send_chat_action(chat_id, "typing")
        except Exception:
            pass

    status_msg_id = _send_status_msg(
        bot,
        chat_id,
        f"⏳ កំពុងតែង <b>{_html.escape(meter['name_kh'], quote=False)}</b>... សូមរង់ចាំបន្តិច!",
        reply_to_message_id=message_id,
    )

    try:
        res = generate_poem(meter["key"], topic=topic, num_stanzas=num_stanzas, chat_id=chat_id)
        if not res.get("ok"):
            err_raw = str(res.get("error") or "Error")
            err_msg = format_poetry_error_message(err_raw, error_kind=str(_LAST_DIAG_SCORE.get("last_error_kind") or ""))
            _deliver_or_edit_poem(
                bot,
                chat_id,
                status_msg_id,
                message_id,
                err_msg,
            )
            return True

        val = res["score"]["validation"]
        sc = res["score"]["total_score"]
        _LAST_DIAG_SCORE.update({
            "score": sc,
            "rule_score": res["score"].get("rule_score", sc),
            "meaning_score": res["score"].get("meaning_score"),
            "meter": meter["key"],
            "last_validation_errors_count": len(val.get("errors", [])),
        })
        _persist_last_diag()
        print(f"[PoetryEngine] meter={meter['key']} score={sc}/100 ok={val['ok']} drafts={res.get('draft_count', 1)} calls={res.get('llm_calls', 1)}")
        norm_stanzas = normalize_stanza_punctuation(res["stanzas"], meter_key=meter["key"])
        plain_poem = f"{res['title']} ({meter['name_kh']})\n\n" + "\n\n".join("\n".join(st) for st in norm_stanzas)
        copy_tok = _save_poem_copy_cache(res["title"], meter["key"], res["topic"], num_stanzas, plain_poem)
        # Clean Telegram Quote output: NO `ពិន្ទុគុណភាព៖ XX/100` footer in user-facing message
        html_text = format_poem_telegram_html(res["title"], meter["name_kh"], norm_stanzas, note="", meter_key=meter["key"])
        _deliver_or_edit_poem(
            bot,
            chat_id,
            status_msg_id,
            message_id,
            html_text,
            reply_markup=_poem_result_markup(meter["key"], res["topic"], copy_tok=copy_tok),
        )
        return True
    except Exception as exc:
        err_code = _html.escape(type(exc).__name__, quote=False)
        print(f"[PoetryEngine UnhandledError] meter={meter['key']} err={type(exc).__name__}")
        _deliver_or_edit_poem(
            bot,
            chat_id,
            status_msg_id,
            message_id,
            f"⚠️ ការតែងកំណាព្យជួបបញ្ហាបណ្ដោះអាសន្ន ({err_code}) សូមសាកម្ដងទៀត!",
        )
        return True


def dispatch_poem_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    reply_to_msg: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> bool:
    """Entry point for `/poem`, `/poems`, `/poemlist`, `/poemdiag`, `/poetry`, `/kumnap`, `/konap`, `/poemrules`, `/addpoem`, and ForceReply."""
    text = clean_incoming_text(raw_text or "")

    # Check ForceReply continuation
    if reply_to_msg and is_poem_force_reply(reply_to_msg):
        rt_txt = str(reply_to_msg.get("text") or "")
        if ADDPOEM_FORCE_REPLY_MARKER in rt_txt:
            return dispatch_addpoem_command(bot, chat_id=chat_id, message_id=message_id, raw_text=f"/addpoem {text}")
        # Support legacy `[meter:...]` messages AND clean stateful pending meter per chat_id
        m_key = re.search(r"\[meter:([a-z0-9_\u1780-\u17FF]+)\]", rt_txt)
        picked_key = m_key.group(1) if m_key else (_load_pending_meter(chat_id, clear=True) or "peak_bram_pi")
        parsed = parse_poem_args(text, chat_id=chat_id)
        final_key = parsed["meter_key"] if parsed["meter_explicit"] else picked_key
        topic = parsed["topic"] or text
        return _run_and_send_poem(bot, chat_id, message_id, final_key, topic, parsed["num_stanzas"])

    parts = text.split(None, 1)
    cmd = parts[0].lower().split("@", 1)[0] if parts else "/poem"
    args = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "/poemdiag":
        run_chk = args.lower().strip() == "check"
        _send_poem_diag(bot, chat_id, message_id, run_check=run_chk)
        return True

    if cmd in ("/poems", "/poemlist"):
        _send_poems_list_quote(bot, chat_id, message_id)
        return True

    if cmd in ("/poemrules", "/poem_meters", "/meters"):
        mkey, _ = resolve_meter_from_text(args, chat_id=chat_id) if args else (None, "")
        _send_meter_rules(bot, chat_id, message_id, meter_key=mkey)
        return True

    if cmd == "/addpoem":
        return dispatch_addpoem_command(bot, chat_id=chat_id, message_id=message_id, raw_text=text)

    if not args:
        msg = (
            "<b>🪷 ម៉ាស៊ីនតែងកំណាព្យខ្មែរ (Khmer Master Poetry Engine)</b>\n\n"
            "សូមជ្រើសបទកំណាព្យខាងក្រោម ឬវាយផ្ទាល់៖\n"
            "• <code>/poem បទពាក្យ៧ គុណម្ដាយ ២វគ្គ</code>\n"
            "• <code>/poem កាកគតិ ធម្មជាតិស្រុកស្រែ</code>\n"
            "• <code>/poemrules</code> — មើលក្បួន &amp; គម្រូទាំង ១០ បទ\n"
            "• <code>/addpoem ឈ្មោះបទ | កំណាព្យគម្រូ</code>"
        )
        bot.send_message(
            chat_id,
            msg,
            reply_to_message_id=message_id,
            parse_mode="HTML",
            reply_markup=_meter_menu_markup(chat_id),
        )
        return True

    parsed = parse_poem_args(args, chat_id=chat_id)
    if not parsed["topic"]:
        m = get_meter(parsed["meter_key"], chat_id=chat_id) or POETRY_METERS["peak_bram_pi"]
        _save_pending_meter(chat_id, m["key"])
        bot.send_message(
            chat_id,
            f"{POEM_FORCE_REPLY_MARKER} សម្រាប់ <b>{_html.escape(m['name_kh'], quote=False)}</b>\n"
            "ឧទាហរណ៍៖ <i>គុណម្ដាយ ២ វគ្គ</i>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
            reply_markup={"force_reply": True, "selective": True},
        )
        return True

    return _run_and_send_poem(bot, chat_id, message_id, parsed["meter_key"], parsed["topic"], parsed["num_stanzas"])


def dispatch_addpoem_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    **kwargs: Any,
) -> bool:
    parts = (raw_text or "").split(None, 1)
    body = parts[1].strip() if len(parts) > 1 else ""
    if not body or "|" not in body:
        bot.send_message(
            chat_id,
            f"{ADDPOEM_FORCE_REPLY_MARKER}\n"
            "ទម្រង់៖ <code>/addpoem ឈ្មោះបទ | ឃ្លាទី១\nឃ្លាទី២\nឃ្លាទី៣...</code>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
            reply_markup={"force_reply": True, "selective": True},
        )
        return True

    name_part, ex_part = body.split("|", 1)
    try:
        saved = save_custom_meter(chat_id, name_part.strip(), ex_part.strip())
    except ValueError as ve:
        bot.send_message(
            chat_id,
            f"⚠️ {_html.escape(str(ve), quote=False)}",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    stanzas = parse_poem_stanzas(saved["exemplar"])
    html_msg = format_poem_telegram_html(
        f"✅ បានរក្សាទុកគម្រូ៖ {saved['name_kh']}",
        f"ព្យាង្គ {saved['line_syllables']}",
        stanzas,
        note=f"អាចហៅប្រើបានដោយវាយ៖ /poem {saved['name_kh']} <ប្រធានបទ>",
    )
    bot.send_message(chat_id, html_msg, reply_to_message_id=message_id, parse_mode="HTML")
    return True


def handle_poem_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
) -> bool:
    if not (data or "").startswith(POEM_CALLBACK_PREFIX):
        return False
    if hasattr(bot, "answer_callback_query"):
        try:
            bot.answer_callback_query(cq_id)
        except Exception:
            pass

    payload = data[len(POEM_CALLBACK_PREFIX):]
    action, _, rest = payload.partition(":")

    if action == "menu":
        dispatch_poem_command(bot, chat_id=chat_id, message_id=message_id, raw_text="/poem")
        return True
    if action == "rules":
        _send_meter_rules(bot, chat_id, message_id, meter_key=(None if rest == "all" else rest))
        return True
    if action == "add":
        dispatch_addpoem_command(bot, chat_id=chat_id, message_id=message_id, raw_text="/addpoem")
        return True
    if action == "pick":
        m = get_meter(rest, chat_id=chat_id) or POETRY_METERS["peak_bram_pi"]
        _save_pending_meter(chat_id, m["key"])
        bot.send_message(
            chat_id,
            f"{POEM_FORCE_REPLY_MARKER} សម្រាប់ <b>{_html.escape(m['name_kh'], quote=False)}</b>\n"
            "សូមវាយប្រធានបទ (ឧ. <i>គុណម្ដាយ ២ វគ្គ</i>)",
            reply_to_message_id=message_id,
            parse_mode="HTML",
            reply_markup={"force_reply": True, "selective": True},
        )
        return True
    if action == "copy":
        cached = _load_poem_copy_cache(rest)
        if not cached or not cached.get("plain_text"):
            bot.send_message(
                chat_id,
                "⚠️ កំណាព្យនេះផុតកំណត់ក្នុង Memory — សូមតែងម្ដងទៀតដើម្បីចម្លង 1-Tap។",
                reply_to_message_id=message_id,
            )
            return True
        esc_plain = _html.escape(strip_syllable_markers(cached["plain_text"]), quote=False)
        bot.send_message(
            chat_id,
            f"<pre>{esc_plain}</pre>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True
    if action == "regen":
        mkey, _, tok = rest.partition(":")
        cached = _load_poem_copy_cache(tok)
        topic = cached["topic"] if cached else tok
        n_st = cached["num_stanzas"] if cached else 2
        _run_and_send_poem(bot, chat_id, message_id, mkey or "peak_bram_pi", topic or "", n_st)
        return True
    return True


def try_dispatch_natural_poetry(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    text: str,
) -> bool:
    """Called safely at top-priority from `bot_core` / `feature_router` for natural Khmer poetry requests."""
    cleaned = clean_incoming_text(text)
    if not is_natural_poetry_trigger(cleaned, chat_id=chat_id):
        return False
    parsed = parse_poem_args(cleaned, chat_id=chat_id)
    if not parsed["topic"]:
        return False
    return _run_and_send_poem(bot, chat_id, message_id, parsed["meter_key"], parsed["topic"], parsed["num_stanzas"])

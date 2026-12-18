"""
khmer_essay_engine.py - Exact Grade 10-12 Khmer Essay Generator & Template Library
---------------------------------------------------------------------------------
Generates Grade 10, 11, and 12 Khmer Literature Essays (តែងសេចក្ដីភាសាខ្មែរ) matching
the classic Cambodian Ministry / textbook 8-page framed layout in BOTH Word (`.docx`)
and PDF (`.pdf`) exported in parallel, supporting 3 input modes:
1) Direct text topic (`/essay <ប្រធានបទ...>`, `/somner`, `/teng`, `/taeng`)
2) Exam/worksheet photo(s) (`/essay` caption on photo, album, or ForceReply)
3) Bare `/essay` menu with grade/type selection, sample template button, & ForceReply session

Features:
- Curated instant `ESSAY_BANK` lookup (starting with complete verified 8-page Topic #5:
  «សេចក្តីព្យាយាមគង់បានសម្រេច») before calling Gemini — zero latency (<0.05s) on known topics.
- Real SSE Streaming (`streamGenerateContent?alt=sse`) across Wave-1 fast models with
  `gemini_key_manager` multi-key failover (`maxOutputTokens=3500`, `thinkingBudget=0`).
- Pure Grade 10-12 literary prose (ពន្យល់ / ពិភាក្សា / ប្រៀបធៀប) rendered cleanly into
  1x1 framed topic box + `សេចក្តីអធិប្បាយ` + justified 0.45in first-line indent prose + `ចប់`.
- Declares `BOT_CAPABILITIES` for automatic discovery in `help_registry.py` (`/help` & `/sync_menu`).
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, wait as futures_wait
import difflib
import html as _html
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if _ENGINE_DIR and _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from science_lesson_engine import (
    DOC_RENDER_TIMEOUT_SEC,
    GEMINI_API_BASE_V1BETA,
    PREFERRED_VISION_MODELS,
    TELEGRAM_UPLOAD_TIMEOUT_SEC,
    TypingIndicator,
    _docx_add_page_number_field,
    _docx_clear_first_p,
    _docx_set_cell_margins,
    _docx_set_row_cant_split,
    _docx_set_run_font,
    _docx_set_table_borders,
    _extract_image_file_id,
    _load_json_file,
    _optimize_image_for_vision,
    _render_docx_and_pdf_parallel,
    _save_json_file,
    _temp_state_dir,
    _tg_edit_status_message,
    _tg_get_file_bytes_fast,
    _tg_send_document_fast,
    _tg_send_status_message,
    _vision_http_post,
    call_gemini_vision_json_with_budget,
    clean_khmer_text,
    prepare_transposed_lesson_image,
    resolve_font_paths,
    safe_khmer_filename,
)


# ---------------------------------------------------------------------------
# Constants, Capability Auto-Registration & Session/Pref State
# ---------------------------------------------------------------------------

ESSAY_MENU_MARKER = "✍️ តែងសេចក្ដីភាសាខ្មែរ ថ្នាក់ទី ១០ ១១ និង១២ (.docx + .pdf)"
ESSAY_FORCE_REPLY_MARKER = "📝 សូមវាយប្រធានបទ ឬផ្ញើរូបភាពប្រធានតែងសេចក្ដី (/essay)"
ESSAY_CALLBACK_PREFIX = "essay_doc:"
ESSAY_SESSION_TTL_SECONDS = 5 * 60
ESSAY_DEDUP_TTL_SECONDS = 5 * 60

ESSAY_SSE_TOTAL_BUDGET_SEC = 28.0
ESSAY_SSE_READ_TIMEOUT_SEC = 25.0
ESSAY_MAX_OUTPUT_TOKENS = 3500

ESSAY_TYPE_LABELS_KH: Dict[str, str] = {
    "explain": "បែបពន្យល់",
    "discuss": "បែបពិភាក្សា",
    "compare": "បែបប្រៀបធៀប",
}

BOT_CAPABILITIES = [
    {
        "category": "ai",
        "command": "/essay",
        "aliases": ["/somner", "/teng", "/taeng"],
        "short_desc": "បង្កើត & ដកស្រង់សំណេរតែងសេចក្ដីខ្មែរ (ថ្នាក់ទី១០–១២ Word .docx + PDF .pdf)",
        "usage": (
            "វាយ /essay <ប្រធានបទ...> ឬ /essay ថ្នាក់ទី១២ បែបពិភាក្សា <ប្រធាន> "
            "ឬផ្ញើរូបភាពប្រធានបទជាមួយ Caption /essay"
        ),
        "example": "/essay មានទស្សនៈមួយលើកឡើងថា សេចក្តីព្យាយាមគង់បានសម្រេច ចូរពន្យល់",
        "menu_visible": True,
        "priority": 24,
    },
]

_MEM_STATE_LOCK = threading.Lock()
_ESSAY_SESSIONS_MEM: Dict[str, float] = {}
_ESSAY_PREFS_MEM: Dict[str, Dict[str, str]] = {}
_ESSAY_DEDUP_MEM: Dict[str, float] = {}

_KHMER_TEXT_RE = re.compile(r"[\u1780-\u17FF]")
_ZW_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_ASCII_TOKEN_NORM_RE = re.compile(r"[^\u1780-\u17FFa-z0-9]+")
_ARABIC_TO_KHMER = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
_KHMER_TO_ARABIC = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")


# ---------------------------------------------------------------------------
# Curated Verified Template Bank (`ESSAY_BANK`)
# ---------------------------------------------------------------------------

TOPIC_5_PERSEVERANCE_PARAGRAPHS: List[str] = [
    (
        "មនុស្សម្នាក់ៗដែលរស់នៅក្នុងសង្គម តែងតែមានការជួបប្រទះនូវការលំបាកជាច្រើននៅក្នុងឆាកជីវិត មានទាំងតូច ទាំងធំ ។ "
        "មិនថាឧបសគ្គទាំងនោះបង្កឱ្យមានភាពលំបាកយ៉ាងណាក្តី ក៏យើងត្រូវតែមានភាពប្រឹងប្រែង ពុះពារ ព្យាយាម អត់ធ្មត់ តស៊ូ "
        "ជំនះនូវឧបសគ្គទាំងនោះឱ្យខានតែបាន ទើបអាចសម្រេចបាននូវក្តីប្រាថ្នាដែលមាននៅក្នុងឆាកជីវិតនោះបាន ។ "
        "ពាក់ព័ន្ធនឹងចំណុចនេះទើបមានទស្សនៈមួយបានលើកឡើងថា “សេចក្តីព្យាយាមគង់បានសម្រេច” ។"
    ),
    "តើទស្សនៈដែលបានលើកឡើងខាងលើមានអត្ថន័យយ៉ាងណាខ្លះ ?",
    (
        "ដើម្បីជាប្រទីបជំនួយដល់ការបកស្រាយរាល់ចម្ងល់ដែលមាននៅក្នុងប្រធានខាងលើឱ្យកាន់តែមានអត្ថន័យក្បោះក្បាយ "
        "និងស៊ីជម្រៅថែមទៀតនោះ យើងគួរគប្បីយល់នូវពាក្យពិបាកដែលមាននៅក្នុងប្រធានខាងលើជាមុនសិន ។ "
        "ពាក្យ “សេចក្តីព្យាយាម” មានន័យថា ការប្រឹងប្រែង តស៊ូ អំណត់អត់ធ្មត់ ជំនះរាល់ឧបសគ្គទាំងឡាយ ។ "
        "រីឯពាក្យ “សម្រេច” បានសេចក្តីថា ការទទួលបាននូវភាពជោគជ័យ ការទទួលបាននូវសមិទ្ធិផលអ្វីមួយ ។ "
        "តាមន័យនេះប្រធានខាងលើ សបញ្ជាក់ឱ្យឃើញថា ការប្រឹងប្រែងតស៊ូ អំណត់អត់ធ្មត់ជំនះរាល់ឧបសគ្គទាំងឡាយ "
        "គង់តែទទួលបាននូវភាពជោគជ័យជាក់ជាពុំខាន ។"
    ),
    (
        "តាមការសង្កេតពិនិត្យមើលទៅលើពាក្យស្លោកដែលបានលើកឡើងថា “សេចក្តីព្យាយាមគង់បានសម្រេច” បានន័យថា "
        "កាលណាមនុស្សគ្រប់អាត្មាមានការប្រឹងប្រែងមិនមានភាពចុះចាញ់ មិនមានភាពចុះញ៉មជាមួយការលំបាកនានាដែលយើងកំពុងតែបានជួបប្រទះ "
        "មិនថាឧបសគ្គនោះធំក្តី តូចក្តី ក៏យើងត្រូវតែមាននូវភាពអត់ទ្រាំកុំមានការងាករេ មានការអាក់អន់ស្រពោនចិត្ត "
        "ថាខ្លួនអសមត្ថភាពធ្វើវាមិនបាន ត្រូវតែប្រឹងប្រែងធ្វើវា និងមានការលើកទឹកចិត្តខ្លួនឯងថា "
        "អាត្មាអញត្រូវតែសម្រេចឱ្យបាននូវគោលបំណងរបស់ខ្លួនឯង ទោះបីជាត្រូវជួបប្រទះនឹងបញ្ហាអ្វីក៏ដោយ ។ "
        "រាល់ការប្រឹងប្រែងតស៊ូទាំងនោះ យើងអាចទទួលបាននូវភាពជោគជ័យយ៉ាងធំនៅក្នុងគន្លងជីវិតរបស់យើងទៅថ្ងៃអនាគត "
        "ហើយយើងក៏ទទួលបាននូវផលប្រយោជន៍ពីការងារដែលយើងម្នាក់ៗបានប្រឹងប្រែង ទាំងកម្លាំងកាយ កម្លាំងប្រាជ្ញា និងកម្លាំងចិត្តជាដើម "
        "ដោយឥតមានការនឿយណាយ ឬមានភាពនឿយហត់នោះឡើយ ។ បើយើងមានភាពស៊ូទ្រាំនៅក្នុងការលំបាក នាពេលដែលខ្លួនកំពុងមានការជួបប្រទះនោះ "
        "យើងនឹងទទួលបាននូវលាភជាច្រើនអាស្រ័យទៅតាមការប្រឹងប្រែងរបស់យើងនេះឯង ។"
    ),
    (
        "ជាក់ស្តែងបើយើងមើលទៅលើការសិក្សារបស់សិស្សានុសិស្សវិញ យើងឃើញថា ពួកគាត់មានការប្រឹងប្រែងជាខ្លាំង "
        "ទោះបីជាមានឧបសគ្គយ៉ាងណាក្តី ក៏ពួកគាត់នៅតែមានការតស៊ូតាំងចិត្តទៅសិក្សារៀនសូត្រឱ្យបានទាន់ពេលវេលា ។ "
        "ចំពោះឧបសគ្គដែលគាត់បានជួបប្រទះ នាពេលដែលគាត់កំពុងតែសិក្សានោះ គឺមានជាច្រើន "
        "ពោលនៅពេលដែលមានអាកាសធាតុប្រែប្រួល មានភ្លៀងធ្លាក់ ដែលផ្តល់នូវផលវិបាកដល់ពួកគាត់ អាកាសធាតុមានភាពត្រជាក់ "
        "ក៏គាត់នៅតែមានភាពអំណត់អត់ធ្មត់ សម្រាប់គោលដៅរបស់គាត់ទៅថ្ងៃមុខ ។ "
        "មួយវិញទៀតនៅពេលដែលគាត់បានជួបនូវផលវិបាកនៅក្នុងការសិក្សា ជាពិសេសបញ្ហាដែលកើតមានក្នុងគ្រួសារ "
        "ទោះបីជាមានការងារច្រើន ឬក៏គ្រួសារមានការខ្វះខាតនូវថវិកាយ៉ាងណាក្តី ខ្វះនូវមធ្យោបាយធ្វើដំណើរជាដើម "
        "ក៏គាត់នៅតែមានភាពស្វះស្វែងនៅក្នុងការមករៀនឱ្យបានទាន់ពេលវេលា ដើម្បីកុំឱ្យមានការអាក់ខាននៅក្នុងការសិក្សា ។ "
        "រាល់ការប្រឹងប្រែងរបស់គាត់ យើងឃើញថា ការប្រឹងប្រែងទាំងនោះតែងទទួលបាននូវលទ្ធផលល្អ "
        "ជាពិសេសនៅពេលដែលគាត់ប្រលងបញ្ចប់ការសិក្សា ឬក៏ទទួលបាននូវសេចក្តីបំណងប្រាថ្នារបស់ខ្លួនដែលបានកំណត់ "
        "អ្នកខ្លះក៏បានក្លាយខ្លួនជា វិស្វករ គ្រូបង្រៀន ពេទ្យ មេធាវី អ្នកគ្រប់គ្រងក្រុមហ៊ុន "
        "ទៅតាមចំណេះដឹង ទៅតាមសមត្ថភាពដែលបុគ្គលម្នាក់ៗមាន ។"
    ),
    (
        "យ៉ាងណាមិញ ពុកម៉ែ បងប្អូនដែលជាប្រជាកសិករ គាត់មានភាពលំបាកជាច្រើន នៅពេលដែលគាត់ទៅធ្វើស្រែចំការ ច្បារដំណាំផ្សេងៗ "
        "គឺគាត់មានការតស៊ូណាស់ដើម្បីក្រុមគ្រួសាររបស់គាត់ ទោះបីជាត្រូវធ្វើការទាំងកណ្តាលថ្ងៃត្រង់យ៉ាងណាក្តី "
        "កណ្តាលភ្លៀង កណ្តាលផ្គរ ក៏គាត់នៅតែមានភាពអំណត់ឱ្យតែគ្រួសារមានជីវភាពធូរធារ មានសេចក្តីសុខសុភមង្គល "
        "គាត់មានការទ្រាំធ្វើគ្រប់បែបយ៉ាង ។ សម្រាប់ទិន្នផលដែលគាត់ទទួលបានពីការធ្វើស្រែស្រូវ ច្បារដំណាំនានា "
        "ពេលខ្លះក៏ត្រូវបានជួបនូវវិបត្តិផ្សេងៗ តែគាត់ឥតមានការចុះចាញ់ បោះបង់ ពោលគឺនៅតែបន្តសកម្មភាពធ្វើវាដដែល "
        "ដើម្បីយកនូវផលទាំងនោះ មិនថាតិចក្តី ច្រើនក្តី យកទៅលក់ដើម្បីដោះដូរយកប្រាក់មកវិញទុកផ្គត់ផ្គង់ដល់គ្រួសារ "
        "ដែលទាំងនេះហើយគឺជាភាពនៃការសម្រេចបានពីការប្រឹងប្រែងរបស់ប្រជាកសិករ ។"
    ),
    (
        "បើយើងធ្វើការក្រឡេកមើលទៅលើទំព័រប្រវត្តិសាស្ត្រវិញបានឱ្យយើងដឹង តាមរយៈអត្ថបទសិលាចារឹក តាមការសិក្សារៀនសូត្ររបស់យើង "
        "ឃើញថាព្រះរាជានីមួយៗគ្រប់សម័យកាល ព្រមទាំងបុព្វបុរសជាច្រើនដែលបានតស៊ូ ជម្នះ ពុះពារទៅលើពួកបច្ចាមិត្តដែលបានចូលមកឈ្លានពាន "
        "ដែលការតស៊ូនោះជាការតស៊ូនៅក្នុងការធ្វើសឹកសង្គ្រាម ពលីជីវិតដើម្បីបុព្វហេតុជាតិមាតុភូមិ ។ "
        "នៅក្នុងការធ្វើសឹកសង្គ្រាមម្តងៗ កងទ័ពទាំងពីរក្រុម ទាំងជើងគោក និងជើងទឹក "
        "តែងមានសេចក្តីព្យាយាមនៅក្នុងការហ្វឹកហាត់ ក្បាច់គុននានាដើម្បីពង្រឹងនូវសមត្ថភាពពេលដែលចូលសមរភូមិ "
        "ដោយហេតុថា ការធ្វើសឹកនាសម័យកាលនោះ គឺតែងតែទទួលបាននូវភាពជោគជ័យមកកាន់មាតុភូមិរបស់ខ្លួន ។ "
        "ជាភស្តុតាង ប្រាសាទអង្គរវត្តដែលមានសព្វថ្ងៃនេះ មានស្តេចជាច្រើនអង្គទ្រង់មានការខិតខំព្យាយាមសាងសង់វាឡើងពីរាជ្យមួយទៅរាជ្យមួយ "
        "ដើម្បីបញ្ជាក់ពីភាពរុងរឿងនាសម័យមហានគរ លោកមានភាពអត់ធ្មត់នៅក្នុងការកសាងប្រាសាទមួយនេះដោយមានភាពផ្ចិតផ្ចង់ជាទីបំផុត ។ "
        "រាល់ការផ្ចិតផ្ចង់របស់លោក បានធ្វើឱ្យលេចនូវរូបរាងនៃប្រាង្គប្រាសាទជាច្រើននៅលើទឹកដីសុវណ្ណភូមិ សម្រាប់ជាកេរដំណែលមកកាន់កុលបុត្រកុលធីតាខ្មែរគ្រប់ជំនាន់ ។ "
        "មួយវិញទៀតនៅចន្លោះឆ្នាំ មួយពាន់ប្រាំបីរយហុកសិបបី (១៨៦៣) រហូតដល់ឆ្នាំ មួយពាន់ប្រាំបួនរយហាសិបបី (១៩៥៣) "
        "ដែលជាសម័យកាលមួយដែលប្រទេសកម្ពុជាស្ថិតនៅក្រោមនឹមត្រួតត្រារបស់ប្រទេសបារាំង ប្រទេសកម្ពុជាបានទទួលរងនូវផលលំបាកផ្សេងៗ "
        "ប៉ុន្តែប្រជាពលរដ្ឋនៅតែមានភាពអត់ទ្រាំខ្ពស់ រង់ចាំប្រទេសទទួលបាននូវសិទ្ធិសេរីភាពឡើងវិញ ។ "
        "លុះមិនយូរប៉ុន្មានព្រះបាទ នរោត្តម សីហនុ ទ្រង់បានក្រោកឈរឡើងតស៊ូដើម្បីជម្នះឧបសគ្គដ៏ធំមួយនេះ "
        "ពោលគឺព្រះអង្គបានក្រោកឈរតស៊ូដើម្បីធ្វើការទាមទារឯករាជ្យពីបារាំង ។ "
        "ព្រះអង្គបានធ្វើដំណើរទៅកាន់ប្រទេសមួយចំនួនដែលព្រះអង្គគិតថាអាចពឹងពាក់បាន តួយ៉ាងព្រះអង្គបានធ្វើដំណើរទៅកាន់ប្រទេសដែលជាអាណាព្យាបាលផ្ទាល់ "
        "តែបារាំងឥតមានការឆ្លើយតបព្រមចរចាសោះឡើយ ។ ព្រះអង្គក៏បានបន្តដំណើរទៅកាន់ប្រទេសកាណាដា ប្រទេសអាមេរិក "
        "ព្រមទាំងនឹងចុះកាសែតនិយាយពីបារាំង រហូតបានធ្វើឱ្យបារាំងព្រមទទួលសំណើមកចរចាប្រគល់ឯករាជ្យ ។ "
        "រាល់ការតស៊ូ ការប្រឹងប្រែង ការអត់ធ្មត់របស់ព្រះអង្គ បានទទួលនូវភាពជោគជ័យជូនប្រជារាស្ត្រខ្មែរ ដែលកំពុងតែស្ថិតនៅក្នុងភាពលំបាកជាច្រើនឆ្នាំ ។"
    ),
    (
        "មិនតែប៉ុណ្ណោះ បើយើងក្រឡេកមើលទៅលើចលនាអក្សរសិល្ប៍វិញ អ្នកនិពន្ធគ្រប់រូបដែលបានបង្ហាញឈ្មោះ និងមិនបានបង្ហាញឈ្មោះក្តី "
        "បានតាក់តែងនូវរឿងដែលជាស្នាដៃបង្កប់នូវតម្លៃអប់រំ មានអត្ថន័យខ្លឹមសារយ៉ាងល្អប្រសើរសម្រាប់អ្នកសិក្សា អ្នកអានគ្រប់រូប ។ "
        "អ្នកនិពន្ធក៏បានបង្ហាញផងដែរថា តួអង្គនីមួយៗនៅក្នុងរឿង តែងតែមានការតស៊ូ ទោះបីជាតួអង្គនោះជាមនុស្សក្តី ជាសត្វក្តី ។"
    ),
    (
        "តួយ៉ាងនៅក្នុងស្នាដៃអក្សរសិល្ប៍ប្រជាប្រិយ ដែលអ្នកនិពន្ធលោកពុំបានធ្វើការបង្ហាញឈ្មោះរបស់ខ្លួនឡើយនោះគឺរឿង “សង្គ្រាមរវាងគីង្គក់ និងតាព្រហ្ម” "
        "ដែលដំណើររឿងបានរៀបរាប់ពីភាពលំបាករបស់សត្វ រុក្ខជាតិនានា ដែលគ្មាននូវភ្លៀង គ្មានទឹកសម្រាប់ទ្រទ្រង់ជីវិត "
        "ពោលគឺ ត្រី កង្កក់ កង្កែប រុក្ខជាតិនានាត្រូវក្រៀមស្រកា ស្វិតរួញក្រញាញ់ ។ "
        "គីង្គក់ក៏បានក្រោកប្រឆាំង ក៏បានធ្វើការតស៊ូ ប្រមូលបក្សពួក កង្កែប ហ៊ីង រុក្ខជាតិទាំងឡាយ ឃ្មុំ ឱម៉ាល់ ត្រីគ្រប់ប្រភេទ "
        "ដើម្បីទៅធ្វើសង្គ្រាមជាមួយតាព្រហ្មសុំទឹកភ្លៀង ហើយការធ្វើដំណើរក៏ជួបនូវការលំបាកជាច្រើន តែពួកគេឥតមានការរាថយឡើយ "
        "មានតែខិតខំប្រឹងប្រែង ននៀល ហើរ លោត វារ លូនទៅតាមដែលអាចធ្វើទៅបាន ។ "
        "ក្រុមគីង្គក់ដែលបានទៅធ្វើសឹកជាមួយតាព្រហ្មរហូតទទួលបានភាពជោគជ័យ ហើយលទ្ធផលដែលទទួលបាននោះគឺទឹកភ្លៀង ដែលតាព្រហ្មបង្អុរឱ្យ ។ "
        "ឯនៅក្នុងរឿង “ចចក និងកំពឹស” វិញក៏បានបង្ហាញពីការតស៊ូរបស់ត្រីក្រាញ់នៅពេលដែលក្រុមហ្វូងមច្ឆាទាំងឡាយកំពុងតែជួបនូវការលំបាក ភាពភ័យខ្លាច ។ "
        "នៅពេលដែលហ្វូងចចកបាននាំគ្នាមកបាចទឹកត្រពាំង ពេលនោះមច្ឆាទាំងឡាយគឺមានការភិតភ័យ ហើយក៏បានចាត់ឱ្យត្រីក្រាញ់ចេញពីត្រពាំង "
        "ដើម្បីរកសុភាទន្សាយមកជួយស្រាយការលំបាករបស់ហ្វូង ។ ត្រីក្រាញ់មានការប្រឹងប្រែង តស៊ូននៀល កាត់វាលស្ងួតក្តៅហែង កាត់ព្រៃជាច្រើនកន្លែងទម្រាំតែបានជួបនឹងសុភាទន្សាយ ។ "
        "កាលបើបានជួបសុភាទន្សាយហើយ ត្រីក្រាញ់បាននិយាយរ៉ាយរ៉ាប់ពីរឿងរ៉ាវដែលកើតមានឱ្យទន្សាយដឹងសព្វគ្រប់ ទន្សាយក៏ព្រមជួយហើយឱ្យត្រីក្រាញ់ត្រឡប់មកត្រពាំងមុន ។ "
        "សុភាទន្សាយបានជួយដល់ហ្វូងមច្ឆាទាំងនោះដោយយកស្លឹកឈើណាដែលមានដង្កូវស៊ីធ្លុះមកអានឱ្យហ្វូងចចកស្តាប់ ហើយអានកុហកថា ជាសាររបស់ព្រះឥន្ទ្រ "
        "នៅក្នុងការអាននោះសុភាអានថា “ព្រះឥន្ទ្រនឹងកាត់ជើងត្រី ប្រមុំជើងអក កាត់ក្បាលសត្វចចកដកភ្លុកដំរីសា កាត់ក្បាលសត្វខ្លាឱ្យជ្រៅជាងគេ វះពោះអាកេ កាត់ករពោះថ្លាន់” ។ "
        "សត្វទាំងឡាយកាលបើបានឮដូច្នោះហើយ ក៏មានការភិតភ័យនាំគ្នារត់ជាន់គ្នាស្លាប់នៅក្នុងត្រពាំងនោះទៅ ដោយការប្រឹងប្រែងរបស់ត្រីក្រាញ់គឺមិនឥតប្រយោជន៍ឡើយ ។"
    ),
    (
        "បើយើងក្រឡេកមើលទៅលើចលនាអក្សរសិល្ប៍ខេមរនិយមវិញ យើងក៏បានឃើញផងដែរថា អ្នកនិពន្ធលោក ញ៉ុក ថែម "
        "ដែលជាអ្នកនិពន្ធរឿង “កុលាបប៉ៃលិន” បានបង្ហាញពីការតស៊ូរបស់តួអង្គចៅចិត្រ ។ "
        "ស្របពេលដែលតាចឹមហៀបនឹងស្លាប់គាត់បានពោលផងដែរថា “អត្តា ហិ អត្តនោ នាថោ” គឺខ្លួនត្រូវទីពឹងខ្លួន ។ "
        "ចៅចិត្រក្រោយពីឪពុកបានលាមរណកាលទៅ ក៏បានទៅធ្វើការនៅប៉ៃលិនក្នុងនាមជាកម្មករជីកត្បូង "
        "ចៅចិត្រមានការតស៊ូ ប្រឹងប្រែង អំណត់អត់ធ្មត់ ព្យាយាមជម្នះគ្រប់ការលំបាកនានា "
        "ទោះបីជាការងារដែលខ្លួនកំពុងតែធ្វើនោះវាត្រូវការប្រើប្រាស់នូវកម្លាំងជាច្រើន មានការលំបាកច្រើន "
        "តែចៅចិត្រនៅតែមានភាពអត់ទ្រាំនៅក្នុងការធ្វើការងារនោះបានដូចកម្មករដទៃដែរ ។ "
        "ចៅចិត្របានរក្សានូវគុណតម្លៃ បានព្យាយាមធ្វើជាមនុស្សល្អ ធ្វើឱ្យគេមានការចូលចិត្តកាន់តែច្រើន មានទំនួលខុសត្រូវលើការងារ "
        "ធ្វើឱ្យលោកហ្លួងរតនសម្បត្តិមានការពេញចិត្តឱ្យមកធ្វើការក្នុងនាមជាអ្នកកាន់បញ្ជីលុយគ្រប់គ្រងអណ្តូងរ៉ែវិញម្តង ។ "
        "ក្រោយមកទៀត លោកហ្លួងក៏បានមើលឃើញពីអំពើល្អរបស់ចៅចិត្រ បានលើកឃុន នារី ដែលជាកូនបង្កើតរបស់ខ្លួនឱ្យទៅចៅចិត្រថែមទៀត ។ "
        "រាល់ការធ្វើល្អរបស់ចៅចិត្រ ការប្រឹងប្រែង ព្យាយាមធ្វើការងារដោយឥតមានការនឿយណាយ "
        "ចៅចិត្រទទួលបានមកវិញនូវការទុកចិត្តពីចៅហ្វាយនាយ រស់នៅគ្រប់គ្រងទ្រព្យជាមួយឃុន នារី ប្រកបទៅដោយភាពសុខសាន្ត សុភមង្គល ។"
    ),
    (
        "ចំណែកឯនៅក្នុងរឿង “ព្រះអាទិត្យថ្មីរះលើផែនដីចាស់” វិញ លោក សួន សុរិន្ទ ក៏បានបង្ហាញពីការតស៊ូរបស់សួន សម "
        "នៅពេលដែលសមបានមករស់នៅក្នុងទីក្រុងភ្នំពេញ រាល់ការប្រឹងប្រែងធ្វើការងាររបស់សម ដូចជាការធាក់ស៊ីក្លូ ការទៅធ្វើការនៅក្នុងរោងចក្រសាប៊ូ "
        "និងរោងចក្រផ្សេងៗទៀត គឺថាមិនទទួលបាននូវភាពជោគជ័យឡើយសម្រាប់ការរស់នៅក្នុងទីក្រុងភ្នំពេញ ។ "
        "តែសមនៅតែមានភាពតស៊ូ កាលបើការប្រឹងប្រែងរបស់ខ្លួននៅក្នុងទីក្រុងឥតមានភាពជោគជ័យក៏ពិតមែន "
        "គាត់ក៏បានត្រឡប់ទៅធ្វើស្រែចំការនៅឯស្រុកកំណើតរបស់ខ្លួនវិញ ហើយសមក៏បានជួបនូវភាពបរាជ័យជាញឹកញយ "
        "នៅពេលដែលសមបានធ្វើការប្រកបការងារកសិកម្មដោយខ្វះនូវបច្ចេកទេស មានការពឹងពាក់ទៅលើទឹកភ្លៀងទាំងស្រុង ពោលគឺបរាជ័យពីរបីឆ្នាំជាប់ៗគ្នា ។ "
        "សមមិនព្រមចុះចាញ់ដោយងាយឡើយ សមបានតស៊ូទៅរៀនពីបច្ចេកទេសនៃការធ្វើកសិកម្មតាមបែបប្រពលវប្បកម្មវិញម្តង "
        "ហើយសមបានយកនូវចំណេះជំនាញដែលខ្លួនបានរៀននោះ ទៅអនុវត្តលើដំណាំកសិកម្មរបស់ខ្លួនសារជាថ្មី រហូតទទួលបាននូវផ្លែផ្កា ។ "
        "សមទទួលបាននូវភាពជោគជ័យជាខ្លាំងទៅលើការធ្វើកសិកម្ម រាល់សេចក្តីអត់ធ្មត់ មិនចុះចាញ់នូវឧបសគ្គដែលខ្លួនបានជួបប្រទះ សមក៏សម្រេចបាននូវភាពជោគជ័យយ៉ាងល្អអស្ចារ្យ ។"
    ),
    (
        "លើសពីនេះទៅទៀត នៅក្នុងរឿង “ភូមិតិរច្ឆាន” ក៏បានបង្ហាញពីការតស៊ូរើបម្រះរបស់ក្រុម ជួន នៅ និងបក្សពួកមែនាក់ទៀត ។ "
        "ជួន នៅ និងប្រជាជនទាំងអស់ដែលរស់នៅក្នុងភូមិក្រាំងលាវ ដោយសារតែមានការអត់ទ្រាំនឹងបារាំងពុំបានតទៅទៀត បានប្រមូលគ្នារៀបចំគម្រោងការធ្វើការប៉ះបោរសម្លាប់រ៉េស៊ីដង់បារាំង ។ "
        "ក្រោយពីបានរៀបចំនូវគម្រោងការណ៍រួចហើយ នៅពេលដែលមានការប្រជុំទារពន្ធនៅមុខសាលាឃុំក្រាំងលាវ "
        "ក្រុមជួននៅក៏បានឆ្លៀតឱកាសនោះដើម្បីសម្លាប់បារដែសចោល នៅថ្ងៃទី ១៨ ខែ មេសា ឆ្នាំ ១៩២៥ (ដប់ប្រាំបី មេសា មួយពាន់ប្រាំបួនរយម្ភៃប្រាំ) "
        "ហើយធ្វើឱ្យមានការដេញប្រហារគ្នា រវាងទាហានបារាំង និងចលនាតស៊ូរបស់ប្រជាជនខ្មែរ ដែលបង្កឱ្យមានអ្នកស្លាប់ជាច្រើននាក់ពេលដែលប៉ះបោរនោះ ។ "
        "ទោះបីជាចលនាតស៊ូរបស់ជួន នៅ ពុំទទួលបាននូវភាពជោគជ័យទាំងស្រុងក៏ពិតមែន ក៏បានធ្វើឱ្យបារាំងមានការខ្លបខ្លាចនឹងខ្មែរផងដែរ "
        "ព្រមទាំងបានបន្ធូរបន្ថយនូវពន្ធមួយចំនួនថែមទៀត ។"
    ),
    (
        "សរុបសេចក្តីមក យើងឃើញថាការប្រឹងប្រែង ព្យាយាម តស៊ូ អត់ធ្មត់ មានភាពអំណត់ទៅលើអ្វីដែលខ្លួនបានធ្វើ "
        "ដោយវាបានផ្តល់នូវឧបសគ្គដល់យើង វាក៏ជាការធ្វើឱ្យយើងទទួលបាននូវភាពជោគជ័យនៅពេលណាមួយ "
        "ប្រសិនបើជាយើងមានការតស៊ូព្យាយាមយ៉ាងពិតប្រាកដ ។"
    ),
    (
        "ឆ្លងតាមការបកស្រាយរាល់ចម្ងល់ដែលមាននៅក្នុងប្រធានខាងលើរួចមក យើងអាចវាយតម្លៃប្រធានបានថា ពិតជាមានអត្ថន័យយ៉ាងជ្រាលជ្រៅសម្រាប់មនុស្សទូទៅគ្រប់ជាន់ថ្នាក់ ។ "
        "យើងត្រូវយកតម្រាប់តាមតួអង្គដែលមាននៅក្នុងប្រវត្តិសាស្ត្រ អក្សរសិល្ប៍ ដើម្បីជាផ្នត់គំនិតឆ្ពោះទៅរកភាពជោគជ័យ ។"
    ),
    (
        "ដូចនេះក្នុងនាមយើងជាសិស្សានុសិស្ស និងជាយុវជនជំនាន់ក្រោយ យើងត្រូវប្តេជ្ញាចិត្តខិតខំប្រឹងប្រែងរៀនសូត្រ "
        "តស៊ូពុះពាររាល់ឧបសគ្គ កសាងចំណេះដឹង សមត្ថភាព និងសីលធម៌ល្អជានិច្ច ដើម្បីសម្រេចបាននូវក្តីប្រាថ្នាជីវិត "
        "និងក្លាយជាធនធានមនុស្សដ៏រឹងមាំសម្រាប់គ្រួសារ និងសង្គមជាតិ ។"
    ),
]

ESSAY_BANK: List[Dict[str, Any]] = [
    {
        "id": "topic_5_perseverance",
        "title_short": "សេចក្តីព្យាយាមគង់បានសម្រេច",
        "grade_label": "ថ្នាក់ទី ១០ ១១ និងថ្នាក់ទី១២",
        "essay_type": "explain",
        "topic_box_text": (
            "ប្រធានទី៥ ៖ មានទស្សនៈមួយបានលើកឡើងថា “សេចក្តីព្យាយាមគង់បានសម្រេច” ។ "
            "ចូរពន្យល់ ដោយលើកយកឧទាហរណ៍មកបញ្ជាក់ ។"
        ),
        "match_phrases": [
            "សេចក្តីព្យាយាមគង់បានសម្រេច",
            "សេចក្ដីព្យាយាមគង់បានសម្រេច",
            "ព្យាយាមគង់បានសម្រេច",
        ],
        "required_keywords": ["ព្យាយាម", "សម្រេច"],
        "paragraphs": TOPIC_5_PERSEVERANCE_PARAGRAPHS,
    },
]


def _normalize_for_match(text: str) -> str:
    """Normalizes Khmer essay topic for robust exact/fuzzy bank matching."""
    t = _ZW_RE.sub("", text or "")
    t = t.translate(_KHMER_TO_ARABIC)
    t = t.replace("ដ្ដ", "ដ្ត").replace("ក្ដ", "ក្ត").replace("ថ្ដ", "ថ្ត").replace("ញ្ញ", "ញ្ញ")
    # Unify Dha/Ta variants commonly differing across Khmer keyboards (`ក្ដី` vs `ក្តី`, `សេចក្ដី` vs `សេចក្តី`)
    t = t.replace("ក្ដី", "ក្តី").replace("សេចក្ដី", "សេចក្តី").replace("ប្រធានទី", "ប្រធាន")
    for prefix in (
        "មានទស្សនៈមួយបានលើកឡើងថា",
        "មានទស្សនៈមួយលើកឡើងថា",
        "មានទស្សនៈលើកឡើងថា",
        "ចូរពន្យល់",
        "ដោយលើកយកឧទាហរណ៍មកបញ្ជាក់",
        "ដោយលើកឧទាហរណ៍មកបញ្ជាក់",
        "តែងសេចក្តី",
        "ប្រធាន",
    ):
        t = t.replace(prefix, " ")
    t = _ASCII_TOKEN_NORM_RE.sub("", t.lower())
    return t


def _khmer_char_ngrams(s: str, n: int = 3) -> set:
    if len(s) < n:
        return {s} if s else set()
    return {s[i : i + n] for i in range(len(s) - n + 1)}


def match_essay_bank(topic_text: str) -> Optional[Dict[str, Any]]:
    """
    Matches a user-provided topic or OCR prompt against `ESSAY_BANK` using:
    1) Exact/normalized phrase containment
    2) Required keyword hit + SequenceMatcher / 3-gram Jaccard overlap >= 0.78
    Returns a fresh copy of the matched essay record or None.
    """
    raw = (topic_text or "").strip()
    if not raw:
        return None
    norm_input = _normalize_for_match(raw)
    if not norm_input:
        return None

    for entry in ESSAY_BANK:
        # 1) Exact or substring normalized match against curated canonical phrases
        for phrase in entry.get("match_phrases") or []:
            norm_phrase = _normalize_for_match(phrase)
            if not norm_phrase:
                continue
            if norm_phrase == norm_input or norm_phrase in norm_input:
                return dict(entry)
            if len(norm_input) >= 10 and norm_input in norm_phrase:
                return dict(entry)

        # 2) Fuzzy ratio + character n-gram Jaccard similarity >= 0.78
        base_target = _normalize_for_match(entry.get("title_short") or entry.get("topic_box_text") or "")
        if not base_target:
            continue
        seq_ratio = difflib.SequenceMatcher(None, norm_input, base_target).ratio()
        ng_a = _khmer_char_ngrams(norm_input, 3)
        ng_b = _khmer_char_ngrams(base_target, 3)
        jaccard = (len(ng_a & ng_b) / max(1, len(ng_a | ng_b))) if (ng_a and ng_b) else 0.0
        req_kws = entry.get("required_keywords") or []
        req_hit = bool(req_kws) and all(kw in raw or kw in norm_input for kw in req_kws)
        if max(seq_ratio, jaccard) >= 0.78 or (req_hit and len(norm_input) <= len(base_target) * 2.2):
            return dict(entry)

    return None


# ---------------------------------------------------------------------------
# Command / Session / Preference / Dedup Helpers
# ---------------------------------------------------------------------------

def is_essay_menu_or_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    """True when the user is replying directly to our ForceReply or /essay menu message."""
    if not isinstance(reply_to_msg, dict):
        return False
    txt = str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "")
    return (ESSAY_FORCE_REPLY_MARKER in txt) or (ESSAY_MENU_MARKER in txt)


def set_essay_session_active(chat_id: int, active: bool) -> None:
    path = os.path.join(_temp_state_dir(), f"essay_sess_{chat_id}.json")
    now = time.time()
    with _MEM_STATE_LOCK:
        if active:
            _ESSAY_SESSIONS_MEM[str(chat_id)] = now + ESSAY_SESSION_TTL_SECONDS
        else:
            _ESSAY_SESSIONS_MEM.pop(str(chat_id), None)
    if active:
        _save_json_file(path, {"expires_at": now + ESSAY_SESSION_TTL_SECONDS})
    else:
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception:
            pass


def is_essay_session_active(chat_id: int) -> bool:
    now = time.time()
    key = str(chat_id)
    with _MEM_STATE_LOCK:
        exp = float(_ESSAY_SESSIONS_MEM.get(key) or 0.0)
        if exp > now:
            return True
    path = os.path.join(_temp_state_dir(), f"essay_sess_{chat_id}.json")
    data = _load_json_file(path) or {}
    exp = float(data.get("expires_at") or 0.0)
    if exp > now:
        with _MEM_STATE_LOCK:
            _ESSAY_SESSIONS_MEM[key] = exp
        return True
    return False


def get_essay_prefs(chat_id: int) -> Dict[str, str]:
    key = str(chat_id)
    with _MEM_STATE_LOCK:
        if key in _ESSAY_PREFS_MEM:
            return dict(_ESSAY_PREFS_MEM[key])
    path = os.path.join(_temp_state_dir(), f"essay_prefs_{chat_id}.json")
    data = _load_json_file(path) or {}
    prefs = {
        "grade": str(data.get("grade") or "១២") if str(data.get("grade") or "") in {"10", "11", "12", "១០", "១១", "១២", "ទាំងអស់"} else "១២",
        "essay_type": str(data.get("essay_type") or "explain") if str(data.get("essay_type") or "") in {"explain", "discuss", "compare"} else "explain",
    }
    with _MEM_STATE_LOCK:
        _ESSAY_PREFS_MEM[key] = dict(prefs)
    return prefs


def save_essay_prefs(chat_id: int, grade: Optional[str] = None, essay_type: Optional[str] = None) -> Dict[str, str]:
    prefs = get_essay_prefs(chat_id)
    if grade in {"10", "11", "12", "១០", "១១", "១២", "ទាំងអស់"}:
        prefs["grade"] = grade.translate(_ARABIC_TO_KHMER) if grade in {"10", "11", "12"} else grade
    if essay_type in {"explain", "discuss", "compare"}:
        prefs["essay_type"] = essay_type
    key = str(chat_id)
    with _MEM_STATE_LOCK:
        _ESSAY_PREFS_MEM[key] = dict(prefs)
    path = os.path.join(_temp_state_dir(), f"essay_prefs_{chat_id}.json")
    _save_json_file(path, prefs)
    return prefs


def _claim_essay_dedup(chat_id: int, message_id: Optional[int], update_id: Optional[int]) -> bool:
    """Returns True if first time seeing this event (claimed), False if duplicate webhook retry."""
    if not message_id and not update_id:
        return True
    dedup_key = f"{chat_id}:{message_id or 0}:{update_id or 0}"
    now = time.time()
    with _MEM_STATE_LOCK:
        expired = [k for k, v in _ESSAY_DEDUP_MEM.items() if v < now]
        for k in expired:
            _ESSAY_DEDUP_MEM.pop(k, None)
        if dedup_key in _ESSAY_DEDUP_MEM:
            return False
        _ESSAY_DEDUP_MEM[dedup_key] = now + ESSAY_DEDUP_TTL_SECONDS
    path = os.path.join(_temp_state_dir(), f"essay_dedup_{chat_id}_{message_id or 0}_{update_id or 0}.lock")
    if os.path.exists(path):
        try:
            if (now - os.path.getmtime(path)) < ESSAY_DEDUP_TTL_SECONDS:
                return False
        except Exception:
            pass
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(now))
    except Exception:
        pass
    return True


def _strip_essay_cmd_prefix(raw_text: str) -> str:
    txt = (raw_text or "").strip()
    m = re.match(r"^/(?:essay|somner|teng|taeng)(?:@\w+)?\s*(.*)$", txt, flags=re.IGNORECASE | re.DOTALL)
    return (m.group(1) if m else txt).strip()


def _detect_grade_and_type(text: str, prefs: Optional[Dict[str, str]] = None) -> Tuple[str, str, str]:
    """
    Extracts `(grade_label, essay_type, clean_topic)` from raw command args.
    Preserves full topic sentence for bank lookup / prompt construction.
    """
    prefs = prefs or {}
    grade_pref = prefs.get("grade") or "១២"
    type_pref = prefs.get("essay_type") or "explain"

    raw = _strip_essay_cmd_prefix(text)
    grade_label = f"ថ្នាក់ទី {grade_pref}" if grade_pref in {"១០", "១១", "១២"} else "ថ្នាក់ទី ១០ ១១ និងថ្នាក់ទី១២"
    m_grade = re.search(r"ថ្នាក់(?:ទី)?\s*(10|11|12|១០|១១|១២)", raw)
    if m_grade:
        g_kh = m_grade.group(1).translate(_ARABIC_TO_KHMER)
        grade_label = f"ថ្នាក់ទី {g_kh}"
    elif "១០" in raw and "១១" in raw and "១២" in raw:
        grade_label = "ថ្នាក់ទី ១០ ១១ និងថ្នាក់ទី១២"

    essay_type = type_pref
    if "ប្រៀបធៀប" in raw or "compare" in raw.lower():
        essay_type = "compare"
    elif "ពិភាក្សា" in raw or "discuss" in raw.lower():
        essay_type = "discuss"
    elif "ពន្យល់" in raw or "explain" in raw.lower():
        essay_type = "explain"

    # Strip metadata tags (`ថ្នាក់ទី១២`, `បែបពិភាក្សា`, `ប្រភេទ...`) only at leading prefixes so topic stays intact
    cleaned_topic = re.sub(
        r"^(?:\s*(?:ថ្នាក់(?:ទី)?\s*(?:10|11|12|១០|១១|១២)|បែប(?:ពន្យល់|ពិភាក្សា|ប្រៀបធៀប))\s*)+",
        "",
        raw,
    ).strip()
    cleaned_topic = re.sub(r"^(?:ប្រធាន(?:បទ)?\s*[៖:]\s*)", "", cleaned_topic).strip()
    if not cleaned_topic:
        cleaned_topic = raw
    return grade_label, essay_type, cleaned_topic


def build_essay_filename(essay_data: Dict[str, Any], ext: str = "docx") -> str:
    clean_ext = ext.lstrip(".").lower()
    raw_short = str(
        essay_data.get("title_short")
        or essay_data.get("topic_box_text")
        or "សំណេរតែងសេចក្ដី"
    ).strip()
    raw_short = re.sub(r"^ប្រធាន(?:ទី[០-៩0-9]+)?\s*[៖:]\s*", "", raw_short)
    raw_short = re.sub(r"^(?:មានទស្សនៈមួយ(?:បាន)?លើកឡើងថា)\s*", "", raw_short)
    raw_short = raw_short.replace("“", "").replace("”", "").replace("«", "").replace("»", "").replace("។", " ").strip()
    if len(raw_short) > 48:
        raw_short = raw_short[:48].rsplit(" ", 1)[0].strip() or raw_short[:48]
    stem = safe_khmer_filename(f"តែងសេចក្ដីខ្មែរ_{raw_short}")
    return f"{stem}.{clean_ext}"


# ---------------------------------------------------------------------------
# Gemini Vision OCR Extraction + SSE Essay Streaming
# ---------------------------------------------------------------------------

def _iter_essay_model_key_pairs() -> List[Tuple[str, str]]:
    """Builds deduplicated `(model, api_key)` rotation order across healthy keys."""
    keys: List[str] = []
    try:
        import gemini_key_manager as _gkm
        healthy = _gkm.get_healthy_keys("free") if hasattr(_gkm, "get_healthy_keys") else []
        if not healthy and hasattr(_gkm, "get_all_keys"):
            healthy = _gkm.get_all_keys("free")
        keys = [str(k).strip() for k in (healthy or []) if str(k).strip()]
    except Exception:
        pass
    if not keys:
        env_k = (os.environ.get("GEMINI_API_KEY") or "").strip()
        if env_k:
            keys = [env_k]

    models = list(PREFERRED_VISION_MODELS)
    pairs: List[Tuple[str, str]] = []
    for idx_m, m in enumerate(models):
        if not keys:
            break
        k = keys[idx_m % len(keys)]
        pairs.append((m, k))
    # Add second key pass on fast top 2 models for resilience
    for k in keys[1:3]:
        for m in models[:2]:
            if (m, k) not in pairs:
                pairs.append((m, k))
    return pairs


def _extract_json_object_robust(raw_text: str) -> Optional[Dict[str, Any]]:
    """Parses JSON from SSE text buffer, stripping code fences and fixing minor escapes."""
    txt = (raw_text or "").strip()
    if not txt:
        return None
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    first = txt.find("{")
    last = txt.rfind("}")
    if first != -1 and last > first:
        candidate = txt[first : last + 1]
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _clean_prose_paragraph(text: str) -> str:
    """Strips Markdown syntax (`**`, `#`, bullets) while protecting Khmer spacing & orthography."""
    t = clean_khmer_text(text)
    if not t:
        return ""
    t = re.sub(r"(?m)^#{1,6}\s+", "", t)
    t = re.sub(r"(?m)^\s*[-*•]\s+", "", t)
    t = t.replace("*", "").replace("#", "")
    t = re.sub(r"\s*\n+\s*", " ", t)
    return clean_khmer_text(t)


def _extract_topic_from_image(
    image_bytes: bytes,
    hint_text: str = "",
) -> Tuple[Optional[Dict[str, Any]], str, str]:
    """
    Fast Vision call (`max_side=900px`) to transcribe the exact Khmer essay prompt from a photo
    BEFORE checking `ESSAY_BANK` or generating a full essay.
    """
    opt_bytes, _w, _h = _optimize_image_for_vision(image_bytes, max_side=900, quality=84)
    prompt = (
        "អ្នកជាគ្រូអក្សរសាស្ត្រខ្មែរ។ សូមអាន និងស្រង់អត្ថបទប្រធានតែងសេចក្ដីភាសាខ្មែរនៅក្នុងរូបភាពនេះឱ្យបានត្រឹមត្រូវ ១០០% ។\n"
        f"កំណត់សម្គាល់បន្ថែមពីអ្នកប្រើប្រាស់៖ {hint_text or 'គ្មាន'}\n"
        "ឆ្លើយតបជា JSON object តែមួយប៉ុណ្ណោះ៖\n"
        "{\n"
        '  "topic_full": "អក្សរប្រធានពេញលេញដូចក្នុងរូបភាព",\n'
        '  "title_short": "ចំណងជើងខ្លីនៃប្រធាន (៣-៨ ពាក្យ)",\n'
        '  "essay_type": "explain ឬ discuss ឬ compare",\n'
        '  "grade_label": "ថ្នាក់ទី ១០ ១១ និងថ្នាក់ទី១២ ឬ ថ្នាក់ទី ១០ / ១១ / ១២"\n'
        "}"
    )
    return call_gemini_vision_json_with_budget(
        opt_bytes,
        prompt=prompt,
        mime_type="image/jpeg",
        total_budget_sec=18.0,
        per_attempt_timeout=12.0,
    )


def _build_essay_generation_prompt(
    topic_text: str,
    grade_label: str,
    essay_type: str,
) -> str:
    type_kh = ESSAY_TYPE_LABELS_KH.get(essay_type, "បែបពន្យល់")
    if essay_type == "discuss":
        struct_rules = (
            "គម្រោងតែងសេចក្ដីបែបពិភាក្សា (MoEYS ថ្នាក់ទី១០–១២)៖\n"
            "១) សេចក្ដីផ្ដើម៖ លំនាំបញ្ហា + ចំណូលបញ្ហា + ចំណោទបញ្ហា (“តើទស្សនៈខាងលើត្រឹមត្រូវដែរឬទេ? / យ៉ាងណា?”)\n"
            "២) តួសេចក្ដី៖ ពន្យល់ពាក្យគន្លឹះ & អត្ថន័យប្រធាន -> មតិស្រប (ពន្យល់ + ឧទាហរណ៍ពីសង្គម ប្រវត្តិសាស្ត្រ អក្សរសិល្ប៍ខ្មែរ) "
            "-> មតិផ្ទុយ / ព្រំដែនទស្សនៈ (លើកហេតុផល និងឧទាហរណ៍ជាក់ស្ដែង) -> សំយោគមតិ (ថ្លឹងថ្លែងរកការពិត)\n"
            "៣) សេចក្ដីបញ្ចប់៖ វាយតម្លៃតម្លៃប្រធាន + មតិផ្ទាល់ខ្លួន និងការប្ដេជ្ញាចិត្តរបស់យុវជន/សិស្ស"
        )
    elif essay_type == "compare":
        struct_rules = (
            "គម្រោងតែងសេចក្ដីបែបប្រៀបធៀប (MoEYS ថ្នាក់ទី១០–១២)៖\n"
            "១) សេចក្ដីផ្ដើម៖ លំនាំបញ្ហា + ចំណូលបញ្ហាបង្ហាញតួអង្គ ឬទស្សនៈទាំងពីរ + ចំណោទបញ្ហាប្រៀបធៀប\n"
            "២) តួសេចក្ដី៖ ពន្យល់គំនិតគោល -> ចំណុចដូចគ្នា (មានឧទាហរណ៍ពីអក្សរសិល្ប៍/ប្រវត្តិសាស្ត្រ) "
            "-> ចំណុចខុសគ្នា (វិភាគស៊ីជម្រៅតាមតួអង្គ ឬស្ថានភាព) -> សរុបការប្រៀបធៀប\n"
            "៣) សេចក្ដីបញ្ចប់៖ វាយតម្លៃតម្លៃប្រៀបធៀប + មតិរួមសម្រាប់សិស្សានុសិស្ស"
        )
    else:
        struct_rules = (
            "គម្រោងតែងសេចក្ដីបែបពន្យល់ (MoEYS ថ្នាក់ទី១០–១២)៖\n"
            "១) សេចក្ដីផ្ដើម៖ លំនាំបញ្ហា + ចំណូលបញ្ហា + ចំណោទបញ្ហា (“តើទស្សនៈដែលបានលើកឡើងខាងលើមានអត្ថន័យយ៉ាងណាខ្លះ ?”)\n"
            "២) តួសេចក្ដី៖ ពន្យល់ពាក្យពិបាក និងន័យរបស់ប្រធាន -> បកស្រាយទឡ្ហីករណ៍សង្គម -> "
            "ឧទាហរណ៍ជាក់ស្ដែងពីសង្គមបច្ចុប្បន្ន + ប្រវត្តិសាស្ត្រខ្មែរ (សូមប្រាកដពិតកាលបរិច្ឆេទ ហាមប្រឌិត) + "
            "អក្សរសិល្ប៍ប្រជាប្រិយ និងអក្សរសិល្ប៍ខេមរនិយម/ទំនើប (ដូចជា កុលាបប៉ៃលិន ទុំទាវ ផ្កាស្រពោន ព្រះអាទិត្យថ្មីរះលើផែនដីចាស់ ភូមិតិរច្ឆាន ឬស្នាដៃសមរម្យ) "
            "-> សរុបសេចក្ដី\n"
            "៣) សេចក្ដីបញ្ចប់៖ វាយតម្លៃប្រធាន + មតិផ្ទាល់ខ្លួនរបស់សិស្ស"
        )

    return (
        f"អ្នកជាសាស្ត្រាចារ្យអក្សរសាស្ត្រខ្មែរកម្រិតមធ្យមសិក្សាទុតិយភូមិ ({grade_label})។\n"
        f"សូមសរសេរតែងសេចក្ដីភាសាខ្មែរពេញលេញ ({type_kh}) សម្រាប់ប្រធានខាងក្រោម៖\n"
        f"ប្រធាន៖ «{topic_text}»\n\n"
        f"{struct_rules}\n\n"
        "ច្បាប់សរសេរដាច់ខាត (Strict Rules):\n"
        "- សរសេរជាកថាខណ្ឌតែងសេចក្ដីសុទ្ធសាធ ភាសាខ្មែរអក្សរសាស្ត្រត្រឹមត្រូវ ហូរហែជារចនាបទសៀវភៅគម្រូ (ចាប់ពី ៩ ដល់ ១២ កថាខណ្ឌស៊ីជម្រៅ)។\n"
        "- ហាមប្រើ Markdown (**, ##, *, - ជាបញ្ជីចំណុច) ក្នុងអត្ថបទតែងសេចក្ដីដាច់ខាត។\n"
        "- រក្សាដកឃ្លាមុខសញ្ញា « ។ » និង « ៖ » ត្រឹមត្រូវតាមក្បួនអក្ខរាវិរុទ្ធខ្មែរ និងហាមប្រឌិតកាលបរិច្ឆេទប្រវត្តិសាស្ត្រ ឬឈ្មោះតួអង្គខុសពីការពិត។\n"
        "- ឆ្លើយតបជា JSON object តែមួយប៉ុណ្ណោះ តាមទម្រង់ខាងក្រោម៖\n"
        "{\n"
        '  "topic_box_text": "ប្រធាន ៖ ... (សរសេរប្រធានពេញលេញជាមួយ “... ” និង ។)",\n'
        '  "title_short": "ចំណងជើងខ្លីសម្រាប់ឈ្មោះឯកសារ",\n'
        '  "essay_type": "explain ឬ discuss ឬ compare",\n'
        '  "grade_label": "' + grade_label + '",\n'
        '  "paragraphs": [\n'
        '    "កថាខណ្ឌទី១ (សេចក្ដីផ្ដើម៖ លំនាំបញ្ហា + ចំណូលបញ្ហា)...",\n'
        '    "កថាខណ្ឌទី២ (ចំណោទបញ្ហា៖ តើ...) ?",\n'
        '    "កថាខណ្ឌទី៣ (ពន្យល់ពាក្យ និងន័យប្រធាន)...",\n'
        '    "កថាខណ្ឌទី៤-៩ (បកស្រាយ + ឧទាហរណ៍សង្គម ប្រវត្តិសាស្ត្រ និងអក្សរសិល្ប៍ខ្មែរ / មតិស្រប-ផ្ទុយ-សំយោគ)...",\n'
        '    "កថាខណ្ឌសរុបសេចក្ដី...",\n'
        '    "កថាខណ្ឌវាយតម្លៃប្រធាន...",\n'
        '    "កថាខណ្ឌចុងក្រោយ (ដូចនេះក្នុងនាមយើងជាសិស្សានុសិស្ស...)"\n'
        '  ]\n'
        "}"
    )


def generate_essay_via_gemini_sse(
    topic_text: str,
    grade_label: str,
    essay_type: str,
) -> Tuple[Optional[Dict[str, Any]], str, str]:
    """
    Calls Gemini `streamGenerateContent?alt=sse` (`maxOutputTokens=3500`, `thinkingBudget=0`)
    across healthy API keys & preferred Flash models within `ESSAY_SSE_TOTAL_BUDGET_SEC`.
    Returns `(essay_dict, model_used, err_detail)`.
    """
    pairs = _iter_essay_model_key_pairs()
    if not pairs:
        return None, "", "មិនមាន GEMINI_API_KEY សម្រាប់បង្កើតតែងសេចក្ដីទេ"

    prompt = _build_essay_generation_prompt(topic_text, grade_label, essay_type)
    payload: Dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.35,
            "maxOutputTokens": ESSAY_MAX_OUTPUT_TOKENS,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        },
        "safetySettings": [
            {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
        ],
    }

    deadline = time.time() + ESSAY_SSE_TOTAL_BUDGET_SEC
    errors: List[str] = []

    for model_name, api_key in pairs:
        rem = deadline - time.time()
        if rem < 2.5:
            break
        url = f"{GEMINI_API_BASE_V1BETA}/models/{model_name}:streamGenerateContent?alt=sse&key={api_key}"
        try:
            resp = _vision_http_post(
                url,
                json=payload,
                headers={"Accept": "text/event-stream", "Content-Type": "application/json"},
                timeout=(5.0, min(ESSAY_SSE_READ_TIMEOUT_SEC, rem)),
                stream=True,
            )
        except Exception as e:
            errors.append(f"{model_name}:{type(e).__name__}")
            continue

        if resp.status_code != 200:
            code = resp.status_code
            errors.append(f"{model_name}:HTTP{code}")
            try:
                import gemini_key_manager as _gkm
                if code == 429 and hasattr(_gkm, "report_quota_error"):
                    _gkm.report_quota_error(api_key, model_name)
                elif code in (500, 502, 503, 504) and hasattr(_gkm, "report_server_error"):
                    _gkm.report_server_error(api_key)
            except Exception:
                pass
            try:
                resp.close()
            except Exception:
                pass
            continue

        chunks: List[str] = []
        try:
            if hasattr(resp, "iter_lines"):
                for raw_line in resp.iter_lines(decode_unicode=True):
                    if time.time() > deadline:
                        break
                    if not raw_line:
                        continue
                    line = raw_line.strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        pkt = json.loads(data_str)
                        for cand in pkt.get("candidates") or []:
                            for part in (cand.get("content") or {}).get("parts") or []:
                                txt_part = part.get("text")
                                if txt_part:
                                    chunks.append(str(txt_part))
                    except Exception:
                        continue
            else:
                # Test double support when resp.json() / resp.text is mocked without iter_lines
                raw_body = getattr(resp, "text", "") or ""
                for line in raw_body.splitlines():
                    s_line = line.strip()
                    if s_line.startswith("data:"):
                        try:
                            pkt = json.loads(s_line[5:].strip())
                            for cand in pkt.get("candidates") or []:
                                for part in (cand.get("content") or {}).get("parts") or []:
                                    if part.get("text"):
                                        chunks.append(str(part["text"]))
                        except Exception:
                            pass
                if not chunks and raw_body:
                    chunks.append(raw_body)
        finally:
            try:
                resp.close()
            except Exception:
                pass

        full_text = "".join(chunks).strip()
        parsed = _extract_json_object_robust(full_text)
        if parsed and isinstance(parsed.get("paragraphs"), list) and len(parsed["paragraphs"]) >= 3:
            cleaned_paras = [_clean_prose_paragraph(p) for p in parsed["paragraphs"]]
            cleaned_paras = [p for p in cleaned_paras if p]
            if len(cleaned_paras) >= 3:
                return (
                    {
                        "id": f"ai_{int(time.time())}",
                        "source": "gemini_sse",
                        "title_short": clean_khmer_text(parsed.get("title_short") or topic_text[:45]),
                        "grade_label": clean_khmer_text(parsed.get("grade_label") or grade_label),
                        "essay_type": str(parsed.get("essay_type") or essay_type),
                        "topic_box_text": _clean_prose_paragraph(
                            parsed.get("topic_box_text") or f"ប្រធាន ៖ {topic_text}"
                        ),
                        "paragraphs": cleaned_paras,
                    },
                    model_name,
                    "",
                )
        errors.append(f"{model_name}:InvalidJSON")

    return None, "", " | ".join(errors[:5]) or "Gemini SSE generation failed"


# ---------------------------------------------------------------------------
# Word (.docx) & PDF (.pdf) Exact 8-Page Boxed Layout Generators
# ---------------------------------------------------------------------------

def _normalize_essay_payload(essay_data: Dict[str, Any]) -> Dict[str, Any]:
    raw_paras = essay_data.get("paragraphs") or []
    paras = [_clean_prose_paragraph(p) for p in raw_paras if _clean_prose_paragraph(p)]
    if not paras:
        paras = list(TOPIC_5_PERSEVERANCE_PARAGRAPHS)
    grade_lbl = clean_khmer_text(essay_data.get("grade_label") or "ថ្នាក់ទី ១០ ១១ និងថ្នាក់ទី១២")
    topic_box = _clean_prose_paragraph(
        essay_data.get("topic_box_text") or "ប្រធាន ៖ តែងសេចក្តីភាសាខ្មែរ"
    )
    if not topic_box.startswith("ប្រធាន"):
        topic_box = f"ប្រធាន ៖ {topic_box}"
    return {
        "national_line_1": "ព្រះរាជាណាចក្រកម្ពុជា",
        "national_line_2": "ជាតិ សាសនា ព្រះមហាក្សត្រ",
        "sub_header": f"តែងសេចក្តីខ្មែរសម្រាប់ {grade_lbl}",
        "topic_box_text": topic_box,
        "section_heading": "សេចក្តីអធិប្បាយ",
        "paragraphs": paras,
        "title_short": clean_khmer_text(essay_data.get("title_short") or "តែងសេចក្ដីខ្មែរ"),
        "grade_label": grade_lbl,
        "essay_type": str(essay_data.get("essay_type") or "explain"),
    }


def generate_essay_docx(
    essay_data: Dict[str, Any],
    output_path: Optional[str] = None,
    _unused_img: Optional[bytes] = None,
) -> bytes:
    """
    Creates an A4 Word (`.docx`) essay matching the classic 8-page template layout:
    - Centered Khmer OS Moul Light National Motto & Grade Header
    - 1x1 framed full-width topic box (`Khmer OS Battambang` 12pt)
    - Centered `សេចក្តីអធិប្បាយ` heading
    - Justified 12pt `Khmer OS Battambang` paragraphs with 0.45in first-line indent
    - Centered closing `❖❖❖ ចប់ ❖❖❖` + bottom-right footer page numbers
    """
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt, RGBColor

    d = _normalize_essay_payload(essay_data)
    doc = Document()

    sec = doc.sections[0]
    sec.page_width = Inches(8.27)
    sec.page_height = Inches(11.69)
    sec.top_margin = Inches(0.68)
    sec.bottom_margin = Inches(0.68)
    sec.left_margin = Inches(0.85)
    sec.right_margin = Inches(0.80)

    # Bottom-right page number footer
    footer_p = sec.footer.paragraphs[0]
    footer_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _docx_add_page_number_field(footer_p, font_name="Khmer OS Battambang", size_pt=10.5)

    dark_ink = RGBColor(15, 15, 15)

    def _set_run(run: Any, font_name: str, size_pt: float, bold: bool = False) -> None:
        _docx_set_run_font(run, font_name, size_pt, bold=bold)
        run.font.color.rgb = dark_ink

    def _add_centered_moul(text: str, size_pt: float = 11.5, after_pt: float = 2.0, bold: bool = False) -> None:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(0.0)
        p.paragraph_format.space_after = Pt(after_pt)
        p.paragraph_format.line_spacing = 1.25
        run = p.add_run(text)
        _set_run(run, "Khmer OS Moul Light", size_pt, bold=bold)

    _add_centered_moul(d["national_line_1"], size_pt=11.5, after_pt=1.5)
    _add_centered_moul(d["national_line_2"], size_pt=11.5, after_pt=2.5)
    _add_centered_moul(d["sub_header"], size_pt=11.5, after_pt=6.0)

    # Framed 1x1 Topic Box Table
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _docx_set_table_borders(tbl, color="111111", sz="6")
    row = tbl.rows[0]
    _docx_set_row_cant_split(row)
    cell = row.cells[0]
    cell.width = Inches(6.62)
    _docx_set_cell_margins(cell, top=110, bottom=110, left=160, right=160)
    _docx_clear_first_p(cell)
    p_box = cell.add_paragraph()
    p_box.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p_box.paragraph_format.space_before = Pt(0.0)
    p_box.paragraph_format.space_after = Pt(0.0)
    p_box.paragraph_format.line_spacing = 1.4
    r_box = p_box.add_run(d["topic_box_text"])
    _set_run(r_box, "Khmer OS Battambang", 12.0, bold=False)

    # Centered Essay Body Heading
    p_head = doc.add_paragraph()
    p_head.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_head.paragraph_format.space_before = Pt(10.0)
    p_head.paragraph_format.space_after = Pt(6.0)
    p_head.paragraph_format.line_spacing = 1.25
    p_head.paragraph_format.keep_with_next = True
    r_head = p_head.add_run(d["section_heading"])
    _set_run(r_head, "Khmer OS Moul Light", 12.5, bold=True)

    # Essay Paragraphs (Justified, 0.45in first-line indent, 12pt Khmer OS Battambang)
    for para_txt in d["paragraphs"]:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.first_line_indent = Inches(0.45)
        p.paragraph_format.space_before = Pt(0.0)
        p.paragraph_format.space_after = Pt(3.5)
        p.paragraph_format.line_spacing = 1.45
        run = p.add_run(para_txt)
        _set_run(run, "Khmer OS Battambang", 12.0, bold=False)

    # Centered End Ornament
    p_end = doc.add_paragraph()
    p_end.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_end.paragraph_format.space_before = Pt(12.0)
    p_end.paragraph_format.space_after = Pt(4.0)
    r_left = p_end.add_run("❖❖❖ ")
    _set_run(r_left, "Segoe UI Symbol", 11.5)
    r_mid = p_end.add_run("ចប់")
    _set_run(r_mid, "Khmer OS Moul Light", 12.0, bold=True)
    r_right = p_end.add_run(" ❖❖❖")
    _set_run(r_right, "Segoe UI Symbol", 11.5)

    buf = io.BytesIO()
    doc.save(buf)
    docx_bytes = buf.getvalue()
    if output_path:
        with open(output_path, "wb") as f:
            f.write(docx_bytes)
    return docx_bytes


def generate_essay_pdf(
    essay_data: Dict[str, Any],
    output_path: Optional[str] = None,
    _unused_img: Optional[bytes] = None,
) -> bytes:
    """
    Creates a print-ready A4 PDF using `fpdf2` + `uharfbuzz` Khmer OpenType shaping matching
    the exact 8-page framed layout with zero missing glyphs (`tofu`).
    """
    from fpdf import FPDF

    d = _normalize_essay_payload(essay_data)
    fonts = resolve_font_paths()

    LEFT_M = 21.0
    RIGHT_M = 20.0
    TOP_M = 17.5
    BOTTOM_M = 17.5
    CONTENT_W = 210.0 - LEFT_M - RIGHT_M
    INDENT_MM = 11.4  # ~0.45 inches

    class _EssayPDF(FPDF):
        def footer(self) -> None:
            self.set_y(-12.5)
            self.set_font("KhBat", "", 10.5)
            self.set_text_color(20, 20, 20)
            self.set_x(LEFT_M)
            self.cell(CONTENT_W, 5.5, str(self.page_no()), align="R")

    pdf = _EssayPDF(orientation="P", unit="mm", format="A4")
    pdf.set_margins(LEFT_M, TOP_M, RIGHT_M)
    pdf.set_auto_page_break(auto=True, margin=BOTTOM_M)
    pdf.set_text_shaping(True)

    pdf.add_font("KhBat", "", fonts["regular"])
    pdf.add_font("KhBat", "B", fonts["bold"] or fonts["regular"])
    pdf.add_font("KhMoul", "", fonts["moul"] or fonts["regular"])
    pdf.add_font("KhMoul", "B", fonts["moul_bold"] or fonts["moul"] or fonts["regular"])

    pdf.add_page()

    # National Header
    pdf.set_text_color(15, 15, 15)
    pdf.set_font("KhMoul", "", 11.5)
    for line in (d["national_line_1"], d["national_line_2"], d["sub_header"]):
        pdf.set_x(LEFT_M)
        pdf.cell(CONTENT_W, 6.4, line, align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2.2)

    # Framed 1x1 Topic Box
    box_pad_x = 4.2
    box_pad_y = 3.2
    pdf.set_font("KhBat", "", 12.0)
    pdf.set_draw_color(20, 20, 20)
    pdf.set_line_width(0.35)
    y_box_top = pdf.get_y()
    pdf.set_xy(LEFT_M + box_pad_x, y_box_top + box_pad_y)
    pdf.multi_cell(CONTENT_W - 2 * box_pad_x, 6.6, d["topic_box_text"], align="J")
    y_box_bot = pdf.get_y() + box_pad_y
    pdf.rect(LEFT_M, y_box_top, CONTENT_W, y_box_bot - y_box_top)
    pdf.set_y(y_box_bot + 3.5)

    # Centered Essay Heading (`សេចក្តីអធិប្បាយ`)
    pdf.set_font("KhMoul", "B", 12.5)
    pdf.set_x(LEFT_M)
    pdf.cell(CONTENT_W, 7.2, d["section_heading"], align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1.8)

    # Body Prose Paragraphs with clean 0.45in first-line indent
    # To achieve clean first-line indent without breaking OpenType justification spacing in `fpdf2`,
    # prepend 8 non-breaking spaces (`\u00A0`) so HarfBuzz shapes cleanly with zero dropped clusters.
    indent_prefix = "\u00A0" * 8
    pdf.set_font("KhBat", "", 12.0)
    for para_txt in d["paragraphs"]:
        if pdf.get_y() > (297.0 - BOTTOM_M - 10.0):
            pdf.add_page()
        pdf.set_x(LEFT_M)
        pdf.multi_cell(CONTENT_W, 6.8, f"{indent_prefix}{para_txt}", align="J")
        pdf.ln(1.6)

    # Centered Decorative Vector Ending: `❖❖❖ ចប់ ❖❖❖` (zero missing-glyph tofu boxes!)
    def _draw_rosette(cx: float, cy: float, r: float = 1.15) -> None:
        """Draws a crisp 4-petal diamond rosette (`❖`) directly with PDF vectors."""
        pdf.set_fill_color(20, 20, 20)
        for dx, dy in ((0.0, -r), (r, 0.0), (0.0, r), (-r, 0.0)):
            px, py = cx + dx, cy + dy
            d_sz = r * 0.45
            pdf.polygon(
                [(px, py - d_sz), (px + d_sz, py), (px, py + d_sz), (px - d_sz, py)],
                style="F",
            )
        pdf.circle(cx - r * 0.16, cy - r * 0.16, r * 0.32, style="F")

    if pdf.get_y() > (297.0 - BOTTOM_M - 14.0):
        pdf.add_page()
    pdf.ln(3.5)
    y_end = pdf.get_y()
    pdf.set_font("KhMoul", "B", 12.0)
    word = "ចប់"
    word_w = pdf.get_string_width(word)
    cx_page = LEFT_M + CONTENT_W / 2.0
    pdf.set_xy(LEFT_M, y_end)
    pdf.cell(CONTENT_W, 7.0, word, align="C", new_x="LMARGIN", new_y="NEXT")

    cy_orn = y_end + 3.6
    gap = word_w / 2.0 + 4.0
    for step in range(3):
        offset = gap + step * 3.1
        _draw_rosette(cx_page - offset, cy_orn, r=1.05)
        _draw_rosette(cx_page + offset, cy_orn, r=1.05)

    raw_pdf = bytes(pdf.output())
    if output_path:
        with open(output_path, "wb") as f:
            f.write(raw_pdf)
    return raw_pdf


# ---------------------------------------------------------------------------
# Interactive Menu, Callback & Telegram Dispatcher
# ---------------------------------------------------------------------------

def _build_essay_inline_keyboard(grade: str, essay_type: str) -> Dict[str, Any]:
    grade_row = [
        {
            "text": f"ថ្នាក់ទី{g} ✅" if grade == g else f"ថ្នាក់ទី{g}",
            "callback_data": f"{ESSAY_CALLBACK_PREFIX}grade:{g}",
        }
        for g in ("១០", "១១", "១២")
    ]
    type_row = [
        {
            "text": f"{ESSAY_TYPE_LABELS_KH[et]} ✅" if essay_type == et else ESSAY_TYPE_LABELS_KH[et],
            "callback_data": f"{ESSAY_CALLBACK_PREFIX}type:{et}",
        }
        for et in ("explain", "discuss", "compare")
    ]
    sample_row = [
        {
            "text": "📄 ទាញយកគម្រូប្រធានទី៥ (សេចក្តីព្យាយាមគង់បានសម្រេច)",
            "callback_data": f"{ESSAY_CALLBACK_PREFIX}sample5",
        }
    ]
    prompt_row = [
        {
            "text": "✍️ វាយប្រធានបទថ្មី (ForceReply)",
            "callback_data": f"{ESSAY_CALLBACK_PREFIX}ask_topic",
        }
    ]
    return {"inline_keyboard": [sample_row, grade_row, type_row, prompt_row]}


def _format_essay_menu_html(grade: str, essay_type: str) -> str:
    type_kh = ESSAY_TYPE_LABELS_KH.get(essay_type, "បែបពន្យល់")
    return (
        f"<b>{ESSAY_MENU_MARKER}</b>\n\n"
        f"🎓 <b>កម្រិតថ្នាក់៖</b> <code>ថ្នាក់ទី{grade}</code> • "
        f"📐 <b>ប្រភេទ៖</b> <code>{_html.escape(type_kh)}</code>\n\n"
        "📌 <b>របៀបប្រើប្រាស់ងាយៗ ៣ យ៉ាង៖</b>\n"
        "1️⃣ <b>ផ្ញើប្រធានបទផ្ទាល់៖</b> <code>/essay សេចក្តីព្យាយាមគង់បានសម្រេច</code>\n"
        "   ឬ <code>/essay ថ្នាក់ទី១២ បែបពិភាក្សា សុខភាពសំខាន់ជាងទ្រព្យសម្បត្តិ</code>\n"
        "2️⃣ <b>ផ្ញើរូបភាពប្រធានបទ៖</b> ថតរូបក្រដាសប្រធាន រួចដាក់ Caption <code>/essay</code>\n"
        "3️⃣ <b>ឬ Reply សារនេះដោយវាយប្រធានបទ / ផ្ញើរូបភាពភ្លាមៗ</b> (ទទួលបានទាំង Word <code>.docx</code> &amp; PDF <code>.pdf</code>)!"
    )


def _send_essay_menu(bot: Any, chat_id: int, message_id: Optional[int]) -> None:
    set_essay_session_active(chat_id, True)
    prefs = get_essay_prefs(chat_id)
    bot.send_message(
        chat_id,
        _format_essay_menu_html(prefs["grade"], prefs["essay_type"]),
        reply_to_message_id=message_id,
        reply_markup=_build_essay_inline_keyboard(prefs["grade"], prefs["essay_type"]),
        parse_mode="HTML",
    )


def _send_essay_documents(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    essay_data: Dict[str, Any],
    source_tag: str = "",
) -> Tuple[bool, str]:
    d = _normalize_essay_payload(essay_data)
    docx_name = build_essay_filename(d, ext="docx")
    pdf_name = build_essay_filename(d, ext="pdf")
    ts = int(time.time() * 1000)
    tmp_docx = os.path.join(tempfile.gettempdir(), f"kh_essay_{chat_id}_{ts}.docx")
    tmp_pdf = os.path.join(tempfile.gettempdir(), f"kh_essay_{chat_id}_{ts}.pdf")

    try:
        docx_bytes, pdf_bytes, docx_err, pdf_err = _render_docx_and_pdf_parallel(
            generate_essay_docx,
            generate_essay_pdf,
            d,
            tmp_docx,
            tmp_pdf,
            None,
            timeout=DOC_RENDER_TIMEOUT_SEC,
        )

        sent_docx = False
        sent_pdf = False
        title_esc = _html.escape(d["title_short"][:90])
        grade_esc = _html.escape(d["grade_label"])
        cap_docx = f"📝 <b>តែងសេចក្ដីភាសាខ្មែរ ({grade_esc})</b>\n📌 <i>{title_esc}</i> (.docx អាចកែសម្រួលបាន)"
        cap_pdf = f"📄 <b>តែងសេចក្ដីភាសាខ្មែរ ({grade_esc})</b>\n📌 <i>{title_esc}</i> (.pdf សម្រាប់ព្រីន)"
        if source_tag:
            cap_pdf += f"\n<i>{source_tag}</i>"

        def _up_docx() -> bool:
            if not docx_bytes:
                return False
            return _tg_send_document_fast(
                bot=bot,
                chat_id=chat_id,
                file_bytes=docx_bytes,
                filename=docx_name,
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                caption=cap_docx,
                reply_to_message_id=message_id,
                ascii_fallback="khmer_essay.docx",
            )

        def _up_pdf() -> bool:
            if not pdf_bytes:
                return False
            return _tg_send_document_fast(
                bot=bot,
                chat_id=chat_id,
                file_bytes=pdf_bytes,
                filename=pdf_name,
                mime_type="application/pdf",
                caption=cap_pdf,
                reply_to_message_id=message_id,
                ascii_fallback="khmer_essay.pdf",
            )

        pool = ThreadPoolExecutor(max_workers=2)
        try:
            f_docx = pool.submit(_up_docx)
            f_pdf = pool.submit(_up_pdf)
            futures_wait((f_docx, f_pdf), timeout=TELEGRAM_UPLOAD_TIMEOUT_SEC + 4.0)
            if f_docx.done():
                try:
                    sent_docx = bool(f_docx.result())
                except Exception:
                    sent_docx = False
            if f_pdf.done():
                try:
                    sent_pdf = bool(f_pdf.result())
                except Exception:
                    sent_pdf = False
        finally:
            pool.shutdown(wait=False)

        if sent_docx or sent_pdf:
            return True, f"docx_err={docx_err}; pdf_err={pdf_err}".strip("; ")
        return False, f"Render/Upload failed ({docx_err or pdf_err or 'unknown'})"
    finally:
        for p in (tmp_docx, tmp_pdf):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass


def handle_essay_callback(
    bot: Any,
    cq_id: str,
    chat_id: int,
    message_id: Optional[int],
    data: str,
) -> bool:
    """Handles inline keyboard callbacks (`essay_doc:*`) for /essay."""
    if not data.startswith(ESSAY_CALLBACK_PREFIX):
        return False
    action = data[len(ESSAY_CALLBACK_PREFIX) :]

    if action.startswith("grade:"):
        g = action.split(":", 1)[1]
        prefs = save_essay_prefs(chat_id, grade=g)
        bot.answer_callback_query(cq_id, text=f"✅ បានរើស ថ្នាក់ទី{prefs['grade']}")
        if message_id:
            bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=_format_essay_menu_html(prefs["grade"], prefs["essay_type"]),
                reply_markup=_build_essay_inline_keyboard(prefs["grade"], prefs["essay_type"]),
                parse_mode="HTML",
            )
        return True

    if action.startswith("type:"):
        t = action.split(":", 1)[1]
        prefs = save_essay_prefs(chat_id, essay_type=t)
        bot.answer_callback_query(cq_id, text=f"✅ បានរើស {ESSAY_TYPE_LABELS_KH.get(prefs['essay_type'], '')}")
        if message_id:
            bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=_format_essay_menu_html(prefs["grade"], prefs["essay_type"]),
                reply_markup=_build_essay_inline_keyboard(prefs["grade"], prefs["essay_type"]),
                parse_mode="HTML",
            )
        return True

    if action == "ask_topic":
        set_essay_session_active(chat_id, True)
        bot.answer_callback_query(cq_id, text="✍️ សូមវាយប្រធានបទ ឬផ្ញើរូបភាពប្រធាន")
        bot.send_message(
            chat_id,
            f"<b>{ESSAY_FORCE_REPLY_MARKER}</b>\n\n"
            "សូម Reply សារនេះដោយ <b>វាយប្រធានតែងសេចក្ដី</b> ឬ <b>ផ្ញើរូបភាពប្រធាន</b> ៖\n"
            "<i>ឧទាហរណ៍៖ មានទស្សនៈមួយលើកឡើងថា “សុខភាពសំខាន់ជាងទ្រព្យសម្បត្តិ” ចូរពិភាក្សា</i>",
            reply_markup={
                "force_reply": True,
                "selective": True,
                "input_field_placeholder": "វាយប្រធានតែងសេចក្ដី ឬផ្ញើរូបភាពប្រធាន...",
            },
            parse_mode="HTML",
        )
        return True

    if action == "sample5":
        bot.answer_callback_query(cq_id, text="📄 កំពុងរៀបចំគម្រូប្រធានទី៥ (.docx + .pdf)...")
        with TypingIndicator(chat_id, bot=bot):
            sample = dict(ESSAY_BANK[0])
            ok, err = _send_essay_documents(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                essay_data=sample,
                source_tag="📚 ដកស្រង់ចេញពីឃ្លាំងសំណេរគម្រូ ៨ ទំព័រ",
            )
            if not ok:
                bot.send_message(chat_id, f"⚠️ មិនអាចផ្ញើគម្រូប្រធានទី៥ បានទេ៖ {err}")
        return True

    return False


def dispatch_essay_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    photo: Optional[List[Dict[str, Any]]] = None,
    document: Optional[Dict[str, Any]] = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    from_force_reply: bool = False,
    update_id: Optional[int] = None,
    extra_args: str = "",
) -> bool:
    """
    Main entry point for `/essay` (`/somner`, `/teng`, `/taeng`), photo captions,
    replied photos, and active ForceReply/Session inputs.
    """
    combined_text = (raw_text or "").strip()
    if extra_args and extra_args not in combined_text:
        combined_text = f"{combined_text} {extra_args}".strip()

    prefs = get_essay_prefs(chat_id)
    grade_label, essay_type, topic_text = _detect_grade_and_type(combined_text, prefs=prefs)

    image_file_id = _extract_image_file_id(photo, document, reply_to_msg)

    # Mode 3: Bare command with no topic and no image -> open menu & activate session
    if not topic_text and not image_file_id:
        _send_essay_menu(bot, chat_id, message_id)
        return True

    if not _claim_essay_dedup(chat_id, message_id, update_id):
        return True

    # Topic or Image present -> deactivate pending session cleanly and process
    set_essay_session_active(chat_id, False)

    status_msg_id: Optional[int] = None
    with TypingIndicator(chat_id, bot=bot):
        essay_data: Optional[Dict[str, Any]] = None
        source_tag = ""

        # Step A: If Photo/Exam Sheet is provided, OCR extract the topic first
        if image_file_id:
            status_msg_id = _tg_send_status_message(
                bot,
                chat_id,
                "🔍 កំពុងអានប្រធានបទតែងសេចក្ដីពីរូបភាព...",
                reply_to_message_id=message_id,
            )
            img_bytes = _tg_get_file_bytes_fast(bot, image_file_id)
            if not img_bytes:
                msg = "❌ មិនអាចទាញយករូបភាពពី Telegram បានទេ។ សូមព្យាយាមម្ដងទៀត។"
                if status_msg_id:
                    _tg_edit_status_message(bot, chat_id, status_msg_id, msg)
                else:
                    bot.send_message(chat_id, msg, reply_to_message_id=message_id)
                return True

            ocr_json, _m, ocr_err = _extract_topic_from_image(img_bytes, hint_text=topic_text)
            if ocr_json and (ocr_json.get("topic_full") or ocr_json.get("title_short")):
                extracted_topic = clean_khmer_text(ocr_json.get("topic_full") or ocr_json.get("title_short"))
                if ocr_json.get("essay_type") in {"explain", "discuss", "compare"} and essay_type == prefs.get("essay_type"):
                    essay_type = str(ocr_json["essay_type"])
                if ocr_json.get("grade_label") and "ថ្នាក់" not in combined_text:
                    grade_label = clean_khmer_text(ocr_json["grade_label"], grade_label)
                topic_text = f"{extracted_topic} ({topic_text})".strip() if topic_text else extracted_topic
            elif not topic_text:
                err_txt = f"⚠️ មិនអាចអានប្រធានបទពីរូបភាពបានទេ ({ocr_err})។ សូមថតឱ្យច្បាស់ ឬវាយប្រធានជាអក្សរ។"
                if status_msg_id:
                    _tg_edit_status_message(bot, chat_id, status_msg_id, err_txt)
                else:
                    bot.send_message(chat_id, err_txt, reply_to_message_id=message_id)
                return True

        # Step B: Check Curated `ESSAY_BANK` BEFORE writing new essay via Gemini
        bank_hit = match_essay_bank(topic_text)
        if bank_hit:
            essay_data = bank_hit
            source_tag = "📚 ដកស្រង់ចេញពីឃ្លាំងសំណេរគម្រូ (ត្រឹមត្រូវ ១០០%)"
            if not status_msg_id:
                status_msg_id = _tg_send_status_message(
                    bot,
                    chat_id,
                    "📚 រកឃើញសំណេរគម្រូក្នុងឃ្លាំង! កំពុងរៀបចំឯកសារ .docx និង .pdf...",
                    reply_to_message_id=message_id,
                )
            else:
                _tg_edit_status_message(
                    bot,
                    chat_id,
                    status_msg_id,
                    "📚 រកឃើញសំណេរគម្រូក្នុងឃ្លាំង! កំពុងរៀបចំឯកសារ .docx និង .pdf...",
                )
        else:
            # Step C: Generate fresh Grade 10-12 essay via Gemini SSE Streaming
            wait_msg = "✍️ កំពុងតាក់តែងសំណេរតែងសេចក្ដីតាមក្បួនអក្សរសាស្ត្រខ្មែរ (ថ្នាក់ទី១០–១២)..."
            if not status_msg_id:
                status_msg_id = _tg_send_status_message(bot, chat_id, wait_msg, reply_to_message_id=message_id)
            else:
                _tg_edit_status_message(bot, chat_id, status_msg_id, wait_msg)

            essay_data, used_model, gen_err = generate_essay_via_gemini_sse(
                topic_text=topic_text,
                grade_label=grade_label,
                essay_type=essay_type,
            )
            if not essay_data:
                fail_msg = f"⚠️ ប្រព័ន្ធតាក់តែងសេចក្ដីកំពុងមមាញឹក ({gen_err})។ សូមព្យាយាមម្ដងទៀតបន្តិចទៀត។"
                if status_msg_id:
                    _tg_edit_status_message(bot, chat_id, status_msg_id, fail_msg)
                else:
                    bot.send_message(chat_id, fail_msg, reply_to_message_id=message_id)
                return True
            source_tag = f"✨ បង្កើតថ្មីដោយ AI ({used_model})"

        # Step D: Export Word (.docx) & PDF (.pdf) in parallel
        _tg_edit_status_message(bot, chat_id, status_msg_id, "📄 កំពុងបង្កើត និងផ្ញើឯកសារ .docx + .pdf...")
        ok, up_err = _send_essay_documents(
            bot,
            chat_id=chat_id,
            message_id=message_id,
            essay_data=essay_data,
            source_tag=source_tag,
        )
        if not ok:
            _tg_edit_status_message(bot, chat_id, status_msg_id, f"⚠️ ផ្ញើឯកសារមិនបានសម្រេច៖ {up_err}")
            return True

        # Delete transient status message once both documents arrive cleanly
        if status_msg_id and hasattr(bot, "delete_message"):
            try:
                bot.delete_message(chat_id, status_msg_id)
            except Exception:
                pass
        return True

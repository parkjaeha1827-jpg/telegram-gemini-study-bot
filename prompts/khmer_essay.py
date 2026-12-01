"""
Khmer Literature Essay Module (Grades 10, 11, 12)
File: prompts/khmer_essay.py
Contains all 3 official MoEYS (ក្រសួងអប់រំ យុវជន និងកីឡា) Khmer essay outlines
(បែបពន្យល់, បែបពិភាក្សា, បែបប្រៀបធៀប) and authentic curriculum literature examples
directly inside Python constants (zero external file reads on Vercel Serverless).
"""

import re
from typing import Dict, Any, Optional, Tuple

VALID_ESSAY_TYPES = ("explain", "discuss", "compare")
VALID_GRADES = ("10", "11", "12")

ESSAY_TYPE_LABELS: Dict[str, str] = {
    "explain": "📝 បែបពន្យល់",
    "discuss": "⚖️ បែបពិភាក្សា",
    "compare": "🔍 បែបប្រៀបធៀប",
}

ESSAY_TYPE_KHMER_TITLES: Dict[str, str] = {
    "explain": "តែងសេចក្ដីបែបពន្យល់",
    "discuss": "តែងសេចក្ដីបែបពិភាក្សា",
    "compare": "តែងសេចក្ដីបែបប្រៀបធៀប",
}

# Official MoEYS Khmer Literature Essay Templates embedded in-memory (Zero File I/O)
KHMER_ESSAY_STRUCTURES: Dict[str, str] = {
    "explain": (
        "គម្រោងតែងសេចក្ដីបែបពន្យល់ (ស្តង់ដារក្រសួងអប់រំ យុវជន និងកីឡា)៖\n"
        "១. សេចក្ដីផ្ដើម៖\n"
        "   - លំនាំបញ្ហា៖ លើកយកទិដ្ឋភាពទូទៅ ឬបញ្ហាទាក់ទងនឹងប្រធានបទមករៀបរាប់\n"
        "   - ចំណូលបញ្ហា៖ ស្រង់សម្ដី ឬលើកប្រធានទាំងស្រុងមកបង្ហាញ\n"
        "   - ចំណោទបញ្ហា៖ ចោទសួររកអត្ថន័យ ខ្លឹមសារ និងតម្លៃអប់រំ (ឧ. «តើប្រធានខាងលើបង្កប់នូវអត្ថន័យយ៉ាងដូចម្ដេច?»)\n"
        "២. តួសេចក្ដី៖\n"
        "   - ឃ្លាភ្ជាប់សេចក្ដី\n"
        "   - ពន្យល់ពាក្យគន្លឹះ (ពន្យល់ពាក្យពិបាក និងពាក្យស្នូលក្នុងប្រធានឱ្យច្បាស់លាស់)\n"
        "   - ពន្យល់ន័យរួម / ខ្លឹមសារប្រធាន (ប្រែសម្រួលឃ្លាប្រធានឱ្យងាយយល់ទាំងស្រុង)\n"
        "   - បំណកស្រាយប្រធាន៖ វែកញែកអំណះអំណាងជាគំនិតធំៗ ២ ទៅ ៤ ចំណុច ដោយភ្ជាប់ឧទាហរណ៍ជាក់ស្ដែងពីស្នាដៃអក្សរសិល្ប៍ខ្មែរ "
        "ប្រវត្តិសាស្ត្រ និងសង្គមជាក់ស្ដែង (មិនគ្រាន់តែរៀបរាប់រឿងឡើងវិញទេ ត្រូវវិភាគភ្ជាប់នឹងប្រធាន)\n"
        "   - សរុបមតិបំណកស្រាយ៖ បូកសរុបខ្លឹមសារគោល និងតម្លៃសីលធម៌/អប់រំ\n"
        "៣. សេចក្ដីបញ្ចប់៖\n"
        "   - វាយតម្លៃប្រធាន៖ បញ្ជាក់ពីឧត្តមភាព ភាពត្រឹមត្រូវ និងតម្លៃជាអមតៈនៃប្រធាន\n"
        "   - មតិផ្ទាល់ខ្លួន និងការប្ដេជ្ញាចិត្តអនុវត្តជាក់ស្ដែងក្នុងការសិក្សា និងជីវិតប្រចាំថ្ងៃ។"
    ),
    "discuss": (
        "គម្រោងតែងសេចក្ដីបែបពិភាក្សា (ស្តង់ដារក្រសួងអប់រំ យុវជន និងកីឡា)៖\n"
        "១. សេចក្ដីផ្ដើម៖\n"
        "   - លំនាំបញ្ហា + ចំណូលបញ្ហា (លើកប្រធានទាំងស្រុង)\n"
        "   - ចំណោទបញ្ហាបែបពិភាក្សា៖ ចោទសួរវែកញែករកហេតុផល (ឧ. «តើមតិខាងលើត្រឹមត្រូវដែរឬទេ? ចូរពិភាក្សាឱ្យឃើញទាំងចំណុចសមស្រប និងព្រំដែន...»)\n"
        "២. តួសេចក្ដី៖\n"
        "   - ឃ្លាភ្ជាប់សេចក្ដី + ពន្យល់ពាក្យគន្លឹះ និងន័យរួមនៃប្រធាន\n"
        "   - ក. មតិស្រប (គាំទ្រ/បំភ្លឺភាពត្រឹមត្រូវ)៖ លើកអំណះអំណាងហេតុផលសមស្រប + ឧទាហរណ៍ពីអក្សរសិល្ប៍ខ្មែរ និងសង្គមពិត រួចសរុបមតិស្រប\n"
        "   - ខ. មតិផ្ទុយ / ទំហំព្រំដែន (វែកញែកករណីលើកលែង ឬចំណុចខ្វះខាត)៖ លើកមូលហេតុផ្ទុយ ឬជ្រុងមួយទៀត + ឧទាហរណ៍អក្សរសិល្ប៍ខ្មែរ និងសង្គម រួចសរុបមតិផ្ទុយ\n"
        "   - គ. មតិសំយោគ (ដំណោះស្រាយសុក្រឹត)៖ សំយោគគំនិតល្អៗពីមតិទាំងពីរឱ្យបានគ្រប់ជ្រុងជ្រោយ មានតុល្យភាពតាមក្រិត្យក្រមតក្កវិជ្ជា\n"
        "៣. សេចក្ដីបញ្ចប់៖\n"
        "   - វាយតម្លៃប្រធាន (សរុបតម្លៃអប់រំ និងសីលធម៌)\n"
        "   - ទស្សនៈផ្ទាល់ខ្លួន និងទិសដៅអនុវត្តច្បាស់លាស់។"
    ),
    "compare": (
        "គម្រោងតែងសេចក្ដីបែបប្រៀបធៀប (ស្តង់ដារក្រសួងអប់រំ យុវជន និងកីឡា)៖\n"
        "១. សេចក្ដីផ្ដើម៖\n"
        "   - លំនាំបញ្ហា + ចំណូលបញ្ហា (ណែនាំតួអង្គ ស្នាដៃ ឬទស្សនៈទាំងពីរ)\n"
        "   - ចំណោទបញ្ហាបែបប្រៀបធៀប៖ (ឧ. «តើតួអង្គ/ទស្សនៈទាំងពីរនេះមានលក្ខណៈដូចគ្នា និងខុសគ្នាយ៉ាងដូចម្ដេចខ្លះ?»)\n"
        "២. តួសេចក្ដី៖\n"
        "   - ឃ្លាភ្ជាប់សេចក្ដី + ពន្យល់ពាក្យគន្លឹះ / សង្ខេបប្រវត្តិខ្លីៗនៃកម្មវត្ថុប្រៀបធៀបទាំងពីរ\n"
        "   - ក. លក្ខណៈដូចគ្នា (ចំណុចស្រប)៖ បង្ហាញភាពដូចគ្នាលើឧត្តមគតិ តួនាទី គុណធម៌ ឬវិបត្តិ ដោយភ្ជាប់ភស្តុតាងជាក់លាក់ពីអក្សរសិល្ប៍ខ្មែរ\n"
        "   - ខ. លក្ខណៈខុសគ្នា (ចំណុចប្លែក)៖ ប្រៀបធៀបច្បាស់ៗជាចំណុចទល់មុខ (ប្រវត្តិ/ស្ថានភាព, ចរិតលក្ខណៈ, សកម្មភាព, វិធីដោះស្រាយបញ្ហា, លទ្ធផលចុងក្រោយ)\n"
        "   - គ. ការសំយោគប្រៀបធៀប៖ បង្ហាញមូលហេតុដែលនាំឱ្យដូច និងខុសគ្នា ព្រមទាំងតម្លៃបំពេញបន្ថែមឱ្យគ្នា\n"
        "៣. សេចក្ដីបញ្ចប់៖\n"
        "   - វាយតម្លៃតម្លៃរួមនៃស្នាដៃ/តួអង្គទាំងពីរ\n"
        "   - មេរៀនអប់រំ និងគំរូប្រតិបត្តិសម្រាប់យុវជនជំនាន់ក្រោយ។"
    ),
}

# Authentic MoEYS Curriculum Literature Works by Grade Level
GRADE_LITERATURE_CORPUS: Dict[str, str] = {
    "10": (
        "កម្មវិធីសិក្សាអក្សរសិល្ប៍ខ្មែរ ថ្នាក់ទី១០៖\n"
        "- រឿងរាមកេរ្តិ៍ (ព្រះរាម, នាងសីតា, ព្រះលក្ស្មណ៍, ក្រុងរាពណ៍, ហនុមាន)\n"
        "- រឿងព្រះវេស្សន្តរ (ទានបារមី, នាងមទ្រី, ជាលី-ក្រស្នា)\n"
        "- រឿងក្រុងសុភមិត្រ (សច្ចធម៌ ការអត់ធ្មត់ ភក្ដីភាព)\n"
        "- កំណាព្យអប់រំ៖ ច្បាប់ក្រមង៉ុយ (ច្បាប់ល្បើកថ្មី, ច្បាប់កេរកាលថ្មី), ច្បាប់ស្រី, ច្បាប់ប្រុស\n"
        "- រឿងកាកី និងរឿងព្រេងបុរាណខ្មែរ។"
    ),
    "11": (
        "កម្មវិធីសិក្សាអក្សរសិល្ប៍ខ្មែរ ថ្នាក់ទី១១៖\n"
        "- រឿងទុំទាវ (ភិក្ខុសោម៖ ទុំ, ទាវ, ពេជ្រ, ម្ដាយទាវ, អរជូន — ស្នេហាស្មោះស្ម័គ្រ ប្រពៃណី និងជម្លោះសង្គមសក្តិភូមិ)\n"
        "- រឿងមាលាដួងចិត្ត (នូ ហាច៖ ទីឃាវុធ, ចន្ទមណី — ស្នេហាជាតិ មនោសញ្ចេតនា និងប្រវត្តិសាស្ត្រ)\n"
        "- រឿងព្រះអាទិត្យថ្មីរះលើផែនដីចាស់ (សួន សុរិន្ទ៖ សម, នាងសយ — ការតស៊ូជីវភាព និងតថភាពសង្គម)\n"
        "- រឿងគូលីកំណែន (អ៊ឹម ថុក៖ លឹម, នាងហ៊ង) និងរឿងថៅកែចិត្តចោរ។"
    ),
    "12": (
        "កម្មវិធីសិក្សាអក្សរសិល្ប៍ខ្មែរ ថ្នាក់ទី១២ (ត្រៀមប្រឡងសញ្ញាបត្រមធ្យមសិក្សាទុតិយភូមិ - បាក់ឌុប)៖\n"
        "- រឿងផ្កាស្រពោន (នូ ហាច៖ ប៊ុនធឿន, វិធាវី, យាយនួន — សោកនាដកម្មប្រពៃណីនំមិនធំជាងនាឡិ និងគុណធម៌កូនកត្តញ្ញូ)\n"
        "- រឿងគ្រូបង្រៀនស្រុកស្រែ (អ៊ឹម ថុក៖ គ្រូហែម — ឧត្តមគតិគ្រូបង្រៀន ការលះបង់ដើម្បីកូនសិស្សជនបទ)\n"
        "- រឿងភូមិតិរច្ឆាន (ឌឿក អំ និង ឌឹក គាម៖ តស៊ូប្រឆាំងអាណានិគមបារាំង ១៩២៥ ឃុំក្រាំងលាវ ខេត្តកំពង់ឆ្នាំង)\n"
        "- រឿងតេជោយ៉ត (ទី ជីហួត៖ តេជោយ៉ត, ជំទាវស្រែន្យ — ភាពឈ្លាសវៃ សេចក្ដីក្លាហាន និងស្នេហាជាតិមាតុភូមិ)\n"
        "- រឿងស៊ឹមអ្នកបរឡាន (អ៊ឹម ថុក) និងប្រលោមលោកតថនិយមផ្សេងទៀត។"
    ),
}


class EssayPreferenceStore:
    """In-memory per-user selection store for /essay Interactive Keyboard grade & essay type."""

    def __init__(self):
        self._prefs: Dict[str, Dict[str, str]] = {}

    def get(self, chat_id: int) -> Dict[str, str]:
        return dict(self._prefs.get(str(chat_id), {"grade": "12", "essay_type": "explain"}))

    def set_grade(self, chat_id: int, grade: str) -> Dict[str, str]:
        g = grade if grade in VALID_GRADES else "12"
        cur = self.get(chat_id)
        cur["grade"] = g
        self._prefs[str(chat_id)] = cur
        return cur

    def set_type(self, chat_id: int, essay_type: str) -> Dict[str, str]:
        et = essay_type if essay_type in VALID_ESSAY_TYPES else "explain"
        cur = self.get(chat_id)
        cur["essay_type"] = et
        self._prefs[str(chat_id)] = cur
        return cur


def infer_essay_type_and_grade(text: str, default_type: str = "explain", default_grade: str = "12") -> Tuple[str, str]:
    """Extracts MoEYS essay type (explain/discuss/compare) and high-school grade (10/11/12) from Khmer/English text."""
    raw = (text or "").strip()

    essay_type = default_type if default_type in VALID_ESSAY_TYPES else "explain"
    if re.search(r'(?:ប្រៀបធៀប|\bcompare\b|\bcomparative\b)', raw, re.IGNORECASE):
        essay_type = "compare"
    elif re.search(r'(?:ពិភាក្សា|ត្រឹមត្រូវដែរឬទេ|មតិស្រប.*មតិផ្ទុយ|\bdiscuss\b|\bargumentative\b)', raw, re.IGNORECASE):
        essay_type = "discuss"
    elif re.search(r'(?:ពន្យល់|\bexplain\b|\bexpository\b)', raw, re.IGNORECASE):
        essay_type = "explain"

    grade = default_grade if default_grade in VALID_GRADES else "12"
    m_grade = re.search(r'(?:ថ្នាក់ទី\s*|grade\s*)(10|11|12|១០|១១|១២)', raw, re.IGNORECASE)
    if m_grade:
        kh_map = {"១០": "10", "១១": "11", "១២": "12"}
        g_raw = m_grade.group(1)
        grade = kh_map.get(g_raw, g_raw)

    return essay_type, grade


def parse_essay_intent(text: str, pref: Optional[Dict[str, str]] = None) -> Optional[Dict[str, str]]:
    """
    Detects `/essay ...` commands or explicit natural Khmer essay requests.
    Returns `{"topic": str, "essay_type": str, "grade": str}` or None.
    """
    if not text:
        return None
    raw = text.strip()
    p = pref or {}
    def_type = p.get("essay_type") or "explain"
    def_grade = p.get("grade") or "12"

    m_cmd = re.match(r'^/essay(?:@\w+)?(?:\s+(.*))?$', raw, re.IGNORECASE | re.DOTALL)
    if m_cmd:
        arg = (m_cmd.group(1) or "").strip()
        et, gr = infer_essay_type_and_grade(arg or raw, default_type=def_type, default_grade=def_grade)
        return {"topic": arg, "essay_type": et, "grade": gr}

    # Natural essay request in Khmer/English
    if re.search(
        r'(?:តែងសេចក្តី|តែងសេចក្ដី|គម្រោងតែងសេចក្ដី|គម្រោងតែងសេចក្តី|សំណេរតែងសេចក្ដី|សំណេរតែងសេចក្តី)',
        raw,
        re.IGNORECASE,
    ):
        et, gr = infer_essay_type_and_grade(raw, default_type=def_type, default_grade=def_grade)
        return {"topic": raw, "essay_type": et, "grade": gr}

    return None


def is_essay_output(text: str) -> bool:
    """Returns True when output looks like a structured Khmer essay (should stream/chunk as text, not KaTeX PNG)."""
    if not text:
        return False
    has_markers = any(
        m in text
        for m in ("សេចក្ដីផ្ដើម", "សេចក្តីផ្តើម", "តួសេចក្ដី", "តួសេចក្តី", "សេចក្ដីបញ្ចប់", "សេចក្តីបញ្ចប់", "គម្រោងតែង")
    )
    return has_markers and ("\\frac" not in text and "$$" not in text)


def build_essay_prompt(
    topic: str,
    essay_type: str = "explain",
    grade: str = "12"
) -> str:
    """
    Builds a rich, curriculum-aligned Khmer literature essay prompt containing exact
    MoEYS outlines and authentic Khmer literary references directly from memory.
    """
    et = essay_type if essay_type in VALID_ESSAY_TYPES else "explain"
    gr = grade if grade in VALID_GRADES else "12"

    structure = KHMER_ESSAY_STRUCTURES[et]
    corpus = GRADE_LITERATURE_CORPUS[gr]
    title_km = ESSAY_TYPE_KHMER_TITLES[et]
    clean_topic = (topic or "").strip()

    return (
        f"សូមសរសេរ «{title_km}» កម្រិតអក្សរសាស្ត្រខ្មែរ **ថ្នាក់ទី{gr}** តាមកម្មវិធីសិក្សាផ្លូវការរបស់ក្រសួងអប់រំ យុវជន និងកីឡា។\n\n"
        f"📌 **ប្រធានបទ / សំណើរបស់សិស្ស៖**\n{clean_topic}\n\n"
        f"📐 **ទម្រង់គម្រោងតែងស្តង់ដារដែលត្រូវគោរពតាម ១០០%៖**\n{structure}\n\n"
        f"📚 **ឃ្លាំងឧទាហរណ៍អក្សរសិល្ប៍ខ្មែរពិតប្រាកដសម្រាប់ថ្នាក់ទី{gr} (សូមជ្រើសរើសស្នាដៃ តួអង្គ និងហេតុការណ៍ពិតដែលពាក់ព័ន្ធផ្ទាល់នឹងប្រធានមកដកស្រង់ពន្យល់ឱ្យចំៗ)៖**\n{corpus}\n\n"
        "✍️ **លក្ខខណ្ឌដាច់ខាតនៃចម្លើយ៖**\n"
        "១. បង្ហាញ **ផ្នែកទី ១៖ គម្រោងតែងសេចក្ដីលម្អិត** ជាមុនសិនឱ្យមានរបៀបរៀបរយ។\n"
        "២. បន្ទាប់មកសរសេរ **ផ្នែកទី ២៖ សំណេរតែងសេចក្ដីពេញលេញ** ឱ្យបានក្បោះក្បាយ ស៊ីជម្រៅ ភាសាអក្សរសាស្ត្រខ្មែរភ្លឺថ្លា ត្រឹមត្រូវតាមអក្ខរាវិរុទ្ធ (មិនកាត់ខ្លី ឬសរសេរត្រឹមចំណុចសង្ខេបឡើយ)។\n"
        "៣. រាល់ឧទាហរណ៍ពីស្នាដៃអក្សរសិល្ប៍ខ្មែរត្រូវបញ្ជាក់ឈ្មោះរឿង ឈ្មោះអ្នកនិពន្ធ និងឈ្មោះតួអង្គពិតប្រាកដឱ្យត្រូវតាមអក្សរសិល្ប៍ជាតិ ១០០%។\n"
        "៤. ហាមដាច់ខាតកុំប្រើអក្សរថៃ ឬសញ្ញាគណិតវិទ្យា LaTeX ($/\\frac) ក្នុងតែងសេចក្ដី។"
    )

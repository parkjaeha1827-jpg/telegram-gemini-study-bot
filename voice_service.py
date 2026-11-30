"""
Voice Service for Telegram Bot
Handles Language Detection, Text-to-Speech (TTS) via edge-tts, and audio sanitization.
Features:
- Auto language detection: Khmer, English, Chinese, Japanese, and multilingual fallback.
- Microsoft Edge TTS integration: Natural neural voices (km-KH-SreymomNeural, en-US-AvaNeural, etc.).
- Audio sanitization: Strips Markdown symbols (*, #, `) and emojis so TTS never reads symbol names.
"""

import re
import asyncio
from typing import Optional, Tuple
import edge_tts

# Female neural voices (used when speaker_gender == "male" -> opposite gender)
FEMALE_VOICE_MAP = {
    "km": "km-KH-SreymomNeural",      # Khmer Female
    "en": "en-US-AvaNeural",           # English Female
    "zh": "zh-CN-XiaoxiaoNeural",      # Chinese Female
    "ja": "ja-JP-NanamiNeural",        # Japanese Female
    "ko": "ko-KR-SunHiNeural",         # Korean Female
    "th": "th-TH-PremwadeeNeural",     # Thai Female
    "vi": "vi-VN-HoaiMyNeural",        # Vietnamese Female
    "fr": "fr-FR-DeniseNeural",        # French Female
    "es": "es-ES-ElviraNeural",        # Spanish Female
    "de": "de-DE-KatjaNeural",         # German Female
    "ru": "ru-RU-SvetlanaNeural",      # Russian Female
    "id": "id-ID-GadisNeural",         # Indonesian Female
    "ms": "ms-MY-YasminNeural",        # Malay Female
    "lo": "lo-LA-KeomanyNeural",       # Lao Female
    "my": "my-MM-NilarNeural",         # Burmese Female
    "hi": "hi-IN-SwaraNeural",         # Hindi Female
    "ar": "ar-SA-ZariyahNeural",       # Arabic Female
    "pt": "pt-BR-FranciscaNeural",     # Portuguese Female
    "it": "it-IT-ElsaNeural",          # Italian Female
}

# Male neural voices (used when speaker_gender == "female" -> opposite gender)
MALE_VOICE_MAP = {
    "km": "km-KH-PisethNeural",        # Khmer Male
    "en": "en-US-AndrewNeural",        # English Male
    "zh": "zh-CN-YunxiNeural",         # Chinese Male
    "ja": "ja-JP-KeitaNeural",         # Japanese Male
    "ko": "ko-KR-InJoonNeural",        # Korean Male
    "th": "th-TH-NiwatNeural",         # Thai Male
    "vi": "vi-VN-NamMinhNeural",       # Vietnamese Male
    "fr": "fr-FR-HenriNeural",         # French Male
    "es": "es-ES-AlvaroNeural",        # Spanish Male
    "de": "de-DE-ConradNeural",        # German Male
    "ru": "ru-RU-DmitryNeural",        # Russian Male
    "id": "id-ID-ArdiNeural",          # Indonesian Male
    "ms": "ms-MY-OsmanNeural",         # Malay Male
    "lo": "lo-LA-ChanthavongNeural",   # Lao Male
    "my": "my-MM-ThihaNeural",         # Burmese Male
    "hi": "hi-IN-MadhurNeural",        # Hindi Male
    "ar": "ar-SA-HamedNeural",         # Arabic Male
    "pt": "pt-BR-AntonioNeural",       # Portuguese Male
    "it": "it-IT-DiegoNeural",         # Italian Male
}

# Backward-compatible default voice map
VOICE_MAP = dict(FEMALE_VOICE_MAP)

# Cache for dynamically discovered Edge TTS voices (for rare ISO 639-1 language codes)
_DYNAMIC_VOICE_CACHE = {}

# Expressive Prosody (rate, pitch) tuned per emotion for Gemini Live realism
EMOTION_PROSODY = {
    "cheerful": ("+5%", "+3Hz"),
    "curious":  ("+5%", "+2Hz"),
    "caring":   ("-5%", "-2Hz"),
    "sassy":    ("+3%", "+2Hz"),
    "angry":    ("+6%", "-2Hz"),
}

LANG_ALIASES = {
    "km": "km", "kh": "km", "khm": "km", "khmer": "km",
    "en": "en", "eng": "en", "english": "en",
    "zh": "zh", "cn": "zh", "zho": "zh", "chi": "zh", "chinese": "zh", "mandarin": "zh",
    "ja": "ja", "jp": "ja", "jpn": "ja", "japanese": "ja",
    "ko": "ko", "kr": "ko", "kor": "ko", "korean": "ko",
    "th": "th", "tha": "th", "thai": "th",
    "vi": "vi", "vn": "vi", "vie": "vi", "vietnamese": "vi",
    "fr": "fr", "fra": "fr", "fre": "fr", "french": "fr",
    "es": "es", "spa": "es", "spanish": "es",
    "de": "de", "deu": "de", "ger": "de", "german": "de",
    "ru": "ru", "rus": "ru", "russian": "ru",
    "id": "id", "ind": "id", "indonesian": "id",
    "ms": "ms", "msa": "ms", "may": "ms", "malay": "ms",
    "lo": "lo", "lao": "lo",
    "my": "my", "mya": "my", "bur": "my", "burmese": "my",
    "hi": "hi", "hin": "hi", "hindi": "hi",
    "ar": "ar", "ara": "ar", "arabic": "ar",
    "pt": "pt", "por": "pt", "portuguese": "pt",
    "it": "it", "ita": "it", "italian": "it",
}


def normalize_lang_code(language: Optional[str], fallback_text: str = "") -> str:
    """Normalizes ISO 639-1 / BCP-47 language tag ('km', 'en', 'zh', 'ja', 'ko', 'th', 'vi', 'fr', etc.)."""
    if language:
        code = str(language).strip().lower().split("-")[0].split("_")[0]
        if code in LANG_ALIASES:
            return LANG_ALIASES[code]
        if len(code) == 2 and code.isalpha():
            return code
    return detect_language(fallback_text) if fallback_text else "km"


async def _find_dynamic_edge_voice_async(lang_code: str, ai_gender: str) -> Optional[str]:
    """
    Searches Microsoft Edge TTS voice list dynamically for a Neural voice matching
    `lang_code` and `ai_gender` ('Female' or 'Male') when `lang_code` is not in the static table.
    """
    cache_key = f"{lang_code}:{ai_gender}"
    if cache_key in _DYNAMIC_VOICE_CACHE:
        return _DYNAMIC_VOICE_CACHE[cache_key]
    try:
        voices = await edge_tts.list_voices()
        prefix = f"{lang_code.lower()}-"
        matching_lang = [
            v for v in voices
            if str(v.get("Locale") or "").lower().startswith(prefix)
            or str(v.get("ShortName") or "").lower().startswith(prefix)
        ]
        for v in matching_lang:
            if str(v.get("Gender") or "").lower() == ai_gender.lower() and v.get("ShortName"):
                chosen = str(v["ShortName"])
                _DYNAMIC_VOICE_CACHE[cache_key] = chosen
                return chosen
        if matching_lang and matching_lang[0].get("ShortName"):
            chosen = str(matching_lang[0]["ShortName"])
            _DYNAMIC_VOICE_CACHE[cache_key] = chosen
            return chosen
    except Exception as e:
        print(f"[EdgeTTS Dynamic Voice Lookup Warning] {e}")
    return None


def select_opposite_gender_voice(
    speaker_gender: Optional[str] = None,
    language: Optional[str] = None,
    text: str = ""
) -> str:
    """
    Opposite-Gender Edge TTS selector across all supported languages:
    - speaker_gender == "male"   -> AI speaks with FEMALE neural voice
    - speaker_gender == "female" -> AI speaks with MALE neural voice
    Falls back to en-US-AvaNeural / en-US-AndrewNeural for unmapped foreign languages.
    """
    lang = normalize_lang_code(language, fallback_text=text)
    gender = (speaker_gender or "").strip().lower()
    if gender == "female":
        if lang in MALE_VOICE_MAP:
            return MALE_VOICE_MAP[lang]
        return "en-US-AndrewNeural"
    if lang in FEMALE_VOICE_MAP:
        return FEMALE_VOICE_MAP[lang]
    return "en-US-AvaNeural"


def get_emotion_prosody(emotion: Optional[str] = None, text: str = "") -> Tuple[str, str]:
    """
    Computes expressive Edge TTS (rate, pitch) from emotion or narrative/song mode.
    """
    if is_expressive_mode(text):
        return ("-8%", "+0Hz")
    if emotion:
        emo = str(emotion).strip().lower()
        if emo in EMOTION_PROSODY:
            return EMOTION_PROSODY[emo]
    return ("+0%", "+0Hz")


def detect_language(text: str) -> str:
    """
    Detects primary language of text based on Unicode character ranges & diacritics.
    Returns ISO 639-1 code: 'km', 'ko', 'th', 'ja', 'zh', 'vi', 'fr', or 'en'.
    """
    if not text:
        return "km"
    if re.search(r'[\u1780-\u17ff]', text):
        return "km"
    if re.search(r'[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]', text):
        return "ko"
    if re.search(r'[\u0e00-\u0e7f]', text):
        return "th"
    if re.search(r'[\u3040-\u30ff]', text):
        return "ja"
    if re.search(r'[\u4e00-\u9fff]', text):
        return "zh"
    if re.search(
        r'[ăâđêôơưĂÂĐÊÔƠƯảẩẫậắằẳẵặẻểễệỉịỏổỗộớờởỡợủửữựỳỷỹỵ]',
        text
    ):
        return "vi"
    if re.search(r'\b(?:bonjour|merci|comment|je\s+suis|c\'est|pourquoi|avec|vous)\b|[œæç]', text, re.IGNORECASE):
        return "fr"
    return "en"


def clean_text_for_tts(text: str) -> str:
    """
    Comprehensive cleaner for Text-to-Speech (TTS):
    1. Removes HTML tags (<b>, <i>, <code>, etc.).
    2. Removes Markdown formatting (*, #, `, ~).
    3. Removes emojis and decorative icons.
    4. Converts mathematical formulas and symbols (√, ÷, =, ², etc.)
       into natural spoken Khmer / English words so speech sounds human.
    """
    if not text:
        return ""

    lang = detect_language(text)

    # 1. Remove HTML tags
    cleaned = re.sub(r'<[^>]+>', ' ', text)

    # 2. Remove URLs
    cleaned = re.sub(r'https?://\S+', '', cleaned)

    # 3. Handle LaTeX fractions \frac{A}{B} and roots \sqrt{A}
    cleaned = re.sub(r'\\frac\{([^}]+)\}\{([^}]+)\}', r' \1 ចែកនឹង \2 ' if lang == "km" else r' \1 divided by \2 ', cleaned)
    cleaned = re.sub(r'\\sqrt\{([^}]+)\}', r' ឫសការ៉េនៃ \1 ' if lang == "km" else r' square root of \1 ', cleaned)

    # 4. Remove LaTeX wrappers and symbols
    cleaned = cleaned.replace('$$', ' ').replace('$', ' ')
    cleaned = re.sub(r'\\[a-zA-Z]+', ' ', cleaned)

    # 5. Convert Math Symbols to Spoken Words
    if lang == "km":
        math_map = [
            (r'√', ' ឫសការ៉េនៃ '),
            (r'∛', ' ឫសគូបនៃ '),
            (r'÷', ' ចែកនឹង '),
            (r'×', ' គុណនឹង '),
            (r'≠', ' មិនស្មើនឹង '),
            (r'≤', ' តូចជាងឬស្មើ '),
            (r'≥', ' ធំជាងឬស្មើ '),
            (r'±', ' បូកដក '),
            (r'=', ' ស្មើនឹង '),
            (r'²', ' ការ៉េ '),
            (r'³', ' គូប '),
            (r'\^2', ' ការ៉េ '),
            (r'\^3', ' គូប '),
            (r'\+', ' បូក '),
            (r'%', ' ភាគរយ '),
            (r'π', ' ផៃ '),
            (r'∫', ' អាំងតេក្រាលនៃ '),
            (r'\blim\b', ' លីមីត '),
        ]
    else:
        math_map = [
            (r'√', ' square root of '),
            (r'∛', ' cube root of '),
            (r'÷', ' divided by '),
            (r'×', ' times '),
            (r'≠', ' is not equal to '),
            (r'≤', ' is less than or equal to '),
            (r'≥', ' is greater than or equal to '),
            (r'±', ' plus or minus '),
            (r'=', ' equals '),
            (r'²', ' squared '),
            (r'³', ' cubed '),
            (r'\^2', ' squared '),
            (r'\^3', ' cubed '),
            (r'\+', ' plus '),
            (r'%', ' percent '),
            (r'π', ' pi '),
            (r'∫', ' integral of '),
            (r'\blim\b', ' limit of '),
        ]

    for pat, spoken in math_map:
        cleaned = re.sub(pat, spoken, cleaned)

    # 6. Remove Markdown formatting (*, _, #, `, ~)
    cleaned = re.sub(r'[*_#`~]', '', cleaned)

    # 7. Remove musical symbols and notes
    cleaned = re.sub(r'[🎶🎵🎤🎼🎻🎸🎹🎺🥁]', '', cleaned)

    # 8. Remove Emojis and decorative symbols
    emoji_pattern = re.compile(
        "[\U00010000-\U0010ffff]|"
        "[\uD800-\uDBFF][\uDC00-\uDFFF]|"
        "[\u2600-\u27BF]|[\u2300-\u23FF]|[\u2B50-\u2B55]|[\u203C-\u2049]|[\u25AA-\u25FE]",
        flags=re.UNICODE
    )
    cleaned = emoji_pattern.sub('', cleaned)

    # 9. Clean redundant hyphens, slashes, or symbols that sound weird when read aloud
    cleaned = re.sub(r'[-–—]{2,}', ' ', cleaned)
    cleaned = re.sub(r'[\r\n\t]+', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()

    return cleaned


def is_expressive_mode(text: str) -> bool:
    """
    Detects if the text is a poem, story, song, or expressive narrative
    that should be spoken at a slightly slower, melodious tempo (-8%).
    """
    if not text:
        return False
    expressive_keywords = [
        "កំណាព្យ", "បទពាក្យ", "កាកគតិ", "ពំនោល", "បថ្យាវត្ត", "ព្រហ្មគីតិ",
        "រឿងព្រេង", "និទាន", "កាលពីព្រេងនាយ", "តំណាលថា", "រឿងខ្មោច",
        "ច្រៀង", "ទំនុកច្រៀង", "ចង្វាក់", "កន្ទ្រឹម", "រ៉េប", "ចម្រៀង",
        "🎶", "🎵", "🎤", "🎼", "🎻", "🎸"
    ]
    for kw in expressive_keywords:
        if kw in text:
            return True
    return False


def sanitize_text_for_tts(text: str) -> str:
    """Wrapper ensuring backward compatibility with previous calls."""
    return clean_text_for_tts(text)


async def text_to_speech_async(
    text: str,
    voice: Optional[str] = None,
    rate: Optional[str] = None,
    pitch: Optional[str] = None,
    speaker_gender: Optional[str] = None,
    language: Optional[str] = None,
    emotion: Optional[str] = None
) -> Optional[bytes]:
    """
    Generates natural spoken audio bytes in memory (zero disk writes) using Microsoft Edge TTS.
    Supports:
    - Opposite-gender voice selection (male speaker -> female AI voice; female speaker -> male AI voice)
    - Expressive prosody (rate & pitch dynamically tuned by emotion or poetry/song mode)
    """
    # Compute expressive rate/pitch before stripping musical notes and keywords
    auto_rate, auto_pitch = get_emotion_prosody(emotion=emotion, text=text)
    final_rate = rate if rate is not None else auto_rate
    final_pitch = pitch if pitch is not None else auto_pitch

    clean_text = sanitize_text_for_tts(text)
    if not clean_text:
        return None

    if not voice:
        lang_norm = normalize_lang_code(language, fallback_text=clean_text)
        ai_gender = "Male" if (speaker_gender or "").strip().lower() == "female" else "Female"
        if lang_norm not in FEMALE_VOICE_MAP and lang_norm not in MALE_VOICE_MAP:
            dyn_voice = await _find_dynamic_edge_voice_async(lang_norm, ai_gender)
            if dyn_voice:
                voice = dyn_voice
        if not voice:
            voice = select_opposite_gender_voice(
                speaker_gender=speaker_gender,
                language=language,
                text=clean_text
            )

    # Deduplicated fallback voice chain preserving opposite gender
    fallback_en = "en-US-AndrewNeural" if (speaker_gender or "").lower() == "female" else "en-US-AvaNeural"
    fallback_km = "km-KH-PisethNeural" if (speaker_gender or "").lower() == "female" else "km-KH-SreymomNeural"
    candidates = list(dict.fromkeys([voice, fallback_en, fallback_km]))

    for target_voice in candidates:
        try:
            kwargs = {"rate": final_rate}
            if final_pitch and final_pitch != "+0Hz":
                kwargs["pitch"] = final_pitch
            communicate = edge_tts.Communicate(clean_text, target_voice, **kwargs)
            audio_data = b""
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    audio_data += chunk["data"]
            if audio_data:
                return audio_data
        except Exception as e:
            print(f"[EdgeTTS Warning] Voice {target_voice} failed: {e}")
            continue

    return None


def text_to_speech(
    text: str,
    voice: Optional[str] = None,
    rate: Optional[str] = None,
    pitch: Optional[str] = None,
    speaker_gender: Optional[str] = None,
    language: Optional[str] = None,
    emotion: Optional[str] = None
) -> Optional[bytes]:
    """Synchronous wrapper for text_to_speech_async."""
    try:
        return asyncio.run(
            text_to_speech_async(
                text,
                voice=voice,
                rate=rate,
                pitch=pitch,
                speaker_gender=speaker_gender,
                language=language,
                emotion=emotion
            )
        )
    except Exception as e:
        print(f"[EdgeTTS Error] {e}")
        return None

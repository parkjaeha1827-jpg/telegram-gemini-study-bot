"""
khmer_tts_normalizer.py - Pure-Python (<1ms) Cambodian Khmer TTS Text Normalizer.

Converts Khmer digits (០-៩) and Arabic digits (0-9) — including comma-separated
thousands (១៨១,០៣៥), decimals (3.14, 3.1415), negative numbers (-5), phone numbers
(012 345 678), ranges (១-២), currencies ($100, 4000៛), units (km², km, %, °C), and
common abbreviations (គ.ស., ព.ស., ឧ., ។ល។) — into natural spoken Cambodian Khmer words
for Edge-TTS / gTTS while leaving on-screen subtitles untouched.
"""

import re

_KHMER_TO_ASCII_DIGITS = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")

_KHMER_DIGITS = (
    "សូន្យ",
    "មួយ",
    "ពីរ",
    "បី",
    "បួន",
    "ប្រាំ",
    "ប្រាំមួយ",
    "ប្រាំពីរ",
    "ប្រាំបី",
    "ប្រាំបួន",
)

_KHMER_TENS = {
    1: "ដប់",
    2: "ម្ភៃ",
    3: "សាមសិប",
    4: "សែសិប",
    5: "ហាសិប",
    6: "ហុកសិប",
    7: "ចិតសិប",
    8: "ប៉ែតសិប",
    9: "កៅសិប",
}

_PHONE_RE = re.compile(
    r"(?<![0-9\u17e0-\u17e9.,-])"
    r"(?:0|០)(?:[ \t-]?(?:[0-9\u17e0-\u17e9])){7,9}"
    r"(?![0-9\u17e0-\u17e9.,])"
)

_PREFIX_DOLLAR_RE = re.compile(
    r"(?:(?<!\w)USD\s*|\$)\s*"
    r"(-?\s*[0-9\u17e0-\u17e9]{1,3}(?:,[0-9\u17e0-\u17e9]{3})+|-?\s*[0-9\u17e0-\u17e9]+)"
    r"(?:\.([0-9\u17e0-\u17e9]+))?"
    r"(?![0-9\u17e0-\u17e9])",
    re.IGNORECASE,
)

_SUFFIX_DOLLAR_RE = re.compile(
    r"((?<![0-9\u17e0-\u17e9A-Za-z])-\s*)?"
    r"([0-9\u17e0-\u17e9]{1,3}(?:,[0-9\u17e0-\u17e9]{3})+|[0-9\u17e0-\u17e9]+)"
    r"(?:\.([0-9\u17e0-\u17e9]+))?"
    r"\s*(?:\$|USD\b)",
    re.IGNORECASE,
)

_RANGE_RE = re.compile(
    r"(?<![0-9\u17e0-\u17e9A-Za-z])"
    r"([0-9\u17e0-\u17e9]{1,3}(?:,[0-9\u17e0-\u17e9]{3})+|[0-9\u17e0-\u17e9]+)"
    r"(?:\.([0-9\u17e0-\u17e9]+))?"
    r"\s*[–\-]\s*"
    r"([0-9\u17e0-\u17e9]{1,3}(?:,[0-9\u17e0-\u17e9]{3})+|[0-9\u17e0-\u17e9]+)"
    r"(?:\.([0-9\u17e0-\u17e9]+))?"
    r"(?![0-9\u17e0-\u17e9A-Za-z])"
)

_NUMBER_RE = re.compile(
    r"(?:(?<![0-9\u17e0-\u17e9A-Za-z])(-)\s*)?"
    r"(?<![A-Za-z])"
    r"([0-9\u17e0-\u17e9]{1,3}(?:,[0-9\u17e0-\u17e9]{3})+|[0-9\u17e0-\u17e9]+)"
    r"(?:\.([0-9\u17e0-\u17e9]+))?"
)


def integer_to_khmer_words(n: int) -> str:
    """Converts a non-negative or negative integer into standard Cambodian Khmer words."""
    if n < 0:
        return "ដក" + integer_to_khmer_words(-n)
    if n < 10:
        return _KHMER_DIGITS[n]
    if n < 100:
        tens, rem = divmod(n, 10)
        return _KHMER_TENS[tens] + (_KHMER_DIGITS[rem] if rem else "")
    if n < 1000:
        hundreds, rem = divmod(n, 100)
        return _KHMER_DIGITS[hundreds] + "រយ" + (integer_to_khmer_words(rem) if rem else "")
    if n < 10000:
        thousands, rem = divmod(n, 1000)
        return _KHMER_DIGITS[thousands] + "ពាន់" + (integer_to_khmer_words(rem) if rem else "")
    if n < 100000:
        ten_thousands, rem = divmod(n, 10000)
        return _KHMER_DIGITS[ten_thousands] + "ម៉ឺន" + (integer_to_khmer_words(rem) if rem else "")
    if n < 1000000:
        hundred_thousands, rem = divmod(n, 100000)
        return _KHMER_DIGITS[hundred_thousands] + "សែន" + (integer_to_khmer_words(rem) if rem else "")
    if n < 1000000000:
        millions, rem = divmod(n, 1000000)
        return integer_to_khmer_words(millions) + "លាន" + (integer_to_khmer_words(rem) if rem else "")
    if n < 1000000000000:
        billions, rem = divmod(n, 1000000000)
        return integer_to_khmer_words(billions) + "ពាន់លាន" + (integer_to_khmer_words(rem) if rem else "")
    return " ".join(_KHMER_DIGITS[int(ch)] for ch in str(n))


def _number_parts_to_khmer(neg: bool, int_raw: str, frac_raw: str = "") -> str:
    int_ascii = (int_raw or "0").translate(_KHMER_TO_ASCII_DIGITS).replace(",", "")
    if not int_ascii.isdigit():
        return int_raw
    words = integer_to_khmer_words(int(int_ascii))
    if frac_raw:
        frac_ascii = frac_raw.translate(_KHMER_TO_ASCII_DIGITS)
        if frac_ascii.isdigit():
            if len(frac_ascii) <= 2 and not (len(frac_ascii) == 2 and frac_ascii.startswith("0")):
                frac_words = integer_to_khmer_words(int(frac_ascii))
            else:
                frac_words = "".join(_KHMER_DIGITS[int(ch)] for ch in frac_ascii)
            words = f"{words}ក្បៀស{frac_words}"
    return ("ដក" + words) if neg else words


def normalize_khmer_for_tts(text: str) -> str:
    """
    Normalizes Khmer text for Cambodian neural TTS (`km-KH-SreymomNeural` / `km-KH-PisethNeural`):
    - Converts Khmer & Arabic numerals, comma thousands, decimals, negatives & phone numbers
    - Converts units, symbols & common Khmer abbreviations (`km²`, `%`, `$`, `៛`, `°C`, `គ.ស.`, etc.)
    - Strips Markdown formatting and collapses excess spaces.
    """
    if not text:
        return ""

    s = str(text)
    s = re.sub(r"```[\s\S]*?```", " ", s)
    s = re.sub(r"(?m)^[ \t]*#{1,6}\s+", "", s)
    s = s.replace("**", "").replace("*", "").replace("#", "").replace("`", "")

    # Expand Khmer abbreviations before numeric/punctuation cleanup
    s = re.sub(r"គ\.ស\.", "គ្រិស្តសករាជ ", s)
    s = re.sub(r"ព\.ស\.", "ពុទ្ធសករាជ ", s)
    s = re.sub(r"(?:(?<=^)|(?<=[\s(\"'«]))ឧ\.", "ឧទាហរណ៍ ", s)
    s = s.replace("។ល។", " ជាដើម")

    # Phone numbers starting with 0 / ០ (8-10 digits) -> digit by digit
    def _phone_repl(m: re.Match) -> str:
        digits = re.sub(r"[^0-9]", "", m.group(0).translate(_KHMER_TO_ASCII_DIGITS))
        if 8 <= len(digits) <= 10 and digits.startswith("0"):
            return " ".join(_KHMER_DIGITS[int(d)] for d in digits)
        return m.group(0)

    s = _PHONE_RE.sub(_phone_repl, s)

    # Prefix & suffix currency amounts ($100, USD 50, 100$, 4000៛)
    def _prefix_dollar_repl(m: re.Match) -> str:
        int_s = (m.group(1) or "").strip()
        neg = int_s.startswith("-")
        if neg:
            int_s = int_s[1:].strip()
        return _number_parts_to_khmer(neg, int_s, m.group(2) or "") + " ដុល្លារ"

    def _suffix_dollar_repl(m: re.Match) -> str:
        neg = bool(m.group(1))
        return _number_parts_to_khmer(neg, m.group(2) or "", m.group(3) or "") + " ដុល្លារ"

    s = _PREFIX_DOLLAR_RE.sub(_prefix_dollar_repl, s)
    s = _SUFFIX_DOLLAR_RE.sub(_suffix_dollar_repl, s)
    s = re.sub(r"\$", " ដុល្លារ ", s)
    s = re.sub(r"(?<![A-Za-z])USD(?![A-Za-z])", " ដុល្លារ ", s)
    s = re.sub(r"៛", " រៀល ", s)

    # Units & symbols (match km² before km)
    s = re.sub(r"(?:km²|km2|គ\.ម²)", " គីឡូម៉ែត្រក្រឡា ", s, flags=re.IGNORECASE)
    s = re.sub(r"(?<![A-Za-z])km(?![A-Za-z0-9²])", " គីឡូម៉ែត្រ ", s, flags=re.IGNORECASE)
    s = re.sub(r"(?:°\s*[Cc]|℃)", " អង្សាសេ ", s)
    s = re.sub(r"%", " ភាគរយ ", s)

    # Numeric ranges (e.g. ១-២, 2025-2026) -> X ដល់ Y so hyphens aren't read as minus signs
    def _range_repl(m: re.Match) -> str:
        left = _number_parts_to_khmer(False, m.group(1) or "", m.group(2) or "")
        right = _number_parts_to_khmer(False, m.group(3) or "", m.group(4) or "")
        return f"{left} ដល់ {right}"

    s = _RANGE_RE.sub(_range_repl, s)

    # Remaining numbers (negatives, comma-thousands, decimals, integers)
    def _num_repl(m: re.Match) -> str:
        neg = bool(m.group(1))
        return _number_parts_to_khmer(neg, m.group(2) or "", m.group(3) or "")

    s = _NUMBER_RE.sub(_num_repl, s)

    # Clean stray punctuation spacing
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\s+([។!?])", r"\1", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()

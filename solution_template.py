"""
solution_template.py - Unified All-Subject Khmer/KaTeX Solution Card Renderer
===========================================================================
Renders BOTH single exercises AND multi-problem exam sheets (e.g. Grade 9 Math
`I`–`VII` including duplicate `VII` sections!) across ALL subjects (Math, Physics,
Chemistry, Biology, Khmer, English, Social Studies, IT) in one consistent traditional
Cambodian study-card layout matching the reference sample:
  - Warm parchment background (`#F8F4EA`), portrait layout (`max-width: 860px`)
  - Double-bordered header banner with symmetrical inline SVG Khmer kbach motifs
  - Mini Table-of-Contents jump links when a card has multiple problems
  - Rounded question box (`លំហាត់៖` + section badge + problem text + KaTeX equations)
  - Overlapping left-aligned pill tab (`ដំណោះស្រាយ (Solution)`) over square graph-paper grid
  - Bullet steps (`•`) with right-aligned equation numbers `(1)`, `(2)` via CSS flex
  - Centered double-bordered conclusion box (`ដូចនេះ៖` + answer + `(ពិត)`)

Vercel-Safe Multi-Problem Batch Continuation:
  - For short sheets (1–5 problems): solves completely in 1 Gemini call.
  - For long exam sheets (> 5–6 sub-problems): solves first batch cleanly, stores ONLY
    Telegram `file_id` + `remaining_sections` (ZERO image bytes!) in Upstash Redis/KV
    (TTL `3600s`), and shows inline button `➡️ ដោះស្រាយផ្នែកបន្ទាប់` (`solve_next:<job_id>`).
  - Enforces `access_control.py` strictly on both `/solve_card` and `solve_next:`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html as _html
import json
import os
import re
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import uuid
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple


DEFAULT_VERCEL_HOST = os.environ.get(
    "VERCEL_APP_URL",
    "https://telegram-gemini-study-bot-w6jg.vercel.app",
).rstrip("/")
SOLUTION_TTL_SEC = 86400
SOLVE_JOB_TTL_SEC = 3600
_MAX_STORE_ITEMS_RAM = 80
_RAM_LOCK = threading.Lock()
_RAM_STORE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_JOB_RAM_STORE: Dict[str, Tuple[float, Dict[str, Any]]] = {}

BOT_CAPABILITIES: List[Dict[str, Any]] = [
    {
        "command": "/solve_card",
        "aliases": ["/card", "/solve"],
        "category": "study",
        "menu_desc": "ដោះស្រាយលំហាត់គ្រប់មុខវិជ្ជា (ទោល & វិញ្ញាសា) ជាកាតក្រឡាការ៉ូខ្មែរ/KaTeX",
        "title": "កាតដំណោះស្រាយលំហាត់គ្រប់មុខវិជ្ជា",
        "usage": "/solve_card [ផ្នែក ឬ លំហាត់] ឬផ្ញើរូបភាពវិញ្ញាសាជាមួយ Caption /solve_card [IV]",
    }
]

_ID_RE = re.compile(r"^[a-f0-9]{10,32}$")
_TAG_TOKEN_RE = re.compile(r"<(/?)([a-zA-Z0-9]+)(?:\s[^>]*)?>")
_SECTION_FILTER_RE = re.compile(
    r"^(?:[IVXivx]+(?:\s*\([^)]+\))?(?:\.[ក-អ\d]+)?|\d+\s*[-–]\s*\d+|\d+)$"
)


# ---------------------------------------------------------------------------
# Feature Flag, Text Normalization & Safe HTML Chunking
# ---------------------------------------------------------------------------

def is_unified_solution_enabled() -> bool:
    """Returns True unless `UNIFIED_SOLUTION_TEMPLATE` is explicitly disabled."""
    raw = os.environ.get("UNIFIED_SOLUTION_TEMPLATE")
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val if val is not None else "")).strip()


def _escape_text_keep_math_delims(raw: str) -> str:
    """Escapes HTML special chars while keeping LaTeX delimiters for KaTeX auto-render."""
    s = _nfc(raw)
    if not s:
        return ""
    return _html.escape(s, quote=True)


def _strip_math_delims(expr: str) -> str:
    s = _nfc(expr)
    for l_d, r_d in (("$$", "$$"), ("\\[", "\\]"), ("\\(", "\\)"), ("$", "$")):
        if s.startswith(l_d) and s.endswith(r_d) and len(s) >= len(l_d) + len(r_d):
            return s[len(l_d):len(s) - len(r_d)].strip()
    return s


def _safe_err_html(exc: Any, max_len: int = 180) -> str:
    """HTML-escapes error messages so underscores `_` and `<>&` never corrupt Telegram messages."""
    txt = str(exc or "")[:max_len]
    return f"<code>{_html.escape(txt, quote=False)}</code>"


def _find_matching_brace(s: str, open_idx: int) -> int:
    """Returns index of matching `}` for `{` at `open_idx`, or -1."""
    if open_idx < 0 or open_idx >= len(s) or s[open_idx] != "{":
        return -1
    depth = 0
    for i in range(open_idx, len(s)):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def latex_to_readable_unicode(raw_text: str) -> str:
    """
    Converts raw LaTeX expressions into clean readable Unicode math for Telegram chat text
    and fpdf2 fallback text (HTML/KaTeX cards keep raw LaTeX untouched!).
    Handles nested `\\frac{a}{b}`, nested `\\sqrt{2+\\sqrt{3}}`, `\\text{...}`, superscripts,
    and common math symbols cleanly.
    """
    s = _nfc(raw_text)
    if not s:
        return ""
    # Strip math delimiters
    s = s.replace("$$", "").replace("\\[", "").replace("\\]", "").replace("\\(", "").replace("\\)", "")
    s = s.replace("$", "")

    # Unwrap \text{...}, \mathrm{...}, \textbf{...}, \mathbf{...}
    for cmd in ("\\text", "\\mathrm", "\\textbf", "\\mathbf", "\\textit", "\\operatorname"):
        while True:
            idx = s.find(cmd + "{")
            if idx < 0:
                break
            open_b = idx + len(cmd)
            close_b = _find_matching_brace(s, open_b)
            if close_b < 0:
                break
            inner = s[open_b + 1:close_b]
            s = s[:idx] + inner + s[close_b + 1:]

    # Replace \sqrt{...} (innermost/nested safe)
    for _ in range(12):
        idx = s.find("\\sqrt{")
        if idx < 0:
            break
        open_b = idx + 5
        close_b = _find_matching_brace(s, open_b)
        if close_b < 0:
            break
        inner = s[open_b + 1:close_b].strip()
        rep = f"√{inner}" if (len(inner) <= 2 and re.fullmatch(r"[0-9A-Za-z]", inner)) else f"√({inner})"
        s = s[:idx] + rep + s[close_b + 1:]

    # Replace \frac{a}{b} (nested safe)
    for _ in range(16):
        idx = s.find("\\frac{")
        if idx < 0:
            break
        open_a = idx + 5
        close_a = _find_matching_brace(s, open_a)
        if close_a < 0 or close_a + 1 >= len(s) or s[close_a + 1] != "{":
            break
        open_b = close_a + 1
        close_b = _find_matching_brace(s, open_b)
        if close_b < 0:
            break
        num = s[open_a + 1:close_a].strip()
        den = s[open_b + 1:close_b].strip()
        num_s = num if (len(num) <= 3 and re.fullmatch(r"[0-9A-Za-z]+", num)) else f"({num})"
        den_s = den if (len(den) <= 3 and re.fullmatch(r"[0-9A-Za-z]+", den)) else f"({den})"
        s = s[:idx] + f"{num_s}/{den_s}" + s[close_b + 1:]

    # Handle \circ degree notation before generic commands
    s = re.sub(r"\^\s*\{\s*\\circ\s*\}", "°", s)
    s = re.sub(r"\^\s*\\circ", "°", s)
    s = s.replace("\\circ", "°")

    # Superscripts & common symbols
    sym_map = (
        ("\\implies", "⇒"), ("\\Rightarrow", "⇒"), ("\\Longrightarrow", "⇒"),
        ("\\iff", "⇔"), ("\\Leftrightarrow", "⇔"), ("\\Longleftrightarrow", "⇔"),
        ("\\rightarrow", "→"), ("\\to", "→"),
        ("\\neq", "≠"), ("\\ne", "≠"),
        ("\\leq", "≤"), ("\\le", "≤"),
        ("\\geq", "≥"), ("\\ge", "≥"),
        ("\\approx", "≈"), ("\\equiv", "≡"),
        ("\\times", "×"), ("\\div", "÷"), ("\\cdot", "·"), ("\\pm", "±"), ("\\mp", "∓"),
        ("\\angle", "∠"), ("\\triangle", "△"), ("\\perp", "⊥"), ("\\parallel", "∥"),
        ("\\infty", "∞"), ("\\pi", "π"), ("\\alpha", "α"), ("\\beta", "β"),
        ("\\gamma", "γ"), ("\\theta", "θ"), ("\\Delta", "Δ"), ("\\delta", "δ"),
        ("\\in", "∈"), ("\\notin", "∉"), ("\\subset", "⊂"), ("\\cup", "∪"), ("\\cap", "∩"),
        ("\\quad", " "), ("\\qquad", "  "), ("\\,", " "), ("\\;", " "), ("\\!", ""),
        ("\\left", ""), ("\\right", ""), ("\\displaystyle", ""),
    )
    for k, v in sym_map:
        s = s.replace(k, v)

    # Simple superscripts (^2, ^3, ^{2}, ^{3}, ^4, ^5)
    sup_digits = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
    s = re.sub(r"\^\s*\{\s*([2345])\s*\}", lambda m: m.group(1).translate(sup_digits), s)
    s = re.sub(r"\^\s*([23])(?![0-9A-Za-z])", lambda m: m.group(1).translate(sup_digits), s)
    # Clean remaining simple single-brace escapes like \{ or \} or \_
    s = s.replace("\\{", "{").replace("\\}", "}").replace("\\%", "%").replace("\\_", "_")
    s = re.sub(r"[ \t]{2,}", " ", s)
    return _nfc(s)


def _pdf_safe_math_text(raw_text: str) -> str:
    """Replaces the few Unicode math glyphs missing from KhmerOSBattambang.ttf to avoid □□□ boxes."""
    s = latex_to_readable_unicode(raw_text)
    repl = (
        ("⇒", "=>"), ("⇔", "<=>"), ("→", "->"),
        ("∠", "មុំ "), ("△", "ត្រីកោណ "), ("⊥", "កែង"), ("∥", "//"),
        ("α", "alpha"), ("β", "beta"), ("γ", "gamma"), ("θ", "theta"), ("Δ", "Delta"), ("δ", "delta"),
        ("∈", "in"), ("∉", "not in"), ("⊂", "subset"), ("∪", "U"), ("∩", "∩"),
        ("⁴", "^4"), ("⁵", "^5"), ("⁰", "^0"), ("¹", "^1"), ("⁶", "^6"), ("⁷", "^7"), ("⁸", "^8"), ("⁹", "^9"),
    )
    for k, v in repl:
        s = s.replace(k, v)
    return _nfc(s)


def chunk_html_safe(html_text: str, max_len: int = 3800) -> List[str]:
    """
    Splits a Telegram HTML message cleanly on line boundaries without cutting HTML tags
    or leaving `<b>`/`<i>`/`<code>`/`<pre>` unbalanced across chunks.
    """
    src = str(html_text or "")
    if len(src) <= max_len:
        return [src] if src else []

    void_tags = {"br", "hr"}
    lines = src.split("\n")
    chunks: List[str] = []
    cur_lines: List[str] = []
    cur_len = 0
    open_stack: List[str] = []

    def _update_stack(segment: str, stack: List[str]) -> List[str]:
        st = list(stack)
        for m in _TAG_TOKEN_RE.finditer(segment):
            is_close = bool(m.group(1))
            name = m.group(2).lower()
            if name in void_tags:
                continue
            if not is_close:
                st.append(name)
            else:
                for idx in range(len(st) - 1, -1, -1):
                    if st[idx] == name:
                        st.pop(idx)
                        break
        return st

    def _close_tags(stack: List[str]) -> str:
        return "".join(f"</{t}>" for t in reversed(stack))

    def _reopen_tags(stack: List[str]) -> str:
        return "".join(f"<{t}>" for t in stack)

    for ln in lines:
        # Handle single oversized line safely by slicing outside tags
        pieces = [ln]
        if len(ln) > max_len - 80:
            pieces = []
            step = max(200, max_len - 160)
            i = 0
            while i < len(ln):
                j = min(len(ln), i + step)
                if j < len(ln):
                    # Avoid splitting mid-tag
                    lt = ln.rfind("<", i, j)
                    gt = ln.rfind(">", i, j)
                    if lt > gt:
                        j = lt
                    if j <= i:
                        j = min(len(ln), i + step)
                pieces.append(ln[i:j])
                i = j

        for piece in pieces:
            add_len = len(piece) + (1 if cur_lines else 0)
            close_reserve = len(_close_tags(open_stack))
            if cur_lines and cur_len + add_len + close_reserve > max_len:
                chunks.append("\n".join(cur_lines) + _close_tags(open_stack))
                reopen = _reopen_tags(open_stack)
                cur_lines = [reopen + piece] if reopen else [piece]
                cur_len = len(cur_lines[0])
            else:
                cur_lines.append(piece)
                cur_len += add_len
            open_stack = _update_stack(piece, open_stack)

    if cur_lines:
        chunks.append("\n".join(cur_lines) + _close_tags(open_stack))
    return chunks


def parse_section_filter(extra_args: str) -> Tuple[str, str]:
    """
    Classifies `/solve_card <extra_args>`:
      - `("", "")` -> empty (solve everything)
      - `("filter", "III, IV")` -> user requested specific sections / numeric range (e.g. `IV`, `III, IV`, `1-5`)
      - `("prompt", "<exercise text>")` -> direct exercise text
    """
    s = _nfc(extra_args)
    if not s:
        return "", ""
    parts = [p.strip() for p in re.split(r"[,;/]+", s) if p.strip()]
    if parts and len(s) <= 48 and all(_SECTION_FILTER_RE.match(p) for p in parts):
        return "filter", ", ".join(parts)
    # Also allow "ផ្នែក IV" / "លំហាត់ 1-3"
    m_pref = re.match(r"^(?:ផ្នែក|លំហាត់|section|part|q|ex)\s+(.+)$", s, flags=re.IGNORECASE)
    if m_pref:
        inner = m_pref.group(1).strip()
        p2 = [p.strip() for p in re.split(r"[,;/]+", inner) if p.strip()]
        if p2 and all(_SECTION_FILTER_RE.match(p) for p in p2):
            return "filter", ", ".join(p2)
    return "prompt", s


# ---------------------------------------------------------------------------
# Multi-Problem All-Subject JSON Prompt & Normalizer
# ---------------------------------------------------------------------------

def build_solution_system_prompt(section_filter: str = "", remaining_sections: Optional[List[str]] = None) -> str:
    filter_note = ""
    if remaining_sections:
        rem_str = ", ".join(str(x) for x in remaining_sections[:12])
        filter_note = (
            f"\nIMPORTANT BATCH REQUEST: Solve the NEXT batch (up to 5 sub-problems) from these "
            f"remaining sections: [{rem_str}]. List any still-unsolved sections in remaining_sections "
            "and set has_more=true if any remain, else has_more=false and remaining_sections=[].\n"
        )
    elif section_filter:
        filter_note = (
            f"\nIMPORTANT USER FILTER: Solve ONLY the requested section(s)/item(s): [{section_filter}]. "
            "If the requested section is NOT duplicated, set has_more=false.\n"
        )
    return (
        "You are an expert Cambodian academic tutor across ALL subjects (Math, Physics, Chemistry, "
        "Biology, Khmer Literature/Grammar, English, History, Geography, Civics, Economics, IT).\n"
        "Output STRICT JSON ONLY matching this exact multi-problem schema (no markdown fences, no prose outside JSON):\n"
        "{\n"
        '  "subject_kh": "គណិតវិទ្យា",\n'
        '  "grade_kh": "",\n'
        '  "subtitle_kh": "ដំណោះស្រាយលំហាត់",\n'
        '  "problems": [\n'
        "    {\n"
        '      "label_kh": "I.1",\n'
        '      "problem_kh": "Restate the exercise clearly using $...$ for inline math or $$...$$ for display math",\n'
        '      "steps": [\n'
        "        {\n"
        '          "lead_kh": "តាមបម្រាប់៖",\n'
        '          "lines": [\n'
        '            {"kind": "math", "content": "bx^2 = ay^2", "label": ""},\n'
        '            {"kind": "text_math", "content": "នាំឱ្យ $\\\\frac{x^2}{a} = \\\\frac{y^2}{b}$ (ព្រោះ $a \\\\neq 0, b \\\\neq 0$)", "label": "(1)"}\n'
        "          ]\n"
        "        }\n"
        "      ],\n"
        '      "final_prefix_kh": "ដូចនេះ៖",\n'
        '      "final_content": "...",\n'
        '      "final_is_math": true,\n'
        '      "final_suffix_kh": "(ពិត)"\n'
        "    }\n"
        "  ],\n"
        '  "has_more": false,\n'
        '  "remaining_sections": []\n'
        "}\n\n"
        f"{filter_note}"
        "Strict rules:\n"
        "- NEVER guess grade_kh! Leave grade_kh as \"\" unless the image or user explicitly specifies the grade.\n"
        "- Write natural, accurate Cambodian Khmer (Unicode NFC) in pure academic register (NEVER Thai/Lao script).\n"
        "- MULTI-PROBLEM & EXAM SHEET RULES:\n"
        "  * For 1–5 problems: solve ALL of them completely in problems[] with has_more=false.\n"
        "  * For long exam sheets (> 5–6 sub-problems): solve the FIRST batch (4–6 sub-problems) thoroughly, "
        "set has_more=true, and list EVERY remaining section/sub-problem label in remaining_sections[].\n"
        "  * DUPLICATE SECTION LABELS (e.g., 'VII.' appearing TWICE on the same exam sheet): NEVER skip either and "
        "NEVER invent 'VIII.' when the sheet only has 'VII.' twice! Label them distinctly as 'VII.ក', 'VII.ខ' and "
        "'VII (ទី២).ក', 'VII (ទី២).ខ', 'VII (ទី២).គ'.\n"
        "- Subject adaptation (keep the exact same • bullet + ដូចនេះ៖ structure across ALL subjects!):\n"
        "  * គណិតវិទ្យា: តាមបម្រាប់៖ -> តាមលក្ខណៈ/រូបមន្ត៖ -> ដោយសារ... គេបាន៖ -> នាំឱ្យយើងទាញបាន៖, label equations (1), (2), set final_suffix_kh='(ពិត)' for proofs (empty for numeric/MCQ answers).\n"
        "  * រូបវិទ្យា / គីមីវិទ្យា: តាមបម្រាប់៖ (data + SI units) -> តាមរូបមន្ត៖ -> ជំនួសលេខ/គណនា៖ -> ដូចនេះ៖ (final value + unit).\n"
        "  * ភាសាខ្មែរ / ជីវវិទ្យា / ប្រវត្តិ / ភូមិ / សីលធម៌ / អង់គ្លេស / ព័ត៌មានវិទ្យា: តាមប្រធាន/បម្រាប់៖ -> វិភាគ/ដំណោះស្រាយតាមចំណុច៖ -> សរុបគំនិត៖ -> ដូចនេះ៖.\n"
        "- Escape LaTeX backslashes properly inside JSON strings (e.g. \"\\\\frac{a}{b}\").\n"
        "- NESTED RADICAL OCR & NUMERIC VERIFICATION RULE (CRITICAL):\n"
        "  * Inspect horizontal radical overbars (\\sqrt{...}) pixel-carefully, especially nested radicals "
        "(e.g. \\sqrt{2+\\sqrt{3}} is completely DIFFERENT from \\sqrt{2}+\\sqrt{3}!).\n"
        "  * BEFORE concluding any problem statement or equality is false/wrong, RE-READ the image carefully "
        "and numerically approximate both sides to verify!\n"
        "- Verify every calculation carefully before emitting final_content!"
    )


def _normalize_single_problem(src: Dict[str, Any], default_label: str = "") -> Dict[str, Any]:
    label_kh = _nfc(src.get("label_kh") or default_label)[:40]
    problem_kh = _nfc(src.get("problem_kh") or "")[:2000]

    norm_steps: List[Dict[str, Any]] = []
    for st in list(src.get("steps") or [])[:18]:
        if isinstance(st, str) and st.strip():
            norm_steps.append({"lead_kh": _nfc(st)[:220], "lines": []})
            continue
        if not isinstance(st, dict):
            continue
        lead_kh = _nfc(st.get("lead_kh") or "")[:240]
        norm_lines: List[Dict[str, str]] = []
        for ln in list(st.get("lines") or [])[:16]:
            if isinstance(ln, str) and ln.strip():
                norm_lines.append({"kind": "text_math", "content": _nfc(ln)[:1200], "label": ""})
                continue
            if not isinstance(ln, dict):
                continue
            kind = str(ln.get("kind") or "text_math").strip().lower()
            if kind not in ("math", "text_math", "text"):
                kind = "text_math"
            content = _nfc(ln.get("content") or "")[:1200]
            label = _nfc(ln.get("label") or "")[:24]
            if content:
                norm_lines.append({"kind": kind, "content": content, "label": label})
        if lead_kh or norm_lines:
            norm_steps.append({"lead_kh": lead_kh, "lines": norm_lines})

    return {
        "label_kh": label_kh,
        "problem_kh": problem_kh,
        "steps": norm_steps,
        "final_prefix_kh": _nfc(src.get("final_prefix_kh") or "ដូចនេះ៖")[:40] or "ដូចនេះ៖",
        "final_content": _nfc(src.get("final_content") or "")[:1200],
        "final_is_math": bool(src.get("final_is_math", False)),
        "final_suffix_kh": _nfc(src.get("final_suffix_kh") or "")[:32],
    }


def normalize_grade_kh(raw: Any) -> str:
    """
    Normalizes Khmer/Arabic grade labels consistently (e.g. 'ទី៩', 'ទី9', '9', 'Grade 9' -> 'ថ្នាក់ទី៩').
    Leaves empty strings EMPTY (never guesses a grade!).
    """
    s = _nfc(raw)
    if not s:
        return ""
    kh_map = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
    ar_map = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
    m = re.search(r"(?:ថ្នាក់\s*ទី|ថ្នាក់|ទី|grade|gr\.?)\s*([0-9០-៩]{1,2})", s, flags=re.IGNORECASE)
    if m:
        num = m.group(1).translate(ar_map)
        if 1 <= int(num) <= 12:
            return f"ថ្នាក់ទី{num.translate(kh_map)}"
    m_num = re.fullmatch(r"([0-9០-៩]{1,2})", s)
    if m_num:
        num = m_num.group(1).translate(ar_map)
        if 1 <= int(num) <= 12:
            return f"ថ្នាក់ទី{num.translate(kh_map)}"
    return s[:24]


def _prob_dedupe_key(prob: Dict[str, Any]) -> str:
    lbl = re.sub(r"\s+", "", _nfc(prob.get("label_kh") or "").lower())
    if lbl:
        return f"lbl:{lbl}"
    txt = re.sub(r"\s+", "", _nfc(prob.get("problem_kh") or "").lower())[:60]
    return f"txt:{txt}"


def merge_solution_batches(
    batches: Sequence[Dict[str, Any]],
    locked_meta: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Merges multiple batch payloads into ONE unified payload:
      - Locks `subject_kh`, `grade_kh`, `subtitle_kh` from Batch 1 (or `locked_meta`).
      - Deduplicates `problems[]` strictly by normalized `label_kh` (preserving duplicate exam
        labels that were explicitly distinguished like `VII.ក` vs `VII (ទី២).ក`).
    """
    meta = dict(locked_meta or {})
    merged_probs: List[Dict[str, Any]] = []
    seen_keys = set()
    last_has_more = False
    last_rem: List[str] = []

    for b in batches:
        if not isinstance(b, dict):
            continue
        nb = normalize_solution_payload(b)
        if not meta.get("subject_kh") and nb.get("subject_kh"):
            meta["subject_kh"] = nb["subject_kh"]
        if not meta.get("grade_kh") and nb.get("grade_kh"):
            meta["grade_kh"] = nb["grade_kh"]
        if not meta.get("subtitle_kh") and nb.get("subtitle_kh"):
            meta["subtitle_kh"] = nb["subtitle_kh"]

        for p in nb.get("problems") or []:
            k = _prob_dedupe_key(p)
            if k in seen_keys:
                continue
            seen_keys.add(k)
            merged_probs.append(p)

        last_has_more = bool(nb.get("has_more"))
        last_rem = list(nb.get("remaining_sections") or [])

    return normalize_solution_payload({
        "subject_kh": meta.get("subject_kh") or "គណិតវិទ្យា",
        "grade_kh": meta.get("grade_kh") or "",
        "subtitle_kh": meta.get("subtitle_kh") or "ដំណោះស្រាយលំហាត់",
        "problems": merged_probs,
        "has_more": last_has_more and bool(last_rem),
        "remaining_sections": last_rem if last_has_more else [],
    })


def normalize_solution_payload(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Normalizes both NEW multi-problem JSON (`problems[]`) and LEGACY single-problem JSON
    into a unified NFC-safe dict. Mirrors `problems[0]` fields at top level for 100%
    backward compatibility with callers/tests reading `problem_kh` / `steps` / `final_content`.
    """
    src = raw if isinstance(raw, dict) else {}
    subject_kh = _nfc(src.get("subject_kh") or "គណិតវិទ្យា")[:40] or "គណិតវិទ្យា"
    grade_kh = normalize_grade_kh(src.get("grade_kh") or "")
    subtitle_kh = _nfc(src.get("subtitle_kh") or "ដំណោះស្រាយលំហាត់")[:60] or "ដំណោះស្រាយលំហាត់"

    raw_problems = src.get("problems")
    norm_problems: List[Dict[str, Any]] = []
    if isinstance(raw_problems, list) and raw_problems:
        for idx, item in enumerate(raw_problems[:32], start=1):
            if isinstance(item, dict):
                norm_problems.append(_normalize_single_problem(item, default_label=str(idx)))
    if not norm_problems:
        # Backward compatibility: single-problem JSON at root
        norm_problems.append(_normalize_single_problem(src, default_label=""))

    remaining_sections = _norm_remaining_sections(src.get("remaining_sections"))
    has_more = bool(src.get("has_more", False) and remaining_sections)

    first = norm_problems[0]
    return {
        "subject_kh": subject_kh,
        "grade_kh": grade_kh,
        "subtitle_kh": subtitle_kh,
        "problems": norm_problems,
        "has_more": has_more,
        "remaining_sections": remaining_sections,
        # Mirrored legacy single-problem fields for 100% backward compatibility
        "problem_kh": first["problem_kh"],
        "steps": first["steps"],
        "final_prefix_kh": first["final_prefix_kh"],
        "final_content": first["final_content"],
        "final_is_math": first["final_is_math"],
        "final_suffix_kh": first["final_suffix_kh"],
    }


def parse_markdown_to_solution_payload(markdown_text: str, user_prompt: str = "") -> Dict[str, Any]:
    """Deterministic converter turning legacy solver markdown into unified solution JSON."""
    raw = _nfc(markdown_text)
    low_all = (raw + " " + _nfc(user_prompt)).lower()
    subject = "គណិតវិទ្យា"
    for cand, kws in (
        ("រូបវិទ្យា", ("រូបវិទ្យា", "physics", "v =", "m/s", "ញូតុន", "អគ្គិសនី", "watt", "joule")),
        ("គីមីវិទ្យា", ("គីមី", "chemistry", "mol", "ph =", "h2so4", "nacl", "co2", "សមីការគីមី")),
        ("ជីវវិទ្យា", ("ជីវវិទ្យា", "biology", "កោសិកា", "dna", "រុក្ខជាតិ", "សរីរាង្គ")),
        ("ភាសាខ្មែរ", ("ភាសាខ្មែរ", "វេយ្យាករណ៍", "អក្សរសិល្ប៍", "ប្រធានបទ", "នាម", "កិរិយាសព្ទ")),
        ("ភាសាអង់គ្លេស", ("english", "grammar", "vocabulary", "tense", "translate")),
        ("ប្រវត្តិវិទ្យា", ("ប្រវត្តិ", "history", "អង្គរ", "សម័យ")),
        ("ភូមិវិទ្យា", ("ភូមិវិទ្យា", "geography", "ទ្វីប", "ប្រទេស", "អាកាសធាតុ")),
        ("ព័ត៌មានវិទ្យា", ("python", "javascript", "algorithm", "complexity", "sql", "html")),
    ):
        if any(k in low_all for k in kws):
            subject = cand
            break

    grade = ""
    m_g = re.search(r"(ថ្នាក់ទី\s*[០-៩0-9]{1,2})", _nfc(user_prompt) + " " + raw[:200])
    if m_g:
        grade = m_g.group(1).replace(" ", "")

    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    problem = _nfc(user_prompt)[:600]
    steps: List[Dict[str, Any]] = []
    final_content = ""
    final_suffix = ""
    final_is_math = False

    cur_step: Optional[Dict[str, Any]] = None
    for ln in lines:
        clean_ln = re.sub(r"^#{1,4}\s*", "", ln).replace("**", "").strip()
        if not clean_ln:
            continue
        if clean_ln.startswith(("លំហាត់៖", "ប្រធាន៖", "Problem:")):
            if not problem:
                problem = re.sub(r"^(?:លំហាត់៖|ប្រធាន៖|Problem:)\s*", "", clean_ln).strip()
            continue
        if clean_ln.startswith(("ដូចនេះ", "ចម្លើយ", "Therefore")):
            after = re.sub(r"^(?:ដូចនេះ|ចម្លើយ|Therefore)\s*[:៖]?\s*", "", clean_ln).strip()
            if "(ពិត)" in after:
                final_suffix = "(ពិត)"
                after = after.replace("(ពិត)", "").strip()
            final_content = after
            final_is_math = bool("$" not in after and ("\\" in after or "=" in after))
            continue
        if clean_ln.startswith(("•", "-", "*")):
            body = re.sub(r"^[•\-\*]\s*", "", clean_ln).strip()
            cur_step = {"lead_kh": body, "lines": []}
            steps.append(cur_step)
            continue
        lbl = ""
        m_lbl = re.search(r"\s*(\([០-៩\d]+\))\s*$", clean_ln)
        if m_lbl:
            lbl = m_lbl.group(1)
            clean_ln = clean_ln[:m_lbl.start()].strip()
        if (clean_ln.startswith("$$") and clean_ln.endswith("$$")) or (clean_ln.startswith("\\[") and clean_ln.endswith("\\]")):
            item = {"kind": "math", "content": _strip_math_delims(clean_ln), "label": lbl}
        else:
            item = {"kind": "text_math", "content": clean_ln, "label": lbl}
        if cur_step is None:
            cur_step = {"lead_kh": "ដំណោះស្រាយ៖", "lines": []}
            steps.append(cur_step)
        cur_step["lines"].append(item)

    if not final_content and steps and steps[-1].get("lines"):
        last_ln = steps[-1]["lines"][-1]
        final_content = str(last_ln.get("content") or "")
        final_is_math = last_ln.get("kind") == "math"

    return normalize_solution_payload({
        "subject_kh": subject,
        "grade_kh": grade,
        "subtitle_kh": "ដំណោះស្រាយលំហាត់",
        "problem_kh": problem,
        "steps": steps,
        "final_prefix_kh": "ដូចនេះ៖",
        "final_content": final_content,
        "final_is_math": final_is_math,
        "final_suffix_kh": final_suffix,
    })


# ---------------------------------------------------------------------------
# Symmetrical Khmer Kbach Inline SVG + Multi-Problem HTML/KaTeX Renderer
# ---------------------------------------------------------------------------

_KBACH_LEFT_SVG = (
    '<svg class="kbach kbach-left" viewBox="0 0 96 112" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">'
    '<g fill="none" stroke="#2D2D2D" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M92,8 C72,8 58,20 50,36 C44,48 34,54 14,56 C34,58 44,64 50,76 C58,92 72,104 92,104"/>'
    '<path d="M88,18 C74,18 64,28 58,40 C52,50 44,54 30,56 C44,58 52,62 58,72 C64,84 74,94 88,94" stroke-width="1.4"/>'
    '<path d="M52,32 C42,20 26,22 24,34 C22,43 32,46 40,42"/>'
    '<path d="M52,80 C42,92 26,90 24,78 C22,69 32,66 40,70"/>'
    '<path d="M30,56 C20,48 12,48 6,56 C12,64 20,64 30,56 Z" fill="#F8F4EA"/>'
    '<circle cx="62" cy="56" r="5" fill="#F8F4EA"/>'
    '<path d="M74,26 C66,34 66,44 74,50 M74,86 C66,78 66,68 74,62" stroke-width="1.3"/>'
    '</g></svg>'
)

_KBACH_RIGHT_SVG = _KBACH_LEFT_SVG.replace('class="kbach kbach-left"', 'class="kbach kbach-right"')


def _render_problem_block_html(prob: Dict[str, Any], idx: int, show_badge: bool) -> str:
    label_txt = _nfc(prob.get("label_kh") or "")
    badge_h = f'<span class="sec-badge">{_html.escape(label_txt, quote=True)}</span>' if (show_badge and label_txt) else ""
    prob_html = _escape_text_keep_math_delims(prob.get("problem_kh") or "")

    steps_parts: List[str] = []
    for st in prob.get("steps") or []:
        lead_h = _escape_text_keep_math_delims(st.get("lead_kh") or "")
        lines_h: List[str] = []
        for ln in st.get("lines") or []:
            kind = ln.get("kind") or "text_math"
            content_raw = str(ln.get("content") or "")
            label_h = _html.escape(_nfc(ln.get("label") or ""), quote=True)
            if kind == "math":
                inner_expr = _html.escape(_strip_math_delims(content_raw), quote=True)
                content_h = f'<span class="math-display">\\[{inner_expr}\\]</span>'
            else:
                content_h = f'<span class="step-text">{_escape_text_keep_math_delims(content_raw)}</span>'
            lbl_html = f'<span class="eq-label">{label_h}</span>' if label_h else '<span class="eq-label-empty"></span>'
            lines_h.append(f'<div class="step-line">{content_h}{lbl_html}</div>')
        lead_block = f'<div class="step-lead"><span class="bullet">•</span><span>{lead_h}</span></div>' if lead_h else ""
        body_block = f'<div class="step-lines">{"".join(lines_h)}</div>' if lines_h else ""
        steps_parts.append(f'<div class="step-block">{lead_block}{body_block}</div>')

    final_prefix_h = _html.escape(prob.get("final_prefix_kh") or "ដូចនេះ៖", quote=True)
    final_suffix_h = _html.escape(prob.get("final_suffix_kh") or "", quote=True)
    final_content = str(prob.get("final_content") or "")
    if prob.get("final_is_math") and final_content:
        f_inner = _html.escape(_strip_math_delims(final_content), quote=True)
        final_val_h = f'<span class="final-math">\\[{f_inner}\\]</span>'
    else:
        final_val_h = f'<span class="final-text">{_escape_text_keep_math_delims(final_content)}</span>'
    suffix_span = f' <span class="final-suffix">{final_suffix_h}</span>' if final_suffix_h else ""

    return (
        f'<section class="prob-item" id="prob-{idx}">'
        f'  <div class="question-box">{badge_h}<span class="q-label">លំហាត់៖</span><span>{prob_html}</span></div>'
        f'  <div class="solution-section">'
        f'    <div class="solution-tab">ដំណោះស្រាយ (Solution)</div>'
        f'    <div class="graph-box">'
        f'      {"".join(steps_parts)}'
        f'      <div class="final-wrap">'
        f'        <div class="final-box"><span class="final-prefix">{final_prefix_h}</span>{final_val_h}{suffix_span}</div>'
        f'      </div>'
        f'    </div>'
        f'  </div>'
        f'</section>'
    )


def render_solution_html(payload: Dict[str, Any], sol_id: str = "", query_string: str = "") -> str:
    """
    Renders a self-contained HTML/CSS/SVG + KaTeX solution card matching the exact
    Cambodian parchment study-sheet layout with anti-clipping Khmer typography & `@page` rules.
    When `sol_id` is given, the primary `⬇️ ទាញយក PDF` button downloads the EXACT SAME
    `/api/solution/<sol_id>/pdf` bytes sent into Telegram!
    """
    data = normalize_solution_payload(payload)
    subject = data["subject_kh"]
    grade = data["grade_kh"]
    title_line1 = f"លំហាត់{subject}" + (f" {grade}" if grade else "")
    title_line2 = data["subtitle_kh"] or "ដំណោះស្រាយលំហាត់"
    problems = data["problems"]
    multi = len(problems) >= 2

    pdf_dl_href = ""
    if sol_id and _ID_RE.match(str(sol_id).strip().lower()):
        qs_clean = f"?{query_string}" if query_string else ""
        pdf_dl_href = f"/api/solution/{sol_id.strip().lower()}/pdf{qs_clean}"

    toc_html = ""
    if multi:
        links = [
            f'<a class="toc-pill" href="#prob-{i}">{_html.escape(p.get("label_kh") or str(i), quote=True)}</a>'
            for i, p in enumerate(problems, start=1)
        ]
        toc_html = f'<nav class="toc-bar" aria-label="Contents">{"".join(links)}</nav>'

    blocks_html = "".join(
        _render_problem_block_html(p, idx, show_badge=multi or bool(p.get("label_kh")))
        for idx, p in enumerate(problems, start=1)
    )

    more_note = ""
    if data["has_more"] and data["remaining_sections"]:
        rem_txt = ", ".join(_html.escape(x, quote=True) for x in data["remaining_sections"][:12])
        more_note = f'<div class="more-note">➡️ ផ្នែកនៅសល់៖ {rem_txt}</div>'

    dl_btn_html = (
        f'<a class="btn-print btn-primary" href="{_html.escape(pdf_dl_href, quote=True)}">⬇️ ទាញយក PDF</a>'
        '<button class="btn-print" onclick="window.print()">🖨 Print (KaTeX)</button>'
        if pdf_dl_href
        else '<button class="btn-print btn-primary" onclick="window.print()">⬇️ ទាញយក PDF (A4)</button>'
    )
    auto_dl_js = (
        f'if (new URLSearchParams(window.location.search).get("download") === "1") {{ window.location.href = {json.dumps(pdf_dl_href)}; }}'
        if pdf_dl_href
        else 'if (new URLSearchParams(window.location.search).get("download") === "1") { setTimeout(function () { try { window.print(); } catch (_) {} }, 700); }'
    )

    return f"""<!DOCTYPE html>
<html lang="km">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{_html.escape(title_line1)} - {_html.escape(title_line2)}</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Kantumruy+Pro:wght@400;500;600;700&family=Moul&family=Noto+Sans+Khmer:wght@400;500;600;700&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js"></script>
  <style>
    @page {{ size: A4 portrait; margin: 14mm 12mm 16mm 12mm; }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0; padding: 0; background: #E8E2D5; color: #1F1F1F;
      font-family: "Kantumruy Pro", "Noto Sans Khmer", "Khmer OS Battambang", sans-serif;
      letter-spacing: 0 !important; font-synthesis: none; text-rendering: optimizeLegibility;
      -webkit-font-smoothing: antialiased;
    }}
    .page-wrap {{ padding: 18px 10px 28px; display: flex; flex-direction: column; align-items: center; gap: 12px; }}
    #solution-card {{
      width: 100%; max-width: 860px; background: #F8F4EA; border: 1px solid #D5CCB8;
      border-radius: 6px; padding: 24px 26px 30px; box-shadow: 0 8px 28px rgba(45, 38, 25, 0.14);
      overflow: visible;
    }}
    .header-banner {{ display: flex; align-items: center; justify-content: center; gap: 10px; margin: 0 auto 20px; max-width: 720px; break-inside: avoid; page-break-inside: avoid; overflow: visible; }}
    .header-frame {{ flex: 1; border: 2px solid #2D2D2D; border-radius: 44px; padding: 4px; background: #FAF6EC; overflow: visible; }}
    .header-inner {{ border: 1.2px solid #2D2D2D; border-radius: 38px; padding: 14px 24px 16px; text-align: center; background: #F8F4EA; overflow: visible; }}
    .header-title {{ font-family: "Khmer OS Moul Light", "Moul", "Noto Sans Khmer", sans-serif; font-size: 26px; line-height: 1.95; color: #1A1A1A; margin: 0; padding: 4px 0 6px; font-weight: 400; }}
    .header-subtitle {{ font-family: "Khmer OS Moul Light", "Moul", "Noto Sans Khmer", sans-serif; font-size: 21px; line-height: 1.95; color: #242424; margin: 2px 0 0; padding: 2px 0 4px; font-weight: 400; }}
    .kbach {{ width: 68px; height: 82px; flex-shrink: 0; overflow: visible; }}
    .kbach-right {{ transform: scaleX(-1); }}
    .toc-bar {{ display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; margin: 0 0 20px; }}
    .toc-pill {{
      text-decoration: none; color: #1F1F1F; background: #FDFBF5; border: 1.2px solid #3A3A3A;
      border-radius: 999px; padding: 4px 13px 6px; font-size: 14px; font-weight: 600; line-height: 1.85;
    }}
    .prob-item {{ margin-bottom: 30px; scroll-margin-top: 16px; break-inside: avoid; page-break-inside: avoid; overflow: visible; }}
    .prob-item:last-of-type {{ margin-bottom: 10px; }}
    .sec-badge {{
      display: inline-block; margin-right: 8px; padding: 4px 10px 6px; border-radius: 8px;
      background: #2D2D2D; color: #F8F4EA; font-size: 14px; font-weight: 600; line-height: 1.5; vertical-align: middle;
    }}
    .question-box {{ border: 1.5px solid #3A3A3A; border-radius: 14px; background: #FDFBF5; padding: 16px 20px 18px; margin-bottom: 24px; font-size: 18px; line-height: 2.0; break-inside: avoid; page-break-inside: avoid; overflow: visible; }}
    .q-label {{ font-family: "Khmer OS Moul Light", "Moul", "Noto Sans Khmer", sans-serif; font-size: 17px; font-weight: 400; margin-right: 6px; color: #1A1A1A; padding-top: 4px; padding-bottom: 6px; }}
    .solution-section {{ position: relative; margin-top: 16px; overflow: visible; }}
    .solution-tab {{
      display: inline-block; position: relative; z-index: 2; margin-left: 16px; margin-bottom: -18px;
      padding: 6px 18px 8px; background: #FAF6EC; border: 1.5px solid #3A3A3A; border-radius: 14px;
      font-family: "Khmer OS Moul Light", "Moul", "Noto Sans Khmer", sans-serif; font-size: 15px; color: #1E1E1E; line-height: 1.85;
    }}
    .graph-box {{
      border: 1.5px solid #3A3A3A; border-radius: 14px; background-color: #FCF9F2;
      background-image: linear-gradient(to right, rgba(140, 130, 110, 0.18) 1px, transparent 1px),
                        linear-gradient(to bottom, rgba(140, 130, 110, 0.18) 1px, transparent 1px);
      background-size: 24px 24px; padding: 34px 26px 28px; min-height: 180px; overflow: visible;
    }}
    .step-block {{ margin-bottom: 16px; break-inside: avoid; page-break-inside: avoid; overflow: visible; }}
    .step-lead {{ display: flex; align-items: baseline; gap: 8px; font-size: 18px; line-height: 1.95; color: #1E1E1E; margin-bottom: 4px; padding: 4px 0 6px; font-weight: 600; }}
    .bullet {{ font-size: 20px; line-height: 1; color: #262626; flex-shrink: 0; }}
    .step-lines {{ padding-left: 24px; overflow: visible; }}
    .step-line {{ display: flex; align-items: center; justify-content: space-between; gap: 14px; margin: 6px 0; padding: 4px 0 6px; font-size: 18px; line-height: 2.0; break-inside: avoid; page-break-inside: avoid; }}
    .math-display {{ flex: 1; overflow-x: auto; max-width: 100%; }}
    .math-display .katex-display {{ margin: 4px 0; text-align: left; }}
    .step-text {{ flex: 1; word-break: break-word; overflow: visible; }}
    .eq-label {{ flex-shrink: 0; min-width: 40px; text-align: right; font-size: 17px; font-weight: 600; color: #222222; }}
    .eq-label-empty {{ display: none; }}
    .final-wrap {{ margin-top: 22px; display: flex; justify-content: center; break-inside: avoid; page-break-inside: avoid; }}
    .final-box {{
      display: inline-flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: 10px;
      border: 2px solid #2F2F2F; outline: 1px solid #2F2F2F; outline-offset: -5px;
      background: #FDFBF5; padding: 16px 28px 18px; font-size: 19px; line-height: 1.95; max-width: 100%; overflow: visible;
    }}
    .final-prefix {{ font-family: "Khmer OS Moul Light", "Moul", "Noto Sans Khmer", sans-serif; font-size: 17px; color: #1A1A1A; }}
    .final-math .katex-display {{ display: inline-block; margin: 0; }}
    .final-suffix {{ font-weight: 600; color: #1F1F1F; }}
    .more-note {{ margin-top: 16px; padding: 10px 14px; border: 1px dashed #6B5F47; border-radius: 10px; background: #FFFDF7; font-size: 15px; text-align: center; }}
    .actions-bar {{ display: flex; gap: 10px; justify-content: center; flex-wrap: wrap; margin-top: 6px; }}
    .btn-print {{
      text-decoration: none; border: 1.5px solid #2D2D2D; background: #FDFBF5; color: #1E1E1E;
      font-family: "Kantumruy Pro", "Noto Sans Khmer", sans-serif; font-size: 14px; font-weight: 600;
      padding: 8px 18px; border-radius: 10px; cursor: pointer; display: inline-block;
    }}
    .btn-primary {{ background: #2D2D2D; color: #F8F4EA; }}
    @media (max-width: 600px) {{
      #solution-card {{ padding: 16px 12px 22px; }}
      .header-title {{ font-size: 20px; }}
      .header-subtitle {{ font-size: 16px; }}
      .kbach {{ width: 42px; height: 52px; }}
      .question-box, .step-lead, .step-line {{ font-size: 16px; }}
      .graph-box {{ padding: 30px 14px 20px; }}
      .final-box {{ padding: 12px 16px 14px; font-size: 17px; }}
    }}
    @media print {{
      html, body {{ background: #FFFFFF; }}
      .page-wrap {{ padding: 0; }}
      #solution-card {{ box-shadow: none; border: none; max-width: 100%; }}
      .actions-bar, .toc-bar {{ display: none !important; }}
      .prob-item, .step-block, .question-box, .final-wrap {{ break-inside: avoid; page-break-inside: avoid; }}
    }}
  </style>
</head>
<body>
  <div class="page-wrap">
    <div id="solution-card">
      <div class="header-banner">
        {_KBACH_LEFT_SVG}
        <div class="header-frame">
          <div class="header-inner">
            <h1 class="header-title">{_html.escape(title_line1)}</h1>
            <div class="header-subtitle">{_html.escape(title_line2)}</div>
          </div>
        </div>
        {_KBACH_RIGHT_SVG}
      </div>
      {toc_html}
      {blocks_html}
      {more_note}
    </div>
    <div class="actions-bar">
      {dl_btn_html}
    </div>
  </div>
  <script>
    document.addEventListener("DOMContentLoaded", function () {{
      if (window.renderMathInElement) {{
        renderMathInElement(document.getElementById("solution-card"), {{
          delimiters: [
            {{ left: "$$", right: "$$", display: true }},
            {{ left: "\\\\[", right: "\\\\]", display: true }},
            {{ left: "$", right: "$", display: false }},
            {{ left: "\\\\(", right: "\\\\)", display: false }}
          ],
          throwOnError: false
        }});
      }}
      {auto_dl_js}
    }});
  </script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Telegram HTML Text Formatter (Supports Multi-Problem + Exact Sample Order)
# ---------------------------------------------------------------------------

def format_solution_telegram_html(payload: Dict[str, Any]) -> str:
    """Formats normalized single- or multi-problem solution JSON into clean Unicode Telegram HTML (no raw LaTeX!)."""
    data = normalize_solution_payload(payload)
    title_line = f"លំហាត់{data['subject_kh']}" + (f" {data['grade_kh']}" if data["grade_kh"] else "")
    lines: List[str] = [f"<b>📐 {_html.escape(title_line)}</b>", f"<i>{_html.escape(data['subtitle_kh'])}</i>"]

    for prob in data["problems"]:
        lines.append("")
        lbl = f"[{_html.escape(prob['label_kh'])}] " if prob.get("label_kh") else ""
        if prob.get("problem_kh"):
            lines.append(f"<b>{lbl}លំហាត់៖</b> {_html.escape(latex_to_readable_unicode(prob['problem_kh']))}")
        elif lbl:
            lines.append(f"<b>{lbl}</b>")
        lines.append("<b>ដំណោះស្រាយ (Solution)</b>")
        for st in prob.get("steps") or []:
            lead = st.get("lead_kh") or ""
            if lead:
                lines.append(f"• <b>{_html.escape(latex_to_readable_unicode(lead))}</b>")
            for ln in st.get("lines") or []:
                raw_c = _strip_math_delims(ln.get("content") or "") if ln.get("kind") == "math" else (ln.get("content") or "")
                body = latex_to_readable_unicode(raw_c)
                eq_lbl = f"  {_html.escape(ln['label'])}" if ln.get("label") else ""
                lines.append(f"   {_html.escape(body)}{eq_lbl}")
        f_raw = _strip_math_delims(prob["final_content"]) if prob.get("final_is_math") else (prob.get("final_content") or "")
        f_body = latex_to_readable_unicode(f_raw)
        f_sfx = f" {_html.escape(prob['final_suffix_kh'])}" if prob.get("final_suffix_kh") else ""
        lines.append(f"<b>{_html.escape(prob.get('final_prefix_kh') or 'ដូចនេះ៖')}</b> {_html.escape(f_body)}{f_sfx}")

    if data["has_more"] and data["remaining_sections"]:
        rem = ", ".join(_html.escape(x) for x in data["remaining_sections"][:12])
        lines.append("")
        lines.append(f"➡️ <i>ផ្នែកនៅសល់៖</i> {rem}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Serverless Storage: Upstash Redis / Vercel KV + /tmp + RAM
# ---------------------------------------------------------------------------

def _kv_creds() -> Tuple[str, str]:
    url = (os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL") or "").strip().rstrip("/")
    tok = (os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN") or "").strip()
    return url, tok


def _kv_set_json(key: str, data: Dict[str, Any], ttl_sec: int, ram_map: Dict[str, Tuple[float, Dict[str, Any]]], file_prefix: str) -> None:
    raw_json = json.dumps(data, ensure_ascii=False)
    with _RAM_LOCK:
        if len(ram_map) >= _MAX_STORE_ITEMS_RAM:
            ram_map.pop(next(iter(ram_map)), None)
        ram_map[key] = (time.time() + ttl_sec, data)

    # Prefer pc_queue_adapter's proven Upstash pipeline (handles large multi-problem JSON cleanly!)
    wrote_redis = False
    try:
        import pc_queue_adapter as _pqa
        if _pqa.resolve_queue_backend() == "upstash":
            res = _pqa._upstash_pipeline([["SET", key, raw_json, "EX", max(60, int(ttl_sec))]])
            if res is not None and res[0] == "OK":
                wrote_redis = True
    except Exception:
        pass

    if not wrote_redis:
        kv_url, kv_tok = _kv_creds()
        if kv_url and kv_tok:
            try:
                import requests
                requests.post(
                    f"{kv_url}/set/{key}",
                    headers={"Authorization": f"Bearer {kv_tok}", "Content-Type": "text/plain; charset=utf-8"},
                    params={"EX": str(int(ttl_sec))},
                    data=raw_json.encode("utf-8"),
                    timeout=5.0,
                )
            except Exception:
                pass

    try:
        safe_name = key.replace(":", "_")
        with open(os.path.join(tempfile.gettempdir(), f"{file_prefix}_{safe_name}.json"), "w", encoding="utf-8") as fh:
            fh.write(raw_json)
    except Exception:
        pass


def _kv_get_json(key: str, ram_map: Dict[str, Tuple[float, Dict[str, Any]]], file_prefix: str) -> Optional[Dict[str, Any]]:
    now = time.time()
    with _RAM_LOCK:
        hit = ram_map.get(key)
        if hit and now < hit[0]:
            return dict(hit[1])

    try:
        import pc_queue_adapter as _pqa
        if _pqa.resolve_queue_backend() == "upstash":
            res = _pqa._upstash_pipeline([["GET", key]])
            raw_val = res[0] if (res and isinstance(res[0], str)) else None
            if raw_val:
                parsed = json.loads(raw_val)
                if isinstance(parsed, dict):
                    return parsed
    except Exception:
        pass

    kv_url, kv_tok = _kv_creds()
    if kv_url and kv_tok:
        try:
            import requests
            resp = requests.get(
                f"{kv_url}/get/{key}",
                headers={"Authorization": f"Bearer {kv_tok}"},
                timeout=5.0,
            )
            if resp.status_code == 200:
                body = json.loads((resp.content or b"{}").decode("utf-8", errors="replace"))
                val = body.get("result")
                if isinstance(val, str) and val.strip():
                    return json.loads(val)
        except Exception:
            pass

    try:
        safe_name = key.replace(":", "_")
        fp = os.path.join(tempfile.gettempdir(), f"{file_prefix}_{safe_name}.json")
        if os.path.isfile(fp):
            with open(fp, "r", encoding="utf-8") as fh:
                return json.load(fh)
    except Exception:
        pass
    return None


def _clear_solution_ram_caches() -> None:
    """Clears module-level in-memory caches (used by cold-start cross-instance unit tests)."""
    with _RAM_LOCK:
        _RAM_STORE.clear()
        _JOB_RAM_STORE.clear()


def _solution_signing_secret() -> bytes:
    """
    Deterministic server-side HMAC signing secret (consistent across ALL Vercel cold-start instances!).
    Priority: `SOLUTION_SIGNING_SECRET` -> `sha256("dara-solution-v1:" + TELEGRAM_BOT_TOKEN)`.
    NEVER uses random per-process secrets and NEVER exposes secret bytes to the client!
    """
    explicit = (os.environ.get("SOLUTION_SIGNING_SECRET") or "").strip()
    if explicit:
        return explicit.encode("utf-8")
    tok = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not tok:
        return b""
    return hashlib.sha256(f"dara-solution-v1:{tok}".encode("utf-8")).digest()


def sign_solution_card_params(sol_id: str, user_id: Any, ttl_sec: int = SOLUTION_TTL_SEC) -> Dict[str, str]:
    """Signs `sol:{sol_id}:{str(user_id)}:{exp}` with HMAC-SHA256 using deterministic server secret."""
    clean_id = str(sol_id or "").strip().lower()
    uid = str(user_id if user_id is not None else "").strip()
    secret = _solution_signing_secret()
    if not clean_id or not uid or uid.lower() == "none" or not secret:
        return {}
    exp = str(int(time.time()) + max(60, int(ttl_sec)))
    msg = f"sol:{clean_id}:{uid}:{exp}".encode("utf-8")
    sig = hmac.new(secret, msg, hashlib.sha256).hexdigest()[:32]
    return {"u": uid, "exp": exp, "sig": sig}


def verify_solution_request(
    sol_id: str,
    headers: Optional[Any] = None,
    query_params: Optional[Dict[str, List[str]]] = None,
    card_data: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str, str]:
    """
    Unified fail-closed auth verifier for `/solution/<id>` AND `/api/solution/<id>/pdf`:
      - Allows Owner (`PC_OWNER_TELEGRAM_ID`) and Approved users (`access_control.is_user_approved`).
      - Validates card-bound HMAC signature (`sol:{id}:{uid}:{exp}` via `hmac.compare_digest`),
        legacy `live:` signature, OR verified Telegram WebApp `initData`.
      - Enforces `card_data.owner_user_id` match (Owner can view any card).
      - Logs sanitized `[SolutionAuthDeny]` line on every rejection (zero secrets/tokens!).
    """
    import access_control as _ac

    def _deny(reason: str, uid_seen: str = "") -> Tuple[bool, str, str]:
        kv_u, kv_t = _kv_creds()
        has_redis = bool(kv_u and kv_t)
        owner_match = bool(uid_seen and _ac.is_owner(uid_seen))
        print(
            f"[SolutionAuthDeny] card={str(sol_id or '')[:8]} reason={reason} "
            f"redis={has_redis} owner_match={owner_match}",
            flush=True,
        )
        return False, reason, uid_seen

    if not _ac.is_access_lock_enabled():
        return True, "lock_disabled", ""
    if not _ac.get_owner_ids():
        return True, "owner_unconfigured", ""

    clean_id = str(sol_id or "").strip().lower()
    hdrs = headers or {}
    qp = query_params or {}

    def _get_hdr(name: str) -> str:
        if hasattr(hdrs, "get"):
            v = hdrs.get(name) or hdrs.get(name.lower())
            if v:
                return str(v).strip()
        return ""

    def _get_qp(name: str) -> str:
        vals = qp.get(name) or []
        return str(vals[0]).strip() if vals else ""

    verified_uid = ""
    deny_reason = "missing_sig"

    u_val = _get_hdr("X-Live-Auth-U") or _get_qp("u")
    exp_val = _get_hdr("X-Live-Auth-Exp") or _get_qp("exp")
    sig_val = (_get_hdr("X-Live-Auth-Sig") or _get_qp("sig")).lower()

    if u_val and exp_val and sig_val:
        secret = _solution_signing_secret()
        try:
            exp_int = int(exp_val)
        except (TypeError, ValueError):
            return _deny("bad_sig", u_val)
        if exp_int < int(time.time()):
            deny_reason = "expired"
        else:
            if secret:
                expected = hmac.new(
                    secret,
                    f"sol:{clean_id}:{str(u_val).strip()}:{exp_val}".encode("utf-8"),
                    hashlib.sha256,
                ).hexdigest()[:32].lower()
                if hmac.compare_digest(sig_val, expected):
                    verified_uid = str(u_val).strip()
            # Backward compatibility for links signed previously with `live:` HMAC
            if not verified_uid:
                leg_uid = _ac.verify_live_access_params(u_val, exp_val, sig_val)
                if leg_uid:
                    verified_uid = str(leg_uid).strip()
            if not verified_uid:
                deny_reason = "bad_sig"

    if not verified_uid:
        init_data = _get_hdr("X-Telegram-Init-Data") or _get_qp("init_data")
        if init_data:
            w_uid = _ac.verify_telegram_webapp_init_data(init_data)
            if w_uid:
                verified_uid = str(w_uid).strip()
            elif deny_reason == "missing_sig":
                deny_reason = "bad_sig"

    if not verified_uid:
        return _deny(deny_reason, u_val)

    if not (_ac.is_owner(verified_uid) or _ac.is_user_approved(verified_uid)):
        return _deny("not_approved", verified_uid)

    if isinstance(card_data, dict):
        card_owner = str(card_data.get("owner_user_id") or "").strip()
        if card_owner and card_owner != verified_uid and not _ac.is_owner(verified_uid):
            return _deny("user_mismatch", verified_uid)

    return True, "authorized", verified_uid


def render_solution_locked_html(reason: str = "missing_sig") -> str:
    """Clean Khmer-shaped 403 lock page (Kantumruy Pro / Noto Sans Khmer, zero secret leaks)."""
    reason_map = {
        "expired": "តំណភ្ជាប់កាតនេះបានផុតកំណត់ (២៤ ម៉ោង) — សូមផ្ញើលំហាត់ម្ដងទៀត។",
        "bad_sig": "តំណភ្ជាប់មិនត្រឹមត្រូវ ឬត្រូវបានកែប្រែ។",
        "user_mismatch": "កាតនេះជារបស់អ្នកប្រើផ្សេង — មិនអាចបើកបានទេ។",
        "not_approved": "សូមវាយ /unlock ក្នុង Bot រួចរង់ចាំម្ចាស់ Bot យល់ព្រមជាមុន។",
        "missing_card": "មិនមានកាតដំណោះស្រាយនេះទេ ឬបានផុតកំណត់។",
    }
    msg = _html.escape(reason_map.get(reason, "សូមវាយ /unlock ក្នុង Bot ឬបើកកាតពីប៊ូតុងក្នុង Telegram ផ្ទាល់។"))
    return (
        "<!DOCTYPE html><html lang='km'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Solution Locked</title>"
        "<link href='https://fonts.googleapis.com/css2?family=Kantumruy+Pro:wght@400;600&family=Noto+Sans+Khmer:wght@400;600&display=swap' rel='stylesheet'>"
        "<style>"
        "*{box-sizing:border-box;}body{margin:0;background:#F8F4EA;color:#1F1F1F;"
        "font-family:'Kantumruy Pro','Noto Sans Khmer',sans-serif;letter-spacing:0;font-synthesis:none;"
        "display:flex;align-items:center;justify-content:center;min-height:100vh;padding:20px;}"
        ".card{max-width:400px;background:#FDFBF5;border:1.5px solid #3A3A3A;border-radius:16px;"
        "padding:28px 24px;text-align:center;box-shadow:0 8px 24px rgba(45,38,25,.12);line-height:1.9;}"
        "h2{margin:0 0 10px;font-size:20px;font-weight:600;}p{margin:0;font-size:15px;color:#444;}"
        "</style></head><body><div class='card'>"
        "<h2>🔒 កាតដំណោះស្រាយនេះត្រូវបានចាក់សោ</h2>"
        f"<p>{msg}</p></div></body></html>"
    )


def save_solution_card(
    payload: Dict[str, Any],
    ttl_sec: int = SOLUTION_TTL_SEC,
    owner_user_id: Optional[Any] = None,
) -> str:
    data = normalize_solution_payload(payload)
    if owner_user_id is not None and str(owner_user_id).strip():
        data["owner_user_id"] = str(owner_user_id).strip()
    data["created_at"] = int(time.time())
    sol_id = uuid.uuid4().hex[:16]
    _kv_set_json(f"solcard:{sol_id}", data, ttl_sec, _RAM_STORE, "solcard")
    return sol_id


def load_solution_card(sol_id: str) -> Optional[Dict[str, Any]]:
    clean_id = str(sol_id or "").strip().lower()
    if not _ID_RE.match(clean_id):
        return None
    obj = _kv_get_json(f"solcard:{clean_id}", _RAM_STORE, "solcard")
    if not isinstance(obj, dict):
        return None
    out = normalize_solution_payload(obj)
    if obj.get("owner_user_id"):
        out["owner_user_id"] = str(obj["owner_user_id"]).strip()
    if obj.get("created_at"):
        out["created_at"] = int(obj["created_at"])
    return out


def _norm_remaining_sections(val: Any) -> List[str]:
    if isinstance(val, str):
        return [_nfc(x)[:48] for x in re.split(r"[,;\n]+", val) if _nfc(x)][:30]
    if isinstance(val, (list, tuple)):
        return [_nfc(x)[:48] for x in val if _nfc(x)][:30]
    return []


def save_solve_job(
    file_id: str,
    image_mime: str,
    prompt_text: str,
    remaining_sections: List[str],
    chat_id: int,
    owner_uid: Any,
    subject_hint: str = "",
    solved_problems: Optional[List[Dict[str, Any]]] = None,
    grade_kh: str = "",
    subtitle_kh: str = "ដំណោះស្រាយលំហាត់",
    ttl_sec: int = SOLVE_JOB_TTL_SEC,
) -> str:
    """
    Stores ONLY Telegram `file_id`, `remaining_sections`, and `solved_problems[]` JSON text
    in Redis (TTL 3600s). NEVER stores raw image bytes in Redis!
    """
    job_id = uuid.uuid4().hex[:16]
    job_data = {
        "file_id": str(file_id or "").strip(),
        "image_mime": str(image_mime or "image/jpeg"),
        "prompt_text": _nfc(prompt_text)[:800],
        "remaining_sections": _norm_remaining_sections(remaining_sections),
        "solved_problems": list(solved_problems or [])[:32],
        "grade_kh": _nfc(grade_kh)[:24],
        "subtitle_kh": _nfc(subtitle_kh)[:60] or "ដំណោះស្រាយលំហាត់",
        "chat_id": int(chat_id),
        "owner_uid": str(owner_uid or ""),
        "subject_hint": _nfc(subject_hint)[:40],
        "created_at": int(time.time()),
    }
    _kv_set_json(f"solvejob:{job_id}", job_data, ttl_sec, _JOB_RAM_STORE, "solvejob")
    return job_id


def load_solve_job(job_id: str) -> Optional[Dict[str, Any]]:
    clean_id = str(job_id or "").strip().lower()
    if not _ID_RE.match(clean_id):
        return None
    obj = _kv_get_json(f"solvejob:{clean_id}", _JOB_RAM_STORE, "solvejob")
    if not isinstance(obj, dict):
        return None
    obj["remaining_sections"] = _norm_remaining_sections(obj.get("remaining_sections"))
    if not isinstance(obj.get("solved_problems"), list):
        obj["solved_problems"] = []
    return obj


def build_solution_card_url(
    sol_id: str,
    host: Optional[str] = None,
    user_id: Optional[Any] = None,
    download: bool = False,
) -> str:
    base = (host or os.environ.get("VERCEL_APP_URL") or DEFAULT_VERCEL_HOST).rstrip("/")
    params: Dict[str, str] = {}
    if download:
        params["download"] = "1"
    if user_id is not None and str(user_id).strip():
        sig_p = sign_solution_card_params(sol_id, user_id, ttl_sec=SOLUTION_TTL_SEC)
        if sig_p:
            params.update(sig_p)
    qs = urllib.parse.urlencode(params)
    return f"{base}/solution/{sol_id}" + (f"?{qs}" if qs else "")


# ---------------------------------------------------------------------------
# Server-Side Khmer-Shaped Parchment PDF Generator (`fpdf2` + `uharfbuzz`)
# ---------------------------------------------------------------------------

def _bundled_khmer_font_paths() -> Dict[str, str]:
    base_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "fonts")
    paths = {
        "regular": os.path.join(base_dir, "KhmerOSBattambang.ttf"),
        "moul": os.path.join(base_dir, "KhmerOSMoul.ttf"),
        "moul_light": os.path.join(base_dir, "KhmerOSMoulLight.ttf"),
        "bold": os.path.join(base_dir, "KhmerUIBold.ttf"),
    }
    return {k: (v if os.path.isfile(v) else "") for k, v in paths.items()}


def _is_safe_external_pdf_url(raw_url: str) -> bool:
    """SSRF guard for optional `PDF_RENDER_URL` (HTTPS only, blocks loopback/private/link-local)."""
    import ipaddress
    import socket
    try:
        u = urllib.parse.urlparse((raw_url or "").strip())
        if u.scheme != "https" or not u.hostname:
            return False
        host = u.hostname.lower()
        if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
            return False
        try:
            ip = ipaddress.ip_address(host)
            return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved)
        except ValueError:
            return True
    except Exception:
        return False


def _render_pdf_via_external_service(html_str: str) -> Optional[bytes]:
    """Optional pixel-identical HTML->PDF hook via `PDF_RENDER_URL` env var (SSRF-guarded)."""
    endpoint = (os.environ.get("PDF_RENDER_URL") or "").strip()
    if not endpoint or not _is_safe_external_pdf_url(endpoint):
        return None
    try:
        import requests
        resp = requests.post(
            endpoint,
            data=html_str.encode("utf-8"),
            headers={"Content-Type": "text/html; charset=utf-8"},
            timeout=(4.0, 20.0),
        )
        if resp.status_code == 200 and resp.content and resp.content.startswith(b"%PDF-"):
            return resp.content
    except Exception as exc:
        print(f"[ExternalPdf Fallback] {type(exc).__name__}", flush=True)
    return None


def generate_solution_pdf_bytes(payload: Dict[str, Any]) -> Optional[bytes]:
    """
    Single-Source-of-Truth A4 portrait parchment PDF generator:
      1) If `PDF_RENDER_URL` (HTTPS, SSRF-safe) is configured -> pixel-identical HTML->PDF via `render_solution_html`.
      2) Otherwise -> anti-clipping pure-Python `fpdf2` + `uharfbuzz` (`set_text_shaping(True)`) with bundled
         `KhmerOSBattambang.ttf` & `KhmerOSMoulLight.ttf`.
         Enforces A4 margins (`14mm top`, `16mm bottom`, `12mm left/right`), footer `ទំព័រ X / Y` outside
         content area, generous Khmer line height (`1.65–1.85× font_size`), and strict pre-draw height checks
         so ZERO boxes, lines, or Khmer stacked glyphs ever clip across page boundaries!
    """
    data = normalize_solution_payload(payload)
    # Priority 1: optional external HTML->PDF service for pixel-identical KaTeX/SVG parity
    if (os.environ.get("PDF_RENDER_URL") or "").strip():
        ext_pdf = _render_pdf_via_external_service(render_solution_html(data))
        if ext_pdf:
            return ext_pdf

    try:
        from fpdf import FPDF

        fonts = _bundled_khmer_font_paths()
        if not fonts["regular"]:
            return None

        subject = data["subject_kh"]
        grade = data["grade_kh"]
        title_line1 = f"លំហាត់{subject}" + (f" {grade}" if grade else "")
        title_line2 = data["subtitle_kh"] or "ដំណោះស្រាយលំហាត់"

        TOP_M = 14.0
        BOT_M = 16.0
        SIDE_M = 12.0

        class _SolPDF(FPDF):
            def header(self):
                self.set_fill_color(248, 244, 234)
                self.rect(0, 0, self.w, self.h, style="F")

            def footer(self):
                # Safe footer placed well outside the content area (y = 285mm on 297mm A4)
                self.set_y(-11.0)
                self.set_font("KhBat", "", 8.5)
                self.set_text_color(100, 92, 78)
                self.cell(0, 6.0, f"ទំព័រ {self.page_no()} / {{nb}}", align="C")

        pdf = _SolPDF(orientation="P", unit="mm", format="A4")
        pdf.alias_nb_pages()
        pdf.set_margins(SIDE_M, TOP_M, SIDE_M)
        pdf.set_auto_page_break(auto=False, margin=BOT_M)
        pdf.set_text_shaping(True)
        pdf.add_font("KhBat", "", fonts["regular"])
        pdf.add_font("KhMoul", "", fonts["moul_light"] or fonts["moul"] or fonts["regular"])
        pdf.add_page()

        content_w = pdf.w - 2 * SIDE_M  # 186mm safe width
        left_x = SIDE_M
        max_content_y = pdf.h - BOT_M  # 281mm safe bottom limit

        # Double-bordered rounded header banner + symmetrical kbach vector accents
        banner_x, banner_y, banner_w, banner_h = 30.0, TOP_M, pdf.w - 60.0, 29.0
        pdf.set_draw_color(45, 45, 45)
        pdf.set_fill_color(250, 246, 236)
        pdf.set_line_width(0.6)
        pdf.rect(banner_x, banner_y, banner_w, banner_h, style="DF", round_corners=True, corner_radius=9)
        pdf.set_line_width(0.3)
        pdf.rect(banner_x + 1.5, banner_y + 1.5, banner_w - 3.0, banner_h - 3.0, style="D", round_corners=True, corner_radius=7.5)
        for side in (-1, 1):
            cx = (banner_x - 7) if side == -1 else (banner_x + banner_w + 7)
            cy = banner_y + banner_h / 2.0
            pdf.set_line_width(0.45)
            pdf.ellipse(cx - 4.5, cy - 4.5, 9, 9, style="D")
            pdf.ellipse(cx - 2.2, cy - 2.2, 4.4, 4.4, style="D")
            pdf.line(cx - (5.5 if side == 1 else 10), cy, cx + (10 if side == 1 else 5.5), cy)

        pdf.set_text_color(26, 26, 26)
        pdf.set_font("KhMoul", "", 14.5)
        pdf.set_xy(banner_x + 4, banner_y + 4.5)
        pdf.cell(banner_w - 8, 10.0, _pdf_safe_math_text(title_line1), align="C")
        pdf.set_font("KhMoul", "", 11.5)
        pdf.set_xy(banner_x + 4, banner_y + 15.0)
        pdf.cell(banner_w - 8, 9.5, _pdf_safe_math_text(title_line2), align="C")
        pdf.set_y(banner_y + banner_h + 7.0)

        def _lh(font_pt: float) -> float:
            # Generous Khmer stacked-glyph line height (~1.82x font size in mm)
            return round(font_pt * 0.3528 * 1.82, 2)

        def _draw_graph_box(x0: float, y0: float, w0: float, h0: float, tab_text: Optional[str]) -> None:
            pdf.set_fill_color(252, 249, 242)
            pdf.set_draw_color(58, 58, 58)
            pdf.set_line_width(0.45)
            pdf.rect(x0, y0, w0, h0, style="DF", round_corners=True, corner_radius=3)
            pdf.set_draw_color(222, 216, 202)
            pdf.set_line_width(0.15)
            gx = x0 + 6.0
            while gx < x0 + w0 - 1.0:
                pdf.line(gx, y0 + 1.0, gx, y0 + h0 - 1.0)
                gx += 6.0
            gy = y0 + 6.0
            while gy < y0 + h0 - 1.0:
                pdf.line(x0 + 1.0, gy, x0 + w0 - 1.0, gy)
                gy += 6.0
            pdf.set_draw_color(58, 58, 58)
            pdf.set_line_width(0.45)
            pdf.rect(x0, y0, w0, h0, style="D", round_corners=True, corner_radius=3)
            if tab_text:
                tab_w = min(w0 - 16.0, 68.0)
                pdf.set_fill_color(250, 246, 236)
                pdf.rect(x0 + 5.0, y0 - 4.8, tab_w, 9.0, style="DF", round_corners=True, corner_radius=2.5)
                pdf.set_font("KhMoul", "", 9.2)
                pdf.set_text_color(30, 30, 30)
                pdf.set_xy(x0 + 5.0, y0 - 4.3)
                pdf.cell(tab_w, 8.0, tab_text, align="C")

        for prob in data["problems"]:
            lbl = _pdf_safe_math_text(prob.get("label_kh") or "")
            q_text = _pdf_safe_math_text(prob.get("problem_kh") or "")
            prefix_lbl = f"[{lbl}] " if lbl else ""

            # Measure question box + step blocks + conclusion box BEFORE drawing
            q_lh = _lh(10.5)
            pdf.set_font("KhBat", "", 10.5)
            q_full = f"{prefix_lbl}លំហាត់៖ {q_text}" if q_text else f"{prefix_lbl}លំហាត់៖"
            q_lines = max(1, len(pdf.multi_cell(content_w - 10.0, q_lh, q_full, dry_run=True, output="LINES")))
            q_box_h = max(15.0, q_lines * q_lh + 8.0)

            s_lh = _lh(10.0)
            pdf.set_font("KhBat", "", 10.0)
            step_blocks: List[Tuple[List[Tuple[str, str, str, float]], float]] = []
            for st in prob.get("steps") or []:
                items: List[Tuple[str, str, str, float]] = []
                b_h = 2.0
                lead = _pdf_safe_math_text(st.get("lead_kh") or "")
                if lead:
                    n_ln = max(1, len(pdf.multi_cell(content_w - 12.0, s_lh, f"• {lead}", dry_run=True, output="LINES")))
                    hh = n_ln * s_lh + 1.5
                    items.append(("lead", f"• {lead}", "", hh))
                    b_h += hh
                for ln in st.get("lines") or []:
                    raw_c = _strip_math_delims(ln.get("content") or "") if ln.get("kind") == "math" else (ln.get("content") or "")
                    txt = _pdf_safe_math_text(raw_c)
                    eq_lbl = _pdf_safe_math_text(ln.get("label") or "")
                    n_ln = max(1, len(pdf.multi_cell(content_w - 30.0, s_lh, txt, dry_run=True, output="LINES")))
                    hh = n_ln * s_lh + 1.5
                    items.append(("line", txt, eq_lbl, hh))
                    b_h += hh
                if items:
                    step_blocks.append((items, b_h))

            f_lh = _lh(10.5)
            pdf.set_font("KhBat", "", 10.5)
            f_raw = _strip_math_delims(prob.get("final_content") or "") if prob.get("final_is_math") else (prob.get("final_content") or "")
            f_sfx = f" {_pdf_safe_math_text(prob.get('final_suffix_kh') or '')}" if prob.get("final_suffix_kh") else ""
            f_txt = f"{_pdf_safe_math_text(prob.get('final_prefix_kh') or 'ដូចនេះ៖')} {_pdf_safe_math_text(f_raw)}{f_sfx}".strip()
            f_lines = max(1, len(pdf.multi_cell(content_w - 32.0, f_lh, f_txt, dry_run=True, output="LINES")))
            f_box_h = f_lines * f_lh + 8.5

            total_steps_h = sum(bh for _, bh in step_blocks)
            total_graph_h = 10.0 + total_steps_h + f_box_h + 7.5
            total_prob_h = q_box_h + 6.5 + 4.5 + total_graph_h + 7.0

            # Anti-clipping rule: start a new page BEFORE drawing if entire problem card fits on one fresh page
            if pdf.get_y() + total_prob_h > max_content_y and total_prob_h <= (max_content_y - TOP_M):
                pdf.add_page()
                pdf.set_y(TOP_M)
            elif pdf.get_y() + q_box_h + 28.0 > max_content_y:
                pdf.add_page()
                pdf.set_y(TOP_M)

            # Draw Question Box
            q_y = pdf.get_y()
            pdf.set_fill_color(253, 251, 245)
            pdf.set_draw_color(58, 58, 58)
            pdf.set_line_width(0.45)
            pdf.rect(left_x, q_y, content_w, q_box_h, style="DF", round_corners=True, corner_radius=3)
            pdf.set_font("KhBat", "", 10.5)
            pdf.set_text_color(31, 31, 31)
            pdf.set_xy(left_x + 5.0, q_y + 4.0)
            pdf.multi_cell(content_w - 10.0, q_lh, q_full, align="L")
            pdf.set_y(q_y + q_box_h + 7.0)

            # Chunk step_blocks into page-fitting graph boxes so NO step block or conclusion box splits mid-line!
            remaining_blocks = list(step_blocks)
            first_slice = True
            while True:
                box_top_y = pdf.get_y() + 4.0
                avail_h = max_content_y - box_top_y
                slice_blocks: List[Tuple[List[Tuple[str, str, str, float]], float]] = []
                used_h = 9.0
                while remaining_blocks:
                    blk_h = remaining_blocks[0][1]
                    reserve_end = (f_box_h + 7.0) if len(remaining_blocks) == 1 else 6.0
                    if slice_blocks and (used_h + blk_h + reserve_end > avail_h):
                        break
                    slice_blocks.append(remaining_blocks.pop(0))
                    used_h += blk_h
                include_final = (not remaining_blocks) and (used_h + f_box_h + 7.0 <= avail_h or not slice_blocks)
                box_h = used_h + (f_box_h + 7.0 if include_final else 4.0)
                box_h = min(box_h, max_content_y - box_top_y)

                tab_lbl = "ដំណោះស្រាយ (Solution)" if first_slice else (f"ដំណោះស្រាយ ({lbl} — ត)" if lbl else "ដំណោះស្រាយ (ត)")
                _draw_graph_box(left_x, box_top_y, content_w, max(26.0, box_h), tab_lbl)
                cur_y = box_top_y + 7.5
                pdf.set_font("KhBat", "", 10.0)
                pdf.set_text_color(31, 31, 31)
                for items, _bh in slice_blocks:
                    for kind, txt, eq_lbl, hh in items:
                        x_pad = left_x + (5.0 if kind == "lead" else 11.0)
                        w_use = content_w - (12.0 if kind == "lead" else 30.0)
                        pdf.set_xy(x_pad, cur_y)
                        pdf.multi_cell(w_use, s_lh, txt, align="L")
                        if eq_lbl:
                            pdf.set_xy(left_x + content_w - 20.0, cur_y)
                            pdf.cell(15.0, s_lh, eq_lbl, align="R")
                        cur_y += hh
                    cur_y += 1.5

                if include_final:
                    fb_w = min(content_w - 16.0, max(76.0, pdf.get_string_width(f_txt) + 22.0))
                    fb_x = left_x + (content_w - fb_w) / 2.0
                    fb_y = cur_y + 2.0
                    pdf.set_fill_color(253, 251, 245)
                    pdf.set_draw_color(45, 45, 45)
                    pdf.set_line_width(0.55)
                    pdf.rect(fb_x, fb_y, fb_w, f_box_h, style="DF")
                    pdf.set_line_width(0.25)
                    pdf.rect(fb_x + 1.2, fb_y + 1.2, fb_w - 2.4, f_box_h - 2.4, style="D")
                    pdf.set_xy(fb_x + 4.0, fb_y + 4.0)
                    pdf.set_font("KhBat", "", 10.5)
                    pdf.multi_cell(fb_w - 8.0, f_lh, f_txt, align="C")
                    pdf.set_y(box_top_y + max(26.0, box_h) + 7.0)
                    break

                # Continue cleanly onto next page without slicing any step or border!
                first_slice = False
                pdf.add_page()
                pdf.set_y(TOP_M)

        out = bytes(pdf.output())
        return out if out.startswith(b"%PDF-") and len(out) > 200 else None
    except Exception as exc:
        print(f"[SolutionPdf Fallback] {type(exc).__name__}: {exc}", flush=True)
        return None


def _prepare_vision_image(image_bytes: bytes, image_mime: str) -> Tuple[bytes, str]:
    """
    Preserves full crispness for nested radical overbars (`\\sqrt{2+\\sqrt{3}}`):
    keeps original bytes untouched when <= 2 MB; only downscales > 2 MB lazily via PIL (<=1600px, q=90).
    """
    if not image_bytes or len(image_bytes) <= 2 * 1024 * 1024:
        return image_bytes, image_mime or "image/jpeg"
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(image_bytes))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        max_side = 1600
        if max(im.size) > max_side:
            im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=90, optimize=True)
        return buf.getvalue(), "image/jpeg"
    except Exception:
        return image_bytes, image_mime or "image/jpeg"


# ---------------------------------------------------------------------------
# PNG Rendering Reusing Existing Repo Zero-Binary Screenshot Pipeline
# ---------------------------------------------------------------------------

def render_solution_card_to_png(sol_id: str, timeout: int = 20) -> Optional[bytes]:
    """Renders `/solution/<sol_id>` via existing zero-binary screenshot engines."""
    try:
        import requests
        import renderer as _ren

        card_url = build_solution_card_url(sol_id)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        }

        try:
            r = requests.get(f"https://image.thum.io/get/fullpage/width/920/noanimate/{card_url}", headers=headers, timeout=min(timeout, 16))
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                return _ren.auto_crop_png_card(r.content)
        except Exception:
            pass

        try:
            qs = urllib.parse.urlencode({
                "url": card_url,
                "screenshot": "true",
                "embed": "screenshot.url",
                "element": "#solution-card",
                "viewport.width": "920",
                "viewport.deviceScaleFactor": "2",
                "waitForTimeout": "900",
            })
            r = requests.get(f"https://api.microlink.io/?{qs}", headers=headers, timeout=14)
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                return _ren.auto_crop_png_card(r.content)
        except Exception:
            pass

        try:
            r = requests.get(f"https://mini.s-shot.ru/1024x768/PNG/920/?{card_url}", headers=headers, timeout=12)
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                return _ren.auto_crop_png_card(r.content)
        except Exception:
            pass
    except Exception as exc:
        print(f"[SolutionCardPng Fallback] {exc}")
    return None


# ---------------------------------------------------------------------------
# Structured Gemini Solver (AQ. + AIza Rotation, UTF-8 Safe, Multi-Problem)
# ---------------------------------------------------------------------------

def _extract_json_dict(raw_txt: str) -> Optional[Dict[str, Any]]:
    s = str(raw_txt or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(s[start:end + 1])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def solve_to_unified_payload(
    prompt: str = "",
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/jpeg",
    timeout_sec: Tuple[float, float] = (5.0, 32.0),
    section_filter: str = "",
    remaining_sections: Optional[List[str]] = None,
) -> Tuple[bool, Dict[str, Any], str]:
    """Single Gemini REST call producing validated single- or multi-problem JSON across ALL subjects."""
    import requests
    import gemini_key_manager as _gkm

    keys = _gkm.get_ordered_keys()
    if not keys:
        return False, {}, "No healthy Gemini API keys"

    models = ("gemini-2.5-flash", "gemini-3-flash-preview", "gemini-3.1-flash-lite")
    user_parts: List[Dict[str, Any]] = []
    if image_bytes:
        clean_bytes, clean_mime = _prepare_vision_image(image_bytes, image_mime or "image/jpeg")
        user_parts.append({
            "inlineData": {
                "mimeType": clean_mime,
                "data": base64.b64encode(clean_bytes).decode("ascii"),
            }
        })
    user_text = _nfc(prompt) or "សូមដោះស្រាយលំហាត់ក្នុងរូបភាពនេះឱ្យបានត្រឹមត្រូវ និងលម្អិត។"
    if remaining_sections:
        rem_clean = _norm_remaining_sections(remaining_sections)
        user_text += "\nផ្នែកបន្ទាប់ដែលត្រូវដោះស្រាយ៖ " + ", ".join(rem_clean[:12])
    elif section_filter:
        user_text += f"\nសូមដោះស្រាយតែផ្នែក/លំហាត់៖ {section_filter}"
    user_parts.append({"text": user_text})

    sys_prompt = build_solution_system_prompt(section_filter=section_filter, remaining_sections=_norm_remaining_sections(remaining_sections))
    last_err = ""
    t_deadline = time.monotonic() + 44.0
    for model in models:
        if time.monotonic() >= t_deadline - 3.0:
            break
        is_lite = "-lite" in model
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.1,
            "maxOutputTokens": 16384 if not is_lite else 8192,
            "responseMimeType": "application/json",
        }
        if not is_lite:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 1536}

        for k in keys:
            if time.monotonic() >= t_deadline - 3.0:
                break
            if _gkm.is_model_key_in_cooldown(model, k):
                continue
            urls = [f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={k}"]
            if k.startswith("AQ."):
                urls.append(f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent?key={k}")
            for url in urls:
                payload = {
                    "systemInstruction": {"parts": [{"text": sys_prompt}]},
                    "contents": [{"role": "user", "parts": user_parts}],
                    "generationConfig": dict(gen_cfg),
                }
                try:
                    rem = max(5.0, min(timeout_sec[1], t_deadline - time.monotonic()))
                    resp = requests.post(
                        url,
                        headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                        json=payload,
                        timeout=(timeout_sec[0], rem),
                    )
                    if resp.status_code == 400 and "thinkingConfig" in payload.get("generationConfig", {}):
                        payload["generationConfig"].pop("thinkingConfig", None)
                        resp = requests.post(
                            url,
                            headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                            json=payload,
                            timeout=(timeout_sec[0], max(5.0, rem - 1.5)),
                        )
                    if resp.status_code != 200:
                        # ROOT-CAUSE FIX: gemini_key_manager.report_model_key_error expects `error_text=` (NOT `err_text=`!)
                        _gkm.report_model_key_error(model, k, status_code=resp.status_code, error_text=str(resp.text or "")[:120])
                        last_err = f"{model}:HTTP{resp.status_code}"
                        continue
                    raw_b = getattr(resp, "content", None)
                    data = json.loads(raw_b.decode("utf-8", errors="replace")) if isinstance(raw_b, (bytes, bytearray)) and raw_b else (resp.json() or {})
                    parts_txt = [
                        str(p["text"])
                        for cand in (data.get("candidates") or [])
                        for p in ((cand.get("content") or {}).get("parts") or [])
                        if isinstance(p, dict) and p.get("text") and not p.get("thought")
                    ]
                    parsed = _extract_json_dict("\n".join(parts_txt))
                    if parsed and (parsed.get("problems") or parsed.get("steps") or parsed.get("final_content")):
                        return True, normalize_solution_payload(parsed), ""
                    last_err = f"{model}:InvalidJSON"
                except Exception as exc:
                    import traceback
                    tb_last = traceback.extract_tb(exc.__traceback__)[-1] if exc.__traceback__ else None
                    loc = f"{os.path.basename(tb_last.filename)}:{tb_last.lineno}" if tb_last else "unknown"
                    safe_msg = re.sub(r"(AIza|AQ\.)[A-Za-z0-9_\-\.]+", "***", str(exc))[:140]
                    print(f"[SolveNextErr] model={model} exc_type={type(exc).__name__} msg={safe_msg} loc={loc}", flush=True)
                    last_err = f"{model}:{type(exc).__name__}"
    return False, {}, last_err or "solve_failed"


# ---------------------------------------------------------------------------
# Single Clean Reply Helpers + Batch Continuation (`solve_next:<job_id>`)
# ---------------------------------------------------------------------------

def _make_card_open_button(card_url: str, chat_id: int) -> Dict[str, Any]:
    """Uses Telegram in-app `web_app` button in private chats (no external `↗`), `url` fallback in groups."""
    if int(chat_id or 0) > 0:
        return {"text": "📄 បើកកាត & ទាញយក PDF", "web_app": {"url": card_url}}
    return {"text": "📄 បើកកាត & ទាញយក PDF", "url": card_url}


def _safe_pdf_filename(subject_kh: str, grade_kh: str = "", is_full: bool = False) -> str:
    subj_map = {
        "គណិតវិទ្យា": "math", "រូបវិទ្យា": "physics", "គីមីវិទ្យា": "chemistry",
        "ជីវវិទ្យា": "biology", "ភាសាខ្មែរ": "khmer", "ភាសាអង់គ្លេស": "english",
        "ប្រវត្តិវិទ្យា": "history", "ភូមិវិទ្យា": "geography", "ព័ត៌មានវិទ្យា": "it",
    }
    s_slug = subj_map.get(_nfc(subject_kh), "solution")
    digits = re.sub(r"[^0-9]", "", _nfc(grade_kh).translate(str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")))
    suffix = "_full" if is_full else ""
    return f"solution_{s_slug}_grade{digits}{suffix}.pdf" if digits else f"solution_{s_slug}{suffix}.pdf"


def _solve_all_problems_auto(
    prompt: str = "",
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/jpeg",
    section_filter: str = "",
    initial_remaining: Optional[List[str]] = None,
    initial_solved: Optional[List[Dict[str, Any]]] = None,
    locked_meta: Optional[Dict[str, str]] = None,
    on_progress: Optional[Callable[[int, List[str]], None]] = None,
    max_wall_sec: float = 44.0,
    max_batches: int = 5,
) -> Tuple[bool, Dict[str, Any], str]:
    """
    Auto-Complete Solver Loop (1 single PDF + 1 card in a single turn whenever possible!):
      - Calls `solve_to_unified_payload` starting with full sheet (or remaining sections).
      - If `has_more=true` and wall-clock budget allows, continues internally without forcing
        the user to tap `solve_next` repeatedly!
      - Locks `subject_kh`, `grade_kh` (normalized!), and deduplicates `problems[]` by `label_kh`.
    """
    t_end = time.monotonic() + max_wall_sec
    batches: List[Dict[str, Any]] = []
    meta = dict(locked_meta or {})
    if initial_solved:
        batches.append({
            "subject_kh": meta.get("subject_kh") or "គណិតវិទ្យា",
            "grade_kh": meta.get("grade_kh") or "",
            "subtitle_kh": meta.get("subtitle_kh") or "ដំណោះស្រាយលំហាត់",
            "problems": list(initial_solved),
            "has_more": bool(initial_remaining),
            "remaining_sections": list(initial_remaining or []),
        })

    rem = _norm_remaining_sections(initial_remaining) if initial_remaining else None
    last_err = ""

    for batch_idx in range(max_batches):
        if batch_idx > 0 and time.monotonic() >= t_end - 8.0:
            break
        ok, payload, err = solve_to_unified_payload(
            prompt=prompt,
            image_bytes=image_bytes,
            image_mime=image_mime,
            section_filter=(section_filter if batch_idx == 0 and not rem else ""),
            remaining_sections=rem,
        )
        if not ok:
            last_err = err
            # If user explicitly tapped `solve_next` and even the first new call failed, surface the error + retry button!
            if batch_idx == 0 and initial_solved:
                return False, {}, err
            if batches:
                break
            return False, {}, err

        batches.append(payload)
        merged = merge_solution_batches(batches, locked_meta=meta)
        # Lock canonical metadata from Batch 1
        meta["subject_kh"] = merged["subject_kh"]
        meta["grade_kh"] = merged["grade_kh"]
        meta["subtitle_kh"] = merged["subtitle_kh"]

        if not merged.get("has_more") or not merged.get("remaining_sections"):
            return True, merged, ""

        new_rem = _norm_remaining_sections(merged["remaining_sections"])
        # Guard against stuck loops returning identical remaining list
        if rem is not None and new_rem == rem:
            return True, merged, ""
        rem = new_rem

        if on_progress is not None:
            try:
                on_progress(len(merged["problems"]), rem)
            except Exception:
                pass

    if batches:
        return True, merge_solution_batches(batches, locked_meta=meta), last_err
    return False, {}, last_err or "solve_failed"


def _send_or_update_status(bot: Any, chat_id: int, message_id: Optional[int], status_msg_id: Optional[int], text: str) -> Optional[int]:
    """
    Single status message lifecycle:
      - First call sends ONE waiting message using `send_message_with_id` (since `TelegramBot.send_message` returns bool!).
      - Subsequent calls edit THAT exact message in place via `editMessageText`.
      - Quietly ignores "message is not modified" and NEVER falls back to `sendMessage` on edit failure!
    """
    if status_msg_id and hasattr(bot, "edit_message_text"):
        try:
            bot.edit_message_text(chat_id, status_msg_id, text, parse_mode="HTML")
        except Exception as exc:
            if "message is not modified" not in str(exc).lower():
                print(f"[SolveStatusEdit Warn] {type(exc).__name__}", flush=True)
        return status_msg_id
    if status_msg_id:
        return status_msg_id
    try:
        if hasattr(bot, "send_message_with_id"):
            mid = bot.send_message_with_id(chat_id, text, reply_to_message_id=message_id, parse_mode="HTML")
            if isinstance(mid, int) and mid > 0:
                return mid
            return None
        res = bot.send_message(chat_id, text, reply_to_message_id=message_id, parse_mode="HTML")
        if isinstance(res, dict) and isinstance(res.get("message_id"), int):
            return res["message_id"]
        if isinstance(res, int) and not isinstance(res, bool) and res > 0:
            return res
    except Exception:
        pass
    return None


def _delete_status_quietly(bot: Any, chat_id: int, status_msg_id: Optional[int]) -> None:
    if not status_msg_id:
        return
    try:
        if hasattr(bot, "delete_message"):
            bot.delete_message(chat_id, status_msg_id)
    except Exception:
        pass


def send_unified_solution_reply(
    bot: Any,
    chat_id: int,
    payload: Dict[str, Any],
    message_id: Optional[int] = None,
    png_renderer: Optional[Callable[[str], Optional[bytes]]] = None,
    continue_job_id: Optional[str] = None,
    user_id: Optional[Any] = None,
    send_pdf: bool = True,
) -> bool:
    """
    Delivers ONE clean Telegram solution reply:
      - Saves full (or combined) payload to `/solution/<id>` with HMAC auth when lock enabled
      - Generates real Khmer-shaped A4 parchment `.pdf` (`fpdf2` + `uharfbuzz`) and sends directly
        via `bot.send_document(...)` when available (NO broken `□□□` Khmer boxes!)
      - Attaches in-app `web_app` Mini App button (`url` fallback in groups) + `➡️ ដោះស្រាយផ្នែកបន្ទាប់`
      - Falls back cleanly to readable Unicode Telegram HTML text (NO raw LaTeX!) if PDF unavailable.
    """
    data = normalize_solution_payload(payload)
    sol_id = save_solution_card(data, owner_user_id=(user_id if user_id is not None else chat_id))
    card_url = build_solution_card_url(sol_id, user_id=(user_id if user_id is not None else chat_id))

    buttons: List[List[Dict[str, Any]]] = [
        [_make_card_open_button(card_url, chat_id)]
    ]
    if continue_job_id and data["has_more"] and data["remaining_sections"]:
        buttons.append([{"text": "➡️ ដោះស្រាយផ្នែកបន្ទាប់", "callback_data": f"solve_next:{continue_job_id}"}])
    markup = {"inline_keyboard": buttons}

    title_line = f"លំហាត់{data['subject_kh']}" + (f" {data['grade_kh']}" if data["grade_kh"] else "")

    # Custom PNG renderer hook (kept for backward compatibility with existing tests/callers)
    if png_renderer is not None:
        png_bytes = None
        try:
            png_bytes = png_renderer(sol_id)
        except Exception as exc:
            print(f"[SolutionTemplateFallback] err=png_render:{exc}")
        if png_bytes:
            try:
                bot.send_chat_action(chat_id, "upload_photo")
            except Exception:
                pass
            caption = f"📐 {title_line} — ដំណោះស្រាយលំហាត់"
            if data["has_more"] and data["remaining_sections"]:
                caption += f"\n➡️ ផ្នែកនៅសល់៖ {', '.join(data['remaining_sections'][:8])}"
            try:
                ok_p = bot.send_photo(chat_id, png_bytes, caption=caption[:1024], reply_to_message_id=message_id, reply_markup=markup)
            except TypeError:
                ok_p = bot.send_photo(chat_id, png_bytes, caption=caption[:1024], reply_to_message_id=message_id)
            if ok_p:
                return True

    # Priority 1: Real Khmer-shaped `.pdf` sent directly via Telegram sendDocument
    if send_pdf and hasattr(bot, "send_document"):
        pdf_bytes = generate_solution_pdf_bytes(data)
        if pdf_bytes:
            is_full = not (data["has_more"] and data["remaining_sections"])
            fname = _safe_pdf_filename(data["subject_kh"], data["grade_kh"], is_full=is_full)
            n_probs = len(data["problems"])
            cap = f"📐 <b>{_html.escape(title_line)}</b> — {n_probs} លំហាត់ ({'ពេញលេញ' if is_full else 'ផ្នែក'})"
            if data["has_more"] and data["remaining_sections"]:
                cap += f"\n➡️ <i>ផ្នែកនៅសល់៖</i> {_html.escape(', '.join(data['remaining_sections'][:8]))}"
            try:
                bot.send_chat_action(chat_id, "upload_document")
            except Exception:
                pass
            try:
                ok_doc = bot.send_document(
                    chat_id, pdf_bytes, filename=fname, caption=cap[:1024],
                    reply_to_message_id=message_id, reply_markup=markup, parse_mode="HTML",
                )
            except TypeError:
                ok_doc = bot.send_document(chat_id, pdf_bytes, filename=fname, caption=cap[:1024], reply_to_message_id=message_id)
            if ok_doc:
                return True

    # Clean Unicode-formatted Telegram HTML fallback (NO raw LaTeX!)
    tg_html = format_solution_telegram_html(data)
    chunks = chunk_html_safe(tg_html, max_len=3800)
    for idx, chunk in enumerate(chunks):
        rm = markup if idx == len(chunks) - 1 else None
        try:
            if rm is not None:
                bot.send_message(chat_id, chunk, reply_to_message_id=(message_id if idx == 0 else None), reply_markup=rm, parse_mode="HTML")
            else:
                bot.send_message(chat_id, chunk, reply_to_message_id=(message_id if idx == 0 else None), parse_mode="HTML")
        except TypeError:
            bot.send_message(chat_id, chunk, reply_to_message_id=(message_id if idx == 0 else None))
    return True


def _check_access_allowed(user_id: Any) -> bool:
    try:
        import access_control as _ac
        if not _ac.is_access_lock_enabled():
            return True
        if _ac.is_owner(user_id):
            return True
        return bool(_ac.is_user_approved(user_id))
    except Exception:
        return False


def dispatch_solve_card_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    update_id: Optional[int] = None,
    extra_args: str = "",
    from_force_reply: bool = False,
    user_id: Optional[int] = None,
) -> bool:
    """Handles `/solve_card` (text, photo, document, reply-to-photo, or section filter) in one clean reply."""
    if user_id is not None and not _check_access_allowed(user_id):
        bot.send_message(
            chat_id,
            "🔒 មុខងារ <code>/solve_card</code> ត្រូវបានចាក់សោ — សូមវាយ <code>/unlock &lt;លេខកូដ&gt;</code> ជាមុន។",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    if not is_unified_solution_enabled():
        bot.send_message(chat_id, "ℹ️ មុខងារ Unified Solution Template ត្រូវបានបិទបណ្ដោះអាសន្ន។", reply_to_message_id=message_id)
        return True

    # Atomic `update_id` guard (distinct key `tg:solve_upd:{id}` so bot_core's outer dedup never self-blocks!)
    if update_id is not None:
        try:
            import pc_queue_adapter as _pqa_d
            if not _pqa_d.claim_telegram_update_once(f"solve_upd:{update_id}", ttl_sec=300):
                print(f"[SolveCard Dedup] Skipping duplicate update_id={update_id}", flush=True)
                return True
        except Exception:
            pass

    try:
        cmd_body = re.sub(r"^/(?:solve_card|card|solve)(?:@\w+)?\s*", "", _nfc(raw_text), flags=re.IGNORECASE).strip()
        arg_source = _nfc(extra_args) if _nfc(extra_args) else cmd_body
        arg_kind, arg_val = parse_section_filter(arg_source)
        section_filter = arg_val if arg_kind == "filter" else ""
        clean_prompt = arg_val if arg_kind == "prompt" else ""

        img_bytes: Optional[bytes] = None
        img_mime = "image/jpeg"
        src_file_id = ""

        src_photo = photo or ((reply_to_msg or {}).get("photo") if isinstance(reply_to_msg, dict) else None)
        src_doc = document or ((reply_to_msg or {}).get("document") if isinstance(reply_to_msg, dict) else None)
        if src_photo and isinstance(src_photo, list):
            src_file_id = str(src_photo[-1].get("file_id") or "")
            if src_file_id:
                img_bytes = bot.get_file_bytes(src_file_id)
        elif isinstance(src_doc, dict) and str(src_doc.get("mime_type") or "").startswith("image/"):
            src_file_id = str(src_doc.get("file_id") or "")
            if src_file_id:
                img_bytes = bot.get_file_bytes(src_file_id)
                img_mime = str(src_doc.get("mime_type") or "image/jpeg")

        # Also support replying to a text exercise message
        if not clean_prompt and not img_bytes and isinstance(reply_to_msg, dict):
            rep_txt = _nfc(reply_to_msg.get("text") or reply_to_msg.get("caption") or "")
            if rep_txt:
                clean_prompt = rep_txt

        if not clean_prompt and not img_bytes:
            bot.send_message(
                chat_id,
                "📐 <b>កាតដំណោះស្រាយលំហាត់គ្រប់មុខវិជ្ជា</b>\n\n"
                "សូមផ្ញើ <code>/solve_card &lt;លំហាត់&gt;</code>, ផ្ញើរូបភាពលំហាត់/វិញ្ញាសាភ្ជាប់ Caption "
                "<code>/solve_card</code> ឬ <code>/solve_card IV</code> ដើម្បីជ្រើសផ្នែក។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True

        try:
            bot.send_chat_action(chat_id, "typing")
        except Exception:
            pass

        status_mid_box: List[Optional[int]] = [None]
        status_sent_once: List[bool] = [False]

        def _on_prog(done_cnt: int, rem_list: List[str]) -> None:
            tot_est = done_cnt + len(rem_list)
            msg_txt = f"⏳ កំពុងដោះស្រាយលំហាត់ទាំងអស់... (បាន <b>{done_cnt}/{tot_est}</b>)"
            if status_sent_once[0] and not status_mid_box[0]:
                return
            status_sent_once[0] = True
            status_mid_box[0] = _send_or_update_status(
                bot, chat_id, message_id, status_mid_box[0], msg_txt,
            )

        ok, payload, err = _solve_all_problems_auto(
            prompt=clean_prompt,
            image_bytes=img_bytes,
            image_mime=img_mime,
            section_filter=section_filter,
            on_progress=_on_prog,
            max_wall_sec=44.0,
        )
        _delete_status_quietly(bot, chat_id, status_mid_box[0])
        if not ok:
            print(f"[SolutionTemplateFallback] err={err}")
            bot.send_message(
                chat_id,
                f"⚠️ មិនអាចដោះស្រាយលំហាត់បានទេ៖ {_safe_err_html(err)}",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True

        cont_job_id = None
        if payload.get("has_more") and payload.get("remaining_sections") and src_file_id:
            cont_job_id = save_solve_job(
                file_id=src_file_id,
                image_mime=img_mime,
                prompt_text=clean_prompt,
                remaining_sections=list(payload["remaining_sections"]),
                chat_id=chat_id,
                owner_uid=user_id,
                subject_hint=str(payload.get("subject_kh") or ""),
                solved_problems=list(payload.get("problems") or []),
                grade_kh=str(payload.get("grade_kh") or ""),
                subtitle_kh=str(payload.get("subtitle_kh") or "ដំណោះស្រាយលំហាត់"),
            )

        send_unified_solution_reply(
            bot,
            chat_id=chat_id,
            payload=payload,
            message_id=message_id,
            continue_job_id=cont_job_id,
            user_id=user_id,
        )
        return True
    except Exception as exc:
        print(f"[SolutionTemplateFallback] err={type(exc).__name__}: {exc}")
        bot.send_message(
            chat_id,
            f"⚠️ មុខងារដោះស្រាយលំហាត់មានបញ្ហាបណ្ដោះអាសន្ន៖ {_safe_err_html(f'{type(exc).__name__}: {exc}')}",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True


def _retry_solve_next_markup(job_id: str) -> Dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": "🔄 សាកដោះស្រាយផ្នែកបន្ទាប់ម្ដងទៀត", "callback_data": f"solve_next:{job_id}"}]
        ]
    }


def handle_solve_next_callback(
    bot: Any,
    cq_id: str,
    chat_id: int,
    message_id: Optional[int],
    data: str,
    user_id: Optional[int] = None,
) -> bool:
    """Synchronous callback handler for `solve_next:<job_id>` (enforces access_control.py, keeps retry button, merges full PDF!)."""
    if not _check_access_allowed(user_id):
        try:
            bot.answer_callback_query(cq_id, text="🔒 មុខងារនេះត្រូវបានចាក់សោ — សូមវាយ /unlock ជាមុន។", show_alert=True)
        except TypeError:
            bot.answer_callback_query(cq_id, text="🔒 មុខងារនេះត្រូវបានចាក់សោ។")
        except Exception:
            pass
        return True

    job_id = str(data or "").split(":", 1)[1].strip().lower() if ":" in str(data or "") else ""
    try:
        bot.answer_callback_query(cq_id, text="⏳ កំពុងដោះស្រាយផ្នែកបន្ទាប់...")
    except Exception:
        pass

    job = load_solve_job(job_id)
    if not job:
        bot.send_message(
            chat_id,
            "⚠️ វគ្គដោះស្រាយបន្តនេះបានផុតកំណត់ហើយ — សូមផ្ញើរូបភាពវិញ្ញាសាម្ដងទៀតជាមួយ <code>/solve_card</code>។",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    rem = _norm_remaining_sections(job.get("remaining_sections"))
    fid = str(job.get("file_id") or "")
    if not fid or not rem:
        bot.send_message(chat_id, "✅ បានដោះស្រាយគ្រប់ផ្នែករួចរាល់ហើយ!", reply_to_message_id=message_id)
        return True

    retry_markup = _retry_solve_next_markup(job_id)
    try:
        img_bytes = bot.get_file_bytes(fid)
        if not img_bytes:
            bot.send_message(
                chat_id,
                "⚠️ មិនអាចទាញយករូបភាពដើមពី Telegram បានទេ — សូមចុចសាកម្ដងទៀត។",
                reply_to_message_id=message_id,
                reply_markup=retry_markup,
                parse_mode="HTML",
            )
            return True

        locked_meta = {
            "subject_kh": str(job.get("subject_hint") or ""),
            "grade_kh": str(job.get("grade_kh") or ""),
            "subtitle_kh": str(job.get("subtitle_kh") or "ដំណោះស្រាយលំហាត់"),
        }
        status_mid_box: List[Optional[int]] = [None]
        status_sent_once_cb: List[bool] = [False]

        def _on_prog_cb(done_cnt: int, rem_list: List[str]) -> None:
            tot_est = done_cnt + len(rem_list)
            msg_txt = f"⏳ កំពុងដោះស្រាយផ្នែកបន្ទាប់... (បាន <b>{done_cnt}/{tot_est}</b>)"
            if status_sent_once_cb[0] and not status_mid_box[0]:
                return
            status_sent_once_cb[0] = True
            status_mid_box[0] = _send_or_update_status(
                bot, chat_id, message_id, status_mid_box[0], msg_txt,
            )

        ok, combined_payload, err = _solve_all_problems_auto(
            prompt=str(job.get("prompt_text") or ""),
            image_bytes=img_bytes,
            image_mime=str(job.get("image_mime") or "image/jpeg"),
            initial_remaining=rem,
            initial_solved=list(job.get("solved_problems") or []),
            locked_meta=locked_meta,
            on_progress=_on_prog_cb,
            max_wall_sec=44.0,
        )
        _delete_status_quietly(bot, chat_id, status_mid_box[0])
        if not ok:
            bot.send_message(
                chat_id,
                f"⚠️ មិនអាចដោះស្រាយផ្នែកបន្ទាប់បានទេ៖ {_safe_err_html(err)}",
                reply_to_message_id=message_id,
                reply_markup=retry_markup,
                parse_mode="HTML",
            )
            return True

        combined_probs = list(combined_payload.get("problems") or [])

        next_job_id = None
        if combined_payload.get("has_more") and combined_payload.get("remaining_sections"):
            next_job_id = save_solve_job(
                file_id=fid,
                image_mime=str(job.get("image_mime") or "image/jpeg"),
                prompt_text=str(job.get("prompt_text") or ""),
                remaining_sections=list(combined_payload["remaining_sections"]),
                chat_id=chat_id,
                owner_uid=user_id,
                subject_hint=str(combined_payload.get("subject_kh") or job.get("subject_hint") or ""),
                solved_problems=combined_probs,
                grade_kh=str(combined_payload.get("grade_kh") or ""),
                subtitle_kh=str(combined_payload.get("subtitle_kh") or job.get("subtitle_kh") or "ដំណោះស្រាយលំហាត់"),
            )

        send_unified_solution_reply(
            bot,
            chat_id=chat_id,
            payload=combined_payload,
            message_id=message_id,
            continue_job_id=next_job_id,
            user_id=user_id,
        )
    except Exception as exc:
        import traceback
        tb_last = traceback.extract_tb(exc.__traceback__)[-1] if exc.__traceback__ else None
        loc = f"{os.path.basename(tb_last.filename)}:{tb_last.lineno}" if tb_last else "unknown"
        print(f"[SolveNextErr] model=callback exc_type={type(exc).__name__} msg={str(exc)[:140]} loc={loc}", flush=True)
        bot.send_message(
            chat_id,
            f"⚠️ មានបញ្ហាពេលដោះស្រាយផ្នែកបន្ទាប់៖ {_safe_err_html(f'{type(exc).__name__}: {exc}')}",
            reply_to_message_id=message_id,
            reply_markup=retry_markup,
            parse_mode="HTML",
        )
    return True

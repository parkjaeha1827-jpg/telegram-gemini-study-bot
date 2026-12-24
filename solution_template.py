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
        "  * DUPLICATE SECTION LABELS (e.g., 'VII.' appearing TWICE on the same exam sheet): NEVER skip either! "
        "Label them distinctly such as 'VII.ក', 'VII.ខ' and 'VII (ទី២).ក', 'VII (ទី២).ខ', 'VII (ទី២).ឃ'.\n"
        "- Subject adaptation (keep the exact same • bullet + ដូចនេះ៖ structure across ALL subjects!):\n"
        "  * គណិតវិទ្យា: តាមបម្រាប់៖ -> តាមលក្ខណៈ/រូបមន្ត៖ -> ដោយសារ... គេបាន៖ -> នាំឱ្យយើងទាញបាន៖, label equations (1), (2), set final_suffix_kh='(ពិត)' for proofs (empty for numeric/MCQ answers).\n"
        "  * រូបវិទ្យា / គីមីវិទ្យា: តាមបម្រាប់៖ (data + SI units) -> តាមរូបមន្ត៖ -> ជំនួសលេខ/គណនា៖ -> ដូចនេះ៖ (final value + unit).\n"
        "  * ភាសាខ្មែរ / ជីវវិទ្យា / ប្រវត្តិ / ភូមិ / សីលធម៌ / អង់គ្លេស / ព័ត៌មានវិទ្យា: តាមប្រធាន/បម្រាប់៖ -> វិភាគ/ដំណោះស្រាយតាមចំណុច៖ -> សរុបគំនិត៖ -> ដូចនេះ៖.\n"
        "- Escape LaTeX backslashes properly inside JSON strings (e.g. \"\\\\frac{a}{b}\").\n"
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


def normalize_solution_payload(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Normalizes both NEW multi-problem JSON (`problems[]`) and LEGACY single-problem JSON
    into a unified NFC-safe dict. Mirrors `problems[0]` fields at top level for 100%
    backward compatibility with callers/tests reading `problem_kh` / `steps` / `final_content`.
    """
    src = raw if isinstance(raw, dict) else {}
    subject_kh = _nfc(src.get("subject_kh") or "គណិតវិទ្យា")[:40] or "គណិតវិទ្យា"
    grade_kh = _nfc(src.get("grade_kh") or "")[:24]
    subtitle_kh = _nfc(src.get("subtitle_kh") or "ដំណោះស្រាយលំហាត់")[:60] or "ដំណោះស្រាយលំហាត់"

    raw_problems = src.get("problems")
    norm_problems: List[Dict[str, Any]] = []
    if isinstance(raw_problems, list) and raw_problems:
        for idx, item in enumerate(raw_problems[:24], start=1):
            if isinstance(item, dict):
                norm_problems.append(_normalize_single_problem(item, default_label=str(idx)))
    if not norm_problems:
        # Backward compatibility: single-problem JSON at root
        norm_problems.append(_normalize_single_problem(src, default_label=""))

    remaining_sections = [
        _nfc(x)[:48]
        for x in (src.get("remaining_sections") or [])
        if _nfc(x)
    ][:30]
    has_more = bool(src.get("has_more", False) or remaining_sections)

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


def render_solution_html(payload: Dict[str, Any]) -> str:
    """
    Renders a self-contained HTML/CSS/SVG + KaTeX solution card matching the exact
    Cambodian parchment study-sheet layout for 1 or many problems. 100% XSS-safe.
    """
    data = normalize_solution_payload(payload)
    subject = data["subject_kh"]
    grade = data["grade_kh"]
    title_line1 = f"លំហាត់{subject}" + (f" {grade}" if grade else "")
    title_line2 = data["subtitle_kh"] or "ដំណោះស្រាយលំហាត់"
    problems = data["problems"]
    multi = len(problems) >= 2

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
        more_note = f'<div class="more-note">➡️ ផ្នែកនៅសល់ (ចុច «ដោះស្រាយផ្នែកបន្ទាប់» ក្នុង Telegram)៖ {rem_txt}</div>'

    return f"""<!DOCTYPE html>
<html lang="km">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{_html.escape(title_line1)} - {_html.escape(title_line2)}</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Kantumruy+Pro:wght@400;500;600;700&family=Moul&family=Noto+Serif+Khmer:wght@400;600;700&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js"></script>
  <style>
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0; padding: 0; background: #E8E2D5; color: #1F1F1F;
      font-family: "Khmer OS Bokor", "Kantumruy Pro", "Noto Serif Khmer", serif;
      letter-spacing: 0; font-synthesis: none; -webkit-font-smoothing: antialiased;
    }}
    .page-wrap {{ padding: 18px 10px 28px; display: flex; flex-direction: column; align-items: center; gap: 12px; }}
    #solution-card {{
      width: 100%; max-width: 860px; background: #F8F4EA; border: 1px solid #D5CCB8;
      border-radius: 6px; padding: 22px 26px 28px; box-shadow: 0 8px 28px rgba(45, 38, 25, 0.14);
    }}
    .header-banner {{ display: flex; align-items: center; justify-content: center; gap: 10px; margin: 0 auto 18px; max-width: 720px; }}
    .header-frame {{ flex: 1; border: 2px solid #2D2D2D; border-radius: 44px; padding: 4px; background: #FAF6EC; }}
    .header-inner {{ border: 1.2px solid #2D2D2D; border-radius: 38px; padding: 12px 24px; text-align: center; background: #F8F4EA; }}
    .header-title {{ font-family: "Khmer OS Moul Light", "Moul", "Noto Serif Khmer", serif; font-size: 27px; line-height: 1.6; color: #1A1A1A; margin: 0; font-weight: 400; }}
    .header-subtitle {{ font-family: "Khmer OS Moul Light", "Moul", "Noto Serif Khmer", serif; font-size: 22px; line-height: 1.6; color: #242424; margin: 2px 0 0; font-weight: 400; }}
    .kbach {{ width: 68px; height: 82px; flex-shrink: 0; }}
    .kbach-right {{ transform: scaleX(-1); }}
    .toc-bar {{ display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; margin: 0 0 18px; }}
    .toc-pill {{
      text-decoration: none; color: #1F1F1F; background: #FDFBF5; border: 1.2px solid #3A3A3A;
      border-radius: 999px; padding: 3px 12px; font-size: 14px; font-weight: 600;
    }}
    .prob-item {{ margin-bottom: 28px; scroll-margin-top: 16px; }}
    .prob-item:last-of-type {{ margin-bottom: 10px; }}
    .sec-badge {{
      display: inline-block; margin-right: 8px; padding: 1px 10px; border-radius: 8px;
      background: #2D2D2D; color: #F8F4EA; font-size: 15px; font-weight: 600; vertical-align: middle;
    }}
    .question-box {{ border: 1.5px solid #3A3A3A; border-radius: 14px; background: #FDFBF5; padding: 14px 20px; margin-bottom: 22px; font-size: 19px; line-height: 1.85; }}
    .q-label {{ font-family: "Khmer OS Moul Light", "Moul", "Noto Serif Khmer", serif; font-size: 18px; font-weight: 400; margin-right: 6px; color: #1A1A1A; }}
    .solution-section {{ position: relative; margin-top: 16px; }}
    .solution-tab {{
      display: inline-block; position: relative; z-index: 2; margin-left: 16px; margin-bottom: -17px;
      padding: 4px 18px; background: #FAF6EC; border: 1.5px solid #3A3A3A; border-radius: 14px;
      font-family: "Khmer OS Moul Light", "Moul", "Noto Serif Khmer", serif; font-size: 16px; color: #1E1E1E; line-height: 1.55;
    }}
    .graph-box {{
      border: 1.5px solid #3A3A3A; border-radius: 14px; background-color: #FCF9F2;
      background-image: linear-gradient(to right, rgba(140, 130, 110, 0.18) 1px, transparent 1px),
                        linear-gradient(to bottom, rgba(140, 130, 110, 0.18) 1px, transparent 1px);
      background-size: 24px 24px; padding: 30px 26px 26px; min-height: 180px;
    }}
    .step-block {{ margin-bottom: 14px; }}
    .step-lead {{ display: flex; align-items: baseline; gap: 8px; font-size: 19px; line-height: 1.75; color: #1E1E1E; margin-bottom: 4px; font-weight: 600; }}
    .bullet {{ font-size: 21px; line-height: 1; color: #262626; flex-shrink: 0; }}
    .step-lines {{ padding-left: 24px; }}
    .step-line {{ display: flex; align-items: center; justify-content: space-between; gap: 14px; margin: 6px 0; font-size: 18px; line-height: 1.85; }}
    .math-display {{ flex: 1; overflow-x: auto; }}
    .math-display .katex-display {{ margin: 4px 0; text-align: left; }}
    .step-text {{ flex: 1; word-break: break-word; }}
    .eq-label {{ flex-shrink: 0; min-width: 40px; text-align: right; font-size: 18px; font-weight: 600; color: #222222; font-family: "Noto Serif Khmer", "Times New Roman", serif; }}
    .eq-label-empty {{ display: none; }}
    .final-wrap {{ margin-top: 20px; display: flex; justify-content: center; }}
    .final-box {{
      display: inline-flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: 10px;
      border: 2px solid #2F2F2F; outline: 1px solid #2F2F2F; outline-offset: -5px;
      background: #FDFBF5; padding: 14px 28px; font-size: 20px; line-height: 1.7; max-width: 100%;
    }}
    .final-prefix {{ font-family: "Khmer OS Moul Light", "Moul", "Noto Serif Khmer", serif; font-size: 18px; color: #1A1A1A; }}
    .final-math .katex-display {{ display: inline-block; margin: 0; }}
    .final-suffix {{ font-weight: 600; color: #1F1F1F; }}
    .more-note {{ margin-top: 16px; padding: 10px 14px; border: 1px dashed #6B5F47; border-radius: 10px; background: #FFFDF7; font-size: 15px; text-align: center; }}
    .actions-bar {{ display: flex; gap: 10px; justify-content: center; margin-top: 4px; }}
    .btn-print {{
      border: 1.5px solid #2D2D2D; background: #FDFBF5; color: #1E1E1E;
      font-family: "Kantumruy Pro", "Noto Serif Khmer", serif; font-size: 14px; padding: 7px 16px; border-radius: 10px; cursor: pointer;
    }}
    @media (max-width: 600px) {{
      #solution-card {{ padding: 14px 12px 20px; }}
      .header-title {{ font-size: 20px; }}
      .header-subtitle {{ font-size: 17px; }}
      .kbach {{ width: 42px; height: 52px; }}
      .question-box, .step-lead, .step-line {{ font-size: 16px; }}
      .graph-box {{ padding: 26px 14px 18px; }}
      .final-box {{ padding: 12px 16px; font-size: 17px; }}
    }}
    @media print {{
      html, body {{ background: #FFFFFF; }}
      .page-wrap {{ padding: 0; }}
      #solution-card {{ box-shadow: none; border: none; max-width: 100%; }}
      .actions-bar, .toc-bar {{ display: none !important; }}
      .prob-item {{ page-break-inside: avoid; }}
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
      <button class="btn-print" onclick="window.print()">🖨️ Print / រក្សាទុកជា PDF</button>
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
    }});
  </script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Telegram HTML Text Formatter (Supports Multi-Problem + Exact Sample Order)
# ---------------------------------------------------------------------------

def format_solution_telegram_html(payload: Dict[str, Any]) -> str:
    """Formats normalized single- or multi-problem solution JSON into XSS-safe Telegram HTML."""
    data = normalize_solution_payload(payload)
    title_line = f"លំហាត់{data['subject_kh']}" + (f" {data['grade_kh']}" if data["grade_kh"] else "")
    lines: List[str] = [f"<b>📐 {_html.escape(title_line)}</b>", f"<i>{_html.escape(data['subtitle_kh'])}</i>"]

    for prob in data["problems"]:
        lines.append("")
        lbl = f"[{_html.escape(prob['label_kh'])}] " if prob.get("label_kh") else ""
        if prob.get("problem_kh"):
            lines.append(f"<b>{lbl}លំហាត់៖</b> {_html.escape(prob['problem_kh'])}")
        elif lbl:
            lines.append(f"<b>{lbl}</b>")
        lines.append("<b>ដំណោះស្រាយ (Solution)</b>")
        for st in prob.get("steps") or []:
            lead = st.get("lead_kh") or ""
            if lead:
                lines.append(f"• <b>{_html.escape(lead)}</b>")
            for ln in st.get("lines") or []:
                body = _strip_math_delims(ln.get("content") or "") if ln.get("kind") == "math" else (ln.get("content") or "")
                eq_lbl = f"  {_html.escape(ln['label'])}" if ln.get("label") else ""
                lines.append(f"   {_html.escape(body)}{eq_lbl}")
        f_body = _strip_math_delims(prob["final_content"]) if prob.get("final_is_math") else (prob.get("final_content") or "")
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

    kv_url, kv_tok = _kv_creds()
    if kv_url and kv_tok:
        try:
            import requests
            requests.post(
                f"{kv_url}/set/{key}",
                headers={"Authorization": f"Bearer {kv_tok}", "Content-Type": "text/plain; charset=utf-8"},
                params={"EX": str(int(ttl_sec))},
                data=raw_json.encode("utf-8"),
                timeout=4.0,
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

    kv_url, kv_tok = _kv_creds()
    if kv_url and kv_tok:
        try:
            import requests
            resp = requests.get(
                f"{kv_url}/get/{key}",
                headers={"Authorization": f"Bearer {kv_tok}"},
                timeout=4.0,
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


def save_solution_card(payload: Dict[str, Any], ttl_sec: int = SOLUTION_TTL_SEC) -> str:
    data = normalize_solution_payload(payload)
    sol_id = uuid.uuid4().hex[:16]
    _kv_set_json(f"solcard:{sol_id}", data, ttl_sec, _RAM_STORE, "solcard")
    return sol_id


def load_solution_card(sol_id: str) -> Optional[Dict[str, Any]]:
    clean_id = str(sol_id or "").strip().lower()
    if not _ID_RE.match(clean_id):
        return None
    obj = _kv_get_json(f"solcard:{clean_id}", _RAM_STORE, "solcard")
    return normalize_solution_payload(obj) if isinstance(obj, dict) else None


def save_solve_job(
    file_id: str,
    image_mime: str,
    prompt_text: str,
    remaining_sections: List[str],
    chat_id: int,
    owner_uid: Any,
    subject_hint: str = "",
    ttl_sec: int = SOLVE_JOB_TTL_SEC,
) -> str:
    """
    Stores ONLY Telegram `file_id` + remaining section labels in Redis (TTL 3600s).
    NEVER stores raw image bytes in Redis!
    """
    job_id = uuid.uuid4().hex[:16]
    job_data = {
        "file_id": str(file_id or "").strip(),
        "image_mime": str(image_mime or "image/jpeg"),
        "prompt_text": _nfc(prompt_text)[:800],
        "remaining_sections": [_nfc(x)[:48] for x in (remaining_sections or []) if _nfc(x)][:30],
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
    return _kv_get_json(f"solvejob:{clean_id}", _JOB_RAM_STORE, "solvejob")


def build_solution_card_url(sol_id: str, host: Optional[str] = None) -> str:
    base = (host or os.environ.get("VERCEL_APP_URL") or DEFAULT_VERCEL_HOST).rstrip("/")
    return f"{base}/solution/{sol_id}"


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
        user_parts.append({
            "inlineData": {
                "mimeType": image_mime or "image/jpeg",
                "data": base64.b64encode(image_bytes).decode("ascii"),
            }
        })
    user_text = _nfc(prompt) or "សូមដោះស្រាយលំហាត់ក្នុងរូបភាពនេះឱ្យបានត្រឹមត្រូវ និងលម្អិត។"
    if remaining_sections:
        user_text += "\nផ្នែកបន្ទាប់ដែលត្រូវដោះស្រាយ៖ " + ", ".join(remaining_sections[:12])
    elif section_filter:
        user_text += f"\nសូមដោះស្រាយតែផ្នែក/លំហាត់៖ {section_filter}"
    user_parts.append({"text": user_text})

    sys_prompt = build_solution_system_prompt(section_filter=section_filter, remaining_sections=remaining_sections)
    last_err = ""
    t_deadline = time.monotonic() + 44.0
    for model in models:
        if time.monotonic() >= t_deadline - 3.0:
            break
        is_lite = "-lite" in model
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.1,
            "maxOutputTokens": 8192 if not is_lite else 4096,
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
                        _gkm.report_model_key_error(model, k, status_code=resp.status_code, err_text=str(resp.text or "")[:120])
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
                    last_err = f"{model}:{type(exc).__name__}"
    return False, {}, last_err or "solve_failed"


# ---------------------------------------------------------------------------
# Single Clean Reply Helpers + Batch Continuation (`solve_next:<job_id>`)
# ---------------------------------------------------------------------------

def send_unified_solution_reply(
    bot: Any,
    chat_id: int,
    payload: Dict[str, Any],
    message_id: Optional[int] = None,
    png_renderer: Optional[Callable[[str], Optional[bytes]]] = None,
    continue_job_id: Optional[str] = None,
) -> bool:
    """
    Delivers ONE clean Telegram solution card reply:
      - Saves full payload to `/solution/<id>`
      - Sends crisp PNG card (for single/compact sheets <= 3 problems) OR structured Telegram HTML
        with button `📄 បើកកាតដំណោះស្រាយពេញ (Print/PDF)`
      - Adds `➡️ ដោះស្រាយផ្នែកបន្ទាប់` (`solve_next:<job_id>`) when `has_more=true`.
    """
    data = normalize_solution_payload(payload)
    sol_id = save_solution_card(data)
    card_url = build_solution_card_url(sol_id)

    buttons: List[List[Dict[str, str]]] = [
        [{"text": "📄 បើកកាតដំណោះស្រាយពេញ (Print/PDF)", "url": card_url}]
    ]
    if continue_job_id and data["has_more"] and data["remaining_sections"]:
        buttons.append([{"text": "➡️ ដោះស្រាយផ្នែកបន្ទាប់", "callback_data": f"solve_next:{continue_job_id}"}])
    markup = {"inline_keyboard": buttons}

    title_line = f"លំហាត់{data['subject_kh']}" + (f" {data['grade_kh']}" if data["grade_kh"] else "")
    r_fn = png_renderer or render_solution_card_to_png
    png_bytes = None
    # Single/compact cards render great as PNG; long multi-problem batches still try PNG if custom renderer injected or <= 3 problems
    if png_renderer is not None or len(data["problems"]) <= 3:
        try:
            png_bytes = r_fn(sol_id)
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

    # Clean HTML-safe chunked fallback matching exact sample order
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

        ok, payload, err = solve_to_unified_payload(
            prompt=clean_prompt,
            image_bytes=img_bytes,
            image_mime=img_mime,
            section_filter=section_filter,
        )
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
            )

        send_unified_solution_reply(
            bot,
            chat_id=chat_id,
            payload=payload,
            message_id=message_id,
            continue_job_id=cont_job_id,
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


def handle_solve_next_callback(
    bot: Any,
    cq_id: str,
    chat_id: int,
    message_id: Optional[int],
    data: str,
    user_id: Optional[int] = None,
) -> bool:
    """Synchronous callback handler for `solve_next:<job_id>` (enforces access_control.py!)."""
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

    rem = list(job.get("remaining_sections") or [])
    fid = str(job.get("file_id") or "")
    if not fid or not rem:
        bot.send_message(chat_id, "✅ បានដោះស្រាយគ្រប់ផ្នែករួចរាល់ហើយ!", reply_to_message_id=message_id)
        return True

    try:
        img_bytes = bot.get_file_bytes(fid)
        ok, payload, err = solve_to_unified_payload(
            prompt=str(job.get("prompt_text") or ""),
            image_bytes=img_bytes,
            image_mime=str(job.get("image_mime") or "image/jpeg"),
            remaining_sections=rem,
        )
        if not ok:
            bot.send_message(
                chat_id,
                f"⚠️ មិនអាចដោះស្រាយផ្នែកបន្ទាប់បានទេ៖ {_safe_err_html(err)}",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True

        next_job_id = None
        if payload.get("has_more") and payload.get("remaining_sections"):
            next_job_id = save_solve_job(
                file_id=fid,
                image_mime=str(job.get("image_mime") or "image/jpeg"),
                prompt_text=str(job.get("prompt_text") or ""),
                remaining_sections=list(payload["remaining_sections"]),
                chat_id=chat_id,
                owner_uid=user_id,
                subject_hint=str(payload.get("subject_kh") or job.get("subject_hint") or ""),
            )

        send_unified_solution_reply(
            bot,
            chat_id=chat_id,
            payload=payload,
            message_id=message_id,
            continue_job_id=next_job_id,
        )
    except Exception as exc:
        print(f"[SolveNext Error] {type(exc).__name__}: {exc}")
        bot.send_message(
            chat_id,
            f"⚠️ មានបញ្ហាពេលដោះស្រាយផ្នែកបន្ទាប់៖ {_safe_err_html(f'{type(exc).__name__}: {exc}')}",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
    return True

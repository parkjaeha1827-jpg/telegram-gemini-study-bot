"""
solution_template.py - Unified All-Subject Khmer/KaTeX Solution Card Renderer
===========================================================================
Renders exercise solutions across ALL subjects (Math, Physics, Chemistry, Biology,
Khmer, English, Social Studies, IT) in one consistent traditional Cambodian study-card
layout matching the reference sample:
  - Warm parchment background (`#F8F4EA`), portrait layout (`max-width: 860px`)
  - Double-bordered header banner with symmetrical inline SVG Khmer kbach motifs
  - Rounded question box (`លំហាត់៖` + problem text + KaTeX equations)
  - Overlapping left-aligned pill tab (`ដំណោះស្រាយ (Solution)`) over square graph-paper grid
  - Bullet steps (`•`) with right-aligned equation numbers `(1)`, `(2)` via CSS flex
  - Centered double-bordered conclusion box (`ដូចនេះ៖` + answer + `(ពិត)`)

Zero-Binary Vercel-Safe Rendering:
  - Saves compact JSON payload in Redis/Upstash KV (TTL `86400s`) with `/tmp` + RAM fallback
  - Serves standalone printable HTML/KaTeX page at `/solution/<id>` (100% XSS-escaped)
  - Reuses the repository's existing zero-binary screenshot pipeline (`Thum.io -> Microlink -> S-Shot`
    + `renderer.auto_crop_png_card`) to send crisp PNG images directly into Telegram
  - Provides `format_solution_telegram_html(payload)` matching the exact reading order as fallback
  - Controlled by `UNIFIED_SOLUTION_TEMPLATE` feature flag (default `true`); fail-safe fallback to
    legacy KaTeX solver on `false` or any unexpected exception.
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
_MAX_STORE_ITEMS_RAM = 80
_RAM_LOCK = threading.Lock()
_RAM_STORE: Dict[str, Tuple[float, Dict[str, Any]]] = {}

BOT_CAPABILITIES: List[Dict[str, Any]] = [
    {
        "command": "/solve_card",
        "aliases": ["/card", "/solve"],
        "category": "study",
        "menu_desc": "ដោះស្រាយលំហាត់គ្រប់មុខវិជ្ជាជាកាតក្រឡាការ៉ូខ្មែរ/KaTeX",
        "title": "កាតដំណោះស្រាយលំហាត់គ្រប់មុខវិជ្ជា",
        "usage": "/solve_card <លំហាត់> ឬផ្ញើរូបភាពលំហាត់ជាមួយ Caption /solve_card",
    }
]

_SUBJECT_CHOICES = (
    "គណិតវិទ្យា",
    "រូបវិទ្យា",
    "គីមីវិទ្យា",
    "ជីវវិទ្យា",
    "ភាសាខ្មែរ",
    "ភាសាអង់គ្លេស",
    "ប្រវត្តិវិទ្យា",
    "ភូមិវិទ្យា",
    "សីលធម៌-ពលរដ្ឋ",
    "សេដ្ឋកិច្ច",
    "ព័ត៌មានវិទ្យា",
)

_ID_RE = re.compile(r"^[a-f0-9]{10,32}$")
_INLINE_OR_BLOCK_MATH_RE = re.compile(r"(\$\$.+?\$\$|\$[^$\n]+\$|\\\[.+?\\\]|\\\(.+?\\\))", re.DOTALL)


# ---------------------------------------------------------------------------
# Feature Flag & Text Normalization Helpers
# ---------------------------------------------------------------------------

def is_unified_solution_enabled() -> bool:
    """Returns True unless `UNIFIED_SOLUTION_TEMPLATE` is explicitly disabled (`false`/`0`/`off`/`no`)."""
    raw = os.environ.get("UNIFIED_SOLUTION_TEMPLATE")
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val if val is not None else "")).strip()


def _escape_text_keep_math_delims(raw: str) -> str:
    """
    Escapes HTML special characters (`<`, `>`, `&`, `"`) safely across text AND math
    segments while preserving LaTeX delimiters (`$$...$$`, `$...$`, `\\[...\\]`, `\\(...\\)`)
    so KaTeX auto-render runs cleanly with ZERO XSS risk!
    """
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


# ---------------------------------------------------------------------------
# Structured All-Subject JSON Prompt & Normalizer
# ---------------------------------------------------------------------------

def build_solution_system_prompt() -> str:
    return (
        "You are an expert Cambodian academic tutor across ALL subjects (Math, Physics, Chemistry, "
        "Biology, Khmer Literature/Grammar, English, History, Geography, Civics, Economics, IT).\n"
        "Output STRICT JSON ONLY matching this exact schema (no markdown fences, no commentary outside JSON):\n"
        "{\n"
        '  "subject_kh": "គណិតវិទ្យា",\n'
        '  "grade_kh": "",\n'
        '  "subtitle_kh": "ដំណោះស្រាយលំហាត់",\n'
        '  "problem_kh": "Restate the exercise clearly in Khmer/English using $...$ for inline math or $$...$$ for display math",\n'
        '  "steps": [\n'
        "    {\n"
        '      "lead_kh": "តាមបម្រាប់៖",\n'
        '      "lines": [\n'
        '        {"kind": "math", "content": "bx^2 = ay^2", "label": ""},\n'
        '        {"kind": "text_math", "content": "នាំឱ្យ $\\\\frac{x^2}{a} = \\\\frac{y^2}{b}$ (ព្រោះ $a \\\\neq 0, b \\\\neq 0$)", "label": "(1)"}\n'
        "      ]\n"
        "    }\n"
        "  ],\n"
        '  "final_prefix_kh": "ដូចនេះ៖",\n'
        '  "final_content": "...",\n'
        '  "final_is_math": true,\n'
        '  "final_suffix_kh": "(ពិត)"\n'
        "}\n\n"
        "Strict rules:\n"
        "- NEVER guess grade_kh! Leave grade_kh as empty string \"\" unless the user or image explicitly states a grade.\n"
        "- Write natural, accurate Cambodian Khmer (Unicode NFC) in pure academic register (NEVER Thai/Lao script).\n"
        "- Subject adaptation (same unified • bullet + ដូចនេះ៖ structure!):\n"
        "  * គណិតវិទ្យា: Use តាមបម្រាប់៖, តាមលក្ខណៈ/រូបមន្ត៖, ដោយសារ... គេបាន៖, នាំឱ្យយើងទាញបាន៖, label equations (1), (2), set final_suffix_kh='(ពិត)' for proofs (empty for numeric answers).\n"
        "  * រូបវិទ្យា / គីមីវិទ្យា: Use តាមបម្រាប់៖ (given data + units), តាមរូបមន្ត៖, ដោយជំនួសតម្លៃ គេបាន៖, ដូចនេះ៖ (final value + correct SI unit).\n"
        "  * ភាសាខ្មែរ / ជីវវិទ្យា / ប្រវត្តិ / ភូមិ / សីលធម៌ / អង់គ្លេស: Use តាមប្រធាន៖, ការវិភាគ/ដំណោះស្រាយ៖, bullet points with kind='text' or 'text_math', ដូចនេះ៖ (clear final summary).\n"
        "  * ព័ត៌មានវិទ្យា: Use clear step-by-step logic bullets + short formula/code + ដូចនេះ៖ expected output.\n"
        "- Escape LaTeX backslashes properly inside JSON strings (e.g. \"\\\\frac{a}{b}\").\n"
        "- Verify every calculation carefully before emitting final_content!"
    )


def normalize_solution_payload(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Normalizes and validates a unified solution JSON payload into safe NFC-normalized fields."""
    src = raw if isinstance(raw, dict) else {}
    subject_kh = _nfc(src.get("subject_kh") or "គណិតវិទ្យា")[:40] or "គណិតវិទ្យា"
    grade_kh = _nfc(src.get("grade_kh") or "")[:24]
    subtitle_kh = _nfc(src.get("subtitle_kh") or "ដំណោះស្រាយលំហាត់")[:60] or "ដំណោះស្រាយលំហាត់"
    problem_kh = _nfc(src.get("problem_kh") or "")[:1800]

    norm_steps: List[Dict[str, Any]] = []
    for st in list(src.get("steps") or [])[:18]:
        if isinstance(st, str) and st.strip():
            norm_steps.append({
                "lead_kh": _nfc(st)[:180],
                "lines": [],
            })
            continue
        if not isinstance(st, dict):
            continue
        lead_kh = _nfc(st.get("lead_kh") or "")[:220]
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

    final_prefix_kh = _nfc(src.get("final_prefix_kh") or "ដូចនេះ៖")[:40] or "ដូចនេះ៖"
    final_content = _nfc(src.get("final_content") or "")[:1200]
    final_is_math = bool(src.get("final_is_math", False))
    final_suffix_kh = _nfc(src.get("final_suffix_kh") or "")[:32]

    return {
        "subject_kh": subject_kh,
        "grade_kh": grade_kh,
        "subtitle_kh": subtitle_kh,
        "problem_kh": problem_kh,
        "steps": norm_steps,
        "final_prefix_kh": final_prefix_kh,
        "final_content": final_content,
        "final_is_math": final_is_math,
        "final_suffix_kh": final_suffix_kh,
    }


def parse_markdown_to_solution_payload(markdown_text: str, user_prompt: str = "") -> Dict[str, Any]:
    """
    Lightweight deterministic converter turning legacy solver markdown output into the
    unified solution template payload (zero extra Gemini call!).
    """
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
        # Extract trailing equation label `(1)`, `(2)`
        lbl = ""
        m_lbl = re.search(r"\s*(\([០-៩\d]+\))\s*$", clean_ln)
        if m_lbl:
            lbl = m_lbl.group(1)
            clean_ln = clean_ln[:m_lbl.start()].strip()
        if clean_ln.startswith("$$") and clean_ln.endswith("$$"):
            item = {"kind": "math", "content": _strip_math_delims(clean_ln), "label": lbl}
        elif clean_ln.startswith("\\[") and clean_ln.endswith("\\]"):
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
# Symmetrical Khmer Kbach Inline SVG + Exact Sample HTML/KaTeX Renderer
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


def render_solution_html(payload: Dict[str, Any]) -> str:
    """
    Renders a self-contained HTML/CSS/SVG + KaTeX solution card matching the exact
    Cambodian parchment study-sheet layout. 100% `html.escape()` XSS-safe.
    """
    data = normalize_solution_payload(payload)
    subject = data["subject_kh"]
    grade = data["grade_kh"]
    title_line1 = f"លំហាត់{subject}" + (f" {grade}" if grade else "")
    title_line2 = data["subtitle_kh"] or "ដំណោះស្រាយលំហាត់"

    prob_html = _escape_text_keep_math_delims(data["problem_kh"])

    steps_parts: List[str] = []
    for st in data["steps"]:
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

    final_prefix_h = _html.escape(data["final_prefix_kh"], quote=True)
    final_suffix_h = _html.escape(data["final_suffix_kh"], quote=True)
    if data["final_is_math"] and data["final_content"]:
        f_inner = _html.escape(_strip_math_delims(data["final_content"]), quote=True)
        final_val_h = f'<span class="final-math">\\[{f_inner}\\]</span>'
    else:
        final_val_h = f'<span class="final-text">{_escape_text_keep_math_delims(data["final_content"])}</span>'
    suffix_span = f' <span class="final-suffix">{final_suffix_h}</span>' if final_suffix_h else ""

    return f"""<!DOCTYPE html>
<html lang="km">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{_html.escape(title_line1)} - {_html.escape(title_line2)}</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Moul&family=Noto+Serif+Khmer:wght@400;600;700&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js"></script>
  <style>
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      background: #E8E2D5;
      color: #1F1F1F;
      font-family: "Khmer OS Bokor", "Khmer OS Battambang", "Noto Serif Khmer", serif;
      -webkit-font-smoothing: antialiased;
    }}
    .page-wrap {{
      padding: 18px 10px 28px;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 12px;
    }}
    #solution-card {{
      width: 100%;
      max-width: 860px;
      background: #F8F4EA;
      border: 1px solid #D5CCB8;
      border-radius: 6px;
      padding: 22px 26px 28px;
      box-shadow: 0 8px 28px rgba(45, 38, 25, 0.14);
    }}
    /* Double-bordered Header Banner with symmetrical Khmer Kbach SVGs */
    .header-banner {{
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 10px;
      margin: 0 auto 20px;
      max-width: 720px;
      position: relative;
    }}
    .header-frame {{
      flex: 1;
      border: 2px solid #2D2D2D;
      border-radius: 44px;
      padding: 4px;
      background: #FAF6EC;
    }}
    .header-inner {{
      border: 1.2px solid #2D2D2D;
      border-radius: 38px;
      padding: 12px 24px;
      text-align: center;
      background: #F8F4EA;
    }}
    .header-title {{
      font-family: "Khmer OS Moul Light", "Moul", "Noto Serif Khmer", serif;
      font-size: 27px;
      line-height: 1.55;
      color: #1A1A1A;
      margin: 0;
      font-weight: 400;
    }}
    .header-subtitle {{
      font-family: "Khmer OS Moul Light", "Moul", "Noto Serif Khmer", serif;
      font-size: 22px;
      line-height: 1.55;
      color: #242424;
      margin: 2px 0 0;
      font-weight: 400;
    }}
    .kbach {{
      width: 68px;
      height: 82px;
      flex-shrink: 0;
    }}
    .kbach-right {{
      transform: scaleX(-1);
    }}
    /* Question Box */
    .question-box {{
      border: 1.5px solid #3A3A3A;
      border-radius: 14px;
      background: #FDFBF5;
      padding: 14px 20px;
      margin-bottom: 24px;
      font-size: 19px;
      line-height: 1.85;
    }}
    .q-label {{
      font-family: "Khmer OS Moul Light", "Moul", "Noto Serif Khmer", serif;
      font-size: 18px;
      font-weight: 700;
      margin-right: 6px;
      color: #1A1A1A;
    }}
    /* Overlapping Pill Tab + Graph Paper Solution Box */
    .solution-section {{
      position: relative;
      margin-top: 18px;
    }}
    .solution-tab {{
      display: inline-block;
      position: relative;
      z-index: 2;
      margin-left: 16px;
      margin-bottom: -17px;
      padding: 4px 18px;
      background: #FAF6EC;
      border: 1.5px solid #3A3A3A;
      border-radius: 14px;
      font-family: "Khmer OS Moul Light", "Moul", "Noto Serif Khmer", serif;
      font-size: 16px;
      color: #1E1E1E;
      line-height: 1.55;
    }}
    .graph-box {{
      border: 1.5px solid #3A3A3A;
      border-radius: 14px;
      background-color: #FCF9F2;
      background-image:
        linear-gradient(to right, rgba(140, 130, 110, 0.18) 1px, transparent 1px),
        linear-gradient(to bottom, rgba(140, 130, 110, 0.18) 1px, transparent 1px);
      background-size: 24px 24px;
      padding: 30px 26px 26px;
      min-height: 220px;
    }}
    .step-block {{
      margin-bottom: 14px;
    }}
    .step-lead {{
      display: flex;
      align-items: baseline;
      gap: 8px;
      font-size: 19px;
      line-height: 1.75;
      color: #1E1E1E;
      margin-bottom: 4px;
      font-weight: 600;
    }}
    .bullet {{
      font-size: 21px;
      line-height: 1;
      color: #262626;
      flex-shrink: 0;
    }}
    .step-lines {{
      padding-left: 24px;
    }}
    .step-line {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 14px;
      margin: 6px 0;
      font-size: 18px;
      line-height: 1.85;
    }}
    .math-display {{
      flex: 1;
      overflow-x: auto;
    }}
    .math-display .katex-display {{
      margin: 4px 0;
      text-align: left;
    }}
    .step-text {{
      flex: 1;
      word-break: break-word;
    }}
    .eq-label {{
      flex-shrink: 0;
      min-width: 40px;
      text-align: right;
      font-size: 18px;
      font-weight: 600;
      color: #222222;
      font-family: "Noto Serif Khmer", "Times New Roman", serif;
    }}
    .eq-label-empty {{
      display: none;
    }}
    /* Double-line Centered Conclusion Box */
    .final-wrap {{
      margin-top: 22px;
      display: flex;
      justify-content: center;
    }}
    .final-box {{
      display: inline-flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: center;
      gap: 10px;
      border: 2px solid #2F2F2F;
      outline: 1px solid #2F2F2F;
      outline-offset: -5px;
      background: #FDFBF5;
      padding: 14px 28px;
      font-size: 20px;
      line-height: 1.7;
      max-width: 100%;
    }}
    .final-prefix {{
      font-family: "Khmer OS Moul Light", "Moul", "Noto Serif Khmer", serif;
      font-size: 18px;
      color: #1A1A1A;
    }}
    .final-math .katex-display {{
      display: inline-block;
      margin: 0;
    }}
    .final-suffix {{
      font-weight: 700;
      color: #1F1F1F;
    }}
    .actions-bar {{
      display: flex;
      gap: 10px;
      justify-content: center;
      margin-top: 4px;
    }}
    .btn-print {{
      border: 1.5px solid #2D2D2D;
      background: #FDFBF5;
      color: #1E1E1E;
      font-family: "Khmer OS Battambang", "Noto Serif Khmer", serif;
      font-size: 14px;
      padding: 7px 16px;
      border-radius: 10px;
      cursor: pointer;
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
      .actions-bar {{ display: none !important; }}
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

      <div class="question-box">
        <span class="q-label">លំហាត់៖</span><span>{prob_html}</span>
      </div>

      <div class="solution-section">
        <div class="solution-tab">ដំណោះស្រាយ (Solution)</div>
        <div class="graph-box">
          {"".join(steps_parts)}
          <div class="final-wrap">
            <div class="final-box">
              <span class="final-prefix">{final_prefix_h}</span>
              {final_val_h}{suffix_span}
            </div>
          </div>
        </div>
      </div>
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
# Telegram HTML Text Fallback (Matches Exact Sample Reading Structure)
# ---------------------------------------------------------------------------

def format_solution_telegram_html(payload: Dict[str, Any]) -> str:
    """Formats normalized solution JSON into clean, XSS-safe Telegram HTML matching sample order."""
    data = normalize_solution_payload(payload)
    title_line = f"លំហាត់{data['subject_kh']}" + (f" {data['grade_kh']}" if data["grade_kh"] else "")
    lines: List[str] = [f"<b>📐 {_html.escape(title_line)}</b>", f"<i>{_html.escape(data['subtitle_kh'])}</i>", ""]
    if data["problem_kh"]:
        lines.append(f"<b>លំហាត់៖</b> {_html.escape(data['problem_kh'])}")
        lines.append("")
    lines.append("<b>ដំណោះស្រាយ (Solution)</b>")
    for st in data["steps"]:
        lead = st.get("lead_kh") or ""
        if lead:
            lines.append(f"• <b>{_html.escape(lead)}</b>")
        for ln in st.get("lines") or []:
            body = _strip_math_delims(ln.get("content") or "") if ln.get("kind") == "math" else (ln.get("content") or "")
            lbl = f"  {_html.escape(ln['label'])}" if ln.get("label") else ""
            lines.append(f"   {_html.escape(body)}{lbl}")
    lines.append("")
    f_body = _strip_math_delims(data["final_content"]) if data["final_is_math"] else data["final_content"]
    f_sfx = f" {_html.escape(data['final_suffix_kh'])}" if data["final_suffix_kh"] else ""
    lines.append(f"<b>{_html.escape(data['final_prefix_kh'])}</b> {_html.escape(f_body)}{f_sfx}")
    return "\n".join(lines)[:4000]


# ---------------------------------------------------------------------------
# Serverless Storage: Upstash Redis / Vercel KV (TTL 86400s) + /tmp + RAM
# ---------------------------------------------------------------------------

def _kv_creds() -> Tuple[str, str]:
    url = (os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL") or "").strip().rstrip("/")
    tok = (os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN") or "").strip()
    return url, tok


def save_solution_card(payload: Dict[str, Any], ttl_sec: int = SOLUTION_TTL_SEC) -> str:
    """Persists compact normalized solution JSON and returns safe hex `sol_id`."""
    data = normalize_solution_payload(payload)
    sol_id = uuid.uuid4().hex[:16]
    raw_json = json.dumps(data, ensure_ascii=False)

    # 1) RAM cache
    with _RAM_LOCK:
        if len(_RAM_STORE) >= _MAX_STORE_ITEMS_RAM:
            oldest = next(iter(_RAM_STORE))
            _RAM_STORE.pop(oldest, None)
        _RAM_STORE[sol_id] = (time.time() + ttl_sec, data)

    # 2) Upstash Redis / Vercel KV (TTL 86400s)
    kv_url, kv_tok = _kv_creds()
    if kv_url and kv_tok:
        try:
            import requests
            requests.post(
                f"{kv_url}/set/solcard:{sol_id}",
                headers={"Authorization": f"Bearer {kv_tok}", "Content-Type": "text/plain; charset=utf-8"},
                params={"EX": str(int(ttl_sec))},
                data=raw_json.encode("utf-8"),
                timeout=4.0,
            )
        except Exception:
            pass

    # 3) `/tmp` fallback for warm lambdas / local runs
    try:
        fp = os.path.join(tempfile.gettempdir(), f"solcard_{sol_id}.json")
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write(raw_json)
    except Exception:
        pass

    return sol_id


def load_solution_card(sol_id: str) -> Optional[Dict[str, Any]]:
    clean_id = str(sol_id or "").strip().lower()
    if not _ID_RE.match(clean_id):
        return None

    now = time.time()
    with _RAM_LOCK:
        hit = _RAM_STORE.get(clean_id)
        if hit and now < hit[0]:
            return dict(hit[1])

    kv_url, kv_tok = _kv_creds()
    if kv_url and kv_tok:
        try:
            import requests
            resp = requests.get(
                f"{kv_url}/get/solcard:{clean_id}",
                headers={"Authorization": f"Bearer {kv_tok}"},
                timeout=4.0,
            )
            if resp.status_code == 200:
                body = json.loads((resp.content or b"{}").decode("utf-8", errors="replace"))
                val = body.get("result")
                if isinstance(val, str) and val.strip():
                    return normalize_solution_payload(json.loads(val))
        except Exception:
            pass

    try:
        fp = os.path.join(tempfile.gettempdir(), f"solcard_{clean_id}.json")
        if os.path.isfile(fp):
            with open(fp, "r", encoding="utf-8") as fh:
                return normalize_solution_payload(json.load(fh))
    except Exception:
        pass
    return None


def build_solution_card_url(sol_id: str, host: Optional[str] = None) -> str:
    base = (host or os.environ.get("VERCEL_APP_URL") or DEFAULT_VERCEL_HOST).rstrip("/")
    return f"{base}/solution/{sol_id}"


# ---------------------------------------------------------------------------
# PNG Rendering Reusing Existing Repo Zero-Binary Screenshot Pipeline
# ---------------------------------------------------------------------------

def render_solution_card_to_png(sol_id: str, timeout: int = 20) -> Optional[bytes]:
    """
    Renders `/solution/<sol_id>` via the repo's existing zero-binary screenshot engines
    (`Thum.io -> Microlink -> S-Shot` + `renderer.auto_crop_png_card`).
    """
    try:
        import requests
        import renderer as _ren

        card_url = build_solution_card_url(sol_id)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        }

        # 1. Thum.io fullpage
        try:
            r = requests.get(f"https://image.thum.io/get/fullpage/width/920/noanimate/{card_url}", headers=headers, timeout=min(timeout, 16))
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                return _ren.auto_crop_png_card(r.content)
        except Exception:
            pass

        # 2. Microlink Retina 2x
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

        # 3. Mini S-Shot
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
# Single-Call Structured Gemini Solver (AQ. + AIza Rotation, UTF-8 Safe)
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
    timeout_sec: Tuple[float, float] = (5.0, 28.0),
) -> Tuple[bool, Dict[str, Any], str]:
    """Single Gemini REST call producing validated unified JSON across ALL subjects."""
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
    user_parts.append({"text": _nfc(prompt) or "សូមដោះស្រាយលំហាត់ក្នុងរូបភាពនេះឱ្យបានត្រឹមត្រូវ និងលម្អិត។"})

    sys_prompt = build_solution_system_prompt()
    last_err = ""
    for model in models:
        is_lite = "-lite" in model
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.1,
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json",
        }
        if not is_lite:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 2048}

        for k in keys:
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
                    resp = requests.post(
                        url,
                        headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                        json=payload,
                        timeout=timeout_sec,
                    )
                    if resp.status_code == 400 and "thinkingConfig" in payload.get("generationConfig", {}):
                        payload["generationConfig"].pop("thinkingConfig", None)
                        resp = requests.post(
                            url,
                            headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": k},
                            json=payload,
                            timeout=timeout_sec,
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
                    if parsed and (parsed.get("steps") or parsed.get("final_content")):
                        return True, normalize_solution_payload(parsed), ""
                    last_err = f"{model}:InvalidJSON"
                except Exception as exc:
                    last_err = f"{model}:{type(exc).__name__}"
    return False, {}, last_err or "solve_failed"


# ---------------------------------------------------------------------------
# Single Clean Reply Helpers (PNG + WebApp Button OR Telegram HTML Fallback)
# ---------------------------------------------------------------------------

def send_unified_solution_reply(
    bot: Any,
    chat_id: int,
    payload: Dict[str, Any],
    message_id: Optional[int] = None,
    png_renderer: Optional[Callable[[str], Optional[bytes]]] = None,
) -> bool:
    """
    Delivers EXACTLY ONE clean Telegram reply:
      1) Saves payload to Redis/KV (`/solution/<id>`)
      2) Attempts crisp PNG card via existing zero-binary screenshot pipeline
      3) Falls back cleanly to matching Telegram HTML text + WebApp/Browser button
    """
    data = normalize_solution_payload(payload)
    sol_id = save_solution_card(data)
    card_url = build_solution_card_url(sol_id)
    markup = {
        "inline_keyboard": [
            [{"text": "📜 បើកកាត / Print PDF", "url": card_url}]
        ]
    }
    title_line = f"លំហាត់{data['subject_kh']}" + (f" {data['grade_kh']}" if data["grade_kh"] else "")

    r_fn = png_renderer or render_solution_card_to_png
    png_bytes = None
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
        try:
            ok_p = bot.send_photo(chat_id, png_bytes, caption=caption[:1024], reply_to_message_id=message_id, reply_markup=markup)
        except TypeError:
            ok_p = bot.send_photo(chat_id, png_bytes, caption=caption[:1024], reply_to_message_id=message_id)
        if ok_p:
            return True

    # Clean single Telegram HTML fallback matching exact sample structure
    tg_html = format_solution_telegram_html(data)
    try:
        bot.send_message(chat_id, tg_html, reply_to_message_id=message_id, reply_markup=markup, parse_mode="HTML")
    except TypeError:
        bot.send_message(chat_id, tg_html, reply_to_message_id=message_id)
    return True


def dispatch_solve_card_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    update_id: Optional[int] = None,
) -> bool:
    """Handles `/solve_card` (text, photo, document, or reply-to-photo) in one clean reply."""
    if not is_unified_solution_enabled():
        bot.send_message(chat_id, "ℹ️ មុខងារ Unified Solution Template ត្រូវបានបិទបណ្ដោះអាសន្ន។", reply_to_message_id=message_id)
        return True

    try:
        clean_prompt = re.sub(r"^/(?:solve_card|card|solve)(?:@\w+)?\s*", "", _nfc(raw_text), flags=re.IGNORECASE).strip()
        img_bytes: Optional[bytes] = None
        img_mime = "image/jpeg"

        src_photo = photo or ((reply_to_msg or {}).get("photo") if isinstance(reply_to_msg, dict) else None)
        src_doc = document or ((reply_to_msg or {}).get("document") if isinstance(reply_to_msg, dict) else None)
        if src_photo and isinstance(src_photo, list):
            fid = src_photo[-1].get("file_id")
            if fid:
                img_bytes = bot.get_file_bytes(fid)
        elif isinstance(src_doc, dict) and str(src_doc.get("mime_type") or "").startswith("image/"):
            fid = src_doc.get("file_id")
            if fid:
                img_bytes = bot.get_file_bytes(fid)
                img_mime = str(src_doc.get("mime_type") or "image/jpeg")

        if not clean_prompt and not img_bytes:
            bot.send_message(
                chat_id,
                "📐 <b>កាតដំណោះស្រាយលំហាត់គ្រប់មុខវិជ្ជា</b>\n\n"
                "សូមផ្ញើ <code>/solve_card &lt;លំហាត់&gt;</code> ឬផ្ញើរូបភាពលំហាត់ភ្ជាប់ Caption <code>/solve_card</code>។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True

        try:
            bot.send_chat_action(chat_id, "typing")
        except Exception:
            pass

        ok, payload, err = solve_to_unified_payload(prompt=clean_prompt, image_bytes=img_bytes, image_mime=img_mime)
        if not ok:
            print(f"[SolutionTemplateFallback] err={err}")
            bot.send_message(chat_id, f"⚠️ មិនអាចដោះស្រាយលំហាត់បានទេ៖ {err[:120]}", reply_to_message_id=message_id)
            return True

        send_unified_solution_reply(bot, chat_id=chat_id, payload=payload, message_id=message_id)
        return True
    except Exception as exc:
        print(f"[SolutionTemplateFallback] err={type(exc).__name__}: {exc}")
        bot.send_message(chat_id, "⚠️ មុខងារដោះស្រាយលំហាត់កំពុងរវល់បណ្ដោះអាសន្ន។", reply_to_message_id=message_id)
        return True

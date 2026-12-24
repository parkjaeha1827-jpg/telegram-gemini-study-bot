"""
pc_agent/office_copilot_engine.py - Single-Pass Office Copilot JSON Planner
===========================================================================
Sends user message + active Office context + optional screenshot + last 6 turns
to Gemini REST JSON (reusing `desktop_agent._call_gemini_rest_json` with `AQ.`/`AIza`
rotation & `thinkingConfig` 400 fallback), applies Khmer NFC normalization, validates
action allowlists, and merges deterministic `office_bridge.check_action_safety` checks.
"""

from __future__ import annotations

import base64
import json
import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import attachment_loader as _aload
    import desktop_agent as _da
    import human_actions as _ha
    import office_bridge as _ob
    import office_presets as _op
except ImportError:
    from pc_agent import attachment_loader as _aload  # type: ignore
    from pc_agent import desktop_agent as _da  # type: ignore
    from pc_agent import human_actions as _ha  # type: ignore
    from pc_agent import office_bridge as _ob  # type: ignore
    from pc_agent import office_presets as _op  # type: ignore


_SYSTEM_PROMPT = (
    "You are DARA Office AI Copilot docked inside Microsoft Word, Excel, and PowerPoint.\n"
    "Respond in natural, clear, accurate Cambodian Khmer (unless user asks in English).\n"
    "Return STRICT JSON ONLY with keys:\n"
    '{"reply_kh": "...", "action": "answer", "params": {}, "needs_confirm": false, "confirm_summary_kh": ""}\n\n'
    "Allowed actions ONLY (never VBA/macros/shell!):\n"
    "- answer (chat/explain/translate/analyze/write code/math WITHOUT modifying the open Office file)\n"
    "- Word (prefer rich structured actions over plain insert!):\n"
    "  * word_append_rich {title, subtitle, sections: [{heading, paragraphs, bullets}], tables: [{headers, rows}], conclusion} (append formatted sections/tables at END without erasing existing text)\n"
    "  * word_edit_section {target_heading, section_index, new_heading, new_text, paragraphs, bullets} (rewrite ONLY one matching section/paragraph)\n"
    "  * word_replace_selection {text} (replace highlighted selection)\n"
    "  * word_reformat_doc {title_font, title_size_pt, body_font, body_size_pt, bold_headings} (fix Khmer NameBi/SizeBi/BoldBi formatting without erasing text)\n"
    "  * word_replace_all_rich {title, subtitle, sections, tables, conclusion} (ONLY when user explicitly asks to wipe/overwrite ENTIRE open document — ALWAYS set needs_confirm=true!)\n"
    "  * word_insert_at_cursor {text}, word_append_paragraph {text}, word_insert_table {headers, rows}, word_apply_khmer_font {font_name, size_pt}\n"
    "- Excel: excel_write_formula {cell, formula}, excel_fill_cells {start_cell, headers, rows}, "
    "excel_create_table {start_cell, headers, rows}, excel_create_chart {range, title}, excel_format_range {range, bold, font_name}\n"
    "- PowerPoint: ppt_edit_active_slide {title, bullets}, ppt_add_new_slide {title, bullets, image_query}, "
    "ppt_add_speaker_notes {notes}, ppt_replace_slide_text {text}\n\n"
    "Rules:\n"
    "- Match response length proportionally to the request (1 short paragraph if asked for 1 short paragraph — never bloat!).\n"
    "- If the user asks a question ('ពន្យល់', 'តើ...ម៉េច?', 'explain', 'analyze', 'code', 'solve'), use action='answer'.\n"
    "- If the user asks to edit/insert/create inside the active Office file, use the matching action and give a short Khmer reply_kh.\n"
    "- Set needs_confirm=true for destructive overwrites (full replace, deleting, overwriting populated Excel cells).\n"
    "- When IMAGE or PDF attachments are provided:\n"
    "  * Faithfully transcribe ALL readable Khmer/English text, headers, numbers, bullets, and tables — DO NOT truncate or invent blurry words.\n"
    "  * Write `[មិនច្បាស់]` for any unreadable/blurry text and mention it briefly in reply_kh.\n"
    "  * For Excel: align numeric rows precisely and write dynamic Excel formulas (=SUM, =AVERAGE, =C{r}*D{r}) using exact target row numbers!\n"
    "  * If the source has official stamps, seals, logos, or complex vector drawings that cannot be recreated identically as text/tables, briefly note that honestly in reply_kh."
)


def _prepare_attachment_parts(
    attachments: Optional[Sequence[Any]],
    prompt: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Accepts either `attachment_loader` metadata dicts (with `'path'`) OR pre-built Gemini
    `{'inlineData': ...}` dicts (handy for offline unit tests!).
    Returns `(inline_parts_list, summary_dict)`.
    """
    if not attachments:
        return [], {"count": 0, "notes": [], "log_line": "", "limon_detected": False}
    prebuilt: List[Dict[str, Any]] = []
    file_items: List[Dict[str, Any]] = []
    for item in attachments:
        if isinstance(item, dict) and isinstance(item.get("inlineData"), dict):
            prebuilt.append(item)
        elif isinstance(item, dict) and item.get("path"):
            file_items.append(item)
        elif isinstance(item, str) and item.strip():
            file_items.append({"path": item.strip(), "name": item.strip()})
    parts: List[Dict[str, Any]] = list(prebuilt)
    summary: Dict[str, Any] = {
        "count": len(prebuilt),
        "notes": [],
        "log_line": f"[Attachments] count={len(prebuilt)} total_kb=0.0 types=prebuilt:{len(prebuilt)}" if prebuilt else "",
        "limon_detected": False,
    }
    if file_items:
        f_parts, f_sum = _aload.build_gemini_inline_parts(file_items, prompt=prompt)
        parts.extend(f_parts)
        summary = f_sum
        if prebuilt:
            summary["count"] = int(f_sum.get("count") or 0) + len(prebuilt)
            summary["parts_count"] = len(parts)
    return parts, summary


def _sanitize_utf8_mojibake_deep(val: Any) -> Any:
    """Repairs any stray UTF-8-as-Latin-1 mojibake (e.g. `á\\x9e¶`) and enforces Unicode NFC."""
    if isinstance(val, str):
        s = val
        try:
            if _ha.detect_utf8_latin1_mojibake(s):
                s = s.encode("latin-1").decode("utf-8")
        except Exception:
            pass
        return unicodedata.normalize("NFC", s)
    if isinstance(val, list):
        return [_sanitize_utf8_mojibake_deep(x) for x in val]
    if isinstance(val, tuple):
        return [_sanitize_utf8_mojibake_deep(x) for x in val]
    if isinstance(val, dict):
        return {unicodedata.normalize("NFC", str(k)): _sanitize_utf8_mojibake_deep(v) for k, v in val.items()}
    return val


def _format_context_summary(context: Optional[Dict[str, Any]]) -> str:
    if not isinstance(context, dict) or not context.get("ok"):
        return "Active Office: (none or unreadable)"
    kind = str(context.get("kind") or "")
    compact = {k: v for k, v in context.items() if k != "badge_label"}
    if kind == "excel" and isinstance(compact.get("values"), list):
        compact["values"] = compact["values"][:40]
        compact["formulas"] = (compact.get("formulas") or [])[:40]
    try:
        return json.dumps(compact, ensure_ascii=False)[:4200]
    except Exception:
        return f"Active Office: {kind}"


def plan_office_copilot_turn(
    user_text: str,
    context: Optional[Dict[str, Any]] = None,
    history: Optional[Sequence[Dict[str, str]]] = None,
    screenshot_jpeg: Optional[bytes] = None,
    api_key: Optional[str] = None,
    gemini_caller: Any = None,
    attachments: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """
    Runs a single-pass Gemini call returning normalized:
      `{"ok", "reply_kh", "action", "params", "needs_confirm", "confirm_summary_kh", "error"}`
    """
    clean_user = unicodedata.normalize("NFC", str(user_text or "").strip())
    if not clean_user:
        return {
            "ok": False,
            "reply_kh": "សូមវាយ ឬនិយាយសំណួរជាមុនសិន។",
            "action": "answer",
            "params": {},
            "needs_confirm": False,
            "confirm_summary_kh": "",
            "error": "empty_prompt",
        }

    hist_lines: List[str] = []
    for item in list(history or [])[-6:]:
        if not isinstance(item, dict):
            continue
        u = str(item.get("user") or "").strip()[:200]
        a = str(item.get("ai") or "").strip()[:260]
        if u or a:
            hist_lines.append(f"User: {u}\nAI: {a}")
    hist_block = ("\n\n[Recent 6 turns]\n" + "\n".join(hist_lines)) if hist_lines else ""

    ctx_block = _format_context_summary(context)
    user_parts: List[Dict[str, Any]] = []
    if screenshot_jpeg and len(screenshot_jpeg) > 64:
        user_parts.append({
            "inlineData": {
                "mimeType": "image/jpeg",
                "data": base64.b64encode(screenshot_jpeg).decode("ascii"),
            }
        })
    att_parts, att_sum = _prepare_attachment_parts(attachments, clean_user)
    if att_parts:
        user_parts.extend(att_parts)
    has_atts = bool(att_parts)
    att_note = (
        "\n\n[Attached File Rules]\n"
        "- Reproduce ALL readable Khmer/English text, headings, numbers, and tables faithfully.\n"
        "- Mark unreadable/blurry text as `[មិនច្បាស់]` and mention it honestly in `reply_kh`.\n"
        "- Mention honestly in `reply_kh` if stamps/seals/logos/complex drawings cannot be recreated identically."
        if has_atts
        else ""
    )
    user_parts.append({
        "text": f"[Active Office Context]\n{ctx_block}{hist_block}{att_note}\n\n[User Request]\n{clean_user}"
    })

    # Keep fast defaults (`thinking_budget=0`, `timeout=15s`) when no attachments;
    # elevate ONLY when reading attached images/PDFs!
    tb_val = 1024 if has_atts else 0
    to_val = (5.0, 42.0) if has_atts else (4.0, 15.0)
    max_toks = 4096 if has_atts else 1600

    caller = gemini_caller or _da._call_gemini_rest_json
    try:
        ok, parsed, err = caller(
            system_instruction=_SYSTEM_PROMPT,
            user_parts=user_parts,
            api_key=api_key,
            max_output_tokens=max_toks,
            temperature=0.2,
            timeout_sec=to_val,
            thinking_budget=tb_val,
        )
    except TypeError:
        try:
            ok, parsed, err = caller(
                system_instruction=_SYSTEM_PROMPT,
                user_parts=user_parts,
                api_key=api_key,
                max_output_tokens=max_toks,
                temperature=0.2,
                timeout_sec=to_val,
            )
        except TypeError:
            ok, parsed, err = caller(
                system_instruction=_SYSTEM_PROMPT,
                user_parts=user_parts,
                api_key=api_key,
                max_output_tokens=max_toks,
                temperature=0.2,
            )
    if not ok or not isinstance(parsed, dict):
        return {
            "ok": False,
            "reply_kh": f"⚠️ មិនអាចទាក់ទង Gemini បានទេ៖ {str(err)[:140]}",
            "action": "answer",
            "params": {},
            "needs_confirm": False,
            "confirm_summary_kh": "",
            "error": str(err or "gemini_failed"),
        }

    parsed = _sanitize_utf8_mojibake_deep(parsed)
    action = str(parsed.get("action") or "answer").strip().lower()
    params = parsed.get("params") if isinstance(parsed.get("params"), dict) else {}
    reply_kh = unicodedata.normalize("NFC", str(parsed.get("reply_kh") or "").strip())
    if att_sum.get("notes"):
        note_joined = " | ".join(str(n) for n in att_sum["notes"][:2])
        if note_joined and note_joined not in reply_kh:
            reply_kh = f"{reply_kh} ({note_joined})".strip()
    ai_confirm = bool(parsed.get("needs_confirm", False))
    ai_confirm_txt = unicodedata.normalize("NFC", str(parsed.get("confirm_summary_kh") or "").strip())

    allowed, guard_confirm, guard_reason = _ob.check_action_safety(action, params, context=context)
    if not allowed:
        return {
            "ok": True,
            "reply_kh": guard_reason,
            "action": "answer",
            "params": {},
            "needs_confirm": False,
            "confirm_summary_kh": "",
            "error": "",
        }

    needs_confirm = ai_confirm or guard_confirm
    confirm_summary = guard_reason or ai_confirm_txt or reply_kh
    if not reply_kh:
        reply_kh = confirm_summary if needs_confirm else "បានរួចរាល់ហើយ!"

    return {
        "ok": True,
        "reply_kh": reply_kh,
        "action": action,
        "params": params,
        "needs_confirm": needs_confirm,
        "confirm_summary_kh": confirm_summary if needs_confirm else "",
        "error": "",
    }


# ---------------------------------------------------------------------------
# Rich Document Blueprint Planner (`word_create_rich` / `excel_create_rich` / `ppt_create_rich`)
# ---------------------------------------------------------------------------

_EXCEL_FUNC_START_RE = re.compile(
    r"^(SUM|SUMIF|SUMIFS|AVERAGE|AVERAGEIF|COUNT|COUNTA|COUNTIF|COUNTIFS|"
    r"IF|IFS|MIN|MAX|RANK|ROUND|MEDIAN|VLOOKUP|XLOOKUP|INDEX|MATCH|PERCENTRANK|STDEV|PRODUCT)\s*\(",
    re.IGNORECASE,
)

_APP_EXT_MAP: Dict[str, str] = {
    "word": ".docx",
    "excel": ".xlsx",
    "powerpoint": ".pptx",
}

_APP_ACTION_MAP: Dict[str, str] = {
    "word": "word_create_rich",
    "excel": "excel_create_rich",
    "powerpoint": "ppt_create_rich",
}

_RICH_BLUEPRINT_SYSTEM_PROMPT = (
    "You are DARA Rich Office Architect creating publication-quality Microsoft Word, Excel, "
    "and PowerPoint documents from a user's Khmer or English wish.\n"
    "Respond in natural, accurate Cambodian Khmer (Unicode NFC), unless the user explicitly asks for English.\n"
    "Return STRICT JSON ONLY with this exact schema:\n"
    "{\n"
    '  "reply_kh": "សង្ខេបខ្លីៗអំពីឯកសារដែលនឹងបង្កើត",\n'
    '  "jobs": [\n'
    "    {\n"
    '      "app": "word" | "excel" | "powerpoint",\n'
    '      "action": "word_create_rich" | "excel_create_rich" | "ppt_create_rich",\n'
    '      "filename": "clean_name_without_invalid_chars",\n'
    '      "spec": { ... }\n'
    "    }\n"
    "  ]\n"
    "}\n\n"
    "If the user asks for multiple files (e.g. a Word report AND a PowerPoint deck), include multiple jobs in sequential order!\n\n"
    "Spec schemas by app:\n"
    "1) word (`word_create_rich`):\n"
    '  {"title": "...", "subtitle": "...", "header_text": "...", "footer_text": "...", '
    '"doc_type": "report|lesson_plan|formal_letter|research", '
    '"introduction": "...", '
    '"sections": [{"heading": "១. ...", "paragraphs": ["..."], "bullets": ["..."]}], '
    '"tables": [{"caption": "...", "headers": ["..."], "rows": [["..."]]}], '
    '"conclusion": "...", '
    '"signature_block": {"place_date": "រាជធានីភ្នំពេញ, ថ្ងៃទី... ខែ... ឆ្នាំ...", "left_role": "អ្នករៀបចំ", "left_name": "...", "right_role": "ប្រធាន", "right_name": "..."}}\n'
    '  (For creative/story requests like jokes, short stories, poems, or essays: use "doc_type": "story", '
    'engaging "title", rich narrative "paragraphs" across sections, optional moral/lesson in "conclusion", and "tables": [] — tables are optional!)\n\n'
    "2) excel (`excel_create_rich`):\n"
    '  {"sheet_name": "ទិន្នន័យ", "title": "...", "subtitle": "...", '
    '"headers": ["ល.រ", "ឈ្មោះ", ...], '
    '"rows": [[1, "ឈ្មោះ", 85, ...]], '
    '"column_formats": {"C": "#,##0", "D": "0.0%", "E": "$#,##0.00"}, '
    '"formulas": {"F4": "=SUM(C4:E4)", "G4": "=AVERAGE(C4:E4)"}, '
    '"summary_row": {"label": "សរុប / មធ្យម", "formulas": {"C14": "=SUM(C4:C13)"}}, '
    '"kpi_cards": [{"label": "សរុប", "formula": "=SUM(C4:C13)"}], '
    '"chart": {"type": "bar", "title": "...", "label_col": 2, "data_cols": [3, 4]}}\n'
    "  CRITICAL EXCEL RULE: NEVER hardcode totals/averages/ranks/pass-fail! ALWAYS write dynamic Excel formulas starting with '=' (=SUM, =AVERAGE, =IF, =COUNTIF, =RANK).\n"
    "  Note: Match formula row numbers EXACTLY to the written sheet row! If headers are written on Row 1, data rows start at Row 2 (`=C2*D2`, `=C3*D3`, ...). When appending below an existing table, start at `next_append_row`.\n\n"
    "3) powerpoint (`ppt_create_rich`):\n"
    '  {"deck_title": "...", "palette": {"primary": "#0F172A", "accent": "#0284C7", "bg": "#F8FAFC"}, '
    '"slides": [\n'
    '    {"layout": "cover", "title": "...", "subtitle": "...", "image_query": "short english photo query", "notes": "Speaker notes in Khmer"},\n'
    '    {"layout": "agenda|image_right|image_left|two_column|comparison|summary|conclusion", '
    '"title": "...", "subtitle": "...", "bullets": ["..."], '
    '"left_column": {"heading": "...", "bullets": ["..."]}, '
    '"right_column": {"heading": "...", "bullets": ["..."]}, '
    '"image_query": "short english wikipedia photo query", "notes": "Speaker notes in Khmer"}\n'
    "  ]}\n"
    "  Use 6-9 varied slides with concise bullets, helpful English `image_query` phrases for real photos, and Khmer speaker notes.\n\n"
    "FAITHFUL ATTACHMENT RECREATION RULES (when IMAGE or PDF attachments are provided):\n"
    "- Word: Extract ALL readable Khmer/English lines, letterhead/header, titles, numbered sections, bullets, AND full tables faithfully. "
    "NEVER truncate or invent blurry words — write `[មិនច្បាស់]` for unreadable words and mention them briefly in `reply_kh`.\n"
    "- Excel: Extract headers, rows, columns, and numbers accurately into the matching row/column. Use dynamic Excel formulas (`=SUM(...)`, `=AVERAGE(...)`, `=C{r}*D{r}`) matching the EXACT target row index `r` (headers row 1 -> data starts row 2; or if title/subtitle rows exist above headers, offset `r` accurately!).\n"
    "- PowerPoint: Transform attachment content cleanly into varied `16:9` slides with Khmer speaker notes.\n"
    "- Honest Note: If the source attachment contains official stamps, seals, logos, or complex vector graphics that cannot be drawn identically as text/tables, briefly note that in `reply_kh`."
)


def _normalize_nfc_deep(val: Any) -> Any:
    """Recursively repairs Latin-1 mojibake and applies Unicode NFC normalization."""
    return _sanitize_utf8_mojibake_deep(val)


def normalize_office_app_name(raw_app: str) -> str:
    s = str(raw_app or "auto").strip().lower()
    if s in ("word", "doc", "docx", "writer"):
        return "word"
    if s in ("excel", "xls", "xlsx", "sheet", "calc"):
        return "excel"
    if s in ("powerpoint", "ppt", "pptx", "slide", "slides", "deck"):
        return "powerpoint"
    return "auto"


def infer_target_app(prompt: str, target_app: str = "auto") -> List[str]:
    """Determines target Office app(s) from explicit pill selection or prompt keywords."""
    explicit = normalize_office_app_name(target_app)
    if explicit in ("word", "excel", "powerpoint"):
        return [explicit]

    low = unicodedata.normalize("NFC", str(prompt or "")).lower()
    matched: List[Tuple[int, str]] = []

    word_kw = ("word", "docx", "របាយការណ៍", "កិច្ចតែងការ", "លិខិត", "សំណេរ", "អត្ថបទ", "ស្រាវជ្រាវ", "lesson plan", "report", "letter", "essay")
    excel_kw = ("excel", "xlsx", "តារាង", "ពិន្ទុ", "ចំណូល", "ចំណាយ", "វត្តមាន", "រូបមន្ត", "spreadsheet", "budget", "attendance", "formula", "gradebook", "score")
    ppt_kw = ("powerpoint", "pptx", "ppt", "ស្លាយ", "បទបង្ហាញ", "slides", "presentation", "deck")

    def _first_pos(keywords: Sequence[str]) -> Optional[int]:
        positions = [low.find(kw) for kw in keywords if kw in low]
        return min(positions) if positions else None

    for app_name, kws in (("word", word_kw), ("excel", excel_kw), ("powerpoint", ppt_kw)):
        pos = _first_pos(kws)
        if pos is not None:
            matched.append((pos, app_name))

    if not matched:
        return ["word"]
    matched.sort(key=lambda item: item[0])
    # Deduplicate preserving prompt mention order
    seen: List[str] = []
    for _p, a in matched:
        if a not in seen:
            seen.append(a)
    return seen


def _coerce_formula_str(raw: Any) -> Optional[str]:
    """Returns normalized dynamic formula starting with `=`, or `None` if hardcoded/invalid."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return None
    s = unicodedata.normalize("NFC", str(raw).strip())
    if not s:
        return None
    if s.startswith("="):
        return s
    if _EXCEL_FUNC_START_RE.match(s):
        return f"={s}"
    return None


def _col_letter_from_index(col_idx_1based: int) -> str:
    n = max(1, int(col_idx_1based))
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def enforce_excel_dynamic_formulas(spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Ensures Excel blueprint specs use dynamic `=` formulas rather than hardcoded totals:
      - Prepends `=` to bare formula calls (`SUM(...)` -> `=SUM(...)`)
      - Drops hardcoded numeric constants mistakenly placed in `formulas`
      - Normalizes inline formula cells inside `rows`
      - Auto-adds `summary_row` `=SUM(...)` / `=AVERAGE(...)` for numeric columns when absent
    """
    clean = _normalize_nfc_deep(spec if isinstance(spec, dict) else {})
    headers = list(clean.get("headers") or [])
    rows = [list(r) for r in (clean.get("rows") or []) if isinstance(r, (list, tuple))]
    clean["headers"] = headers
    clean["rows"] = rows

    # Normalize inline formulas inside rows
    for r_idx, row in enumerate(rows):
        for c_idx, val in enumerate(row):
            if isinstance(val, str) and _EXCEL_FUNC_START_RE.match(val.strip()):
                rows[r_idx][c_idx] = f"={val.strip()}"

    # Clean `formulas` dict or list
    raw_f = clean.get("formulas")
    clean_formulas: Dict[str, str] = {}
    if isinstance(raw_f, dict):
        for coord, expr in raw_f.items():
            f_str = _coerce_formula_str(expr)
            if coord and f_str:
                clean_formulas[str(coord).strip().upper()] = f_str
    elif isinstance(raw_f, list):
        for item in raw_f:
            if not isinstance(item, dict):
                continue
            coord = str(item.get("cell") or "").strip().upper()
            f_str = _coerce_formula_str(item.get("formula"))
            if coord and f_str:
                clean_formulas[coord] = f_str
    clean["formulas"] = clean_formulas

    # Clean `summary_row` formulas
    sum_row = clean.get("summary_row") if isinstance(clean.get("summary_row"), dict) else {}
    sum_formulas_raw = sum_row.get("formulas") if isinstance(sum_row.get("formulas"), dict) else {}
    sum_formulas: Dict[str, str] = {}
    for coord, expr in sum_formulas_raw.items():
        f_str = _coerce_formula_str(expr)
        if coord and f_str:
            sum_formulas[str(coord).strip().upper()] = f_str

    # Auto-add dynamic summary row formulas if numeric data exists and no summary/formulas provided
    data_start_row = 4 if (clean.get("title") or clean.get("subtitle")) else 2
    if rows and not sum_formulas:
        data_end_row = data_start_row + len(rows) - 1
        num_cols = max((len(r) for r in rows), default=len(headers))
        for c_idx in range(1, num_cols + 1):
            hdr_low = str(headers[c_idx - 1]).lower() if (c_idx - 1) < len(headers) else ""
            if any(skip in hdr_low for skip in ("ល.រ", "no", "id", "លេខរៀង", "year", "ឆ្នាំ")):
                continue
            numeric_cnt = 0
            for r in rows:
                if (c_idx - 1) < len(r):
                    v = r[c_idx - 1]
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        numeric_cnt += 1
            if numeric_cnt >= max(1, len(rows) // 2):
                col_let = _col_letter_from_index(c_idx)
                agg_fn = "AVERAGE" if any(k in hdr_low for k in ("មធ្យម", "avg", "average", "ភាគរយ", "%")) else "SUM"
                sum_formulas[f"{col_let}{data_end_row + 1}"] = f"={agg_fn}({col_let}{data_start_row}:{col_let}{data_end_row})"

    if sum_formulas:
        clean["summary_row"] = {
            "label": str(sum_row.get("label") or "សរុប").strip(),
            "formulas": sum_formulas,
        }

    # Clean `kpi_cards` formulas
    kpis_out: List[Dict[str, str]] = []
    for kpi in list(clean.get("kpi_cards") or []):
        if not isinstance(kpi, dict):
            continue
        f_str = _coerce_formula_str(kpi.get("formula"))
        lbl = str(kpi.get("label") or "").strip()
        if lbl and f_str:
            kpis_out.append({"label": lbl, "formula": f_str})
    clean["kpi_cards"] = kpis_out
    return clean


def _normalize_job_dict(raw_job: Dict[str, Any], fallback_app: str, prompt: str) -> Optional[Dict[str, Any]]:
    raw_app = normalize_office_app_name(str(raw_job.get("app") or fallback_app))
    if raw_app == "auto":
        raw_action = str(raw_job.get("action") or "").lower()
        if "excel" in raw_action:
            raw_app = "excel"
        elif "ppt" in raw_action or "powerpoint" in raw_action:
            raw_app = "powerpoint"
        elif "word" in raw_action:
            raw_app = "word"
        else:
            raw_app = fallback_app if fallback_app in _APP_ACTION_MAP else infer_target_app(prompt)[0]

    action = _APP_ACTION_MAP[raw_app]
    ext = _APP_EXT_MAP[raw_app]
    spec = _normalize_nfc_deep(raw_job.get("spec") if isinstance(raw_job.get("spec"), dict) else {})
    if not spec:
        # Allow flat spec fields if AI omitted nested `spec`
        spec = _normalize_nfc_deep({k: v for k, v in raw_job.items() if k not in ("app", "action", "filename")})

    if raw_app == "excel":
        spec = enforce_excel_dynamic_formulas(spec)
    elif raw_app == "powerpoint":
        if not isinstance(spec.get("slides"), list):
            spec["slides"] = []
        for idx, sl in enumerate(spec["slides"]):
            if isinstance(sl, dict):
                sl.setdefault("layout", "cover" if idx == 0 else ("image_right" if idx % 2 == 1 else "image_left"))
                sl.setdefault("notes", "")

    stem_hint = str(
        raw_job.get("filename")
        or spec.get("title")
        or spec.get("deck_title")
        or spec.get("sheet_name")
        or f"{raw_app}_document"
    )
    safe_name = _op.sanitize_office_filename(stem_hint, default_stem=raw_app, ext=ext)
    return {
        "app": raw_app,
        "action": action,
        "filename": safe_name,
        "spec": spec,
    }


def plan_document_from_wish(
    prompt: str,
    target_app: str = "auto",
    doc_mode: str = "new",
    preferences: Optional[Dict[str, Any]] = None,
    history: Optional[Sequence[Dict[str, str]]] = None,
    context: Optional[Dict[str, Any]] = None,
    api_key: Optional[str] = None,
    gemini_caller: Any = None,
    attachments: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """
    Single-pass Gemini REST JSON planner turning a free-form Khmer/English wish
    (plus optional Image/PDF attachments) into one or more rich document jobs
    (`word_create_rich`, `excel_create_rich`, `ppt_create_rich`). Applies Unicode NFC
    normalization, filename sanitization, and dynamic Excel formula enforcement.
    """
    clean_prompt = unicodedata.normalize("NFC", str(prompt or "").strip())
    if not clean_prompt and attachments:
        clean_prompt = _aload.DEFAULT_ATTACHMENT_PROMPT
    if not clean_prompt:
        return {
            "ok": False,
            "reply_kh": "សូមវាយបំណង ឬពាក្យបញ្ជាជាមុនសិន។",
            "jobs": [],
            "error": "empty_prompt",
        }

    norm_app = normalize_office_app_name(target_app)
    inferred_apps = infer_target_app(clean_prompt, target_app=norm_app)
    norm_mode = "edit" if str(doc_mode or "new").strip().lower() == "edit" else "new"
    prefs = preferences if isinstance(preferences, dict) else {}

    user_meta = {
        "target_app": norm_app,
        "suggested_apps": inferred_apps,
        "doc_mode": norm_mode,
        "preferences": prefs,
    }
    ctx_block = _format_context_summary(context) if norm_mode == "edit" else "Active Office: (creating brand-new document)"

    att_parts, att_sum = _prepare_attachment_parts(attachments, clean_prompt)
    has_atts = bool(att_parts)
    user_parts: List[Dict[str, Any]] = list(att_parts)
    att_note = (
        "\n\n[Attachment Recreation Instructions]\n"
        "- Carefully read EVERY attached image/PDF page.\n"
        "- Recreate ALL readable Khmer/English text, headers, bullets, and tables completely.\n"
        "- Use `[មិនច្បាស់]` for any unreadable/blurry text and mention it in `reply_kh`.\n"
        "- If stamps/seals/logos/complex drawings appear, mention honestly in `reply_kh` that they cannot be recreated identically as text/tables."
        if has_atts
        else ""
    )
    user_parts.append({
        "text": (
            f"[Composer Options]\n{json.dumps(user_meta, ensure_ascii=False)}\n\n"
            f"[Context]\n{ctx_block}{att_note}\n\n"
            f"[User Wish]\n{clean_prompt}"
        )
    })

    # Keep exact baseline defaults (`thinking_budget=512`, `timeout=22s`) when no attachments;
    # elevate ONLY when reading attached images/PDFs!
    tb_val = 1024 if has_atts else 512
    to_val = (5.0, 44.0) if has_atts else (4.0, 22.0)
    max_toks = 8192 if has_atts else 4096

    caller = gemini_caller or _da._call_gemini_rest_json
    try:
        ok, parsed, err = caller(
            system_instruction=_RICH_BLUEPRINT_SYSTEM_PROMPT,
            user_parts=user_parts,
            api_key=api_key,
            max_output_tokens=max_toks,
            temperature=0.15 if has_atts else 0.2,
            timeout_sec=to_val,
            thinking_budget=tb_val,
        )
    except TypeError:
        ok, parsed, err = caller(
            system_instruction=_RICH_BLUEPRINT_SYSTEM_PROMPT,
            user_parts=user_parts,
            api_key=api_key,
            max_output_tokens=max_toks,
            temperature=0.15 if has_atts else 0.2,
        )
    if not ok or not isinstance(parsed, dict):
        return {
            "ok": False,
            "reply_kh": f"⚠️ មិនអាចរៀបចំប្លង់ឯកសារបានទេ៖ {str(err)[:160]}",
            "jobs": [],
            "error": str(err or "gemini_failed"),
        }

    parsed_nfc = _normalize_nfc_deep(parsed)
    raw_jobs = parsed_nfc.get("jobs")
    jobs_out: List[Dict[str, Any]] = []
    if isinstance(raw_jobs, list) and raw_jobs:
        for idx, rj in enumerate(raw_jobs):
            if not isinstance(rj, dict):
                continue
            fb_app = inferred_apps[idx] if idx < len(inferred_apps) else inferred_apps[0]
            norm_j = _normalize_job_dict(rj, fallback_app=fb_app, prompt=clean_prompt)
            if norm_j is not None:
                # Respect explicit app pill selection when user picked a single app
                if norm_app in ("word", "excel", "powerpoint") and norm_j["app"] != norm_app:
                    continue
                jobs_out.append(norm_j)
    elif isinstance(parsed_nfc.get("spec"), dict) or parsed_nfc.get("title") or parsed_nfc.get("slides") or parsed_nfc.get("headers"):
        single_j = _normalize_job_dict(parsed_nfc, fallback_app=inferred_apps[0], prompt=clean_prompt)
        if single_j is not None:
            jobs_out.append(single_j)

    if not jobs_out and isinstance(raw_jobs, list) and raw_jobs:
        # Fallback if explicit filter dropped every job: re-bind first job to chosen app
        for rj in raw_jobs[:1]:
            if isinstance(rj, dict):
                forced = dict(rj)
                forced["app"] = inferred_apps[0]
                norm_j = _normalize_job_dict(forced, fallback_app=inferred_apps[0], prompt=clean_prompt)
                if norm_j is not None:
                    jobs_out.append(norm_j)

    if not jobs_out:
        return {
            "ok": False,
            "reply_kh": "⚠️ AI មិនបានផ្ដល់ប្លង់ឯកសារត្រឹមត្រូវទេ — សូមសាកល្បងម្ដងទៀត។",
            "jobs": [],
            "error": "empty_jobs",
        }

    reply_kh = str(parsed_nfc.get("reply_kh") or "").strip()
    if not reply_kh:
        labels = ", ".join(j["filename"] for j in jobs_out)
        reply_kh = f"បានរៀបចំប្លង់ឯកសាររួចរាល់៖ {labels}"
    if att_sum.get("notes"):
        note_joined = " | ".join(str(n) for n in att_sum["notes"][:2])
        if note_joined and note_joined not in reply_kh:
            reply_kh = f"{reply_kh} ({note_joined})".strip()

    return {
        "ok": True,
        "reply_kh": reply_kh,
        "jobs": jobs_out,
        "error": "",
    }

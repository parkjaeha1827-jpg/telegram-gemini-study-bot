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
import unicodedata
from typing import Any, Dict, List, Optional, Sequence

try:
    import desktop_agent as _da
    import office_bridge as _ob
except ImportError:
    from pc_agent import desktop_agent as _da  # type: ignore
    from pc_agent import office_bridge as _ob  # type: ignore


_SYSTEM_PROMPT = (
    "You are DARA Office AI Copilot docked inside Microsoft Word, Excel, and PowerPoint.\n"
    "Respond in natural, clear, accurate Cambodian Khmer (unless user asks in English).\n"
    "Return STRICT JSON ONLY with keys:\n"
    '{"reply_kh": "...", "action": "answer", "params": {}, "needs_confirm": false, "confirm_summary_kh": ""}\n\n'
    "Allowed actions ONLY (never VBA/macros/shell!):\n"
    "- answer (chat/explain/translate/analyze/write code/math WITHOUT modifying the open Office file)\n"
    "- Word: word_insert_at_cursor {text}, word_replace_selection {text, replace_entire_doc}, "
    "word_append_paragraph {text}, word_insert_table {headers, rows}, word_apply_khmer_font {font_name, size_pt}\n"
    "- Excel: excel_write_formula {cell, formula}, excel_fill_cells {start_cell, headers, rows}, "
    "excel_create_table {start_cell, headers, rows}, excel_create_chart {range, title}, excel_format_range {range, bold, font_name}\n"
    "- PowerPoint: ppt_edit_active_slide {title, bullets}, ppt_add_new_slide {title, bullets, image_query}, "
    "ppt_add_speaker_notes {notes}, ppt_replace_slide_text {text}\n\n"
    "Rules:\n"
    "- If the user asks a question ('ពន្យល់', 'តើ...ម៉េច?', 'explain', 'analyze', 'code', 'solve'), use action='answer'.\n"
    "- If the user asks to edit/insert/create inside the active Office file, use the matching action and give a short Khmer reply_kh.\n"
    "- Set needs_confirm=true for destructive overwrites (full replace, deleting, overwriting populated Excel cells)."
)


def _format_context_summary(context: Optional[Dict[str, Any]]) -> str:
    if not isinstance(context, dict) or not context.get("ok"):
        return "Active Office: (none or unreadable)"
    kind = str(context.get("kind") or "")
    compact = {k: v for k, v in context.items() if k != "badge_label"}
    if kind == "excel" and isinstance(compact.get("values"), list):
        compact["values"] = compact["values"][:40]
        compact["formulas"] = (compact.get("formulas") or [])[:40]
    try:
        return json.dumps(compact, ensure_ascii=False)[:10000]
    except Exception:
        return f"Active Office: {kind}"


def plan_office_copilot_turn(
    user_text: str,
    context: Optional[Dict[str, Any]] = None,
    history: Optional[Sequence[Dict[str, str]]] = None,
    screenshot_jpeg: Optional[bytes] = None,
    api_key: Optional[str] = None,
    gemini_caller: Any = None,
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
    user_parts.append({
        "text": f"[Active Office Context]\n{ctx_block}{hist_block}\n\n[User Request]\n{clean_user}"
    })

    caller = gemini_caller or _da._call_gemini_rest_json
    ok, parsed, err = caller(
        system_instruction=_SYSTEM_PROMPT,
        user_parts=user_parts,
        api_key=api_key,
        max_output_tokens=2048,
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

    action = str(parsed.get("action") or "answer").strip().lower()
    params = parsed.get("params") if isinstance(parsed.get("params"), dict) else {}
    reply_kh = unicodedata.normalize("NFC", str(parsed.get("reply_kh") or "").strip())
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

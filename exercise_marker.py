"""
exercise_marker.py - Unified `/mark` & Multi-Column Sheet Marking Router
========================================================================
Coordinates:
1. Fast single-pass image exercise marking (`/mark` on short <=25-30Q worksheet photos)
   using Gemini Vision normalized `box_2d` `[ymin, xmin, ymax, xmax]` + `Pillow` 2x anti-aliased overlay.
2. Multi-column 50-200+ Answer Sheet workflows via `sheet_marker.py`:
   - Mode 1 (`/sheet_fill` or `/mark` with Answer Key): `0` Gemini calls, regex key parse -> in-place PDF/DOCX/Image.
   - Mode 2 (`/sheet_start` -> `/sheet_solve` -> `sheet_next:`/`sheet_render:`/`sheet_cancel:`):
     Two-file workflow storing ONLY Telegram `file_id`s + compact solved JSON in Redis (`sheet_job:{user_id}`).
"""

from __future__ import annotations

import html as _html
import io
import json
import os
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import sheet_marker as _sm


MAX_SHEET_FILE_BYTES = _sm.MAX_QUESTION_PDF_BYTES  # 15 MB Telegram Bot limit
MARK_FORCE_REPLY_MARKER = "📝 <b>បំពេញសន្លឹកចម្លើយ &amp; គូសលំហាត់ (/mark)</b>"

BOT_CAPABILITIES = [
    {
        "category": "study",
        "command": "/mark",
        "aliases": ["/sheet_start", "/sheet_solve", "/sheet_fill", "/sheet_cancel"],
        "short_desc": "គូស & បំពេញសន្លឹកចម្លើយ (PDF / Word .docx / រូបភាព 50–200+ សំណួរ) លើឯកសារដើម",
        "usage": "/mark (ភ្ជាប់ PDF/Word/រូបភាព) ឬ /sheet_start ➜ /sheet_solve ➜ /sheet_fill",
        "example": "/sheet_fill 1.B 2.D 151.C (end up)",
        "menu_visible": True,
        "priority": 19,
    }
]


# ---------------------------------------------------------------------------
# ForceReply & Safe Helpers (Never steals plain KaTeX homework photos)
# ---------------------------------------------------------------------------

def is_mark_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(reply_to_msg, dict):
        return False
    txt = str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "")
    return "បំពេញសន្លឹកចម្លើយ" in txt and "(/mark)" in txt


def is_mark_session_active(chat_id: int) -> bool:
    # Deliberately returns False so uncaptioned photos ALWAYS route to KaTeX Solver by default.
    return False


def _eff_uid(chat_id: int, user_id: Any = None) -> Any:
    return user_id if user_id is not None else chat_id


def _extract_media_from_msg(
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Returns `{"file_id": str, "mime": str, "name": str, "is_photo": bool, "size": int}`
    checking direct attachment first, then `reply_to_msg`.
    """
    sources: List[Tuple[Any, Any]] = [(photo, document)]
    if isinstance(reply_to_msg, dict):
        sources.append((reply_to_msg.get("photo"), reply_to_msg.get("document")))

    for p_item, d_item in sources:
        if isinstance(d_item, dict) and d_item.get("file_id"):
            fname = str(d_item.get("file_name") or "document").strip()
            mime = str(d_item.get("mime_type") or "").strip().lower()
            if not mime:
                ext = os.path.splitext(fname.lower())[1]
                if ext == ".pdf":
                    mime = "application/pdf"
                elif ext == ".docx":
                    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                elif ext == ".png":
                    mime = "image/png"
                elif ext in (".jpg", ".jpeg"):
                    mime = "image/jpeg"
            return {
                "file_id": str(d_item["file_id"]),
                "mime": mime or "application/octet-stream",
                "name": fname,
                "is_photo": mime.startswith("image/"),
                "size": int(d_item.get("file_size") or 0),
            }
        if isinstance(p_item, list) and p_item:
            best = p_item[-1] if isinstance(p_item[-1], dict) else {}
            if best.get("file_id"):
                return {
                    "file_id": str(best["file_id"]),
                    "mime": "image/jpeg",
                    "name": "sheet_photo.jpg",
                    "is_photo": True,
                    "size": int(best.get("file_size") or 0),
                }
        elif isinstance(p_item, dict) and p_item.get("file_id"):
            return {
                "file_id": str(p_item["file_id"]),
                "mime": "image/jpeg",
                "name": "sheet_photo.jpg",
                "is_photo": True,
                "size": int(p_item.get("file_size") or 0),
            }
    return None


def _is_supported_sheet_media(media: Optional[Dict[str, Any]]) -> bool:
    if not media:
        return False
    ext = os.path.splitext(str(media.get("name") or "").lower())[1]
    mime = str(media.get("mime") or "").lower()
    return (
        ext in (".pdf", ".docx", ".png", ".jpg", ".jpeg", ".webp")
        or mime in ("application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        or mime.startswith("image/")
    )


def _send_mark_help(bot: Any, chat_id: int, message_id: Optional[int]) -> None:
    msg = (
        f"{MARK_FORCE_REPLY_MARKER}\n\n"
        "📌 <b>របៀបប្រើប្រាស់ (គាំទ្រ PDF / Word .docx / រូបភាព 50–200+ សំណួរ)៖</b>\n\n"
        "1️⃣ <b>បំពេញដោយ Answer Key ភ្លាមៗ (0.5s — គ្មានការហៅ AI)៖</b>\n"
        "• Reply ឬផ្ញើសន្លឹកចម្លើយជាមួយ Caption៖\n"
        "  <code>/sheet_fill 1.B 2.D 3.A ... 151.C (end up)</code>\n"
        "• Options៖ <code>style=fill|circle|check</code> <code>color=blue|red|black</code> <code>score=auto</code>\n\n"
        "2️⃣ <b>សន្លឹកចម្លើយ + ក្រដាសសំណួរ (២ ឯកសារ / រហូតដល់ 200+ សំណួរ)៖</b>\n"
        "• ជំហានទី ១៖ ផ្ញើសន្លឹកចម្លើយទទេ (PDF/Word/រូប) ជាមួយ <code>/sheet_start</code>\n"
        "• ជំហានទី ២៖ ផ្ញើក្រដាសសំណួរ (PDF/Word/រូប Album) ជាមួយ <code>/sheet_solve</code>\n"
        "• វាយ <code>/sheet_cancel</code> ដើម្បីលុបការងារកំពុងរង់ចាំ\n\n"
        "3️⃣ <b>សន្លឹកលំហាត់ ១ ទំព័រ (<= 25 សំណួរ)៖</b>\n"
        "• ផ្ញើរូបភាព/PDF ជាមួយ Caption <code>/mark</code>"
    )
    bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")


# ---------------------------------------------------------------------------
# Fast Single-Pass Image Exercise Marker (<= 25-30 Qs)
# ---------------------------------------------------------------------------

def mark_single_page_exercise_image(
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
    style: str = "circle",
    color: str = "red",
) -> Tuple[bool, bytes, str, str]:
    """
    Solves a short single-page exercise image (<= 25-30 questions) in 1 Gemini Vision pass,
    asking ONLY for short answers + normalized `box_2d` `[ymin, xmin, ymax, xmax]`,
    and draws 2x supersampled anti-aliased markings with `Pillow` after EXIF normalization.
    Returns `(ok, out_bytes, summary_html, error_msg)`.
    """
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    import image_to_code_service as _itc

    prompt = (
        "Inspect this worksheet/exercise photo and solve all visible questions (up to ~30 questions).\n"
        "Return STRICT JSON ONLY:\n"
        '{"items": [{"q": "1", "ans": "B", "text": "went", "box_2d": [ymin, xmin, ymax, xmax], "mark_type": "circle"}]}\n'
        "Rules:\n"
        "- `box_2d` MUST be `[ymin, xmin, ymax, xmax]` normalized `0..1000` tightly around the target blank line OR chosen option label.\n"
        "- `mark_type` is `circle` for multiple choice / options or `write` for fill-in-the-blank.\n"
        "- Keep `text` concise (<= 6 words)."
    )
    ok, raw, err = _itc._call_gemini_vision(
        image_bytes=image_bytes,
        mime_type=mime_type,
        prompt_text=prompt,
        max_output_tokens=3200,
        temperature=0.1,
        timeout_sec=(4.0, 22.0),
        fast_only=False,
        thinking_budget=1024,
    )
    if not ok or not raw:
        return False, b"", "", err or "Gemini Vision Failed"

    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return False, b"", "", "AI មិនបានផ្ដល់ទីតាំង JSON ត្រឡប់មកទេ។"

    try:
        data = json.loads(m.group(0))
    except Exception as exc:
        return False, b"", "", f"Invalid JSON: {exc}"

    items = data.get("items") or []
    if not isinstance(items, list) or not items:
        return False, b"", "", "រកមិនឃើញសំណួរច្បាស់លាស់នៅលើរូបភាពនេះទេ។"

    base = ImageOps.exif_transpose(Image.open(io.BytesIO(image_bytes))).convert("RGBA")
    w, h = base.size

    rgb = (205, 32, 32) if color == "red" else ((24, 24, 28) if color == "black" else (18, 60, 144))
    overlay = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    font_path = _sm._find_khmer_font_path()
    summary_lines: List[str] = []

    for it in items[:40]:
        if not isinstance(it, dict):
            continue
        q_lbl = str(it.get("q") or "").strip()
        ans_lbl = str(it.get("ans") or "").strip()
        txt_lbl = str(it.get("text") or "").strip()
        mtype = str(it.get("mark_type") or style or "circle").lower()
        box = it.get("box_2d")
        if not (isinstance(box, list) and len(box) == 4):
            continue
        try:
            y0_n, x0_n, y1_n, x1_n = [max(0.0, min(1000.0, float(v))) for v in box]
        except (TypeError, ValueError):
            continue
        x0, y0 = (x0_n / 1000.0) * w * 2.0, (y0_n / 1000.0) * h * 2.0
        x1, y1 = (x1_n / 1000.0) * w * 2.0, (y1_n / 1000.0) * h * 2.0
        if x1 <= x0 + 4 or y1 <= y0 + 4:
            continue

        bh = max(16.0, y1 - y0)
        bw = max(16.0, x1 - x0)
        stroke = max(4, int(round(min(bh, bw) * 0.14)))

        if mtype == "circle" or style == "circle":
            pad = max(4.0, bh * 0.18)
            draw.ellipse([x0 - pad, y0 - pad, x1 + pad, y1 + pad], outline=rgb + (235,), width=stroke)
        elif style == "check":
            cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
            r = min(bw, bh) * 0.42
            draw.line([(cx - r * 0.65, cy), (cx - r * 0.1, cy + r * 0.55), (cx + r * 0.8, cy - r * 0.6)], fill=rgb + (240,), width=stroke)
        else:
            disp = txt_lbl or ans_lbl
            fsize = max(20, int(round(bh * 0.72)))
            try:
                fnt = ImageFont.truetype(font_path, fsize) if font_path else ImageFont.load_default()
            except Exception:
                fnt = ImageFont.load_default()
            if disp:
                draw.text(((x0 + x1) / 2.0, (y0 + y1) / 2.0), disp, fill=rgb + (242,), font=fnt, anchor="mm")

        shown = f"{ans_lbl} ({txt_lbl})".strip() if (ans_lbl and txt_lbl and ans_lbl.lower() != txt_lbl.lower()) else (ans_lbl or txt_lbl)
        if q_lbl and shown:
            summary_lines.append(f"<b>{ _html.escape(q_lbl) }.</b> {_html.escape(shown)}")

    down = overlay.resize((w, h), Image.Resampling.LANCZOS)
    merged = Image.alpha_composite(base, down).convert("RGB")
    out_buf = io.BytesIO()
    if "png" in (mime_type or "").lower():
        merged.save(out_buf, format="PNG")
    else:
        merged.save(out_buf, format="JPEG", quality=93, subsampling=0)

    summary = " | ".join(summary_lines[:20])
    return True, out_buf.getvalue(), summary, ""


# ---------------------------------------------------------------------------
# Internal PDF / DOCX Blank Sheet Heuristic
# ---------------------------------------------------------------------------

def _inspect_doc_for_sheet_vs_questions(file_bytes: bytes, ext: str) -> Dict[str, Any]:
    """
    Fast inspection (< 0.4s) to check whether an uploaded PDF/DOCX is a blank answer sheet
    waiting for `/sheet_solve` / `/sheet_fill`, or contains questions directly.
    """
    if ext == ".docx":
        q_txt = _sm._extract_questions_from_docx_bytes(file_bytes)
        q_nums = {int(m.group(1)) for m in re.finditer(r"(?:^|\n)\s*(\d{1,3})[\.\)]\s+", q_txt)}
        has_table_groups = False
        try:
            from docx import Document
            doc = Document(io.BytesIO(file_bytes))
            for tbl in doc.tables:
                grps, _ = _sm._docx_detect_table_groups(tbl)
                if grps:
                    has_table_groups = True
                    break
        except Exception:
            pass
        return {"has_questions": len(q_nums) >= 5, "has_sheet_slots": has_table_groups, "q_count": len(q_nums)}

    page_texts, has_text = _sm._extract_questions_from_pdf_bytes(file_bytes)
    joined = "\n\n".join(page_texts) if page_texts else ""
    q_nums = {int(m.group(1)) for m in re.finditer(r"(?:^|\n)\s*(\d{1,3})[\.\)]\s+\S{4,}", joined)}
    has_sheet_slots = False
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            if pdf.pages:
                slots, sum_slots, _ = _sm._detect_pdf_page_slots(pdf.pages[0])
                has_sheet_slots = bool(slots or sum_slots)
    except Exception:
        pass
    return {"has_questions": has_text and len(q_nums) >= 5, "has_sheet_slots": has_sheet_slots, "q_count": len(q_nums)}


# ---------------------------------------------------------------------------
# Unified Command Dispatcher
# ---------------------------------------------------------------------------

def dispatch_mark_or_sheet_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    from_force_reply: bool = False,
    update_id: Optional[int] = None,
    extra_args: Optional[str] = None,
    user_id: Any = None,
) -> bool:
    """
    Unified entrypoint for `/mark`, `/sheet_start`, `/sheet_solve`, `/sheet_fill`, `/sheet_cancel`.
    """
    eff_uid = _eff_uid(chat_id, user_id=user_id)
    text = unicodedata.normalize("NFC", (raw_text or "").strip())
    first_tok = text.split()[0].lower().split("@", 1)[0] if text else "/mark"
    opts = _sm.parse_mark_options(text)
    style = opts["style"]
    color = opts["color"]
    score_mode = opts["score_mode"]

    # 1. `/sheet_cancel`
    if first_tok == "/sheet_cancel":
        _sm.delete_sheet_job(eff_uid)
        bot.send_message(
            chat_id,
            "🗑️ បានលុបការងារបំពេញសន្លឹកចម្លើយដែលកំពុងរង់ចាំរួចរាល់ហើយ។",
            reply_to_message_id=message_id,
        )
        return True

    media = _extract_media_from_msg(photo=photo, document=document, reply_to_msg=reply_to_msg)

    # 2. `/sheet_start`: store ONLY sheet file_id in Redis & ask for Question Paper or Answer Key
    if first_tok == "/sheet_start":
        if not _is_supported_sheet_media(media):
            bot.send_message(
                chat_id,
                "⚠️ សូមភ្ជាប់ ឬ Reply លើ <b>សន្លឹកចម្លើយទទេ</b> (.pdf, .docx ឬរូបភាព) ជាមួយពាក្យបញ្ជា <code>/sheet_start</code>។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True
        if int(media.get("size") or 0) > MAX_SHEET_FILE_BYTES:
            bot.send_message(chat_id, "⚠️ ឯកសារសន្លឹកចម្លើយធំជាង 15MB (ដែនកំណត់ Telegram Bot 15MB)។", reply_to_message_id=message_id)
            return True

        job_state = {
            "sheet_file_id": media["file_id"],
            "sheet_mime": media["mime"],
            "sheet_name": media["name"],
            "sheet_is_photo": bool(media["is_photo"]),
            "style": style,
            "color": color,
            "score_mode": score_mode,
            "question_sources": [],
            "batches_meta": [],
            "next_batch_idx": 0,
            "answers": {},
            "total_questions_est": 0,
        }
        _sm.save_sheet_job(eff_uid, job_state)
        bot.send_message(
            chat_id,
            (
                f"✅ <b>បានរក្សាទុកសន្លឹកចម្លើយទទេ៖</b> <code>{_html.escape(media['name'])}</code>\n\n"
                "ជំហានបន្ទាប់ សូមជ្រើសរើសមួយក្នុងចំណោម ២ វិធី៖\n"
                "• <b>វិធីទី ១ (មាន Answer Key ស្រាប់ — រហ័ស 0.5s)៖</b>\n"
                "  វាយ <code>/sheet_fill 1.B 2.D 3.A ...</code>\n"
                "• <b>វិធីទី ២ (ឱ្យ AI ដោះស្រាយក្រដាសសំណួរ 50–200+ សំណួរ)៖</b>\n"
                "  ផ្ញើឯកសារក្រដាសសំណួរ (.pdf / .docx / រូប Album) ជាមួយ Caption <code>/sheet_solve</code>\n\n"
                "<i>(វាយ <code>/sheet_cancel</code> ដើម្បីបោះបង់)</i>"
            ),
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    # 3. `/sheet_fill`: Zero-LLM deterministic key fill
    if first_tok == "/sheet_fill":
        key_source = text
        if isinstance(reply_to_msg, dict):
            rep_txt = str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "").strip()
            if len(_sm.parse_answer_key(rep_txt)) > len(_sm.parse_answer_key(key_source)):
                key_source = rep_txt
        parsed_keys = _sm.parse_answer_key(key_source)
        if not parsed_keys:
            bot.send_message(
                chat_id,
                "⚠️ រកមិនឃើញ Answer Key ទេ។ សូមវាយតាមទម្រង់៖\n<code>/sheet_fill 1.B 2.D 3.A 151.C (end up)</code>",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True

        job = _sm.get_sheet_job(eff_uid)
        target_media = media
        if not _is_supported_sheet_media(target_media) and job and job.get("sheet_file_id"):
            target_media = {
                "file_id": job["sheet_file_id"],
                "mime": job.get("sheet_mime") or "application/pdf",
                "name": job.get("sheet_name") or "answer_sheet.pdf",
                "is_photo": bool(job.get("sheet_is_photo")),
                "size": 0,
            }
        if not _is_supported_sheet_media(target_media):
            bot.send_message(
                chat_id,
                "⚠️ មិនទាន់មានសន្លឹកចម្លើយទទេទេ — សូមផ្ញើ <code>/sheet_start</code> លើសន្លឹកចម្លើយជាមុនសិន ឬ Reply លើឯកសារសន្លឹកចម្លើយ។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True

        if hasattr(bot, "send_chat_action"):
            bot.send_chat_action(chat_id, "upload_document")

        orig_bytes = bot.get_file_bytes(target_media["file_id"])
        if not orig_bytes:
            bot.send_message(chat_id, "❌ មិនអាចទាញយកឯកសារសន្លឹកចម្លើយពី Telegram បានទេ។", reply_to_message_id=message_id)
            return True
        if len(orig_bytes) > MAX_SHEET_FILE_BYTES:
            bot.send_message(chat_id, "⚠️ ឯកសារធំជាង 15MB (ដែនកំណត់ Telegram Bot 15MB)។", reply_to_message_id=message_id)
            return True

        out_bytes, out_name, out_mime, stats = _sm.render_sheet_from_bytes(
            orig_bytes=orig_bytes,
            orig_name=str(target_media.get("name") or "answer_sheet.pdf"),
            mime_type=str(target_media.get("mime") or "application/pdf"),
            answers=parsed_keys,
            style=style,
            color=color,
            score_mode=score_mode,
        )
        img_note = (
            "\n💡 <i>សម្គាល់៖ ចំពោះរូបថតទ្រេត/ងងឹត ទីតាំងគូសអាចល្អៀងបន្តិច (ប្រើ .pdf ឬ .docx ដើមនឹងចំក្រឡា ១០០%)។</i>"
            if target_media.get("is_photo")
            else ""
        )
        cap = (
            f"⚡ <b>បំពេញសន្លឹកចម្លើយដោយ Answer Key រួចរាល់៖</b> <code>{_html.escape(out_name)}</code>\n"
            f"📝 <b>ចំនួនបានបំពេញ៖</b> {stats.get('filled_count', len(parsed_keys))} / {len(parsed_keys)}"
            f"{img_note}"
        )
        sent_fid = bot.send_document(
            chat_id=chat_id,
            file_bytes=out_bytes,
            filename=out_name,
            mime_type=out_mime,
            caption=cap,
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        if sent_fid and job:
            _sm.delete_sheet_job(eff_uid)
        return True

    # 4. `/sheet_solve`: requires an active sheet job from `/sheet_start` + Question Paper
    if first_tok == "/sheet_solve":
        job = _sm.get_sheet_job(eff_uid)
        if not job or not job.get("sheet_file_id"):
            bot.send_message(
                chat_id,
                "⚠️ មិនទាន់បានផ្ញើសន្លឹកចម្លើយទទេទេ — សូមផ្ញើសន្លឹកចម្លើយជាមួយ <code>/sheet_start</code> ជាមុនសិន!",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True

        # Allow inline pasted answer keys even on `/sheet_solve`
        inline_keys = _sm.parse_answer_key(text)
        if len(inline_keys) >= 3 and not media:
            job["answers"] = {str(k): v for k, v in inline_keys.items()}
            return _sm.finalize_and_send_sheet_job(bot, chat_id, message_id, eff_uid, job)

        if not _is_supported_sheet_media(media):
            bot.send_message(
                chat_id,
                "⚠️ សូមភ្ជាប់ ឬ Reply លើ <b>ក្រដាសសំណួរ</b> (.pdf, .docx ឬរូបភាព) ជាមួយ <code>/sheet_solve</code>។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True
        if int(media.get("size") or 0) > MAX_SHEET_FILE_BYTES:
            bot.send_message(chat_id, "⚠️ ឯកសារសំណួរធំជាង 15MB (ដែនកំណត់ Telegram Bot 15MB)។", reply_to_message_id=message_id)
            return True

        job["question_sources"] = [{
            "file_id": media["file_id"],
            "mime": media["mime"],
            "name": media["name"],
            "type": "photo" if media["is_photo"] else "document",
        }]
        job["batches_meta"] = []
        job["next_batch_idx"] = 0
        job["answers"] = {}
        if opts.get("style_explicit"):
            job["style"] = style
        if opts.get("color_explicit"):
            job["color"] = color
        if score_mode:
            job["score_mode"] = score_mode
        _sm.save_sheet_job(eff_uid, job)
        return _sm.execute_next_solve_batch(bot, chat_id, message_id, eff_uid)

    # 5. `/mark`: smart auto-route
    # 5a. If user passed >= 3 answer keys alongside `/mark`
    inline_keys = _sm.parse_answer_key(text)
    if len(inline_keys) >= 3:
        job = _sm.get_sheet_job(eff_uid)
        target_media = media
        if not _is_supported_sheet_media(target_media) and job and job.get("sheet_file_id"):
            target_media = {
                "file_id": job["sheet_file_id"],
                "mime": job.get("sheet_mime") or "application/pdf",
                "name": job.get("sheet_name") or "answer_sheet.pdf",
                "is_photo": bool(job.get("sheet_is_photo")),
                "size": 0,
            }
        if _is_supported_sheet_media(target_media):
            orig_bytes = bot.get_file_bytes(target_media["file_id"])
            if not orig_bytes:
                bot.send_message(chat_id, "❌ មិនអាចទាញយកឯកសារពី Telegram បានទេ។", reply_to_message_id=message_id)
                return True
            out_bytes, out_name, out_mime, stats = _sm.render_sheet_from_bytes(
                orig_bytes=orig_bytes,
                orig_name=str(target_media.get("name") or "answer_sheet.pdf"),
                mime_type=str(target_media.get("mime") or "application/pdf"),
                answers=inline_keys,
                style=style,
                color=color,
                score_mode=score_mode,
            )
            cap = (
                f"✅ <b>បំពេញសន្លឹកចម្លើយរួចរាល់៖</b> <code>{_html.escape(out_name)}</code>\n"
                f"📝 <b>សំណួរបានបំពេញ៖</b> {stats.get('filled_count', len(inline_keys))} / {len(inline_keys)}"
            )
            bot.send_document(
                chat_id=chat_id,
                file_bytes=out_bytes,
                filename=out_name,
                mime_type=out_mime,
                caption=cap,
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True

    if not _is_supported_sheet_media(media):
        _send_mark_help(bot, chat_id, message_id)
        return True

    if int(media.get("size") or 0) > MAX_SHEET_FILE_BYTES:
        bot.send_message(chat_id, "⚠️ ឯកសារធំជាង 15MB (ដែនកំណត់ Telegram Bot 15MB)។", reply_to_message_id=message_id)
        return True

    if hasattr(bot, "send_chat_action"):
        bot.send_chat_action(chat_id, "typing")

    file_bytes = bot.get_file_bytes(media["file_id"])
    if not file_bytes:
        bot.send_message(chat_id, "❌ មិនអាចទាញយកឯកសារពី Telegram បានទេ។", reply_to_message_id=message_id)
        return True

    ext = os.path.splitext(str(media.get("name") or "").lower())[1]
    mime_low = str(media.get("mime") or "").lower()

    # 5b. PDF or Word .docx attached to `/mark`
    if ext in (".pdf", ".docx") or mime_low in (
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ):
        real_ext = ".docx" if (ext == ".docx" or "wordprocessingml" in mime_low) else ".pdf"
        info = _inspect_doc_for_sheet_vs_questions(file_bytes, real_ext)

        # Save sheet state regardless so if it's blank sheet user can immediately send `/sheet_solve`
        job_state = {
            "sheet_file_id": media["file_id"],
            "sheet_mime": media["mime"],
            "sheet_name": media["name"],
            "sheet_is_photo": False,
            "style": style,
            "color": color,
            "score_mode": score_mode,
            "question_sources": [],
            "batches_meta": [],
            "next_batch_idx": 0,
            "answers": {},
            "total_questions_est": info.get("q_count") or 0,
        }
        if info.get("has_questions"):
            job_state["question_sources"] = [{
                "file_id": media["file_id"],
                "mime": media["mime"],
                "name": media["name"],
                "type": "document",
            }]
            _sm.save_sheet_job(eff_uid, job_state)
            return _sm.execute_next_solve_batch(bot, chat_id, message_id, eff_uid)

        # Blank answer sheet PDF/DOCX -> save and prompt for `/sheet_solve` or `/sheet_fill`
        _sm.save_sheet_job(eff_uid, job_state)
        bot.send_message(
            chat_id,
            (
                f"📋 <b>សម្គាល់ឃើញសន្លឹកចម្លើយទទេ៖</b> <code>{_html.escape(media['name'])}</code>\n\n"
                "សូមផ្ញើ <b>ក្រដាសសំណួរ</b> (.pdf/.docx/រូប) ជាមួយ <code>/sheet_solve</code> "
                "ឬវាយ <code>/sheet_fill 1.B 2.D ...</code> ដើម្បីបំពេញភ្លាមៗ!"
            ),
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    # 5c. Photo or image document attached to `/mark`: check dense grid vs short worksheet
    try:
        grid = _sm.detect_dense_image_grid(file_bytes)
    except Exception:
        grid = {"is_dense_grid": False}

    if grid.get("is_dense_grid"):
        job_state = {
            "sheet_file_id": media["file_id"],
            "sheet_mime": media["mime"],
            "sheet_name": media["name"],
            "sheet_is_photo": True,
            "style": style,
            "color": color,
            "score_mode": score_mode,
            "question_sources": [],
            "batches_meta": [],
            "next_batch_idx": 0,
            "answers": {},
            "total_questions_est": 0,
        }
        _sm.save_sheet_job(eff_uid, job_state)
        bot.send_message(
            chat_id,
            (
                "📊 <b>សម្គាល់ឃើញសន្លឹកចម្លើយតារាងក្រាស់ (Dense Grid)!</b>\n\n"
                "• បើមាន Answer Key សូមវាយ៖ <code>/sheet_fill 1.B 2.D ...</code>\n"
                "• បើចង់ឱ្យ AI ដោះស្រាយពីក្រដាសសំណួរ៖ សូមផ្ញើឯកសារសំណួរជាមួយ <code>/sheet_solve</code>\n"
                "💡 <i>សម្គាល់៖ បើមានឯកសារ .pdf ឬ .docx ដើម នឹងបំពេញចំក្រឡា ១០០% ស្អាតជាងរូបថត!</i>"
            ),
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    # Fast single-pass worksheet image marking (`<= 25-30` Qs)
    ok_img, out_img, summary, err_img = mark_single_page_exercise_image(
        image_bytes=file_bytes,
        mime_type=str(media.get("mime") or "image/jpeg"),
        style="circle" if style == "fill" and not opts.get("style_explicit") else style,
        color="red" if not opts.get("color_explicit") else color,
    )
    if not ok_img:
        bot.send_message(
            chat_id,
            f"⚠️ មិនអាចគូសលំហាត់លើរូបភាពនេះបានទេ៖ {_html.escape(err_img[:180])}",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    cap_txt = "✅ <b>គូសចម្លើយលើលំហាត់រួចរាល់!</b>"
    if summary:
        cap_txt += f"\n📝 {summary[:850]}"
    if hasattr(bot, "send_photo"):
        bot.send_photo(
            chat_id=chat_id,
            photo_bytes=out_img,
            caption=cap_txt,
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
    else:
        bot.send_document(
            chat_id=chat_id,
            file_bytes=out_img,
            filename=_sm.build_output_filename(str(media.get("name") or "exercise.jpg"), ".jpg"),
            mime_type=str(media.get("mime") or "image/jpeg"),
            caption=cap_txt,
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
    return True

"""
sheet_marker.py - Deterministic Multi-Column 50-200+ Answer Sheet Engine
========================================================================
Supports in-place vector / XML overlay marking on dense multi-column sheets:
- PDF (`.pdf`): `pdfplumber` coordinate extraction + `reportlab` transparent vector overlay + `pypdf` in-place merge.
- Word (`.docx`): `python-docx` XML manipulation preserving original margins, headers/footers, borders, Khmer fonts.
- Images (`.png`, `.jpg`, `.webp`): `Pillow` EXIF-transposed anti-aliased table-grid projection & overlay.
- Redis Batch Job State (`sheet_job:{user_id}`): stores ONLY Telegram `file_id`s + solved JSON answers (`TTL=86400s`).
"""

from __future__ import annotations

import base64
import datetime
import html as _html
import io
import os
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import pc_queue_adapter as _pqa


DEFAULT_JOB_TTL_SECONDS = 86400
MAX_QUESTION_PDF_BYTES = 15 * 1024 * 1024
DEFAULT_BATCH_SIZE = 35
_ICT_TZ = datetime.timezone(datetime.timedelta(hours=7))

_KHMER_TO_LATIN_CHOICE = {
    "ក": "A",
    "ខ": "B",
    "គ": "C",
    "ឃ": "D",
    "ង": "E",
}
_LATIN_TO_KHMER_CHOICE = {v: k for k, v in _KHMER_TO_LATIN_CHOICE.items()}
_VALID_LATIN_CHOICES = frozenset({"A", "B", "C", "D", "E"})


# ---------------------------------------------------------------------------
# Answer Key Parsing & Caption Flag Extraction
# ---------------------------------------------------------------------------

def _normalize_choice_letter(tok: str) -> str:
    t = unicodedata.normalize("NFC", (tok or "").strip())
    if t in _KHMER_TO_LATIN_CHOICE:
        return _KHMER_TO_LATIN_CHOICE[t]
    up = t.upper()
    if up in _VALID_LATIN_CHOICES:
        return up
    return ""


def parse_answer_key(text: str) -> Dict[int, Dict[str, str]]:
    """
    Parses dense answer keys in formats like:
      - `1.B 2.D 3.A`
      - `1-B, 2-D, 3-A`
      - `1) B 2) D`
      - `1:B\\n2:D`
      - `151.C (end up)` or `151. C - end up`
      - Khmer choices (`1.ក 2.ខ`)
    Returns `{q_num: {"ans": "B", "word": "end up"}}`.
    """
    raw = unicodedata.normalize("NFC", str(text or ""))
    if not raw.strip():
        return {}

    # Strip leading command token if user passed `/sheet_fill ...` or `/mark ...`
    stripped = re.sub(r"^\s*/(?:sheet_fill|sheet_solve|sheet_start|mark)(?:@\w+)?\b", "", raw, count=1, flags=re.I)
    # Strip style= / score= option tokens so numbers inside flags aren't misread
    stripped = re.sub(r"\b(?:style|score)\s*=\s*[A-Za-z0-9_/\-]+\b", " ", stripped, flags=re.I)

    out: Dict[int, Dict[str, str]] = {}
    pat = re.compile(
        r"(?:^|[\s,;|\n])(\d{1,3})\s*(?:[\.\)\:\-\=]\s*|\s+)([A-Ea-eកខគឃង])"
        r"(?:\s*\(([^)\n]{1,40})\))?(?=$|[\s,;|\n])"
    )
    for m in pat.finditer(stripped):
        try:
            q_num = int(m.group(1))
        except (TypeError, ValueError):
            continue
        if q_num < 1 or q_num > 500:
            continue
        ans = _normalize_choice_letter(m.group(2))
        if not ans:
            continue
        word = (m.group(3) or "").strip()
        out[q_num] = {"ans": ans, "word": word}
    return out


def parse_mark_options(text: str) -> Dict[str, str]:
    raw = str(text or "")
    style = "fill"
    m_st = re.search(r"\bstyle\s*=\s*(fill|circle|check)\b", raw, re.I)
    if m_st:
        style = m_st.group(1).lower()
    elif re.search(r"\b(?:circle|ring)\b", raw, re.I) and "fill" not in raw.lower():
        style = "circle"
    elif re.search(r"\bcheck(?:mark)?\b", raw, re.I) and "fill" not in raw.lower():
        style = "check"

    color = "blue"
    if re.search(r"\bcolor\s*=\s*red\b", raw, re.I):
        color = "red"
    elif re.search(r"\bcolor\s*=\s*black\b", raw, re.I):
        color = "black"

    score_mode = ""
    m_sc = re.search(r"\bscore\s*=\s*([A-Za-z0-9_/]+)", raw, re.I)
    if m_sc:
        score_mode = m_sc.group(1).strip()

    return {"style": style, "color": color, "score_mode": score_mode}


def normalize_answers_dict(raw_answers: Dict[Any, Any]) -> Dict[int, Dict[str, str]]:
    """Normalizes integer/string keyed answers dict into `{int: {"ans": ..., "word": ..., "confidence": ...}}`."""
    norm: Dict[int, Dict[str, str]] = {}
    if not isinstance(raw_answers, dict):
        return norm
    for k, v in raw_answers.items():
        try:
            q_num = int(str(k).strip())
        except (TypeError, ValueError):
            continue
        if q_num < 1 or q_num > 500:
            continue
        if isinstance(v, str):
            ans = _normalize_choice_letter(v)
            if ans:
                norm[q_num] = {"ans": ans, "word": "", "confidence": "high"}
        elif isinstance(v, dict):
            ans = _normalize_choice_letter(str(v.get("ans") or v.get("answer") or ""))
            if not ans:
                continue
            norm[q_num] = {
                "ans": ans,
                "word": str(v.get("word") or v.get("note") or "").strip(),
                "confidence": str(v.get("confidence") or "high").strip().lower(),
            }
    return norm


def _pick_choice_label(orig_text: str, latin_choice: str) -> str:
    if any(ch in orig_text for ch in _KHMER_TO_LATIN_CHOICE):
        return _LATIN_TO_KHMER_CHOICE.get(latin_choice, latin_choice)
    return latin_choice


# ---------------------------------------------------------------------------
# PDF Deterministic Multi-Column Bubble Sheet Engine (pdfplumber + reportlab + pypdf)
# ---------------------------------------------------------------------------

def _get_pdf_rgb(color_name: str) -> Tuple[float, float, float]:
    c = (color_name or "blue").lower()
    if c == "red":
        return (0.78, 0.14, 0.14)
    if c == "black":
        return (0.10, 0.10, 0.12)
    return (0.07, 0.24, 0.56)  # crisp dark navy blue matching PCU look


def _register_khmer_reportlab_font() -> str:
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        font_name = "KhmerSheetBold"
        if font_name in pdfmetrics.getRegisteredFontNames():
            return font_name
        repo_dir = os.path.dirname(os.path.abspath(__file__))
        for rel in ("assets/fonts/KhmerUIBold.ttf", "assets/fonts/KhmerOSBattambang.ttf"):
            fpath = os.path.join(repo_dir, rel)
            if os.path.isfile(fpath):
                pdfmetrics.registerFont(TTFont(font_name, fpath))
                return font_name
    except Exception:
        pass
    return "Helvetica-Bold"


def _cluster_sorted_values(vals: List[float], tol: float = 16.0) -> List[float]:
    if not vals:
        return []
    sorted_v = sorted(vals)
    clusters: List[List[float]] = [[sorted_v[0]]]
    for v in sorted_v[1:]:
        if abs(v - (sum(clusters[-1]) / len(clusters[-1]))) <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [sum(c) / len(c) for c in clusters]


def _extract_row_choices_in_band(
    chars: List[Dict[str, Any]],
    x_min: float,
    x_max: float,
    y_mid: float,
    y_tol: float,
) -> Dict[str, Tuple[float, float, float]]:
    """Finds exact `(cx, cy_top, width)` for choice chars `A/B/C/D` (or `ក/ខ/គ/ឃ`) on a row."""
    found: Dict[str, Tuple[float, float, float]] = {}
    row_chars = [
        c for c in chars
        if x_min <= float(c["x0"]) <= x_max and abs(((float(c["top"]) + float(c["bottom"])) / 2.0) - y_mid) <= y_tol
    ]
    row_chars.sort(key=lambda c: float(c["x0"]))
    for c in row_chars:
        txt = unicodedata.normalize("NFC", str(c.get("text") or "").strip())
        if len(txt) != 1:
            continue
        mapped = _normalize_choice_letter(txt)
        if mapped in ("A", "B", "C", "D") and mapped not in found:
            cx = (float(c["x0"]) + float(c["x1"])) / 2.0
            cy = (float(c["top"]) + float(c["bottom"])) / 2.0
            w = max(4.0, float(c["x1"]) - float(c["x0"]))
            found[mapped] = (cx, cy, w)
    return found


def _find_vertical_lines_in_band(p: Any, x_min: float, x_max: float, y_min: float, y_max: float) -> List[float]:
    vxs: List[float] = []
    for ln in (getattr(p, "lines", None) or []):
        x0, x1 = float(ln.get("x0", 0)), float(ln.get("x1", 0))
        top, bot = float(ln.get("top", 0)), float(ln.get("bottom", 0))
        if abs(x0 - x1) <= 2.5 and abs(bot - top) >= 12.0 and x_min <= x0 <= x_max and bot >= y_min and top <= y_max:
            vxs.append((x0 + x1) / 2.0)
    for rc in (getattr(p, "rects", None) or []):
        rx0, rx1 = float(rc.get("x0", 0)), float(rc.get("x1", 0))
        top, bot = float(rc.get("top", 0)), float(rc.get("bottom", 0))
        if abs(bot - top) >= 12.0 and bot >= y_min and top <= y_max:
            if x_min <= rx0 <= x_max:
                vxs.append(rx0)
            if x_min <= rx1 <= x_max:
                vxs.append(rx1)
    return _cluster_sorted_values(vxs, tol=4.0)


def _detect_pdf_page_slots(page_obj: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """
    Detects:
      1) Question rows: `{"q_num", "ans_cx", "cy_top", "row_h", "choices": {"A": (cx, cy_top), ...}, "is_khmer": bool}`
      2) Summary key slots if present on the page
      3) Optional score anchor
    """
    page_w = float(page_obj.width)
    page_h = float(page_obj.height)
    words = page_obj.extract_words(keep_blank_chars=False, use_text_flow=False, x_tolerance=2, y_tolerance=3) or []
    chars = getattr(page_obj, "chars", None) or []

    # Step 1: Identify candidate column groups via header `"Ans"` words AND integer `q_num` x-clusters
    raw_ans_headers = [
        w for w in words
        if re.fullmatch(r"(?:Ans\.?|Answer|ចម្លើយ)", str(w.get("text") or "").strip(), re.I)
    ]
    # Filter out title phrases like "Answer Sheet" / "Answer Key"
    filtered_ans_headers: List[Dict[str, Any]] = []
    for w in raw_ans_headers:
        txt_w = str(w.get("text") or "").strip().lower()
        if txt_w == "answer":
            cy_w = (float(w["top"]) + float(w["bottom"])) / 2.0
            near_sheet_or_key = any(
                abs(((float(ow["top"]) + float(ow["bottom"])) / 2.0) - cy_w) <= 6.0
                and 0.0 <= float(ow["x0"]) - float(w["x1"]) <= 35.0
                and re.fullmatch(r"(?:sheet|key|form)s?", str(ow.get("text") or "").strip(), re.I)
                for ow in words
            )
            if near_sheet_or_key:
                continue
        filtered_ans_headers.append(w)

    # Prefer table header rows where >= 2 `Ans` tokens share the same horizontal baseline
    ans_headers = filtered_ans_headers
    if len(filtered_ans_headers) >= 2:
        row_clusters: List[List[Dict[str, Any]]] = []
        for hw in sorted(filtered_ans_headers, key=lambda x: float(x["top"])):
            if not row_clusters or abs(float(hw["top"]) - float(row_clusters[-1][0]["top"])) > 8.0:
                row_clusters.append([hw])
            else:
                row_clusters[-1].append(hw)
        multi_rows = [hw for cl in row_clusters if len(cl) >= 2 for hw in cl]
        if multi_rows:
            ans_headers = multi_rows

    # Collect numeric question-number-like words (1..500, allowing `1.` / `1)`)
    num_tokens: List[Tuple[int, Dict[str, Any]]] = []
    for w in words:
        raw_t = str(w.get("text") or "").strip()
        m_num = re.fullmatch(r"(\d{1,3})[\.\):]?", raw_t)
        if not m_num:
            continue
        q_val = int(m_num.group(1))
        if 1 <= q_val <= 500:
            num_tokens.append((q_val, w))

    # Build column bands
    band_defs: List[Tuple[float, float]] = []
    if ans_headers:
        ans_xs = _cluster_sorted_values([(float(w["x0"]) + float(w["x1"])) / 2.0 for w in ans_headers], tol=14.0)
        if len(ans_xs) >= 1:
            if len(ans_xs) == 1:
                band_defs = [(0.0, page_w)]
            else:
                # Partition page horizontally around repeating column groups
                # Each group starts slightly left of `#` (before `ans_xs[i]`) and ends before `#` of `ans_xs[i+1]`
                avg_pitch = (ans_xs[-1] - ans_xs[0]) / max(1, len(ans_xs) - 1)
                left_offset = min(ans_xs[0], avg_pitch * 0.38)
                starts = [max(0.0, ax - left_offset) for ax in ans_xs]
                for idx in range(len(starts)):
                    b0 = 0.0 if idx == 0 else starts[idx]
                    b1 = page_w if idx == len(starts) - 1 else starts[idx + 1]
                    band_defs.append((max(0.0, b0 - 4.0), min(page_w, b1 - 2.0)))

    if not band_defs:
        # Fallback: detect repeating x0 columns among numbers that share the same row with A/B/C/D chars
        q_xs_valid: List[float] = []
        for _q, w in num_tokens:
            cy = (float(w["top"]) + float(w["bottom"])) / 2.0
            rx0 = float(w["x1"]) + 2.0
            row_ch = _extract_row_choices_in_band(chars, rx0, min(page_w, rx0 + 180.0), cy, 6.0)
            if len(row_ch) >= 3:
                q_xs_valid.append(float(w["x0"]))
        col_starts = _cluster_sorted_values(q_xs_valid, tol=16.0)
        if col_starts:
            for idx, sx in enumerate(col_starts):
                b0 = 0.0 if idx == 0 else max(0.0, sx - 10.0)
                b1 = page_w if idx == len(col_starts) - 1 else max(b0 + 20.0, col_starts[idx + 1] - 10.0)
                band_defs.append((b0, b1))

    slots: List[Dict[str, Any]] = []
    seen_q_in_sheet: set = set()
    summary_slots: List[Dict[str, Any]] = []

    # Check if page contains a "Summary" header (to separate bottom summary boxes from main rows)
    summary_y_start = page_h + 100.0
    for w in words:
        wt = str(w.get("text") or "").strip().lower()
        if wt in ("summary", "សង្ខេប") and float(w["top"]) > page_h * 0.45:
            summary_y_start = min(summary_y_start, float(w["top"]) - 4.0)

    for b0, b1 in band_defs:
        # Filter numeric tokens in this band
        cand_rows: List[Tuple[int, Dict[str, Any], Dict[str, Tuple[float, float, float]]]] = []
        band_nums = [
            (qv, w) for qv, w in num_tokens
            if b0 <= float(w["x0"]) <= b1 and float(w["top"]) < summary_y_start
        ]
        # Find dominant q_x0 within this band (question column is leftmost dense numeric column in the band)
        band_q_xs = []
        for _qv, w in band_nums:
            cy = (float(w["top"]) + float(w["bottom"])) / 2.0
            ch_map = _extract_row_choices_in_band(chars, float(w["x1"]) + 1.0, b1, cy, 6.0)
            if len(ch_map) >= 3:
                band_q_xs.append(float(w["x0"]))
        if not band_q_xs:
            continue
        q_anchor_x = sorted(band_q_xs)[len(band_q_xs) // 2]

        # Collect rows aligned with q_anchor_x
        row_items: List[Tuple[int, Dict[str, Any], Dict[str, Tuple[float, float, float]]]] = []
        for qv, w in band_nums:
            if abs(float(w["x0"]) - q_anchor_x) > 16.0:
                continue
            cy = (float(w["top"]) + float(w["bottom"])) / 2.0
            # Skip table headers like `200 Questions` or row text with non-digit right next unless choices present
            ch_map = _extract_row_choices_in_band(chars, float(w["x1"]) + 1.0, b1, cy, 6.0)
            if len(ch_map) < 3:
                # Could be a row inside table below header where letters didn't extract; only keep if near other rows
                if row_items and len(ch_map) == 0:
                    continue
                if len(ch_map) < 2:
                    continue
            row_items.append((qv, w, ch_map))

        if not row_items:
            continue
        row_items.sort(key=lambda item: float(item[1]["top"]))

        # Compute row height from vertical spacing between consecutive rows in this column
        ys = [(float(w["top"]) + float(w["bottom"])) / 2.0 for _q, w, _ch in row_items]
        diffs = [ys[i + 1] - ys[i] for i in range(len(ys) - 1) if 6.0 <= (ys[i + 1] - ys[i]) <= 36.0]
        median_row_h = sorted(diffs)[len(diffs) // 2] if diffs else max(11.0, float(row_items[0][1]["bottom"]) - float(row_items[0][1]["top"]) + 3.0)

        # Learn median choice X positions within this column band (safety net if any row misses a char)
        median_choice_x: Dict[str, float] = {}
        for ch_key in ("A", "B", "C", "D"):
            cxs = sorted(ch[ch_key][0] for _q, _w, ch in row_items if ch_key in ch)
            if cxs:
                median_choice_x[ch_key] = cxs[len(cxs) // 2]

        # Compute exact Ans column center in this band:
        # 1) Header word "Ans" inside [b0, b1]
        # 2) Table vertical borders between q_anchor_x and choice 'A'
        # 3) Midpoint between q_num right edge and 'A' left edge
        band_ans_w = [
            w for w in ans_headers
            if b0 <= (float(w["x0"]) + float(w["x1"])) / 2.0 <= b1
        ]
        min_a_x = median_choice_x.get("A", b1 - 40.0) - 8.0
        max_q_x1 = max(float(w["x1"]) for _q, w, _ch in row_items)
        v_lines = _find_vertical_lines_in_band(page_obj, max_q_x1 - 2.0, min_a_x + 4.0, ys[0] - median_row_h, ys[-1] + median_row_h)

        if len(v_lines) >= 2:
            ans_cx = (v_lines[0] + v_lines[1]) / 2.0
        elif band_ans_w:
            ans_cx = (float(band_ans_w[0]["x0"]) + float(band_ans_w[0]["x1"])) / 2.0
            if ans_cx <= max_q_x1 or ans_cx >= min_a_x + 4.0:
                ans_cx = (max_q_x1 + min_a_x) / 2.0
        else:
            ans_cx = (max_q_x1 + min_a_x) / 2.0

        for qv, w, ch_map in row_items:
            if qv in seen_q_in_sheet:
                continue
            seen_q_in_sheet.add(qv)
            cy_top = (float(w["top"]) + float(w["bottom"])) / 2.0
            merged_choices: Dict[str, Tuple[float, float]] = {}
            for ch_key in ("A", "B", "C", "D"):
                if ch_key in ch_map:
                    merged_choices[ch_key] = (ch_map[ch_key][0], ch_map[ch_key][1])
                elif ch_key in median_choice_x:
                    merged_choices[ch_key] = (median_choice_x[ch_key], cy_top)
            is_khmer = any(
                unicodedata.normalize("NFC", str(c.get("text") or "")) in _KHMER_TO_LATIN_CHOICE
                for c in chars
                if b0 <= float(c["x0"]) <= b1 and abs(((float(c["top"]) + float(c["bottom"])) / 2.0) - cy_top) <= 6.0
            )
            slots.append({
                "q_num": qv,
                "ans_cx": ans_cx,
                "cy_top": cy_top,
                "row_h": median_row_h,
                "choices": merged_choices,
                "is_khmer": is_khmer,
            })

    # Step 2: Summary Answer Key slots below `summary_y_start` (if page has summary boxes `1.`..`200.`)
    if summary_y_start < page_h:
        for qv, w in num_tokens:
            if float(w["top"]) < summary_y_start:
                continue
            cy = (float(w["top"]) + float(w["bottom"])) / 2.0
            # Look for blank space immediately right of `1.` token (inside same cell/before next q_num)
            same_row_right = [
                nw for _nq, nw in num_tokens
                if abs(((float(nw["top"]) + float(nw["bottom"])) / 2.0) - cy) <= 5.0 and float(nw["x0"]) > float(w["x1"]) + 4.0
            ]
            right_lim = min((float(nw["x0"]) for nw in same_row_right), default=min(page_w - 20.0, float(w["x1"]) + 40.0))
            if right_lim - float(w["x1"]) >= 12.0:
                summary_slots.append({
                    "q_num": qv,
                    "cx": float(w["x1"]) + min(14.0, (right_lim - float(w["x1"])) * 0.42),
                    "cy_top": cy,
                    "row_h": max(10.0, float(w["bottom"]) - float(w["top"]) + 2.0),
                })

    meta: Dict[str, Any] = {"page_w": page_w, "page_h": page_h}
    for w in words:
        if re.fullmatch(r"Score[:\s]*", str(w.get("text") or "").strip(), re.I):
            meta["score_pos"] = (float(w["x1"]) + 22.0, (float(w["top"]) + float(w["bottom"])) / 2.0)
            break

    return slots, summary_slots, meta


def inspect_pdf_sheet_structure(pdf_bytes: bytes) -> Dict[str, Any]:
    """Inspects a PDF sheet/paper to report page count, extracted question numbers, and text density."""
    import pdfplumber
    info: Dict[str, Any] = {"pages": 0, "sheet_q_nums": [], "has_text": False, "text_chars": 0}
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            info["pages"] = len(pdf.pages)
            q_all: List[int] = []
            tot_chars = 0
            for pg in pdf.pages:
                slots, _sum, _meta = _detect_pdf_page_slots(pg)
                for s in slots:
                    q_all.append(int(s["q_num"]))
                txt = (pg.extract_text() or "").strip()
                tot_chars += len(txt)
            info["sheet_q_nums"] = sorted(set(q_all))
            info["text_chars"] = tot_chars
            info["has_text"] = tot_chars >= 60
    except Exception as exc:
        info["error"] = str(exc)
    return info


def mark_pdf_sheet(
    pdf_bytes: bytes,
    answers: Dict[int, Dict[str, str]],
    style: str = "fill",
    color: str = "blue",
    score_mode: str = "",
) -> Tuple[bytes, Dict[str, Any]]:
    """
    Performs in-place vector overlay marking onto the original PDF (NO page rasterization).
    Preserves exact page count, `page.rect`, table borders, fonts, and original artwork.
    Returns `(marked_pdf_bytes, stats_dict)`.
    """
    import pdfplumber
    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas as rl_canvas

    norm_ans = normalize_answers_dict(answers)
    r, g, b = _get_pdf_rgb(color)
    kh_font = _register_khmer_reportlab_font()

    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter(clone_from=reader)

    filled_qs: List[int] = []
    missed_qs: List[int] = []
    detected_qs: List[int] = []

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        total_pages = min(len(writer.pages), len(pdf.pages))
        for p_idx in range(total_pages):
            orig_page = writer.pages[p_idx]
            try:
                if int(orig_page.get("/Rotate", 0) or 0) % 360 != 0:
                    orig_page.transfer_rotation_to_content()
            except Exception:
                pass

            pl_page = pdf.pages[p_idx]
            slots, summary_slots, meta = _detect_pdf_page_slots(pl_page)
            W = float(meta["page_w"])
            H = float(meta["page_h"])

            overlay_buf = io.BytesIO()
            c = rl_canvas.Canvas(overlay_buf, pagesize=(W, H))
            drew_anything = False

            for sl in slots:
                q_num = int(sl["q_num"])
                detected_qs.append(q_num)
                ans_obj = norm_ans.get(q_num)
                if not ans_obj:
                    continue
                ans_lat = ans_obj["ans"]
                row_h = float(sl["row_h"])
                cy_top = float(sl["cy_top"])
                y_rl = H - cy_top
                ans_cx = float(sl["ans_cx"])

                disp_lbl = _LATIN_TO_KHMER_CHOICE.get(ans_lat, ans_lat) if sl.get("is_khmer") else ans_lat
                ans_font = kh_font if (sl.get("is_khmer") and kh_font != "Helvetica-Bold") else "Helvetica-Bold"
                fsize = max(6.5, min(11.0, row_h * 0.62))

                # 1) Write answer letter centered in `Ans` column
                c.saveState()
                c.setFillColorRGB(r, g, b)
                c.setFont(ans_font, fsize)
                c.drawCentredString(ans_cx, y_rl - fsize * 0.34, disp_lbl)
                c.restoreState()
                drew_anything = True

                # 2) Mark choice bubble A/B/C/D on the same row
                b_coords = sl["choices"].get(ans_lat)
                if b_coords:
                    bx, b_cy_top = float(b_coords[0]), float(b_coords[1])
                    by_rl = H - b_cy_top
                    rad = max(3.9, min(7.2, row_h * 0.36))
                    c.saveState()
                    if style == "circle":
                        c.setStrokeColorRGB(r, g, b)
                        c.setLineWidth(1.45)
                        c.circle(bx, by_rl, rad, stroke=1, fill=0)
                    elif style == "check":
                        c.setStrokeColorRGB(r, g, b)
                        c.setLineWidth(1.65)
                        c.setLineCap(1)
                        c.setLineJoin(1)
                        p = c.beginPath()
                        p.moveTo(bx - rad * 0.65, by_rl - rad * 0.05)
                        p.lineTo(bx - rad * 0.12, by_rl - rad * 0.55)
                        p.lineTo(bx + rad * 0.72, by_rl + rad * 0.58)
                        c.drawPath(p, stroke=1, fill=0)
                    else:
                        # `fill`: Vector solid filled circle + crisp white centered choice letter
                        c.setFillColorRGB(r, g, b)
                        c.circle(bx, by_rl, rad, stroke=0, fill=1)
                        c.setFillColorRGB(1.0, 1.0, 1.0)
                        b_fsize = max(5.8, min(9.5, rad * 1.42))
                        c.setFont(ans_font, b_fsize)
                        c.drawCentredString(bx, by_rl - b_fsize * 0.35, disp_lbl)
                    c.restoreState()

                filled_qs.append(q_num)

            # Summary Answer Key boxes (if present)
            for ss in summary_slots:
                sq = int(ss["q_num"])
                ans_obj = norm_ans.get(sq)
                if not ans_obj:
                    continue
                sy_rl = H - float(ss["cy_top"])
                sfsize = max(6.5, min(9.5, float(ss["row_h"]) * 0.60))
                c.saveState()
                c.setFillColorRGB(r, g, b)
                c.setFont("Helvetica-Bold", sfsize)
                c.drawCentredString(float(ss["cx"]), sy_rl - sfsize * 0.34, ans_obj["ans"])
                c.restoreState()
                drew_anything = True

            # Optional explicit Score fill ONLY when user explicitly asks (`score=auto` or `score=XX/YY`)
            if score_mode and meta.get("score_pos"):
                sx, sy_top = meta["score_pos"]
                sy_rl = H - float(sy_top)
                score_txt = f"{len(filled_qs)}/{max(len(detected_qs), len(filled_qs))}" if score_mode.lower() == "auto" else score_mode
                c.saveState()
                c.setFillColorRGB(r, g, b)
                c.setFont("Helvetica-Bold", 10.0)
                c.drawString(float(sx), sy_rl - 3.5, score_txt)
                c.restoreState()
                drew_anything = True

            c.showPage()
            c.save()

            if drew_anything:
                overlay_buf.seek(0)
                ov_page = PdfReader(overlay_buf).pages[0]
                try:
                    # Align MediaBox offset if page bbox does not start at (0, 0)
                    mb = orig_page.mediabox
                    dx = float(mb.left)
                    dy = float(mb.bottom)
                    if abs(dx) > 0.01 or abs(dy) > 0.01:
                        from pypdf import Transformation
                        orig_page.merge_transformed_page(ov_page, Transformation().translate(dx, dy))
                    else:
                        orig_page.merge_page(ov_page)
                except Exception:
                    orig_page.merge_page(ov_page)

    out_buf = io.BytesIO()
    writer.write(out_buf)

    filled_set = set(filled_qs)
    for q in sorted(norm_ans.keys()):
        if q not in filled_set:
            missed_qs.append(q)

    stats = {
        "pages": len(writer.pages),
        "detected_count": len(set(detected_qs)),
        "filled_count": len(filled_set),
        "missed_questions": missed_qs[:30],
    }
    return out_buf.getvalue(), stats


# ---------------------------------------------------------------------------
# Word `.docx` Deterministic Multi-Column Sheet Engine (`python-docx`)
# ---------------------------------------------------------------------------

def _docx_copy_first_run_rpr(src_para: Any) -> Optional[Any]:
    from copy import deepcopy
    from docx.oxml.ns import qn
    if src_para is None:
        return None
    for r in src_para.runs:
        rpr = r._r.find(qn("w:rPr"))
        if rpr is not None:
            return deepcopy(rpr)
    return None


def _docx_set_cell_shading(cell: Any, fill_hex: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    tcPr = cell._tc.get_or_add_tcPr()
    old_shd = tcPr.find(qn("w:shd"))
    if old_shd is not None:
        tcPr.remove(old_shd)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex.lstrip("#").upper())
    tcPr.append(shd)


def _docx_set_run_color_and_bg(run: Any, color_hex: str, bg_hex: Optional[str] = None, bold: bool = True) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import RGBColor

    run.bold = bool(bold)
    hex_c = color_hex.lstrip("#")
    run.font.color.rgb = RGBColor(int(hex_c[0:2], 16), int(hex_c[2:4], 16), int(hex_c[4:6], 16))
    if bg_hex:
        rPr = run._r.get_or_add_rPr()
        old_shd = rPr.find(qn("w:shd"))
        if old_shd is not None:
            rPr.remove(old_shd)
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), bg_hex.lstrip("#").upper())
        rPr.append(shd)


def _docx_write_answer_cell(
    cell: Any,
    text_val: str,
    template_rpr: Optional[Any],
    color_hex: str,
) -> None:
    from copy import deepcopy
    from docx.oxml.ns import qn
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    para = cell.paragraphs[0]
    for r in list(para.runs):
        r._r.getparent().remove(r._r)
    if para.alignment is None:
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = para.add_run(text_val)
    if template_rpr is not None:
        cur_rpr = run._r.find(qn("w:rPr"))
        if cur_rpr is not None:
            run._r.remove(cur_rpr)
        run._r.insert(0, deepcopy(template_rpr))
    _docx_set_run_color_and_bg(run, color_hex=color_hex, bg_hex=None, bold=True)


def _docx_mark_combined_choice_cell(
    cell: Any,
    target_choice: str,
    style: str,
    color_hex: str,
) -> bool:
    """
    Marks only the target option letter (`A`/`B`/`C`/`D` or `ក`/`ខ`/`គ`/`ឃ`) inside a single combined
    table cell (e.g. `A B C D` or `ABCD`), copying the existing `rPr` so font & spacing stay intact!
    """
    from copy import deepcopy
    from docx.oxml.ns import qn

    para = cell.paragraphs[0]
    raw_txt = unicodedata.normalize("NFC", para.text or "")
    if not raw_txt:
        return False

    disp_target = _pick_choice_label(raw_txt, target_choice)
    idx = -1
    for i, ch in enumerate(raw_txt):
        if _normalize_choice_letter(ch) == target_choice:
            idx = i
            break
    if idx < 0:
        return False

    tpl_rpr = _docx_copy_first_run_rpr(para)
    before = raw_txt[:idx]
    matched_ch = raw_txt[idx]
    after = raw_txt[idx + 1:]

    for r in list(para.runs):
        r._r.getparent().remove(r._r)

    def _add_styled_piece(txt: str, highlight: bool = False) -> None:
        if not txt:
            return
        nr = para.add_run(txt)
        if tpl_rpr is not None:
            cur = nr._r.find(qn("w:rPr"))
            if cur is not None:
                nr._r.remove(cur)
            nr._r.insert(0, deepcopy(tpl_rpr))
        if highlight:
            if style == "check":
                nr.text = f"✓{disp_target}" if len(before.strip()) > 0 else f"{disp_target}✓"
                _docx_set_run_color_and_bg(nr, color_hex=color_hex, bg_hex=None, bold=True)
            elif style == "circle":
                circled_map = {"A": "Ⓐ", "B": "Ⓑ", "C": "Ⓒ", "D": "Ⓓ", "E": "Ⓔ"}
                nr.text = circled_map.get(target_choice, f"[{disp_target}]")
                _docx_set_run_color_and_bg(nr, color_hex=color_hex, bg_hex=None, bold=True)
            else:
                _docx_set_run_color_and_bg(nr, color_hex="FFFFFF", bg_hex=color_hex, bold=True)

    _add_styled_piece(before, highlight=False)
    _add_styled_piece(matched_ch, highlight=True)
    _add_styled_piece(after, highlight=False)
    return True


def _docx_detect_table_groups(table: Any) -> Tuple[List[Dict[str, Any]], int]:
    """
    Scans a python-docx Table to find repeating `(q_col, ans_col, choice_cols_map)` groups.
    Supports:
      - `# | Ans | ABCD` (3 cols per group x 1..6)
      - `# | Ans | A | B | C | D` (6 cols per group x 1..6)
    """
    rows = table.rows
    if not rows:
        return [], 0

    best_groups: List[Dict[str, Any]] = []
    header_end_row = 0

    for r_idx, row in enumerate(rows[: min(6, len(rows))]):
        cells = row.cells
        n_cols = len(cells)
        texts = [unicodedata.normalize("NFC", (c.text or "").strip()) for c in cells]
        groups: List[Dict[str, Any]] = []
        c = 0
        while c < n_cols:
            t_low = texts[c].lower()
            if t_low in ("#", "no", "no.", "ល.រ", "លេខ") or re.fullmatch(r"#|\d{1,3}[\.\)]?", texts[c]):
                # Look ahead for Ans + choice column(s)
                if c + 2 < n_cols:
                    nxt = texts[c + 1].lower()
                    nxt2 = texts[c + 2]
                    is_header_ans = nxt in ("ans", "ans.", "answer", "ចម្លើយ")
                    is_blank_ans_row = (nxt == "" or nxt in ("___", "...")) and re.fullmatch(r"\d{1,3}[\.\)]?", texts[c]) is not None
                    if is_header_ans or is_blank_ans_row:
                        # Check separate A | B | C | D cells vs single combined cell
                        sep_map: Dict[str, int] = {}
                        for off in range(2, 7):
                            if c + off >= n_cols:
                                break
                            ch_norm = _normalize_choice_letter(texts[c + off])
                            if ch_norm in ("A", "B", "C", "D") and ch_norm not in sep_map:
                                sep_map[ch_norm] = c + off
                        if len(sep_map) >= 3:
                            groups.append({"q_col": c, "ans_col": c + 1, "mode": "separate", "choice_cols": sep_map})
                            c = max(sep_map.values()) + 1
                            continue
                        # Combined choice cell like `ABCD` or `A B C D` or header `ABCD`
                        letters_in_2 = [ch for ch in nxt2 if _normalize_choice_letter(ch) in ("A", "B", "C", "D")]
                        if len(letters_in_2) >= 3 or "abcd" in nxt2.lower() or "កខគឃ" in nxt2:
                            groups.append({"q_col": c, "ans_col": c + 1, "mode": "combined", "choice_col": c + 2})
                            c += 3
                            continue
            c += 1

        if len(groups) > len(best_groups):
            best_groups = groups
            if any(texts[g["q_col"]].lower() in ("#", "no", "no.", "ល.រ", "លេខ") for g in groups):
                header_end_row = r_idx + 1
            else:
                header_end_row = r_idx

    return best_groups, header_end_row


def mark_docx_sheet(
    docx_bytes: bytes,
    answers: Dict[int, Dict[str, str]],
    style: str = "fill",
    color: str = "blue",
    score_mode: str = "",
) -> Tuple[bytes, Dict[str, Any]]:
    """
    Opens the original `.docx` with `python-docx` and fills/highlights answers in-place,
    preserving margins, headers/footers, column widths, borders, and Khmer fonts.
    """
    from docx import Document

    norm_ans = normalize_answers_dict(answers)
    color_hex = "C62828" if color == "red" else ("111827" if color == "black" else "123C8C")

    doc = Document(io.BytesIO(docx_bytes))
    filled_qs: List[int] = []
    detected_qs: List[int] = []

    for table in doc.tables:
        groups, start_row = _docx_detect_table_groups(table)
        if groups:
            for r_idx in range(start_row, len(table.rows)):
                row_cells = table.rows[r_idx].cells
                for grp in groups:
                    q_col = grp["q_col"]
                    ans_col = grp["ans_col"]
                    if q_col >= len(row_cells) or ans_col >= len(row_cells):
                        continue
                    q_raw = (row_cells[q_col].text or "").strip()
                    m_q = re.fullmatch(r"(\d{1,3})[\.\)]?", q_raw)
                    if not m_q:
                        continue
                    q_num = int(m_q.group(1))
                    if q_num < 1 or q_num > 500:
                        continue
                    detected_qs.append(q_num)
                    ans_obj = norm_ans.get(q_num)
                    if not ans_obj:
                        continue

                    ans_lat = ans_obj["ans"]
                    ans_cell = row_cells[ans_col]
                    cur_ans_txt = (ans_cell.text or "").strip()
                    q_rpr = _docx_copy_first_run_rpr(row_cells[q_col].paragraphs[0])
                    if grp["mode"] == "separate":
                        c_cols = grp["choice_cols"]
                        sample_choice_txt = ""
                        for cc in c_cols.values():
                            if cc < len(row_cells):
                                sample_choice_txt += row_cells[cc].text or ""
                        disp_lbl = _pick_choice_label(sample_choice_txt, ans_lat)
                        if not cur_ans_txt or cur_ans_txt in ("___", "..."):
                            _docx_write_answer_cell(ans_cell, disp_lbl, q_rpr, color_hex=color_hex)

                        target_cc = c_cols.get(ans_lat)
                        if target_cc is not None and target_cc < len(row_cells):
                            tcell = row_cells[target_cc]
                            t_rpr = _docx_copy_first_run_rpr(tcell.paragraphs[0]) or q_rpr
                            orig_ctext = (tcell.text or "").strip() or disp_lbl
                            if style == "check":
                                _docx_write_answer_cell(tcell, f"✓ {orig_ctext}", t_rpr, color_hex=color_hex)
                            elif style == "circle":
                                circled_map = {"A": "Ⓐ", "B": "Ⓑ", "C": "Ⓒ", "D": "Ⓓ", "E": "Ⓔ"}
                                _docx_write_answer_cell(tcell, circled_map.get(ans_lat, f"({orig_ctext})"), t_rpr, color_hex=color_hex)
                            else:
                                _docx_set_cell_shading(tcell, color_hex)
                                _docx_write_answer_cell(tcell, orig_ctext, t_rpr, color_hex="FFFFFF")
                        filled_qs.append(q_num)
                    else:
                        ch_col = grp["choice_col"]
                        if ch_col < len(row_cells):
                            ch_cell = row_cells[ch_col]
                            disp_lbl = _pick_choice_label(ch_cell.text or "", ans_lat)
                            if not cur_ans_txt or cur_ans_txt in ("___", "..."):
                                _docx_write_answer_cell(ans_cell, disp_lbl, q_rpr, color_hex=color_hex)
                            _docx_mark_combined_choice_cell(ch_cell, ans_lat, style=style, color_hex=color_hex)
                            filled_qs.append(q_num)
            continue

        # Fallback: Summary Answer Key table (`1.` in cell c, empty cell c+1)
        for row in table.rows:
            rcells = row.cells
            for c_idx in range(len(rcells) - 1):
                txt_c = (rcells[c_idx].text or "").strip()
                m_sq = re.fullmatch(r"(\d{1,3})[\.\):]?", txt_c)
                if not m_sq:
                    continue
                sq = int(m_sq.group(1))
                if sq in norm_ans and not (rcells[c_idx + 1].text or "").strip():
                    tpl_rpr = _docx_copy_first_run_rpr(rcells[c_idx].paragraphs[0])
                    _docx_write_answer_cell(rcells[c_idx + 1], norm_ans[sq]["ans"], tpl_rpr, color_hex=color_hex)

    # Optional explicit Score replacement in paragraphs
    if score_mode:
        score_txt = f"{len(set(filled_qs))}/{max(len(set(detected_qs)), len(set(filled_qs)))}" if score_mode.lower() == "auto" else score_mode
        for p in doc.paragraphs:
            if re.search(r"\bScore\s*[:：]\s*$", p.text or "", re.I):
                p.add_run(f" {score_txt}").bold = True
                break

    out_buf = io.BytesIO()
    doc.save(out_buf)

    filled_set = set(filled_qs)
    missed = [q for q in sorted(norm_ans.keys()) if q not in filled_set]
    return out_buf.getvalue(), {
        "detected_count": len(set(detected_qs)),
        "filled_count": len(filled_set),
        "missed_questions": missed[:30],
    }


# ---------------------------------------------------------------------------
# Dense Image Bubble Sheet Detector & Anti-Aliased Overlay (`Pillow`)
# ---------------------------------------------------------------------------

def _get_image_rgb(color_name: str) -> Tuple[int, int, int]:
    c = (color_name or "blue").lower()
    if c == "red":
        return (200, 34, 34)
    if c == "black":
        return (24, 24, 28)
    return (18, 60, 144)


def detect_dense_image_grid(image_bytes: bytes) -> Dict[str, Any]:
    """
    Lightweight pure-Pillow table-line / grid projection detector (zero numpy/OpenCV required).
    Finds horizontal row bands and vertical column bands on dense grid images.
    """
    from PIL import Image, ImageOps

    im = ImageOps.exif_transpose(Image.open(io.BytesIO(image_bytes))).convert("L")
    w, h = im.size
    # Work at <= 1000px for < 15ms speed
    scale = min(1.0, 1000.0 / float(max(w, h, 1)))
    sw, sh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    small = im.resize((sw, sh), Image.Resampling.BILINEAR) if scale < 1.0 else im
    raw = small.tobytes()

    # Horizontal dark-pixel fraction per row
    row_dark = []
    for y in range(sh):
        off = y * sw
        row_bytes = raw[off: off + sw]
        dark = sum(1 for b in row_bytes if b < 175)
        row_dark.append(dark / float(sw))

    h_lines = [y for y, frac in enumerate(row_dark) if frac >= 0.35]
    h_clustered = _cluster_sorted_values([y / scale for y in h_lines], tol=max(4.0, h * 0.006))

    # Vertical dark-pixel fraction inside detected table y-span
    y0_lim = int((h_clustered[0] if h_clustered else h * 0.05) * scale)
    y1_lim = int((h_clustered[-1] if h_clustered else h * 0.95) * scale)
    span_h = max(1, y1_lim - y0_lim)
    col_dark = []
    for x in range(sw):
        dark = 0
        for y in range(y0_lim, y1_lim):
            if raw[y * sw + x] < 175:
                dark += 1
        col_dark.append(dark / float(span_h))

    v_lines = [x for x, frac in enumerate(col_dark) if frac >= 0.32]
    v_clustered = _cluster_sorted_values([x / scale for x in v_lines], tol=max(4.0, w * 0.006))

    return {
        "width": w,
        "height": h,
        "h_lines": h_clustered,
        "v_lines": v_clustered,
        "is_dense_grid": len(h_clustered) >= 12 and len(v_clustered) >= 4,
    }


def _infer_image_column_groups_from_vlines(v_lines: List[float], img_w: int) -> List[Dict[str, Any]]:
    """
    Infers `# | Ans | ABCD` or `# | Ans | A | B | C | D` groups from vertical gridlines.
    """
    if len(v_lines) < 3:
        return []
    cols = [(v_lines[i], v_lines[i + 1], v_lines[i + 1] - v_lines[i]) for i in range(len(v_lines) - 1) if (v_lines[i + 1] - v_lines[i]) >= 8.0]
    if not cols:
        return []

    groups: List[Dict[str, Any]] = []
    i = 0
    while i < len(cols):
        # 3-cell pattern: [narrow #], [narrow Ans], [wider ABCD]
        if i + 2 < len(cols):
            w0, w1, w2 = cols[i][2], cols[i + 1][2], cols[i + 2][2]
            if w2 >= max(w0, w1) * 1.45 and w0 <= img_w * 0.14 and w1 <= img_w * 0.14:
                x_a0, x_a1 = cols[i + 2][0], cols[i + 2][1]
                groups.append({
                    "ans_cx": (cols[i + 1][0] + cols[i + 1][1]) / 2.0,
                    "choices": {
                        "A": x_a0 + (x_a1 - x_a0) * 0.16,
                        "B": x_a0 + (x_a1 - x_a0) * 0.39,
                        "C": x_a0 + (x_a1 - x_a0) * 0.61,
                        "D": x_a0 + (x_a1 - x_a0) * 0.84,
                    },
                })
                i += 3
                continue
        # 6-cell pattern: [q], [Ans], [A], [B], [C], [D]
        if i + 5 < len(cols):
            groups.append({
                "ans_cx": (cols[i + 1][0] + cols[i + 1][1]) / 2.0,
                "choices": {
                    "A": (cols[i + 2][0] + cols[i + 2][1]) / 2.0,
                    "B": (cols[i + 3][0] + cols[i + 3][1]) / 2.0,
                    "C": (cols[i + 4][0] + cols[i + 4][1]) / 2.0,
                    "D": (cols[i + 5][0] + cols[i + 5][1]) / 2.0,
                },
            })
            i += 6
            continue
        i += 1
    return groups


def _gemini_extract_image_sheet_anchors(image_bytes: bytes, mime_type: str = "image/jpeg") -> Optional[List[Dict[str, Any]]]:
    """
    Lightweight fallback: asks Gemini Vision ONLY for column-group start/end anchors
    (at most 4-6 column groups, NEVER 200 individual rows!) so rows are interpolated evenly.
    """
    import image_to_code_service as _itc
    prompt = (
        "Inspect this dense answer sheet image and identify ONLY each vertical question column group "
        "(usually 1 to 5 column groups across the page).\n"
        "Return strict JSON array ONLY (no prose) where coordinates are normalized 0..1000:\n"
        '[{"q_start": 1, "q_end": 50, "y_first": 140, "y_last": 920, "ans_x": 110, '
        '"x_A": 150, "x_B": 175, "x_C": 200, "x_D": 225}]'
    )
    ok, raw, _err = _itc._call_gemini_vision(
        image_bytes=image_bytes,
        mime_type=mime_type,
        prompt_text=prompt,
        max_output_tokens=1024,
        temperature=0.0,
        timeout_sec=(4.0, 14.0),
        fast_only=True,
    )
    if not ok or not raw:
        return None
    m = re.search(r"\[[\s\S]*\]", raw)
    if not m:
        return None
    try:
        import json
        arr = json.loads(m.group(0))
        return arr if isinstance(arr, list) else None
    except Exception:
        return None


def mark_image_sheet_bytes(
    image_bytes: bytes,
    answers: Dict[int, Dict[str, str]],
    style: str = "fill",
    color: str = "blue",
    mime_type: str = "image/jpeg",
    grid_hint: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bytes, Dict[str, Any]]:
    """
    Draws crisp 2x supersampled anti-aliased markings directly onto dense bubble-sheet photos/images
    after applying `ImageOps.exif_transpose`. Returns `(png_or_jpeg_bytes, stats)`.
    """
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    norm_ans = normalize_answers_dict(answers)
    rgb = _get_image_rgb(color)

    base_im = ImageOps.exif_transpose(Image.open(io.BytesIO(image_bytes))).convert("RGBA")
    w, h = base_im.size
    grid = detect_dense_image_grid(image_bytes)
    h_lines = grid["h_lines"]
    col_groups = _infer_image_column_groups_from_vlines(grid["v_lines"], w)

    # Row geometry from grid or column-group anchors
    anchor_groups = grid_hint
    if anchor_groups is None and (not col_groups or len(h_lines) < 6):
        anchor_groups = _gemini_extract_image_sheet_anchors(image_bytes, mime_type=mime_type)

    # 2x supersampled transparent overlay for crisp anti-aliased circles & checkmarks
    scale = 2
    overlay = Image.new("RGBA", (w * scale, h * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    repo_dir = os.path.dirname(os.path.abspath(__file__))
    font_path = os.path.join(repo_dir, "assets", "fonts", "KhmerUIBold.ttf")

    def _get_font(px: int) -> Any:
        try:
            if os.path.isfile(font_path):
                return ImageFont.truetype(font_path, max(10, px))
        except Exception:
            pass
        return ImageFont.load_default()

    filled_qs: List[int] = []

    if anchor_groups:
        for ag in anchor_groups:
            try:
                qs = int(ag["q_start"])
                qe = int(ag["q_end"])
                if qe < qs or (qe - qs) > 250:
                    continue
                y_first = float(ag["y_first"]) / 1000.0 * h
                y_last = float(ag["y_last"]) / 1000.0 * h
                ans_cx = float(ag["ans_x"]) / 1000.0 * w
                ch_xs = {
                    "A": float(ag["x_A"]) / 1000.0 * w,
                    "B": float(ag["x_B"]) / 1000.0 * w,
                    "C": float(ag["x_C"]) / 1000.0 * w,
                    "D": float(ag["x_D"]) / 1000.0 * w,
                }
                count = max(1, qe - qs)
                row_step = (y_last - y_first) / float(count) if count > 0 else 20.0
                rad = max(5.0, min(18.0, abs(row_step) * 0.36)) * scale
                fnt = _get_font(int(rad * 1.45))

                for q_num in range(qs, qe + 1):
                    ans_obj = norm_ans.get(q_num)
                    if not ans_obj:
                        continue
                    frac = (q_num - qs) / float(count) if count > 0 else 0.0
                    cy = (y_first + frac * (y_last - y_first)) * scale
                    ans_lat = ans_obj["ans"]

                    # Write Ans text
                    draw.text((ans_cx * scale, cy), ans_lat, fill=(*rgb, 245), font=fnt, anchor="mm")
                    bx = ch_xs.get(ans_lat)
                    if bx is not None:
                        bxs = bx * scale
                        if style == "circle":
                            draw.ellipse((bxs - rad, cy - rad, bxs + rad, cy + rad), outline=(*rgb, 245), width=max(2, int(rad * 0.25)))
                        elif style == "check":
                            lw = max(2, int(rad * 0.28))
                            draw.line([(bxs - rad * 0.65, cy), (bxs - rad * 0.1, cy + rad * 0.55), (bxs + rad * 0.72, cy - rad * 0.55)], fill=(*rgb, 245), width=lw)
                        else:
                            draw.ellipse((bxs - rad, cy - rad, bxs + rad, cy + rad), fill=(*rgb, 242))
                            draw.text((bxs, cy), ans_lat, fill=(255, 255, 255, 255), font=fnt, anchor="mm")
                    filled_qs.append(q_num)
            except Exception:
                continue
    elif col_groups and len(h_lines) >= 6:
        # Pure table-grid projection fallback: top row assumed header, remaining rows map 1..N top-to-bottom per column
        data_rows = [(h_lines[i] + h_lines[i + 1]) / 2.0 for i in range(1, len(h_lines) - 1) if 8.0 <= (h_lines[i + 1] - h_lines[i]) <= h * 0.09]
        if data_rows:
            sorted_qs = sorted(norm_ans.keys())
            rows_per_col = len(data_rows)
            avg_rh = sorted(h_lines[i + 1] - h_lines[i] for i in range(len(h_lines) - 1))[len(h_lines) // 2]
            rad = max(5.0, min(16.0, avg_rh * 0.36)) * scale
            fnt = _get_font(int(rad * 1.45))
            q_ptr = 0
            for grp in col_groups:
                for r_y in data_rows:
                    if q_ptr >= len(sorted_qs):
                        break
                    q_num = sorted_qs[q_ptr]
                    q_ptr += 1
                    ans_obj = norm_ans[q_num]
                    ans_lat = ans_obj["ans"]
                    cy = r_y * scale
                    draw.text((grp["ans_cx"] * scale, cy), ans_lat, fill=(*rgb, 245), font=fnt, anchor="mm")
                    bx = grp["choices"].get(ans_lat)
                    if bx is not None:
                        bxs = bx * scale
                        if style == "circle":
                            draw.ellipse((bxs - rad, cy - rad, bxs + rad, cy + rad), outline=(*rgb, 245), width=max(2, int(rad * 0.25)))
                        elif style == "check":
                            lw = max(2, int(rad * 0.28))
                            draw.line([(bxs - rad * 0.65, cy), (bxs - rad * 0.1, cy + rad * 0.55), (bxs + rad * 0.72, cy - rad * 0.55)], fill=(*rgb, 245), width=lw)
                        else:
                            draw.ellipse((bxs - rad, cy - rad, bxs + rad, cy + rad), fill=(*rgb, 242))
                            draw.text((bxs, cy), ans_lat, fill=(255, 255, 255, 255), font=fnt, anchor="mm")
                    filled_qs.append(q_num)

    down = overlay.resize((w, h), Image.Resampling.LANCZOS)
    merged = Image.alpha_composite(base_im, down)
    out_buf = io.BytesIO()
    if "png" in (mime_type or "").lower():
        merged.save(out_buf, format="PNG")
    else:
        merged.convert("RGB").save(out_buf, format="JPEG", quality=92)
    return out_buf.getvalue(), {"filled_count": len(filled_qs), "used_grid": bool(grid["is_dense_grid"])}


# ---------------------------------------------------------------------------
# Redis Job Storage (`sheet_job:{user_id}`) & Chunked Batch Solving
# ---------------------------------------------------------------------------

def _job_key(user_id: Any) -> str:
    return f"sheet_job:{str(user_id).strip()}"


def get_sheet_job(user_id: Any) -> Optional[Dict[str, Any]]:
    uid = str(user_id or "").strip()
    if not uid or uid.lower() == "none":
        return None
    raw = _pqa._kv_get_json(_job_key(uid))
    return raw if isinstance(raw, dict) and raw.get("sheet_file_id") else None


def save_sheet_job(user_id: Any, job: Dict[str, Any]) -> bool:
    uid = str(user_id or "").strip()
    if not uid or uid.lower() == "none":
        return False
    ttl = int((os.environ.get("SHEET_JOB_TTL_SECONDS") or "").strip() or DEFAULT_JOB_TTL_SECONDS)
    return _pqa._kv_set_json(_job_key(uid), job, ttl_sec=max(60, ttl))


def delete_sheet_job(user_id: Any) -> bool:
    uid = str(user_id or "").strip()
    if not uid or uid.lower() == "none":
        return False
    return _pqa._kv_delete(_job_key(uid))


def append_album_question_photo(
    user_id: Any,
    file_id: str,
    mime_type: str = "image/jpeg",
) -> bool:
    """Appends secondary album question photo `file_id` into an active `sheet_job:{user_id}`."""
    job = get_sheet_job(user_id)
    if not job or not file_id:
        return False
    sources = list(job.get("question_sources") or [])
    if any(s.get("file_id") == file_id for s in sources):
        return True
    sources.append({"type": "photo", "file_id": file_id, "mime": mime_type or "image/jpeg", "name": f"page_{len(sources) + 1}.jpg"})
    job["question_sources"] = sources
    return save_sheet_job(user_id, job)


def _extract_questions_from_docx_bytes(docx_bytes: bytes) -> str:
    from docx import Document
    doc = Document(io.BytesIO(docx_bytes))
    parts: List[str] = []
    for p in doc.paragraphs:
        t = (p.text or "").strip()
        if t:
            parts.append(t)
    for tbl in doc.tables:
        for row in tbl.rows:
            row_txt = " | ".join((c.text or "").strip() for c in row.cells if (c.text or "").strip())
            if row_txt:
                parts.append(row_txt)
    return "\n".join(parts)


def _extract_questions_from_pdf_bytes(pdf_bytes: bytes) -> Tuple[List[str], bool]:
    """Returns `(page_texts, has_text_layer)`. If `has_text_layer` is False, PDF is scanned."""
    import pdfplumber
    page_texts: List[str] = []
    total_chars = 0
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for pg in pdf.pages[:32]:
            txt = (pg.extract_text() or "").strip()
            page_texts.append(txt)
            total_chars += len(txt)
    return page_texts, (total_chars >= 80)


def split_question_text_into_batches(full_text: str, batch_size: int = DEFAULT_BATCH_SIZE) -> List[str]:
    """Splits numbered question text into ~25-40 question chunks cleanly at question boundaries."""
    clean = unicodedata.normalize("NFC", full_text or "").strip()
    if not clean:
        return []
    # Split on numbered lines like `1.`, `2)`, `151.`
    blocks = re.split(r"(?=(?:^|\n)\s*\d{1,3}[\.\)]\s+)", clean)
    blocks = [b.strip() for b in blocks if b.strip()]
    if len(blocks) <= batch_size:
        return ["\n".join(blocks)] if len("\n".join(blocks)) <= 12000 else _chunk_text_by_chars(clean, 9500)

    batches: List[str] = []
    cur: List[str] = []
    cur_chars = 0
    for blk in blocks:
        if (len(cur) >= batch_size or cur_chars + len(blk) > 10000) and cur:
            batches.append("\n".join(cur))
            cur = []
            cur_chars = 0
        cur.append(blk)
        cur_chars += len(blk) + 1
    if cur:
        batches.append("\n".join(cur))
    return batches


def _chunk_text_by_chars(txt: str, limit: int = 9000) -> List[str]:
    lines = txt.splitlines()
    out: List[str] = []
    cur: List[str] = []
    cur_len = 0
    for ln in lines:
        if cur_len + len(ln) + 1 > limit and cur:
            out.append("\n".join(cur))
            cur = []
            cur_len = 0
        cur.append(ln)
        cur_len += len(ln) + 1
    if cur:
        out.append("\n".join(cur))
    return out


def _solve_question_batch_with_gemini(
    prompt_text: str = "",
    images: Optional[List[Tuple[bytes, str]]] = None,
) -> Tuple[bool, Dict[int, Dict[str, str]], str]:
    """
    Solves a batch of ~25-40 questions using `gemini_key_manager` + `model_config`.
    Never sends `thinkingConfig` to `*-lite` models and retries without `thinkingConfig` on HTTP 400.
    Returns `(ok, parsed_answers_dict, error_str)`.
    """
    import json
    import requests
    import gemini_key_manager as _gkm
    import model_config as _mc

    keys = _gkm.get_all_gemini_keys()
    if not keys:
        return False, {}, "មិនទាន់បានកំណត់ GEMINI_API_KEY នៅលើ Server ទេ។"
    healthy_keys = _gkm.filter_healthy_keys(keys, advance_rotation=True)
    candidates = _mc.get_smart_models()

    parts: List[Dict[str, Any]] = []
    if images:
        for img_b, img_m in images:
            parts.append({"inlineData": {"mimeType": img_m or "image/jpeg", "data": base64.b64encode(img_b).decode("ascii")}})

    instruction = (
        "You are an expert exam & grammar/math solver. Solve EVERY numbered question in this batch accurately.\n"
        "Return STRICT JSON ONLY (no markdown prose outside JSON) mapping each question number to:\n"
        '{"1": {"ans": "B", "word": "went", "confidence": "high"}, "2": {"ans": "D", "word": "", "confidence": "low"}}\n'
        "Rules:\n"
        "- `ans` MUST be the exact option letter (`A`, `B`, `C`, `D`, `E`, or Khmer `ក`, `ខ`, `គ`, `ឃ`).\n"
        "- `confidence` is `\"high\"` or `\"low\"` (use `\"low\"` only if text is missing/ambiguous).\n"
        "- `word` is optional short chosen phrase (<= 3 words).\n\n"
        + (prompt_text or "Solve all numbered questions shown in the attached page image(s).")
    )
    parts.append({"text": instruction})

    last_err = ""
    for model_name in candidates[:4]:
        gen_cfg: Dict[str, Any] = {"temperature": 0.1, "maxOutputTokens": 4096}
        if _mc.supports_thinking_config(model_name):
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 1024}

        for api_key in healthy_keys[:3]:
            clean_m = model_name[len("models/"):] if model_name.startswith("models/") else model_name
            urls = [f"https://generativelanguage.googleapis.com/v1beta/models/{clean_m}:generateContent?key={api_key.strip()}"]
            if api_key.strip().startswith("AQ."):
                urls.append(f"https://aiplatform.googleapis.com/v1/publishers/google/models/{clean_m}:generateContent?key={api_key.strip()}")
            for url in urls:
                try:
                    payload = {"contents": [{"role": "user", "parts": parts}], "generationConfig": dict(gen_cfg)}
                    resp = requests.post(
                        url,
                        headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key.strip()},
                        json=payload,
                        timeout=(4.0, 22.0),
                    )
                    if resp.status_code == 400 and "thinkingConfig" in payload.get("generationConfig", {}):
                        payload["generationConfig"].pop("thinkingConfig", None)
                        resp = requests.post(
                            url,
                            headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key.strip()},
                            json=payload,
                            timeout=(4.0, 22.0),
                        )
                    if resp.status_code == 404:
                        last_err = f"{model_name}:HTTP404"
                        break
                    if resp.status_code != 200:
                        last_err = f"{model_name}:HTTP{resp.status_code}"
                        _gkm.report_key_error(api_key, status_code=resp.status_code, error_text=(resp.text or "")[:120])
                        continue

                    data = resp.json() or {}
                    txts: List[str] = []
                    for cand in data.get("candidates") or []:
                        for p in ((cand.get("content") or {}).get("parts") or []):
                            if isinstance(p, dict) and p.get("text") and not p.get("thought"):
                                txts.append(str(p["text"]))
                    raw_out = "\n".join(txts).strip()
                    m_json = re.search(r"\{[\s\S]*\}", raw_out)
                    if m_json:
                        parsed = json.loads(m_json.group(0))
                        normed = normalize_answers_dict(parsed)
                        if normed:
                            return True, normed, ""
                    # Fallback regex parse if model returned `1.B 2.D`
                    rx_parsed = parse_answer_key(raw_out)
                    if rx_parsed:
                        return True, rx_parsed, ""
                    last_err = f"{model_name}:EmptyJSON"
                except Exception as exc:
                    last_err = f"{model_name}:{type(exc).__name__}"

    return False, {}, last_err or "Gemini Batch Solve Failed"


def build_output_filename(orig_name: str, default_ext: str) -> str:
    stem, ext = os.path.splitext((orig_name or "").strip())
    clean_stem = re.sub(r"[^\w\-. \u1780-\u17FF]+", "_", stem).strip("_ ") or "sheet"
    final_ext = ext if ext.lower() in (".pdf", ".docx", ".png", ".jpg", ".jpeg") else default_ext
    return f"{clean_stem}_answered{final_ext}"


def render_sheet_from_bytes(
    orig_bytes: bytes,
    orig_name: str,
    mime_type: str,
    answers: Dict[int, Dict[str, str]],
    style: str = "fill",
    color: str = "blue",
    score_mode: str = "",
) -> Tuple[bytes, str, str, Dict[str, Any]]:
    """
    Renders marked PDF, DOCX, or Image in-place.
    Returns `(out_bytes, out_filename, out_mime, stats)`.
    """
    ext = os.path.splitext((orig_name or "").lower())[1]
    mime_low = (mime_type or "").lower()

    if ext == ".pdf" or mime_low == "application/pdf":
        out_b, st = mark_pdf_sheet(orig_bytes, answers, style=style, color=color, score_mode=score_mode)
        return out_b, build_output_filename(orig_name, ".pdf"), "application/pdf", st

    if ext == ".docx" or "wordprocessingml" in mime_low:
        out_b, st = mark_docx_sheet(orig_bytes, answers, style=style, color=color, score_mode=score_mode)
        docx_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        return out_b, build_output_filename(orig_name, ".docx"), docx_mime, st

    out_b, st = mark_image_sheet_bytes(orig_bytes, answers, style=style, color=color, mime_type=mime_type or "image/jpeg")
    out_ext = ".png" if "png" in mime_low or ext == ".png" else ".jpg"
    out_mime = "image/png" if out_ext == ".png" else "image/jpeg"
    return out_b, build_output_filename(orig_name, out_ext), out_mime, st


def finalize_and_send_sheet_job(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    user_id: Any,
    job: Dict[str, Any],
) -> bool:
    """Downloads original blank sheet via `sheet_file_id`, renders all solved answers in 1 pass, sends document, and clears Redis job."""
    if hasattr(bot, "send_chat_action"):
        bot.send_chat_action(chat_id, "upload_document")

    sheet_fid = str(job.get("sheet_file_id") or "")
    orig_bytes = bot.get_file_bytes(sheet_fid)
    if not orig_bytes:
        bot.send_message(
            chat_id,
            "❌ មិនអាចទាញយកឯកសារសន្លឹកចម្លើយដើមពី Telegram បានទេ — សូមផ្ញើ `/sheet_start` ម្ដងទៀត។",
            reply_to_message_id=message_id,
        )
        return True

    answers = normalize_answers_dict(job.get("answers") or {})
    if not answers:
        bot.send_message(
            chat_id,
            "⚠️ មិនទាន់មានចម្លើយសម្រាប់បំពេញក្នុងឯកសារទេ។",
            reply_to_message_id=message_id,
        )
        return True

    out_bytes, out_name, out_mime, stats = render_sheet_from_bytes(
        orig_bytes=orig_bytes,
        orig_name=str(job.get("sheet_name") or "answer_sheet.pdf"),
        mime_type=str(job.get("sheet_mime") or "application/pdf"),
        answers=answers,
        style=str(job.get("style") or "fill"),
        color=str(job.get("color") or "blue"),
        score_mode=str(job.get("score_mode") or ""),
    )

    low_qs = sorted(q for q, v in answers.items() if v.get("confidence") == "low")
    low_note = f"\n⚠️ <i>សំណួរមិនសូវច្បាស់ (គួរពិនិត្យបន្ថែម)៖ {', '.join(str(x) for x in low_qs[:15])}</i>" if low_qs else ""
    img_note = (
        "\n💡 <i>សម្គាល់៖ ចំពោះរូបថតទ្រេត/ងងឹត ទីតាំងគូសអាចល្អៀងបន្តិច (ប្រើ .pdf ឬ .docx ដើមនឹងចំក្រឡា ១០០%)។</i>"
        if job.get("sheet_is_photo")
        else ""
    )
    cap = (
        f"✅ <b>បំពេញសន្លឹកចម្លើយរួចរាល់៖</b> <code>{_html.escape(out_name)}</code>\n"
        f"📝 <b>សំណួរបានបំពេញ៖</b> {stats.get('filled_count', len(answers))} / {len(answers)}"
        f"{low_note}{img_note}"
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
    if sent_fid:
        delete_sheet_job(user_id)
    return True


def _plan_question_batches(bot: Any, job: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], int, str]:
    """Builds batch descriptors from `question_sources` (using only Telegram `file_id`s)."""
    sources = list(job.get("question_sources") or [])
    if not sources:
        return [], 0, "មិនមានឯកសារ ឬរូបភាពក្រដាសសំណួរទេ។"

    # Multi-photo or single-photo questions -> 2 images per batch
    if all(s.get("type") == "photo" or str(s.get("mime") or "").startswith("image/") for s in sources):
        batches: List[Dict[str, Any]] = []
        for idx in range(0, len(sources), 2):
            chunk_srcs = sources[idx: idx + 2]
            batches.append({"kind": "images", "file_ids": [(s["file_id"], s.get("mime", "image/jpeg")) for s in chunk_srcs]})
        est_q = int(job.get("total_questions_est") or len(sources) * 25)
        return batches, est_q, ""

    # Document source (.pdf or .docx)
    src = sources[0]
    raw_bytes = bot.get_file_bytes(src["file_id"])
    if not raw_bytes:
        return [], 0, "មិនអាចទាញយកឯកសារក្រដាសសំណួរពី Telegram បានទេ។"
    if len(raw_bytes) > MAX_QUESTION_PDF_BYTES:
        return [], 0, "ឯកសារសំណួរធំជាង 15MB (ដែនកំណត់ Telegram Bot 15MB)។"

    ext = os.path.splitext(str(src.get("name") or "").lower())[1]
    mime = str(src.get("mime") or "").lower()
    if ext == ".docx" or "wordprocessingml" in mime:
        q_txt = _extract_questions_from_docx_bytes(raw_bytes)
        text_chunks = split_question_text_into_batches(q_txt, batch_size=DEFAULT_BATCH_SIZE)
        q_nums = {int(m.group(1)) for m in re.finditer(r"(?:^|\n)\s*(\d{1,3})[\.\)]\s+", q_txt)}
        est = max(len(q_nums), int(job.get("total_questions_est") or 0))
        return [{"kind": "text", "text": ch} for ch in text_chunks], est, ""

    # PDF questions
    page_texts, has_text = _extract_questions_from_pdf_bytes(raw_bytes)
    if has_text:
        joined = "\n\n".join(page_texts)
        text_chunks = split_question_text_into_batches(joined, batch_size=DEFAULT_BATCH_SIZE)
        q_nums = {int(m.group(1)) for m in re.finditer(r"(?:^|\n)\s*(\d{1,3})[\.\)]\s+", joined)}
        est = max(len(q_nums), int(job.get("total_questions_est") or 0))
        return [{"kind": "text", "text": ch} for ch in text_chunks], est, ""

    # Scanned PDF -> render 2 pages per batch on demand via pypdfium2
    num_pages = len(page_texts) or 1
    batches = []
    for p0 in range(0, min(num_pages, 30), 2):
        batches.append({"kind": "pdf_pages", "file_id": src["file_id"], "page_indices": list(range(p0, min(num_pages, p0 + 2)))})
    return batches, int(job.get("total_questions_est") or num_pages * 15), ""


def _render_pdf_pages_as_jpegs(pdf_bytes: bytes, page_indices: List[int]) -> List[Tuple[bytes, str]]:
    out: List[Tuple[bytes, str]] = []
    try:
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(pdf_bytes)
        for idx in page_indices:
            if 0 <= idx < len(doc):
                bmp = doc[idx].render(scale=1.8)
                pil_img = bmp.to_pil().convert("RGB")
                buf = io.BytesIO()
                pil_img.save(buf, format="JPEG", quality=85)
                out.append((buf.getvalue(), "image/jpeg"))
    except Exception as exc:
        print(f"[ScannedPDF Render Error] {exc}")
    return out


def execute_next_solve_batch(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    user_id: Any,
) -> bool:
    """Runs ONE batch of chunked question solving and updates `sheet_job:{user_id}` in Redis."""
    job = get_sheet_job(user_id)
    if not job:
        bot.send_message(
            chat_id,
            "⚠️ រកមិនឃើញការងារ `/sheet_start` ដែលសកម្មទេ។ សូមផ្ញើសន្លឹកចម្លើយទទេភ្ជាប់ `/sheet_start` ជាមុនសិន។",
            reply_to_message_id=message_id,
        )
        return True

    batches = list(job.get("batches_meta") or [])
    if not batches:
        batches, est_q, err_plan = _plan_question_batches(bot, job)
        if err_plan or not batches:
            bot.send_message(chat_id, f"⚠️ {err_plan or 'មិនអាចស្រង់សំណួរបានទេ'}", reply_to_message_id=message_id)
            return True
        job["batches_meta"] = batches
        job["total_batches"] = len(batches)
        if est_q > int(job.get("total_questions_est") or 0):
            job["total_questions_est"] = est_q
        job["next_batch_idx"] = 0
        save_sheet_job(user_id, job)

    b_idx = int(job.get("next_batch_idx") or 0)
    tot_b = len(batches)
    if b_idx >= tot_b:
        return finalize_and_send_sheet_job(bot, chat_id, message_id, user_id, job)

    if hasattr(bot, "send_chat_action"):
        bot.send_chat_action(chat_id, "typing")

    cur_b = batches[b_idx]
    kind = cur_b.get("kind")
    if kind == "text":
        ok_b, new_ans, err_b = _solve_question_batch_with_gemini(prompt_text=cur_b.get("text", ""))
    elif kind == "images":
        imgs: List[Tuple[bytes, str]] = []
        for fid, mime in (cur_b.get("file_ids") or []):
            ib = bot.get_file_bytes(fid)
            if ib:
                imgs.append((ib, mime))
        ok_b, new_ans, err_b = _solve_question_batch_with_gemini(images=imgs) if imgs else (False, {}, "រកមិនឃើញរូបភាពសំណួរទេ")
    elif kind == "pdf_pages":
        raw_pdf = bot.get_file_bytes(cur_b.get("file_id", ""))
        imgs = _render_pdf_pages_as_jpegs(raw_pdf, cur_b.get("page_indices") or []) if raw_pdf else []
        ok_b, new_ans, err_b = _solve_question_batch_with_gemini(images=imgs) if imgs else (False, {}, "មិនអាចបម្លែងទំព័រ PDF សំណួរបានទេ")
    else:
        ok_b, new_ans, err_b = False, {}, "Unknown batch type"

    if not ok_b:
        bot.send_message(
            chat_id,
            f"⚠️ ជុំទី {b_idx + 1}/{tot_b} មានបញ្ហាបណ្ដោះអាសន្ន៖ {_html.escape(err_b[:140])}",
            reply_to_message_id=message_id,
            reply_markup={"inline_keyboard": [[{"text": "▶️ សាកល្បងម្ដងទៀត", "callback_data": f"sheet_next:{user_id}"}]]},
            parse_mode="HTML",
        )
        return True

    merged = dict(job.get("answers") or {})
    for qn, val in new_ans.items():
        merged[str(qn)] = val
    job["answers"] = merged
    job["next_batch_idx"] = b_idx + 1
    save_sheet_job(user_id, job)

    done_b = b_idx + 1
    solved_cnt = len(merged)
    est_tot = max(solved_cnt, int(job.get("total_questions_est") or solved_cnt))

    if done_b >= tot_b:
        return finalize_and_send_sheet_job(bot, chat_id, message_id, user_id, job)

    uid_s = str(user_id).strip()
    markup = {
        "inline_keyboard": [
            [{"text": "▶️ បន្តដោះស្រាយជុំបន្ទាប់", "callback_data": f"sheet_next:{uid_s}"}],
            [
                {"text": "⚡ បំពេញឯកសារតាមចម្លើយដែលបាន", "callback_data": f"sheet_render:{uid_s}"},
                {"text": "❌ បោះបង់", "callback_data": f"sheet_cancel:{uid_s}"},
            ],
        ]
    }
    bot.send_message(
        chat_id,
        (
            f"✅ <b>ដោះស្រាយបាន {solved_cnt}/{est_tot} សំណួរ</b> (ជុំទី {done_b}/{tot_b})\n\n"
            "👇 ចុច <b>▶️ បន្តដោះស្រាយជុំបន្ទាប់</b> ដើម្បីដោះស្រាយបន្តរហូតដល់ចប់ "
            "(ឬចុច <b>⚡ បំពេញឯកសារ</b> ដើម្បីយកចម្លើយដែលបានសិន)៖"
        ),
        reply_to_message_id=message_id,
        reply_markup=markup,
        parse_mode="HTML",
    )
    return True


def handle_sheet_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
    user_id: Any = None,
) -> bool:
    """Handles `sheet_next:{uid}`, `sheet_render:{uid}`, `sheet_cancel:{uid}` strictly for Owner or Job-Owner."""
    raw = (data or "").strip()
    if not raw.startswith(("sheet_next:", "sheet_render:", "sheet_cancel:")):
        return False

    action, target_uid = raw.split(":", 1)
    target_uid = str(target_uid or "").strip()
    actor_str = str(user_id or "").strip()

    try:
        import access_control as _ac
        allowed = _ac.is_owner(user_id) or (actor_str != "" and actor_str == target_uid)
    except Exception:
        allowed = (actor_str != "" and actor_str == target_uid)

    if not allowed:
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="⛔ មានតែម្ចាស់ការងារនេះ ឬ Owner ទេដែលចុចបាន!", show_alert=True)
        return True

    if action == "sheet_cancel":
        delete_sheet_job(target_uid)
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="🗑️ បានបោះបង់ការងារហើយ")
        if message_id and hasattr(bot, "edit_message_text"):
            bot.edit_message_text(chat_id=chat_id, message_id=message_id, text="🗑️ បានបោះបង់ការងារបំពេញសន្លឹកចម្លើយហើយ។", parse_mode="HTML")
        return True

    if action == "sheet_render":
        job = get_sheet_job(target_uid)
        if not job:
            if hasattr(bot, "answer_callback_query"):
                bot.answer_callback_query(cq_id, text="⚠️ រកមិនឃើញការងារសកម្មទេ", show_alert=True)
            return True
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="⚡ កំពុងបំពេញឯកសារតាមចម្លើយដែលបាន...")
        return finalize_and_send_sheet_job(bot, chat_id, message_id, target_uid, job)

    if action == "sheet_next":
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="⏳ កំពុងដោះស្រាយជុំបន្ទាប់...")
        return execute_next_solve_batch(bot, chat_id, message_id, target_uid)

    return False

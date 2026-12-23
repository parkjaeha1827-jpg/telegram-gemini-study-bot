"""
pc_agent/office_tools.py - Khmer-Ready Office Document Builders (.docx, .xlsx, .pptx)
====================================================================================
Generates clean Word documents, Excel workbooks (with thin borders, auto-fit & formulas),
and 16:9 PowerPoint decks using `Khmer OS Battambang` / `Khmer OS Moul Light` inside safe
`PC_ALLOWED_DIRS` directories and optionally opens them immediately on the Windows screen.
"""

from __future__ import annotations

import concurrent.futures
import io
import json
import os
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple


KHMER_BODY_FONT = "Khmer OS Battambang"
KHMER_TITLE_FONT = "Khmer OS Moul Light"
_DEFAULT_HEADER_HEX = "D9EAF7"
_BAD_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _safe_filename(raw_name: str, default_stem: str, ext: str) -> str:
    clean = _BAD_FILENAME_RE.sub("_", str(raw_name or "").strip()).strip(" .")
    if not clean:
        clean = f"{default_stem}_{time.strftime('%Y%m%d_%H%M%S')}"
    if not clean.lower().endswith(ext.lower()):
        clean = f"{clean}{ext}"
    return clean[:120]


def _default_output_dir(allowed_dirs: Optional[Sequence[str]] = None) -> str:
    if allowed_dirs:
        candidates = [os.path.realpath(os.path.abspath(os.path.expandvars(os.path.expanduser(d)))) for d in allowed_dirs if d]
    else:
        raw = os.environ.get("PC_ALLOWED_DIRS", "%USERPROFILE%\\Desktop;%USERPROFILE%\\Documents")
        candidates = [
            os.path.realpath(os.path.abspath(os.path.expandvars(os.path.expanduser(p.strip()))))
            for p in raw.split(";") if p.strip()
        ]
    for d in candidates:
        if os.path.isdir(d):
            return d
    if candidates:
        os.makedirs(candidates[0], exist_ok=True)
        return candidates[0]
    fallback = os.path.realpath(os.path.abspath(os.path.expanduser("~/Desktop")))
    os.makedirs(fallback, exist_ok=True)
    return fallback


def resolve_safe_office_path(
    filename: str,
    default_stem: str,
    ext: str,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> str:
    """Resolves `filename` strictly inside `PC_ALLOWED_DIRS`, preventing path traversal."""
    raw = str(filename or "").strip()
    dirs = (
        [os.path.realpath(os.path.abspath(os.path.expandvars(os.path.expanduser(d)))) for d in allowed_dirs if d]
        if allowed_dirs
        else [
            os.path.realpath(os.path.abspath(os.path.expandvars(os.path.expanduser(p.strip()))))
            for p in (os.environ.get("PC_ALLOWED_DIRS") or "%USERPROFILE%\\Desktop;%USERPROFILE%\\Documents").split(";")
            if p.strip()
        ]
    )
    if raw and (os.path.sep in raw or "/" in raw or os.path.isabs(raw)):
        expanded = os.path.realpath(os.path.abspath(os.path.expandvars(os.path.expanduser(raw))))
        parent = os.path.dirname(expanded)
        safe_leaf = _safe_filename(os.path.basename(expanded), default_stem, ext)
        target = os.path.join(parent, safe_leaf)
        for base in dirs:
            try:
                if os.path.commonpath([target, base]) == base:
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    return target
            except ValueError:
                continue
        raise ValueError(f"Output path outside PC_ALLOWED_DIRS: {raw}")

    base_dir = _default_output_dir(dirs)
    return os.path.join(base_dir, _safe_filename(raw, default_stem, ext))


def resolve_existing_office_path(
    filepath: str,
    ext: str,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> str:
    """Resolves an existing `.docx`/`.xlsx`/`.pptx` path strictly inside `PC_ALLOWED_DIRS`."""
    raw = str(filepath or "").strip()
    if not raw:
        raise ValueError("Missing target file path")
    dirs = (
        [os.path.realpath(os.path.abspath(os.path.expandvars(os.path.expanduser(d)))) for d in allowed_dirs if d]
        if allowed_dirs
        else [
            os.path.realpath(os.path.abspath(os.path.expandvars(os.path.expanduser(p.strip()))))
            for p in (os.environ.get("PC_ALLOWED_DIRS") or "%USERPROFILE%\\Desktop;%USERPROFILE%\\Documents").split(";")
            if p.strip()
        ]
    )
    if os.path.sep in raw or "/" in raw or os.path.isabs(raw):
        resolved = os.path.realpath(os.path.abspath(os.path.expandvars(os.path.expanduser(raw))))
    else:
        resolved = os.path.realpath(os.path.abspath(os.path.join(_default_output_dir(dirs), raw)))

    in_jail = False
    for base in dirs:
        try:
            if os.path.commonpath([resolved, base]) == base:
                in_jail = True
                break
        except ValueError:
            continue
    if not in_jail:
        raise ValueError(f"Target path outside PC_ALLOWED_DIRS: {raw}")
    if ext and not resolved.lower().endswith(ext.lower()):
        raise ValueError(f"Expected extension {ext}: {resolved}")
    if not os.path.isfile(resolved):
        raise FileNotFoundError(f"File not found: {resolved}")
    return resolved


def _save_with_lock_fallback(save_fn: Any, target_path: str) -> str:
    """Saves an Office document, falling back to a timestamped revision if Windows app holds a lock."""
    try:
        save_fn(target_path)
        return target_path
    except PermissionError:
        stem, ext = os.path.splitext(target_path)
        alt_path = f"{stem}_updated_{time.strftime('%H%M%S')}{ext}"
        save_fn(alt_path)
        return alt_path


def _open_office_file_safe(saved_path: str, open_after: bool = True, wait_sec: float = 1.2) -> None:
    """Opens saved Office document if requested, ignoring shell-launch errors on headless/sandbox sessions."""
    if not open_after or not hasattr(os, "startfile"):
        return
    try:
        os.startfile(saved_path)  # type: ignore[attr-defined]
        if wait_sec > 0:
            time.sleep(wait_sec)
    except Exception:
        pass


def _set_docx_run_font(run: Any, font_name: str, size_pt: Optional[int] = None, bold: Optional[bool] = None) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt

    run.font.name = font_name
    if size_pt is not None:
        run.font.size = Pt(size_pt)
    if bold is not None:
        run.bold = bold
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = run._element.makeelement(qn("w:rFonts"), {})
        rpr.insert(0, rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), font_name)


def _shade_docx_cell(cell: Any, hex_color: str = _DEFAULT_HEADER_HEX) -> None:
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _append_word_sections_and_tables(
    doc: Any,
    sections: Optional[Sequence[Any]] = None,
    tables: Optional[Sequence[Dict[str, Any]]] = None,
) -> None:
    for sec in list(sections or []):
        if isinstance(sec, str):
            p = doc.add_paragraph()
            _set_docx_run_font(p.add_run(sec.strip()), KHMER_BODY_FONT, size_pt=11)
        elif isinstance(sec, dict):
            heading = str(sec.get("heading") or sec.get("title") or "").strip()
            if heading:
                p_h = doc.add_paragraph()
                _set_docx_run_font(p_h.add_run(heading), KHMER_BODY_FONT, size_pt=13, bold=True)
            body_txt = str(sec.get("text") or sec.get("content") or "").strip()
            if body_txt:
                p_b = doc.add_paragraph()
                _set_docx_run_font(p_b.add_run(body_txt), KHMER_BODY_FONT, size_pt=11)
            for para in list(sec.get("paragraphs") or []):
                if str(para or "").strip():
                    p_item = doc.add_paragraph()
                    _set_docx_run_font(p_item.add_run(str(para).strip()), KHMER_BODY_FONT, size_pt=11)
            for bul in list(sec.get("bullets") or []):
                if str(bul or "").strip():
                    try:
                        p_bul = doc.add_paragraph(style="List Bullet")
                    except Exception:
                        p_bul = doc.add_paragraph()
                        bul = f"• {str(bul).strip()}"
                    _set_docx_run_font(p_bul.add_run(str(bul).strip()), KHMER_BODY_FONT, size_pt=11)

    for tbl in list(tables or []):
        if not isinstance(tbl, dict):
            continue
        headers = [str(h) for h in (tbl.get("headers") or [])]
        rows = list(tbl.get("rows") or [])
        num_cols = max(len(headers), max((len(r) for r in rows if isinstance(r, (list, tuple))), default=0))
        if num_cols <= 0:
            continue
        word_tbl = doc.add_table(rows=0, cols=num_cols)
        word_tbl.style = "Table Grid"
        if headers:
            hdr_cells = word_tbl.add_row().cells
            for c_idx in range(num_cols):
                txt = headers[c_idx] if c_idx < len(headers) else ""
                p_cell = hdr_cells[c_idx].paragraphs[0]
                _set_docx_run_font(p_cell.add_run(txt), KHMER_BODY_FONT, size_pt=11, bold=True)
                _shade_docx_cell(hdr_cells[c_idx], _DEFAULT_HEADER_HEX)
        for row_data in rows:
            if not isinstance(row_data, (list, tuple)):
                continue
            r_cells = word_tbl.add_row().cells
            for c_idx in range(num_cols):
                val = str(row_data[c_idx]) if c_idx < len(row_data) else ""
                p_cell = r_cells[c_idx].paragraphs[0]
                _set_docx_run_font(p_cell.add_run(val), KHMER_BODY_FONT, size_pt=11)


def create_word_doc(
    filename: str = "",
    title: str = "ឯកសារថ្មី",
    sections: Optional[Sequence[Any]] = None,
    tables: Optional[Sequence[Dict[str, Any]]] = None,
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Creates a styled `.docx` file with `Khmer OS Battambang` / `Khmer OS Moul Light`,
    bullet paragraphs, and shaded `Table Grid` tables inside `PC_ALLOWED_DIRS`.
    """
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    filepath = resolve_safe_office_path(filename, "document", ".docx", allowed_dirs=allowed_dirs)
    doc = Document()

    normal_style = doc.styles["Normal"]
    normal_style.font.name = KHMER_BODY_FONT

    if title:
        p_title = doc.add_paragraph()
        p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_title = p_title.add_run(str(title).strip())
        _set_docx_run_font(r_title, KHMER_TITLE_FONT, size_pt=16, bold=True)

    _append_word_sections_and_tables(doc, sections=sections, tables=tables)

    saved_path = _save_with_lock_fallback(doc.save, filepath)
    _open_office_file_safe(saved_path, open_after=open_after, wait_sec=1.5)
    return {"ok": True, "filepath": saved_path, "result": f"បានបង្កើតឯកសារ Word៖ {saved_path}"}


def append_word_doc(
    filepath: str,
    sections: Optional[Sequence[Any]] = None,
    tables: Optional[Sequence[Dict[str, Any]]] = None,
    replace_title: Optional[str] = None,
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Appends sections/tables (and optionally replaces title) in an existing `.docx` inside `PC_ALLOWED_DIRS`."""
    from docx import Document

    resolved = resolve_existing_office_path(filepath, ".docx", allowed_dirs=allowed_dirs)
    doc = Document(resolved)

    if replace_title and str(replace_title).strip():
        new_title = str(replace_title).strip()
        replaced = False
        for p in doc.paragraphs:
            if (p.text or "").strip():
                p.clear()
                _set_docx_run_font(p.add_run(new_title), KHMER_TITLE_FONT, size_pt=16, bold=True)
                replaced = True
                break
        if not replaced:
            p_t = doc.add_paragraph()
            _set_docx_run_font(p_t.add_run(new_title), KHMER_TITLE_FONT, size_pt=16, bold=True)

    _append_word_sections_and_tables(doc, sections=sections, tables=tables)

    saved_path = _save_with_lock_fallback(doc.save, resolved)
    _open_office_file_safe(saved_path, open_after=open_after, wait_sec=1.5)
    return {"ok": True, "filepath": saved_path, "result": f"បានកែបន្ថែមឯកសារ Word៖ {saved_path}"}


def _apply_excel_formulas_and_fit(ws: Any, formulas: Any, cell_border: Any) -> None:
    from openpyxl.styles import Font

    if isinstance(formulas, dict):
        for coord, expr in formulas.items():
            if coord and expr is not None:
                cell = ws[str(coord).strip().upper()]
                cell.value = str(expr)
                cell.font = Font(name=KHMER_BODY_FONT, size=11, bold=True)
                cell.border = cell_border
    elif isinstance(formulas, list):
        for item in formulas:
            if not isinstance(item, dict):
                continue
            coord = str(item.get("cell") or "").strip().upper()
            expr = item.get("formula")
            if coord and expr is not None:
                cell = ws[coord]
                cell.value = str(expr)
                cell.font = Font(name=KHMER_BODY_FONT, size=11, bold=True)
                cell.border = cell_border

    for col in ws.columns:
        max_len = 10
        col_letter = col[0].column_letter
        for cell in col:
            val_str = str(cell.value or "")
            val_len = 12 if val_str.startswith("=") else len(val_str) + 4
            if val_len > max_len:
                max_len = val_len
        ws.column_dimensions[col_letter].width = min(48, max(12, max_len + 2))


def create_excel_workbook(
    filename: str = "",
    sheet_name: str = "ទិន្នន័យ",
    headers: Optional[Sequence[Any]] = None,
    rows: Optional[Sequence[Sequence[Any]]] = None,
    formulas: Optional[Any] = None,
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Creates a styled `.xlsx` workbook with `Khmer OS Battambang`, light-blue bold header,
    thin cell borders, Excel formulas (`=SUM(...)`, etc.), and auto-fitted column widths.
    """
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    filepath = resolve_safe_office_path(filename, "spreadsheet", ".xlsx", allowed_dirs=allowed_dirs)
    wb = openpyxl.Workbook()
    ws = wb.active
    clean_sheet = re.sub(r'[:\\/?*\[\]]+', "_", str(sheet_name or "ទិន្នន័យ")).strip()[:31] or "Sheet1"
    ws.title = clean_sheet

    thin_side = Side(style="thin", color="94A3B8")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    hdr_fill = PatternFill(start_color=_DEFAULT_HEADER_HEX, end_color=_DEFAULT_HEADER_HEX, fill_type="solid")
    hdr_font = Font(name=KHMER_BODY_FONT, size=11, bold=True)
    body_font = Font(name=KHMER_BODY_FONT, size=11)

    hdr_list = list(headers or [])
    if hdr_list:
        ws.append([str(h) for h in hdr_list])
        for c_idx in range(1, len(hdr_list) + 1):
            c = ws.cell(row=1, column=c_idx)
            c.font = hdr_font
            c.fill = hdr_fill
            c.border = cell_border
            c.alignment = Alignment(vertical="center", horizontal="center")

    for r_data in list(rows or []):
        if not isinstance(r_data, (list, tuple)):
            continue
        ws.append(list(r_data))
        cur_row = ws.max_row
        for c_idx in range(1, max(len(hdr_list), len(r_data)) + 1):
            c = ws.cell(row=cur_row, column=c_idx)
            c.font = body_font
            c.border = cell_border
            c.alignment = Alignment(vertical="center")

    _apply_excel_formulas_and_fit(ws, formulas, cell_border)

    saved_path = _save_with_lock_fallback(wb.save, filepath)
    _open_office_file_safe(saved_path, open_after=open_after, wait_sec=1.5)
    return {"ok": True, "filepath": saved_path, "result": f"បានបង្កើតតារាង Excel៖ {saved_path}"}


def update_excel_workbook(
    filepath: str,
    sheet_name: Optional[str] = None,
    append_rows: Optional[Sequence[Sequence[Any]]] = None,
    cell_updates: Optional[Dict[str, Any]] = None,
    formulas: Optional[Any] = None,
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Appends rows, updates cells, and refreshes formulas in an existing `.xlsx` inside `PC_ALLOWED_DIRS`."""
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, Side

    resolved = resolve_existing_office_path(filepath, ".xlsx", allowed_dirs=allowed_dirs)
    wb = openpyxl.load_workbook(resolved)
    if sheet_name and str(sheet_name).strip():
        clean_sheet = re.sub(r'[:\\/?*\[\]]+', "_", str(sheet_name).strip())[:31] or "Sheet1"
        ws = wb[clean_sheet] if clean_sheet in wb.sheetnames else wb.create_sheet(title=clean_sheet)
    else:
        ws = wb.active

    thin_side = Side(style="thin", color="94A3B8")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    body_font = Font(name=KHMER_BODY_FONT, size=11)

    if isinstance(cell_updates, dict):
        for coord, val in cell_updates.items():
            if not coord:
                continue
            c = ws[str(coord).strip().upper()]
            c.value = val
            c.font = body_font
            c.border = cell_border
            c.alignment = Alignment(vertical="center")

    last_data_row = 0
    for r_idx in range(1, ws.max_row + 1):
        row_vals = [ws.cell(row=r_idx, column=c_i).value for c_i in range(1, max(1, ws.max_column) + 1)]
        if any(v is not None and str(v).strip() != "" and not str(v).strip().startswith("=") for v in row_vals):
            last_data_row = r_idx

    next_row = last_data_row + 1
    for r_data in list(append_rows or []):
        if not isinstance(r_data, (list, tuple)):
            continue
        for c_idx, val in enumerate(list(r_data), start=1):
            c = ws.cell(row=next_row, column=c_idx)
            c.value = val
            c.font = body_font
            c.border = cell_border
            c.alignment = Alignment(vertical="center")
        next_row += 1

    _apply_excel_formulas_and_fit(ws, formulas, cell_border)

    saved_path = _save_with_lock_fallback(wb.save, resolved)
    _open_office_file_safe(saved_path, open_after=open_after, wait_sec=1.5)
    return {"ok": True, "filepath": saved_path, "result": f"បានកែបន្ថែមតារាង Excel៖ {saved_path}"}


def _add_ppt_slide_from_spec(prs: Any, spec: Any, idx: int) -> None:
    from pptx.util import Inches, Pt

    if not isinstance(spec, dict):
        spec = {"title": str(spec)}
    title_txt = str(spec.get("title") or "").strip()
    subtitle_txt = str(spec.get("subtitle") or "").strip()
    bullets = [str(b).strip() for b in (spec.get("bullets") or []) if str(b).strip()]
    table_spec = spec.get("table") if isinstance(spec.get("table"), dict) else None

    if idx == 0 and not bullets and not table_spec:
        slide = prs.slides.add_slide(prs.slide_layouts[0])
        if slide.shapes.title:
            tf = slide.shapes.title.text_frame
            tf.text = title_txt
            for p in tf.paragraphs:
                for r in p.runs:
                    r.font.name = KHMER_TITLE_FONT
                    r.font.size = Pt(34)
        if len(slide.placeholders) > 1 and subtitle_txt:
            stf = slide.placeholders[1].text_frame
            stf.text = subtitle_txt
            for p in stf.paragraphs:
                for r in p.runs:
                    r.font.name = KHMER_BODY_FONT
                    r.font.size = Pt(18)
        return

    slide = prs.slides.add_slide(prs.slide_layouts[1] if bullets else prs.slide_layouts[5])
    if slide.shapes.title:
        tf = slide.shapes.title.text_frame
        tf.text = title_txt
        for p in tf.paragraphs:
            for r in p.runs:
                r.font.name = KHMER_TITLE_FONT
                r.font.size = Pt(26)

    if bullets and len(slide.placeholders) > 1:
        body_tf = slide.placeholders[1].text_frame
        body_tf.clear()
        for b_idx, bul in enumerate(bullets):
            p = body_tf.paragraphs[0] if b_idx == 0 else body_tf.add_paragraph()
            r = p.add_run()
            r.text = bul
            r.font.name = KHMER_BODY_FONT
            r.font.size = Pt(18)

    if table_spec:
        headers = [str(h) for h in (table_spec.get("headers") or [])]
        trows = [list(rw) for rw in (table_spec.get("rows") or []) if isinstance(rw, (list, tuple))]
        ncols = max(len(headers), max((len(rw) for rw in trows), default=0))
        nrows = (1 if headers else 0) + len(trows)
        if ncols > 0 and nrows > 0:
            top_in = Inches(4.0 if bullets else 1.8)
            shape = slide.shapes.add_table(nrows, ncols, Inches(0.8), top_in, Inches(11.7), Inches(0.48 * nrows))
            ppt_tbl = shape.table
            r_cursor = 0
            if headers:
                for c_i in range(ncols):
                    cell = ppt_tbl.cell(0, c_i)
                    cell.text = headers[c_i] if c_i < len(headers) else ""
                    for p in cell.text_frame.paragraphs:
                        for r in p.runs:
                            r.font.name = KHMER_BODY_FONT
                            r.font.size = Pt(14)
                            r.font.bold = True
                r_cursor = 1
            for rw in trows:
                for c_i in range(ncols):
                    cell = ppt_tbl.cell(r_cursor, c_i)
                    cell.text = str(rw[c_i]) if c_i < len(rw) else ""
                    for p in cell.text_frame.paragraphs:
                        for r in p.runs:
                            r.font.name = KHMER_BODY_FONT
                            r.font.size = Pt(13)
                r_cursor += 1


def create_powerpoint_deck(
    filename: str = "",
    slides: Optional[Sequence[Dict[str, Any]]] = None,
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Creates a 16:9 PowerPoint presentation `.pptx` with `Khmer OS Moul Light` titles
    and `Khmer OS Battambang` bullet points or tables inside `PC_ALLOWED_DIRS`.
    """
    from pptx import Presentation
    from pptx.util import Inches

    filepath = resolve_safe_office_path(filename, "presentation", ".pptx", allowed_dirs=allowed_dirs)
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    slide_specs = list(slides or [])
    if not slide_specs:
        slide_specs = [{"title": "បទបង្ហាញថ្មី", "subtitle": "បង្កើតដោយ PC AI Agent"}]

    for idx, spec in enumerate(slide_specs):
        _add_ppt_slide_from_spec(prs, spec, idx)

    saved_path = _save_with_lock_fallback(prs.save, filepath)
    _open_office_file_safe(saved_path, open_after=open_after, wait_sec=1.5)
    return {"ok": True, "filepath": saved_path, "result": f"បានបង្កើតស្លាយ PowerPoint៖ {saved_path}"}


def append_powerpoint_slides(
    filepath: str,
    slides: Optional[Sequence[Dict[str, Any]]] = None,
    update_title_slide: Optional[Dict[str, Any]] = None,
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Appends slides (and optionally updates slide 1 title/subtitle) in an existing `.pptx` inside `PC_ALLOWED_DIRS`."""
    from pptx import Presentation
    from pptx.util import Pt

    resolved = resolve_existing_office_path(filepath, ".pptx", allowed_dirs=allowed_dirs)
    prs = Presentation(resolved)

    if isinstance(update_title_slide, dict) and len(prs.slides) > 0:
        first_slide = prs.slides[0]
        new_t = str(update_title_slide.get("title") or "").strip()
        new_sub = str(update_title_slide.get("subtitle") or "").strip()
        if new_t and first_slide.shapes.title:
            tf = first_slide.shapes.title.text_frame
            tf.text = new_t
            for p in tf.paragraphs:
                for r in p.runs:
                    r.font.name = KHMER_TITLE_FONT
                    r.font.size = Pt(34)
        if new_sub and len(first_slide.placeholders) > 1:
            stf = first_slide.placeholders[1].text_frame
            stf.text = new_sub
            for p in stf.paragraphs:
                for r in p.runs:
                    r.font.name = KHMER_BODY_FONT
                    r.font.size = Pt(18)

    base_idx = len(prs.slides)
    for offset, spec in enumerate(list(slides or [])):
        _add_ppt_slide_from_spec(prs, spec, base_idx + offset)

    saved_path = _save_with_lock_fallback(prs.save, resolved)
    _open_office_file_safe(saved_path, open_after=open_after, wait_sec=1.5)
    return {"ok": True, "filepath": saved_path, "result": f"បានកែបន្ថែមស្លាយ PowerPoint៖ {saved_path}"}


# ---------------------------------------------------------------------------
# Rich Word Article Generator (Structured Theme -> Styled .docx)
# ---------------------------------------------------------------------------

_KH_TO_ASCII_DIGITS = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")


def parse_requested_slide_count(text: str, default: int = 6, min_slides: int = 3, max_slides: int = 20) -> int:
    """Extracts requested slide count (Khmer or ASCII digits) from user prompt."""
    clean = str(text or "").translate(_KH_TO_ASCII_DIGITS)
    m = re.search(r"(\d{1,2})\s*(?:ស្លាយ|ទំព័រ|slides?|pages?|ផ្ទាំង)", clean, re.IGNORECASE)
    if not m:
        m = re.search(r"(?:ស្លាយ|slides?|ppt|pptx)\s*(?:ចំនួន)?\s*(\d{1,2})", clean, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        return max(min_slides, min(max_slides, val))
    return default


def render_rich_word_article(
    article_data: Dict[str, Any],
    filename: str = "",
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Renders a rich styled Word article `.docx` with margins, deep-navy Khmer Moul title,
    colored section headings, structured introduction, body sections, optional summary tables,
    and conclusion.
    """
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt, RGBColor

    data = article_data if isinstance(article_data, dict) else {}
    target_name = str(filename or data.get("filename") or "").strip()
    filepath = resolve_safe_office_path(target_name, "article", ".docx", allowed_dirs=allowed_dirs)

    doc = Document()
    for sec in doc.sections:
        sec.top_margin = Inches(0.85)
        sec.bottom_margin = Inches(0.85)
        sec.left_margin = Inches(0.85)
        sec.right_margin = Inches(0.85)

    doc.styles["Normal"].font.name = KHMER_BODY_FONT

    title = str(data.get("title") or "អត្ថបទស្រាវជ្រាវ").strip()
    subtitle = str(data.get("subtitle") or "").strip()

    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_after = Pt(4)
    r_title = p_title.add_run(title)
    _set_docx_run_font(r_title, KHMER_TITLE_FONT, size_pt=18, bold=True)
    r_title.font.color.rgb = RGBColor(0x1E, 0x3A, 0x8A)

    if subtitle:
        p_sub = doc.add_paragraph()
        p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_sub.paragraph_format.space_after = Pt(12)
        r_sub = p_sub.add_run(subtitle)
        _set_docx_run_font(r_sub, KHMER_BODY_FONT, size_pt=11)
        r_sub.font.color.rgb = RGBColor(0x47, 0x55, 0x69)

    def _add_styled_heading(text: str) -> None:
        p_h = doc.add_paragraph()
        p_h.paragraph_format.space_before = Pt(10)
        p_h.paragraph_format.space_after = Pt(4)
        r_h = p_h.add_run(text.strip())
        _set_docx_run_font(r_h, KHMER_BODY_FONT, size_pt=13, bold=True)
        r_h.font.color.rgb = RGBColor(0x1D, 0x4E, 0xD8)

    intro = str(data.get("introduction") or "").strip()
    if intro:
        _add_styled_heading("១. សេចក្ដីផ្ដើម")
        p_intro = doc.add_paragraph()
        p_intro.paragraph_format.space_after = Pt(6)
        _set_docx_run_font(p_intro.add_run(intro), KHMER_BODY_FONT, size_pt=11)

    for s_idx, sec in enumerate(list(data.get("sections") or []), start=1):
        if isinstance(sec, str):
            p = doc.add_paragraph()
            _set_docx_run_font(p.add_run(sec.strip()), KHMER_BODY_FONT, size_pt=11)
            continue
        if not isinstance(sec, dict):
            continue
        heading = str(sec.get("heading") or sec.get("title") or "").strip()
        if heading:
            _add_styled_heading(heading)
        body_txt = str(sec.get("text") or sec.get("content") or "").strip()
        if body_txt:
            p_b = doc.add_paragraph()
            p_b.paragraph_format.space_after = Pt(5)
            _set_docx_run_font(p_b.add_run(body_txt), KHMER_BODY_FONT, size_pt=11)
        for para in list(sec.get("paragraphs") or []):
            if str(para or "").strip():
                p_item = doc.add_paragraph()
                p_item.paragraph_format.space_after = Pt(4)
                _set_docx_run_font(p_item.add_run(str(para).strip()), KHMER_BODY_FONT, size_pt=11)
        for bul in list(sec.get("bullets") or []):
            clean_b = str(bul or "").strip()
            if not clean_b:
                continue
            try:
                p_bul = doc.add_paragraph(style="List Bullet")
            except Exception:
                p_bul = doc.add_paragraph()
                clean_b = f"• {clean_b}"
            p_bul.paragraph_format.space_after = Pt(3)
            _set_docx_run_font(p_bul.add_run(clean_b), KHMER_BODY_FONT, size_pt=11)

    tables = list(data.get("tables") or [])
    if tables:
        _append_word_sections_and_tables(doc, sections=None, tables=tables)

    conclusion = str(data.get("conclusion") or "").strip()
    if conclusion:
        _add_styled_heading("សេចក្ដីសន្និដ្ឋាន")
        p_c = doc.add_paragraph()
        _set_docx_run_font(p_c.add_run(conclusion), KHMER_BODY_FONT, size_pt=11)

    saved_path = _save_with_lock_fallback(doc.save, filepath)
    _open_office_file_safe(saved_path, open_after=open_after, wait_sec=1.0)
    return {"ok": True, "filepath": saved_path, "title": title, "result": f"បានបង្កើតអត្ថបទ Word៖ {saved_path}"}


def create_rich_word_article(
    topic: str,
    filename: str = "",
    article_data: Optional[Dict[str, Any]] = None,
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Generates a structured full Word article from `topic` (via 1 Gemini Text call) and builds `.docx`."""
    spec = article_data
    if spec is None:
        import desktop_agent as _da
        ok, gen_spec, err = _da.generate_structured_article_json(topic=topic, api_key=api_key)
        if not ok:
            return {"ok": False, "filepath": "", "result": err or "មិនអាចបង្កើតខ្លឹមសារអត្ថបទបានទេ"}
        spec = gen_spec
    return render_rich_word_article(spec, filename=filename, open_after=open_after, allowed_dirs=allowed_dirs)


# ---------------------------------------------------------------------------
# Parallel Internet Slide Image Fetcher (Wikimedia + Wikipedia + DuckDuckGo)
# ---------------------------------------------------------------------------

_PHOTO_HTTP_HEADERS: Dict[str, str] = {
    "User-Agent": "DaraPCAgent/1.0 (https://github.com/parkjaeha1827-jpg/telegram-gemini-study-bot; contact@example.com) python-requests",
    "Accept": "application/json,image/*;q=0.8",
}


def _validate_and_encode_slide_image(raw_bytes: bytes, max_px: int = 1280) -> Optional[bytes]:
    if not raw_bytes or len(raw_bytes) < 512:
        return None
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(raw_bytes))
        img.load()
        if img.width < 120 or img.height < 90:
            return None
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        if max(img.width, img.height) > max_px:
            img.thumbnail((max_px, max_px), Image.Resampling.BILINEAR)
        out = io.BytesIO()
        if img.mode == "RGBA":
            bg = Image.new("RGB", img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[3])
            img = bg
        img.save(out, format="JPEG", quality=84, optimize=True)
        return out.getvalue()
    except Exception:
        return None


MAX_IMAGE_BYTES = 6 * 1024 * 1024


def _is_safe_public_image_url(url: str) -> bool:
    """Rejects non-http(s) schemes and private/loopback/link-local hosts (SSRF guard)."""
    import ipaddress
    import urllib.parse

    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            return False
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        except ValueError:
            pass
        return True
    except Exception:
        return False


def _search_wikimedia_urls(query: str, timeout_sec: float = 5.0) -> List[str]:
    import requests

    urls: List[str] = []
    try:
        r = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": f"{query} filetype:bitmap",
                "gsrnamespace": "6",
                "gsrlimit": "5",
                "prop": "imageinfo",
                "iiprop": "url|mime|size",
                "iiurlwidth": "1280",
                "format": "json",
            },
            headers=_PHOTO_HTTP_HEADERS,
            timeout=timeout_sec,
        )
        if r.status_code == 200:
            raw_b = getattr(r, "content", None)
            data = json.loads(raw_b.decode("utf-8", errors="replace")) if isinstance(raw_b, (bytes, bytearray)) and raw_b else (r.json() or {})
            pages = ((data or {}).get("query") or {}).get("pages") or {}
            for p in pages.values():
                for ii in p.get("imageinfo") or []:
                    mime = str(ii.get("mime") or "").lower()
                    if mime not in ("image/jpeg", "image/png", "image/webp"):
                        continue
                    w = int(ii.get("width") or 0)
                    if w and w < 300:
                        continue
                    u = str(ii.get("thumburl") or ii.get("url") or "").strip()
                    if u and _is_safe_public_image_url(u):
                        urls.append(u)
    except Exception:
        pass
    return urls


def _search_wikipedia_urls(query: str, timeout_sec: float = 5.0) -> List[str]:
    import requests

    urls: List[str] = []
    for lang in ("en", "km"):
        try:
            r = requests.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": query,
                    "gsrlimit": "4",
                    "prop": "pageimages",
                    "pithumbsize": "1280",
                    "format": "json",
                },
                headers=_PHOTO_HTTP_HEADERS,
                timeout=timeout_sec,
            )
            if r.status_code == 200:
                raw_b = getattr(r, "content", None)
                data = json.loads(raw_b.decode("utf-8", errors="replace")) if isinstance(raw_b, (bytes, bytearray)) and raw_b else (r.json() or {})
                pages = ((data or {}).get("query") or {}).get("pages") or {}
                for p in pages.values():
                    src = str(((p.get("thumbnail") or {}).get("source")) or "").strip()
                    if src and _is_safe_public_image_url(src) and not src.lower().endswith((".svg", ".gif")):
                        urls.append(src)
            if urls:
                break
        except Exception:
            continue
    return urls


def _search_duckduckgo_image_urls(query: str, timeout_sec: float = 5.0) -> List[str]:
    import requests

    urls: List[str] = []
    try:
        r0 = requests.get(
            "https://duckduckgo.com/",
            params={"q": query, "iax": "images", "ia": "images"},
            headers={"User-Agent": _PHOTO_HTTP_HEADERS["User-Agent"]},
            timeout=timeout_sec,
        )
        m = re.search(r'vqd=["\']([^"\']+)["\']', r0.text or "")
        if not m:
            m = re.search(r"vqd=([0-9-]+)", r0.text or "")
        if not m:
            return []
        vqd = m.group(1)
        r1 = requests.get(
            "https://duckduckgo.com/i.js",
            params={"l": "us-en", "o": "json", "q": query, "vqd": vqd, "f": ",,,", "p": "1"},
            headers={
                "User-Agent": _PHOTO_HTTP_HEADERS["User-Agent"],
                "Referer": "https://duckduckgo.com/",
            },
            timeout=timeout_sec,
        )
        if r1.status_code == 200:
            for item in (r1.json() or {}).get("results") or []:
                img_u = str(item.get("image") or item.get("thumbnail") or "").strip()
                if img_u.startswith("https://") and not img_u.lower().endswith((".svg", ".gif")):
                    urls.append(img_u)
                    if len(urls) >= 5:
                        break
    except Exception:
        pass
    return urls


def fetch_slide_image_bytes(
    query: str,
    timeout_sec: float = 6.0,
    used_urls: Optional[set] = None,
    url_lock: Optional[threading.Lock] = None,
    stop_event: Any = None,
) -> Optional[bytes]:
    """Fetches a real clean image via Wikimedia Commons / Wikipedia / DuckDuckGo (`<= 6s`, `<= 6MB`)."""
    import requests

    clean_q = re.sub(r"[^\w\s-]+", " ", str(query or "")).strip()
    if not clean_q:
        return None

    last_reason = "no_match"
    for search_fn in (_search_wikimedia_urls, _search_wikipedia_urls, _search_duckduckgo_image_urls):
        if stop_event is not None and bool(getattr(stop_event, "is_set", lambda: False)()):
            return None
        for candidate_url in search_fn(clean_q, timeout_sec=timeout_sec)[:5]:
            if stop_event is not None and bool(getattr(stop_event, "is_set", lambda: False)()):
                return None
            if not _is_safe_public_image_url(candidate_url):
                last_reason = "unsafe_url"
                continue
            if used_urls is not None:
                with (url_lock or threading.Lock()):
                    if candidate_url in used_urls:
                        continue
            try:
                resp = requests.get(candidate_url, headers=_PHOTO_HTTP_HEADERS, timeout=timeout_sec)
                if resp.status_code != 200:
                    last_reason = f"http_{resp.status_code}"
                    continue
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if "svg" in ctype or "html" in ctype or "gif" in ctype:
                    last_reason = f"bad_mime_{ctype[:20]}"
                    continue
                body = resp.content or b""
                if len(body) > MAX_IMAGE_BYTES:
                    last_reason = "too_large"
                    continue
                valid_bytes = _validate_and_encode_slide_image(body)
                if valid_bytes:
                    if used_urls is not None:
                        with (url_lock or threading.Lock()):
                            used_urls.add(candidate_url)
                    return valid_bytes
                last_reason = "invalid_image"
            except Exception as exc:
                last_reason = type(exc).__name__
                continue
    print(f"[WikimediaImg] query={clean_q[:40]!r} ok=false reason={last_reason}", flush=True)
    return None


def fetch_wikimedia_image(
    query: str,
    timeout_sec: float = 6.0,
    used_urls: Optional[set] = None,
    url_lock: Optional[threading.Lock] = None,
    stop_event: Any = None,
) -> Optional[bytes]:
    """
    Public Wikimedia-first image fetcher matching `live_office.py`'s caller signature.
    Returns validated JPEG `bytes` (safe for PowerPoint COM `AddPicture`) or `None` on
    offline / HTTP 403 / timeout / empty search so slide creation NEVER crashes.
    """
    try:
        return fetch_slide_image_bytes(
            query=query,
            timeout_sec=timeout_sec,
            used_urls=used_urls,
            url_lock=url_lock,
            stop_event=stop_event,
        )
    except Exception as exc:
        print(f"[WikimediaImg] query={str(query or '')[:40]!r} ok=false reason={type(exc).__name__}", flush=True)
        return None


def fetch_slide_images_parallel(
    queries: Sequence[str],
    timeout_sec: float = 5.0,
    image_fetcher: Optional[Callable[[str], Optional[bytes]]] = None,
) -> List[Optional[bytes]]:
    """Fetches images for all slides concurrently via `ThreadPoolExecutor` (`2-3s` total)."""
    q_list = [str(q or "").strip() for q in queries]
    results: List[Optional[bytes]] = [None] * len(q_list)
    if not any(q_list):
        return results

    used_urls: set = set()
    url_lock = threading.Lock()

    def _one(idx: int, q: str) -> Tuple[int, Optional[bytes]]:
        if not q:
            return idx, None
        if image_fetcher is not None:
            return idx, image_fetcher(q)
        return idx, fetch_slide_image_bytes(q, timeout_sec=timeout_sec, used_urls=used_urls, url_lock=url_lock)

    max_workers = max(1, min(6, len(q_list)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_one, i, q) for i, q in enumerate(q_list) if q]
        for fut in concurrent.futures.as_completed(futs, timeout=max(6.0, timeout_sec + 3.0)):
            try:
                idx, img_b = fut.result()
                results[idx] = img_b
            except Exception:
                pass
    return results


# ---------------------------------------------------------------------------
# Modern Illustrated 16:9 PowerPoint Builder
# ---------------------------------------------------------------------------

def _add_fitted_picture_card(slide: Any, img_bytes: bytes, box_left: float, box_top: float, box_w: float, box_h: float) -> bool:
    """Places image centered with preserved aspect ratio inside a clean framed card."""
    from PIL import Image
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches, Pt

    try:
        pil_img = Image.open(io.BytesIO(img_bytes))
        iw, ih = max(1, pil_img.width), max(1, pil_img.height)
    except Exception:
        return False

    card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(box_left), Inches(box_top), Inches(box_w), Inches(box_h))
    card.fill.solid()
    card.fill.fore_color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
    card.line.color.rgb = RGBColor(0xCB, 0xD5, 0xE1)
    card.line.width = Pt(1.25)

    pad = 0.12
    avail_w = max(0.5, box_w - (2 * pad))
    avail_h = max(0.5, box_h - (2 * pad))
    img_aspect = iw / float(ih)
    box_aspect = avail_w / float(avail_h)

    if img_aspect >= box_aspect:
        pic_w = avail_w
        pic_h = avail_w / img_aspect
    else:
        pic_h = avail_h
        pic_w = avail_h * img_aspect

    pic_left = box_left + pad + (avail_w - pic_w) / 2.0
    pic_top = box_top + pad + (avail_h - pic_h) / 2.0
    slide.shapes.add_picture(io.BytesIO(img_bytes), Inches(pic_left), Inches(pic_top), width=Inches(pic_w), height=Inches(pic_h))
    return True


def _write_ppt_bullets_box(slide: Any, left: float, top: float, width: float, height: float, bullets: Sequence[str], font_size: int = 17, text_rgb: Tuple[int, int, int] = (30, 41, 59)) -> None:
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt

    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.clear()
    clean_bullets = [str(b).strip() for b in bullets if str(b).strip()][:6]
    for b_idx, bul in enumerate(clean_bullets):
        p = tf.paragraphs[0] if b_idx == 0 else tf.add_paragraph()
        p.space_after = Pt(10)
        r = p.add_run()
        r.text = f"• {bul}" if not bul.startswith(("•", "-", "▪")) else bul
        r.font.name = KHMER_BODY_FONT
        r.font.size = Pt(font_size)
        r.font.color.rgb = RGBColor(*text_rgb)


def render_rich_powerpoint_with_images(
    deck_spec: Dict[str, Any],
    filename: str = "",
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
    image_fetcher: Optional[Callable[[str], Optional[bytes]]] = None,
    timeout_sec: float = 5.0,
    avoid_overwrite: bool = False,
) -> Dict[str, Any]:
    """
    Renders a modern 16:9 illustrated PowerPoint presentation with parallel photo download,
    `cover` / `agenda` / `image_right` / `image_left` / `two_column` / `comparison` /
    `summary` / `conclusion` layouts, cohesive 2-3 color palette, speaker notes,
    Khmer Fonts (`Khmer OS Moul Light` + `Khmer OS Battambang`), slide numbers, and clean
    vector accent fallback if an image fails to fetch.
    """
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    spec = deck_spec if isinstance(deck_spec, dict) else {}
    target_name = str(filename or spec.get("filename") or "").strip()
    filepath = resolve_safe_office_path(target_name, "presentation_illustrated", ".pptx", allowed_dirs=allowed_dirs)
    if avoid_overwrite:
        try:
            import office_presets as _op
        except ImportError:
            from pc_agent import office_presets as _op  # type: ignore
        filepath = _op.ensure_unique_path(filepath)

    def _hex_rgb(val: Any, fallback: Tuple[int, int, int]) -> RGBColor:
        s = str(val or "").strip().lstrip("#")
        if len(s) == 6:
            try:
                return RGBColor(int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
            except Exception:
                pass
        return RGBColor(*fallback)

    palette = spec.get("palette") if isinstance(spec.get("palette"), dict) else {}
    pal_primary = _hex_rgb(palette.get("primary"), (0x0F, 0x17, 0x2A))
    pal_accent = _hex_rgb(palette.get("accent"), (0x1D, 0x4E, 0xD8))
    pal_bg = _hex_rgb(palette.get("bg"), (0xF8, 0xFA, 0xFC))

    raw_slides = [s for s in list(spec.get("slides") or []) if isinstance(s, dict)]
    if not raw_slides:
        raw_slides = [{"title": str(spec.get("deck_title") or "បទបង្ហាញថ្មី"), "subtitle": "បង្កើតដោយ PC AI Agent", "layout": "cover"}]

    queries = [
        str(s.get("image_query") or "").strip() if str(s.get("layout") or "").lower() in ("cover", "image_right", "image_left", "") or s.get("image_query") else ""
        for s in raw_slides
    ]
    fetched_images = fetch_slide_images_parallel(queries, timeout_sec=timeout_sec, image_fetcher=image_fetcher)

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]
    total_slides = len(raw_slides)

    for idx, s_spec in enumerate(raw_slides):
        slide = prs.slides.add_slide(blank_layout)
        layout = str(s_spec.get("layout") or ("cover" if idx == 0 else ("image_right" if idx % 2 == 1 else "image_left"))).strip().lower()
        title_txt = str(s_spec.get("title") or f"ស្លាយទី {idx + 1}").strip()
        subtitle_txt = str(s_spec.get("subtitle") or "").strip()
        bullets = [str(b).strip() for b in (s_spec.get("bullets") or []) if str(b).strip()]
        notes_txt = str(s_spec.get("notes") or s_spec.get("speaker_notes") or "").strip()
        img_bytes = fetched_images[idx] if idx < len(fetched_images) else None

        if notes_txt:
            try:
                notes_slide = slide.notes_slide
                notes_slide.notes_text_frame.text = notes_txt
            except Exception:
                pass

        # Slide Background
        bg = slide.background
        fill = bg.fill
        fill.solid()

        if idx == 0 or layout == "cover":
            fill.fore_color.rgb = pal_primary
            # Left Accent Strip
            strip = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(0.28), Inches(7.5))
            strip.fill.solid()
            strip.fill.fore_color.rgb = pal_accent
            strip.line.fill.background()

            text_w = 7.4 if img_bytes else 11.4
            tb_t = slide.shapes.add_textbox(Inches(0.85), Inches(1.8), Inches(text_w), Inches(2.2))
            tf_t = tb_t.text_frame
            tf_t.word_wrap = True
            p_t = tf_t.paragraphs[0]
            r_t = p_t.add_run()
            r_t.text = title_txt
            r_t.font.name = KHMER_TITLE_FONT
            r_t.font.size = Pt(34)
            r_t.font.bold = True
            r_t.font.color.rgb = RGBColor(0xF8, 0xFA, 0xFC)

            if subtitle_txt or bullets:
                sub_line = subtitle_txt or (" • ".join(bullets[:3]))
                tb_s = slide.shapes.add_textbox(Inches(0.85), Inches(4.15), Inches(text_w), Inches(1.5))
                tf_s = tb_s.text_frame
                tf_s.word_wrap = True
                p_s = tf_s.paragraphs[0]
                r_s = p_s.add_run()
                r_s.text = sub_line
                r_s.font.name = KHMER_BODY_FONT
                r_s.font.size = Pt(18)
                r_s.font.color.rgb = RGBColor(0xCB, 0xD5, 0xE1)

            if img_bytes:
                _add_fitted_picture_card(slide, img_bytes, box_left=8.55, box_top=1.35, box_w=4.15, box_h=4.8)
            else:
                # Subtle vector geometric accent circle on cover when no photo fetched
                deco = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(9.5), Inches(1.9), Inches(2.8), Inches(2.8))
                deco.fill.solid()
                deco.fill.fore_color.rgb = pal_accent
                deco.line.fill.background()
            continue

        # Standard Light Modern Content Slide
        fill.fore_color.rgb = pal_bg

        # Header Accent Bar
        top_bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.16))
        top_bar.fill.solid()
        top_bar.fill.fore_color.rgb = pal_accent
        top_bar.line.fill.background()

        # Header Title
        tb_hdr = slide.shapes.add_textbox(Inches(0.65), Inches(0.38), Inches(12.0), Inches(0.95))
        tf_hdr = tb_hdr.text_frame
        tf_hdr.word_wrap = True
        r_hdr = tf_hdr.paragraphs[0].add_run()
        r_hdr.text = title_txt
        r_hdr.font.name = KHMER_TITLE_FONT
        r_hdr.font.size = Pt(25)
        r_hdr.font.bold = True
        r_hdr.font.color.rgb = pal_primary

        # Subtle Divider Line under title
        div = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.65), Inches(1.32), Inches(12.0), Inches(0.03))
        div.fill.solid()
        div.fill.fore_color.rgb = RGBColor(0x93, 0xC5, 0xFD)
        div.line.fill.background()

        # Choose layout (downgrade image_right/image_left cleanly with vector accent if image_bytes missing)
        effective_layout = layout
        if effective_layout in ("image_right", "image_left") and not img_bytes:
            effective_layout = "summary"

        if effective_layout == "image_right" and img_bytes:
            _write_ppt_bullets_box(slide, left=0.65, top=1.65, width=6.6, height=5.1, bullets=bullets, font_size=17)
            _add_fitted_picture_card(slide, img_bytes, box_left=7.55, box_top=1.65, box_w=5.1, box_h=4.95)
        elif effective_layout == "image_left" and img_bytes:
            _add_fitted_picture_card(slide, img_bytes, box_left=0.65, box_top=1.65, box_w=5.1, box_h=4.95)
            _write_ppt_bullets_box(slide, left=6.05, top=1.65, width=6.6, height=5.1, bullets=bullets, font_size=17)
        elif effective_layout in ("two_column", "comparison"):
            left_col = s_spec.get("left_column") if isinstance(s_spec.get("left_column"), dict) else {}
            right_col = s_spec.get("right_column") if isinstance(s_spec.get("right_column"), dict) else {}
            mid = max(1, len(bullets) // 2)
            l_bullets = list(left_col.get("bullets") or bullets[:mid])
            r_bullets = list(right_col.get("bullets") or bullets[mid:])
            for col_x, col_spec, col_bullets in ((0.65, left_col, l_bullets), (6.85, right_col, r_bullets)):
                card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(col_x), Inches(1.65), Inches(5.8), Inches(4.95))
                card.fill.solid()
                card.fill.fore_color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                card.line.color.rgb = RGBColor(0xCB, 0xD5, 0xE1)
                col_hdr = str(col_spec.get("heading") or "").strip()
                if col_hdr:
                    tb_ch = slide.shapes.add_textbox(Inches(col_x + 0.25), Inches(1.8), Inches(5.3), Inches(0.5))
                    r_ch = tb_ch.text_frame.paragraphs[0].add_run()
                    r_ch.text = col_hdr
                    r_ch.font.name = KHMER_BODY_FONT
                    r_ch.font.size = Pt(18)
                    r_ch.font.bold = True
                    r_ch.font.color.rgb = pal_accent
                _write_ppt_bullets_box(slide, left=col_x + 0.25, top=2.35 if col_hdr else 1.85, width=5.3, height=4.1, bullets=col_bullets, font_size=16)
        elif effective_layout == "agenda":
            for b_i, b_txt in enumerate(bullets[:5]):
                row_y = 1.75 + (b_i * 0.96)
                badge = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.75), Inches(row_y), Inches(0.65), Inches(0.65))
                badge.fill.solid()
                badge.fill.fore_color.rgb = pal_accent
                badge.line.fill.background()
                r_num = badge.text_frame.paragraphs[0].add_run()
                r_num.text = str(b_i + 1)
                r_num.font.name = KHMER_BODY_FONT
                r_num.font.size = Pt(18)
                r_num.font.bold = True
                r_num.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                badge.text_frame.paragraphs[0].alignment = PP_ALIGN.CENTER

                row_card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(1.55), Inches(row_y), Inches(11.0), Inches(0.68))
                row_card.fill.solid()
                row_card.fill.fore_color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                row_card.line.color.rgb = RGBColor(0xCB, 0xD5, 0xE1)
                tb_row = slide.shapes.add_textbox(Inches(1.8), Inches(row_y + 0.12), Inches(10.5), Inches(0.45))
                r_row = tb_row.text_frame.paragraphs[0].add_run()
                r_row.text = b_txt
                r_row.font.name = KHMER_BODY_FONT
                r_row.font.size = Pt(18)
                r_row.font.color.rgb = pal_primary
        else:
            # Summary / conclusion / balanced content card + vector accent strip
            card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.65), Inches(1.65), Inches(12.0), Inches(4.95))
            card.fill.solid()
            card.fill.fore_color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            card.line.color.rgb = RGBColor(0xCB, 0xD5, 0xE1)
            accent_bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.65), Inches(1.65), Inches(0.14), Inches(4.95))
            accent_bar.fill.solid()
            accent_bar.fill.fore_color.rgb = pal_accent
            accent_bar.line.fill.background()
            if img_bytes:
                _write_ppt_bullets_box(slide, left=1.0, top=1.9, width=7.1, height=4.5, bullets=bullets, font_size=17)
                _add_fitted_picture_card(slide, img_bytes, box_left=8.35, box_top=1.85, box_w=4.05, box_h=4.55)
            else:
                _write_ppt_bullets_box(slide, left=1.05, top=1.95, width=11.3, height=4.5, bullets=bullets, font_size=18)

        # Slide Page Footer Badge
        tb_pg = slide.shapes.add_textbox(Inches(11.4), Inches(6.95), Inches(1.3), Inches(0.35))
        p_pg = tb_pg.text_frame.paragraphs[0]
        p_pg.alignment = PP_ALIGN.RIGHT
        r_pg = p_pg.add_run()
        r_pg.text = f"{idx + 1} / {total_slides}"
        r_pg.font.name = KHMER_BODY_FONT
        r_pg.font.size = Pt(11)
        r_pg.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)

    saved_path = _save_with_lock_fallback(prs.save, filepath)
    _open_office_file_safe(saved_path, open_after=open_after, wait_sec=1.2)
    img_count = sum(1 for b in fetched_images if b)
    return {
        "ok": True,
        "filepath": saved_path,
        "slide_count": total_slides,
        "images_count": img_count,
        "result": f"បានបង្កើតស្លាយ PowerPoint ({total_slides} ស្លាយ, រូបភាព {img_count})៖ {saved_path}",
    }


def create_rich_powerpoint_with_images(
    topic: str,
    num_slides: Optional[int] = None,
    filename: str = "",
    deck_spec: Optional[Dict[str, Any]] = None,
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
    api_key: Optional[str] = None,
    image_fetcher: Optional[Callable[[str], Optional[bytes]]] = None,
) -> Dict[str, Any]:
    """Generates slide JSON via 1 Gemini Text call, fetches photos in parallel, and builds modern `.pptx`."""
    target_slides = int(num_slides) if num_slides else parse_requested_slide_count(topic, default=6)
    spec = deck_spec
    if spec is None:
        import desktop_agent as _da
        ok, gen_spec, err = _da.generate_structured_slides_json(topic=topic, num_slides=target_slides, api_key=api_key)
        if not ok:
            return {"ok": False, "filepath": "", "result": err or "មិនអាចបង្កើតខ្លឹមសារស្លាយបានទេ"}
        spec = gen_spec
    return render_rich_powerpoint_with_images(
        spec,
        filename=filename,
        open_after=open_after,
        allowed_dirs=allowed_dirs,
        image_fetcher=image_fetcher,
    )


# ---------------------------------------------------------------------------
# Publication-Quality Rich Builders (`word_create_rich`, `excel_create_rich`, Dispatcher)
# ---------------------------------------------------------------------------

def _add_word_page_number_field(paragraph: Any, font_name: str = KHMER_BODY_FONT) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    r_pre = paragraph.add_run("ទំព័រ ")
    _set_docx_run_font(r_pre, font_name, size_pt=9)
    for fld_name in ("PAGE", "NUMPAGES"):
        r_fld = paragraph.add_run()
        _set_docx_run_font(r_fld, font_name, size_pt=9)
        fld_begin = OxmlElement("w:fldChar")
        fld_begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = f" {fld_name} "
        fld_sep = OxmlElement("w:fldChar")
        fld_sep.set(qn("w:fldCharType"), "separate")
        fld_end = OxmlElement("w:fldChar")
        fld_end.set(qn("w:fldCharType"), "end")
        r_fld._r.append(fld_begin)
        r_fld._r.append(instr)
        r_fld._r.append(fld_sep)
        r_fld._r.append(fld_end)
        if fld_name == "PAGE":
            r_sep = paragraph.add_run(" / ")
            _set_docx_run_font(r_sep, font_name, size_pt=9)


def create_rich_word_document(
    spec: Dict[str, Any],
    filename: str = "",
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Creates a publication-grade A4 `.docx` document with:
      - A4 page setup & clean margins
      - Title + Subtitle (`Khmer OS Moul Light` + `Khmer OS Battambang`)
      - Heading hierarchy + paragraphs + bullets + styled tables
      - Header / Footer with dynamic page numbering (`PAGE / NUMPAGES`)
      - Optional signature/date block (auto-included for reports & formal letters)
      - Guaranteed non-overwriting file path inside `PC_ALLOWED_DIRS`
    """
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt, RGBColor

    try:
        import office_presets as _op
    except ImportError:
        from pc_agent import office_presets as _op  # type: ignore

    data = spec if isinstance(spec, dict) else {}
    target_name = str(filename or data.get("filename") or data.get("title") or "").strip()
    filepath = resolve_safe_office_path(target_name, "word_report", ".docx", allowed_dirs=allowed_dirs)
    filepath = _op.ensure_unique_path(filepath)

    doc = Document()
    sec0 = doc.sections[0]
    sec0.page_width = Cm(21.0)
    sec0.page_height = Cm(29.7)
    sec0.top_margin = Cm(2.0)
    sec0.bottom_margin = Cm(2.0)
    sec0.left_margin = Cm(2.2)
    sec0.right_margin = Cm(2.0)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = KHMER_BODY_FONT
    normal_style.font.size = Pt(11)

    title = str(data.get("title") or "ឯកសារ Word ថ្មី").strip()
    subtitle = str(data.get("subtitle") or "").strip()
    header_txt = str(data.get("header_text") or "").strip()
    footer_txt = str(data.get("footer_text") or "").strip()

    if header_txt:
        hp = sec0.header.paragraphs[0]
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hr = hp.add_run(header_txt)
        _set_docx_run_font(hr, KHMER_BODY_FONT, size_pt=9)
        hr.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)

    fp = sec0.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if footer_txt:
        fr = fp.add_run(f"{footer_txt}  |  ")
        _set_docx_run_font(fr, KHMER_BODY_FONT, size_pt=9)
        fr.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)
    _add_word_page_number_field(fp)

    # Title + Subtitle
    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_after = Pt(4)
    r_title = p_title.add_run(title)
    _set_docx_run_font(r_title, KHMER_TITLE_FONT, size_pt=17, bold=True)
    r_title.font.color.rgb = RGBColor(0x1E, 0x3A, 0x8A)

    if subtitle:
        p_sub = doc.add_paragraph()
        p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_sub.paragraph_format.space_after = Pt(10)
        r_sub = p_sub.add_run(subtitle)
        _set_docx_run_font(r_sub, KHMER_BODY_FONT, size_pt=11)
        r_sub.font.color.rgb = RGBColor(0x47, 0x55, 0x69)

    def _add_h2(txt: str) -> None:
        ph = doc.add_paragraph()
        ph.paragraph_format.space_before = Pt(10)
        ph.paragraph_format.space_after = Pt(4)
        rh = ph.add_run(txt.strip())
        _set_docx_run_font(rh, KHMER_BODY_FONT, size_pt=13, bold=True)
        rh.font.color.rgb = RGBColor(0x1D, 0x4E, 0xD8)

    intro = str(data.get("introduction") or "").strip()
    if intro:
        _add_h2("សេចក្ដីផ្ដើម")
        p_i = doc.add_paragraph()
        p_i.paragraph_format.space_after = Pt(6)
        _set_docx_run_font(p_i.add_run(intro), KHMER_BODY_FONT, size_pt=11)

    for sec in list(data.get("sections") or []):
        if isinstance(sec, str) and sec.strip():
            p = doc.add_paragraph()
            _set_docx_run_font(p.add_run(sec.strip()), KHMER_BODY_FONT, size_pt=11)
            continue
        if not isinstance(sec, dict):
            continue
        heading = str(sec.get("heading") or sec.get("title") or "").strip()
        if heading:
            _add_h2(heading)
        body_txt = str(sec.get("text") or sec.get("content") or "").strip()
        if body_txt:
            pb = doc.add_paragraph()
            pb.paragraph_format.space_after = Pt(4)
            _set_docx_run_font(pb.add_run(body_txt), KHMER_BODY_FONT, size_pt=11)
        for para in list(sec.get("paragraphs") or []):
            if str(para or "").strip():
                pp = doc.add_paragraph()
                pp.paragraph_format.space_after = Pt(4)
                _set_docx_run_font(pp.add_run(str(para).strip()), KHMER_BODY_FONT, size_pt=11)
        for bul in list(sec.get("bullets") or []):
            cb = str(bul or "").strip()
            if not cb:
                continue
            try:
                p_b = doc.add_paragraph(style="List Bullet")
            except Exception:
                p_b = doc.add_paragraph()
                cb = f"• {cb}"
            p_b.paragraph_format.space_after = Pt(2)
            _set_docx_run_font(p_b.add_run(cb), KHMER_BODY_FONT, size_pt=11)

    tables = list(data.get("tables") or [])
    if tables:
        _append_word_sections_and_tables(doc, sections=None, tables=tables)

    conclusion = str(data.get("conclusion") or "").strip()
    if conclusion:
        _add_h2("សេចក្ដីសន្និដ្ឋាន")
        pc = doc.add_paragraph()
        pc.paragraph_format.space_after = Pt(8)
        _set_docx_run_font(pc.add_run(conclusion), KHMER_BODY_FONT, size_pt=11)

    sig = data.get("signature_block") if isinstance(data.get("signature_block"), dict) else None
    doc_type = str(data.get("doc_type") or "").lower()
    if sig or doc_type in ("report", "formal_letter"):
        sig_d = sig or {}
        place_date = str(sig_d.get("place_date") or f"ថ្ងៃទី {time.strftime('%d')} ខែ {time.strftime('%m')} ឆ្នាំ {time.strftime('%Y')}").strip()
        p_dt = doc.add_paragraph()
        p_dt.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        p_dt.paragraph_format.space_before = Pt(14)
        _set_docx_run_font(p_dt.add_run(place_date), KHMER_BODY_FONT, size_pt=11)

        s_tbl = doc.add_table(rows=2, cols=2)
        left_role = str(sig_d.get("left_role") or "បានឃើញ និងឯកភាព").strip()
        right_role = str(sig_d.get("right_role") or "អ្នករៀបចំ").strip()
        left_name = str(sig_d.get("left_name") or "................................").strip()
        right_name = str(sig_d.get("right_name") or "................................").strip()
        for ci, txt in ((0, left_role), (1, right_role)):
            cp = s_tbl.cell(0, ci).paragraphs[0]
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _set_docx_run_font(cp.add_run(txt), KHMER_BODY_FONT, size_pt=11, bold=True)
        for ci, txt in ((0, f"\n\n{left_name}"), (1, f"\n\n{right_name}")):
            cp = s_tbl.cell(1, ci).paragraphs[0]
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _set_docx_run_font(cp.add_run(txt), KHMER_BODY_FONT, size_pt=11)

    saved_path = _save_with_lock_fallback(doc.save, filepath)
    _open_office_file_safe(saved_path, open_after=open_after, wait_sec=1.0)
    return {"ok": True, "filepath": saved_path, "title": title, "result": f"បានបង្កើតឯកសារ Word៖ {saved_path}"}


def create_rich_excel_workbook(
    spec: Dict[str, Any],
    filename: str = "",
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Creates a styled `.xlsx` workbook with:
      - Title banner (Row 1) + Subtitle (Row 2) + Styled Header Row (Row 3)
      - Zebra-striped data rows starting at Row 4 with borders & number/percent/currency formats
      - Dynamic Excel formulas (`=` prefix enforced — NEVER hardcoded totals)
      - Summary / KPI row & optional native Excel `BarChart`
      - Auto-fit column widths & unique non-overwriting path inside `PC_ALLOWED_DIRS`
    """
    import openpyxl
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    try:
        import office_presets as _op
        import office_copilot_engine as _oce
    except ImportError:
        from pc_agent import office_presets as _op  # type: ignore
        from pc_agent import office_copilot_engine as _oce  # type: ignore

    data = _oce.enforce_excel_dynamic_formulas(spec if isinstance(spec, dict) else {})
    target_name = str(filename or data.get("filename") or data.get("title") or data.get("sheet_name") or "").strip()
    filepath = resolve_safe_office_path(target_name, "excel_workbook", ".xlsx", allowed_dirs=allowed_dirs)
    filepath = _op.ensure_unique_path(filepath)

    wb = openpyxl.Workbook()
    ws = wb.active
    clean_sheet = re.sub(r'[:\\/?*\[\]]+', "_", str(data.get("sheet_name") or "ទិន្នន័យ")).strip()[:31] or "Sheet1"
    ws.title = clean_sheet

    headers = [str(h) for h in (data.get("headers") or [])]
    rows = [list(r) for r in (data.get("rows") or []) if isinstance(r, (list, tuple))]
    num_cols = max(len(headers), max((len(r) for r in rows), default=1), 1)

    thin = Side(style="thin", color="94A3B8")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    banner_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    sub_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    hdr_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    sum_fill = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")

    title_txt = str(data.get("title") or "តារាងទិន្នន័យ Excel").strip()
    sub_txt = str(data.get("subtitle") or f"បង្កើតនៅថ្ងៃទី {time.strftime('%Y-%m-%d %H:%M')}").strip()

    # Row 1: Title Banner
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=num_cols)
    c_t = ws.cell(row=1, column=1, value=title_txt)
    c_t.font = Font(name=KHMER_TITLE_FONT, size=14, bold=True, color="FFFFFF")
    c_t.fill = banner_fill
    c_t.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30

    # Row 2: Subtitle
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=num_cols)
    c_s = ws.cell(row=2, column=1, value=sub_txt)
    c_s.font = Font(name=KHMER_BODY_FONT, size=10, italic=True, color="334155")
    c_s.fill = sub_fill
    c_s.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 20

    # Row 3: Header Row
    for ci in range(1, num_cols + 1):
        val = headers[ci - 1] if (ci - 1) < len(headers) else ""
        ch = ws.cell(row=3, column=ci, value=val)
        ch.font = Font(name=KHMER_BODY_FONT, size=11, bold=True, color="FFFFFF")
        ch.fill = hdr_fill
        ch.border = border
        ch.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[3].height = 24

    # Rows 4+: Data
    col_fmts = data.get("column_formats") if isinstance(data.get("column_formats"), dict) else {}
    data_start = 4
    for r_off, r_vals in enumerate(rows):
        rr = data_start + r_off
        use_zebra = (r_off % 2 == 1)
        for ci in range(1, num_cols + 1):
            v = r_vals[ci - 1] if (ci - 1) < len(r_vals) else None
            cell = ws.cell(row=rr, column=ci, value=v)
            cell.font = Font(name=KHMER_BODY_FONT, size=11)
            cell.border = border
            cell.alignment = Alignment(vertical="center")
            if use_zebra:
                cell.fill = zebra_fill
            col_let = get_column_letter(ci)
            if col_let in col_fmts:
                cell.number_format = str(col_fmts[col_let])
            elif isinstance(v, float):
                cell.number_format = "#,##0.00"
            elif isinstance(v, int) and not isinstance(v, bool) and ci > 1:
                cell.number_format = "#,##0"

    # Extra cell formulas (row-level =SUM / =AVERAGE / =IF / =RANK ...)
    formulas = data.get("formulas") if isinstance(data.get("formulas"), dict) else {}
    for coord, expr in formulas.items():
        if coord and str(expr).startswith("="):
            fc = ws[str(coord).strip().upper()]
            fc.value = str(expr)
            fc.font = Font(name=KHMER_BODY_FONT, size=11, bold=True)
            fc.border = border

    # Summary / KPI row
    sum_row_spec = data.get("summary_row") if isinstance(data.get("summary_row"), dict) else {}
    sum_formulas = sum_row_spec.get("formulas") if isinstance(sum_row_spec.get("formulas"), dict) else {}
    data_end = data_start + len(rows) - 1 if rows else data_start
    if sum_formulas:
        sr = data_end + 1
        lbl_cell = ws.cell(row=sr, column=1, value=str(sum_row_spec.get("label") or "សរុប"))
        lbl_cell.font = Font(name=KHMER_BODY_FONT, size=11, bold=True, color="1E3A8A")
        lbl_cell.fill = sum_fill
        lbl_cell.border = border
        for ci in range(2, num_cols + 1):
            sc = ws.cell(row=sr, column=ci)
            sc.fill = sum_fill
            sc.border = border
            sc.font = Font(name=KHMER_BODY_FONT, size=11, bold=True, color="1E3A8A")
        for coord, expr in sum_formulas.items():
            if coord and str(expr).startswith("="):
                sc = ws[str(coord).strip().upper()]
                sc.value = str(expr)
                sc.font = Font(name=KHMER_BODY_FONT, size=11, bold=True, color="1E3A8A")
                sc.fill = sum_fill
                sc.border = border

    # KPI mini-table if provided
    kpis = list(data.get("kpi_cards") or [])
    kpi_start_row = (data_end + 3) if sum_formulas else (data_end + 2)
    if kpis:
        for k_idx, kpi in enumerate(kpis[:6]):
            kr = kpi_start_row + k_idx
            kl = ws.cell(row=kr, column=1, value=str(kpi.get("label") or ""))
            kl.font = Font(name=KHMER_BODY_FONT, size=10, bold=True, color="0F172A")
            kl.fill = sub_fill
            kl.border = border
            kv = ws.cell(row=kr, column=2, value=str(kpi.get("formula") or ""))
            kv.font = Font(name=KHMER_BODY_FONT, size=10, bold=True, color="1D4ED8")
            kv.fill = sum_fill
            kv.border = border

    # Auto-fit columns cleanly
    for ci in range(1, num_cols + 1):
        col_let = get_column_letter(ci)
        max_len = 12
        for r_i in range(3, ws.max_row + 1):
            v = ws.cell(row=r_i, column=ci).value
            s = str(v or "")
            est = 14 if s.startswith("=") else (len(s) + 5)
            if est > max_len:
                max_len = est
        ws.column_dimensions[col_let].width = min(44, max(12, max_len))

    # Optional native Excel BarChart when comparative numeric rows exist
    chart_spec = data.get("chart") if isinstance(data.get("chart"), dict) else {}
    if len(rows) >= 2 and num_cols >= 3:
        label_col = int(chart_spec.get("label_col") or 2)
        if label_col < 1 or label_col > num_cols:
            label_col = 1
        raw_data_cols = chart_spec.get("data_cols")
        if isinstance(raw_data_cols, list) and raw_data_cols:
            data_cols = [int(c) for c in raw_data_cols if isinstance(c, (int, float)) and 1 <= int(c) <= num_cols]
        else:
            data_cols = []
            for ci in range(1, num_cols + 1):
                if ci == label_col:
                    continue
                vals_sample = [ws.cell(row=rr, column=ci).value for rr in range(data_start, data_end + 1)]
                if any(isinstance(x, (int, float)) and not isinstance(x, bool) for x in vals_sample):
                    data_cols.append(ci)
        if data_cols:
            try:
                chart = BarChart()
                chart.type = "col"
                chart.title = str(chart_spec.get("title") or title_txt)
                cats = Reference(ws, min_col=label_col, min_row=data_start, max_row=data_end)
                for dc in data_cols[:3]:
                    vals_ref = Reference(ws, min_col=dc, min_row=3, max_row=data_end)
                    chart.add_data(vals_ref, titles_from_data=True)
                chart.set_categories(cats)
                chart.height = 10
                chart.width = 18
                anchor_col = get_column_letter(min(num_cols + 2, 16))
                ws.add_chart(chart, f"{anchor_col}3")
            except Exception:
                pass

    saved_path = _save_with_lock_fallback(wb.save, filepath)
    _open_office_file_safe(saved_path, open_after=open_after, wait_sec=1.0)
    return {"ok": True, "filepath": saved_path, "result": f"បានបង្កើតតារាង Excel៖ {saved_path}"}


def create_rich_office_document(
    app_kind: str,
    spec: Dict[str, Any],
    filename: str = "",
    open_after: bool = True,
    allowed_dirs: Optional[Sequence[str]] = None,
    image_fetcher: Optional[Callable[[str], Optional[bytes]]] = None,
) -> Dict[str, Any]:
    """Unified Fast-mode dispatcher for `word`, `excel`, and `powerpoint` rich documents."""
    norm = str(app_kind or "").strip().lower()
    if norm == "word":
        return create_rich_word_document(spec, filename=filename, open_after=open_after, allowed_dirs=allowed_dirs)
    if norm == "excel":
        return create_rich_excel_workbook(spec, filename=filename, open_after=open_after, allowed_dirs=allowed_dirs)
    if norm in ("powerpoint", "ppt", "pptx"):
        return render_rich_powerpoint_with_images(
            spec,
            filename=filename,
            open_after=open_after,
            allowed_dirs=allowed_dirs,
            image_fetcher=image_fetcher,
            avoid_overwrite=True,
        )
    return {"ok": False, "filepath": "", "result": f"Unsupported rich Office app: {app_kind}"}

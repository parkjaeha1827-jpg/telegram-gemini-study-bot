"""
pc_agent/office_tools.py - Khmer-Ready Office Document Builders (.docx, .xlsx, .pptx)
====================================================================================
Generates clean Word documents, Excel workbooks (with thin borders, auto-fit & formulas),
and 16:9 PowerPoint decks using `Khmer OS Battambang` / `Khmer OS Moul Light` inside safe
`PC_ALLOWED_DIRS` directories and optionally opens them immediately on the Windows screen.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, List, Optional, Sequence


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
    if open_after and hasattr(os, "startfile"):
        os.startfile(saved_path)  # type: ignore[attr-defined]
        time.sleep(1.5)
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
    if open_after and hasattr(os, "startfile"):
        os.startfile(saved_path)  # type: ignore[attr-defined]
        time.sleep(1.5)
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
    if open_after and hasattr(os, "startfile"):
        os.startfile(saved_path)  # type: ignore[attr-defined]
        time.sleep(1.5)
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
    if open_after and hasattr(os, "startfile"):
        os.startfile(saved_path)  # type: ignore[attr-defined]
        time.sleep(1.5)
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
    if open_after and hasattr(os, "startfile"):
        os.startfile(saved_path)  # type: ignore[attr-defined]
        time.sleep(1.5)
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
    if open_after and hasattr(os, "startfile"):
        os.startfile(saved_path)  # type: ignore[attr-defined]
        time.sleep(1.5)
    return {"ok": True, "filepath": saved_path, "result": f"បានកែបន្ថែមស្លាយ PowerPoint៖ {saved_path}"}

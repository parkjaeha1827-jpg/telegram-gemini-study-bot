"""
pc_agent/layout_spec_renderer.py - Exact LayoutSpec Fidelity Renderer (Word / Excel)
====================================================================================
Renders structured `layout_spec` JSON faithfully over Win32 COM WITHOUT forcing
default blue headings or black bullets!

Word Fidelity:
  - `PageSetup`: orientation (`portrait`/`landscape`), paper size (`A4`/`Letter`),
    margins in cm, default font & `#000000` black color (colors ONLY when source has them!).
  - Blocks in exact order: `header_banner`, `heading`, `paragraph`, `list_item`,
    `table`, `signature_grid`, `page_break`, `image_placeholder`.
  - Mixed inline `runs[]` (per-run font, size, bold, italic, underline, color) via
    `apply_word_font` setting BOTH Latin AND Complex-Script (`NameBi`/`SizeBi`/`BoldBi`/`ItalicBi`).
  - Paragraph `alignment` (`left`/`center`/`right`/`justify`), `line_spacing_mult`,
    `space_before_pt`, `space_after_pt`, `first_line_indent_cm`, `left_indent_cm`,
    and exact original `marker` (`១.`, `ក.`, `-`, `•`, or empty).
  - Full Table Fidelity: `col_widths_pct`, bottom-right-first `merges[]` (`cell.Merge`),
    `borders` (`all`/`outer`/`horizontal`/`none`), `signature_grid` (borderless 2-3 cols),
    per-cell `bg_hex`, `align`, `valign`, `bold`, `color_hex`, `padding_pt`, `HeadingFormat`.
  - Granular `UndoRecord`-friendly editors: `apply_word_find_replace` (body + tables)
    and `apply_word_table_edit` (`update_cell`/`add_row`/`delete_row`/`add_col`/`delete_col`/
    `merge_cells`/`set_col_widths`/`set_borders`/`set_cell_shading`).

Excel Fidelity:
  - `apply_excel_layout_spec`: column widths, row heights, merged cells, header/cell fills,
    borders, font colors, alignments, and number formats.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    import human_actions as _ha
except ImportError:
    from pc_agent import human_actions as _ha  # type: ignore


DEFAULT_FONT_NAME = "Khmer OS Battambang"
DEFAULT_FONT_SIZE_PT = 11.5
DEFAULT_COLOR_HEX = "#000000"

# Word COM enums
WD_ALIGN_MAP = {"left": 0, "center": 1, "right": 2, "justify": 3}
WD_VALIGN_MAP = {"top": 0, "center": 1, "middle": 1, "bottom": 3}
WD_PAPER_MAP = {"a4": 7, "letter": 2, "legal": 4}
WD_ORIENT_MAP = {"portrait": 0, "landscape": 1}
WD_LINE_SPACING_MULTIPLE = 5
WD_PAGE_BREAK = 7
WD_LINE_STYLE_NONE = 0
WD_LINE_STYLE_SINGLE = 1

# Word border indexes: -1 top, -2 left, -3 bottom, -4 right, -5 insideH, -6 insideV
WD_BORDER_TOP = -1
WD_BORDER_LEFT = -2
WD_BORDER_BOTTOM = -3
WD_BORDER_RIGHT = -4
WD_BORDER_INSIDE_H = -5
WD_BORDER_INSIDE_V = -6
WD_ALL_BORDERS = (WD_BORDER_TOP, WD_BORDER_LEFT, WD_BORDER_BOTTOM, WD_BORDER_RIGHT, WD_BORDER_INSIDE_H, WD_BORDER_INSIDE_V)
WD_OUTER_BORDERS = (WD_BORDER_TOP, WD_BORDER_LEFT, WD_BORDER_BOTTOM, WD_BORDER_RIGHT)
WD_HORIZ_BORDERS = (WD_BORDER_TOP, WD_BORDER_BOTTOM, WD_BORDER_INSIDE_H)

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or ""))


def cm_to_pt(cm: float) -> float:
    return float(cm) * 28.3464567


def parse_hex_rgb(hex_color: Optional[str], default: Tuple[int, int, int] = (0, 0, 0)) -> Tuple[int, int, int]:
    """Parses `#RRGGBB` to `(r, g, b)` defaulting to `(0, 0, 0)` (pure black)."""
    s = str(hex_color or "").strip()
    m = _HEX_RE.match(s)
    if not m:
        return default
    h = m.group(1)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rgb_to_com_bgr(rgb: Tuple[int, int, int]) -> int:
    """Converts `(r, g, b)` to Win32 Word/Excel COM `COLORREF` (`R + G<<8 + B<<16`)."""
    r, g, b = int(rgb[0]) & 0xFF, int(rgb[1]) & 0xFF, int(rgb[2]) & 0xFF
    return r + (g << 8) + (b << 16)


def hex_to_com_bgr(hex_color: Optional[str], default: Tuple[int, int, int] = (0, 0, 0)) -> int:
    return rgb_to_com_bgr(parse_hex_rgb(hex_color, default=default))


def sort_merges_bottom_right_first(merges: Sequence[Any]) -> List[Tuple[int, int, int, int]]:
    """
    Normalizes and sorts cell merge specs `(r1, c1, r2, c2)` (1-based inclusive)
    from BOTTOM-RIGHT to TOP-LEFT so earlier COM `Cell.Merge` calls NEVER shift
    the indices of later merges!
    """
    out: List[Tuple[int, int, int, int]] = []
    for m in merges or []:
        if isinstance(m, dict):
            vals = (m.get("r1"), m.get("c1"), m.get("r2"), m.get("c2"))
        elif isinstance(m, (list, tuple)) and len(m) == 4:
            vals = (m[0], m[1], m[2], m[3])
        else:
            continue
        try:
            r1, c1, r2, c2 = (int(v) for v in vals)
        except (TypeError, ValueError):
            continue
        if min(r1, c1, r2, c2) < 1:
            continue
        lo_r, hi_r = (r1, r2) if r1 <= r2 else (r2, r1)
        lo_c, hi_c = (c1, c2) if c1 <= c2 else (c2, c1)
        if lo_r == hi_r and lo_c == hi_c:
            continue
        out.append((lo_r, lo_c, hi_r, hi_c))
    out.sort(key=lambda t: (t[0], t[1], t[2], t[3]), reverse=True)
    return out


def sort_blocks_by_order_index(blocks: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Sorts `blocks[]` strictly by integer `order_index` **WITHIN EACH PAGE** (preserving
    `page_break` boundaries so Page 2's `order_index=1` NEVER jumps ahead of Page 1!).
    """
    items = [b for b in (blocks or []) if isinstance(b, dict)]
    if not any(b.get("order_index") is not None for b in items):
        return list(items)

    def _sort_segment(seg: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not any(b.get("order_index") is not None for b in seg):
            return seg

        def _key(pair: Tuple[int, Dict[str, Any]]) -> Tuple[int, float, int]:
            pos, blk = pair
            raw_idx = blk.get("order_index")
            if raw_idx is None:
                return (1, float(pos), pos)
            try:
                return (0, float(raw_idx), pos)
            except (TypeError, ValueError):
                return (1, float(pos), pos)

        return [blk for _pos, blk in sorted(enumerate(seg), key=_key)]

    out: List[Dict[str, Any]] = []
    cur_seg: List[Dict[str, Any]] = []
    for blk in items:
        if str(blk.get("kind") or "").strip().lower() == "page_break":
            if cur_seg:
                out.extend(_sort_segment(cur_seg))
                cur_seg = []
            out.append(blk)
        else:
            cur_seg.append(blk)
    if cur_seg:
        out.extend(_sort_segment(cur_seg))
    return out


def normalize_layout_spec(raw_spec: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Normalizes an arbitrary `layout_spec` dict while keeping strict black `#000000`
    default color (no forced blue headings or forced `•` bullets!).
    """
    src = raw_spec if isinstance(raw_spec, dict) else {}
    ps_in = src.get("page_setup") if isinstance(src.get("page_setup"), dict) else {}
    m_in = ps_in.get("margins_cm") if isinstance(ps_in.get("margins_cm"), dict) else {}

    def _safe_float(val: Any, default: float, lo: float = 0.0, hi: float = 100.0) -> float:
        try:
            f = float(val)
            return max(lo, min(hi, f))
        except (TypeError, ValueError):
            return default

    page_setup = {
        "orientation": "landscape" if str(ps_in.get("orientation") or "").strip().lower() == "landscape" else "portrait",
        "paper_size": str(ps_in.get("paper_size") or "A4").strip().upper(),
        "margins_cm": {
            "top": _safe_float(m_in.get("top"), 2.0, 0.3, 6.0),
            "bottom": _safe_float(m_in.get("bottom"), 2.0, 0.3, 6.0),
            "left": _safe_float(m_in.get("left"), 2.0, 0.3, 6.0),
            "right": _safe_float(m_in.get("right"), 2.0, 0.3, 6.0),
        },
        "default_font_name": _nfc(ps_in.get("default_font_name") or DEFAULT_FONT_NAME).strip() or DEFAULT_FONT_NAME,
        "default_font_size_pt": _safe_float(ps_in.get("default_font_size_pt"), DEFAULT_FONT_SIZE_PT, 6.0, 48.0),
        "default_color_hex": str(ps_in.get("default_color_hex") or DEFAULT_COLOR_HEX).strip() or DEFAULT_COLOR_HEX,
    }
    if not _HEX_RE.match(page_setup["default_color_hex"]):
        page_setup["default_color_hex"] = DEFAULT_COLOR_HEX

    blocks_out: List[Dict[str, Any]] = []
    for raw_b in sort_blocks_by_order_index(list(src.get("blocks") or [])):
        if not isinstance(raw_b, dict):
            continue
        kind = str(raw_b.get("kind") or "paragraph").strip().lower()
        if kind not in (
            "header_banner", "heading", "paragraph", "list_item",
            "table", "signature_grid", "page_break", "image_placeholder",
        ):
            kind = "paragraph"
        b: Dict[str, Any] = dict(raw_b)
        b["kind"] = kind
        if "text" in b and b["text"] is not None:
            b["text"] = _nfc(b["text"])
        if "marker" in b and b["marker"] is not None:
            b["marker"] = _nfc(b["marker"])
        if kind in ("table", "signature_grid"):
            b["merges"] = [list(t) for t in sort_merges_bottom_right_first(b.get("merges") or [])]
            if kind == "signature_grid" and not b.get("borders"):
                b["borders"] = "none"
        blocks_out.append(b)

    return {"page_setup": page_setup, "blocks": blocks_out}


def count_layout_spec_stats(layout_spec: Dict[str, Any]) -> Dict[str, int]:
    """Counts paragraphs, headings, tables, signature grids, page breaks, and `[មិនច្បាស់]` occurrences."""
    norm = normalize_layout_spec(layout_spec)
    n_para = 0
    n_head = 0
    n_tbl = 0
    n_sig = 0
    n_pb = 0
    n_ph = 0
    n_unclear = 0

    def _scan_text(s: str) -> None:
        nonlocal n_unclear
        if s:
            n_unclear += s.count("[មិនច្បាស់]")

    for b in norm["blocks"]:
        k = b["kind"]
        if k == "page_break":
            n_pb += 1
        elif k in ("heading", "header_banner"):
            n_head += 1
            _scan_text(str(b.get("text") or ""))
        elif k == "table":
            n_tbl += 1
            for row in list(b.get("rows") or []):
                if isinstance(row, (list, tuple)):
                    for cell in row:
                        _scan_text(cell.get("text", "") if isinstance(cell, dict) else str(cell or ""))
        elif k == "signature_grid":
            n_sig += 1
            for row in list(b.get("rows") or []):
                if isinstance(row, (list, tuple)):
                    for cell in row:
                        _scan_text(cell.get("text", "") if isinstance(cell, dict) else str(cell or ""))
        elif k == "image_placeholder":
            n_ph += 1
            _scan_text(str(b.get("description") or b.get("text") or ""))
        else:
            n_para += 1
            _scan_text(str(b.get("text") or ""))
        for r in list(b.get("runs") or []):
            if isinstance(r, dict):
                _scan_text(str(r.get("text") or ""))

    return {
        "blocks": len(norm["blocks"]),
        "paragraphs": n_para,
        "headings": n_head,
        "tables": n_tbl,
        "signature_grids": n_sig,
        "pages": n_pb + 1,
        "placeholders": n_ph,
        "unclear_count": n_unclear,
    }


def apply_word_page_setup(doc: Any, page_setup: Dict[str, Any]) -> None:
    """Applies orientation, paper size, and margins (in cm) to Word COM `doc.PageSetup`."""
    ps = getattr(doc, "PageSetup", None)
    if ps is None:
        return
    orient_val = WD_ORIENT_MAP.get(str(page_setup.get("orientation") or "portrait").lower(), 0)
    paper_val = WD_PAPER_MAP.get(str(page_setup.get("paper_size") or "a4").lower(), 7)
    try:
        ps.Orientation = orient_val
    except Exception:
        pass
    try:
        ps.PaperSize = paper_val
    except Exception:
        pass
    margins = page_setup.get("margins_cm") or {}
    for prop, key in (
        ("TopMargin", "top"),
        ("BottomMargin", "bottom"),
        ("LeftMargin", "left"),
        ("RightMargin", "right"),
    ):
        if key in margins:
            try:
                setattr(ps, prop, cm_to_pt(float(margins[key])))
            except Exception:
                pass


def _apply_paragraph_format(para_fmt: Any, block: Dict[str, Any]) -> None:
    if para_fmt is None:
        return
    align_str = str(block.get("alignment") or block.get("align") or "left").strip().lower()
    try:
        para_fmt.Alignment = WD_ALIGN_MAP.get(align_str, 0)
    except Exception:
        pass
    if block.get("line_spacing_mult") is not None:
        try:
            mult = max(0.8, min(3.5, float(block["line_spacing_mult"])))
            para_fmt.LineSpacingRule = WD_LINE_SPACING_MULTIPLE
            para_fmt.LineSpacing = mult * 12.0
        except Exception:
            pass
    if block.get("space_before_pt") is not None:
        try:
            para_fmt.SpaceBefore = max(0.0, float(block["space_before_pt"]))
        except Exception:
            pass
    if block.get("space_after_pt") is not None:
        try:
            para_fmt.SpaceAfter = max(0.0, float(block["space_after_pt"]))
        except Exception:
            pass
    if block.get("first_line_indent_cm") is not None:
        try:
            para_fmt.FirstLineIndent = cm_to_pt(float(block["first_line_indent_cm"]))
        except Exception:
            pass
    if block.get("left_indent_cm") is not None:
        try:
            para_fmt.LeftIndent = cm_to_pt(float(block["left_indent_cm"]))
        except Exception:
            pass


def _apply_table_borders(tbl: Any, borders_spec: Any) -> None:
    """Applies `all` | `outer` | `horizontal` | `none` border styling to a Word COM Table."""
    borders = getattr(tbl, "Borders", None)
    if borders is None:
        return
    if isinstance(borders_spec, dict):
        b_mode = str(borders_spec.get("style") or borders_spec.get("mode") or "all").strip().lower()
        b_color = str(borders_spec.get("color_hex") or "#000000").strip()
        try:
            b_width = float(borders_spec.get("width_pt") or 0.5)
        except (TypeError, ValueError):
            b_width = 0.5
    else:
        b_mode = str(borders_spec or "all").strip().lower()
        b_color = "#000000"
        b_width = 0.5

    if b_mode == "none":
        active_set = ()
    elif b_mode == "outer":
        active_set = WD_OUTER_BORDERS
    elif b_mode == "horizontal":
        active_set = WD_HORIZ_BORDERS
    else:
        active_set = WD_ALL_BORDERS

    # Word WdLineWidth enum values are eighths of a point (0.5pt=4, 1pt=8, 1.5pt=12)
    wd_line_w = max(2, min(24, int(round(b_width * 8))))
    bgr = hex_to_com_bgr(b_color, default=(0, 0, 0))
    for idx in WD_ALL_BORDERS:
        try:
            b_obj = borders(idx)
            if idx in active_set:
                b_obj.LineStyle = WD_LINE_STYLE_SINGLE
                b_obj.LineWidth = wd_line_w
                b_obj.Color = bgr
            else:
                b_obj.LineStyle = WD_LINE_STYLE_NONE
        except Exception:
            pass


def _get_table_usable_width_pt(doc: Any) -> float:
    try:
        ps = doc.PageSetup
        return max(180.0, float(ps.PageWidth) - float(ps.LeftMargin) - float(ps.RightMargin))
    except Exception:
        return 480.0


def _render_word_table_block(
    doc: Any,
    sel: Any,
    block: Dict[str, Any],
    ps: Dict[str, Any],
    apply_font_fn: Callable[..., Any],
    stop_event: Any = None,
) -> None:
    is_sig = (block.get("kind") == "signature_grid")
    headers = list(block.get("headers") or [])
    body_rows = list(block.get("rows") or [])
    all_rows: List[List[Any]] = ([headers] if headers else []) + [
        list(r) if isinstance(r, (list, tuple)) else [r] for r in body_rows
    ]
    if not all_rows:
        return

    n_r = len(all_rows)
    n_c = max(max((len(r) for r in all_rows), default=1), int(block.get("cols") or 0), 1)
    tbl = doc.Tables.Add(sel.Range, n_r, n_c)

    # CRITICAL WORD COM FIX (prevents equal/wrong column widths like oversized `ទី៣`!):
    # 1) Disable Word AutoFit and switch PreferredWidthType to points BEFORE setting widths!
    try:
        tbl.AutoFitBehavior(0)  # wdAutoFitFixed = 0
    except Exception:
        pass
    try:
        tbl.PreferredWidthType = 3  # wdPreferredWidthPoints = 3
    except Exception:
        pass

    # 2) Explicit Borders (`all` by default for data tables; `none` ONLY for `signature_grid`!)
    b_spec = block.get("borders")
    if b_spec is None or str(b_spec).strip() == "":
        b_spec = "none" if is_sig else "all"
    _apply_table_borders(tbl, b_spec)

    # 3) Column widths (`col_widths_pct`) MUST be applied BEFORE `cell.Merge(...)`!
    col_pcts = list(block.get("col_widths_pct") or [])
    if col_pcts and len(col_pcts) == n_c:
        total_pct = sum(max(1.0, float(p)) for p in col_pcts) or 100.0
        usable_w = _get_table_usable_width_pt(doc)
        try:
            tbl.PreferredWidth = usable_w
        except Exception:
            pass
        for ci, pct in enumerate(col_pcts, start=1):
            col_w = usable_w * (max(1.0, float(pct)) / total_pct)
            try:
                tbl.Columns(ci).Width = col_w
            except Exception:
                # Fallback if Word rejects Columns(ci).Width directly
                for ri_w in range(1, n_r + 1):
                    try:
                        tbl.Cell(ri_w, ci).Width = col_w
                    except Exception:
                        pass

    # Repeat header across pages
    if headers and bool(block.get("header_repeat_across_pages", True)):
        try:
            tbl.Rows(1).HeadingFormat = True
        except Exception:
            pass

    def_font = str(block.get("font_name") or ps.get("default_font_name") or DEFAULT_FONT_NAME)
    def_size = float(block.get("font_size_pt") or ps.get("default_font_size_pt") or DEFAULT_FONT_SIZE_PT)
    def_color_rgb = parse_hex_rgb(block.get("color_hex") or ps.get("default_color_hex"), default=(0, 0, 0))
    cell_pad = block.get("padding_pt")

    for ri, row_data in enumerate(all_rows, start=1):
        for ci in range(1, n_c + 1):
            if stop_event is not None and bool(stop_event.is_set()):
                raise _ha.TaskAbortedError("Stopped by user")
            raw_cell = row_data[ci - 1] if (ci - 1) < len(row_data) else ""
            if isinstance(raw_cell, dict):
                c_txt = _nfc(raw_cell.get("text") or "")
                c_bg = raw_cell.get("bg_hex")
                c_align = str(raw_cell.get("align") or ("center" if is_sig else "left")).lower()
                c_valign = str(raw_cell.get("valign") or "top").lower()
                c_bold = raw_cell.get("bold")
                c_italic = raw_cell.get("italic")
                c_font = str(raw_cell.get("font_name") or def_font)
                c_size = float(raw_cell.get("font_size_pt") or def_size)
                c_color = parse_hex_rgb(raw_cell.get("color_hex"), default=def_color_rgb)
                c_pad = raw_cell.get("padding_pt", cell_pad)
            else:
                c_txt = _nfc(raw_cell)
                c_bg = block.get("header_bg_hex") if (headers and ri == 1) else None
                c_align = "center" if (is_sig or (headers and ri == 1)) else "left"
                c_valign = "center" if (headers and ri == 1) else "top"
                c_bold = True if (headers and ri == 1) else False
                c_italic = False
                c_font = def_font
                c_size = def_size
                c_color = def_color_rgb
                c_pad = cell_pad

            cell_obj = tbl.Cell(ri, ci)
            cr = cell_obj.Range
            cr.Text = c_txt
            apply_font_fn(
                cr.Font,
                c_font,
                size_pt=c_size,
                bold=bool(c_bold) if c_bold is not None else False,
                italic=bool(c_italic) if c_italic is not None else False,
                color_rgb=c_color,
            )
            try:
                cr.ParagraphFormat.Alignment = WD_ALIGN_MAP.get(c_align, 0)
            except Exception:
                pass
            try:
                cell_obj.VerticalAlignment = WD_VALIGN_MAP.get(c_valign, 0)
            except Exception:
                pass
            if c_bg:
                try:
                    cell_obj.Shading.BackgroundPatternColor = hex_to_com_bgr(c_bg, default=(255, 255, 255))
                except Exception:
                    pass
            if c_pad is not None:
                try:
                    p_val = max(0.0, float(c_pad))
                    cell_obj.TopPadding = p_val
                    cell_obj.BottomPadding = p_val
                    cell_obj.LeftPadding = p_val
                    cell_obj.RightPadding = p_val
                except Exception:
                    pass

    # Merge cells strictly BOTTOM-RIGHT -> TOP-LEFT to avoid index shifts!
    for r1, c1, r2, c2 in sort_merges_bottom_right_first(block.get("merges") or []):
        try:
            if r2 <= n_r and c2 <= n_c:
                tbl.Cell(r1, c1).Merge(tbl.Cell(r2, c2))
        except Exception:
            pass

    # Move selection cleanly past the end of the table
    try:
        end_pos = int(tbl.Range.End)
        sel.SetRange(end_pos, end_pos)
        sel.TypeParagraph()
    except Exception:
        pass


def render_word_layout_spec(
    doc: Any,
    sel: Any,
    layout_spec: Dict[str, Any],
    apply_font_fn: Callable[..., Any],
    type_fn: Callable[[Any, str], Any],
    stop_event: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """
    Renders a normalized `layout_spec` verbatim into a Word COM document.
    Defaults to pure black `#000000` (NO forced blue headings or forced `•` bullets!).
    """
    norm = normalize_layout_spec(layout_spec)
    ps = norm["page_setup"]
    blocks = norm["blocks"]
    stats = count_layout_spec_stats(norm)

    apply_word_page_setup(doc, ps)
    def_font = ps["default_font_name"]
    def_size = ps["default_font_size_pt"]
    def_color_rgb = parse_hex_rgb(ps["default_color_hex"], default=(0, 0, 0))

    total_blocks = max(1, len(blocks))
    for idx, block in enumerate(blocks, start=1):
        if stop_event is not None and bool(stop_event.is_set()):
            raise _ha.TaskAbortedError("Stopped by user")
        kind = block["kind"]
        if progress_fn is not None and (idx == 1 or idx % 4 == 0 or kind in ("table", "signature_grid", "page_break")):
            try:
                progress_fn(f"Word: កំពុងរៀបប្លង់ {idx}/{total_blocks}...")
            except Exception:
                pass

        if kind == "page_break":
            try:
                sel.InsertBreak(WD_PAGE_BREAK)
            except Exception:
                sel.TypeParagraph()
            continue

        if kind in ("table", "signature_grid"):
            _render_word_table_block(doc, sel, block, ps, apply_font_fn, stop_event=stop_event)
            continue

        if kind == "image_placeholder":
            desc = _nfc(block.get("description") or block.get("text") or "រូបភាព / ឡូហ្គោ / ត្រា").strip()
            ph_txt = f"[ដាក់ឡូហ្គោ/ត្រាដើម៖ {desc}]"
            _apply_paragraph_format(getattr(sel, "ParagraphFormat", None), {"alignment": block.get("alignment") or "center", "space_before_pt": 4, "space_after_pt": 4})
            apply_font_fn(sel.Font, def_font, size_pt=max(9.0, def_size - 1.0), bold=False, italic=True, color_rgb=(0x55, 0x55, 0x55))
            type_fn(sel, ph_txt)
            sel.TypeParagraph()
            continue

        # Text blocks: `header_banner`, `heading`, `paragraph`, `list_item`
        _apply_paragraph_format(getattr(sel, "ParagraphFormat", None), block)
        b_font = str(block.get("font_name") or def_font)
        if block.get("font_size_pt") is not None:
            b_size = float(block["font_size_pt"])
        else:
            b_size = float(def_size + 2.0 if kind == "heading" else def_size)
        b_bold = bool(block.get("bold", kind in ("heading", "header_banner")))
        b_italic = bool(block.get("italic", False))
        b_underline = bool(block.get("underline", False))
        b_color = parse_hex_rgb(block.get("color_hex"), default=def_color_rgb)

        runs = block.get("runs")
        if isinstance(runs, list) and runs:
            if kind == "list_item":
                marker = _nfc(block.get("marker") or "")
                if marker:
                    apply_font_fn(sel.Font, b_font, size_pt=b_size, bold=b_bold, italic=b_italic, color_rgb=b_color)
                    type_fn(sel, f"{marker} ")
            for run in runs:
                if not isinstance(run, dict):
                    continue
                r_txt = _nfc(run.get("text") or "")
                if not r_txt:
                    continue
                r_font = str(run.get("font_name") or b_font)
                r_size = float(run.get("font_size_pt") or b_size)
                r_bold = bool(run.get("bold", b_bold))
                r_italic = bool(run.get("italic", b_italic))
                r_color = parse_hex_rgb(run.get("color_hex"), default=b_color)
                apply_font_fn(sel.Font, r_font, size_pt=r_size, bold=r_bold, italic=r_italic, color_rgb=r_color)
                try:
                    sel.Font.Underline = 1 if run.get("underline", b_underline) else 0
                except Exception:
                    pass
                type_fn(sel, r_txt)
        else:
            raw_txt = _nfc(block.get("text") or "")
            if kind == "list_item":
                marker = _nfc(block.get("marker") or "")
                if marker and not raw_txt.startswith(marker):
                    raw_txt = f"{marker} {raw_txt}".strip()
            apply_font_fn(sel.Font, b_font, size_pt=b_size, bold=b_bold, italic=b_italic, color_rgb=b_color)
            try:
                sel.Font.Underline = 1 if b_underline else 0
            except Exception:
                pass
            if raw_txt:
                type_fn(sel, raw_txt)
        try:
            sel.Font.Underline = 0
        except Exception:
            pass
        sel.TypeParagraph()

    return stats


# ---------------------------------------------------------------------------
# Granular Post-Creation Word Editors (all wrapped in caller's UndoRecord!)
# ---------------------------------------------------------------------------

def apply_word_find_replace(
    doc: Any,
    pairs: Sequence[Dict[str, str]],
) -> int:
    """
    NFC-safe multi-pair find/replace across BOTH body paragraphs AND every table cell.
    Returns total number of text updates applied.
    """
    clean_pairs: List[Tuple[str, str]] = []
    for p in pairs or []:
        if not isinstance(p, dict):
            continue
        f_txt = _nfc(p.get("find") or "")
        r_txt = _nfc(p.get("replace") if p.get("replace") is not None else "")
        if f_txt:
            clean_pairs.append((f_txt, r_txt))
    if not clean_pairs:
        return 0

    total_hits = 0

    # 1) Body paragraphs (preserve formatting safely when using Range.Find or direct Range replace)
    paras = getattr(doc, "Paragraphs", None)
    p_cnt = int(getattr(paras, "Count", 0) or 0) if paras is not None else 0
    for pi in range(1, p_cnt + 1):
        try:
            rng = paras(pi).Range
            cur_txt = _nfc(getattr(rng, "Text", "") or "")
            new_txt = cur_txt
            local_hits = 0
            for f_txt, r_txt in clean_pairs:
                if f_txt in new_txt:
                    local_hits += new_txt.count(f_txt)
                    new_txt = new_txt.replace(f_txt, r_txt)
            if local_hits > 0:
                # Preserve trailing paragraph mark `\r` cleanly
                trimmed = new_txt[:-1] if new_txt.endswith("\r") else new_txt
                rng_txt = getattr(rng, "Text", "")
                if isinstance(rng_txt, str) and rng_txt.endswith("\r"):
                    rng.Text = trimmed + "\r"
                else:
                    rng.Text = trimmed
                total_hits += local_hits
        except Exception:
            continue

    # 2) Every Table cell across all tables
    tables = getattr(doc, "Tables", None)
    t_cnt = int(getattr(tables, "Count", 0) or 0) if tables is not None else 0
    for ti in range(1, t_cnt + 1):
        try:
            tbl = tables(ti)
            n_r = int(getattr(getattr(tbl, "Rows", None), "Count", 0) or 0)
            n_c = int(getattr(getattr(tbl, "Columns", None), "Count", 0) or 0)
            for ri in range(1, n_r + 1):
                for ci in range(1, n_c + 1):
                    try:
                        cr = tbl.Cell(ri, ci).Range
                        cur_c = _nfc(getattr(cr, "Text", "") or "")
                        new_c = cur_c
                        local_c = 0
                        for f_txt, r_txt in clean_pairs:
                            if f_txt in new_c:
                                local_c += new_c.count(f_txt)
                                new_c = new_c.replace(f_txt, r_txt)
                        if local_c > 0:
                            # Strip Word cell end marker `\r\x07` before writing back
                            cr.Text = new_c.rstrip("\r\x07")
                            total_hits += local_c
                    except Exception:
                        continue
        except Exception:
            continue
    return total_hits


def apply_word_table_edit(
    doc: Any,
    params: Dict[str, Any],
    apply_font_fn: Callable[..., Any],
) -> Dict[str, Any]:
    """
    Granular live edit on an existing Word table (`table_index`, 1-based).
    Supported `op`:
      - `update_cell`, `add_row`, `delete_row`, `add_col`, `delete_col`,
        `merge_cells`, `set_col_widths`, `set_borders`, `set_cell_shading`
    """
    tables = getattr(doc, "Tables", None)
    t_cnt = int(getattr(tables, "Count", 0) or 0) if tables is not None else 0
    if t_cnt <= 0:
        return {"ok": False, "error": "មិនមានតារាងក្នុងឯកសារនេះទេ"}
    t_idx = max(1, min(t_cnt, int(params.get("table_index") or 1)))
    tbl = tables(t_idx)
    op = str(params.get("op") or params.get("operation") or "").strip().lower()

    if op == "update_cell":
        r = int(params.get("row") or 1)
        c = int(params.get("col") or 1)
        val = _nfc(params.get("text") if params.get("text") is not None else params.get("value") or "")
        cell = tbl.Cell(r, c)
        cell.Range.Text = val
        if params.get("font_name") or params.get("bold") is not None or params.get("color_hex") or params.get("font_size_pt"):
            apply_font_fn(
                cell.Range.Font,
                str(params.get("font_name") or DEFAULT_FONT_NAME),
                size_pt=float(params["font_size_pt"]) if params.get("font_size_pt") else None,
                bold=bool(params["bold"]) if params.get("bold") is not None else None,
                color_rgb=parse_hex_rgb(params["color_hex"]) if params.get("color_hex") else None,
            )
        return {"ok": True, "summary": f"Updated table {t_idx} cell ({r},{c})"}

    if op == "add_row":
        new_row = tbl.Rows.Add()
        vals = list(params.get("values") or params.get("row_values") or [])
        for ci, v in enumerate(vals, start=1):
            try:
                cr = new_row.Cells(ci).Range
                cr.Text = _nfc(v)
                apply_font_fn(cr.Font, str(params.get("font_name") or DEFAULT_FONT_NAME), size_pt=11.0, bold=False)
            except Exception:
                pass
        return {"ok": True, "summary": f"Added row to table {t_idx}"}

    if op == "delete_row":
        r = int(params.get("row") or 1)
        tbl.Rows(r).Delete()
        return {"ok": True, "summary": f"Deleted row {r} from table {t_idx}"}

    if op == "add_col":
        tbl.Columns.Add()
        return {"ok": True, "summary": f"Added column to table {t_idx}"}

    if op == "delete_col":
        c = int(params.get("col") or 1)
        tbl.Columns(c).Delete()
        return {"ok": True, "summary": f"Deleted column {c} from table {t_idx}"}

    if op == "merge_cells":
        merges = sort_merges_bottom_right_first(params.get("merges") or [(params.get("r1"), params.get("c1"), params.get("r2"), params.get("c2"))])
        for r1, c1, r2, c2 in merges:
            tbl.Cell(r1, c1).Merge(tbl.Cell(r2, c2))
        return {"ok": True, "summary": f"Merged {len(merges)} region(s) in table {t_idx}"}

    if op == "set_col_widths":
        pcts = list(params.get("col_widths_pct") or [])
        if not pcts:
            return {"ok": False, "error": "Missing col_widths_pct"}
        total_pct = sum(max(1.0, float(p)) for p in pcts) or 100.0
        usable_w = _get_table_usable_width_pt(doc)
        for ci, pct in enumerate(pcts, start=1):
            try:
                tbl.Columns(ci).Width = usable_w * (max(1.0, float(pct)) / total_pct)
            except Exception:
                pass
        return {"ok": True, "summary": f"Updated column widths in table {t_idx}"}

    if op == "set_borders":
        _apply_table_borders(tbl, params.get("borders") or params.get("style") or "all")
        return {"ok": True, "summary": f"Updated borders in table {t_idx}"}

    if op == "set_cell_shading":
        r = int(params.get("row") or 1)
        c = int(params.get("col") or 1)
        bg = str(params.get("bg_hex") or "#FFFFFF")
        tbl.Cell(r, c).Shading.BackgroundPatternColor = hex_to_com_bgr(bg, default=(255, 255, 255))
        return {"ok": True, "summary": f"Updated shading ({r},{c}) in table {t_idx}"}

    return {"ok": False, "error": f"Unsupported table op: {op}"}


# ---------------------------------------------------------------------------
# Excel LayoutSpec Fidelity Helper
# ---------------------------------------------------------------------------

def apply_excel_layout_spec(ws: Any, spec: Dict[str, Any]) -> None:
    """Applies column widths, row heights, merged cells, fills, borders, colors, alignments & formats."""
    if ws is None or not isinstance(spec, dict):
        return
    ls = spec.get("layout_spec") if isinstance(spec.get("layout_spec"), dict) else spec
    # Column widths (dict {"A": 20} or list [6, 28, ...])
    col_widths = ls.get("col_widths")
    if isinstance(col_widths, dict):
        for col_k, w_val in col_widths.items():
            try:
                ws.Columns(col_k).ColumnWidth = float(w_val)
            except Exception:
                pass
    elif isinstance(col_widths, list):
        for ci, w_val in enumerate(col_widths, start=1):
            try:
                ws.Columns(ci).ColumnWidth = float(w_val)
            except Exception:
                pass

    row_heights = ls.get("row_heights")
    if isinstance(row_heights, dict):
        for rk, hv in row_heights.items():
            try:
                ws.Rows(int(rk)).RowHeight = float(hv)
            except Exception:
                pass

    for rng_addr in list(ls.get("merged_ranges") or []):
        try:
            ws.Range(str(rng_addr)).Merge()
        except Exception:
            pass

    for rng_addr, fmt_str in dict(ls.get("column_formats") or {}).items():
        try:
            ws.Columns(str(rng_addr)).NumberFormat = str(fmt_str)
        except Exception:
            pass

    for style_item in list(ls.get("cell_styles") or []):
        if not isinstance(style_item, dict):
            continue
        addr = str(style_item.get("range") or style_item.get("cell") or "").strip()
        if not addr:
            continue
        try:
            rng = ws.Range(addr)
            if style_item.get("bg_hex"):
                rng.Interior.Color = hex_to_com_bgr(style_item["bg_hex"], default=(255, 255, 255))
            if style_item.get("color_hex"):
                rng.Font.Color = hex_to_com_bgr(style_item["color_hex"], default=(0, 0, 0))
            if style_item.get("bold") is not None:
                rng.Font.Bold = bool(style_item["bold"])
            if style_item.get("font_name"):
                rng.Font.Name = str(style_item["font_name"])
            if style_item.get("font_size_pt"):
                rng.Font.Size = float(style_item["font_size_pt"])
            if style_item.get("number_format"):
                rng.NumberFormat = str(style_item["number_format"])
            if style_item.get("border"):
                rng.Borders.LineStyle = 1
        except Exception:
            pass

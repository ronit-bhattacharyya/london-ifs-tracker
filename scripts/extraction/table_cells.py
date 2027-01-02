"""Coordinate-aware table cell extraction and cell-level citation verification."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

_DASH_MINUS_RE = re.compile(r"[\u2010-\u2012\u2212]")
_THOUSANDS_RE = re.compile(r"(?:£|gbp)\s*(?:in\s*)?(?:k|['’]?\s*0{3}(?:['’]?s)?|thousands?)\b|\bthousands?\s+of\s+(?:pounds?|gbp)(?!\w)", re.I)
_MILLIONS_RE = re.compile(r"(?:£|gbp)\s*(?:\d+(?:\.\d+)?\s*)?(?:m|mn|millions?)\b|\bmillions?\b", re.I)
_CURRENCY_RE = re.compile(r"£|\bgbp\b", re.I)
_MONEY_HDR_RE = re.compile(r"\b(?:amount|value|balance|spent|unspent|expenditure|income|fund(?:ing)?|grant|budget|cost|contribution|receipt|payment|allocat(?:ed|ion)|retain(?:ed)?|commit(?:ted)?|secur(?:ed)?|receiv(?:ed)?|collect(?:ed)?|revenue|capital|cil|s106|actual|forecast|outturn|opening|closing|surplus|deficit)\b", re.I)
_NONMONEY_HDR_RE = re.compile(r"%|\b(?:number|no\.|count|qty|quantity|applications?|dwellings?|units?|homes?|households?|hectares?|population|percentage|percent|ratio|proportion|employees?|jobs?|fte|date|id|ref)\b", re.I)
_NUM_INT_RE = r"(?:\d+|\d{1,3}(?:,\d{3})+)"


@dataclass(frozen=True)
class TableCell:
    page_number: int | str
    table_id: str
    row_index: int
    col_index: int
    row_label: str
    col_header: str
    raw_cell_text: str
    bbox: tuple[float, ...] | None = None
    unit_scale: float | None = 1.0


def parse_cell_amount(raw_text: str, *, decimal_places: int | None = None) -> Decimal | None:
    cleaned = " ".join(str(raw_text or "").split())
    if cleaned.lower() == "nil":
        return Decimal(0)
    norm, negative = _DASH_MINUS_RE.sub("-", cleaned), False
    if norm.startswith("(") and norm.endswith(")"):
        negative, norm = True, norm[1:-1].strip()
    elif norm.startswith("-"):
        negative, norm = True, norm[1:].strip()
    stripped = re.sub(r"^(?:£|gbp)\s*", "", norm, count=1, flags=re.I)
    if not negative and stripped != norm and stripped.startswith("-"):
        negative, norm = True, stripped[1:].strip()
    else:
        norm = stripped
    pat = rf"{_NUM_INT_RE}\.\d{{{decimal_places},}}" if decimal_places is not None else rf"{_NUM_INT_RE}(?:\.\d{{1,2}})?"
    return ((-1 if negative else 1) * Decimal(norm.replace(",", ""))) if re.fullmatch(pat, norm) else None


def _resolve_unit_scale(hdr: str, raw: str, unit_context: str, global_ctx: str) -> float | None:
    context = global_ctx + " " + unit_context
    conflicting_units = _CURRENCY_RE.search(hdr) and not _THOUSANDS_RE.search(hdr) and _THOUSANDS_RE.search(context)
    if _NONMONEY_HDR_RE.search(hdr) or _MILLIONS_RE.search(hdr + " " + context) or conflicting_units:
        return None
    return 1000.0 if _THOUSANDS_RE.search(hdr) or _MONEY_HDR_RE.search(hdr) and _THOUSANDS_RE.search(context) else 1.0 if _CURRENCY_RE.search(hdr) or _MONEY_HDR_RE.search(hdr) and _CURRENCY_RE.search(context) or _CURRENCY_RE.search(raw) and not _THOUSANDS_RE.search(context) else None


def _grid_to_cells(rows: list[list[str]], page_number: int | str, table_id: str,
    bboxes: list[list[tuple[float, ...] | None]] | None = None, unit_context: str = "", global_unit_context: str = "") -> list[TableCell]:
    if not rows or any(len(r) != len(rows[0]) for r in rows[1:]) or any(r and r[0].strip() and not any(c.strip() for c in r[1:]) for r in rows[2:]):
        return []
    rows, boxes = list(rows), list(bboxes or [])
    headers = [" ".join(c.split()) for c in rows[0]]
    if len(rows) > 1 and rows[1] and rows[1][0].strip() and _norm_text(rows[1][0]) != _norm_text(headers[0]) and not any(c.strip() for c in rows[1][1:]):
        global_unit_context += " " + rows.pop(1)[0]
        if boxes and len(boxes) > 1:
            boxes.pop(1)
    elif len(rows) > 1 and not any(parse_cell_amount(c) is not None or parse_cell_amount(c, decimal_places=3) is not None or _DASH_MINUS_RE.sub("-", c).strip().casefold() in {"-", "n/a", "na", "none", "not reported"} for c in rows[1][1:]):
        return []
    cells: list[TableCell] = []
    for r_idx, row in enumerate(rows[1:], start=1):
        first = " ".join(row[0].split()) if row else ""
        if not first:
            return []
        for c_idx, raw in enumerate(row):
            hdr = headers[c_idx] if c_idx < len(headers) else f"col_{c_idx}"
            box = boxes[r_idx][c_idx] if boxes and r_idx < len(boxes) and c_idx < len(boxes[r_idx]) else None
            cells.append(TableCell(page_number, table_id, r_idx, c_idx, first, hdr, " ".join(raw.split()), box, _resolve_unit_scale(hdr, raw, unit_context, global_unit_context)))
    return cells


def _pdf_has_ambiguous_spans(bboxes: list[list[tuple[float, ...] | None]]) -> bool:
    if len(bboxes) < 2 or not bboxes[0] or any(b is None for b in bboxes[0]):
        return True
    headers = bboxes[0]
    return any(len(row) != len(headers) or any(b is not None and (h is None or abs(b[0] - h[0]) > 2 or abs(b[2] - h[2]) > 2) for i, b in enumerate(row) for h in [headers[i]]) or (p := [b for b in row if b is not None]) and any(abs(b[1] - p[0][1]) > 2 or abs(b[3] - p[0][3]) > 2 for b in p) for row in bboxes)


def extract_pdf_table_cells(file_path: Path, pages: list[int] | None = None) -> list[TableCell]:
    import pdfplumber
    out, target = [], set(pages) if pages is not None else None
    with pdfplumber.open(str(file_path)) as pdf:
        for idx, page in enumerate(pdf.pages):
            if target is not None and (idx + 1) not in target:
                continue
            for t_idx, tbl in enumerate(page.find_tables()):
                rows = [[str(c or "") for c in r] for r in (tbl.extract() or [])]
                boxes: list[list[tuple[float, ...] | None]] = [[tuple(float(v) for v in c) if c else None for c in r.cells] for r in tbl.rows]
                if len(rows) != len(boxes) or _pdf_has_ambiguous_spans(boxes):
                    continue
                out.extend(_grid_to_cells(rows, idx + 1, f"pdf_p{idx + 1}_t{t_idx + 1}", boxes, unit_context=(page.crop((0, max(0, tbl.bbox[1] - 40), page.width, tbl.bbox[1])).extract_text() or "") if tbl.bbox[1] > 0 else ""))
    return out


def extract_docx_table_cells(file_path: Path, pages: list[int] | None = None) -> list[TableCell]:
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table

    doc, out, page_number, previous_explicit_break = Document(str(file_path)), [], 1, False
    target_pages = set(pages) if pages is not None else None
    page_mapping_uncertain = False

    def advance_page_state(element: Any) -> bool:
        nonlocal page_number, previous_explicit_break, page_mapping_uncertain
        has_page_break = False
        for node in element.iter():
            if node.tag == qn("w:br") and node.get(qn("w:type")) == "page":
                page_number += 1
                previous_explicit_break, has_page_break = True, True
            elif node.tag == qn("w:lastRenderedPageBreak"):
                if not previous_explicit_break:
                    page_number += 1
                previous_explicit_break, has_page_break = False, True
            elif node.tag == qn("w:pageBreakBefore"):
                page_mapping_uncertain, has_page_break = True, True
            elif node.tag == qn("w:sectPr"):
                section_type = node.find(qn("w:type"))
                if section_type is None or section_type.get(qn("w:val"), "nextPage") != "continuous":
                    page_mapping_uncertain, has_page_break = True, True
            elif node.tag == qn("w:t") and node.text and node.text.strip():
                previous_explicit_break = False
        return has_page_break

    table_index = 0
    for block in doc.element.body:
        if block.tag == qn("w:p"):
            advance_page_state(block)
            continue
        if block.tag != qn("w:tbl"):
            continue
        table_index += 1
        table_page, has_page_break = page_number, advance_page_state(block)
        if has_page_break or page_mapping_uncertain:
            continue
        tbl = Table(block, doc)
        if any(c._tc.tcPr is not None and (c._tc.tcPr.gridSpan is not None or c._tc.tcPr.vMerge is not None) for r in tbl.rows for c in r.cells):
            continue
        if target_pages is not None and table_page not in target_pages:
            continue
        prev = tbl._tbl.getprevious()
        ctx = "".join(prev.itertext()).strip() if prev is not None and prev.tag.endswith("}p") else ""
        out.extend(_grid_to_cells([[c.text for c in r.cells] for r in tbl.rows], table_page, f"docx_t{table_index}", unit_context=ctx))
    return out


def extract_html_table_cells(html_text: str, page_number: int | str = "all") -> list[TableCell]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text, "html.parser")
    tables = soup.find_all("table")
    if page_number != "all":
        anchor = str(page_number).strip()
        if anchor in {"", "all", "html", "__had_anchors__"}:
            return []
        if anchor.startswith("id:"):
            matches = soup.find_all(id=anchor[3:])
        elif anchor.startswith("data-page:"):
            matches = soup.find_all(attrs={"data-page": anchor[10:]})
        else:
            matches = soup.find_all(id=anchor) + soup.find_all(attrs={"data-page": anchor})
        unique_matches = list({id(node): node for node in matches}.values())
        if not unique_matches:
            has_anchors = any(
                (node.get("id") and node.get("id") not in {"all", "html", "__had_anchors__"})
                or (node.get("data-page") and node.get("data-page") not in {"all", "html", "__had_anchors__"})
                for node in soup.find_all(True)
            )
            if not has_anchors and anchor == "1":
                pass
            else:
                return []
        elif len(unique_matches) != 1:
            return []
        else:
            node = unique_matches[0]
            if node.name == "table":
                selected_tables = [node]
            elif node.find_parent("table") is not None:
                return []
            else:
                selected_tables = node.find_all("table")
            if not selected_tables:
                return []
            tables = selected_tables

    out: list[TableCell] = []
    for t_idx, tbl in enumerate(tables):
        trs, header_rows, title_ctx = tbl.find_all("tr"), 0, tbl.caption.get_text(" ", strip=True) if tbl.caption else ""
        rows: list[list[str]] = []
        for idx, tr in enumerate(trs):
            cols = tr.find_all(["th", "td"], recursive=False)
            if not cols:
                continue
            spanned = any(c.get("colspan", "1") != "1" or c.get("rowspan", "1") != "1" for c in cols)
            if spanned and not rows and len(cols) == 1 and cols[0].get("colspan", "1") != "1" and cols[0].get("rowspan", "1") == "1":
                nxt: list[Any] = next((r.find_all(["th", "td"], recursive=False) for r in trs[idx + 1:] if r.find_all(["th", "td"], recursive=False)), [])
                if any(c.name == "th" for c in nxt):
                    title_ctx = " ".join(filter(None, (title_ctx, cols[0].get_text(" ", strip=True))))
                    continue
            if spanned or (any(c.name == "th" for c in cols) and (not rows or all(c.name == "th" for c in cols)) and (header_rows := header_rows + 1) > 1):
                rows = []
                break
            rows.append([c.get_text(" ", strip=True) for c in cols])
        prev = tbl.find_previous(["p", "h1", "h2", "h3"])
        out.extend(_grid_to_cells(rows, page_number, str(tbl.get("id") or f"html_t{t_idx + 1}"), unit_context=prev.get_text(" ", strip=True) if prev else "", global_unit_context=title_ctx))
    return out


def _norm_text(value: str) -> str:
    return " ".join(value.casefold().split())


def verify_cell_citation(amount_gbp: int | float, row_label: str, cells: list[TableCell], *,
    col_header: str | None = None, table_id: str | None = None, raw_cell_text: str | None = None,
    page_numbers: set[int | str] | None = None) -> tuple[bool, TableCell | None, str]:
    if not table_id or not col_header:
        return False, None, "table_id and col_header are required for cell verification"
    cands = [c for c in cells if c.table_id == table_id and _norm_text(c.col_header) == _norm_text(col_header) and _norm_text(c.row_label) == _norm_text(row_label) and (page_numbers is None or c.page_number in page_numbers)]
    if len(cands) != 1:
        return False, None, f"{'ambiguous duplicate' if cands else 'no'} cell for table_id={table_id!r}, col_header={col_header!r}, row_label={row_label!r}"
    cell = cands[0]
    if raw_cell_text is not None and _norm_text(cell.raw_cell_text) != _norm_text(raw_cell_text):
        return False, cell, f"raw_cell_text mismatch: expected {raw_cell_text!r}, got {cell.raw_cell_text!r}"
    parsed = parse_cell_amount(cell.raw_cell_text, decimal_places=3 if cell.unit_scale == 1000 else None)
    if parsed is None or cell.unit_scale is None:
        return False, None, f"no exact numeric cell matched row_label='{row_label}'"
    drift = abs(parsed * Decimal(str(cell.unit_scale)) - Decimal(str(amount_gbp)))
    return (True, cell, "matched") if drift == 0 else (False, cell, f"cell mismatch{' (> £1,000 drift)' if drift > 1000.0 else ''}: expected £{amount_gbp:,.2f}, got '{cell.raw_cell_text}' (drift £{drift:,.2f})")


def load_cells_for_document(file_path: Path, file_type: str, pages: list[int] | None = None) -> list[TableCell]:
    ft = file_type.lower()
    if ft == "pdf":
        return extract_pdf_table_cells(file_path, pages=pages)
    if ft == "docx":
        return extract_docx_table_cells(file_path, pages=pages)
    if ft == "html":
        return extract_html_table_cells(file_path.read_text(encoding="utf-8", errors="replace"))
    return []

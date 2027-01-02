"""Coordinate-aware table cell extraction and cell-level citation verification."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_DASH_MINUS_RE = re.compile(r"[\u2010-\u2012\u2212]")
_THOUSANDS_RE = re.compile(r"(?:£|gbp)\s*['’]?\s*0{3}(?:['’]?s)?\b|\bthousands?\b", re.IGNORECASE)
_MILLIONS_RE = re.compile(r"(?:£|gbp)\s*(?:m|mn|millions?)\b|\bmillions?\b", re.IGNORECASE)
_CURRENCY_RE = re.compile(r"£|\bgbp\b", re.IGNORECASE)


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


def parse_cell_amount(raw_text: str, *, decimal_places: int | None = None) -> float | None:
    cleaned = re.sub(r"\s+", " ", str(raw_text or "")).strip()
    if cleaned.lower() == "nil":
        return 0.0
    norm = _DASH_MINUS_RE.sub("-", cleaned).replace("\u00a3", "").strip()
    negative = False
    if norm.startswith("(") and norm.endswith(")"):
        negative, norm = True, norm[1:-1].strip()
    elif re.match(r"^-\s*\d", norm):
        negative, norm = True, norm[1:].strip()
    if re.fullmatch(r"\d[\d,.\s]*\s*(?:m|mn|million)", norm, re.IGNORECASE):
        return None
    num = norm
    if decimal_places is not None:
        num = num.replace(",", "").replace(" ", "")
        return (-1 if negative else 1) * float(num) if re.fullmatch(rf"\d+\.\d{{{decimal_places}}}", num) else None
    if "." in num and "," not in num:
        parts = num.split(".")
        if len(parts) > 2:
            num = "".join(parts[:-1]) + "." + parts[-1] if len(parts[-1]) == 2 else "".join(parts)
        elif len(parts[-1]) == 3:
            num = "".join(parts)
    num = num.replace(",", "").replace(" ", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", num):
        return None
    val = float(num)
    return -val if negative else val


def _grid_to_cells(
    rows: list[list[str]], page_number: int | str, table_id: str,
    bboxes: list[list[tuple[float, ...] | None]] | None = None,
    unit_context: str = "",
    global_unit_context: str = "",
) -> list[TableCell]:
    if not rows:
        return []
    headers = [re.sub(r"\s+", " ", c).strip() for c in rows[0]]
    if len(rows) > 1 and rows[1] and rows[1][0].strip() and _norm_text(rows[1][0]) != _norm_text(headers[0]) and not any(c.strip() for c in rows[1][1:]):
        global_unit_context += " " + rows[1][0]
        rows.pop(1)
    elif len(rows) > 1 and not any(parse_cell_amount(c) is not None or _DASH_MINUS_RE.sub("-", c).strip().casefold() in {"-", "n/a", "na", "none", "not reported"} for c in rows[1][1:]):
        return []
    context_scale = None if _MILLIONS_RE.search(unit_context + global_unit_context) or _THOUSANDS_RE.search(unit_context) or _CURRENCY_RE.search(unit_context) else 1000.0 if _THOUSANDS_RE.search(global_unit_context) else 1.0 if _CURRENCY_RE.search(global_unit_context) else None
    cells: list[TableCell] = []
    for r_idx, row in enumerate(rows[1:], start=1):
        first = re.sub(r"\s+", " ", row[0]).strip() if row else ""
        if not first:
            return []
        row_label = first
        for c_idx, raw in enumerate(row):
            hdr = headers[c_idx] if c_idx < len(headers) else f"col_{c_idx}"
            unit_scale = None if _MILLIONS_RE.search(hdr + unit_context + global_unit_context) else 1000.0 if _THOUSANDS_RE.search(hdr) else 1.0 if _CURRENCY_RE.search(hdr) else None if _THOUSANDS_RE.search(unit_context) or _CURRENCY_RE.search(unit_context) else context_scale if context_scale is not None else 1.0 if _CURRENCY_RE.search(raw) else None
            box = bboxes[r_idx][c_idx] if bboxes and r_idx < len(bboxes) and c_idx < len(bboxes[r_idx]) else None
            cells.append(TableCell(page_number, table_id, r_idx, c_idx, row_label, hdr, re.sub(r"\s+", " ", raw).strip(), box, unit_scale))
    return cells


def extract_pdf_table_cells(file_path: Path, pages: list[int] | None = None) -> list[TableCell]:
    import pdfplumber

    out: list[TableCell] = []
    target = set(pages) if pages is not None else None
    with pdfplumber.open(str(file_path)) as pdf:
        for idx, page in enumerate(pdf.pages):
            pno = idx + 1
            if target is not None and pno not in target:
                continue
            for t_idx, tbl in enumerate(page.find_tables()):
                rows = [[str(c or "") for c in r] for r in (tbl.extract() or [])]
                boxes: list[list[tuple[float, ...] | None]] = [[tuple(float(v) for v in c) if c else None for c in r.cells] for r in tbl.rows]
                out.extend(_grid_to_cells(rows, pno, f"pdf_p{pno}_t{t_idx + 1}", boxes, page.extract_text() or ""))
    return out


def extract_docx_table_cells(file_path: Path) -> list[TableCell]:
    from docx import Document

    doc = Document(str(file_path))
    return [
        c for t_idx, tbl in enumerate(doc.tables)
        if not any(cell._tc.tcPr.gridSpan is not None or cell._tc.tcPr.vMerge is not None for row in tbl.rows for cell in row.cells)
        for c in _grid_to_cells([[cell.text for cell in row.cells] for row in tbl.rows], "all", f"docx_t{t_idx + 1}", unit_context=" ".join(p.text for p in doc.paragraphs))
    ]


def extract_html_table_cells(html_text: str, page_number: int | str = "all") -> list[TableCell]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text, "html.parser")
    out: list[TableCell] = []
    for t_idx, tbl in enumerate(soup.find_all("table")):
        trs = tbl.find_all("tr")
        rows: list[list[str]] = []
        header_rows = 0
        title_context = ""
        for idx, tr in enumerate(trs):
            cols = tr.find_all(["th", "td"], recursive=False)
            if not cols:
                continue
            spanned = any(c.get("colspan", "1") != "1" or c.get("rowspan", "1") != "1" for c in cols)
            if spanned:
                next_cells: list[Any] = next((r.find_all(["th", "td"], recursive=False) for r in trs[idx + 1:] if r.find_all(["th", "td"], recursive=False)), [])
                if not rows and len(cols) == 1 and cols[0].get("colspan", "1") != "1" and cols[0].get("rowspan", "1") == "1" and any(c.name == "th" for c in next_cells):
                    title_context = cols[0].get_text(" ", strip=True)
                    continue
            if spanned or (any(c.name == "th" for c in cols) and (not rows or all(c.name == "th" for c in cols)) and (header_rows := header_rows + 1) > 1):
                rows = []
                break
            rows.append([c.get_text(" ", strip=True) for c in cols])
        prev = tbl.find_previous(["p", "h1", "h2", "h3"])
        context = prev.get_text(" ", strip=True) if prev else ""
        out.extend(_grid_to_cells(rows, page_number, str(tbl.get("id") or f"html_t{t_idx + 1}"), unit_context=context, global_unit_context=title_context))
    return out


def _norm_text(value: str) -> str:
    return " ".join(value.casefold().split())


def verify_cell_citation(
    amount_gbp: float, row_label: str, cells: list[TableCell],
    *, col_header: str | None = None, table_id: str | None = None, raw_cell_text: str | None = None,
) -> tuple[bool, TableCell | None, str]:
    if not table_id or not col_header:
        return False, None, "table_id and col_header are required for cell verification"
    cands = [c for c in cells if c.table_id == table_id and _norm_text(c.col_header) == _norm_text(col_header) and _norm_text(c.row_label) == _norm_text(row_label)]
    if len(cands) != 1:
        kind = "ambiguous duplicate" if cands else "no"
        return False, None, f"{kind} cell for table_id={table_id!r}, col_header={col_header!r}, row_label={row_label!r}"
    cell = cands[0]
    if raw_cell_text is not None and _norm_text(cell.raw_cell_text) != _norm_text(raw_cell_text):
        return False, cell, f"raw_cell_text mismatch: expected {raw_cell_text!r}, got {cell.raw_cell_text!r}"
    parsed = parse_cell_amount(cell.raw_cell_text, decimal_places=3 if cell.unit_scale == 1000 else None)
    if parsed is None or cell.unit_scale is None:
        return False, None, f"no exact numeric cell matched row_label='{row_label}'"
    drift = abs(parsed * cell.unit_scale - amount_gbp)
    if drift == 0:
        return True, cell, "matched"
    return False, cell, f"cell mismatch{' (> £1,000 drift)' if drift > 1000.0 else ''}: expected £{amount_gbp:,.2f}, got '{cell.raw_cell_text}' (drift £{drift:,.2f})"


def load_cells_for_document(file_path: Path, file_type: str, pages: list[int] | None = None) -> list[TableCell]:
    ft = file_type.lower()
    if ft == "pdf":
        return extract_pdf_table_cells(file_path, pages=pages)
    if ft == "docx":
        return extract_docx_table_cells(file_path) if pages is None else []
    if ft == "html":
        return extract_html_table_cells(file_path.read_text(encoding="utf-8", errors="replace"))
    return []

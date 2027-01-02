"""Coordinate-aware table cell extraction and cell-level citation verification."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

NIL_TOKENS = frozenset({"", "-", "\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2015", "\u2212", "nil", "none", "n/a"})
_DASH_MINUS_RE = re.compile(r"[\u2010-\u2012\u2212]")
_STOPWORDS = frozenset({"the", "and", "for", "from", "with", "that", "this", "which", "were", "was", "total"})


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


def parse_cell_amount(raw_text: str) -> float | None:
    """Parse a currency cell into float GBP (negatives, brackets, nil dashes, £Xm)."""
    cleaned = re.sub(r"\s+", " ", str(raw_text or "")).strip()
    if cleaned.lower() in NIL_TOKENS:
        return 0.0
    norm = _DASH_MINUS_RE.sub("-", cleaned).replace("\u00a3", "").strip()
    negative = False
    if norm.startswith("(") and norm.endswith(")"):
        negative, norm = True, norm[1:-1].strip()
    elif re.match(r"^-\s*\d", norm):
        negative, norm = True, norm[1:].strip()
    m_scaled = re.fullmatch(r"(\d[\d,.\s]*?)\s*(m|mn|million)", norm, re.IGNORECASE)
    mult = 1_000_000.0 if m_scaled else 1.0
    num = m_scaled.group(1).strip() if m_scaled else norm
    if num.count(".") > 1 and "," not in num:
        parts = num.split(".")
        num = "".join(parts[:-1]) + "." + parts[-1]
    num = num.replace(",", "").replace(" ", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", num):
        return None
    val = float(num) * mult
    return -val if negative else val


def _grid_to_cells(
    rows: list[list[str]], page_number: int | str, table_id: str,
    bboxes: list[list[tuple[float, ...] | None]] | None = None,
) -> list[TableCell]:
    if not rows:
        return []
    headers = [re.sub(r"\s+", " ", c).strip() for c in rows[0]]
    cells: list[TableCell] = []
    last_label = ""
    for r_idx, row in enumerate(rows[1:], start=1):
        first = re.sub(r"\s+", " ", row[0]).strip() if row else ""
        row_label = first or last_label
        if first:
            last_label = first
        for c_idx, raw in enumerate(row):
            hdr = headers[c_idx] if c_idx < len(headers) else f"col_{c_idx}"
            box = bboxes[r_idx][c_idx] if bboxes and r_idx < len(bboxes) and c_idx < len(bboxes[r_idx]) else None
            cells.append(TableCell(page_number, table_id, r_idx, c_idx, row_label, hdr, re.sub(r"\s+", " ", raw).strip(), box))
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
                out.extend(_grid_to_cells(rows, pno, f"pdf_p{pno}_t{t_idx + 1}", boxes))
    return out


def extract_docx_table_cells(file_path: Path) -> list[TableCell]:
    from docx import Document

    doc = Document(str(file_path))
    return [
        c for t_idx, tbl in enumerate(doc.tables)
        for c in _grid_to_cells([[cell.text for cell in row.cells] for row in tbl.rows], 1, f"docx_t{t_idx + 1}")
    ]


def extract_html_table_cells(html_text: str, page_number: int | str = "all") -> list[TableCell]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text, "html.parser")
    out: list[TableCell] = []
    for t_idx, tbl in enumerate(soup.find_all("table")):
        rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])] for tr in tbl.find_all("tr")]
        rows = [r for r in rows if r]
        out.extend(_grid_to_cells(rows, page_number, str(tbl.get("id") or f"html_t{t_idx + 1}")))
    return out


def _token_overlap(query: str, target: str) -> float:
    tokens = [t for t in re.findall(r"[a-z0-9]{3,}", query.lower()) if t not in _STOPWORDS]
    return sum(1 for t in tokens if t in target.lower()) / len(tokens) if tokens else 1.0


def verify_cell_citation(
    amount_gbp: float, row_label: str, cells: list[TableCell],
    *, col_header: str | None = None, table_id: str | None = None, tolerance: float = 1.0,
) -> tuple[bool, TableCell | None, str]:
    cands = [c for c in cells if (not table_id or c.table_id == table_id) and (not col_header or col_header.lower() in c.col_header.lower())]
    if not cands:
        return False, None, f"no cells matched table_id={table_id!r}, col_header={col_header!r}"
    best: tuple[float, TableCell] | None = None
    for cell in cands:
        if _token_overlap(row_label, cell.row_label) < 0.6:
            continue
        parsed = parse_cell_amount(cell.raw_cell_text)
        if parsed is None:
            continue
        drift = abs(parsed - amount_gbp)
        if drift <= tolerance:
            return True, cell, "matched"
        if best is None or drift < best[0]:
            best = (drift, cell)
    if best is None:
        return False, None, f"no numeric cell matched row_label='{row_label}'"
    drift, cell = best
    sev = " (> £1,000 drift)" if drift > 1000.0 else ""
    return False, cell, f"cell mismatch{sev}: expected £{amount_gbp:,.2f}, got '{cell.raw_cell_text}' (drift £{drift:,.2f})"


def load_cells_for_document(file_path: Path, file_type: str, pages: list[int] | None = None) -> list[TableCell]:
    ft = file_type.lower()
    if ft == "pdf":
        return extract_pdf_table_cells(file_path, pages=pages)
    if ft == "docx":
        return extract_docx_table_cells(file_path)
    if ft == "html":
        return extract_html_table_cells(file_path.read_text(encoding="utf-8", errors="replace"))
    return []


def cell_provenance_dict(cell: TableCell) -> dict[str, Any]:
    return {"page_number": cell.page_number, "table_id": cell.table_id, "row_label": cell.row_label, "col_header": cell.col_header, "raw_cell_text": cell.raw_cell_text}

"""Coordinate-aware table cell extraction and cell-level citation verification."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

_DASH_MINUS_RE = re.compile(r"[\u2010-\u2012\u2212]")
_THOUSANDS_RE = re.compile(r"(?:£|gbp)\s*(?:in\s*)?(?:k|['’]?\s*0{3}(?!\s*,\s*0{3})(?:['’]?s)?|thousands?)\b|(?:£|gbp)\s*1\s*,?\s*000(?!\s*,\s*000)(?:['’]?s)?\b|\bthousands?\s+of\s+(?:pounds?|gbp)(?!\w)|\b(?:all\s+)?(?:figures?|amounts?|values?)\s+in\s+thousands?\b", re.I)
_MILLIONS_RE = re.compile(r"(?:£|gbp)\s*(?:0{3}\s*,\s*0{3}|1\s*,\s*000\s*,\s*000)(?:['’]?s)?\b|(?:£|gbp)\s*(?:\d+(?:\.\d+)?\s*)?(?:m|mn|millions?)\b|\bmillions?\b", re.I)
_BILLIONS_RE = re.compile(r"(?:£|gbp)\s*(?:\d+(?:\.\d+)?\s*)?(?:b|bn|billions?)\b|\bbillions?\b", re.I)
_MIXED_UNIT_RE = re.compile(r"\b(?:except|excluding|unless|other\s+than|but)\b", re.I)
_UNIT_QUALIFIER_RE = re.compile(r"\b(?:mayoral|borough|cil|scil|ncil|mcil\d?|crossrail|elizabeth\s+line|tfl|s106|s278)\b", re.I)
_TABLE_PERIOD_RE = re.compile(r"\b(?:19|20)\d{2}(?:\s*[/\-–—]\s*(?:19|20)?\d{2})?\b|\b(?:cumulative|in[\s-]year|year[\s-]to[\s-]date|prior[\s-]year|previous[\s-]year|year\s+ended)\b", re.I)
_CURRENCY_RE = re.compile(r"£|\bgbp\b", re.I)
_MONEY_HDR_RE = re.compile(r"\b(?:amount|value|balance|spent|unspent|expenditure|income|fund(?:ing)?|grant|budget|cost|contribution|receipt|payment|allocat(?:ed|ion)|retain(?:ed)?|commit(?:ted)?|secur(?:ed)?|receiv(?:ed)?|collect(?:ed)?|revenue|capital|cil|s106|actual|forecast|outturn|opening|closing|surplus|deficit)\b", re.I)
_STREAM_COL_RE = re.compile(r"\b(?:funding\s+stream|funding\s+source|stream\s+of\s+funding)\b", re.I)
_NONMONEY_HDR_RE = re.compile(r"%|#|\b(?:number|counts?|qty|quantity|applications?|approvals?|agreements?|projects?|schemes?|dwellings?|units?|homes?|households?|hectares?|population|percentage|percent|ratio|proportion|employees?|jobs?|fte|date|id|ref)\b|\bno\b\.?\s*(?:of\b)?", re.I)
_NONMONEY_ROW_RE = re.compile(
    r"\b(?:number|counts?|qty|quantity|applications?|approvals?|agreements?|dwellings?|homes?|households?|"
    r"hectares?|population|percentage|percent|rate|ratio|proportion|employees?|jobs?|fte)\b|"
    r"\b(?:projects?|schemes?|units?)\s+(?:completed|delivered|approved|counted|funded|allocated)\b|"
    r"\b\d+\s+(?:projects?|schemes?|units?)\b|^\s*(?:projects?|schemes?|units?)\s*$|"
    r"\bno\b\.?\s*(?:of\b)?", re.I,
)
_PERCENT_ROW_RE = re.compile(r"\(\s*%\s*\)")
_POT_SPEND_HDR_RE = re.compile(r"\b(?:spent|spend|expenditure|payments?|paid)\b", re.I)
_POT_BALANCE_HDR_RE = re.compile(r"\b(?:remaining|unspent|balance|available)\b", re.I)
_POT_RECEIPT_HDR_RE = re.compile(r"\b(?:receipts?|received|income)\b", re.I)
_POT_SECURED_HDR_RE = re.compile(r"\bsecured\b", re.I)
_EXPECTED_MEASURE_RE = {
    "demand_notices": re.compile(r"\b(?:demand|notices?|issued|levied)\b", re.I),
    "receipts": re.compile(r"\b(?:receipts?|received|income)\b", re.I),
    "prior_unallocated": re.compile(
        r"\b(?:prior|previous)\b.{0,32}\b(?:unallocated|not\s+allocated)\b|"
        r"\b(?:unallocated|not\s+allocated)\b.{0,32}\b(?:prior|previous)\b", re.I,
    ),
    "expenditure": re.compile(r"\b(?:spent|spend|expenditure|payments?|paid)\b", re.I),
    "administration": re.compile(r"\b(?:admin(?:istration)?|administrative|administering)\b", re.I),
    "allocated_unspent": re.compile(r"\b(?:allocated?|allocation|unspent|not\s+spent)\b", re.I),
    "secured": re.compile(r"\b(?:secured|agreements?)\b", re.I),
    "retained": re.compile(r"\b(?:retained|retention)\b", re.I),
    "unspent_balance": re.compile(r"\b(?:unspent|balance|remaining|available)\b", re.I),
}
_POT_ALLOCATED_HDR_RE = re.compile(r"\b(?:allocated|allocation|committed|commitment)\b", re.I)
_POT_ALLOCATED_NOT_SPENT_RE = re.compile(r"\ballocated\s+not\s+spent\b", re.I)
_PERIOD_CURRENT_RE = re.compile(r"\b(?:in[\s-]year|during\s+\d{4}/\d{2}|this\s+year|year\s+ended)\b", re.I)
_PERIOD_CUMULATIVE_RE = re.compile(r"\b(?:cumulative|prior\s+year|previous\s+year|to\s+date|since\s+(?:inception|commencement|start))\b", re.I)
_NUM_INT_RE = r"(?:\d+|\d{1,3}(?:,\d{3})+)"
_UNIT_ROW_RE = re.compile(r"^\s*(?:(?:all\s+)?(?:amount|value|figure)s?\s+(?:(?:(?:in|shown\s+in|reported\s+in)\s+)?(?:£|gbp)\b|in\s+thousands?\b)|(?:amount|value|figure)s?\s*\(\s*(?:£|gbp)\b|(?:£|gbp)\b)", re.I)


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
    table_context: str = ""
    stream_context: str | None = None
    ambient_context: str = ""


def parse_cell_amount(
    raw_text: str, *, decimal_places: int | None = None, allow_any_decimal: bool = False,
    allow_unit_suffix: bool = False,
) -> Decimal | None:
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
    # The scale is resolved separately from the column header or table context.
    if allow_unit_suffix:
        norm = re.sub(r"\s*(?:mn|m|millions?)$", "", norm, flags=re.I)
    if allow_any_decimal:
        pat = rf"{_NUM_INT_RE}(?:\.\d+)?"
    else:
        pat = rf"{_NUM_INT_RE}\.\d{{{decimal_places},}}" if decimal_places is not None else rf"{_NUM_INT_RE}(?:\.\d{{1,2}})?"
    return ((-1 if negative else 1) * Decimal(norm.replace(",", ""))) if re.fullmatch(pat, norm) else None


def _resolve_unit_scale(hdr: str, raw: str, unit_context: str, global_ctx: str, conflict_context: str = "", row_label: str = "") -> float | None:
    context = global_ctx + " " + unit_context
    page_scale_conflict = _CURRENCY_RE.search(conflict_context) and _THOUSANDS_RE.search(conflict_context) and _CURRENCY_RE.search(raw) and not _THOUSANDS_RE.search(hdr + " " + context)
    header_scale_conflict = _CURRENCY_RE.search(hdr) and not _THOUSANDS_RE.search(hdr) and _THOUSANDS_RE.search(context + " " + conflict_context)
    header_millions_conflict = (
        _CURRENCY_RE.search(hdr) and not _MILLIONS_RE.search(hdr)
        and _MILLIONS_RE.search(context + " " + conflict_context)
    )
    mixed_unit_context = _MIXED_UNIT_RE.search(context + " " + conflict_context) and (_CURRENCY_RE.search(context + " " + conflict_context) or _THOUSANDS_RE.search(context + " " + conflict_context))
    conflicting_units = page_scale_conflict or header_scale_conflict or header_millions_conflict or mixed_unit_context
    explicit_millions = bool(_MILLIONS_RE.search(hdr))
    contextual_millions = bool(_MILLIONS_RE.search(context)) and not _CURRENCY_RE.search(hdr)
    raw_millions = bool(
        re.search(r"\s*(?:mn|m|millions?)\s*$", raw, re.I) and _MILLIONS_RE.search(raw)
    )
    unit_text = hdr + " " + context + " " + conflict_context
    mixed_magnitude = bool(_THOUSANDS_RE.search(unit_text) and _MILLIONS_RE.search(unit_text))
    if (_NONMONEY_HDR_RE.search(hdr) or _NONMONEY_ROW_RE.search(row_label) or _PERCENT_ROW_RE.search(row_label)
            or _BILLIONS_RE.search(unit_text) or conflicting_units or mixed_magnitude):
        return None
    if explicit_millions or contextual_millions or raw_millions:
        return 1_000_000.0 if _MONEY_HDR_RE.search(hdr) or _CURRENCY_RE.search(hdr) or _CURRENCY_RE.search(raw) else None
    if _THOUSANDS_RE.search(hdr) or _MONEY_HDR_RE.search(hdr) and _THOUSANDS_RE.search(context):
        return 1000.0
    if _CURRENCY_RE.search(hdr) or _MONEY_HDR_RE.search(hdr) and _CURRENCY_RE.search(context) or _CURRENCY_RE.search(raw) and not _THOUSANDS_RE.search(context):
        return 1.0
    return None


def _grid_to_cells(rows: list[list[str]], page_number: int | str, table_id: str,
    bboxes: list[list[tuple[float, ...] | None]] | None = None, unit_context: str = "", global_unit_context: str = "",
    conflict_unit_context: str = "", table_context: str = "", stream_context: str | None = None,
    ambient_context: str = "") -> list[TableCell]:
    if not rows or any(len(r) != len(rows[0]) for r in rows[1:]) or any(r and r[0].strip() and not any(c.strip() for c in r[1:]) for r in rows[2:]):
        return []
    rows, boxes = list(rows), list(bboxes or [])
    header_rows = [[" ".join(c.split()) for c in rows[0]]]
    section_labels: list[str] = []
    first_data_row = 1
    while first_data_row < len(rows):
        row = rows[first_data_row]
        has_data_value = any(
            parse_cell_amount(c, allow_unit_suffix=True) is not None
            or parse_cell_amount(c, decimal_places=3, allow_unit_suffix=True) is not None
            or _DASH_MINUS_RE.sub("-", c).strip().casefold() in {"-", "n/a", "na", "none", "not reported"}
            for c in row[1:]
        )
        if has_data_value:
            break
        if row[0].strip() and not any(c.strip() for c in row[1:]):
            section_text = " ".join(row[0].split())
            if _UNIT_ROW_RE.search(section_text) and not _UNIT_QUALIFIER_RE.search(section_text):
                global_unit_context += " " + section_text
            else:
                section_labels.append(section_text)
        else:
            header_rows.append([" ".join(c.split()) for c in row])
        first_data_row += 1
    if first_data_row >= len(rows):
        return []
    headers = []
    for col_idx in range(len(rows[0])):
        parts: list[str] = []
        for header_row in header_rows:
            value = header_row[col_idx]
            if value and _norm_text(value) not in {_norm_text(p) for p in parts}:
                parts.append(value)
        headers.append(" ".join(parts))
    stream_columns = [index for index, header in enumerate(headers) if _STREAM_COL_RE.search(header)]
    rows = rows[first_data_row:]
    boxes = boxes[first_data_row:] if boxes else []
    section_label = " ".join(section_labels)
    table_context = " ".join(filter(None, (table_context, section_label)))
    stream_context = " ".join(filter(None, (stream_context if stream_context is not None else table_context, section_label)))
    cells: list[TableCell] = []
    for r_idx, row in enumerate(rows, start=1):
        first = " ".join(row[0].split()) if row else ""
        if not first:
            return []
        row_stream_context = " ".join(
            " ".join(row[index].split()) for index in stream_columns if index < len(row) and row[index].strip()
        )
        cell_stream_context = " ".join(filter(None, (stream_context, row_stream_context)))
        for c_idx, raw in enumerate(row):
            hdr = headers[c_idx] if c_idx < len(headers) else f"col_{c_idx}"
            cell_context = table_context
            row_label = first
            box_idx = r_idx - 1
            box = boxes[box_idx][c_idx] if boxes and box_idx < len(boxes) and c_idx < len(boxes[box_idx]) else None
            cells.append(TableCell(
                page_number, table_id, r_idx, c_idx, row_label, hdr, " ".join(raw.split()), box,
                _resolve_unit_scale(hdr, raw, unit_context, global_unit_context, conflict_unit_context, row_label),
                cell_context, cell_stream_context, ambient_context,
            ))
    return cells


def _pdf_has_ambiguous_spans(bboxes: list[list[tuple[float, ...] | None]]) -> bool:
    if len(bboxes) < 2 or not bboxes[0] or any(b is None for b in bboxes[0]):
        return True
    headers = bboxes[0]
    return any(len(row) != len(headers) or any(b is not None and (h is None or abs(b[0] - h[0]) > 2 or abs(b[2] - h[2]) > 2) for i, b in enumerate(row) for h in [headers[i]]) or (p := [b for b in row if b is not None]) and any(abs(b[1] - p[0][1]) > 2 or abs(b[3] - p[0][3]) > 2 for b in p) for row in bboxes)


def _pdf_table_context(page: Any, bbox: tuple[float, ...], other_bboxes: list[tuple[float, ...]] | None = None) -> str:
    if len(bbox) != 4:
        return ""
    x0, table_top, x1, _ = bbox
    context_top = table_top - 180.0
    for other in other_bboxes or []:
        if len(other) == 4 and other[3] <= table_top and min(x1, other[2]) - max(x0, other[0]) > 0:
            context_top = max(context_top, other[3])
    lines: list[dict[str, Any]] = []
    for word in sorted(page.extract_words(), key=lambda item: (float(item["top"]), float(item["x0"]))):
        top, bottom = float(word["top"]), float(word["bottom"])
        if bottom > table_top:
            continue
        line = next((candidate for candidate in reversed(lines) if abs(candidate["top"] - top) <= 2.0), None)
        if line is None:
            line = {"top": top, "bottom": bottom, "x0": float(word["x0"]), "x1": float(word["x1"]), "words": []}
            lines.append(line)
        line["bottom"] = max(line["bottom"], bottom)
        line["x0"] = min(line["x0"], float(word["x0"]))
        line["x1"] = max(line["x1"], float(word["x1"]))
        line["words"].append(word)
    nearby: list[tuple[float, dict[str, Any]]] = []
    for line in lines:
        gap = table_top - line["bottom"]
        overlap = min(x1, line["x1"]) - max(x0, line["x0"])
        if gap >= 0 and gap <= 180.0 and line["top"] >= context_top and overlap > 0:
            nearby.append((gap, line))
    if not nearby:
        return ""
    return " ".join(
        " ".join(str(word["text"]) for word in sorted(line["words"], key=lambda item: float(item["x0"])))
        for _, line in sorted(nearby, key=lambda item: item[1]["top"])
    )


def extract_pdf_table_cells(file_path: Path, pages: list[int] | None = None) -> list[TableCell]:
    import pdfplumber
    out, target = [], set(pages) if pages is not None else None
    with pdfplumber.open(str(file_path)) as pdf:
        for idx, page in enumerate(pdf.pages):
            if target is not None and (idx + 1) not in target:
                continue
            page_tables = page.find_tables()
            table_bboxes = [tuple(float(v) for v in table.bbox) for table in page_tables]
            for t_idx, tbl in enumerate(page_tables):
                rows = [[str(c or "") for c in r] for r in (tbl.extract() or [])]
                boxes: list[list[tuple[float, ...] | None]] = [[tuple(float(v) for v in c) if c else None for c in r.cells] for r in tbl.rows]
                if len(rows) != len(boxes) or _pdf_has_ambiguous_spans(boxes):
                    continue
                table_context = _pdf_table_context(
                    page, table_bboxes[t_idx], [bbox for other_idx, bbox in enumerate(table_bboxes) if other_idx != t_idx]
                )
                out.extend(
                    _grid_to_cells(
                        rows, idx + 1, f"pdf_p{idx + 1}_t{t_idx + 1}", boxes,
                        unit_context=table_context,
                        conflict_unit_context=table_context,
                        table_context=table_context,
                    )
                )
    return out


def extract_docx_table_cells(file_path: Path, pages: list[int] | None = None) -> list[TableCell]:
    """Fail closed because OOXML page breaks do not prove rendered pagination.

    Tables can flow or split across pages without break markers. A rendered PDF
    source is required for page-bound DOCX cell verification.
    """
    del file_path, pages
    return []


def extract_html_table_cells(html_text: str, page_number: int | str = "all") -> list[TableCell]:
    from bs4 import BeautifulSoup, NavigableString, Tag

    soup = BeautifulSoup(html_text, "html.parser")
    tables = soup.find_all("table")
    nested_table_ids = {id(inner) for outer in tables for inner in outer.find_all("table")}
    tables = [tbl for tbl in tables if id(tbl) not in nested_table_ids and tbl.find("table") is None]
    allow_adjacent_context = page_number == "all"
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
                allow_adjacent_context = True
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
                allow_adjacent_context = True
            if not selected_tables:
                return []
            tables = [tbl for tbl in selected_tables if id(tbl) not in nested_table_ids and tbl.find("table") is None]
            if not tables:
                return []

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
        context_parts: list[str] = []
        heading_parts: list[str] = []
        paragraph_parts: list[str] = []
        context_node: Tag = tbl
        depth = 0
        heading_level: int | None = None
        paragraph_context_count = 0

        def add_context_element(
            element: Tag,
            context: list[str],
            headings: list[str],
            paragraphs: list[str],
            current_heading_level: int | None,
            paragraph_count: int,
        ) -> tuple[bool, int | None, int]:
            if element.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                element_heading_level = int(element.name[1])
                if current_heading_level is not None and element_heading_level >= current_heading_level:
                    return False, current_heading_level, paragraph_count
                heading = element.get_text(" ", strip=True)
                context.append(heading)
                headings.append(heading)
                return True, element_heading_level, paragraph_count
            if element.name == "p" and paragraph_count < 4:
                paragraph = element.get_text(" ", strip=True)
                context.append(paragraph)
                paragraphs.append(paragraph)
                paragraph_count += 1
            return True, current_heading_level, paragraph_count

        while context_node.parent is not None and depth < 32:
            if depth > 0 and context_node.parent.name in {"body", "html", "[document]"}:
                break
            depth += 1
            prev = context_node.previous_sibling
            while isinstance(prev, NavigableString) and not str(prev).strip():
                prev = prev.previous_sibling
            if prev is None:
                if context_node.parent.name in {"body", "html", "[document]"}:
                    break
                context_node = context_node.parent
                continue
            if not isinstance(prev, Tag):
                break
            if prev.name in {"p", "h1", "h2", "h3", "h4", "h5", "h6"}:
                keep_context, heading_level, paragraph_context_count = add_context_element(
                    prev, context_parts, heading_parts, paragraph_parts, heading_level, paragraph_context_count,
                )
                if not keep_context:
                    break
            elif prev.name in {"div", "section", "article", "main", "aside", "header", "footer"}:
                nested_context = prev.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"])
                stop_at_heading_boundary = False
                for element in reversed(nested_context):
                    if element.find_parent("table") is not None:
                        continue
                    keep_context, heading_level, paragraph_context_count = add_context_element(
                        element, context_parts, heading_parts, paragraph_parts, heading_level, paragraph_context_count,
                    )
                    if not keep_context:
                        stop_at_heading_boundary = True
                        break
                if stop_at_heading_boundary:
                    break
            else:
                break
            context_node = prev
        adjacent_context = " ".join(reversed(context_parts))
        unit_context = adjacent_context if allow_adjacent_context else ""
        conflict_context = adjacent_context if not allow_adjacent_context else ""
        table_context = " ".join(filter(None, (title_ctx, adjacent_context)))
        stream_context = " ".join(filter(None, (title_ctx, " ".join(reversed(heading_parts)))))
        ambient_context = " ".join(reversed(paragraph_parts))
        out.extend(_grid_to_cells(
            rows, page_number, str(tbl.get("id") or f"html_t{t_idx + 1}"),
            unit_context=unit_context, global_unit_context=title_ctx,
            conflict_unit_context=conflict_context, table_context=table_context,
            stream_context=stream_context, ambient_context=ambient_context,
        ))
    return out


def _norm_text(value: str) -> str:
    return " ".join(value.casefold().split())


def _column_semantic_conflict(
    col_header: str, *, status: str | None, source_table_type: str | None, reporting_basis: str | None,
    table_context: str = "", row_label: str = "", expected_funding_stream: str | None = None,
    expected_reporting_year: str | None = None, expected_measure: str | None = None,
    stream_context: str = "", ambient_context: str = "",
) -> str:
    semantic_context = f"{col_header} {table_context} {row_label}"
    spent = bool(_POT_SPEND_HDR_RE.search(semantic_context))
    balance = bool(_POT_BALANCE_HDR_RE.search(semantic_context))
    receipt = bool(_POT_RECEIPT_HDR_RE.search(semantic_context))
    secured = bool(_POT_SECURED_HDR_RE.search(semantic_context))
    allocated = bool(_POT_ALLOCATED_HDR_RE.search(semantic_context))
    allocated_not_spent = bool(_POT_ALLOCATED_NOT_SPENT_RE.search(semantic_context))
    status_key = (status or "").casefold()
    source_key = (source_table_type or "").casefold()
    basis_key = (reporting_basis or "").casefold()
    row_has_year = bool(re.search(r"\b(?:19|20)\d{2}(?:\s*[/\-–—]\s*(?:19|20)?\d{2})?\b", row_label))
    row_has_yearly_measure = bool(re.search(
        r"\b(?:receipts?|received|income|spent|spend|expenditure|balance|unspent|allocated|allocation|retained|secured)\b",
        row_label, re.I,
    ))
    row_has_period_context = (
        bool(_PERIOD_CURRENT_RE.search(row_label) or _PERIOD_CUMULATIVE_RE.search(row_label))
        or bool(re.match(r"\s*(?:19|20)\d{2}(?:\s*[/\-–—]\s*(?:19|20)?\d{2})?\b", row_label))
        or (row_has_year and row_has_yearly_measure and not re.search(r"\bfunded\s+in\s+(?:19|20)\d{2}\b", row_label, re.I))
    )
    period_context = " ".join(filter(None, (col_header, table_context, row_label if row_has_period_context else "")))

    conflict = (
        status_key in {"unallocated", "allocated_unspent"}
        and spent
        and not (status_key == "allocated_unspent" and allocated_not_spent)
    ) or (status_key == "unallocated" and (allocated or allocated_not_spent))
    conflict = conflict or (status_key in {"unallocated", "allocated_unspent"} and secured)
    conflict = conflict or (status_key == "spent_in_year" and (balance or secured or receipt))
    conflict = conflict or (status_key == "secured_not_received" and (spent or balance or receipt))
    conflict = conflict or (source_key == "remaining_balance" and (spent or receipt or secured) and not allocated_not_spent)
    conflict = conflict or (source_key == "in_year_spend" and (balance or receipt or secured))
    conflict = conflict or (source_key == "in_year_receipts" and (spent or balance or secured))
    conflict = conflict or (source_key == "secured_agreement" and (spent or balance or receipt))
    conflict = conflict or (basis_key == "in_year" and bool(_PERIOD_CUMULATIVE_RE.search(period_context)))
    conflict = conflict or (basis_key == "cumulative" and bool(_PERIOD_CURRENT_RE.search(period_context)))
    stream_key = (expected_funding_stream or "").casefold().replace("_", " ")
    header_has_source = bool(re.search(
        r"\b(?:mayoral(?:\s+cil)?|mcil\d?|crossrail|elizabeth\s+line|s\s*106|borough(?:\s+cil)?|"
        r"neighbourhood\s+cil|ncil|s\s*278|tfl(?:\s+(?:cil|levy))?)\b", col_header, re.I,
    ))
    table_markers = (
        bool(re.search(r"\b(?:mayoral(?:\s+cil)?|mcil\d?|crossrail|elizabeth\s+line)\b", stream_context, re.I)),
        bool(re.search(r"\bs\s*106\b", stream_context, re.I)),
        bool(re.search(r"\bborough\s+cil\b", stream_context, re.I)),
        bool(re.search(r"\b(?:neighbourhood|ncil)\s+cil\b|\bncil\b", stream_context, re.I)),
        bool(re.search(r"\bs\s*278\b", stream_context, re.I)),
        bool(re.search(r"\btfl(?:\s+(?:cil|levy|pass[\s-]?through|remittance))?\b", stream_context, re.I)),
    )
    table_marker_count = sum(table_markers)
    qualifier_context = f"{col_header} {stream_context}" if not header_has_source or table_marker_count == 1 else col_header
    row_qualifier_context = f"{qualifier_context} {row_label}"
    has_mayoral = bool(re.search(r"\b(?:mayoral(?:\s+cil)?|mcil\d?|crossrail|elizabeth\s+line)\b", row_qualifier_context, re.I))
    has_s106 = bool(re.search(r"\bs\s*106\b", row_qualifier_context, re.I))
    has_borough_cil = bool(re.search(r"\bborough\s+cil\b", row_qualifier_context, re.I))
    has_ncil = bool(re.search(r"\b(?:neighbourhood|ncil)\s+cil\b|\bncil\b", row_qualifier_context, re.I))
    has_s278 = bool(re.search(r"\bs\s*278\b", row_qualifier_context, re.I))
    has_tfl_label = bool(re.search(r"\btfl\b", row_label, re.I))
    has_tfl = bool(
        re.search(r"\btfl(?:\s+(?:cil|levy|pass[\s-]?through|remittance))?\b", qualifier_context, re.I)
        or re.search(r"\btfl\s+(?:cil|levy|pass[\s-]?through|remittance)\b", row_label, re.I)
    )
    stream_conflict = (
        (stream_key == "s106" and (has_mayoral or has_borough_cil or has_ncil or has_s278 or has_tfl or (has_tfl_label and not has_s106)))
        or (stream_key == "borough cil" and (has_mayoral or has_ncil or has_s106 or has_s278 or has_tfl or (has_tfl_label and not has_borough_cil)))
        or (stream_key == "neighbourhood cil" and (has_mayoral or has_borough_cil or has_s106 or has_s278 or has_tfl or (has_tfl_label and not has_ncil)))
        or (stream_key == "s278" and (has_mayoral or has_borough_cil or has_ncil or has_s106 or has_tfl or (has_tfl_label and not has_s278)))
        or (stream_key == "mayoral cil" and (not has_mayoral or has_borough_cil or has_ncil or has_s106 or has_s278 or has_tfl or (has_tfl_label and not has_mayoral)))
    )
    ambient_stream_markers = (
        bool(re.search(r"\b(?:mayoral(?:\s+cil)?|mcil\d?|crossrail|elizabeth\s+line)\b", ambient_context, re.I)),
        bool(re.search(r"\bs\s*106\b", ambient_context, re.I)),
        bool(re.search(r"\bborough\s+cil\b", ambient_context, re.I)),
        bool(re.search(r"\b(?:neighbourhood|ncil)\s+cil\b|\bncil\b", ambient_context, re.I)),
        bool(re.search(r"\bs\s*278\b", ambient_context, re.I)),
        bool(re.search(r"\btfl(?:\s+(?:cil|levy|pass[\s-]?through|remittance))?\b", ambient_context, re.I)),
    )
    expected_stream_marker = {
        "mayoral cil": has_mayoral,
        "s106": has_s106,
        "borough cil": has_borough_cil,
        "neighbourhood cil": has_ncil,
        "s278": has_s278,
        "tfl": has_tfl or has_tfl_label,
    }.get(stream_key)
    ambient_context_conflict = bool(stream_key and any(ambient_stream_markers)) and (
        expected_stream_marker is None
        or not expected_stream_marker
        or any(marker and not expected for marker, expected in zip(ambient_stream_markers, (
            stream_key == "mayoral cil", stream_key == "s106", stream_key == "borough cil",
            stream_key == "neighbourhood cil", stream_key == "s278", stream_key == "tfl",
        ), strict=True))
    )
    stream_conflict = stream_conflict or ambient_context_conflict
    conflict = conflict or stream_conflict
    if expected_measure:
        expected_measure_pattern = _EXPECTED_MEASURE_RE.get(expected_measure)
        if expected_measure_pattern is None:
            conflict = True
        else:
            measure_context = f"{col_header} {stream_context} {row_label}"
            header_has_expected_measure = bool(expected_measure_pattern.search(col_header))
            header_has_other_measure = any(
                key != expected_measure and pattern.search(col_header)
                for key, pattern in _EXPECTED_MEASURE_RE.items()
            )
            conflict = conflict or not bool(expected_measure_pattern.search(measure_context))
            conflict = conflict or (header_has_other_measure and not header_has_expected_measure)
    if expected_reporting_year:
        expected_year = re.fullmatch(r"\s*((?:19|20)\d{2})(?:\s*[/\-–—]\s*((?:19|20)?\d{2}))?\s*", expected_reporting_year)
        if expected_year:
            expected_start = int(expected_year.group(1))
            expected_end_text = expected_year.group(2)
            expected_end = int(expected_end_text if len(expected_end_text or "") == 4 else f"{expected_start // 100}{expected_end_text}") if expected_end_text else expected_start
            year_conflict = False
            for match in re.finditer(r"\b((?:19|20)\d{2})(?:\s*[/\-–—]\s*((?:19|20)?\d{2}))?\b", period_context):
                start_text, end_text = match.groups()
                start_year = int(start_text)
                if end_text:
                    end_year = int(end_text if len(end_text) == 4 else f"{start_year // 100}{end_text}")
                    year_conflict = year_conflict or (start_year != expected_start or end_year != expected_end)
                else:
                    year_conflict = year_conflict or start_year not in {expected_start, expected_end}
            ended_year = re.search(r"\byear\s+ended\b[^\d]{0,24}((?:19|20)\d{2})\b", period_context, re.I)
            if ended_year and int(ended_year.group(1)) != expected_end:
                year_conflict = True
            conflict = conflict or year_conflict
    if not conflict:
        return ""
    details = ", ".join(
        value for value in (
            f"status={status!r}" if status else "",
            f"source_table_type={source_table_type!r}" if source_table_type else "",
            f"reporting_basis={reporting_basis!r}" if reporting_basis else "",
            f"expected_funding_stream={expected_funding_stream!r}" if expected_funding_stream else "",
            f"expected_reporting_year={expected_reporting_year!r}" if expected_reporting_year else "",
            f"expected_measure={expected_measure!r}" if expected_measure else "",
        ) if value
    )
    return f"column header {col_header!r} conflicts with reported {details}"


def verify_cell_citation(amount_gbp: int | float, row_label: str, cells: list[TableCell], *,
    col_header: str | None = None, table_id: str | None = None, raw_cell_text: str | None = None,
    page_numbers: set[int | str] | None = None, status: str | None = None,
    source_table_type: str | None = None, reporting_basis: str | None = None,
    expected_funding_stream: str | None = None, expected_reporting_year: str | None = None,
    expected_measure: str | None = None) -> tuple[bool, TableCell | None, str]:
    if not table_id or not col_header:
        return False, None, "table_id and col_header are required for cell verification"
    if conflict := _column_semantic_conflict(
        col_header, status=status, source_table_type=source_table_type, reporting_basis=reporting_basis,
    ):
        return False, None, conflict
    cands = [c for c in cells if c.table_id == table_id and _norm_text(c.col_header) == _norm_text(col_header) and _norm_text(c.row_label) == _norm_text(row_label) and (page_numbers is None or c.page_number in page_numbers)]
    if len(cands) != 1:
        return False, None, f"{'ambiguous duplicate' if cands else 'no'} cell for table_id={table_id!r}, col_header={col_header!r}, row_label={row_label!r}"
    cell = cands[0]
    if conflict := _column_semantic_conflict(
        col_header, status=status, source_table_type=source_table_type, reporting_basis=reporting_basis,
        table_context=cell.table_context, row_label=cell.row_label,
        expected_funding_stream=expected_funding_stream, expected_reporting_year=expected_reporting_year,
        expected_measure=expected_measure,
        stream_context=cell.stream_context if cell.stream_context is not None else cell.table_context,
        ambient_context=cell.ambient_context,
    ):
        return False, cell, conflict
    if raw_cell_text is not None and _norm_text(cell.raw_cell_text) != _norm_text(raw_cell_text):
        return False, cell, f"raw_cell_text mismatch: expected {raw_cell_text!r}, got {cell.raw_cell_text!r}"
    parsed = parse_cell_amount(
        cell.raw_cell_text,
        allow_any_decimal=cell.unit_scale == 1000,
        allow_unit_suffix=cell.unit_scale == 1_000_000,
    )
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

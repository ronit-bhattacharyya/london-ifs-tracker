"""Regression tests for Layer 4/6 table cell extraction & citation verification."""
from __future__ import annotations

from pathlib import Path

from docx import Document
from scripts.extraction import table_cells


def test_parse_cell_amount_variants() -> None:
    cases = (("£1,234.56", 1234.56), ("- 1,234.56", -1234.56), ("\u2212 500.00", -500.0), ("(£1,234.56)", -1234.56), ("935.598.96", 935598.96), ("1.234", 1234.0), ("1.234.567", 1_234_567.0))
    assert all(table_cells.parse_cell_amount(raw) == amount for raw, amount in cases)
    assert table_cells.parse_cell_amount("nil") == 0.0
    assert all(table_cells.parse_cell_amount(raw) is None for raw in ("", "none", "N/A", "n/a text", "-", "\u2013", "\u2014", "£2.99m"))


def test_html_and_multipage_cells() -> None:
    html = "<table id='t1'><tr><th>Scheme</th><th>Retained</th></tr><tr><td>Alperton</td><td>£2.99m</td></tr><tr><td></td><td>(£50,000)</td></tr></table>"
    cells = table_cells.extract_html_table_cells(html, page_number="s1")
    assert not table_cells.verify_cell_citation(2_990_000.0, "Alperton", cells, col_header="Retained", table_id="t1")[0]
    assert not any(c.raw_cell_text == "(£50,000)" for c in cells)
    assert not table_cells.extract_html_table_cells("<table><tr><th colspan='2'>Balance</th></tr><tr><td>Cycle</td><td>£1</td></tr></table>")
    mp = [table_cells.TableCell(12, "p12_t1", 1, 1, "Old Kent Road", "Unspent", "£250,000"), table_cells.TableCell(13, "p13_t1", 1, 1, "Old Kent Road", "Unspent", "£75,000")]
    ok2, hit2, _ = table_cells.verify_cell_citation(75000.0, "Old Kent Road", mp, col_header="Unspent", table_id="p13_t1")
    assert ok2 and hit2 is not None and hit2.page_number == 13
    assert not table_cells.verify_cell_citation(75000.0, "Old Kent Road", mp, col_header="Unspent")[0]
    assert not table_cells.verify_cell_citation(75000.0, "Old Kent Road", mp, col_header="Spent", table_id="p13_t1")[0]
    assert not table_cells.verify_cell_citation(75000.0, "total", mp, col_header="Unspent", table_id="p13_t1")[0]
    assert not table_cells.verify_cell_citation(75001.0, "Old Kent Road", mp, col_header="Unspent", table_id="p13_t1")[0]
    assert not table_cells.verify_cell_citation(0.0, "Unknown", [table_cells.TableCell(1, "t", 1, 1, "Unknown", "Balance", raw) for raw in ("N/A", "-")], col_header="Balance", table_id="t")[0]


def test_units_ambiguous_headers_and_merged_titles() -> None:
    html = "<p>All values are £000s</p><table id='scaled'><tr><th>Project</th><th>Unspent (£000s)</th></tr><tr><td>Cycleway</td><td>250</td></tr></table>"
    cells = table_cells.extract_html_table_cells(html)
    assert table_cells.verify_cell_citation(250000, "Cycleway", cells, col_header="Unspent (£000s)", table_id="scaled")[0]
    assert not table_cells.verify_cell_citation(250, "Cycleway", cells, col_header="Unspent (£000s)", table_id="scaled")[0]
    contextual = table_cells.extract_html_table_cells(html.replace("Unspent (£000s)", "Unspent"))
    assert not table_cells.verify_cell_citation(250000, "Cycleway", contextual, col_header="Unspent", table_id="scaled")[0]
    ambiguous = table_cells.extract_html_table_cells("<table><tr><th>Project</th><th>Balance</th></tr><tr><th></th><th>Unspent</th></tr><tr><td>Cycleway</td><td>250</td></tr></table>")
    assert not ambiguous
    merged = table_cells.extract_html_table_cells("<table id='title'><tr><th colspan='2'>Cycle Fund</th></tr><tr><th>Project</th><th>Unspent</th></tr><tr><td>Cycleway</td><td>£250</td></tr></table>")
    assert table_cells.verify_cell_citation(250, "Cycleway", merged, col_header="Unspent", table_id="title")[0]
    assert not table_cells.extract_html_table_cells("<table><tr><th colspan='2'>Project / Unspent</th></tr><tr><td>Cycleway</td><td>£250</td></tr></table>")
    assert not table_cells.extract_html_table_cells("<table><tr><th>Project</th><th>Balance</th><th>Balance</th></tr><tr><td>Cycleway</td><td>£250</td><td>£250</td></tr></table>")


def test_docx_table_and_drift(tmp_path: Path) -> None:
    p = tmp_path / "ifs.docx"
    doc = Document()
    tbl = doc.add_table(rows=2, cols=3)
    for i, h in enumerate(["Row", "Retained Balance", "In-Year Receipts"]):
        tbl.cell(0, i).text = h
    for i, v in enumerate(["Strategic CIL Cycling", "£125,000.00", "£40,000.00"]):
        tbl.cell(1, i).text = v
    doc.save(str(p))
    cells = table_cells.extract_docx_table_cells(p)
    assert cells[0].page_number == "all" and not table_cells.load_cells_for_document(p, "docx", [1])
    assert table_cells.verify_cell_citation(125000.0, "Strategic CIL Cycling", cells, col_header="Retained Balance", table_id="docx_t1")[0]
    assert not table_cells.verify_cell_citation(125001.0, "Strategic CIL Cycling", cells, col_header="Retained Balance", table_id="docx_t1")[0]



from pathlib import Path

from docx import Document
from scripts.extraction import table_cells


def test_cell_parsing_and_html_verification() -> None:
    cases = (("£1,234.56", 1234.56), ("- 1,234.56", -1234.56), ("− 500.00", -500), ("(£1,234.56)", -1234.56), ("935.598.96", 935598.96), ("1.234", 1234), ("1.234.567", 1234567))
    assert all(table_cells.parse_cell_amount(raw) == value for raw, value in cases) and table_cells.parse_cell_amount("nil") == 0
    assert all(table_cells.parse_cell_amount(v) is None for v in ("", "none", "N/A", "n/a text", "-", "–", "—", "£2.99m"))
    html = "<table id='t1'><tr><th>Scheme</th><th>Retained</th></tr><tr><td>Alperton</td><td>£2.99m</td></tr><tr><td></td><td>£50,000</td></tr></table>"
    cells = table_cells.extract_html_table_cells(html, "s1")
    assert not table_cells.verify_cell_citation(2990000, "Alperton", cells, col_header="Retained", table_id="t1")[0] and not any(c.raw_cell_text == "£50,000" for c in cells)
    mp = [table_cells.TableCell(p, f"p{p}_t1", 1, 1, "Old Kent Road", "Unspent", v) for p, v in ((12, "£250,000"), (13, "£75,000"))]
    assert table_cells.verify_cell_citation(75000, "Old Kent Road", mp, col_header="Unspent", table_id="p13_t1")[0]
    assert all(not table_cells.verify_cell_citation(a, r, mp, col_header=h, table_id=t)[0] for a, r, h, t in ((75000, "total", "Unspent", "p13_t1"), (75001, "Old Kent Road", "Unspent", "p13_t1"), (75000, "Old Kent Road", "Spent", "p13_t1"), (75000, "Old Kent Road", "Unspent", None)))
    scaled = "<p>All values are £000s</p><table id='scaled'><tr><th>Project</th><th>Unspent (£000s)</th></tr><tr><td>Cycleway</td><td>250</td></tr></table>"
    cells = table_cells.extract_html_table_cells(scaled)
    assert table_cells.verify_cell_citation(250000, "Cycleway", cells, col_header="Unspent (£000s)", table_id="scaled")[0] and not table_cells.verify_cell_citation(250, "Cycleway", cells, col_header="Unspent (£000s)", table_id="scaled")[0]
    assert not table_cells.verify_cell_citation(250000, "Cycleway", table_cells.extract_html_table_cells(scaled.replace(" (£000s)", "")), col_header="Unspent", table_id="scaled")[0]
    for bad in ("<tr><th></th><th>Unspent</th></tr>", "<tr><th colspan='2'>Project / Unspent</th></tr>", "<tr><th>Project</th><th>Balance</th><th>Balance</th></tr>"):
        assert not table_cells.extract_html_table_cells(f"<table><tr><th>Project</th><th>Balance</th></tr>{bad}<tr><td>Cycleway</td><td>£250</td><td>£250</td></tr></table>")
    title = table_cells.extract_html_table_cells("<table id='title'><tr><th colspan='2'>Cycle Fund</th></tr><tr><th>Project</th><th>Unspent</th></tr><tr><td>Cycleway</td><td>£250</td></tr></table>")
    assert table_cells.verify_cell_citation(250, "Cycleway", title, col_header="Unspent", table_id="title")[0]


def test_docx_page_scope_and_exact_amount(tmp_path: Path) -> None:
    p, doc = tmp_path / "ifs.docx", Document()
    tbl = doc.add_table(rows=2, cols=2)
    for r, values in enumerate((("Row", "Retained Balance"), ("Strategic CIL Cycling", "£125,000.00"))):
        for c, value in enumerate(values):
            tbl.cell(r, c).text = value
    doc.save(str(p))
    cells = table_cells.extract_docx_table_cells(p)
    assert cells[0].page_number == "all" and not table_cells.load_cells_for_document(p, "docx", [1])
    assert table_cells.verify_cell_citation(125000, "Strategic CIL Cycling", cells, col_header="Retained Balance", table_id="docx_t1")[0] and not table_cells.verify_cell_citation(125001, "Strategic CIL Cycling", cells, col_header="Retained Balance", table_id="docx_t1")[0]

from docx import Document
from scripts.extraction import table_cells


def test_cell_parsing_and_html_verification(tmp_path) -> None:
    cases = (("£1,234.56", 1234.56), ("- 1,234.56", -1234.56), ("− 500.00", -500), ("(£1,234.56)", -1234.56), ("-£1,234.56", -1234.56), ("£-1,234.56", -1234.56), ("1,234,567", 1234567))
    assert all(table_cells.parse_cell_amount(r) == v for r, v in cases) and table_cells.parse_cell_amount("nil") == 0 and table_cells.parse_cell_amount("250.000", decimal_places=3) == 250
    assert all(table_cells.parse_cell_amount(v) is None for v in ("", "none", "N/A", "n/a text", "-", "–", "—", "£2.99m", "£1,2,3", "£1.234", "1.234.567", "935.598.96", "££100", "1£2", "(-£100)")) and table_cells.parse_cell_amount("250", decimal_places=3) is None
    cells = table_cells.extract_html_table_cells("<table id='t1'><tr><th>Scheme</th><th>Retained</th></tr><tr><td>Alperton</td><td>£2.99m</td></tr><tr><td></td><td>£50,000</td></tr></table>", "s1")
    assert not table_cells.verify_cell_citation(2990000, "Alperton", cells, col_header="Retained", table_id="t1")[0] and not any(c.raw_cell_text == "£50,000" for c in cells)
    mp = [table_cells.TableCell(p, f"p{p}_t1", 1, 1, "Old Kent Road", "Unspent", v) for p, v in ((12, "£250,000"), (13, "£75,000"))]
    assert table_cells.verify_cell_citation(75000, "Old Kent Road", mp, col_header="Unspent", table_id="p13_t1", raw_cell_text="£75,000")[0] and not table_cells.verify_cell_citation(75000, "Old Kent Road", mp, col_header="Unspent", table_id="p13_t1", raw_cell_text="£7,500")[0]
    assert all(not table_cells.verify_cell_citation(a, r, mp, col_header=h, table_id=t)[0] for a, r, h, t in ((75000, "total", "Unspent", "p13_t1"), (75001, "Old Kent Road", "Unspent", "p13_t1"), (75000, "Old Kent Road", "Spent", "p13_t1"), (75000, "Old Kent Road", "Unspent", None))) and not table_cells.verify_cell_citation(75000, "Old Kent Road", mp + [table_cells.TableCell(13, "p13_t1", 2, 1, "Old Kent Road", "Unspent", "£75,000")], col_header="Unspent", table_id="p13_t1")[0]
    sc = table_cells.extract_html_table_cells("<table id='scaled'><tr><th colspan='2'>Amounts (£000s)</th></tr><tr><th>Project</th><th>Unspent</th></tr><tr><td>Cycleway</td><td>250.000</td></tr></table>")
    assert table_cells.verify_cell_citation(250000, "Cycleway", sc, col_header="Unspent", table_id="scaled")[0] and not table_cells.verify_cell_citation(250, "Cycleway", sc, col_header="Unspent", table_id="scaled")[0] and not table_cells.verify_cell_citation(250000, "Cycleway", [table_cells.TableCell("all", "scaled", 1, 1, "Cycleway", "Unspent", "250", unit_scale=1000)], col_header="Unspent", table_id="scaled")[0]
    mixed = table_cells._grid_to_cells([["Row", "CIL (£000s)", "S106 (£)"], ["Cycleway", "250.000", "250"]], "all", "mixed")
    assert table_cells.verify_cell_citation(250000, "Cycleway", mixed, col_header="CIL (£000s)", table_id="mixed")[0] and table_cells.verify_cell_citation(250, "Cycleway", mixed, col_header="S106 (£)", table_id="mixed")[0]
    for rows, label, amount in (([["Row", "Amount (£)"], ["Section", ""], ["Cycleway", "£250"]], "Cycleway", 250), ([["Row", "Amount (£)"], ["Old", "-"], ["New", "£250"]], "New", 250), ([["Row", "Amount"], ["Amounts £000s", ""], ["Cycleway", "250.000"]], "Cycleway", 250000)):
        assert table_cells.verify_cell_citation(amount, label, table_cells._grid_to_cells(rows, "all", "first"), col_header=rows[0][1], table_id="first")[0]
    rr, rb = [["Row", "Amount (£)"], ["Section", ""], ["Cycleway", "£250"]], [[(0, 0, 10, 10), (10, 0, 20, 10)], [(0, 10, 10, 20), None], [(0, 20, 10, 30), (10, 20, 20, 30)]]
    assert next(c for c in table_cells._grid_to_cells(rr, 1, "pdf", rb) if c.row_label == "Cycleway" and c.col_header == "Amount (£)").bbox == (10, 20, 20, 30) and len(rr) == 3 and len(rb) == 3
    assert not table_cells._pdf_has_ambiguous_spans([[(0, 0, 10, 10), (10, 0, 20, 10)], [(0, 10, 10, 20), (10, 10, 20, 20)]]) and table_cells._pdf_has_ambiguous_spans([[(0, 0, 10, 10), (10, 0, 20, 10)], [(0, 10, 20, 20), (0, 10, 20, 20)]]) and table_cells._pdf_has_ambiguous_spans([[(0, 0, 10, 20), (10, 0, 20, 10)], [None, (10, 10, 20, 20)]])
    assert all(not table_cells.extract_html_table_cells(f"<table><tr><th>Project</th><th>Balance</th></tr>{b}<tr><td>Cycleway</td><td>£250</td><td>£250</td></tr></table>") for b in ("<tr><th></th><th>Unspent</th></tr>", "<tr><th colspan='2'>Project / Unspent</th></tr>", "<tr><th>Project</th><th>Balance</th><th>Balance</th></tr>"))
    assert table_cells.verify_cell_citation(250000, "Cycleway", table_cells.extract_html_table_cells("<table id='t'><tr><th colspan='2'>Cycle Fund (£000s)</th></tr><tr><th>Project</th><th>Unspent</th></tr><tr><th scope='row'>Cycleway</th><td>250.000</td></tr></table>"), col_header="Unspent", table_id="t")[0]
    assert not table_cells.verify_cell_citation(2.99, "Cycleway", table_cells._grid_to_cells([["Row", "Amount (£m)"], ["Cycleway", "2.99"]], "all", "m"), col_header="Amount (£m)", table_id="m")[0] and table_cells._grid_to_cells([["Row", "Number of dwellings"], ["Cycleway", "250"]], "all", "u", global_unit_context="CIL funding (£)")[1].unit_scale is None and table_cells._grid_to_cells([["Row", "Notes"], ["Cycleway", "250"]], "all", "n", global_unit_context="CIL funding (£)")[1].unit_scale is None and table_cells._grid_to_cells([["Row", "Amount (£)"], ["Cycleway", "£250"]], "all", "p", unit_context="Prose £5m")[1].unit_scale == 1.0
    p, doc = tmp_path / "ifs.docx", Document()
    tbl = doc.add_table(rows=2, cols=2)
    for r, vals in enumerate((("Row", "Retained Balance"), ("Strategic CIL Cycling", "£125,000.00"))):
        for c, val in enumerate(vals):
            tbl.cell(r, c).text = val
    doc.add_table(rows=1, cols=2).cell(0, 0).merge(doc.tables[-1].cell(0, 1)).text = "£100"
    doc.save(str(p))
    cells = table_cells.extract_docx_table_cells(p)
    assert cells[0].page_number == "all" and not table_cells.load_cells_for_document(p, "docx", [1]) and not any(c.table_id == "docx_t2" for c in cells) and table_cells.verify_cell_citation(125000, "Strategic CIL Cycling", cells, col_header="Retained Balance", table_id="docx_t1")[0]

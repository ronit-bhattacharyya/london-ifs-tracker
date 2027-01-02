from decimal import Decimal
from pathlib import Path

import pypdf
from docx import Document
from docx.enum.section import WD_SECTION
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from scripts.extraction import table_cells


def _write_pdf_table_fixture(
    path: Path, header: str = "Amount", cell: str = "250.000", title: str = "Amounts in GBP thousands",
    unrelated_text: str = "",
) -> list[table_cells.TableCell]:
    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"0 0 0 RG 1 w 50 270 m 250 270 l S 50 250 m 250 250 l S "
        b"50 230 m 250 230 l S 50 270 m 50 230 l S 150 270 m 150 230 l S "
        b"250 270 m 250 230 l S BT /F1 10 Tf 50 285 Td "
        b"(" + title.encode("ascii") + b") Tj 0 -30 Td (Project) Tj 100 0 Td ("
        + header.encode("ascii")
        + b") Tj -100 -20 Td (Cycleway) Tj 100 0 Td ("
        + cell.encode("ascii")
        + b") Tj ET"
    )
    if unrelated_text:
        stream.set_data(stream.get_data() + b" BT /F1 10 Tf 50 160 Td (" + unrelated_text.encode("ascii") + b") Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)
    return table_cells.extract_pdf_table_cells(path, [1])


def test_parse_cell_amount_keeps_exact_decimal_values() -> None:
    cases = (
        ("£1,234.56", Decimal("1234.56")),
        ("- 1,234.56", Decimal("-1234.56")),
        ("− 500.00", Decimal("-500.00")),
        ("(£1,234.56)", Decimal("-1234.56")),
        ("-£1,234.56", Decimal("-1234.56")),
        ("£-1,234.56", Decimal("-1234.56")),
        ("1,234,567", Decimal("1234567")),
    )
    assert all(table_cells.parse_cell_amount(raw) == expected for raw, expected in cases)
    assert table_cells.parse_cell_amount("nil") == Decimal(0)
    assert table_cells.parse_cell_amount("250.000", decimal_places=3) == Decimal("250")
    assert table_cells.parse_cell_amount("250.0000", decimal_places=3) == Decimal("250")
    assert table_cells.parse_cell_amount("250.0001", decimal_places=3) == Decimal("250.0001")

    invalid = ("", "none", "N/A", "n/a text", "-", "–", "—", "£2.99m", "£1,2,3", "£1.234", "1.234.567", "935.598.96", "££100", "1£2", "(-£100)")
    assert all(table_cells.parse_cell_amount(raw) is None for raw in invalid)
    assert table_cells.parse_cell_amount("250", decimal_places=3) is None


def test_html_cell_verification_requires_one_exact_cell() -> None:
    cells = table_cells.extract_html_table_cells(
        "<table id='t1'><tr><th>Scheme</th><th>Retained</th></tr>"
        "<tr><td>Alperton</td><td>£2.99m</td></tr><tr><td></td><td>£50,000</td></tr></table>"
    )
    assert not table_cells.verify_cell_citation(2990000, "Alperton", cells, col_header="Retained", table_id="t1")[0]
    assert not any(cell.raw_cell_text == "£50,000" for cell in cells)

    cells = [
        table_cells.TableCell(page, f"p{page}_t1", 1, 1, "Old Kent Road", "Unspent", amount)
        for page, amount in ((12, "£250,000"), (13, "£75,000"))
    ]
    assert table_cells.verify_cell_citation(
        75000, "Old Kent Road", cells, col_header="Unspent", table_id="p13_t1", raw_cell_text="£75,000"
    )[0]
    assert not table_cells.verify_cell_citation(
        75000, "Old Kent Road", cells, col_header="Unspent", table_id="p13_t1", raw_cell_text="£7,500"
    )[0]
    invalid_citations = (
        (75000, "total", "Unspent", "p13_t1"),
        (75001, "Old Kent Road", "Unspent", "p13_t1"),
        (75000, "Old Kent Road", "Spent", "p13_t1"),
        (75000, "Old Kent Road", "Unspent", None),
    )
    assert all(
        not table_cells.verify_cell_citation(amount, label, cells, col_header=header, table_id=table_id)[0]
        for amount, label, header, table_id in invalid_citations
    )
    duplicate = cells + [table_cells.TableCell(13, "p13_t1", 2, 1, "Old Kent Road", "Unspent", "£75,000")]
    assert not table_cells.verify_cell_citation(75000, "Old Kent Road", duplicate, col_header="Unspent", table_id="p13_t1")[0]
    page_bound_cells = [table_cells.TableCell(1, "t1", 1, 1, "Cycleway", "Amount", "£250")]
    assert table_cells.verify_cell_citation(250, "Cycleway", page_bound_cells, col_header="Amount", table_id="t1", page_numbers={1})[0]
    assert not table_cells.verify_cell_citation(250, "Cycleway", page_bound_cells, col_header="Amount", table_id="t1", page_numbers={2})[0]


def test_html_cell_extraction_is_limited_to_the_cited_anchor() -> None:
    html = (
        "<section id='page-one'><p>Amounts in GBP thousands</p><table id='t1'><tr><th>Row</th><th>Amount</th></tr>"
        "<tr id='row-one'><td>Cycleway</td><td>250.000</td></tr></table></section>"
        "<section data-page='page-two'><table id='t2'><tr><th>Row</th><th>Amount</th></tr>"
        "<tr><td>Cycleway</td><td>999.000</td></tr></table></section>"
    )
    first = table_cells.extract_html_table_cells(html, "page-one")
    second = table_cells.extract_html_table_cells(html, "data-page:page-two")
    assert {cell.table_id for cell in first} == {"t1"}
    assert {cell.table_id for cell in second} == {"t2"}
    assert first[1].unit_scale == 1000
    assert second[1].unit_scale is None
    assert not table_cells.extract_html_table_cells(html, "missing-page")
    assert not table_cells.extract_html_table_cells(html, "row-one")
    table_anchor = table_cells.extract_html_table_cells(
        "<p>Amounts in GBP thousands</p><table id='anchored'><tr><th>Row</th><th>Amount</th></tr>"
        "<tr><td>Cycleway</td><td>GBP 250</td></tr></table>",
        "anchored",
    )
    assert table_anchor[1].unit_scale is None
    assert not table_cells.verify_cell_citation(250, "Cycleway", table_anchor, col_header="Amount", table_id="anchored")[0]
    million_anchor = table_cells.extract_html_table_cells(
        "<p>Amounts in GBP millions</p><table id='million'><tr><th>Row</th><th>Amount (GBP)</th></tr>"
        "<tr><td>Cycleway</td><td>250</td></tr></table>",
        "million",
    )
    assert million_anchor[1].unit_scale is None
    explicit_million_anchor = table_cells.extract_html_table_cells(
        "<table id='explicit-million'><tr><th>Project</th><th>Amount (£m)</th></tr>"
        "<tr><td>Cycleway</td><td>2.99</td></tr></table>",
        "explicit-million",
    )
    assert explicit_million_anchor[1].unit_scale == 1_000_000
    assert table_cells.verify_cell_citation(
        2_990_000, "Cycleway", explicit_million_anchor,
        col_header="Amount (£m)", table_id="explicit-million",
    )[0]

    nested = table_cells.extract_html_table_cells(
        "<table id='outer'><tr><th>Project</th><th>Amount (£)</th></tr><tr><td>Cycleway</td><td>"
        "<table id='inner'><tr><th>Row</th><th>Applications</th></tr><tr><td>Cycleway</td><td>3</td></tr></table>"
        "</td></tr></table>"
    )
    assert nested == []
    assert not table_cells.verify_cell_citation(3, "Cycleway", nested, col_header="Amount (£)", table_id="outer")[0]

    adjacent_tables = table_cells.extract_html_table_cells(
        "<p>Amounts in GBP thousands</p><table id='scaled'><tr><th>Row</th><th>Amount</th></tr>"
        "<tr><td>Cycleway</td><td>250.000</td></tr></table><table id='unrelated'>"
        "<tr><th>Row</th><th>Amount</th></tr><tr><td>Cycleway</td><td>250.000</td></tr></table>"
    )
    assert next(cell for cell in adjacent_tables if cell.table_id == "scaled" and cell.col_index == 1).unit_scale == 1000
    assert next(cell for cell in adjacent_tables if cell.table_id == "unrelated" and cell.col_index == 1).unit_scale is None


def test_table_units_and_layouts_fail_closed() -> None:
    cells = table_cells.extract_html_table_cells(
        "<table id='scaled'><tr><th colspan='2'>Amounts (£000s)</th></tr>"
        "<tr><th>Project</th><th>Unspent</th></tr><tr><td>Cycleway</td><td>250.000</td></tr></table>"
    )
    assert table_cells.verify_cell_citation(250000, "Cycleway", cells, col_header="Unspent", table_id="scaled")[0]
    assert not table_cells.verify_cell_citation(250, "Cycleway", cells, col_header="Unspent", table_id="scaled")[0]
    plain_thousands = table_cells.extract_html_table_cells(
        "<table id='plain_thousands'><caption>All figures in thousands</caption>"
        "<tr><th>Project</th><th>Amount</th></tr><tr><td>Cycleway</td><td>250</td></tr></table>"
    )
    assert table_cells.verify_cell_citation(250000, "Cycleway", plain_thousands, col_header="Amount", table_id="plain_thousands")[0]
    conflicting_plain_thousands = table_cells._grid_to_cells(
        [["Row", "Amount (£)"], ["Cycleway", "250"]], "all", "plain_thousands_conflict",
        global_unit_context="All figures in thousands",
    )
    assert conflicting_plain_thousands[1].unit_scale is None

    exact_scale_cells = [table_cells.TableCell("all", "scaled", 1, 1, "Cycleway", "Unspent", "250", unit_scale=1000)]
    one_decimal_scale_cells = [table_cells.TableCell("all", "scaled", 1, 1, "Cycleway", "Unspent", "250.0", unit_scale=1000)]
    nonexact_scale_cells = [table_cells.TableCell("all", "scaled", 1, 1, "Cycleway", "Unspent", "250.001", unit_scale=1000)]
    precise_scale_cells = [table_cells.TableCell("all", "scaled", 1, 1, "Cycleway", "Unspent", "1.001", unit_scale=1000)]
    extra_precision_cells = [table_cells.TableCell("all", "scaled", 1, 1, "Cycleway", "Unspent", "250.0000", unit_scale=1000)]
    large_value_cells = [
        table_cells.TableCell("all", "large", 1, 1, "Precise", "Amount (£)", "9007199254740992")
    ]
    assert table_cells.verify_cell_citation(250000, "Cycleway", exact_scale_cells, col_header="Unspent", table_id="scaled")[0]
    assert table_cells.verify_cell_citation(250000, "Cycleway", one_decimal_scale_cells, col_header="Unspent", table_id="scaled")[0]
    assert not table_cells.verify_cell_citation(250000, "Cycleway", nonexact_scale_cells, col_header="Unspent", table_id="scaled")[0]
    assert table_cells.verify_cell_citation(1001, "Cycleway", precise_scale_cells, col_header="Unspent", table_id="scaled")[0]
    assert table_cells.verify_cell_citation(250000, "Cycleway", extra_precision_cells, col_header="Unspent", table_id="scaled")[0]
    assert not table_cells.verify_cell_citation(
        9007199254740993, "Precise", large_value_cells, col_header="Amount (£)", table_id="large"
    )[0]

    mixed = table_cells._grid_to_cells(
        [["Row", "CIL (£000s)", "S106 (£)"], ["Cycleway", "250.000", "250"]], "all", "mixed"
    )
    assert table_cells.verify_cell_citation(250000, "Cycleway", mixed, col_header="CIL (£000s)", table_id="mixed")[0]
    assert table_cells.verify_cell_citation(250, "Cycleway", mixed, col_header="S106 (£)", table_id="mixed")[0]
    assert table_cells._grid_to_cells(
        [["Row", "Amount (£)"], ["Amount in £000s", ""], ["Cycleway", "250.000"]], "all", "conflict"
    )[1].unit_scale is None
    thousands_cells = table_cells._grid_to_cells(
        [["Row", "Amount (£k)"], ["Cycleway", "250.000"]], "all", "thousands_k"
    )
    assert thousands_cells[1].unit_scale == 1000
    assert table_cells.verify_cell_citation(
        250000, "Cycleway", thousands_cells, col_header="Amount (£k)", table_id="thousands_k"
    )[0]
    unscaled_k_cells = table_cells._grid_to_cells(
        [["Row", "Amount (£k)"], ["Cycleway", "250"]], "all", "unscaled_k"
    )
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", unscaled_k_cells, col_header="Amount (£k)", table_id="unscaled_k"
    )[0]

    section_cases = (
        ([["Row", "Amount (£)"], ["Section", ""], ["Cycleway", "£250"]], "Cycleway", 250),
        ([["Row", "Amount (£)"], ["2024/25", ""], ["Cycleway", "£250"]], "Cycleway", 250),
        ([["Row", "Amount (£)"], ["Mayoral CIL", ""], ["Cycleway", "£250"]], "Cycleway", 250),
        ([["Row", "Amount (£)"], ["Amount from Mayoral CIL", ""], ["Receipts", "£250"]], "Receipts", 250),
        ([["Row", "Amount (GBP)"], ["Amounts in GBP – Mayoral CIL", ""], ["Receipts", "GBP 250"]], "Receipts", 250),
        ([["Row", "Amount (£)"], ["Old", "-"], ["New", "£250"]], "New", 250),
        ([["Row", "Amount"], ["Amounts £000s", ""], ["Cycleway", "250.000"]], "Cycleway", 250000),
    )
    for rows, label, amount in section_cases:
        cells = table_cells._grid_to_cells(rows, "all", "first")
        assert table_cells.verify_cell_citation(amount, label, cells, col_header=rows[0][1], table_id="first")[0]

    wrapped_header = table_cells._grid_to_cells(
        [["Project", "Funding"], ["", "Amount (£m)"], ["Cycleway", "2.99"]],
        "all", "wrapped-header",
    )
    assert wrapped_header[1].col_header == "Funding Amount (£m)"
    assert table_cells.verify_cell_citation(
        2_990_000, "Cycleway", wrapped_header,
        col_header="Funding Amount (£m)", table_id="wrapped-header",
    )[0]
    nested_header = table_cells._grid_to_cells(
        [["Project", "CIL", "CIL"], ["", "Borough CIL (£)", "Mayoral CIL (£)"], ["Receipts", "250", "700"]],
        "all", "nested-header",
    )
    assert table_cells.verify_cell_citation(
        250, "Receipts", nested_header, col_header="CIL Borough CIL (£)", table_id="nested-header",
        expected_funding_stream="Borough_CIL",
    )[0]

    assert not table_cells._grid_to_cells(
        [["Row", "Amount"], ["Amounts £000s", ""], ["Amounts £m", ""], ["Cycleway", "250"]], 1, "sections"
    )
    assert not table_cells._grid_to_cells([["Row", "Amount"], ["Cycleway", "250", "Extra"]], 1, "ragged")
    valid_boxes = [[(0, 0, 10, 10), (10, 0, 20, 10)], [(0, 10, 10, 20), (10, 10, 20, 20)]]
    assert not table_cells._pdf_has_ambiguous_spans(valid_boxes)
    assert table_cells._pdf_has_ambiguous_spans(
        [[(0, 0, 10, 10), (10, 0, 20, 10)], [(0, 10, 20, 20), (0, 10, 20, 20)]]
    )
    assert table_cells._pdf_has_ambiguous_spans([[(0, 0, 10, 20), (10, 0, 20, 10)], [None, (10, 10, 20, 20)]])

    for bad_header in ("<tr><th></th><th>Unspent</th></tr>", "<tr><th colspan='2'>Project / Unspent</th></tr>", "<tr><th>Project</th><th>Balance</th><th>Balance</th></tr>"):
        html = f"<table><tr><th>Project</th><th>Balance</th></tr>{bad_header}<tr><td>Cycleway</td><td>£250</td><td>£250</td></tr></table>"
        assert not table_cells.extract_html_table_cells(html)

    caption = table_cells.extract_html_table_cells(
        "<table id='caption'><caption>Cycle Fund (£000s)</caption><tr><th>Project</th><th>Unspent</th></tr>"
        "<tr><th scope='row'>Cycleway</th><td>250.000</td></tr></table>"
    )
    assert table_cells.verify_cell_citation(250000, "Cycleway", caption, col_header="Unspent", table_id="caption")[0]
    qualified_caption = table_cells.extract_html_table_cells(
        "<table id='qualified_caption'><caption>Mayoral CIL receipts (£)</caption>"
        "<tr><th>Project</th><th>Amount</th></tr><tr><td>Cycleway</td><td>250</td></tr></table>"
    )
    assert table_cells.verify_cell_citation(
        250, "Cycleway", qualified_caption, col_header="Amount", table_id="qualified_caption"
    )[0]
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", qualified_caption, col_header="Amount", table_id="qualified_caption",
        expected_funding_stream="Borough_CIL",
    )[0]
    header_qualifier = table_cells._grid_to_cells(
        [["Project", "Mayoral CIL (£)"], ["Cycleway", "250"]], "all", "header_qualifier"
    )
    assert header_qualifier[1].row_label == "Cycleway"
    paired_headers = table_cells._grid_to_cells(
        [["Project", "Borough CIL (£)", "Mayoral CIL (£)"], ["Cycleway", "250", "100"]],
        "all", "paired_headers",
    )
    assert paired_headers[1].row_label == paired_headers[2].row_label == "Cycleway"
    assert table_cells.verify_cell_citation(
        250, "Cycleway", paired_headers, col_header="Borough CIL (£)", table_id="paired_headers",
        expected_funding_stream="Borough_CIL",
    )[0]
    assert not table_cells.verify_cell_citation(
        100, "Cycleway", paired_headers, col_header="Mayoral CIL (£)", table_id="paired_headers",
        expected_funding_stream="Borough_CIL",
    )[0]
    contradictory_caption = table_cells._grid_to_cells(
        [["Project", "Borough CIL (£)"], ["Cycleway", "250"]], "all", "contradictory_caption",
        table_context="Mayoral CIL receipts",
    )
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", contradictory_caption, col_header="Borough CIL (£)", table_id="contradictory_caption",
        expected_funding_stream="Borough_CIL",
    )[0]
    ncil_context = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Cycleway", "250"]], "all", "ncil_context",
        table_context="NCIL allocation",
    )
    assert table_cells.verify_cell_citation(
        250, "Cycleway", ncil_context, col_header="Amount (£)", table_id="ncil_context",
        expected_funding_stream="Neighbourhood_CIL",
    )[0]
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", ncil_context, col_header="Amount (£)", table_id="ncil_context",
        expected_funding_stream="Borough_CIL",
    )[0]
    paragraph_only_stream = table_cells.extract_html_table_cells(
        "<section id='paragraph-stream'><p>Mayoral CIL receipts</p><table id='paragraph-stream-table'>"
        "<tr><th>Project</th><th>Amount (£)</th></tr><tr><td>Cycleway</td><td>250</td></tr></table></section>",
        "paragraph-stream",
    )
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", paragraph_only_stream, col_header="Amount (£)", table_id="paragraph-stream-table",
        expected_funding_stream="Borough_CIL",
    )[0]
    paragraph_only_measure = table_cells.extract_html_table_cells(
        "<section id='paragraph-measure'><p>Expenditure summary</p><table id='paragraph-measure-table'>"
        "<tr><th>Project</th><th>Amount (£)</th></tr><tr><td>Cycleway</td><td>250</td></tr></table></section>",
        "paragraph-measure",
    )
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", paragraph_only_measure, col_header="Amount (£)", table_id="paragraph-measure-table",
        expected_measure="expenditure",
    )[0]
    demand_measure = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Demand notices issued", "250"]], "all", "demand_measure"
    )
    assert table_cells.verify_cell_citation(
        250, "Demand notices issued", demand_measure, col_header="Amount (£)", table_id="demand_measure",
        expected_measure="demand_notices",
    )[0]
    mismatched_measure = table_cells._grid_to_cells(
        [["Project", "Expenditure (£)"], ["Demand notices issued", "250"]], "all", "mismatched_measure"
    )
    assert not table_cells.verify_cell_citation(
        250, "Demand notices issued", mismatched_measure, col_header="Expenditure (£)", table_id="mismatched_measure",
        expected_measure="demand_notices",
    )[0]
    ncil_row = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Neighbourhood CIL receipts", "250"]], "all", "ncil_row"
    )
    assert table_cells.verify_cell_citation(
        250, "Neighbourhood CIL receipts", ncil_row, col_header="Amount (£)", table_id="ncil_row",
        expected_funding_stream="Neighbourhood_CIL",
    )[0]
    assert not table_cells.verify_cell_citation(
        250, "Neighbourhood CIL receipts", ncil_row, col_header="Amount (£)", table_id="ncil_row",
        expected_funding_stream="Borough_CIL",
    )[0]
    tfl_context = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Cycleway", "250"]], "all", "tfl_context",
        table_context="TfL CIL receipts",
    )
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", tfl_context, col_header="Amount (£)", table_id="tfl_context",
        expected_funding_stream="Borough_CIL",
    )[0]
    tfl_column = table_cells._grid_to_cells(
        [["Project", "TfL CIL (£)"], ["Cycleway", "250"]], "all", "tfl_column"
    )
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", tfl_column, col_header="TfL CIL (£)", table_id="tfl_column",
        expected_funding_stream="Borough_CIL",
    )[0]
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", tfl_column, col_header="TfL CIL (£)", table_id="tfl_column",
        expected_funding_stream="S106",
    )[0]
    tfl_row = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["TfL CIL remittance", "250"]], "all", "tfl_row"
    )
    assert not table_cells.verify_cell_citation(
        250, "TfL CIL remittance", tfl_row, col_header="Amount (£)", table_id="tfl_row",
        expected_funding_stream="Borough_CIL",
    )[0]
    tfl_project = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["TfL transport works", "250"]], "all", "tfl_project"
    )
    assert not table_cells.verify_cell_citation(
        250, "TfL transport works", tfl_project, col_header="Amount (£)", table_id="tfl_project",
        expected_funding_stream="Borough_CIL",
    )[0]
    explicit_borough_tfl_project = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["TfL transport works", "250"]], "all", "explicit_borough_tfl_project",
        table_context="Borough CIL project schedule",
    )
    assert table_cells.verify_cell_citation(
        250, "TfL transport works", explicit_borough_tfl_project,
        col_header="Amount (£)", table_id="explicit_borough_tfl_project",
        expected_funding_stream="Borough_CIL",
    )[0]
    row_stream_tfl_project = table_cells._grid_to_cells(
        [["Project", "Funding stream", "Amount (£)"], ["TfL Highways", "S106", "250"]],
        "all", "row_stream_tfl_project",
    )
    assert table_cells.verify_cell_citation(
        250, "TfL Highways", row_stream_tfl_project,
        col_header="Amount (£)", table_id="row_stream_tfl_project",
        expected_funding_stream="S106",
    )[0]
    assert not table_cells.verify_cell_citation(
        250, "TfL Highways", row_stream_tfl_project,
        col_header="Amount (£)", table_id="row_stream_tfl_project",
        expected_funding_stream="Borough_CIL",
    )[0]
    assert not table_cells._column_semantic_conflict(
        "Amount (£)", status=None, source_table_type=None, reporting_basis=None,
        expected_funding_stream="TfL", stream_context="TfL", ambient_context="TfL project funding",
    )
    mcil_unit_section = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Amounts in GBP – MCIL2", ""], ["Receipts", "250"]],
        "all", "mcil_unit_section",
    )
    assert not table_cells.verify_cell_citation(
        250, "Receipts", mcil_unit_section, col_header="Amount (£)", table_id="mcil_unit_section",
        expected_funding_stream="Borough_CIL",
    )[0]
    period_caption = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Receipts", "250"]], "all", "period_caption",
        table_context="2024/25 cumulative receipts (£)",
    )
    assert period_caption[1].row_label == "Receipts"
    assert not table_cells.verify_cell_citation(
        250, "Receipts", period_caption, col_header="Amount (£)", table_id="period_caption", reporting_basis="in_year"
    )[0]
    assert table_cells.verify_cell_citation(
        250, "Receipts", period_caption, col_header="Amount (£)", table_id="period_caption", reporting_basis="cumulative"
    )[0]
    assert not table_cells.verify_cell_citation(
        250, "Receipts", period_caption, col_header="Amount (£)", table_id="period_caption",
        reporting_basis="cumulative", expected_reporting_year="2025/26",
    )[0]
    since_inception = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Total receipts since inception", "250"]],
        "all", "since_inception",
    )
    assert not table_cells.verify_cell_citation(
        250, "Total receipts since inception", since_inception, col_header="Amount (£)",
        table_id="since_inception", reporting_basis="in_year",
    )[0]
    row_period = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["2024/25 cumulative receipts", "250"]], "all", "row_period"
    )
    assert not table_cells.verify_cell_citation(
        250, "2024/25 cumulative receipts", row_period, col_header="Amount (£)", table_id="row_period",
        reporting_basis="in_year", expected_reporting_year="2025/26",
    )[0]
    middle_row_period = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["CIL receipts 2024/25", "250"]], "all", "middle_row_period"
    )
    assert not table_cells.verify_cell_citation(
        250, "CIL receipts 2024/25", middle_row_period, col_header="Amount (£)", table_id="middle_row_period",
        reporting_basis="in_year", expected_reporting_year="2025/26",
    )[0]
    project_named_year = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Cycle Parking 2021/22 (Funded In 2026)", "250"]],
        "all", "project_named_year",
    )
    assert table_cells.verify_cell_citation(
        250, "Cycle Parking 2021/22 (Funded In 2026)", project_named_year, col_header="Amount (£)",
        table_id="project_named_year", reporting_basis="cumulative", expected_reporting_year="2025/26",
    )[0]
    current_period = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Receipts", "250"]], "all", "current_period",
        table_context="2025/26 cumulative receipts (£)",
    )
    assert table_cells.verify_cell_citation(
        250, "Receipts", current_period, col_header="Amount (£)", table_id="current_period",
        reporting_basis="cumulative", expected_reporting_year="2025/26",
    )[0]
    year_ended = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Receipts", "250"]], "all", "year_ended",
        table_context="Year ended 31 March 2026",
    )
    assert table_cells.verify_cell_citation(
        250, "Receipts", year_ended, col_header="Amount (£)", table_id="year_ended",
        reporting_basis="in_year", expected_reporting_year="2025/26",
    )[0]
    assert not table_cells.verify_cell_citation(
        250, "Receipts", year_ended, col_header="Amount (£)", table_id="year_ended",
        reporting_basis="cumulative", expected_reporting_year="2025/26",
    )[0]
    for qualifier in ("MCIL2", "Crossrail"):
        protected_caption = table_cells.extract_html_table_cells(
            f"<table id='{qualifier.lower()}'><caption>{qualifier} receipts (£)</caption>"
            "<tr><th>Project</th><th>Amount</th></tr><tr><td>Cycleway</td><td>250</td></tr></table>"
        )
        assert table_cells.verify_cell_citation(
            250, "Cycleway", protected_caption, col_header="Amount", table_id=qualifier.lower()
        )[0]
        assert not table_cells.verify_cell_citation(
            250, "Cycleway", protected_caption, col_header="Amount", table_id=qualifier.lower(),
            expected_funding_stream="Borough_CIL",
        )[0]
    adjacent_qualifier = table_cells.extract_html_table_cells(
        "<section id='qualified-page'><h2>MCIL2 allocations</h2><table id='adjacent-qualifier'>"
        "<tr><th>Project</th><th>Amount (£)</th></tr><tr><td>Cycleway</td><td>250</td></tr></table></section>",
        "qualified-page",
    )
    assert table_cells.verify_cell_citation(
        250, "Cycleway", adjacent_qualifier, col_header="Amount (£)", table_id="adjacent-qualifier"
    )[0]
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", adjacent_qualifier, col_header="Amount (£)", table_id="adjacent-qualifier",
        expected_funding_stream="Borough_CIL",
    )[0]
    separated_context = table_cells.extract_html_table_cells(
        "<section id='separated-context'><h2>Mayoral CIL receipts (£ millions)</h2>"
        "<p>Financial summary</p><table id='separated-table'><tr><th>Project</th><th>Amount (£)</th></tr>"
        "<tr><td>Cycleway</td><td>2</td></tr></table></section>",
        "separated-context",
    )
    separated_cell = next(cell for cell in separated_context if cell.col_index == 1)
    assert separated_cell.row_label == "Cycleway"
    assert "Mayoral CIL" in separated_cell.table_context
    assert separated_cell.unit_scale is None
    wrapper_heading = table_cells.extract_html_table_cells(
        "<section id='wrapper-context'><h2>Mayoral CIL receipts (£)</h2><div>"
        "<table id='wrapped-table'><tr><th>Project</th><th>Amount</th></tr>"
        "<tr><td>Cycleway</td><td>250</td></tr></table></div></section>",
        "wrapper-context",
    )
    assert wrapper_heading[1].row_label == "Cycleway"
    assert "Mayoral CIL" in wrapper_heading[1].table_context
    intervening_wrapper = table_cells.extract_html_table_cells(
        "<section id='intervening-wrapper'><h2>Mayoral CIL</h2><div>Summary</div>"
        "<table id='wrapper-table'><tr><th>Project</th><th>Amount (£)</th></tr>"
        "<tr><td>Cycleway</td><td>250</td></tr></table></section>",
        "intervening-wrapper",
    )
    assert intervening_wrapper[1].row_label == "Cycleway"
    assert "Mayoral CIL" in intervening_wrapper[1].table_context
    wrapped_heading = table_cells.extract_html_table_cells(
        "<div><h2>Mayoral CIL</h2></div><table id='wrapped-heading-table'>"
        "<tr><th>Project</th><th>Amount (£)</th></tr><tr><td>Cycleway</td><td>250</td></tr></table>"
    )
    assert "Mayoral CIL" in wrapped_heading[1].table_context
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", wrapped_heading, col_header="Amount (£)", table_id="wrapped-heading-table",
        expected_funding_stream="Borough_CIL",
    )[0]
    h4_context = table_cells.extract_html_table_cells(
        "<section id='h4-context'><h4>Mayoral CIL</h4><table id='h4-table'>"
        "<tr><th>Project</th><th>Amount (£)</th></tr><tr><td>Cycleway</td><td>250</td></tr></table></section>",
        "h4-context",
    )
    assert h4_context[1].row_label == "Cycleway"
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", h4_context, col_header="Amount (£)", table_id="h4-table",
        expected_funding_stream="Borough_CIL",
    )[0]
    nested_headings = table_cells.extract_html_table_cells(
        "<section id='nested-headings'><h2>Mayoral CIL</h2><h3>Receipts</h3>"
        "<table id='nested-heading-table'><tr><th>Project</th><th>Amount (£)</th></tr>"
        "<tr><td>Cycleway</td><td>250</td></tr></table></section>",
        "nested-headings",
    )
    nested_context = next(cell for cell in nested_headings if cell.col_index == 1).table_context
    assert "Mayoral CIL" in nested_context and "Receipts" in nested_context
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", nested_headings, col_header="Amount (£)", table_id="nested-heading-table",
        expected_funding_stream="Borough_CIL",
    )[0]
    paragraphs_between = table_cells.extract_html_table_cells(
        "<section id='paragraphs-between'><h2>Mayoral CIL</h2><p>Section summary one.</p>"
        "<p>Section summary two.</p><p>Section summary three.</p><p>Section summary four.</p>"
        "<table id='paragraphs-between-table'><tr><th>Project</th><th>Amount (£)</th></tr>"
        "<tr><td>Cycleway</td><td>250</td></tr></table></section>",
        "paragraphs-between",
    )
    assert "Mayoral CIL" in paragraphs_between[1].table_context
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", paragraphs_between, col_header="Amount (£)", table_id="paragraphs-between-table",
        expected_funding_stream="Borough_CIL",
    )[0]
    merged_caption = table_cells.extract_html_table_cells(
        "<table id='merged_caption'><caption>Amounts (£000s)</caption><tr><th colspan='2'>2025/26</th></tr>"
        "<tr><th>Project</th><th>Amount (£)</th></tr><tr><th scope='row'>Cycleway</th><td>250</td></tr></table>"
    )
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", merged_caption, col_header="Amount (£)", table_id="merged_caption"
    )[0]
    million_cells = table_cells._grid_to_cells(
        [["Row", "Amount (£m)"], ["Cycleway", "2.99"]], "all", "m"
    )
    assert million_cells[1].unit_scale == 1_000_000
    assert table_cells.verify_cell_citation(
        2_990_000, "Cycleway", million_cells, col_header="Amount (£m)", table_id="m"
    )[0]
    suffix_million_cells = table_cells._grid_to_cells(
        [["Row", "Amount"], ["Cycleway", "£2.99m"]], "all", "suffix_million"
    )
    assert suffix_million_cells[1].unit_scale == 1_000_000
    assert table_cells.verify_cell_citation(
        2_990_000, "Cycleway", suffix_million_cells, col_header="Amount", table_id="suffix_million"
    )[0]
    assert table_cells._grid_to_cells(
        [["Row", "Number of dwellings"], ["Cycleway", "250"]], "all", "u", global_unit_context="CIL funding (£)"
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "CIL applications"], ["Cycleway", "250"]], "all", "applications", global_unit_context="CIL funding (£)"
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "CIL projects completed"], ["Cycleway", "3"]], "all", "projects", global_unit_context="CIL funding (£)"
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "CIL schemes completed"], ["Cycleway", "3"]], "all", "schemes", global_unit_context="CIL funding (£)"
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "No. of CIL schemes"], ["Cycleway", "3"]], "all", "scheme_count", global_unit_context="CIL funding (£)"
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "No of CIL receipts"], ["Cycleway", "12"]], "all", "receipt_count", global_unit_context="CIL funding (£)"
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "# CIL agreements"], ["Cycleway", "3"]], "all", "agreement_count",
        global_unit_context="CIL funding (£)",
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "Amount (£1,000)"], ["Cycleway", "250"]], "all", "header_1000"
    )[1].unit_scale == 1000
    assert table_cells._grid_to_cells(
        [["Row", "Amount (£1,000s)"], ["Cycleway", "250"]], "all", "header_1000s"
    )[1].unit_scale == 1000
    million_context = table_cells._grid_to_cells(
        [["Row", "Amount"], ["Cycleway", "2"]], "all", "header_1m",
        global_unit_context="Amounts in £1,000,000",
    )
    assert million_context[1].unit_scale == 1_000_000
    assert table_cells.verify_cell_citation(
        2_000_000, "Cycleway", million_context, col_header="Amount", table_id="header_1m"
    )[0]
    assert table_cells._THOUSANDS_RE.search("Amounts in £1,000,000") is None
    assert table_cells._MILLIONS_RE.search("Amounts in £1,000,000") is not None
    assert table_cells._THOUSANDS_RE.search("Amount (£000,000)") is None
    assert table_cells._MILLIONS_RE.search("Amount (£000,000)") is not None
    percentage_row = table_cells._grid_to_cells(
        [["Row", "Value"], ["Administration (%)", "5"]], "all", "percentage_row",
        global_unit_context="Financial statistics (£ where applicable)",
    )
    assert percentage_row[1].unit_scale is None
    percent_only_row = table_cells._grid_to_cells(
        [["Row", "Value"], ["Administration (%)", "5"]], "all", "percent_only_row",
        global_unit_context="Financial statistics (£ where applicable)",
    )
    assert percent_only_row[1].unit_scale is None
    count_row = table_cells._grid_to_cells(
        [["Project", "Value (£)"], ["Projects completed", "3"]], "all", "count_row"
    )
    assert count_row[1].unit_scale is None
    assert not table_cells.verify_cell_citation(
        3, "Projects completed", count_row, col_header="Value (£)", table_id="count_row"
    )[0]

    spent_cells = table_cells._grid_to_cells(
        [["Project", "Spent (£)"], ["Cycleway", "250"]], "all", "status_mismatch"
    )
    ok_status, _, status_msg = table_cells.verify_cell_citation(
        250, "Cycleway", spent_cells, col_header="Spent (£)", table_id="status_mismatch",
        status="unallocated", source_table_type="remaining_balance",
    )
    assert not ok_status and "conflicts with reported status='unallocated'" in status_msg
    receipt_cells = table_cells._grid_to_cells(
        [["Project", "CIL receipts (£)"], ["Cycleway", "250"]], "all", "receipt_mismatch"
    )
    ok_receipt, _, receipt_msg = table_cells.verify_cell_citation(
        250, "Cycleway", receipt_cells, col_header="CIL receipts (£)", table_id="receipt_mismatch",
        status="unallocated", source_table_type="remaining_balance",
    )
    assert not ok_receipt and "conflicts with reported" in receipt_msg
    generic_spent_context = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Cycleway", "250"]], "all", "generic_spent_context",
        table_context="Spent in year",
    )
    ok_context, _, context_msg = table_cells.verify_cell_citation(
        250, "Cycleway", generic_spent_context, col_header="Amount (£)", table_id="generic_spent_context",
        status="unallocated", source_table_type="remaining_balance",
    )
    assert not ok_context and "conflicts with reported" in context_msg
    allocated_cells = table_cells._grid_to_cells(
        [["Project", "Allocated (£)"], ["Cycleway", "250"]], "all", "allocated_mismatch"
    )
    ok_allocated, _, allocated_msg = table_cells.verify_cell_citation(
        250, "Cycleway", allocated_cells, col_header="Allocated (£)", table_id="allocated_mismatch",
        status="unallocated", source_table_type="remaining_balance",
    )
    assert not ok_allocated and "conflicts with reported" in allocated_msg
    secured_cells = table_cells._grid_to_cells(
        [["Project", "Secured (£)"], ["Cycleway", "250"]], "all", "secured_unallocated"
    )
    ok_secured, _, secured_msg = table_cells.verify_cell_citation(
        250, "Cycleway", secured_cells, col_header="Secured (£)", table_id="secured_unallocated",
        status="unallocated", source_table_type="remaining_balance",
    )
    assert not ok_secured and "conflicts with reported" in secured_msg
    secured_receipts = table_cells._grid_to_cells(
        [["Project", "Receipts (£)"], ["Cycleway", "250"]], "all", "secured_receipts"
    )
    ok_secured_receipts, _, secured_receipts_msg = table_cells.verify_cell_citation(
        250, "Cycleway", secured_receipts, col_header="Receipts (£)", table_id="secured_receipts",
        status="secured_not_received", source_table_type="secured_agreement",
    )
    assert not ok_secured_receipts and "conflicts with reported" in secured_receipts_msg
    assert table_cells._grid_to_cells(
        [["Row", "CIL receipt counts"], ["Cycleway", "3"]], "all", "receipt_counts",
        global_unit_context="CIL funding (£)",
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "Value"], ["Number of applications", "3"]], "all", "application_count",
        global_unit_context="Financial statistics (£ where applicable)",
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "Value"], ["Rate (%)", "5"]], "all", "admin_rate",
        global_unit_context="Financial statistics (£ where applicable)",
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "Not spent (£)"], ["Cycleway", "250"]], "all", "not_spent"
    )[1].unit_scale == 1
    assert table_cells._grid_to_cells(
        [["Row", "Amount (GBP bn)"], ["Cycleway", "2.5"]], "all", "billions"
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "S106"], ["Cycleway", "250"]], "all", "mixed_units",
        global_unit_context="Amounts in GBP thousands except S106 in GBP",
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "CIL approvals"], ["Cycleway", "3"]], "all", "approvals",
        global_unit_context="CIL receipts (£) and CIL approvals",
    )[1].unit_scale is None
    assert table_cells._grid_to_cells(
        [["Row", "Notes"], ["Cycleway", "250"]], "all", "n", global_unit_context="CIL funding (£)"
    )[1].unit_scale is None
    assert table_cells._grid_to_cells([["Row", "Spent in year (£)"], ["Cycleway", "250"]], "all", "year")[1].unit_scale == 1
    pdf_title = table_cells._grid_to_cells(
        [["Row", "Unspent"], ["Cycleway", "250.000"]], "all", "pdf_title", unit_context="Amounts in £000s"
    )
    assert table_cells.verify_cell_citation(250000, "Cycleway", pdf_title, col_header="Unspent", table_id="pdf_title")[0]
    assert table_cells._grid_to_cells(
        [["Row", "Spent"], ["Cycleway", "250.000"]], "all", "pdf_title", unit_context="Amounts in GBP thousands"
    )[1].unit_scale == 1000
    assert table_cells._grid_to_cells(
        [["Row", "Amount (£)"], ["Cycleway", "250.000"]], "all", "pdf_title", unit_context="Amounts in £000s"
    )[1].unit_scale is None
    unrelated = table_cells._grid_to_cells(
        [["Row", "Amount"], ["Cycleway", "250"]], "all", "unrelated", global_unit_context="Thousands of homes are planned"
    )
    assert unrelated[1].unit_scale is None
    share = table_cells._grid_to_cells([["Row", "Borough share (£)"], ["Cycleway", "250"]], "all", "share")
    assert share[1].unit_scale == 1


def test_docx_cell_verification_fails_closed_without_rendered_pages(tmp_path: Path) -> None:
    path, doc = tmp_path / "ifs.docx", Document()
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Row", "Retained Balance"
    table.cell(1, 0).text, table.cell(1, 1).text = "Strategic CIL Cycling", "£125,000.00"
    doc.add_page_break()
    second_table = doc.add_table(rows=2, cols=2)
    second_table.cell(0, 0).text, second_table.cell(0, 1).text = "Row", "Amount (£)"
    second_table.cell(1, 0).text, second_table.cell(1, 1).text = "Cycleway", "£250.00"
    doc.add_table(rows=1, cols=2).cell(0, 0).merge(doc.tables[-1].cell(0, 1)).text = "£100"
    doc.save(str(path))

    cells = table_cells.extract_docx_table_cells(path)
    assert cells == []
    page_1_cells = table_cells.load_cells_for_document(path, "docx", [1])
    page_2_cells = table_cells.load_cells_for_document(path, "docx", [2])
    assert page_1_cells == []
    assert page_2_cells == []
    assert not table_cells.verify_cell_citation(
        125000, "Strategic CIL Cycling", page_2_cells, col_header="Retained Balance", table_id="docx_t1"
    )[0]
    assert not table_cells.verify_cell_citation(250, "Cycleway", page_2_cells, col_header="Amount (£)", table_id="docx_t2")[0]

    page_break_path, page_break_doc = tmp_path / "page_break_before.docx", Document()
    ptable = page_break_doc.add_table(rows=2, cols=2)
    ptable.cell(0, 0).text, ptable.cell(0, 1).text = "Row", "Amount (£)"
    ptable.cell(1, 0).text, ptable.cell(1, 1).text = "Before", "£100"
    page_break_doc.add_paragraph("Uncertain page start").paragraph_format.page_break_before = True
    after_break = page_break_doc.add_table(rows=2, cols=2)
    after_break.cell(0, 0).text, after_break.cell(0, 1).text = "Row", "Amount (£)"
    after_break.cell(1, 0).text, after_break.cell(1, 1).text = "After", "£200"
    page_break_doc.save(str(page_break_path))
    assert table_cells.extract_docx_table_cells(page_break_path) == []

    section_path, section_doc = tmp_path / "section_break.docx", Document()
    first_section_table = section_doc.add_table(rows=2, cols=2)
    first_section_table.cell(0, 0).text, first_section_table.cell(0, 1).text = "Row", "Amount (£)"
    first_section_table.cell(1, 0).text, first_section_table.cell(1, 1).text = "Before", "£100"
    section_doc.add_section(WD_SECTION.NEW_PAGE)
    after_section = section_doc.add_table(rows=2, cols=2)
    after_section.cell(0, 0).text, after_section.cell(0, 1).text = "Row", "Amount (£)"
    after_section.cell(1, 0).text, after_section.cell(1, 1).text = "After", "£200"
    section_doc.save(str(section_path))
    assert table_cells.extract_docx_table_cells(section_path) == []


def test_pdf_extraction_does_not_apply_unrelated_page_units_to_a_table(tmp_path: Path) -> None:
    cells = _write_pdf_table_fixture(tmp_path / "table_cells.pdf")
    amount_cell = next(cell for cell in cells if cell.row_label == "Cycleway" and cell.col_index == 1)
    assert amount_cell.unit_scale == 1000
    assert table_cells.verify_cell_citation(250000, "Cycleway", cells, col_header="Amount", table_id="pdf_p1_t1")[0]
    assert not table_cells.verify_cell_citation(250, "Cycleway", cells, col_header="Amount", table_id="pdf_p1_t1")[0]
    assert amount_cell.bbox is not None
    explicitly_scaled = _write_pdf_table_fixture(tmp_path / "table_cells_scaled.pdf", "Amount (GBP 000s)")
    assert table_cells.verify_cell_citation(
        250000, "Cycleway", explicitly_scaled, col_header="Amount (GBP 000s)", table_id="pdf_p1_t1"
    )[0]
    conflicting_scale = _write_pdf_table_fixture(tmp_path / "table_cells_conflict.pdf", "Amount (GBP)")
    assert next(cell for cell in conflicting_scale if cell.col_index == 1).unit_scale is None
    assert not table_cells.verify_cell_citation(
        250, "Cycleway", conflicting_scale, col_header="Amount (GBP)", table_id="pdf_p1_t1"
    )[0]
    currency_cell = _write_pdf_table_fixture(tmp_path / "table_cells_currency_conflict.pdf", "Amount", "GBP 250")
    assert next(cell for cell in currency_cell if cell.col_index == 1).unit_scale == 1000
    assert table_cells.verify_cell_citation(
        250000, "Cycleway", currency_cell, col_header="Amount", table_id="pdf_p1_t1"
    )[0]
    million_context = _write_pdf_table_fixture(
        tmp_path / "table_cells_million_context.pdf", "Amount (GBP)", "250", "Amounts in GBP millions"
    )
    assert next(cell for cell in million_context if cell.col_index == 1).unit_scale is None
    million_header = _write_pdf_table_fixture(
        tmp_path / "table_cells_million_header.pdf", "Amount (GBP m)", "2.99", "Financial report"
    )
    assert table_cells.verify_cell_citation(
        2_990_000, "Cycleway", million_header, col_header="Amount (GBP m)", table_id="pdf_p1_t1"
    )[0]
    unrelated = _write_pdf_table_fixture(
        tmp_path / "table_cells_unrelated_text.pdf", "Amount", "GBP 250", "Financial report",
        unrelated_text="Amounts in GBP thousands",
    )
    unrelated_cell = next(cell for cell in unrelated if cell.col_index == 1)
    assert unrelated_cell.unit_scale == 1
    assert table_cells.verify_cell_citation(250, "Cycleway", unrelated, col_header="Amount", table_id="pdf_p1_t1")[0]
    assert not table_cells.verify_cell_citation(
        250000, "Cycleway", unrelated, col_header="Amount", table_id="pdf_p1_t1"
    )[0]


def test_pdf_table_context_keeps_a_nearby_heading_across_an_intervening_paragraph() -> None:
    class PageText:
        def extract_words(self) -> list[dict[str, float | str]]:
            return [
                {"text": word, "x0": 10.0 + idx * 35, "x1": 38.0 + idx * 35, "top": 0.0, "bottom": 10.0}
                for idx, word in enumerate("Mayoral CIL receipts (£ millions)".split())
            ] + [
                {"text": word, "x0": 10.0 + idx * 40, "x1": 42.0 + idx * 40, "top": 15.0, "bottom": 25.0}
                for idx, word in enumerate("Financial summary".split())
            ]

    context = table_cells._pdf_table_context(PageText(), (10.0, 120.0, 250.0, 180.0))
    assert "Mayoral CIL receipts (£ millions)" in context
    assert "Financial summary" in context
    cells = table_cells._grid_to_cells(
        [["Project", "Amount (£)"], ["Cycleway", "2"]], 1, "pdf_context",
        unit_context=context, conflict_unit_context=context, table_context=context,
    )
    assert cells[1].row_label == "Cycleway"
    assert "Mayoral CIL" in cells[1].table_context
    assert cells[1].unit_scale is None

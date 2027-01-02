"""Regression tests for Layer 4/6 table cell extraction & citation verification."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from docx import Document
from scripts.extract_and_validate import validate_record
from scripts.extraction import table_cells
from tests.test_validator import _valid_base_record

SCHEMA = json.loads(Path("config/ifs_schema.json").read_text(encoding="utf-8"))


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


def test_validate_record_cell_level(tmp_path: Path) -> None:
    raw = tmp_path / "raw" / "E09000099"
    raw.mkdir(parents=True)
    hf = raw / "ifs_2025_26.html"
    hf.write_text("<table id='t1'><tr><th>Item</th><th>Retained</th><th>Receipts</th></tr><tr><td>Cycleway Fund</td><td>£50,000.00</td><td>£90,000.00</td></tr></table>", encoding="utf-8")
    rec = _valid_base_record()
    rec["source_documents"][0]["sha256"] = hashlib.sha256(hf.read_bytes()).hexdigest()
    for sec in ("cil_schedule_2_para_1", "s106_schedule_2_para_3"):
        for v in rec[sec].values():
            if isinstance(v, dict) and "amount_gbp" in v:
                v.update({"amount_gbp": None, "reporting_basis": "not_reported", "excludes_mayoral_cil": None})
                v["citation"].update({"source_url": "", "page_number": None, "verbatim_row_label": None})
    rec["cil_schedule_2_para_1"]["mayoral_cil_excluded_gbp"] = None
    rec["cil_schedule_2_para_1"]["total_unspent_borough_cil_gbp"] = None
    rec["transport_and_active_travel_pots"] = [{"funding_stream": "Borough_CIL", "category": "cycling_active_travel", "status": "allocated_unspent", "amount_gbp": 50000.0, "description": "Cycleway Fund", "source_table_type": "remaining_balance", "citation": {"source_url": rec["source_documents"][0]["url"], "page_number": "all", "table_id": "t1", "col_header": "Retained", "verbatim_row_label": "Cycleway Fund", "raw_cell_text": "£50,000.00"}}]
    ok, errs, warns = validate_record(rec, SCHEMA, audit_strict=True, raw_dir=tmp_path / "raw")
    assert ok and not errs and not warns, (errs, warns)
    bad = json.loads(json.dumps(rec))
    bad["transport_and_active_travel_pots"][0]["citation"]["raw_cell_text"] = "£90,000.00"
    ok_raw, errs_raw, _ = validate_record(bad, SCHEMA, audit_strict=True, raw_dir=tmp_path / "raw")
    assert not ok_raw and any("no cells matched" in e for e in errs_raw), errs_raw
    bad["transport_and_active_travel_pots"][0]["citation"] = {"source_url": rec["source_documents"][0]["url"], "page_number": "all", "verbatim_row_label": "Cycleway Fund", "raw_cell_text": "£50,000.00"}
    ok_only, errs_only, _ = validate_record(bad, SCHEMA, audit_strict=True, raw_dir=tmp_path / "raw")
    assert not ok_only and any("table-backed amount requires" in e for e in errs_only), errs_only

from __future__ import annotations

import json
from pathlib import Path

from scripts.extract_and_validate import validate_record
from scripts.extraction.semantic_linter import (
    classify_row_semantics,
    detect_malformed_years,
    lint_record_anomalies,
)


def test_classify_row_semantics_prefers_column_headers() -> None:
    s1 = classify_row_semantics("Borough CIL", col_header="In-year receipts 2025/26", table_ref="Cumulative table")
    assert s1["reporting_basis"] == "in_year" and s1["source_table_type"] == "in_year_receipts"
    assert not s1["is_mcil_or_tfl_passthrough"]
    assert classify_row_semantics("CIL", col_header="receipts 2025/26")["reporting_basis"] == "in_year"
    assert classify_row_semantics("CIL", col_header="expenditure for 2024-25")["reporting_basis"] == "in_year" and classify_row_semantics("CIL", col_header="Expenditure during 2024–25")["reporting_basis"] == "in_year"
    assert classify_row_semantics("CIL", col_header="Expenditure for the year ended 31 March 2026")["reporting_basis"] == "in_year"
    s_cum_flow = classify_row_semantics("CIL", col_header="Cumulative expenditure")
    assert s_cum_flow["source_table_type"] == "cumulative_spend" and classify_row_semantics("Expenditure", col_header="Total expenditure to date")["source_table_type"] == "cumulative_spend"
    assert classify_row_semantics("2025/26 — Retained from reported year", table_ref="Cumulative Strategic CIL")['reporting_basis'] == "in_year"
    assert classify_row_semantics("Total — Of which received in 2025/26", table_ref="Cumulative retained CIL")['reporting_basis'] == "in_year"
    s_cum_rec = classify_row_semantics("CIL", col_header="Total receipts to date")
    assert s_cum_rec["reporting_basis"] == "cumulative" and s_cum_rec["source_table_type"] == "cumulative_receipts" and classify_row_semantics("Cumulative receipts", col_header="Receipts", table_ref="In-year receipts 2025/26")["reporting_basis"] == "cumulative" and classify_row_semantics("Cumulative receipts", col_header="Receipts 2025/26")["reporting_basis"] == "cumulative"
    assert all(classify_row_semantics("Borough CIL", col_header=text, table_ref="Cumulative expenditure")["source_table_type"] == "cumulative_receipts" for text in ("Total CIL receipts since 2015", "Total CIL receipts from 1 April 2015 to 31 March 2026"))
    assert not classify_row_semantics("CIL", col_header="Borough CIL", table_ref="Borough CIL and Mayoral CIL")["is_mcil_or_tfl_passthrough"] and classify_row_semantics("Borough CIL", col_header="Borough CIL", table_ref="Borough CIL totals include Mayoral CIL")["is_mcil_or_tfl_passthrough"] is True and classify_row_semantics("Borough CIL", col_header="Borough CIL", table_ref="Borough CIL inclusive of Mayoral CIL")["is_mcil_or_tfl_passthrough"] is True and classify_row_semantics("Borough CIL", table_ref="Borough CIL plus Mayoral CIL")["is_mcil_or_tfl_passthrough"] is True
    assert classify_row_semantics("Receipts", col_header="Receipts")["source_table_type"] is None and classify_row_semantics("Receipts and expenditure", col_header="In-year receipts and expenditure 2025/26", table_ref="CIL receipts and expenditure 2025/26")["source_table_type"] is None and classify_row_semantics("Expenditure", table_ref="Receipts 2025/26")["source_table_type"] == "in_year_spend"
    assert classify_row_semantics("S106", col_header="Allocated, but not Spent in 2025/26")["source_table_type"] == "remaining_balance"
    assert classify_row_semantics("Transforming Fleet Street", col_header="Balance", table_ref="CIL allocation & spend")["source_table_type"] == "remaining_balance"
    assert classify_row_semantics(
        "Transforming Fleet Street",
        table_ref="Table 3: Details of CIL allocation & spend in 2025-26, 1(f), (h) and (j)",
    )["source_table_type"] is None
    s2 = classify_row_semantics("CIL funds", col_header="Closing Balance (all years retained)", table_ref="Table 2")
    assert s2["reporting_basis"] == "cumulative" and s2["source_table_type"] == "remaining_balance"
    assert classify_row_semantics("Admin expenses", col_header="Reg 61 5%", table_ref="Table 3")["is_reg61_admin"] is True
    assert classify_row_semantics("Remittance", col_header="Mayoral CIL (MCIL2)", table_ref="Table 4")["is_mcil_or_tfl_passthrough"] is True
    assert all(classify_row_semantics(text)["is_mcil_or_tfl_passthrough"] for text in ("Mayor's CIL", "Mayor’s Community Infrastructure Levy", "MCIL 2", "Crossrail funding", "Elizabeth Line funding", "Crossrail payment", "Elizabeth Line payments", "Crossrail payment to TfL", "Elizabeth Line payments to TfL", "Crossrail remittance to TfL", "Crossrail remitted to TfL", "Elizabeth Line remittance to TfL", "CIL payment to TfL", "CIL payments to Transport for London", "Total CIL excluding Mayoral CIL except MCIL2", "Total CIL excluding all levies except Mayoral CIL"))
    assert all(not classify_row_semantics(text)["is_mcil_or_tfl_passthrough"] for text in ("Total CIL receipts excluding Mayoral CIL", "Mayoral CIL is excluded from Borough CIL totals"))
    assert all(not classify_row_semantics(text)["is_mcil_or_tfl_passthrough"] for text in ("Total CIL excluding Mayoral CIL and MCIL2", "Total CIL excluding MCIL1, MCIL2", "Total Borough CIL except Mayoral CIL", "Total receipts including non-Mayoral CIL"))

def test_detect_malformed_years_catches_westminster_and_avoids_fps() -> None:
    sample = "Clawback deadline 2152; 2278-03-31; target year 3541; end date 01/04/4046; 31 March 2199; year ending 2201"
    assert detect_malformed_years(sample) == [2152, 2278, 3541, 4046, 2199, 2201]
    clean = "Allocated £2,152 for ref 21/2152/FUL in 2025/26, 31 March 2026, year ending 2025/26, may 2152, expiry 2028-03-31"
    assert detect_malformed_years(clean) == []

def test_validate_record_emits_h15_anomalies() -> None:
    schema = json.loads(Path("config/ifs_schema.json").read_text(encoding="utf-8"))
    record = {
        "lpa_code": "E09000033",
        "lpa_name": "Westminster",
        "reporting_year": "2025/26",
        "compliance_status": "published_on_time",
        "source_documents": [],
        "cil_schedule_2_para_1": {
            "mayoral_cil_excluded_gbp": 0.0,
            "total_unspent_borough_cil_gbp": None,
            "para_1b_receipts_in_year": {
                "amount_gbp": 1000.0,
                "reporting_basis": "in_year",
                "excludes_mayoral_cil": True,
                "citation": {
                    "source_url": "https://example.gov.uk/wcc.pdf",
                    "page_number": 5,
                    "table_ref": "Table 2; expiry 2152",
                    "col_header": "Cumulative Closing Balance",
                    "verbatim_row_label": "CIL receipts",
                },
            },
        },
        "s106_schedule_2_para_3": {},
        "transport_and_active_travel_pots": [
            {
                "funding_stream": "S106",
                "category": "cycling_active_travel",
                "status": "allocated_unspent",
                "amount_gbp": 5000.0,
                "clawback_deadline": "2055-03-31",
                "source_table_type": "retained_balance",
                "citation": {
                    "source_url": "https://example.gov.uk/wcc.pdf",
                    "page_number": 37,
                    "col_header": "Clawback deadline 2278",
                    "verbatim_row_label": "Westminster scheme",
                },
            }
        ],
        "reconciliation_checks": {"arithmetic_passed": True, "needs_human_review": False, "flags": ["1l_not_split"]},
    }
    anomalies = lint_record_anomalies(record)
    assert any("2152" in a for a in anomalies)
    assert any("2278" in a for a in anomalies)
    ok, errs, _ = validate_record(record, schema, audit_strict=True)
    assert not ok
    assert any("[H1.5]" in e and "2152" in e for e in errs), errs
    assert any("[H1.5]" in e and "2278" in e for e in errs), errs

def test_lint_record_anomalies_mcil_and_basis_precedence() -> None:
    record = {"reporting_year": "2025/26",
        "cil_schedule_2_para_1": {
            "para_1a_demand_notices_issued": {
                "amount_gbp": 100.0, "reporting_basis": "in_year", "excludes_mayoral_cil": False,
                "citation": {"verbatim_row_label": "Includes Borough CIL and Mayoral CIL"},
            },
            "para_1b_receipts_in_year": {
                "amount_gbp": 500.0, "reporting_basis": "cumulative", "excludes_mayoral_cil": True,
                "citation": {"table_ref": "Cumulative table", "col_header": "Gross allocations 2025/26", "verbatim_row_label": "Mayoral CIL receipts"},
            },
            "para_1c_applied": {
                "amount_gbp": None, "reporting_basis": "not_reported",
                "citation": {"verbatim_row_label": "Pending MCIL reconciliation"},
            },
            "para_1d_prior_receipts_allocated_in_year": {
                "amount_gbp": 250.0, "reporting_basis": "in_year", "citation": {"table_ref": "Cumulative table", "verbatim_row_label": "Allocated"},
            },
            "para_1e_expenditure_in_year": {
                "amount_gbp": 120.0, "reporting_basis": "in_year", "excludes_mayoral_cil": False, "citation": {"table_ref": "Receipts 2025/26", "col_header": "Receipts 2024/25", "verbatim_row_label": "CIL receipts 2023/24"},
            },
        },
        "s106_schedule_2_para_3": {"para_3b_received_in_year": {"amount_gbp": 100.0, "reporting_basis": "in_year", "citation": {"verbatim_row_label": "Expenditure"}}, "para_3f_spent_in_year": {"amount_gbp": None, "reporting_basis": "not_reported", "citation": {"col_header": "Cumulative expenditure", "table_ref": "Receipts 2023/24"}}},
        "transport_and_active_travel_pots": [
            {"clawback_deadline": "2055-03-31", "description": "Transport for London pass-through cycling fund", "citation": {"verbatim_row_label": "Scheme A"}},
            {"funding_stream": "MCIL2", "citation": {"verbatim_row_label": "Crossrail levy"}}, "not-a-dict",
            {"status": "allocated_unspent", "source_table_type": "remaining_balance", "citation": {"col_header": "Cumulative receipts", "verbatim_row_label": "Scheme B"}},
            {"status": "unallocated", "citation": {"verbatim_row_label": "Expenditure"}},
            {"citation": {"verbatim_row_label": "Reg 61 administrative expenses"}},
            {"description": "Regulation 61 administrative expenses", "citation": {"verbatim_row_label": "Transport project"}},
        ],
    }
    issues = lint_record_anomalies(record)
    assert not any("2055" in i or "para_1a_demand_notices_issued" in i or "para_1c_applied" in i for i in issues)
    assert any("cil.para_1b_receipts_in_year" in i and "MCIL" in i for i in issues) and any("pot[0]" in i and "MCIL" in i for i in issues) and any("pot[1]" in i and "MCIL" in i for i in issues), issues
    assert any("cil.para_1b_receipts_in_year" in i and "gross_allocation" in i for i in issues) and any("cil.para_1b_receipts_in_year" in i and "cumulative figures" in i for i in issues), issues
    assert any("cil.para_1d_prior_receipts_allocated_in_year" in i and "-> 'cumulative'" in i for i in issues), issues
    assert any("cil.para_1e_expenditure_in_year" in i and "expects spend" in i and "in_year_receipts" in i for i in issues) and any("cil.para_1e_expenditure_in_year" in i and "reporting_year" in i for i in issues) and any("s106.para_3b_received_in_year" in i and "in_year_spend" in i for i in issues) and any("cil.para_1e_expenditure_in_year" in i and "MCIL" in i for i in issues), issues
    assert any("pot[3]" in i and "cumulative_receipts" in i for i in issues) and any("pot[4]" in i and "in_year_spend" in i for i in issues) and not any("s106.para_3f_spent_in_year" in i for i in issues), issues
    assert any("pot[5]" in i and "Reg 61" in i for i in issues) and any("pot[6]" in i and "Reg 61" in i for i in issues), issues
    assert lint_record_anomalies({"transport_and_active_travel_pots": 1}) == []
    assert classify_row_semantics("Mayoral CIL is excluded except £100,000")["is_mcil_or_tfl_passthrough"] is True

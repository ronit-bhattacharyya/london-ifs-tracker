"""Unit & adversarial regression tests for Story H1 validator & Story H2 schema."""

from __future__ import annotations

import copy
import hashlib
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
import scripts.extract_and_validate as validator_module
from scripts.extract_and_validate import (
    _amount_appears_on_page,
    _amount_in_pound_million_cell,
    _city_amount_in_cited_row,
    _expected_funding_stream_for_raw,
    _expected_measure_for_raw,
    _greenwich_transport_amount_in_prose,
    _richmond_cil_balance_after_placeholders,
    extract_docx_pages_with_table_breaks,
    main,
    validate_record,
)
from scripts.extract_and_validate import validate_record as _validate_record
from scripts.publication_provenance import is_verified_main_ifs_source


def validate_record_without_source_audit(*args: Any, **kwargs: Any) -> tuple[bool, list[str], list[str]]:
    """Isolate schema/business-rule tests from source audit setup explicitly."""
    kwargs.setdefault("require_raw_dir", False)
    return _validate_record(*args, **kwargs)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((REPO_ROOT / "config" / "ifs_schema.json").read_text(encoding="utf-8"))
TEST_PUBLICATION_BYTES = b"Synthetic Westminster 2025/26 Infrastructure Funding Statement source."
TEST_PUBLICATION_SHA256 = hashlib.sha256(TEST_PUBLICATION_BYTES).hexdigest()


@pytest.fixture
def publication_raw_dir(tmp_path: Path) -> Path:
    raw_dir = tmp_path / "raw"
    source_path = raw_dir / "E09000033" / "ifs_2025_26.html"
    source_path.parent.mkdir(parents=True)
    source_path.write_bytes(TEST_PUBLICATION_BYTES)
    manifest = {
        "E09000033": {
            "status": "downloaded",
            "bytes_written": len(TEST_PUBLICATION_BYTES),
            "url": "https://www.westminster.gov.uk/ifs-2025-26.html",
            "final_url": "https://www.westminster.gov.uk/ifs-2025-26.html",
            "sha256": TEST_PUBLICATION_SHA256,
            "local_path": "raw/E09000033/ifs_2025_26.html",
            "file_type": "html",
        }
    }
    (raw_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return raw_dir


@pytest.fixture(autouse=True)
def use_synthetic_publication_sources(publication_raw_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(validator_module, "DEFAULT_RAW_DIR", publication_raw_dir)


def test_raw_expected_funding_stream_respects_ncil_and_headline_fields() -> None:
    assert _expected_funding_stream_for_raw({}, "cil.para_1l_iii_retained_in_year_ncil") == "Neighbourhood_CIL"
    assert _expected_funding_stream_for_raw({}, "cil.para_1l_iv_retained_prior_ncil") == "Neighbourhood_CIL"
    assert _expected_funding_stream_for_raw({}, "cil.mayoral_cil_excluded_gbp") == "Mayoral_CIL"
    assert _expected_funding_stream_for_raw({}, "cil.para_1b_receipts_in_year") == "Borough_CIL"
    assert _expected_funding_stream_for_raw({}, "s106.para_3f_spent_in_year") == "S106"
    assert _expected_funding_stream_for_raw({"funding_stream": "S278"}, "pot[0]") == "S278"
    assert _expected_measure_for_raw("cil.para_1a_demand_notices_issued") == "demand_notices"
    assert _expected_measure_for_raw("s106.para_3b_received_in_year") == "receipts"
    assert _expected_measure_for_raw("cil.para_1l_i_retained_in_year_strategic") == "retained"
@pytest.mark.parametrize(
    ("amount", "page_text"),
    [
        (2_414_985.83, "£2,414,985.83 b) the total amount of receipts"),
        (23_168_759.0, "£23,168,759 b) the total amount of receipts"),
        (83_691_381.0, "£83,691,381 b) summary details are provided below"),
        (187_304.0, "June 2025 187,304.00"),
        (650_937.70, "1,050,664.17 650,937.70"),
        (173_239.01, "Phase 2 173,239.01"),
    ],
)
def test_amount_verifier_accepts_exact_source_amount_contexts(amount: float, page_text: str) -> None:
    assert _amount_appears_on_page(amount, page_text)


@pytest.mark.parametrize(
    ("amount", "page_text"),
    [
        (2.41, "£2.41 b"),
        (9_610_624.46, "CIL Outstanding Balance - 9,610,624.46"),
        (9_610_624.46, "CIL Outstanding Balance £(9,610,624.46)"),
    ],
)
def test_amount_verifier_rejects_scaled_or_negative_lookalikes(amount: float, page_text: str) -> None:
    assert not _amount_appears_on_page(amount, page_text)


def test_amount_verifier_accepts_printed_million_cell_with_row_and_unit_header() -> None:
    page_text = "2025/26 £m Section 106 Income 1.509 Section 106 Expenditure 0.603"
    assert _amount_in_pound_million_cell(1_509_000.0, "Section 106 Income", page_text, "2025/26")
    assert _amount_in_pound_million_cell(603_000.0, "Section 106 Expenditure", page_text, "2025/26")
    assert not _amount_in_pound_million_cell(603_000.0, "Section 106 Income", page_text, "2025/26")
    assert not _amount_in_pound_million_cell(1_509_000.0, "Other income", page_text, "2025/26")
    assert not _amount_in_pound_million_cell(1_509_500.0, "Section 106 Income", page_text, "2025/26")
    assert not _amount_in_pound_million_cell(
        1_509_000.0,
        "Section 106 Income",
        "2024/25 £m Section 106 Income 1.509",
        "2025/26",
    )
    two_reporting_years = "2024/25 £m Section 106 Income 1.234 2025/26 £m Section 106 Income 1.509"
    assert _amount_in_pound_million_cell(1_509_000.0, "Section 106 Income", two_reporting_years, "2025/26")
    assert not _amount_in_pound_million_cell(1_509_000.0, "Section 106 Income", two_reporting_years, "2024/25")


def test_amount_verifier_accepts_printed_million_prose_precision() -> None:
    assert _amount_appears_on_page(200_000.0, "retained at year end: £0.200m")


@pytest.mark.parametrize(
    ("amount", "label", "page_text", "expected"),
    [
        (
            108_023.0,
            "Cycling improvements to cycling facilities, including Cycle paths, Training and the Greenwich Town Centre Liveable Neighbourhood scheme (£108,023)",
            "Cycling improvements to cycling facilities, including Cycle paths, Training and the Greenwich Town Centre Liveable Neighbourhood scheme (£108,023)",
            True,
        ),
        (
            225_402.0,
            "Traffic Orders 2025/26 (£225,402) – The design and delivery of Traffic Orders across the borough including CPZ and junction redesign",
            "Traffic Orders 2025/26 (£225,402) – The design and delivery of Traffic Orders across the borough including CPZ and junction redesign",
            True,
        ),
        (108_023.0, "Strategic CIL (£108,023)", "Strategic CIL (£108,023)", False),
    ],
)
def test_greenwich_parenthesized_prose_exception_requires_exact_source_row(
    amount: float, label: str, page_text: str, expected: bool
) -> None:
    assert _greenwich_transport_amount_in_prose(amount, label, page_text) is expected


def test_richmond_balance_exception_requires_the_exact_row_and_amount() -> None:
    page = "CIL Outstanding Balance - - 9,610,624.46 * Years 1-3"
    assert _richmond_cil_balance_after_placeholders(9_610_624.46, "CIL Outstanding Balance", page)
    assert not _richmond_cil_balance_after_placeholders(
        9_610_624.46, "Other CIL balance", page
    )
    assert not _richmond_cil_balance_after_placeholders(
        9_610_624.45, "CIL Outstanding Balance", page
    )


def test_bromley_docx_citations_match_manifest_and_page_locators() -> None:
    record = json.loads((REPO_ROOT / "parsed" / "E09000006.json").read_text(encoding="utf-8"))
    manifest = json.loads((REPO_ROOT / "raw" / "manifest.json").read_text(encoding="utf-8"))
    source = manifest["E09000006"]
    raw_path = REPO_ROOT / source["local_path"]
    assert source["sha256"] == "b62f6c9caa854abd6c4a1be36f8794588a2db27cd1c1ff62840eaca921dca3fa"
    assert record["source_documents"][0]["sha256"] == source["sha256"]
    assert record["source_documents"][0]["local_path"] == source["local_path"]

    if raw_path.is_file():
        assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == source["sha256"]
        pages = extract_docx_pages_with_table_breaks(raw_path)
        assert len(pages) == 16
        assert pages[3].startswith("Bromley became a Community Infrastructure Levy")
        assert "iii) The amount CIL collected and that had not been spent" in pages[11]
        assert "£58,402.07" in pages[10]
        assert "£55,892.99" in pages[11]

    expected_scalar_pages = {
        "para_1a_demand_notices_issued": 7,
        "para_1b_receipts_in_year": 7,
        "para_1c_prior_receipts_unallocated": 7,
        "para_1d_prior_receipts_allocated_in_year": 7,
        "para_1e_expenditure_in_year": 7,
        "para_1f_allocated_not_spent": 8,
        "para_1g_iii_admin_expenses": 9,
        "para_1l_i_retained_in_year_strategic": 10,
    }
    for key, page_number in expected_scalar_pages.items():
        assert record["cil_schedule_2_para_1"][key]["citation"]["page_number"] == page_number
    expected_s106_pages = {
        "para_3a_secured_in_year": 12,
        "para_3b_received_in_year": 12,
        "para_3c_prior_received_unallocated": 12,
        "para_3e_allocated_not_spent": 13,
        "para_3f_spent_in_year": 13,
        "para_3i_total_retained_end_of_year": 15,
    }
    for key, page_number in expected_s106_pages.items():
        assert record["s106_schedule_2_para_3"][key]["citation"]["page_number"] == page_number

    pots = record["transport_and_active_travel_pots"]
    expected_pot_pages = [6, 6, 14, 6, 6, 6, 6, 6, 6, 10, 14, 14]
    assert record["reconciliation_checks"]["needs_human_review"] is True
    assert len(pots) == 12
    assert [pot["citation"]["page_number"] for pot in pots] == expected_pot_pages
    assert all(pot["citation"]["table_ref"] and pot["citation"]["verbatim_row_label"] for pot in pots)
    assert any(
        flag.startswith("BROMLEY_DOCX_PAGE_LOCATORS_VERIFIED:")
        for flag in record["reconciliation_checks"]["flags"]
    )


def test_havering_gross_s106_allocations_are_not_labeled_unspent() -> None:
    import hashlib

    from pypdf import PdfReader

    record = json.loads((REPO_ROOT / "parsed" / "E09000016.json").read_text(encoding="utf-8"))
    expected = {
        "Bikeability Training": 50_000.0,
        "Cycle Parking Improvements at Hornchurch Station": 20_751.9,
    }
    pots = {
        pot["citation"]["verbatim_row_label"]: pot
        for pot in record["transport_and_active_travel_pots"]
    }
    manifest = json.loads((REPO_ROOT / "raw" / "manifest.json").read_text(encoding="utf-8"))
    source = manifest["E09000016"]
    raw_path = REPO_ROOT / source["local_path"]
    for label, amount in expected.items():
        pot = pots[label]
        assert pot["amount_gbp"] == amount
        assert pot["status"] == "unverified"
    north_street = pots["North Street Cycle Parking"]
    assert north_street["amount_gbp"] == 15_480.15
    assert north_street["status"] == "allocated_unspent"
    assert north_street["citation"]["page_number"] == 18
    assert record["reconciliation_checks"]["needs_human_review"] is True
    assert record["reconciliation_checks"]["arithmetic_passed"] is False
    assert record["reconciliation_checks"]["s106_retained_sum_diff_gbp"] is None
    assert any(
        flag.startswith("TRANSPORT_POT_ROWS_SOURCE_AUDITED_2027_01_02:")
        for flag in record["reconciliation_checks"]["flags"]
    )
    if not raw_path.is_file():
        pytest.skip("SHA-matched council raw files are unavailable in this CI checkout")
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == source["sha256"]
    pages = PdfReader(str(raw_path)).pages
    page_12, page_14, page_17, page_18 = (
        pages[index - 1].extract_text() or "" for index in (12, 14, 17, 18)
    )

    for label, amount in expected.items():
        pot = pots[label]
        assert label in page_12 and f"{amount:,.2f}" in page_12
        assert label in page_17 or label in page_18
    assert "North Street Cycle Parking" in page_18
    assert "15,480.15" in page_18
    assert "36,064.18" in page_14
    assert "5,920.00" in page_14


def test_wandsworth_balham_gross_allocation_does_not_claim_a_ward() -> None:
    from pypdf import PdfReader

    record = json.loads((REPO_ROOT / "parsed" / "E09000032.json").read_text(encoding="utf-8"))
    pot = next(
        item
        for item in record["transport_and_active_travel_pots"]
        if item["citation"]["verbatim_row_label"] == "South Battersea & Balham — Balham Safer Streets"
    )
    assert pot["status"] == "unverified"
    assert pot["source_table_type"] == "gross_allocation"
    assert pot["amount_gbp"] == 370_000.0
    assert pot["ward"] is None

    manifest = json.loads((REPO_ROOT / "raw" / "manifest.json").read_text(encoding="utf-8"))
    source = manifest["E09000032"]
    raw_path = REPO_ROOT / source["local_path"]
    assert record["source_documents"][0]["sha256"] == source["sha256"]
    assert pot["citation"]["source_url"] == source["url"]
    if raw_path.is_file():
        assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == source["sha256"]
        page_8 = " ".join((PdfReader(str(raw_path)).pages[7].extract_text() or "").split())
        assert "South Battersea & Balham" in page_8
        assert "Balham Safer Streets 370,000.00" in page_8


def test_rbkc_pot_rows_can_be_retrieved_with_aggregate_gap_preserved() -> None:
    import hashlib

    from pypdf import PdfReader

    record = json.loads((REPO_ROOT / "parsed" / "E09000020.json").read_text(encoding="utf-8"))
    recon = record["reconciliation_checks"]
    assert recon["needs_human_review"] is True
    assert recon["arithmetic_passed"] is False
    assert recon["s106_retained_sum_diff_gbp"] == 45_492.0
    assert any(
        flag.startswith("RBKC_TRANSPORT_POT_ROWS_SOURCE_AUDITED_2027_01_02:")
        for flag in recon["flags"]
    )
    pot = record["transport_and_active_travel_pots"][5]
    assert pot["amount_gbp"] == 26_000.0
    assert pot["status"] == "allocated_unspent"
    assert pot["citation"]["page_number"] == 16
    assert pot["citation"]["verbatim_row_label"] == "SH17 Highways and Transport: Speed Humps on Oxford Gardens"
    manifest = json.loads((REPO_ROOT / "raw" / "manifest.json").read_text(encoding="utf-8"))
    source = manifest["E09000020"]
    raw_path = REPO_ROOT / source["local_path"]
    assert record["source_documents"][0]["sha256"] == source["sha256"]
    assert pot["citation"]["source_url"] == source["url"]
    if raw_path.is_file():
        assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == source["sha256"]
        pages = PdfReader(str(raw_path)).pages
        page_16, page_28, page_29 = (pages[index - 1].extract_text() or "" for index in (16, 28, 29))
        normalized_page_16 = " ".join(page_16.split())
        assert "SH17 Highways and Transport: Speed Humps on Oxford Gardens" in normalized_page_16
        assert "26,000" in normalized_page_16
        assert "7,310,684" in page_28
        assert "2,347,674" in page_28
        assert "4,963,010" in page_28


def test_richmond_total_balance_is_printed_after_prior_period_placeholders() -> None:
    import hashlib

    from pypdf import PdfReader

    manifest = json.loads((REPO_ROOT / "raw" / "manifest.json").read_text(encoding="utf-8"))
    source = manifest["E09000027"]
    raw_path = REPO_ROOT / source["local_path"]
    if not raw_path.is_file():
        pytest.skip("SHA-matched council raw files are unavailable in this CI checkout")
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == source["sha256"]
    page_2 = PdfReader(str(raw_path)).pages[1].extract_text() or ""
    assert "CIL Outstanding Balance - - 9,610,624.46" in " ".join(page_2.split())
    assert _richmond_cil_balance_after_placeholders(
        9_610_624.46, "CIL Outstanding Balance", page_2
    )


def test_city_rows_with_empty_table_cells_pass_strict_raw_audit() -> None:
    import hashlib
    import re
    from decimal import Decimal

    record = json.loads((REPO_ROOT / "parsed" / "E09000001.json").read_text(encoding="utf-8"))
    manifest = json.loads((REPO_ROOT / "raw" / "manifest.json").read_text(encoding="utf-8"))
    source = manifest["E09000001"]
    raw_path = REPO_ROOT / source["local_path"]
    if not raw_path.is_file():
        pytest.skip("SHA-matched council raw files are unavailable in this CI checkout")
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == source["sha256"]
    from pypdf import PdfReader

    pages = PdfReader(str(raw_path)).pages
    page_37 = pages[36].extract_text() or ""
    page_38 = pages[37].extract_text() or ""
    page_38_flat = " ".join(page_38.split())
    assert "25/00223/FULEIA" in page_37
    continuation_rows = {
        "A10 Improvement Works Contribution": 1_200_000.0,
        "Cycle Hire Contribution": 90_000.0,
        "Cycling Parking Contribution": 32_000.0,
    }
    for label, amount in continuation_rows.items():
        pot = next(
            item
            for item in record["transport_and_active_travel_pots"]
            if item["amount_gbp"] == amount
        )
        citation = pot["citation"]
        assert citation["page_number"] == 38
        assert "25/00223/FULEIA" in citation["verbatim_row_label"]
        assert label in page_38_flat and f"{amount:,.0f}" in page_38_flat
        assert not _city_amount_in_cited_row(amount, citation["verbatim_row_label"], page_38)
        assert _city_amount_in_cited_row(
            amount,
            citation["verbatim_row_label"],
            f"{page_37}\n{page_38}",
        )

    table_3 = [" ".join(line.split()) for line in (pages[14].extract_text() or "").splitlines()]
    for pot in record["transport_and_active_travel_pots"][:6]:
        row_label = pot["citation"]["verbatim_row_label"]
        row = next(line for line in table_3 if row_label in line)
        printed_amounts = [Decimal(value.replace(",", "")) for value in re.findall(r"£([\d,]+\.\d{2})", row)]
        assert printed_amounts and printed_amounts[-1] == Decimal(str(pot["amount_gbp"]))
    ok, errors, _ = validate_record(
        record,
        SCHEMA,
        audit_strict=True,
        raw_dir=REPO_ROOT / "raw",
        manifest=manifest,
    )
    assert ok, errors


def test_city_row_matcher_requires_the_exact_cited_row() -> None:
    source_rows = [
        (
            10_077_715.47,
            "1(e). The total amount of CIL expenditure for the reported year",
            "1(e). The total amount of CIL expenditure for the reported year £10,077,715.47 -",
        ),
        (
            14_000.0,
            "24/00504/FULL — Cycling Parking Contribution £14,000",
            "24/00504/FULL\n- - - - Cycling Parking Contribution £14,000 -",
        ),
    ]
    for amount, label, page_text in source_rows:
        assert _city_amount_in_cited_row(amount, label, page_text)
        assert not _city_amount_in_cited_row(amount, "Different cited row", page_text)

    assert _city_amount_in_cited_row(
        14_000.0,
        "Cycling Parking Contribution",
        "Cycling Parking Contribution £14,000 -",
    )
    assert not _city_amount_in_cited_row(
        14_000.0,
        "24/00504/FULL — Cycling Parking Contribution £14,000",
        "24/09999/FULL\nCycling Parking Contribution £14,000 -",
    )
    assert not _city_amount_in_cited_row(
        14_000.0,
        "24/00504/FULL — Cycling Parking Contribution £14,000",
        "24/09999/FULL\nUnrelated text\nSeparate text\nCycling Parking Contribution £14,000 -",
    )
    assert _city_amount_in_cited_row(
        14_000.0,
        "Cycling Parking Contribution",
        "24/00504/FULL\nCycling Parking Contribution £14,000 -",
        planning_ref="24/00504/FULL",
    )
    assert not _city_amount_in_cited_row(
        14_000.0,
        "Cycling Parking Contribution",
        "24/09999/FULL\nCycling Parking Contribution £14,000 -",
        planning_ref="24/00504/FULL",
    )
    assert not _city_amount_in_cited_row(
        14_000.0,
        "Cycling Parking Contribution",
        "Cycling Parking Contribution\nDescription only\nMore description\n£14,000 -",
    )
    two_rows_for_one_application = (
        "24/01262/FULMAJ\n"
        "Cycle Hire Contribution £120,000\n"
        "LTSJB - Contribution £617,315"
    )
    assert _city_amount_in_cited_row(
        120_000.0,
        "24/01262/FULMAJ — Cycle Hire Contribution £120,000",
        two_rows_for_one_application,
    )
    assert not _city_amount_in_cited_row(
        617_315.0,
        "24/01262/FULMAJ — Cycle Hire Contribution £120,000",
        two_rows_for_one_application,
    )


def _money(
    amount: float | None,
    basis: str = "in_year",
    label: str = "Printed row",
    page: int | str = 1,
    *,
    excl_mcil: bool | None = True,
    table_ref: str | None = "Table 1",
    is_derived: bool | None = None,
    derivation_note: str | None = None,
) -> dict[str, Any]:
    cit: dict[str, Any] = {
        "source_url": "https://example.gov.uk/ifs-2025-26.pdf",
        "page_number": page if amount is not None else None,
        "table_ref": table_ref,
        "verbatim_row_label": label if amount is not None else None,
    }
    cit.update({"source_url": ""} if amount is None else {"table_id": "table1", "col_header": "Amount", "raw_cell_text": f"£{amount:,.2f}"})
    obj: dict[str, Any] = {
        "amount_gbp": amount,
        "reporting_basis": basis if amount is not None else "not_reported",
        "excludes_mayoral_cil": excl_mcil if amount is not None else None,
        "citation": cit,
    }
    if is_derived is not None:
        obj["is_derived"] = is_derived
    if derivation_note is not None:
        obj["derivation_note"] = derivation_note
    return obj


def _valid_base_record() -> dict[str, Any]:
    return {
        "lpa_code": "E09000033",
        "lpa_name": "Westminster",
        "reporting_year": "2025/26",
        "compliance_status": "published_on_time",
        "publication_date": "2026-12-15",
        "source_documents": [
            {
                "url": "https://www.westminster.gov.uk/ifs-2025-26.html",
                "file_type": "html",
                "sha256": TEST_PUBLICATION_SHA256,
                "local_path": "raw/E09000033/ifs_2025_26.html",
                "doc_role": "main_ifs",
                "reporting_year": "2025/26",
            }
        ],
        "cil_schedule_2_para_1": {
            "para_1a_demand_notices_issued": _money(1_200_000.0, "in_year", "Demand notices"),
            "para_1b_receipts_in_year": _money(1_000_000.0, "in_year", "Total CIL receipts"),
            "para_1c_prior_receipts_unallocated": _money(200_000.0, "cumulative", "Prior unallocated CIL"),
            "para_1e_expenditure_in_year": _money(300_000.0, "in_year", "Total CIL expenditure"),
            "para_1f_allocated_not_spent": _money(
                500_000.0,
                "cumulative",
                "CIL receipts, whenever collected, allocated but not spent during the reported year",
            ),
            "para_1g_iii_admin_expenses": _money(50_000.0, "in_year", "Admin expenses (5%)"),
            "para_1l_i_retained_in_year_strategic": _money(600_000.0, "in_year", "Retained strategic in-year"),
            "para_1l_ii_retained_prior_strategic": _money(400_000.0, "cumulative", "Retained strategic prior years"),
            "para_1l_iii_retained_in_year_ncil": _money(150_000.0, "in_year", "Retained NCIL in-year"),
            "para_1l_iv_retained_prior_ncil": _money(100_000.0, "cumulative", "Retained NCIL prior years"),
            "mayoral_cil_excluded_gbp": 700_000.0,
            "mayoral_cil_excluded_gbp_citation": {
                "source_url": "https://example.gov.uk/ifs-2025-26.pdf",
                "page_number": 1,
                **{"table_id": "table1", "col_header": "Amount", "raw_cell_text": "£700,000.00"},
                "table_ref": "Table 1",
                "verbatim_row_label": "Mayoral CIL excluded £700,000.00",
            },
            "total_unspent_borough_cil_gbp": 1_250_000.0,
            "total_unspent_borough_cil_gbp_citation": {
                "source_url": "https://example.gov.uk/ifs-2025-26.pdf",
                "page_number": 1,
                **{"table_id": "table1", "col_header": "Amount", "raw_cell_text": "£1,250,000.00"},
                "table_ref": "Table 1",
                "verbatim_row_label": "Total unspent Borough CIL £1,250,000.00",
            },
            "ncil_open_bidding_window": null_or_str(None),
        },
        "s106_schedule_2_para_3": {
            "para_3a_secured_in_year": _money(2_000_000.0, "in_year", "Secured S106", excl_mcil=None),
            "para_3b_received_in_year": _money(900_000.0, "in_year", "Received S106", excl_mcil=None),
            "para_3c_prior_received_unallocated": _money(500_000.0, "cumulative", "Prior unallocated S106", excl_mcil=None),
            "para_3e_allocated_not_spent": _money(1_500_000.0, "cumulative", "Total allocated unspent at year-end", excl_mcil=None),
            "para_3f_spent_in_year": _money(400_000.0, "in_year", "Spent S106", excl_mcil=None),
            "para_3i_total_retained_end_of_year": _money(2_000_000.0, "cumulative", "Total retained S106", excl_mcil=None),
        },
        "transport_and_active_travel_pots": [
            {
                "funding_stream": "S106",
                "category": "cycling_active_travel",
                "status": "allocated_unspent",
                "source_table_type": "remaining_balance",
                "amount_gbp": 250_000.0,
                "description": "Segregated cycleway along High Road.",
                "citation": {
                    "source_url": "https://example.gov.uk/ifs-2025-26.pdf",
                    "page_number": 1,
                    **{"table_id": "table4", "col_header": "Unspent", "raw_cell_text": "£250,000.00"},
                    "table_ref": "Table 4",
                    "verbatim_row_label": "High Road Segregated Cycleway",
                },
            }
        ],
        "reconciliation_checks": {
            "arithmetic_passed": True,
            "needs_human_review": False,
            "flags": [],
        },
    }


def _unknown_date_record() -> dict[str, Any]:
    record = _valid_base_record()
    record["compliance_status"] = "published_date_unknown"
    record["publication_date"] = None
    return record


def null_or_str(val: str | None) -> str | None:
    return val


@pytest.mark.parametrize("quarantined", [False, True])
def test_incomplete_pot_citation_fails_even_when_quarantined(quarantined: bool) -> None:
    rec = _valid_base_record()
    rec["transport_and_active_travel_pots"][0]["citation"]["page_number"] = None
    rec["reconciliation_checks"]["needs_human_review"] = quarantined

    ok, errors, warnings = validate_record(rec, SCHEMA, audit_strict=True)
    assert not ok
    assert any("pot[0]: incomplete citation" in error for error in errors)

def test_published_without_known_date_is_valid_but_cannot_assert_a_date() -> None:
    rec = _unknown_date_record()
    ok, errors, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert ok, errors

    rec["publication_date"] = "2026-12-29"
    ok, errors, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert not ok
    assert any("publication_date" in error for error in errors)

    rec["publication_date"] = None
    rec["source_documents"] = []
    ok, errors, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert not ok
    assert any("source_documents" in error for error in errors)


@pytest.mark.parametrize(
    ("field", "value"),
    [("url", ""), ("sha256", ""), ("sha256", "g" * 64), ("local_path", ""),
     ("local_path", "../outside.pdf"), ("local_path", "raw/borough/../../outside.pdf")],
)
def test_unknown_publication_date_requires_recorded_provenance(field: str, value: str) -> None:
    rec = _unknown_date_record()
    rec["source_documents"][0][field] = value
    ok, errors, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert not ok
    assert any("source_documents" in error for error in errors)


def test_timed_publication_status_requires_date_and_matches_deadline() -> None:
    rec = _valid_base_record()
    rec["publication_date"] = None
    ok, errors, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert not ok
    assert any("published_on_time requires an ISO publication_date" in error for error in errors)

    rec["publication_date"] = "2027-01-01"
    ok, errors, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert not ok
    assert any("requires compliance_status published_late" in error for error in errors)

    rec["compliance_status"] = "published_late"
    rec["publication_date"] = "2026-12-31"
    ok, errors, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert not ok
    assert any("requires compliance_status published_on_time" in error for error in errors)

    rec["compliance_status"] = "published_on_time"
    rec["publication_date"] = "2026-03-31"
    ok, errors, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert not ok
    assert any("before the end of reporting year" in error for error in errors)

    rec["publication_date"] = "2026-04-01"
    ok, errors, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert ok, errors


def test_unknown_date_source_binds_manifest_record_to_local_bytes(tmp_path: Path) -> None:
    payload = b"Westminster 2025/26 Infrastructure Funding Statement"
    digest = hashlib.sha256(payload).hexdigest()
    url = "https://www.westminster.gov.uk/ifs.pdf"
    local_path = "raw/E09000033/ifs.pdf"
    doc = {
        "url": url,
        "doc_role": "main_ifs",
        "reporting_year": "2025/26",
        "sha256": digest,
        "local_path": local_path,
        "file_type": "pdf",
    }
    manifest_entry = {
        "status": "downloaded",
        "bytes_written": len(payload),
        "url": url,
        "final_url": url,
        "sha256": digest,
        "local_path": local_path,
        "file_type": "pdf",
    }
    source_file = tmp_path / "raw" / "E09000033" / "ifs.pdf"
    source_file.parent.mkdir(parents=True, exist_ok=True)
    source_file.write_bytes(payload)
    assert is_verified_main_ifs_source(
        doc, "E09000033", "westminster.gov.uk", "2025/26", manifest_entry, tmp_path / "raw"
    )
    yearless_doc = dict(doc)
    yearless_doc.pop("reporting_year")
    assert not is_verified_main_ifs_source(
        yearless_doc, "E09000033", "westminster.gov.uk", "2025/26", manifest_entry, tmp_path / "raw"
    )
    source_file.write_bytes(b"tampered document")
    assert not is_verified_main_ifs_source(
        doc, "E09000033", "westminster.gov.uk", "2025/26", manifest_entry, tmp_path / "raw"
    )
    source_file.unlink()
    assert not is_verified_main_ifs_source(
        doc, "E09000033", "westminster.gov.uk", "2025/26", manifest_entry, tmp_path / "raw"
    )


@pytest.mark.parametrize("status", ["published_on_time", "published_late", "published_date_unknown"])
def test_all_published_statuses_require_present_hash_matched_source_bytes(
    status: str, publication_raw_dir: Path
) -> None:
    record = _valid_base_record()
    record["compliance_status"] = status
    record["publication_date"] = None if status == "published_date_unknown" else "2026-12-15"
    source_path = publication_raw_dir / "E09000033" / "ifs_2025_26.html"
    source_path.unlink()

    ok, errors, _ = _validate_record(record, SCHEMA, audit_strict=True, raw_dir=publication_raw_dir)

    assert not ok
    assert any("local source bytes" in error for error in errors)


def test_clean_record_and_story_h2_schema_extensions() -> None:
    rec = _valid_base_record()
    rec["cil_schedule_2_para_1"]["para_1l_ii_retained_prior_strategic"]["is_derived"] = True
    rec["cil_schedule_2_para_1"]["para_1l_ii_retained_prior_strategic"]["derivation_note"] = (
        "£1,000,000 cumulative - £600,000 in-year = £400,000 prior-only"
    )
    ok, errs, warns = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert ok is True, errs
    assert warns == []

    # Invalid source_table_type enum value must be rejected by JSON Schema
    bad = copy.deepcopy(rec)
    bad["transport_and_active_travel_pots"][0]["source_table_type"] = "made_up_table_type"
    ok_bad, errs_bad, _ = validate_record_without_source_audit(bad, SCHEMA, audit_strict=True)
    assert ok_bad is False
    assert any("Schema error" in e for e in errs_bad)


def test_h1_1_catches_issue_34_mcil_4pct_admin_coincidence_and_reg61_cap() -> None:
    """#34 / #129 / #84: Barking & Dagenham 5% BCIL + 4% MCIL admin fee leak."""
    rec = _valid_base_record()
    rec["cil_schedule_2_para_1"]["para_1b_receipts_in_year"]["amount_gbp"] = 1_040_978.03
    rec["cil_schedule_2_para_1"]["mayoral_cil_excluded_gbp"] = 730_630.68
    rec["cil_schedule_2_para_1"]["para_1g_iii_admin_expenses"]["amount_gbp"] = 81_274.14
    rec["cil_schedule_2_para_1"]["para_1g_iii_admin_expenses"]["excludes_mayoral_cil"] = True

    # MCIL contamination and a statutory admin cap breach must fail the normal CI gate.
    ok_default, errs_default, warns_default = validate_record_without_source_audit(rec, SCHEMA, audit_strict=False)
    assert ok_default is False
    assert any("5% BCIL + 4% MCIL" in e for e in errs_default)
    assert any("exceeds Reg 61 5% cap" in e for e in errs_default)

    ok_strict, errs_strict, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert ok_strict is False
    assert any("5% BCIL + 4% MCIL" in e for e in errs_strict)


def test_h1_2_strict_requires_field_level_citations_for_headline_amounts() -> None:
    rec = _valid_base_record()
    rec["cil_schedule_2_para_1"].pop("total_unspent_borough_cil_gbp_citation")
    ok, errors, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert ok is False
    assert any("total_unspent_borough_cil_gbp" in error and "field-level citation" in error for error in errors)


def test_audit_strict_requires_raw_dir_for_source_cell_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    ok, errors, _ = _validate_record(_valid_base_record(), SCHEMA, audit_strict=True)
    assert ok is False
    assert any("audit_strict requires raw_dir" in error for error in errors)

    monkeypatch.setattr(
        sys,
        "argv",
        ["extract_and_validate.py", "--parsed-dir", str(REPO_ROOT / "parsed"), "--schema", str(REPO_ROOT / "config" / "ifs_schema.json"), "--audit-strict"],
    )
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "mutator,expected_substring",
    [
        # #78: OPDC ringfenced unspent admin > expenditure
        (
            lambda r: (
                r["cil_schedule_2_para_1"]["para_1e_expenditure_in_year"].update({"amount_gbp": 0.0}),
                r["cil_schedule_2_para_1"]["para_1g_iii_admin_expenses"].update({"amount_gbp": 3_075.17}),
            ),
            "exceeds cil.para_1e_expenditure_in_year",
        ),
        # #77: Croydon in-year retained (1l_i + 1l_iii) > 1b + 1000
        (
            lambda r: (
                r["cil_schedule_2_para_1"]["para_1b_receipts_in_year"].update({"amount_gbp": 3_706_696.73}),
                r["cil_schedule_2_para_1"]["para_1l_i_retained_in_year_strategic"].update({"amount_gbp": 3_191_111.08}),
                r["cil_schedule_2_para_1"]["para_1l_iii_retained_in_year_ncil"].update({"amount_gbp": 1_576_630.00}),
                r["cil_schedule_2_para_1"].update({"total_unspent_borough_cil_gbp": 5_267_741.08}),
            ),
            "In-year retained CIL",
        ),
        # #84: Partial 1(l) sum > total_unspent + 1000 (when 1l_ii is null)
        (
            lambda r: (
                r["cil_schedule_2_para_1"].update({"para_1l_ii_retained_prior_strategic": _money(None)}),
                r["cil_schedule_2_para_1"].update({"total_unspent_borough_cil_gbp": 500_000.0}),
            ),
            "Partial para_1l sum",
        ),
        # Circular 3(i) == 3(e) while 3(c) is null without flag
        (
            lambda r: (
                r["s106_schedule_2_para_3"].update({"para_3c_prior_received_unallocated": _money(None, excl_mcil=None)}),
                r["s106_schedule_2_para_3"]["para_3e_allocated_not_spent"].update({"amount_gbp": 13_895_680.69}),
                r["s106_schedule_2_para_3"]["para_3i_total_retained_end_of_year"].update({"amount_gbp": 13_895_680.69}),
            ),
            "Circular S106 para_3i == para_3e",
        ),
        # excludes_mayoral_cil == false without explicit flag
        (
            lambda r: r["cil_schedule_2_para_1"]["para_1a_demand_notices_issued"].update({"excludes_mayoral_cil": False}),
            "excludes_mayoral_cil=false",
        ),
    ],
)
def test_h1_1_statutory_invariants(mutator: Any, expected_substring: str) -> None:
    rec = _valid_base_record()
    mutator(rec)
    ok, errs, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert ok is False
    assert any(expected_substring in e for e in errs), errs


def test_raw_dir_rejects_amounts_missing_from_fixed_source_and_docx_table_breaks(tmp_path: Path) -> None:
    """A fixed HTML source checks exact cells, SHA-256, editorial brackets, and DOCX page breaks."""
    raw_dir = tmp_path / "raw"
    lpa_raw = raw_dir / "E09000033"
    lpa_raw.mkdir(parents=True, exist_ok=True)
    rec = _valid_base_record()
    for section_name in ("cil_schedule_2_para_1", "s106_schedule_2_para_3"):
        for value in rec[section_name].values():
            if isinstance(value, dict):
                citation = value.get("citation", value)
                if isinstance(citation, dict) and citation.get("page_number") is not None:
                    citation["page_number"] = "table1"
    rec["transport_and_active_travel_pots"][0]["citation"]["page_number"] = "table4"
    # Keep source bytes independent from the record so altered claims cannot rewrite the fixture.
    rows = [
        ("Demand notices", "£1,200,000.00"),
        ("Total CIL receipts", "£1,000,000.00"),
        ("Borough CIL component", "£1,200,000.00"),
        ("Borough CIL adjustment", "£500,000.00"),
        ("Borough CIL derived component", "£375,000.00"),
        ("NCIL derived component", "£125,000.00"),
        ("Prior unallocated CIL", "£200,000.00"),
        ("Total CIL expenditure", "£300,000.00"),
        ("CIL receipts, whenever collected, allocated but not spent during the reported year", "£500,000.00"),
        ("Admin expenses (5%)", "£50,000.00"),
        ("Retained strategic in-year", "£600,000.00"),
        ("Retained strategic prior years", "£400,000.00"),
        ("Retained NCIL in-year", "£150,000.00"),
        ("Retained NCIL prior years", "£100,000.00"),
        ("Mayoral CIL excluded £700,000.00", "£700,000.00"),
        ("Total unspent Borough CIL £1,250,000.00", "£1,250,000.00"),
        ("Secured S106", "£2,000,000.00"),
        ("Received S106", "£900,000.00"),
        ("Prior unallocated S106", "£500,000.00"),
        ("Total allocated unspent at year-end", "£1,500,000.00"),
        ("Spent S106", "£400,000.00"),
        ("Total retained S106", "£2,000,000.00"),
    ]
    table = "<table id='table1'><tr><th>Row</th><th>Amount</th></tr>" + "".join(f"<tr><td>{label}</td><td>{amount}</td></tr>" for label, amount in rows) + "</table>"
    html_content = "<html><body>" + table + "<table id='table4'><tr><th>Project</th><th>Unspent</th></tr><tr><td>High Road Segregated Cycleway</td><td>£250,000.00</td></tr></table></body></html>"
    html_file = lpa_raw / "ifs_2025_26.html"
    html_file.write_text(html_content, encoding="utf-8")
    sha = hashlib.sha256(html_file.read_bytes()).hexdigest()

    source_doc = rec["source_documents"][0]
    source_doc.update(
        url="https://www.westminster.gov.uk/ifs-2025-26.html",
        file_type="html",
        sha256=sha,
        local_path="raw/E09000033/ifs_2025_26.html",
    )

    def replace_source_urls(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "source_url" and item:
                    value[key] = source_doc["url"]
                else:
                    replace_source_urls(item)
        elif isinstance(value, list):
            for item in value:
                replace_source_urls(item)

    replace_source_urls(rec)
    manifest = {
        "E09000033": {
            "status": "downloaded",
            "bytes_written": html_file.stat().st_size,
            "url": source_doc["url"],
            "final_url": source_doc["url"],
            "sha256": sha,
            "local_path": source_doc["local_path"],
            "file_type": "html",
        }
    }

    ok_clean, errs_clean, _ = _validate_record(rec, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest)
    assert ok_clean is True, errs_clean
    wrong_measure = copy.deepcopy(rec)
    demand_notices = wrong_measure["cil_schedule_2_para_1"]["para_1a_demand_notices_issued"]
    demand_notices["amount_gbp"] = 300_000.0
    demand_notices["citation"].update(
        verbatim_row_label="Total CIL expenditure", raw_cell_text="£300,000.00"
    )
    ok_measure, measure_errors, _ = _validate_record(
        wrong_measure, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest
    )
    assert not ok_measure
    assert any(
        "para_1a_demand_notices_issued" in error and "expected_measure='demand_notices'" in error
        for error in measure_errors
    ), measure_errors
    mayoral_html_content = (
        "<html><body>"
        + table.replace("<table id='table1'>", "<table id='table1'><caption>Mayoral CIL receipts (£)</caption>")
        + "<table id='table4'><tr><th>Project</th><th>Unspent</th></tr><tr><td>High Road Segregated Cycleway</td><td>£250,000.00</td></tr></table></body></html>"
    )
    html_file.write_text(mayoral_html_content, encoding="utf-8")
    mayoral_headline = copy.deepcopy(rec)
    mayoral_sha = hashlib.sha256(html_file.read_bytes()).hexdigest()
    mayoral_headline["source_documents"][0]["sha256"] = mayoral_sha
    mayoral_manifest = copy.deepcopy(manifest)
    mayoral_manifest["E09000033"]["sha256"] = mayoral_sha
    ok_mayoral, mayoral_errors, _ = _validate_record(
        mayoral_headline, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=mayoral_manifest
    )
    assert ok_mayoral is False
    assert any("cil.para_1a_demand_notices_issued" in error and "expected_funding_stream='Borough_CIL'" in error for error in mayoral_errors), mayoral_errors
    assert any(
        "cil.total_unspent_borough_cil_gbp" in error and "expected_funding_stream='Borough_CIL'" in error
        for error in mayoral_errors
    ), mayoral_errors
    html_file.write_text(html_content, encoding="utf-8")
    wrong_status_column = copy.deepcopy(rec)
    wrong_status_pot = wrong_status_column["transport_and_active_travel_pots"][0]
    wrong_status_pot["status"] = "unallocated"
    wrong_status_pot["source_table_type"] = "remaining_balance"
    wrong_status_pot["citation"]["col_header"] = "Spent (£)"
    ok_status, status_errors, _ = _validate_record(
        wrong_status_column, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest
    )
    assert ok_status is False
    assert any("column header 'Spent (£)' conflicts with reported status='unallocated'" in error for error in status_errors)
    ok_status_non_strict, status_errors_non_strict, status_warnings_non_strict = _validate_record(
        wrong_status_column, SCHEMA, raw_dir=raw_dir, manifest=manifest
    )
    assert ok_status_non_strict is False
    assert any("column header 'Spent (£)' conflicts with reported status='unallocated'" in error for error in status_errors_non_strict)
    assert not any("column header 'Spent (£)' conflicts" in warning for warning in status_warnings_non_strict)
    missing = copy.deepcopy(rec)
    missing["cil_schedule_2_para_1"]["para_1a_demand_notices_issued"]["citation"] = {k: v for k, v in missing["cil_schedule_2_para_1"]["para_1a_demand_notices_issued"]["citation"].items() if k not in {"table_id", "col_header", "raw_cell_text"}}
    assert any("non-derived amount requires" in error for error in _validate_record(missing, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest)[1])

    # An unprinted/fabricated amount fails the exact cell check unless it has a valid derivation.
    fab = copy.deepcopy(rec)
    fab["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]["amount_gbp"] = 3_670_085.96
    ok_fab, errs_fab, _ = _validate_record(fab, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest)
    assert ok_fab is False
    assert any("cell mismatch" in e and "expected £3,670,085.96" in e for e in errs_fab)

    # A derived amount must not bypass raw verification with a note lacking arithmetic.
    fab["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]["is_derived"] = True
    fab["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]["derivation_note"] = "Derived from Table 2 allocations minus spend"
    ok_der, errs_der, _ = _validate_record(fab, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest)
    assert ok_der is False
    assert any("explicit, valid arithmetic formula" in e for e in errs_der)

    # A valid, printed-component formula succeeds only when it matches the reported amount.
    derived = copy.deepcopy(rec)
    derived["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]["is_derived"] = True
    derived["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]["derivation_note"] = (
        "£1,200,000.00 - £700,000.00 = £500,000.00 (Borough CIL component less Mayoral CIL excluded £700,000.00)"
    )
    source_url = derived["source_documents"][0]["url"]
    derived["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]["derivation_components"] = [
        {
            "amount_gbp": 1_200_000.0,
            "funding_stream": "Borough_CIL",
            "citation": {
                "source_url": source_url, "page_number": "table1", "table_ref": "Table 1",
                "verbatim_row_label": "Borough CIL component", "table_id": "table1",
                "col_header": "Amount", "raw_cell_text": "£1,200,000.00",
            },
        },
        {
            "amount_gbp": 700_000.0,
            "funding_stream": "Mayoral_CIL",
            "citation": {
                "source_url": source_url, "page_number": "table1", "table_ref": "Table 1",
                "verbatim_row_label": "Mayoral CIL excluded £700,000.00", "table_id": "table1",
                "col_header": "Amount", "raw_cell_text": "£700,000.00",
            },
        },
    ]
    # The Borough operand is cell-bound and arithmetic is valid, but the £700,000
    # operand is explicitly a Mayoral cell and cannot be used in a Borough CIL result.
    ok_formula, errs_formula, _ = _validate_record(derived, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest)
    assert ok_formula is False
    assert any("derived component (£700,000.00) funding_stream 'Mayoral_CIL' is not allowed" in e for e in errs_formula), errs_formula

    ncil_derived = copy.deepcopy(rec)
    ncil_derived["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]["is_derived"] = True
    ncil_derived["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]["derivation_note"] = (
        "£375,000.00 + £125,000.00 = £500,000.00 (Borough CIL derived component plus NCIL derived component)"
    )
    ncil_derived["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]["derivation_components"] = [
        {
            "amount_gbp": 375_000.0,
            "funding_stream": "Borough_CIL",
            "citation": {
                "source_url": source_url, "page_number": "table1", "table_ref": "Table 1",
                "verbatim_row_label": "Borough CIL derived component", "table_id": "table1",
                "col_header": "Amount", "raw_cell_text": "£375,000.00",
            },
        },
        {
            "amount_gbp": 125_000.0,
            "funding_stream": "Neighbourhood_CIL",
            "citation": {
                "source_url": source_url, "page_number": "table1", "table_ref": "Table 1",
                "verbatim_row_label": "NCIL derived component", "table_id": "table1",
                "col_header": "Amount", "raw_cell_text": "£125,000.00",
            },
        },
    ]
    ok_ncil_formula, errs_ncil_formula, _ = _validate_record(
        ncil_derived, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest
    )
    assert ok_ncil_formula is True, errs_ncil_formula

    # An equal-valued Borough CIL adjustment cannot stand in for a different
    # operand row named by the derivation note.
    noncanonical = copy.deepcopy(ncil_derived)
    noncanonical_amount = noncanonical["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]
    noncanonical_amount["amount_gbp"] = 1_000_000.0
    noncanonical_amount["derivation_note"] = (
        "£500,000.00 + £500,000.00 = £1,000,000.00 "
        "(Borough CIL derived component plus Borough CIL derived component)"
    )
    noncanonical_amount["derivation_components"] = [
        {
            "amount_gbp": 500_000.0,
            "funding_stream": "Borough_CIL",
            "citation": {
                "source_url": source_url, "page_number": "table1", "table_ref": "Table 1",
                "verbatim_row_label": "Borough CIL adjustment", "table_id": "table1",
                "col_header": "Amount", "raw_cell_text": "£500,000.00",
            },
        },
        {
            "amount_gbp": 500_000.0,
            "funding_stream": "Borough_CIL",
            "citation": {
                "source_url": source_url, "page_number": "table1", "table_ref": "Table 1",
                "verbatim_row_label": "Borough CIL adjustment", "table_id": "table1",
                "col_header": "Amount", "raw_cell_text": "£500,000.00",
            },
        },
    ]
    ok_noncanonical, errs_noncanonical, _ = _validate_record(
        noncanonical, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest
    )
    assert not ok_noncanonical
    assert any("citation must bind the stated row" in error for error in errs_noncanonical), errs_noncanonical

    # 2. Editorial brackets [...] inside verbatim_row_label are rejected
    ed = copy.deepcopy(rec)
    ed["s106_schedule_2_para_3"]["para_3i_total_retained_end_of_year"]["citation"]["verbatim_row_label"] = (
        "Total retained S106 [NOTE: printed £0.00]"
    )
    ok_ed, errs_ed, _ = _validate_record(ed, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest)
    assert ok_ed is False
    assert any("editorial commentary" in e for e in errs_ed)

    # 3. SHA-256 mismatch against manifest.json is caught
    bad_manifest = {"E09000033": {"sha256": "f" * 64, "local_path": "raw/E09000033/ifs_2025_26.html"}}
    ok_sha, errs_sha, _ = _validate_record(rec, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=bad_manifest)
    assert ok_sha is False
    assert any("SHA-256 mismatch vs raw/manifest.json" in e for e in errs_sha)

    # Citation URLs must resolve to their own verified document, without a fallback.
    wrong_url = copy.deepcopy(rec)
    wrong_url["cil_schedule_2_para_1"]["para_1b_receipts_in_year"]["citation"]["source_url"] = (
        "https://example.gov.uk/other-document.pdf"
    )
    ok_url, errs_url, _ = _validate_record(wrong_url, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest)
    assert ok_url is False
    assert any("source_url does not match a verified source document" in error for error in errs_url)

    # 4. Absolute and parent-traversal paths cannot escape the configured raw tree.
    escaped = copy.deepcopy(rec)
    escaped["source_documents"][0]["local_path"] = str(tmp_path / "outside.html")
    Path(escaped["source_documents"][0]["local_path"]).write_text("outside", encoding="utf-8")
    ok_escape, errs_escape, _ = _validate_record(
        escaped, SCHEMA, audit_strict=True, raw_dir=raw_dir, manifest=manifest
    )
    assert ok_escape is False
    assert any("escapes configured raw directory" in e for e in errs_escape)

    # 5. DOCX <w:lastRenderedPageBreak/> inside <w:tbl> splits table rows across pages 1 and 2
    docx_path = tmp_path / "table_break.docx"
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    doc_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <w:document xmlns:w="{w_ns}">
      <w:body>
        <w:tbl>
          <w:tr><w:tc><w:p><w:r><w:t>Row on Page One £111,111.00</w:t></w:r></w:p></w:tc></w:tr>
          <w:tr><w:tc><w:p><w:r><w:lastRenderedPageBreak/><w:t>Row on Page Two £222,222.00</w:t></w:r></w:p></w:tc></w:tr>
        </w:tbl>
      </w:body>
    </w:document>"""
    with zipfile.ZipFile(docx_path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)
    pages = extract_docx_pages_with_table_breaks(docx_path)
    assert len(pages) == 2
    assert "111,111.00" in pages[1] and "222,222.00" not in pages[1]
    assert "222,222.00" in pages[2]


def test_h1_3_reporting_basis_vs_phrasing_linter() -> None:
    """#131: 'cumulative' on 'Of this amount' / 'during 2025/26' is flagged; mixed-basis 3i=3c+3e is flagged."""
    rec = _valid_base_record()
    rec["s106_schedule_2_para_3"]["para_3e_allocated_not_spent"]["reporting_basis"] = "cumulative"
    rec["s106_schedule_2_para_3"]["para_3e_allocated_not_spent"]["citation"]["verbatim_row_label"] = (
        "Of this amount £1,500,000 was not spent during the reported year"
    )
    rec["s106_schedule_2_para_3"]["para_3i_total_retained_end_of_year"]["is_derived"] = True
    ok, errs, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert ok is False
    assert any("[H1.3] s106.para_3e_allocated_not_spent" in e for e in errs)
    assert any("sums cumulative para_3c" in e for e in errs)


def test_h1_4_cross_pot_lifecycle_collision_and_source_table_type() -> None:
    """#43 / #132: Same project in allocated_unspent & spent_in_year, or gross_allocation tagged unspent."""
    rec = _valid_base_record()
    rec["transport_and_active_travel_pots"] = [
        {
            "funding_stream": "Borough_CIL",
            "category": "healthy_streets_public_realm",
            "status": "allocated_unspent",
            "source_table_type": "gross_allocation",
            "amount_gbp": 1_000_000.0,
            "description": "Strategic CIL allocated for Pavement Pledge.",
            "citation": {
                "source_url": "https://example.gov.uk/ifs-2025-26.pdf",
                "page_number": 13,
                "table_ref": "Strategic CIL Allocations",
                "verbatim_row_label": "2. £1,000,000 Pavement Pledge",
            },
        },
        {
            "funding_stream": "Borough_CIL",
            "category": "healthy_streets_public_realm",
            "status": "spent_in_year",
            "source_table_type": "in_year_spend",
            "amount_gbp": 1_000_000.0,
            "description": "Strategic CIL spent on Pavement Pledge.",
            "citation": {
                "source_url": "https://example.gov.uk/ifs-2025-26.pdf",
                "page_number": 15,
                "table_ref": "Strategic CIL Expenditure",
                "verbatim_row_label": "3. £1,000,000 Pavement Pledge",
            },
        },
    ]
    ok, errs, _ = validate_record_without_source_audit(rec, SCHEMA, audit_strict=True)
    assert ok is False
    assert any("pavement pledge" in e and "both spendable" in e for e in errs), errs
    assert any("source_table_type='gross_allocation'" in e for e in errs), errs


def test_unsupported_table_extraction_fails_closed_for_structured_citations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_dir = tmp_path / "raw"
    source_path = raw_dir / "E09000033" / "unsupported.docx"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(source_path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Infrastructure Funding Statement 2025/26</w:t></w:r></w:p>"
            "</w:body></w:document>",
        )
    digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
    url = "https://www.westminster.gov.uk/ifs-2025-26.docx"
    source = {
        "url": url, "file_type": "docx", "sha256": digest,
        "local_path": "raw/E09000033/unsupported.docx", "doc_role": "main_ifs",
        "reporting_year": "2025/26",
    }
    manifest = {
        "E09000033": {
            **source, "status": "downloaded", "bytes_written": source_path.stat().st_size,
            "final_url": url,
        }
    }
    record = _valid_base_record()
    record["source_documents"] = [source]

    def bind_docx_citations(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in list(value.items()):
                if key == "source_url" and item:
                    value[key] = url
                elif key == "page_number" and item is not None:
                    value[key] = 1
                else:
                    bind_docx_citations(item)
        elif isinstance(value, list):
            for item in value:
                bind_docx_citations(item)

    bind_docx_citations(record)
    monkeypatch.setattr(validator_module, "load_cells_for_document", lambda *args, **kwargs: [])
    ok_staging, errors_staging, warnings_staging = validator_module.validate_record(
        record, SCHEMA, raw_dir=raw_dir, manifest=manifest
    )
    assert ok_staging is False
    assert any("no cell for table_id" in error for error in errors_staging)
    assert not any("no cell for table_id" in warning for warning in warnings_staging)
    ok_strict, errors_strict, _ = validator_module.validate_record(
        record, SCHEMA, raw_dir=raw_dir, manifest=manifest, audit_strict=True
    )
    assert ok_strict is False
    assert any("no cell for table_id" in error for error in errors_strict)

    derived = copy.deepcopy(record)
    derived_amount = derived["cil_schedule_2_para_1"]["para_1b_receipts_in_year"]
    derived_amount["is_derived"] = True
    derived_amount["derivation_note"] = "£500,000 + £500,000 = £1,000,000"
    ok_derived, errors_derived, _ = validator_module.validate_record(
        derived, SCHEMA, raw_dir=raw_dir, manifest=manifest
    )
    assert not ok_derived
    assert any("each derived operand requires one explicit derivation_components citation" in error for error in errors_derived)

    derived["reconciliation_checks"]["needs_human_review"] = True
    _, errors_quarantined, warnings_quarantined = validator_module.validate_record(
        derived, SCHEMA, raw_dir=raw_dir, manifest=manifest
    )
    assert any("each derived operand requires one explicit derivation_components citation" in warning for warning in warnings_quarantined)
    assert not any("each derived operand requires one explicit derivation_components citation" in error for error in errors_quarantined)
    _, errors_quarantined_strict, _ = validator_module.validate_record(
        derived, SCHEMA, raw_dir=raw_dir, manifest=manifest, audit_strict=True
    )
    assert any("each derived operand requires one explicit derivation_components citation" in error for error in errors_quarantined_strict)


def test_complete_cell_citation_with_unknown_unit_scale_fails_non_strict_audit(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    source_path = raw_dir / "E09000033" / "ifs_2025_26.html"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        b"<html><body><table id='table1'><tr><th>Project</th><th>Amount</th></tr>"
        b"<tr><td>Demand notices</td><td>1200000</td></tr></table></body></html>"
    )
    source_path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    record = _valid_base_record()
    source = record["source_documents"][0]
    source.update(sha256=digest, local_path="raw/E09000033/ifs_2025_26.html")
    manifest = {
        "E09000033": {
            **source, "status": "downloaded", "bytes_written": len(content),
            "final_url": source["url"],
        }
    }
    target_citation = record["cil_schedule_2_para_1"]["para_1a_demand_notices_issued"]["citation"]
    target_citation.update(
        source_url=source["url"], page_number="table1", table_id="table1", col_header="Amount",
        raw_cell_text="1200000", verbatim_row_label="Demand notices",
    )

    def remove_other_cell_evidence(value: Any) -> None:
        if isinstance(value, dict):
            if value is not target_citation:
                for key in ("table_id", "col_header", "raw_cell_text"):
                    value.pop(key, None)
            for child in value.values():
                remove_other_cell_evidence(child)
        elif isinstance(value, list):
            for child in value:
                remove_other_cell_evidence(child)

    remove_other_cell_evidence(record)
    ok, errors, warnings = validator_module.validate_record(record, SCHEMA, raw_dir=raw_dir, manifest=manifest)
    assert not ok, (errors, warnings)
    assert any(
        "para_1a_demand_notices_issued" in error and "no exact numeric cell matched" in error
        for error in errors
    ), errors

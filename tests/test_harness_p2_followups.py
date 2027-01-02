"""Focused follow-up tests for PR #185 P2 review findings."""

from __future__ import annotations

import copy
import math
import urllib.parse
from typing import Any

import pytest
import scripts.geocode_pots as geocoder
from scripts.extract_and_validate import _amount_appears_on_page
from scripts.extract_and_validate import validate_record as _validate_record
from tests.test_properties import URL, _missing_rec, _rec


def validate_business_rules_without_source_audit(*args: Any, **kwargs: Any) -> tuple[bool, list[str], list[str]]:
    kwargs.setdefault("require_raw_dir", False)
    return _validate_record(*args, **kwargs)


def _nom_http(lat2: str = "51.5045") -> Any:
    def fake_http(url: str, timeout: int = 12) -> Any:
        if urllib.parse.urlparse(url).hostname == "nominatim.openstreetmap.org":
            return [{"lat": "51.5000", "lon": "-0.1000", "class": "highway", "type": "residential", "display_name": "A"}, {"lat": lat2, "lon": "-0.1000", "class": "highway", "type": "residential", "display_name": "B"}]
        return {"status": 200, "result": [{"admin_district": "Southwark", "admin_ward": "Faraday", "postcode": "SE17 1AA"}]}
    return fake_http


def test_missing_2025_26_publication_metadata_consistency() -> None:
    clean = _missing_rec()
    assert validate_business_rules_without_source_audit(clean, audit_strict=True) == (True, [], [])
    with_pub_date = copy.deepcopy(clean)
    with_pub_date["publication_date"] = "2026-12-15"
    assert not validate_business_rules_without_source_audit(with_pub_date, audit_strict=True)[0] and any("publication_date" in e for e in validate_business_rules_without_source_audit(with_pub_date, audit_strict=True)[1])
    bad_docs: Any
    for bad_docs in (
        "not-a-list", [{}],
        [{"url": URL, "file_type": "pdf", "sha256": "0" * 64, "local_path": "raw/E09000099/ifs.pdf", "doc_role": "main_ifs"}],
        [{"url": URL, "file_type": "pdf", "sha256": "0" * 64, "local_path": "raw/x.pdf"}],
        [{"url": URL, "file_type": "pdf", "sha256": "0" * 64, "local_path": "raw/x.pdf", "doc_role": "unknown"}],
        [{"url": URL, "file_type": ["pdf"], "sha256": "0" * 64, "local_path": "raw/x.pdf", "doc_role": "mhclg_csv"}],
        [{"url": URL, "file_type": "pdf", "sha256": "0" * 64, "local_path": "raw/x.pdf", "doc_role": {"role": "mhclg_csv"}}],
        [{"url": "ftp://bad", "file_type": "csv", "sha256": "0" * 64, "local_path": "raw/x.csv", "doc_role": "mhclg_csv"}],
        [{"url": URL, "file_type": "csv", "sha256": "not-a-sha", "local_path": "raw/x.csv", "doc_role": "mhclg_csv"}],
        [{"url": "http://[bad", "file_type": "csv", "sha256": "0" * 64, "local_path": "raw/x.csv", "doc_role": "mhclg_csv"}],
        [{"url": "http://:8000/x.csv", "file_type": "csv", "sha256": "0" * 64, "local_path": "raw/x.csv", "doc_role": "mhclg_csv"}],
        [{"url": "https://example.org:notaport/x.csv", "file_type": "csv", "sha256": "0" * 64, "local_path": "raw/x.csv", "doc_role": "mhclg_csv"}],
        [{"url": "https://bad host/x.csv", "file_type": "csv", "sha256": "0" * 64, "local_path": "raw/x.csv", "doc_role": "mhclg_csv"}],
        [{"url": URL, "file_type": "csv", "sha256": "0" * 64, "local_path": "raw/", "doc_role": "mhclg_csv"}],
        [{"url": URL, "file_type": "csv", "sha256": "0" * 64, "local_path": "raw/../etc/passwd", "doc_role": "mhclg_csv"}],
    ):
        bad = copy.deepcopy(clean)
        bad["source_documents"] = bad_docs
        assert not validate_business_rules_without_source_audit(bad, audit_strict=True)[0]
    with_discovery = copy.deepcopy(clean)
    with_discovery["source_documents"] = [{"url": URL, "file_type": "csv", "sha256": "0" * 64, "local_path": "raw/E09000099/mhclg.csv", "doc_role": "mhclg_csv"}]
    assert validate_business_rules_without_source_audit(with_discovery, audit_strict=True) == (True, [], [])


@pytest.mark.parametrize("key", ["mayoral_cil_excluded_gbp_citation", "total_unspent_borough_cil_gbp_citation"])
def test_missing_2025_26_explicitly_cleared_headline_citations(key: str) -> None:
    empty_cit = {"source_url": "", "page_number": None, "table_ref": None, "verbatim_row_label": None}
    for cleared in (None, dict(empty_cit)):
        rec = _missing_rec()
        rec["cil_schedule_2_para_1"][key] = cleared
        assert validate_business_rules_without_source_audit(rec, audit_strict=True) == (True, [], [])
    populated = _missing_rec()
    populated["cil_schedule_2_para_1"][key] = {"source_url": URL, "page_number": 3, "table_ref": "Table 1", "verbatim_row_label": "Headline total"}
    ok, errs, _ = validate_business_rules_without_source_audit(populated, audit_strict=True)
    assert not ok and any(key in e for e in errs)


@pytest.mark.parametrize(
    "path,value",
    [
        (("amount_gbp",), 0.0), (("amount_gbp",), 123.45), (("reporting_basis",), "in_year"),
        (("is_derived",), True), (("derivation_note",), "estimated"), (("excludes_mayoral_cil",), True),
        (("citation", "source_url"), URL), (("citation", "page_number"), 2),
        (("citation", "table_ref"), "Table 4"), (("citation", "verbatim_row_label"), "Printed row"),
        (("citation", "extra_gbp"), 1),
    ],
)
def test_missing_2025_26_single_field_mutation_isolation(path: tuple[str, ...], value: Any) -> None:
    rec = _missing_rec()
    assert validate_business_rules_without_source_audit(rec, audit_strict=True) == (True, [], [])
    target: dict[str, Any] = rec["cil_schedule_2_para_1"]["para_1b_receipts_in_year"]
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    ok, errs, _ = validate_business_rules_without_source_audit(rec, audit_strict=True)
    assert not ok and any("para_1b_receipts_in_year" in e for e in errs)


@pytest.mark.parametrize("phrase", ["TfL pass-through", "TfL pass\u2011through", "TfL pass \u2013 through", "TfL CIL pass-through", "pass-through to TfL", "Pass-through payment to TfL", "pass-through remittance from TfL", "CIL remitted to TfL", "CIL remittance to TfL", "Partially excluded TfL pass-through", "Does not exclude TfL pass-through", "TfL pass-through excluded in part", "TfL pass-through excluded from Borough CIL totals", "Elizabeth Line CIL", "Elizabeth Line levy"])
@pytest.mark.parametrize("stream", ["Borough_CIL", "S106"])
def test_mcil_tfl_passthrough_and_elizabeth_line_cil_rejected(phrase: str, stream: str) -> None:
    rec = _rec()
    rec["transport_and_active_travel_pots"][0]["funding_stream"], rec["transport_and_active_travel_pots"][0]["description"] = stream, f"Contribution for {phrase}"
    ok, errs, _ = validate_business_rules_without_source_audit(rec, audit_strict=True)
    assert not ok and any("Mayoral CIL contamination" in e for e in errs)


def test_generic_tfl_elizabeth_line_project_and_exclusion_wording() -> None:
    for ok_desc, ok_lbl in (
        ("TfL bus priority and cycle lane", "Total CIL receipts collected excluding Mayoral CIL"),
        ("Elizabeth Line station cycle parking", "Total CIL receipts not including Mayoral CIL"),
        ("TfL healthy streets scheme", "Total receipts (does not currently include Mayoral CIL)"),
        ("TfL station access", "Borough CIL expenditure including Crossrail station cycle parking"),
        ("TfL cycleway", "Total CIL receipts including interest and excluding Mayoral CIL"),
        ("TfL cycleway", "Total CIL receipts including interest, Mayoral CIL excluded"),
        ("TfL cycleway", "Total receipts including non-Mayoral CIL"),
        ("Borough cycling allocation (excluding TfL pass-through)", "Total CIL receipts including interest; Mayoral CIL is not part of this total"),
        ("Borough cycling allocation (excluding all TfL pass-through)", "Total CIL receipts (TfL pass-through excluded)"),
        ("Borough cycling allocation (TfL pass-through excluded)", "Total CIL receipts excluding Mayoral CIL"),
        ("TfL cycleway", "Borough CIL for Crossrail station capital projects"),
        ("TfL cycleway", "Crossrail stations accessibility improvements"),
        ("TfL cycleway", "Borough CIL funded Crossrail station access works costing £500,000"),
        ("TfL cycleway", "Borough CIL contributions spent on Crossrail station access"),
        ("TfL cycleway", "Total Borough CIL excluding MCIL; interest included in the total"),
        ("TfL cycleway", "Total Borough CIL excluding MCIL, with interest included in the total"),
        ("TfL cycleway", "Total Borough CIL excluding MCIL, with interest which is included in the total"),
        ("TfL cycleway", "Total Borough CIL excluding MCIL; interest earned £5,000. It is included in this total"),
        ("TfL cycleway", "Borough CIL for Crossrail station access works with funding of £1,000,000"),
        ("TfL cycleway", "Crossrail station funding from Borough CIL"),
        ("TfL cycleway", "Total Borough CIL excluding MCIL; however, it is not included in this total"),
        ("TfL pass-through excluded; interest is included in this pot", "Total Borough CIL excluding MCIL"),
        ("TfL pass-through excluded, with interest which is included in the total", "Total Borough CIL excluding MCIL"),
    ):
        clean = _rec()
        clean["transport_and_active_travel_pots"][0]["description"], clean["cil_schedule_2_para_1"]["para_1b_receipts_in_year"]["citation"]["verbatim_row_label"] = ok_desc, ok_lbl
        assert validate_business_rules_without_source_audit(clean, audit_strict=True) == (True, [], [])
    for bad_lbl in (
        "Total CIL receipts (including Mayoral CIL)", "Total Borough CIL incl. MCIL2", "Total receipts including Mayoral Community Infrastructure Levy",
        "Total receipts including Elizabeth Line levy", "Total CIL receipts (Mayoral CIL included)", "Mayoral CIL not excluded",
        "Total CIL receipts not exclusive of MCIL2", "Total CIL receipts including Crossrail receipts", "Total CIL receipts including Crossrail",
        "Total Borough CIL including Crossrail station levy receipts",
        "Total Borough CIL including Crossrail station: levy receipts £1,000",
        "Borough CIL total includes levy receipts remitted to TfL for Crossrail station",
        "Borough CIL including Crossrail station contributions and payments",
        "Borough CIL including Crossrail station £1.5m in levy receipts",
        "Borough CIL including Crossrail station grant to TfL",
        "Total Borough CIL including Crossrail station transfer",
        "Total Borough CIL including Crossrail station funding",
        "Borough CIL and Mayoral contributions from Crossrail station",
        "Total Borough CIL including Crossrail station amounts collected on behalf of the Mayor",
        "Total Borough CIL includes Crossrail station monies payable to the Mayor",
        "Total Borough CIL including Crossrail station amounts collected on behalf of TfL",
        "Total Borough CIL including Crossrail station surcharge",
        "Total Borough CIL excluding MCIL, which remains included in Borough CIL",
        "Contributions from Crossrail station are included in Borough CIL total",
        "Total Borough CIL excluding MCIL, but also included in this total",
        "Total excluding MCIL; it is included in this total",
        "Total Borough CIL excluding MCIL; its receipts are included in this total",
        "Total Borough CIL including Crossrail station £1,000 collected for the Mayor",
        "Total Borough CIL including £500,000 in surcharges collected on behalf of the Greater London Authority for Crossrail station",
        "Total Borough CIL excluding MCIL; however, it remains included in this total",
        "Total Borough CIL excluding MCIL. It remains included in this total",
        "Total CIL receipts excluding MCIL\nIt remains included in this total",
        "Total Borough CIL, MCIL excluded; it is included in this total",
        "Total Borough CIL, MCIL excluded\nIt is included in this total",
        "Total Borough CIL excluding MCIL; note: it is still included",
        "Total Borough CIL including Crossrail station £1,000,000 collected on behalf of Transport for London",
        "Total Borough CIL including £500,000 in surcharges for Crossrail station",
        "Total Borough CIL including Crossrail station allocations",
        "Funds from Crossrail station included in Borough CIL",
        "Total CIL receipts including Elizabeth Line contributions", "Total CIL receipts including Elizabeth Line",
        "Total CIL receipts excluding Mayoral CIL (which is included in the reported total)",
        "Total Borough CIL excluding MCIL2 " + ("supporting schedule detail " * 5) + "which is included in the reported total",
        "TfL pass-through not included in the administration subtotal but included in this pot",
        "Mayoral CIL excluded in part", "Total CIL receipts excluding Mayoral CIL only in part", "Total receipts not fully excluding Mayoral CIL", "Total receipts include not only Borough CIL but also Mayoral CIL",
        "Total unspent Borough CIL/MCIL2", "Total receipts including pass-through remittance from TfL", "Total CIL receipts including (Mayoral CIL)",
        "Total CIL receipts including Borough CIL, Mayoral CIL and interest",
        "Combined Borough and Mayoral CIL receipts",
        "Total CIL receipts including fees, excluding VAT, plus MCIL2",
        "Total CIL receipts excluding refunds and including Mayoral CIL",
        "Total unspent CIL (Borough CIL and MCIL2)", "Total Borough CIL plus MCIL2",
    ):
        bad = _rec()
        bad["cil_schedule_2_para_1"]["para_1b_receipts_in_year"]["excludes_mayoral_cil"], bad["cil_schedule_2_para_1"]["para_1b_receipts_in_year"]["citation"]["verbatim_row_label"] = True, bad_lbl
        ok, errs, _ = validate_business_rules_without_source_audit(bad, audit_strict=True)
        assert not ok and any("contradicts inclusion wording" in e for e in errs)
    bad_headline = _rec()
    bad_headline["cil_schedule_2_para_1"]["total_unspent_borough_cil_gbp_citation"]["verbatim_row_label"] = "Total unspent Borough CIL plus MCIL2"
    ok, errs, _ = validate_business_rules_without_source_audit(bad_headline, audit_strict=True)
    assert not ok and any("headline total citation contradicts" in e for e in errs)
    bad_pot_split = _rec()
    bad_pot_split["transport_and_active_travel_pots"][0]["description"] = "Cycling pot excluding"
    bad_pot_split["transport_and_active_travel_pots"][0]["citation"]["verbatim_row_label"] = "TfL pass-through receipts"
    ok, errs, _ = validate_business_rules_without_source_audit(bad_pot_split, audit_strict=True)
    assert not ok and any("tfl pass-through" in e for e in errs)
    split_tfl_phrase = _rec()
    split_tfl_phrase["transport_and_active_travel_pots"][0]["description"] = "TfL"
    split_tfl_phrase["transport_and_active_travel_pots"][0]["citation"]["verbatim_row_label"] = "pass-through receipts"
    ok, errs, _ = validate_business_rules_without_source_audit(split_tfl_phrase, audit_strict=True)
    assert not ok and any("tfl pass-through" in e for e in errs)
    relative_tfl_inclusion = _rec()
    relative_tfl_inclusion["transport_and_active_travel_pots"][0]["description"] = (
        "TfL pass-through excluded, which is included in this pot"
    )
    ok, errs, _ = validate_business_rules_without_source_audit(relative_tfl_inclusion, audit_strict=True)
    assert not ok and any("tfl pass-through" in e for e in errs)
    for bad_tfl_desc in (
        "TfL pass-through excluded; it is included in this pot",
        "TfL pass-through excluded; it remains in this pot",
        "TfL pass-through excluded\nIt is included in this pot",
        "TfL pass-through excluded; however, its receipts remain included",
    ):
        bad_tfl = _rec()
        bad_tfl["transport_and_active_travel_pots"][0]["description"] = bad_tfl_desc
        ok, errs, _ = validate_business_rules_without_source_audit(bad_tfl, audit_strict=True)
        assert not ok and any("tfl pass-through" in e for e in errs)


@pytest.mark.parametrize(
    "amount,text,expected",
    [
        (1234.56, "Row £1,234.56 end", True), (1234.56, "Row £1,234.56. end", True), (1234.56, "Row £1,234.55 end", False), (1234.56, "Row £1,234.57 end", False),
        (1234.56, "Row £1,235 end", False), (1234.56, "Row £1,234.6 end", False), (1234.0, "Row £1,234.56 end", False), (1234.0, "Row £1,234,567 end", False),
        (123.45, "Row -£123.45 end", False), (123.45, "Row £123.45- end", False), (123.45, "Row \u2212£123.45 end", False), (123.45, "Row (£123.45) end", False),
        (123.45, "Row (£123.45†) end", False), (12.50, "Receipts share 12.50%", False), (123.45, "Receipts share 123.45 per cent", False), (123.45, "Reference AB123.45", False),
        (123.45, "Row £123.45E3 end", False), (123.45, "Receipts £1\u202f123.45", False), (123.0, "Row £123 456.00 end", False), (123.0, "Row £123 456 end", False), (310462.5, "Row £310,462.50 380 Next Project", True), (123.45, "Row \u2013£123.45 end", False), (123.45, "Row \u2014£123.45 end", False), (123.45, "Row £123.45\u2013 end", False), (123.45, "Row £123.45 \u2212 end", False),
        (123.45, "Row £123.45 - end", False), (123.45, "Row £123.45 -", False), (123.45, "Row £123.45 -† end", False),
        (123.45, "Row £123.45 -* end", False), (123.45, "Row £123.45 -, end", False),
        (123.45, "Receipts £123.45 - see note", False), (123.45, "Row £123.45 - expenditure", False), (123.45, "Row £123.45 - 0.00", False), (123.45, "Row £123.45 - £50.00", False),
        (123.45, "Row £123.45m end", False), (123.45, "Row £123.45mn end", False), (2_990_000.0, "Row (£2.99 million) end", False), (123.45, "Row £123.45 million end", False),
        (2_990_000.0, "Row £2.99 maintenance charge", False), (123.45, "Receipts £123.45 — see note", True), (123.45, "Row £1,123.45 end", False), (123.45, "Row £123.450 end", False), (123.45, "Row 9123.45 end", False),
        (2_414_985.83, "the reported year £2,414,985.83 b Total amount of CIL receipts", True),
        (23_168_759.0, "for the year 2025/26 £23,168,759 B total amount of CIL receipts", True),
        (83_691_381.0, "not been allocated (iii) £83,691,381 B summary details of non-monetary", True),
        (1.5, "Row £1.5 b total budget", False),
        (1_200.0, "Row £1,200 b total", False),
        (1_200.0, "Row £1,200 b", False),
        (1_200.0, "Row £1,200b total", False),
        (187_304.0, "192,620.00 June 2025 187,304.00 Carbon Offset Fund", True),
        (137_318.19, "329,231.00 July 2025 137,318.19 Public Sector", True),
        (650_937.70, "1,701,601.87 1,050,664.17 650,937.70 Table 13", True),
        (173_239.01, "20mph scheme - Phase 2 173,239.01 0.00", True),
        (234_567.0, "Row £1 234,567.00 end", False),
        (9_610_624.46, "CIL Outstanding Balance - - 9,610,624.46 * Years 1-3", False),
        (123.0, "Row £1 123 end", False),
    ],
)
def test_amount_appears_on_page_near_miss_and_embedded(amount: float, text: str, expected: bool) -> None:
    assert _amount_appears_on_page(amount, text) is expected


@pytest.mark.parametrize("distance_m,expect_accepted", [(499.99, True), (500.0, True), (500.01, False)])
def test_geocoder_500m_cutoff_exact_comparison(distance_m: float, expect_accepted: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(geocoder, "_http_get_json", _nom_http())
    monkeypatch.setattr(geocoder, "_haversine_m", lambda *_: distance_m)
    cache: dict[str, Any] = {}
    res = geocoder._lookup_nominatim(f"Exact Cutoff {distance_m}", "E09000028", "Southwark", cache, sleep_seconds=0)
    assert (res is not None) is expect_accepted and (expect_accepted or any(isinstance(v, dict) and v.get("reason") == "ambiguous_intra_borough_match" for v in cache.values()))


@pytest.mark.parametrize("distance_m,expect_accepted", [(499.0, True), (501.0, False)])
def test_geocoder_500m_cutoff_coordinate_integration(distance_m: float, expect_accepted: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(geocoder, "_http_get_json", _nom_http(str(51.5000 + math.degrees(distance_m / 6_371_000.0))))
    assert (geocoder._lookup_nominatim(f"Coord St {distance_m}", "E09000028", "Southwark", {}, sleep_seconds=0) is not None) is expect_accepted

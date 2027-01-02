"""Hypothesis property-based tests for harness hardening (Stories H1–H5) & data invariants."""

from __future__ import annotations

import copy
import datetime as dt
import json
import urllib.parse
from pathlib import Path
from typing import Any

import api.main as api_main
import pytest
import scripts.daily_sync as daily_sync
import scripts.geocode_pots as geocoder
import scripts.retrieval_engine as retrieval_engine
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from scripts.extract_and_validate import _amount_appears_on_page
from scripts.extract_and_validate import validate_record as _validate_record


def validate_business_rules_without_source_audit(*args: Any, **kwargs: Any) -> tuple[bool, list[str], list[str]]:
    kwargs.setdefault("require_raw_dir", False)
    return _validate_record(*args, **kwargs)

REPO_ROOT, URL, PINNED_MCIL = Path(__file__).resolve().parent.parent, "https://www.westminster.gov.uk/ifs-2025-26.html", ("mayoral cil", "mcil", "mcil1", "mcil2", "crossrail", "elizabeth line cil")
GBP_POS, GBP_NN = st.floats(0.01, 1e8, allow_nan=False, allow_infinity=False).map(lambda x: round(x, 2)), st.floats(0.0, 1e8, allow_nan=False, allow_infinity=False).map(lambda x: round(x, 2))
LATS, LONS = st.floats(geocoder.LONDON_LAT_MIN, geocoder.LONDON_LAT_MAX, allow_nan=False, allow_infinity=False), st.floats(geocoder.LONDON_LON_MIN, geocoder.LONDON_LON_MAX, allow_nan=False, allow_infinity=False)


def _m(amt: float | None, basis: str = "in_year", lbl: str = "Row", excl: bool | None = True) -> dict[str, Any]:
    return {"amount_gbp": amt, "reporting_basis": basis if amt is not None else "not_reported", "excludes_mayoral_cil": excl if amt is not None else None, "citation": {"source_url": URL if amt is not None else "", "page_number": 1 if amt is not None else None, "table_ref": "T1", "verbatim_row_label": lbl if amt is not None else None}}


def _rec() -> dict[str, Any]:
    hc = {"source_url": URL, "page_number": 1, "table_ref": "T1", "verbatim_row_label": "Headline"}
    return {"lpa_code": "E09000033", "lpa_name": "Westminster", "reporting_year": "2025/26", "compliance_status": "published_on_time", "publication_date": "2026-12-15", "source_documents": [{"url": URL, "file_type": "html", "sha256": "884f9a9a0db9c2f94c0fd1fd2e155c14b48f984bbe5edba74c7215c7a47c2039", "local_path": "raw/E09000033/ifs_2025_26.html", "doc_role": "main_ifs", "reporting_year": "2025/26"}], "cil_schedule_2_para_1": {"para_1a_demand_notices_issued": _m(1_200_000.0), "para_1b_receipts_in_year": _m(1_000_000.0), "para_1c_prior_receipts_unallocated": _m(200_000.0, "cumulative"), "para_1e_expenditure_in_year": _m(300_000.0), "para_1f_allocated_not_spent": _m(500_000.0, "cumulative", "CIL receipts, whenever collected, allocated not spent"), "para_1g_iii_admin_expenses": _m(50_000.0), "para_1l_i_retained_in_year_strategic": _m(600_000.0), "para_1l_ii_retained_prior_strategic": _m(400_000.0, "cumulative"), "para_1l_iii_retained_in_year_ncil": _m(150_000.0), "para_1l_iv_retained_prior_ncil": _m(100_000.0, "cumulative"), "mayoral_cil_excluded_gbp": 700_000.0, "mayoral_cil_excluded_gbp_citation": dict(hc), "total_unspent_borough_cil_gbp": 1_250_000.0, "total_unspent_borough_cil_gbp_citation": dict(hc), "ncil_open_bidding_window": None}, "s106_schedule_2_para_3": {"para_3a_secured_in_year": _m(2_000_000.0, excl=None), "para_3b_received_in_year": _m(900_000.0, excl=None), "para_3c_prior_received_unallocated": _m(500_000.0, "cumulative", excl=None), "para_3e_allocated_not_spent": _m(1_500_000.0, "cumulative", "Total allocated unspent", excl=None), "para_3f_spent_in_year": _m(400_000.0, excl=None), "para_3i_total_retained_end_of_year": _m(2_000_000.0, "cumulative", excl=None)}, "transport_and_active_travel_pots": [{"funding_stream": "S106", "category": "cycling_active_travel", "status": "allocated_unspent", "source_table_type": "remaining_balance", "amount_gbp": 250_000.0, "description": "Cycleway on High Rd", "citation": {"source_url": URL, "page_number": 1, "table_ref": "T4", "verbatim_row_label": "High Rd Cycleway"}}], "reconciliation_checks": {"arithmetic_passed": True, "needs_human_review": False, "flags": []}}


def _missing_rec() -> dict[str, Any]:
    r, ec = _rec(), {"source_url": "", "page_number": None, "table_ref": None, "verbatim_row_label": None}
    r["compliance_status"], r["publication_date"], r["source_documents"], r["transport_and_active_travel_pots"] = "missing_2025_26", None, [], []
    for sec in ("cil_schedule_2_para_1", "s106_schedule_2_para_3"):
        r[sec] = {k: ((_m(None, excl=None) | {"citation": dict(ec)}) if isinstance(v, dict) else None) for k, v in r[sec].items() if not k.endswith("_citation")}
    return r


@pytest.mark.parametrize("delta,expect_fail", [(-1000.01, True), (-1000.00, False), (999.99, False), (1000.00, False), (1000.01, True)])
def test_cil_1l_reconciliation_exact_1000_boundary(delta: float, expect_fail: bool) -> None:
    rec = _rec()
    rec["cil_schedule_2_para_1"]["total_unspent_borough_cil_gbp"] = round(1_250_000.0 + delta, 2)
    ok, errs, _ = validate_business_rules_without_source_audit(rec, audit_strict=True)
    assert ok is (not expect_fail) and (any("CIL reconciliation drift" in e for e in errs) is expect_fail)


@settings(max_examples=75, deadline=None)
@given(p1=GBP_NN, p2=GBP_NN, p3=GBP_NN, p4=GBP_NN, delta=st.floats(-1e4, 1e4, allow_nan=False, allow_infinity=False))
def test_prop_cil_1l_sum_reconciliation_boundary(p1: float, p2: float, p3: float, p4: float, delta: float) -> None:
    rec = _rec()
    cil, total = rec["cil_schedule_2_para_1"], round(p1 + p2 + p3 + p4, 2)
    cil["para_1b_receipts_in_year"]["amount_gbp"] = round(p1 + p3 + 1e6, 2)
    for k, v in zip(("para_1l_i_retained_in_year_strategic", "para_1l_ii_retained_prior_strategic", "para_1l_iii_retained_in_year_ncil", "para_1l_iv_retained_prior_ncil"), (p1, p2, p3, p4), strict=True):
        cil[k]["amount_gbp"] = v
    cil["total_unspent_borough_cil_gbp"] = round(total + delta, 2)
    ok, errs, _ = validate_business_rules_without_source_audit(rec, audit_strict=True)
    diff = abs(total - cil["total_unspent_borough_cil_gbp"])
    assert (diff <= 1000.0 + 1e-6 or (not ok and any("CIL reconciliation drift" in e for e in errs))) and (diff >= 1000.0 - 1e-6 or not any("CIL reconciliation drift" in e for e in errs))


@settings(max_examples=60, deadline=None)
@given(p1b=GBP_NN, excess=st.floats(2.0, 5e5, allow_nan=False, allow_infinity=False).map(lambda x: round(x, 2)))
def test_prop_reg61_5pct_admin_cap_always_enforced(p1b: float, excess: float) -> None:
    rec, p1g = _rec(), round(0.0505 * p1b + 1.0 + excess, 2)
    rec["cil_schedule_2_para_1"]["para_1b_receipts_in_year"]["amount_gbp"], rec["cil_schedule_2_para_1"]["para_1g_iii_admin_expenses"]["amount_gbp"], rec["cil_schedule_2_para_1"]["para_1e_expenditure_in_year"]["amount_gbp"] = p1b, p1g, p1g + 1000.0
    assert not validate_business_rules_without_source_audit(rec, audit_strict=True)[0] and any("exceeds Reg 61 5% cap" in e for e in validate_business_rules_without_source_audit(rec, audit_strict=True)[1])


@settings(max_examples=60, deadline=None)
@given(p1b=GBP_POS, mcil=st.floats(1000.0, 1e8, allow_nan=False, allow_infinity=False).map(lambda x: round(x, 2)))
def test_prop_blended_mcil_4pct_admin_coincidence_always_caught(p1b: float, mcil: float) -> None:
    rec, p1g = _rec(), round(0.05 * p1b + 0.04 * mcil, 2)
    rec["cil_schedule_2_para_1"]["para_1b_receipts_in_year"]["amount_gbp"], rec["cil_schedule_2_para_1"]["mayoral_cil_excluded_gbp"], rec["cil_schedule_2_para_1"]["para_1e_expenditure_in_year"]["amount_gbp"], rec["cil_schedule_2_para_1"]["para_1g_iii_admin_expenses"]["amount_gbp"], rec["cil_schedule_2_para_1"]["para_1g_iii_admin_expenses"]["excludes_mayoral_cil"] = p1b, mcil, p1g + 1000.0, p1g, True
    assert not validate_business_rules_without_source_audit(rec, audit_strict=True)[0] and any("5% BCIL + 4% MCIL" in e for e in validate_business_rules_without_source_audit(rec, audit_strict=True)[1])


@settings(max_examples=50, deadline=None)
@given(p1b=GBP_NN, p1l_i=GBP_NN, p1l_iii=GBP_NN)
def test_prop_in_year_retained_cannot_exceed_receipts(p1b: float, p1l_i: float, p1l_iii: float) -> None:
    in_yr = p1l_i + p1l_iii
    assume(abs(in_yr - (p1b + 1000.0)) > 1.0)
    rec = _rec()
    cil = rec["cil_schedule_2_para_1"]
    cil["para_1b_receipts_in_year"]["amount_gbp"], cil["para_1l_i_retained_in_year_strategic"]["amount_gbp"], cil["para_1l_iii_retained_in_year_ncil"]["amount_gbp"], cil["total_unspent_borough_cil_gbp"] = p1b, p1l_i, p1l_iii, round(in_yr + 500_000.0, 2)
    assert any("In-year retained CIL" in e for e in validate_business_rules_without_source_audit(rec, audit_strict=True)[1]) == (in_yr > p1b + 1000.0)


@settings(max_examples=60, deadline=None)
@given(kw=st.sampled_from(PINNED_MCIL), upper=st.booleans(), in_desc=st.booleans())
def test_prop_mcil_keyword_contamination_always_rejected(kw: str, upper: bool, in_desc: bool) -> None:
    rec, txt = _rec(), f"prefix {kw.upper() if upper else kw.title()} suffix"
    (rec["transport_and_active_travel_pots"][0] if in_desc else rec["transport_and_active_travel_pots"][0]["citation"])["description" if in_desc else "verbatim_row_label"] = txt
    assert not validate_business_rules_without_source_audit(rec, audit_strict=False)[0] and any("Mayoral CIL contamination" in e for e in validate_business_rules_without_source_audit(rec, audit_strict=False)[1])


@settings(max_examples=30, deadline=None)
@given(mcil_amt=GBP_POS, field=st.sampled_from(["para_1b_receipts_in_year", "para_1l_i_retained_in_year_strategic"]))
def test_prop_mcil_included_in_borough_total_rejected(mcil_amt: float, field: str) -> None:
    rec = _rec()
    cil = rec["cil_schedule_2_para_1"]
    cil[field]["amount_gbp"], cil[field]["excludes_mayoral_cil"] = round(cil[field]["amount_gbp"] + mcil_amt, 2), False
    cil["para_1b_receipts_in_year"]["amount_gbp"], cil["total_unspent_borough_cil_gbp"] = max(cil["para_1b_receipts_in_year"]["amount_gbp"], cil["para_1l_i_retained_in_year_strategic"]["amount_gbp"] + 200_000.0), round(sum(cil[k]["amount_gbp"] for k in ("para_1l_i_retained_in_year_strategic", "para_1l_ii_retained_prior_strategic", "para_1l_iii_retained_in_year_ncil", "para_1l_iv_retained_prior_ncil")), 2)
    assert not validate_business_rules_without_source_audit(rec, audit_strict=True)[0] and any("excludes_mayoral_cil=false" in e for e in validate_business_rules_without_source_audit(rec, audit_strict=True)[1])


@settings(max_examples=40, deadline=None)
@given(note=st.text(alphabet=st.characters(whitelist_categories=["L", "Nd", "Zs"], blacklist_characters="[]"), min_size=1, max_size=30))
def test_prop_editorial_brackets_in_label_always_flagged(note: str) -> None:
    rec = _rec()
    rec["cil_schedule_2_para_1"]["para_1a_demand_notices_issued"]["citation"]["verbatim_row_label"] = f"Demand [{note}]"
    assert not validate_business_rules_without_source_audit(rec, audit_strict=True)[0] and any("[H1.2]" in e and "editorial commentary" in e for e in validate_business_rules_without_source_audit(rec, audit_strict=True)[1])


@pytest.mark.parametrize("target", ["pots", "omit_cil", "null_cil", "empty_cil", "omit_row", "bad_sec", "active_window", "unknown_cit", "extra_key", "total_str", "bad_basis", "mcil_scalar", "s106_3i", "pots_false"])
def test_missing_2025_26_rejects_omitted_and_fabricated_fields(target: str) -> None:
    clean = _missing_rec()
    assert validate_business_rules_without_source_audit(clean, audit_strict=True)[0] is True
    bad = copy.deepcopy(clean)
    cil = bad["cil_schedule_2_para_1"]
    if target == "omit_cil":
        bad.pop("cil_schedule_2_para_1")
    elif target == "omit_row":
        cil.pop("para_1b_receipts_in_year")
    elif target in ("pots", "pots_false"):
        bad["transport_and_active_travel_pots"] = [_rec()["transport_and_active_travel_pots"][0]] if target == "pots" else False
    elif target in ("null_cil", "empty_cil", "bad_sec"):
        bad["cil_schedule_2_para_1"] = {"null_cil": None, "empty_cil": {}, "bad_sec": ["malformed"]}[target]
    elif target == "s106_3i":
        bad["s106_schedule_2_para_3"]["para_3i_total_retained_end_of_year"] = _m(100.0, excl=None)
    elif target == "extra_key":
        cil["para_1b_receipts_in_year"]["hidden_amount"] = 100.0
    else:
        k, v = {"active_window": ("ncil_open_bidding_window", "open"), "unknown_cit": ("extra_citation", {"amount_gbp": 100.0}), "total_str": ("total_unspent_borough_cil_gbp", "100.0"), "bad_basis": ("para_1b_receipts_in_year", _m(None, excl=None) | {"reporting_basis": "in_year"}), "mcil_scalar": ("mayoral_cil_excluded_gbp", 100.0)}[target]
        cil[k] = v
    assert not validate_business_rules_without_source_audit(bad, audit_strict=True)[0] and any("missing_2025_26 LPA" in e for e in validate_business_rules_without_source_audit(bad, audit_strict=True)[1])


@pytest.mark.parametrize("value", [123.45, "123.45", [123.45], {"reporting_basis": "not_reported"}, {"amount_gbp": 0.0, "reporting_basis": "not_reported"}, {"amount_gbp": None, "reporting_basis": "not_reported", "is_derived": True, "citation": {"source_url": "", "page_number": None, "verbatim_row_label": None}}, {"amount_gbp": None, "reporting_basis": "not_reported", "derivation_note": "est", "citation": {"source_url": "", "page_number": None, "verbatim_row_label": None}}, {"amount_gbp": None, "reporting_basis": "not_reported", "citation": {"source_url": URL, "page_number": 4, "verbatim_row_label": "Unverified"}}, {"amount_gbp": None, "reporting_basis": "not_reported", "citation": {"source_url": "", "page_number": None, "table_ref": "Table 4", "verbatim_row_label": None}}, {"amount_gbp": None, "reporting_basis": "not_reported", "citation": {"source_url": "", "page_number": None, "verbatim_row_label": None, "amount_gbp": 1.0}}])
def test_missing_2025_26_rejects_malformed_or_unverified_rows(value: object) -> None:
    bad = _missing_rec()
    bad["source_documents"], bad["cil_schedule_2_para_1"]["para_1b_receipts_in_year"] = [{"url": URL, "file_type": "html", "sha256": "0" * 64, "local_path": "raw/E09000099/ifs.html", "doc_role": "main_ifs"}], value
    assert not validate_business_rules_without_source_audit(bad, audit_strict=True)[0] and any("missing_2025_26 LPA must not contain fabricated cil_schedule_2_para_1.para_1b_receipts_in_year" in e for e in validate_business_rules_without_source_audit(bad, audit_strict=True)[1])


@pytest.mark.parametrize("value", [None, False, 0, "", {}, (), 123.45, "123.45", [123.45]])
def test_missing_2025_26_requires_pots_to_be_an_empty_list(value: object) -> None:
    bad = _missing_rec()
    bad["transport_and_active_travel_pots"] = value
    assert not validate_business_rules_without_source_audit(bad, audit_strict=True)[0]


@settings(max_examples=60, deadline=None)
@given(amount=st.floats(100.0, 1e8, allow_nan=False, allow_infinity=False).map(lambda x: round(x, 2)), fmt=st.sampled_from(["comma", "plain", "dot", "space"]))
def test_prop_amount_appears_on_page_matches_and_rejects_absent(amount: float, fmt: str) -> None:
    rendered = {"comma": f"£{amount:,.2f}", "plain": f"£{amount:.2f}", "dot": f"£{amount:,.2f}".replace(",", "."), "space": f"£{amount:,.2f}".replace(",", " ")}[fmt]
    assert _amount_appears_on_page(amount, f"Row {rendered} end.") is True and _amount_appears_on_page(amount, "Row £0.00 end.") is False
    other = round(amount + 12345.67, 2)
    assume(f"{amount:.2f}" not in f"{other:,.2f}" and f"{amount:.0f}" not in f"{other:,.2f}")
    assert _amount_appears_on_page(amount, f"Row £{other:,.2f} end.") is False


def test_amount_after_blank_balance_cells_is_not_treated_as_negative() -> None:
    assert _amount_appears_on_page(97_646_563.79, "CIL Outstanding Balance - - 97,646,563.79")
    assert not _amount_appears_on_page(97_646_563.79, "CIL Outstanding Balance - - -97,646,563.79")


@settings(max_examples=30, deadline=None)
@given(stream=st.sampled_from(["S106", "Borough_CIL", "Neighbourhood_CIL", "S278"]), cat=st.sampled_from(["cycling_active_travel", "healthy_streets_public_realm", "highways_junctions", "cycle_parking_hangars", "ward_ncil_general"]), status=st.sampled_from(["unallocated", "allocated_unspent", "secured_not_received", "spent_in_year"]), amount=GBP_POS)
def test_prop_duplicate_pot_always_detected(stream: str, cat: str, status: str, amount: float) -> None:
    rec, pot = _rec(), {"funding_stream": stream, "category": cat, "status": status, "source_table_type": "remaining_balance", "amount_gbp": amount, "description": "Camden Rd lane", "citation": {"source_url": URL, "page_number": 2, "table_ref": "T4", "verbatim_row_label": "Camden Rd Lane"}}
    rec["transport_and_active_travel_pots"] = [pot, copy.deepcopy(pot)]
    assert not validate_business_rules_without_source_audit(rec, audit_strict=True)[0] and any("duplicates an earlier pot" in e for e in validate_business_rules_without_source_audit(rec, audit_strict=True)[1])


@settings(max_examples=80, deadline=None)
@given(lat1=LATS, lon1=LONS, lat2=LATS, lon2=LONS, lat3=LATS, lon3=LONS)
def test_prop_haversine_metric_and_engine_parity(lat1: float, lon1: float, lat2: float, lon2: float, lat3: float, lon3: float) -> None:
    d12, d21, d23, d13 = geocoder._haversine_m(lat1, lon1, lat2, lon2), geocoder._haversine_m(lat2, lon2, lat1, lon1), geocoder._haversine_m(lat2, lon2, lat3, lon3), geocoder._haversine_m(lat1, lon1, lat3, lon3)
    assert geocoder._haversine_m(lat1, lon1, lat1, lon1) == pytest.approx(0.0, abs=1e-9) and d12 >= 0.0 and d12 == pytest.approx(d21, abs=1e-6) and d13 <= d12 + d23 + 1e-6 and d12 == pytest.approx(retrieval_engine.haversine_m(lat1, lon1, lat2, lon2), abs=1e-6)


@settings(max_examples=40, deadline=None)
@given(prefix=st.sampled_from(["", "London Borough of ", "Royal Borough of "]), suffix=st.sampled_from(["", " Council"]), core=st.sampled_from(["Greenwich", "Kensington & Chelsea", "Hammersmith & Fulham"]), upper=st.booleans())
def test_prop_norm_district_invariance(prefix: str, suffix: str, core: str, upper: bool) -> None:
    assert geocoder._norm_district((f"  {prefix}{core}{suffix}  ").upper() if upper else f"  {prefix}{core}{suffix}  ") == geocoder._norm_district(core)


@settings(max_examples=40, deadline=None)
@given(d=st.sampled_from(["Brent", "Ealing", "Hammersmith and Fulham", "London Borough of Hammersmith & Fulham", "Southwark", "Camden", "Wandsworth"]))
def test_prop_opdc_district_allowlist(d: str) -> None:
    assert geocoder._district_matches("MDC-OPDC", "OPDC", d) is (d in {"Brent", "Ealing", "Hammersmith and Fulham", "London Borough of Hammersmith & Fulham"})


@settings(max_examples=50, deadline=None)
@given(cls=st.sampled_from(["shop", "amenity", "office", "craft", "tourism", "club"]), typ=st.text(alphabet=st.characters(whitelist_categories=["Ll"]), min_size=1, max_size=12), q=st.text(min_size=1, max_size=20))
def test_prop_denied_osm_classes_always_rejected(cls: str, typ: str, q: str) -> None:
    assert not geocoder._is_allowed_nominatim_hit({"class": cls, "type": typ}, q)[0] and geocoder._is_allowed_nominatim_hit({"class": cls, "type": typ}, q)[1].startswith(f"rejected_osm_poi:{cls}:")


@settings(max_examples=40, deadline=None)
@given(d_lat=st.floats(0.0, 0.04, allow_nan=False, allow_infinity=False))
def test_prop_nominatim_intra_borough_ambiguity_threshold(d_lat: float) -> None:
    lat1, lon1, lat2 = 51.5000, -0.1000, 51.5000 + d_lat
    spread = geocoder._haversine_m(lat1, lon1, lat2, lon1)
    assume(abs(spread - geocoder.MAX_INTRA_BOROUGH_SPREAD_M) > 10.0)
    def fake_http(url: str, timeout: int = 12) -> Any:
        return [{"lat": str(lat1), "lon": str(lon1), "class": "highway", "type": "residential", "display_name": "A"}, {"lat": str(lat2), "lon": str(lon1), "class": "highway", "type": "residential", "display_name": "B"}] if urllib.parse.urlparse(url).hostname == "nominatim.openstreetmap.org" else {"status": 200, "result": [{"admin_district": "Southwark", "admin_ward": "Faraday", "postcode": "SE17 1AA"}]}
    orig, cache, geocoder._http_get_json = geocoder._http_get_json, dict[str, Any](), fake_http
    try:
        assert (geocoder._lookup_nominatim(f"Test St {d_lat:.6f}", "E09000028", "Southwark", cache, sleep_seconds=0) is None) == (spread > geocoder.MAX_INTRA_BOROUGH_SPREAD_M)
    finally:
        geocoder._http_get_json = orig


@settings(max_examples=40, deadline=None)
@given(area=st.sampled_from(["SE", "SW", "E", "N", "W", "EC", "WC"]), dist=st.integers(1, 20), sec=st.integers(0, 9), unit=st.text("ABCDEFGHJKLMNPQRSTUVWXYZ", min_size=2, max_size=2), fld=st.sampled_from(["postcode", "site_address", "label", "description"]), lower=st.booleans())
def test_prop_postcode_extraction_roundtrip(area: str, dist: int, sec: int, unit: str, fld: str, lower: bool) -> None:
    pc, val = f"{area}{dist} {sec}{unit}", f"{area}{dist} {sec}{unit}".lower() if lower else f"{area}{dist} {sec}{unit}"
    pot: dict[str, Any] = {"postcode": None, "site_address": None, "description": "", "citation": {"verbatim_row_label": ""}}
    (pot["citation"] if fld == "label" else pot)["verbatim_row_label" if fld == "label" else fld] = f"Near {val}"
    assert geocoder._extract_postcode(pot) == pc


@settings(max_examples=40, deadline=None)
@given(d1=st.dates(dt.date(2024, 1, 1), dt.date(2035, 12, 31)), d2=st.dates(dt.date(2024, 1, 1), dt.date(2035, 12, 31)), ref=st.dates(dt.date(2025, 1, 1), dt.date(2028, 12, 31)))
def test_prop_months_until_monotonic(d1: dt.date, d2: dt.date, ref: dt.date) -> None:
    m1, m2 = retrieval_engine.months_until(d1.isoformat(), ref_date=ref), retrieval_engine.months_until(d2.isoformat(), ref_date=ref)
    assert m1 is not None and m2 is not None and ((d1 <= d2 and m1 <= m2) or (d1 > d2 and m1 >= m2))


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(suffix=st.text("xzqjXZQJ0123456789_-", min_size=4, max_size=16))
def test_prop_search_unknown_borough_always_fails_closed(tmp_path: Path, suffix: str, verified_source_builder) -> None:
    db, invalid = tmp_path / "prop.db", f"nonexistent-lpa-{suffix}"
    if not db.exists():
        parsed = verified_source_builder["copy_parsed_dir"](
            REPO_ROOT / "sample_data" / "parsed", tmp_path / "sample_parsed"
        )
        retrieval_engine.build_index(
            parsed,
            REPO_ROOT / "config" / "london_lpas.csv",
            REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json",
            db,
            raw_dir=verified_source_builder["raw_dir"],
        )
    eng = retrieval_engine.LCCRetrievalEngine(db)
    try:
        assert eng.resolve_borough(invalid) is None and eng.search("cycling S106", borough=invalid)["borough_unresolved"] is True and eng.search("cycling S106", borough=invalid)["lpa_code"] is None and eng.search("cycling S106", borough=invalid)["results"] == []
    finally:
        eng.close()


@settings(max_examples=40, deadline=None)
@given(st_name=st.sampled_from(["spent_in_year", "secured_not_received", "unallocated", "allocated_unspent"]), dist_m=st.floats(0.0, 2500.0, allow_nan=False, allow_infinity=False), amount=GBP_POS)
def test_prop_councillor_question_draft_status_aware_and_rounded(st_name: str, dist_m: float, amount: float) -> None:
    draft = api_main.build_councillor_question_draft([{"lpa_name": "Southwark", "funding_stream": "S106", "status": st_name, "amount_gbp": amount, "site_address": "Mandela Way", "ward": "OKR", "clawback_expiry_date": "2028-03-31", "nearest_hotspot": {"id": "HS-01", "name": "OKR", "distance_m": dist_m}, "citation": {"source_url": "https://example.test/source", "page_number": "4", "verbatim_row_label": "Mandela Way"}}])
    req, ban = {"spent_in_year": ("reported as spent", "commit to allocating these funds"), "secured_not_received": ("not yet received", "commit to allocating these funds"), "unallocated": ("reported as unallocated", None), "allocated_unspent": ("reported as allocated but unspent", None)}[st_name]
    assert draft is not None and f"{round(dist_m)}m" in draft and req in draft and (ban is None or ban not in draft)


@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(sha=st.text("0123456789abcdef", min_size=64, max_size=64), size=st.integers(1, 50_000_000), etag=st.text("0123456789abcdef-", min_size=4, max_size=24).map(lambda s: f'"{s}"'))
def test_prop_check_remote_headers_preserves_provenance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sha: str, size: int, etag: str) -> None:
    lpas, mp = tmp_path / "lpas.csv", tmp_path / "manifest.json"
    lpas.write_text("lpa_code,lpa_name,authority_type,status,primary_domain,seed_ifs_2025_26_url,harvester_notes\nE09000028,Southwark,london_borough,active,southwark.gov.uk,https://www.southwark.gov.uk/ifs.pdf,\n", encoding="utf-8")
    mp.write_text(json.dumps({"E09000028": {"lpa_name": "Southwark", "url": "https://www.southwark.gov.uk/ifs.pdf", "status": "downloaded", "bytes_written": size, "sha256": sha, "local_path": "raw/E09000028/ifs.pdf", "etag": '"old"', "last_modified": "Mon, 01 Dec 2026 00:00:00 GMT"}}), encoding="utf-8")
    class _Resp:
        headers = {"ETag": etag, "Last-Modified": "Fri, 01 Jan 2027 00:00:00 GMT"}
        def __enter__(self) -> _Resp: return self
        def __exit__(self, *_: Any) -> None: return None
    monkeypatch.setattr(daily_sync, "safe_urlopen", lambda *a, **kw: _Resp())
    daily_sync.check_remote_headers(lpas, mp)
    u = json.loads(mp.read_text(encoding="utf-8"))["E09000028"]
    assert u["sha256"] == sha and u["local_path"] == "raw/E09000028/ifs.pdf" and u["bytes_written"] == size and u["etag"] == '"old"' and u["last_modified"] == "Mon, 01 Dec 2026 00:00:00 GMT" and u["remote_etag"] == etag and u["remote_last_modified"] == "Fri, 01 Jan 2027 00:00:00 GMT"


@settings(max_examples=40, deadline=None)
@given(old_ids=st.frozensets(st.text("ABCDE0123456789-", min_size=3, max_size=8), min_size=1, max_size=40), new_ids=st.frozensets(st.text("ABCDE0123456789-", min_size=3, max_size=8), min_size=1, max_size=40))
def test_prop_compute_diff_never_treats_ordinal_ids_as_source_identity(old_ids: frozenset[str], new_ids: frozenset[str]) -> None:
    lpa = {"lpa_code": "E09000028", "reporting_year": "2025/26", "source_url": "https://example.test/source", "compliance_status": "published_on_time", "needs_human_review": 0, "quarantined_funding_streams_json": "[]"}
    row = {"lpa_code": "E09000028", "reporting_year": "2025/26", "funding_stream": "S106", "status": "unallocated", "reporting_basis": "in_year", "amount_gbp": 1, "source_url": lpa["source_url"], "page_number": "4", "verbatim_row_label": "Valid cited row"}
    def snapshot(ids, amount):
        return {"pots": {key: {**row, "pot_id": key, "amount_gbp": amount} for key in ids}, "compliance": {}, "lpas": {lpa["lpa_code"]: lpa}, "available": True}
    d = daily_sync.compute_diff(snapshot(old_ids, 1), snapshot(new_ids, 2))
    assert d["new_pots_count"] is None and d["removed_pots_count"] is None and d["new_pot_ids"] == []
    assert d["record_counts_complete"] is False and d["baseline_available"] is True
    assert all(event["kind"] == "index_details_changed" for event in d["events"])

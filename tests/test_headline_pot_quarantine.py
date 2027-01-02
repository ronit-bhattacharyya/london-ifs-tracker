"""Tests separating headline-scalar quarantine from verified transport-pot search indexing."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import api.main as api_main
import pytest
from fastapi.testclient import TestClient
from scripts.extract_and_validate import quarantine_record_for_verification, validate_record
from scripts.retrieval_engine import LCCRetrievalEngine, build_index

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((REPO_ROOT / "config" / "ifs_schema.json").read_text(encoding="utf-8"))
LPAS_CSV = REPO_ROOT / "config" / "london_lpas.csv"
HOTSPOTS = REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json"


def _make_html_fixture(
    raw_dir: Path,
    manifest: dict[str, dict[str, object]],
    lpa_code: str,
    lpa_name: str,
    domain: str,
    *,
    body_html: str | None = None,
    amount: float = 50000.0,
) -> dict:
    url = f"https://{domain}/ifs/2025-26/ifs.html"
    table_id = "ifs-schedule-2"
    col_header = "Reported amount (£)"
    reported_amount = f"£{amount:,.2f}"
    cil_row = "Borough CIL total unspent balance"
    s106_row = "S106 retained total at year end"
    label = f"S106 {lpa_name} Cycle Lane Contribution unallocated remaining balance"
    if body_html is None:
        body_html = (
            "<section id='1'><h2>Unspent Balance Table</h2>"
            f'<table id="{table_id}"><thead><tr><th>Schedule 2 row</th><th>{col_header}</th></tr></thead>'
            "<tbody>"
            f"<tr><td>{cil_row}</td><td>{reported_amount}</td></tr>"
            f"<tr><td>{s106_row}</td><td>{reported_amount}</td></tr>"
            f"<tr><td>{label}</td><td>{reported_amount}</td></tr>"
            "</tbody></table></section>"
        )
    html_bytes = f"<html><body>{body_html}</body></html>".encode("utf-8")
    raw_file = raw_dir / lpa_code / "ifs.html"
    raw_file.parent.mkdir(parents=True, exist_ok=True)
    raw_file.write_bytes(html_bytes)
    sha = hashlib.sha256(html_bytes).hexdigest()
    local_path = f"raw/{lpa_code}/ifs.html"

    rec = json.loads((REPO_ROOT / "sample_data" / "parsed" / "E09000028.json").read_text(encoding="utf-8"))
    rec["lpa_code"] = lpa_code
    rec["lpa_name"] = lpa_name
    rec["reporting_year"] = "2025/26"
    rec["compliance_status"] = "published_on_time"
    rec["publication_date"] = "2026-12-01"
    rec["source_documents"] = [
        {
            "url": url,
            "file_type": "html",
            "doc_role": "main_ifs",
            "reporting_year": "2025/26",
            "sha256": sha,
            "local_path": local_path,
        }
    ]
    for section_name in ("cil_schedule_2_para_1", "s106_schedule_2_para_3"):
        sec = rec[section_name]
        for key, value in list(sec.items()):
            if isinstance(value, dict) and "amount_gbp" in value:
                value.update(amount_gbp=None, reporting_basis="not_reported", excludes_mayoral_cil=None)
                value.pop("is_derived", None)
                value.pop("derivation_note", None)
                value["citation"] = {
                    "source_url": "",
                    "page_number": None,
                    "table_ref": "Schedule 2 Summary",
                    "verbatim_row_label": None,
                }
            elif key in ("mayoral_cil_excluded_gbp", "total_unspent_borough_cil_gbp", "ncil_open_bidding_window"):
                sec[key] = None
            elif key.endswith("_gbp_citation"):
                del sec[key]
    rec["cil_schedule_2_para_1"]["total_unspent_borough_cil_gbp"] = amount
    rec["cil_schedule_2_para_1"]["total_unspent_borough_cil_gbp_citation"] = {
        "source_url": url,
        "page_number": 1,
        "table_ref": "Unspent Balance Table",
        "verbatim_row_label": cil_row,
        "table_id": table_id,
        "col_header": col_header,
        "raw_cell_text": reported_amount,
    }
    rec["s106_schedule_2_para_3"]["para_3i_total_retained_end_of_year"] = {
        "amount_gbp": amount,
        "reporting_basis": "cumulative",
        "excludes_mayoral_cil": True,
        "citation": {
            "source_url": url,
            "page_number": 1,
            "table_ref": "Unspent Balance Table",
            "verbatim_row_label": s106_row,
            "table_id": table_id,
            "col_header": col_header,
            "raw_cell_text": reported_amount,
        },
    }
    pot = copy.deepcopy(rec["transport_and_active_travel_pots"][0])
    pot.update(
        amount_gbp=amount,
        status="unallocated",
        source_table_type="remaining_balance",
        description=f"{lpa_name} cycle lane funding",
        citation={
            "source_url": url,
            "page_number": 1,
            "table_ref": "Unspent Balance Table",
            "verbatim_row_label": label,
            "table_id": table_id,
            "col_header": col_header,
            "raw_cell_text": reported_amount,
        },
    )
    rec["transport_and_active_travel_pots"] = [pot]
    rec["reconciliation_checks"] = {
        "arithmetic_passed": True,
        "cil_retained_sum_diff_gbp": None,
        "s106_retained_sum_diff_gbp": None,
        "needs_human_review": False,
        "flags": ["1l_not_split"],
    }
    manifest[lpa_code] = {
        "url": url,
        "sha256": sha,
        "local_path": local_path,
        "file_type": "html",
        "status": "downloaded",
        "bytes_written": len(html_bytes),
    }
    return rec


def test_validator_rejects_unsafe_pots_verified_combinations(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    manifest: dict[str, dict[str, object]] = {}
    rec = _make_html_fixture(raw_dir, manifest, "E09000028", "Southwark", "southwark.gov.uk")
    (raw_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    rec["reconciliation_checks"].update(
        needs_human_review=True,
        headline_needs_review=False,
        pots_verified_for_search=True,
    )
    ok, errs, _ = validate_record(rec, SCHEMA, raw_dir=raw_dir, manifest=manifest)
    assert not ok and any("headline_needs_review=true" in e for e in errs)

    rec["reconciliation_checks"]["headline_needs_review"] = True
    rec["reconciliation_checks"]["flags"] = ["AUTO_QUARANTINED_FOR_VERIFICATION: mismatch"]
    ok, errs, _ = validate_record(rec, SCHEMA, raw_dir=raw_dir, manifest=manifest)
    assert not ok and any("AUTO_QUARANTINED_FOR_VERIFICATION" in e for e in errs)

    # Case-insensitive and stripped prefix check prevents mangled-flag bypass.
    rec["reconciliation_checks"]["flags"] = ["  Auto_Quarantined_For_Verification: mismatch"]
    ok, errs, _ = validate_record(rec, SCHEMA, raw_dir=raw_dir, manifest=manifest)
    assert not ok and any("AUTO_QUARANTINED_FOR_VERIFICATION" in e for e in errs)

    rec["reconciliation_checks"]["flags"] = []
    rec["compliance_status"] = "missing_2025_26"
    ok, errs, _ = validate_record(rec, SCHEMA, raw_dir=raw_dir, manifest=manifest)
    assert not ok and any("invalid for compliance_status" in e for e in errs)

    # Valid combination passes validation (with human-review warning only).
    valid = _make_html_fixture(raw_dir, manifest, "E09000028", "Southwark", "southwark.gov.uk")
    valid["reconciliation_checks"].update(
        needs_human_review=True,
        headline_needs_review=True,
        pots_verified_for_search=True,
        flags=["Schedule 2 admin fee exceeds 5% cap pending council clarification", "1l_not_split"],
    )
    ok, errs, _ = validate_record(valid, SCHEMA, raw_dir=raw_dir, manifest=manifest)
    assert ok, errs

    # Paraphrased and pot-indexed flags must be rejected when pots_verified_for_search=True.
    for bad_flag in (
        "pot[0]: wrong status",
        "Unverified pots pending check",
        "cycling pot amount unverified",
        "pot #1 incorrect",
    ):
        pot_bad = copy.deepcopy(valid)
        pot_bad["reconciliation_checks"]["flags"] = [bad_flag]
        ok, errs, _ = validate_record(pot_bad, SCHEMA, raw_dir=raw_dir, manifest=manifest)
        assert not ok and any("pot-level review flags" in e for e in errs), bad_flag

    # Auto-quarantine always revokes pots_verified_for_search and marks headline_needs_review=True.
    quarantine_record_for_verification(valid, ["[H1.2] discrepancy"])
    assert valid["reconciliation_checks"]["headline_needs_review"] is True
    assert valid["reconciliation_checks"]["pots_verified_for_search"] is False


def test_headline_quarantined_lpa_indexes_verified_pots_and_withholds_headlines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed_dir = tmp_path / "parsed"
    raw_dir = tmp_path / "raw"
    parsed_dir.mkdir()
    manifest: dict[str, dict[str, object]] = {}

    rec = _make_html_fixture(raw_dir, manifest, "E09000028", "Southwark", "southwark.gov.uk")
    rec["reconciliation_checks"].update(
        needs_human_review=True,
        headline_needs_review=True,
        pots_verified_for_search=True,
        flags=["Schedule 2 admin fee exceeds 5% cap pending council clarification", "1l_not_split"],
    )
    (parsed_dir / "E09000028.json").write_text(json.dumps(rec), encoding="utf-8")

    # Also include a fully quarantined record and confirm it stays excluded from search/map.
    full_q = _make_html_fixture(raw_dir, manifest, "E09000032", "Wandsworth", "wandsworth.gov.uk")
    full_q["reconciliation_checks"].update(
        needs_human_review=True,
        headline_needs_review=True,
        pots_verified_for_search=False,
        flags=["Unverified pot rows"],
    )
    (parsed_dir / "E09000032.json").write_text(json.dumps(full_q), encoding="utf-8")
    (raw_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    db_path = tmp_path / "sep.db"
    summary = build_index(parsed_dir, LPAS_CSV, HOTSPOTS, db_path, raw_dir=raw_dir)
    assert summary["pots_indexed"] > 0
    assert summary["quarantined_lpas"] == 1  # Only fully quarantined Wandsworth counts

    eng = LCCRetrievalEngine(db_path)
    try:
        res_ok = eng.search("cycling", borough="Southwark")
        assert res_ok["abstained"] is False
        assert res_ok["headline_quarantined"] is True
        assert "headline totals withheld" in res_ok["headline_caveat"].lower()
        assert len(res_ok["results"]) > 0
        assert res_ok["results"][0]["headline_quarantined"] is True

        res_q = eng.search("cycling", borough="Wandsworth")
        assert res_q["abstained"] is True and res_q["quarantined"] is True
        assert res_q["results"] == []
    finally:
        eng.close()

    monkeypatch.setattr(api_main, "DB_PATH", db_path)
    client = TestClient(api_main.app)

    health = client.get("/api/health").json()
    assert health["quarantined_lpas"] == 2
    assert health["fully_quarantined_lpas"] == 1
    assert health["headline_quarantined_lpas"] == 1

    boroughs = {b["lpa_code"]: b for b in client.get("/api/boroughs").json()["boroughs"]}
    southwark = boroughs["E09000028"]
    assert southwark["quarantined"] is False
    assert southwark["headline_quarantined"] is True
    assert southwark["pots_verified_for_search"] is True
    assert southwark["unspent_borough_cil_gbp"] is None
    assert southwark["retained_s106_gbp"] is None
    assert southwark["mayoral_cil_excluded_gbp"] is None
    assert southwark["indexed_transport_pots"] > 0
    assert southwark["indexed_unspent_transport_gbp"] > 0
    assert southwark["validate_issue_url"].startswith("https://github.com/")

    wandsworth = boroughs["E09000032"]
    assert wandsworth["quarantined"] is True
    assert wandsworth["pots_verified_for_search"] is False
    assert wandsworth["indexed_transport_pots"] == 0
    assert wandsworth["indexed_unspent_transport_gbp"] == 0.0

    map_pots = client.get("/api/map", params={"include_unverified": True}).json()["pots"]
    lpa_codes_on_map = {p["lpa_code"] for p in map_pots}
    assert "E09000028" in lpa_codes_on_map
    assert "E09000032" not in lpa_codes_on_map

    # Shared finding link works for headline-quarantined verified pot.
    hit = client.post("/api/search", json={"query": "cycling", "borough": "Southwark"}).json()["results"][0]
    finding = client.get(
        f"/api/findings/{hit['share_identity']}",
        params={"revision": hit["share_revision"], "authority": "E09000028", "stream": hit["funding_stream"]},
    )
    assert finding.status_code == 200


def test_build_index_fails_closed_on_auto_q_unverified_self_claim_and_handles_headline_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed_dir = tmp_path / "parsed"
    raw_dir = tmp_path / "raw"
    parsed_dir.mkdir()
    manifest: dict[str, dict[str, object]] = {}

    # 1. Invalid auto-quarantine combo (mixed-case + leading whitespace AUTO_QUARANTINED flag)
    auto_bad = _make_html_fixture(raw_dir, manifest, "E09000028", "Southwark", "southwark.gov.uk")
    auto_bad["reconciliation_checks"].update(
        needs_human_review=False,
        headline_needs_review=True,
        pots_verified_for_search=True,
        flags=["  Auto_Quarantined_For_Verification: [H1.2] mismatch"],
    )
    (parsed_dir / "E09000028.json").write_text(json.dumps(auto_bad), encoding="utf-8")

    # 2. Self-declared pots_verified_for_search=True whose pot fails raw verification when raw_dir is supplied
    self_bad = _make_html_fixture(
        raw_dir, manifest, "E09000032", "Wandsworth", "wandsworth.gov.uk",
        body_html="<p>Unrelated content</p>",
    )
    self_bad["reconciliation_checks"].update(
        needs_human_review=True,
        headline_needs_review=True,
        pots_verified_for_search=True,
        flags=["Schedule 2 headline rounding note"],
    )
    (parsed_dir / "E09000032.json").write_text(json.dumps(self_bad), encoding="utf-8")

    # 2b. Failed pots_verified_for_search=True with needs_human_review=False MUST still fail closed (no bypass).
    self_bad_no_nhr = _make_html_fixture(
        raw_dir, manifest, "E09000018", "Hounslow", "hounslow.gov.uk",
        body_html="<p>Unrelated content</p>",
    )
    self_bad_no_nhr["reconciliation_checks"].update(
        needs_human_review=False,
        headline_needs_review=True,
        pots_verified_for_search=True,
        flags=["Schedule 2 headline rounding note"],
    )
    (parsed_dir / "E09000018.json").write_text(json.dumps(self_bad_no_nhr), encoding="utf-8")

    # 3. Headline-only quarantine (headline_needs_review=True, needs_human_review=False, pots_verified_for_search=False)
    hl_only = _make_html_fixture(raw_dir, manifest, "E09000033", "Westminster", "westminster.gov.uk")
    hl_only["reconciliation_checks"].update(
        needs_human_review=False,
        headline_needs_review=True,
        pots_verified_for_search=False,
        flags=["Headline admin cap clarification pending"],
    )
    (parsed_dir / "E09000033.json").write_text(json.dumps(hl_only), encoding="utf-8")
    (raw_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    db_path = tmp_path / "fail_closed.db"
    build_index(parsed_dir, LPAS_CSV, HOTSPOTS, db_path, raw_dir=raw_dir)

    eng = LCCRetrievalEngine(db_path)
    try:
        assert eng.search("cycling", borough="Southwark")["abstained"] is True
        assert eng.search("cycling", borough="Wandsworth")["abstained"] is True
        assert eng.search("cycling", borough="Hounslow")["abstained"] is True
        hl_res = eng.search("cycling", borough="Westminster")
        assert hl_res["abstained"] is False
        assert hl_res["headline_quarantined"] is True
        assert "headline totals withheld" in hl_res["headline_caveat"].lower()
        assert "verified from council source" not in hl_res["headline_caveat"].lower()
    finally:
        eng.close()

    monkeypatch.setattr(api_main, "DB_PATH", db_path)
    client = TestClient(api_main.app)
    boroughs = {b["lpa_code"]: b for b in client.get("/api/boroughs").json()["boroughs"]}
    assert boroughs["E09000028"]["quarantined"] is True
    assert boroughs["E09000032"]["quarantined"] is True
    assert any(f.startswith("POTS_VERIFICATION_FAILED:") for f in boroughs["E09000032"]["reconciliation_flags"])
    assert boroughs["E09000018"]["quarantined"] is True
    assert any(f.startswith("POTS_VERIFICATION_FAILED:") for f in boroughs["E09000018"]["reconciliation_flags"])
    assert boroughs["E09000033"]["quarantined"] is False
    assert boroughs["E09000033"]["headline_quarantined"] is True
    assert boroughs["E09000033"]["unspent_borough_cil_gbp"] is None
    assert boroughs["E09000033"]["validate_issue_url"].startswith("https://github.com/")
    map_codes = {p["lpa_code"] for p in client.get("/api/map", params={"include_unverified": True}).json()["pots"]}
    assert "E09000028" not in map_codes
    assert "E09000032" not in map_codes
    assert "E09000018" not in map_codes
    assert "E09000033" in map_codes

"""The two City S106 spend rows must not open a general MCIL exception."""
from __future__ import annotations

import copy
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from eval.eval_retrieval import evaluate
from scripts.city_s106_exception import (
    DESCRIPTION,
    LABEL,
    SOURCE,
    TABLE,
    city_s106_exception_key,
    is_verified_city_s106_spend,
)
from scripts.extract_and_validate import _city_amount_in_cited_row
from scripts.extract_and_validate import validate_record as _validate_record
from scripts.retrieval_engine import build_index

ROOT = Path(__file__).resolve().parent.parent


def validate_business_rules_without_source_audit(*args, **kwargs):
    kwargs.setdefault("require_raw_dir", False)
    return _validate_record(*args, **kwargs)


def _city() -> dict:
    return json.loads((ROOT / "parsed" / "E09000001.json").read_text(encoding="utf-8"))


def test_synthetic_source_mode_is_limited_to_checked_in_sample_fixture(tmp_path: Path) -> None:
    parsed = tmp_path / "parsed"
    parsed.mkdir()
    with pytest.raises(ValueError, match="restricted to the checked-in sample_data/parsed fixtures"):
        build_index(
            parsed,
            ROOT / "config/london_lpas.csv",
            ROOT / "config/lcc_danger_hotspots_2026.json",
            tmp_path / "index.db",
            allow_synthetic_sources=True,
        )


def test_city_zero_prose_requires_an_explicit_numeric_zero() -> None:
    assert _city_amount_in_cited_row(0.0, "Transport contribution", "Transport contribution: £0.00")
    assert not _city_amount_in_cited_row(
        0.0,
        "Transport contribution",
        "Transport contribution: none of the receipts are currently available.",
    )


def _cited_spend_rows() -> list[dict]:
    return [
        {
            "funding_stream": "S106",
            "category": "healthy_streets_public_realm",
            "status": "spent_in_year",
            "amount_gbp": amount,
            "source_table_type": "in_year_spend",
            "planning_ref": None,
            "site_address": "Moorgate",
            "postcode": None,
            "ward": None,
            "lat": None,
            "lon": None,
            "clawback_expiry_date": None,
            "description": DESCRIPTION,
            "citation": {"source_url": SOURCE, "page_number": page, "table_ref": TABLE, "verbatim_row_label": LABEL},
        }
        for page, amount in ((27, 12796.34), (28, 4762.67))
    ]


def test_only_two_source_backed_city_spend_rows_match() -> None:
    record = _city()
    rows = _cited_spend_rows()
    record["transport_and_active_travel_pots"] = rows
    assert all(is_verified_city_s106_spend(record["lpa_code"], record["source_documents"], p) for p in rows)
    _, errors, _ = validate_business_rules_without_source_audit(record, audit_strict=True)
    assert not any("Mayoral CIL contamination" in error for error in errors), errors


@pytest.mark.parametrize("change", ["authority", "document", "source", "page", "amount", "status", "stream",
                                    "category", "description", "label", "table", "basis"])
def test_matching_name_alone_does_not_bypass_mcil_guard(change: str) -> None:
    record = _city()
    pot = copy.deepcopy(_cited_spend_rows()[0])
    docs = copy.deepcopy(record["source_documents"])
    code = record["lpa_code"]
    if change == "authority":
        code = "E09000002"
    elif change == "document":
        docs[0]["sha256"] = "0" * 64
    elif change in ("source", "page", "label", "table"):
        key = {"source": "source_url", "page": "page_number", "label": "verbatim_row_label", "table": "table_ref"}[change]
        pot["citation"][key] = "different"
    elif change == "amount":
        pot["amount_gbp"] += 1
    elif change == "status":
        pot["status"] = "allocated_unspent"
    elif change == "stream":
        pot["funding_stream"] = "Borough_CIL"
    elif change == "category":
        pot["category"] = "cycling_active_travel"
    elif change == "description":
        pot["description"] += " Mayoral CIL"
    else:
        pot["source_table_type"] = "remaining_balance"
    assert not is_verified_city_s106_spend(code, docs, pot)
    record.update(lpa_code=code, source_documents=docs, transport_and_active_travel_pots=[pot])
    _, errors, _ = validate_business_rules_without_source_audit(record)
    assert any("Mayoral CIL contamination" in error for error in errors)


def test_index_and_evaluator_keep_spend_rows_and_reject_mcil(tmp_path: Path, verified_source_builder) -> None:
    record = _city()
    rows = _cited_spend_rows()
    dup = copy.deepcopy(rows[0])
    fake = copy.deepcopy(rows[0])
    fake["funding_stream"] = "Borough_CIL"
    assert city_s106_exception_key(record["lpa_code"], record["source_documents"], rows[0]) == ("27", 12796.34)
    record["transport_and_active_travel_pots"] = rows + [dup, fake]
    record["reconciliation_checks"]["needs_human_review"] = False
    # Keep the pinned City source for the exception check; prepend a separate
    # synthetic main source to satisfy build_index's local-byte fixture gate.
    record["source_documents"] = [{"doc_role": "main_ifs"}, *record["source_documents"]]
    verified_source_builder["attach"](record)
    parsed = tmp_path / "parsed"
    parsed.mkdir()
    (parsed / "E09000001.json").write_text(json.dumps(record), encoding="utf-8")
    db = tmp_path / "index.db"
    result = build_index(
        parsed, ROOT / "config/london_lpas.csv", ROOT / "config/lcc_danger_hotspots_2026.json", db,
        raw_dir=verified_source_builder["raw_dir"],
    )
    assert result["skipped_mcil"] == 2
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM pots WHERE status = 'spent_in_year'").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM pots WHERE status IN ('unallocated', 'allocated_unspent')").fetchone()[0] == 0
    golden = tmp_path / "golden.json"
    golden.write_text(json.dumps({"cases": [{"id": "city-spend", "query": "Crossrail Moorgate Urban Integration",
                                            "borough": "City of London", "expected_lpa_code": "E09000001",
                                            "expected_pot_ids": ["E09000001-POT-001", "E09000001-POT-002"]}]}), encoding="utf-8")
    report = evaluate(db, golden)
    assert report["all_gates_passed"] is True
    assert report["metrics"]["mayoral_cil_contamination"] == 0.0
    assert report["metrics"]["recall_at_5"] == 1.0

    # Tampering with provenance stored in SQLite must fail the evaluator gate.
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE pots SET source_table_type = 'remaining_balance' WHERE pot_id = 'E09000001-POT-001'")
        conn.commit()
    tampered = evaluate(db, golden)
    assert tampered["metrics"]["mayoral_cil_contamination"] > 0.0
    assert tampered["all_gates_passed"] is False

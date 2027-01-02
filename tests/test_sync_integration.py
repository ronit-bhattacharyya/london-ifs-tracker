"""Exercise the real promotion pipeline against synthetic, hash-pinned sources."""

from __future__ import annotations

import csv
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _ignore_transient_sync_artifacts(directory: str, names: list[str]) -> set[str]:
    """Keep local staging snapshots out of synthetic test fixtures."""
    if Path(directory).name != "data":
        return set()
    return {
        name
        for name in names
        if name.startswith(".lcc-stage-") or name == ".lcc-promotion.lock"
    }


def test_real_gates_promote_a_synthetic_snapshot(tmp_path: Path) -> None:
    """Use all 35 authorities and the real canonical retrieval suite, never live sources."""
    for name in ("scripts", "config", "eval", "parsed", "data", "sample_data"):
        shutil.copytree(
            REPO_ROOT / name,
            tmp_path / name,
            ignore=_ignore_transient_sync_artifacts,
        )
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    manifest = {}
    with (tmp_path / "config/london_lpas.csv").open(encoding="utf-8", newline="") as fh:
        primary_domains = {row["lpa_code"]: row["primary_domain"] for row in csv.DictReader(fh)}
    for path in sorted((tmp_path / "parsed").glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        code = record["lpa_code"]
        if record.get("compliance_status") == "missing_2025_26":
            continue
        url = f"https://fixture.invalid/{code}/synthetic.html"
        rows = []
        for section_name in ("cil_schedule_2_para_1", "s106_schedule_2_para_3"):
            section = record[section_name]
            for key, value in list(section.items()):
                if isinstance(value, dict) and "amount_gbp" in value:
                    value.update(amount_gbp=None, reporting_basis="not_reported", excludes_mayoral_cil=None)
                    value.pop("is_derived", None)
                    value.pop("derivation_note", None)
                    value["citation"] = {"source_url": "", "page_number": None,
                                         "table_ref": "Schedule 2 Summary", "verbatim_row_label": None}
                elif key in ("mayoral_cil_excluded_gbp", "total_unspent_borough_cil_gbp"):
                    section[key] = None
                elif key.endswith("_gbp_citation"):
                    del section[key]
        checks = record["reconciliation_checks"]
        checks["cil_retained_sum_diff_gbp"] = checks["s106_retained_sum_diff_gbp"] = None
        # Skip only the two source-hash-pinned City S106 rows when synthesizing fixture URLs/HTML.
        if code == "E09000001":
            from scripts.city_s106_exception import is_verified_city_s106_spend
            docs = record.get("source_documents") or []
            record["transport_and_active_travel_pots"] = [
                p for p in record.get("transport_and_active_travel_pots", [])
                if not is_verified_city_s106_spend(code, docs, p)
            ]
        for index, pot in enumerate(record.get("transport_and_active_travel_pots", [])):
            citation = pot["citation"]
            label = re.sub(r"\[[^]]*\]", "", str(citation.get("verbatim_row_label") or "")).strip()
            if not pot.get("lat") and not pot.get("lon"):
                label += f" fixture row {index + 1}"
            citation.update(source_url=url, page_number=f"page-{code}", table_id="synthetic-pots-table", col_header="Amount", raw_cell_text=f"£{float(pot['amount_gbp']):,.2f}", table_ref="Synthetic fixture table", verbatim_row_label=label)
            pot["source_table_type"] = {
                "unallocated": "remaining_balance", "allocated_unspent": "remaining_balance",
                "spent_in_year": "in_year_spend", "secured_not_received": "secured_agreement",
                "unverified": "gross_allocation",
            }[pot["status"]]
            funding_stream = str(pot["funding_stream"]).replace("_", " ")
            rows.append(
                f"<tr><td>{html.escape(label)}</td><td>{html.escape(funding_stream)}</td>"
                f"<td>£{float(pot['amount_gbp']):,.2f}</td></tr>"
            )
        content = (
            f"<html><body><section id='page-{code}'>"
            f"<h1>Infrastructure Funding Statement</h1>"
            f"<p>Synthetic integration source for {html.escape(record['lpa_name'])}.</p>"
            "<table id='synthetic-pots-table'><tr><th>Project</th><th>Funding stream</th><th>Amount</th></tr>"
            + "".join(rows)
            + "</table></section></body></html>"
        ).encode()
        doc = raw_dir / code / "synthetic.html"
        doc.parent.mkdir()
        doc.write_bytes(content)
        sha = hashlib.sha256(content).hexdigest()
        local_path = f"raw/{code}/synthetic.html"
        record["source_documents"] = [{
            "url": url, "file_type": "html", "sha256": sha, "local_path": local_path,
            "doc_role": "main_ifs", "reporting_year": "2025/26",
        }]
        manifest[code] = {
            "url": url, "sha256": sha, "local_path": local_path, "file_type": "html",
            "status": "downloaded_manual", "bytes_written": len(content),
            "source_page": f"https://{primary_domains[code]}/fixture",
        }
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    (raw_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    db = tmp_path / "data/lcc_search.db"
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    env = dict(os.environ, PYTHONUTF8="1")
    run = subprocess.run(
        [sys.executable, "-X", "utf8", "scripts/daily_sync.py"], cwd=tmp_path,
        env=env, text=True, capture_output=True, timeout=90,
    )
    assert run.returncode == 0, run.stdout + "\n" + run.stderr
    assert "Validated 35 LPA files: 35 passed, 0 failed" in run.stdout
    assert "Verified 100% geocode cache provenance" in run.stdout
    assert "Overall: ALL GATES PASSED" in run.stdout
    assert hashlib.sha256(db.read_bytes()).hexdigest() != before
    assert not any(Path(str(db) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"


def test_quarantined_lpas_keep_positive_queries_with_full_corpus(tmp_path: Path) -> None:
    from eval.eval_retrieval import evaluate
    from scripts.retrieval_engine import build_index

    parsed_dir = REPO_ROOT / "parsed"
    raw_dir = REPO_ROOT / "raw"
    db = tmp_path / "production.db"
    build_index(
        parsed_dir,
        REPO_ROOT / "config/london_lpas.csv",
        REPO_ROOT / "config/lcc_danger_hotspots_2026.json",
        db,
        raw_dir=raw_dir,
    )
    report = evaluate(
        db,
        REPO_ROOT / "eval/golden_queries.json",
        parsed_dir=parsed_dir,
        require_quarantine_references=True,
        raw_dir=raw_dir,
    )
    assert report["metrics"]["quarantine_reference_recall_at_5"] == 1.0
    assert report["metrics"]["quarantine_reference_safety"] == 1.0
    assert report["metrics"]["live_retrieval_lpa_coverage"] == 1.0
    references = [case for case in report["cases"] if case["type"] == "quarantine_reference"]
    assert references and all(case["passed"] for case in references)
    assert all(case["production_unverified_blocked"] for case in references)
    assert all(case["production_lpa_isolated"] for case in references)
    assert all(case["lpa_isolated"] and case["excluded_ids_absent"] for case in references)
    assert all(case["hotspot_within_bound"] for case in references)
    cell_quarantines = [case for case in report["cases"] if case["type"] == "cell_quarantine"]
    assert len(cell_quarantines) == 17
    assert all(case["passed"] for case in cell_quarantines)
    assert all(case["exact_source_values_retained"] for case in cell_quarantines)
    assert all(case["production_quarantine_enforced"] for case in cell_quarantines)
    assert report["metrics"]["unverified_source_value_precision"] == 1.0
    assert report["metrics"]["unverified_source_quarantine_safety"] == 1.0
    explicit_unverified = [case for case in references if case["production_status"] == "unverified"]
    assert explicit_unverified
    assert all(case["production_quarantine_enforced"] for case in explicit_unverified)
    retrievals = [case for case in report["cases"] if case["type"] == "retrieval"]
    brent_positive = next(case for case in retrievals if case["id"] == "L40_brent_grand_union_canal_bridge_spent")
    assert brent_positive["passed"]
    assert "E09000005-POT-007" in brent_positive["returned_ids"]
    assert any(
        case["id"] == "L07_brent_grand_union_canal_bridge" and case["passed"]
        for case in references
    )
    city_hotspot = next(
        case for case in retrievals if case["id"] == "L06_city_new_bridge_hotspot_proximity"
    )
    assert city_hotspot["passed"] and "E09000001-POT-020" in city_hotspot["returned_ids"]

    canonical = json.loads((REPO_ROOT / "eval/golden_queries.json").read_text(encoding="utf-8"))
    limited_cases = [case for case in canonical["cases"] if case["id"] in {
        "L07_brent_grand_union_canal_bridge",
        "L40_brent_grand_union_canal_bridge_spent",
    }]
    limited_golden = tmp_path / "limited-live-coverage.json"
    limited_golden.write_text(json.dumps({"cases": limited_cases}), encoding="utf-8")
    limited = evaluate(
        db,
        limited_golden,
        parsed_dir=parsed_dir,
        require_quarantine_references=True,
        enforce_gates=True,
        raw_dir=raw_dir,
    )
    assert limited["metrics"]["live_retrieval_lpa_coverage"] < 1.0
    assert limited["gates"]["live_retrieval_lpa_coverage"]["passed"] is False

    failed_positive_cases = json.loads(json.dumps(limited_cases))
    failed_positive = next(case for case in failed_positive_cases if not case.get("expect_abstain"))
    failed_positive["expected_pot_ids"] = ["missing-expected-pot"]
    failed_positive_golden = tmp_path / "failed-positive-coverage.json"
    failed_positive_golden.write_text(json.dumps({"cases": failed_positive_cases}), encoding="utf-8")
    failed_positive_report = evaluate(
        db,
        failed_positive_golden,
        parsed_dir=parsed_dir,
        require_quarantine_references=True,
        enforce_gates=True,
        raw_dir=raw_dir,
    )
    assert failed_positive_report["metrics"]["live_retrieval_lpa_coverage"] == 0.0

    tampered_parsed = tmp_path / "tampered-parsed"
    shutil.copytree(parsed_dir, tampered_parsed)
    wandsworth = tampered_parsed / "E09000032.json"
    wandsworth_record = json.loads(wandsworth.read_text(encoding="utf-8"))
    wandsworth_record["transport_and_active_travel_pots"][0]["description"] += " fixture-only snapshot change"
    wandsworth.write_text(json.dumps(wandsworth_record), encoding="utf-8")
    try:
        evaluate(
            db,
            REPO_ROOT / "eval/golden_queries.json",
            tampered_parsed,
            require_quarantine_references=True,
            raw_dir=raw_dir,
        )
    except ValueError as exc:
        assert "production index content differs from parsed snapshot in table " in str(exc)
    else:
        raise AssertionError("candidate index/parsed snapshot mismatch was not rejected")

    tampered_db = tmp_path / "tampered-db.db"
    shutil.copy2(db, tampered_db)
    with closing(sqlite3.connect(tampered_db)) as connection:
        cursor = connection.execute(
            "UPDATE pots SET description = ? WHERE pot_id = ?",
            ("fixture-only index change", "E09000027-POT-001"),
        )
        assert cursor.rowcount == 1
        connection.commit()
    try:
        evaluate(
            tampered_db,
            REPO_ROOT / "eval/golden_queries.json",
            parsed_dir=parsed_dir,
            require_quarantine_references=True,
            raw_dir=raw_dir,
        )
    except ValueError as exc:
        assert "production index content differs from parsed snapshot in table pots" in str(exc)
    else:
        raise AssertionError("candidate index content mismatch was not rejected")

    empty_golden = tmp_path / "empty-golden.json"
    empty_golden.write_text(json.dumps({"cases": []}), encoding="utf-8")
    optional = evaluate(db, empty_golden, parsed_dir=parsed_dir, raw_dir=raw_dir)
    assert optional["metrics"]["quarantine_reference_recall_at_5"] == 0.0
    assert optional["gates"]["quarantine_reference_recall_at_5"]["passed"] is None
    required = evaluate(
        db,
        empty_golden,
        parsed_dir=parsed_dir,
        require_quarantine_references=True,
        raw_dir=raw_dir,
    )
    assert required["gates"]["quarantine_reference_recall_at_5"]["passed"] is False

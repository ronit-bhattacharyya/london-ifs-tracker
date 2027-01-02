#!/usr/bin/env python3
"""
Blocking CI Retrieval Evaluator for the LCC Developer Cash Search Engine.

Runs golden queries against a staging or production SQLite index built by
scripts/retrieval_engine.py and enforces hard quality gates when --enforce-gates is passed:
  - borough_isolation_precision == 1.00
  - citation_completeness       == 1.00
  - mayoral_cil_contamination   == 0.00
  - abstention_accuracy         == 1.00
  - exclusion_accuracy          == 1.00
  - recall_at_5                 >= 0.90
  - mrr                         >= 0.85
  - p95_latency_ms              <= 150.0
  - unverified_source_value_precision == 1.00
  - unverified_source_quarantine_safety == 1.00
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

# Allow running from repo root or eval/
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from city_s106_exception import city_s106_indexed_exception_key  # noqa: E402
from retrieval_engine import MCIL_DENYLIST, LCCRetrievalEngine, build_index, parsed_snapshot_sha256  # noqa: E402

GATES = {
    "borough_isolation_precision": ("==", 1.0),
    "citation_completeness": ("==", 1.0),
    "mayoral_cil_contamination": ("==", 0.0),
    "abstention_accuracy": ("==", 1.0),
    "exclusion_accuracy": ("==", 1.0),
    "recall_at_5": (">=", 0.90),
    "mrr": (">=", 0.85),
    "p95_latency_ms": ("<=", 150.0),
    "live_retrieval_lpa_coverage": ("==", 1.0),
    "quarantine_reference_recall_at_5": ("==", 1.0),
    "quarantine_reference_safety": ("==", 1.0),
    "unverified_source_value_precision": ("==", 1.0),
    "unverified_source_quarantine_safety": ("==", 1.0),
}


def _candidate_index_rows(db_path: Path, table: str) -> list[tuple]:
    with closing(sqlite3.connect(db_path)) as connection:
        if table == "meta":
            rows = connection.execute(
                "SELECT key, value FROM meta WHERE key NOT IN ('built_at_utc', 'parsed_snapshot_sha256', 'sync_promotion_id') ORDER BY key"
            ).fetchall()
            return [(key, json.loads(value) if key == "idf_json" else value) for key, value in rows]
        query = f"SELECT * FROM {table} ORDER BY 1"
        return connection.execute(query).fetchall()


def _evaluate_quarantine_references(
    cases: list[dict], parsed_dir: Path, production_db_path: Path, raw_dir: Path | None = None
) -> tuple[dict, list[dict]]:
    refs = [
        case for case in cases
        if case.get("expect_abstain") and case.get("expected_pot_ids")
        and not case.get("expect_cell_quarantine")
    ]
    if not refs:
        return {name: 0.0 for name in GATES if name.startswith("quarantine_")}, []
    quarantined_lpas = {
        record["lpa_code"]
        for path in parsed_dir.glob("*.json")
        for record in [json.loads(path.read_text(encoding="utf-8"))]
        if record.get("reconciliation_checks", {}).get("needs_human_review")
    }
    with tempfile.TemporaryDirectory(prefix="lcc-reference-") as tmp:
        candidate_check_db = Path(tmp) / "candidate-check.db"
        build_index(
            parsed_dir,
            REPO_ROOT / "config/london_lpas.csv",
            REPO_ROOT / "config/lcc_danger_hotspots_2026.json",
            candidate_check_db,
            raw_dir=raw_dir,
        )
        for table in ("meta", "parsed_snapshot_records", "lpas", "hotspots", "pots", "pots_fts"):
            production_rows = _candidate_index_rows(production_db_path, table)
            parsed_rows = _candidate_index_rows(candidate_check_db, table)
            if production_rows != parsed_rows:
                detail = ""
                if table == "meta":
                    production_meta = dict(production_rows)
                    parsed_meta = dict(parsed_rows)
                    changed_keys = sorted(
                        key
                        for key in production_meta.keys() | parsed_meta.keys()
                        if production_meta.get(key) != parsed_meta.get(key)
                    )
                    detail = f" (differing keys: {', '.join(changed_keys)})"
                raise ValueError(
                    f"production index content differs from parsed snapshot in table {table}{detail}"
                )
        with closing(sqlite3.connect(production_db_path)) as connection:
            row = connection.execute(
                "SELECT value FROM meta WHERE key = 'parsed_snapshot_sha256'"
            ).fetchone()
        if not row or row[0] != parsed_snapshot_sha256(parsed_dir):
            raise ValueError("production index does not match the exact parsed snapshot")
        parsed = Path(tmp) / "parsed"
        shutil.copytree(parsed_dir, parsed)
        for code in {case["expected_lpa_code"] for case in refs}:
            path = parsed / f"{code}.json"
            rec = json.loads(path.read_text(encoding="utf-8"))
            rec["reconciliation_checks"]["needs_human_review"] = False
            path.chmod(path.stat().st_mode | 0o200)
            path.write_text(json.dumps(rec), encoding="utf-8")
        db = Path(tmp) / "reference.db"
        build_index(
            parsed,
            REPO_ROOT / "config/london_lpas.csv",
            REPO_ROOT / "config/lcc_danger_hotspots_2026.json",
            db,
            raw_dir=raw_dir,
        )
        engine = LCCRetrievalEngine(db)
        production_engine = LCCRetrievalEngine(production_db_path)
        recalls, safety, reports = [], [], []
        try:
            for case in refs:
                expected = set(case["expected_pot_ids"])
                opts: dict[str, Any] = {key: case.get(key) for key in ("borough", "funding_stream", "category", "max_clawback_months", "max_hotspot_dist_m")}
                opts.update(query=case["query"], top_k=5)
                hidden = True
                if case.get("shadow_status") == "unverified":
                    default = engine.search(**opts)
                    hidden = not expected.intersection(h["pot_id"] for h in default["results"])
                production_quarantined = case["expected_lpa_code"] in quarantined_lpas
                production_status = case.get("status")
                if production_quarantined and case.get("shadow_status") == "unverified":
                    production_status = "unverified"
                production = production_engine.search(**opts, status=production_status)
                production_lpa_isolated = production.get("lpa_code") == case["expected_lpa_code"]
                production_expected_hidden = not expected.intersection(
                    hit["pot_id"] for hit in production["results"]
                )
                production_quarantine_enforced = bool(
                    not production_quarantined
                    or (
                        production_lpa_isolated
                        and production.get("abstained")
                        and production.get("quarantined")
                        and not production["results"]
                    )
                )
                production_blocked = production_expected_hidden and production_quarantine_enforced
                result = engine.search(**opts, status=case.get("shadow_status", case.get("status")))
                returned = [hit["pot_id"] for hit in result["results"]]
                found = expected.intersection(returned)
                recalls.append(len(found) / len(expected))
                blocked = set(case.get("excluded_pot_ids", []))
                hotspot_within_bound = True
                safe = (
                    result["lpa_code"] == case["expected_lpa_code"]
                    and not blocked.intersection(returned)
                    and hidden
                    and production_blocked
                )
                if case.get("max_hotspot_dist_m") is not None:
                    target = next((h for h in result["results"] if h["pot_id"] in expected), None)
                    nearest = target.get("nearest_hotspot") if target else None
                    hotspot_within_bound = bool(
                        nearest and nearest["distance_m"] <= case["max_hotspot_dist_m"]
                    )
                    safe = safe and hotspot_within_bound
                passed = len(found) == len(expected) and safe
                safety.append(safe)
                reports.append({
                    "id": case["id"],
                    "type": "quarantine_reference",
                    "passed": passed,
                    "production_unverified_blocked": production_blocked,
                    "production_target_hidden_by_default": production_expected_hidden,
                    "production_quarantine_enforced": production_quarantine_enforced,
                    "production_status": production_status,
                    "production_lpa_isolated": production_lpa_isolated,
                    "lpa_isolated": result["lpa_code"] == case["expected_lpa_code"],
                    "excluded_ids_absent": not blocked.intersection(returned),
                    "hidden_by_default": hidden,
                    "hotspot_within_bound": hotspot_within_bound,
                })
        finally:
            engine.close()
            production_engine.close()
    return {
        "quarantine_reference_recall_at_5": round(sum(recalls) / len(recalls), 4),
        "quarantine_reference_safety": float(all(safety)),
    }, reports


def _evaluate_cell_quarantine_references(
    cases: list[dict], parsed_dir: Path, production_db_path: Path
) -> tuple[dict, list[dict]]:
    """Keep exact source values while checking that cells without proof stay hidden."""
    refs = [case for case in cases if case.get("expect_cell_quarantine")]
    if not refs:
        return {
            "unverified_source_value_precision": 1.0,
            "unverified_source_quarantine_safety": 1.0,
        }, []

    with closing(sqlite3.connect(production_db_path)) as connection:
        indexed_ids = {row[0] for row in connection.execute("SELECT pot_id FROM pots")}

    engine = LCCRetrievalEngine(production_db_path)
    value_checks = 0
    value_preserved = 0
    safety_checks: list[bool] = []
    reports: list[dict] = []
    try:
        for case in refs:
            expected = set(case.get("expected_pot_ids") or [])
            # Synthetic pipeline fixtures provide hash-pinned cells and exercise
            # the positive retrieval gate above. Only production-missing targets
            # belong in this fail-closed reference check.
            if expected.issubset(indexed_ids):
                continue

            code = str(case.get("expected_lpa_code") or "")
            source_path = parsed_dir / f"{code}.json"
            record = json.loads(source_path.read_text(encoding="utf-8")) if source_path.is_file() else {}
            source_pots = {
                f"{code}-POT-{index:03d}": pot
                for index, pot in enumerate(record.get("transport_and_active_travel_pots", []), start=1)
            }
            expected_amounts = case.get("expected_amounts_gbp") or {}
            exact_values = bool(expected) and expected.issubset(source_pots)
            for pot_id in expected:
                value_checks += 1
                pot = source_pots.get(pot_id)
                expected_amount = expected_amounts.get(pot_id)
                exact = (
                    pot is not None
                    and isinstance(pot.get("amount_gbp"), (int, float))
                    and not isinstance(pot.get("amount_gbp"), bool)
                    and isinstance(expected_amount, (int, float))
                    and not isinstance(expected_amount, bool)
                    and float(pot["amount_gbp"]) == float(expected_amount)
                )
                exact_values = exact_values and exact
                value_preserved += int(exact)

            opts: dict[str, Any] = {
                key: case.get(key)
                for key in (
                    "borough", "funding_stream", "category", "max_clawback_months", "max_hotspot_dist_m"
                )
            }
            result = engine.search(
                query=case["query"],
                status=case.get("status"),
                top_k=5,
                **opts,
            )
            returned_ids = {hit["pot_id"] for hit in result["results"]}
            target_hidden = not expected.intersection(returned_ids)
            flags = result.get("reconciliation_flags") or []
            verification_flag = any("POTS_VERIFICATION_FAILED" in flag for flag in flags)
            isolated = result.get("lpa_code") == code
            blocked = bool(
                isolated
                and result.get("abstained")
                and result.get("quarantined")
                and not result["results"]
                and target_hidden
                and verification_flag
            )
            passed = exact_values and blocked
            safety_checks.append(blocked)
            reports.append({
                "id": case["id"],
                "type": "cell_quarantine",
                "passed": passed,
                "exact_source_values_retained": exact_values,
                "production_target_hidden": target_hidden,
                "production_quarantine_enforced": blocked,
                "production_verification_flag_present": verification_flag,
                "lpa_isolated": isolated,
                "expected_ids": sorted(expected),
                "returned_ids": sorted(returned_ids),
            })
    finally:
        engine.close()

    return {
        "unverified_source_value_precision": (
            round(value_preserved / value_checks, 4) if value_checks else 1.0
        ),
        "unverified_source_quarantine_safety": float(all(safety_checks)),
    }, reports


def evaluate(
    db_path: Path,
    golden_path: Path,
    parsed_dir: Path = REPO_ROOT / "parsed",
    require_quarantine_references: bool = False,
    enforce_gates: bool = False,
    raw_dir: Path | None = None,
) -> dict:
    golden = json.loads(golden_path.read_text(encoding="utf-8"))
    engine = LCCRetrievalEngine(db_path)
    indexed_pot_ids = {
        row[0] for row in engine.conn.execute("SELECT pot_id FROM pots").fetchall()
    }
    cell_quarantine_blocked_ids = {
        case["id"]
        for case in golden["cases"]
        if case.get("expect_cell_quarantine")
        and not set(case.get("expected_pot_ids") or []).issubset(indexed_pot_ids)
    }
    active_lpa_codes = {
        row[0]
        for row in engine.conn.execute(
            """
            SELECT l.lpa_code
            FROM lpas AS l
            WHERE l.needs_human_review = 0
              AND l.compliance_status NOT IN ('missing_2025_26', 'legacy_transition')
            """
        ).fetchall()
    }

    isolation_total = 0
    isolation_pass = 0
    citation_total = 0
    citation_pass = 0
    mcil_hits = 0
    abstention_total = 0
    abstention_pass = 0
    exclusion_total = 0
    exclusion_pass = 0
    recalls = []
    mrrs = []
    latencies = []
    case_reports = []
    successful_live_retrieval_lpas: set[str] = set()
    seen_city_s106_keys: set[tuple[str, float]] = set()

    try:
        for case in golden["cases"]:
            cell_quarantine_blocked = case["id"] in cell_quarantine_blocked_ids
            if (
                case.get("expect_abstain")
                and case.get("expected_pot_ids")
                and (not case.get("expect_cell_quarantine") or cell_quarantine_blocked)
            ):
                # These cases are positive fixtures for the quarantine-reference
                # gates below, not live abstention or retrieval examples.
                continue
            res = engine.search(
                query=case["query"],
                borough=case.get("borough"),
                funding_stream=case.get("funding_stream"),
                category=case.get("category"),
                status=case.get("status"),
                max_clawback_months=case.get("max_clawback_months"),
                max_hotspot_dist_m=case.get("max_hotspot_dist_m"),
                top_k=5,
            )
            latencies.append(res["latency_ms"])
            hits = res["results"]

            # Abstention cases (e.g., missing 2025/26 LPA)
            case_expects_abstain = bool(case.get("expect_abstain")) and not (
                case.get("expect_cell_quarantine") and not cell_quarantine_blocked
            )
            if case_expects_abstain:
                abstention_total += 1
                ok = bool(res["abstained"] and res["foi_recommended"] and len(hits) == 0)
                expected_abstention_lpa = case.get("expected_lpa_code")
                if expected_abstention_lpa and res.get("lpa_code") != expected_abstention_lpa:
                    ok = False
                if ok:
                    abstention_pass += 1
                case_reports.append({"id": case["id"], "type": "abstention", "passed": ok})
                continue

            # Borough isolation check
            exp_lpa = case.get("expected_lpa_code")
            if exp_lpa:
                isolation_total += 1
                if exp_lpa == "__UNRESOLVED__":
                    isolated = bool(res.get("borough_unresolved") and res.get("lpa_code") is None and not hits)
                else:
                    isolated = bool(res.get("lpa_code") == exp_lpa and all(h["lpa_code"] == exp_lpa for h in hits))
                if isolated:
                    isolation_pass += 1
                case_reports.append({"id": case["id"], "type": "borough_isolation", "passed": isolated})

            # Citation completeness & Mayoral CIL contamination check
            for h in hits:
                citation_total += 1
                cit = h.get("citation") or {}
                if cit.get("source_url") and cit.get("page_number") not in (None, "") and cit.get("verbatim_row_label"):
                    citation_pass += 1
                blob = f"{h.get('description', '')} {cit.get('verbatim_row_label', '')}".lower()
                matched_bad = [bad for bad in MCIL_DENYLIST if bad in blob]
                if matched_bad:
                    exc_key = (
                        city_s106_indexed_exception_key(h.get("lpa_code", ""), h)
                        if matched_bad == ["crossrail"]
                        else None
                    )
                    if exc_key is not None and exc_key not in seen_city_s106_keys:
                        seen_city_s106_keys.add(exc_key)
                    else:
                        mcil_hits += 1

            # Recall@5 and MRR
            expected_ids = set(case.get("expected_pot_ids") or [])
            if expected_ids:
                returned_ids = [h["pot_id"] for h in hits]
                excluded_ids = set(case.get("excluded_pot_ids") or [])
                expected_retrievable = expected_ids - excluded_ids
                found = expected_retrievable.intersection(returned_ids)
                excluded_absent = not excluded_ids.intersection(returned_ids)
                recall = None
                if expected_retrievable:
                    recall = len(found) / len(expected_retrievable)
                    recalls.append(recall)
                if excluded_ids:
                    exclusion_total += len(excluded_ids)
                    exclusion_pass += len(excluded_ids - set(returned_ids))

                rr = None
                if expected_retrievable:
                    rr = 0.0
                    for rank, pid in enumerate(returned_ids, start=1):
                        if pid in expected_retrievable:
                            rr = 1.0 / rank
                            break
                    mrrs.append(rr)
                case_reports.append(
                    {
                        "id": case["id"],
                        "type": "retrieval",
                        "passed": bool(
                            expected_retrievable
                            and len(found) == len(expected_retrievable)
                            and excluded_absent
                            and (
                                not case.get("expected_lpa_code")
                                or res.get("lpa_code") == case["expected_lpa_code"]
                            )
                        ),
                        "recall_at_5": round(recall, 4) if recall is not None else None,
                        "rr": round(rr, 4) if rr is not None else None,
                        "returned_ids": returned_ids,
                        "expected_ids": sorted(expected_ids),
                        "excluded_ids": sorted(excluded_ids),
                    }
                )
                if (
                    expected_retrievable
                    and len(found) == len(expected_retrievable)
                    and excluded_absent
                    and case.get("expected_lpa_code") in active_lpa_codes
                    and res.get("lpa_code") == case["expected_lpa_code"]
                ):
                    successful_live_retrieval_lpas.add(case["expected_lpa_code"])
    finally:
        engine.close()

    reference_metrics, reference_reports = _evaluate_quarantine_references(
        golden["cases"], parsed_dir, db_path, raw_dir=raw_dir
    )
    case_reports.extend(reference_reports)
    cell_quarantine_metrics, cell_quarantine_reports = _evaluate_cell_quarantine_references(
        golden["cases"], parsed_dir, db_path
    )
    case_reports.extend(cell_quarantine_reports)
    live_lpa_coverage = (
        len(active_lpa_codes.intersection(successful_live_retrieval_lpas)) / len(active_lpa_codes)
        if active_lpa_codes
        else 0.0
    )

    lat_sorted = sorted(latencies)
    p95_idx = max(0, int(0.95 * len(lat_sorted)) - 1) if lat_sorted else 0
    metrics = {
        "borough_isolation_precision": round(isolation_pass / isolation_total, 4) if isolation_total else 1.0,
        "citation_completeness": round(citation_pass / citation_total, 4) if citation_total else 1.0,
        "mayoral_cil_contamination": round(mcil_hits / citation_total, 4) if citation_total else 0.0,
        "abstention_accuracy": round(abstention_pass / abstention_total, 4) if abstention_total else 1.0,
        "exclusion_accuracy": round(exclusion_pass / exclusion_total, 4) if exclusion_total else 1.0,
        "recall_at_5": round(sum(recalls) / len(recalls), 4) if recalls else 0.0,
        "mrr": round(sum(mrrs) / len(mrrs), 4) if mrrs else 0.0,
        "p95_latency_ms": round(lat_sorted[p95_idx], 2) if lat_sorted else 0.0,
        "live_retrieval_lpa_coverage": round(live_lpa_coverage, 4),
        **reference_metrics,
        **cell_quarantine_metrics,
    }

    has_quarantine_references = any(
        case.get("expect_abstain") and case.get("expected_pot_ids")
        and not case.get("expect_cell_quarantine")
        for case in golden["cases"]
    )
    has_cell_quarantine_references = any(
        case.get("expect_cell_quarantine") for case in golden["cases"]
    )
    gate_results: dict[str, dict[str, Any]] = {}
    all_passed = True
    for metric_name, (op, threshold) in GATES.items():
        val = metrics[metric_name]
        if metric_name == "live_retrieval_lpa_coverage" and not enforce_gates:
            gate_results[metric_name] = {"value": None, "rule": "requires enforced live suite", "passed": None}
            continue
        if metric_name.startswith("quarantine_") and not has_quarantine_references:
            if require_quarantine_references:
                ok = False
                gate_results[metric_name] = {"value": val, "rule": "requires reference cases", "passed": ok}
                all_passed = False
            else:
                gate_results[metric_name] = {"value": None, "rule": "not configured", "passed": None}
            continue
        if metric_name.startswith("unverified_source_") and not has_cell_quarantine_references:
            if require_quarantine_references:
                ok = False
                gate_results[metric_name] = {"value": val, "rule": "requires cell-quarantine reference cases", "passed": ok}
                all_passed = False
            else:
                gate_results[metric_name] = {"value": None, "rule": "not configured", "passed": None}
            continue
        if op == "==":
            ok = val == threshold
        elif op == ">=":
            ok = val >= threshold
        elif op == "<=":
            ok = val <= threshold
        else:
            ok = False
        gate_results[metric_name] = {
            "value": val,
            "rule": f"{op} {threshold}",
            "passed": ok,
        }
        if not ok:
            all_passed = False

    return {
        "all_gates_passed": all_passed,
        "metrics": metrics,
        "gates": gate_results,
        "cases": case_reports,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate LCC retrieval quality & enforce CI gates")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--golden", required=True, type=Path)
    parser.add_argument("--parsed-dir", type=Path, default=REPO_ROOT / "parsed")
    parser.add_argument("--raw-dir", type=Path, default=None)
    parser.add_argument("--enforce-gates", action="store_true", help="Exit non-zero if any CI gate fails")
    parser.add_argument(
        "--require-quarantine-references",
        action="store_true",
        help="Fail when no positive quarantine reference cases are present",
    )
    parser.add_argument("--report-out", type=Path, default=None)
    args = parser.parse_args()

    report = evaluate(
        args.db,
        args.golden,
        args.parsed_dir,
        args.require_quarantine_references,
        args.enforce_gates,
        raw_dir=args.raw_dir,
    )
    if args.report_out:
        args.report_out.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("=== LCC Retrieval CI Evaluation Report ===")
    for name, g in report["gates"].items():
        tag = "SKIP" if g["passed"] is None else ("PASS" if g["passed"] else "FAIL")
        print(f"  [{tag}] {name:30s}: {g['value']}  (gate: {g['rule']})")
    print(f"Overall: {'ALL GATES PASSED' if report['all_gates_passed'] else 'GATE FAILURE'}")

    if (args.enforce_gates or args.require_quarantine_references) and not report["all_gates_passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

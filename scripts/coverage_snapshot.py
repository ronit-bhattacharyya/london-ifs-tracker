#!/usr/bin/env python3
"""Check index coverage counts and write a revision-stamped JSON artifact."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

DEFAULT_LPAS_CSV = Path(__file__).resolve().parent.parent / "config" / "london_lpas.csv"
PUBLISHED_STATUSES = {"published_on_time", "published_late", "published_date_unknown"}
ALLOWED_STATUSES = PUBLISHED_STATUSES | {"missing_2025_26", "legacy_transition"}
LEGACY_ONLY_CODES = {"MDC-LLDC"}
PRODUCTION_REGISTER_COUNT = 35


def _load_manifest_codes(lpas_csv: Path) -> set[str]:
    if not lpas_csv.exists():
        raise FileNotFoundError(f"Required LPA manifest not found: {lpas_csv}")
    seen: set[str] = set()
    duplicates: list[str] = []
    blank_rows: list[int] = []
    with lpas_csv.open(encoding="utf-8", newline="") as fh:
        for row_num, row in enumerate(csv.DictReader(fh), start=2):
            code = (row.get("lpa_code") or "").strip()
            if not code:
                blank_rows.append(row_num)
                continue
            if code in seen:
                duplicates.append(code)
            seen.add(code)
    if blank_rows:
        raise ValueError(f"Manifest {lpas_csv} has blank lpa_code on row(s): {blank_rows}")
    if duplicates:
        raise ValueError(f"Manifest {lpas_csv} has duplicate lpa_code(s): {sorted(set(duplicates))}")
    if not seen:
        raise ValueError(f"Manifest {lpas_csv} is empty.")
    if lpas_csv.resolve() == DEFAULT_LPAS_CSV.resolve() and len(seen) != PRODUCTION_REGISTER_COUNT:
        raise ValueError(
            f"Production manifest {lpas_csv} expected {PRODUCTION_REGISTER_COUNT} entries, got {len(seen)}."
        )
    return seen


def _is_valid_iso_timestamp(value: str | None) -> bool:
    if not value:
        return False
    if value.endswith("-00:00"):
        return False
    try:
        parsed = dt.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return parsed.tzinfo is not None and parsed.utcoffset() == dt.timedelta(0)
    except ValueError:
        return False


def summarize(db: Path, lpas_csv: Path = DEFAULT_LPAS_CSV) -> dict[str, Any]:
    csv_codes = _load_manifest_codes(lpas_csv)

    db_uri = f"{db.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        meta = {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM meta")}
        lpa_cols = {r[1] for r in conn.execute("PRAGMA table_info(lpas)").fetchall()}
        pots_verified_expr = (
            "COALESCE(pots_verified_for_search, 0) AS pots_verified_for_search"
            if "pots_verified_for_search" in lpa_cols
            else "0 AS pots_verified_for_search"
        )
        register = conn.execute(
            f"SELECT lpa_code,lpa_name,compliance_status,needs_human_review,{pots_verified_expr} FROM lpas"
        ).fetchall()
        register_codes = [r["lpa_code"] for r in register]
        duplicate_register_codes = sorted(code for code, count in Counter(register_codes).items() if count > 1)
        register_by_code = {r["lpa_code"]: r for r in register}
        statuses = {
            r["compliance_status"]: r["n"]
            for r in conn.execute("SELECT compliance_status,COUNT(*) n FROM lpas GROUP BY compliance_status")
        }
        pots = dict(conn.execute("SELECT lpa_code,COUNT(*) FROM pots GROUP BY lpa_code").fetchall())
        total_pots = conn.execute("SELECT COUNT(*) FROM pots").fetchone()[0]

        published_rows = [r for r in register if r["compliance_status"] in PUBLISHED_STATUSES]
        published_codes = {r["lpa_code"] for r in published_rows}
        invalid_review_flags = [
            r["lpa_code"]
            for r in register
            if r["needs_human_review"] not in (0, 1) or r["pots_verified_for_search"] not in (0, 1)
        ]
        quarantined_published = [r for r in published_rows if r["needs_human_review"] == 1]
        fully_quarantined_published = [
            r for r in published_rows if r["needs_human_review"] == 1 and r["pots_verified_for_search"] != 1
        ]
        non_published_flagged = [
            r
            for r in register
            if r["compliance_status"] not in (PUBLISHED_STATUSES | {"legacy_transition"}) and r["needs_human_review"] == 1
        ]
        eligible_published_codes = published_codes - {r["lpa_code"] for r in fully_quarantined_published}
        missing = [r for r in register if r["compliance_status"] == "missing_2025_26"]
        unknown_statuses = sorted(set(statuses.keys()) - ALLOWED_STATUSES)
        legacy_codes_in_db = {
            r["lpa_code"] for r in register if r["compliance_status"] == "legacy_transition"
        }
        invalid_pot_owners = {
            code: count for code, count in pots.items() if count and code not in eligible_published_codes
        }
        built_at_utc = meta.get("built_at_utc")

        checks: dict[str, bool] = {
            "register_authority_codes_unique": not duplicate_register_codes,
            "register_matches_lpas_csv": set(register_by_code.keys()) == csv_codes,
            "all_statuses_allowed": not unknown_statuses,
            "review_flags_are_boolean": not invalid_review_flags,
            "legacy_codes_match_expected": legacy_codes_in_db == LEGACY_ONLY_CODES,
            "statuses_cover_register": sum(statuses.values()) == len(register),
            "valid_database_built_at_utc": _is_valid_iso_timestamp(built_at_utc),
            "pot_count_matches_metadata": total_pots == int(meta.get("pot_count", -1)),
            "all_pots_owned_by_eligible_published": not invalid_pot_owners,
            "no_review_flags_outside_published_or_legacy": not non_published_flagged,
            "quarantined_absent_from_pots_table": all(
                not pots.get(r["lpa_code"], 0) for r in fully_quarantined_published
            ),
            "missing_absent_from_pots_table": all(not pots.get(r["lpa_code"], 0) for r in missing),
        }

        if not all(checks.values()):
            raise ValueError(
                f"Coverage snapshot checks failed: {checks} "
                f"(unknown_statuses={unknown_statuses}, "
                f"invalid_review_flags={invalid_review_flags}, "
                f"duplicate_register_codes={duplicate_register_codes}, "
                f"legacy_codes_in_db={sorted(legacy_codes_in_db)}, "
                f"invalid_pot_owners={invalid_pot_owners}, "
                f"non_published_flagged={[r['lpa_code'] for r in non_published_flagged]}, "
                f"database_built_at_utc={built_at_utc!r})"
            )

        raw_skipped_mcil = meta.get("skipped_mcil")
        skipped_mcil = int(raw_skipped_mcil) if raw_skipped_mcil is not None else None

        event_path = os.environ.get("GITHUB_EVENT_PATH")
        event = json.loads(Path(event_path).read_text(encoding="utf-8")) if event_path else {}
        head_sha = ((event.get("pull_request") or {}).get("head") or {}).get("sha")
        return {
            "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "workflow_event_sha": os.environ.get("GITHUB_SHA"),
            "pull_request_head_sha": head_sha,
            "database_built_at_utc": built_at_utc,
            "counts": {
                "coverage_register_entries": len(register),
                "published_authorities": len(published_codes),
                "published_on_time_authorities": statuses.get("published_on_time", 0),
                "published_late_authorities": statuses.get("published_late", 0),
                "published_date_unknown_authorities": statuses.get("published_date_unknown", 0),
                "published_but_quarantined": len(quarantined_published),
                "published_not_quarantined": len(eligible_published_codes),
                "missing_current_authorities": len(missing),
                "legacy_transition_entries": len(legacy_codes_in_db),
                "authorities_with_indexed_pots": len([c for c, n in pots.items() if n > 0]),
                "indexed_pot_rows": total_pots,
                "builder_reported_skipped_mcil": skipped_mcil,
            },
            "quarantined_authorities": [
                {"lpa_code": r["lpa_code"], "lpa_name": r["lpa_name"]} for r in quarantined_published
            ],
            "checks": checks,
            "scope_note": (
                "Manifest integrity (no blanks/duplicates), allowed statuses (including unknown publication dates), "
                "LLDC legacy classification, valid build timestamp, pot ownership against eligible published "
                "non-quarantined entries, and absence from the pots table are checked. Search-path retrieval "
                "exclusion, source classifications, and Mayoral CIL pass-through labels are not independently verified here."
            ),
        }
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--lpas-csv",
        type=Path,
        default=DEFAULT_LPAS_CSV,
        help="Path to config/london_lpas.csv for required register reconciliation",
    )
    args = parser.parse_args()
    snapshot = summarize(args.db, lpas_csv=args.lpas_csv)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(snapshot, indent=2))


if __name__ == "__main__":
    main()

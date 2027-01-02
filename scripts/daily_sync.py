#!/usr/bin/env python3
"""
Daily Incremental Tracker Refresh for London Developer Cash Search Engine.

Workflow:
  1. Checks HTTP ETag / Last-Modified / SHA-256 for seeded IFS URLs in config/london_lpas.csv
     (when --check-remote is enabled) and logs newly published or updated IFS statements
     without overwriting existing sha256/local_path provenance in raw/manifest.json.
  2. Validates captured inputs; production promotion requires strict raw-document and
     geocode-cache provenance checks. Non-promoting CI runs can use offline data.
  3. Rebuilds a private staging hybrid index.
  4. Runs blocking CI quality gates (eval/eval_retrieval.py --enforce-gates).
  5. ONLY if gates exit 0, atomically swaps staging DB -> data/lcc_search.db and appends
     diffs (new pots, compliance transitions, expiring clawbacks) to data/daily_changelog.json.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import datetime as dt
import hashlib
import importlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
import urllib.request
import uuid
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

workspace_module = importlib.import_module(
    "staging_workspace" if __package__ in (None, "") else f"{__package__}.staging_workspace"
)
refresh_workspace = workspace_module.refresh_workspace
try:
    from .sqlite_publication import (
        atomic_write_json,
        backup_snapshot_with_recovery,
        locked_live_target,
        open_read_snapshot,
        promotion_lock,
        recover_pending_changelog,
        snapshot_summary,
        stamp_promotion_id,
    )
except ImportError:
    from sqlite_publication import (
        atomic_write_json,
        backup_snapshot_with_recovery,
        locked_live_target,
        open_read_snapshot,
        promotion_lock,
        recover_pending_changelog,
        snapshot_summary,
        stamp_promotion_id,
    )
if __package__:
    from .extract_and_validate import (
        _all_monetary_fields_withheld,
        quarantine_record_for_verification,
        validate_record,
    )
    from .extraction.fetch_provenance import safe_urlopen
else:
    from extract_and_validate import (
        _all_monetary_fields_withheld,
        quarantine_record_for_verification,
        validate_record,
    )
    from extraction.fetch_provenance import safe_urlopen

REPO_ROOT = Path(__file__).resolve().parent.parent
RAW_DOC_EXTENSIONS = (".pdf", ".docx", ".html", ".xlsx", ".csv")
EXPECTED_LPAS = frozenset(f"E090000{i:02d}" for i in range(1, 34)) | {"MDC-OPDC", "MDC-LLDC"}
GOLDEN_SHA256 = "418114a67d82abe8b56d058aa2ae50735d23764da7632824a9604f684c92cb92"


def _normalized_database_name(name: str) -> str:
    return unicodedata.normalize("NFKC", name).casefold().rstrip(" .")


def _staging_database_name(staging_out_dir: Path | None = None) -> str:
    """Choose an unused stage filename distinct from configured production DBs."""
    live_names = {_normalized_database_name("lcc_search.db")}
    if configured_db := os.environ.get("LCC_DB_PATH"):
        configured_path = Path(configured_db)
        live_names.add(_normalized_database_name(configured_path.name))
        live_names.add(_normalized_database_name(configured_path.resolve().name))

    def available(candidate: str) -> bool:
        if _normalized_database_name(candidate) in live_names:
            return False
        if staging_out_dir is None:
            return True
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                (staging_out_dir / f"{candidate}{suffix}").lstat()
            except FileNotFoundError:
                continue
            return False
        return True

    candidate = "lcc_search.staging.db"
    if available(candidate):
        return candidate
    while True:
        candidate = f"lcc_search.staging.{uuid.uuid4().hex}.db"
        if available(candidate):
            return candidate


def has_downloaded_raw_files(raw_dir: Path) -> bool:
    """Return True if raw_dir contains downloaded council source binaries (gitignored in CI)."""
    if not raw_dir.exists():
        return False
    for p in raw_dir.rglob("*"):
        if p.is_file() and p.suffix.lower() in RAW_DOC_EXTENSIONS:
            return True
    return False


def check_remote_headers(lpas_csv: Path, manifest_path: Path) -> list[dict[str, Any]]:
    manifest: dict[str, Any] = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    )
    changes: list[dict[str, Any]] = []
    with lpas_csv.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            url = (row.get("seed_ifs_2025_26_url") or "").strip()
            if not url:
                continue
            code = row["lpa_code"]
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "LCC-IFS-DailyTracker/1.0"})
            try:
                with safe_urlopen(req, timeout=15) as resp:
                    etag = resp.headers.get("ETag")
                    last_mod = resp.headers.get("Last-Modified")
                    prev = manifest.get(code)
                    had_prev = isinstance(prev, dict) and bool(prev)
                    prev_dict = prev if isinstance(prev, dict) else {}
                    known_etag = prev_dict.get("remote_etag") if "remote_etag" in prev_dict else prev_dict.get("etag")
                    known_last_mod = (
                        prev_dict.get("remote_last_modified")
                        if "remote_last_modified" in prev_dict
                        else prev_dict.get("last_modified")
                    )

                    if known_etag != etag or known_last_mod != last_mod:
                        changes.append(
                            {
                                "lpa_code": code,
                                "lpa_name": row["lpa_name"],
                                "url": url,
                                "event": "document_updated" if had_prev else "document_discovered",
                                "etag": etag,
                                "last_modified": last_mod,
                            }
                        )
                        # H5.1: Merge in place so sha256, local_path, bytes_written & status are preserved
                        entry = manifest.setdefault(code, {})
                        if not isinstance(entry, dict):
                            entry = {}
                            manifest[code] = entry
                        entry.setdefault("lpa_name", row["lpa_name"])
                        entry.update(
                            {
                                # Keep the artifact URL tied to its stored digest/path.
                                # The current registry URL is remote polling metadata only.
                                "remote_url": url,
                                "last_head_final_url": resp.geturl() if callable(getattr(resp, "geturl", None)) else url,
                                "last_head_status": int(getattr(resp, "status", 200)),
                                "last_head_content_type": resp.headers.get("Content-Type"),
                                "last_head_capture_method": "http_head",
                                "remote_etag": etag,
                                "remote_last_modified": last_mod,
                                "checked_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                            }
                        )
            except Exception as exc:
                changes.append(
                    {
                        "lpa_code": code,
                        "lpa_name": row["lpa_name"],
                        "url": url,
                        "event": "head_check_error",
                        "error": str(exc),
                    }
                )

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return changes


def snapshot_db_summary(db_path: Path) -> dict[str, Any]:
    if not db_path.exists():
        return {"pots": {}, "compliance": {}, "lpas": {}, "available": False}
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("BEGIN")
        return snapshot_connection_summary(conn)
    finally:
        conn.close()


def snapshot_connection_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    conn.row_factory = sqlite3.Row
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"pots", "lpas"}.issubset(tables):
        return {"pots": {}, "compliance": {}, "lpas": {}, "available": False}
    columns = {row[1] for row in conn.execute("PRAGMA table_info(pots)")}
    fields = (
        "pot_id", "lpa_code", "reporting_year", "funding_stream", "category", "status", "amount_gbp",
        "planning_ref", "site_address", "description", "source_url", "page_number", "table_ref",
        "verbatim_row_label", "reporting_basis",
    )
    selected = [field for field in fields if field in columns]
    pots = {row["pot_id"]: dict(row) for row in conn.execute(f"SELECT {', '.join(selected)} FROM pots")}
    lpas = {row["lpa_code"]: dict(row) for row in conn.execute("SELECT * FROM lpas")}
    compliance = {code: row.get("compliance_status") for code, row in lpas.items()}
    return {"pots": pots, "compliance": compliance, "lpas": lpas, "available": bool(lpas)}


_KNOWN_FUNDING_STREAMS = {"S106", "Borough_CIL", "Neighbourhood_CIL", "S278"}
_KNOWN_POT_STATUSES = {"unallocated", "allocated_unspent", "secured_not_received", "spent_in_year"}
_KNOWN_COMPLIANCE_STATUSES = {
    "published_on_time", "published_late", "published_date_unknown", "missing_2025_26", "legacy_transition"
}


def _valid_feed_year(value: Any) -> bool:
    if not isinstance(value, str) or value != value.strip():
        return False
    match = re.fullmatch(r"(20\d{2})/(20\d{2}|\d{2})", value)
    if not match:
        return False
    start, end = int(match.group(1)), int(match.group(2))
    if len(match.group(2)) == 2:
        end = (start // 100) * 100 + end
    return end == start + 1


def _mayoral_cil_row(row: dict[str, Any]) -> bool:
    text = " ".join(str(row.get(field) or "") for field in ("funding_stream", "category", "description", "table_ref", "verbatim_row_label"))
    text = text.replace("_", " ")
    explicit = re.search(r"\b(?:mayor(?:al|['’]s|\s+of\s+london)?|mcil(?:\s*[12])?|crossrail|elizabeth\s+line)\b", text, re.IGNORECASE)
    tfl = re.search(r"\b(?:tfl|transport\s+for\s+london)\b", text, re.IGNORECASE)
    pass_through = re.search(r"\bpass[- ]?through\b", text, re.IGNORECASE)
    return bool(explicit or tfl and pass_through)


def _quarantine_scope(value: Any) -> tuple[str, ...] | None:
    try:
        parsed = json.loads(value) if isinstance(value, str) else None
    except json.JSONDecodeError:
        return None
    return tuple(sorted(parsed)) if isinstance(parsed, list) and all(isinstance(item, str) for item in parsed) else None


def _safe_feed_url(value: Any) -> bool:
    if not isinstance(value, str) or value != value.strip():
        return False
    try:
        parsed = urlsplit(value)
        _ = parsed.port
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False


def _complete_feed_citation(row: dict[str, Any]) -> bool:
    page = row.get("page_number")
    page_text = str(page).strip() if page is not None and not isinstance(page, bool) else ""
    match = re.fullmatch(r"([1-9]\d{0,5})(?:\s*[-–—]\s*([1-9]\d{0,5}))?", page_text) if len(page_text) <= 32 else None
    valid_page = bool(
        match and (not match.group(2) or 0 <= int(match.group(2)) - int(match.group(1)) <= 10)
    )
    label = row.get("verbatim_row_label")
    return _safe_feed_url(row.get("source_url")) and valid_page and isinstance(label, str) and bool(label.strip())


def _clear_feed_review_scope(lpa: dict[str, Any]) -> bool:
    if lpa.get("needs_human_review") not in (0, False):
        return False
    raw_quarantined = lpa.get("quarantined_funding_streams_json")
    if not isinstance(raw_quarantined, str):
        return False
    try:
        quarantined = json.loads(raw_quarantined)
    except (TypeError, json.JSONDecodeError):
        return False
    return isinstance(quarantined, list) and not quarantined


def _complete_feed_record(row: dict[str, Any], lpa: dict[str, Any]) -> bool:
    amount = row.get("amount_gbp")
    return bool(
        row.get("lpa_code") == lpa.get("lpa_code")
        and _valid_feed_year(row.get("reporting_year"))
        and row.get("reporting_year") == lpa.get("reporting_year")
        and lpa.get("compliance_status") in _KNOWN_COMPLIANCE_STATUSES
        and row.get("funding_stream") in _KNOWN_FUNDING_STREAMS
        and row.get("status") in _KNOWN_POT_STATUSES
        and row.get("reporting_basis") in {"in_year", "cumulative"}
        and isinstance(amount, (int, float))
        and not isinstance(amount, bool)
        and math.isfinite(amount)
        and row.get("source_url") == lpa.get("source_url")
        and _complete_feed_citation(row)
        and not _mayoral_cil_row(row)
    )


def _feed_record_fingerprint(row: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(sorted((key, value) for key, value in row.items() if key != "pot_id"))


def compute_diff(old_snap: dict[str, Any], new_snap: dict[str, Any]) -> dict[str, Any]:
    old_lpas = old_snap.get("lpas") or {}
    new_lpas = new_snap.get("lpas") or {}
    baseline_available = bool(old_snap.get("available") and old_lpas)
    events: list[dict[str, Any]] = []
    incomplete: set[str] = set()
    if not baseline_available:
        return {
            "new_pots_count": None, "new_pot_ids": [], "removed_pots_count": None,
            "compliance_transitions": [], "events": [],
            "identity_comparison_incomplete_lpas": sorted(new_lpas),
            "baseline_available": False, "record_counts_complete": False,
        }
    if not new_snap.get("available"):
        return {
            "new_pots_count": None, "new_pot_ids": [], "removed_pots_count": None,
            "compliance_transitions": [], "events": [],
            "identity_comparison_incomplete_lpas": sorted(old_lpas),
            "baseline_available": True, "record_counts_complete": False,
        }

    old_pots = old_snap.get("pots") or {}
    new_pots = new_snap.get("pots") or {}
    for pots, lpas in ((old_pots, old_lpas), (new_pots, new_lpas)):
        for row in pots.values():
            code = str(row.get("lpa_code") or "unknown authority")
            if row.get("lpa_code") not in lpas:
                incomplete.add(code)

    status_changes = []
    for code in sorted(set(old_lpas) | set(new_lpas)):
        before, after = old_lpas.get(code), new_lpas.get(code)
        if not before or not after:
            events.append({"lpa_code": code, "kind": "coverage_changed"})
            incomplete.add(code)
            continue

        before_scope = (before.get("source_url"), before.get("reporting_year"), _quarantine_scope(before.get("quarantined_funding_streams_json")))
        after_scope = (after.get("source_url"), after.get("reporting_year"), _quarantine_scope(after.get("quarantined_funding_streams_json")))
        scope_valid = (
            _safe_feed_url(before.get("source_url")) and _safe_feed_url(after.get("source_url"))
            and _valid_feed_year(before.get("reporting_year")) and before.get("reporting_year") == after.get("reporting_year")
            and before.get("compliance_status") in _KNOWN_COMPLIANCE_STATUSES
            and after.get("compliance_status") in _KNOWN_COMPLIANCE_STATUSES
            and _clear_feed_review_scope(before) and _clear_feed_review_scope(after)
        )
        if before_scope != after_scope:
            events.append({"lpa_code": code, "kind": "coverage_changed"})
            incomplete.add(code)
            scope_valid = False
        if scope_valid and before.get("compliance_status") != after.get("compliance_status"):
            status_changes.append({
                "lpa_code": code,
                "from": before.get("compliance_status"),
                "to": after.get("compliance_status"),
            })
            events.append({"lpa_code": code, "kind": "compliance_changed"})

        previous = [row for row in old_pots.values() if row.get("lpa_code") == code]
        current = [row for row in new_pots.values() if row.get("lpa_code") == code]
        same_sources = len({row.get("source_url") for row in previous + current}) == 1
        one_reporting_basis = len({row.get("reporting_basis") for row in previous + current}) == 1
        rows_valid = same_sources and one_reporting_basis and all(
            _complete_feed_record(row, owner) for rows, owner in ((previous, before), (current, after)) for row in rows
        )
        if not scope_valid or not rows_valid:
            incomplete.add(code)
            continue
        if Counter(map(_feed_record_fingerprint, previous)) != Counter(map(_feed_record_fingerprint, current)):
            events.append({"lpa_code": code, "kind": "index_details_changed"})
            incomplete.add(code)

    return {
        # The index has no stable source identity, so ordinal IDs never become event counts.
        "new_pots_count": None,
        "new_pot_ids": [],
        "removed_pots_count": None,
        "compliance_transitions": status_changes,
        "events": events,
        "identity_comparison_incomplete_lpas": sorted(incomplete),
        "baseline_available": True,
        "record_counts_complete": False,
    }


def run_step(cmd: list[str], label: str, cwd: Path = REPO_ROOT) -> None:
    print(f"\n>>> [{label}] {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(cwd))
    if proc.returncode != 0:
        raise RuntimeError(f"Step '{label}' failed with exit code {proc.returncode}")


def build_stage2_validation_commands(
    parsed_dir: Path,
    raw_dir: Path,
    cache_path: Path,
    *,
    is_fixture_run: bool = False,
    require_raw_audit: bool = False,
    schema_path: Path = Path("config/ifs_schema.json"),
) -> list[tuple[list[str], str]]:
    """Construct Stage 2.2 validation & provenance commands (H5.2)."""
    if require_raw_audit and (is_fixture_run or not has_downloaded_raw_files(raw_dir)):
        raise RuntimeError("Production promotion requires downloaded raw sources")
    if require_raw_audit and not cache_path.is_file():
        raise RuntimeError("Production promotion requires the geocode cache")
    val_cmd = [
        sys.executable,
        "scripts/extract_and_validate.py",
        "--parsed-dir",
        str(parsed_dir),
        "--schema",
        str(schema_path),
    ]
    if not is_fixture_run and has_downloaded_raw_files(raw_dir):
        val_cmd.extend(["--raw-dir", str(raw_dir)])
        if require_raw_audit:
            val_cmd.append("--audit-strict")

    steps: list[tuple[list[str], str]] = [(val_cmd, "Stage 2.2a Schema & Reconciliation")]
    if not is_fixture_run and cache_path.exists():
        steps.append(
            (
                [
                    sys.executable,
                    "scripts/geocode_pots.py",
                    "--parsed-dir",
                    str(parsed_dir),
                    "--cache",
                    str(cache_path),
                    "--verify-cache",
                ],
                "Stage 2.2b Geocode Cache Provenance (--verify-cache)",
            )
        )
    return steps


def verify_lpa_inventory(parsed_dir: Path, lpas_csv: Path) -> None:
    """Do not silently promote a partial or mismatched set of authority records."""
    with lpas_csv.open(encoding="utf-8", newline="") as handle:
        rows = [row["lpa_code"] for row in csv.DictReader(handle)]
    expected = set(rows)
    files = list(parsed_dir.glob("*.json"))
    if expected != EXPECTED_LPAS or len(rows) != len(expected) or {path.stem for path in files} != expected:
        raise RuntimeError("Production parsed records do not match the authority inventory")
    for path in files:
        if json.loads(path.read_text(encoding="utf-8")).get("lpa_code") != path.stem:
            raise RuntimeError(f"Parsed authority code does not match filename: {path.name}")


def reject_redirected_input(path: Path) -> None:
    """Reject symlinks in an input path and all its repository-relative or absolute ancestors."""
    try:
        relative = path.relative_to(REPO_ROOT)
        current = REPO_ROOT
        parts = relative.parts
    except ValueError:
        current = Path(path.anchor)
        parts = path.parts[1:] if path.anchor else path.parts
    for part in parts:
        current /= part
        if current.is_symlink():
            raise RuntimeError(f"Canonical production input is a symlink: {current}")


def reject_destination_sidecars(db_path: Path) -> None:
    """Refuse to replace a SQLite destination while WAL/SHM/journal sidecars exist."""
    present = [suffix for suffix in ("-wal", "-shm", "-journal") if Path(str(db_path) + suffix).exists()]
    if present:
        raise RuntimeError(
            f"Destination database {db_path.name} has SQLite sidecar file(s) ({', '.join(present)}); "
            "close writers/checkpoint before replacing."
        )


def _sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def stage_generation_manifest(
    staged_manifest_path: Path, artifacts: dict[str, tuple[str, Path]]
) -> dict[str, Any]:
    """Hash staged files and write the manifest before any destination swap."""
    now = dt.datetime.now(dt.timezone.utc)
    manifest = {
        "generation_id": now.strftime("%Y%m%dT%H%M%S.%fZ"),
        "published_at_utc": now.isoformat(),
        "artifacts": {
            name: {"filename": published_name, "sha256": _sha256_file(src_path)}
            for name, (published_name, src_path) in artifacts.items()
        },
    }
    staged_manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def replace_with_rollback(pairs: list[tuple[Path, Path]], backup_dir: Path) -> None:
    """Replace a group of output files, attempting full best-effort rollback if any swap fails."""
    backups: list[tuple[Path, Path | None]] = []
    for idx, (_src, dst) in enumerate(pairs):
        if dst.exists():
            bak = backup_dir / f"rollback_{idx}_{dst.name}"
            shutil.copy2(dst, bak)
            backups.append((dst, bak))
        else:
            backups.append((dst, None))
    replaced = 0
    try:
        for src, dst in pairs:
            os.replace(src, dst)
            replaced += 1
    except Exception as swap_exc:
        rollback_errors: list[str] = []
        for dst, saved_bak in reversed(backups[:replaced]):
            try:
                if saved_bak is not None:
                    os.replace(saved_bak, dst)
                elif dst.exists():
                    dst.unlink()
            except Exception as rb_exc:
                rollback_errors.append(f"{dst.name}: {rb_exc}")
        if rollback_errors:
            raise RuntimeError(
                f"Replacement failed ({swap_exc}); rollback also had errors: {'; '.join(rollback_errors)}"
            ) from swap_exc
        raise


def snapshot_digest(paths: list[Path], root: Path) -> str:
    """Hash names and content so changed or added snapshot inputs are detected."""
    digest = hashlib.sha256()
    for path in sorted(paths):
        files = sorted(path.rglob("*")) if path.is_dir() else [path]
        for item in files:
            if item.is_symlink():
                raise RuntimeError(f"Snapshot input is a symlink: {item}")
            if item.is_file():
                digest.update(str(item.relative_to(root)).encode("utf-8") + b"\0")
                with item.open("rb") as source:
                    digest.update(hashlib.file_digest(source, "sha256").digest())
    return digest.hexdigest()


def verify_closed_sqlite(path: Path) -> None:
    """Reject sidecar-dependent or corrupt SQLite files before publication."""
    def reject_sidecars() -> None:
        if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise RuntimeError("Staging database has SQLite sidecar files")
    reject_sidecars()
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
            raise RuntimeError("Staging database uses WAL mode")
        if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise RuntimeError("Staging database integrity check failed")
    reject_sidecars()


def finalize_sqlite(path: Path) -> None:
    """Checkpoint the builder's WAL and switch to a self-contained database."""
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise RuntimeError("Staging database has unexpected SQLite sidecar files")
    with contextlib.closing(sqlite3.connect(path)) as conn:
        checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if checkpoint and checkpoint[0] != 0:
            raise RuntimeError("Staging database WAL checkpoint was busy")
        if conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
            raise RuntimeError("Staging database could not leave WAL mode")
    verify_closed_sqlite(path)


def isolate_discrepant_lpas(parsed_dir: Path, schema_path: Path, raw_dir: Path) -> int:
    """Auto-quarantine individual LPAs failing strict raw audit while failing closed on hard errors."""
    schema_obj = json.loads(schema_path.read_text(encoding="utf-8"))
    manifest_path = raw_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else None
    clean_count = 0
    isolated_count = 0
    for fpath in sorted(parsed_dir.glob("*.json")):
        rec = json.loads(fpath.read_text(encoding="utf-8"))
        status = rec.get("compliance_status")
        recon = rec.get("reconciliation_checks") or {}
        is_auto_quarantined = any(
            str(flag).startswith("AUTO_QUARANTINED_FOR_VERIFICATION:")
            for flag in (recon.get("flags") or [])
        )
        if is_auto_quarantined and not _all_monetary_fields_withheld(rec):
            raise RuntimeError(
                f"Previously auto-quarantined record {fpath.name} still retains monetary fields"
            )
        strict_ok, strict_errors, _ = validate_record(
            rec,
            schema_obj,
            audit_strict=True,
            raw_dir=raw_dir if raw_dir.exists() else None,
            manifest=manifest,
        )
        if strict_ok:
            if (
                status in ("published_on_time", "published_late")
                and not recon.get("needs_human_review")
                and not is_auto_quarantined
                and not _all_monetary_fields_withheld(rec)
            ):
                clean_count += 1
            continue
        if status == "missing_2025_26":
            raise RuntimeError(
                f"missing_2025_26 record {fpath.name} failed validation; refusing auto-quarantine: {strict_errors[0]}"
            )
        orig_base_ok, orig_base_errors, _ = validate_record(
            rec, schema_obj, audit_strict=False, provenance_raw_dir=raw_dir, manifest=manifest
        )
        if not orig_base_ok:
            raise RuntimeError(
                f"Original record {fpath.name} failed base schema/MCIL/citation validation: {orig_base_errors[0]}"
            )
        quarantine_record_for_verification(rec, strict_errors)
        if not _all_monetary_fields_withheld(rec):
            raise RuntimeError(f"Quarantined record {fpath.name} still retains monetary fields")
        recheck_ok, recheck_errors, _ = validate_record(
            rec,
            schema_obj,
            audit_strict=True,
            raw_dir=raw_dir if raw_dir.exists() else None,
            manifest=manifest,
        )
        if not recheck_ok:
            raise RuntimeError(
                f"Quarantined record {fpath.name} still failed strict raw audit: {recheck_errors[0]}"
            )
        fpath.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        isolated_count += 1
    if clean_count == 0:
        raise RuntimeError("Zero LPAs passed strict audit; refusing wholesale auto-quarantine")
    return isolated_count


def _run_daily_sync() -> int:
    parser = argparse.ArgumentParser(description="Daily LCC Developer Cash sync + gated index promotion")
    parser.add_argument("--parsed-dir", default="parsed", type=str)
    parser.add_argument(
        "--golden",
        default=None,
        type=str,
        help="Golden queries JSON (auto-selects fixtures suite for sample_data/parsed)",
    )
    parser.add_argument("--raw-dir", default="raw", type=str, help="Local raw/ directory for SHA-256 & page checks")
    parser.add_argument("--cache", default="data/geocode_cache.json", type=str, help="Geocode cache JSON path")
    parser.add_argument("--check-remote", action="store_true", help="Issue HEAD checks against seeded council URLs")
    parser.add_argument("--no-promote", action="store_true", help="Evaluate a staging index without replacing production")
    parser.add_argument(
        "--isolate-discrepant-lpas",
        action="store_true",
        help="Auto-quarantine individual LPAs failing strict raw audit so verified LPAs still publish safely",
    )
    parser.add_argument(
        "--staging-out-dir",
        default=None,
        type=str,
        help="Isolated output directory for --no-promote staging artifacts (defaults to data/)",
    )
    args = parser.parse_args()

    if args.staging_out_dir and not args.no_promote:
        raise RuntimeError("--staging-out-dir is only valid with --no-promote")

    parsed_dir = REPO_ROOT / args.parsed_dir
    if not any(parsed_dir.glob("*.json")):
        raise RuntimeError(f"No parsed authority records in {parsed_dir}")

    is_fixture_run = parsed_dir.resolve() == (REPO_ROOT / "sample_data" / "parsed").resolve()

    if args.golden:
        golden_path = args.golden
    elif is_fixture_run:
        golden_path = "eval/golden_queries_fixtures.json"
    else:
        golden_path = "eval/golden_queries.json"

    raw_dir = REPO_ROOT / args.raw_dir
    cache_path = REPO_ROOT / args.cache
    data_dir = REPO_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    if args.staging_out_dir:
        raw_out = Path(args.staging_out_dir)
        staging_out_dir = raw_out if raw_out.is_absolute() else (REPO_ROOT / raw_out)
        reject_redirected_input(staging_out_dir)
        staging_out_dir.mkdir(parents=True, exist_ok=True)
        reject_redirected_input(staging_out_dir)
    else:
        staging_out_dir = data_dir
    staging_db_name = _staging_database_name(staging_out_dir)
    staging_artifact = staging_out_dir / staging_db_name
    prod_db = REPO_ROOT / "data" / "lcc_search.db"
    changelog_path = REPO_ROOT / "data" / "daily_changelog.json"
    pending_changelog_path = data_dir / ".daily_changelog.pending.json"

    if not args.no_promote:
        if parsed_dir.resolve() != (REPO_ROOT / "parsed").resolve() or is_fixture_run:
            raise RuntimeError("Production promotion requires the canonical parsed directory")
        if (REPO_ROOT / golden_path).resolve() != (REPO_ROOT / "eval" / "golden_queries.json").resolve():
            raise RuntimeError("Production promotion requires the canonical golden queries")
        if cache_path.resolve() != (REPO_ROOT / "data" / "geocode_cache.json").resolve():
            raise RuntimeError("Production promotion requires the canonical geocode cache")
        if not (raw_dir / "manifest.json").is_file() or not has_downloaded_raw_files(raw_dir):
            raise RuntimeError("Production promotion requires a raw manifest and downloaded sources")
        if not cache_path.is_file():
            raise RuntimeError("Production promotion requires the geocode cache")
        for path in (parsed_dir, REPO_ROOT / golden_path, cache_path,
                     REPO_ROOT / "parsed", REPO_ROOT / "eval" / "golden_queries.json",
                     REPO_ROOT / "data" / "geocode_cache.json",
                     raw_dir, raw_dir / "manifest.json",
                     REPO_ROOT / "config" / "ifs_schema.json", REPO_ROOT / "config" / "london_lpas.csv",
                     REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json"):
            reject_redirected_input(path)
        parsed_dir = REPO_ROOT / "parsed"
        golden_path = "eval/golden_queries.json"
        cache_path = REPO_ROOT / "data" / "geocode_cache.json"
        if any(p.is_symlink() for p in parsed_dir.rglob("*")):
            raise RuntimeError("Canonical parsed records must not contain symlinks")

    remote_events = []
    # This is the supported live database writer; build_index rejects direct live-target writes.
    with promotion_lock(data_dir), refresh_workspace(data_dir) as temp_dir:
        if not args.no_promote:
            recover_pending_changelog(prod_db, changelog_path, pending_changelog_path, data_dir / "last_eval_report.json")
        if args.check_remote:
            remote_events = check_remote_headers(REPO_ROOT / "config" / "london_lpas.csv", raw_dir / "manifest.json")
        snapshot = Path(temp_dir)
        snapshot_parsed = snapshot / "parsed"
        shutil.copytree(parsed_dir, snapshot_parsed)
        schema = snapshot / "ifs_schema.json"
        lpas = snapshot / "london_lpas.csv"
        hotspots = snapshot / "hotspots.json"
        golden = snapshot / "golden.json"
        for source, dest in (
            (REPO_ROOT / "config" / "ifs_schema.json", schema),
            (REPO_ROOT / "config" / "london_lpas.csv", lpas),
            (REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json", hotspots),
            (REPO_ROOT / golden_path, golden),
        ):
            shutil.copy2(source, dest)
        if not args.no_promote:
            verify_lpa_inventory(snapshot_parsed, lpas)
            golden_bytes = golden.read_bytes().replace(b"\r\n", b"\n")
            if hashlib.sha256(golden_bytes).hexdigest() != GOLDEN_SHA256:
                raise RuntimeError("Canonical golden queries differ from the approved content")
        snapshot_raw = snapshot / "raw"
        if raw_dir.exists():
            if any(p.is_symlink() for p in raw_dir.rglob("*")):
                raise RuntimeError("Raw source directory must not contain symlinks")
            shutil.copytree(raw_dir, snapshot_raw)
        snapshot_cache = snapshot / "geocode_cache.json"
        if cache_path.is_file():
            shutil.copy2(cache_path, snapshot_cache)
        if args.isolate_discrepant_lpas and not is_fixture_run:
            isolated = isolate_discrepant_lpas(snapshot_parsed, schema, snapshot_raw)
            print(f">>> [Open-Data Guard] Isolated {isolated} LPA(s) with audit discrepancies for verification.")
        inputs = [snapshot_parsed, schema, lpas, hotspots, golden]
        inputs.extend(path for path in (snapshot_raw, snapshot_cache) if path.exists())
        for path in inputs:
            for item in ([path] if path.is_file() else path.rglob("*")):
                if item.is_file():
                    item.chmod(item.stat().st_mode & ~0o222)
        captured_digest = snapshot_digest(inputs, snapshot)
        staging_db = snapshot / staging_db_name
        staging_report = snapshot / "eval_report.json"
        promotion_id = uuid.uuid4().hex

        for cmd, label in build_stage2_validation_commands(
            snapshot_parsed, snapshot_raw, snapshot_cache,
            is_fixture_run=is_fixture_run, require_raw_audit=not args.no_promote,
            schema_path=schema,
        ):
            run_step(cmd, label)
        if snapshot_digest(inputs, snapshot) != captured_digest:
            raise RuntimeError("Captured inputs changed during validation")

        build_cmd = [
            sys.executable, "scripts/retrieval_engine.py", "build",
            "--parsed-dir", str(snapshot_parsed), "--lpas", str(lpas),
            "--hotspots", str(hotspots), "--db", str(staging_db),
        ]
        if snapshot_raw.exists():
            build_cmd.extend(["--raw-dir", str(snapshot_raw)])
        run_step(build_cmd, "Stage 2.3 Build Staging Hybrid Index")
        if snapshot_digest(inputs, snapshot) != captured_digest:
            raise RuntimeError("Captured inputs changed during index construction")
        finalize_sqlite(staging_db)
        if not args.no_promote:
            stamp_promotion_id(staging_db, promotion_id)
            verify_closed_sqlite(staging_db)
        with staging_db.open("rb") as staged_file:
            staged_digest = hashlib.file_digest(staged_file, "sha256").hexdigest()
        eval_cmd = [
            sys.executable, "eval/eval_retrieval.py", "--db", str(staging_db),
            "--golden", str(golden), "--enforce-gates", "--require-quarantine-references",
            "--parsed-dir", str(snapshot_parsed),
            "--report-out", str(staging_report),
        ]
        if snapshot_raw.exists():
            eval_cmd.extend(["--raw-dir", str(snapshot_raw)])
        run_step(eval_cmd, "Stage 2.4 Retrieval CI Gates (--enforce-gates)")
        verify_closed_sqlite(staging_db)
        if snapshot_digest(inputs, snapshot) != captured_digest:
            raise RuntimeError("Captured inputs changed during retrieval evaluation")
        with staging_db.open("rb") as staged_file:
            if hashlib.file_digest(staged_file, "sha256").hexdigest() != staged_digest:
                raise RuntimeError("Staging index changed during retrieval evaluation")
        if not staging_report.is_file():
            raise RuntimeError("Retrieval evaluation did not produce a report")

        if args.no_promote:
            staging_marker = staging_out_dir / ".lcc-staging.in-progress"
            try:
                sfd = os.open(staging_marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError as exc:
                raise RuntimeError(f"Interrupted or concurrent staging marker exists: {staging_marker}") from exc
            keep_staging_marker = True
            try:
                with os.fdopen(sfd, "w", encoding="utf-8") as marker_file:
                    marker_file.write(dt.datetime.now(dt.timezone.utc).isoformat())
                reject_destination_sidecars(staging_artifact)
                staging_report_dst = staging_out_dir / "staging_eval_report.json"
                staging_manifest_dst = staging_out_dir / "staging_generation.json"
                staged_manifest = snapshot / "staging_generation.json"
                stage_generation_manifest(
                    staged_manifest,
                    {
                        "db": (staging_artifact.name, staging_db),
                        "eval_report": (staging_report_dst.name, staging_report),
                    },
                )
                with contextlib.ExitStack() as stack:
                    if staging_out_dir.resolve() != data_dir.resolve():
                        local_dir = Path(
                            stack.enter_context(tempfile.TemporaryDirectory(prefix=".lcc-out-", dir=staging_out_dir))
                        )
                        pairs: list[tuple[Path, Path]] = []
                        for src, dst in (
                            (staging_db, staging_artifact),
                            (staging_report, staging_report_dst),
                            (staged_manifest, staging_manifest_dst),
                        ):
                            local_src = local_dir / dst.name
                            shutil.copy2(src, local_src)
                            pairs.append((local_src, dst))
                        backup_dir = local_dir
                    else:
                        pairs = [
                            (staging_db, staging_artifact),
                            (staging_report, staging_report_dst),
                            (staged_manifest, staging_manifest_dst),
                        ]
                        backup_dir = snapshot
                    replace_with_rollback(pairs, backup_dir)
                keep_staging_marker = False
            except Exception as exc:
                if "rollback also had errors" not in str(exc):
                    keep_staging_marker = False
                raise
            finally:
                if not keep_staging_marker:
                    staging_marker.unlink(missing_ok=True)
            print(f"\nSUCCESS: Evaluated staging index at {staging_artifact}; production unchanged.")
            return 0

        entry = {
            "sync_run_id": promotion_id,
            "event_schema_version": 2,
            "run_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "parsed_source": str(parsed_dir.relative_to(REPO_ROOT)),
            "gates_passed": True,
            "outcome": "completed",
            "remote_events": remote_events,
            "diff": {},
        }
        with locked_live_target(prod_db) as live_target:
            old_snap = snapshot_summary(live_target)
            with open_read_snapshot(staging_db) as staged_snapshot:
                new_snap = snapshot_summary(staged_snapshot)
                entry["diff"] = compute_diff(old_snap, new_snap)
                report = json.loads(staging_report.read_text(encoding="utf-8"))
                atomic_write_json(pending_changelog_path, {"promotion_id": promotion_id, "entry": entry, "report": report})
                # The durable intent is recorded while SQLite still holds the reservation.
                # Every supported production writer holds promotion_lock; direct build_index writes are rejected.
                # SQLite backup needs a free destination transaction, so release the DB reservation only now.
                live_target.commit()
                backup_snapshot_with_recovery(
                    staged_snapshot, live_target, prod_db, changelog_path, pending_changelog_path,
                    data_dir / "last_eval_report.json",
                )
        recover_pending_changelog(prod_db, changelog_path, pending_changelog_path, data_dir / "last_eval_report.json")
        print(f"\nSUCCESS: Promoted {staging_db.name} -> {prod_db.name}. Changelog updated.")
    return 0


def main() -> int:
    """Record whether a production refresh completed; staging-only runs stay isolated."""
    if any(argument in {"--no-promote", "--help", "-h"} for argument in sys.argv[1:]):
        return _run_daily_sync()

    started_at = dt.datetime.now(dt.timezone.utc).isoformat()
    refresh_id = uuid.uuid4().hex
    status_path = REPO_ROOT / "data" / "last_refresh_status.json"
    atomic_write_json(status_path, {
        "refresh_id": refresh_id,
        "status": "running",
        "started_at_utc": started_at,
    })
    try:
        result = _run_daily_sync()
    except BaseException as exc:
        status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
        try:
            atomic_write_json(status_path, {
                "refresh_id": refresh_id,
                "status": status,
                "started_at_utc": started_at,
                "finished_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                "failure_type": type(exc).__name__,
            })
        except OSError as status_error:
            print(
                f"WARNING: refresh failed and status could not be recorded ({type(status_error).__name__}).",
                file=sys.stderr,
            )
        raise
    if result == 0:
        try:
            atomic_write_json(status_path, {
                "refresh_id": refresh_id,
                "status": "completed",
                "started_at_utc": started_at,
                "finished_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            })
        except OSError as exc:
            print(f"WARNING: refresh completed but status could not be recorded ({type(exc).__name__}).")
    return result


if __name__ == "__main__":
    raise SystemExit(main())

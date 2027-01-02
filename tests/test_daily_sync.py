"""Unit & regression tests for Story H5 daily_sync provenance preservation & Stage 2.2 wiring."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import urllib.request
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import scripts.daily_sync as daily_sync


class _DummyHeadResponse:
    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers

    def __enter__(self) -> _DummyHeadResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


def test_staging_database_name_avoids_configured_live_database_basename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LCC_DB_PATH", str(tmp_path / "live" / "lcc_search.staging.db"))
    first_stage_name = daily_sync._staging_database_name()
    assert first_stage_name != "lcc_search.staging.db"

    monkeypatch.setenv("LCC_DB_PATH", str(tmp_path / "live" / first_stage_name))
    assert daily_sync._staging_database_name() != first_stage_name


def test_production_refresh_records_failure_status_without_error_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daily_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["daily_sync.py"])

    def fail_refresh() -> int:
        raise RuntimeError("private source path must not be written to public status")

    monkeypatch.setattr(daily_sync, "_run_daily_sync", fail_refresh)
    with pytest.raises(RuntimeError, match="private source path"):
        daily_sync.main()

    status = json.loads((tmp_path / "data" / "last_refresh_status.json").read_text(encoding="utf-8"))
    assert status["status"] == "failed" and status["failure_type"] == "RuntimeError"
    assert "private source path" not in json.dumps(status)


def test_production_refresh_reports_when_failure_status_cannot_be_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(daily_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["daily_sync.py"])
    real_write = daily_sync.atomic_write_json

    def fail_status_write(path: Path, payload: dict[str, Any]) -> None:
        if payload.get("status") == "failed":
            raise OSError("private filesystem detail")
        real_write(path, payload)

    def fail_refresh() -> int:
        raise RuntimeError("refresh failed")

    monkeypatch.setattr(daily_sync, "atomic_write_json", fail_status_write)
    monkeypatch.setattr(daily_sync, "_run_daily_sync", fail_refresh)

    with pytest.raises(RuntimeError, match="refresh failed"):
        daily_sync.main()

    stderr = capsys.readouterr().err
    assert "status could not be recorded (OSError)" in stderr
    assert "private filesystem detail" not in stderr


def test_production_refresh_records_completion_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daily_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["daily_sync.py"])
    monkeypatch.setattr(daily_sync, "_run_daily_sync", lambda: 0)

    assert daily_sync.main() == 0
    status = json.loads((tmp_path / "data" / "last_refresh_status.json").read_text(encoding="utf-8"))
    assert status["status"] == "completed" and status["finished_at_utc"]


def test_staging_refresh_does_not_change_production_refresh_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daily_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["daily_sync.py", "--no-promote"])
    monkeypatch.setattr(daily_sync, "_run_daily_sync", lambda: 0)

    assert daily_sync.main() == 0
    assert not (tmp_path / "data" / "last_refresh_status.json").exists()


@pytest.mark.parametrize("alias", ["lcc_search.staging.db.", "lcc_search.staging.db ", "ｌｃｃ_search.staging.db"])
def test_staging_database_name_normalizes_portable_filesystem_aliases(
    alias: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LCC_DB_PATH", str(tmp_path / "live" / alias))
    selected = daily_sync._staging_database_name()

    assert selected != alias.rstrip(" .")
    assert selected != "lcc_search.staging.db"


def test_staging_database_name_avoids_resolved_configured_live_database_basename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    actual_live_db = tmp_path / "live" / "lcc_search.staging.db"
    actual_live_db.parent.mkdir()
    actual_live_db.touch()
    configured_alias = tmp_path / "configured-live.db"
    try:
        configured_alias.symlink_to(actual_live_db)
    except OSError:
        pytest.skip("Creating symlinks is unavailable")
    monkeypatch.setenv("LCC_DB_PATH", str(configured_alias))

    assert daily_sync._staging_database_name() != actual_live_db.name


@pytest.mark.parametrize(
    "existing_name",
    ["lcc_search.staging.db", "lcc_search.staging.db-wal", "lcc_search.staging.db-shm", "lcc_search.staging.db-journal"],
)
def test_staging_database_name_avoids_existing_database_entries(
    existing_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LCC_DB_PATH", raising=False)
    (tmp_path / existing_name).write_bytes(b"prior stage entry")

    assert daily_sync._staging_database_name(tmp_path) != "lcc_search.staging.db"


def test_h5_1_check_remote_headers_preserves_sha256_and_local_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#142: ETag / Last-Modified update must merge into manifest[code] without wiping sha256 or local_path."""
    lpas_csv = tmp_path / "london_lpas.csv"
    lpas_csv.write_text(
        "lpa_code,lpa_name,authority_type,status,primary_domain,seed_ifs_2025_26_url,harvester_notes\n"
        "E09000028,Southwark,london_borough,active,southwark.gov.uk,https://www.southwark.gov.uk/ifs.pdf,\n",
        encoding="utf-8",
    )

    manifest_path = tmp_path / "manifest.json"
    initial_entry = {
        "lpa_name": "Southwark",
        "url": "https://www.southwark.gov.uk/ifs.pdf",
        "status": "downloaded",
        "http_status": 200,
        "bytes_written": 637012,
        "etag": '"old-etag-1"',
        "last_modified": "Wed, 23 Dec 2026 09:24:06 GMT",
        "sha256": "c6a8eeb057cc57d4897c62b0e31ca38f29f90b5f02a5bd928efe3119fa5f6a6e",
        "local_path": "raw/E09000028/ifs_2025_26.pdf",
        "file_type": "pdf",
    }
    manifest_path.write_text(json.dumps({"E09000028": initial_entry}), encoding="utf-8")

    def fake_urlopen(req: urllib.request.Request, timeout: int = 15) -> _DummyHeadResponse:
        return _DummyHeadResponse(
            {
                "ETag": '"new-etag-2"',
                "Last-Modified": "Thu, 31 Dec 2026 10:00:00 GMT",
            }
        )

    monkeypatch.setattr(daily_sync, "safe_urlopen", fake_urlopen)

    events = daily_sync.check_remote_headers(lpas_csv, manifest_path)
    assert len(events) == 1
    assert events[0]["event"] == "document_updated"
    assert events[0]["etag"] == '"new-etag-2"'

    updated = json.loads(manifest_path.read_text(encoding="utf-8"))["E09000028"]
    assert updated["sha256"] == initial_entry["sha256"]
    assert updated["local_path"] == initial_entry["local_path"]
    assert updated["url"] == initial_entry["url"]
    assert updated["remote_url"] == "https://www.southwark.gov.uk/ifs.pdf"
    assert updated["bytes_written"] == 637012
    assert updated["status"] == "downloaded"
    assert updated["file_type"] == "pdf"
    assert updated["lpa_name"] == "Southwark"
    assert updated["remote_etag"] == '"new-etag-2"'
    assert updated["remote_last_modified"] == "Thu, 31 Dec 2026 10:00:00 GMT"
    assert "checked_at_utc" in updated


def test_h5_2_stage2_validation_commands_auto_wire_raw_dir_and_verify_cache(tmp_path: Path) -> None:
    """#143: Stage 2.2 omits --raw-dir on CI checkout (manifest only) and includes it when raw binaries exist."""
    parsed_dir = tmp_path / "parsed"
    parsed_dir.mkdir()
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "manifest.json").write_text("{}", encoding="utf-8")
    cache_path = tmp_path / "geocode_cache.json"
    cache_path.write_text("{}", encoding="utf-8")

    # 1. CI checkout: raw/ only has manifest.json (no gitignored binaries)
    assert daily_sync.has_downloaded_raw_files(raw_dir) is False
    ci_steps = daily_sync.build_stage2_validation_commands(parsed_dir, raw_dir, cache_path, is_fixture_run=False)
    assert len(ci_steps) == 2
    assert "--raw-dir" not in ci_steps[0][0]
    assert "--verify-cache" in ci_steps[1][0]

    # 2. Local checkout: raw/ has downloaded PDF binary
    lpa_raw = raw_dir / "E09000028"
    lpa_raw.mkdir()
    (lpa_raw / "ifs_2025_26.pdf").write_bytes(b"%PDF-1.4 mock")
    assert daily_sync.has_downloaded_raw_files(raw_dir) is True
    local_steps = daily_sync.build_stage2_validation_commands(parsed_dir, raw_dir, cache_path, is_fixture_run=False)
    assert len(local_steps) == 2
    assert "--raw-dir" in local_steps[0][0]
    assert "--verify-cache" in local_steps[1][0]

    # 3. Offline sample_data/parsed fixture smoke run skips live raw/cache checks
    fix_steps = daily_sync.build_stage2_validation_commands(parsed_dir, raw_dir, cache_path, is_fixture_run=True)
    assert len(fix_steps) == 1
    assert "--raw-dir" not in fix_steps[0][0]


def _promotion_repo(tmp_path: Path) -> None:
    for folder in ("parsed", "raw/E09000001", "config", "eval", "data"):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    (tmp_path / "parsed/E09000001.json").write_text('{"lpa_code":"E09000001"}', encoding="utf-8")
    (tmp_path / "raw/E09000001/ifs.pdf").write_bytes(b"source")
    (tmp_path / "raw/manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "config/london_lpas.csv").write_text("lpa_code\nE09000001\n", encoding="utf-8")
    for path in ("config/ifs_schema.json", "config/lcc_danger_hotspots_2026.json",
                 "eval/golden_queries.json", "data/geocode_cache.json"):
        (tmp_path / path).write_text("{}", encoding="utf-8")
    with closing(sqlite3.connect(tmp_path / "data/lcc_search.db")) as conn:
        conn.execute("CREATE TABLE marker (value TEXT)")
        conn.execute("INSERT INTO marker VALUES ('original')")
        conn.commit()


@pytest.mark.parametrize("failed_stage", ["Schema", "Geocode", "Build", "Retrieval", "mutation", "input_mutation", "sidecar", "wal_after", "wal_before", None])
def test_production_requires_each_gate_and_promotes_the_evaluated_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_stage: str | None
) -> None:
    _promotion_repo(tmp_path)
    production_db = tmp_path / "data/lcc_search.db"
    production_before = production_db.read_bytes()
    monkeypatch.setattr(daily_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(daily_sync, "EXPECTED_LPAS", {"E09000001"})
    monkeypatch.setattr(daily_sync, "GOLDEN_SHA256", hashlib.sha256(b"{}").hexdigest())
    monkeypatch.setattr(sys, "argv", ["daily_sync.py"])
    monkeypatch.setattr(daily_sync, "snapshot_db_summary", lambda path: {"pots": {}, "compliance": {}})
    seen: list[list[str]] = []

    def fake_step(cmd: list[str], label: str) -> None:
        seen.append(cmd)
        if failed_stage and failed_stage in label:
            raise RuntimeError("gate failed")
        if "Schema" in label:
            assert "--audit-strict" in cmd and "--raw-dir" in cmd
            captured = Path(cmd[cmd.index("--parsed-dir") + 1]) / "E09000001.json"
            # Subsequent changes to working data cannot change the validated snapshot.
            (tmp_path / "parsed/E09000001.json").write_text("changed", encoding="utf-8")
            assert json.loads(captured.read_text(encoding="utf-8"))["lpa_code"] == "E09000001"
            if failed_stage == "input_mutation":
                captured.chmod(0o666)
                captured.write_text("changed", encoding="utf-8")
        if "Build" in label:
            db = Path(cmd[cmd.index("--db") + 1])
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute("CREATE TABLE marker (value TEXT)")
                conn.execute("INSERT INTO marker VALUES ('evaluated')")
                conn.commit()
                if failed_stage == "wal_before":
                    conn.execute("PRAGMA journal_mode=WAL")
            if failed_stage == "sidecar":
                Path(str(db) + "-wal").write_bytes(b"unexpected")
        if "Retrieval" in label:
            assert "--enforce-gates" in cmd
            Path(cmd[cmd.index("--report-out") + 1]).write_text("{}", encoding="utf-8")
            if failed_stage == "mutation":
                with closing(sqlite3.connect(Path(cmd[cmd.index("--db") + 1]))) as conn:
                    conn.execute("UPDATE marker SET value='changed'")
                    conn.commit()
            if failed_stage == "wal_after":
                with closing(sqlite3.connect(Path(cmd[cmd.index("--db") + 1]))) as conn:
                    conn.execute("PRAGMA journal_mode=WAL")

    monkeypatch.setattr(daily_sync, "run_step", fake_step)
    if failed_stage in (None, "wal_before"):
        assert daily_sync.main() == 0
        with closing(sqlite3.connect(tmp_path / "data/lcc_search.db")) as conn:
            assert conn.execute("SELECT value FROM marker").fetchone()[0] == "evaluated"
        assert any("--verify-cache" in cmd for cmd in seen)
    else:
        with pytest.raises(RuntimeError):
            daily_sync.main()
        with closing(sqlite3.connect(tmp_path / "data/lcc_search.db")) as conn:
            assert conn.execute("SELECT value FROM marker").fetchone()[0] == "original"
        assert production_db.read_bytes() == production_before
    assert not (tmp_path / "data/.lcc-promotion.lock").exists()


@pytest.mark.parametrize("condition", ["raw", "cache", "golden", "golden_content", "parsed", "lock", "promotion_lock", "inventory"])
def test_production_rejects_missing_or_untrusted_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, condition: str
) -> None:
    _promotion_repo(tmp_path)
    production_db = tmp_path / "data/lcc_search.db"
    production_before = production_db.read_bytes()
    monkeypatch.setattr(daily_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(daily_sync, "EXPECTED_LPAS", {"E09000001"})
    monkeypatch.setattr(daily_sync, "GOLDEN_SHA256", hashlib.sha256(b"{}").hexdigest())
    args = ["daily_sync.py"]
    if condition == "raw":
        (tmp_path / "raw/manifest.json").unlink()
    elif condition == "cache":
        (tmp_path / "data/geocode_cache.json").unlink()
    elif condition == "golden":
        args += ["--golden", "eval/other.json"]
    elif condition == "golden_content":
        (tmp_path / "eval/golden_queries.json").write_text('{"changed":true}', encoding="utf-8")
    elif condition == "parsed":
        args += ["--parsed-dir", "sample_data/parsed"]
    elif condition in {"lock", "promotion_lock"}:
        lock_name = ".daily_sync.lock" if condition == "lock" else ".lcc-promotion.lock"
        (tmp_path / "data" / lock_name).mkdir()
    else:
        (tmp_path / "config/london_lpas.csv").write_text("lpa_code\nE09000002\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(RuntimeError):
        daily_sync.main()
    with closing(sqlite3.connect(tmp_path / "data/lcc_search.db")) as conn:
        assert conn.execute("SELECT value FROM marker").fetchone()[0] == "original"
    assert production_db.read_bytes() == production_before


def test_production_rejects_a_redirected_canonical_golden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _promotion_repo(tmp_path)
    golden = tmp_path / "eval/golden_queries.json"
    target = tmp_path / "eval/alternate.json"
    target.write_bytes(golden.read_bytes())
    golden.unlink()
    try:
        golden.symlink_to(target)
    except OSError:
        pytest.skip("Creating symlinks is unavailable")
    monkeypatch.setattr(daily_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["daily_sync.py"])
    with pytest.raises(RuntimeError, match="symlink"):
        daily_sync.main()
    with closing(sqlite3.connect(tmp_path / "data/lcc_search.db")) as conn:
        assert conn.execute("SELECT value FROM marker").fetchone()[0] == "original"


def _staging_fake_step(cmd: list[str], label: str) -> None:
    if "Build" in label:
        with closing(sqlite3.connect(Path(cmd[cmd.index("--db") + 1]))) as conn:
            conn.execute("CREATE TABLE marker (value TEXT)")
            conn.execute("INSERT INTO marker VALUES ('evaluated')")
            conn.commit()
    if "Retrieval" in label:
        Path(cmd[cmd.index("--report-out") + 1]).write_text('{"new":true}', encoding="utf-8")


def test_staging_manifest_pins_pair_and_blocks_concurrent_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _promotion_repo(tmp_path)
    configured_live_db = tmp_path / "data" / "lcc_search.staging.db"
    monkeypatch.setenv("LCC_DB_PATH", str(configured_live_db))
    monkeypatch.setattr(daily_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(daily_sync, "run_step", _staging_fake_step)
    monkeypatch.setattr(sys, "argv", ["daily_sync.py", "--no-promote"])
    assert daily_sync.main() == 0
    gen = json.loads((tmp_path / "data/staging_generation.json").read_text(encoding="utf-8"))
    assert set(gen["artifacts"]) == {"db", "eval_report"}
    staged_db_path = tmp_path / "data" / gen["artifacts"]["db"]["filename"]
    assert staged_db_path.name != "lcc_search.db"
    assert staged_db_path.name != configured_live_db.name
    assert staged_db_path.resolve() != configured_live_db.resolve()
    assert gen["artifacts"]["db"]["sha256"] == daily_sync._sha256_file(staged_db_path)
    assert gen["artifacts"]["eval_report"]["sha256"] == daily_sync._sha256_file(tmp_path / "data/staging_eval_report.json")
    marker = tmp_path / "data/.lcc-staging.in-progress"
    assert not marker.exists()

    marker.write_text("existing", encoding="utf-8")
    with pytest.raises(RuntimeError, match="concurrent staging marker"):
        daily_sync.main()
    assert marker.read_text(encoding="utf-8") == "existing"


def test_staging_manifest_swap_failure_rolls_back_and_interrupt_keeps_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _promotion_repo(tmp_path)
    (tmp_path / "data/lcc_search.staging.db").write_bytes(b"old-staging-db")
    (tmp_path / "data/staging_eval_report.json").write_text('{"old":true}', encoding="utf-8")
    (tmp_path / "data/staging_generation.json").write_text('{"old":true}', encoding="utf-8")
    monkeypatch.setattr(daily_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(daily_sync, "run_step", _staging_fake_step)
    monkeypatch.setattr(sys, "argv", ["daily_sync.py", "--no-promote"])

    real_replace = daily_sync.os.replace

    def fail_manifest_replace(src: Path | str, dst: Path | str) -> None:
        if Path(dst).name == "staging_generation.json":
            raise OSError("simulated staging manifest failure")
        real_replace(src, dst)

    monkeypatch.setattr(daily_sync.os, "replace", fail_manifest_replace)
    with pytest.raises(OSError, match="simulated staging manifest failure"):
        daily_sync.main()
    assert (tmp_path / "data/lcc_search.staging.db").read_bytes() == b"old-staging-db"
    assert (tmp_path / "data/staging_eval_report.json").read_text(encoding="utf-8") == '{"old":true}'
    assert (tmp_path / "data/staging_generation.json").read_text(encoding="utf-8") == '{"old":true}'
    assert not (tmp_path / "data/.lcc-staging.in-progress").exists()

    def raise_interrupt(_pairs: list[tuple[Path, Path]], _backup_dir: Path) -> None:
        raise KeyboardInterrupt("simulated interrupt")

    monkeypatch.setattr(daily_sync, "replace_with_rollback", raise_interrupt)
    with pytest.raises(KeyboardInterrupt):
        daily_sync.main()
    assert (tmp_path / "data/.lcc-staging.in-progress").exists()


def test_staging_out_dir_isolates_artifacts_and_guards_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _promotion_repo(tmp_path)
    out_dir = tmp_path / "isolated_out"
    monkeypatch.setattr(daily_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(daily_sync, "run_step", _staging_fake_step)
    monkeypatch.setattr(sys, "argv", ["daily_sync.py", "--staging-out-dir", str(out_dir)])
    with pytest.raises(RuntimeError, match="only valid with --no-promote"):
        daily_sync.main()

    monkeypatch.setattr(sys, "argv", ["daily_sync.py", "--no-promote", "--staging-out-dir", str(out_dir)])
    assert daily_sync.main() == 0
    gen = json.loads((out_dir / "staging_generation.json").read_text(encoding="utf-8"))
    staged_db_path = out_dir / gen["artifacts"]["db"]["filename"]
    assert gen["artifacts"]["db"]["sha256"] == daily_sync._sha256_file(staged_db_path)
    assert gen["artifacts"]["eval_report"]["sha256"] == daily_sync._sha256_file(out_dir / "staging_eval_report.json")
    assert not (out_dir / ".lcc-staging.in-progress").exists()
    assert not (tmp_path / "data/lcc_search.staging.db").exists()
    assert not (tmp_path / "data/staging_generation.json").exists()

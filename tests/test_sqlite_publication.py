import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing

import pytest
import scripts.sqlite_publication as publication
from scripts.sqlite_publication import (
    atomic_write_json,
    backup_snapshot_with_recovery,
    locked_live_target,
    open_read_snapshot,
    promotion_lock,
    recover_pending_changelog,
    stamp_promotion_id,
)


def make_index(path, run_id, value):
    with sqlite3.connect(path) as conn:
        conn.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT); CREATE TABLE state (value TEXT);")
        conn.execute("INSERT INTO meta VALUES ('sync_promotion_id', ?)", (run_id,))
        conn.execute("INSERT INTO state VALUES (?)", (value,))


def test_backup_preserves_wal_reader_snapshot(tmp_path):
    live, staged = tmp_path / "live.db", tmp_path / "stage.db"
    changelog, pending, report_path = tmp_path / "changelog.json", tmp_path / ".pending.json", tmp_path / "report.json"
    make_index(live, "old", "before")
    with closing(sqlite3.connect(live)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
    make_index(staged, "old", "after")
    stamp_promotion_id(staged, "new")
    reader = sqlite3.connect(live)
    reader.execute("BEGIN")
    assert reader.execute("SELECT value FROM state").fetchone()[0] == "before"
    entry, report = {"sync_run_id": "new", "outcome": "completed", "diff": {"events": []}}, {"passed": True}
    atomic_write_json(pending, {"promotion_id": "new", "entry": entry, "report": report})
    with promotion_lock(live.parent), open_read_snapshot(staged) as source, locked_live_target(live) as target:
        target.commit()
        backup_snapshot_with_recovery(source, target, live, changelog, pending, report_path)
        assert pending.exists()
        assert recover_pending_changelog(live, changelog, pending, report_path)
        assert not pending.exists()
        assert json.loads(changelog.read_text(encoding="utf-8"))[0] == entry
        assert json.loads(report_path.read_text(encoding="utf-8")) == report
        assert reader.execute("SELECT value FROM state").fetchone()[0] == "before"
        with closing(sqlite3.connect(live)) as published:
            assert published.execute("SELECT value FROM state").fetchone()[0] == "after"
        reader.close()
    with closing(sqlite3.connect(live)) as conn:
        assert conn.execute("SELECT value FROM state").fetchone()[0] == "after" and conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("SELECT value FROM meta WHERE key='sync_promotion_id'").fetchone()[0] == "new"


def test_pending_recovery_restores_report_and_changelog_only_after_promotion(tmp_path):
    production, changelog = tmp_path / "live.db", tmp_path / "daily_changelog.json"
    pending, report_path = tmp_path / ".pending.json", tmp_path / "last_eval_report.json"
    make_index(production, "run-1", "current")
    entry, report = {"sync_run_id": "run-1", "outcome": "completed", "diff": {"events": []}}, {"passed": True}
    atomic_write_json(pending, {"promotion_id": "run-1", "entry": entry, "report": report})
    with promotion_lock(production.parent):
        recover_pending_changelog(production, changelog, pending, report_path)
        assert json.loads(changelog.read_text(encoding="utf-8"))[0] == entry and json.loads(report_path.read_text(encoding="utf-8")) == report and not pending.exists()
        atomic_write_json(pending, {"promotion_id": "run-2", "entry": {"sync_run_id": "run-2", "outcome": "completed", "diff": {"events": []}}})
        recover_pending_changelog(production, changelog, pending, report_path)
    history = json.loads(changelog.read_text(encoding="utf-8"))
    assert history[0]["outcome"] == "interrupted" and history[0]["diff"]["new_pots_count"] is None and history[1] == entry and not pending.exists()


def test_pending_recovery_requires_active_promotion_lock(tmp_path):
    production = tmp_path / "live.db"
    pending = tmp_path / ".pending.json"
    make_index(production, "current", "before")
    atomic_write_json(pending, {"promotion_id": "current", "entry": {"sync_run_id": "current"}})

    with pytest.raises(RuntimeError, match="active promotion_lock"):
        recover_pending_changelog(production, tmp_path / "changelog.json", pending)

    assert pending.exists()


def test_promotion_lock_rejects_replaced_lock_directory(tmp_path):
    lock = tmp_path / ".lcc-promotion.lock"
    displaced_lock = tmp_path / ".lcc-promotion.lock.displaced"
    try:
        with promotion_lock(tmp_path):
            lock.rename(displaced_lock)
            lock.mkdir()
            with pytest.raises(RuntimeError, match="active promotion_lock"):
                publication._require_promotion_lock(tmp_path)

        assert lock.is_dir(), "cleanup must not remove a replacement lock directory"
    finally:
        if lock.exists():
            lock.rmdir()
        if displaced_lock.exists():
            displaced_lock.rmdir()


def test_promotion_lock_rejects_lock_moved_under_replaced_parent(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    displaced_parent = tmp_path / "data.displaced"
    lock = data_dir / ".lcc-promotion.lock"

    with promotion_lock(data_dir):
        data_dir.rename(displaced_parent)
        data_dir.mkdir()
        (displaced_parent / ".lcc-promotion.lock").rename(lock)
        with pytest.raises(RuntimeError, match="active promotion_lock"):
            publication._require_promotion_lock(data_dir)

    assert lock.is_dir(), "cleanup must not remove a lock under a replacement parent"


def test_child_process_cannot_inherit_promotion_lock_authority(tmp_path):
    lock_dir = tmp_path / "lock-child"
    lock_dir.mkdir()
    code = (
        "from pathlib import Path; "
        "from scripts.sqlite_publication import _require_promotion_lock; "
        f"_require_promotion_lock(Path({str(lock_dir)!r}))"
    )
    with promotion_lock(lock_dir):
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)

    assert result.returncode != 0
    assert "active promotion_lock" in result.stderr


def test_forked_child_cannot_inherit_or_release_promotion_lock(tmp_path):
    if not hasattr(os, "fork"):
        pytest.skip("Fork is unavailable on this platform")

    class _ForkChildDone(BaseException):
        def __init__(self, exit_code: int) -> None:
            self.exit_code = exit_code

    try:
        with promotion_lock(tmp_path):
            child_pid = os.fork()
            if child_pid == 0:
                try:
                    publication._require_promotion_lock(tmp_path)
                except RuntimeError:
                    raise _ForkChildDone(0) from None
                raise _ForkChildDone(1)
            _, wait_status = os.waitpid(child_pid, 0)
            assert (tmp_path / ".lcc-promotion.lock").is_dir()
            publication._require_promotion_lock(tmp_path)
    except _ForkChildDone as child_done:
        os._exit(child_done.exit_code)

    assert os.WIFEXITED(wait_status)
    assert os.WEXITSTATUS(wait_status) == 0


def test_promotion_lock_releases_after_exception(tmp_path):
    with pytest.raises(ValueError, match="stop writer"):
        with promotion_lock(tmp_path):
            publication._require_promotion_lock(tmp_path)
            raise ValueError("stop writer")

    assert not (tmp_path / ".lcc-promotion.lock").exists()
    with pytest.raises(RuntimeError, match="active promotion_lock"):
        publication._require_promotion_lock(tmp_path)


def test_promotion_lock_deduplicates_configured_database_in_same_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("LCC_DB_PATH", str(tmp_path / "configured.db"))

    with promotion_lock(tmp_path):
        publication._require_promotion_lock(tmp_path)
        assert (tmp_path / ".lcc-promotion.lock").is_dir()

    assert not (tmp_path / ".lcc-promotion.lock").exists()


def test_promotion_lock_covers_configured_database_through_directory_symlink(tmp_path, monkeypatch):
    canonical = tmp_path / "canonical"
    configured = tmp_path / "configured"
    other_data = tmp_path / "other-data"
    canonical.mkdir()
    other_data.mkdir()
    try:
        configured.symlink_to(canonical, target_is_directory=True)
    except OSError:
        pytest.skip("Creating directory symlinks is unavailable")
    monkeypatch.setenv("LCC_DB_PATH", str(configured / "live.db"))

    with promotion_lock(other_data):
        assert (other_data / ".lcc-promotion.lock").is_dir()
        assert (canonical / ".lcc-promotion.lock").is_dir()
        publication._require_promotion_lock(canonical)
        with pytest.raises(RuntimeError, match="active promotion_lock"):
            publication._require_promotion_lock(tmp_path / "unlocked")

    assert not (other_data / ".lcc-promotion.lock").exists()
    assert not (canonical / ".lcc-promotion.lock").exists()
    assert not (configured / ".lcc-promotion.lock").exists()
    with pytest.raises(RuntimeError, match="active promotion_lock"):
        publication._require_promotion_lock(canonical)


def test_child_cannot_impersonate_an_active_promotion_lock(tmp_path):
    code = (
        "from pathlib import Path; "
        "from scripts.sqlite_publication import _require_promotion_lock; "
        f"_require_promotion_lock(Path({str(tmp_path)!r}))"
    )
    with promotion_lock(tmp_path):
        child_env = os.environ.copy()
        child_env["LCC_ACTIVE_PROMOTION_LOCKS"] = json.dumps({str(tmp_path.resolve()): "any-token"})
        result = subprocess.run([sys.executable, "-c", code], env=child_env,
                                capture_output=True, text=True, check=False)

    assert result.returncode != 0
    assert "active promotion_lock" in result.stderr


@pytest.mark.parametrize("link_type", ["hardlink", "symlink"])
def test_pending_recovery_rejects_linked_production_database(tmp_path, monkeypatch, link_type):
    actual, production = tmp_path / "actual.db", tmp_path / "live.db"
    pending, changelog = tmp_path / ".pending.json", tmp_path / "changelog.json"
    make_index(actual, "current", "before")
    try:
        if link_type == "hardlink":
            os.link(actual, production)
        else:
            production.symlink_to(actual)
    except OSError:
        pytest.skip(f"Creating {link_type}s is unavailable")
    atomic_write_json(pending, {"promotion_id": "current", "entry": {"sync_run_id": "current"}})

    def should_not_read(_path):
        raise AssertionError("Recovery opened a linked production database")

    monkeypatch.setattr(publication, "_promotion_id", should_not_read)
    with promotion_lock(tmp_path):
        with pytest.raises(RuntimeError, match="linked or not regular"):
            recover_pending_changelog(production, changelog, pending)

    assert pending.exists() and not changelog.exists()


def test_backup_timeout_before_promotion_remains_failure(tmp_path, monkeypatch):
    production, staged = tmp_path / "live.db", tmp_path / "stage.db"
    changelog, pending, report_path = tmp_path / "changelog.json", tmp_path / ".pending.json", tmp_path / "report.json"
    make_index(production, "old", "before")
    make_index(staged, "new", "after")
    entry, report = {"sync_run_id": "new", "outcome": "completed", "diff": {"events": []}}, {"passed": True}
    atomic_write_json(pending, {"promotion_id": "new", "entry": entry, "report": report})
    report_path.write_text(json.dumps({"passed": False}), encoding="utf-8")

    def fail_before_publication(*_args, **_kwargs):
        raise TimeoutError("Live database stayed locked during publication")

    monkeypatch.setattr(publication, "backup_snapshot", fail_before_publication)
    with promotion_lock(production.parent), open_read_snapshot(staged) as source, locked_live_target(production) as target:
        with pytest.raises(TimeoutError, match="stayed locked"):
            backup_snapshot_with_recovery(source, target, production, changelog, pending, report_path)

    assert json.loads(changelog.read_text(encoding="utf-8"))[0]["outcome"] == "interrupted"
    assert json.loads(report_path.read_text(encoding="utf-8")) == {"passed": False} and not pending.exists()


def test_live_target_rejects_writer_without_active_promotion_lock(tmp_path):
    production = tmp_path / "live.db"
    make_index(production, "current", "before")
    staged = tmp_path / "stage.db"
    make_index(staged, "next", "after")

    with pytest.raises(RuntimeError, match="active promotion_lock"):
        with locked_live_target(production):
            pass
    target = sqlite3.connect(production)
    try:
        with open_read_snapshot(staged) as source:
            with pytest.raises(RuntimeError, match="active promotion_lock"):
                publication.backup_snapshot(source, target)
    finally:
        target.close()


def test_atomic_json_write_preserves_existing_permissions(tmp_path):
    path = tmp_path / "report.json"
    path.write_text('{"old":true}', encoding="utf-8")
    os.chmod(path, 0o640)
    expected_mode = stat.S_IMODE(path.stat().st_mode)

    atomic_write_json(path, {"new": True})

    assert path.read_text(encoding="utf-8") == '{\n  "new": true\n}'
    assert stat.S_IMODE(path.stat().st_mode) == expected_mode


def test_atomic_json_write_uses_default_permissions_for_new_files(tmp_path):
    reference = tmp_path / "reference.json"
    reference.write_text("{}", encoding="utf-8")
    report = tmp_path / "report.json"

    atomic_write_json(report, {"passed": True})

    assert stat.S_IMODE(report.stat().st_mode) == stat.S_IMODE(reference.stat().st_mode)

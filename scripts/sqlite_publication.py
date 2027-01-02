"""Read snapshots, transactionally publish SQLite indexes, and recover changelog writes."""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import sqlite3
import stat
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

_ACTIVE_PROMOTION_LOCKS: contextvars.ContextVar[
    tuple[int, frozenset[tuple[Path, tuple[int, int], tuple[int, int]]]]
] = contextvars.ContextVar(
    "active_promotion_locks", default=(0, frozenset())
)


def _clear_inherited_promotion_lock_authority() -> None:
    _ACTIVE_PROMOTION_LOCKS.set((0, frozenset()))


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_clear_inherited_promotion_lock_authority)


@contextlib.contextmanager
def promotion_lock(data_dir: Path) -> Iterator[None]:
    """Serialize canonical and configured production writers in this process."""
    lock_owner_pid = os.getpid()
    lock_dirs = {data_dir.resolve()}
    if configured_db := os.environ.get("LCC_DB_PATH"):
        lock_dirs.add(Path(configured_db).resolve().parent)
    ordered_dirs = sorted(lock_dirs, key=str)
    created: list[tuple[Path, tuple[int, int], tuple[int, int]]] = []
    try:
        for lock_dir in ordered_dirs:
            parent_info = lock_dir.lstat()
            if not stat.S_ISDIR(parent_info.st_mode):
                raise RuntimeError(f"Promotion lock parent is not a real directory: {lock_dir}")
            parent_identity = (parent_info.st_dev, parent_info.st_ino)
            lock = lock_dir / ".lcc-promotion.lock"
            try:
                lock.mkdir()
            except FileExistsError as exc:
                raise RuntimeError(
                    f"Promotion lock exists: {lock}; confirm no run is active before removing it"
                ) from exc
            lock_info = lock.lstat()
            if not stat.S_ISDIR(lock_info.st_mode):
                raise RuntimeError(f"Promotion lock was replaced during acquisition: {lock}")
            created.append((lock, parent_identity, (lock_info.st_dev, lock_info.st_ino)))

        owner_pid, inherited = _ACTIVE_PROMOTION_LOCKS.get()
        if owner_pid != os.getpid():
            inherited = frozenset()
        active_instances = frozenset(
            (path.parent, parent_identity, lock_identity)
            for path, parent_identity, lock_identity in created
        )
        token = _ACTIVE_PROMOTION_LOCKS.set((os.getpid(), inherited | active_instances))
        try:
            yield
        finally:
            if os.getpid() == lock_owner_pid:
                _ACTIVE_PROMOTION_LOCKS.reset(token)
    finally:
        # A fork inherits the context-manager stack, including `created`. Only
        # the process that made the directories may remove the parent's locks.
        if os.getpid() == lock_owner_pid:
            for lock, expected_parent_identity, expected_lock_identity in reversed(created):
                try:
                    parent_info = lock.parent.lstat()
                except FileNotFoundError:
                    continue
                if (not stat.S_ISDIR(parent_info.st_mode)
                        or (parent_info.st_dev, parent_info.st_ino) != expected_parent_identity):
                    continue
                try:
                    current_info = lock.lstat()
                except FileNotFoundError:
                    continue
                current_identity = (current_info.st_dev, current_info.st_ino)
                if current_identity == expected_lock_identity and stat.S_ISDIR(current_info.st_mode):
                    lock.rmdir()


def _require_promotion_lock(data_dir: Path) -> None:
    expected = data_dir.resolve()
    owner_pid, active = _ACTIVE_PROMOTION_LOCKS.get()
    if owner_pid == os.getpid():
        expected_entry = next((entry for entry in active if entry[0] == expected), None)
        if expected_entry is not None:
            _path, expected_parent_identity, expected_lock_identity = expected_entry
            try:
                parent_info = expected.lstat()
            except FileNotFoundError:
                parent_info = None
            if (parent_info is None or not stat.S_ISDIR(parent_info.st_mode)
                    or (parent_info.st_dev, parent_info.st_ino) != expected_parent_identity):
                raise RuntimeError("Live database writes require the active promotion_lock")
            lock = expected / ".lcc-promotion.lock"
            try:
                current_info = lock.lstat()
            except FileNotFoundError:
                pass
            else:
                current_identity = (current_info.st_dev, current_info.st_ino)
                if stat.S_ISDIR(current_info.st_mode) and current_identity == expected_lock_identity:
                    return
    raise RuntimeError("Live database writes require the active promotion_lock")


def _validate_live_database_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(str(path) + suffix)
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if candidate.is_symlink() or not candidate.is_file() or info.st_nlink != 1:
            raise RuntimeError(f"Live SQLite file {candidate.name} is linked or not regular")


@contextlib.contextmanager
def open_read_snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def locked_live_target(path: Path, *, timeout: float = 30) -> Iterator[sqlite3.Connection]:
    _require_promotion_lock(path.parent)
    _validate_live_database_files(path)
    conn = sqlite3.connect(str(path), timeout=timeout)
    try:
        conn.execute("PRAGMA synchronous=FULL")
        mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        conn.execute("BEGIN IMMEDIATE" if mode == "wal" else "BEGIN EXCLUSIVE")
        yield conn
    finally:
        if conn.in_transaction:
            conn.rollback()
        conn.close()


def snapshot_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    conn.row_factory = sqlite3.Row
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"pots", "lpas"}.issubset(tables):
        return {"pots": {}, "compliance": {}, "lpas": {}, "available": False}
    columns = {row[1] for row in conn.execute("PRAGMA table_info(pots)")}
    fields = ("pot_id", "lpa_code", "reporting_year", "funding_stream", "category", "status", "amount_gbp",
              "planning_ref", "site_address", "description", "source_url", "page_number", "table_ref",
              "verbatim_row_label", "reporting_basis")
    selected = [field for field in fields if field in columns]
    pots = {row["pot_id"]: dict(row) for row in conn.execute(f"SELECT {', '.join(selected)} FROM pots")}
    lpas = {row["lpa_code"]: dict(row) for row in conn.execute("SELECT * FROM lpas")}
    return {"pots": pots, "lpas": lpas,
            "compliance": {code: row.get("compliance_status") for code, row in lpas.items()}, "available": bool(lpas)}


def stamp_promotion_id(path: Path, run_id: str) -> None:
    with contextlib.closing(sqlite3.connect(str(path))) as conn:
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('sync_promotion_id', ?)", (run_id,))
        conn.commit()


def backup_snapshot(source: sqlite3.Connection, target: sqlite3.Connection, *, timeout: float = 30) -> None:
    main_db = next((row[2] for row in target.execute("PRAGMA database_list") if row[1] == "main"), "")
    if main_db:
        _require_promotion_lock(Path(main_db).parent)
    if str(target.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal":
        source_page = int(source.execute("PRAGMA page_size").fetchone()[0])
        target_page = int(target.execute("PRAGMA page_size").fetchone()[0])
        if source_page != target_page:
            raise RuntimeError("WAL target and staged database page sizes differ")
    deadline = time.monotonic() + timeout

    def progress(status: int, _remaining: int, _total: int) -> None:
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() >= deadline:
            raise TimeoutError("Live database stayed locked during publication")

    source.backup(target, pages=128, progress=progress, sleep=0.1)
    target.commit()
    target.execute("PRAGMA busy_timeout=1000")
    # A WAL commit is durable with synchronous=FULL. A reader may delay truncation,
    # but that must not delay the matching audit records after promotion is visible.
    target.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()


def _fsync_directory(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _promotion_id(path: Path) -> str | None:
    if not path.exists():
        return None
    # Open writable so SQLite can roll back a hot rollback journal before the ID is read.
    with contextlib.closing(sqlite3.connect(str(path), timeout=30)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
            return None
        row = conn.execute("SELECT value FROM meta WHERE key='sync_promotion_id'").fetchone()
        return str(row[0]) if row else None


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing = path.lstat()
    except FileNotFoundError:
        existing_mode = None
    else:
        existing_mode = stat.S_IMODE(existing.st_mode) if stat.S_ISREG(existing.st_mode) else None
    for _ in range(10):
        temp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError(f"Could not reserve an atomic JSON temp file in {path.parent}")
    try:
        if existing_mode is not None:
            os.chmod(temp, existing_mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        _fsync_directory(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def append_run(path: Path, entry: dict[str, Any]) -> None:
    history = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if not isinstance(history, list) or any(not isinstance(row, dict) for row in history):
        raise ValueError("Changelog must contain a list of sync runs")
    if any(row.get("sync_run_id") == entry.get("sync_run_id") for row in history):
        return
    atomic_write_json(path, [entry, *history][:90])


def recover_pending_changelog(production: Path, changelog: Path, pending: Path, report_path: Path | None = None) -> bool:
    if not pending.exists():
        return False
    _require_promotion_lock(production.parent)
    _validate_live_database_files(production)
    journal = json.loads(pending.read_text(encoding="utf-8"))
    entry = journal.get("entry") if isinstance(journal, dict) else None
    if not isinstance(entry, dict) or not isinstance(journal.get("promotion_id"), str):
        raise ValueError("Pending changelog journal is invalid")
    promoted = _promotion_id(production) == journal["promotion_id"]
    if promoted:
        report = journal.get("report")
        if report is not None:
            if report_path is None or not isinstance(report, dict):
                raise ValueError("Pending evaluation report is invalid")
            atomic_write_json(report_path, report)
        append_run(changelog, entry)
    else:
        failed = {**entry, "outcome": "interrupted", "production_promoted": False,
                  "diff": {"new_pots_count": None, "new_pot_ids": [], "removed_pots_count": None,
                           "record_counts_complete": False, "baseline_available": None, "events": []}}
        append_run(changelog, failed)
    pending.unlink(missing_ok=True)
    _fsync_directory(pending.parent)
    return promoted


def backup_snapshot_with_recovery(
    source: sqlite3.Connection,
    target: sqlite3.Connection,
    production: Path,
    changelog: Path,
    pending: Path,
    report_path: Path,
) -> None:
    try:
        backup_snapshot(source, target)
    except TimeoutError:
        if target.in_transaction:
            target.rollback()
        if not recover_pending_changelog(production, changelog, pending, report_path):
            raise

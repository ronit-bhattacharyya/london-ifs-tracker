"""API regression, adversarial borough isolation, quarantine & UI contract tests."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

import api.main as api_main
import pytest
from eval.eval_retrieval import evaluate as evaluate_retrieval
from fastapi.testclient import TestClient
from scripts import retrieval_engine
from scripts.retrieval_engine import LCCRetrievalEngine, build_index
from scripts.sqlite_publication import promotion_lock

REPO_ROOT = Path(__file__).resolve().parent.parent


def _sample_parsed_dir(tmp_path: Path, verified_source_builder) -> Path:
    source = REPO_ROOT / "sample_data" / "parsed"
    return verified_source_builder["copy_parsed_dir"](source, tmp_path / "sample_parsed")


def test_build_index_rejects_live_database_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()
    live_db.write_bytes(b"existing database")

    with pytest.raises(ValueError, match="promotion lock"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", live_db)

    assert live_db.read_bytes() == b"existing database"


def test_build_index_rejects_missing_live_database_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()

    with pytest.raises(ValueError, match="promotion lock"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", live_db)

    assert not live_db.exists()


def test_build_index_rejects_case_alias_of_missing_live_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()
    alias = live_db.with_name("LCC_SEARCH.DB")

    with pytest.raises(ValueError, match="promotion lock"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", alias)

    assert not live_db.exists()
    assert not alias.exists()


@pytest.mark.parametrize("alias_name", ["lcc_search.db.", "lcc_search.db ", "ｌｃｃ_search.db"])
def test_build_index_rejects_portable_normalization_aliases_of_live_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, alias_name: str
) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    alias = tmp_path / "alternate" / alias_name

    with pytest.raises(ValueError, match="staging database filename"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", alias)

    assert not alias.parent.exists()


def test_build_index_rejects_missing_live_database_mount_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()
    alias = tmp_path / "mounted-data" / "lcc_search.db"
    real_samefile = os.path.samefile

    def samefile(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
        if Path(left) == alias.parent and Path(right) == live_db.parent:
            return True
        return real_samefile(left, right)

    monkeypatch.setattr(retrieval_engine.os.path, "samefile", samefile)
    with pytest.raises(ValueError, match="promotion lock"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", alias)

    assert not live_db.exists()


def test_build_index_rejects_case_alias_of_live_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()
    live_db.write_bytes(b"existing database")
    alias = live_db.with_name("LCC_SEARCH.DB")
    try:
        same_file = os.path.samefile(alias, live_db)
    except OSError:
        same_file = False
    if not same_file:
        pytest.skip("The current filesystem treats differently cased paths as distinct files")

    with pytest.raises(ValueError, match="promotion lock"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", alias)

    assert live_db.read_bytes() == b"existing database"


def test_build_index_rejects_filesystem_alias_of_live_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()
    live_db.write_bytes(b"existing database")
    alias = tmp_path / "mounted-data" / "lcc_search.db"
    real_samefile = os.path.samefile

    def samefile(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
        if Path(left) == alias and Path(right) == live_db:
            return True
        return real_samefile(left, right)

    monkeypatch.setattr(retrieval_engine.os.path, "samefile", samefile)
    with pytest.raises(ValueError, match="promotion lock"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", alias)

    assert live_db.read_bytes() == b"existing database"


def test_build_index_rejects_windows_trailing_dot_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name != "nt":
        pytest.skip("Windows normalizes trailing dots in file names")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()
    live_db.write_bytes(b"existing database")
    alias = live_db.with_name("lcc_search.db.")

    with pytest.raises(ValueError, match="promotion lock"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", alias)

    assert live_db.read_bytes() == b"existing database"


def test_build_index_rejects_configured_live_database_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "custom" / "search.db"
    live_db.parent.mkdir()
    live_db.write_bytes(b"existing custom database")
    monkeypatch.setenv("LCC_DB_PATH", str(live_db))

    with pytest.raises(ValueError, match="promotion lock"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", live_db)

    assert live_db.read_bytes() == b"existing custom database"


def test_low_level_index_builder_rejects_live_database_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()
    live_db.write_bytes(b"existing database")

    with pytest.raises(ValueError, match="promotion lock"):
        retrieval_engine._build_index_at_path(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", live_db)

    assert live_db.read_bytes() == b"existing database"


def test_population_helper_rejects_live_database_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()
    with sqlite3.connect(live_db) as conn:
        conn.execute("CREATE TABLE existing (value TEXT)")
    conn = sqlite3.connect(live_db)
    try:
        with pytest.raises(ValueError, match="promotion lock"):
            retrieval_engine._populate_index(
                conn, tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json"
            )
    finally:
        conn.close()


def test_population_helper_rejects_attached_live_database_from_memory_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()
    with sqlite3.connect(live_db):
        pass
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("ATTACH DATABASE ? AS attached", (str(live_db),))
        with pytest.raises(ValueError, match="Direct writes to the live database"):
            retrieval_engine._populate_index(
                conn, tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json"
            )
    finally:
        conn.close()


@pytest.mark.parametrize("target_name", ["lcc_search.db", "configured-production.db"])
def test_staging_build_rejects_production_database_name_even_with_promotion_lock(
    target_name: str,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = tmp_path / "repo"
    canonical_parent = repo_root / "data"
    canonical_parent.mkdir(parents=True)
    live_db = tmp_path / "live" / "configured-production.db"
    live_db.parent.mkdir()
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", repo_root)
    monkeypatch.setenv("LCC_DB_PATH", str(live_db))
    target = tmp_path / "staging" / target_name
    target.parent.mkdir()

    with pytest.raises(ValueError, match="staging database filename"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert not target.exists()
    with promotion_lock(canonical_parent):
        with pytest.raises(ValueError, match="staging database filename"):
            retrieval_engine.build_index(
                tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target
            )
    assert not target.exists()


def test_staging_build_rejects_configured_symlink_filename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "data").mkdir(parents=True)
    production_target = tmp_path / "live" / "internal-index.sqlite"
    production_target.parent.mkdir()
    production_target.write_bytes(b"live database")
    configured_path = tmp_path / "configured-production.db"
    try:
        configured_path.symlink_to(production_target)
    except OSError:
        pytest.skip("Creating symlinks is unavailable")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", repo_root)
    monkeypatch.setenv("LCC_DB_PATH", str(configured_path))
    target = tmp_path / "staging" / configured_path.name

    with pytest.raises(ValueError, match="staging database filename"):
        retrieval_engine.build_index(
            tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target
        )

    assert not target.exists()
    assert production_target.read_bytes() == b"live database"


def test_staging_build_rejects_resolved_name_of_dangling_configured_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "data").mkdir(parents=True)
    resolved_live_path = tmp_path / "live" / "lcc_search.staging.db"
    configured_path = tmp_path / "configured-production.db"
    try:
        configured_path.symlink_to(resolved_live_path)
    except OSError:
        pytest.skip("Creating symlinks is unavailable")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", repo_root)
    monkeypatch.setenv("LCC_DB_PATH", str(configured_path))
    target = tmp_path / "staging" / resolved_live_path.name

    assert not resolved_live_path.exists()
    assert configured_path.resolve() == resolved_live_path.resolve()
    with pytest.raises(ValueError, match="staging database filename"):
        retrieval_engine.build_index(
            tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target
        )

    assert not target.exists()


def test_build_index_refuses_to_replace_existing_wal_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "existing.db"
    target.parent.mkdir()
    conn = sqlite3.connect(target)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE state (value TEXT)")
        conn.execute("INSERT INTO state VALUES ('old snapshot')")
        conn.commit()
        assert Path(f"{target}-wal").exists()

        with pytest.raises(ValueError, match="existing database"):
            retrieval_engine.build_index(
                tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target
            )

        assert conn.execute("SELECT value FROM state").fetchone()[0] == "old snapshot"
    finally:
        conn.close()


def test_build_index_refuses_orphaned_wal_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "missing.db"
    target.parent.mkdir()
    Path(f"{target}-wal").write_bytes(b"uncheckpointed WAL")

    with pytest.raises(ValueError, match="sidecar"):
        retrieval_engine.build_index(
            tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target
        )

    assert not target.exists()
    assert Path(f"{target}-wal").read_bytes() == b"uncheckpointed WAL"


def test_build_index_rejects_existing_symlink_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db, target = tmp_path / "data" / "lcc_search.db", tmp_path / "data" / "staged.db"
    live_db.parent.mkdir()
    live_db.write_bytes(b"live database")
    try:
        target.symlink_to(live_db)
    except OSError:
        pytest.skip("Creating symlinks is unavailable")

    with pytest.raises(ValueError, match="symlink"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert live_db.read_bytes() == b"live database"


def test_build_index_refuses_late_target_symlink_without_following(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    target = tmp_path / "data" / "staged.db"
    live_db.parent.mkdir()
    live_db.write_bytes(b"live database")

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'replacement database')")
        try:
            target.symlink_to(live_db)
        except OSError:
            pytest.skip("Creating symlinks is unavailable")
        return {}

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    with pytest.raises(ValueError, match="existing database entry"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert target.is_symlink() and live_db.read_bytes() == b"live database"


def test_build_index_does_not_overwrite_target_created_after_final_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name == "nt":
        pytest.skip("Windows uses a native no-replace rename")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "raced.db"
    target.parent.mkdir()
    real_link = os.link

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'staged index')")
        return {}

    def create_target_then_link(
        source: str | os.PathLike[str], destination: str | os.PathLike[str], **kwargs: object
    ) -> None:
        target.write_bytes(b"concurrent database")
        Path(f"{target}-wal").write_bytes(b"concurrent writer WAL")
        real_link(source, destination, **kwargs)

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    monkeypatch.setattr(retrieval_engine.os, "link", create_target_then_link)
    with pytest.raises(FileExistsError):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert target.read_bytes() == b"concurrent database"
    assert Path(f"{target}-wal").read_bytes() == b"concurrent writer WAL"


def test_build_index_does_not_publish_replaced_staged_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not Path("/proc/self/fd").is_dir():
        pytest.skip("Requires Linux descriptor-based hardlink publication")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "raced-source.db"
    target.parent.mkdir()
    real_link = os.link

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'staged index')")
        return {}

    def replace_staged_name(
        source: str | os.PathLike[str], destination: str | os.PathLike[str], **kwargs: object
    ) -> None:
        if str(source).startswith("/proc/self/fd/"):
            opened_path = Path(source).resolve(strict=True)
            original_path = opened_path.with_name("built-original.db")
            opened_path.rename(original_path)
            opened_path.symlink_to("attacker-controlled.db")
        real_link(source, destination, **kwargs)

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    monkeypatch.setattr(retrieval_engine.os, "link", replace_staged_name)
    retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    with sqlite3.connect(target) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='fixture'").fetchone()[0] == "staged index"


def test_build_index_removes_temporary_publication_if_staged_content_changes_after_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not Path("/proc/self/fd").is_dir():
        pytest.skip("Requires Linux descriptor-based hardlink publication")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "changed-stage.db"
    target.parent.mkdir()
    real_link = os.link
    mutation_confirmed = {"same_inode": False, "digest_changed": False}

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'staged index')")
        return {}

    def link_then_mutate(source: str | os.PathLike[str], destination: str | os.PathLike[str], **kwargs: object) -> None:
        source_before = os.stat(source)
        digest_before = hashlib.sha256(Path(source).read_bytes()).digest()
        real_link(source, destination, **kwargs)
        published_before = os.stat(destination, dir_fd=kwargs.get("dst_dir_fd"), follow_symlinks=False)
        assert (source_before.st_dev, source_before.st_ino) == (published_before.st_dev, published_before.st_ino)
        with open(source, "r+b") as staged:
            staged.seek(0)
            staged.write(b"\x00")
        source_after = os.stat(source)
        published_after = os.stat(destination, dir_fd=kwargs.get("dst_dir_fd"), follow_symlinks=False)
        mutation_confirmed["same_inode"] = (
            (source_after.st_dev, source_after.st_ino) == (published_after.st_dev, published_after.st_ino)
        )
        mutation_confirmed["digest_changed"] = hashlib.sha256(Path(source).read_bytes()).digest() != digest_before

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    monkeypatch.setattr(retrieval_engine.os, "link", link_then_mutate)
    with pytest.raises(RuntimeError, match="content changed during publication"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert mutation_confirmed == {"same_inode": True, "digest_changed": True}
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


def test_build_index_detects_staged_content_change_between_prelink_hash_and_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not Path("/proc/self/fd").is_dir():
        pytest.skip("Requires Linux descriptor-based hardlink publication")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "changed-before-link.db"
    target.parent.mkdir()
    real_hash = retrieval_engine._sha256_file_descriptor
    hash_calls = 0

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'staged index')")
        return {}

    def hash_then_mutate(file_descriptor: int) -> str:
        nonlocal hash_calls
        digest = real_hash(file_descriptor)
        hash_calls += 1
        if hash_calls == 1:
            with open(Path("/proc/self/fd") / str(file_descriptor), "r+b") as staged:
                staged.seek(0)
                staged.write(b"\x00")
        return digest

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    monkeypatch.setattr(retrieval_engine, "_sha256_file_descriptor", hash_then_mutate)
    with pytest.raises(RuntimeError, match="content changed during publication"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert hash_calls == 2
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


def test_linux_descriptor_publication_environment_is_available() -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("Only Linux uses descriptor-based hardlink publication")
    assert Path("/proc/self/fd").is_dir()


def test_build_index_does_not_publish_when_temporary_entry_stat_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not Path("/proc/self/fd").is_dir():
        pytest.skip("Requires Linux descriptor-based hardlink publication")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "missing-proc-fd.db"
    target.parent.mkdir()

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'staged index')")
        return {}

    real_link = os.link
    real_stat = os.stat
    link_created = False

    def create_link(source: str | os.PathLike[str], destination: str | os.PathLike[str], **kwargs: object) -> None:
        nonlocal link_created
        real_link(source, destination, **kwargs)
        link_created = True

    def fail_target_stat(path: str | os.PathLike[str], *args: object, **kwargs: object) -> os.stat_result:
        if link_created and kwargs.get("dir_fd") is not None:
            raise FileNotFoundError("temporary entry inspection failed")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    monkeypatch.setattr(retrieval_engine.os, "link", create_link)
    monkeypatch.setattr(retrieval_engine.os, "stat", fail_target_stat)
    with pytest.raises(FileNotFoundError, match="temporary entry inspection failed"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert link_created
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


def test_build_index_does_not_publish_when_temporary_entry_identity_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not Path("/proc/self/fd").is_dir():
        pytest.skip("Requires Linux descriptor-based hardlink publication")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "mismatched-target.db"
    target.parent.mkdir()
    real_stat = os.stat
    real_link = os.link
    link_created = False

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'staged index')")
        return {}

    def create_link(source: str | os.PathLike[str], destination: str | os.PathLike[str], **kwargs: object) -> None:
        nonlocal link_created
        real_link(source, destination, **kwargs)
        link_created = True

    def report_different_target_inode(
        path: str | os.PathLike[str], *args: object, **kwargs: object
    ) -> os.stat_result:
        current = real_stat(path, *args, **kwargs)
        if link_created and kwargs.get("dir_fd") is not None:
            fields = list(current)
            fields[1] += 1
            return os.stat_result(fields)
        return current

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    monkeypatch.setattr(retrieval_engine.os, "link", create_link)
    monkeypatch.setattr(retrieval_engine.os, "stat", report_different_target_inode)
    with pytest.raises(RuntimeError, match="does not match the opened staged file"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert link_created
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


def test_build_index_preserves_verification_error_if_private_link_cleanup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not Path("/proc/self/fd").is_dir():
        pytest.skip("Requires Linux descriptor-based hardlink publication")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "cleanup-failure.db"
    target.parent.mkdir()
    real_link = os.link
    real_stat = os.stat
    real_unlink = os.unlink
    link_created = False

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'staged index')")
        return {}

    def create_link(source: str | os.PathLike[str], destination: str | os.PathLike[str], **kwargs: object) -> None:
        nonlocal link_created
        real_link(source, destination, **kwargs)
        link_created = True

    def fail_temporary_stat(path: str | os.PathLike[str], *args: object, **kwargs: object) -> os.stat_result:
        if link_created and kwargs.get("dir_fd") is not None:
            raise FileNotFoundError("verification stat failed")
        return real_stat(path, *args, **kwargs)

    def fail_temporary_unlink(path: str | os.PathLike[str], *args: object, **kwargs: object) -> None:
        if kwargs.get("dir_fd") is not None and str(path).startswith(".lcc-publish-"):
            raise PermissionError("private cleanup denied")
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    monkeypatch.setattr(retrieval_engine.os, "link", create_link)
    monkeypatch.setattr(retrieval_engine.os, "stat", fail_temporary_stat)
    monkeypatch.setattr(retrieval_engine.os, "unlink", fail_temporary_unlink)
    with pytest.raises(FileNotFoundError, match="verification stat failed") as exc_info:
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert any("private temporary staging link" in note for note in exc_info.value.__notes__)
    assert not target.exists()
    temporary_entries = list(target.parent.glob(".lcc-publish-*.tmp"))
    assert len(temporary_entries) == 1
    real_unlink(temporary_entries[0])


def test_build_index_fails_closed_if_linux_descriptor_link_fails_before_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not Path("/proc/self/fd").is_dir():
        pytest.skip("Requires Linux descriptor-based hardlink publication")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "missing-descriptor.db"
    target.parent.mkdir()

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'staged index')")
        return {}

    def fail_link(*_args: object, **_kwargs: object) -> None:
        raise FileNotFoundError("descriptor path disappeared before link")

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    monkeypatch.setattr(retrieval_engine.os, "link", fail_link)
    with pytest.raises(FileNotFoundError, match="descriptor path disappeared before link"):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert not target.exists()


def test_linux_staged_index_publication_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    if not hasattr(os, "mkfifo") or not Path("/proc/self/fd").is_dir():
        pytest.skip("Requires a Linux FIFO and descriptor-based publication")
    source_dir, destination_dir = tmp_path / "source", tmp_path / "destination"
    source_dir.mkdir()
    destination_dir.mkdir()
    staged = source_dir / "not-a-database.db"
    os.mkfifo(staged)
    source_info, destination_info = source_dir.stat(), destination_dir.stat()
    staged_info = staged.lstat()

    with pytest.raises(ValueError, match="regular file"):
        retrieval_engine._replace_staged_index(
            staged,
            destination_dir / "target.db",
            staged_directory_identity=(source_info.st_dev, source_info.st_ino),
            staged_file_identity=(staged_info.st_dev, staged_info.st_ino),
            destination_directory_identity=(destination_info.st_dev, destination_info.st_ino),
        )

    assert list(destination_dir.iterdir()) == []


def test_build_index_places_private_stage_on_destination_filesystem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "staging" / "same-filesystem.db"
    target.parent.mkdir()
    real_temporary_directory = retrieval_engine.tempfile.TemporaryDirectory
    seen_dir: list[Path] = []

    def track_temporary_directory(*args: Any, **kwargs: Any) -> Any:
        seen_dir.append(Path(kwargs["dir"]))
        return real_temporary_directory(*args, **kwargs)

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'same filesystem')")
        return {}

    monkeypatch.setattr(retrieval_engine.tempfile, "TemporaryDirectory", track_temporary_directory)
    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert seen_dir == [target.parent]
    assert target.is_file()
    assert list(target.parent.iterdir()) == [target]


def test_non_linux_posix_publication_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name == "nt":
        pytest.skip("Windows uses native handle-relative publication")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path / "repo")
    source_dir, destination_dir = tmp_path / "source", tmp_path / "destination"
    source_dir.mkdir()
    destination_dir.mkdir()
    staged = source_dir / "staged.db"
    staged.write_bytes(b"staged database")
    source_dir_info = source_dir.stat()
    staged_info = staged.stat()
    destination_info = destination_dir.stat()
    monkeypatch.setattr(retrieval_engine.sys, "platform", "darwin")

    with pytest.raises(RuntimeError, match="Linux and Windows only"):
        retrieval_engine._replace_staged_index(
            staged,
            destination_dir / "target.db",
            staged_directory_identity=(source_dir_info.st_dev, source_dir_info.st_ino),
            staged_file_identity=(staged_info.st_dev, staged_info.st_ino),
            destination_directory_identity=(destination_info.st_dev, destination_info.st_ino),
        )


def test_windows_publication_entrypoint_rejects_non_windows_kernel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, target = tmp_path / "staged.db", tmp_path / "target.db"
    monkeypatch.setattr(retrieval_engine.os, "name", "posix")

    with pytest.raises(RuntimeError, match="only run on Windows"):
        retrieval_engine._windows_replace_in_pinned_directory(source, target, (0, 0), (0, 0), (0, 0))


def test_build_index_rename_uses_pinned_parent_if_path_is_replaced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":
        pytest.skip("Windows rename is pinned through a native directory handle")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    target = tmp_path / "data" / "staged.db"
    live_db = tmp_path / "live" / "lcc_search.db"
    target.parent.mkdir()
    live_db.parent.mkdir()
    live_db.write_bytes(b"live database")
    moved_parent = tmp_path / "data-original"
    real_link = os.link

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'replacement database')")
        return {}

    def link_with_parent_swap(source: str, destination: str, **kwargs: object) -> None:
        target.parent.rename(moved_parent)
        target.parent.symlink_to(live_db.parent, target_is_directory=True)
        try:
            real_link(source, destination, **kwargs)
        finally:
            target.parent.unlink()
            moved_parent.rename(target.parent)

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    monkeypatch.setattr(retrieval_engine.os, "link", link_with_parent_swap)
    retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    with sqlite3.connect(target) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='fixture'").fetchone()[0] == "replacement database"
    assert live_db.read_bytes() == b"live database"


def test_build_index_rejects_parent_swap_before_destination_is_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name == "nt":
        pytest.skip("Windows validates the native destination handle identity")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path / "repo")
    target = tmp_path / "data" / "staged.db"
    live_db = tmp_path / "live" / "lcc_search.db"
    target.parent.mkdir()
    live_db.parent.mkdir()
    live_db.write_bytes(b"live database")
    moved_parent = tmp_path / "data-original"
    real_open, swapped = os.open, False

    def build_stub(conn: sqlite3.Connection, _parsed: Path, _lpas: Path, _hotspots: Path) -> dict[str, str]:
        conn.execute("INSERT INTO meta VALUES ('fixture', 'staged database')")
        return {}

    def open_with_parent_swap(path: str | os.PathLike[str], flags: int, *args: int, **kwargs: int) -> int:
        nonlocal swapped
        if Path(path) == target.parent and not swapped:
            swapped = True
            target.parent.rename(moved_parent)
            target.parent.symlink_to(live_db.parent, target_is_directory=True)
            try:
                return real_open(path, flags, *args, **kwargs)
            finally:
                target.parent.unlink()
                moved_parent.rename(target.parent)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(retrieval_engine, "_populate_index", build_stub)
    monkeypatch.setattr(retrieval_engine.os, "open", open_with_parent_swap)
    with pytest.raises((ValueError, OSError)):
        retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert swapped
    assert live_db.read_bytes() == b"live database"
    assert not target.exists()


def test_build_index_cleans_private_stage_after_redirected_destination_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name == "nt":
        pytest.skip("Creating symlinks is unavailable on this Windows runner")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path / "repo")
    target = tmp_path / "data" / "staged.db"
    live_db = tmp_path / "live" / "lcc_search.db"
    target.parent.mkdir()
    live_db.parent.mkdir()
    live_db.write_bytes(b"live database")
    moved_parent = tmp_path / "data-original"
    real_temporary_directory = retrieval_engine.tempfile.TemporaryDirectory

    def temporary_directory_with_parent_swap(*args: object, **kwargs: object) -> object:
        target.parent.rename(moved_parent)
        target.parent.symlink_to(live_db.parent, target_is_directory=True)
        return real_temporary_directory(*args, **kwargs)

    monkeypatch.setattr(retrieval_engine.tempfile, "TemporaryDirectory", temporary_directory_with_parent_swap)
    try:
        with pytest.raises(ValueError, match="Destination directory changed"):
            retrieval_engine.build_index(
                tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target
            )
    finally:
        target.parent.unlink()
        moved_parent.rename(target.parent)

    assert live_db.read_bytes() == b"live database"
    assert list(live_db.parent.iterdir()) == [live_db]
    assert not target.exists()


def test_build_index_checks_opened_database_before_initializing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path)
    live_db = tmp_path / "data" / "lcc_search.db"
    live_db.parent.mkdir()
    live_db.write_bytes(b"live database")
    target = tmp_path / "staging" / "staged.db"
    real_connect = sqlite3.connect

    def connect_live_database(_path: str, *args: object, **kwargs: object) -> sqlite3.Connection:
        return real_connect(live_db, *args, **kwargs)

    def fail_if_initialized(_conn: sqlite3.Connection) -> None:
        pytest.fail("The live database connection must be rejected before initialization.")

    monkeypatch.setattr(retrieval_engine.sqlite3, "connect", connect_live_database)
    monkeypatch.setattr(retrieval_engine, "init_db", fail_if_initialized)
    with pytest.raises(ValueError, match="Direct writes to the live database"):
        retrieval_engine.build_index(
            tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target
        )
    assert live_db.read_bytes() == b"live database"


def test_build_index_rejects_live_filename_before_opening_destination_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path / "repo")
    target = tmp_path / "data" / "lcc_search.db"
    live_db = tmp_path / "live" / "lcc_search.db"
    monkeypatch.setenv("LCC_DB_PATH", str(live_db))
    target.parent.mkdir()
    live_db.parent.mkdir()
    live_db.write_bytes(b"live database")
    (tmp_path / "repo" / "data").mkdir(parents=True)
    with promotion_lock(tmp_path / "repo" / "data"):
        with pytest.raises(ValueError, match="staging database filename"):
            retrieval_engine.build_index(tmp_path, tmp_path / "lpas.csv", tmp_path / "hotspots.json", target)

    assert live_db.read_bytes() == b"live database"
    assert not target.exists()


def test_low_level_publication_rejects_production_database_filename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = tmp_path / "repo"
    live_dir = repo_root / "data"
    live_dir.mkdir(parents=True)
    target = live_dir / "lcc_search.db"
    staged_dir = tmp_path / "staging"
    staged_dir.mkdir()
    staged = staged_dir / "staged.db"
    staged.write_bytes(b"staged database")
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", repo_root)
    staged_dir_info = staged_dir.stat()
    staged_info = staged.stat()
    target_dir_info = target.parent.stat()
    with pytest.raises(ValueError, match="staging database filename"):
        retrieval_engine._replace_staged_index(
            staged,
            target,
            staged_directory_identity=(staged_dir_info.st_dev, staged_dir_info.st_ino),
            staged_file_identity=(staged_info.st_dev, staged_info.st_ino),
            destination_directory_identity=(target_dir_info.st_dev, target_dir_info.st_ino),
        )
    assert not target.exists()
    assert staged.read_bytes() == b"staged database"


@pytest.mark.skipif(os.name != "nt", reason="Windows directory-handle check")
def test_windows_sidecar_check_uses_pinned_destination_handle(tmp_path: Path) -> None:
    import ctypes
    from ctypes import wintypes

    destination = tmp_path / "destination"
    moved_destination = tmp_path / "moved-destination"
    destination.mkdir()
    Path(f"{destination / 'candidate.db'}-wal").write_bytes(b"orphan WAL")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    handle = create_file(
        str(destination), 0x1 | 0x80, 0x1 | 0x2 | 0x4,
        None, 3, 0x02000000, None,
    )
    assert handle != wintypes.HANDLE(-1).value
    try:
        destination.rename(moved_destination)
        destination.mkdir()
        with pytest.raises(ValueError, match="candidate.db-wal"):
            retrieval_engine._windows_reject_unsafe_database_replacement_at(handle, "candidate.db")
    finally:
        close_handle(handle)
        shutil.rmtree(destination, ignore_errors=True)
        if moved_destination.exists():
            moved_destination.rename(destination)


@pytest.mark.skipif(os.name != "nt", reason="Windows no-replace rename check")
def test_windows_publication_refuses_target_created_after_pinned_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path / "repo")
    staged_directory = tmp_path / "staged"
    destination_directory = tmp_path / "destination"
    staged_directory.mkdir()
    destination_directory.mkdir()
    staged_path = staged_directory / "candidate.db"
    target_path = destination_directory / "candidate.db"
    staged_path.write_bytes(b"built database")

    def create_target_after_check(_directory_handle: int, name: str) -> None:
        assert name == target_path.name
        target_path.write_bytes(b"concurrent writer")

    monkeypatch.setattr(
        retrieval_engine,
        "_windows_reject_unsafe_database_replacement_at",
        create_target_after_check,
    )
    with pytest.raises(OSError, match="Pinned Windows index replacement failed"):
        retrieval_engine._replace_staged_index(
            staged_path,
            target_path,
            staged_directory_identity=retrieval_engine._windows_native_path_identity(
                staged_directory, directory=True
            ),
            staged_file_identity=retrieval_engine._windows_native_path_identity(staged_path),
            destination_directory_identity=retrieval_engine._windows_native_path_identity(
                destination_directory, directory=True
            ),
        )

    assert target_path.read_bytes() == b"concurrent writer"
    assert staged_path.read_bytes() == b"built database"


@pytest.mark.skipif(os.name != "nt", reason="Windows handle-relative stage open check")
def test_windows_publication_opens_staged_entry_relative_to_pinned_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ctypes

    monkeypatch.setattr(retrieval_engine, "REPO_ROOT", tmp_path / "repo")
    staged_directory = tmp_path / "staged"
    moved_staged_directory = tmp_path / "staged-original"
    destination_directory = tmp_path / "destination"
    staged_directory.mkdir()
    destination_directory.mkdir()
    staged_path = staged_directory / "candidate.db"
    target_path = destination_directory / "candidate.db"
    attacker_file = tmp_path / "attacker.db"
    staged_path.write_bytes(b"original staged database")
    attacker_file.write_bytes(b"attacker database")
    expected_stage_directory = retrieval_engine._windows_native_path_identity(
        staged_directory, directory=True
    )
    expected_staged_file = retrieval_engine._windows_native_path_identity(staged_path)
    expected_destination_directory = retrieval_engine._windows_native_path_identity(
        destination_directory, directory=True
    )
    real_win_dll = ctypes.WinDLL
    swapped = False

    class _FunctionProxy:
        def __init__(self, function: object) -> None:
            self._function = function

        @property
        def argtypes(self) -> object:
            return self._function.argtypes  # type: ignore[attr-defined]

        @argtypes.setter
        def argtypes(self, value: object) -> None:
            self._function.argtypes = value  # type: ignore[attr-defined]

        @property
        def restype(self) -> object:
            return self._function.restype  # type: ignore[attr-defined]

        @restype.setter
        def restype(self, value: object) -> None:
            self._function.restype = value  # type: ignore[attr-defined]

        def __call__(self, *args: object) -> int:
            nonlocal swapped
            if not swapped:
                swapped = True
                staged_directory.rename(moved_staged_directory)
                staged_directory.mkdir()
                staged_path.write_bytes(attacker_file.read_bytes())
            return self._function(*args)  # type: ignore[operator]

    class _NtdllProxy:
        def __init__(self, dll: object) -> None:
            self._dll = dll
            self.NtCreateFile = _FunctionProxy(dll.NtCreateFile)  # type: ignore[attr-defined]

        def __getattr__(self, name: str) -> object:
            return getattr(self._dll, name)

    def proxy_ntdll(name: str, *args: object, **kwargs: object) -> object:
        dll = real_win_dll(name, *args, **kwargs)
        return _NtdllProxy(dll) if name == "ntdll" else dll

    monkeypatch.setattr(ctypes, "WinDLL", proxy_ntdll)
    try:
        retrieval_engine._replace_staged_index(
            staged_path,
            target_path,
            staged_directory_identity=expected_stage_directory,
            staged_file_identity=expected_staged_file,
            destination_directory_identity=expected_destination_directory,
        )

        assert swapped
        assert target_path.read_bytes() == b"original staged database"
        assert staged_path.read_bytes() == b"attacker database"
    finally:
        shutil.rmtree(staged_directory, ignore_errors=True)
        shutil.rmtree(moved_staged_directory, ignore_errors=True)


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> TestClient:
    """Build an isolated SQLite index in a temp dir so data/lcc_search.db is never mutated."""
    tmp_db = tmp_path_factory.mktemp("lcc_api_test") / "lcc_search.test.db"
    build_index(
        parsed_dir=REPO_ROOT / "parsed",
        lpas_csv=REPO_ROOT / "config" / "london_lpas.csv",
        hotspots_json=REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json",
        db_path=tmp_db,
        raw_dir=REPO_ROOT / "raw",
    )
    orig_db_path = api_main.DB_PATH
    api_main.DB_PATH = tmp_db
    try:
        yield TestClient(api_main.app)
    finally:
        api_main.DB_PATH = orig_db_path


@pytest.fixture
def map_client(tmp_path: Path, verified_source_builder) -> TestClient:
    """Use a stable, cited geocoded sample pot to exercise the public map output."""
    parsed_dir = tmp_path / "parsed"
    parsed_dir.mkdir()
    record = json.loads((REPO_ROOT / "sample_data" / "parsed" / "E09000001.json").read_text(encoding="utf-8"))
    verified_source_builder["attach"](record)
    (parsed_dir / "E09000001.json").write_text(json.dumps(record), encoding="utf-8")
    tmp_db = tmp_path / "map.db"
    build_index(
        parsed_dir,
        REPO_ROOT / "config" / "london_lpas.csv",
        REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json",
        tmp_db,
        raw_dir=verified_source_builder["raw_dir"],
    )
    orig_db_path = api_main.DB_PATH
    api_main.DB_PATH = tmp_db
    try:
        yield TestClient(api_main.app)
    finally:
        api_main.DB_PATH = orig_db_path


@pytest.fixture
def status_client(tmp_path: Path, verified_source_builder) -> TestClient:
    """Exercise status-specific drafts with synthetic pots, independent of live quarantine."""
    record = json.loads((REPO_ROOT / "sample_data" / "parsed" / "E09000001.json").read_text(encoding="utf-8"))
    template = record["transport_and_active_travel_pots"][0]
    pots = []
    for status, label in (
        ("spent_in_year", "Example spent project"),
        ("secured_not_received", "Example secured project"),
    ):
        pot = copy.deepcopy(template)
        pot.update(status=status, site_address=label, description=label)
        pot["citation"]["verbatim_row_label"] = label
        pots.append(pot)
    record["transport_and_active_travel_pots"] = pots
    verified_source_builder["attach"](record)
    parsed_dir = tmp_path / "parsed"
    parsed_dir.mkdir()
    (parsed_dir / "E09000001.json").write_text(json.dumps(record), encoding="utf-8")
    tmp_db = tmp_path / "status.db"
    build_index(
        parsed_dir, REPO_ROOT / "config" / "london_lpas.csv",
        REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json", tmp_db,
        raw_dir=verified_source_builder["raw_dir"],
    )
    orig_db_path = api_main.DB_PATH
    api_main.DB_PATH = tmp_db
    try:
        yield TestClient(api_main.app)
    finally:
        api_main.DB_PATH = orig_db_path



def test_standalone_ui_and_security_headers(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "London IFS Tracker" in resp.text
    assert "<code>londonifs.org.uk</code>" in resp.text
    assert "Reg 121A" in resp.text
    assert 'href="https://www.met.police.uk/"' in resp.text
    assert "Not an incident-reporting tool" in resp.text
    next_page = (Path(__file__).resolve().parent.parent / "web" / "src" / "app" / "page.tsx").read_text(encoding="utf-8")
    for marker in (
        "London IFS Tracker",
        "londonifs.org.uk",
        "Reg 121A",
        'href="https://www.met.police.uk/"',
        "Not an incident-reporting tool",
    ):
        assert marker in next_page
    assert "/favicon.ico" in resp.text
    assert "h.quarantined_lpas" in resp.text
    assert "run.run_at_utc" in resp.text
    assert "run.parsed_source" in resp.text
    assert "diff.new_pots_count" in resp.text
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
    assert resp.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
    assert resp.headers.get("permissions-policy") is not None


def test_legacy_transition_is_not_labeled_as_quarantined() -> None:
    root = Path(__file__).resolve().parent.parent
    standalone = (root / "web" / "standalone.html").read_text(encoding="utf-8")
    next_page = (root / "web" / "src" / "app" / "page.tsx").read_text(encoding="utf-8")
    assert 'b.compliance_status !== "legacy_transition" && Boolean(' in standalone
    assert 'borough.compliance_status !== "legacy_transition" &&' in next_page
    assert 'if (b.compliance_status === "legacy_transition") {' in standalone
    assert 'const needsHumanReview = (b) => Boolean(b.needs_human_review);' in standalone
    assert 'const flagNote = isQuarantined(b) && Array.isArray(b.reconciliation_flags)' in standalone
    assert 'const caveat = isQuarantined(b)' in standalone
    assert 'isQuarantined(activeBoroughMeta) ? (' in next_page
    assert 'needsHumanReview(activeBoroughMeta)' in next_page


def test_favicon(client: TestClient) -> None:
    resp = client.get("/favicon.ico")
    assert resp.status_code == 200
    assert "image/svg+xml" in resp.headers.get("content-type", "")
    assert resp.headers.get("cache-control") == "public, max-age=86400"


def test_health(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "public, max-age=60"
    data = resp.json()
    assert data["status"] == "ok"
    assert data["pots_indexed"] > 0
    assert data["skipped_mcil"] == 0
    assert "quarantined_lpas" in data
    assert data["quarantined_lpas"] >= 2


def test_unknown_publication_date_counts_as_published_and_can_be_quarantined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed = tmp_path / "parsed"
    parsed.mkdir()
    record = json.loads((REPO_ROOT / "parsed" / "E09000033.json").read_text(encoding="utf-8"))
    record["compliance_status"] = "published_date_unknown"
    record["publication_date"] = None
    main_ifs = next(dict(doc) for doc in record["source_documents"] if doc.get("doc_role") == "main_ifs")
    main_ifs["reporting_year"] = "2025/26"
    record["source_documents"] = [main_ifs]
    record["reconciliation_checks"]["needs_human_review"] = True
    record["reconciliation_checks"]["flags"] = ["Source requires reconciliation"]
    (parsed / "E09000033.json").write_text(json.dumps(record), encoding="utf-8")
    db = tmp_path / "test.db"
    build_index(parsed, REPO_ROOT / "config" / "london_lpas.csv", REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json", db)
    monkeypatch.setattr(api_main, "DB_PATH", db)
    test_client = TestClient(api_main.app)

    health = test_client.get("/api/health").json()
    assert health["published_lpas"] == 1
    assert health["lpa_compliance_breakdown"]["published_date_unknown"] == 1
    boroughs = test_client.get("/api/boroughs").json()["boroughs"]
    westminster = next(b for b in boroughs if b["lpa_code"] == "E09000033")
    assert westminster["compliance_status"] == "published_date_unknown"
    assert westminster["quarantined"] is True
    result = test_client.post("/api/search", json={"query": "cycling", "borough": "Westminster"}).json()
    assert result["quarantined"] is True
    assert result["abstained"] is True
    assert result["results"] == []


@pytest.mark.parametrize(
    ("status", "publication_date"),
    [
        ("published_on_time", "2026-12-15"),
        ("published_late", "2027-01-01"),
        ("published_date_unknown", None),
    ],
)
def test_index_rejects_published_status_without_a_main_source(
    tmp_path: Path, status: str, publication_date: str | None
) -> None:
    parsed = tmp_path / "parsed"
    parsed.mkdir()
    record = json.loads((REPO_ROOT / "parsed" / "E09000033.json").read_text(encoding="utf-8"))
    record["compliance_status"] = status
    record["publication_date"] = publication_date
    record["source_documents"] = []
    (parsed / "E09000033.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="requires a 2025/26 main IFS matching the council source manifest"):
        build_index(parsed, REPO_ROOT / "config" / "london_lpas.csv", REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json", tmp_path / "test.db")


@pytest.mark.parametrize(
    ("field", "value"),
    [("url", "https://example.gov.uk/ifs.pdf"),
     ("url", "https://westminster.gov.uk.example.org/ifs.pdf"),
     ("url", "https://www.westminster.gov.uk\\@example.org/ifs.pdf"),
     ("url", "https://user@www.westminster.gov.uk/ifs.pdf"),
     ("url", "https://www.westminster.gov.uk:bad/ifs.pdf"),
     ("sha256", ""), ("sha256", "g" * 64), ("local_path", ""),
     ("local_path", "raw/borough/../../outside.pdf"),
     ("local_path", "raw/E09000009/ifs.pdf"),
     ("local_path", "raw/E09000033/invalid\u0000.pdf")],
)
def test_index_rejects_untrusted_or_incomplete_unknown_date_source(tmp_path: Path, field: str, value: str) -> None:
    parsed = tmp_path / "parsed"
    parsed.mkdir()
    record = json.loads((REPO_ROOT / "parsed" / "E09000033.json").read_text(encoding="utf-8"))
    record["compliance_status"] = "published_date_unknown"
    record["publication_date"] = None
    doc = next(dict(source) for source in record["source_documents"] if source.get("doc_role") == "main_ifs")
    doc["reporting_year"] = "2025/26"
    doc[field] = value
    record["source_documents"] = [doc]
    (parsed / "E09000033.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="requires a 2025/26 main IFS matching the council source manifest"):
        build_index(parsed, REPO_ROOT / "config" / "london_lpas.csv", REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json", tmp_path / "test.db")


def test_boroughs_scorecard_and_reconciliation_flags(client: TestClient) -> None:
    resp = client.get("/api/boroughs")
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "public, max-age=60"
    data = resp.json()
    assert data["count"] == 35
    assert len(data["boroughs"]) == 35

    by_code = {b["lpa_code"]: b for b in data["boroughs"]}
    for b in data["boroughs"]:
        assert isinstance(b.get("reconciliation_flags"), list)
        assert isinstance(b.get("quarantined"), bool)

    # Fully quarantined LPAs (pot-level caveats) remain completely excluded
    for q_code in ("E09000011", "E09000013"):
        qb = by_code[q_code]
        assert qb["quarantined"] is True
        assert qb["needs_human_review"] == 1
        assert len(qb["reconciliation_flags"]) >= 1
        assert "Quarantined" in qb.get("quarantine_caveat", "")
        assert qb["indexed_unspent_transport_gbp"] == 0.0

    # Headline-quarantined LPAs expose verified transport pots while withholding headlines
    for hq_code in ("E09000008", "MDC-OPDC"):
        hqb = by_code[hq_code]
        assert hqb["quarantined"] is False
        assert hqb["headline_quarantined"] is True
        assert hqb["pots_verified_for_search"] is True
        assert hqb["unspent_borough_cil_gbp"] is None
        assert hqb["retained_s106_gbp"] is None
        assert len(hqb["reconciliation_flags"]) >= 1


def test_coverage_register_and_quarantined_search_exclusion(client: TestClient) -> None:
    coverage = client.get("/api/boroughs").json()
    rows = {row["lpa_code"]: row for row in coverage["boroughs"]}
    assert len(rows) == 35
    quarantined_codes = {code for code, row in rows.items() if row["needs_human_review"]}
    assert {"E09000011", "E09000013", "E09000008", "MDC-OPDC"}.issubset(quarantined_codes)
    assert all(rows[code]["indexed_transport_pots"] == 0 for code in ("E09000011", "E09000013"))
    assert sum(row["indexed_transport_pots"] for row in rows.values()) == client.get("/api/health").json()["pots_indexed"]
    for code in ("E09000011", "E09000013"):
        search = client.post(
            "/api/search",
            json={"query": "cycling transport", "borough": rows[code]["lpa_name"]},
        ).json()
        assert search["lpa_code"] == code
        assert search["results"] == []


def test_map_endpoint(map_client: TestClient) -> None:
    resp = map_client.get("/api/map")
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "public, max-age=60"
    data = resp.json()
    assert data["counts"]["hotspots"] == 10
    assert data["counts"]["geocoded_pots"] == 1
    for pot in data["pots"]:
        assert pot["status"] != "unverified"
        assert pot["lpa_code"] not in {"E09000002", "E09000004", "E09000008", "E09000013", "E09000021", "E09000028", "MDC-OPDC"}
        cit = pot["citation"]
        assert cit["source_url"]
        assert cit["page_number"] not in (None, "")
        assert cit["verbatim_row_label"]


def test_live_map_excludes_quarantined_records(client: TestClient) -> None:
    data = client.get("/api/map").json()
    assert data["counts"]["records"] > 0
    assert data["counts"]["geocoded_pots"] > 0
    with sqlite3.connect(api_main.DB_PATH) as connection:
        quarantined = {
            row[0]
            for row in connection.execute(
                "SELECT lpa_code FROM lpas WHERE needs_human_review = 1 AND COALESCE(pots_verified_for_search, 0) = 0"
            )
        }
    for collection in (data["records"], data["pots"]):
        assert all(record["lpa_code"] not in quarantined for record in collection)
        assert all(record["status"] not in ("unverified", "allocation_reported") for record in collection)


def test_search_southwark_and_councillor_draft(client: TestClient) -> None:
    sw = client.post(
        "/api/search",
        json={"query": "Mandela Way cycle infrastructure Old Kent Road S106", "borough": "Southwark"},
    )
    assert sw.status_code == 200
    qdata = sw.json()
    assert qdata["abstained"] is False
    assert qdata["headline_quarantined"] is True
    assert len(qdata["results"]) > 0
    assert qdata["results"][0]["pot_id"] == "E09000028-POT-001"

    resp = client.post(
        "/api/search",
        json={"query": "School Streets part RCES allocated unspent",
              "borough": "Richmond upon Thames", "status": "allocated_unspent"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["abstained"] is False
    assert data["lpa_code"] == "E09000027"
    assert data["results"]
    assert data["results"][0]["pot_id"] == "E09000027-POT-001"
    assert all(result["status"] == "allocated_unspent" for result in data["results"])
    assert data["results"][0]["citation"]["verbatim_row_label"] == "School Streets (part RCES)"
    cit = data["results"][0]["citation"]
    assert cit["source_url"] and cit["page_number"] not in (None, "") and cit["verbatim_row_label"]
    draft = data.get("councillor_question_draft", "")
    assert draft and "at None" not in draft
    assert "When is delivery planned" in draft


def test_southwark_positive_retrieval_when_unquarantined_and_renumbered_ids(tmp_path: Path) -> None:
    """Run the full gated retrieval evaluator on a full 35-LPA corpus with only Southwark's quarantine overridden."""
    parsed_copy = tmp_path / "parsed"
    shutil.copytree(REPO_ROOT / "parsed", parsed_copy)
    sw = json.loads((parsed_copy / "E09000028.json").read_text(encoding="utf-8"))
    sw["reconciliation_checks"]["needs_human_review"] = False
    (parsed_copy / "E09000028.json").write_text(json.dumps(sw), encoding="utf-8")

    db_path = tmp_path / "full_corpus_southwark_unquarantined.db"
    build_index(
        parsed_dir=parsed_copy,
        lpas_csv=REPO_ROOT / "config" / "london_lpas.csv",
        hotspots_json=REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json",
        db_path=db_path,
        raw_dir=REPO_ROOT / "raw",
    )

    # Directly verify all indexed Southwark rows without ranking or filters
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT pot_id, amount_gbp, verbatim_row_label FROM pots WHERE lpa_code = 'E09000028' ORDER BY pot_id"
        ).fetchall()
    assert len(rows) == 8
    by_id = {pot_id: (amt, lbl) for pot_id, amt, lbl in rows}
    assert by_id["E09000028-POT-001"][0] == 249900.0
    assert by_id["E09000028-POT-008"][0] == 3485116.4
    assert all("CIL Highways 2024-25" not in lbl for _, _, lbl in rows)
    assert all("TfL Transport S106" not in lbl for _, _, lbl in rows)

    # Run the full gated evaluator on L01 + L02 (preserving positive retrieval, citation & isolation gates)
    golden_path = tmp_path / "southwark_positive_golden.json"
    golden_path.write_text(
        json.dumps(
            {
                "version": "southwark-unquarantined-fixture",
                "cases": [
                    {
                        "id": "L01_southwark_mandela_way_cycle",
                        "query": "Mandela Way cycle infrastructure Old Kent Road S106",
                        "borough": "Southwark",
                        "expected_lpa_code": "E09000028",
                        "expected_pot_ids": ["E09000028-POT-001"],
                    },
                    {
                        "id": "L02_southwark_ncil_tranche4",
                        "query": "Fourth Tranche Neighbourhood CIL allocations unspent",
                        "borough": "Southwark",
                        "funding_stream": "Neighbourhood_CIL",
                        "status": "allocated_unspent",
                        "expected_lpa_code": "E09000028",
                        "expected_pot_ids": ["E09000028-POT-008"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    report = evaluate_retrieval(db_path=db_path, golden_path=golden_path, raw_dir=REPO_ROOT / "raw")
    assert report["all_gates_passed"] is True
    assert report["metrics"]["borough_isolation_precision"] == 1.0
    assert report["metrics"]["citation_completeness"] == 1.0
    assert report["metrics"]["mayoral_cil_contamination"] == 0.0
    assert report["metrics"]["recall_at_5"] == 1.0
    assert report["metrics"]["mrr"] == 1.0


def test_search_abstention_missing_lpas(client: TestClient) -> None:
    for borough in ("Ealing", "Camden"):
        resp = client.post(
            "/api/search",
            json={"query": f"unspent cycling S106 and CIL in {borough}", "borough": borough},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["abstained"] is True
        assert data["results"] == []


def test_adversarial_borough_isolation_opdc_lldc_and_unknown(client: TestClient) -> None:
    """#36 / #138: MDC acronyms and invalid borough filters must NEVER leak cross-borough pots."""
    opdc = client.post("/api/search", json={"query": "cycling S106", "borough": "OPDC"}).json()
    assert opdc["lpa_code"] == "MDC-OPDC"
    assert opdc["abstained"] is False
    assert opdc["headline_quarantined"] is True
    assert len(opdc["results"]) > 0
    assert all(r["lpa_code"] == "MDC-OPDC" for r in opdc["results"])

    lldc = client.post("/api/search", json={"query": "cycling S106", "borough": "LLDC"}).json()
    assert lldc["lpa_code"] == "MDC-LLDC"
    assert lldc["compliance_status"] == "legacy_transition"
    assert lldc["quarantined"] is True
    assert lldc["abstained"] is True
    assert "legacy transition" in lldc["message"]
    assert lldc["results"] == []

    city = client.post("/api/search", json={"query": "New Bridge Street cycling", "borough": "city"}).json()
    assert city["lpa_code"] == "E09000001"
    assert all(r["lpa_code"] == "E09000001" for r in city["results"])

    rbg = client.post("/api/search", json={"query": "Greenwich Neighbourhood Growth Fund", "borough": "RBG"}).json()
    assert rbg["lpa_code"] == "E09000011"
    assert all(r["lpa_code"] == "E09000011" for r in rbg["results"])

    unknown = client.post("/api/search", json={"query": "cycling S106", "borough": "NonExistentBorough"}).json()
    assert unknown["borough_unresolved"] is True
    assert unknown["lpa_code"] is None
    assert unknown["results"] == []


def test_quarantine_abstention_croydon_opdc_and_city(client: TestClient) -> None:
    """Fully quarantined LPAs abstain; headline-quarantined LPAs serve verified pots with caveats."""
    for borough, expected_code in (
        ("Greenwich", "E09000011"), ("Hammersmith and Fulham", "E09000013")
    ):
        resp = client.post("/api/search", json={"query": "unspent S106 transport", "borough": borough})
        assert resp.status_code == 200
        body = resp.json()
        assert body["lpa_code"] == expected_code
        assert body["abstained"] is True
        assert body["quarantined"] is True
        assert body["results"] == []
        assert len(body.get("reconciliation_flags") or []) >= 1
        assert "quarantined" in body["message"].lower()

    for borough, expected_code, query in (
        ("Croydon", "E09000008", "unspent S106 transport"),
        ("MDC-OPDC", "MDC-OPDC", "cycling S106"),
        ("City of London", "E09000001", "unspent S106 transport"),
    ):
        resp = client.post("/api/search", json={"query": query, "borough": borough})
        assert resp.status_code == 200
        body = resp.json()
        assert body["lpa_code"] == expected_code
        assert body["abstained"] is False
        assert not body.get("quarantined")
        assert body["headline_quarantined"] is True
        assert len(body.get("reconciliation_flags") or []) >= 1

def test_ambiguous_borough_filter_fails_closed(client: TestClient) -> None:
    resp = client.post("/api/search", json={"query": "cycling S106", "borough": "ham"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["borough_unresolved"] is True
    assert body["results"] == []


def test_unverified_pots_are_hidden_by_default_and_labeled_when_requested(client: TestClient) -> None:
    default = client.post(
        "/api/search",
        json={"query": "Transport Greenwich Peninsula", "borough": "Greenwich"},
    ).json()
    assert all(result["status"] != "unverified" for result in default["results"])
    assert all(result["pot_id"] != "E09000011-POT-003" for result in default["results"])

    gngf_default = client.post(
        "/api/search",
        json={"query": "Greenwich Neighbourhood Growth Fund", "borough": "Greenwich"},
    ).json()
    assert all(result["pot_id"] != "E09000011-POT-002" for result in gngf_default["results"])

    waltham_forest = client.post(
        "/api/search",
        json={
            "query": "Leyton Blackhorse walking and cycling S106 allocation",
            "borough": "Waltham Forest",
        },
    ).json()
    assert all(result["pot_id"] != "E09000031-POT-011" for result in waltham_forest["results"])

    richmond_default = client.post(
        "/api/search",
        json={"query": "Richmond Town Centre Improvements NCIL", "borough": "Richmond upon Thames"},
    ).json()
    assert all(result["pot_id"] != "E09000027-POT-004" for result in richmond_default["results"])

    explicit = client.post(
        "/api/search",
        json={
            "query": "Richmond Town Centre Improvements NCIL",
            "borough": "Richmond upon Thames",
            "status": "unverified",
        },
    ).json()
    assert any(result["pot_id"] == "E09000027-POT-004" for result in explicit["results"])
    assert all(result.get("data_quality_caveat") for result in explicit["results"])

    unscoped = client.post("/api/search", json={"query": "unspent cycling S106"}).json()
    assert not any(result["lpa_code"] in {"E09000011", "E09000013"} for result in unscoped["results"])


def test_unverified_review_queue_on_synthetic_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: TestClient
) -> None:
    record = json.loads((REPO_ROOT / "parsed" / "E09000011.json").read_text(encoding="utf-8"))
    record["reconciliation_checks"]["needs_human_review"] = False
    record["transport_and_active_travel_pots"] = [
        pot for pot in record["transport_and_active_travel_pots"] if pot["status"] == "unverified"
    ]
    parsed = tmp_path / "parsed"
    parsed.mkdir()
    (parsed / "E09000011.json").write_text(json.dumps(record), encoding="utf-8")
    db_path = tmp_path / "synthetic.db"
    build_index(parsed, REPO_ROOT / "config" / "london_lpas.csv",
                REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json", db_path)
    monkeypatch.setattr(api_main, "DB_PATH", db_path)
    default = TestClient(api_main.app).post(
        "/api/search",
        json={"query": "Greenwich Neighbourhood Growth Fund", "borough": "Greenwich"},
    ).json()
    assert all(result["pot_id"] != "E09000011-POT-002" for result in default["results"])
    explicit = TestClient(api_main.app).post(
        "/api/search",
        json={"query": "Greenwich Neighbourhood Growth Fund", "borough": "Greenwich", "status": "unverified"},
    ).json()
    assert explicit["results"]
    assert any(result["pot_id"] == "E09000011-POT-002" for result in explicit["results"])
    assert all(result.get("data_quality_caveat") for result in explicit["results"])

    inferred_default = client.post(
        "/api/search",
        json={
            "query": "Greenwich S106 transport contribution from Former Connaught Morris Walk and Maryon Road Grove Estates received"
        },
    ).json()
    assert inferred_default["lpa_code"] == "E09000011"
    assert all(result["pot_id"] != "E09000011-POT-004" for result in inferred_default["results"])
    inferred_review_queue = client.post(
        "/api/search",
        json={
            "query": "Greenwich S106 transport contribution from Former Connaught Morris Walk and Maryon Road Grove Estates received",
            "status": "unverified",
        },
    ).json()
    assert inferred_review_queue["lpa_code"] == "E09000011"
    assert any(result["pot_id"] == "E09000011-POT-004" for result in inferred_review_queue["results"])


def test_opdc_s106_cross_authority_totals_are_withheld(client: TestClient) -> None:
    """Source custody splits stay machine-readable while mixed totals stay out of numeric fields."""
    source = json.loads((REPO_ROOT / "parsed" / "MDC-OPDC.json").read_text(encoding="utf-8"))
    fields = {
        "para_3a_secured_in_year": (5_238_547.12, 5_225_707.12, 12_840.00, "Table 3.1: S106 Summary (reporting year 2025/26)", "Secured in 2025/26"),
        "para_3b_received_in_year": (13_431_619.20, 10_997_949.63, 2_433_669.57, "Table 3.1: S106 Summary (reporting year 2025/26)", "Received in 2025/26"),
        "para_3c_prior_received_unallocated": (19_835_782.59, 12_741_132.15, 7_094_650.44, "Table 3.2: S106 Summary (prior to reporting year 2025/26)", "Received prior to 2025/26, remaining unallocated"),
        "para_3e_allocated_not_spent": (2_053_063.55, 682_902.44, 1_370_161.11, "Table 3.1: S106 Summary (reporting year 2025/26)", "Allocated (Unspent) in 2025/26"),
        "para_3f_spent_in_year": (8_675_561.06, 7_644_692.82, 1_030_868.24, "Table 3.1: S106 Summary (reporting year 2025/26)", "Spent in 2025/26"),
        "para_3i_total_retained_end_of_year": (39_554_293.58, 26_208_441.34, 13_345_852.24, "Table 3.1: S106 Summary (reporting year 2025/26)", "Retained at the end of 2025/26"),
    }
    source_url = source["source_documents"][0]["url"]
    for field, (reported, opdc_held, host_held, table_ref, row_label) in fields.items():
        money = source["s106_schedule_2_para_3"][field]
        scope = json.loads(money["derivation_note"])
        assert money["amount_gbp"] is None
        assert money["reporting_basis"] == "not_reported"
        assert scope["geographic_scope"] == "OPDC_area"
        assert scope["additive_across_authorities"] is False
        assert scope["reported_total_gbp"] == reported
        split = scope["source_breakdown"]
        assert [row["amount_gbp"] for row in split] == [opdc_held, host_held]
        total_citation = scope["reported_total_citation"]
        assert total_citation["table_ref"] == table_ref + " — column: Total S106 funds"
        assert total_citation["verbatim_row_label"] == row_label
        assert split[0]["holder_column"] == "S106 funds received by OPDC"
        assert split[1]["holder_column"] == "S106 funds held by host borough under delegated authority"
        assert round(sum(row["amount_gbp"] for row in split), 2) == reported
        for row, holder in zip(split, ("S106 funds received by OPDC", "S106 funds held by host borough under delegated authority"), strict=True):
            citation = row["citation"]
            assert citation["source_url"] == source_url
            assert citation["page_number"] == 15
            assert citation["table_ref"] == table_ref + " — column: " + holder
            assert citation["verbatim_row_label"] == row_label

    boroughs = client.get("/api/boroughs").json()["boroughs"]
    opdc = next(b for b in boroughs if b["lpa_code"] == "MDC-OPDC")
    assert opdc["indexed_unspent_transport_gbp"] == 0.0


def test_opdc_parenthesized_strategic_cil_amount_is_retained() -> None:
    source = json.loads((REPO_ROOT / "parsed" / "MDC-OPDC.json").read_text(encoding="utf-8"))
    amount = source["cil_schedule_2_para_1"]["para_1l_i_retained_in_year_strategic"]
    assert amount["amount_gbp"] == 49_202.78
    assert amount["reporting_basis"] == "in_year"
    assert amount["citation"]["page_number"] == 7
    assert "£49,202.78" in amount["citation"]["verbatim_row_label"]


def test_opdc_boundary_locations_do_not_claim_confirmed_overlap() -> None:
    source = json.loads((REPO_ROOT / "parsed" / "MDC-OPDC.json").read_text(encoding="utf-8"))
    boundary = [
        pot for pot in source["transport_and_active_travel_pots"]
        if pot.get("description", "").startswith("[OPDC boundary overlap unverified; no duplicate confirmed]")
    ]
    assert len(boundary) == 19
    assert all(pot.get("ward") is None for pot in boundary)
    assert all("do not double-count" not in pot["description"] for pot in boundary)
    assert all("exclude from E" not in pot["description"] for pot in boundary)
    assert any(flag.startswith("OPDC_BOUNDARY_ATTRIBUTION_UNVERIFIED:") for flag in source["reconciliation_checks"]["flags"])

def test_opdc_disputed_period_balances_remain_withheld(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = json.loads((REPO_ROOT / "parsed" / "MDC-OPDC.json").read_text(encoding="utf-8"))
    assert source["reconciliation_checks"]["needs_human_review"] is True
    disputed = {"SSP 2530", "SSP 2514", "SSP 2510"}
    assert not any(
        pot.get("planning_ref") in disputed and pot.get("status") != "spent_in_year"
        for pot in source["transport_and_active_travel_pots"]
    )
    spent = next(
        pot for pot in source["transport_and_active_travel_pots"]
        if pot.get("planning_ref") == "SSP 2514" and pot.get("status") == "spent_in_year"
    )
    assert spent["amount_gbp"] == 88_022.95
    assert spent["citation"]["page_number"] == 33
    assert spent["citation"]["verbatim_row_label"] == "SSP 2514 North Acton Gyratory Stage 2"

    source["reconciliation_checks"]["needs_human_review"] = False
    parsed_dir = tmp_path / "parsed"
    parsed_dir.mkdir()
    (parsed_dir / "MDC-OPDC.json").write_text(json.dumps(source), encoding="utf-8")
    db_path = tmp_path / "opdc_unquarantined.db"
    build_index(parsed_dir, REPO_ROOT / "config" / "london_lpas.csv",
                REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json", db_path,
                raw_dir=REPO_ROOT / "raw")
    monkeypatch.setattr(api_main, "DB_PATH", db_path)
    with TestClient(api_main.app) as client:
        boroughs = client.get("/api/boroughs").json()["boroughs"]
        opdc = next(b for b in boroughs if b["lpa_code"] == "MDC-OPDC")
        assert opdc["quarantined"] is False
        result = client.post(
            "/api/search",
            json={"query": "SSP 2510 SSP 2514 SSP 2530", "borough": "OPDC", "status": "unverified", "top_k": 25},
        ).json()
        assert not any(item.get("planning_ref") in disputed for item in result["results"])

def test_councillor_question_draft_spent_secured_and_distance_rounding(status_client: TestClient) -> None:
    """#82 / #140: Spent/secured pots must not ask Cabinet to allocate; distances round consistently."""
    spent = status_client.post(
        "/api/search",
        json={"query": "Example spent project", "borough": "City of London", "status": "spent_in_year"},
    ).json()
    assert len(spent["results"]) >= 1
    assert all(r["status"] == "spent_in_year" for r in spent["results"])
    spent_draft = spent["councillor_question_draft"]
    assert "commit to allocating these funds" not in spent_draft
    assert "was reported as spent." in spent_draft

    secured = status_client.post(
        "/api/search",
        json={"query": "Example secured project", "borough": "City of London", "status": "secured_not_received"},
    ).json()
    assert len(secured["results"]) >= 1
    secured_draft = secured["councillor_question_draft"]
    assert "commit to allocating these funds" not in secured_draft
    assert "not yet received" in secured_draft

    # Verify preference for unspent hit over higher-ranked spent hit + 306.6m -> 307m rounding
    mixed_hits = [
        {
            "lpa_name": "Wandsworth",
            "funding_stream": "Borough_CIL",
            "status": "spent_in_year",
            "amount_gbp": 999999.0,
            "site_address": "Burntwood Lane",
            "ward": None,
            "clawback_expiry_date": None,
            "nearest_hotspot": None,
            "citation": {"source_url": "https://example.test/source", "page_number": "9", "verbatim_row_label": "Burntwood Lane Corridor"},
        },
        {
            "lpa_name": "Wandsworth",
            "funding_stream": "Borough_CIL",
            "status": "allocated_unspent",
            "amount_gbp": 43000.0,
            "site_address": "Totterdown Street, Tooting",
            "ward": "Tooting Broadway",
            "clawback_expiry_date": None,
            "nearest_hotspot": {"id": "HS-04", "name": "Upper Tooting Rd / Ansell Rd", "distance_m": 306.6},
            "citation": {"source_url": "https://example.test/source", "page_number": "5", "verbatim_row_label": "Totterdown Street pedestrianisation"},
        },
    ]
    draft = api_main.build_councillor_question_draft(mixed_hits)
    assert draft is not None
    assert "Totterdown Street" in draft
    assert "When is delivery planned" in draft
    assert "commit to allocating these funds" not in draft


def test_foi_endpoint_and_404(client: TestClient) -> None:
    ok = client.get("/api/boroughs/E09000009/foi")
    assert ok.status_code == 200
    data = ok.json()
    assert data["lpa_code"] == "E09000009"
    assert "Regulation 121A" in data["foi_draft"]
    assert "Ealing" in data["foi_draft"]

    # Acronym resolution works on FOI endpoint too
    opdc_foi = client.get("/api/boroughs/OPDC/foi")
    assert opdc_foi.status_code == 200
    assert opdc_foi.json()["lpa_code"] == "MDC-OPDC"
    assert opdc_foi.json()["foi_source"] == "generic_template"

    # Tailored overdue drafts are served when compliance_status == missing_2025_26
    assert data["foi_source"] == "tailored_draft"
    assert "OPDC" in data["foi_draft"]

    camden_foi = client.get("/api/boroughs/E09000007/foi").json()
    assert camden_foi["foi_source"] == "tailored_draft"
    assert "IFS 2026 Final.pdf" in camden_foi["foi_draft"]

    newham_foi = client.get("/api/boroughs/E09000025/foi").json()
    assert newham_foi["foi_source"] == "tailored_draft"
    assert "LLDC" in newham_foi["foi_draft"]

    missing = client.get("/api/boroughs/INVALID/foi")
    assert missing.status_code == 404


def test_changes_endpoint_matches_ui_keys(client: TestClient) -> None:
    resp = client.get("/api/changes")
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "public, max-age=60"
    runs = resp.json()["runs"]
    assert isinstance(runs, list)
    if runs:
        top = runs[0]
        assert "run_at_utc" in top
        assert "parsed_source" in top
        assert "gates_passed" in top
        assert "diff" in top
        assert "new_pots_count" in top["diff"]


def test_request_engines_are_closed_on_success_and_error(client, monkeypatch):
    real_get_engine = api_main._get_engine
    created = []
    def tracked_engine():
        engine = real_get_engine()
        assert engine.conn.in_transaction
        closed = []
        real_close = engine.close
        def close():
            closed.append(True)
            real_close()
        engine.close = close
        created.append(closed)
        return engine
    monkeypatch.setattr(api_main, "_get_engine", tracked_engine)
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/boroughs").status_code == 200
    assert client.get("/api/map").status_code == 200
    assert client.post("/api/search", json={"query": "cycling", "borough": "Southwark"}).status_code == 200
    assert client.get("/api/boroughs/UNKNOWN/foi").status_code == 404
    assert len(created) == 5 and all(row == [True] for row in created)


def test_uninitialized_index_returns_503(tmp_path, monkeypatch):
    db = tmp_path / "empty.db"
    sqlite3.connect(db).close()
    monkeypatch.setattr(api_main, "DB_PATH", db)
    response = TestClient(api_main.app).get("/api/health")
    assert response.status_code == 503 and "not yet initialized" in response.json()["detail"]


@pytest.mark.parametrize("bad_metadata", [False, True])
def test_partial_index_or_bad_metadata_returns_503(tmp_path, monkeypatch, bad_metadata):
    db = tmp_path / "partial.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('idf_json', ?)", ("not-json" if bad_metadata else "{}",))
    conn.commit()
    conn.close()
    monkeypatch.setattr(api_main, "DB_PATH", db)
    response = TestClient(api_main.app).get("/api/health")
    assert response.status_code == 503


def test_index_with_non_numeric_scoring_metadata_returns_503(tmp_path, monkeypatch):
    db = tmp_path / "bad-idf.db"
    conn = sqlite3.connect(db)
    conn.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                       "CREATE TABLE lpas (lpa_code TEXT); CREATE TABLE pots (pot_id TEXT);"
                       "CREATE TABLE hotspots (id TEXT); CREATE TABLE pots_fts (value TEXT);")
    conn.execute("INSERT INTO meta VALUES ('idf_json', ?)", ('{"cycling": "invalid"}',))
    conn.commit()
    conn.close()
    monkeypatch.setattr(api_main, "DB_PATH", db)
    assert TestClient(api_main.app).get("/api/health").status_code == 503


@pytest.mark.parametrize("defect", ["missing_column", "non_fts", "unindexed_fts", "quoted_unindexed_fts", "contentless_fts", "external_content_fts", "empty_fts", "partial_fts", "stale_fts_content", "corrupt_fts_postings", "missing_idf", "null_idf", "empty_idf", "oversized_idf", "deep_idf"])
def test_named_but_invalid_index_returns_503(tmp_path, monkeypatch, defect, verified_source_builder):
    db = tmp_path / "invalid.db"
    build_index(_sample_parsed_dir(tmp_path, verified_source_builder), REPO_ROOT / "config/london_lpas.csv",
                REPO_ROOT / "config/lcc_danger_hotspots_2026.json", db, raw_dir=verified_source_builder["raw_dir"])
    conn = sqlite3.connect(db)
    try:
        if defect == "missing_column":
            conn.execute("ALTER TABLE pots DROP COLUMN description")
        elif defect == "non_fts":
            conn.execute("DROP TABLE pots_fts")
            conn.execute("CREATE TABLE pots_fts (pot_id TEXT, lpa_code TEXT, lpa_name TEXT, ward TEXT, site_address TEXT, postcode TEXT, category TEXT, funding_stream TEXT, nearest_hotspot_name TEXT, description TEXT, verbatim_row_label TEXT)")
        elif defect == "unindexed_fts":
            conn.execute("DROP TABLE pots_fts")
            conn.execute("CREATE VIRTUAL TABLE pots_fts USING fts5(pot_id UNINDEXED, lpa_code UNINDEXED, lpa_name UNINDEXED, ward, site_address, postcode, category, funding_stream, nearest_hotspot_name, description, verbatim_row_label)")
        elif defect == "quoted_unindexed_fts":
            definition = conn.execute("SELECT sql FROM sqlite_master WHERE name='pots_fts'").fetchone()[0]
            conn.execute("DROP TABLE pots_fts")
            conn.execute(definition.replace("lpa_name", '"lpa_name" UNINDEXED', 1))
        elif defect == "contentless_fts":
            definition = conn.execute("SELECT sql FROM sqlite_master WHERE name='pots_fts'").fetchone()[0]
            conn.execute("DROP TABLE pots_fts")
            conn.execute(definition[:-1] + ", content='')")
        elif defect == "external_content_fts":
            definition = conn.execute("SELECT sql FROM sqlite_master WHERE name='pots_fts'").fetchone()[0]
            conn.execute("DROP TABLE pots_fts")
            conn.execute(definition[:-1] + ", content='pots')")
        elif defect == "empty_fts":
            conn.execute("DELETE FROM pots_fts")
        elif defect == "partial_fts":
            keep = conn.execute("SELECT MIN(rowid) FROM pots_fts").fetchone()[0]
            conn.execute("DELETE FROM pots_fts WHERE rowid != ?", (keep,))
        elif defect == "stale_fts_content":
            conn.execute("UPDATE pots_fts SET description='stale' WHERE rowid=(SELECT MIN(rowid) FROM pots_fts)")
        elif defect == "corrupt_fts_postings":
            conn.execute("UPDATE pots_fts_data SET block=zeroblob(length(block)) "
                         "WHERE id=(SELECT MIN(id) FROM pots_fts_data WHERE id > 10)")
        elif defect == "missing_idf":
            conn.execute("DELETE FROM meta WHERE key='idf_json'")
        elif defect == "oversized_idf":
            conn.execute("UPDATE meta SET value=? WHERE key='idf_json'", ('{"cycling":' + "9" * 1000 + "}",))
        elif defect == "empty_idf":
            conn.execute("UPDATE meta SET value='{}' WHERE key='idf_json'")
        elif defect == "deep_idf":
            conn.execute("UPDATE meta SET value=? WHERE key='idf_json'", ("[" * 1100 + "0" + "]" * 1100,))
        else:
            conn.execute("ALTER TABLE meta RENAME TO old_meta")
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO meta SELECT key, value FROM old_meta")
            conn.execute("UPDATE meta SET value=NULL WHERE key='idf_json'")
            conn.execute("DROP TABLE old_meta")
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setattr(api_main, "DB_PATH", db)
    assert TestClient(api_main.app).get("/api/health").status_code == 503


def test_fts_posting_integrity_is_checked_when_snapshot_signature_changes(tmp_path, verified_source_builder):
    db = tmp_path / "raced-index.db"
    build_index(_sample_parsed_dir(tmp_path, verified_source_builder), REPO_ROOT / "config/london_lpas.csv",
                REPO_ROOT / "config/lcc_danger_hotspots_2026.json", db, raw_dir=verified_source_builder["raw_dir"])
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE pots_fts_data SET block=zeroblob(length(block)) "
                     "WHERE id=(SELECT MIN(id) FROM pots_fts_data WHERE id > 10)")
    engine = LCCRetrievalEngine(db, consistent_snapshot=True)
    try:
        assert not api_main._fts_rows_match_promoted_snapshot(engine, ((0, 0, 0, 0),))
    finally:
        engine.close()


def test_get_engine_closes_after_unexpected_validation_oserror(tmp_path, monkeypatch, verified_source_builder):
    db = tmp_path / "index.db"
    build_index(_sample_parsed_dir(tmp_path, verified_source_builder), REPO_ROOT / "config/london_lpas.csv",
                REPO_ROOT / "config/lcc_danger_hotspots_2026.json", db, raw_dir=verified_source_builder["raw_dir"])
    monkeypatch.setattr(api_main, "DB_PATH", db)
    real_engine = api_main.LCCRetrievalEngine
    closed: list[bool] = []

    def tracked_engine(*args, **kwargs):
        engine = real_engine(*args, **kwargs)
        real_close = engine.close

        def close():
            closed.append(True)
            real_close()

        engine.close = close
        return engine

    def fail_validation(*_args, **_kwargs):
        raise OSError("temporary validation storage is unavailable")

    monkeypatch.setattr(api_main, "LCCRetrievalEngine", tracked_engine)
    monkeypatch.setattr(api_main, "_validate_index_schema", fail_validation)

    assert TestClient(api_main.app).get("/api/health").status_code == 503
    assert closed == [True]


def test_bundled_legacy_index_without_optional_flags_remains_usable(tmp_path, monkeypatch):
    bundled = REPO_ROOT / "data/lcc_search.db"
    db = tmp_path / "bundled.db"
    shutil.copyfile(bundled, db)
    monkeypatch.setattr(api_main, "DB_PATH", db)
    client = TestClient(api_main.app)
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/map").status_code == 200


@pytest.mark.parametrize("option", ["content='pots'", '"content"=\'pots\'', "[content]='pots'"])
def test_fts_external_content_option_detection_includes_quoted_names(option):
    assert api_main._fts_has_external_content(f"CREATE VIRTUAL TABLE pots_fts USING fts5(description, {option})")


@pytest.mark.parametrize("promotion_id", [None, "first-promotion"])
def test_promoted_index_fts_validation_is_cached_per_snapshot(tmp_path, monkeypatch, promotion_id, verified_source_builder):
    db = tmp_path / "promoted.db"
    build_index(_sample_parsed_dir(tmp_path, verified_source_builder), REPO_ROOT / "config/london_lpas.csv",
                REPO_ROOT / "config/lcc_danger_hotspots_2026.json", db, raw_dir=verified_source_builder["raw_dir"])
    if promotion_id is not None:
        with sqlite3.connect(db) as conn:
            conn.execute("INSERT INTO meta (key, value) VALUES ('sync_promotion_id', ?)", (promotion_id,))
    monkeypatch.setattr(api_main, "DB_PATH", db)
    calls = 0
    original = api_main._fts_rows_match_pots

    def count_validation(engine: LCCRetrievalEngine) -> bool:
        nonlocal calls
        calls += 1
        return original(engine)

    monkeypatch.setattr(api_main, "_fts_rows_match_pots", count_validation)
    with TestClient(api_main.app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/health").status_code == 200
        calls_after_warmup = calls
        assert client.get("/api/health").status_code == 200
        assert calls == calls_after_warmup and calls_after_warmup <= 2
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE pots_fts SET description='stale content' WHERE rowid=(SELECT MIN(rowid) FROM pots_fts)")
        assert client.get("/api/health").status_code == 503
    assert calls == calls_after_warmup + 1

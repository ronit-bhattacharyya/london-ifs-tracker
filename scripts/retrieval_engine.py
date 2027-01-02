#!/usr/bin/env python3
"""
Hybrid Borough Search & Grounded Retrieval Engine for London Cycling Campaign (LCC).

Architecture:
  - Storage: Single portable SQLite database (`data/lcc_search.db`) with FTS5 full-text index.
  - Retrieval: Hybrid BM25 (SQLite FTS5) + Semantic Cosine Similarity (lightweight char/word TF-IDF
    or optional Gemini text-embedding-004 when GEMINI_API_KEY is configured), fused via
    Reciprocal Rank Fusion (RRF, k=60).
  - Hard Guardrails:
      * Strict borough isolation (`lpa_code` / `borough` SQL WHERE predicate BEFORE fusion)
      * Mayoral CIL exclusion at index ingestion time
      * Mandatory verbatim PDF citations (`source_url`, `page_number`, `verbatim_row_label`)
      * Safe abstention with FOI trigger for non-compliant (`missing_2025_26`) LPAs
      * Haversine geospatial matching to 2026 LCC Danger Hotspots
"""
from __future__ import annotations

import argparse
import calendar
import csv
import datetime as dt
import hashlib
import importlib
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    is_verified_main_ifs_source: Callable[[Any, str, str, Any, Any, Path], bool]
    load_manifest: Callable[..., dict[str, Any]]
    publication_timing_error: Callable[[Any, Any, Any], str | None]
else:
    _provenance = importlib.import_module(
        f"{__package__}.publication_provenance" if __package__ else "publication_provenance"
    )
    is_verified_main_ifs_source = _provenance.is_verified_main_ifs_source
    load_manifest = _provenance.load_manifest
    publication_timing_error = _provenance.publication_timing_error

if __package__:
    from .city_s106_exception import city_s106_exception_key
else:
    from city_s106_exception import city_s106_exception_key

REPO_ROOT = Path(__file__).resolve().parent.parent

UNSPENT_QUERY_RE = re.compile(
    r"\b(?:unspent|unallocated|(?:have\s+|has\s+|are\s+|is\s+)?not\s+(?:(?:currently|yet)\s+)?(?:(?:to\s+be|been)\s+)?spent|(?:haven't|hasn't|aren't|isn't|wasn't|weren't)\s+(?:(?:currently|yet)\s+)?(?:(?:to\s+be|been)\s+)?spent|yet\s+(?:to\s+be\s+)?spent)\b",
    re.IGNORECASE,
)
SPENT_NEGATION_QUERY_RE = re.compile(
    r"\b(?:(?:have\s+|has\s+|are\s+|is\s+|was\s+|were\s+)?not\s+(?:(?:currently|yet)\s+)?(?:(?:to\s+be|been)\s+)?spent|(?:haven't|hasn't|aren't|isn't|wasn't|weren't)\s+(?:(?:currently|yet)\s+)?(?:(?:to\s+be|been)\s+)?spent|yet\s+(?:to\s+be\s+)?spent)\b",
    re.IGNORECASE,
)
NEGATED_UNALLOCATED_QUERY_RE = re.compile(
    r"\b(?:(?:(?:is|are|was|were)\s+)?not\s+(?:(?:currently|yet)\s+)?unallocated|(?:isn't|aren't|wasn't|weren't)\s+(?:(?:currently|yet)\s+)?unallocated)\b",
    re.IGNORECASE,
)
NEGATED_UNSPENT_QUERY_RE = re.compile(
    r"\b(?:(?:(?:is|are|was|were)\s+)?not\s+(?:currently\s+|yet\s+)?unspent|(?:isn't|aren't|wasn't|weren't)\s+(?:currently\s+|yet\s+)?unspent)\b",
    re.IGNORECASE,
)
MCIL_DENYLIST = ("mayoral cil", "mcil", "mcil1", "mcil2", "crossrail", "elizabeth line cil")

BOROUGH_ALIASES: dict[str, str] = {
    "opdc": "MDC-OPDC",
    "old oak": "MDC-OPDC",
    "park royal": "MDC-OPDC",
    "lldc": "MDC-LLDC",
    "legacy": "MDC-LLDC",
    "olympic park": "MDC-LLDC",
    "rbkc": "E09000020",
    "k&c": "E09000020",
    "kensington & chelsea": "E09000020",
    "lbhf": "E09000013",
    "h&f": "E09000013",
    "hammersmith & fulham": "E09000013",
    "lbbd": "E09000002",
    "b&d": "E09000002",
    "barking & dagenham": "E09000002",
    "rbg": "E09000011",
    "royal greenwich": "E09000011",
    "city": "E09000001",
    "city of london corporation": "E09000001",
}
STOPWORDS = {
    "the", "a", "an", "in", "on", "at", "for", "of", "to", "and", "or", "is", "are",
    "with", "by", "from", "near", "around", "about", "what", "which", "show", "me",
    "find", "get", "any", "how", "much", "money", "cash", "funding", "funds", "pots",
}

SYNONYM_MAP = {
    "bike": ["cycle", "cycling", "bicycle", "active travel"],
    "bikes": ["cycle", "cycling", "bicycle", "hangar"],
    "biking": ["cycling", "cycle", "active travel"],
    "lane": ["cycleway", "corridor", "route", "segregated"],
    "lanes": ["cycleway", "corridor", "route", "segregated"],
    "hangars": ["hangar", "cycle parking", "storage"],
    "parking": ["hangar", "cycle parking", "stands"],
    "crossing": ["junction", "signal", "pedestrian", "toucan", "cyclops"],
    "junctions": ["junction", "crossing", "cyclops", "highways"],
    "expiring": ["clawback", "expiry", "deadline", "unspent"],
    "clawback": ["expiring", "expiry", "deadline", "refund"],
    "ncil": ["neighbourhood cil", "neighborhood cil", "ward"],
    "towpath": ["canal", "greenway", "waterway", "walking", "cycling"],
    "school": ["school street", "school streets", "pedestrian"],
}


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return [t for t in tokens if len(t) > 1 and t not in STOPWORDS]


def expand_query_tokens(text: str) -> list[str]:
    base = tokenize(text)
    expanded = list(base)
    for tok in base:
        if tok in SYNONYM_MAP:
            for syn in SYNONYM_MAP[tok]:
                expanded.extend(tokenize(syn))
    return expanded


def months_until(date_str: str | None, ref_date: dt.date | None = None) -> float | None:
    expiry = _expiry_date(date_str)
    if expiry is None:
        return None
    ref = ref_date or dt.date.today()
    return round((expiry - ref).days / 30.4375, 1)


def _expiry_date(value: Any) -> dt.date | None:
    """Only an actual ISO date (YYYY-MM-DD...) is evidence of a recorded deadline."""
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _deadline_state(value: Any, today: dt.date) -> str:
    expiry = _expiry_date(value)
    if expiry is None:
        return "unknown"
    return "expired" if expiry < today else "upcoming"


def _window_end(today: dt.date, months: float) -> dt.date:
    """End date for a deadline window measured from today in calendar months."""
    if not math.isfinite(months):
        return dt.date.max if months > 0 else dt.date.min
    if months < 0:
        return dt.date.min
    if months >= (9999 - today.year) * 12:
        return dt.date.max
    whole = int(months)
    month_index = today.year * 12 + today.month - 1 + whole
    year, month = divmod(month_index, 12)
    month += 1
    end = dt.date(year, month, min(today.day, calendar.monthrange(year, month)[1]))
    return end + dt.timedelta(days=(months - whole) * 30.4375)


def _deadline_coverage(records: list[dict[str, Any]], today: dt.date) -> dict[str, Any]:
    dates = [_expiry_date(row.get("clawback_expiry_date")) for row in records]
    known = sum(date is not None for date in dates)
    return {
        "eligible_records": len(records),
        "known_dates": known,
        "unknown_dates": len(records) - known,
        "expired_dates": sum(date is not None and date < today for date in dates),
        "as_of": today.isoformat(),
    }


def _is_mcil_contaminated(text: str) -> bool:
    low = text.lower()
    return any(term in low for term in MCIL_DENYLIST)


def init_db(conn: sqlite3.Connection) -> None:
    _guard_builder_connection(conn)
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        DROP TABLE IF EXISTS lpas;
        DROP TABLE IF EXISTS hotspots;
        DROP TABLE IF EXISTS pots;
        DROP TABLE IF EXISTS pots_fts;
        DROP TABLE IF EXISTS meta;

        CREATE TABLE meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE lpas (
            lpa_code TEXT PRIMARY KEY,
            lpa_name TEXT NOT NULL,
            authority_type TEXT NOT NULL,
            primary_domain TEXT,
            compliance_status TEXT NOT NULL,
            publication_date TEXT,
            unspent_borough_cil_gbp REAL,
            retained_s106_gbp REAL,
            mayoral_cil_excluded_gbp REAL,
            ncil_open_bidding_window TEXT,
            needs_human_review INTEGER NOT NULL DEFAULT 0,
            headline_needs_review INTEGER NOT NULL DEFAULT 0,
            pots_verified_for_search INTEGER NOT NULL DEFAULT 0,
            reconciliation_flags_json TEXT NOT NULL DEFAULT '[]',
            source_url TEXT
        );

        CREATE TABLE parsed_snapshot_records (
            lpa_code TEXT PRIMARY KEY,
            source_filename TEXT NOT NULL,
            sha256 TEXT NOT NULL
        );

        CREATE TABLE hotspots (
            id TEXT PRIMARY KEY,
            rank INTEGER NOT NULL,
            name TEXT NOT NULL,
            lpa_code TEXT NOT NULL,
            borough TEXT NOT NULL,
            lat REAL NOT NULL,
            lon REAL NOT NULL,
            fatal INTEGER NOT NULL,
            serious INTEGER NOT NULL,
            slight INTEGER NOT NULL,
            period TEXT NOT NULL
        );

        CREATE TABLE pots (
            pot_id TEXT PRIMARY KEY,
            lpa_code TEXT NOT NULL,
            lpa_name TEXT NOT NULL,
            funding_stream TEXT NOT NULL,
            category TEXT NOT NULL,
            status TEXT NOT NULL,
            amount_gbp REAL NOT NULL,
            planning_ref TEXT,
            site_address TEXT,
            postcode TEXT,
            ward TEXT,
            lat REAL,
            lon REAL,
            clawback_expiry_date TEXT,
            clawback_months_left REAL,
            nearest_hotspot_id TEXT,
            nearest_hotspot_name TEXT,
            nearest_hotspot_dist_m REAL,
            description TEXT NOT NULL,
            source_url TEXT NOT NULL,
            page_number TEXT NOT NULL,
            table_ref TEXT,
            verbatim_row_label TEXT NOT NULL,
            source_table_type TEXT,
            source_doc_sha256 TEXT,
            search_text TEXT NOT NULL,
            tfidf_vec_json TEXT NOT NULL
        );

        CREATE INDEX idx_pots_lpa ON pots(lpa_code);
        CREATE INDEX idx_pots_stream ON pots(funding_stream);
        CREATE INDEX idx_pots_status ON pots(status);
        CREATE INDEX idx_pots_clawback ON pots(clawback_months_left);

        CREATE VIRTUAL TABLE pots_fts USING fts5(
            pot_id UNINDEXED,
            lpa_code UNINDEXED,
            lpa_name,
            ward,
            site_address,
            postcode,
            category,
            funding_stream,
            nearest_hotspot_name,
            description,
            verbatim_row_label,
            tokenize='porter unicode61'
        );
        """
    )


def parsed_snapshot_sha256(parsed_dir: Path) -> str:
    """Hash every parsed JSON filename and byte sequence in deterministic order."""
    digest = hashlib.sha256()
    for path in sorted(parsed_dir.glob("*.json")):
        name = path.name.encode("utf-8")
        content = path.read_bytes()
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


def build_index(
    parsed_dir: Path,
    lpas_csv: Path,
    hotspots_json: Path,
    db_path: Path,
    raw_dir: Path | None = None,
) -> dict[str, Any]:
    target_path = db_path.parent.resolve() / db_path.name
    _reject_live_database_target(target_path)
    _reject_production_database_filename(target_path)
    return _build_index_at_path(parsed_dir, lpas_csv, hotspots_json, target_path, raw_dir)


def _normalized_db_path(path: Path) -> str:
    normalized = os.path.normcase(os.path.abspath(path))
    if os.name == "nt":
        drive, tail = os.path.splitdrive(normalized)
        normalized = drive + os.sep.join(part.rstrip(" .") for part in tail.split(os.sep))
    return normalized


def _normalized_db_name(name: str) -> str:
    # Case-fold and canonicalize names even on POSIX: an insensitive or
    # normalization-insensitive mount can alias a missing live file before
    # samefile() has an inode to compare.
    return unicodedata.normalize("NFKC", name).casefold().rstrip(" .")


def _live_database_paths() -> set[Path]:
    canonical_path = REPO_ROOT / "data" / "lcc_search.db"
    paths = {canonical_path.absolute(), canonical_path.resolve()}
    if configured_db := os.environ.get("LCC_DB_PATH"):
        configured_path = Path(configured_db)
        paths.add(configured_path.absolute())
        paths.add(configured_path.resolve())
    return paths


def _guard_builder_connection(conn: sqlite3.Connection) -> None:
    for _sequence, _schema, filename in conn.execute("PRAGMA database_list"):
        if filename:
            db_path = Path(filename)
            _reject_live_database_target(db_path)
            _reject_production_database_filename(db_path)


def _reject_live_database_target(path: Path) -> None:
    if path.is_symlink():
        raise ValueError("Index build targets must not be symlinks.")
    for live_path in _live_database_paths():
        if _normalized_db_path(path) == _normalized_db_path(live_path):
            raise ValueError("Direct writes to the live database are disabled; use daily_sync.py's promotion lock.")
        try:
            if (os.path.samefile(path.parent, live_path.parent)
                    and _normalized_db_name(path.name) == _normalized_db_name(live_path.name)):
                raise ValueError("Direct writes to the live database are disabled; use daily_sync.py's promotion lock.")
        except (FileNotFoundError, NotADirectoryError):
            pass
        try:
            if os.path.samefile(path, live_path):
                raise ValueError("Direct writes to the live database are disabled; use daily_sync.py's promotion lock.")
        except (FileNotFoundError, NotADirectoryError):
            pass


def _reject_production_database_filename(path: Path) -> None:
    for live_path in _live_database_paths():
        if _normalized_db_name(path.name) == _normalized_db_name(live_path.name):
            raise ValueError(
                "Index builders must use a staging database filename; daily_sync.py publishes production databases."
            )


def _reject_unsafe_database_replacement(path: Path) -> None:
    """Avoid pairing a newly replaced main DB with stale SQLite sidecars."""
    try:
        path.lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError(
            "Refusing to replace an existing database entry; use SQLite backup publication for existing databases."
        )
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{path}{suffix}")
        try:
            sidecar.lstat()
        except FileNotFoundError:
            continue
        raise ValueError(
            f"Refusing to publish while SQLite sidecar {sidecar.name} exists; clear it through SQLite publication."
        )


def _reject_unsafe_database_replacement_at(directory_fd: int, name: str) -> None:
    """Check a destination relative to its pinned directory handle (POSIX)."""
    try:
        os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        raise ValueError(
            "Refusing to replace an existing database entry; use SQLite backup publication for existing databases."
        )
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            os.stat(f"{name}{suffix}", dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise ValueError(
            f"Refusing to publish while SQLite sidecar {name}{suffix} exists; clear it through SQLite publication."
        )


def _windows_reject_unsafe_database_replacement_at(directory_handle: int, name: str) -> None:
    """Check a Windows destination relative to its pinned directory handle."""
    import ctypes
    from ctypes import wintypes

    class _IoStatusBlock(ctypes.Structure):
        _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]

    class _UnicodeString(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", wintypes.LPWSTR),
        ]

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.ULONG),
            ("RootDirectory", wintypes.HANDLE),
            ("ObjectName", ctypes.POINTER(_UnicodeString)),
            ("Attributes", wintypes.ULONG),
            ("SecurityDescriptor", wintypes.LPVOID),
            ("SecurityQualityOfService", wintypes.LPVOID),
        ]

    ntdll = getattr(ctypes, "WinDLL")("ntdll")  # noqa: B009
    open_relative = ntdll.NtCreateFile
    open_relative.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG,
        ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatusBlock),
        wintypes.LPVOID, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
        wintypes.ULONG, wintypes.LPVOID, wintypes.ULONG,
    ]
    open_relative.restype = wintypes.LONG
    kernel32 = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)  # noqa: B009
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    entries = [(name, "database")]
    entries.extend((f"{name}{suffix}", "sidecar") for suffix in ("-wal", "-shm", "-journal"))
    not_found_statuses = {0xC000000F, 0xC0000034, 0xC000003A}
    for entry_name, entry_type in entries:
        encoded_name = entry_name.encode("utf-16le")
        name_buffer = ctypes.create_unicode_buffer(entry_name)
        unicode_name = _UnicodeString(
            len(encoded_name), len(encoded_name) + 2,
            ctypes.cast(name_buffer, wintypes.LPWSTR),
        )
        object_attributes = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes), directory_handle,
            ctypes.pointer(unicode_name), 0x40, None, None,  # OBJ_CASE_INSENSITIVE
        )
        entry_handle = wintypes.HANDLE()
        io_status = _IoStatusBlock()
        status = open_relative(
            ctypes.byref(entry_handle), 0x00100000 | 0x80,  # SYNCHRONIZE | FILE_READ_ATTRIBUTES
            ctypes.byref(object_attributes), ctypes.byref(io_status), None,
            0, 0x1 | 0x2 | 0x4, 1, 0x40 | 0x20, None, 0,  # FILE_OPEN, non-directory, synchronous
        )
        unsigned_status = status & 0xFFFFFFFF
        if unsigned_status == 0:
            close_handle(entry_handle)
            if entry_type == "database":
                raise ValueError(
                    "Refusing to replace an existing database entry; use SQLite backup publication for existing databases."
                )
            raise ValueError(
                f"Refusing to publish while SQLite sidecar {entry_name} exists; clear it through SQLite publication."
            )
        if unsigned_status in not_found_statuses:
            continue
        if unsigned_status == 0xC00000BA:  # STATUS_FILE_IS_A_DIRECTORY
            raise ValueError(f"Refusing to publish while destination entry {entry_name} exists.")
        raise OSError(
            f"Could not inspect pinned destination entry {entry_name!r} "
            f"(NTSTATUS 0x{unsigned_status:08x})."
        )


def _replace_staged_index(
    staged_path: Path,
    target_path: Path,
    *,
    staged_directory_identity: tuple[int, int],
    staged_file_identity: tuple[int, int],
    destination_directory_identity: tuple[int, int],
) -> None:
    """Publish only into an empty path within a pinned destination directory."""
    _reject_production_database_filename(target_path)
    if os.name == "nt":
        _windows_replace_in_pinned_directory(staged_path, target_path,
                                             staged_directory_identity, staged_file_identity,
                                             destination_directory_identity)
        return
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    # Pin the private staging directory before opening the destination. This
    # keeps a destination-path swap from substituting the staged source.
    source_directory = os.open(staged_path.parent, directory_flags)
    try:
        source_identity = os.fstat(source_directory)
        if (source_identity.st_dev, source_identity.st_ino) != staged_directory_identity:
            raise ValueError("Staged index directory changed before publication.")
        source_flags = (
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )
        source_file_descriptor = os.open(staged_path.name, source_flags, dir_fd=source_directory)
        try:
            source_file = os.fstat(source_file_descriptor)
            if (source_file.st_dev, source_file.st_ino) != staged_file_identity:
                raise ValueError("Staged index file changed before publication.")
            if not stat.S_ISREG(source_file.st_mode):
                raise ValueError("Staged index file must be a regular file.")
            target_directory = os.open(target_path.parent, directory_flags)
            try:
                destination_identity = os.fstat(target_directory)
                if (destination_identity.st_dev, destination_identity.st_ino) != destination_directory_identity:
                    raise ValueError("Destination directory changed before publication.")
                _reject_unsafe_database_replacement_at(target_directory, target_path.name)
                # An SQLite writer creates the main entry before its sidecars.
                # If one races this check, the no-replace link below fails on
                # that entry instead of pairing its WAL or journal with ours.
                if not sys.platform.startswith("linux"):
                    raise RuntimeError(
                        "Safe staged-file publication is supported on Linux and Windows only."
                    )
                descriptor_dir = Path("/proc/self/fd")
                if not descriptor_dir.is_dir():
                    raise RuntimeError(
                        "Safe Linux publication requires an available /proc/self/fd mount."
                    )
                source_digest = _sha256_file_descriptor(source_file_descriptor)
                temporary_name = f".lcc-publish-{secrets.token_hex(16)}.tmp"
                temporary_link_created = False
                try:
                    # Verify a private temporary hardlink before creating the requested
                    # destination entry. No failed check can leave a partial target.
                    os.link(
                        descriptor_dir / str(source_file_descriptor),
                        temporary_name,
                        dst_dir_fd=target_directory,
                        follow_symlinks=True,
                    )
                    temporary_link_created = True
                    published_digest = _sha256_file_descriptor(source_file_descriptor)
                    if published_digest != source_digest:
                        raise RuntimeError(
                            "Staged index content changed during publication; refusing the published entry."
                        )
                    verified_file = os.stat(
                        temporary_name, dir_fd=target_directory, follow_symlinks=False
                    )
                    if ((verified_file.st_dev, verified_file.st_ino)
                            != (source_file.st_dev, source_file.st_ino)):
                        raise RuntimeError(
                            "Temporary publication entry does not match the opened staged file."
                        )
                    # Hardlink creation is no-replace and publishes the inode that
                    # passed verification; supported publishers own this workspace.
                    os.link(
                        temporary_name,
                        target_path.name,
                        src_dir_fd=target_directory,
                        dst_dir_fd=target_directory,
                        follow_symlinks=False,
                    )
                except BaseException as publication_error:
                    if temporary_link_created:
                        try:
                            os.unlink(temporary_name, dir_fd=target_directory)
                        except FileNotFoundError:
                            pass
                        except OSError as cleanup_error:
                            publication_error.add_note(
                                "Could not remove the private temporary staging link "
                                f"({type(cleanup_error).__name__}); the destination was not published."
                            )
                    raise
                else:
                    if temporary_link_created:
                        try:
                            os.unlink(temporary_name, dir_fd=target_directory)
                        except FileNotFoundError:
                            pass
                        except OSError as cleanup_error:
                            print(
                                "WARNING: verified staged index was published but its private "
                                f"temporary link could not be removed ({type(cleanup_error).__name__}).",
                                file=sys.stderr,
                            )
            finally:
                os.close(target_directory)
        finally:
            os.close(source_file_descriptor)
    finally:
        os.close(source_directory)


def _sha256_file_descriptor(file_descriptor: int) -> str:
    info = os.fstat(file_descriptor)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Staged index descriptor must refer to a regular file.")
    remaining = info.st_size
    if remaining < 0:
        raise ValueError("Staged index file size must be non-negative.")
    digest = hashlib.sha256()
    pread = getattr(os, "pread", None)
    if pread is None:
        raise RuntimeError("Safe descriptor hashing requires positional reads.")
    offset = 0
    while remaining:
        chunk = pread(file_descriptor, min(1024 * 1024, remaining), offset)
        if not chunk:
            raise RuntimeError("Staged index file shortened during content verification.")
        digest.update(chunk)
        remaining -= len(chunk)
        offset += len(chunk)
    if pread(file_descriptor, 1, offset):
        raise RuntimeError("Staged index file grew during content verification.")
    return digest.hexdigest()


def _windows_replace_in_pinned_directory(
    staged_path: Path,
    target_path: Path,
    staged_directory_identity: tuple[int, int],
    staged_file_identity: tuple[int, int],
    destination_directory_identity: tuple[int, int],
) -> None:
    if os.name != "nt":
        raise RuntimeError("Native Windows publication can only run on Windows.")
    import ctypes
    from ctypes import wintypes

    class _FileRenameInfo(ctypes.Structure):
        _fields_ = [
            ("ReplaceIfExists", wintypes.BOOLEAN),
            ("RootDirectory", wintypes.HANDLE),
            ("FileNameLength", wintypes.DWORD),
            ("FileName", ctypes.c_wchar * 1),
        ]

    class _FileTime(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _FileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD), ("ftCreationTime", _FileTime),
            ("ftLastAccessTime", _FileTime), ("ftLastWriteTime", _FileTime),
            ("dwVolumeSerialNumber", wintypes.DWORD), ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD), ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD), ("nFileIndexLow", wintypes.DWORD),
        ]

    class _IoStatusBlock(ctypes.Structure):
        _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]

    class _UnicodeString(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", wintypes.LPWSTR),
        ]

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.ULONG),
            ("RootDirectory", wintypes.HANDLE),
            ("ObjectName", ctypes.POINTER(_UnicodeString)),
            ("Attributes", wintypes.ULONG),
            ("SecurityDescriptor", wintypes.LPVOID),
            ("SecurityQualityOfService", wintypes.LPVOID),
        ]

    win_dll = getattr(ctypes, "WinDLL")  # noqa: B009
    win_error = getattr(ctypes, "WinError")  # noqa: B009
    get_last_error = getattr(ctypes, "get_last_error")  # noqa: B009
    kernel32 = win_dll("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    get_info = kernel32.GetFileInformationByHandle
    get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_FileInformation)]
    get_info.restype = wintypes.BOOL
    ntdll = win_dll("ntdll")
    open_relative = ntdll.NtCreateFile
    open_relative.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG,
        ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatusBlock),
        wintypes.LPVOID, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
        wintypes.ULONG, wintypes.LPVOID, wintypes.ULONG,
    ]
    open_relative.restype = wintypes.LONG
    set_info = ntdll.NtSetInformationFile
    set_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_IoStatusBlock), wintypes.LPVOID,
                         wintypes.ULONG, wintypes.ULONG]
    set_info.restype = wintypes.LONG
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    invalid_handle = wintypes.HANDLE(-1).value
    share_all = 0x1 | 0x2 | 0x4
    open_existing, file_flag_backup_semantics = 3, 0x02000000
    file_list_directory, file_add_file, file_read_attributes = 0x1, 0x2, 0x80
    source = invalid_handle
    source_directory = invalid_handle
    destination = invalid_handle
    verified_destination = invalid_handle
    try:
        source_directory = create_file(
            str(staged_path.parent), file_list_directory | file_read_attributes, share_all,
            None, open_existing, file_flag_backup_semantics, None,
        )
        if source_directory == invalid_handle:
            raise win_error(get_last_error())
        source_directory_info = _FileInformation()
        if not get_info(source_directory, ctypes.byref(source_directory_info)):
            raise win_error(get_last_error())
        source_directory_identity = (
            source_directory_info.dwVolumeSerialNumber,
            (source_directory_info.nFileIndexHigh << 32) | source_directory_info.nFileIndexLow,
        )
        if source_directory_identity != staged_directory_identity:
            raise ValueError(
                f"Staged index directory changed before publication: "
                f"expected={staged_directory_identity!r}, actual={source_directory_identity!r}."
            )

        encoded_source_name = staged_path.name.encode("utf-16le")
        source_name_buffer = ctypes.create_unicode_buffer(staged_path.name)
        source_name = _UnicodeString(
            len(encoded_source_name), len(encoded_source_name) + 2,
            ctypes.cast(source_name_buffer, wintypes.LPWSTR),
        )
        source_attributes = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes), source_directory,
            ctypes.pointer(source_name), 0x40, None, None,  # OBJ_CASE_INSENSITIVE
        )
        source_io_status = _IoStatusBlock()
        source_handle = wintypes.HANDLE()
        source_status = open_relative(
            ctypes.byref(source_handle), 0x00100000 | 0x10000 | file_read_attributes,
            ctypes.byref(source_attributes), ctypes.byref(source_io_status), None,
            0, share_all, 1, 0x40 | 0x20 | 0x00200000, None, 0,
            # FILE_OPEN, non-directory, synchronous, and open the entry itself.
        )
        if source_status != 0:
            raise OSError(
                f"Could not open staged index relative to its pinned directory "
                f"(NTSTATUS 0x{source_status & 0xffffffff:08x})."
            )
        source = source_handle.value
        source_info = _FileInformation()
        if not get_info(source, ctypes.byref(source_info)):
            raise win_error(get_last_error())
        staged_native_identity = (source_info.dwVolumeSerialNumber,
                                 (source_info.nFileIndexHigh << 32) | source_info.nFileIndexLow)
        if staged_native_identity != staged_file_identity:
            raise ValueError("Staged index file changed before publication.")
        if source_info.dwFileAttributes & (0x10 | 0x400):
            raise ValueError("Staged index entry must be a regular file, not a directory or reparse point.")

        destination = create_file(str(target_path.parent),
                                  file_list_directory | file_add_file | file_read_attributes,
                                  share_all, None, open_existing, file_flag_backup_semantics, None)
        if destination == invalid_handle:
            raise win_error(get_last_error())
        destination_info = _FileInformation()
        if not get_info(destination, ctypes.byref(destination_info)):
            raise win_error(get_last_error())
        destination_identity = (
            destination_info.dwVolumeSerialNumber,
            (destination_info.nFileIndexHigh << 32) | destination_info.nFileIndexLow,
        )
        if destination_identity != destination_directory_identity:
            raise ValueError("Destination directory changed before publication.")
        verified_destination = create_file(
            str(target_path.parent),
            file_list_directory | file_read_attributes,
            share_all,
            None,
            open_existing,
            file_flag_backup_semantics,
            None,
        )
        if verified_destination == invalid_handle:
            raise win_error(get_last_error())
        verified_destination_info = _FileInformation()
        if not get_info(verified_destination, ctypes.byref(verified_destination_info)):
            raise win_error(get_last_error())
        verified_destination_identity = (
            verified_destination_info.dwVolumeSerialNumber,
            (verified_destination_info.nFileIndexHigh << 32) | verified_destination_info.nFileIndexLow,
        )
        if destination_identity != verified_destination_identity:
            raise ValueError("Destination directory changed before publication.")
        close_handle(verified_destination)
        verified_destination = invalid_handle
        # Inspect the pinned destination itself. A check through target_path
        # could inspect a different directory after a path swap.
        _windows_reject_unsafe_database_replacement_at(destination, target_path.name)
        # The native rename below is no-replace. A concurrent SQLite writer
        # must create the main entry before any sidecar, so it makes the rename
        # fail rather than pairing its WAL or journal with this staged file.

        encoded_name = target_path.name.encode("utf-16le")
        filename_offset = _FileRenameInfo.FileName.offset
        buffer = ctypes.create_string_buffer(filename_offset + len(encoded_name))
        rename_info = ctypes.cast(buffer, ctypes.POINTER(_FileRenameInfo)).contents
        rename_info.ReplaceIfExists = False
        rename_info.RootDirectory = destination
        rename_info.FileNameLength = len(encoded_name)
        ctypes.memmove(ctypes.addressof(buffer) + filename_offset, encoded_name, len(encoded_name))
        io_status = _IoStatusBlock()
        status = set_info(source, ctypes.byref(io_status), buffer, len(buffer), 10)  # FileRenameInformation
        if status != 0:
            raise OSError(f"Pinned Windows index replacement failed (NTSTATUS 0x{status & 0xffffffff:08x})")
    finally:
        if verified_destination != invalid_handle:
            close_handle(verified_destination)
        if destination != invalid_handle:
            close_handle(destination)
        if source != invalid_handle:
            close_handle(source)
        if source_directory != invalid_handle:
            close_handle(source_directory)


def _windows_native_path_identity(path: Path, *, directory: bool = False) -> tuple[int, int]:
    """Return a Windows file identity using the same native API as publication."""
    if os.name != "nt":
        raise RuntimeError("Native Windows file identities are only available on Windows.")
    import ctypes
    from ctypes import wintypes

    class _FileTime(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _FileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD), ("ftCreationTime", _FileTime),
            ("ftLastAccessTime", _FileTime), ("ftLastWriteTime", _FileTime),
            ("dwVolumeSerialNumber", wintypes.DWORD), ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD), ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD), ("nFileIndexLow", wintypes.DWORD),
        ]

    win_dll = getattr(ctypes, "WinDLL")  # noqa: B009
    kernel32 = win_dll("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    get_info = kernel32.GetFileInformationByHandle
    get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_FileInformation)]
    get_info.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    backup_semantics = 0x02000000 if directory else 0
    handle = create_file(str(path), 0x80, 0x1 | 0x2 | 0x4, None, 3, backup_semantics, None)
    if handle == wintypes.HANDLE(-1).value:
        raise getattr(ctypes, "WinError")(getattr(ctypes, "get_last_error")())  # noqa: B009
    try:
        info = _FileInformation()
        if not get_info(handle, ctypes.byref(info)):
            raise getattr(ctypes, "WinError")(getattr(ctypes, "get_last_error")())  # noqa: B009
        return (
            info.dwVolumeSerialNumber,
            (info.nFileIndexHigh << 32) | info.nFileIndexLow,
        )
    finally:
        close_handle(handle)


def _build_index_at_path(
    parsed_dir: Path,
    lpas_csv: Path,
    hotspots_json: Path,
    db_path: Path,
    raw_dir: Path | None = None,
) -> dict[str, Any]:
    """Build privately, then publish through the guarded atomic replacement."""
    target_path = db_path.parent.resolve() / db_path.name
    _reject_live_database_target(db_path)
    _reject_production_database_filename(target_path)
    _reject_unsafe_database_replacement(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    destination_directory_info = target_path.parent.lstat()
    if not stat.S_ISDIR(destination_directory_info.st_mode):
        raise ValueError("Staging destination parent must be a real directory, not a symlink or file.")
    destination_directory_identity = (
        _windows_native_path_identity(target_path.parent, directory=True)
        if os.name == "nt"
        else (destination_directory_info.st_dev, destination_directory_info.st_ino)
    )
    with tempfile.TemporaryDirectory(prefix=f".{target_path.name}.", dir=target_path.parent) as directory:
        current_destination_info = target_path.parent.lstat()
        current_destination_identity = (
            _windows_native_path_identity(target_path.parent, directory=True)
            if os.name == "nt"
            else (current_destination_info.st_dev, current_destination_info.st_ino)
        )
        if (not stat.S_ISDIR(current_destination_info.st_mode)
                or current_destination_identity != destination_directory_identity):
            raise ValueError("Destination directory changed before the private build started.")
        staged_path = Path(directory) / target_path.name
        staged_directory_info = os.stat(staged_path.parent)
        staged_directory_identity = (
            _windows_native_path_identity(staged_path.parent, directory=True)
            if os.name == "nt"
            else (staged_directory_info.st_dev, staged_directory_info.st_ino)
        )
        if staged_directory_identity[0] != destination_directory_identity[0]:
            raise ValueError("Private staging and destination must be on the same filesystem for safe publication.")
        conn = sqlite3.connect(str(staged_path))
        try:
            _guard_builder_connection(conn)
            staged_file_info = os.stat(staged_path, follow_symlinks=False)
            staged_file_identity = (
                _windows_native_path_identity(staged_path)
                if os.name == "nt"
                else (staged_file_info.st_dev, staged_file_info.st_ino)
            )
            init_db(conn)
            if raw_dir is None:
                summary = _populate_index(conn, parsed_dir, lpas_csv, hotspots_json)
            else:
                summary = _populate_index(conn, parsed_dir, lpas_csv, hotspots_json, raw_dir)
            conn.commit()
        finally:
            conn.close()
        _replace_staged_index(staged_path, target_path,
                              staged_directory_identity=staged_directory_identity,
                              staged_file_identity=staged_file_identity,
                              destination_directory_identity=destination_directory_identity)
        summary["db_path"] = str(db_path)
        return summary


def _populate_index(
    conn: sqlite3.Connection,
    parsed_dir: Path,
    lpas_csv: Path,
    hotspots_json: Path,
    raw_dir: Path | None = None,
) -> dict[str, Any]:
    _guard_builder_connection(conn)

    # 1. Load 35 LPAs baseline from CSV
    lpa_registry: dict[str, dict[str, Any]] = {}
    with lpas_csv.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            lpa_registry[row["lpa_code"]] = {
                "lpa_code": row["lpa_code"],
                "lpa_name": row["lpa_name"],
                "authority_type": row["authority_type"],
                "primary_domain": row["primary_domain"],
                "compliance_status": "legacy_transition" if row["status"] == "legacy_transition" else "missing_2025_26",
                "publication_date": None,
                "unspent_borough_cil_gbp": None,
                "retained_s106_gbp": None,
                "mayoral_cil_excluded_gbp": None,
                "ncil_open_bidding_window": None,
                "needs_human_review": 0,
                "headline_needs_review": 0,
                "pots_verified_for_search": 0,
                "reconciliation_flags_json": "[]",
                "source_url": row.get("seed_ifs_2025_26_url") or None,
            }

    # 2. Load LCC Danger Hotspots
    hotspots = json.loads(hotspots_json.read_text(encoding="utf-8"))
    for hs in hotspots:
        conn.execute(
            """
            INSERT INTO hotspots (id, rank, name, lpa_code, borough, lat, lon, fatal, serious, slight, period)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                hs["id"], hs["rank"], hs["name"], hs["lpa_code"], hs["borough"],
                hs["lat"], hs["lon"], hs["fatal"], hs["serious"], hs["slight"], hs["period"]
            ),
        )

    # 3. Ingest parsed JSONs, filter MCIL, compute hotspot proximity
    schema_path = lpas_csv.parent / "ifs_schema.json"
    schema_obj = json.loads(schema_path.read_text(encoding="utf-8")) if schema_path.is_file() else None
    manifest_obj: dict[str, Any] | None = None
    if raw_dir is not None and (raw_dir / "manifest.json").is_file():
        manifest_obj = json.loads((raw_dir / "manifest.json").read_text(encoding="utf-8"))
    if __package__:
        from .extract_and_validate import validate_record
    else:
        from extract_and_validate import validate_record

    raw_pots: list[dict[str, Any]] = []
    skipped_mcil = 0
    quarantined_lpas = 0
    raw_root = raw_dir or Path(__file__).resolve().parent.parent / "raw"
    raw_manifest = load_manifest(raw_root)
    fixture_parsed_dir = Path(__file__).resolve().parent.parent / "sample_data" / "parsed"
    is_sample_fixture_set = parsed_dir.resolve() == fixture_parsed_dir.resolve()

    for fpath in sorted(parsed_dir.glob("*.json")):
        parsed_bytes = fpath.read_bytes()
        rec = json.loads(parsed_bytes)
        code = rec["lpa_code"]
        conn.execute(
            "INSERT INTO parsed_snapshot_records VALUES (?, ?, ?)",
            (code, fpath.name, hashlib.sha256(parsed_bytes).hexdigest()),
        )
        cil = rec.get("cil_schedule_2_para_1") or {}
        s106 = rec.get("s106_schedule_2_para_3") or {}
        recon = rec.get("reconciliation_checks") or {}
        docs = rec.get("source_documents") or []
        timing_error = publication_timing_error(
            rec.get("compliance_status"), rec.get("publication_date"), rec.get("reporting_year")
        )
        if timing_error:
            raise ValueError(f"{code}: {timing_error}")
        status = rec.get("compliance_status")
        if status in {"published_on_time", "published_late", "published_date_unknown"}:
            domain = lpa_registry.get(code, {}).get("primary_domain") or ""
            if is_sample_fixture_set:
                # The fixed offline fixture corpus uses synthetic source metadata.
                # Production parsed records still require manifest and byte verification.
                main_ifs = next(
                    (doc for doc in docs if isinstance(doc, dict) and doc.get("doc_role") == "main_ifs"),
                    None,
                )
            else:
                main_ifs = next(
                    (
                        doc
                        for doc in docs
                        if is_verified_main_ifs_source(
                            doc,
                            code,
                            domain,
                            rec.get("reporting_year"),
                            raw_manifest.get(code),
                            raw_root,
                        )
                    ),
                    None,
                )
            if not main_ifs:
                raise ValueError(
                    f"{code}: {status} requires a 2025/26 main IFS matching the council source manifest and local source bytes"
                )
            main_url = main_ifs["url"]
        else:
            main_url = docs[0]["url"] if docs else None

        flags_list = list(recon.get("flags") or [])
        has_auto_q = any(str(f).strip().upper().startswith("AUTO_QUARANTINED_FOR_VERIFICATION:") for f in flags_list)
        needs_review = 1 if (recon.get("needs_human_review") or has_auto_q) else 0
        headline_review = 1 if (recon.get("headline_needs_review") is True or needs_review == 1) else 0
        is_published = rec["compliance_status"] in ("published_on_time", "published_late", "published_date_unknown")
        pots_verified = 0
        pots_downgrade_reason: str | None = None
        if recon.get("pots_verified_for_search") is True:
            if not is_published or has_auto_q or (needs_review == 1 and recon.get("headline_needs_review") is not True):
                pots_downgrade_reason = "ineligible compliance_status/auto-quarantine/headline_needs_review"
            elif raw_dir is None or not raw_dir.is_dir() or schema_obj is None or manifest_obj is None:
                pots_downgrade_reason = "missing raw_dir/schema/manifest for raw verification"
            else:
                audit_ok, audit_errors, _ = validate_record(
                    rec,
                    schema_obj,
                    audit_strict=True,
                    raw_dir=raw_dir,
                    manifest=manifest_obj,
                )
                if audit_ok:
                    pots_verified = 1
                else:
                    pots_downgrade_reason = audit_errors[0] if audit_errors else "strict raw audit failed"
        # Fail closed if a record claims pots_verified_for_search=true but fails verification.
        if recon.get("pots_verified_for_search") is True and pots_verified == 0:
            needs_review = 1
            headline_review = 1
            if pots_downgrade_reason:
                downgrade_tag = f"POTS_VERIFICATION_FAILED: {pots_downgrade_reason}"
                if downgrade_tag not in flags_list:
                    flags_list.append(downgrade_tag)
        if needs_review and not pots_verified:
            quarantined_lpas += 1

        if code in lpa_registry:
            lpa_registry[code].update(
                {
                    "compliance_status": rec["compliance_status"],
                    "publication_date": rec.get("publication_date"),
                    "unspent_borough_cil_gbp": None if headline_review else cil.get("total_unspent_borough_cil_gbp"),
                    "retained_s106_gbp": None if headline_review else (s106.get("para_3i_total_retained_end_of_year") or {}).get("amount_gbp"),
                    "mayoral_cil_excluded_gbp": None if headline_review else cil.get("mayoral_cil_excluded_gbp"),
                    "ncil_open_bidding_window": cil.get("ncil_open_bidding_window"),
                    "needs_human_review": needs_review,
                    "headline_needs_review": headline_review,
                    "pots_verified_for_search": pots_verified,
                    "reconciliation_flags_json": json.dumps(flags_list, ensure_ascii=False),
                    "source_url": main_url or lpa_registry[code]["source_url"],
                }
            )

        if not is_published or has_auto_q or (needs_review and not pots_verified):
            continue

        seen_city_s106_keys: set[tuple[str, float]] = set()
        for idx, pot in enumerate(rec.get("transport_and_active_travel_pots") or []):
            cit = pot.get("citation") or {}
            # Enforce hard citation and MCIL guardrails at index time
            if not cit.get("source_url") or cit.get("page_number") in (None, "") or not cit.get("verbatim_row_label"):
                continue
            check_blob = f"{pot.get('description', '')} {cit.get('verbatim_row_label', '')}"
            if _is_mcil_contaminated(check_blob):
                exc_key = city_s106_exception_key(code, rec.get("source_documents") or [], pot)
                if exc_key is not None and exc_key not in seen_city_s106_keys:
                    seen_city_s106_keys.add(exc_key)
                else:
                    skipped_mcil += 1
                    continue

            nearest_hs_id = None
            nearest_hs_name = None
            nearest_hs_dist = None
            if pot.get("lat") is not None and pot.get("lon") is not None:
                best = None
                for hs in hotspots:
                    d = haversine_m(pot["lat"], pot["lon"], hs["lat"], hs["lon"])
                    if best is None or d < best[0]:
                        best = (d, hs)
                if best is not None and best[0] <= 2500.0:
                    nearest_hs_dist = round(best[0], 1)
                    nearest_hs_id = best[1]["id"]
                    nearest_hs_name = best[1]["name"]

            pot_id = f"{code}-POT-{idx + 1:03d}"
            search_text = " ".join(
                filter(
                    None,
                    [
                        rec["lpa_name"],
                        pot.get("funding_stream", "").replace("_", " "),
                        pot.get("category", "").replace("_", " "),
                        pot.get("status", "").replace("_", " "),
                        pot.get("ward"),
                        pot.get("site_address"),
                        pot.get("postcode"),
                        pot.get("planning_ref"),
                        nearest_hs_name,
                        pot.get("description"),
                        cit.get("verbatim_row_label"),
                    ],
                )
            )
            raw_pots.append(
                {
                    "pot_id": pot_id,
                    "lpa_code": code,
                    "lpa_name": rec["lpa_name"],
                    "funding_stream": pot["funding_stream"],
                    "category": pot["category"],
                    "status": pot["status"],
                    "amount_gbp": float(pot["amount_gbp"]),
                    "planning_ref": pot.get("planning_ref"),
                    "site_address": pot.get("site_address"),
                    "postcode": pot.get("postcode"),
                    "ward": pot.get("ward"),
                    "lat": pot.get("lat"),
                    "lon": pot.get("lon"),
                    "clawback_expiry_date": pot.get("clawback_expiry_date"),
                    "clawback_months_left": months_until(pot.get("clawback_expiry_date")),
                    "nearest_hotspot_id": nearest_hs_id,
                    "nearest_hotspot_name": nearest_hs_name,
                    "nearest_hotspot_dist_m": nearest_hs_dist,
                    "description": pot["description"],
                    "source_url": cit["source_url"],
                    "page_number": str(cit["page_number"]),
                    "table_ref": cit.get("table_ref"),
                    "verbatim_row_label": cit["verbatim_row_label"],
                    "source_table_type": pot.get("source_table_type"),
                    "source_doc_sha256": next(
                        (d.get("sha256") for d in (rec.get("source_documents") or []) if d.get("url") == cit["source_url"]),
                        None,
                    ),
                    "search_text": search_text,
                }
            )

    # 4. Compute lightweight IDF over all indexed pots for semantic cosine reranking
    df_counts: Counter[str] = Counter()
    pot_tokens: list[list[str]] = []
    for p in raw_pots:
        toks = tokenize(p["search_text"])
        pot_tokens.append(toks)
        for t in set(toks):
            df_counts[t] += 1

    n_docs = max(len(raw_pots), 1)
    idf = {t: math.log((n_docs + 1.0) / (df + 1.0)) + 1.0 for t, df in df_counts.items()}

    for p, toks in zip(raw_pots, pot_tokens, strict=True):
        tf = Counter(toks)
        vec = {t: (cnt / max(len(toks), 1)) * idf.get(t, 1.0) for t, cnt in tf.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        vec = {t: round(v / norm, 5) for t, v in vec.items()}
        p["tfidf_vec_json"] = json.dumps(vec)

        conn.execute(
            """
            INSERT INTO pots VALUES (
                :pot_id, :lpa_code, :lpa_name, :funding_stream, :category, :status,
                :amount_gbp, :planning_ref, :site_address, :postcode, :ward, :lat, :lon,
                :clawback_expiry_date, :clawback_months_left, :nearest_hotspot_id,
                :nearest_hotspot_name, :nearest_hotspot_dist_m, :description,
                :source_url, :page_number, :table_ref, :verbatim_row_label,
                :source_table_type, :source_doc_sha256,
                :search_text, :tfidf_vec_json
            )
            """,
            p,
        )
        conn.execute(
            """
            INSERT INTO pots_fts (
                pot_id, lpa_code, lpa_name, ward, site_address, postcode,
                category, funding_stream, nearest_hotspot_name, description, verbatim_row_label
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                p["pot_id"], p["lpa_code"], p["lpa_name"], p["ward"] or "",
                p["site_address"] or "", p["postcode"] or "", p["category"].replace("_", " "),
                p["funding_stream"].replace("_", " "), p["nearest_hotspot_name"] or "",
                p["description"], p["verbatim_row_label"],
            ),
        )

    for info in lpa_registry.values():
        conn.execute(
            """
            INSERT INTO lpas VALUES (
                :lpa_code, :lpa_name, :authority_type, :primary_domain, :compliance_status,
                :publication_date, :unspent_borough_cil_gbp, :retained_s106_gbp,
                :mayoral_cil_excluded_gbp, :ncil_open_bidding_window, :needs_human_review,
                :headline_needs_review, :pots_verified_for_search,
                :reconciliation_flags_json, :source_url
            )
            """,
            info,
        )

    now_utc = dt.datetime.now(dt.timezone.utc).isoformat()
    conn.execute("INSERT INTO meta VALUES ('built_at_utc', ?)", (now_utc,))
    conn.execute("INSERT INTO meta VALUES ('idf_json', ?)", (json.dumps(idf),))
    conn.execute("INSERT INTO meta VALUES ('pot_count', ?)", (str(len(raw_pots)),))
    conn.execute("INSERT INTO meta VALUES ('skipped_mcil', ?)", (str(skipped_mcil),))
    conn.execute("INSERT INTO meta VALUES ('quarantined_lpas', ?)", (str(quarantined_lpas),))
    conn.execute(
        "INSERT INTO meta VALUES ('parsed_snapshot_sha256', ?)",
        (parsed_snapshot_sha256(parsed_dir),),
    )
    return {
        "built_at_utc": now_utc,
        "lpas_total": len(lpa_registry),
        "pots_indexed": len(raw_pots),
        "skipped_mcil": skipped_mcil,
        "quarantined_lpas": quarantined_lpas,
    }


class LCCRetrievalEngine:
    """Borough-scoped Hybrid Retrieval Engine (BM25 FTS5 + Cosine + RRF + Urgency Boost)."""

    def __init__(self, db_path: Path | str, *, consistent_snapshot: bool = False):
        self.db_path = Path(db_path)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        try:
            self.conn.row_factory = sqlite3.Row
            if consistent_snapshot:
                # Request-scoped callers close the engine after using this snapshot.
                self.conn.execute("PRAGMA query_only=ON")
                self.conn.execute("BEGIN")
            row = self.conn.execute("SELECT value FROM meta WHERE key='idf_json'").fetchone()
            self.idf: dict[str, float] = json.loads(row["value"]) if row else {}
        except Exception:
            self.conn.close()
            raise

    def close(self) -> None:
        self.conn.close()

    def resolve_borough(self, borough_or_code: str | None) -> dict[str, Any] | None:
        if not borough_or_code or not borough_or_code.strip():
            return None
        needle = borough_or_code.strip().lower()
        if needle in BOROUGH_ALIASES:
            row = self.conn.execute("SELECT * FROM lpas WHERE lpa_code = ? LIMIT 1", (BOROUGH_ALIASES[needle],)).fetchone()
            if row:
                return dict(row)

        row = self.conn.execute(
            "SELECT * FROM lpas WHERE lower(lpa_code) = ? OR lower(lpa_name) = ? LIMIT 1",
            (needle, needle),
        ).fetchone()
        if row:
            return dict(row)

        if len(needle) >= 3:
            # Partial names are convenient, but must be unique. Escape LIKE
            # metacharacters so input is treated as a literal substring.
            escaped = needle.replace("!", "!!").replace("%", "!%").replace("_", "!_")
            rows = self.conn.execute(
                "SELECT * FROM lpas WHERE lower(lpa_code) LIKE ? ESCAPE '!' "
                "OR lower(lpa_name) LIKE ? ESCAPE '!' LIMIT 2",
                (f"%{escaped}", f"%{escaped}%"),
            ).fetchall()
            if len(rows) == 1:
                return dict(rows[0])
        return None

    def infer_borough_from_query(self, query: str) -> dict[str, Any] | None:
        q_low = query.lower()
        rows = self.conn.execute("SELECT * FROM lpas").fetchall()
        # Sort longest name first to match "Kensington and Chelsea" or "City of London" cleanly
        for r in sorted(rows, key=lambda x: len(x["lpa_name"]), reverse=True):
            if r["lpa_name"].lower() in q_low or r["lpa_code"].lower() in q_low:
                return dict(r)
        for alias, target_code in sorted(BOROUGH_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True):
            if alias == "city":
                continue
            if re.search(rf"\b{re.escape(alias)}\b", q_low):
                row = self.conn.execute("SELECT * FROM lpas WHERE lpa_code = ? LIMIT 1", (target_code,)).fetchone()
                if row:
                    return dict(row)
        return None

    @staticmethod
    def _extract_reconciliation_flags(lpa: dict[str, Any]) -> list[str]:
        raw = lpa.get("reconciliation_flags_json")
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(x) for x in parsed]
            except json.JSONDecodeError:
                pass
        return []

    def search(
        self,
        query: str,
        borough: str | None = None,
        funding_stream: str | None = None,
        category: str | None = None,
        status: str | None = None,
        max_clawback_months: float | None = None,
        max_hotspot_dist_m: float | None = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        today = dt.date.today()

        has_explicit_borough = bool(borough and borough.strip())
        if has_explicit_borough:
            lpa = self.resolve_borough(borough)
            if lpa is None:
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                b_clean = (borough or "").strip()
                return {
                    "query": query,
                    "borough_filter": b_clean,
                    "lpa_code": None,
                    "compliance_status": "unknown_borough",
                    "abstained": False,
                    "foi_recommended": False,
                    "borough_unresolved": True,
                    "message": f"Unknown borough/LPA filter: '{b_clean}'. Fail-closed: zero cross-borough results returned.",
                    "results": [],
                    "deadline_coverage": _deadline_coverage([], today),
                    "latency_ms": elapsed_ms,
                }
        else:
            lpa = self.infer_borough_from_query(query)

        lpa_code = lpa["lpa_code"] if lpa else None

        # Safe abstention if target borough is missing its 2025/26 IFS
        if lpa and lpa["compliance_status"] == "missing_2025_26":
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "query": query,
                "borough_filter": lpa["lpa_name"],
                "lpa_code": lpa_code,
                "compliance_status": "missing_2025_26",
                "abstained": True,
                "foi_recommended": True,
                "message": (
                    f"{lpa['lpa_name']} has not published a 2025/26 Infrastructure Funding Statement "
                    f"(statutory deadline: 31 Dec 2026). No figures fabricated; generate a Reg 121A FOI request."
                ),
                "results": [],
                "deadline_coverage": _deadline_coverage([], today),
                "latency_ms": elapsed_ms,
            }

        lpa_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(lpas)").fetchall()}
        has_pots_verified = "pots_verified_for_search" in lpa_cols
        has_headline_review = "headline_needs_review" in lpa_cols
        pots_verified_expr = "COALESCE(pots_verified_for_search, 0)" if has_pots_verified else "0"
        lpa_pots_verified = int(lpa.get("pots_verified_for_search") or 0) if (lpa and has_pots_verified) else 0
        # H4.2: Safe abstention with reconciliation flags if target borough is fully quarantined
        if lpa and int(lpa.get("needs_human_review") or 0) == 1 and lpa_pots_verified == 0:
            flags = self._extract_reconciliation_flags(lpa)
            flag_note = "; ".join(flags[:3]) if flags else "Statutory arithmetic/reconciliation discrepancy flagged for human review."
            if lpa["compliance_status"] == "legacy_transition":
                message = (
                    f"{lpa['lpa_name']} is a legacy transition authority. Its residual financial balances "
                    f"require review; no unverified figures are included in search results. Reconciliation flags: {flag_note}"
                )
            else:
                message = (
                    f"{lpa['lpa_name']}'s 2025/26 Infrastructure Funding Statement is currently quarantined pending human "
                    f"audit reconciliation and excluded from search results to prevent surfacing unverified figures. "
                    f"Reconciliation flags: {flag_note}"
                )
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "query": query,
                "borough_filter": lpa["lpa_name"],
                "lpa_code": lpa_code,
                "compliance_status": lpa["compliance_status"],
                "abstained": True,
                "quarantined": True,
                "foi_recommended": True,
                "reconciliation_flags": flags,
                "message": message,
                "results": [],
                "deadline_coverage": _deadline_coverage([], today),
                "latency_ms": elapsed_ms,
            }

        # Build hard SQL filter clauses (guarantees 100% borough isolation)
        clauses: list[str] = []
        params: list[Any] = []
        clauses.append(
            "lpa_code IN (SELECT lpa_code FROM lpas WHERE compliance_status IN ('published_on_time', 'published_late', 'published_date_unknown') "
            f"AND (needs_human_review = 0 OR {pots_verified_expr} = 1))"
        )
        if lpa_code:
            clauses.append("lpa_code = ?")
            params.append(lpa_code)
        if funding_stream:
            clauses.append("funding_stream = ?")
            params.append(funding_stream)
        if category:
            clauses.append("category = ?")
            params.append(category)
        status_query = query.replace("’", "'").replace("‘", "'")
        if UNSPENT_QUERY_RE.search(status_query):
            negated_unallocated = list(NEGATED_UNALLOCATED_QUERY_RE.finditer(status_query))
            negated_unspent = list(NEGATED_UNSPENT_QUERY_RE.finditer(status_query))
            negated_spent = list(SPENT_NEGATION_QUERY_RE.finditer(status_query))

            def has_positive_status_term(term: str, negations: list[re.Match[str]]) -> bool:
                for word in re.finditer(rf"\b{term}\b", status_query, re.IGNORECASE):
                    if not any(negation.start() <= word.start() < negation.end() for negation in negations):
                        return True
                return False

            if negated_unallocated:
                clauses.append("status != 'unallocated'")
            if has_positive_status_term("unallocated", negated_unallocated):
                clauses.append("status = 'unallocated'")
            if negated_unspent:
                clauses.append("status NOT IN ('unallocated', 'allocated_unspent')")
            if has_positive_status_term("unspent", negated_unspent) or negated_spent:
                clauses.append("status IN ('unallocated', 'allocated_unspent')")
            if has_positive_status_term("spent", negated_spent):
                clauses.append("status = 'spent_in_year'")
        if status:
            clauses.append("status = ?")
            params.append(status)
        else:
            # Unverified flows and gross allocations are searchable only when
            # the caller explicitly requests that review queue.
            clauses.append("status != 'unverified'")
        if max_hotspot_dist_m is not None:
            clauses.append("nearest_hotspot_dist_m IS NOT NULL AND nearest_hotspot_dist_m <= ?")
            params.append(max_hotspot_dist_m)

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        candidates = [
            dict(r)
            for r in self.conn.execute(f"SELECT * FROM pots {where_sql}", params).fetchall()
        ]

        if not candidates:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "query": query,
                "borough_filter": lpa["lpa_name"] if lpa else None,
                "lpa_code": lpa_code,
                "compliance_status": lpa["compliance_status"] if lpa else "multi_borough",
                "abstained": False,
                "foi_recommended": False,
                "results": [],
                "deadline_coverage": _deadline_coverage([], today),
                "latency_ms": elapsed_ms,
            }

        cand_by_id = {c["pot_id"]: c for c in candidates}

        # 1. Lexical BM25 rank via SQLite FTS5
        exp_tokens = expand_query_tokens(query)
        bm25_ranks: dict[str, int] = {}
        if exp_tokens:
            fts_query = " OR ".join(f'"{t}"' for t in dict.fromkeys(exp_tokens))
            fts_sql = "SELECT pot_id, bm25(pots_fts) AS score FROM pots_fts WHERE pots_fts MATCH ?"
            fts_params: list[Any] = [fts_query]
            if lpa_code:
                fts_sql += " AND lpa_code = ?"
                fts_params.append(lpa_code)
            fts_sql += " ORDER BY score ASC LIMIT 50"
            try:
                fts_rows = self.conn.execute(fts_sql, fts_params).fetchall()
                rank = 1
                for r in fts_rows:
                    if r["pot_id"] in cand_by_id:
                        bm25_ranks[r["pot_id"]] = rank
                        rank += 1
            except sqlite3.OperationalError:
                pass

        # 2. Semantic TF-IDF cosine similarity rank
        q_tf = Counter(exp_tokens)
        q_vec = {t: (cnt / max(len(exp_tokens), 1)) * self.idf.get(t, 1.0) for t, cnt in q_tf.items()}
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
        q_vec = {t: v / q_norm for t, v in q_vec.items()}

        sem_scores: list[tuple[str, float]] = []
        for pid, c in cand_by_id.items():
            d_vec = json.loads(c["tfidf_vec_json"])
            dot = sum(q_vec[t] * d_vec.get(t, 0.0) for t in q_vec)
            sem_scores.append((pid, dot))
        sem_scores.sort(key=lambda x: x[1], reverse=True)
        sem_ranks = {pid: idx + 1 for idx, (pid, sc) in enumerate(sem_scores) if sc > 0}

        # 3. Reciprocal Rank Fusion (RRF, k=60) + domain-aware urgency/hotspot boost
        q_low = query.lower()
        wants_urgent = any(w in q_low for w in ("clawback", "expir", "deadline", "urgent", "2027", "2028"))
        wants_hotspot = any(w in q_low for w in ("hotspot", "dangerous", "junction", "collision", "crash", "ksi"))

        fused: list[tuple[float, dict[str, Any]]] = []
        k = 60.0
        for pid, c in cand_by_id.items():
            rrf = 0.0
            if pid in bm25_ranks:
                rrf += 1.0 / (k + bm25_ranks[pid])
            if pid in sem_ranks:
                rrf += 1.0 / (k + sem_ranks[pid])

            # Small tie-breaking boosts for unspent cash, approaching clawback, and hotspot proximity
            if c["status"] in ("unallocated", "allocated_unspent"):
                rrf += 0.0025
            expiry = _expiry_date(c["clawback_expiry_date"])
            if wants_urgent and expiry is not None and today <= expiry <= _window_end(today, 24):
                rrf += 0.010
            if wants_hotspot and c["nearest_hotspot_dist_m"] is not None and c["nearest_hotspot_dist_m"] <= 1000:
                rrf += 0.010

            if rrf > 0 or not exp_tokens:
                fused.append((rrf, c))

        fused.sort(key=lambda x: (x[0], x[1]["amount_gbp"]), reverse=True)

        # Measure coverage over the full ranked scope BEFORE applying the deadline
        # window or top_k limit. Unknown and expired dates never count as upcoming,
        # and stored index-age month offsets are not used.
        deadline_coverage = _deadline_coverage([row for _, row in fused], today)
        if max_clawback_months is not None:
            end = _window_end(today, max_clawback_months)
            fused = [
                (score, row)
                for score, row in fused
                if (expiry := _expiry_date(row["clawback_expiry_date"])) is not None
                and today <= expiry <= end
            ]

        headline_q_lpas: dict[str, int] = (
            {
                r["lpa_code"]: int(r["pv"] or 0)
                for r in self.conn.execute(
                    f"SELECT lpa_code, {pots_verified_expr} AS pv FROM lpas "
                    f"WHERE headline_needs_review = 1 AND (needs_human_review = 0 OR {pots_verified_expr} = 1)"
                ).fetchall()
            }
            if has_headline_review
            else {}
        )
        verified_caveat_text = (
            "Individual transport pots verified from council source; borough-wide Schedule 2 "
            "headline totals withheld pending council clarification."
        )
        headline_only_caveat_text = (
            "Borough-wide Schedule 2 headline totals withheld pending council clarification."
        )
        results = []
        for score, c in fused[:top_k]:
            item: dict[str, Any] = {
                "pot_id": c["pot_id"],
                "score": round(score, 5),
                "lpa_code": c["lpa_code"],
                "lpa_name": c["lpa_name"],
                "funding_stream": c["funding_stream"],
                "category": c["category"],
                "status": c["status"],
                "amount_gbp": c["amount_gbp"],
                "planning_ref": c["planning_ref"],
                "site_address": c["site_address"],
                "postcode": c["postcode"],
                "ward": c["ward"],
                "clawback_expiry_date": c["clawback_expiry_date"],
                "clawback_months_left": months_until(c["clawback_expiry_date"], today),
                "clawback_state": _deadline_state(c["clawback_expiry_date"], today),
                "nearest_hotspot": (
                    {
                        "id": c["nearest_hotspot_id"],
                        "name": c["nearest_hotspot_name"],
                        "distance_m": c["nearest_hotspot_dist_m"],
                    }
                    if c["nearest_hotspot_id"]
                    else None
                ),
                "description": c["description"],
                "source_table_type": c["source_table_type"] if "source_table_type" in c.keys() else None,
                "source_doc_sha256": c["source_doc_sha256"] if "source_doc_sha256" in c.keys() else None,
                "citation": {
                    "source_url": c["source_url"],
                    "page_number": c["page_number"],
                    "table_ref": c["table_ref"],
                    "verbatim_row_label": c["verbatim_row_label"],
                },
            }
            if c["lpa_code"] in headline_q_lpas:
                item["headline_quarantined"] = True
                item["headline_caveat"] = (
                    verified_caveat_text if headline_q_lpas[c["lpa_code"]] == 1 else headline_only_caveat_text
                )
            results.append(item)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        payload: dict[str, Any] = {
            "query": query,
            "borough_filter": lpa["lpa_name"] if lpa else None,
            "lpa_code": lpa_code,
            "compliance_status": lpa["compliance_status"] if lpa else "multi_borough",
            "abstained": False,
            "foi_recommended": False,
            "results": results,
            "deadline_coverage": deadline_coverage,
            "latency_ms": elapsed_ms,
        }
        if lpa and lpa_code in headline_q_lpas:
            payload["headline_quarantined"] = True
            payload["headline_caveat"] = (
                verified_caveat_text if headline_q_lpas[lpa_code] == 1 else headline_only_caveat_text
            )
            payload["reconciliation_flags"] = self._extract_reconciliation_flags(lpa)
        return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="LCC Borough Hybrid Search Engine CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="Build SQLite hybrid FTS5 + semantic index")
    p_build.add_argument("--parsed-dir", required=True, type=Path)
    p_build.add_argument("--lpas", required=True, type=Path)
    p_build.add_argument("--hotspots", required=True, type=Path)
    p_build.add_argument("--db", required=True, type=Path)
    p_build.add_argument("--raw-dir", default=None, type=Path, help="Optional raw/ directory to verify pots_verified_for_search records")

    p_query = sub.add_parser("query", help="Run an intelligent borough search query")
    p_query.add_argument("--db", required=True, type=Path)
    p_query.add_argument("--q", required=True, type=str)
    p_query.add_argument("--borough", default=None, type=str)
    p_query.add_argument("--stream", default=None, type=str)
    p_query.add_argument("--top-k", default=5, type=int)

    args = parser.parse_args()
    if args.cmd == "build":
        summary = build_index(args.parsed_dir, args.lpas, args.hotspots, args.db, raw_dir=args.raw_dir)
        print(json.dumps(summary, indent=2))
        return 0
    if args.cmd == "query":
        eng = LCCRetrievalEngine(args.db)
        try:
            out = eng.search(args.q, borough=args.borough, funding_stream=args.stream, top_k=args.top_k)
            sys.stdout.write(json.dumps(out, indent=2) + "\n")
        finally:
            eng.close()
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

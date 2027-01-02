#!/usr/bin/env python3
"""
FastAPI Backend for London IFS Tracker (londonifs.org.uk).

Endpoints:
  GET  /api/health                  -> Index freshness, last daily sync, LPA compliance counts
  GET  /api/boroughs                -> Coverage register (34 current LPAs plus one legacy entry)
  POST /api/search                  -> Borough-scoped hybrid search with verbatim PDF citations
  GET  /api/boroughs/{code}/foi     -> Auto-drafted FOIA 2000 / EIR 2004 / CIL Reg 121A request
  GET  /api/changes                 -> Daily tracker changelog of new pots & compliance shifts
"""
from __future__ import annotations

import datetime as dt
import hashlib
import itertools
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import threading
import unicodedata
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from retrieval_engine import LCCRetrievalEngine, _deadline_state, months_until  # noqa: E402

DB_PATH = Path(os.environ.get("LCC_DB_PATH", str(REPO_ROOT / "data" / "lcc_search.db")))
CHANGELOG_PATH = REPO_ROOT / "data" / "daily_changelog.json"
REFRESH_STATUS_PATH = REPO_ROOT / "data" / "last_refresh_status.json"
FOI_DRAFTS_DIR = REPO_ROOT / "data" / "foi_drafts"
GITHUB_ISSUES_NEW_URL = "https://github.com/ronit-bhattacharyya/london-ifs-tracker/issues/new"
_FOI_CHECK_RE = re.compile(
    r"check of the Council's public webpages on (?P<date>\d{1,2} [A-Z][a-z]+ \d{4}), "
    r"(?P<detail>.+?)(?:"
    r"(?<=\betc)\.(?:\s*\n|\s*$)"
    r"|(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)(?<!\bSt)(?<!\bMr)(?<!\bMrs)(?<!\bMs)(?<!\bDr)(?<!\bNo)(?<!\bRef)\.(?:\s*\n|\s*$|[ \t]+(?=[A-Z0-9]))"
    r")",
    re.DOTALL,
)
STANDALONE_UI_PATH = REPO_ROOT / "web" / "standalone.html"
CORS_ORIGINS = [
    o.strip() for o in os.environ.get("LCC_CORS_ORIGINS", "*").split(",") if o.strip()
] or ["*"]
CACHEABLE_GET_PATHS = {"/api/health", "/api/boroughs", "/api/changes", "/api/map"}
_FTS_VALIDATION_LOCK = threading.Lock()
_FTS_VALIDATED_SNAPSHOTS: set[tuple[str, str | None, tuple[tuple[int, int, int, int] | None, ...]]] = set()
PUBLISHED_STATUSES = ("published_on_time", "published_late", "published_date_unknown")
FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#1d4ed8"/>'
    '<circle cx="20" cy="40" r="10" fill="none" stroke="#fff" stroke-width="4"/>'
    '<circle cx="44" cy="40" r="10" fill="none" stroke="#fff" stroke-width="4"/>'
    '<path d="M20 40l10-16h12l2 16M30 24l6 16" fill="none" stroke="#fff" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>'
    '<circle cx="48" cy="18" r="10" fill="#10b981"/>'
    '<text x="48" y="22.5" text-anchor="middle" font-family="Arial,sans-serif" font-size="13" font-weight="bold" fill="#fff">&#163;</text>'
    '</svg>'
)

app = FastAPI(
    title="London IFS Tracker API",
    version="1.0.0",
    description="Search API for indexed records from published London 2025/26 Infrastructure Funding Statements (londonifs.org.uk). The coverage register includes current authorities and a legacy LLDC transition entry; only a subset has published data, and the indexed categories currently focus on cycling and transport. Borough coverage statuses are returned by /api/boroughs.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_and_cache_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if request.method == "GET" and request.url.path in CACHEABLE_GET_PATHS:
        response.headers.setdefault("Cache-Control", "public, max-age=60")
    return response



REQUIRED_INDEX_COLUMNS = {
    "meta": {"key", "value"},
    "lpas": {"lpa_code", "lpa_name", "authority_type", "primary_domain", "compliance_status", "publication_date",
             "unspent_borough_cil_gbp", "retained_s106_gbp", "mayoral_cil_excluded_gbp", "ncil_open_bidding_window",
             "needs_human_review", "source_url"},
    "pots": {"pot_id", "lpa_code", "lpa_name", "funding_stream", "category", "status", "amount_gbp", "planning_ref",
             "site_address", "postcode", "ward", "lat", "lon", "clawback_expiry_date", "clawback_months_left",
             "nearest_hotspot_id", "nearest_hotspot_name", "nearest_hotspot_dist_m", "description", "source_url",
             "page_number", "table_ref", "verbatim_row_label", "search_text", "tfidf_vec_json"},
    "hotspots": {"id", "rank", "name", "lpa_code", "borough", "lat", "lon", "fatal", "serious", "slight", "period"},
    "pots_fts": {"pot_id", "lpa_code", "lpa_name", "ward", "site_address", "postcode", "category", "funding_stream",
                 "nearest_hotspot_name", "description", "verbatim_row_label"},
}


def _fts_rows_match_pots(engine: LCCRetrievalEngine) -> bool:
    pots = engine.conn.execute(
        """SELECT pot_id, lpa_code, lpa_name, COALESCE(ward, ''), COALESCE(site_address, ''),
                  COALESCE(postcode, ''), replace(category, '_', ' '), replace(funding_stream, '_', ' '),
                  COALESCE(nearest_hotspot_name, ''), description, verbatim_row_label
           FROM pots ORDER BY pot_id"""
    )
    indexed = engine.conn.execute(
        """SELECT pot_id, lpa_code, lpa_name, ward, site_address, postcode, category, funding_stream,
                  nearest_hotspot_name, description, verbatim_row_label
           FROM pots_fts ORDER BY pot_id"""
    )
    return all(
        pot is not None and fts is not None and tuple(pot) == tuple(fts)
        for pot, fts in itertools.zip_longest(pots, indexed)
    )


def _fts_index_is_consistent(engine: LCCRetrievalEngine) -> bool:
    """Run FTS5's write-only integrity command on a private copy of the opened snapshot."""
    with tempfile.TemporaryDirectory(prefix="lcc-fts-check-") as temp_dir:
        check_path = Path(temp_dir) / "index.sqlite"
        check_conn = sqlite3.connect(check_path)
        try:
            engine.conn.backup(check_conn)
            check_conn.execute("INSERT INTO pots_fts(pots_fts, rank) VALUES ('integrity-check', 1)")
            check_conn.commit()
            return True
        except sqlite3.DatabaseError:
            return False
        finally:
            check_conn.close()


def _index_file_signature(path: Path) -> tuple[tuple[int, int, int, int] | None, ...]:
    signature: list[tuple[int, int, int, int] | None] = []
    for suffix in ("", "-wal"):
        try:
            info = Path(f"{path.resolve()}{suffix}").stat()
        except FileNotFoundError:
            signature.append(None)
        else:
            signature.append(None if suffix == "-wal" and info.st_size == 0 else
                             (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
    return tuple(signature)


def _fts_rows_match_promoted_snapshot(
    engine: LCCRetrievalEngine,
    signature_before_open: tuple[tuple[int, int, int, int] | None, ...],
) -> bool:
    promotion = engine.conn.execute("SELECT value FROM meta WHERE key='sync_promotion_id'").fetchone()
    promotion_id = promotion[0] if promotion is not None and isinstance(promotion[0], str) and promotion[0] else None
    signature_after_validation = _index_file_signature(engine.db_path)
    if signature_before_open != signature_after_validation:
        return _fts_rows_match_pots(engine) and _fts_index_is_consistent(engine)
    key = (str(engine.db_path.resolve()), promotion_id, signature_after_validation)
    with _FTS_VALIDATION_LOCK:
        if key in _FTS_VALIDATED_SNAPSHOTS:
            return True
        if not _fts_rows_match_pots(engine) or not _fts_index_is_consistent(engine):
            return False
        # Match the opened snapshot to a stable main/WAL signature before reusing full validation.
        _FTS_VALIDATED_SNAPSHOTS.add(key)
        return True


def _fts_has_external_content(sql: str) -> bool:
    return bool(re.search(r"(?:^|[\s,(])(?:content|[\"'`]\s*content\s*[\"'`]|\[content\])\s*=", sql, re.IGNORECASE))


def _validate_index_schema(
    engine: LCCRetrievalEngine,
    signature_before_open: tuple[tuple[int, int, int, int] | None, ...],
) -> None:
    for table, required in REQUIRED_INDEX_COLUMNS.items():
        columns = {row[1] for row in engine.conn.execute(f"PRAGMA table_info({table})")}
        if not required.issubset(columns):
            raise sqlite3.DatabaseError("Incomplete index schema")
    definition = engine.conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='pots_fts'").fetchone()
    sql = definition[0] or "" if definition else ""
    if not re.match(r"^\s*CREATE\s+VIRTUAL\s+TABLE\s+pots_fts\s+USING\s+fts5\s*\(", sql, re.IGNORECASE):
        raise sqlite3.DatabaseError("Index search table is not FTS5")
    if _fts_has_external_content(sql):
        raise sqlite3.DatabaseError("Index search table must store its own rows")
    unindexed = {name for name in REQUIRED_INDEX_COLUMNS["pots_fts"]
                 if re.search(rf"(?:^|[\s,(])(?:{re.escape(name)}|[\"'`]{re.escape(name)}[\"'`]|\[{re.escape(name)}\])\s+UNINDEXED\b", sql, re.IGNORECASE)}
    if unindexed != {"pot_id", "lpa_code"}:
        raise sqlite3.DatabaseError("Index search columns are not fully indexed")
    if not _fts_rows_match_promoted_snapshot(engine, signature_before_open):
        raise sqlite3.DatabaseError("Index search table is incomplete")
    populated = engine.conn.execute("SELECT 1 FROM pots LIMIT 1").fetchone()
    metadata = engine.conn.execute("SELECT value FROM meta WHERE key='idf_json'").fetchone()
    if metadata is None or metadata[0] is None or not isinstance(engine.idf, dict) or (populated and not engine.idf) or any(
        not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
        for value in engine.idf.values()
    ):
        raise sqlite3.DatabaseError("Invalid index scoring metadata")

def _get_engine() -> LCCRetrievalEngine:
    if not DB_PATH.exists():
        raise HTTPException(
            status_code=503,
            detail=f"Search index not built yet at {DB_PATH}. Run `python scripts/daily_sync.py` first.",
        )
    engine = None
    try:
        signature_before_open = _index_file_signature(DB_PATH)
        engine = LCCRetrievalEngine(DB_PATH, consistent_snapshot=True)
        _validate_index_schema(engine, signature_before_open)
        return engine
    except (sqlite3.DatabaseError, ValueError, TypeError, OverflowError, RecursionError, OSError) as exc:
        if engine is not None:
            engine.close()
        raise HTTPException(status_code=503, detail="Search index is unavailable or not yet initialized.") from exc


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, description="Natural language query for a borough or across London")
    borough: Optional[str] = Field(None, description="Borough name or GSS code (e.g. 'Southwark' or 'E09000028')")
    funding_stream: Optional[str] = Field(None, description="S106 | Borough_CIL | Neighbourhood_CIL | S278")
    category: Optional[str] = None
    status: Optional[str] = Field(None, description="unallocated | allocated_unspent | secured_not_received | spent_in_year")
    max_clawback_months: Optional[float] = Field(None, ge=0)
    max_hotspot_dist_m: Optional[float] = Field(None, ge=0)
    top_k: int = Field(8, ge=1, le=25)


@app.get("/", include_in_schema=False)
def serve_ui():
    if not STANDALONE_UI_PATH.exists():
        raise HTTPException(status_code=404, detail="Standalone UI file not found.")
    return FileResponse(STANDALONE_UI_PATH, media_type="text/html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(
        content=FAVICON_SVG,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/api/health")
def health():
    eng = _get_engine()
    try:
        meta = dict(eng.conn.execute("SELECT key, value FROM meta WHERE key != 'idf_json'").fetchall())
        counts = dict(
            eng.conn.execute("SELECT compliance_status, COUNT(*) FROM lpas GROUP BY compliance_status").fetchall()
        )
        lpa_cols = {r[1] for r in eng.conn.execute("PRAGMA table_info(lpas)").fetchall()}
        has_pv = "pots_verified_for_search" in lpa_cols
        has_hl = "headline_needs_review" in lpa_cols
        quarantined_row = eng.conn.execute(
            "SELECT COUNT(*) FROM lpas WHERE needs_human_review = 1"
        ).fetchone()
        quarantined_count = int(quarantined_row[0]) if quarantined_row else 0
        fully_q_row = eng.conn.execute(
            "SELECT COUNT(*) FROM lpas WHERE needs_human_review = 1 AND COALESCE(pots_verified_for_search, 0) = 0"
            if has_pv
            else "SELECT COUNT(*) FROM lpas WHERE needs_human_review = 1"
        ).fetchone()
        fully_q_count = int(fully_q_row[0]) if fully_q_row else 0
        headline_q_row = (
            eng.conn.execute(
                "SELECT COUNT(*) FROM lpas WHERE COALESCE(headline_needs_review, 0) = 1 "
                "AND (needs_human_review = 0 OR COALESCE(pots_verified_for_search, 0) = 1)"
                if has_pv
                else "SELECT COUNT(*) FROM lpas WHERE COALESCE(headline_needs_review, 0) = 1 AND needs_human_review = 0"
            ).fetchone()
            if has_hl
            else (0,)
        )
        headline_q_count = int(headline_q_row[0]) if headline_q_row else 0
        return {
            "status": "ok",
            "db_path": str(DB_PATH),
            "built_at_utc": meta.get("built_at_utc"),
            "pots_indexed": int(meta.get("pot_count", 0)),
            "skipped_mcil": int(meta.get("skipped_mcil", 0)),
            "published_lpas": sum(counts.get(status, 0) for status in PUBLISHED_STATUSES),
            "quarantined_lpas": quarantined_count,
            "fully_quarantined_lpas": fully_q_count,
            "headline_quarantined_lpas": headline_q_count,
            "lpa_compliance_breakdown": counts,
        }
    finally:
        eng.close()


def _github_issue_url(title: str, body: str, labels: list[str] | None = None) -> str:
    params: dict[str, str] = {"title": title[:180], "body": body[:2000]}
    if labels:
        params["labels"] = ",".join(labels)
    return f"{GITHUB_ISSUES_NEW_URL}?{urlencode(params)}"


def _safe_http_url(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    cleaned = url.strip()
    if not cleaned:
        return None
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError:
        return None
    if parsed.scheme in ("http", "https") and parsed.hostname:
        return cleaned
    return None


def _extract_foi_check_info(code: str) -> tuple[str | None, str | None]:
    """Read webpage-check provenance strictly from verified FOI draft files (never manifest fetch timestamps)."""
    if re.fullmatch(r"[A-Za-z0-9-]+", code):
        draft_path = (FOI_DRAFTS_DIR / f"{code}_foi_draft.txt").resolve()
        if draft_path.parent == FOI_DRAFTS_DIR.resolve() and draft_path.is_file():
            text = draft_path.read_text(encoding="utf-8")
            match = _FOI_CHECK_RE.search(text)
            if match:
                return match.group("date"), " ".join(match.group("detail").split())
    return None, None


def _borough_open_data_metadata(lpa: dict[str, Any], flags: list[str]) -> dict[str, Any]:
    code = str(lpa.get("lpa_code") or "")
    name = str(lpa.get("lpa_name") or code)
    status = str(lpa.get("compliance_status") or "")
    src_url = _safe_http_url(lpa.get("source_url"))
    last_checked_date, last_checked_detail = _extract_foi_check_info(code)
    meta: dict[str, Any] = {
        "last_checked_date": last_checked_date,
        "last_checked_detail": last_checked_detail,
        "report_issue_url": _github_issue_url(
            f"Data issue: {name} ({code})",
            (
                f"Authority: {name} ({code})\n"
                f"Compliance status: {status}\n"
                f"Source URL: {src_url or 'N/A'}\n\n"
                "Please describe the issue (wrong figure, missing citation, classification error, or broken link):"
            ),
            ["data-quality"],
        ),
    }
    if status == "missing_2025_26":
        if last_checked_date and last_checked_detail:
            meta["status_caveat"] = f"Last checked {last_checked_date}: {last_checked_detail}."
        elif last_checked_date:
            meta["status_caveat"] = f"Last checked {last_checked_date}."
        else:
            meta["status_caveat"] = (
                "No verified 2025/26 Infrastructure Funding Statement is indexed yet for this authority."
            )
        meta["submit_source_issue_url"] = _github_issue_url(
            f"Source URL: {name} ({code}) 2025/26 IFS",
            (
                f"Authority: {name} ({code})\n"
                f"Last checked: {last_checked_date or 'Unknown'}\n\n"
                "Direct URL to the published 2025/26 Infrastructure Funding Statement (and any S106/CIL appendices):\n- "
            ),
            ["data-source"],
        )
    elif status != "legacy_transition" and (bool(lpa.get("needs_human_review")) or bool(lpa.get("headline_needs_review"))):
        verification_needed = flags or [
            "Reconcile reported Schedule 2 headline totals against the primary council PDF/DOCX/HTML source."
        ]
        meta["verification_needed"] = verification_needed
        if bool(lpa.get("pots_verified_for_search")):
            meta["status_caveat"] = (
                "Individual transport pots verified from council source; borough-wide Schedule 2 "
                "headline totals withheld pending council clarification."
            )
        elif not bool(lpa.get("needs_human_review")):
            meta["status_caveat"] = (
                "Borough-wide Schedule 2 headline totals withheld pending council clarification."
            )
        flag_lines = "\n".join(f"- {item}" for item in verification_needed[:5])
        meta["validate_issue_url"] = _github_issue_url(
            f"Validate quarantined report: {name} ({code})",
            (
                f"Authority: {name} ({code})\n"
                f"Official source URL: {src_url or 'N/A'}\n\n"
                f"Verification needed:\n{flag_lines}\n\n"
                "If you can help verify these rows against the official source, please paste the page number, table title, and verbatim wording/value below:"
            ),
            ["data-validation"],
        )
    return meta


@app.get("/api/boroughs")
def list_boroughs():
    eng = _get_engine()
    try:
        lpas = [dict(r) for r in eng.conn.execute("SELECT * FROM lpas ORDER BY lpa_name").fetchall()]
        hotspots_by_lpa: dict[str, list[dict]] = {}
        for r in eng.conn.execute("SELECT * FROM hotspots ORDER BY rank").fetchall():
            d = dict(r)
            hotspots_by_lpa.setdefault(d["lpa_code"], []).append(d)

        pot_stats = {
            r["lpa_code"]: {"pot_count": r["cnt"], "unspent_transport_gbp": r["total_amt"]}
            for r in eng.conn.execute(
                """
                SELECT lpa_code, COUNT(*) AS cnt,
                       COALESCE(SUM(CASE WHEN status IN ('unallocated', 'allocated_unspent') THEN amount_gbp ELSE 0 END), 0) AS total_amt
                FROM pots
                GROUP BY lpa_code
                """
            ).fetchall()
        }

        for b in lpas:
            raw_flags = b.pop("reconciliation_flags_json", None)
            flags: list[str] = []
            if isinstance(raw_flags, str) and raw_flags.strip():
                try:
                    parsed_flags = json.loads(raw_flags)
                    if isinstance(parsed_flags, list):
                        flags = [str(f) for f in parsed_flags]
                except json.JSONDecodeError:
                    pass
            b["reconciliation_flags"] = flags
            pots_verified = bool(b.get("pots_verified_for_search"))
            headline_q = bool(b.get("headline_needs_review") or b.get("needs_human_review"))
            b["pots_verified_for_search"] = pots_verified
            b["headline_quarantined"] = headline_q
            b["quarantined"] = bool(b.get("needs_human_review")) and not pots_verified
            if headline_q:
                b["unspent_borough_cil_gbp"] = None
                b["retained_s106_gbp"] = None
                b["mayoral_cil_excluded_gbp"] = None
            if b["quarantined"]:
                b["quarantine_caveat"] = "Quarantined / unverified pending human audit reconciliation"
            elif headline_q and not b["quarantined"]:
                b["quarantine_caveat"] = (
                    "Individual transport pots verified from council source; borough-wide Schedule 2 "
                    "headline totals withheld pending council clarification."
                    if pots_verified
                    else "Borough-wide Schedule 2 headline totals withheld pending council clarification."
                )
            st = pot_stats.get(b["lpa_code"], {"pot_count": 0, "unspent_transport_gbp": 0.0})
            b["indexed_transport_pots"] = st["pot_count"]
            # Never expose an unverified monetary total for a fully quarantined LPA.
            b["indexed_unspent_transport_gbp"] = 0.0 if b["quarantined"] else st["unspent_transport_gbp"]
            b["danger_hotspots"] = hotspots_by_lpa.get(b["lpa_code"], [])
            b.update(_borough_open_data_metadata(b, flags))
        return {"count": len(lpas), "boroughs": lpas}
    finally:
        eng.close()


def build_councillor_question_draft(results: list[dict[str, Any]]) -> str | None:
    """Build a question for a cited record without asserting a current balance."""
    if not results:
        return None
    questions = {
        "allocated_unspent": (
            "was reported as allocated but unspent.",
            "When is delivery planned, and does the commitment remain in place?",
        ),
        "unallocated": (
            "was reported as unallocated.",
            "What uses, if any, are eligible for this funding, and how could it be used?",
        ),
        "spent_in_year": (
            "was reported as spent.",
            "What was delivered with this expenditure, and when?",
        ),
        "secured_not_received": (
            "was reported as secured but not yet received.",
            "When and under what conditions does the council expect to collect this contribution?",
        ),
        "allocation_reported": (
            "was reported as allocated, but the source does not state whether it remained unspent at year end.",
            "What was delivered or is planned, and what is the current status of the allocation?",
        ),
        "unverified": (
            "was reported, but its status and remaining balance have not been verified.",
            "Can the council clarify the status and reconcile any remaining balance?",
        ),
    }
    eligible = []
    for result in results:
        if not isinstance(result, dict):
            continue
        citation = result.get("citation")
        if not isinstance(citation, dict):
            continue
        source_url = citation.get("source_url")
        page_number = citation.get("page_number")
        row_label = citation.get("verbatim_row_label")
        try:
            parsed_source_url = urlsplit(source_url.strip()) if isinstance(source_url, str) else None
            if parsed_source_url is not None:
                _ = parsed_source_url.port
        except ValueError:
            parsed_source_url = None
        page_text = str(page_number).strip() if isinstance(page_number, (str, int)) and not isinstance(page_number, bool) else ""
        try:
            valid_page = page_text.isdecimal() and int(page_text) > 0
        except ValueError:
            valid_page = False
        valid_citation = (
            parsed_source_url is not None
            and parsed_source_url.scheme in ("http", "https")
            and bool(parsed_source_url.hostname)
            and isinstance(source_url, str)
            and not any(character.isspace() for character in source_url)
            and not any(unicodedata.category(character) == "Cc" for character in source_url)
            and valid_page
            and isinstance(row_label, str)
            and bool(row_label.strip())
        )
        amount = result.get("amount_gbp")
        valid_amount = amount is None or (
            type(amount) is int or (type(amount) is float and math.isfinite(amount))
        )
        status = result.get("status")
        lpa_name = result.get("lpa_name")
        if isinstance(lpa_name, str) and lpa_name.strip() and isinstance(status, str) and status in questions and valid_citation and valid_amount:
            eligible.append(result)
    if not eligible:
        return None
    target = next((r for r in eligible if r.get("status") in ("unallocated", "allocated_unspent")), eligible[0])
    citation = target["citation"]
    status_text = questions.get(str(target.get("status") or ""))
    if not status_text:
        return None

    year = target.get("reporting_year")
    year_text = f" for {year}" if year else ""
    source_url = citation["source_url"].strip()
    page_number = citation["page_number"].strip() if isinstance(citation["page_number"], str) else citation["page_number"]
    row_label = citation["verbatim_row_label"].strip()
    stream = str(target.get("funding_stream") or "").replace("_", " ")
    amount = target.get("amount_gbp")
    amount_text = f"£{Decimal(str(amount)).normalize():,f} in " if amount is not None else ""
    funding = f"{amount_text}{stream + ' ' if stream else ''}funding"
    expiry = target.get("clawback_expiry_date")
    deadline_note = f"The record lists a clawback expiry date of {expiry}. " if expiry else ""
    raw_hotspot = target.get("nearest_hotspot")
    hotspot = raw_hotspot if isinstance(raw_hotspot, dict) else {}
    raw_distance_m = hotspot.get("distance_m")
    max_reasonable_distance_m = 100_000
    distance_m: int | float | None
    if type(raw_distance_m) is int and 0 <= raw_distance_m <= max_reasonable_distance_m:
        distance_m = raw_distance_m
    elif (
        type(raw_distance_m) is float
        and math.isfinite(raw_distance_m)
        and 0 <= raw_distance_m <= max_reasonable_distance_m
    ):
        distance_m = raw_distance_m
    else:
        distance_m = None
    hotspot_note = (
        f"The index places this record about {round(distance_m)}m from LCC Danger Hotspot "
        f"'{hotspot.get('name') or 'nearest'}'. "
        if distance_m is not None and math.isfinite(distance_m)
        else ""
    )
    return (
        f"According to {target['lpa_name']}'s Infrastructure Funding Statement{year_text}, "
        f"{funding} recorded in row '{row_label}' {status_text[0]} {status_text[1]} "
        f"{deadline_note}"
        f"{hotspot_note}"
        f"Source: {source_url}; page {page_number}; row: {row_label}."
    )


def _finding_tokens(result: dict[str, Any]) -> tuple[str, str]:
    """Identify a cited row independently of its index ordinal, and version its evidence."""
    citation = result.get("citation") or {}
    identity = [
        result.get("lpa_code"), result.get("funding_stream"),
        result.get("category"), result.get("planning_ref"), result.get("site_address"),
        citation.get("source_url"), citation.get("page_number"), citation.get("table_ref"),
        citation.get("verbatim_row_label"),
    ]
    evidence = identity + [
        result.get("lpa_name"), result.get("status"), result.get("amount_gbp"), result.get("postcode"),
        result.get("ward"), result.get("clawback_expiry_date"), result.get("description"),
        result.get("nearest_hotspot"),
    ]

    def digest(value: list[Any]) -> str:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    return digest(identity), digest(evidence)


def _decorate_finding(result: dict[str, Any]) -> None:
    if result.get("status") == "unverified":
        result["data_quality_caveat"] = (
            "Unverified in-year or gross-allocation figure; not established as available at year end."
        )
    result["share_identity"], result["share_revision"] = _finding_tokens(result)


def _finding_from_row(row: dict[str, Any]) -> dict[str, Any]:
    today = dt.date.today()
    result: dict[str, Any] = {
        key: row.get(key)
        for key in (
            "pot_id", "lpa_code", "lpa_name", "funding_stream", "category", "status",
            "amount_gbp", "planning_ref", "site_address", "postcode", "ward",
            "clawback_expiry_date", "description",
        )
    }
    result["clawback_months_left"] = months_until(row.get("clawback_expiry_date"), today)
    result["clawback_state"] = _deadline_state(row.get("clawback_expiry_date"), today)
    result["nearest_hotspot"] = (
        {
            "id": row["nearest_hotspot_id"],
            "name": row["nearest_hotspot_name"],
            "distance_m": row["nearest_hotspot_dist_m"],
        }
        if row.get("nearest_hotspot_id")
        else None
    )
    result["citation"] = {
        key: row.get(key)
        for key in ("source_url", "page_number", "table_ref", "verbatim_row_label")
    }
    _decorate_finding(result)
    return result


@app.post("/api/search")
def search_pots(req: SearchRequest):
    eng = _get_engine()
    try:
        out = eng.search(
            query=req.query,
            borough=req.borough,
            funding_stream=req.funding_stream,
            category=req.category,
            status=req.status,
            max_clawback_months=req.max_clawback_months,
            max_hotspot_dist_m=req.max_hotspot_dist_m,
            top_k=req.top_k,
        )
        for result in out["results"]:
            _decorate_finding(result)
            cit = result.get("citation") or {}
            result["report_issue_url"] = _github_issue_url(
                f"Data issue: {result.get('lpa_name')} {result.get('pot_id')}",
                (
                    f"Authority: {result.get('lpa_name')} ({result.get('lpa_code')})\n"
                    f"Pot ID: {result.get('pot_id')}\n"
                    f"Source URL: {cit.get('source_url') or 'N/A'}\n"
                    f"Page: {cit.get('page_number') or 'N/A'}\n"
                    f"Verbatim row: {cit.get('verbatim_row_label') or 'N/A'}\n\n"
                    "Please describe the issue with this record:"
                ),
                ["data-quality"],
            )
            record_draft = build_councillor_question_draft([result])
            if record_draft:
                result["councillor_question_draft"] = record_draft
        if out.get("lpa_code"):
            lpa_row = eng.resolve_borough(out["lpa_code"])
            if lpa_row:
                raw_flags = list(out.get("reconciliation_flags") or [])
                if not raw_flags:
                    raw_json = lpa_row.get("reconciliation_flags_json")
                    if isinstance(raw_json, str) and raw_json.strip():
                        try:
                            parsed = json.loads(raw_json)
                            if isinstance(parsed, list):
                                raw_flags = [str(f) for f in parsed]
                        except json.JSONDecodeError:
                            pass
                out.update(_borough_open_data_metadata(lpa_row, raw_flags))
                if out.get("abstained") and lpa_row.get("source_url"):
                    safe_src = _safe_http_url(lpa_row.get("source_url"))
                    if safe_src:
                        out["source_url"] = safe_src
        draft = build_councillor_question_draft(out.get("results") or [])
        if draft:
            out["councillor_question_draft"] = draft
        return out
    finally:
        eng.close()


@app.get("/api/findings/{identity}")
def get_shared_finding(identity: str, revision: str, authority: str, stream: str):
    """Resolve a stable public finding link independently of pot_id/rank order (#175)."""
    if not re.fullmatch(r"[0-9a-f]{64}", identity) or not re.fullmatch(r"[0-9a-f]{64}", revision):
        raise HTTPException(status_code=422, detail="This finding link is invalid.")
    if len(authority) > 32 or len(stream) > 32:
        raise HTTPException(status_code=422, detail="This finding link is invalid.")
    eng = _get_engine()
    try:
        lpa = eng.resolve_borough(authority)
        if not lpa or lpa["lpa_code"] != authority:
            raise HTTPException(status_code=404, detail="The authority in this link is no longer available.")
        if lpa["compliance_status"] not in ("published_on_time", "published_late", "published_date_unknown"):
            raise HTTPException(
                status_code=410,
                detail="The report for this authority is not verified by the tracker or is a legacy record; this finding is unavailable.",
            )
        if int(lpa.get("needs_human_review") or 0) == 1 and int(lpa.get("pots_verified_for_search") or 0) == 0:
            raise HTTPException(status_code=410, detail="This finding's figures are withheld while under review.")
        rows = eng.conn.execute(
            "SELECT * FROM pots WHERE lpa_code = ? AND funding_stream = ?",
            (authority, stream),
        ).fetchall()
        matching = [
            hit
            for hit in (_finding_from_row(dict(row)) for row in rows)
            if hit["share_identity"] == identity
        ]
        if not matching:
            raise HTTPException(
                status_code=404,
                detail="This finding is no longer available, or its identifying evidence has changed. Run a new search and review the source.",
            )
        exact = [hit for hit in matching if hit["share_revision"] == revision]
        if len(exact) != 1:
            raise HTTPException(
                status_code=409,
                detail="This finding's evidence has changed or is ambiguous. Run a new search and review the source.",
            )
        return {"result": exact[0]}
    finally:
        eng.close()


@app.get("/api/boroughs/{lpa_code}/foi")
def generate_foi(lpa_code: str):
    eng = _get_engine()
    try:
        lpa = eng.resolve_borough(lpa_code)
        if not lpa:
            raise HTTPException(status_code=404, detail=f"Unknown LPA code: {lpa_code}")
        code = lpa["lpa_code"]
        name = lpa["lpa_name"]
        foi_source = "generic_template"
        draft = ""
        if lpa["compliance_status"] == "missing_2025_26":
            draft_path = (FOI_DRAFTS_DIR / f"{code}_foi_draft.txt").resolve()
            if (
                draft_path.parent == FOI_DRAFTS_DIR.resolve()
                and draft_path.is_file()
            ):
                draft = draft_path.read_text(encoding="utf-8").strip()
                if draft:
                    foi_source = "tailored_draft"
        if not draft:
            draft = f"""Subject: Freedom of Information / EIR Request — 2025/26 Infrastructure Funding Statement & Unspent S106/CIL Transport Contributions ({name})

Dear Freedom of Information Officer ({name}),

Under the Freedom of Information Act 2000 and the Environmental Information Regulations 2004, and with reference to the Council's statutory duty under Regulation 121A of the Community Infrastructure Levy Regulations 2010 (as amended) to publish an Infrastructure Funding Statement for 2025/26 by 31 December 2026, please provide the following information in machine-readable format (CSV or XLSX):

1. A copy of (or direct public URL to) {name}'s published 2025/26 Infrastructure Funding Statement (Schedule 2 Paragraph 1 Borough CIL summary and Paragraph 3 Section 106 summary, excluding Mayoral CIL).
2. A line-item schedule of all unallocated and allocated-but-unspent Section 106 contributions held as of 31 March 2026 earmarked for transport, highways, cycling, walking, Healthy Streets, or public realm, including: planning reference, site address/postcode, amount held (£), and contractual clawback/expiry date.
3. Current unspent Neighbourhood CIL (NCIL) balances by ward and the dates of the next public community bidding window.

Yours faithfully,
[Local LCC Borough Group Coordinator — {name}]
""".strip()
        raw_flags_json = lpa.get("reconciliation_flags_json")
        foi_flags: list[str] = []
        if isinstance(raw_flags_json, str) and raw_flags_json.strip():
            try:
                parsed_foi_flags = json.loads(raw_flags_json)
                if isinstance(parsed_foi_flags, list):
                    foi_flags = [str(f) for f in parsed_foi_flags]
            except json.JSONDecodeError:
                pass
        return {
            "lpa_code": code,
            "lpa_name": name,
            "compliance_status": lpa["compliance_status"],
            "foi_source": foi_source,
            "foi_draft": draft,
            **_borough_open_data_metadata(lpa, foi_flags),
        }
    finally:
        eng.close()


@app.get("/api/map")
def map_data(include_unverified: bool = False):
    eng = _get_engine()
    try:
        lpa_cols = {r[1] for r in eng.conn.execute("PRAGMA table_info(lpas)").fetchall()}
        pots_verified_or = " OR COALESCE(l.pots_verified_for_search, 0) = 1" if "pots_verified_for_search" in lpa_cols else ""
        pot_rows = eng.conn.execute(
            f"""
            SELECT p.pot_id, p.lpa_code, p.lpa_name, p.funding_stream, p.category, p.status,
                   p.amount_gbp, p.site_address, p.ward, p.postcode, p.lat, p.lon,
                   p.nearest_hotspot_id, p.nearest_hotspot_name, p.nearest_hotspot_dist_m,
                   p.description, p.source_url, p.page_number, p.table_ref, p.verbatim_row_label,
                   l.compliance_status
            FROM pots AS p
            JOIN lpas AS l ON l.lpa_code = p.lpa_code
            WHERE (l.needs_human_review = 0{pots_verified_or})
              AND l.compliance_status IN ('published_on_time', 'published_late', 'published_date_unknown')
            ORDER BY p.amount_gbp DESC
            """
        ).fetchall()
        records = []
        for r in pot_rows:
            if r["status"] in ("unverified", "allocation_reported") and not include_unverified:
                continue
            record: dict[str, Any] = {
                "pot_id": r["pot_id"],
                "lpa_code": r["lpa_code"],
                "lpa_name": r["lpa_name"],
                "funding_stream": r["funding_stream"],
                "category": r["category"],
                "status": r["status"],
                "amount_gbp": r["amount_gbp"],
                "site_address": r["site_address"],
                "ward": r["ward"],
                "postcode": r["postcode"],
                "lat": r["lat"],
                "lon": r["lon"],
                "nearest_hotspot_id": r["nearest_hotspot_id"],
                "nearest_hotspot_name": r["nearest_hotspot_name"],
                "nearest_hotspot_dist_m": r["nearest_hotspot_dist_m"],
                "description": r["description"],
                "citation": {
                    "source_url": r["source_url"],
                    "page_number": r["page_number"],
                    "table_ref": r["table_ref"],
                    "verbatim_row_label": r["verbatim_row_label"],
                },
            }
            if r["status"] in ("unverified", "allocation_reported"):
                record["data_quality_caveat"] = (
                    "This record's remaining balance or eligibility has not been established; "
                    "verify against the official council source before citing."
                )
            records.append(record)
        pots = [rec for rec in records if rec["lat"] is not None and rec["lon"] is not None]
        hs_rows = eng.conn.execute(
            """
            SELECT id, rank, name, lpa_code, borough, lat, lon, fatal, serious, slight, period
            FROM hotspots
            ORDER BY rank
            """
        ).fetchall()
        hotspots = [dict(r) for r in hs_rows]
        return {
            "counts": {
                "records": len(records),
                "geocoded_pots": len(pots),
                "unmapped_records": len(records) - len(pots),
                "hotspots": len(hotspots),
            },
            "pots": pots,
            "records": records,
            "hotspots": hotspots,
        }
    finally:
        eng.close()


@app.get("/api/changes")
def daily_changes():
    runs = json.loads(CHANGELOG_PATH.read_text(encoding="utf-8")) if CHANGELOG_PATH.exists() else []
    if not isinstance(runs, list):
        runs = []

    def run_timestamp(run: Any) -> float:
        if not isinstance(run, dict):
            return float("-inf")
        raw = run.get("run_at_utc") or run.get("promoted_at_utc") or run.get("timestamp_utc") or run.get("built_at_utc")
        if not isinstance(raw, str):
            return float("-inf")
        try:
            parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.timestamp()
        except (OverflowError, OSError, ValueError):
            return float("-inf")

    runs = sorted(runs, key=run_timestamp, reverse=True)

    refresh_status = None
    runtime_status = os.environ.get("LCC_REFRESH_STATUS")
    if runtime_status and runtime_status not in {"running", "completed", "failed", "interrupted"}:
        refresh_status = {"status": "unknown", "reason": "invalid_runtime_status"}
    elif runtime_status:
        refresh_status = {"status": runtime_status}
        if os.environ.get("LCC_REFRESH_STATUS_SOURCE") == "scheduled_workflow":
            refresh_status["source"] = "scheduled_workflow"
        for environment_key, status_key in (
            ("LCC_REFRESH_STARTED_AT_UTC", "started_at_utc"),
            ("LCC_REFRESH_FINISHED_AT_UTC", "finished_at_utc"),
        ):
            value = os.environ.get(environment_key)
            if value:
                refresh_status[status_key] = value
        if runtime_status == "failed":
            failure_type = os.environ.get("LCC_REFRESH_FAILURE_TYPE", "ScheduledWorkflowFailure")
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", failure_type):
                refresh_status["failure_type"] = failure_type
    elif REFRESH_STATUS_PATH.exists():
        try:
            parsed_status = json.loads(REFRESH_STATUS_PATH.read_text(encoding="utf-8"))
            refresh_status = parsed_status if isinstance(parsed_status, dict) else {"status": "unknown"}
        except (OSError, json.JSONDecodeError):
            refresh_status = {"status": "unknown", "reason": "unreadable"}
    return {"runs": runs, "refresh_status": refresh_status}

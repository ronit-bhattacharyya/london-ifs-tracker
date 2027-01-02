#!/usr/bin/env python3
"""
Stage 2 Validator & Reconciliation Gate for London LPA 2025/26 IFS JSON files.

Validates every /parsed/{lpa_code}.json against config/ifs_schema.json and runs:
  1. Citation completeness check (every non-null monetary figure must cite URL, page, verbatim row)
  2. Mayoral CIL exclusion guard (MCIL must never be mixed into spendable borough pots)
  3. Reg 121A Schedule 2 statutory invariants & 4% MCIL admin coincidence detector (H1.1)
  4. Optional raw-document SHA-256, verbatim numeric presence & editorial-label verification (H1.2)
  5. Reporting-basis vs phrasing linter (`in_year` vs `cumulative` & mixed-basis sums) (H1.3)
  6. Cross-pot lifecycle & double-counting detector (H1.4)
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from bisect import bisect_left, bisect_right
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse, urlsplit

if __package__:
    from .city_s106_exception import city_s106_exception_key
    from .extraction.pagination import extract_html_sections_with_meta
else:
    from city_s106_exception import city_s106_exception_key
    from extraction.pagination import extract_html_sections_with_meta

if TYPE_CHECKING:
    from collections.abc import Callable

    DEFAULT_RAW_DIR: Path
    is_verified_main_ifs_source: Callable[..., bool]
    load_manifest: Callable[[Path], dict[str, Any]]
    load_primary_domains: Callable[..., dict[str, str]]
    publication_timing_error: Callable[[Any, Any, Any], str | None]
else:
    _provenance = importlib.import_module(
        f"{__package__}.publication_provenance" if __package__ else "publication_provenance"
    )
    DEFAULT_RAW_DIR = _provenance.DEFAULT_RAW_DIR
    is_verified_main_ifs_source = _provenance.is_verified_main_ifs_source
    load_manifest = _provenance.load_manifest
    load_primary_domains = _provenance.load_primary_domains
    publication_timing_error = _provenance.publication_timing_error

try:
    import jsonschema
except ImportError:
    jsonschema = None

try:
    import pypdfium2 as pdfium
except ImportError:
    pdfium = None

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None  # type: ignore[misc,assignment]

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

try:
    _ocr = importlib.import_module("scripts.extraction.ocr_pages")
    _sl = importlib.import_module("scripts.extraction.semantic_linter")
except ImportError:
    _ocr = importlib.import_module("extraction.ocr_pages")
    _sl = importlib.import_module("extraction.semantic_linter")
lint_record_anomalies = _sl.lint_record_anomalies

try:
    _tc = importlib.import_module("scripts.extraction.table_cells")
except ImportError:
    _tc = importlib.import_module("extraction.table_cells")
load_cells_for_document = _tc.load_cells_for_document
verify_cell_citation = _tc.verify_cell_citation

MCIL_FORBIDDEN_KEYWORDS = (
    "mayoral cil",
    "mcil",
    "mcil1",
    "mcil2",
    "crossrail",
    "elizabeth line cil",
)

# Normalized dash variants for TfL pass-through / remittance wording (leaves generic "TfL" allowed)
DASH_VARIANTS_RE = re.compile(r"[\u2010-\u2015\u2212]")
MATH_MINUS_RE = re.compile(r"[\u2010-\u2012\u2212]")
TFL_PASSTHROUGH_RE = re.compile(
    r"\b(?:tfl(?:\s+(?:cil|levy))?\s+pass\s*-?\s*through"
    r"|pass\s*-?\s*through(?:\s+(?:payment|remittance|transfer|receipts?|funds?|monies|amounts?))?\s+(?:to|for|from)\s+tfl"
    r"|cil\s+(?:remitted|remittance|paid|passed)\s+to\s+tfl)\b",
    re.IGNORECASE,
)

# Fail-closed MCIL contradiction detector: flags any MCIL/TfL pass-through mention unless unambiguously excluded
_MCIL_TERM_RE = re.compile(
    r"(?<!non-)(?<!non\s)\b(?:mayoral\s+(?:cil|community\s+infrastructure\s+levy)|mcil\d?"
    r"|crossrail|elizabeth\s+line"
    r"|tfl(?:\s+(?:cil|levy))?\s+pass\s*-?\s*through"
    r"|pass\s*-?\s*through(?:\s+(?:payment|remittance|transfer|receipts?|funds?|monies|amounts?))?\s+(?:to|for|from)\s+tfl"
    r"|cil\s+(?:remitted|remittance|paid|passed)\s+to\s+tfl)\b",
    re.IGNORECASE,
)
_MCIL_PROJECT_DESCRIPTOR_RE = re.compile(
    r"^\s+(?:stations?|cycle|cycling|bike|footbridge|bridge|access|plaza|public\s+realm|interchange|highway|junction)\b",
    re.IGNORECASE,
)
_MCIL_AUTHORITY_RE = (
    r"(?:the\s+)?(?:mayor(?:al\s+authority)?|tfl|transport\s+for\s+london|gla|greater\s+london\s+authority)"
)
_MCIL_DIRECT_FINANCIAL_CONTEXT_RE = re.compile(
    rf"\b(?:mayoral|levy|surcharges?|receipts?|revenue|income|remitt(?:ed|ance|ances)|transfers?|pass\s*-?\s*through"
    rf"|(?:to|from)\s+(?:tfl|transport\s+for\s+london)|contributions?\s+from"
    rf"|(?:collected|received|remitted|paid)\s+(?:for|to|from|on\s+behalf\s+of)\s+{_MCIL_AUTHORITY_RE}"
    rf"|(?:money|monies|funds?|payments?|amounts?)\s+payable\s+to\s+{_MCIL_AUTHORITY_RE}"
    rf"|on\s+behalf\s+of\s+{_MCIL_AUTHORITY_RE})\b",
    re.IGNORECASE,
)
_MCIL_PROJECT_FINANCIAL_CONTEXT_RE = re.compile(
    r"\b(?:allocations?|contributions?|fund(?:s|ing)?|payments?|grants?|amounts?|charges?|fees?|(?<!borough )cil)\b",
    re.IGNORECASE,
)
_MCIL_CLAUSE_BOUNDARY_RE = re.compile(r";|\n|(?<!\bexcl)\.(?!\d)", re.IGNORECASE)
_COORD_BCIL_MCIL_RE = re.compile(r"\bborough(?:\s+cil)?\s*(?:and|&|\+|/)\s*(?:mayoral\s+(?:cil|community\s+infrastructure\s+levy)|mcil\d?)\b", re.IGNORECASE)
_UNAMB_NEG_BEFORE_RE = re.compile(
    r"(?:^|[\s.;:,()])(?:does\s+not\s+(?:currently\s+)?include|not\s+including|without(?:\s+any)?|exclud(?:e|es|ing)(?:\s+(?:all|any|the))?|exclusive\s+of(?:\s+(?:all|any|the))?|excl\.?(?:\s+(?:all|any|the))?)\s*$",
    re.IGNORECASE,
)
_UNAMB_NEG_AFTER_RE = re.compile(r"^\s*(?:is\s+)?(?:excluded|excl\.?|not\s+(?:included|part\s+of))\b", re.IGNORECASE)
_UNAMBIG_EXCLUSION_CONTRADICTION_RE = re.compile(
    r"\b(?:partially|partly|not(?:\s+fully)?)\s+(?:exclud\w*|exclusive\s+of)\b"
    r"|\bdoes\s+not\s+exclude\b|\bnot\s+only\b"
    r"|\bbut\s+(?:is\s+|are\s+)?(?:also\s+)?included\b",
    re.IGNORECASE,
)
_MCIL_RELATIVE_INCLUSION_RE = re.compile(
    r"\b(?:(?:which|that)\s+(?:(?:is|are|remains?|still)\s+)?included|which\s+continues\s+to\s+be\s+included)",
    re.IGNORECASE,
)
_MCIL_CROSS_CLAUSE_INCLUSION_RE = re.compile(
    r"\s*(?:(?:however|though|although|yet|but|note|in\s+fact)[,:]?\s+){0,2}"
    r"(?:it|that|this|they|these|those|(?:its|their)\s+(?:receipts?|funds?|monies|amounts?|contributions?|levy)|the\s+(?:above|latter|levy))"
    r"\s+(?:(?:is|are|was|were|remains?|still|also|partially|continues?\s+to\s+be)\s+){1,4}"
    r"(?:included|counted|retained|part\s+of\b|in\s+(?:this|the)\s+(?:pot|total|figure|amount|balance|receipts?|borough\s+cil)\b)",
    re.IGNORECASE,
)
_MCIL_PARENTHETICAL_INCLUSION_RE = re.compile(
    r"\(\s*(?:it|this|that|they|these|those)\s+(?:(?:is|are|was|were|remains?|still|also)\s+){1,3}included\b",
    re.IGNORECASE,
)


def _exclusion_contradiction_positions(text: str, offset: int = 0) -> list[int]:
    positions = [offset + match.start() for match in _UNAMBIG_EXCLUSION_CONTRADICTION_RE.finditer(text)]
    positions.extend(
        offset + match.start()
        for match in _MCIL_RELATIVE_INCLUSION_RE.finditer(text)
        if not re.search(r"\binterest\s*$", text[max(0, match.start() - 24) : match.start()], re.IGNORECASE)
    )
    return sorted(positions)


def _last_cross_clause_inclusion(text: str, boundaries: list[tuple[int, int]]) -> int:
    for i in range(len(boundaries) - 1, -1, -1):
        if _MCIL_CROSS_CLAUSE_INCLUSION_RE.match(text, boundaries[i][1]):
            return i
    return -1


def _is_unambiguously_excluded(
    text: str,
    start: int,
    end: int,
    clause_end: int,
    contradiction_positions: list[int],
    has_later_inclusion: bool = False,
) -> bool:
    prefix, tail = text[max(0, start - 45) : start], text[end : min(clause_end, end + 80)]
    if _UNAMBIG_EXCLUSION_CONTRADICTION_RE.search(prefix + " " + tail[:80]) or bisect_left(
        contradiction_positions, end
    ) < len(contradiction_positions):
        return False
    if re.match(r"^\s*(?:only\s+)?(?:in\s+part|partially|partly)\b", tail, re.IGNORECASE):
        return False
    if re.search(r"^\s*(?:is\s+)?(?:not\s+excluded|(?:excluded|excl\.?|not\s+included)\s+(?:in\s+part|partially|partly|(?:from|in)\s+(?!this\s+(?:pot|total|amount|figure)\b)))\b", tail, re.IGNORECASE):
        return False
    if re.match(r"^\s*(?:(?:is|are|remains?|still)\s+)?included\s+in\s+(?:this|the)\b", tail, re.IGNORECASE):
        return False
    if _MCIL_PARENTHETICAL_INCLUSION_RE.search(tail[:80]):
        return False
    if has_later_inclusion:
        return False
    if _UNAMB_NEG_BEFORE_RE.search(prefix):
        return True
    return bool(_UNAMB_NEG_AFTER_RE.search(tail))


def _has_mcil_inclusion_contradiction(label: str) -> bool:
    norm = DASH_VARIANTS_RE.sub("-", label)
    if _COORD_BCIL_MCIL_RE.search(norm):
        return True
    boundaries = [(m.start(), m.end()) for m in _MCIL_CLAUSE_BOUNDARY_RE.finditer(norm)]
    last_reversal = _last_cross_clause_inclusion(norm, boundaries)
    clause_contexts: dict[int, tuple[bool, bool]] = {}
    contradiction_contexts: dict[int, list[int]] = {}
    boundary_index = 0
    clause_start = 0
    for m in _MCIL_TERM_RE.finditer(norm):
        while boundary_index < len(boundaries) and boundaries[boundary_index][1] <= m.start():
            clause_start = boundaries[boundary_index][1]
            boundary_index += 1
        clause_end = boundaries[boundary_index][0] if boundary_index < len(boundaries) else len(norm)
        if _is_nonfinancial_project_reference(
            norm, m.start(), m.end(), clause_start, clause_end, boundary_index, clause_contexts
        ):
            continue
        if boundary_index not in contradiction_contexts:
            clause_text = norm[clause_start:clause_end]
            contradiction_contexts[boundary_index] = _exclusion_contradiction_positions(clause_text, clause_start)
        if not _is_unambiguously_excluded(
            norm, m.start(), m.end(), clause_end, contradiction_contexts[boundary_index],
            boundary_index == last_reversal,
        ):
            return True
    return False


def _is_borough_cil_funding_match(
    clause_text: str, rel_start: int, rel_end: int, has_borough_cil_for: bool | None = None
) -> bool:
    before = clause_text[max(0, rel_start - 40) : rel_start]
    after = clause_text[rel_end : rel_end + 100]
    if (
        re.search(r"\bborough\s+cil\s+$", before, re.IGNORECASE)
        and not re.match(r"^\s+from\b", after, re.IGNORECASE)
    ):
        return True
    if clause_text[rel_start:rel_end].casefold() not in {"fund", "funds", "funding"}:
        return False
    if has_borough_cil_for is None:
        has_borough_cil_for = bool(re.search(r"\bborough\s+cil\s+for\b", clause_text, re.IGNORECASE))
    return bool(
        re.match(r"^\s+(?:from|via|through)\s+borough\s+cil\b", after, re.IGNORECASE)
        or (
            re.search(r"\bwith\s+$", before, re.IGNORECASE)
            and re.match(r"^\s+of\b", after, re.IGNORECASE)
            and has_borough_cil_for
        )
    )


def _is_nonfinancial_project_reference(
    text: str,
    start: int,
    end: int,
    clause_start: int,
    clause_end: int,
    clause_index: int,
    clause_contexts: dict[int, tuple[bool, bool]],
) -> bool:
    if text[start:end].casefold() not in {"crossrail", "elizabeth line"}:
        return False
    if not _MCIL_PROJECT_DESCRIPTOR_RE.match(text[end : end + 80]):
        return False

    if clause_index not in clause_contexts:
        clause_text = text[clause_start:clause_end]
        has_direct_financial_context = bool(_MCIL_DIRECT_FINANCIAL_CONTEXT_RE.search(clause_text))
        has_borough_cil_for = bool(re.search(r"\bborough\s+cil\s+for\b", clause_text, re.IGNORECASE))
        project_financial_spans = [
            (match.start(), match.end())
            for match in _MCIL_PROJECT_FINANCIAL_CONTEXT_RE.finditer(clause_text)
        ]
        has_safe_project_funding = all(
            _is_borough_cil_funding_match(clause_text, span_start, span_end, has_borough_cil_for)
            for span_start, span_end in project_financial_spans
        )
        clause_contexts[clause_index] = (has_direct_financial_context, has_safe_project_funding)
    has_direct_financial_context, has_safe_project_funding = clause_contexts[clause_index]
    if has_direct_financial_context:
        return False
    return has_safe_project_funding

# H1.2: Bracketed editorial commentary / formulas forbidden inside verbatim_row_label
EDITORIAL_LABEL_RE = re.compile(
    r"(\[[^\]]*\]|\bNOTE\s*:|\bderived\s+prior[- ]only\b)",
    re.IGNORECASE,
)

# H1.3: Phrasing that denotes an in-year flow rather than a cumulative all-years balance
IN_YEAR_PHRASING_RE = re.compile(
    r"("
    r"during\s+(?:the\s+)?(?:reported\s+year|reporting\s+year|reporting\s+period|2025/(?:20)?26)"
    r"|of\s+this\s+amount"
    r"|allocations?\s+made\s+in\s+2025/(?:20)?26"
    r"|allocated\s+(?:and\s+unspent\s+|but\s+not\s+spent\s+)?in\s+2025/(?:20)?26"
    r"|allocated\s*\(unspent\)\s*in\s+2025/(?:20)?26"
    r"|unspent\s+in\s+2025/(?:20)?26"
    r")",
    re.IGNORECASE,
)

MIXED_BASIS_NOTE_RE = re.compile(
    r"(in[- ]?yr|in[- ]?year).*(\+|plus)|(unallocated|prior).*(\+|plus).*(in[- ]?yr|in[- ]?year|allocated\s+in\s+2025)",
    re.IGNORECASE,
)

# H1.4: Generic aggregate covenant row names & legacy flow-table names
AGGREGATE_POT_LABELS = {
    "highways",
    "transport",
    "public realm",
    "sustainable transport",
    "transport and public realm",
    "highways and transport",
    "highways and transport related",
}

FLOW_OR_GROSS_TABLE_RE = re.compile(
    r"(\bs106\s+received\b|\breceipts\s+in\s+2025/(?:20)?26\b|\ballocated\s+to\s+projects\s+in\s+2025/(?:20)?26\b)",
    re.IGNORECASE,
)

OOXML_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _amt(obj: Any) -> float | None:
    if isinstance(obj, dict) and obj.get("amount_gbp") is not None:
        return float(obj["amount_gbp"])
    return None


def _check_citation(obj: dict[str, Any], path: str, errors: list[str]) -> None:
    amount = obj.get("amount_gbp")
    cit = obj.get("citation") or {}
    if amount is not None:
        if not cit.get("source_url"):
            errors.append(f"{path}: missing citation.source_url for amount {amount}")
        if cit.get("page_number") in (None, ""):
            errors.append(f"{path}: missing citation.page_number for amount {amount}")
        if not cit.get("verbatim_row_label"):
            errors.append(f"{path}: missing citation.verbatim_row_label for amount {amount}")


def _normalize_pot_project_name(pot: dict[str, Any]) -> str:
    cit = pot.get("citation") or {}
    raw = str(cit.get("verbatim_row_label") or pot.get("description") or "").strip()
    s = re.sub(r"^\s*\d+\.\s*", " ", raw)
    s = re.sub(r"£[\d,.]+(?:\s*m)?", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\((?:s106|scil|ncil|cil|allocated|unallocated)\)", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:allocated|unallocated|spent|expenditure|2025/(?:20)?26)\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bhangers\b", "hangars", s, flags=re.IGNORECASE)
    s = re.sub(r"[^a-z0-9]+", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def _resolve_raw_path(local_path_str: str, raw_dir: Path) -> Path:
    lp = Path(local_path_str)
    root = raw_dir.resolve()
    if lp.is_absolute():
        candidate = lp.resolve()
    elif lp.parts and lp.parts[0].lower() == "raw":
        candidate = (root / Path(*lp.parts[1:])).resolve()
    else:
        candidate = (root / lp).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"raw source path escapes configured raw directory: {local_path_str}") from exc
    return candidate


def extract_docx_pages_with_table_breaks(docx_path: Path) -> dict[int, str]:
    """Extract 1-based pages from DOCX XML counting breaks inside both <w:p> and <w:tbl>."""
    with zipfile.ZipFile(docx_path) as zf:
        if sum(info.file_size for info in zf.infolist()) > 200 * 1024 * 1024:
            raise ValueError("DOCX expanded contents exceed 200 MiB limit")
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    body = root.find(f"{OOXML_W_NS}body")
    if body is None:
        return {1: ""}

    pages: dict[int, list[str]] = {1: []}
    cur_page = 1
    prev_was_explicit_br = False

    def _walk(elem: ET.Element) -> None:
        nonlocal cur_page, prev_was_explicit_br
        tag = elem.tag
        if tag == f"{OOXML_W_NS}br" and elem.attrib.get(f"{OOXML_W_NS}type") == "page":
            cur_page += 1
            pages.setdefault(cur_page, [])
            prev_was_explicit_br = True
        elif tag == f"{OOXML_W_NS}lastRenderedPageBreak":
            if not prev_was_explicit_br:
                cur_page += 1
                pages.setdefault(cur_page, [])
            prev_was_explicit_br = False
        elif tag == f"{OOXML_W_NS}t" and elem.text:
            if elem.text.strip():
                prev_was_explicit_br = False
            pages.setdefault(cur_page, []).append(elem.text)

        for child in elem:
            _walk(child)

        if tag in (f"{OOXML_W_NS}p", f"{OOXML_W_NS}tc", f"{OOXML_W_NS}tr"):
            pages.setdefault(cur_page, []).append(" ")

    _walk(body)
    extracted = {pno: re.sub(r"\s+", " ", "".join(chunks)).strip() for pno, chunks in pages.items()}

    # This SHA-pinned DOCX has two Word-rendered page boundaries that Word did
    # not serialize as lastRenderedPageBreak elements. Split at the exact
    # source headings verified in a 16-page Microsoft Word PDF render.
    bromley_sha256 = "b62f6c9caa854abd6c4a1be36f8794588a2db27cd1c1ff62840eaca921dca3fa"
    if hashlib.sha256(docx_path.read_bytes()).hexdigest() == bromley_sha256:
        for page_number, marker in (
            (9, "iii) The amount CIL collected and that had not been spent under Regulations 59E and 59F"),
            (2, "Bromley became a Community Infrastructure Levy"),
        ):
            text = extracted.get(page_number, "")
            split_at = text.find(marker)
            if split_at <= 0:
                raise ValueError(f"SHA-pinned Bromley DOCX page {page_number} split marker not found")
            shifted = {
                number + 1 if number > page_number else number: page_text
                for number, page_text in extracted.items()
            }
            shifted[page_number] = text[:split_at].strip()
            shifted[page_number + 1] = text[split_at:].strip()
            extracted = shifted
        if len(extracted) != 16:
            raise ValueError("SHA-pinned Bromley DOCX pagination did not resolve to its cached 16 pages")

    return extracted


def _extract_document_pages(file_path: Path, file_type: str) -> dict[int | str, str]:
    ft = file_type.lower()
    if ft == "pdf":
        out: dict[int | str, str] = {}
        if pdfium is not None:
            doc = pdfium.PdfDocument(str(file_path))
            try:
                for idx in range(len(doc)):
                    page = doc[idx]
                    tp = page.get_textpage()
                    out[idx + 1] = tp.get_text_range()
                    tp.close()
                    page.close()
            finally:
                doc.close()
            return out
        if PdfReader is not None:
            reader = PdfReader(str(file_path))
            for idx, page in enumerate(reader.pages):
                out[idx + 1] = page.extract_text() or ""
            return out
        return out

    if ft == "docx":
        return {k: v for k, v in extract_docx_pages_with_table_breaks(file_path).items()}

    if ft == "html":
        raw_html = file_path.read_text(encoding="utf-8", errors="replace")
        sections, had_anchors = extract_html_sections_with_meta(raw_html)
        return {**sections, "html": raw_html, **({"__had_anchors__": "1"} if had_anchors else {})}

    if ft == "csv":
        return {"all": file_path.read_text(encoding="utf-8", errors="replace")}

    return {}


def _normalize_url_component(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        char = chr(int(match[1], 16))
        return char if char.isascii() and (char.isalnum() or char in "-._~") else match[0].upper()

    return re.sub(r"%([0-9a-fA-F]{2})", replace, value)


def _source_url_key(url: str, *, include_query: bool = True, protect_trailing_slash: bool = False) -> str:
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.casefold()
        host = (parts.hostname or "").casefold().removesuffix(".")
        netloc = (f"[{host}]" if ":" in host else host) + (f":{parts.port}" if parts.port is not None and not (scheme == "https" and parts.port == 443) else "")
        path = _normalize_url_component(parts.path)
        if scheme and netloc and not path.startswith("//"):
            path = urlsplit(urljoin(f"{scheme}://{netloc}/", path)).path
        path = path.rstrip("/") or "/" if protect_trailing_slash else path
        return parts._replace(
            scheme=scheme, netloc=netloc, path=path,
            query=_normalize_url_component(parts.query) if include_query else "", fragment="",
        ).geturl()
    except ValueError:
        return url


def _html_bundle_pages(raw_html: str, bundle_url: str) -> dict[str, str]:
    """Map marked, same-authority bundled pages to their own canonical HTML."""
    marker_prefixes = list(re.finditer(r"<!--\s*PAGE\b", raw_html, re.IGNORECASE))
    if not marker_prefixes:
        return {}
    if BeautifulSoup is None:
        raise ValueError("HTML bundle verification requires Beautiful Soup")
    marker = re.compile(r"<!--\s*PAGE:\s*[^\s()]+\s*\((https?://[^)]+)\)\s*-->", re.IGNORECASE)
    matches = list(marker.finditer(raw_html))
    if len(matches) != len(marker_prefixes) or raw_html[:matches[0].start()].strip():
        raise ValueError("HTML bundle markers are invalid")
    origin = urlsplit(bundle_url)
    if origin.scheme.lower() != "https" or not origin.hostname or origin.username or origin.password:
        raise ValueError("HTML bundle source must be HTTPS")
    pages: dict[str, str] = {}
    for index, match in enumerate(matches):
        url = match.group(1)
        parsed = urlsplit(url)
        page_path = parsed.path.rstrip("/") or "/"
        bundle_path = origin.path.rstrip("/") or "/"
        if (
            parsed.scheme.lower() != "https"
            or not parsed.hostname
            or parsed.hostname.casefold() != origin.hostname.casefold()
            or parsed.port != origin.port
            or (page_path == bundle_path and parsed.query == origin.query and parsed.fragment == origin.fragment)
            or parsed.username is not None
            or parsed.password is not None
            or url in pages
        ):
            raise ValueError("HTML bundle contains a duplicate or cross-authority page")
        segment = raw_html[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(raw_html)]
        soup = BeautifulSoup(segment, "html.parser")
        canonicals = soup.find_all("link", rel="canonical")
        if len(canonicals) != 1 or canonicals[0].get("href") != url:
            raise ValueError("HTML bundle page does not match its canonical URL")
        pages[url] = segment
    return pages


def _parse_cited_page_numbers(page_number: Any) -> list[int]:
    s = str(page_number or "").strip()
    m_range = re.search(r"(\d+)\s*[-–—]\s*(\d+)", s)
    if m_range:
        start, end = int(m_range.group(1)), int(m_range.group(2))
        if 1 <= start <= end and (end - start) <= 10:
            return list(range(start, end + 1))
    nums = [int(x) for x in re.findall(r"\d+", s)]
    return [nums[0]] if nums else []


def _amount_appears_on_page(amount: float, page_text: str) -> bool:
    low = page_text.lower()
    if abs(amount) < 1e-9:
        return bool(re.search(r"(\b0(?:\.00)?\b|\bnil\b|\bnone\b|\bn/a\b|\bno\b|-)", low))

    candidates: set[str] = set()
    candidates.add(f"{amount:,.2f}")
    candidates.add(f"{amount:.2f}")
    # Handle PDF/DOCX typo where period is used as thousands separator (e.g. 935.598.96)
    candidates.add(f"{amount:,.2f}".replace(",", "."))
    candidates.add(f"{amount:,.2f}".replace(",", " "))

    if abs(amount - round(amount)) < 1e-6:
        ival = int(round(amount))
        candidates.add(f"{ival:,}")
        candidates.add(f"{ival}")
        candidates.add(f"{ival:,}".replace(",", " "))
    elif abs(amount * 10 - round(amount * 10)) < 1e-6:
        candidates.add(f"{amount:,.1f}")
        candidates.add(f"{amount:.1f}")

    # Council prose/tables occasionally print rounded £X.XXm / £X.XXXm figures (e.g. £2.99m, £0.607m)
    if amount >= 1000.0 and abs(amount % 100.0) < 1e-6:
        m_val = amount / 1_000_000.0
        for dp in (1, 2, 3, 4):
            formatted_m = f"{m_val:.{dp}f}".rstrip("0").rstrip(".")
            if formatted_m:
                candidates.add(f"£{formatted_m}m")
                candidates.add(f"£{formatted_m} m")
                candidates.add(f"{formatted_m}m")
            precise_m = f"{m_val:.{dp}f}"
            candidates.add(f"£{precise_m}m")
            candidates.add(f"£{precise_m} m")
            candidates.add(f"{precise_m}m")

    space_text = re.sub(r"\s+", " ", low)
    compact_text = MATH_MINUS_RE.sub("-", space_text)
    for cand in candidates:
        c_low = cand.lower()
        is_scaled = c_low.endswith("m")
        for m in re.finditer(rf"(?<![\w,.]){re.escape(c_low)}(?!\d|[.,]\d)", compact_text):
            after = compact_text[m.end() : m.end() + 40]
            if is_scaled:
                m_ill = re.match(r"^(?:illion|n)?(?![a-z0-9])", after)
                if not m_ill:
                    continue
                after = compact_text[m.end() + m_ill.end() : m.end() + m_ill.end() + 40]
            elif (
                re.match(r"^[a-z0-9_]", after)
                or re.match(r"^\s*(?:k|m|mn|bn|million|billion|thousand)\b", after)
                or (
                    re.match(r"^\s*b\b", after)
                    and not re.match(r"^\s*b[.)]", after)
                    and not (
                        "," in c_low
                        and re.match(r"^\s+b\s+(?:total\s+amount|total\s+value|summary\s+details)\b", after)
                    )
                )
                or ("." not in c_low and re.match(r"^\s\d{3}(?!\d)", after))
            ):
                continue
            if re.match(r"^\s*(?:%|per\s+cent\b|percent\b)", after):
                continue
            prior_ctx = compact_text[max(0, m.start() - 12) : m.start()]
            is_distinct_prior_cell = bool(
                "," in c_low
                and re.search(r"(?:(?:19|20)\d{2}|\.\d{2}|[a-z]+\s+\d)\s+$", prior_ctx)
            )
            if (
                not is_distinct_prior_cell
                and re.search(r"\d\s$", compact_text[max(0, m.start() - 2) : m.start()])
                and re.match(r"^\d{3}(?:[.,]|$)", c_low)
            ):
                continue
            if amount > 0:
                raw_left = space_text[max(0, m.start() - 5) : m.start()].rstrip().rstrip("£").rstrip()
                left = compact_text[max(0, m.start() - 4) : m.start()].rstrip().rstrip("£").rstrip()
                blank_balance_cells = bool(
                    re.search(r"\boutstanding balance\s+-\s+-\s*$", compact_text[max(0, m.start() - 80) : m.start()])
                ) and not re.match(r"^\s*[*†‡]", after)
                if (
                    (left.endswith("-") and not blank_balance_cells)
                    or raw_left.endswith(("\u2013", "\u2014", "\u2015"))
                    or after.startswith(("-", "\u2013", "\u2014", "\u2015"))
                    or re.match(r"^\s+-", after)
                    or re.match(r"^\s+\u2212", space_text[m.end() : m.end() + 12])
                ):
                    continue
                if left.endswith("(") and re.match(r"^[\s†‡*¹²³⁴⁵⁶⁷⁸⁹⁰]*\)", after):
                    continue
            return True
    return False


def _positive_strategic_remainder_in_prose(amount: float, label: str, page_text: str) -> bool:
    """Recognise a quoted narrative remainder without accepting accounting cells."""
    normalized_label = " ".join(label.casefold().split())
    match = re.fullmatch(
        r"the remainder\s*\(\s*£\s*((?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})\s*\)"
        r"\s+will be retained as strategic cil\.?",
        normalized_label,
    )
    if not match or amount <= 0 or Decimal(match.group(1).replace(",", "")) != Decimal(str(amount)):
        return False
    phrase = normalized_label.rstrip(".")
    normalized_page = " ".join(page_text.casefold().split())
    return bool(re.search(rf"(?:^|[.!?][)\"'\u201d\u2019]?\s+){re.escape(phrase)}(?=\.(?:\s|$)|$)", normalized_page))


def _greenwich_transport_amount_in_prose(amount: float, label: str, page_text: str) -> bool:
    """Accept only the two cited Greenwich project totals printed in parentheses."""
    accepted_rows = {
        Decimal("108023.00"): (
            "Cycling improvements to cycling facilities, including Cycle paths, Training and the "
            "Greenwich Town Centre Liveable Neighbourhood scheme (£108,023)"
        ),
        Decimal("225402.00"): (
            "Traffic Orders 2025/26 (£225,402) – The design and delivery of Traffic Orders across "
            "the borough including CPZ and junction redesign"
        ),
    }
    normalized_label = " ".join(label.casefold().split())
    expected_label = accepted_rows.get(Decimal(str(amount)).quantize(Decimal("0.01")))
    if expected_label is None or normalized_label != " ".join(expected_label.casefold().split()):
        return False
    normalized_page = " ".join(page_text.casefold().split())
    return normalized_label in normalized_page


def _richmond_cil_balance_after_placeholders(amount: float, label: str, page_text: str) -> bool:
    """Verify Richmond's exact CIL balance after its two blank prior-period columns."""
    if Decimal(str(amount)).quantize(Decimal("0.01")) != Decimal("9610624.46"):
        return False
    if " ".join(label.casefold().split()) != "cil outstanding balance":
        return False
    normalized_page = " ".join(page_text.casefold().split())
    return bool(re.search(r"cil outstanding balance\s*-\s*-\s*9,610,624\.46", normalized_page))


def _city_amount_in_cited_row(
    amount: float, label: str, page_text: str, planning_ref: str | None = None
) -> bool:
    """Match City amounts only to the cited application and the same physical row."""
    if amount < 0 or not label:
        return False
    lines = page_text.splitlines()
    app_ref_match = re.search(r"\b\d{2}/\d{5}/[A-Z]+\b", label)
    app_ref = planning_ref or (app_ref_match.group(0) if app_ref_match else None)
    row_label = label.split("—", 1)[-1].strip() if app_ref and "—" in label else label
    row_label = re.sub(r"£\s*[\d,]+(?:\.\d{1,2})?\s*$", "", row_label).strip()
    if app_ref and not any(app_ref in line for line in lines):
        return False

    for index, line in enumerate(lines):
        candidate = re.sub(r"\s+-\s*$", "", line.rstrip())
        if not _amount_appears_on_page(amount, candidate):
            continue
        if amount == 0 and not re.search(
            r"(?:£\s*)?0(?:\.00)?(?=\s|$|[;,)])",
            candidate,
            re.IGNORECASE,
        ):
            continue
        if app_ref:
            preceding_refs = [
                ref
                for prior_line in lines[: index + 1]
                for ref in re.findall(r"\b\d{2}/\d{5}/[A-Z]+\b", prior_line)
            ]
            if not preceding_refs or preceding_refs[-1] != app_ref:
                continue
        candidate = re.sub(r"\b\d{2}/\d{5}/[A-Z]+\b", " ", candidate)
        row_context = candidate
        if _label_token_overlap(row_label, row_context) < 0.8 and index > 0:
            statutory_label = bool(
                re.match(r"\s*\d+\s*\.?\s*\([a-z0-9ivx]+\)", row_label, re.IGNORECASE)
                or re.match(r"\s*\([a-z0-9ivx]+\)", row_label, re.IGNORECASE)
            )
            if statutory_label and not app_ref:
                context_lines = [candidate]
                for prior_index in range(index - 1, max(-1, index - 6), -1):
                    prior_line = lines[prior_index]
                    if re.search(r"£\s*[\d,]+(?:\.\d{1,2})?", prior_line):
                        break
                    if re.search(r"\b\d{2}/\d{5}/[A-Z]+\b", prior_line):
                        break
                    context_lines.insert(0, prior_line)
                row_context = " ".join(context_lines)
            else:
                prior_line = lines[index - 1]
                prior_ref = re.findall(r"\b\d{2}/\d{5}/[A-Z]+\b", prior_line)
                same_application = not app_ref or not prior_ref or prior_ref[-1] == app_ref
                if same_application and not re.search(r"£\s*[\d,]+(?:\.\d{1,2})?", prior_line) and not prior_ref:
                    row_context = prior_line + " " + candidate
        if _label_token_overlap(row_label, row_context) < 0.8:
            continue
        return True
    return False


def _amount_in_pound_million_cell(
    amount: float,
    label: str | None,
    page_text: str,
    reporting_year: str | None = None,
) -> bool:
    """Verify a decimal £m cell against its own row and reporting-year header."""
    if amount <= 0 or not label:
        return False
    target = Decimal(str(amount))
    number_pattern = re.compile(r"(?<![\w.,])(\d{1,3}\.\d{1,3})(?![\d.,])")
    normalized_year = re.sub(r"\s+", "", reporting_year.casefold()) if reporting_year else None

    for line_index, raw_line in enumerate(page_text.splitlines()):
        line = raw_line.casefold()
        unit_headers = list(re.finditer(r"£\s*m\b", line))
        if not unit_headers:
            continue
        numbers = list(number_pattern.finditer(line))
        for cell_index, cell in enumerate(numbers):
            if Decimal(cell.group(1)) * Decimal(1_000_000) != target:
                continue
            headers = [header for header in unit_headers if header.end() <= cell.start()]
            if not headers:
                continue
            header = headers[-1]
            prior_cells = [prior for prior in numbers[:cell_index] if prior.start() >= header.end()]
            row_start = prior_cells[-1].end() if prior_cells else header.end()
            row_context = line[row_start : cell.start()]
            if _label_token_overlap(label, row_context) < 0.8:
                continue
            if normalized_year:
                header_index = unit_headers.index(header)
                header_start = unit_headers[header_index - 1].end() if header_index else max(0, header.start() - 40)
                year_context = line[header_start : header.start()]
                if header_index == 0 and line_index:
                    year_context += " " + page_text.splitlines()[line_index - 1].casefold()
                if normalized_year not in re.sub(r"\s+", "", year_context):
                    continue
            return True
    return False


def _label_token_overlap(label: str, page_text: str) -> float:
    tokens = [t for t in re.findall(r"[a-z0-9]{3,}", label.lower()) if t not in {"the", "and", "for", "from", "with", "that", "this", "which", "were", "was"}]
    if not tokens:
        return 1.0
    low = page_text.lower()
    matched = sum(1 for t in tokens if t in low)
    return matched / len(tokens)


def _derived_formula(note: str) -> tuple[list[float], float] | None:
    """Read a simple, explicitly stated addition/subtraction and its result."""
    number = r"(?:£\s*)?\d[\d,]*(?:\.\d+)?"
    match = re.search(rf"({number}(?:\s*[+-]\s*{number})+)\s*=\s*({number})", note)
    if not match:
        return None
    expression, result_text = match.groups()
    parts = re.findall(number, expression)
    values = [float(re.sub(r"[£,\s]", "", part)) for part in parts]
    if len(values) < 2:
        return None
    total = values[0]
    for operator, value in zip(re.findall(r"[+-]", expression), values[1:], strict=True):
        total = total + value if operator == "+" else total - value
    stated_result = float(re.sub(r"[£,\s]", "", result_text))
    if abs(total - stated_result) > 0.01:
        return None
    return values, stated_result


def _expected_funding_stream_for_raw(obj: dict[str, Any], path: str) -> str | None:
    explicit = obj.get("funding_stream")
    if isinstance(explicit, str) and explicit:
        return explicit
    if path in {"cil.para_1l_iii_retained_in_year_ncil", "cil.para_1l_iv_retained_prior_ncil"}:
        return "Neighbourhood_CIL"
    if path == "cil.mayoral_cil_excluded_gbp":
        return "Mayoral_CIL"
    if path.startswith("cil."):
        return "Borough_CIL"
    if path.startswith("s106."):
        return "S106"
    return None


def _expected_measure_for_raw(path: str) -> str | None:
    return {
        "cil.para_1a_demand_notices_issued": "demand_notices",
        "cil.para_1b_receipts_in_year": "receipts",
        "cil.para_1c_prior_receipts_unallocated": "prior_unallocated",
        "cil.para_1e_expenditure_in_year": "expenditure",
        "cil.para_1f_allocated_not_spent": "allocated_unspent",
        "cil.para_1g_iii_admin_expenses": "administration",
        "cil.para_1l_i_retained_in_year_strategic": "retained",
        "cil.para_1l_ii_retained_prior_strategic": "retained",
        "cil.para_1l_iii_retained_in_year_ncil": "retained",
        "cil.para_1l_iv_retained_prior_ncil": "retained",
        "cil.total_unspent_borough_cil_gbp": "unspent_balance",
        "s106.para_3a_secured_in_year": "secured",
        "s106.para_3b_received_in_year": "receipts",
        "s106.para_3c_prior_received_unallocated": "prior_unallocated",
        "s106.para_3e_allocated_not_spent": "allocated_unspent",
        "s106.para_3f_spent_in_year": "expenditure",
        "s106.para_3i_total_retained_end_of_year": "retained",
    }.get(path)


def validate_record(
    data: dict[str, Any],
    schema: dict[str, Any] | None = None,
    *,
    audit_strict: bool = False,
    raw_dir: Path | None = None,
    provenance_raw_dir: Path | None = None,
    require_raw_dir: bool = True,
    manifest: dict[str, Any] | None = None,
    ocr_backend: Any = None,
) -> tuple[bool, list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if audit_strict and require_raw_dir and raw_dir is None:
        errors.append("audit_strict requires raw_dir for source and exact table-cell verification")

    def emit_audit(msg: str) -> None:
        if audit_strict:
            errors.append(msg)
        else:
            warnings.append(msg)

    def emit_raw_audit(msg: str) -> None:
        # Staging keeps raw-audit findings visible; promotion opts into hard failures.
        if audit_strict:
            errors.append(msg)
        else:
            warnings.append(msg)

    def emit_cell_audit(msg: str, *, contradiction: bool = False) -> None:
        # Structured cell citations make exact source claims. Missing or
        # conflicting cells fail closed even when the legacy page audit is
        # running in warning mode.
        if contradiction:
            errors.append(msg)
        else:
            emit_raw_audit(msg)

    def emit_derived_cell_audit(msg: str) -> None:
        # Keep already quarantined legacy records visible for review while
        # preventing an unquarantined derived amount from passing without
        # page-bound operand cells. Promotion always requires strict mode.
        if audit_strict or not (data.get("reconciliation_checks") or {}).get("needs_human_review"):
            errors.append(msg)
        else:
            warnings.append(msg)

    def block_or_quarantine(msg: str) -> None:
        if (data.get("reconciliation_checks") or {}).get("needs_human_review"):
            warnings.append(msg)
        else:
            errors.append(msg)

    if schema is not None and jsonschema is not None:
        validator = jsonschema.Draft202012Validator(schema)
        for err in validator.iter_errors(data):
            loc = ".".join(str(p) for p in err.path) or "<root>"
            errors.append(f"Schema error at {loc}: {err.message}")

    status = data.get("compliance_status")
    timing_error = publication_timing_error(status, data.get("publication_date"), data.get("reporting_year"))
    if timing_error:
        errors.append(timing_error)
    if status in {"published_on_time", "published_late", "published_date_unknown"}:
        source_raw_dir = provenance_raw_dir or raw_dir or DEFAULT_RAW_DIR
        source_manifest = manifest if isinstance(manifest, dict) else load_manifest(source_raw_dir)
        try:
            primary_domains = load_primary_domains()
        except OSError:
            primary_domains = {}
        code = str(data.get("lpa_code") or "")
        domain = primary_domains.get(code, "")
        docs = data.get("source_documents") or []
        if not any(
            is_verified_main_ifs_source(
                doc, code, domain, data.get("reporting_year"), source_manifest.get(code), source_raw_dir
            )
            for doc in docs
        ):
            errors.append(f"{status} requires a 2025/26 main IFS matching raw/manifest.json and local source bytes")

    recon_meta = data.get("reconciliation_checks") or {}
    if isinstance(recon_meta, dict) and recon_meta.get("pots_verified_for_search") is True:
        raw_recon_flags = recon_meta.get("flags")
        recon_flags: list[Any] = raw_recon_flags if isinstance(raw_recon_flags, list) else []
        if status not in ("published_on_time", "published_late", "published_date_unknown"):
            errors.append(
                f"pots_verified_for_search=true is invalid for compliance_status={status!r}"
            )
        if any(str(f).strip().upper().startswith("AUTO_QUARANTINED_FOR_VERIFICATION:") for f in recon_flags):
            errors.append(
                "pots_verified_for_search=true cannot coexist with AUTO_QUARANTINED_FOR_VERIFICATION flags"
            )
        if recon_meta.get("needs_human_review") is True and recon_meta.get("headline_needs_review") is not True:
            errors.append(
                "pots_verified_for_search=true with needs_human_review=true requires headline_needs_review=true"
            )
        pot_ref_re = re.compile(r"(?:\bpot\[\d+\]|\bpot\s*#\d+|\bpots?\b)", re.IGNORECASE)
        pot_issue_re = re.compile(
            r"\b(?:unverified|review|incorrect|wrong|mismatch|discrepanc\w*|missing|invalid|failed)\b",
            re.IGNORECASE,
        )
        if any(
            re.search(r"\bpot\[\d+\]", str(f), re.IGNORECASE)
            or (pot_ref_re.search(str(f)) and pot_issue_re.search(str(f)))
            for f in recon_flags
        ):
            errors.append(
                "pots_verified_for_search=true cannot coexist with pot-level review flags"
            )
    if status == "missing_2025_26":
        if not isinstance(data.get("transport_and_active_travel_pots"), list) or data["transport_and_active_travel_pots"]:
            errors.append("missing_2025_26 LPA must not contain fabricated 2025/26 transport pots")
        if data.get("publication_date") not in (None, ""):
            errors.append("missing_2025_26 LPA must not specify a publication_date")
        docs = data.get("source_documents")
        valid_supporting_roles = {"s106_appendix", "cil_appendix", "mhclg_csv"}
        valid_file_types = {"pdf", "docx", "xlsx", "csv", "html"}

        def _valid_support_doc(d: Any) -> bool:
            if not isinstance(d, dict):
                return False
            role, ft = d.get("doc_role"), d.get("file_type")
            url, sha, lp = d.get("url"), d.get("sha256"), d.get("local_path")
            if not (isinstance(role, str) and role in valid_supporting_roles and isinstance(ft, str) and ft in valid_file_types):
                return False
            if not (isinstance(url, str) and isinstance(sha, str) and isinstance(lp, str)):
                return False
            try:
                parsed_url = urlparse(url)
                hostname = parsed_url.hostname
                _ = parsed_url.port
            except ValueError:
                return False
            parts = lp.replace("\\", "/").split("/")
            return (
                parsed_url.scheme in ("http", "https")
                and isinstance(hostname, str) and bool(hostname) and not re.search(r"\s", hostname)
                and bool(re.fullmatch(r"[0-9a-fA-F]{64}", sha))
                and len(parts) >= 2 and parts[0] == "raw" and all(p not in ("", ".", "..") for p in parts[1:])
            )

        if not isinstance(docs, list) or any(not _valid_support_doc(d) for d in docs):
            errors.append("missing_2025_26 LPA source_documents must contain only valid non-main_ifs supporting metadata")
        required = {"cil_schedule_2_para_1": {"para_1a_demand_notices_issued", "para_1b_receipts_in_year", "para_1c_prior_receipts_unallocated", "para_1e_expenditure_in_year", "para_1f_allocated_not_spent", "para_1l_i_retained_in_year_strategic", "para_1l_ii_retained_prior_strategic", "para_1l_iii_retained_in_year_ncil", "para_1l_iv_retained_prior_ncil"}, "s106_schedule_2_para_3": {"para_3a_secured_in_year", "para_3b_received_in_year", "para_3c_prior_received_unallocated", "para_3e_allocated_not_spent", "para_3f_spent_in_year", "para_3i_total_retained_end_of_year"}}
        opt_cil, scalar_cil = {"para_1d_prior_receipts_allocated_in_year", "para_1g_iii_admin_expenses"}, {"mayoral_cil_excluded_gbp", "total_unspent_borough_cil_gbp", "ncil_open_bidding_window"}
        headline_cit_cil = {"mayoral_cil_excluded_gbp_citation", "total_unspent_borough_cil_gbp_citation"}
        row_keys, cit_keys = {"amount_gbp", "reporting_basis", "excludes_mayoral_cil", "is_derived", "derivation_note", "derivation_components", "citation"}, {"source_url", "page_number", "table_ref", "verbatim_row_label"}
        def _empty_cit(c: Any) -> bool:
            return isinstance(c, dict) and set(c) <= cit_keys and c.get("source_url") == "" and c.get("page_number") is None and c.get("verbatim_row_label") is None and c.get("table_ref") in (None, "", "Schedule 2 Summary")
        for sec_name, req_keys in required.items():
            sec_obj = data.get(sec_name)
            if not isinstance(sec_obj, dict):
                errors.append(f"missing_2025_26 LPA {sec_name} must be an object")
                continue
            errors.extend(f"missing_2025_26 LPA missing required {sec_name}.{mk}" for mk in sorted(req_keys - set(sec_obj)))
            for k, v in sec_obj.items():
                if sec_name == "cil_schedule_2_para_1" and k in scalar_cil:
                    is_bad = v is not None
                elif sec_name == "cil_schedule_2_para_1" and k in headline_cit_cil:
                    is_bad = v is not None and not _empty_cit(v)
                elif k not in req_keys and not (sec_name == "cil_schedule_2_para_1" and k in opt_cil):
                    is_bad = True
                else:
                    is_bad = not isinstance(v, dict) or not (set(v) <= row_keys) or "amount_gbp" not in v or v["amount_gbp"] is not None or v.get("reporting_basis") != "not_reported" or v.get("excludes_mayoral_cil") is not None or v.get("is_derived", False) is not False or v.get("derivation_note") not in (None, "") or v.get("derivation_components") not in (None, []) or not _empty_cit(v.get("citation"))
                if is_bad:
                    errors.append(f"missing_2025_26 LPA must not contain fabricated {sec_name}.{k}")
        return len(errors) == 0, errors, warnings

    cil = data.get("cil_schedule_2_para_1") or {}
    s106 = data.get("s106_schedule_2_para_3") or {}
    recon = data.get("reconciliation_checks") or {}
    recon_flags = [str(f) for f in (recon.get("flags") or [])]
    flags_blob = " ".join(recon_flags).lower()

    # 1. Check citations, editorial commentary (H1.2), excludes_mayoral_cil=false (H1.1), & reporting_basis phrasing (H1.3)
    for section_prefix, section_obj in (("cil", cil), ("s106", s106)):
        for k, v in section_obj.items():
            if not (isinstance(v, dict) and "amount_gbp" in v):
                continue
            path = f"{section_prefix}.{k}"
            _check_citation(v, path, errors)
            cit = v.get("citation") or {}
            lbl = str(cit.get("verbatim_row_label") or "")
            tbl = str(cit.get("table_ref") or "")
            note = str(v.get("derivation_note") or "")

            if lbl and EDITORIAL_LABEL_RE.search(lbl):
                emit_audit(
                    f"[H1.2] {path}: verbatim_row_label contains editorial commentary ('{lbl}'); move notes to derivation_note"
                )

            if section_prefix == "cil" and v.get("excludes_mayoral_cil") is False:
                has_mcil_flag = bool(
                    re.search(r"(incl(?:udes?|uding)?_m(?:ayoral_)?cil|mcil_included|mayoral_cil_included)", flags_blob)
                )
                if k != "para_1a_demand_notices_issued" or not has_mcil_flag:
                    block_or_quarantine(
                        f"[H1.1] {path}: excludes_mayoral_cil=false without explicit MCIL-inclusion flag (or on spendable/retained CIL field)"
                    )
            elif section_prefix == "cil" and v.get("excludes_mayoral_cil") is True and _has_mcil_inclusion_contradiction(lbl):
                block_or_quarantine(
                    f"[H1.1] {path}: excludes_mayoral_cil=true contradicts inclusion wording in verbatim_row_label ('{lbl}')"
                )

            basis = v.get("reporting_basis")
            if basis == "cumulative":
                has_whenever_collected = "whenever collected" in lbl.lower()
                if not has_whenever_collected and (IN_YEAR_PHRASING_RE.search(lbl) or IN_YEAR_PHRASING_RE.search(tbl)):
                    emit_audit(
                        f"[H1.3] {path}: reporting_basis='cumulative' contradicts in-year phrasing in citation ('{lbl or tbl}')"
                    )
                if MIXED_BASIS_NOTE_RE.search(f"{tbl} {lbl} {note}"):
                    emit_audit(f"[H1.3] {path}: derived cumulative figure mixes in_year and cumulative components")

    scalar_money_fields = (
        ("mayoral_cil_excluded_gbp", "mayoral_cil_excluded_gbp_citation"),
        ("total_unspent_borough_cil_gbp", "total_unspent_borough_cil_gbp_citation"),
    )
    for amount_key, citation_key in scalar_money_fields:
        amount = cil.get(amount_key)
        if amount is None:
            continue
        citation = cil.get(citation_key)
        if not isinstance(citation, dict):
            msg = f"cil.{amount_key}: non-null headline amount requires its own field-level citation"
            (errors if audit_strict or raw_dir is not None else warnings).append(msg)
            continue
        _check_citation({"amount_gbp": amount, "citation": citation}, f"cil.{amount_key}", errors)
        if amount_key == "total_unspent_borough_cil_gbp" and _has_mcil_inclusion_contradiction(
            str(citation.get("verbatim_row_label") or "")
        ):
            block_or_quarantine(
                f"[H1.1] cil.{amount_key}: headline total citation contradicts Mayoral CIL exclusion"
            )

    # 2. H1.1 Reg 121A Statutory Arithmetic Invariants
    p1b = _amt(cil.get("para_1b_receipts_in_year"))
    p1e = _amt(cil.get("para_1e_expenditure_in_year"))
    p1g_obj = cil.get("para_1g_iii_admin_expenses") or {}
    p1g = _amt(p1g_obj)
    p1l_i = _amt(cil.get("para_1l_i_retained_in_year_strategic"))
    p1l_ii = _amt(cil.get("para_1l_ii_retained_prior_strategic"))
    p1l_iii = _amt(cil.get("para_1l_iii_retained_in_year_ncil"))
    p1l_iv = _amt(cil.get("para_1l_iv_retained_prior_ncil"))
    mcil_raw = cil.get("mayoral_cil_excluded_gbp")
    mcil = float(mcil_raw) if mcil_raw is not None else None

    if p1g is not None and p1b is not None:
        if p1g_obj.get("excludes_mayoral_cil") is True and mcil is not None and mcil > 0:
            blended_admin = 0.05 * p1b + 0.04 * mcil
            if abs(p1g - blended_admin) <= 10.0 and abs(p1g - 0.05 * p1b) > 10.0:
                block_or_quarantine(
                    f"[H1.1] cil.para_1g_iii_admin_expenses (£{p1g:,.2f}) matches 5% BCIL + 4% MCIL (£{blended_admin:,.2f}) while excludes_mayoral_cil=true"
                )
        if p1b >= 0 and p1g > 0.05 * p1b + 1.0:
            block_or_quarantine(
                f"[H1.1] cil.para_1g_iii_admin_expenses (£{p1g:,.2f}) exceeds Reg 61 5% cap of para_1b_receipts_in_year (£{p1b:,.2f})"
            )

    if p1g is not None and p1e is not None and p1g > p1e:
        if not re.search(r"1e_excludes_admin", flags_blob):
            emit_audit(
                f"[H1.1] cil.para_1g_iii_admin_expenses (£{p1g:,.2f}) exceeds cil.para_1e_expenditure_in_year (£{p1e:,.2f})"
            )

    if p1b is not None and (p1l_i is not None or p1l_iii is not None):
        in_year_retained = (p1l_i or 0.0) + (p1l_iii or 0.0)
        if in_year_retained > p1b + 1000.0:
            emit_audit(
                f"[H1.1] In-year retained CIL (1l_i + 1l_iii = £{in_year_retained:,.2f}) exceeds para_1b_receipts_in_year (£{p1b:,.2f}) + £1,000"
            )

    parts = [p1l_i, p1l_ii, p1l_iii, p1l_iv]
    non_null_parts = [float(p) for p in parts if p is not None]
    reported_total_raw = cil.get("total_unspent_borough_cil_gbp")
    reported_total = float(reported_total_raw) if reported_total_raw is not None else None

    if len(non_null_parts) == 4 and reported_total is not None:
        calc_total = sum(non_null_parts)
        diff = abs(calc_total - reported_total)
        if diff > 1000.0:
            errors.append(
                f"CIL reconciliation drift £{diff:,.2f} (> £1,000): sum(1l_i..iv)=£{calc_total:,.2f} vs reported=£{reported_total:,.2f}"
            )
    elif reported_total is not None:
        has_1l_flag = bool(
            re.search(r"(1l|prior_retained|not_split|unsplit|not_reported|not_published)", flags_blob)
        )
        if len(non_null_parts) == 0:
            if not has_1l_flag:
                emit_audit(
                    f"[H1.1] total_unspent_borough_cil_gbp (£{reported_total:,.2f}) populated while all para_1l parts are null without explicit flag"
                )
        else:
            partial_sum = sum(non_null_parts)
            if partial_sum > reported_total + 1000.0:
                emit_audit(
                    f"[H1.1] Partial para_1l sum (£{partial_sum:,.2f}) exceeds total_unspent_borough_cil_gbp (£{reported_total:,.2f}) + £1,000"
                )
            elif abs(partial_sum - reported_total) > 1000.0 and not has_1l_flag:
                emit_audit(
                    f"[H1.1] Partial para_1l sum (£{partial_sum:,.2f}) differs from total_unspent_borough_cil_gbp (£{reported_total:,.2f}) by > £1,000 without explicit flag"
                )

    # S106 circular 3(i) == 3(e) & mixed-basis 3(i) = 3(c) + 3(e) guards
    p3c_obj = s106.get("para_3c_prior_received_unallocated") or {}
    p3e_obj = s106.get("para_3e_allocated_not_spent") or {}
    p3i_obj = s106.get("para_3i_total_retained_end_of_year") or {}
    p3c = _amt(p3c_obj)
    p3e = _amt(p3e_obj)
    p3i = _amt(p3i_obj)

    if p3i is not None and p3e is not None and p3i > 0 and abs(p3i - p3e) <= 1.0:
        if p3c is None or p3c > 1000.0:
            has_s106_flag = bool(recon.get("needs_human_review")) or bool(
                re.search(r"(3i|3e|3c|s106_retained)", flags_blob)
            )
            if not has_s106_flag:
                emit_audit(
                    f"[H1.1] Circular S106 para_3i == para_3e (£{p3i:,.2f}) while para_3c is {p3c} without needs_human_review or explicit flag"
                )

    if p3c is not None and p3e is not None and p3i is not None and p3c > 0 and p3e > 0:
        p3e_cit = p3e_obj.get("citation") or {}
        p3e_is_in_year = p3e_obj.get("reporting_basis") == "in_year" or bool(
            IN_YEAR_PHRASING_RE.search(str(p3e_cit.get("verbatim_row_label") or ""))
        )
        p3i_cit = p3i_obj.get("citation") or {}
        p3i_looks_derived = bool(p3i_obj.get("is_derived")) or (
            "+" in str(p3i_cit.get("verbatim_row_label") or "")
            or "derived" in str(p3i_cit.get("table_ref") or "").lower()
        )
        if p3e_is_in_year and p3i_looks_derived and abs(p3i - (p3c + p3e)) <= 1.0:
            emit_audit(
                f"[H1.3] s106.para_3i_total_retained_end_of_year (£{p3i:,.2f}) sums cumulative para_3c (£{p3c:,.2f}) and in_year para_3e (£{p3e:,.2f})"
            )

    # 3. Check transport pots for citations, zero Mayoral CIL contamination, editorial labels, and lifecycle collisions (H1.4)
    pots = data.get("transport_and_active_travel_pots") or []
    unspent_projects: dict[tuple[str, str], int] = {}
    spent_projects: dict[tuple[str, str], int] = {}
    seen_exact_pots: set[tuple[str, str, str, float, str]] = set()
    aggregate_tables_by_stream: dict[str, set[str]] = {}
    narrative_pots_unspent: list[tuple[int, str, str, str]] = []

    seen_city_s106_keys: set[tuple[str, float]] = set()
    for idx, pot in enumerate(pots):
        cit = pot.get("citation") or {}
        lbl = str(cit.get("verbatim_row_label") or "")
        tbl = str(cit.get("table_ref") or "")
        if not cit.get("source_url") or cit.get("page_number") in (None, "") or not lbl:
            errors.append(f"pot[{idx}]: incomplete citation")
        if lbl and EDITORIAL_LABEL_RE.search(lbl):
            emit_audit(f"[H1.2] pot[{idx}]: verbatim_row_label contains editorial commentary ('{lbl}')")

        desc_norm = DASH_VARIANTS_RE.sub("-", str(pot.get("description") or "").lower())
        lbl_norm = DASH_VARIANTS_RE.sub("-", lbl.lower())
        text_blob = f"{desc_norm} {lbl_norm}"
        for bad in MCIL_FORBIDDEN_KEYWORDS:
            if bad in text_blob:
                if bad == "crossrail":
                    exc_key = city_s106_exception_key(
                        data.get("lpa_code", ""), data.get("source_documents") or [], pot
                    )
                    if exc_key is not None and exc_key not in seen_city_s106_keys:
                        seen_city_s106_keys.add(exc_key)
                        continue
                errors.append(f"pot[{idx}]: Mayoral CIL contamination detected ('{bad}')")
        tfl_contaminated = False
        tfl_contexts: dict[str, tuple[list[tuple[int, int]], list[int], int, dict[int, list[int]]]] = {}
        field_boundary = len(desc_norm) + 1
        for m_tfl in TFL_PASSTHROUGH_RE.finditer(text_blob):
            if m_tfl.start() < field_boundary < m_tfl.end():
                tfl_contaminated = True
                break
            in_description = m_tfl.end() <= len(desc_norm)
            field_text = desc_norm if in_description else lbl_norm
            field_offset = 0 if in_description else field_boundary
            rel_start, rel_end = m_tfl.start() - field_offset, m_tfl.end() - field_offset
            if field_text not in tfl_contexts:
                field_bounds = [(m.start(), m.end()) for m in _MCIL_CLAUSE_BOUNDARY_RE.finditer(field_text)]
                tfl_contexts[field_text] = (
                    field_bounds, [b[1] for b in field_bounds],
                    _last_cross_clause_inclusion(field_text, field_bounds), {},
                )
            boundaries, bound_ends, last_reversal, contradiction_contexts = tfl_contexts[field_text]
            boundary_index = bisect_right(bound_ends, rel_start)
            clause_start = boundaries[boundary_index - 1][1] if boundary_index > 0 else 0
            clause_end = boundaries[boundary_index][0] if boundary_index < len(boundaries) else len(field_text)
            if boundary_index not in contradiction_contexts:
                contradiction_contexts[boundary_index] = _exclusion_contradiction_positions(
                    field_text[clause_start:clause_end], clause_start
                )
            if not _is_unambiguously_excluded(
                field_text,
                rel_start,
                rel_end,
                clause_end,
                contradiction_contexts[boundary_index],
                boundary_index == last_reversal,
            ):
                tfl_contaminated = True
                break
        if tfl_contaminated:
            errors.append(f"pot[{idx}]: Mayoral CIL contamination detected ('tfl pass-through')")
        if any(k in text_blob for k in ("mayoral community infrastructure levy", "elizabeth line levy")):
            errors.append(f"pot[{idx}]: Mayoral CIL contamination detected ('mayoral levy')")

        p_status = str(pot.get("status") or "")
        p_stream = str(pot.get("funding_stream") or "")
        p_cat = str(pot.get("category") or "")
        p_amt = round(float(pot.get("amount_gbp") or 0.0), 2)
        src_type = pot.get("source_table_type")
        norm_name = _normalize_pot_project_name(pot)

        # H1.4 (2): source_table_type / legacy flow-table vs spendable status check
        if p_status in ("unallocated", "allocated_unspent"):
            if src_type in ("in_year_receipts", "gross_allocation", "narrative_example", "in_year_spend"):
                errors.append(
                    f"[H1.4] pot[{idx}] ('{lbl}') has source_table_type='{src_type}' but spendable status='{p_status}'"
                )
            elif src_type == "secured_agreement":
                errors.append(
                    f"[H1.4] pot[{idx}] ('{lbl}') is a secured agreement, not a verified spendable balance"
                )
            elif src_type is None and FLOW_OR_GROSS_TABLE_RE.search(tbl) and "unspent" not in tbl.lower():
                errors.append(
                    f"[H1.4] pot[{idx}] ('{lbl}') cites flow/gross table ('{tbl}') with spendable status='{p_status}' without source_table_type"
                )

        # H1.4 (1): project appearing in both allocated_unspent/unallocated and spent_in_year
        if norm_name and norm_name not in AGGREGATE_POT_LABELS:
            proj_key = (p_stream, norm_name)
            if p_status in ("unallocated", "allocated_unspent"):
                unspent_projects.setdefault(proj_key, idx)
            elif p_status == "spent_in_year":
                spent_projects.setdefault(proj_key, idx)

        # H1.4 (3): duplicate pot & narrative-vs-aggregate overlap check
        exact_key = (p_stream, p_cat, p_status, p_amt, norm_name)
        if exact_key in seen_exact_pots:
            emit_audit(f"[H1.4] pot[{idx}] ('{lbl}', £{p_amt:,.2f}) duplicates an earlier pot in the same LPA")
        seen_exact_pots.add(exact_key)

        if p_status in ("unallocated", "allocated_unspent"):
            if norm_name in AGGREGATE_POT_LABELS:
                aggregate_tables_by_stream.setdefault(p_stream, set()).add(tbl)
            elif src_type == "narrative_example" or (
                re.match(r"^section\s+\d", tbl, flags=re.IGNORECASE) and "table" not in tbl.lower()
            ):
                narrative_pots_unspent.append((idx, p_stream, lbl, tbl))

    for (stream, norm_name), u_idx in unspent_projects.items():
        if (stream, norm_name) in spent_projects:
            s_idx = spent_projects[(stream, norm_name)]
            pot_text = f"{pots[u_idx].get('description', '')} {pots[u_idx].get('citation', {}).get('verbatim_row_label', '')} {pots[s_idx].get('description', '')} {pots[s_idx].get('citation', {}).get('verbatim_row_label', '')}".lower()
            if not re.search(r"(reconciled|superseded|project\s+scope\s+differs|not\s+double[- ]counted)", pot_text):
                emit_audit(
                    f"[H1.4] Project '{norm_name}' ({stream}) appears in both spendable pot[{u_idx}] and spent_in_year pot[{s_idx}] without reconciliation flag"
                )

    for n_idx, n_stream, n_lbl, n_tbl in narrative_pots_unspent:
        agg_tbls = aggregate_tables_by_stream.get(n_stream) or set()
        pot_text = f"{pots[n_idx].get('description', '')} {n_lbl}".lower()
        if agg_tbls and n_tbl not in agg_tbls and not re.search(r"(narrative|not_added|double_count)", pot_text):
            emit_audit(
                f"[H1.4] Narrative pot[{n_idx}] ('{n_lbl}') coexists with borough-wide aggregate {n_stream} pot without double-counting caveat flag"
            )

    # 4. H1.2 Optional --raw-dir SHA-256, verbatim numeric presence & label overlap check
    if raw_dir is not None:
        lpa_code = str(data.get("lpa_code") or "")
        docs = data.get("source_documents") or []
        pages_by_url: dict[str, tuple[str, dict[int | str, str]]] = {}
        bundle_labels_by_url: dict[str, str] = {}
        pdf_paths_by_url: dict[str, Path] = {}
        pdf_audits_by_url: dict[str, dict[int, Any]] = {}
        pdf_ocr_cache: dict[tuple[str, int], Any] = {}
        warned_cover_urls: set[str] = set()
        manifest_entry_for_lpa = manifest.get(lpa_code) if isinstance(manifest, dict) else None
        bundle_root_url = str(manifest_entry_for_lpa.get("url") or "") if isinstance(manifest_entry_for_lpa, dict) else ""
        manifest_root_urls = {_source_url_key(bundle_root_url, include_query=False, protect_trailing_slash=True)} if bundle_root_url else set()
        subpage_urls = manifest_entry_for_lpa.get("subpage_urls") if isinstance(manifest_entry_for_lpa, dict) else None
        manifest_subpage_urls = {_source_url_key(url, include_query=False, protect_trailing_slash=True) for url in subpage_urls if isinstance(url, str)} if isinstance(subpage_urls, list) else set()
        raw_paths_by_url: dict[str, Path] = {}
        cells_cache: dict[tuple[Path, str, str], list[Any]] = {}

        def _register_source_url(source_url: str, source_entry: tuple[str, dict[int | str, str]], raw_path: Path, *, bundled_page: bool = False, manifest_source: bool = False) -> None:
            if not source_url:
                return
            source_key = _source_url_key(source_url)
            source_guard_key = _source_url_key(source_url, include_query=False, protect_trailing_slash=True)
            if source_guard_key in manifest_root_urls and not manifest_source:
                emit_audit(f"[H1.2] manifest source URL requires its matching manifest path and type: {source_url}")
                return
            if source_guard_key in manifest_subpage_urls and not bundled_page:
                emit_audit(f"[H1.2] manifest subpage URL must be registered from its verified bundle: {source_url}")
                return
            if source_entry[0] == "html" and not (manifest_source or bundled_page):
                emit_audit(f"[H1.2] HTML source requires raw/manifest.json provenance: {source_url}")
                return
            if source_key in pages_by_url:
                emit_audit(f"[H1.2] source URL collision with an already verified source: {source_url}")
                return
            pages_by_url[source_key] = source_entry
            raw_paths_by_url[source_key] = raw_path

        if not docs:
            emit_audit("[H1.2] --raw-dir was supplied but source_documents is empty")

        for doc_idx, doc in enumerate(docs):
            local_path_str = str(doc.get("local_path") or "")
            file_type = str(doc.get("file_type") or "")
            expected_sha = str(doc.get("sha256") or "")
            doc_url = str(doc.get("url") or "")

            try:
                resolved = _resolve_raw_path(local_path_str, raw_dir)
            except ValueError as exc:
                emit_audit(f"[H1.2] source_documents[{doc_idx}]: {exc}")
                continue
            if not resolved.exists():
                emit_audit(f"[H1.2] source_documents[{doc_idx}]: raw file missing at {resolved}")
                continue

            if resolved.stat().st_size > 100 * 1024 * 1024:
                emit_audit(f"[H1.2] source_documents[{doc_idx}]: raw file exceeds 100 MiB limit")
                continue

            raw_bytes = resolved.read_bytes()
            actual_sha = hashlib.sha256(raw_bytes).hexdigest()
            has_bundle_markers = re.search(rb"<!--\s*PAGE\b", raw_bytes, re.IGNORECASE) is not None
            if has_bundle_markers and file_type.lower() != "html":
                emit_audit(f"[H1.2] source_documents[{doc_idx}]: marked HTML bundle must be declared as html")
                continue
            if expected_sha and actual_sha.lower() != expected_sha.lower():
                emit_audit(
                    f"[H1.2] source_documents[{doc_idx}] SHA-256 mismatch: raw={actual_sha} vs parsed={expected_sha}"
                )

            m_entry_value = manifest.get(lpa_code) if isinstance(manifest, dict) else None
            m_entry = m_entry_value if isinstance(m_entry_value, dict) else None
            manifest_matches_document = False
            if m_entry is not None:
                m_sha = m_entry.get("sha256")
                m_lp = m_entry.get("local_path")
                m_url = str(m_entry.get("url") or "")
                if m_sha and (not m_lp or Path(str(m_lp)).name == resolved.name):
                    if actual_sha.lower() != str(m_sha).lower():
                        emit_audit(
                            f"[H1.2] source_documents[{doc_idx}] SHA-256 mismatch vs raw/manifest.json: raw={actual_sha} vs manifest={m_sha}"
                        )
                if m_url == doc_url and m_lp:
                    try:
                        m_resolved = _resolve_raw_path(str(m_lp), raw_dir)
                    except ValueError as exc:
                        emit_audit(f"[H1.2] raw/manifest.json: {exc}")
                        continue
                    if m_resolved == resolved:
                        manifest_matches_document = True
                        m_file_type = str(m_entry.get("file_type") or "").lower()
                        if m_file_type != file_type.lower():
                            emit_audit(f"[H1.2] source_documents[{doc_idx}]: file_type does not match raw/manifest.json")
                            continue

            try:
                extracted_pages = _extract_document_pages(resolved, file_type)
            except Exception as exc:
                emit_audit(f"[H1.2] source_documents[{doc_idx}]: failed to extract raw pages from {resolved.name}: {exc}")
                continue

            entry = (file_type.lower(), extracted_pages)
            if file_type.lower() == "html":
                try:
                    bundled_pages = _html_bundle_pages(extracted_pages.get("html", ""), doc_url)
                    bundle_manifest = m_entry if manifest_matches_document else None
                    expected_subpages = bundle_manifest.get("subpage_urls") if isinstance(bundle_manifest, dict) else None
                    if expected_subpages is not None:
                        if (
                            not isinstance(expected_subpages, list)
                            or not all(isinstance(page_url, str) for page_url in expected_subpages)
                            or len(expected_subpages) != len(set(expected_subpages))
                            or set(bundled_pages) != set(expected_subpages)
                        ):
                            raise ValueError("HTML bundle pages do not match manifest subpages")
                    if bundled_pages:
                        if (
                            not isinstance(expected_subpages, list)
                            or not all(isinstance(page_url, str) for page_url in expected_subpages)
                            or len(expected_subpages) != len(set(expected_subpages))
                            or set(bundled_pages) != set(expected_subpages)
                            or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha)
                            or actual_sha.lower() != expected_sha.lower()
                            or not isinstance(bundle_manifest, dict)
                            or str(bundle_manifest.get("file_type") or "").lower() != "html"
                            or str(bundle_manifest.get("sha256") or "").lower() != actual_sha.lower()
                            or bundle_manifest.get("url") != doc_url
                            or _resolve_raw_path(str(bundle_manifest.get("local_path") or ""), raw_dir) != resolved
                        ):
                            raise ValueError("HTML bundle requires matching source and manifest provenance")
                        bundle_root_key = _source_url_key(doc_url)
                        if bundle_root_key in pages_by_url:
                            pages_by_url.pop(bundle_root_key, None)
                            raise ValueError("HTML bundle root URL collides with another source")
                    else:
                        _register_source_url(doc_url, entry, manifest_source=manifest_matches_document, raw_path=resolved)
                    if any(_source_url_key(page_url) in pages_by_url for page_url in bundled_pages):
                        raise ValueError("HTML bundle page collides with another source URL")
                    bundle_labels = {m.group(2): m.group(1) for m in re.finditer(r"<!--\s*PAGE:\s*([^\s()]+)\s*\((https?://[^)]+)\)\s*-->", extracted_pages.get("html", ""), re.IGNORECASE)}
                    for page_url, html in bundled_pages.items():
                        text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
                        # Each value is one canonical page fragment, not the full bundle.
                        b_map: dict[int | str, str] = {"all": text, "html": html}
                        if (label := bundle_labels.get(page_url, "")) and label not in {"all", "html", "__had_anchors__"}:
                            b_map[label] = text
                        _register_source_url(page_url, ("html", b_map), raw_path=resolved, bundled_page=True)
                        bundle_labels_by_url[_source_url_key(page_url)] = bundle_labels.get(page_url, "")
                except ValueError as exc:
                    emit_audit(f"[H1.2] source_documents[{doc_idx}]: {exc}")
            else:
                _register_source_url(doc_url, entry, manifest_source=manifest_matches_document, raw_path=resolved)
                doc_key = _source_url_key(doc_url)
                if doc_url and file_type.lower() == "pdf" and doc_key not in pdf_paths_by_url:
                    pdf_paths_by_url[doc_key] = resolved
                    cover_empty = [p for p in (1, 2) if p in extracted_pages and _ocr.count_non_whitespace_chars(str(extracted_pages[p])) < _ocr.MIN_EMBEDDED_TEXT_CHARS]
                    if data.get("publication_date") in (None, "") and doc_key not in warned_cover_urls and cover_empty:
                        warned_cover_urls.add(doc_key)
                        warnings.append(f"[H1.2] Cover page(s) {cover_empty} are image-only/near-empty (ocr_required); publication_date is missing")

        def _resolve_pdf_page_ocr(src_url: str, pno: int) -> Any:
            src_key = _source_url_key(src_url)
            key = (src_key, pno)
            if key in pdf_ocr_cache:
                return pdf_ocr_cache[key]
            pdf_path = pdf_paths_by_url.get(src_key)
            if pdf_path is None:
                return None
            if src_key not in pdf_audits_by_url:
                try:
                    pdf_audits_by_url[src_key] = {a.page_number: a for a in _ocr.detect_image_only_pages(pdf_path)}
                except Exception:
                    pdf_audits_by_url[src_key] = {}
            audit = pdf_audits_by_url[src_key].get(pno)
            if audit is not None and audit.ocr_required:
                audit = _ocr.run_selective_ocr(pdf_path, [audit], backend=ocr_backend)[0]
            pdf_ocr_cache[key] = audit
            return audit

        def _verify_against_raw(
            obj: dict[str, Any],
            path: str,
            is_derived: bool = False,
            city_planning_ref: str | None = None,
        ) -> None:
            amt = obj.get("amount_gbp")
            if amt is None:
                return
            cit = obj.get("citation") or {}
            src_url = str(cit.get("source_url") or "")
            pnum = cit.get("page_number")
            lbl = str(cit.get("verbatim_row_label") or "")
            col_hdr, table_id, raw_cell_text = (cit.get(k) for k in ("col_header", "table_id", "raw_cell_text"))
            cell_fields = (col_hdr, table_id, raw_cell_text)
            has_any_cell_evidence = any(value not in (None, "") for value in cell_fields)
            has_complete_cell_evidence = all(value not in (None, "") for value in cell_fields)
            if not is_derived and has_any_cell_evidence and not has_complete_cell_evidence:
                emit_cell_audit(
                    f"[H1.2] {path}: table_id, col_header, and raw_cell_text must be supplied together"
                )

            expected_stream = _expected_funding_stream_for_raw(obj, path)
            expected_measure = _expected_measure_for_raw(path)

            if not src_url or pnum in (None, "") or not lbl:
                msg = f"[H1.2] {path}: raw verification requires source_url, page_number, and verbatim_row_label"
                if not is_derived and has_complete_cell_evidence:
                    emit_cell_audit(msg, contradiction=True)
                else:
                    emit_raw_audit(msg)
                return
            doc_entry = pages_by_url.get(_source_url_key(src_url))
            if doc_entry is None:
                msg = f"[H1.2] {path}: citation source_url does not match a verified source document"
                if not is_derived and has_complete_cell_evidence:
                    emit_cell_audit(msg, contradiction=True)
                else:
                    emit_raw_audit(msg)
                return
            ft, page_map = doc_entry
            if not page_map:
                msg = f"[H1.2] {path}: no extracted text available for cited source document"
                if not is_derived and has_complete_cell_evidence:
                    emit_cell_audit(msg, contradiction=True)
                else:
                    emit_raw_audit(msg)
                return

            p_ints: list[int] = []
            if "all" in page_map:
                anchor = str(pnum).strip()
                had_anchors = bool(page_map.get("__had_anchors__")) or any(
                    k not in {"all", "html", "__had_anchors__"} for k in page_map
                )
                if anchor in {"all", "html", "__had_anchors__"}:
                    emit_raw_audit(f"[H1.2] {path}: synthetic page_number '{anchor}' is not a valid citation anchor")
                    return
                if anchor in page_map:
                    page_text = str(page_map[anchor])
                elif ft == "html":
                    if not had_anchors and anchor == "1":
                        page_text = str(page_map["all"])
                    else:
                        emit_raw_audit(f"[H1.2] {path}: cited HTML anchor '{anchor}' not found in source document")
                        if anchor != bundle_labels_by_url.get(_source_url_key(src_url)):
                            return
                        page_text = str(page_map["all"])
                else:
                    page_text = str(page_map["all"])
            else:
                p_ints = _parse_cited_page_numbers(pnum)
                if not p_ints:
                    emit_raw_audit(f"[H1.2] {path}: unparseable page_number '{pnum}' for {ft} source")
                    return
                missing_pages = [p for p in p_ints if p not in page_map]
                if missing_pages:
                    max_p = max(k for k in page_map if isinstance(k, int)) if page_map else 0
                    emit_raw_audit(f"[H1.2] {path}: cited page {pnum} out of bounds (document has {max_p} pages)")
                    return
                page_text = " ".join(str(page_map[p]) for p in p_ints)
                if ft == "pdf":
                    for p in p_ints:
                        if _ocr.count_non_whitespace_chars(str(page_map[p])) >= _ocr.MIN_EMBEDDED_TEXT_CHARS:
                            continue
                        audit = _resolve_pdf_page_ocr(src_url, p)
                        if audit is None:
                            emit_raw_audit(f"[H1.2] {path}: cited page {p} is image-only/near-empty (ocr_required)")
                        elif audit.ocr_applied and audit.ocr_confidence is not None:
                            if audit.ocr_confidence < _ocr.MIN_OCR_CONFIDENCE:
                                emit_raw_audit(f"[H1.2] {path}: cited page {p} OCR low confidence ({audit.ocr_confidence:.2f}; ocr_required) - human review required")
                            else:
                                hint = " ".join(audit.extracted_text.split())[:80]
                                emit_raw_audit(f"[H1.2] {path}: cited page {p} is ocr_required; OCR candidate (conf={audit.ocr_confidence:.2f}, hint={hint!r}) requires human review")
                        elif audit.ocr_required:
                            emit_raw_audit(f"[H1.2] {path}: cited page {p} is image-only/near-empty (ocr_required)")

            city_amount_context = page_text
            city_pages = _parse_cited_page_numbers(pnum) if ft == "pdf" else []
            if lpa_code == "E09000001" and city_pages:
                city_amount_context = "\n".join(str(page_map[p]) for p in city_pages)
                city_app_ref = re.search(r"\b\d{2}/\d{5}/[A-Z]+\b", lbl)
                if city_app_ref and city_app_ref.group(0) not in city_amount_context:
                    previous_text = page_map.get(min(city_pages) - 1)
                    if previous_text and city_app_ref.group(0) in str(previous_text):
                        city_amount_context = f"{previous_text}\n{city_amount_context}"

            city_row_verified = (
                lpa_code == "E09000001"
                and _city_amount_in_cited_row(float(amt), lbl, city_amount_context, city_planning_ref)
            )

            amount_found_on_page = _amount_appears_on_page(float(amt), page_text)
            prose_only_strategic_remainder = (
                not is_derived
                and not has_any_cell_evidence
                and path == "cil.para_1l_i_retained_in_year_strategic"
                and not amount_found_on_page
                and _positive_strategic_remainder_in_prose(float(amt), lbl, page_text)
            )
            if is_derived:
                formula = _derived_formula(str(obj.get("derivation_note") or ""))
                if formula is None:
                    emit_raw_audit(f"[H1.2] {path}: derived amount requires an explicit, valid arithmetic formula in derivation_note")
                    return
                operands, stated_result = formula
                if abs(stated_result - float(amt)) > 1.0:
                    emit_raw_audit(f"[H1.2] {path}: derivation_note result (£{stated_result:,.2f}) does not match amount_gbp (£{float(amt):,.2f})")
                doc_path = raw_paths_by_url.get(_source_url_key(src_url))
                if doc_path is None:
                    emit_derived_cell_audit(f"[H1.2] {path}: derived components require verified local source bytes")
                else:
                    note = str(obj.get("derivation_note") or "")
                    allowed_component_streams = {expected_stream} if expected_stream else set()
                    if re.search(r"\b(?:ncil|neighbourhood\s+cil)\b", note, re.I):
                        allowed_component_streams.add("Neighbourhood_CIL")
                    components = obj.get("derivation_components")
                    if not isinstance(components, list) or len(components) != len(operands):
                        emit_derived_cell_audit(
                            f"[H1.2] {path}: each derived operand requires one explicit derivation_components citation"
                        )
                    else:
                        parent_table_id = str(cit.get("table_id") or "")
                        if not parent_table_id:
                            emit_derived_cell_audit(
                                f"[H1.2] {path}: derived amount citation requires table_id to bind its component cells"
                            )
                        normalized_note = " ".join(note.casefold().split())
                        for operand, component in zip(operands, components, strict=True):
                            if not isinstance(component, dict):
                                emit_derived_cell_audit(f"[H1.2] {path}: derived component must be an object")
                                continue
                            component_amount = component.get("amount_gbp")
                            component_stream = component.get("funding_stream")
                            component_cit = component.get("citation")
                            if not isinstance(component_amount, (int, float)) or isinstance(component_amount, bool):
                                emit_derived_cell_audit(f"[H1.2] {path}: derived component amount_gbp must be numeric")
                                continue
                            if abs(float(component_amount) - operand) > 0.01:
                                emit_derived_cell_audit(
                                    f"[H1.2] {path}: derivation component amount (£{float(component_amount):,.2f}) does not match formula operand (£{operand:,.2f})"
                                )
                                continue
                            if component_stream not in allowed_component_streams:
                                emit_derived_cell_audit(
                                    f"[H1.2] {path}: derived component (£{operand:,.2f}) funding_stream {component_stream!r} is not allowed for this total"
                                )
                                continue
                            if not isinstance(component_cit, dict):
                                emit_derived_cell_audit(f"[H1.2] {path}: derived component requires a citation object")
                                continue
                            component_source = str(component_cit.get("source_url") or "")
                            component_page = component_cit.get("page_number")
                            component_label = str(component_cit.get("verbatim_row_label") or "")
                            component_table_id = str(component_cit.get("table_id") or "")
                            component_header = str(component_cit.get("col_header") or "")
                            component_raw_text = str(component_cit.get("raw_cell_text") or "")
                            component_table_ref = str(component_cit.get("table_ref") or "")
                            normalized_label = " ".join(component_label.casefold().split())
                            if (
                                not component_source
                                or _source_url_key(component_source) != _source_url_key(src_url)
                                or component_page != pnum
                                or not component_label
                                or not component_table_id
                                or component_table_id != parent_table_id
                                or not component_header
                                or not component_raw_text
                                or (cit.get("table_ref") and component_table_ref != str(cit.get("table_ref")))
                                or not normalized_label
                                or normalized_label not in normalized_note
                            ):
                                emit_derived_cell_audit(
                                    f"[H1.2] {path}: derived component (£{operand:,.2f}) citation must bind the stated row, column, source page, and parent table"
                                )
                                continue
                            if ft == "html":
                                bundle_label = bundle_labels_by_url.get(_source_url_key(component_source), "")
                                bundled_component = str(component_page).strip() == bundle_label and bool(bundle_label)
                                html_page = "all" if bundled_component else component_page
                                component_pages: set[int | str] = {"all"} if bundled_component else {component_page}
                                component_cache_key = (doc_path, str(html_page), _source_url_key(component_source))
                                if component_cache_key not in cells_cache:
                                    # A bundled URL maps to one verified canonical page fragment in page_map,
                                    # so parsing the fragment as a whole remains page-scoped.
                                    cells_cache[component_cache_key] = _tc.extract_html_table_cells(
                                        str(page_map["html"]), html_page
                                    )
                            else:
                                component_page_numbers = _parse_cited_page_numbers(component_page)
                                component_pages = set(component_page_numbers)
                                component_cache_key = (doc_path, str(component_page), _source_url_key(component_source))
                                if component_cache_key not in cells_cache:
                                    cells_cache[component_cache_key] = load_cells_for_document(
                                        doc_path, ft, pages=component_page_numbers
                                    )
                            component_cells = cells_cache[component_cache_key]
                            ok_component, _, component_message = _tc.verify_cell_citation(
                                float(component_amount),
                                component_label,
                                component_cells,
                                col_header=component_header,
                                table_id=component_table_id,
                                raw_cell_text=component_raw_text,
                                page_numbers=component_pages,
                                expected_funding_stream=str(component_stream),
                                expected_reporting_year=str(data.get("reporting_year") or "") or None,
                            )
                            if not ok_component:
                                emit_derived_cell_audit(
                                    f"[H1.2] {path}: derived component (£{operand:,.2f}) source cell verification failed: {component_message}"
                                )
            elif (
                not has_complete_cell_evidence
                and not amount_found_on_page
                and not prose_only_strategic_remainder
                and not _amount_in_pound_million_cell(float(amt), lbl, page_text, data.get("reporting_year"))
                and not (
                    lpa_code == "E09000011"
                    and path.startswith("pot[")
                    and _greenwich_transport_amount_in_prose(float(amt), lbl, page_text)
                )
                and not (
                    lpa_code == "E09000027"
                    and path == "cil.total_unspent_borough_cil_gbp"
                    and _richmond_cil_balance_after_placeholders(float(amt), lbl, page_text)
                )
                and not city_row_verified
            ):
                emit_raw_audit(
                    f"[H1.2] {path}: non-derived amount_gbp (£{float(amt):,.2f}) not found verbatim on cited page {pnum}"
                )

            if lbl and not has_complete_cell_evidence:
                overlap = _label_token_overlap(lbl, page_text)
                if overlap < 0.8:
                    emit_raw_audit(
                        f"[H1.2] {path}: verbatim_row_label ('{lbl}') has low token overlap ({overlap:.0%}) on cited page {pnum}"
                    )

            if (
                not is_derived
                and not prose_only_strategic_remainder
                and not city_row_verified
                and not has_any_cell_evidence
            ):
                emit_raw_audit(f"[H1.2] {path}: non-derived amount requires table_id, col_header, and raw_cell_text")
            elif not is_derived and not prose_only_strategic_remainder and has_complete_cell_evidence:
                doc_path = raw_paths_by_url.get(_source_url_key(src_url))
                if doc_path is None:
                    msg = f"[H1.2] {path}: structured cell evidence requires verified local source bytes"
                    if raw_dir is not None:
                        emit_cell_audit(msg, contradiction=True)
                    else:
                        emit_raw_audit(msg)
                    return
                ckey = (doc_path, str(pnum), _source_url_key(src_url))
                bundle_label = bundle_labels_by_url.get(_source_url_key(src_url), "")
                is_bundled_page = ft == "html" and str(pnum).strip() == bundle_label and bool(bundle_label)
                if is_bundled_page:
                    cited_page_numbers: set[int | str] = {"all"}
                elif ft == "html":
                    cited_page_numbers = {pnum}
                else:
                    cited_page_numbers = set(_parse_cited_page_numbers(pnum))
                if ckey not in cells_cache:
                    cells_cache[ckey] = _tc.extract_html_table_cells(page_map["html"], "all" if is_bundled_page else pnum) if ft == "html" else load_cells_for_document(doc_path, ft, pages=_parse_cited_page_numbers(pnum))
                ok_cell, _, cell_msg = verify_cell_citation(
                    amt, lbl, cells_cache[ckey], col_header=col_hdr, table_id=table_id, raw_cell_text=raw_cell_text,
                    page_numbers=cited_page_numbers, status=obj.get("status"),
                    source_table_type=obj.get("source_table_type"), reporting_basis=obj.get("reporting_basis"),
                    expected_funding_stream=expected_stream, expected_reporting_year=data.get("reporting_year"),
                    expected_measure=expected_measure,
                )
                if not ok_cell:
                    emit_cell_audit(f"[H1.2] {path}: {cell_msg}", contradiction=True)

        for sec_prefix, sec_obj in (("cil", cil), ("s106", s106)):
            for k, v in sec_obj.items():
                if isinstance(v, dict) and "amount_gbp" in v:
                    _verify_against_raw(v, f"{sec_prefix}.{k}", is_derived=bool(v.get("is_derived")))

        for idx, pot in enumerate(pots):
            _verify_against_raw(
                pot,
                f"pot[{idx}]",
                is_derived=False,
                city_planning_ref=(
                    str(pot["planning_ref"])
                    if lpa_code == "E09000001" and pot.get("planning_ref")
                    else None
                ),
            )

        for amount_key, citation_key in scalar_money_fields:
            amount = cil.get(amount_key)
            citation = cil.get(citation_key)
            if amount is not None and isinstance(citation, dict):
                _verify_against_raw(
                    {"amount_gbp": amount, "citation": citation},
                    f"cil.{amount_key}",
                    is_derived=False,
                )

    for anomaly in lint_record_anomalies(data):
        emit_audit(f"[H1.5] {anomaly}")

    if recon.get("needs_human_review"):
        warnings.append("Flagged needs_human_review=true (quarantined from auto-promotion)")

    return len(errors) == 0, errors, warnings


def _all_monetary_fields_withheld(data: dict[str, Any]) -> bool:
    """Return True when every headline, Schedule 2 row amount, reconciliation diff, and transport pot is withheld."""
    cil = data.get("cil_schedule_2_para_1") or {}
    s106 = data.get("s106_schedule_2_para_3") or {}
    recon = data.get("reconciliation_checks") or {}
    if (
        cil.get("total_unspent_borough_cil_gbp") is not None
        or cil.get("mayoral_cil_excluded_gbp") is not None
        or cil.get("ncil_open_bidding_window") is not None
        or recon.get("cil_retained_sum_diff_gbp") is not None
        or recon.get("s106_retained_sum_diff_gbp") is not None
        or data.get("transport_and_active_travel_pots") != []
    ):
        return False
    for sec in (cil, s106):
        for val in sec.values():
            if isinstance(val, dict) and "amount_gbp" in val and val.get("amount_gbp") is not None:
                return False
    return True


def quarantine_record_for_verification(data: dict[str, Any], strict_errors: list[str]) -> None:
    """Quarantine an LPA record in a staging snapshot, withholding all monetary figures and recording audit items."""
    empty_cit = {
        "source_url": "",
        "page_number": None,
        "table_ref": "Schedule 2 Summary",
        "verbatim_row_label": None,
    }
    cil = data.setdefault("cil_schedule_2_para_1", {})
    cil["total_unspent_borough_cil_gbp"] = None
    cil.pop("total_unspent_borough_cil_gbp_citation", None)
    cil["mayoral_cil_excluded_gbp"] = None
    cil.pop("mayoral_cil_excluded_gbp_citation", None)
    cil["ncil_open_bidding_window"] = None
    for sec in (cil, data.setdefault("s106_schedule_2_para_3", {})):
        for val in sec.values():
            if isinstance(val, dict) and "amount_gbp" in val:
                val.update(
                    amount_gbp=None,
                    reporting_basis="not_reported",
                    excludes_mayoral_cil=None,
                    citation=dict(empty_cit),
                )
                val.pop("is_derived", None)
                val.pop("derivation_note", None)
    data["transport_and_active_travel_pots"] = []
    recon = data.setdefault("reconciliation_checks", {})
    recon["cil_retained_sum_diff_gbp"] = None
    recon["s106_retained_sum_diff_gbp"] = None
    recon["needs_human_review"] = True
    recon["headline_needs_review"] = True
    recon["pots_verified_for_search"] = False
    recon["arithmetic_passed"] = False
    flags = list(recon.get("flags") or [])
    for err in strict_errors:
        tag = f"AUTO_QUARANTINED_FOR_VERIFICATION: {err}"
        if tag not in flags:
            flags.append(tag)
    recon["flags"] = flags


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate parsed London IFS JSON files.")
    parser.add_argument("--parsed-dir", required=True, type=Path)
    parser.add_argument("--schema", required=True, type=Path)
    parser.add_argument(
        "--raw-dir", default=None, type=Path,
        help="raw/ directory for source, page, and exact table-cell verification; without it, those source checks are skipped",
    )
    parser.add_argument("--audit-strict", action="store_true", help="Promote all H1 statutory/raw/basis/lifecycle warnings to hard errors")
    parser.add_argument("--strict", action="store_true", help="Fail on any warning (including needs_human_review quarantine)")
    args = parser.parse_args()

    if args.audit_strict and args.raw_dir is None:
        parser.error("--audit-strict requires --raw-dir for source and exact table-cell verification")
    if args.raw_dir is None:
        print("NOTE: --raw-dir not supplied; exact source page and table-cell verification was skipped.")

    schema = json.loads(args.schema.read_text(encoding="utf-8"))
    files = sorted(args.parsed_dir.glob("*.json"))
    if not files:
        print(f"ERROR: No JSON files found in {args.parsed_dir}", file=sys.stderr)
        return 1

    manifest: dict[str, Any] | None = None
    if args.raw_dir is not None:
        manifest_path = args.raw_dir / "manifest.json"
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    failed = 0
    for fpath in files:
        data = json.loads(fpath.read_text(encoding="utf-8"))
        ok, errors, warnings = validate_record(
            data,
            schema,
            audit_strict=args.audit_strict,
            raw_dir=args.raw_dir,
            manifest=manifest,
        )
        lpa = f"{data.get('lpa_code')} ({data.get('lpa_name')})"
        if not ok or (args.strict and warnings):
            failed += 1
            print(f"[FAIL] {lpa} — {fpath.name}")
            for e in errors:
                print(f"   ERROR: {e}")
            for w in warnings:
                print(f"   WARN:  {w}")
        else:
            print(f"[PASS] {lpa} — {len(data.get('transport_and_active_travel_pots', []))} transport pots")
            for w in warnings:
                print(f"   WARN:  {w}")

    print(f"\nValidated {len(files)} LPA files: {len(files) - failed} passed, {failed} failed.")
    return 1 if failed > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Fetch and checksum-verify the main IFS files used by published-status records."""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import urllib.error
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

if __package__:
    from .extraction.fetch_provenance import MAX_FETCH_BYTES, FetchProvenance, fetch_with_fallback
    from .publication_provenance import RAW_PATH_RE, is_verified_main_ifs_source, load_manifest, load_primary_domains
else:
    from extraction.fetch_provenance import MAX_FETCH_BYTES, FetchProvenance, fetch_with_fallback
    from publication_provenance import RAW_PATH_RE, is_verified_main_ifs_source, load_manifest, load_primary_domains

PUBLISHED_STATUSES = {"published_on_time", "published_late", "published_date_unknown"}
CITY_IFS_URL = "https://www.cityoflondon.gov.uk/assets/Services-Environment/infrastructure-funding-statement-2025-26.pdf"
LBBD_IFS_URL = "https://www.lbbd.gov.uk/sites/default/files/2026-10/260930_AMR_2025_26.pdf"
LBBD_IFS_ALIAS_URL = "https://lbbd.gov.uk/sites/default/files/2026-10/260930_AMR_2025_26.pdf"
SOURCE_FETCH_MIRRORS = {
    CITY_IFS_URL: "https://live-cityoflondon.cloud.contensis.com/assets/Services-Environment/infrastructure-funding-statement-2025-26.pdf",
    LBBD_IFS_URL: LBBD_IFS_ALIAS_URL,
}
SOURCE_FETCH_RETRY_HEADERS = {
    LBBD_IFS_URL: {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/pdf,*/*;q=0.8",
        "Referer": "https://www.lbbd.gov.uk/",
    }
}


def _canonical_html_url(body: bytes) -> str:
    soup = BeautifulSoup(body, "html.parser")
    canonicals = soup.find_all("link", rel="canonical")
    if len(canonicals) != 1 or not isinstance(canonicals[0].get("href"), str):
        raise ValueError("HTML source must contain exactly one canonical URL")
    return str(canonicals[0]["href"])


def _same_https_origin(url: str, root_url: str) -> bool:
    parsed, root = urlsplit(url), urlsplit(root_url)
    parsed_host, root_host = parsed.hostname, root.hostname
    return (
        parsed.scheme.lower() == "https"
        and root.scheme.lower() == "https"
        and parsed_host is not None
        and root_host is not None
        and parsed_host.casefold() == root_host.casefold()
        and parsed.port == root.port
        and parsed.username is None
        and parsed.password is None
        and not (
            parsed.path.rstrip("/") == root.path.rstrip("/")
            and parsed.query == root.query
            and parsed.fragment == root.fragment
        )
    )


def _fetch_html_bundle(
    url: str, target: Path, subpage_urls: list[str]
) -> FetchProvenance:
    """Fetch a pinned HTML bundle root and each declared canonical subpage."""
    with tempfile.TemporaryDirectory(prefix=".lcc_html_bundle_", dir=target.parent) as staging_dir:
        root_path = Path(staging_dir) / "root"
        root_provenance = fetch_with_fallback(url, root_path, max_bytes=MAX_FETCH_BYTES)
        root_body = root_path.read_bytes()
        root_canonical = _canonical_html_url(root_body)
        if root_canonical != root_provenance.final_url or not _same_https_origin(root_canonical, url):
            raise ValueError("HTML bundle root canonical URL must use the declared council origin")

        if len(subpage_urls) != len(set(subpage_urls)) or root_canonical not in subpage_urls:
            raise ValueError("HTML bundle manifest must list each canonical page, including the root redirect")

        pages: dict[str, bytes] = {root_canonical: root_body}
        for index, page_url in enumerate(subpage_urls):
            if not _same_https_origin(page_url, url):
                raise ValueError("HTML bundle subpage URL must use the declared council origin")
            if page_url in pages:
                continue
            page_path = Path(staging_dir) / f"page_{index}"
            page_provenance = fetch_with_fallback(page_url, page_path, max_bytes=MAX_FETCH_BYTES)
            body = page_path.read_bytes()
            canonical = _canonical_html_url(body)
            if canonical != page_url or canonical != page_provenance.final_url:
                raise ValueError(f"HTML bundle page did not resolve to its declared canonical URL: {page_url}")
            pages[canonical] = body

        if set(pages) != set(subpage_urls):
            raise ValueError("fetched HTML bundle pages do not match manifest subpage URLs")

        parts: list[bytes] = []
        for page_url, body in pages.items():
            label = urlsplit(page_url).path.rstrip("/").rsplit("/", 1)[-1] or "page"
            parts.append(f"<!-- PAGE: {label} ({page_url}) -->\n".encode("utf-8"))
            parts.append(body)
            if not body.endswith(b"\n"):
                parts.append(b"\n")
        bundle = b"".join(parts)
        if len(bundle) > MAX_FETCH_BYTES:
            raise ValueError(f"HTML bundle exceeded {MAX_FETCH_BYTES} byte limit")
        staged_target = Path(staging_dir) / "bundle"
        staged_target.write_bytes(bundle)
        staged_target.replace(target)
        return FetchProvenance(
            source_url=url,
            final_url=root_provenance.final_url,
            http_status=root_provenance.http_status,
            content_type="text/html",
            sha256=hashlib.sha256(bundle).hexdigest(),
            bytes_written=len(bundle),
            fetched_at_utc=root_provenance.fetched_at_utc,
            capture_method="http_html_bundle",
            etag=root_provenance.etag,
            last_modified=root_provenance.last_modified,
        )


def _fetch_pinned_source(
    url: str,
    target: Path,
    digest: str,
    expected_bytes: int,
    *,
    subpage_urls: list[str] | None = None,
) -> FetchProvenance:
    """Fetch and pin a source, applying only its declared retry or HTML bundle path."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".lcc_published_source_", dir=target.parent) as staging_dir:
        staged_target = Path(staging_dir) / "source"
        if subpage_urls:
            provenance = _fetch_html_bundle(url, staged_target, subpage_urls)
        else:
            try:
                provenance = fetch_with_fallback(url, staged_target, max_bytes=MAX_FETCH_BYTES)
            except urllib.error.HTTPError as error:
                mirror_url = SOURCE_FETCH_MIRRORS.get(url)
                retry_headers = SOURCE_FETCH_RETRY_HEADERS.get(url)
                if error.code != 403:
                    error.add_note(f"pinned_source_url={url}")
                    raise
                if retry_headers is not None:
                    try:
                        provenance = fetch_with_fallback(
                            url,
                            staged_target,
                            max_bytes=MAX_FETCH_BYTES,
                            request_headers=retry_headers,
                        )
                    except urllib.error.HTTPError as retry_error:
                        retry_error.add_note(f"primary_source_url={url}")
                        retry_error.add_note(f"retry_user_agent={retry_headers.get('User-Agent', '')}")
                        if retry_error.code != 403 or mirror_url is None:
                            raise
                        try:
                            provenance = fetch_with_fallback(
                                mirror_url,
                                staged_target,
                                max_bytes=MAX_FETCH_BYTES,
                                request_headers=retry_headers,
                            )
                        except urllib.error.HTTPError as mirror_error:
                            mirror_error.add_note(f"primary_source_url={url}")
                            mirror_error.add_note(f"retry_source_url={mirror_url}")
                            mirror_error.add_note(f"retry_user_agent={retry_headers.get('User-Agent', '')}")
                            raise
                else:
                    if mirror_url is None:
                        error.add_note(f"pinned_source_url={url}")
                        raise
                    try:
                        provenance = fetch_with_fallback(mirror_url, staged_target, max_bytes=MAX_FETCH_BYTES)
                    except urllib.error.HTTPError as retry_error:
                        retry_error.add_note(f"primary_source_url={url}")
                        retry_error.add_note(f"retry_source_url={mirror_url}")
                        raise

        if provenance.sha256.lower() != digest.lower() or provenance.bytes_written != expected_bytes:
            raise ValueError(
                f"{url}: fetched main IFS does not match the manifest checksum and byte count "
                f"(expected sha256={digest}, bytes={expected_bytes}; actual sha256={provenance.sha256}, "
                f"bytes={provenance.bytes_written}, final_url={provenance.final_url})"
            )
        staged_target.replace(target)
        return provenance


def fetch_publication_sources(parsed_dir: Path, raw_dir: Path, *, require_local: bool = False) -> int:
    manifest = load_manifest(raw_dir)
    domains = load_primary_domains()
    verified = 0
    for record_path in sorted(parsed_dir.glob("*.json")):
        record: dict[str, Any] = json.loads(record_path.read_text(encoding="utf-8"))
        status = record.get("compliance_status")
        if status not in PUBLISHED_STATUSES:
            continue
        code = str(record.get("lpa_code") or "")
        entry = manifest.get(code)
        docs = record.get("source_documents")
        main_docs = [doc for doc in docs if isinstance(doc, dict) and doc.get("doc_role") == "main_ifs"] if isinstance(docs, list) else []
        if not isinstance(entry, dict) or len(main_docs) != 1:
            raise ValueError(f"{code}: expected one main IFS and one manifest entry")
        doc = main_docs[0]
        if is_verified_main_ifs_source(doc, code, domains.get(code, ""), record.get("reporting_year"), entry, raw_dir):
            verified += 1
            continue

        local_path = doc.get("local_path")
        url = doc.get("url")
        digest = doc.get("sha256")
        relative_parts = local_path.split("/") if isinstance(local_path, str) else []
        if (
            not isinstance(local_path, str)
            or not RAW_PATH_RE.fullmatch(local_path)
            or not local_path.startswith(f"raw/{code}/")
            or not isinstance(url, str)
            or url not in {entry.get("url"), entry.get("final_url")}
            or not isinstance(digest, str)
            or digest.lower() != str(entry.get("sha256") or "").lower()
            or not isinstance(entry.get("bytes_written"), int)
            or entry["bytes_written"] <= 0
        ):
            raise ValueError(f"{code}: invalid main IFS manifest metadata")

        target = raw_dir.joinpath(*relative_parts[1:])
        if target.exists():
            raise ValueError(f"{code}: local source exists but does not match the manifest checksum")
        if require_local:
            raise ValueError(f"{code}: pinned source is missing from local raw/; remote fetching is disabled")
        try:
            subpage_urls = entry.get("subpage_urls")
            if subpage_urls is not None and (
                not isinstance(subpage_urls, list)
                or not all(isinstance(page_url, str) for page_url in subpage_urls)
            ):
                raise ValueError(f"{code}: manifest subpage_urls must be a list of strings")
            _fetch_pinned_source(
                url,
                target,
                digest,
                entry["bytes_written"],
                subpage_urls=subpage_urls,
            )
        except ValueError as error:
            raise ValueError(f"{code}: {error}") from error
        if not is_verified_main_ifs_source(doc, code, domains.get(code, ""), record.get("reporting_year"), entry, raw_dir):
            raise ValueError(f"{code}: fetched main IFS failed source provenance verification")
        verified += 1
    return verified


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parsed-dir", type=Path, default=Path("parsed"))
    parser.add_argument("--raw-dir", type=Path, default=Path("raw"))
    parser.add_argument(
        "--require-local", action="store_true",
        help="verify only source bytes already present under raw/; do not fetch from council websites",
    )
    args = parser.parse_args()
    count = fetch_publication_sources(args.parsed_dir, args.raw_dir, require_local=args.require_local)
    print(f"Verified {count} main IFS source files for published-status records")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

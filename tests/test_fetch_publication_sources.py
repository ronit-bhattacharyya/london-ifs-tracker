from __future__ import annotations

import hashlib
import json
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import fetch_publication_sources as fetch_module


def _provenance(body: bytes) -> SimpleNamespace:
    return SimpleNamespace(
        sha256=hashlib.sha256(body).hexdigest(),
        bytes_written=len(body),
        final_url="https://source.example/final",
    )


def test_city_origin_retry_requires_exact_manifest_bytes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    body = b"pinned official IFS bytes"
    calls: list[str] = []

    def fake_fetch(url: str, target: Path, *, max_bytes: int) -> SimpleNamespace:
        calls.append(url)
        if url == fetch_module.CITY_IFS_URL:
            raise urllib.error.HTTPError(url, 403, "forbidden", {}, None)
        target.write_bytes(body)
        return _provenance(body)

    monkeypatch.setattr(fetch_module, "fetch_with_fallback", fake_fetch)
    target = tmp_path / "raw" / "E09000001" / "ifs.pdf"

    result = fetch_module._fetch_pinned_source(
        fetch_module.CITY_IFS_URL,
        target,
        hashlib.sha256(body).hexdigest(),
        len(body),
    )

    assert calls == [fetch_module.CITY_IFS_URL, fetch_module.SOURCE_FETCH_MIRRORS[fetch_module.CITY_IFS_URL]]
    assert target.read_bytes() == body
    assert result.sha256 == hashlib.sha256(body).hexdigest()


def test_city_origin_retry_rejects_mismatched_mirror_bytes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[str] = []

    def fake_fetch(url: str, target: Path, *, max_bytes: int) -> SimpleNamespace:
        calls.append(url)
        if url == fetch_module.CITY_IFS_URL:
            raise urllib.error.HTTPError(url, 403, "forbidden", {}, None)
        body = b"different edition"
        target.write_bytes(body)
        return _provenance(body)

    monkeypatch.setattr(fetch_module, "fetch_with_fallback", fake_fetch)
    target = tmp_path / "raw" / "E09000001" / "ifs.pdf"

    with pytest.raises(ValueError, match="checksum and byte count"):
        fetch_module._fetch_pinned_source(fetch_module.CITY_IFS_URL, target, "0" * 64, 25)

    assert len(calls) == 2
    assert not target.exists()


def test_non_403_errors_do_not_use_city_origin_retry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[str] = []

    def fake_fetch(url: str, target: Path, *, max_bytes: int) -> SimpleNamespace:
        calls.append(url)
        raise urllib.error.HTTPError(url, 503, "unavailable", {}, None)

    monkeypatch.setattr(fetch_module, "fetch_with_fallback", fake_fetch)
    target = tmp_path / "raw" / "E09000001" / "ifs.pdf"

    with pytest.raises(urllib.error.HTTPError) as error:
        fetch_module._fetch_pinned_source(fetch_module.CITY_IFS_URL, target, "0" * 64, 25)

    assert error.value.code == 503
    assert error.value.__notes__ == [f"pinned_source_url={fetch_module.CITY_IFS_URL}"]
    assert calls == [fetch_module.CITY_IFS_URL]
    assert not target.exists()


def test_city_origin_retry_failure_reports_both_urls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[str] = []

    def fake_fetch(url: str, target: Path, *, max_bytes: int) -> SimpleNamespace:
        calls.append(url)
        raise urllib.error.HTTPError(url, 403, "forbidden", {}, None)

    monkeypatch.setattr(fetch_module, "fetch_with_fallback", fake_fetch)
    target = tmp_path / "raw" / "E09000001" / "ifs.pdf"

    with pytest.raises(urllib.error.HTTPError) as error:
        fetch_module._fetch_pinned_source(fetch_module.CITY_IFS_URL, target, "0" * 64, 25)

    assert error.value.__notes__ == [
        f"primary_source_url={fetch_module.CITY_IFS_URL}",
        f"retry_source_url={fetch_module.SOURCE_FETCH_MIRRORS[fetch_module.CITY_IFS_URL]}",
    ]
    assert calls == [fetch_module.CITY_IFS_URL, fetch_module.SOURCE_FETCH_MIRRORS[fetch_module.CITY_IFS_URL]]
    assert not target.exists()


def test_lbbd_retry_uses_browser_headers_and_still_pins_bytes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    body = b"pinned LBBD AMR/IFS bytes"
    calls: list[tuple[str, dict[str, str] | None]] = []

    def fake_fetch(
        url: str, target: Path, *, max_bytes: int, request_headers: dict[str, str] | None = None
    ) -> SimpleNamespace:
        calls.append((url, request_headers))
        if request_headers is None:
            raise urllib.error.HTTPError(url, 403, "forbidden", {}, None)
        assert request_headers == fetch_module.SOURCE_FETCH_RETRY_HEADERS[fetch_module.LBBD_IFS_URL]
        target.write_bytes(body)
        return _provenance(body)

    monkeypatch.setattr(fetch_module, "fetch_with_fallback", fake_fetch)
    target = tmp_path / "raw" / "E09000002" / "ifs.pdf"

    result = fetch_module._fetch_pinned_source(
        fetch_module.LBBD_IFS_URL,
        target,
        hashlib.sha256(body).hexdigest(),
        len(body),
    )

    assert calls == [
        (fetch_module.LBBD_IFS_URL, None),
        (fetch_module.LBBD_IFS_URL, fetch_module.SOURCE_FETCH_RETRY_HEADERS[fetch_module.LBBD_IFS_URL]),
    ]
    assert target.read_bytes() == body
    assert result.sha256 == hashlib.sha256(body).hexdigest()


def test_lbbd_alias_retry_still_requires_exact_manifest_bytes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    body = b"pinned LBBD AMR/IFS bytes"
    calls: list[tuple[str, dict[str, str] | None]] = []

    def fake_fetch(
        url: str, target: Path, *, max_bytes: int, request_headers: dict[str, str] | None = None
    ) -> SimpleNamespace:
        calls.append((url, request_headers))
        if url in {fetch_module.LBBD_IFS_URL, fetch_module.LBBD_IFS_ALIAS_URL}:
            if request_headers is None or url == fetch_module.LBBD_IFS_URL:
                raise urllib.error.HTTPError(url, 403, "forbidden", {}, None)
            target.write_bytes(body)
            return _provenance(body)
        raise AssertionError(f"unexpected fetch URL {url}")

    monkeypatch.setattr(fetch_module, "fetch_with_fallback", fake_fetch)
    target = tmp_path / "raw" / "E09000002" / "ifs.pdf"

    result = fetch_module._fetch_pinned_source(
        fetch_module.LBBD_IFS_URL,
        target,
        hashlib.sha256(body).hexdigest(),
        len(body),
    )

    assert calls == [
        (fetch_module.LBBD_IFS_URL, None),
        (fetch_module.LBBD_IFS_URL, fetch_module.SOURCE_FETCH_RETRY_HEADERS[fetch_module.LBBD_IFS_URL]),
        (fetch_module.LBBD_IFS_ALIAS_URL, fetch_module.SOURCE_FETCH_RETRY_HEADERS[fetch_module.LBBD_IFS_URL]),
    ]
    assert target.read_bytes() == body
    assert result.sha256 == hashlib.sha256(body).hexdigest()


def test_html_bundle_fetches_and_pins_every_canonical_page(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root_url = "https://example.gov.uk/ifs"
    intro_url = f"{root_url}/introduction"
    cil_url = f"{root_url}/cil"
    pages = {
        root_url: (
            intro_url,
            f'<html><head><link rel="canonical" href="{intro_url}"></head><body>Intro</body></html>\n'.encode(),
        ),
        cil_url: (
            cil_url,
            f'<html><head><link rel="canonical" href="{cil_url}"></head><body>CIL table</body></html>\n'.encode(),
        ),
    }
    calls: list[str] = []

    def fake_fetch(url: str, target: Path, *, max_bytes: int) -> object:
        calls.append(url)
        final_url, body = pages[url]
        target.write_bytes(body)
        return fetch_module.FetchProvenance(
            source_url=url,
            final_url=final_url,
            http_status=200,
            content_type="text/html",
            sha256=hashlib.sha256(body).hexdigest(),
            bytes_written=len(body),
            fetched_at_utc="2027-01-02T00:00:00+00:00",
            capture_method="http",
        )

    monkeypatch.setattr(fetch_module, "fetch_with_fallback", fake_fetch)
    expected = (
        f"<!-- PAGE: introduction ({intro_url}) -->\n".encode()
        + pages[root_url][1]
        + f"<!-- PAGE: cil ({cil_url}) -->\n".encode()
        + pages[cil_url][1]
    )
    target = tmp_path / "raw" / "E09000004" / "ifs.html"

    result = fetch_module._fetch_pinned_source(
        root_url,
        target,
        hashlib.sha256(expected).hexdigest(),
        len(expected),
        subpage_urls=[intro_url, cil_url],
    )

    assert calls == [root_url, cil_url]
    assert target.read_bytes() == expected
    assert result.sha256 == hashlib.sha256(expected).hexdigest()


def test_require_local_rejects_missing_raw_bytes_without_remote_fetch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    parsed_dir, raw_dir = tmp_path / "parsed", tmp_path / "raw"
    parsed_dir.mkdir()
    raw_dir.mkdir()
    url = "https://www.westminster.gov.uk/ifs-2025-26.pdf"
    body = b"pinned but missing local source"
    doc = {
        "url": url, "file_type": "pdf", "sha256": hashlib.sha256(body).hexdigest(),
        "local_path": "raw/E09000033/ifs_2025_26.pdf", "doc_role": "main_ifs",
        "reporting_year": "2025/26",
    }
    record = {
        "lpa_code": "E09000033", "reporting_year": "2025/26",
        "compliance_status": "published_on_time", "publication_date": "2026-12-15",
        "source_documents": [doc],
    }
    (parsed_dir / "E09000033.json").write_text(json.dumps(record), encoding="utf-8")
    manifest_entry = {
        **doc, "status": "downloaded_manual", "bytes_written": len(body), "final_url": url,
    }
    (raw_dir / "manifest.json").write_text(
        json.dumps({"E09000033": manifest_entry}), encoding="utf-8"
    )

    def fail_if_fetched(*args: object, **kwargs: object) -> None:
        raise AssertionError("remote fetch called")

    monkeypatch.setattr(fetch_module, "_fetch_pinned_source", fail_if_fetched)
    with pytest.raises(ValueError, match="missing from local raw/; remote fetching is disabled"):
        fetch_module.fetch_publication_sources(parsed_dir, raw_dir, require_local=True)


def test_require_local_rejects_missing_manifest_entry_without_remote_fetch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    parsed_dir, raw_dir = tmp_path / "parsed", tmp_path / "raw"
    parsed_dir.mkdir()
    raw_dir.mkdir()
    url = "https://www.westminster.gov.uk/ifs-2025-26.pdf"
    record = {
        "lpa_code": "E09000033", "reporting_year": "2025/26",
        "compliance_status": "published_on_time", "publication_date": "2026-12-15",
        "source_documents": [{
            "url": url, "file_type": "pdf", "sha256": "a" * 64,
            "local_path": "raw/E09000033/ifs_2025_26.pdf", "doc_role": "main_ifs",
            "reporting_year": "2025/26",
        }],
    }
    (parsed_dir / "E09000033.json").write_text(json.dumps(record), encoding="utf-8")
    (raw_dir / "manifest.json").write_text("{}", encoding="utf-8")

    def fail_if_fetched(*args: object, **kwargs: object) -> None:
        raise AssertionError("remote fetch called")

    monkeypatch.setattr(fetch_module, "_fetch_pinned_source", fail_if_fetched)
    with pytest.raises(ValueError, match="expected one main IFS and one manifest entry"):
        fetch_module.fetch_publication_sources(parsed_dir, raw_dir, require_local=True)

"""Tests for open-data transparency metadata, last-checked caveats, and GitHub issue links."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import api.main as api_main
import pytest
from fastapi.testclient import TestClient
from scripts.retrieval_engine import build_index

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def transparency_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified_source_builder) -> TestClient:
    db_path = tmp_path / "transparency.db"
    parsed_dir = verified_source_builder["copy_parsed_dir"](REPO_ROOT / "parsed", tmp_path / "parsed")
    build_index(
        parsed_dir,
        REPO_ROOT / "config" / "london_lpas.csv",
        REPO_ROOT / "config" / "lcc_danger_hotspots_2026.json",
        db_path,
        raw_dir=verified_source_builder["raw_dir"],
    )
    foi_dir = tmp_path / "foi_drafts"
    foi_dir.mkdir()
    (foi_dir / "E09000009_foi_draft.txt").write_text(
        "Please note that based on our check of the Council's public webpages on 2 January 2027, "
        "both ealing.gov.uk and open.ealing.gov.uk stop at the 2024/25 IFS.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(api_main, "DB_PATH", db_path)
    monkeypatch.setattr(api_main, "FOI_DRAFTS_DIR", foi_dir)
    return TestClient(api_main.app)


def test_missing_borough_exposes_full_check_detail_and_submit_issue_url(
    transparency_client: TestClient,
) -> None:
    boroughs = {b["lpa_code"]: b for b in transparency_client.get("/api/boroughs").json()["boroughs"]}
    ealing = boroughs["E09000009"]
    expected_detail = "both ealing.gov.uk and open.ealing.gov.uk stop at the 2024/25 IFS"
    expected_caveat = f"Last checked 2 January 2027: {expected_detail}."
    assert ealing["last_checked_date"] == "2 January 2027"
    assert ealing["last_checked_detail"] == expected_detail
    assert ealing["status_caveat"] == expected_caveat
    submit_parsed = urlsplit(ealing["submit_source_issue_url"])
    assert submit_parsed.scheme == "https" and submit_parsed.netloc == "github.com"
    assert submit_parsed.path == "/ronit-bhattacharyya/london-ifs-tracker/issues/new"
    qs = parse_qs(submit_parsed.query)
    assert "Ealing" in qs["title"][0] and "2 January 2027" in qs["body"][0]

    # Without an FOI webpage-check record, never invent a dated absence claim from manifest timestamps.
    camden = boroughs["E09000007"]
    assert camden["last_checked_date"] is None
    assert camden["last_checked_detail"] is None
    assert "No verified 2025/26 Infrastructure Funding Statement is indexed yet" in camden["status_caveat"]

    search = transparency_client.post("/api/search", json={"query": "cycling", "borough": "Ealing"}).json()
    assert search["abstained"] is True
    assert search["last_checked_date"] == "2 January 2027"
    assert search["status_caveat"] == expected_caveat
    assert search["submit_source_issue_url"].startswith("https://github.com/")

    foi = transparency_client.get("/api/boroughs/E09000009/foi").json()
    assert foi["last_checked_date"] == "2 January 2027"
    assert foi["submit_source_issue_url"].startswith("https://github.com/")
    assert foi["report_issue_url"].startswith("https://github.com/")


def test_quarantined_borough_exposes_verification_needed_and_validate_issue_url(
    transparency_client: TestClient,
) -> None:
    boroughs = {b["lpa_code"]: b for b in transparency_client.get("/api/boroughs").json()["boroughs"]}
    city = boroughs["E09000001"]
    assert city["quarantined"] is True
    assert isinstance(city["verification_needed"], list) and len(city["verification_needed"]) > 0
    validate_parsed = urlsplit(city["validate_issue_url"])
    assert validate_parsed.scheme == "https" and validate_parsed.netloc == "github.com"
    assert "City of London" in parse_qs(validate_parsed.query)["title"][0]

    search = transparency_client.post("/api/search", json={"query": "cycling", "borough": "City of London"}).json()
    assert search["abstained"] is True and search["quarantined"] is True
    assert len(search["verification_needed"]) > 0
    assert search["validate_issue_url"].startswith("https://github.com/")


def test_search_hits_include_report_issue_url_and_traversal_is_safe(
    transparency_client: TestClient,
) -> None:
    assert api_main._extract_foi_check_info("../secret") == (None, None)
    assert api_main._safe_http_url("javascript:alert(1)") is None
    assert api_main._safe_http_url("https://example.org/ifs.pdf") == "https://example.org/ifs.pdf"

    search = transparency_client.post(
        "/api/search",
        json={
            "query": "Pedestrian accessibility improvements Yiewsley West Drayton S106 allocated unspent",
            "borough": "Hillingdon",
        },
    ).json()
    assert len(search["results"]) > 0
    hit = search["results"][0]
    assert hit["pot_id"] == "E09000017-POT-003"
    parsed = urlsplit(hit["report_issue_url"])
    assert parsed.scheme == "https" and parsed.netloc == "github.com"
    qs = parse_qs(parsed.query)
    assert hit["pot_id"] in qs["title"][0]
    assert hit["citation"]["source_url"] in qs["body"][0]


def test_extract_foi_check_info_handles_abbreviations_multiline_and_all_drafts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    foi_dir = tmp_path / "foi_drafts"
    foi_dir.mkdir()
    (foi_dir / "E09000099_foi_draft.txt").write_text(
        "Based on our check of the Council's public webpages on 2 January 2027, "
        "relevant pages\n(e.g. St. Paul's planning page and CIL downloads) stop at the 2024/25 IFS. "
        "Please provide the 2025/26 edition.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(api_main, "FOI_DRAFTS_DIR", foi_dir)
    assert api_main._extract_foi_check_info("E09000099") == (
        "2 January 2027",
        "relevant pages (e.g. St. Paul's planning page and CIL downloads) stop at the 2024/25 IFS",
    )

    (foi_dir / "E09000098_foi_draft.txt").write_text(
        "Based on our check of the Council's public webpages on 2 January 2027, "
        "planning and CIL pages, etc.\nPlease provide the 2025/26 edition.\n",
        encoding="utf-8",
    )
    assert api_main._extract_foi_check_info("E09000098") == (
        "2 January 2027",
        "planning and CIL pages, etc",
    )

    (foi_dir / "E09000097_foi_draft.txt").write_text(
        "Based on our check of the Council's public webpages on 2 January 2027, "
        "the website was checked. 2025/26 reports are unavailable. Please provide them.\n",
        encoding="utf-8",
    )
    assert api_main._extract_foi_check_info("E09000097") == (
        "2 January 2027",
        "the website was checked",
    )

    (foi_dir / "E09000096_foi_draft.txt").write_text(
        "Based on our check of the Council's public webpages on 2 January 2027, "
        "pages (e.g.\nSt. Paul's page) were checked.\nNext sentence.\n",
        encoding="utf-8",
    )
    assert api_main._extract_foi_check_info("E09000096") == (
        "2 January 2027",
        "pages (e.g. St. Paul's page) were checked",
    )

    real_dir = REPO_ROOT / "data" / "foi_drafts"
    checked_drafts = [
        p for p in sorted(real_dir.glob("*_foi_draft.txt"))
        if "check of the Council's public webpages on" in p.read_text(encoding="utf-8")
    ]
    assert len(checked_drafts) > 0
    monkeypatch.setattr(api_main, "FOI_DRAFTS_DIR", real_dir)
    for draft in checked_drafts:
        text = " ".join(draft.read_text(encoding="utf-8").split())
        code = draft.name.removesuffix("_foi_draft.txt")
        date, detail = api_main._extract_foi_check_info(code)
        assert date is not None and re.fullmatch(r"\d{1,2} [A-Z][a-z]+ \d{4}", date), draft.name
        assert detail and "\n" not in detail, draft.name
        assert f"check of the Council's public webpages on {date}, {detail}." in text, draft.name

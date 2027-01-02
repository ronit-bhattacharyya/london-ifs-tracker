"""Bundled HTML pages must remain bound to their own canonical URLs."""
import copy
import hashlib
from pathlib import Path

import pytest
from scripts.extract_and_validate import _html_bundle_pages, _source_url_key, validate_record

ROOT = "https://www.westminster.gov.uk/ifs"
A = "https://www.westminster.gov.uk/ifs/income"
B = "https://www.westminster.gov.uk/ifs/retained"


def _page(url: str, text: str) -> str:
    return f'<html><head><link rel="canonical" href="{url}"></head><body>{text}</body></html>'


def _bundle() -> str:
    return f"<!-- PAGE: income ({A}) -->" + _page(A, "<table id='income-table'><tr><th>Row</th><th>Amount (£)</th></tr><tr><td>Demand notices issued</td><td>£111</td></tr></table>") + f"<!-- PAGE: retained ({B}) -->" + _page(B, "<table id='income-table'><tr><th>Row</th><th>Amount (£)</th></tr><tr><td>Demand notices issued</td><td>£222</td></tr></table>")


@pytest.mark.parametrize("broken", [
    _bundle().replace(f'href="{A}"', f'href="{B}"', 1),
    _bundle().replace(f"retained ({B})", f"retained ({A})"),
    _bundle().replace(B, "https://other.example/ifs/retained"),
    _bundle().replace(B, "https://council.example:444/ifs/retained"),
    f"<!-- PAGE: root ({ROOT}) -->" + _page(ROOT, "root £333"),
])
def test_bundle_rejects_wrong_canonical_duplicate_or_other_authority(broken: str) -> None:
    with pytest.raises(ValueError):
        _html_bundle_pages(broken, ROOT)
    assert _source_url_key(A + "/") != _source_url_key(A)


def test_strict_audit_requires_manifest_hash_and_correct_bundled_page(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    (raw / "E09000033").mkdir(parents=True)
    content = _bundle().encode("utf-8")
    (raw / "E09000033" / "bundle.html").write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    source = {"url": ROOT, "sha256": digest, "file_type": "html", "local_path": "raw/E09000033/bundle.html", "doc_role": "main_ifs", "reporting_year": "2025/26"}
    record = {
        "lpa_code": "E09000033", "reporting_year": "2025/26", "compliance_status": "published_on_time",
        "publication_date": "2026-10-01",
        "source_documents": [source], "reconciliation_checks": {}, "s106_schedule_2_para_3": {},
        "cil_schedule_2_para_1": {"para_1a_demand_notices_issued": {
            "amount_gbp": 111, "reporting_basis": "in_year", "excludes_mayoral_cil": True,
            "citation": {"source_url": A, "page_number": "income", "verbatim_row_label": "Demand notices issued", "table_id": "income-table", "col_header": "Amount (£)", "raw_cell_text": "£111"},
        }}, "transport_and_active_travel_pots": [],
    }
    manifest = {"E09000033": dict(source, status="downloaded", bytes_written=len(content), final_url=ROOT, subpage_urls=[A, B])}
    ok, errors, _ = validate_record(record, raw_dir=raw, manifest=manifest, audit_strict=True)
    assert ok, errors
    wrong_page = copy.deepcopy(record)
    wrong_page["cil_schedule_2_para_1"]["para_1a_demand_notices_issued"]["citation"]["source_url"] = B
    ok, errors, _ = validate_record(wrong_page, raw_dir=raw, manifest=manifest, audit_strict=True)
    assert not ok and any("cited HTML anchor 'income' not found" in error for error in errors)
    sibling_cell = copy.deepcopy(record)
    sibling_citation = sibling_cell["cil_schedule_2_para_1"]["para_1a_demand_notices_issued"]["citation"]
    sibling_citation.update(source_url=B, page_number="retained", raw_cell_text="£111")
    ok, errors, _ = validate_record(sibling_cell, raw_dir=raw, manifest=manifest, audit_strict=True)
    assert not ok and any("raw_cell_text mismatch" in error or "cell mismatch" in error for error in errors), errors
    lowercase_bundle = raw / "E09000033" / "lowercase.html"
    lowercase_bundle.write_text(_bundle().replace("<!-- PAGE:", "<!-- page:"), encoding="utf-8")
    lowercase_source = dict(source, local_path="raw/E09000033/lowercase.html")
    lowercase_source["sha256"] = hashlib.sha256(lowercase_bundle.read_bytes()).hexdigest()
    root_cited_record = copy.deepcopy(record)
    root_cited_record["source_documents"] = [lowercase_source]
    root_cited_record["cil_schedule_2_para_1"]["para_1a_demand_notices_issued"]["citation"]["source_url"] = ROOT
    root_only_manifest = {"E09000033": dict(lowercase_source, status="downloaded", bytes_written=lowercase_bundle.stat().st_size, final_url=ROOT, subpage_urls=[A, B])}
    ok, errors, _ = validate_record(root_cited_record, raw_dir=raw, manifest=root_only_manifest, audit_strict=True)
    assert not ok and any("citation source_url does not match" in error for error in errors)
    subpage_forgery_path = raw / "E09000033" / "subpage.html"
    subpage_forgery_path.write_text(_page(A, "income £111"), encoding="utf-8")
    subpage_forgery = {
        "url": A, "file_type": "html", "local_path": "raw/E09000033/subpage.html",
        "sha256": hashlib.sha256(subpage_forgery_path.read_bytes()).hexdigest(),
    }
    aliases = (f"{A}?receipt=1#receipt", A.replace("council.example", "council.example:0443"), A.replace("income", "%69ncome"), A.replace("/income", "/unused/../income"), A.replace("council.example", "council.example."), A + "/")
    for sources in ([subpage_forgery], [source, subpage_forgery], *([dict(subpage_forgery, url=url)] for url in aliases)):
        forged_record = copy.deepcopy(record)
        forged_record["source_documents"] = sources
        ok, errors, _ = validate_record(forged_record, raw_dir=raw, manifest=manifest, audit_strict=True)
        assert not ok and any("manifest subpage URL must be registered" in error for error in errors)
    root_alias_record = dict(record, source_documents=[dict(subpage_forgery, url=ROOT, file_type="csv", doc_role="main_ifs", reporting_year="2025/26")])
    ok, errors, _ = validate_record(root_alias_record, raw_dir=raw, manifest=manifest, audit_strict=True)
    assert not ok and any("manifest source URL requires its matching manifest path and type" in error for error in errors)
    misdeclared_record = dict(record, source_documents=[dict(source, file_type="csv")])
    ok, errors, _ = validate_record(misdeclared_record, raw_dir=raw, manifest=manifest, audit_strict=True)
    assert not ok and any("marked HTML bundle must be declared as html" in error for error in errors)
    mismatched_manifest = {"E09000033": dict(source, status="downloaded", bytes_written=len(content), final_url=ROOT, file_type="csv", subpage_urls=[A, B])}
    ok, errors, _ = validate_record(record, raw_dir=raw, manifest=mismatched_manifest, audit_strict=True)
    assert not ok and any("file_type does not match raw/manifest.json" in error for error in errors)
    unmarked = raw / "E09000033" / "unmarked.html"
    unmarked.write_text(_page(ROOT, "income £111"), encoding="utf-8")
    unmarked_source = dict(source, local_path="raw/E09000033/unmarked.html")
    unmarked_source["sha256"] = hashlib.sha256(unmarked.read_bytes()).hexdigest()
    unmarked_record = copy.deepcopy(record)
    unmarked_record["source_documents"] = [unmarked_source]
    unmarked_manifest = {"E09000033": dict(unmarked_source, status="downloaded", bytes_written=unmarked.stat().st_size, final_url=ROOT, subpage_urls=[A, B])}
    ok, errors, _ = validate_record(unmarked_record, raw_dir=raw, manifest=unmarked_manifest, audit_strict=True)
    assert not ok and any("HTML bundle pages do not match manifest subpages" in error for error in errors)
    for bad_manifest, bad_record in ((None, record), (None, unmarked_record), ({"E09000033": dict(source, sha256="0" * 64)}, record), ({"E09000033": dict(source)}, record), (manifest, dict(record, source_documents=[dict(subpage_forgery, url="https://www.westminster.gov.uk/unlisted")]))):
        ok, errors, _ = validate_record(bad_record, raw_dir=raw, manifest=bad_manifest, audit_strict=True)
        assert not ok and any("[H1.2]" in error for error in errors)

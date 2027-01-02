"""Strict source checks distinguish a quoted narrative remainder from accounting cells."""

import hashlib
from pathlib import Path
from typing import Any

import pytest
from scripts.extract_and_validate import (
    _amount_appears_on_page,
    _positive_strategic_remainder_in_prose,
    validate_record,
)
from tests.test_properties import URL, _rec

LABEL = "The remainder (£49,202.78) will be retained as strategic CIL"


def _bind_html_source(record: dict[str, Any], content: bytes) -> dict[str, Any]:
    digest = hashlib.sha256(content).hexdigest()
    local_path = "raw/E09000033/ifs.html"
    doc = record["source_documents"][0]
    doc.update(file_type="html", sha256=digest, local_path=local_path)
    return {
        "E09000033": {
            "status": "downloaded",
            "bytes_written": len(content),
            "url": URL,
            "final_url": URL,
            "sha256": digest,
            "local_path": local_path,
            "file_type": "html",
        }
    }


@pytest.mark.parametrize(
    ("amount", "label", "page", "expected"),
    [
        (49_202.78, LABEL, f"Prior text. {LABEL}. Next text.", True),
        (49_202.78, LABEL, f"Prior text (please see section below.) {LABEL}. Next text.", True),
        (49_202.78, LABEL, "The remainder (£49,202.78) will not be retained as strategic CIL.", False),
        (49_202.78, LABEL, f"It is not true that {LABEL[0].lower() + LABEL[1:]}.", False),
        (49_202.78, LABEL, "The remainder (£49,202.78) will be retained as neighbourhood CIL.", False),
        (49_202.78, LABEL, "The remainder (£149,202.78) will be retained as strategic CIL.", False),
        (49_202.79, LABEL, LABEL, False),
        (49_202.78, "Strategic CIL (£49,202.78)", "Strategic CIL (£49,202.78)", False),
        (49_202.78, "The remainder (-£49,202.78) will be retained as strategic CIL", LABEL, False),
    ],
)
def test_prose_remainder_requires_an_exact_cited_sentence(
    amount: float, label: str, page: str, expected: bool
) -> None:
    assert _positive_strategic_remainder_in_prose(amount, label, page) is expected


def test_parenthesized_accounting_cell_is_still_rejected() -> None:
    assert not _amount_appears_on_page(49_202.78, "Strategic CIL (£49,202.78)")
    assert not _amount_appears_on_page(49_202.78, "Strategic CIL (49,202.78)")


@pytest.mark.parametrize("cell", ["Strategic CIL (£49,202.78)", "Strategic CIL (49,202.78)"])
def test_strict_raw_audit_rejects_negative_accounting_cells(tmp_path: Path, cell: str) -> None:
    raw = tmp_path / "raw"
    document = raw / "E09000033" / "ifs.html"
    document.parent.mkdir(parents=True)
    content = f"<html><body>{cell}</body></html>".encode()
    document.write_bytes(content)
    record = _rec()
    manifest = _bind_html_source(record, content)
    field = record["cil_schedule_2_para_1"]["para_1l_i_retained_in_year_strategic"]
    field["amount_gbp"] = 49_202.78
    field["citation"]["verbatim_row_label"] = cell
    _, errors, _ = validate_record(record, raw_dir=raw, manifest=manifest, audit_strict=True)
    assert any(
        "cil.para_1l_i_retained_in_year_strategic" in error and "not found verbatim" in error
        for error in errors
    )


def test_prose_remainder_exception_does_not_apply_to_other_fields(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    document = raw / "E09000033" / "ifs.html"
    document.parent.mkdir(parents=True)
    content = f"<html><body>{LABEL}.</body></html>".encode()
    document.write_bytes(content)
    record = _rec()
    manifest = _bind_html_source(record, content)
    field = record["cil_schedule_2_para_1"]["para_1f_allocated_not_spent"]
    field["amount_gbp"] = 49_202.78
    field["reporting_basis"] = "in_year"
    field["citation"]["verbatim_row_label"] = LABEL
    _, errors, _ = validate_record(record, raw_dir=raw, manifest=manifest, audit_strict=True)
    assert any(
        "cil.para_1f_allocated_not_spent" in error and "not found verbatim" in error
        for error in errors
    )


@pytest.mark.parametrize("sentence,passes", [(LABEL, True), (f"{LABEL}. Next sentence.", True), (LABEL.replace("will be", "will not be"), False)])
def test_strict_raw_audit_checks_the_quoted_sentence(tmp_path: Path, sentence: str, passes: bool) -> None:
    raw = tmp_path / "raw"
    document = raw / "E09000033" / "ifs.html"
    document.parent.mkdir(parents=True)
    body = sentence if sentence.endswith(".") else f"{sentence}."
    content = f"<html><body>{body}</body></html>".encode()
    document.write_bytes(content)
    record = _rec()
    manifest = _bind_html_source(record, content)
    field = record["cil_schedule_2_para_1"]["para_1l_i_retained_in_year_strategic"]
    field["amount_gbp"] = 49_202.78
    field["citation"]["verbatim_row_label"] = LABEL
    assert field["citation"]["source_url"] == URL
    _, errors, _ = validate_record(record, raw_dir=raw, manifest=manifest, audit_strict=True)
    missing_amount = any(
        "cil.para_1l_i_retained_in_year_strategic" in error and "not found verbatim" in error
        for error in errors
    )
    assert missing_amount is not passes


def test_strict_raw_audit_accepts_exact_prose_only_strategic_remainder(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    document = raw / "E09000033" / "ifs_2025_26.html"
    document.parent.mkdir(parents=True)
    content = f"<html><body>{LABEL}.</body></html>".encode()
    document.write_bytes(content)
    record = _rec()
    digest = hashlib.sha256(content).hexdigest()
    record["source_documents"][0]["sha256"] = digest
    field = record["cil_schedule_2_para_1"]["para_1l_i_retained_in_year_strategic"]
    field["amount_gbp"] = 49_202.78
    field["citation"]["verbatim_row_label"] = LABEL
    manifest = {
        "E09000033": {
            "status": "downloaded",
            "bytes_written": len(content),
            "url": URL,
            "final_url": URL,
            "sha256": digest,
            "local_path": "raw/E09000033/ifs_2025_26.html",
            "file_type": "html",
        }
    }
    _, errors, _ = validate_record(
        record, raw_dir=raw, manifest=manifest, audit_strict=True
    )
    assert not any("cil.para_1l_i_retained_in_year_strategic" in error for error in errors), errors

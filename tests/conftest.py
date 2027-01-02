from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import pytest
import scripts.extract_and_validate as validator_module

TEST_PUBLICATION_BYTES = b"Synthetic Westminster 2025/26 Infrastructure Funding Statement source."
TEST_PUBLICATION_SHA256 = hashlib.sha256(TEST_PUBLICATION_BYTES).hexdigest()


@pytest.fixture
def publication_raw_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    raw_dir = tmp_path_factory.mktemp("publication_source") / "raw"
    source_path = raw_dir / "E09000033" / "ifs_2025_26.html"
    source_path.parent.mkdir(parents=True)
    source_path.write_bytes(TEST_PUBLICATION_BYTES)
    manifest = {
        "E09000033": {
            "status": "downloaded",
            "bytes_written": len(TEST_PUBLICATION_BYTES),
            "url": "https://www.westminster.gov.uk/ifs-2025-26.html",
            "final_url": "https://www.westminster.gov.uk/ifs-2025-26.html",
            "sha256": TEST_PUBLICATION_SHA256,
            "local_path": "raw/E09000033/ifs_2025_26.html",
            "file_type": "html",
        }
    }
    (raw_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return raw_dir


@pytest.fixture(autouse=True)
def use_synthetic_publication_sources(publication_raw_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(validator_module, "DEFAULT_RAW_DIR", publication_raw_dir)


@pytest.fixture(scope="module")
def verified_source_builder(tmp_path_factory: pytest.TempPathFactory):
    config_dir = Path(__file__).resolve().parent.parent / "config"
    with (config_dir / "london_lpas.csv").open(encoding="utf-8", newline="") as fh:
        domains = {row["lpa_code"]: row["primary_domain"] for row in csv.DictReader(fh)}

    raw_dir = tmp_path_factory.mktemp("verified_source_builder") / "raw"
    manifest: dict[str, dict[str, object]] = {}

    def attach(record: dict[str, object]) -> None:
        code = str(record["lpa_code"])
        status = record.get("compliance_status")
        if status not in {"published_on_time", "published_late", "published_date_unknown"}:
            return
        domain = domains[code]
        url = f"https://{domain}/synthetic-ifs-2025-26.pdf"
        local_path = f"raw/{code}/synthetic-ifs-2025-26.pdf"
        payload = f"Synthetic {code} 2025/26 Infrastructure Funding Statement".encode()
        digest = hashlib.sha256(payload).hexdigest()
        source_file = raw_dir / code / "synthetic-ifs-2025-26.pdf"
        source_file.parent.mkdir(parents=True, exist_ok=True)
        source_file.write_bytes(payload)

        docs = record.setdefault("source_documents", [])
        assert isinstance(docs, list)
        main_ifs = next((doc for doc in docs if isinstance(doc, dict) and doc.get("doc_role") == "main_ifs"), None)
        if main_ifs is None:
            main_ifs = {"doc_role": "main_ifs"}
            docs.append(main_ifs)
        main_ifs.update(
            url=url,
            file_type="pdf",
            sha256=digest,
            local_path=local_path,
            reporting_year="2025/26",
        )
        manifest[code] = {
            "status": "downloaded",
            "bytes_written": len(payload),
            "url": url,
            "final_url": url,
            "sha256": digest,
            "local_path": local_path,
            "file_type": "pdf",
        }
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def copy_parsed_dir(source: Path, target: Path) -> Path:
        target.mkdir(parents=True, exist_ok=True)
        for source_file in source.glob("*.json"):
            record = json.loads(source_file.read_text(encoding="utf-8"))
            attach(record)
            (target / source_file.name).write_text(json.dumps(record), encoding="utf-8")
        return target

    return {"raw_dir": raw_dir, "attach": attach, "copy_parsed_dir": copy_parsed_dir}

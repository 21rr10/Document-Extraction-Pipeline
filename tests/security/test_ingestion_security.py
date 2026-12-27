"""Security, adversarial corpus, and concurrency tests for IngestionService."""

from __future__ import annotations

import concurrent.futures
import io
import zipfile
from pathlib import Path

from docpipe.adapters.storage.local_fs import LocalFsArtifactStore
from docpipe.domain.states import DocumentState
from docpipe.eval.dataset_loader import load_entries
from docpipe.services.ingestion import IngestionPolicy, IngestionService, sanitize_filename

REPO_MANIFEST = Path("datasets/manifest.json")
REPO_DATASETS_DIR = Path("datasets")


def test_all_adversarial_corpus_fixtures_handled(tmp_path: Path) -> None:
    store = LocalFsArtifactStore(tmp_path / "cas")
    service = IngestionService(store)

    adv_entries = [
        e for e in load_entries(REPO_MANIFEST, include_adversarial=True) if e.is_adversarial
    ]
    assert len(adv_entries) == 10

    for entry in adv_entries:
        outcome = service.ingest_file(REPO_DATASETS_DIR / entry.file_path)
        if entry.expected_route == "QUARANTINED":
            assert outcome.state == DocumentState.QUARANTINED, f"Failed for {entry.doc_id}"
            assert outcome.reason_code == entry.expected_quarantine_reason, (
                f"Expected {entry.expected_quarantine_reason} for {entry.doc_id}, "
                f"got {outcome.reason_code}"
            )
            assert outcome.artifact is None
        else:
            # Prompt injection PDF is structurally valid; blocked downstream.
            assert outcome.state == DocumentState.RECEIVED


def test_valid_corpus_documents_ingested_and_deduped(tmp_path: Path) -> None:
    store = LocalFsArtifactStore(tmp_path / "cas")
    service = IngestionService(store)

    sample = load_entries(REPO_MANIFEST, include_adversarial=False)[:5]
    for entry in sample:
        first = service.ingest_file(REPO_DATASETS_DIR / entry.file_path)
        assert first.state == DocumentState.RECEIVED
        assert first.artifact is not None
        assert first.detected_mime == "application/pdf"

        second = service.ingest_file(REPO_DATASETS_DIR / entry.file_path)
        assert second.state == DocumentState.DEDUPED
        assert second.sha256 == first.sha256


def test_filename_sanitization_and_symlink_rejection(tmp_path: Path) -> None:
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("foo\\bar\\baz.pdf\x00") == "baz.pdf"
    assert sanitize_filename("..") == "unnamed"

    real_file = tmp_path / "real.pdf"
    real_file.write_bytes(b"%PDF-1.7\n%%EOF\n")
    link = tmp_path / "link.pdf"
    link.symlink_to(real_file)

    service = IngestionService(LocalFsArtifactStore(tmp_path / "cas"))
    outcome = service.ingest_file(link)
    assert outcome.state == DocumentState.QUARANTINED
    assert outcome.reason_code == "SYMLINK_REJECTED"

    missing = service.ingest_file(tmp_path / "does_not_exist.pdf")
    assert missing.state == DocumentState.QUARANTINED
    assert missing.reason_code == "FILE_NOT_FOUND"


def test_size_limit_extension_and_zip_bomb_guards(tmp_path: Path) -> None:
    store = LocalFsArtifactStore(tmp_path / "cas")
    policy = IngestionPolicy(max_file_bytes=200, max_office_expanded_bytes=500)
    service = IngestionService(store, policy=policy)

    big_file = tmp_path / "big.pdf"
    big_file.write_bytes(b"%PDF-1.7\n" + b"A" * 300 + b"\n%%EOF\n")
    assert service.ingest_file(big_file).reason_code == "SIZE_LIMIT_EXCEEDED"

    bad_ext = tmp_path / "script.sh"
    bad_ext.write_bytes(b"#!/bin/sh\necho hi\n")
    assert service.ingest_file(bad_ext).reason_code == "INVALID_MIME"

    # Build valid tiny DOCX zip whose uncompressed entry exceeds max_office_expanded_bytes.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "X" * 2000)
    zip_bytes = buf.getvalue()
    service_large_raw = IngestionService(
        store, policy=IngestionPolicy(max_office_expanded_bytes=500)
    )
    assert service_large_raw.ingest_bytes(zip_bytes, "bomb.docx").reason_code == "ZIP_BOMB_DETECTED"


def test_concurrent_ingest_dedup_single_stored_object(tmp_path: Path) -> None:
    store = LocalFsArtifactStore(tmp_path / "cas")
    service = IngestionService(store)
    pdf_bytes = b"%PDF-1.7\nconcurrent-test\n%%EOF\n"

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        outcomes = list(
            pool.map(lambda i: service.ingest_bytes(pdf_bytes, f"doc_{i}.pdf"), range(10))
        )

    assert all(o.state in {DocumentState.RECEIVED, DocumentState.DEDUPED} for o in outcomes)
    assert len({o.sha256 for o in outcomes}) == 1
    stored_objects = [p for p in (tmp_path / "cas" / "objects").rglob("*") if p.is_file()]
    assert len(stored_objects) == 1

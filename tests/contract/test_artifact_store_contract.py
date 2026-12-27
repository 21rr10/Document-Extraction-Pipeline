"""Shared contract test suite executed against every ArtifactStorePort implementation."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from docpipe.adapters.storage.gdrive_sync import DriveSyncConfig, GoogleDriveSyncStub
from docpipe.adapters.storage.local_fs import LocalFsArtifactStore
from docpipe.domain.errors import IngestionError
from docpipe.domain.models import ArtifactRef
from docpipe.ports.storage import ArtifactStorePort


class InMemoryArtifactStore:
    """Reference in-memory implementation of ArtifactStorePort."""

    def __init__(self) -> None:
        self._data: dict[str, bytes] = {}

    def put(self, raw_bytes: bytes, mime_type: str, original_filename: str) -> ArtifactRef:
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        self._data.setdefault(sha256, raw_bytes)
        safe_name = Path(original_filename.replace("\x00", "")).name or "unnamed"
        return ArtifactRef(
            sha256=sha256,
            mime_type=mime_type,
            size_bytes=len(raw_bytes),
            original_filename=safe_name,
            storage_uri=f"mem://{sha256}",
        )

    def get(self, sha256: str) -> bytes:
        if sha256 not in self._data:
            raise IngestionError(f"Not found: {sha256}")
        return self._data[sha256]

    def exists(self, sha256: str) -> bool:
        return sha256 in self._data


@pytest.fixture(params=["memory", "local_fs"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> ArtifactStorePort:
    if request.param == "memory":
        return InMemoryArtifactStore()
    return LocalFsArtifactStore(tmp_path / "cas")


def test_put_get_exists_and_dedup(store: ArtifactStorePort) -> None:
    payload = b"%PDF-1.7\nhello world\n%%EOF\n"
    expected_sha = hashlib.sha256(payload).hexdigest()

    assert not store.exists(expected_sha)
    ref1 = store.put(payload, "application/pdf", "../../secret/invoice.pdf")
    assert ref1.sha256 == expected_sha
    assert ref1.size_bytes == len(payload)
    assert ref1.original_filename == "invoice.pdf"
    assert store.exists(expected_sha)
    assert store.get(expected_sha) == payload

    # Idempotent re-put of identical bytes
    ref2 = store.put(payload, "application/pdf", "copy.pdf")
    assert ref2.sha256 == ref1.sha256
    assert ref2.storage_uri == ref1.storage_uri


def test_get_missing_raises(store: ArtifactStorePort) -> None:
    missing = "0" * 64
    with pytest.raises(IngestionError):
        store.get(missing)


def test_local_fs_rejects_invalid_keys(tmp_path: Path) -> None:
    fs_store = LocalFsArtifactStore(tmp_path / "cas")
    with pytest.raises(IngestionError, match="Invalid SHA-256"):
        fs_store.exists("../../etc/passwd")
    with pytest.raises(IngestionError, match="Invalid SHA-256"):
        fs_store.get("not-a-sha")


def test_gdrive_sync_stub(tmp_path: Path) -> None:
    fs_store = LocalFsArtifactStore(tmp_path / "cas")
    ref = fs_store.put(b"%PDF-1.7\n%%EOF\n", "application/pdf", "a.pdf")

    disabled = GoogleDriveSyncStub()
    assert not disabled.enabled
    assert disabled.sync_artifact(ref) is None

    enabled = GoogleDriveSyncStub(DriveSyncConfig(enabled=True, folder_id="folder123"))
    assert enabled.enabled
    assert enabled.sync_artifact(ref) == f"gdrive://folder123/{ref.sha256}"

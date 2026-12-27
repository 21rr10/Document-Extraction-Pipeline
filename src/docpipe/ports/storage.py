"""Content-addressable artifact storage port."""

from __future__ import annotations

from typing import Protocol

from docpipe.domain.models import ArtifactRef


class ArtifactStorePort(Protocol):
    """Port for immutable raw and derived document storage."""

    def put(self, raw_bytes: bytes, mime_type: str, original_filename: str) -> ArtifactRef:
        """Persist raw bytes atomically and return an immutable ArtifactRef."""

    def get(self, sha256: str) -> bytes:
        """Retrieve raw bytes by lowercase hex SHA-256 digest."""

    def exists(self, sha256: str) -> bool:
        """Return True if an artifact with this SHA-256 digest is already stored."""

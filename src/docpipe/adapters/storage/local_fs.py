"""Local filesystem content-addressable storage (CAS) adapter."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Final

from docpipe.domain.errors import IngestionError
from docpipe.domain.models import ArtifactRef

_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")


def _validate_sha256(sha256: str) -> str:
    if not _SHA256_RE.match(sha256):
        raise IngestionError(
            f"Invalid SHA-256 storage key: {sha256!r}.",
            context={"sha256": sha256[:80]},
        )
    return sha256


class LocalFsArtifactStore:
    """Thread-safe, atomic sharded CAS store on the local filesystem.

    Layout: ``<root>/objects/<sha[:2]>/<sha[2:4]>/<sha>``.
    """

    def __init__(self, root_dir: Path) -> None:
        self._root = root_dir.resolve()
        self._objects_dir = self._root / "objects"
        self._objects_dir.mkdir(parents=True, exist_ok=True)

    @property
    def root_dir(self) -> Path:
        return self._root

    def _object_path(self, sha256: str) -> Path:
        valid_sha = _validate_sha256(sha256)
        candidate = (self._objects_dir / valid_sha[:2] / valid_sha[2:4] / valid_sha).resolve()
        if self._objects_dir not in candidate.parents:
            raise IngestionError("Resolved storage path escapes CAS root.")
        return candidate

    def exists(self, sha256: str) -> bool:
        return self._object_path(sha256).is_file()

    def put(self, raw_bytes: bytes, mime_type: str, original_filename: str) -> ArtifactRef:
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        target = self._object_path(sha256)
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp_")
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw_bytes)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_path, target)
            except OSError:
                tmp_path.unlink(missing_ok=True)
                raise

        safe_name = Path(original_filename.replace("\x00", "")).name or "unnamed"
        return ArtifactRef(
            sha256=sha256,
            mime_type=mime_type,
            size_bytes=len(raw_bytes),
            original_filename=safe_name,
            storage_uri=f"file://{target}",
        )

    def get(self, sha256: str) -> bytes:
        target = self._object_path(sha256)
        if not target.is_file():
            raise IngestionError(
                f"Artifact not found in CAS store: {sha256}",
                context={"sha256": sha256},
            )
        return target.read_bytes()

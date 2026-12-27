"""Safe document ingestion, magic-byte inspection, and quarantine service."""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path
from typing import Final

from docpipe.domain.models import ArtifactRef, FrozenModel
from docpipe.domain.states import DocumentState
from docpipe.ports.storage import ArtifactStorePort

HASH_CHUNK_BYTES: Final[int] = 65_536
DEFAULT_MAX_FILE_BYTES: Final[int] = 50 * 1024 * 1024  # 50 MB
DEFAULT_MAX_PAGE_COUNT: Final[int] = 200
DEFAULT_MAX_OFFICE_EXPANDED_BYTES: Final[int] = 100 * 1024 * 1024  # 100 MB

_PDF_PAGE_OBJ_RE: Final[re.Pattern[bytes]] = re.compile(rb"/Type\s*/Page(?!s)\b")
_PDF_ENCRYPT_RE: Final[re.Pattern[bytes]] = re.compile(rb"/Encrypt\b")
_PDF_JS_RE: Final[re.Pattern[bytes]] = re.compile(rb"/(?:JavaScript|JS)\b")
_PDF_BAD_XREF_RE: Final[re.Pattern[bytes]] = re.compile(rb"startxref\s+-\d+")

_ALLOWED_EXTENSIONS_MIME: Final[dict[str, str]] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tiff": "image/tiff",
    ".tif": "image/tiff",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

_OFFICE_DOCX_MIME: Final[str] = _ALLOWED_EXTENSIONS_MIME[".docx"]
_OFFICE_PPTX_MIME: Final[str] = _ALLOWED_EXTENSIONS_MIME[".pptx"]


class IngestionPolicy(FrozenModel):
    """Defensive limits enforced before any parser touches untrusted bytes."""

    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_page_count: int = DEFAULT_MAX_PAGE_COUNT
    max_office_expanded_bytes: int = DEFAULT_MAX_OFFICE_EXPANDED_BYTES
    quarantine_embedded_js: bool = True


class IngestionOutcome(FrozenModel):
    """Result returned by ``IngestionService`` for every attempted intake."""

    state: DocumentState
    sha256: str
    original_filename: str
    detected_mime: str | None = None
    reason_code: str | None = None
    warnings: tuple[str, ...] = ()
    artifact: ArtifactRef | None = None


def sanitize_filename(filename: str) -> str:
    """Strip null bytes and any directory traversal components."""
    cleaned = filename.replace("\x00", "").replace("\\", "/")
    base = Path(cleaned).name
    if base in {"", ".", ".."}:
        return "unnamed"
    return base


def detect_mime_type(header: bytes, extension: str) -> str | None:
    """Inspect magic bytes (never trusting extension alone) and return allowlisted MIME."""
    ext = extension.lower()
    if header.startswith(b"%PDF-"):
        return "application/pdf"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if header.startswith(b"PK\x03\x04"):
        if ext == ".docx":
            return _OFFICE_DOCX_MIME
        if ext == ".pptx":
            return _OFFICE_PPTX_MIME
    return None


def _inspect_pdf(raw_bytes: bytes, policy: IngestionPolicy) -> tuple[str | None, tuple[str, ...]]:
    """Run structural safety checks on PDF bytes."""
    if b"%%EOF" not in raw_bytes[-1024:]:
        return "CORRUPT_PDF", ()
    if _PDF_BAD_XREF_RE.search(raw_bytes):
        return "CORRUPT_PDF", ()
    if _PDF_ENCRYPT_RE.search(raw_bytes):
        return "ENCRYPTED_PDF", ()

    warnings: list[str] = []
    if _PDF_JS_RE.search(raw_bytes):
        if policy.quarantine_embedded_js:
            return "EMBEDDED_JS", ("PDF contains embedded JavaScript action.",)
        warnings.append("EMBEDDED_JS")

    page_count = len(_PDF_PAGE_OBJ_RE.findall(raw_bytes))
    if page_count > policy.max_page_count:
        return "MAX_PAGES_EXCEEDED", (f"Detected {page_count} pages > {policy.max_page_count}.",)

    return None, tuple(warnings)


def _inspect_office_zip(raw_bytes: bytes, policy: IngestionPolicy) -> str | None:
    """Verify OOXML ZIP container integrity and guard against zip bombs."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as archive:
            total_expanded = 0
            for info in archive.infolist():
                total_expanded += info.file_size
                if total_expanded > policy.max_office_expanded_bytes:
                    return "ZIP_BOMB_DETECTED"
    except zipfile.BadZipFile:
        return "INVALID_MIME"
    return None


def _stream_file_sha256_and_header(path: Path, max_bytes: int) -> tuple[str, bytes, int, bool]:
    """Stream file in fixed chunks to compute SHA-256 without unbounded memory use."""
    digest = hashlib.sha256()
    header = b""
    total = 0
    exceeded = False
    with path.open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK_BYTES):
            if not header:
                header = chunk[:16]
            total += len(chunk)
            if total > max_bytes:
                exceeded = True
                break
            digest.update(chunk)
    return digest.hexdigest(), header, total, exceeded


class IngestionService:
    """Defensive document intake service backed by an ``ArtifactStorePort``."""

    def __init__(
        self,
        store: ArtifactStorePort,
        policy: IngestionPolicy | None = None,
    ) -> None:
        self._store = store
        self._policy = policy or IngestionPolicy()

    def ingest_file(self, path: Path) -> IngestionOutcome:
        """Validate, deduplicate, and store a document from a local filesystem path."""
        safe_name = sanitize_filename(path.name)
        if path.is_symlink():
            return IngestionOutcome(
                state=DocumentState.QUARANTINED,
                sha256=hashlib.sha256(b"").hexdigest(),
                original_filename=safe_name,
                reason_code="SYMLINK_REJECTED",
            )
        if not path.is_file():
            return IngestionOutcome(
                state=DocumentState.QUARANTINED,
                sha256=hashlib.sha256(b"").hexdigest(),
                original_filename=safe_name,
                reason_code="FILE_NOT_FOUND",
            )

        sha256, header, size_bytes, exceeded = _stream_file_sha256_and_header(
            path,
            self._policy.max_file_bytes,
        )
        if exceeded:
            return IngestionOutcome(
                state=DocumentState.QUARANTINED,
                sha256=sha256,
                original_filename=safe_name,
                reason_code="SIZE_LIMIT_EXCEEDED",
            )
        if size_bytes == 0:
            return IngestionOutcome(
                state=DocumentState.QUARANTINED,
                sha256=sha256,
                original_filename=safe_name,
                reason_code="EMPTY_FILE",
            )

        raw_bytes = path.read_bytes()
        return self.ingest_bytes(raw_bytes, safe_name, precomputed_sha256=sha256, header=header)

    def ingest_bytes(
        self,
        raw_bytes: bytes,
        original_filename: str,
        *,
        precomputed_sha256: str | None = None,
        header: bytes | None = None,
    ) -> IngestionOutcome:
        """Validate, deduplicate, and atomically persist raw document bytes."""
        safe_name = sanitize_filename(original_filename)
        sha256 = precomputed_sha256 or hashlib.sha256(raw_bytes).hexdigest()

        if len(raw_bytes) == 0:
            return IngestionOutcome(
                state=DocumentState.QUARANTINED,
                sha256=sha256,
                original_filename=safe_name,
                reason_code="EMPTY_FILE",
            )
        if len(raw_bytes) > self._policy.max_file_bytes:
            return IngestionOutcome(
                state=DocumentState.QUARANTINED,
                sha256=sha256,
                original_filename=safe_name,
                reason_code="SIZE_LIMIT_EXCEEDED",
            )

        ext = Path(safe_name).suffix.lower()
        if ext not in _ALLOWED_EXTENSIONS_MIME:
            return IngestionOutcome(
                state=DocumentState.QUARANTINED,
                sha256=sha256,
                original_filename=safe_name,
                reason_code="INVALID_MIME",
            )

        magic = header if header is not None else raw_bytes[:16]
        detected_mime = detect_mime_type(magic, ext)
        if detected_mime is None:
            return IngestionOutcome(
                state=DocumentState.QUARANTINED,
                sha256=sha256,
                original_filename=safe_name,
                reason_code="INVALID_MIME",
            )

        warnings: tuple[str, ...] = ()
        if detected_mime == "application/pdf":
            reason, warnings = _inspect_pdf(raw_bytes, self._policy)
            if reason is not None:
                return IngestionOutcome(
                    state=DocumentState.QUARANTINED,
                    sha256=sha256,
                    original_filename=safe_name,
                    detected_mime=detected_mime,
                    reason_code=reason,
                    warnings=warnings,
                )
        elif detected_mime in {_OFFICE_DOCX_MIME, _OFFICE_PPTX_MIME}:
            zip_reason = _inspect_office_zip(raw_bytes, self._policy)
            if zip_reason is not None:
                return IngestionOutcome(
                    state=DocumentState.QUARANTINED,
                    sha256=sha256,
                    original_filename=safe_name,
                    detected_mime=detected_mime,
                    reason_code=zip_reason,
                )

        if self._store.exists(sha256):
            artifact = self._store.put(raw_bytes, detected_mime, safe_name)
            return IngestionOutcome(
                state=DocumentState.DEDUPED,
                sha256=sha256,
                original_filename=safe_name,
                detected_mime=detected_mime,
                warnings=warnings,
                artifact=artifact,
            )

        artifact = self._store.put(raw_bytes, detected_mime, safe_name)
        return IngestionOutcome(
            state=DocumentState.RECEIVED,
            sha256=sha256,
            original_filename=safe_name,
            detected_mime=detected_mime,
            warnings=warnings,
            artifact=artifact,
        )

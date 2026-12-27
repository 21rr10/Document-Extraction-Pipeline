"""Document parsing adapter port."""

from __future__ import annotations

from typing import Protocol

from docpipe.domain.models import ArtifactRef, ParsedDocument, ParseOptions


class DocumentParserPort(Protocol):
    """Port implemented by pypdfium2, Docling, or paid API parsers."""

    def parse(self, artifact: ArtifactRef, options: ParseOptions) -> ParsedDocument:
        """Parse an artifact into the canonical ParsedDocument IR."""

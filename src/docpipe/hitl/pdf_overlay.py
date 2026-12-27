"""Color-coded bounding box overlay renderer for HITL visual review."""

from __future__ import annotations

from collections.abc import Sequence

from PIL import Image, ImageDraw

from docpipe.domain.models import FieldMetadata, GroundingStatus

_COLORS: dict[str, tuple[int, int, int]] = {
    "grounded": (34, 197, 94),  # Green
    "warning": (245, 158, 11),  # Amber
    "error": (239, 68, 68),  # Red
}


def _color_for_status(status: GroundingStatus) -> tuple[int, int, int]:
    if status in {GroundingStatus.EXACT, GroundingStatus.NORMALIZED_EXACT}:
        return _COLORS["grounded"]
    if status in {GroundingStatus.FUZZY_HIGH, GroundingStatus.VISUAL_ONLY_UNVERIFIED}:
        return _COLORS["warning"]
    return _COLORS["error"]


def draw_evidence_overlays(
    page_image: Image.Image,
    field_metadata: Sequence[FieldMetadata],
    *,
    page_number: int,
    line_width: int = 3,
) -> Image.Image:
    """Return a copy of ``page_image`` with color-coded evidence bboxes drawn."""
    canvas = page_image.convert("RGB").copy()
    draw = ImageDraw.Draw(canvas)
    width, height = canvas.size

    for meta in field_metadata:
        ev = meta.evidence
        if ev is None or ev.bbox is None or ev.page_number != page_number:
            continue
        box = ev.bbox
        x0 = int(box.x0 * width)
        y0 = int(box.y0 * height)
        x1 = int(box.x1 * width)
        y1 = int(box.y1 * height)
        color = _color_for_status(meta.grounding_status)
        draw.rectangle((x0, y0, x1, y1), outline=color, width=line_width)
        draw.text((x0 + 2, max(0, y0 - 12)), meta.field_path, fill=color)

    return canvas

"""Deterministic raster image preprocessing (EXIF, DPI cap, deskew, contrast)."""

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, ImageOps


@dataclass(frozen=True)
class PreparedImage:
    """Derived normalized image artifact (never mutates original bytes)."""

    image: Image.Image
    applied_skew_angle: float
    was_deskewed: bool
    width: int
    height: int
    mode: str


def apply_exif_orientation(image: Image.Image) -> Image.Image:
    """Normalize image orientation according to EXIF tags."""
    transposed = ImageOps.exif_transpose(image)
    return transposed if transposed is not None else image


def _horizontal_projection_variance(binary_img: Image.Image) -> float:
    """Compute variance of ink pixel counts across horizontal rows."""
    width, height = binary_img.size
    if width == 0 or height == 0:
        return 0.0
    raw = binary_img.tobytes()
    row_sums: list[int] = []
    for y in range(height):
        offset = y * width
        # Ink pixels are 0 (black) in our thresholded mask.
        ink = width - sum(1 for px in raw[offset : offset + width] if px > 0)
        row_sums.append(ink)
    mean = sum(row_sums) / height
    return sum((val - mean) ** 2 for val in row_sums) / height


def estimate_skew_angle(
    image: Image.Image,
    *,
    max_angle: float = 12.0,
    coarse_step: float = 1.0,
    fine_step: float = 0.25,
) -> float:
    """Estimate document skew angle in degrees using horizontal projection variance.

    Positive return value means the image should be rotated by ``+angle`` degrees
    (counter-clockwise in Pillow) to straighten text lines.
    """
    gray = image.convert("L")
    max_dim = 240
    scale = min(1.0, max_dim / max(gray.width, gray.height, 1))
    if scale < 1.0:
        small = gray.resize(
            (max(1, int(gray.width * scale)), max(1, int(gray.height * scale))),
            resample=Image.Resampling.BILINEAR,
        )
    else:
        small = gray

    binary = small.point(lambda p: 255 if p > 180 else 0)
    bg = 255

    best_angle = 0.0
    best_score = _horizontal_projection_variance(binary)

    # Coarse sweep across [-max_angle, +max_angle]
    angle = -max_angle
    while angle <= max_angle + 1e-9:
        if abs(angle) > 1e-6:
            rotated = binary.rotate(angle, resample=Image.Resampling.NEAREST, fillcolor=bg)
            score = _horizontal_projection_variance(rotated)
            if score > best_score:
                best_score = score
                best_angle = angle
        angle += coarse_step

    # Fine refinement around coarse peak
    fine_start = max(-max_angle, best_angle - coarse_step)
    fine_end = min(max_angle, best_angle + coarse_step)
    angle = fine_start
    while angle <= fine_end + 1e-9:
        rotated = binary.rotate(angle, resample=Image.Resampling.NEAREST, fillcolor=bg)
        score = _horizontal_projection_variance(rotated)
        if score > best_score:
            best_score = score
            best_angle = angle
        angle += fine_step

    return round(best_angle, 2)


def normalize_scan_image(
    image: Image.Image,
    *,
    deskew: bool = True,
    grayscale: bool = False,
    autocontrast: bool = False,
    max_long_edge_px: int = 2550,
    min_deskew_angle: float = 0.5,
    max_deskew_angle: float = 15.0,
) -> PreparedImage:
    """Normalize orientation, resolution, optional contrast, and skew on a page image."""
    working = apply_exif_orientation(image).copy()

    # Cap resolution (~300 DPI for 8.5x11 letter is 2550px x 3300px)
    long_edge = max(working.width, working.height)
    if long_edge > max_long_edge_px:
        ratio = max_long_edge_px / long_edge
        working = working.resize(
            (max(1, int(working.width * ratio)), max(1, int(working.height * ratio))),
            resample=Image.Resampling.LANCZOS,
        )

    if grayscale:
        working = working.convert("L")
    if autocontrast:
        working = ImageOps.autocontrast(working, cutoff=1)

    applied_angle = 0.0
    was_deskewed = False
    if deskew:
        angle = estimate_skew_angle(working)
        if min_deskew_angle < abs(angle) < max_deskew_angle:
            fill: int | tuple[int, ...] = 255 if working.mode == "L" else (255, 255, 255)
            working = working.rotate(
                angle,
                resample=Image.Resampling.BILINEAR,
                fillcolor=fill,
            )
            applied_angle = angle
            was_deskewed = True

    return PreparedImage(
        image=working,
        applied_skew_angle=applied_angle,
        was_deskewed=was_deskewed,
        width=working.width,
        height=working.height,
        mode=working.mode,
    )


def normalize_image_bytes(
    raw_bytes: bytes,
    *,
    deskew: bool = True,
    grayscale: bool = False,
    autocontrast: bool = False,
) -> PreparedImage:
    """Decode raw raster image bytes and apply ``normalize_scan_image``."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        return normalize_scan_image(
            img,
            deskew=deskew,
            grayscale=grayscale,
            autocontrast=autocontrast,
        )

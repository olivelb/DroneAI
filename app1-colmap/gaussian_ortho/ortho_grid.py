"""CPU-safe orthographic pixel-grid snapping and conservative culling bounds."""

from __future__ import annotations

import math
from typing import Any

import numpy as np


def _grid_axis_pixels(span: float, gsd: float) -> int:
    ratio = span / gsd
    if not math.isfinite(ratio) or ratio <= 0.0:
        raise ValueError(f"Invalid ortho axis span {span} for GSD {gsd}")
    nearest = round(ratio)
    if nearest >= 1 and abs(ratio - nearest) <= 1.0e-9:
        return nearest
    return math.ceil(ratio)


def snap_ortho_grid(
    x_min: float,
    x_max: float,
    y_min: float,
    y_max: float,
    gsd: float,
    pixel_dimensions: tuple[int, int] | None = None,
) -> tuple[int, int, tuple[float, float, float, float]]:
    """Return one NW-anchored pixel grid shared by single-tile, chunked, and GeoTIFF outputs."""
    if not math.isfinite(gsd) or gsd <= 0.0:
        raise ValueError(f"Invalid ortho GSD: {gsd}")
    if pixel_dimensions is None:
        width = _grid_axis_pixels(x_max - x_min, gsd)
        height = _grid_axis_pixels(y_max - y_min, gsd)
        eff_x_max = x_min + width * gsd
        eff_y_min = y_max - height * gsd
        return width, height, (x_min, eff_x_max, eff_y_min, y_max)
    width, height = pixel_dimensions
    tolerance = max(abs(gsd) * 1.0e-6, 1.0e-12)
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid ortho dimensions: {width}x{height}")
    if (
        abs((x_max - x_min) - width * gsd) > tolerance
        or abs((y_max - y_min) - height * gsd) > tolerance
    ):
        raise ValueError("pixel_dimensions are incompatible with extent and GSD")
    return width, height, (x_min, x_max, y_min, y_max)


def conservative_culling_margin_world(
    max_scales: Any,
    gsd: float,
    mip_filter_variance: float = 0.03,
    *,
    array_module: Any | None = None,
) -> Any:
    """Compute world-space culling margin matching Mip variance and ceil radius."""
    if not math.isfinite(gsd) or gsd <= 0.0:
        raise ValueError(f"Invalid ortho GSD: {gsd}")
    if not math.isfinite(mip_filter_variance) or mip_filter_variance < 0.0:
        raise ValueError(f"Invalid mip_filter_variance: {mip_filter_variance}")
    xp = np if array_module is None else array_module
    eps2d = float(mip_filter_variance)
    radius_px = xp.ceil(3.0 * xp.sqrt(xp.square(max_scales / gsd) + eps2d))
    return (radius_px + 1.0e-6) * gsd

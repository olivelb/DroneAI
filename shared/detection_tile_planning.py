"""Dependency-free raster tile planning shared by API and AI runtimes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def _parse_optional_int(value: object, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return int(stripped)
        except ValueError as error:
            raise ValueError(f"{name} must be an integer") from error
    raise ValueError(f"{name} must be an integer")


def resolve_detection_tiling(
    ai_parameters: Mapping[str, Any],
    *,
    default_tile_size: int = 1024,
    env_tile_size: str | None = None,
    env_overlap: str | None = None,
) -> tuple[int, int]:
    """Resolve and validate detection tiling while respecting explicit numeric zero."""
    raw_tile_size = _parse_optional_int(ai_parameters.get("tile_size"), "Detection tile size")
    if raw_tile_size is None:
        raw_tile_size = _parse_optional_int(env_tile_size, "Detection tile size")
    tile_size = default_tile_size if raw_tile_size is None else raw_tile_size
    if not 256 <= tile_size <= 4096:
        raise ValueError("Detection tile size must be between 256 and 4096")

    raw_overlap = _parse_optional_int(ai_parameters.get("tile_overlap"), "Detection tile overlap")
    if raw_overlap is None:
        raw_overlap = _parse_optional_int(env_overlap, "Detection tile overlap")
    overlap = (tile_size // 4) if raw_overlap is None else raw_overlap
    if not 0 <= overlap < tile_size:
        raise ValueError("Detection tile overlap must be smaller than tile size")
    return tile_size, overlap


def minimum_axis_overlap(starts: Sequence[int], tile_size: int) -> int:
    """Return the realized minimum pixel overlap between consecutive starts."""
    if len(starts) < 2:
        return 0
    return min(tile_size - (starts[index + 1] - starts[index]) for index in range(len(starts) - 1))


def build_tile_starts(full_size: int, tile_size: int, overlap: int) -> list[int]:
    """Compute tile start offsets using *overlap* as a target overlap.

    To preserve stable shard budgets and schema-v1 plan checksums, a trailing
    remainder smaller than *overlap* is absorbed by shifting the last tile to
    ``full_size - tile_size``. Callers should surface ``minimum_axis_overlap``
    in tile-plan metadata so any reduced final seam overlap is explicit.
    """
    if full_size <= 0:
        raise ValueError("full_size must be positive")
    if tile_size <= 0:
        raise ValueError("tile_size must be positive")
    if overlap < 0 or overlap >= tile_size:
        raise ValueError("overlap must be between 0 and tile_size - 1")
    if full_size <= tile_size:
        return [0]
    stride = tile_size - overlap
    starts = list(range(0, full_size - tile_size + 1, stride))
    last_start = full_size - tile_size
    if starts[-1] != last_start:
        distance_to_edge = last_start - starts[-1]
        if len(starts) > 1 and overlap > 0 and distance_to_edge < overlap:
            starts[-1] = last_start
        else:
            starts.append(last_start)
    return starts

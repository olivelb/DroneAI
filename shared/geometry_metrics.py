"""Bounded-memory geometry metrics shared across pipeline stages."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from numpy.typing import NDArray


def _as_point_array(points: NDArray[Any] | Sequence[Sequence[float]]) -> NDArray[np.float64]:
    array = np.asarray(points, dtype=np.float64)
    if array.ndim != 2 or array.shape[1] < 1:
        raise ValueError("points must be a 2D array with at least one coordinate")
    if not np.isfinite(array).all():
        raise ValueError("points must contain only finite coordinates")
    return np.ascontiguousarray(array, dtype=np.float64)


def _blocked_max_distance(
    points: NDArray[np.float64],
    block_size: int,
) -> float:
    cdist_fn: Any = None
    try:
        from scipy.spatial.distance import cdist
    except ImportError:
        pass
    else:
        cdist_fn = cdist
    count = points.shape[0]
    best_sq = -1.0
    for start_a in range(0, count, block_size):
        stop_a = min(count, start_a + block_size)
        block_a = points[start_a:stop_a]
        for start_b in range(start_a, count, block_size):
            stop_b = min(count, start_b + block_size)
            block_b = points[start_b:stop_b]
            if cdist_fn is not None:
                distances_sq = cdist_fn(block_a, block_b, metric="sqeuclidean")
            else:
                deltas = block_a[:, None, :] - block_b[None, :, :]
                distances_sq = np.sum(deltas * deltas, axis=-1)
            block_max_sq = float(distances_sq.max())
            if block_max_sq > best_sq:
                best_sq = block_max_sq
    return math.sqrt(max(best_sq, 0.0))


def max_pairwise_distance(
    points: NDArray[Any] | Sequence[Sequence[float]],
    *,
    block_size: int = 512,
    use_convex_hull: bool = True,
) -> float:
    """Compute the exact Euclidean diameter of a point set with bounded RAM."""
    if block_size < 2:
        raise ValueError("block_size must be at least 2")
    array = _as_point_array(points)
    count = array.shape[0]
    if count < 2:
        return 0.0
    if use_convex_hull and count > block_size and array.shape[1] in {2, 3}:
        try:
            from scipy.spatial import ConvexHull, QhullError
        except ImportError:
            pass
        else:
            centered = array - array[0]
            try:
                hull = ConvexHull(centered)
            except QhullError:
                pass
            else:
                if hull.vertices.size >= 2 and hull.vertices.size < int(count * 0.75):
                    array = np.ascontiguousarray(centered[hull.vertices])
    return _blocked_max_distance(array, block_size)


def robust_camera_distance_limit(
    nearest_cam_distances: NDArray[Any],
    camera_diameter: float,
    *,
    multiplier: float = 1.0,
) -> float:
    """Decouple valid scene depth from camera baseline diameter.

    Retains tight close-up or facade surfaces observed from a short camera
    baseline while still rejecting extreme far-away outlier points.
    """
    if not math.isfinite(multiplier) or multiplier <= 0.0:
        raise ValueError("multiplier must be finite and positive")
    if not math.isfinite(camera_diameter) or camera_diameter < 0.0:
        raise ValueError("camera_diameter must be finite and non-negative")
    distances = np.asarray(nearest_cam_distances, dtype=np.float64)
    distances = distances[np.isfinite(distances) & (distances >= 0.0)]
    if distances.size == 0:
        return float(multiplier) * float(camera_diameter)
    median = float(np.median(distances))
    if median <= 0.0:
        return float(multiplier) * max(float(camera_diameter), float(np.max(distances)))
    mad = float(np.median(np.abs(distances - median)))
    robust_envelope = median + 6.0 * max(1.4826 * mad, 0.15 * median)
    return float(multiplier) * max(float(camera_diameter), robust_envelope)

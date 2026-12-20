"""Shared tile planning and spatial deduplication for AI detections."""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray

from shared.detection_tile_planning import (
    build_tile_starts as build_tile_starts,
    minimum_axis_overlap as minimum_axis_overlap,
)


DetectionRecord = dict[str, Any]


def polygon_area(points: list[list[float]]) -> float:
    if not points or len(points) < 3:
        return 0.0
    contour = np.asarray(points, dtype=np.float32).reshape((-1, 1, 2))
    return float(abs(cv2.contourArea(contour)))


def polygon_bbox(
    points: list[list[float]],
) -> tuple[float, float, float, float]:
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def _point_polygon_sign(
    points: list[list[float]],
    point_x: float,
    point_y: float,
) -> float | None:
    if not points or len(points) < 3:
        return None
    contour = np.asarray(points, dtype=np.float32).reshape((-1, 1, 2))
    return float(cv2.pointPolygonTest(contour, (float(point_x), float(point_y)), False))


def polygon_contains_point(
    points: list[list[float]],
    point_x: float,
    point_y: float,
) -> bool:
    sign = _point_polygon_sign(points, point_x, point_y)
    return sign is not None and sign >= 0.0


def polygon_strictly_contains_point(
    points: list[list[float]],
    point_x: float,
    point_y: float,
) -> bool:
    sign = _point_polygon_sign(points, point_x, point_y)
    return sign is not None and sign > 0.0


def polygon_centroid(
    points: list[list[float]],
) -> tuple[float, float] | None:
    if not points or len(points) < 3:
        return None
    contour = np.asarray(points, dtype=np.float32).reshape((-1, 1, 2))
    moments = cv2.moments(contour)
    if moments["m00"]:
        return (
            float(moments["m10"] / moments["m00"]),
            float(moments["m01"] / moments["m00"]),
        )
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    return float(sum(xs) / len(xs)), float(sum(ys) / len(ys))


def bbox_iou(
    left_bbox: tuple[float, float, float, float],
    right_bbox: tuple[float, float, float, float],
) -> float:
    left_x1, left_y1, left_x2, left_y2 = left_bbox
    right_x1, right_y1, right_x2, right_y2 = right_bbox
    inter_x1 = max(left_x1, right_x1)
    inter_y1 = max(left_y1, right_y1)
    inter_x2 = min(left_x2, right_x2)
    inter_y2 = min(left_y2, right_y2)
    if inter_x2 <= inter_x1 or inter_y2 <= inter_y1:
        return 0.0
    inter_area = (inter_x2 - inter_x1) * (inter_y2 - inter_y1)
    left_area = max(0.0, left_x2 - left_x1) * max(
        0.0,
        left_y2 - left_y1,
    )
    right_area = max(0.0, right_x2 - right_x1) * max(
        0.0,
        right_y2 - right_y1,
    )
    union_area = left_area + right_area - inter_area
    return inter_area / union_area if union_area > 0 else 0.0


def polygon_intersection_area(
    left_points: list[list[float]],
    right_points: list[list[float]],
) -> float:
    """Return true overlapping area between two polygons (zero on edge/corner contact)."""
    if len(left_points) < 3 or len(right_points) < 3:
        return 0.0
    lx1, ly1, lx2, ly2 = polygon_bbox(left_points)
    rx1, ry1, rx2, ry2 = polygon_bbox(right_points)
    inter_x1 = max(lx1, rx1)
    inter_y1 = max(ly1, ry1)
    inter_x2 = min(lx2, rx2)
    inter_y2 = min(ly2, ry2)
    if inter_x2 <= inter_x1 or inter_y2 <= inter_y1:
        return 0.0
    c_left = np.asarray(left_points, dtype=np.float32).reshape((-1, 1, 2))
    c_right = np.asarray(right_points, dtype=np.float32).reshape((-1, 1, 2))
    if cv2.isContourConvex(c_left) and cv2.isContourConvex(c_right):
        area, _ = cv2.intersectConvexConvex(c_left, c_right)
        return float(max(0.0, area))
    span_x = inter_x2 - inter_x1
    span_y = inter_y2 - inter_y1
    grid = 256
    scale_x = (grid - 1) / span_x
    scale_y = (grid - 1) / span_y
    left_scaled = np.rint(
        np.column_stack(
            (
                (np.asarray([p[0] for p in left_points], dtype=np.float64) - inter_x1) * scale_x,
                (np.asarray([p[1] for p in left_points], dtype=np.float64) - inter_y1) * scale_y,
            )
        )
    ).astype(np.int32)
    right_scaled = np.rint(
        np.column_stack(
            (
                (np.asarray([p[0] for p in right_points], dtype=np.float64) - inter_x1) * scale_x,
                (np.asarray([p[1] for p in right_points], dtype=np.float64) - inter_y1) * scale_y,
            )
        )
    ).astype(np.int32)
    mask_left: NDArray[np.uint8] = np.zeros((grid, grid), dtype=np.uint8)
    mask_right: NDArray[np.uint8] = np.zeros((grid, grid), dtype=np.uint8)
    cv2.fillPoly(mask_left, [left_scaled], 1)
    cv2.fillPoly(mask_right, [right_scaled], 1)
    overlap_pixels = int(np.count_nonzero(mask_left & mask_right))
    return float(overlap_pixels) * (span_x * span_y) / float(grid * grid)


def _bboxes_overlap_positive_area(
    left_bbox: tuple[float, float, float, float],
    right_bbox: tuple[float, float, float, float],
) -> bool:
    return (
        min(left_bbox[2], right_bbox[2]) > max(left_bbox[0], right_bbox[0])
        and min(left_bbox[3], right_bbox[3]) > max(left_bbox[1], right_bbox[1])
    )


def are_duplicate_detections(
    candidate: DetectionRecord,
    kept: DetectionRecord,
    center_threshold: float,
    iou_threshold: float,
) -> bool:
    if candidate.get("class_name") != kept.get("class_name"):
        return False
    candidate_bbox = candidate.get("_bbox")
    kept_bbox = kept.get("_bbox")
    if (
        candidate_bbox is not None
        and kept_bbox is not None
        and not _bboxes_overlap_positive_area(candidate_bbox, kept_bbox)
    ):
        return False
    candidate_segment = candidate.get("_segment") or []
    kept_segment = kept.get("_segment") or []
    inter_area = polygon_intersection_area(candidate_segment, kept_segment)
    if inter_area <= 0.0:
        return False
    area_candidate = float(candidate.get("_area") or polygon_area(candidate_segment))
    area_kept = float(kept.get("_area") or polygon_area(kept_segment))
    min_area = min(area_candidate, area_kept)
    union_area = max(area_candidate + area_kept - inter_area, 1.0e-12)
    containment = inter_area / max(min_area, 1.0e-12)
    poly_iou = inter_area / union_area
    if containment >= 0.85:
        return True
    candidate_centroid = polygon_centroid(candidate_segment)
    if (
        containment >= 0.50
        and candidate_centroid is not None
        and polygon_strictly_contains_point(
            kept_segment,
            candidate_centroid[0],
            candidate_centroid[1],
        )
        and poly_iou >= iou_threshold
    ):
        return True
    delta_x = float(candidate["global_pixel_x"]) - float(kept["global_pixel_x"])
    delta_y = float(candidate["global_pixel_y"]) - float(kept["global_pixel_y"])
    if abs(delta_x) > center_threshold or abs(delta_y) > center_threshold:
        return False
    return poly_iou >= iou_threshold


class _DetectionGrid:
    """Index kept detections by class and bounding-box grid cells."""

    _MAX_CELLS_PER_DETECTION = 4096

    def __init__(self, cell_size: float) -> None:
        self._cell_size = max(float(cell_size), 1.0)
        self._entries: list[DetectionRecord] = []
        self._cells: dict[tuple[str, int, int], list[int]] = {}
        self._global_indices: list[int] = []

    def _cell_bounds(
        self,
        bbox: tuple[float, float, float, float],
    ) -> tuple[int, int, int, int] | None:
        min_x = math.floor(bbox[0] / self._cell_size)
        min_y = math.floor(bbox[1] / self._cell_size)
        max_x = math.floor(bbox[2] / self._cell_size)
        max_y = math.floor(bbox[3] / self._cell_size)
        cell_count = (max_x - min_x + 1) * (max_y - min_y + 1)
        if cell_count > self._MAX_CELLS_PER_DETECTION:
            return None
        return min_x, min_y, max_x, max_y

    @staticmethod
    def _class_key(detection: DetectionRecord) -> str:
        return str(detection.get("class_name") or "")

    def add(self, detection: DetectionRecord) -> None:
        index = len(self._entries)
        self._entries.append(detection)
        bounds = self._cell_bounds(detection["_bbox"])
        if bounds is None:
            self._global_indices.append(index)
            return
        min_x, min_y, max_x, max_y = bounds
        class_key = self._class_key(detection)
        for cell_x in range(min_x, max_x + 1):
            for cell_y in range(min_y, max_y + 1):
                self._cells.setdefault((class_key, cell_x, cell_y), []).append(
                    index
                )

    def candidates(self, detection: DetectionRecord) -> list[DetectionRecord]:
        bounds = self._cell_bounds(detection["_bbox"])
        if bounds is None:
            return self._entries
        indices = set(self._global_indices)
        min_x, min_y, max_x, max_y = bounds
        class_key = self._class_key(detection)
        for cell_x in range(min_x, max_x + 1):
            for cell_y in range(min_y, max_y + 1):
                indices.update(self._cells.get((class_key, cell_x, cell_y), ()))
        return [self._entries[index] for index in sorted(indices)]


def _dedupe_sort_key(item: DetectionRecord) -> tuple[Any, ...]:
    segment = item.get("segment") or []
    return (
        -float(item.get("_area", 0.0)),
        -float(item.get("confidence", 0.0)),
        round(float(item.get("global_pixel_x", 0.0)), 4),
        round(float(item.get("global_pixel_y", 0.0)), 4),
        str(item.get("class_name") or ""),
        tuple((round(float(point[0]), 4), round(float(point[1]), 4)) for point in segment),
    )


def dedupe_mission_detections(
    detections: Iterable[DetectionRecord],
    center_threshold: float = 40.0,
    iou_threshold: float = 0.05,
) -> list[DetectionRecord]:
    prepared: list[DetectionRecord] = []
    for detection in detections:
        segment = detection.get("segment") or []
        if len(segment) < 3:
            prepared.append(detection)
            continue
        enriched = dict(detection)
        enriched["_area"] = polygon_area(segment)
        enriched["_bbox"] = polygon_bbox(segment)
        enriched["_segment"] = segment
        prepared.append(enriched)
    kept: list[DetectionRecord] = []
    spatial_index = _DetectionGrid(center_threshold)
    for detection in sorted(prepared, key=_dedupe_sort_key):
        if "_bbox" not in detection:
            kept.append(detection)
            continue
        if any(
            are_duplicate_detections(
                detection,
                existing,
                center_threshold,
                iou_threshold,
            )
            for existing in spatial_index.candidates(detection)
        ):
            continue
        kept.append(detection)
        spatial_index.add(detection)
    deduped: list[DetectionRecord] = []
    for detection in kept:
        cleaned = dict(detection)
        for private_key in ("_area", "_bbox", "_segment"):
            cleaned.pop(private_key, None)
        deduped.append(cleaned)
    return deduped

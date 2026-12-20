"""Bounded-memory binary PLY inspection and seam-safe resident assembly."""

from __future__ import annotations

import math
import os
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Iterator

import numpy as np

from .partition import CellBounds
from .sh_basis import evaluate_sh_basis_direction


_VERTEX_PREFIX = b"element vertex "
_END_HEADER = b"end_header\n"
_COUNT_WIDTH = 20
_FLOAT_TYPES = {"float": "<f4", "float32": "<f4"}
CORE_MERGE_COMMENT = "droneai_merge partition-core-v1"
FEATHERED_MERGE_COMMENT = "droneai_merge partition-opacity-feather-v1"


@dataclass(frozen=True)
class BinaryPlyLayout:
    vertex_count: int
    header_size: int
    dtype: np.dtype
    property_names: tuple[str, ...]
    header_template: bytes
    count_offset: int
    comments: tuple[str, ...]


@dataclass(frozen=True)
class PartitionCorePly:
    bounds: CellBounds
    model_path: Path


@dataclass(frozen=True)
class PlyMergeResult:
    path: Path
    vertex_count: int
    size_bytes: int
    source_vertex_count: int
    algorithm: str


@dataclass(frozen=True)
class _PlyMergePlan:
    sources: tuple[PartitionCorePly, ...]
    output: Path
    layouts: tuple[BinaryPlyLayout, ...]
    output_header: bytes
    output_count_offset: int
    source_vertex_count: int
    algorithm: str


def read_binary_ply_layout(path: str | Path) -> BinaryPlyLayout:
    """Validate the vertex-only float PLY contract used by GaussianModel."""

    source = Path(path)
    with source.open("rb") as handle:
        header = handle.read(64 * 1024)
    marker = header.find(_END_HEADER)
    if marker < 0:
        raise ValueError(f"PLY header is incomplete: {source}")
    header = header[: marker + len(_END_HEADER)]
    lines = header.decode("ascii").splitlines()
    if lines[:2] != ["ply", "format binary_little_endian 1.0"]:
        raise ValueError(f"PLY must be binary little-endian: {source}")
    element_lines = [line for line in lines if line.startswith("element ")]
    if len(element_lines) != 1 or not element_lines[0].startswith("element vertex "):
        raise ValueError(f"PLY must contain exactly one vertex element: {source}")
    try:
        vertex_count = int(element_lines[0].split()[2])
    except (IndexError, ValueError) as error:
        raise ValueError(f"PLY vertex count is invalid: {source}") from error
    properties: list[tuple[str, str]] = []
    for line in lines:
        if not line.startswith("property "):
            continue
        tokens = line.split()
        if len(tokens) != 3 or tokens[1] not in _FLOAT_TYPES:
            raise ValueError(f"PLY has an unsupported property: {line}")
        properties.append((tokens[2], _FLOAT_TYPES[tokens[1]]))
    property_names = tuple(name for name, _dtype in properties)
    if len(properties) < 3 or property_names[:3] != ("x", "y", "z"):
        raise ValueError(f"PLY vertex schema must begin with x/y/z: {source}")
    dtype = np.dtype(properties, align=False)
    expected_size = len(header) + vertex_count * dtype.itemsize
    actual_size = source.stat().st_size
    if actual_size != expected_size:
        raise ValueError(
            f"PLY byte size is inconsistent: {source} "
            f"({actual_size:,} versus {expected_size:,})"
        )
    count_start = header.index(_VERTEX_PREFIX) + len(_VERTEX_PREFIX)
    count_stop = header.index(b"\n", count_start)
    template = header[:count_start] + (b"0" * _COUNT_WIDTH) + header[count_stop:]
    return BinaryPlyLayout(
        vertex_count=vertex_count,
        header_size=len(header),
        dtype=dtype,
        property_names=property_names,
        header_template=template,
        count_offset=count_start,
        comments=tuple(
            line.removeprefix("comment ")
            for line in lines
            if line.startswith("comment ")
        ),
    )


def _header_with_merge_comment(layout: BinaryPlyLayout, comment: str) -> bytes:
    encoded = f"comment {comment}\n".encode("ascii")
    format_end = layout.header_template.index(b"\n", len(b"ply\n")) + 1
    return (
        layout.header_template[:format_end]
        + encoded
        + layout.header_template[format_end:]
    )


def _core_mask(records: np.ndarray, bounds: CellBounds) -> np.ndarray:
    xyz = np.column_stack((records["x"], records["y"], records["z"]))
    ground = (
        xyz @ np.asarray(bounds.model_to_ground_linear, dtype=np.float64).T
        + np.asarray(bounds.model_to_ground_offset, dtype=np.float64)
    )
    x_upper = ground[:, 0] <= bounds.core_x_max if bounds.include_core_x_max else ground[:, 0] < bounds.core_x_max
    y_upper = ground[:, 1] <= bounds.core_y_max if bounds.include_core_y_max else ground[:, 1] < bounds.core_y_max
    return (
        (ground[:, 0] >= bounds.core_x_min)
        & x_upper
        & (ground[:, 1] >= bounds.core_y_min)
        & y_upper
    )


def _read_record_chunks(
    source: BinaryIO,
    *,
    layout: BinaryPlyLayout,
    chunk_records: int,
) -> Iterator[np.ndarray]:
    remaining = layout.vertex_count
    while remaining:
        count = min(remaining, chunk_records)
        records = np.fromfile(source, dtype=layout.dtype, count=count)
        if records.shape[0] != count:
            raise ValueError("PLY payload ended before its declared vertex count")
        yield records
        remaining -= count


def _copy_core_records(
    source: BinaryIO,
    target: BinaryIO | None,
    *,
    layout: BinaryPlyLayout,
    bounds: CellBounds,
    chunk_records: int,
) -> int:
    retained = 0
    for records in _read_record_chunks(
        source,
        layout=layout,
        chunk_records=chunk_records,
    ):
        selected = records[_core_mask(records, bounds)]
        retained += int(selected.shape[0])
        if target is not None and selected.size:
            selected.tofile(target)
    return retained


def count_partition_core_vertices(
    partitions: Iterable[PartitionCorePly],
    *,
    chunk_records: int = 131_072,
) -> int:
    """Count uniquely owned core vertices without loading whole PLY files."""

    total = 0
    for partition in partitions:
        layout = read_binary_ply_layout(partition.model_path)
        with partition.model_path.open("rb") as source:
            source.seek(layout.header_size)
            total += _copy_core_records(
                source,
                None,
                layout=layout,
                bounds=partition.bounds,
                chunk_records=chunk_records,
            )
    return total


def _prepare_merge(
    partitions: Iterable[PartitionCorePly],
    output_path: str | Path,
    *,
    algorithm: str,
    required_properties: tuple[str, ...] = (),
) -> _PlyMergePlan:
    sources = tuple(partitions)
    if not sources:
        raise ValueError("At least one resident PLY is required")
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    resolved_output = output.resolve()
    if any(partition.model_path.resolve() == resolved_output for partition in sources):
        raise ValueError("Unified PLY output cannot replace a resident input")
    layouts = tuple(read_binary_ply_layout(partition.model_path) for partition in sources)
    first = layouts[0]
    if any(
        layout.dtype != first.dtype or layout.property_names != first.property_names
        for layout in layouts[1:]
    ):
        raise ValueError("Resident PLY schemas are inconsistent")
    missing = tuple(name for name in required_properties if name not in first.property_names)
    if missing:
        raise ValueError(
            "Seam-safe PLY merging requires Gaussian " + ", ".join(missing)
        )
    output_header = _header_with_merge_comment(first, algorithm)
    source_vertex_count = sum(layout.vertex_count for layout in layouts)
    maximum_bytes = source_vertex_count * first.dtype.itemsize + len(output_header)
    free_bytes = shutil.disk_usage(output.parent).free
    reserve_bytes = 5 * 1024**3
    if free_bytes < maximum_bytes + reserve_bytes:
        raise RuntimeError(
            "Insufficient disk space for atomic unified PLY assembly: "
            f"need up to {(maximum_bytes + reserve_bytes) / 1024**3:.1f} GiB, "
            f"have {free_bytes / 1024**3:.1f} GiB"
        )
    return _PlyMergePlan(
        sources=sources,
        output=output,
        layouts=layouts,
        output_header=output_header,
        output_count_offset=(output_header.index(_VERTEX_PREFIX) + len(_VERTEX_PREFIX)),
        source_vertex_count=source_vertex_count,
        algorithm=algorithm,
    )


def _write_atomic_merge(
    plan: _PlyMergePlan,
    copy_partition: Callable[
        [BinaryIO, BinaryIO, BinaryPlyLayout, PartitionCorePly],
        int,
    ],
    *,
    expected_vertex_count: int | None = None,
) -> PlyMergeResult:
    temporary = plan.output.with_name(plan.output.name + ".tmp")
    total = 0
    try:
        with temporary.open("wb+") as target:
            target.write(plan.output_header)
            for partition, layout in zip(plan.sources, plan.layouts, strict=True):
                with partition.model_path.open("rb") as source:
                    source.seek(layout.header_size)
                    total += copy_partition(source, target, layout, partition)
            if expected_vertex_count is not None and total != expected_vertex_count:
                raise RuntimeError(
                    "Unified PLY core count drifted: "
                    f"{total:,} versus expected {expected_vertex_count:,}"
                )
            encoded_count = f"{total:0{_COUNT_WIDTH}d}".encode("ascii")
            if len(encoded_count) != _COUNT_WIDTH:
                raise OverflowError("Unified PLY vertex count exceeds header capacity")
            target.seek(plan.output_count_offset)
            target.write(encoded_count)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, plan.output)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return PlyMergeResult(
        path=plan.output,
        vertex_count=total,
        size_bytes=plan.output.stat().st_size,
        source_vertex_count=plan.source_vertex_count,
        algorithm=plan.algorithm,
    )


def merge_partition_cores_to_ply(
    partitions: Iterable[PartitionCorePly],
    output_path: str | Path,
    *,
    expected_vertex_count: int | None = None,
    chunk_records: int = 131_072,
) -> PlyMergeResult:
    """Atomically concatenate disjoint resident cores into one Gaussian PLY."""

    plan = _prepare_merge(
        partitions,
        output_path,
        algorithm=CORE_MERGE_COMMENT,
    )

    def copy_partition(
        source: BinaryIO,
        target: BinaryIO,
        layout: BinaryPlyLayout,
        partition: PartitionCorePly,
    ) -> int:
        return _copy_core_records(
            source,
            target,
            layout=layout,
            bounds=partition.bounds,
            chunk_records=chunk_records,
        )

    return _write_atomic_merge(
        plan,
        copy_partition,
        expected_vertex_count=expected_vertex_count,
    )


def _axis_buffer_weight(
    coordinates: np.ndarray,
    *,
    core_min: float,
    core_max: float,
    buffer_min: float,
    buffer_max: float,
) -> np.ndarray:
    """Return the linear core/buffer influence used by resident rendering."""

    weights = np.ones(coordinates.shape, dtype=np.float64)
    lower = coordinates < core_min
    lower_width = core_min - buffer_min
    weights[lower] = (
        (coordinates[lower] - buffer_min) / lower_width
        if lower_width > 0.0
        else 0.0
    )
    upper = coordinates > core_max
    upper_width = buffer_max - core_max
    weights[upper] = (
        (buffer_max - coordinates[upper]) / upper_width
        if upper_width > 0.0
        else 0.0
    )
    return np.clip(weights, 0.0, 1.0)


def _partition_buffer_weight(
    ground: np.ndarray,
    bounds: CellBounds,
) -> np.ndarray:
    return _axis_buffer_weight(
        ground[:, 0],
        core_min=bounds.core_x_min,
        core_max=bounds.core_x_max,
        buffer_min=bounds.buffer_x_min,
        buffer_max=bounds.buffer_x_max,
    ) * _axis_buffer_weight(
        ground[:, 1],
        core_min=bounds.core_y_min,
        core_max=bounds.core_y_max,
        buffer_min=bounds.buffer_y_min,
        buffer_max=bounds.buffer_y_max,
    )


def _inside_partition_core(ground: np.ndarray, bounds: CellBounds) -> np.ndarray:
    x_upper = (
        ground[:, 0] <= bounds.core_x_max
        if bounds.include_core_x_max
        else ground[:, 0] < bounds.core_x_max
    )
    y_upper = (
        ground[:, 1] <= bounds.core_y_max
        if bounds.include_core_y_max
        else ground[:, 1] < bounds.core_y_max
    )
    return (
        (ground[:, 0] >= bounds.core_x_min)
        & x_upper
        & (ground[:, 1] >= bounds.core_y_min)
        & y_upper
    )


def _validate_shared_ground_frame(bounds: tuple[CellBounds, ...]) -> None:
    reference_linear = np.asarray(bounds[0].model_to_ground_linear)
    reference_offset = np.asarray(bounds[0].model_to_ground_offset)
    for candidate in bounds[1:]:
        if not (
            np.allclose(reference_linear, candidate.model_to_ground_linear)
            and np.allclose(reference_offset, candidate.model_to_ground_offset)
        ):
            raise ValueError(
                "Resident PLY feathering requires one shared projected-ground frame"
            )


def partition_opacity_weights(
    records: np.ndarray,
    owner: CellBounds,
    all_bounds: tuple[CellBounds, ...],
) -> tuple[np.ndarray, np.ndarray]:
    """Return a partition-of-unity opacity weight and product-domain mask.

    Every independently trained buffer contributes through the same linear
    influence used by raster feathering.  Normalizing those influences avoids
    both the holes caused by centre-only ownership and opacity doubling in the
    overlap.  The domain mask excludes buffer-only geometry outside the union
    of the requested cell cores.
    """

    xyz = np.column_stack((records["x"], records["y"], records["z"]))
    ground = (
        xyz @ np.asarray(owner.model_to_ground_linear, dtype=np.float64).T
        + np.asarray(owner.model_to_ground_offset, dtype=np.float64)
    )
    domain = np.zeros(records.shape[0], dtype=bool)
    denominator = np.zeros(records.shape[0], dtype=np.float64)
    for bounds in all_bounds:
        domain |= _inside_partition_core(ground, bounds)
        denominator += _partition_buffer_weight(ground, bounds)
    owner_weight = _partition_buffer_weight(ground, owner)
    weights = np.divide(
        owner_weight,
        denominator,
        out=np.zeros_like(owner_weight),
        where=denominator > 0.0,
    )
    return weights, domain


def _stable_sigmoid(logits: np.ndarray) -> np.ndarray:
    alpha = np.empty_like(logits, dtype=np.float64)
    positive = logits >= 0.0
    alpha[positive] = 1.0 / (1.0 + np.exp(-logits[positive]))
    exp_logits = np.exp(logits[~positive])
    alpha[~positive] = exp_logits / (1.0 + exp_logits)
    return alpha


@lru_cache(maxsize=16)
def _opacity_sh_design_and_pinv(sh_count: int) -> tuple[np.ndarray, np.ndarray]:
    """Return Fibonacci-sphere design matrix and pseudoinverse for opacity SH."""
    degree = max(1, math.ceil(math.sqrt(sh_count + 1)) - 1)
    sample_count = max(64, 4 * (sh_count + 1))
    index = np.arange(sample_count, dtype=np.float64) + 0.5
    z = 1.0 - 2.0 * index / sample_count
    radius = np.sqrt(np.maximum(1.0 - z * z, 0.0))
    phi = index * (math.pi * (3.0 - math.sqrt(5.0)))
    x = radius * np.cos(phi)
    y = radius * np.sin(phi)
    rows = [
        evaluate_sh_basis_direction(degree, (float(xv), float(yv), float(zv)))
        for xv, yv, zv in zip(x, y, z, strict=True)
    ]
    basis = np.asarray(rows, dtype=np.float64)
    design = np.empty((sample_count, 1 + sh_count), dtype=np.float64)
    design[:, 0] = 1.0
    design[:, 1:] = basis[:, 1 : 1 + sh_count]
    pinv = np.linalg.pinv(design)
    return design, pinv


def _opacity_sh_property_names(dtype_names: tuple[str, ...]) -> tuple[str, ...]:
    names = [name for name in dtype_names if name.startswith("opacity_sh_")]
    return tuple(sorted(names, key=lambda item: int(item.rsplit("_", 1)[1])))


def _apply_optical_depth_weight(
    records: np.ndarray,
    weights: np.ndarray,
) -> np.ndarray:
    """Apply cell influence in directional alpha optical-depth space.

    If coincident buffers contain the same Gaussian and their weights sum to
    one, compositing the weighted copies reconstructs its directional alpha:
    ``1 - product((1 - alpha(d)) ** weight) == alpha(d)``.
    """

    dtype_names = records.dtype.names or ()
    if "opacity" not in dtype_names:
        raise ValueError("Seam-safe PLY merging requires an opacity property")
    result = records.copy()
    weight_values = np.asarray(weights, dtype=np.float64)
    opacity_sh_names = _opacity_sh_property_names(dtype_names)
    if not opacity_sh_names:
        logits = np.asarray(result["opacity"], dtype=np.float64)
        alpha = np.clip(_stable_sigmoid(logits), 1.0e-7, 1.0 - 1.0e-7)
        weighted_alpha = -np.expm1(weight_values * np.log1p(-alpha))
        weighted_alpha = np.clip(weighted_alpha, 1.0e-7, 1.0 - 1.0e-7)
        result["opacity"] = np.log(weighted_alpha / (1.0 - weighted_alpha))
        return result

    sh_count = len(opacity_sh_names)
    design, pinv = _opacity_sh_design_and_pinv(sh_count)
    zero_logit = math.log(1.0e-7 / (1.0 - 1.0e-7))
    w_zero = weight_values <= 0.0
    w_one = np.isclose(weight_values, 1.0, rtol=0.0, atol=1.0e-12)
    if np.any(w_zero):
        result["opacity"][w_zero] = zero_logit
        for name in opacity_sh_names:
            result[name][w_zero] = 0.0
    mid_indices = np.flatnonzero(~(w_zero | w_one))
    if mid_indices.size == 0:
        return result

    chunk_size = 4096
    coeffs = np.empty((mid_indices.size, 1 + sh_count), dtype=np.float64)
    coeffs[:, 0] = result["opacity"][mid_indices]
    for column, name in enumerate(opacity_sh_names, start=1):
        coeffs[:, column] = result[name][mid_indices]
    mid_weights = weight_values[mid_indices]
    fitted = np.empty_like(coeffs)
    for start in range(0, mid_indices.size, chunk_size):
        stop = min(mid_indices.size, start + chunk_size)
        dir_logits = coeffs[start:stop] @ design.T
        alpha = np.clip(_stable_sigmoid(dir_logits), 1.0e-7, 1.0 - 1.0e-7)
        weighted_alpha = -np.expm1(mid_weights[start:stop, None] * np.log1p(-alpha))
        weighted_alpha = np.clip(weighted_alpha, 1.0e-7, 1.0 - 1.0e-7)
        target_logits = np.log(weighted_alpha / (1.0 - weighted_alpha))
        fitted[start:stop] = target_logits @ pinv.T

    result["opacity"][mid_indices] = fitted[:, 0].astype(result.dtype["opacity"])
    for column, name in enumerate(opacity_sh_names, start=1):
        result[name][mid_indices] = fitted[:, column].astype(result.dtype[name])
    return result


def _copy_feathered_records(
    source: BinaryIO,
    target: BinaryIO,
    *,
    layout: BinaryPlyLayout,
    owner: CellBounds,
    all_bounds: tuple[CellBounds, ...],
    chunk_records: int,
) -> int:
    retained = 0
    for records in _read_record_chunks(
        source,
        layout=layout,
        chunk_records=chunk_records,
    ):
        weights, domain = partition_opacity_weights(records, owner, all_bounds)
        selected = domain & (weights > 0.0)
        if selected.any():
            weighted = _apply_optical_depth_weight(records[selected], weights[selected])
            weighted.tofile(target)
            retained += int(weighted.shape[0])
    return retained


def merge_partition_buffers_to_ply(
    partitions: Iterable[PartitionCorePly],
    output_path: str | Path,
    *,
    chunk_records: int = 131_072,
) -> PlyMergeResult:
    """Build a seam-safe PLY from independently trained resident buffers.

    Unlike centre-only core concatenation, this keeps all buffer Gaussians that
    contribute inside the requested product domain.  Overlapping cell models
    are cross-faded with normalized opacity in optical-depth space.  Processing
    remains bounded-memory and publication is atomic.
    """

    plan = _prepare_merge(
        partitions,
        output_path,
        algorithm=FEATHERED_MERGE_COMMENT,
        required_properties=("opacity",),
    )
    all_bounds = tuple(partition.bounds for partition in plan.sources)
    _validate_shared_ground_frame(all_bounds)

    def copy_partition(
        source: BinaryIO,
        target: BinaryIO,
        layout: BinaryPlyLayout,
        partition: PartitionCorePly,
    ) -> int:
        return _copy_feathered_records(
            source,
            target,
            layout=layout,
            owner=partition.bounds,
            all_bounds=all_bounds,
            chunk_records=chunk_records,
        )

    return _write_atomic_merge(plan, copy_partition)

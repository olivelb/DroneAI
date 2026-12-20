"""
Gaussian model spatial filtering (CuPy).

Removes outlier Gaussians after training: out-of-bounds, transparent,
needle-shaped, SOR isolated, disconnected components, and Z-floaters.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, Protocol

import cupy as cp
import numpy as np
from numpy.typing import NDArray


DISTANCE_QUERY_ROWS = 250_000
DISTANCE_ESTIMATE_SAMPLES = 200_000


class GaussianFilterModel(Protocol):
    """Minimal model contract; CUDA array dynamism is isolated at this edge."""

    _scaling: Any
    _xyz: Any
    _opacity: Any

    @property
    def num_gaussians(self) -> int: ...

    @property
    def positions(self) -> Any: ...

    @property
    def scales(self) -> Any: ...

    @property
    def opacity(self) -> Any: ...

    @property
    def opacity_sh(self) -> Any: ...

    def filter_by_mask(self, mask: Any) -> None: ...


def _directional_opacity_upper_bound(
    opacity_sh: Any,
    array_module: Any,
) -> Any:
    """Upper bound on real-SH directional opacity residuals over S^2."""
    total_coeffs = int(opacity_sh.shape[1])
    bound = array_module.zeros(opacity_sh.shape[0], dtype=array_module.float32)
    start = 0
    degree = 1
    while start < total_coeffs:
        band_width = 2 * degree + 1
        end = min(total_coeffs, start + band_width)
        band = opacity_sh[:, start:end]
        scale = math.sqrt(band_width / (4.0 * math.pi))
        bound = bound + array_module.linalg.norm(band, axis=1) * scale
        start = end
        degree += 1
    return bound


def _opacity_visibility_mask(
    base_logits: Any,
    opacity_sh: Any | None,
    opacity_threshold: float,
    *,
    view_direction: NDArray[np.floating[Any]] | None = None,
    array_module: Any | None = None,
) -> Any:
    """Return a mask keeping Gaussians visible above *opacity_threshold*."""
    xp = cp if array_module is None else array_module
    if opacity_threshold >= 1.0:
        return xp.zeros(base_logits.shape[0], dtype=xp.bool_)
    threshold_logit = math.log(opacity_threshold / (1.0 - opacity_threshold))
    effective_logits = base_logits
    if opacity_sh is not None and int(opacity_sh.shape[1]) > 0:
        total_coeffs = int(opacity_sh.shape[1])
        if view_direction is not None:
            from .sh_basis import evaluate_sh_basis_direction

            degree = math.ceil(math.sqrt(total_coeffs + 1)) - 1
            if (degree + 1) ** 2 - 1 != total_coeffs:
                raise ValueError(
                    "opacity SH coefficient count does not match a complete degree"
                )
            basis = evaluate_sh_basis_direction(degree, [float(v) for v in view_direction])
            basis_vec = xp.asarray(basis[1 : total_coeffs + 1], dtype=opacity_sh.dtype)
            effective_logits = base_logits + (opacity_sh @ basis_vec)
        else:
            effective_logits = base_logits + _directional_opacity_upper_bound(
                opacity_sh,
                xp,
            )
    return effective_logits > threshold_logit


def _knn_excluding_self(
    xyz_np: NDArray[Any],
    k_requested: int,
    *,
    chunk_size: int = DISTANCE_QUERY_ROWS,
) -> tuple[NDArray[np.float64], NDArray[np.intp]] | None:
    """Query up to *k_requested* distinct neighbors per point, excluding self."""
    from scipy.spatial import cKDTree

    count = int(xyz_np.shape[0])
    if count < 2:
        return None
    k = min(int(k_requested), count - 1)
    if k < 1:
        return None
    tree = cKDTree(xyz_np)
    out_dists: NDArray[np.float64] = np.empty((count, k), dtype=np.float64)
    out_indices: NDArray[np.intp] = np.empty((count, k), dtype=np.intp)
    for start in range(0, count, chunk_size):
        stop = min(count, start + chunk_size)
        raw_dists, raw_indices = tree.query(xyz_np[start:stop], k=k + 1)
        if raw_dists.ndim == 1:
            raw_dists = raw_dists[:, None]
            raw_indices = raw_indices[:, None]
        rows = np.arange(start, stop)[:, None]
        is_self = raw_indices == rows
        has_self = np.any(is_self, axis=1)
        # If duplicates pushed self past k+1, drop the last neighbor slot.
        is_self[~has_self, -1] = True
        first_drop = np.argmax(is_self, axis=1)
        keep_mask = np.ones(raw_indices.shape, dtype=bool)
        keep_mask[np.arange(stop - start), first_drop] = False
        out_dists[start:stop] = raw_dists[keep_mask].reshape(stop - start, k)
        out_indices[start:stop] = raw_indices[keep_mask].reshape(stop - start, k)
    return out_dists, out_indices


def _distance_filter_boundary(
    model: GaussianFilterModel,
    cam_tree: Any,
    camera_diameter: float,
    dist_multiplier: float,
) -> float:
    from shared.geometry_metrics import robust_camera_distance_limit

    count = model.num_gaussians
    if count <= 2_000_000:
        sample_dists: NDArray[np.float32] = np.empty(count, dtype=np.float32)
        for start in range(0, count, DISTANCE_QUERY_ROWS):
            stop = min(count, start + DISTANCE_QUERY_ROWS)
            xyz_chunk = cp.asnumpy(model.positions[start:stop])
            gauss_dists, _ = cam_tree.query(xyz_chunk, k=1)
            sample_dists[start:stop] = gauss_dists.astype(np.float32, copy=False)
        return float(
            robust_camera_distance_limit(
                sample_dists,
                camera_diameter,
                multiplier=dist_multiplier,
            )
        )
    step = max(1, count // DISTANCE_ESTIMATE_SAMPLES)
    sampled_xyz = cp.asnumpy(model.positions[::step])
    sampled_dists, _ = cam_tree.query(sampled_xyz, k=1)
    return float(
        robust_camera_distance_limit(
            sampled_dists,
            camera_diameter,
            multiplier=dist_multiplier,
        )
    )


def filter_gaussians[ModelT: GaussianFilterModel](
    model: ModelT,
    cam_positions: NDArray[np.floating[Any]],
    *,
    max_scale: float = 1.0,
    dist_multiplier: float = 1.0,
    opacity_threshold: float = 0.005,
    needle_ratio: float = 0.0,
    sor_sigma: float = 4.0,
    sor_enabled: bool = False,
    cc_enabled: bool = False,
    z_floater_enabled: bool = False,
    minimum_retained_ratio: float = 0.0,
    R_geo: NDArray[np.floating[Any]] | None = None,
    view_direction: NDArray[np.floating[Any]] | None = None,
    report_fn: Callable[[str], None] | None = None,
) -> ModelT:
    """Apply the full filtering pipeline to a GaussianModel (in-place)."""
    from .filter_quality import require_minimum_filter_retention

    from scipy.spatial import cKDTree

    from shared.geometry_metrics import max_pairwise_distance

    initial_count = model.num_gaussians

    def _log(msg: str) -> None:
        if report_fn:
            report_fn(msg)
        else:
            print(msg)

    def _require_non_empty(stage: str) -> None:
        if model.num_gaussians == 0:
            raise ValueError(f"{stage} removed every Gaussian")

    # --- Oversized Gaussian filter ---
    n_before = model.num_gaussians
    if max_scale > 0:
        activated_scales = model.scales  # (N, 3)
        max_per_gauss = activated_scales.max(axis=-1)
        not_huge = max_per_gauss <= max_scale
        model.filter_by_mask(not_huge)
        _require_non_empty("Max-scale filter")
        del activated_scales, max_per_gauss, not_huge
        if model.num_gaussians < n_before:
            _log(f"Max-scale filter (>{max_scale:.3f}): {n_before} → {model.num_gaussians}")

    # --- Spatial distance filter ---
    n_before = model.num_gaussians
    if dist_multiplier > 0:
        max_cam_dist = max_pairwise_distance(cam_positions)
        cam_tree = cKDTree(cam_positions)
        boundary = _distance_filter_boundary(
            model,
            cam_tree,
            max_cam_dist,
            dist_multiplier,
        )
        in_bounds = cp.empty(model.num_gaussians, dtype=cp.bool_)
        for start in range(0, model.num_gaussians, DISTANCE_QUERY_ROWS):
            stop = min(model.num_gaussians, start + DISTANCE_QUERY_ROWS)
            xyz_chunk = cp.asnumpy(model.positions[start:stop])
            gauss_dists, _ = cam_tree.query(xyz_chunk, k=1)
            in_bounds[start:stop] = cp.asarray(gauss_dists <= boundary)
        model.filter_by_mask(in_bounds)
        _require_non_empty("Distance filter")
        del in_bounds
        if model.num_gaussians < n_before:
            _log(f"Distance filter (>{boundary:.2f}): {n_before} → {model.num_gaussians}")

    # --- Opacity filter ---
    n_before = model.num_gaussians
    if opacity_threshold > 0:
        visible = _opacity_visibility_mask(
            model._opacity.squeeze(-1),
            getattr(model, "opacity_sh", None),
            opacity_threshold,
            view_direction=view_direction,
            array_module=cp,
        )
        model.filter_by_mask(visible)
        _require_non_empty("Opacity filter")
        del visible
        if model.num_gaussians < n_before:
            _log(f"Opacity filter (<{opacity_threshold}): {n_before} → {model.num_gaussians}")

    # --- Needle (anisotropy) filter ---
    n_before = model.num_gaussians
    if needle_ratio > 0:
        log_scales = model._scaling.copy()
        sorted_log = cp.sort(log_scales, axis=-1)
        aniso_ratio = cp.exp(sorted_log[:, 2] - sorted_log[:, 0])
        not_needle = aniso_ratio <= needle_ratio
        model.filter_by_mask(not_needle)
        _require_non_empty("Needle filter")
        del log_scales, sorted_log, aniso_ratio, not_needle
        if model.num_gaussians < n_before:
            _log(f"Needle filter (>{needle_ratio:.0f}): {n_before} → {model.num_gaussians}")

    # --- Statistical outlier removal (SOR) ---
    if sor_enabled:
        xyz_np = cp.asnumpy(model.positions)
        knn = _knn_excluding_self(xyz_np, 16)
        if knn is None:
            _log(f"SOR filter skipped: only {len(xyz_np)} Gaussian(s)")
        else:
            dists, _ = knn
            mean_dists = dists.mean(axis=1)
            mu, sigma = float(mean_dists.mean()), float(mean_dists.std())
            sor_thresh = mu + sor_sigma * sigma
            sor_keep = cp.array(mean_dists <= sor_thresh)
            n_b = model.num_gaussians
            model.filter_by_mask(sor_keep)
            _require_non_empty("SOR filter")
            if model.num_gaussians < n_b:
                _log(f"SOR filter: {n_b} → {model.num_gaussians}")

    # --- Connected-component filter ---
    if cc_enabled:
        from scipy.sparse import csr_matrix
        from scipy.sparse.csgraph import connected_components

        xyz_np = cp.asnumpy(model.positions)
        N_cc = len(xyz_np)
        knn = _knn_excluding_self(xyz_np, 16)
        if knn is None:
            _log(f"CC filter skipped: only {N_cc} Gaussian(s)")
        else:
            _, idx_k = knn
            k_cc = int(idx_k.shape[1])
            rows: NDArray[np.int_] = np.repeat(np.arange(N_cc), k_cc)
            cols = idx_k.ravel()
            adj = csr_matrix(
                (np.ones(len(rows), dtype=np.float32), (rows, cols)),
                shape=(N_cc, N_cc),
            )
            n_components, labels = connected_components(adj, directed=False)
            if n_components > 1:
                unique, counts = np.unique(labels, return_counts=True)
                cc_keep = cp.array(labels == unique[counts.argmax()])
                n_b = model.num_gaussians
                model.filter_by_mask(cc_keep)
                _require_non_empty("Connected-component filter")
                if model.num_gaussians < n_b:
                    _log(f"CC filter: {n_b} → {model.num_gaussians} ({n_components - 1} disconnected clusters removed)")

    # --- Z-floater removal (IQR-based) ---
    if z_floater_enabled:
        if R_geo is not None:
            R_geo_cp = cp.array(R_geo, dtype=cp.float32)
            z_vals = (R_geo_cp[2:3, :] @ model._xyz.T).squeeze(0)
        else:
            z_vals = model._xyz[:, 2]
        q25 = float(cp.quantile(z_vals, 0.25))
        q75 = float(cp.quantile(z_vals, 0.75))
        z_iqr = q75 - q25
        z_lo, z_hi = q25 - 5.0 * z_iqr, q75 + 5.0 * z_iqr
        z_keep = (z_vals >= z_lo) & (z_vals <= z_hi)
        n_b = model.num_gaussians
        model.filter_by_mask(z_keep)
        _require_non_empty("Z-floater filter")
        del z_vals, z_keep
        if model.num_gaussians < n_b:
            _log(f"Z-floater filter: {n_b} → {model.num_gaussians} (Z outside [{z_lo:.2f}, {z_hi:.2f}])")

    retained_ratio = require_minimum_filter_retention(
        initial_count,
        model.num_gaussians,
        minimum_retained_ratio,
    )
    _log(f"Filter retention: {model.num_gaussians}/{initial_count} ({retained_ratio:.1%})")

    return model

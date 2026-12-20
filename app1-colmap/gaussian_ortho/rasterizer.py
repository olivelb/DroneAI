"""
Rasteriser wrapper for 3D Gaussian Splatting (CuPy backend).

Uses the custom CUDA rasteriser (cuda_rasterizer.py) for orthographic
rendering.  No PyTorch or gsplat dependency.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from typing import TypedDict

import cupy as cp
import numpy as np

from .gaussian_model import GaussianModel
from .cuda_rasterizer import rasterize_ortho as _cuda_rasterize_ortho


class RasterResult(TypedDict):
    image: cp.ndarray
    depth: cp.ndarray
    alpha: cp.ndarray


# ---------------------------------------------------------------------------
#  Camera settings
# ---------------------------------------------------------------------------

@dataclass
class RasterSettings:
    image_width: int
    image_height: int
    fx: float
    fy: float
    cx: float
    cy: float
    znear: float = 0.01
    zfar: float = 1000.0
    bg_color: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scaling_modifier: float = 1.0
    mip_filter_variance: float = 0.03
    mip_filter_compensation: bool = True
    viewmatrix: np.ndarray | None = None  # 4x4 world-to-camera (numpy float32)
    # Optional world-direction transform used only for SH evaluation. A
    # Sim(3) may rotate Gaussian geometry after training, while the learned SH
    # coefficients remain expressed in the original training frame.
    sh_direction_rotation: np.ndarray | None = None


# ---------------------------------------------------------------------------
#  Matrix builders
# ---------------------------------------------------------------------------

def make_view_matrix(R_c2w: np.ndarray, T_world: np.ndarray) -> np.ndarray:
    """Build a 4x4 world-to-camera matrix from camera-to-world R and world T."""
    R_w2c = R_c2w.T
    t_w2c = -R_w2c @ T_world
    matrix: np.ndarray = np.eye(4, dtype=np.float32)
    matrix[:3, :3] = R_w2c
    matrix[:3, 3] = t_w2c
    return matrix


def make_ortho_proj(
    left: float,
    right: float,
    bottom: float,
    top: float,
    znear: float,
    zfar: float,
) -> np.ndarray:
    """Build a 4x4 orthographic projection matrix."""
    projection: np.ndarray = np.zeros((4, 4), dtype=np.float32)
    projection[0, 0] = 2.0 / (right - left)
    projection[1, 1] = 2.0 / (top - bottom)
    projection[2, 2] = -2.0 / (zfar - znear)
    projection[0, 3] = -(right + left) / (right - left)
    projection[1, 3] = -(top + bottom) / (top - bottom)
    projection[2, 3] = -(zfar + znear) / (zfar - znear)
    projection[3, 3] = 1.0
    return projection


# ---------------------------------------------------------------------------
#  Rendering entry point
# ---------------------------------------------------------------------------

def extract_model_render_attributes(
    model: object,
    indices: cp.ndarray | None = None,
    *,
    scaling_modifier: float = 1.0,
    array_module: object | None = None,
) -> tuple[cp.ndarray, cp.ndarray, cp.ndarray, cp.ndarray, cp.ndarray, cp.ndarray]:
    """Extract render-ready attributes, indexing raw buffers before activation."""
    xp: Any = cp if array_module is None else array_module
    typed_model: Any = model
    if hasattr(typed_model, "extract_render_attributes") and array_module is None:
        return typed_model.extract_render_attributes(  # type: ignore[no-any-return]
            indices=indices,
            scaling_modifier=scaling_modifier,
        )
    if all(
        hasattr(typed_model, attr)
        for attr in ("_xyz", "_rotation", "_scaling", "_opacity", "_features_dc", "_features_rest", "_opacity_sh")
    ):
        sh_degree = int(getattr(typed_model, "active_sh_degree", 0) or 0)
        xyz = typed_model._xyz
        rotation = typed_model._rotation
        scaling = typed_model._scaling
        opacity_raw = typed_model._opacity
        features_dc = typed_model._features_dc
        features_rest = typed_model._features_rest
        opacity_sh = typed_model._opacity_sh
        if indices is not None:
            xyz = xyz[indices]
            rotation = rotation[indices]
            scaling = scaling[indices]
            opacity_raw = opacity_raw[indices]
            features_dc = features_dc[indices]
            if sh_degree > 0:
                features_rest = features_rest[indices]
            if opacity_sh.shape[1] > 0:
                opacity_sh = opacity_sh[indices]
        norms = xp.linalg.norm(rotation, axis=-1, keepdims=True)
        quats = rotation / xp.maximum(norms, 1e-10)
        scales = xp.exp(scaling) * scaling_modifier
        opacities = (1.0 / (1.0 + xp.exp(-opacity_raw))).squeeze(-1)
        sh_coeffs = (
            xp.concatenate([features_dc, features_rest], axis=1)
            if sh_degree > 0
            else features_dc
        )
        return xyz, quats, scales, opacities, sh_coeffs, opacity_sh
    means = typed_model.positions
    quats = typed_model.rotations
    scales = typed_model.scales * scaling_modifier
    opacities = typed_model.opacity.squeeze(-1)
    sh_coeffs = typed_model.features
    opacity_sh = typed_model.opacity_sh
    if indices is not None:
        means = means[indices]
        quats = quats[indices]
        scales = scales[indices]
        opacities = opacities[indices]
        sh_coeffs = sh_coeffs[indices]
        if opacity_sh.shape[1] > 0:
            opacity_sh = opacity_sh[indices]
    return means, quats, scales, opacities, sh_coeffs, opacity_sh


def render_ortho(model: GaussianModel, settings: RasterSettings,
                 indices: cp.ndarray | None = None) -> RasterResult:
    """
    Render an orthographic image from the Gaussian model (inference only).

    Parameters
    ----------
    indices : cp.ndarray (int64/int32), optional
        If provided, only render these Gaussians (per-tile frustum culling).

    Returns dict with 'image' (3, H, W) CuPy, 'depth' (1, H, W) CuPy.
    """
    means, quats, scales, opacities, sh_coeffs, opacity_sh = (
        extract_model_render_attributes(
            model,
            indices=indices,
            scaling_modifier=settings.scaling_modifier,
        )
    )
    sh_degree = model.active_sh_degree

    if settings.viewmatrix is None:
        raise ValueError("RasterSettings.viewmatrix is required")
    viewmat = cp.array(settings.viewmatrix, dtype=cp.float32)

    rgb, depth, alpha = _cuda_rasterize_ortho(
        means, quats, scales, opacities, sh_coeffs, sh_degree,
        viewmat,
        settings.fx, settings.fy, settings.cx, settings.cy,
        settings.image_width, settings.image_height,
        settings.znear, settings.zfar,
        settings.bg_color,
        eps2d=settings.mip_filter_variance,
        compensate_filter=settings.mip_filter_compensation,
        sh_direction_rotation=settings.sh_direction_rotation,
        opacity_sh=opacity_sh,
    )

    # Return in (C, H, W) layout for compatibility with callers
    image: cp.ndarray = rgb.transpose(2, 0, 1)  # (H, W, 3) -> (3, H, W)
    depth_out: cp.ndarray = depth[None, :, :]  # (H, W) -> (1, H, W)
    alpha_out: cp.ndarray = alpha[None, :, :]  # (H, W) -> (1, H, W)

    return {"image": image, "depth": depth_out, "alpha": alpha_out}

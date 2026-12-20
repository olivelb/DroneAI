"""Non-regression CPU tests for post-PR-#409 technical audit findings."""

from __future__ import annotations

import importlib
import math
import sys
import tempfile
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from rasterio.transform import from_origin

APP1_ROOT = Path(__file__).resolve().parents[1] / "app1-colmap"
if str(APP1_ROOT) not in sys.path:
    sys.path.insert(0, str(APP1_ROOT))

from gaussian_ortho import colmap_loader, ply_stream  # noqa: E402
from gaussian_ortho.ortho_grid import (  # noqa: E402
    conservative_culling_margin_world,
    snap_ortho_grid,
)
from gaussian_ortho.partition import CellBounds  # noqa: E402
from gaussian_ortho.sh_basis import evaluate_sh_basis, evaluate_sh_constant_direction  # noqa: E402
from gaussian_tiles import tiler  # noqa: E402
from shared import (  # noqa: E402
    camera_projection,
    detection_geometry,
    detection_tile_planning,
    gcp_control,
    geo_alignment,
    geometry_metrics,
)


def _make_numpy_cupy_stub() -> types.ModuleType:
    stub = types.ModuleType("cupy")
    for name in (
        "array",
        "asarray",
        "empty",
        "zeros",
        "ones",
        "full",
        "exp",
        "log",
        "maximum",
        "minimum",
        "clip",
        "sqrt",
        "square",
        "ceil",
        "concatenate",
        "linalg",
        "float32",
        "float64",
        "bool_",
        "int32",
        "int64",
        "ndarray",
        "tensordot",
        "sum",
        "where",
        "nonzero",
        "arange",
        "sort",
        "quantile",
        "broadcast_to",
    ):
        setattr(stub, name, getattr(np, name))
    stub.asnumpy = np.asarray  # type: ignore[attr-defined]
    stub.RawKernel = lambda *args, **kwargs: None  # type: ignore[attr-defined]
    stub.get_default_memory_pool = lambda: SimpleNamespace(free_all_blocks=lambda: None)  # type: ignore[attr-defined]
    return stub


def _load_model_filtering(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setitem(sys.modules, "cupy", _make_numpy_cupy_stub())
    sys.modules.pop("gaussian_ortho.model_filtering", None)
    return importlib.import_module("gaussian_ortho.model_filtering")


class _StubFilterModel:
    def __init__(
        self,
        xyz: np.ndarray,
        *,
        scales: np.ndarray | None = None,
        opacity_logits: np.ndarray | None = None,
        opacity_sh: np.ndarray | None = None,
    ) -> None:
        count = xyz.shape[0]
        self._xyz = xyz.astype(np.float32)
        scale_arr = np.full((count, 3), 0.1, dtype=np.float32) if scales is None else scales.astype(np.float32)
        self._scaling = np.log(scale_arr)
        self._opacity = (
            np.zeros((count, 1), dtype=np.float32)
            if opacity_logits is None
            else opacity_logits.astype(np.float32).reshape(count, 1)
        )
        self._opacity_sh = (
            np.empty((count, 0), dtype=np.float32)
            if opacity_sh is None
            else opacity_sh.astype(np.float32)
        )

    @property
    def num_gaussians(self) -> int:
        return int(self._xyz.shape[0])

    @property
    def positions(self) -> np.ndarray:
        return self._xyz

    @property
    def scales(self) -> np.ndarray:
        return np.exp(self._scaling)

    @property
    def opacity(self) -> np.ndarray:
        return 1.0 / (1.0 + np.exp(-self._opacity))

    @property
    def opacity_sh(self) -> np.ndarray:
        return self._opacity_sh

    def filter_by_mask(self, mask: np.ndarray) -> None:
        self._xyz = self._xyz[mask]
        self._scaling = self._scaling[mask]
        self._opacity = self._opacity[mask]
        if self._opacity_sh.shape[1] > 0:
            self._opacity_sh = self._opacity_sh[mask]


# ---------------------------------------------------------------------------
# DAI-40 & OPT-04
# ---------------------------------------------------------------------------


def _mock_colmap_reconstruction(
    monkeypatch: pytest.MonkeyPatch,
    cam_positions: list[tuple[float, float, float]],
    points_xyz: list[tuple[float, float, float]],
    *,
    error: float = 0.0,
    track_len: int = 3,
) -> None:
    camera = SimpleNamespace(
        model=SimpleNamespace(name="PINHOLE"),
        params=[1000.0, 1000.0, 500.0, 400.0],
        width=1000,
        height=800,
    )
    images = {}
    for idx, pos in enumerate(cam_positions, start=1):
        pose = SimpleNamespace(
            rotation=SimpleNamespace(matrix=lambda: np.eye(3, dtype=np.float64)),
            translation=np.asarray([-pos[0], -pos[1], -pos[2]], dtype=np.float64),
        )
        images[idx] = SimpleNamespace(
            camera_id=1,
            name=f"img_{idx:02d}.jpg",
            num_points3D=len(points_xyz),
            cam_from_world=lambda p=pose: p,
        )
    points3d = {
        idx: SimpleNamespace(
            xyz=np.asarray(xyz, dtype=np.float64),
            color=np.array([120, 130, 140], dtype=np.uint8),
            error=error,
            track=SimpleNamespace(length=lambda tl=track_len: tl),
        )
        for idx, xyz in enumerate(points_xyz, start=1)
    }
    rec = SimpleNamespace(images=images, cameras={1: camera}, points3D=points3d)
    monkeypatch.setitem(sys.modules, "pycolmap", SimpleNamespace(Reconstruction=lambda _p: rec))


def test_dai40_short_baseline_preserves_facade_and_rejects_far_outlier(monkeypatch: pytest.MonkeyPatch) -> None:
    cams = [(0.0, 0.0, 0.0), (0.25, 0.0, 0.0), (0.5, 0.0, 0.0)]
    grid = [
        (x, y, 2.0 + 0.0025 * (i % 9))
        for i, x in enumerate(np.linspace(-0.4, 0.9, 9))
        for y in np.linspace(-0.4, 0.4, 9)
    ]
    _mock_colmap_reconstruction(monkeypatch, cams, grid)
    _train, _test, cloud, _tf = colmap_loader.load_colmap_reconstruction("/tmp/dense")
    assert len(cloud.points) == 81

    # Add one far rogue outlier at depth 50 -> kept 81, removed 1.
    _mock_colmap_reconstruction(monkeypatch, cams, [*grid, (0.25, 0.0, 50.0)])
    _train, _test, cloud_clean, _tf = colmap_loader.load_colmap_reconstruction("/tmp/dense")
    assert len(cloud_clean.points) == 81
    assert float(np.max(cloud_clean.points[:, 2])) < 3.0

    # Long-distance facade & wide survey.
    _mock_colmap_reconstruction(monkeypatch, [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0)], [(0.5, 0.0, 25.0)] * 20)
    _, _, long_cloud, _ = colmap_loader.load_colmap_reconstruction("/tmp/dense")
    assert len(long_cloud.points) == 20

    _mock_colmap_reconstruction(monkeypatch, [(0.0, 0.0, 0.0), (50.0, 0.0, 0.0), (100.0, 0.0, 0.0)], [(25.0, 0.0, 45.0)] * 20)
    _, _, wide_cloud, _ = colmap_loader.load_colmap_reconstruction("/tmp/dense")
    assert len(wide_cloud.points) == 20

    # Quality filter wiping all points emits explicit diagnostics.
    _mock_colmap_reconstruction(monkeypatch, cams, grid, error=5.0)
    with pytest.raises(ValueError, match=r"initial=81, after_quality=0"):
        colmap_loader.load_colmap_reconstruction("/tmp/dense", max_reproj_error=1.0)


def test_dai40_dai28_dai39_model_filtering(monkeypatch: pytest.MonkeyPatch) -> None:
    mf = _load_model_filtering(monkeypatch)
    # DAI-40: short-baseline facade retained, rogue point removed.
    cams = np.array([[0.0, 0.0, 0.0], [0.25, 0.0, 0.0], [0.5, 0.0, 0.0]])
    facade_pts = np.array([[x, 0.0, 2.0] for x in np.linspace(-0.2, 0.7, 20)] + [[0.25, 0.0, 50.0]])
    facade_model = _StubFilterModel(facade_pts)
    mf.filter_gaussians(facade_model, cams, max_scale=0.0, dist_multiplier=1.0, opacity_threshold=0.0)
    assert facade_model.num_gaussians == 20

    # DAI-28: base logit -6, Y10=-8 visible in nadir (0, 0, -1), invisible baseline stays deleted.
    base_logits = np.array([-6.0, -6.0], dtype=np.float32)
    op_sh = np.array([[0.0, -8.0, 0.0], [0.0, 0.0, 0.0]], dtype=np.float32)
    assert mf._opacity_visibility_mask(base_logits, op_sh, 0.005, array_module=np).tolist() == [True, False]
    assert mf._opacity_visibility_mask(
        base_logits, op_sh, 0.005, view_direction=np.array([0.0, 0.0, -1.0]), array_module=np
    ).tolist() == [True, False]
    assert mf._opacity_visibility_mask(base_logits, np.empty((2, 0), dtype=np.float32), 0.005, array_module=np).tolist() == [
        False,
        False,
    ]

    # DAI-39: SOR and CC work cleanly for N=1, 2, 16, 17, 18 and duplicates.
    for count in (1, 2, 16, 17, 18):
        pts = np.column_stack([np.linspace(0, 1, count), np.zeros(count), np.zeros(count)])
        if count >= 4:
            pts[1] = pts[0]  # exact duplicate
        knn = mf._knn_excluding_self(pts, 16)
        if count == 1:
            assert knn is None
        else:
            dists, idxs = knn
            assert dists.shape == (count, min(16, count - 1))
            assert np.all(np.isfinite(dists))
            assert np.all((idxs >= 0) & (idxs < count))
            assert not np.any(idxs == np.arange(count)[:, None])
        m = _StubFilterModel(pts)
        mf.filter_gaussians(m, cams, max_scale=0.0, dist_multiplier=0.0, opacity_threshold=0.0, sor_enabled=True, cc_enabled=True)
        assert m.num_gaussians >= 1


def test_opt04_max_pairwise_distance_matches_pdist() -> None:
    from scipy.spatial.distance import pdist

    rng = np.random.default_rng(7)
    for pts in (
        rng.uniform(-100, 100, size=(600, 3)),
        np.column_stack([rng.uniform(-10, 10, 600), rng.uniform(-10, 10, 600), np.zeros(600)]),
        (lambda r: r / np.linalg.norm(r, axis=1, keepdims=True))(rng.normal(size=(600, 3))),
    ):
        assert geometry_metrics.max_pairwise_distance(pts) == pytest.approx(float(np.max(pdist(pts))), abs=1e-12)
    assert geometry_metrics.max_pairwise_distance([[1.0, 2.0, 3.0]]) == 0.0


# ---------------------------------------------------------------------------
# DAI-26 & DAI-27
# ---------------------------------------------------------------------------


def test_dai26_and_dai27_ortho_grid_and_culling_margin() -> None:
    # Fractional span: single-tile and chunked share exact NW-anchored GSD grid.
    w, h, (x0, x1, y0, y1) = snap_ortho_grid(0.0, 0.2002, 0.0, 0.1001, 0.002)
    assert (w, h) == (101, 51)
    assert (x1 - x0) / w == pytest.approx(0.002, abs=1e-12)
    assert (y1 - y0) / h == pytest.approx(0.002, abs=1e-12)
    transform = from_origin(x0, y1, 0.002, 0.002)
    last_center_x, last_center_y = transform * (w - 0.5, h - 0.5)
    assert last_center_x == pytest.approx(x0 + (w - 0.5) * 0.002, abs=1e-12)
    assert last_center_y == pytest.approx(y1 - (h - 0.5) * 0.002, abs=1e-12)

    # Near-multiple float rounding must not add a phantom border pixel.
    w_exact, h_exact, _ = snap_ortho_grid(0.0, 0.14000000000000001, 0.0, 0.06, 0.02)
    assert (w_exact, h_exact) == (7, 3)

    # DAI-27: splat at X=73.1, sigma=3, eps2d=0.03, gsd=1.0 reaches tile edge X=64.
    margin = float(conservative_culling_margin_world(np.array([3.0]), gsd=1.0, mip_filter_variance=0.03)[0])
    assert margin >= 10.0
    assert 73.1 - margin <= 64.0


# ---------------------------------------------------------------------------
# DAI-29 & DAI-30 / OPT-01
# ---------------------------------------------------------------------------


def test_dai29_directional_opacity_optical_depth_weights() -> None:
    dtype = np.dtype([("opacity", "<f4"), ("opacity_sh_0", "<f4")])
    base_logit = math.log(0.8 / 0.2)
    rec = np.array([(base_logit, 2.0)], dtype=dtype)
    zero_out = ply_stream._apply_optical_depth_weight(rec, np.array([0.0]))
    one_out = ply_stream._apply_optical_depth_weight(rec, np.array([1.0]))
    assert float(one_out["opacity"][0]) == pytest.approx(base_logit)
    assert float(one_out["opacity_sh_0"][0]) == pytest.approx(2.0)
    assert float(zero_out["opacity_sh_0"][0]) == 0.0
    assert float(1.0 / (1.0 + math.exp(-float(zero_out["opacity"][0])))) < 1e-6

    half = ply_stream._apply_optical_depth_weight(rec, np.array([0.5]))
    for y_dir in np.linspace(-1.0, 1.0, 11):
        b1 = -0.4886025119029199 * y_dir
        expected = 1.0 / (1.0 + math.exp(-(base_logit + 2.0 * b1)))
        a_half = 1.0 / (1.0 + math.exp(-(float(half["opacity"][0]) + float(half["opacity_sh_0"][0]) * b1)))
        assert 1.0 - (1.0 - a_half) ** 2 == pytest.approx(expected, abs=1e-2)


def test_dai30_singletons_preserved_bit_exact_and_nonfinite_rejected() -> None:
    dtype = np.dtype(
        [
            ("x", "<f4"), ("y", "<f4"), ("z", "<f4"),
            ("scale_0", "<f4"), ("scale_1", "<f4"), ("scale_2", "<f4"),
            ("rot_0", "<f4"), ("rot_1", "<f4"), ("rot_2", "<f4"), ("rot_3", "<f4"),
            ("opacity", "<f4"),
            ("f_dc_0", "<f4"), ("f_dc_1", "<f4"), ("f_dc_2", "<f4"),
            ("source_id", "<u8"),
        ]
    )
    recs = np.zeros(3, dtype=dtype)
    recs["rot_0"] = 1.0
    recs["scale_0"] = recs["scale_1"] = recs["scale_2"] = np.log(1e-4)
    recs["opacity"] = 0.0  # sigmoid 0.5
    recs["x"] = [0.0, 0.01, 5.0]
    recs["source_id"] = [10, 11, 99]
    errs = np.array([0.01, 0.02, 0.005], dtype=np.float64)
    proxy = tiler._moment_match_ordered_groups(recs, errs, np.array([0, 2]), np.array([2, 3]))
    assert proxy.records[1].tobytes() == recs[2].tobytes()
    assert proxy.errors[1] == errs[2]
    assert math.exp(float(proxy.records[1]["scale_0"])) == pytest.approx(1e-4, rel=1e-6)

    # Non-finite singleton raises the canonical error.
    bad = recs.copy()
    bad["x"][2] = np.nan
    with pytest.raises(RuntimeError, match="non-finite"):
        tiler._moment_match_ordered_groups(bad, errs, np.array([0, 2]), np.array([2, 3]))

    # Scale invariance of merged pair covariance under 100x unit scaling.
    scaled = recs[:2].copy()
    scaled["x"] *= 100.0
    scaled["scale_0"] += math.log(100.0)
    scaled["scale_1"] += math.log(100.0)
    scaled["scale_2"] += math.log(100.0)
    p1 = tiler._moment_match_ordered_groups(recs[:2], errs[:2], np.array([0]), np.array([2]))
    p2 = tiler._moment_match_ordered_groups(scaled, errs[:2], np.array([0]), np.array([2]))
    assert math.exp(float(p2.records[0]["scale_0"])) / math.exp(float(p1.records[0]["scale_0"])) == pytest.approx(
        100.0, rel=1e-4
    )


# ---------------------------------------------------------------------------
# DAI-31
# ---------------------------------------------------------------------------


def test_dai31_sim3_rejects_collinear_and_accepts_coplanar_and_3d() -> None:
    collinear = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0], [3.0, 0.0, 0.0]])
    with pytest.raises(ValueError, match="collinear"):
        geo_alignment.estimate_sim3(collinear, collinear + np.array([1.0, 2.0, 3.0]))

    perturbed = collinear.copy()
    perturbed[2, 1] = 1e-9
    with pytest.raises(ValueError, match="collinear"):
        geo_alignment.estimate_sim3(perturbed, perturbed + 5.0)

    coplanar = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [1.0, 1.0, 0.0]])
    result_plane = geo_alignment.estimate_sim3(coplanar, coplanar * 2.0 + 3.0)
    assert result_plane["scale"] == pytest.approx(2.0)

    rng = np.random.default_rng(1)
    src = rng.uniform(-5, 5, size=(25, 3))
    rot = np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
    tgt = 1.7 * (src @ rot.T) + np.array([10.0, -20.0, 30.0])
    result_3d = geo_alignment.estimate_sim3(src, tgt)
    assert result_3d["scale"] == pytest.approx(1.7)
    assert result_3d["fit"]["rmse"] < 1e-10


# ---------------------------------------------------------------------------
# DAI-32
# ---------------------------------------------------------------------------


def _synthetic_pinhole_view(name: str, cam_pos: tuple[float, float, float], world_pt: np.ndarray, pixel_offset: tuple[float, float] = (0.0, 0.0)) -> tuple[Any, ...]:
    fx = fy = 1000.0
    cx = cy = 500.0
    rel = world_pt - np.asarray(cam_pos, dtype=np.float64)
    px = fx * rel[0] / rel[2] + cx + pixel_offset[0]
    py = fy * rel[1] / rel[2] + cy + pixel_offset[1]
    ray = np.array([(px - cx) / fx, (py - cy) / fy, 1.0], dtype=np.float64)
    ray /= np.linalg.norm(ray)
    image = SimpleNamespace(name=name, cam_pos=np.asarray(cam_pos, dtype=np.float64), fx=fx, cx=cx, cy=cy)
    obs = gcp_control.GcpObservation(point_id="P1", source_xyz=(0.0, 0.0, 0.0), pixel_xy=(px, py), image_name=name)
    return obs, image, np.asarray(cam_pos, dtype=np.float64), ray, fx


def test_dai32_three_view_outlier_and_ambiguity(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_project(_rec: Any, img: Any, pt: np.ndarray) -> np.ndarray | None:
        rel = pt - img.cam_pos
        if rel[2] <= 0.0:
            return None
        return np.array([img.fx * rel[0] / rel[2] + img.cx, img.fx * rel[1] / rel[2] + img.cy], dtype=np.float64)

    monkeypatch.setattr(gcp_control, "project_point", fake_project)
    world_pt = np.array([0.0, 0.0, 10.0])

    # 3 exact views -> all 3 retained.
    exact = [
        _synthetic_pinhole_view("a.jpg", (-2.0, 0.0, 0.0), world_pt),
        _synthetic_pinhole_view("b.jpg", (2.0, 0.0, 0.0), world_pt),
        _synthetic_pinhole_view("c.jpg", (0.0, 2.0, 0.0), world_pt),
    ]
    inliers, pt, reason = gcp_control._select_triangulation_inliers(None, exact, 1.5)
    assert reason is None and len(inliers) == 3 and pt is not None
    assert np.linalg.norm(pt - world_pt) < 1e-10

    # 3 views with 120 px outlier in view c -> unambiguous consensus (a, b).
    with_outlier = [
        _synthetic_pinhole_view("a.jpg", (-2.0, 0.0, 0.0), world_pt),
        _synthetic_pinhole_view("b.jpg", (2.0, 0.0, 0.0), world_pt),
        _synthetic_pinhole_view("c.jpg", (0.0, 2.0, 0.0), world_pt, pixel_offset=(120.0, 0.0)),
    ]
    inliers, pt, reason = gcp_control._select_triangulation_inliers(None, with_outlier, 1.5)
    assert reason is None and [item[0].image_name for item in inliers] == ["a.jpg", "b.jpg"]
    assert pt is not None and np.linalg.norm(pt - world_pt) < 1e-10

    # 3 coplanar epipolar-consistent offset rays -> ambiguous pairs rejected.
    ambiguous = [
        _synthetic_pinhole_view("a.jpg", (-2.0, 0.0, 0.0), world_pt),
        _synthetic_pinhole_view("b.jpg", (2.0, 0.0, 0.0), world_pt),
        _synthetic_pinhole_view("c.jpg", (0.0, 0.0, 0.0), world_pt, pixel_offset=(40.0, 0.0)),
    ]
    inliers, pt, reason = gcp_control._select_triangulation_inliers(None, ambiguous, 1.5)
    assert reason == "ambiguous_three_view_observations" and inliers == [] and pt is None

    # 4 views with 1 gross outlier -> 3 clean views retained.
    four = [*with_outlier, _synthetic_pinhole_view("d.jpg", (0.0, -2.0, 0.0), world_pt)]
    inliers, pt, reason = gcp_control._select_triangulation_inliers(None, four, 1.5)
    assert reason is None and len(inliers) == 3
    assert "c.jpg" not in [item[0].image_name for item in inliers]


# ---------------------------------------------------------------------------
# DAI-34, DAI-35, DAI-36
# ---------------------------------------------------------------------------


def test_dai34_dai35_tiling_resolution_and_min_overlap() -> None:
    assert detection_tile_planning.resolve_detection_tiling({"tile_size": 1024, "tile_overlap": 0}, env_overlap="256") == (1024, 0)
    assert detection_tile_planning.resolve_detection_tiling({"tile_size": 1024, "tile_overlap": "0"}, env_overlap="256") == (1024, 0)
    assert detection_tile_planning.resolve_detection_tiling({}, env_tile_size="512", env_overlap="64") == (512, 64)
    assert detection_tile_planning.resolve_detection_tiling({}) == (1024, 256)
    app2_root = Path(__file__).resolve().parents[1] / "app2-ia"
    if str(app2_root) not in sys.path:
        sys.path.insert(0, str(app2_root))
    detection_stage = importlib.import_module("detection_stage")
    fake_ctx = SimpleNamespace(parameters={"ai": {"tile_size": 1024, "tile_overlap": 0}})
    assert detection_stage.DetectionStageConfig.from_context(fake_ctx).overlap == 0

    # DAI-35: target overlap preserves stable shard budgets and reports realized minimum overlap.
    starts = detection_tile_planning.build_tile_starts(1023, 512, 128)
    assert starts == [0, 511]
    assert detection_tile_planning.minimum_axis_overlap(starts, 512) == 1
    assert detection_tile_planning.minimum_axis_overlap(
        detection_tile_planning.build_tile_starts(1200, 512, 128), 512
    ) == 128
    from shared.detection_sharding import build_detection_shard_plan

    plan = build_detection_shard_plan(600, 500, 256, 64, tiles_per_shard=3)
    assert plan.effective_min_overlap_x == 64
    assert plan.effective_min_overlap_y == 12


def _square_det(x: float, y: float, size: float = 100.0, conf: float = 0.8) -> dict[str, Any]:
    return {
        "global_pixel_x": x + size / 2.0,
        "global_pixel_y": y + size / 2.0,
        "confidence": conf,
        "class_id": 0,
        "class_name": "car",
        "segment": [[x, y], [x + size, y], [x + size, y + size], [x, y + size]],
    }


def test_dai36_dedup_distinguishes_contact_sliver_and_overlap() -> None:
    assert len(detection_geometry.dedupe_mission_detections([_square_det(0, 0), _square_det(100, 0)], center_threshold=1, iou_threshold=0.95)) == 2
    assert len(detection_geometry.dedupe_mission_detections([_square_det(0, 0), _square_det(100, 100)], center_threshold=1, iou_threshold=0.95)) == 2
    assert len(detection_geometry.dedupe_mission_detections([_square_det(0, 0), _square_det(99, 0)], center_threshold=1, iou_threshold=0.95)) == 2
    # True duplicate near seam merges regardless of input order.
    pair = [_square_det(0, 0, conf=0.8), _square_det(4, 2, conf=0.9)]
    r1 = detection_geometry.dedupe_mission_detections(pair)
    r2 = detection_geometry.dedupe_mission_detections(list(reversed(pair)))
    assert len(r1) == len(r2) == 1
    assert r1 == r2


# ---------------------------------------------------------------------------
# DAI-38
# ---------------------------------------------------------------------------


def test_dai38_full_opencv_singular_denominator_is_skipped() -> None:
    cam_bad = camera_projection.CameraProjection(
        image_name="bad.jpg",
        model="FULL_OPENCV",
        width=1000,
        height=1000,
        params=(1000.0, 1000.0, 500.0, 500.0, 0.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0),
        cam_from_world=((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0)),
    )
    cam_ok = camera_projection.CameraProjection(
        image_name="ok.jpg",
        model="PINHOLE",
        width=1000,
        height=1000,
        params=(1000.0, 1000.0, 500.0, 500.0),
        cam_from_world=((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0)),
    )
    assert camera_projection.project_world_point(cam_bad, (1.0, 0.0, 1.0)) is None
    index = camera_projection.CameraProjectionIndex(crs="EPSG:32631", cameras=(cam_bad, cam_ok))
    from pyproj import Transformer

    inv = Transformer.from_crs("EPSG:32631", "EPSG:4326", always_xy=True)
    lon, lat, alt = inv.transform(10.0, 0.0, 10.0)
    ranked = camera_projection.rank_projected_image_candidates(
        longitude=lon, latitude=lat, altitude_m=alt, camera_index=index, limit=5
    )
    assert ranked == ()
    # Verify a valid sibling still ranks when another camera is singular at the same point.
    cam_ok_wide = camera_projection.CameraProjection(
        image_name="ok.jpg",
        model="PINHOLE",
        width=4000,
        height=4000,
        params=(1000.0, 1000.0, 2000.0, 2000.0),
        cam_from_world=((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0)),
    )
    ranked_ok = camera_projection.rank_projected_image_candidates(
        longitude=lon,
        latitude=lat,
        altitude_m=alt,
        camera_index=camera_projection.CameraProjectionIndex(crs="EPSG:32631", cameras=(cam_bad, cam_ok_wide)),
        limit=5,
    )
    assert [c.image_name for c in ranked_ok] == ["ok.jpg"]


# ---------------------------------------------------------------------------
# OPT-02, OPT-03, OPT-05 parity checks
# ---------------------------------------------------------------------------


def test_opt02_opt03_opt05_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    # OPT-02
    rng = np.random.default_rng(5)
    coeffs = rng.normal(size=(16, 16, 3)).astype(np.float32)
    op_sh = rng.normal(size=(16, 15)).astype(np.float32)
    op_base = rng.uniform(0.1, 0.9, size=16).astype(np.float32)
    direction = np.array([0.2, -0.4, -0.8944], dtype=np.float32)
    basis = evaluate_sh_basis(3, np.broadcast_to(direction, (16, 3)), array_module=np)
    ref_colors = np.clip(np.sum(basis[:, :, None] * coeffs, axis=1) + 0.5, 0.0, None)
    new_colors, new_ops = evaluate_sh_constant_direction(3, direction, coeffs, opacity_sh=op_sh, opacities=op_base, array_module=np)
    np.testing.assert_allclose(new_colors, ref_colors, atol=1e-6)
    assert new_ops is not None

    # OPT-03 parity check
    monkeypatch.setitem(sys.modules, "cupy", _make_numpy_cupy_stub())
    sys.modules.pop("gaussian_ortho.cuda_rasterizer", None)
    sys.modules.pop("gaussian_ortho.rasterizer", None)
    ortho_rasterizer = importlib.import_module("gaussian_ortho.rasterizer")

    r3 = np.random.default_rng(17)
    mock_model = SimpleNamespace(
        _xyz=r3.normal(size=(20, 3)).astype(np.float32),
        _rotation=r3.normal(size=(20, 4)).astype(np.float32),
        _scaling=r3.uniform(-4, -1, size=(20, 3)).astype(np.float32),
        _opacity=r3.uniform(-2, 2, size=(20, 1)).astype(np.float32),
        _features_dc=r3.normal(size=(20, 1, 3)).astype(np.float32),
        _features_rest=r3.normal(size=(20, 15, 3)).astype(np.float32),
        _opacity_sh=r3.normal(size=(20, 15)).astype(np.float32),
        active_sh_degree=3,
    )
    subset = np.array([1, 5, 19], dtype=np.int64)
    got = ortho_rasterizer.extract_model_render_attributes(mock_model, indices=subset, array_module=np)
    np.testing.assert_array_equal(got[0], mock_model._xyz[subset])
    np.testing.assert_allclose(got[2], np.exp(mock_model._scaling)[subset], atol=0.0)
    np.testing.assert_allclose(
        got[4],
        np.concatenate([mock_model._features_dc, mock_model._features_rest], axis=1)[subset],
        atol=0.0,
    )

    # OPT-05 memmap cleanup on exception & exact parity
    from gaussian_ortho import generate_gaussian_orthophoto as gen

    bounds = CellBounds(0.0, 16.0, 0.0, 16.0, 0.0, 16.0, 0.0, 16.0, 0, 0, True, True)
    geom = SimpleNamespace(
        render_extent=(0.0, 16.0, 0.0, 16.0, 0.0, 5.0),
        local_gsd=1.0,
        rotation_geo=None,
        frame_origin=None,
        sh_direction_rotation=None,
        geo_origin=(0.0, 0.0),
        model_to_ground_scale=1.0,
    )
    cfg_mem = SimpleNamespace(
        vol_id="t", report_fn=None, render_mode="map", sh_degree=0, opacity_sh_enabled=False,
        ortho_mip_filter_variance=0.03, ortho_mip_filter_compensation=True,
        mosaic_memmap_pixel_threshold=0, density_gate_enabled=False, capacity_mode="fixed",
    )
    cfg_mmap = SimpleNamespace(**{**cfg_mem.__dict__, "mosaic_memmap_pixel_threshold": 1})
    phase = SimpleNamespace(partition_geometry=geom, partition_models=(SimpleNamespace(bounds=bounds, model_path="x.ply"),), density_report=None)
    model_cls = lambda **_kw: SimpleNamespace(active_sh_degree=0, load_ply=lambda _p: None)
    render_ok = lambda _m, *, pixel_dimensions, **_kw: {
        "rgb": np.full((pixel_dimensions[1], pixel_dimensions[0], 3), 77, dtype=np.uint8),
        "height": np.full((pixel_dimensions[1], pixel_dimensions[0]), 9.5, dtype=np.float32),
    }
    r_mem = gen.execute_partitioned_gaussian_rasterization_phase(cfg_mem, phase, model_class=model_cls, render_fn=render_ok, cupy_module=sys.modules["cupy"])
    r_mmap = gen.execute_partitioned_gaussian_rasterization_phase(cfg_mmap, phase, model_class=model_cls, render_fn=render_ok, cupy_module=sys.modules["cupy"])
    assert np.array_equal(r_mem.result["rgb"], r_mmap.result["rgb"])
    assert np.array_equal(r_mem.result["height"], r_mmap.result["height"], equal_nan=True)

    before = set(Path(tempfile.gettempdir()).glob("droneai_ortho_accum_*"))
    def render_boom(_m: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("boom")
    with pytest.raises(RuntimeError, match="boom"):
        gen.execute_partitioned_gaussian_rasterization_phase(cfg_mmap, phase, model_class=model_cls, render_fn=render_boom, cupy_module=sys.modules["cupy"])
    after = set(Path(tempfile.gettempdir()).glob("droneai_ortho_accum_*"))
    assert after == before

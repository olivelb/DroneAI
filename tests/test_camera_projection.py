from __future__ import annotations

import json
import math

import pytest

from shared.camera_projection import (
    CameraProjection,
    CameraProjectionIndex,
    parse_camera_projection_index,
    project_world_point,
    rank_projected_image_candidates,
)


def _camera(
    name: str = "DJI_0001.JPG",
    *,
    model: str = "PINHOLE",
    params: tuple[float, ...] = (500.0, 500.0, 500.0, 400.0),
    tx: float = 0.0,
    tz: float = 10.0,
) -> CameraProjection:
    return CameraProjection(
        image_name=name,
        width=1000,
        height=800,
        model=model,
        params=params,
        cam_from_world=(
            (1.0, 0.0, 0.0, tx),
            (0.0, 1.0, 0.0, 0.0),
            (0.0, 0.0, 1.0, tz),
        ),
    )


def test_projects_world_point_with_colmap_pinhole_conventions():
    assert project_world_point(_camera(), (0.0, 0.0, 0.0)) == pytest.approx((500.0, 400.0))
    assert project_world_point(_camera(), (2.0, 0.0, 0.0)) == pytest.approx((600.0, 400.0))
    assert project_world_point(_camera(tz=-5.0), (0.0, 0.0, 0.0)) is None


@pytest.mark.parametrize(
    ("model", "params", "world_xyz", "expected"),
    [
        ("SIMPLE_PINHOLE", (500.0, 500.0, 400.0), (2.0, 1.0, 0.0), (600.0, 450.0)),
        ("SIMPLE_RADIAL", (500.0, 500.0, 400.0, 0.1), (1.0, 0.0, 0.0), (550.05, 400.0)),
        ("RADIAL", (500.0, 500.0, 400.0, 0.1, 0.2), (1.0, 0.0, 0.0), (550.051, 400.0)),
        ("OPENCV", (500.0, 500.0, 500.0, 400.0, 0.0, 0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (600.0, 400.0)),
        (
            "FULL_OPENCV",
            (500.0, 500.0, 500.0, 400.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
            (2.0, 0.0, 0.0),
            (600.0, 400.0),
        ),
        (
            "OPENCV_FISHEYE",
            (500.0, 500.0, 500.0, 400.0, 0.0, 0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            (500.0, 400.0),
        ),
        (
            "OPENCV_FISHEYE",
            (500.0, 500.0, 500.0, 400.0, 0.0, 0.0, 0.0, 0.0),
            (10.0, 0.0, 0.0),
            (500.0 + 500.0 * (math.pi / 4.0), 400.0),
        ),
    ],
)
def test_projects_all_supported_colmap_camera_models(model, params, world_xyz, expected):
    assert project_world_point(_camera(model=model, params=params), world_xyz) == pytest.approx(expected)


def test_rejects_unsupported_camera_model_during_projection():
    with pytest.raises(ValueError, match="unsupported camera model"):
        project_world_point(_camera(model="UNKNOWN"), (0.0, 0.0, 0.0))


def test_ranks_only_visible_registered_images_and_excludes_reviewed():
    index = CameraProjectionIndex(
        crs="EPSG:4326",
        cameras=(
            _camera("center.JPG", tx=0.0),
            _camera("edge.JPG", tx=8.0),
            _camera("outside.JPG", tx=20.0),
            _camera("behind.JPG", tz=-5.0),
            _camera("reviewed.JPG", tx=0.0),
        ),
    )

    candidates = rank_projected_image_candidates(
        longitude=0,
        latitude=0,
        altitude_m=0,
        camera_index=index,
        limit=10,
        existing_image_names={"reviewed.JPG"},
        border_margin_ratio=0.05,
    )

    assert [item.image_name for item in candidates] == ["center.JPG", "edge.JPG"]
    assert candidates[0].pixel_x == pytest.approx(500)
    assert candidates[0].image_width_px == 1000
    assert candidates[0].center_score < candidates[1].center_score


def test_rejects_invalid_ranking_parameters():
    index = CameraProjectionIndex(crs="EPSG:4326", cameras=())
    with pytest.raises(ValueError, match="positive"):
        rank_projected_image_candidates(
            longitude=0, latitude=0, altitude_m=0, camera_index=index, limit=0
        )
    with pytest.raises(ValueError, match="border margin"):
        rank_projected_image_candidates(
            longitude=0, latitude=0, altitude_m=0, camera_index=index, limit=1, border_margin_ratio=0.5
        )


def test_parses_valid_index_and_skips_unsupported_models():
    payload = {
        "schema_version": 1,
        "crs": "EPSG:2154",
        "images": [
            {
                "image_name": "valid.JPG",
                "width": 100,
                "height": 80,
                "model": "PINHOLE",
                "params": [50, 50, 50, 40],
                "cam_from_world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 5]],
            },
            {
                "image_name": "ignored.JPG",
                "width": 100,
                "height": 80,
                "model": "THIN_PRISM_FISHEYE",
                "params": [],
                "cam_from_world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 5]],
            },
        ],
    }
    index = parse_camera_projection_index(json.dumps(payload).encode())
    assert index.crs == "EPSG:2154"
    assert [camera.image_name for camera in index.cameras] == ["valid.JPG"]


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p.update(schema_version=99), "schema"),
        (lambda p: p.update(crs=" "), "CRS"),
        (lambda p: p["images"].append(dict(p["images"][0])), "duplicate"),
        (lambda p: p["images"][0].update(width=0), "dimensions"),
        (lambda p: p["images"][0].update(params=[50, 50, 50]), "expects 4 parameters"),
        (lambda p: p["images"][0].update(cam_from_world=[[1, 0, 0, 0]]), "3x4 transform"),
        (lambda p: p["images"][0].update(params=[float("nan"), 50, 50, 40]), "finite"),
    ],
)
def test_rejects_malformed_camera_indexes(mutate, message):
    payload = {
        "schema_version": 1,
        "crs": "EPSG:2154",
        "images": [
            {
                "image_name": "img.JPG",
                "width": 100,
                "height": 100,
                "model": "PINHOLE",
                "params": [50, 50, 50, 40],
                "cam_from_world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]],
            }
        ],
    }
    mutate(payload)
    with pytest.raises(ValueError, match=message):
        parse_camera_projection_index(json.dumps(payload).encode())

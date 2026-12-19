"""CPU unit tests for map_styles and map_gcp_mutations router contracts."""

from __future__ import annotations

import importlib
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

map_styles = importlib.import_module("app4-dashboard.api.routers.map_styles")
map_gcp_mutations = importlib.import_module("app4-dashboard.api.routers.map_gcp_mutations")
map_schemas = importlib.import_module("app4-dashboard.api.map_schemas")
gcp_schemas = importlib.import_module("app4-dashboard.api.gcp_schemas")


class _FakeQuery:
    def __init__(self, first: Any = None, rows: list[Any] | None = None) -> None:
        self._first = first
        self._rows = list(rows or [])
        self.updated: list[dict[Any, Any]] = []

    def join(self, *_args: Any, **_kwargs: Any) -> _FakeQuery:
        return self

    def filter(self, *_args: Any, **_kwargs: Any) -> _FakeQuery:
        return self

    def order_by(self, *_args: Any, **_kwargs: Any) -> _FakeQuery:
        return self

    def with_for_update(self) -> _FakeQuery:
        return self

    def first(self) -> Any:
        return self._first

    def all(self) -> list[Any]:
        return list(self._rows)

    def update(self, values: dict[Any, Any], **_kwargs: Any) -> int:
        self.updated.append(values)
        return 1


class _FakeSession:
    def __init__(
        self,
        queries: dict[Any, _FakeQuery],
        *,
        flush_error: Exception | None = None,
    ) -> None:
        self._queries = queries
        self._flush_error = flush_error
        self.added: list[Any] = []
        self.flushes = 0

    def query(self, model: Any) -> _FakeQuery:
        return self._queries[model]

    def add(self, obj: Any) -> None:
        if getattr(obj, "style_id", None) is None:
            obj.style_id = "style-new"
        if getattr(obj, "version", None) is None:
            obj.version = 1
        now = datetime.now(UTC)
        if getattr(obj, "created_at", None) is None:
            obj.created_at = now
        if getattr(obj, "updated_at", None) is None:
            obj.updated_at = now
        self.added.append(obj)

    def flush(self) -> None:
        self.flushes += 1
        if self._flush_error is not None:
            raise self._flush_error


def _principal() -> Any:
    return SimpleNamespace(subject="operator@test", organization_id="org-1", role="operator")


def _recipe() -> Any:
    return map_schemas.RasterStyleRecipe(
        bands=[1, 2, 3],
        display_ranges=[(0.0, 1.0), (0.0, 1.0), (0.0, 1.0)],
        palette="none",
        opacity=0.8,
        stretch="fixed",
    )


_ART_ID = "11111111-1111-4111-8111-111111111111"
_MISSING_ART_ID = "22222222-2222-4222-8222-222222222222"


def _style_obj(version: int = 1, is_default: bool = False) -> Any:
    now = datetime(2026, 12, 19, tzinfo=UTC)
    return SimpleNamespace(
        id=7,
        style_id="style-1",
        layer_key="ortho",
        name="Default ortho",
        artifact=SimpleNamespace(artifact_id=_ART_ID),
        style={"bands": [1, 2, 3]},
        is_default=is_default,
        version=version,
        created_by="operator@test",
        updated_by="operator@test",
        created_at=now,
        updated_at=now,
    )


def _patch_style_deps(monkeypatch: pytest.MonkeyPatch, session: _FakeSession) -> None:
    @contextmanager
    def _fake_get_session() -> Any:
        yield session

    monkeypatch.setattr(map_styles, "get_session", _fake_get_session)
    monkeypatch.setattr(map_styles, "validate_map_layer", lambda *_a: None)
    monkeypatch.setattr(map_styles, "get_mission", lambda *_a, **_kw: SimpleNamespace(id=1))


def test_map_styles_list_create_and_default_clearing(monkeypatch: pytest.MonkeyPatch) -> None:
    style_query = _FakeQuery(rows=[_style_obj(is_default=True)])
    artifact_query = _FakeQuery(first=SimpleNamespace(id=42))
    session = _FakeSession(
        {map_styles.RasterLayerStyle: style_query, map_styles.MissionArtifact: artifact_query}
    )
    _patch_style_deps(monkeypatch, session)

    listed = map_styles.list_raster_styles("vol-1", "ortho", _principal())
    assert listed["layer"] == "ortho"
    assert listed["styles"][0]["artifact_id"] == _ART_ID

    created = map_styles.create_raster_style(
        "vol-1",
        "ortho",
        map_schemas.RasterStyleCreate(
            name="Terrain",
            artifact_id=_ART_ID,
            style=_recipe(),
            is_default=True,
        ),
        _principal(),
    )
    assert created["name"] == "Terrain"
    assert created["is_default"] is True
    assert len(style_query.updated) == 1
    assert session.added[0].artifact_id == 42


def test_map_styles_errors_for_missing_artifact_duplicate_and_version_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_missing_art = _FakeSession(
        {map_styles.RasterLayerStyle: _FakeQuery(), map_styles.MissionArtifact: _FakeQuery(first=None)}
    )
    _patch_style_deps(monkeypatch, session_missing_art)
    with pytest.raises(HTTPException) as exc:
        map_styles.create_raster_style(
            "vol-1",
            "ortho",
            map_schemas.RasterStyleCreate(name="Bad", artifact_id=_MISSING_ART_ID, style=_recipe()),
            _principal(),
        )
    assert exc.value.status_code == 422

    session_dup = _FakeSession(
        {map_styles.RasterLayerStyle: _FakeQuery()},
        flush_error=IntegrityError("INSERT", {}, Exception("unique")),
    )
    _patch_style_deps(monkeypatch, session_dup)
    with pytest.raises(HTTPException) as exc:
        map_styles.create_raster_style(
            "vol-1",
            "ortho",
            map_schemas.RasterStyleCreate(name="Dup", style=_recipe()),
            _principal(),
        )
    assert exc.value.status_code == 409

    session_404 = _FakeSession({map_styles.RasterLayerStyle: _FakeQuery(first=None)})
    _patch_style_deps(monkeypatch, session_404)
    with pytest.raises(HTTPException) as exc:
        map_styles.update_raster_style(
            "vol-1", "ortho", "style-x", map_schemas.RasterStyleUpdate(version=1), _principal()
        )
    assert exc.value.status_code == 404

    stale = _style_obj(version=3)
    session_conflict = _FakeSession({map_styles.RasterLayerStyle: _FakeQuery(first=stale)})
    _patch_style_deps(monkeypatch, session_conflict)
    with pytest.raises(HTTPException) as exc:
        map_styles.update_raster_style(
            "vol-1", "ortho", "style-1", map_schemas.RasterStyleUpdate(version=2), _principal()
        )
    assert exc.value.status_code == 409

    ok_style = _style_obj(version=2)
    style_q = _FakeQuery(first=ok_style)
    session_ok = _FakeSession({map_styles.RasterLayerStyle: style_q})
    _patch_style_deps(monkeypatch, session_ok)
    updated = map_styles.update_raster_style(
        "vol-1",
        "ortho",
        "style-1",
        map_schemas.RasterStyleUpdate(name="Renamed", style=_recipe(), is_default=True, version=2),
        _principal(),
    )
    assert updated["name"] == "Renamed"
    assert updated["version"] == 3
    assert len(style_q.updated) == 1

    session_upd_dup = _FakeSession(
        {map_styles.RasterLayerStyle: _FakeQuery(first=_style_obj(version=1))},
        flush_error=IntegrityError("UPDATE", {}, Exception("unique")),
    )
    _patch_style_deps(monkeypatch, session_upd_dup)
    with pytest.raises(HTTPException) as exc:
        map_styles.update_raster_style(
            "vol-1",
            "ortho",
            "style-1",
            map_schemas.RasterStyleUpdate(name="Dup", version=1),
            _principal(),
        )
    assert exc.value.status_code == 409


def test_gcp_point_mutation_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    audits: list[str] = []
    coord_updates: list[tuple[float, float, float]] = []
    monkeypatch.setattr(map_gcp_mutations, "authorized_mission", lambda *_a: SimpleNamespace(id=1))
    monkeypatch.setattr(
        map_gcp_mutations,
        "point_json",
        lambda _s, p: {"version": p.version, "role": p.role},
    )
    monkeypatch.setattr(
        map_gcp_mutations,
        "update_point_coordinates",
        lambda _p, _set, **kw: coord_updates.append((kw["longitude"], kw["latitude"], kw["altitude_m"])),
    )
    monkeypatch.setattr(
        map_gcp_mutations,
        "record_gcp_audit",
        lambda *_a, **kw: audits.append(kw["action"]),
    )

    with pytest.raises(HTTPException) as exc:
        map_gcp_mutations.update_ground_control_point(
            "vol-1",
            "pt-1",
            gcp_schemas.GcpPointUpdate(version=1),
            _principal(),
            _FakeSession({map_gcp_mutations.GcpPoint: _FakeQuery(first=None)}),
        )
    assert exc.value.status_code == 404

    point = SimpleNamespace(
        version=2, gcp_set=SimpleNamespace(id=1), role="adjustment", updated_at=datetime.now(UTC)
    )
    with pytest.raises(HTTPException) as exc:
        map_gcp_mutations.update_ground_control_point(
            "vol-1",
            "pt-1",
            gcp_schemas.GcpPointUpdate(version=1),
            _principal(),
            _FakeSession({map_gcp_mutations.GcpPoint: _FakeQuery(first=point)}),
        )
    assert exc.value.status_code == 409

    session = _FakeSession({map_gcp_mutations.GcpPoint: _FakeQuery(first=point)})
    result = map_gcp_mutations.update_ground_control_point(
        "vol-1",
        "pt-1",
        gcp_schemas.GcpPointUpdate(
            version=2, longitude=1.5, latitude=44.5, altitude_m=120.0, role="checkpoint"
        ),
        _principal(),
        session,
    )
    assert result == {"version": 3, "role": "checkpoint"}
    assert coord_updates == [(1.5, 44.5, 120.0)]
    assert audits == ["point_updated"]


def test_gcp_observation_mutation_validation_and_success(monkeypatch: pytest.MonkeyPatch) -> None:
    audits: list[str] = []
    monkeypatch.setattr(map_gcp_mutations, "authorized_mission", lambda *_a: SimpleNamespace(id=1))
    monkeypatch.setattr(
        map_gcp_mutations,
        "observation_json",
        lambda o: {"version": o.version, "status": o.status, "pixel_x": o.pixel_x, "pixel_y": o.pixel_y},
    )
    monkeypatch.setattr(
        map_gcp_mutations,
        "record_gcp_audit",
        lambda *_a, **kw: audits.append(kw["action"]),
    )

    def _run_with(obs: Any, req: Any) -> Any:
        @contextmanager
        def _fake_get_session() -> Any:
            yield _FakeSession({map_gcp_mutations.GcpObservation: _FakeQuery(first=obs)})

        monkeypatch.setattr(map_gcp_mutations, "get_session", _fake_get_session)
        return map_gcp_mutations.update_ground_control_observation(
            "vol-1", "obs-1", req, _principal()
        )

    with pytest.raises(HTTPException) as exc:
        _run_with(None, gcp_schemas.GcpObservationUpdate(status="skipped", version=1))
    assert exc.value.status_code == 404

    def _make_obs(
        *,
        version: int = 1,
        width: int | None = None,
        height: int | None = None,
        s3_key: str | None = "k.jpg",
    ) -> Any:
        return SimpleNamespace(
            version=version,
            status="candidate",
            pixel_x=None,
            pixel_y=None,
            image_width_px=width,
            image_height_px=height,
            image_s3_key=s3_key,
            updated_by="old",
            updated_at=datetime.now(UTC),
            point=SimpleNamespace(gcp_set=SimpleNamespace(id=1)),
        )

    with pytest.raises(HTTPException) as exc:
        _run_with(_make_obs(version=4), gcp_schemas.GcpObservationUpdate(status="skipped", version=1))
    assert exc.value.status_code == 409

    with pytest.raises(ValidationError):
        gcp_schemas.GcpObservationUpdate(status="marked", version=1)

    with pytest.raises(HTTPException) as exc:
        _run_with(
            _make_obs(),
            gcp_schemas.GcpObservationUpdate.model_construct(
                status="marked", pixel_x=None, pixel_y=None, version=1
            ),
        )
    assert exc.value.status_code == 422

    with pytest.raises(HTTPException) as exc:
        _run_with(
            _make_obs(s3_key=None),
            gcp_schemas.GcpObservationUpdate(status="marked", pixel_x=10, pixel_y=10, version=1),
        )
    assert exc.value.status_code == 422

    def _fail_dims(_key: str) -> tuple[int, int]:
        raise OSError("missing")

    monkeypatch.setattr(map_gcp_mutations, "read_image_dimensions", _fail_dims)
    with pytest.raises(HTTPException) as exc:
        _run_with(
            _make_obs(),
            gcp_schemas.GcpObservationUpdate(status="marked", pixel_x=10, pixel_y=10, version=1),
        )
    assert exc.value.status_code == 422

    monkeypatch.setattr(map_gcp_mutations, "read_image_dimensions", lambda _k: (100, 80))
    with pytest.raises(HTTPException) as exc:
        _run_with(
            _make_obs(),
            gcp_schemas.GcpObservationUpdate(status="marked", pixel_x=500, pixel_y=10, version=1),
        )
    assert exc.value.status_code == 422

    obs = _make_obs()
    updated = _run_with(
        obs,
        gcp_schemas.GcpObservationUpdate(status="marked", pixel_x=40.5, pixel_y=20.25, version=1),
    )
    assert updated == {"version": 2, "status": "marked", "pixel_x": 40.5, "pixel_y": 20.25}
    assert (obs.image_width_px, obs.image_height_px) == (100, 80)
    assert audits == ["observation_updated"]

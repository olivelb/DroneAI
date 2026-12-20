"""Tenant-safe resolution of immutable GSTile viewer artifacts."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any, Protocol, cast

from fastapi import HTTPException, status

from shared import storage
from shared.database import MissionArtifact
from shared.gstile_manifest import GSTILE_MAX_MANIFEST_BYTES, safe_bundle_path, validate_gstile_manifest
from shared.stage_workspace import resolve_workspace_files

MAX_VIEWER_MANIFEST_BYTES = GSTILE_MAX_MANIFEST_BYTES
VIEWER_URL_TTL_SECONDS = 900


class ViewerMission(Protocol):
    id: int
    organization_id: str


class ViewerSession(Protocol):
    def query(self, *entities: Any) -> Any: ...


@dataclass(frozen=True)
class ViewerArtifactTarget:
    artifact_id: str
    organization_id: str
    checksum_sha256: str
    metadata: dict[str, Any]


def _latest_viewer_artifact(
    session: ViewerSession,
    mission: ViewerMission,
    *,
    artifact_id: str | None = None,
) -> MissionArtifact:
    query = session.query(MissionArtifact).filter(
        MissionArtifact.mission_id == mission.id,
        MissionArtifact.kind == "gaussian_viewer_bundle",
    )
    if artifact_id is not None:
        query = query.filter(MissionArtifact.artifact_id == artifact_id)
    artifact = cast(
        MissionArtifact | None,
        query.order_by(MissionArtifact.created_at.desc(), MissionArtifact.id.desc()).first(),
    )
    if artifact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Gaussian viewer is not available",
        )
    return artifact


def resolve_viewer_artifact_target(
    session: ViewerSession,
    mission: ViewerMission,
    *,
    artifact_id: str | None = None,
) -> ViewerArtifactTarget:
    artifact = (
        _latest_viewer_artifact(session, mission)
        if artifact_id is None
        else _latest_viewer_artifact(session, mission, artifact_id=artifact_id)
    )
    metadata = dict(cast(dict[str, Any], artifact.artifact_metadata or {}))
    manifest_key = metadata.get("manifest_key")
    if not isinstance(manifest_key, str) or not manifest_key:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Gaussian viewer artifact has no workspace manifest",
        )
    return ViewerArtifactTarget(
        artifact_id=cast(str, artifact.artifact_id),
        organization_id=mission.organization_id,
        checksum_sha256=cast(str, artifact.checksum_sha256),
        metadata=metadata,
    )


def _recommended_view(metadata: dict[str, Any]) -> dict[str, Any] | None:
    raw = metadata.get("recommended_view")
    if raw is None:
        return None
    if not isinstance(raw, dict) or raw.get("kind") != "facade":
        raise ValueError("Gaussian viewer recommended view is invalid")

    def vector(name: str) -> list[float]:
        value = raw.get(name)
        if (
            not isinstance(value, list)
            or len(value) != 3
            or any(
                isinstance(entry, bool)
                or not isinstance(entry, (int, float))
                or not math.isfinite(float(entry))
                for entry in value
            )
        ):
            raise ValueError(f"Gaussian viewer recommended {name} is invalid")
        return [float(entry) for entry in value]

    right = vector("right")
    up = vector("up")
    outward = vector("outward")

    def dot(left: list[float], right_vector: list[float]) -> float:
        return sum(left[index] * right_vector[index] for index in range(3))

    cross = [
        right[1] * up[2] - right[2] * up[1],
        right[2] * up[0] - right[0] * up[2],
        right[0] * up[1] - right[1] * up[0],
    ]
    tolerance = 1e-3
    if (
        any(
            abs(dot(vector_value, vector_value) - 1.0) > tolerance
            for vector_value in (right, up, outward)
        )
        or abs(dot(right, up)) > tolerance
        or abs(dot(right, outward)) > tolerance
        or abs(dot(up, outward)) > tolerance
        or dot(cross, outward) < 1.0 - tolerance
    ):
        raise ValueError("Gaussian viewer recommended view is not orthonormal")
    return {
        "kind": "facade",
        "right": right,
        "up": up,
        "outward": outward,
    }


def build_gaussian_viewer_descriptor(
    target: ViewerArtifactTarget,
    *,
    expires_seconds: int = VIEWER_URL_TTL_SECONDS,
    accept_zstd: bool = False,
) -> dict[str, Any]:
    """Validate manifest and sign pack URLs outside the database session."""

    if not 60 <= expires_seconds <= 3600:
        raise ValueError("Viewer URL lifetime must be between 60 and 3600 seconds")
    metadata = target.metadata
    manifest_key = cast(str, metadata["manifest_key"])
    manifest_file = metadata.get("viewer_manifest_file", "manifest.json")
    signing_started_at = datetime.now(UTC)
    try:
        manifest_relative = safe_bundle_path(
            manifest_file,
            "viewer_manifest_file",
        )
        files = resolve_workspace_files(
            manifest_key,
            target.checksum_sha256,
            expected_organization_id=target.organization_id,
        )
        manifest_entry = files.get(manifest_relative)
        if manifest_entry is None:
            raise ValueError("Viewer workspace does not publish its manifest")
        manifest_bytes = storage.get_object_bytes(
            manifest_entry.blob.key,
            max_bytes=MAX_VIEWER_MANIFEST_BYTES,
        )
        if (
            len(manifest_bytes) != manifest_entry.blob.size_bytes
            or hashlib.sha256(manifest_bytes).hexdigest()
            != manifest_entry.blob.checksum_sha256
        ):
            raise ValueError("GSTile manifest integrity differs from workspace manifest")
        payload = json.loads(manifest_bytes)
        if not isinstance(payload, dict):
            raise ValueError("GSTile manifest must be a JSON object")
        validate_gstile_manifest(payload)
        if payload.get("bundleId") != metadata.get("bundle_id"):
            raise ValueError("GSTile bundle identity differs from artifact metadata")
        if payload.get("source", {}).get("sha256") != metadata.get("source_filtered_sha256"):
            raise ValueError("GSTile source identity differs from artifact metadata")
        recommended_view = _recommended_view(metadata)
        base = PurePosixPath(manifest_relative).parent
        signed_packs: list[dict[str, Any]] = []
        for pack in cast(list[dict[str, Any]], payload["packs"]):
            signed_pack: dict[str, Any] = {
                "id": pack["id"], "byteLength": pack["byteLength"], "sha256": pack["sha256"],
            }
            if pack.get("storage") != "streams":
                relative = (base / safe_bundle_path(pack["path"], "pack.path")).as_posix()
                entry = files.get(relative)
                if entry is None:
                    raise ValueError(f"Viewer workspace does not publish {relative}")
                if entry.blob.size_bytes != pack["byteLength"] or entry.blob.checksum_sha256 != pack["sha256"]:
                    raise ValueError(f"GSTile pack integrity differs for {pack['id']}")
                signed_pack["url"] = storage.get_presigned_url(entry.blob.key, expires=expires_seconds)
            if streams := pack.get("streams"):
                signed_streams: dict[str, Any] = {"version": 1}
                for kind in ("base", "sh"):
                    stream = streams[kind]
                    stream_relative = (base / safe_bundle_path(stream["path"], "streams." + kind)).as_posix()
                    stream_entry = files.get(stream_relative)
                    if (stream_entry is None or stream_entry.blob.size_bytes != stream["byteLength"]
                        or stream_entry.blob.checksum_sha256 != stream["sha256"]):
                        raise ValueError(f"GSTile attribute stream integrity differs for {pack['id']}/{kind}")
                    signed_streams[kind] = {
                        "url": storage.get_presigned_url(stream_entry.blob.key, expires=expires_seconds),
                        "byteLength": stream["byteLength"], "sha256": stream["sha256"],
                    }
                signed_pack["streams"] = signed_streams
            zstd = pack.get("encodings", {}).get("zstd")
            if zstd is not None:
                encoded_relative = (
                    base / safe_bundle_path(zstd["path"], "pack.encodings.zstd.path")
                ).as_posix()
                encoded_entry = files.get(encoded_relative)
                if encoded_entry is None:
                    raise ValueError(
                        f"Viewer workspace does not publish {encoded_relative}"
                    )
                if (
                    encoded_entry.blob.size_bytes != zstd["byteLength"]
                    or encoded_entry.blob.checksum_sha256 != zstd["sha256"]
                ):
                    raise ValueError(
                        f"GSTile zstd integrity differs for {pack['id']}"
                    )
                if accept_zstd:
                    signed_pack["encodings"] = {
                        "zstd": {
                            "url": storage.get_presigned_url(
                                encoded_entry.blob.key,
                                expires=expires_seconds,
                                response_content_encoding="zstd",
                            ),
                            "byteLength": zstd["byteLength"],
                            "sha256": zstd["sha256"],
                        }
                    }
            signed_packs.append(signed_pack)
    except HTTPException:
        raise
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Unable to resolve Gaussian viewer artifact: {error}",
        ) from error

    descriptor = {
        "schema": "droneai-gaussian-viewer-descriptor",
        "version": 1,
        "artifactId": target.artifact_id,
        "bundleId": payload["bundleId"],
        "expiresAt": (signing_started_at + timedelta(seconds=expires_seconds)).isoformat(),
        "manifest": payload,
        "packs": signed_packs,
    }
    if recommended_view is not None:
        descriptor["recommendedView"] = recommended_view
    return descriptor


def gaussian_viewer_descriptor(
    session: ViewerSession,
    mission: ViewerMission,
    *,
    expires_seconds: int = VIEWER_URL_TTL_SECONDS,
    accept_zstd: bool = False,
    artifact_id: str | None = None,
) -> dict[str, Any]:
    """Return a validated manifest plus browser-reachable pack URLs."""

    if not 60 <= expires_seconds <= 3600:
        raise ValueError("Viewer URL lifetime must be between 60 and 3600 seconds")
    target = resolve_viewer_artifact_target(session, mission, artifact_id=artifact_id)
    return build_gaussian_viewer_descriptor(
        target,
        expires_seconds=expires_seconds,
        accept_zstd=accept_zstd,
    )

"""Reusable one-shot execution boundary for bounded stage containers."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import text

from shared.database import (
    Mission,
    MissionArtifact,
    MissionArtifactParent,
    MissionStageRun,
    get_session,
)
from shared.analysis_stages import (
    current_analysis_attempt, linked_analysis, publish_analysis_features, sync_analysis_stage,
)
from shared.organization_saas import reserve_stage_output_storage
from shared.stage_artifacts import mark_stage_run_succeeded, release_ready_stage_runs
from shared.stage_contracts import STAGE_ARTIFACT_KINDS, StageId
from shared.tenancy import MissionObjectNamespace


class StageExecutionCancelled(RuntimeError):
    """Raised cooperatively after mission cancellation is persisted."""


class StageQualityGateRejected(RuntimeError):
    """Fail a stage while preserving its quality evidence for operators."""

    def __init__(
        self,
        message: str,
        *,
        quality_metrics: dict[str, Any],
        evidence: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.quality_metrics = quality_metrics
        self.evidence = evidence or {}


@dataclass(frozen=True)
class StageArtifactInput:
    artifact_id: str
    kind: str
    uri: str
    checksum_sha256: str
    size_bytes: int | None
    metadata: dict[str, Any]


LOCAL_WORKSPACE_REUSE_RUN_ID_PARAMETER = "local_workspace_reuse_run_id"
EXECUTION_TOKEN_KEY = "execution_token"
EXECUTION_GENERATION_KEY = "execution_generation"
EXECUTION_LEASE_UNTIL_KEY = "execution_lease_until"


def _execution_lease_seconds(heartbeat_interval: float) -> float:
    raw = os.getenv("DRONEAI_STAGE_EXECUTION_LEASE_SECONDS", "").strip()
    if not raw:
        return max(90.0, heartbeat_interval * 6.0)
    value = float(raw)
    if value <= 0:
        raise ValueError("DRONEAI_STAGE_EXECUTION_LEASE_SECONDS must be positive")
    return value


def _lease_is_active(provenance: dict[str, Any], now: datetime) -> bool:
    raw_until = provenance.get(EXECUTION_LEASE_UNTIL_KEY)
    if not isinstance(raw_until, str) or not raw_until.strip():
        return False
    try:
        lease_until = datetime.fromisoformat(raw_until)
    except ValueError:
        return False
    if lease_until.tzinfo is None:
        lease_until = lease_until.replace(tzinfo=UTC)
    return lease_until > now


def _claim_execution_lease(
    record: Any,
    *,
    now: datetime,
    shared_subtask: bool,
    lease_seconds: float | None,
) -> tuple[str | None, int, bool]:
    if shared_subtask:
        return None, 0, True
    provenance = dict(cast(dict[str, Any], record.provenance or {}))
    existing_token = provenance.get(EXECUTION_TOKEN_KEY)
    existing_generation = int(provenance.get(EXECUTION_GENERATION_KEY) or 0)
    if (
        record.status == "queued"
        or not isinstance(existing_token, str)
        or not existing_token
        or not _lease_is_active(provenance, now)
    ):
        token = uuid4().hex
        generation = existing_generation + 1
        effective_lease = (
            lease_seconds if lease_seconds is not None else _execution_lease_seconds(15.0)
        )
        provenance[EXECUTION_TOKEN_KEY] = token
        provenance[EXECUTION_GENERATION_KEY] = generation
        provenance[EXECUTION_LEASE_UNTIL_KEY] = (
            now + timedelta(seconds=effective_lease)
        ).isoformat()
        record.provenance = provenance
        return token, generation, True
    return f"duplicate-{uuid4().hex}", existing_generation, False


def _is_fenced_out(provenance: dict[str, Any] | None, execution_token: str | None) -> bool:
    if execution_token is None:
        return False
    active_token = (provenance or {}).get(EXECUTION_TOKEN_KEY)
    return bool(isinstance(active_token, str) and active_token and active_token != execution_token)


@dataclass(frozen=True)
class LocalWorkspaceReuseAuthorization:
    """Durable same-mission authorization for one failed-stage workspace."""

    source_run_id: str
    source_attempt: int
    mission_id: int
    organization_id: str
    vol_id: str
    workspace_prefix: str
    upstream_artifact_ids: tuple[str, ...]


@dataclass(frozen=True)
class StageExecutionContext:
    run_id: str
    mission_id: int
    organization_id: str
    vol_id: str
    workspace_prefix: str
    owner_subject: str
    stage: StageId
    attempt: int
    mission_attempt: int
    parameters: dict[str, Any]
    mission_parameters: dict[str, Any]
    inputs: tuple[StageArtifactInput, ...]
    run_provenance: dict[str, Any] = field(default_factory=dict)
    analysis: dict[str, Any] | None = None
    local_workspace_reuse_authorization: (
        LocalWorkspaceReuseAuthorization | None
    ) = None
    execution_token: str | None = None
    execution_generation: int = 0
    authoritative_claim: bool = True

    @property
    def object_namespace(self) -> MissionObjectNamespace:
        return MissionObjectNamespace.from_binding(
            self.organization_id,
            self.vol_id,
            self.workspace_prefix,
        )


@dataclass(frozen=True)
class StageExecutionResult:
    kind: str
    uri: str
    checksum_sha256: str
    size_bytes: int
    metadata: dict[str, Any] = field(default_factory=dict)
    quality_metrics: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)
    analysis_features: tuple[dict[str, Any], ...] | None = None

    def __post_init__(self) -> None:
        if not self.kind or not self.uri:
            raise ValueError("A stage result requires kind and URI")
        if len(self.checksum_sha256) != 64 or any(
            character not in "0123456789abcdef"
            for character in self.checksum_sha256
        ):
            raise ValueError("A stage result requires a lower-case SHA-256")
        if self.size_bytes < 0:
            raise ValueError("A stage result size cannot be negative")


class StageHandler(Protocol):
    def __call__(
        self,
        context: StageExecutionContext,
        control: StageExecutionControl,
    ) -> StageExecutionResult: ...


class StageSubtaskHandler(Protocol):
    def __call__(
        self,
        context: StageExecutionContext,
        control: StageExecutionControl,
    ) -> None: ...


_STAGE_RLS_TABLES = (
    "missions",
    "mission_stage_runs",
    "mission_artifacts",
    "mission_artifact_parents",
    "detection_shard_receipts",
    "ai_analysis_runs",
    "map_features",
)


def _require_stage_rls(session: Any) -> None:
    if os.getenv("DRONEAI_STAGE_RLS_REQUIRED", "").strip().lower() != "true":
        return
    if session.get_bind().dialect.name != "postgresql":
        raise RuntimeError("Stage row-level security requires PostgreSQL")
    active = session.execute(
        text(
            "SELECT bool_and(row_security_active(table_name::regclass)) "
            "FROM unnest(CAST(:tables AS text[])) AS table_name"
        ),
        {"tables": list(_STAGE_RLS_TABLES)},
    ).scalar_one()
    if active is not True:
        raise RuntimeError(
            "Stage database role must be non-owner, NOBYPASSRLS, and "
            "covered by tenant row-level security"
        )


def _reuse_recipe(parameters: object) -> dict[str, Any]:
    if not isinstance(parameters, dict):
        raise ValueError("Stage parameters must be an object")
    recipe = dict(parameters)
    recipe.pop(LOCAL_WORKSPACE_REUSE_RUN_ID_PARAMETER, None)
    return recipe


def _authorize_local_workspace_reuse(
    session: Any,
    mission: Mission,
    run: MissionStageRun,
    namespace: MissionObjectNamespace,
) -> LocalWorkspaceReuseAuthorization | None:
    """Authorize reuse only from an equivalent failed attempt of this mission."""

    parameters = _reuse_recipe(run.parameters or {})
    raw_source_run_id = cast(dict[str, Any], run.parameters or {}).get(
        LOCAL_WORKSPACE_REUSE_RUN_ID_PARAMETER
    )
    if raw_source_run_id is None:
        return None
    if not isinstance(raw_source_run_id, str) or not raw_source_run_id:
        raise ValueError("local_workspace_reuse_run_id must be a non-empty string")
    if run.stage != "gaussian_training":
        raise ValueError("Local workspace reuse is restricted to Gaussian training")
    source = (
        session.query(MissionStageRun)
        .filter(MissionStageRun.run_id == raw_source_run_id)
        .one_or_none()
    )
    same_lineage = (
        source is not None
        and source.id != run.id
        and source.mission_id == mission.id
        and source.stage == run.stage
        and source.status == "failed"
        and source.executor == "kubernetes-job"
        and int(source.attempt) < int(run.attempt)
        and tuple(source.upstream_artifact_ids or ())
        == tuple(run.upstream_artifact_ids or ())
        and _reuse_recipe(source.parameters or {}) == parameters
    )
    if not same_lineage:
        raise ValueError(
            "Local workspace reuse requires an equivalent failed Kubernetes "
            "attempt from the same mission, stage, recipe, and upstream artifacts"
        )
    return LocalWorkspaceReuseAuthorization(
        source_run_id=raw_source_run_id,
        source_attempt=cast(int, source.attempt),
        mission_id=cast(int, mission.id),
        organization_id=cast(str, mission.organization_id),
        vol_id=cast(str, mission.vol_id),
        workspace_prefix=namespace.root,
        upstream_artifact_ids=tuple(source.upstream_artifact_ids or []),
    )


def load_stage_execution_context(
    run_id: str,
    expected_stage: StageId,
    *,
    expected_organization_id: str | None = None,
    expected_mission_id: int | None = None,
    expected_vol_id: str | None = None,
    expected_workspace_prefix: str | None = None,
    expected_owner_subject: str | None = None,
    shared_subtask: bool = False,
    lease_seconds: float | None = None,
) -> StageExecutionContext:
    """Claim or rejoin one durable Kubernetes stage execution."""

    with get_session(organization_id=expected_organization_id) as session:
        _require_stage_rls(session)
        run = session.query(MissionStageRun).filter(
            MissionStageRun.run_id == run_id
        ).with_for_update().one()
        mission = session.query(Mission).filter(Mission.id == run.mission_id).one()
        durable_binding = {
            "organization_id": cast(str, mission.organization_id),
            "mission_id": cast(int, mission.id),
            "vol_id": cast(str, mission.vol_id),
            "workspace_prefix": cast(str | None, mission.workspace_prefix),
            "owner_subject": cast(str, mission.owner_subject),
        }
        expected_binding = {
            "organization_id": expected_organization_id,
            "mission_id": expected_mission_id,
            "vol_id": expected_vol_id,
            "workspace_prefix": expected_workspace_prefix,
            "owner_subject": expected_owner_subject,
        }
        namespace = MissionObjectNamespace.from_binding(
            cast(str, durable_binding["organization_id"]),
            cast(str, durable_binding["vol_id"]),
            cast(str | None, durable_binding["workspace_prefix"]),
        )
        mismatches = [
            name
            for name, expected in expected_binding.items()
            if expected is not None and durable_binding[name] != expected
        ]
        if mismatches:
            raise ValueError(
                "Stage Job binding does not match durable mission fields: "
                + ", ".join(mismatches)
            )
        if run.stage != expected_stage:
            raise ValueError(
                f"Stage Job expected {expected_stage}, durable run is {run.stage}"
            )
        if run.executor != "kubernetes-job":
            raise ValueError("Stage run is not reserved for the Kubernetes Job executor")
        if run.status not in {"queued", "running"}:
            raise ValueError(f"Stage run is not executable from status {run.status}")
        if mission.status in {"cancelled", "deleting", "deletion_failed"}:
            raise StageExecutionCancelled(f"Mission {mission.vol_id} is cancelled")
        analysis = linked_analysis(session, run)
        if analysis is not None and (
            not current_analysis_attempt(analysis, run) or analysis.status == "cancelled"
        ):
            raise StageExecutionCancelled("Analysis attempt is no longer active")
        artifacts = session.query(MissionArtifact).filter(
            MissionArtifact.mission_id == mission.id,
            MissionArtifact.artifact_id.in_(run.upstream_artifact_ids or []),
        ).all()
        artifact_by_id = {
            cast(str, artifact.artifact_id): artifact for artifact in artifacts
        }
        input_ids = cast(list[str], run.upstream_artifact_ids or [])
        if set(artifact_by_id) != set(input_ids):
            raise ValueError("One or more durable upstream artifacts are missing")
        local_workspace_reuse_authorization = _authorize_local_workspace_reuse(
            session, mission, run, namespace
        )
        now = datetime.now(UTC)
        record = cast(Any, run)
        execution_token, execution_generation, authoritative_claim = _claim_execution_lease(
            record,
            now=now,
            shared_subtask=shared_subtask,
            lease_seconds=lease_seconds,
        )
        record.status = "running"
        record.started_at = run.started_at or now
        record.heartbeat_at = now
        record.current_step = "EXECUTING"
        record.dispatch_error = None
        sync_analysis_stage(session, run)
        return StageExecutionContext(
            run_id=cast(str, run.run_id),
            mission_id=cast(int, mission.id),
            organization_id=cast(str, mission.organization_id),
            vol_id=cast(str, mission.vol_id),
            workspace_prefix=namespace.root,
            owner_subject=cast(str, mission.owner_subject),
            stage=cast(StageId, run.stage),
            attempt=cast(int, run.attempt),
            mission_attempt=cast(int, mission.retry_count or 0),
            parameters=cast(dict[str, Any], run.parameters or {}),
            mission_parameters=cast(dict[str, Any], mission.params or {}),
            run_provenance=cast(dict[str, Any], run.provenance or {}),
            analysis=({
                "run_id": analysis.run_id, "name": analysis.name,
                "description": analysis.description or "", "color": analysis.color,
                "tags": analysis.tags or [], "persist_results": analysis.persist_results,
            } if analysis is not None else None),
            local_workspace_reuse_authorization=(
                local_workspace_reuse_authorization
            ),
            execution_token=execution_token,
            execution_generation=execution_generation,
            authoritative_claim=authoritative_claim,
            inputs=tuple(
                StageArtifactInput(
                    artifact_id=artifact_id,
                    kind=cast(str, artifact_by_id[artifact_id].kind),
                    uri=cast(str, artifact_by_id[artifact_id].uri),
                    checksum_sha256=cast(
                        str,
                        artifact_by_id[artifact_id].checksum_sha256,
                    ),
                    size_bytes=cast(
                        int | None,
                        artifact_by_id[artifact_id].size_bytes,
                    ),
                    metadata=cast(
                        dict[str, Any],
                        artifact_by_id[artifact_id].artifact_metadata or {},
                    ),
                )
                for artifact_id in input_ids
            ),
        )


class StageExecutionControl:
    """Background heartbeat and cooperative cancellation signal."""

    def __init__(
        self,
        run_id: str,
        organization_id: str | None,
        interval_seconds: float = 15.0,
        *,
        execution_token: str | None = None,
        lease_seconds: float | None = None,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("Heartbeat interval must be positive")
        self.run_id = run_id
        self.organization_id = organization_id
        self.interval_seconds = interval_seconds
        self.execution_token = execution_token
        self.lease_seconds = lease_seconds
        self._stop_event = threading.Event()
        self._cancelled = threading.Event()
        self._thread: threading.Thread | None = None
        self._failure: Exception | None = None
        self._failure_lock = threading.Lock()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def heartbeat(self) -> bool:
        with get_session(organization_id=self.organization_id) as session:
            run = session.query(MissionStageRun).filter(
                MissionStageRun.run_id == self.run_id
            ).with_for_update().one()
            if run.status in {"succeeded", "failed"}:
                return False
            mission = session.query(Mission).filter(Mission.id == run.mission_id).one()
            if mission.status in {"cancelled", "deleting", "deletion_failed"} or run.status == "cancelled":
                self._cancelled.set()
                record = cast(Any, run)
                record.status = "cancelled"
                record.completed_at = datetime.now(UTC)
                sync_analysis_stage(session, run)
                return False
            now = datetime.now(UTC)
            provenance = dict(cast(dict[str, Any], run.provenance or {}))
            if _is_fenced_out(provenance, self.execution_token):
                return False
            record = cast(Any, run)
            if self.execution_token is not None:
                effective_lease = (
                    self.lease_seconds
                    if self.lease_seconds is not None
                    else _execution_lease_seconds(self.interval_seconds)
                )
                provenance[EXECUTION_LEASE_UNTIL_KEY] = (
                    now + timedelta(seconds=effective_lease)
                ).isoformat()
                record.provenance = provenance
            record.heartbeat_at = now
            sync_analysis_stage(session, run)
            return True

    def report_progress(self, completed: int, total: int) -> None:
        if not 0 <= completed <= total or total < 1:
            raise ValueError("Invalid stage progress counters")
        with get_session(organization_id=self.organization_id) as session:
            run = session.query(MissionStageRun).filter(
                MissionStageRun.run_id == self.run_id,
            ).with_for_update().one()
            if run.status != "running":
                raise StageExecutionCancelled("Stage stopped before progress update")
            provenance = dict(cast(dict[str, Any], run.provenance or {}))
            if _is_fenced_out(provenance, self.execution_token):
                raise StageExecutionCancelled(
                    "Stage execution attempt is no longer authoritative"
                )
            now = datetime.now(UTC)
            record = cast(Any, run)
            if self.execution_token is not None:
                effective_lease = (
                    self.lease_seconds
                    if self.lease_seconds is not None
                    else _execution_lease_seconds(self.interval_seconds)
                )
                provenance[EXECUTION_LEASE_UNTIL_KEY] = (
                    now + timedelta(seconds=effective_lease)
                ).isoformat()
                record.provenance = provenance
            run.progress = min(99, round(100 * completed / total))
            run.quality_metrics = {
                **(run.quality_metrics or {}), "tile_count": total, "tiles_completed": completed,
            }
            run.heartbeat_at = now
            sync_analysis_stage(session, run)

    def raise_if_cancelled(self) -> None:
        with self._failure_lock:
            failure = self._failure
        if failure is not None:
            raise RuntimeError("Stage heartbeat failed") from failure
        if self.cancelled or not self.heartbeat():
            raise StageExecutionCancelled(f"Stage run {self.run_id} was cancelled")

    def _run(self) -> None:
        while not self._stop_event.wait(self.interval_seconds):
            try:
                if not self.heartbeat():
                    return
            except Exception as error:
                with self._failure_lock:
                    self._failure = error
                return

    def __enter__(self) -> StageExecutionControl:
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name=f"heartbeat-{self.run_id[:12]}",
        )
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=min(2.0, self.interval_seconds))


def _artifact_id(context: StageExecutionContext, result: StageExecutionResult) -> str:
    return str(
        uuid5(
            NAMESPACE_URL,
            f"droneai:{context.run_id}:{result.kind}:{result.checksum_sha256}",
        )
    )


def _assert_existing_artifact_matches(
    existing: MissionArtifact,
    *,
    mission_id: int,
    stage_run_id: int,
    context: StageExecutionContext,
    result: StageExecutionResult,
) -> None:
    parent_ids = {
        cast(str, edge.parent.artifact_id)
        for edge in existing.parent_edges
    }
    if (
        existing.mission_id != mission_id
        or existing.stage_run_id != stage_run_id
        or existing.kind != result.kind
        or existing.uri != result.uri
        or existing.checksum_sha256 != result.checksum_sha256
        or existing.size_bytes != result.size_bytes
        or cast(dict[str, Any], existing.artifact_metadata or {})
        != result.metadata
        or parent_ids != {item.artifact_id for item in context.inputs}
    ):
        raise ValueError("Deterministic artifact identity has conflicting data")


def _publish_result(
    context: StageExecutionContext,
    result: StageExecutionResult,
) -> str:
    expected_kind = STAGE_ARTIFACT_KINDS[context.stage]
    if result.kind != expected_kind:
        raise ValueError(
            f"Stage {context.stage} must publish artifact kind {expected_kind}, "
            f"not {result.kind}"
        )
    artifact_id = _artifact_id(context, result)
    with get_session(organization_id=context.organization_id) as session:
        # Same lock order as retention: mission first, then its stage run.
        mission = session.query(Mission).filter(Mission.id == context.mission_id).with_for_update().one()
        run = session.query(MissionStageRun).filter(
            MissionStageRun.run_id == context.run_id,
            MissionStageRun.mission_id == mission.id,
        ).with_for_update().one()
        if run.status == "succeeded":
            existing_succeeded = session.query(MissionArtifact).filter(
                MissionArtifact.artifact_id == artifact_id
            ).first()
            if existing_succeeded is None:
                raise ValueError(
                    "Stage result cannot publish conflicting artifact after status succeeded"
                )
            _assert_existing_artifact_matches(
                existing_succeeded,
                mission_id=cast(int, mission.id),
                stage_run_id=cast(int, run.id),
                context=context,
                result=result,
            )
            return artifact_id
        if mission.status in {"cancelled", "deleting", "deletion_failed"} or run.status == "cancelled":
            raise StageExecutionCancelled(f"Mission {context.vol_id} was cancelled")
        if run.status != "running":
            raise ValueError(f"Stage result cannot publish from status {run.status}")
        if _is_fenced_out(cast(dict[str, Any], run.provenance or {}), context.execution_token):
            raise ValueError("Stage execution attempt is no longer authoritative")
        existing = session.query(MissionArtifact).filter(
            MissionArtifact.artifact_id == artifact_id
        ).first()
        if existing is None:
            reserve_stage_output_storage(
                session,
                organization_id=context.organization_id,
                stage_run_id=context.run_id,
                artifact_id=artifact_id,
                output_bytes=result.size_bytes,
                actor_subject="system:stage-executor",
            )
            artifact = MissionArtifact(
                artifact_id=artifact_id,
                mission_id=mission.id,
                stage_run_id=run.id,
                kind=result.kind,
                uri=result.uri,
                checksum_sha256=result.checksum_sha256,
                size_bytes=result.size_bytes,
                artifact_metadata=result.metadata,
            )
            session.add(artifact)
            session.flush()
            parents = session.query(MissionArtifact).filter(
                MissionArtifact.mission_id == mission.id,
                MissionArtifact.artifact_id.in_(
                    [item.artifact_id for item in context.inputs]
                ),
            ).all()
            for parent in parents:
                session.add(
                    MissionArtifactParent(
                        artifact_id=artifact.id,
                        parent_artifact_id=parent.id,
                    )
                )
        else:
            _assert_existing_artifact_matches(
                existing,
                mission_id=cast(int, mission.id),
                stage_run_id=cast(int, run.id),
                context=context,
                result=result,
            )
        record = cast(Any, run)
        record.quality_metrics = result.quality_metrics
        record.provenance = {
            **cast(dict[str, Any], run.provenance or {}),
            **result.provenance,
        }
        publish_analysis_features(session, run, result.metadata, result.analysis_features)
        mark_stage_run_succeeded(run)
        sync_analysis_stage(session, run)
        if run.analysis_run_id is None:
            release_ready_stage_runs(session, mission)
    return artifact_id


def _mark_terminal(
    run_id: str,
    organization_id: str | None,
    status: str,
    message: str | None,
    *,
    quality_metrics: dict[str, Any] | None = None,
    rejection_evidence: dict[str, Any] | None = None,
    execution_token: str | None = None,
) -> str:
    with get_session(organization_id=organization_id) as session:
        run = session.query(MissionStageRun).filter(
            MissionStageRun.run_id == run_id
        ).with_for_update().one()
        if run.status == "succeeded":
            return "succeeded"
        if _is_fenced_out(cast(dict[str, Any], run.provenance or {}), execution_token):
            return str(run.status)
        mission = session.query(Mission).filter(Mission.id == run.mission_id).one()
        effective_status = (
            "cancelled"
            if status == "failed"
            and (mission.status in {"cancelled", "deleting", "deletion_failed"} or run.status == "cancelled")
            else status
        )
        record = cast(Any, run)
        record.status = effective_status
        record.current_step = effective_status.upper()
        record.error_message = None if effective_status == "cancelled" else message
        if quality_metrics is not None:
            record.quality_metrics = quality_metrics
        if rejection_evidence:
            record.provenance = {
                **cast(dict[str, Any], run.provenance or {}),
                "quality_gate_rejection": rejection_evidence,
            }
        record.heartbeat_at = datetime.now(UTC)
        record.completed_at = run.completed_at or record.heartbeat_at
        sync_analysis_stage(session, run)
        return effective_status


def _prepare_execution(
    expected_stage: StageId,
    run_id: str | None,
    heartbeat_interval_seconds: float | None,
    *,
    shared_subtask: bool = False,
) -> tuple[str, StageExecutionContext, float]:
    durable_run_id = run_id or os.getenv("DRONEAI_STAGE_RUN_ID", "").strip()
    if not durable_run_id:
        raise ValueError("DRONEAI_STAGE_RUN_ID is required")
    organization_id = os.getenv("DRONEAI_ORGANIZATION_ID", "").strip() or None
    raw_mission_id = os.getenv("DRONEAI_MISSION_ID", "").strip()
    if raw_mission_id:
        if not raw_mission_id.isdigit() or int(raw_mission_id) < 1:
            raise ValueError("DRONEAI_MISSION_ID must be a positive integer")
        mission_id = int(raw_mission_id)
    else:
        mission_id = None
    interval = heartbeat_interval_seconds
    if interval is None:
        interval = float(os.getenv("DRONEAI_STAGE_HEARTBEAT_SECONDS", "15"))
    context = load_stage_execution_context(
        durable_run_id,
        expected_stage,
        expected_organization_id=organization_id,
        expected_mission_id=mission_id,
        expected_vol_id=os.getenv("DRONEAI_VOL_ID", "").strip() or None,
        expected_workspace_prefix=(
            os.getenv("DRONEAI_WORKSPACE_PREFIX", "").strip() or None
        ),
        expected_owner_subject=(
            os.getenv("DRONEAI_OWNER_SUBJECT", "").strip() or None
        ),
        shared_subtask=shared_subtask,
        lease_seconds=_execution_lease_seconds(interval),
    )
    return durable_run_id, context, interval


def _record_execution_failure(
    durable_run_id: str,
    organization_id: str | None,
    error: Exception,
    *,
    execution_token: str | None = None,
) -> None:
    """Persist the shared terminal failure policy for every stage executor."""

    rejection = error if isinstance(error, StageQualityGateRejected) else None
    terminal_status = _mark_terminal(
        durable_run_id,
        organization_id,
        "failed",
        str(error)[:4000],
        quality_metrics=(
            rejection.quality_metrics if rejection is not None else None
        ),
        rejection_evidence=(
            rejection.evidence if rejection is not None else None
        ),
        execution_token=execution_token,
    )
    if terminal_status == "cancelled":
        raise StageExecutionCancelled(
            f"Stage run {durable_run_id} was cancelled"
        ) from error


def execute_one_shot_stage(
    expected_stage: StageId,
    handler: StageHandler,
    *,
    run_id: str | None = None,
    heartbeat_interval_seconds: float | None = None,
) -> str:
    durable_run_id, context, interval = _prepare_execution(
        expected_stage,
        run_id,
        heartbeat_interval_seconds,
    )
    if not context.authoritative_claim:
        raise StageExecutionCancelled(
            f"Stage run {durable_run_id} is already claimed by another active attempt"
        )
    try:
        with StageExecutionControl(
            durable_run_id,
            context.organization_id,
            interval,
            execution_token=context.execution_token,
            lease_seconds=_execution_lease_seconds(interval),
        ) as control:
            result = handler(context, control)
            control.raise_if_cancelled()
        return _publish_result(context, result)
    except StageExecutionCancelled:
        _mark_terminal(
            durable_run_id,
            context.organization_id,
            "cancelled",
            None,
            execution_token=context.execution_token,
        )
        raise
    except Exception as error:
        _record_execution_failure(
            durable_run_id,
            context.organization_id,
            error,
            execution_token=context.execution_token,
        )
        raise


def execute_stage_subtask(
    expected_stage: StageId,
    handler: StageSubtaskHandler,
    *,
    run_id: str | None = None,
    heartbeat_interval_seconds: float | None = None,
) -> None:
    """Execute one bounded child task without authority to publish an artifact."""

    durable_run_id, context, interval = _prepare_execution(
        expected_stage,
        run_id,
        heartbeat_interval_seconds,
        shared_subtask=True,
    )
    try:
        with StageExecutionControl(
            durable_run_id,
            context.organization_id,
            interval,
        ) as control:
            handler(context, control)
            control.raise_if_cancelled()
    except StageExecutionCancelled:
        _mark_terminal(
            durable_run_id,
            context.organization_id,
            "cancelled",
            None,
        )
        raise
    except Exception as error:
        _record_execution_failure(
            durable_run_id,
            context.organization_id,
            error,
        )
        raise

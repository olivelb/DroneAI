
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from shared.database import (
    Dataset,
    DatasetUploadSession,
    Mission,
    MissionArtifact,
    MissionArtifactParent,
    MissionStageRun,
    Organization,
    OrganizationSaasPolicy,
    OrganizationUsageEvent,
)
from shared.organization_saas import StorageQuotaExceeded
from shared import stage_execution
from shared.stage_execution import (
    StageExecutionCancelled,
    StageQualityGateRejected,
    StageExecutionResult,
    execute_one_shot_stage,
    execute_stage_subtask,
)


@pytest.fixture
def execution_sessions(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Organization.__table__.create(engine)
    OrganizationSaasPolicy.__table__.create(engine)
    OrganizationUsageEvent.__table__.create(engine)
    DatasetUploadSession.__table__.create(engine)
    Dataset.__table__.create(engine)
    Mission.__table__.create(engine)
    MissionStageRun.__table__.create(engine)
    MissionArtifact.__table__.create(engine)
    MissionArtifactParent.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def scope(**_context):
        session = factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    monkeypatch.setattr(stage_execution, "get_session", scope)
    return scope


def _mission_with_reconstruction(scope, run_id="a" * 32):
    with scope() as session:
        mission = Mission(
            vol_id=f"mission-{run_id[0]}",
            owner_subject="operator-a",
            workspace_prefix=f"missions/mission-{run_id[0]}",
            status="pending",
            params={"quality_profile": "normal-v3"},
        )
        session.add(mission)
        session.flush()
        reconstruction = MissionStageRun(
            run_id=run_id,
            mission_id=mission.id,
            stage="reconstruction",
            attempt=0,
            status="queued",
            executor="kubernetes-job",
            resource_class="gpu-geometry",
            idempotency_key=run_id[0] * 64,
        )
        training = MissionStageRun(
            mission_id=mission.id,
            stage="gaussian_training",
            attempt=0,
            status="blocked",
            resource_class="gpu-high-memory",
            idempotency_key="b" * 64,
        )
        session.add_all([reconstruction, training])


def _mission_with_failed_gaussian_retry(scope):
    source_run_id = "1" * 32
    retry_run_id = "2" * 32
    artifact_id = "12345678-1234-5678-1234-567812345678"
    recipe = {
        "dag_version": 2,
        "colmap_params": {"gs_host_image_cache_mib": "32768"},
    }
    with scope() as session:
        mission = Mission(
            vol_id="mission-reuse",
            owner_subject="operator-a",
            workspace_prefix="missions/mission-reuse",
            status="processing",
        )
        session.add(mission)
        session.flush()
        reconstruction = MissionStageRun(
            mission_id=mission.id,
            stage="reconstruction",
            attempt=0,
            status="succeeded",
            executor="kubernetes-job",
            idempotency_key="3" * 64,
        )
        session.add(reconstruction)
        session.flush()
        session.add(
            MissionArtifact(
                artifact_id=artifact_id,
                mission_id=mission.id,
                stage_run_id=reconstruction.id,
                kind="reconstruction_workspace",
                uri="s3://drone-ai/reconstruction/manifest.json",
                checksum_sha256="4" * 64,
                artifact_metadata={"manifest_key": "reconstruction/manifest.json"},
            )
        )
        session.add_all(
            [
                MissionStageRun(
                    run_id=source_run_id,
                    mission_id=mission.id,
                    stage="gaussian_training",
                    attempt=2,
                    status="failed",
                    executor="kubernetes-job",
                    resource_class="gpu-high-memory",
                    upstream_artifact_ids=[artifact_id],
                    parameters=recipe,
                    idempotency_key="5" * 64,
                ),
                MissionStageRun(
                    run_id=retry_run_id,
                    mission_id=mission.id,
                    stage="gaussian_training",
                    attempt=3,
                    status="queued",
                    executor="kubernetes-job",
                    resource_class="gpu-high-memory",
                    upstream_artifact_ids=[artifact_id],
                    parameters={
                        **recipe,
                        "local_workspace_reuse_run_id": source_run_id,
                    },
                    idempotency_key="6" * 64,
                ),
            ]
        )
    return source_run_id, retry_run_id


def test_context_authorizes_equivalent_failed_workspace_retry(execution_sessions):
    source_run_id, retry_run_id = _mission_with_failed_gaussian_retry(
        execution_sessions
    )

    context = stage_execution.load_stage_execution_context(
        retry_run_id,
        "gaussian_training",
    )

    authorization = context.local_workspace_reuse_authorization
    assert authorization is not None
    assert authorization.source_run_id == source_run_id
    assert authorization.source_attempt == 2
    assert authorization.mission_id == context.mission_id
    assert authorization.organization_id == context.organization_id
    assert authorization.workspace_prefix == context.workspace_prefix
    assert authorization.upstream_artifact_ids == tuple(
        item.artifact_id for item in context.inputs
    )


def test_context_rejects_workspace_retry_with_different_recipe(execution_sessions):
    _source_run_id, retry_run_id = _mission_with_failed_gaussian_retry(
        execution_sessions
    )
    with execution_sessions() as session:
        retry = session.query(MissionStageRun).filter_by(run_id=retry_run_id).one()
        retry.parameters = {
            **retry.parameters,
            "colmap_params": {"gs_host_image_cache_mib": "16384"},
        }

    with pytest.raises(ValueError, match="same mission, stage, recipe"):
        stage_execution.load_stage_execution_context(
            retry_run_id,
            "gaussian_training",
        )


def test_context_rejects_workspace_retry_from_another_mission(execution_sessions):
    source_run_id, retry_run_id = _mission_with_failed_gaussian_retry(
        execution_sessions
    )
    with execution_sessions() as session:
        other_mission = Mission(
            vol_id="mission-other",
            owner_subject="operator-b",
            workspace_prefix="missions/mission-other",
            status="processing",
        )
        session.add(other_mission)
        session.flush()
        source = session.query(MissionStageRun).filter_by(
            run_id=source_run_id
        ).one()
        source.mission_id = other_mission.id

    with pytest.raises(ValueError, match="same mission, stage, recipe"):
        stage_execution.load_stage_execution_context(
            retry_run_id,
            "gaussian_training",
        )


def test_one_shot_success_publishes_immutable_artifact_and_releases_next_stage(
    execution_sessions,
):
    run_id = "a" * 32
    _mission_with_reconstruction(execution_sessions, run_id)
    observed = {}

    def handler(context, control):
        observed["context"] = context
        assert control.heartbeat()
        return StageExecutionResult(
            kind="reconstruction_workspace",
            uri="s3://drone-ai/missions/mission-a/sparse.tar.zst",
            checksum_sha256="c" * 64,
            size_bytes=1234,
            metadata={"format": "tar.zst"},
            quality_metrics={"registered_images": 80},
            provenance={"colmap_version": "4.0"},
        )

    artifact_id = execute_one_shot_stage(
        "reconstruction",
        handler,
        run_id=run_id,
        heartbeat_interval_seconds=60,
    )

    assert observed["context"].mission_parameters["quality_profile"] == "normal-v3"
    assert observed["context"].organization_id == "legacy-unassigned"
    assert observed["context"].workspace_prefix == "missions/mission-a"
    assert observed["context"].mission_attempt == 0
    with execution_sessions() as session:
        reconstruction = session.query(MissionStageRun).filter(
            MissionStageRun.stage == "reconstruction"
        ).one()
        training = session.query(MissionStageRun).filter(
            MissionStageRun.stage == "gaussian_training"
        ).one()
        artifact = session.query(MissionArtifact).one()
        assert artifact.artifact_id == artifact_id
        assert artifact.stage_run_id == reconstruction.id
        assert reconstruction.status == "succeeded"
        assert reconstruction.quality_metrics == {"registered_images": 80}
        assert reconstruction.provenance["colmap_version"] == "4.0"
        assert training.status == "queued"
        assert training.upstream_artifact_ids == [artifact_id]
        usage = session.query(OrganizationUsageEvent).one()
        assert usage.action == "storage_reserved"
        assert usage.quantity == 1234


def test_stage_output_over_quota_is_terminal_and_never_enters_graph(
    execution_sessions,
):
    run_id = "e" * 32
    _mission_with_reconstruction(execution_sessions, run_id)
    with execution_sessions() as session:
        session.add(
            Organization(
                id="legacy-unassigned",
                display_name="Legacy",
                status="active",
                created_by="test",
                updated_by="test",
            )
        )
        session.add(
            OrganizationSaasPolicy(
                organization_id="legacy-unassigned",
                storage_limit_bytes=1000,
                version=1,
                created_by="test",
                updated_by="test",
            )
        )

    def handler(_context, _control):
        return StageExecutionResult(
            kind="reconstruction_workspace",
            uri="s3://drone-ai/too-large/manifest.json",
            checksum_sha256="e" * 64,
            size_bytes=1001,
        )

    with pytest.raises(StorageQuotaExceeded):
        execute_one_shot_stage(
            "reconstruction",
            handler,
            run_id=run_id,
            heartbeat_interval_seconds=60,
        )

    with execution_sessions() as session:
        run = session.query(MissionStageRun).filter_by(run_id=run_id).one()
        assert run.status == "failed"
        assert "storage quota exceeded" in run.error_message.lower()
        assert session.query(MissionArtifact).count() == 0
        assert session.query(OrganizationUsageEvent).count() == 0


def test_one_shot_failure_is_terminal_and_keeps_dependants_blocked(
    execution_sessions,
):
    run_id = "d" * 32
    _mission_with_reconstruction(execution_sessions, run_id)

    def handler(_context, _control):
        raise RuntimeError("mapping failed")

    with pytest.raises(RuntimeError, match="mapping failed"):
        execute_one_shot_stage(
            "reconstruction",
            handler,
            run_id=run_id,
            heartbeat_interval_seconds=60,
        )

    with execution_sessions() as session:
        runs = {
            run.stage: run for run in session.query(MissionStageRun).all()
        }
        assert runs["reconstruction"].status == "failed"
        assert runs["reconstruction"].error_message == "mapping failed"
        assert runs["gaussian_training"].status == "blocked"
        assert session.query(MissionArtifact).count() == 0


def test_quality_gate_failure_persists_metrics_and_evidence(execution_sessions):
    run_id = "4" * 32
    _mission_with_reconstruction(execution_sessions, run_id)
    metrics = {"gcp_alignment": {"quality_gate": {"accepted": False}}}
    evidence = {
        "persisted": True,
        "uri": "s3://drone-ai/gcp_alignment_report.json",
        "sha256": "a" * 64,
    }

    def handler(_context, _control):
        raise StageQualityGateRejected(
            "GCP quality gate rejected",
            quality_metrics=metrics,
            evidence=evidence,
        )

    with pytest.raises(StageQualityGateRejected, match="GCP quality gate rejected"):
        execute_one_shot_stage(
            "reconstruction",
            handler,
            run_id=run_id,
            heartbeat_interval_seconds=60,
        )

    with execution_sessions() as session:
        run = session.query(MissionStageRun).filter(
            MissionStageRun.run_id == run_id
        ).one()
        assert run.status == "failed"
        assert run.quality_metrics == metrics
        assert run.provenance["quality_gate_rejection"] == evidence
        assert session.query(MissionArtifact).count() == 0


def test_one_shot_loads_exact_inputs_and_persists_parent_edges(execution_sessions):
    run_id = "f" * 32
    source_artifact_id = "12345678-1234-5678-1234-567812345678"
    with execution_sessions() as session:
        mission = Mission(
            vol_id="mission-input",
            owner_subject="operator-a",
            workspace_prefix="missions/mission-input",
            status="pending",
        )
        session.add(mission)
        session.flush()
        source_run = MissionStageRun(
            mission_id=mission.id,
            stage="reconstruction",
            attempt=0,
            status="succeeded",
            idempotency_key="1" * 64,
        )
        session.add(source_run)
        session.flush()
        session.add(
            MissionArtifact(
                artifact_id=source_artifact_id,
                mission_id=mission.id,
                stage_run_id=source_run.id,
                kind="sparse_reconstruction",
                uri="s3://drone-ai/sparse.tar.zst",
                checksum_sha256="1" * 64,
            )
        )
        session.add(
            MissionStageRun(
                run_id=run_id,
                mission_id=mission.id,
                stage="gaussian_training",
                attempt=0,
                status="queued",
                executor="kubernetes-job",
                resource_class="gpu-high-memory",
                upstream_artifact_ids=[source_artifact_id],
                idempotency_key="2" * 64,
            )
        )

    def handler(context, _control):
        assert [item.artifact_id for item in context.inputs] == [source_artifact_id]
        return StageExecutionResult(
            kind="gaussian_training_workspace",
            uri="s3://drone-ai/checkpoint.ply",
            checksum_sha256="2" * 64,
            size_bytes=128,
        )

    execute_one_shot_stage(
        "gaussian_training",
        handler,
        run_id=run_id,
        heartbeat_interval_seconds=60,
    )

    with execution_sessions() as session:
        edge = session.query(MissionArtifactParent).one()
        assert edge.parent.artifact_id == source_artifact_id
        assert session.query(MissionArtifact).filter(
            MissionArtifact.id == edge.artifact_id
        ).one().kind == "gaussian_training_workspace"


def test_one_shot_rejects_wrong_artifact_kind(execution_sessions):
    run_id = "9" * 32
    _mission_with_reconstruction(execution_sessions, run_id)

    with pytest.raises(ValueError, match="must publish artifact kind"):
        execute_one_shot_stage(
            "reconstruction",
            lambda _context, _control: StageExecutionResult(
                kind="detection_workspace",
                uri="s3://drone-ai/wrong.json",
                checksum_sha256="9" * 64,
                size_bytes=1,
            ),
            run_id=run_id,
            heartbeat_interval_seconds=60,
        )

    with execution_sessions() as session:
        run = session.query(MissionStageRun).filter(
            MissionStageRun.run_id == run_id
        ).one()
        assert run.status == "failed"
        assert session.query(MissionArtifact).count() == 0


def test_one_shot_observes_durable_mission_cancellation(execution_sessions):
    run_id = "e" * 32
    _mission_with_reconstruction(execution_sessions, run_id)

    def handler(_context, control):
        with execution_sessions() as session:
            session.query(Mission).one().status = "cancelled"
        control.raise_if_cancelled()
        raise AssertionError("cancelled execution must stop")

    with pytest.raises(StageExecutionCancelled):
        execute_one_shot_stage(
            "reconstruction",
            handler,
            run_id=run_id,
            heartbeat_interval_seconds=60,
        )

    with execution_sessions() as session:
        run = session.query(MissionStageRun).filter(
            MissionStageRun.stage == "reconstruction"
        ).one()
        assert run.status == "cancelled"
        assert run.error_message is None
        assert session.query(MissionArtifact).count() == 0


def test_one_shot_normalizes_domain_cancellation_errors(execution_sessions):
    run_id = "c" * 32
    _mission_with_reconstruction(execution_sessions, run_id)

    def handler(_context, _control):
        with execution_sessions() as session:
            session.query(Mission).one().status = "cancelled"
        raise RuntimeError("Mission cancelled by user")

    with pytest.raises(StageExecutionCancelled) as captured:
        execute_one_shot_stage(
            "reconstruction",
            handler,
            run_id=run_id,
            heartbeat_interval_seconds=60,
        )

    assert isinstance(captured.value.__cause__, RuntimeError)
    with execution_sessions() as session:
        run = session.query(MissionStageRun).filter(
            MissionStageRun.stage == "reconstruction"
        ).one()
        assert run.status == "cancelled"
        assert run.current_step == "CANCELLED"
        assert run.error_message is None
        assert session.query(MissionArtifact).count() == 0


def test_stage_subtask_keeps_run_active_without_artifact_authority(
    execution_sessions,
):
    run_id = "7" * 32
    _mission_with_reconstruction(execution_sessions, run_id)
    observed = {}

    def handler(context, control):
        observed["run_id"] = context.run_id
        assert control.heartbeat()

    execute_stage_subtask(
        "reconstruction",
        handler,
        run_id=run_id,
        heartbeat_interval_seconds=60,
    )

    with execution_sessions() as session:
        run = session.query(MissionStageRun).filter(
            MissionStageRun.run_id == run_id
        ).one()
        assert observed["run_id"] == run_id
        assert run.status == "running"
        assert run.completed_at is None
        assert session.query(MissionArtifact).count() == 0


def test_stage_subtask_failure_marks_the_parent_run_failed(execution_sessions):
    run_id = "8" * 32
    _mission_with_reconstruction(execution_sessions, run_id)

    def fail(_context, _control):
        raise RuntimeError("shard failed")

    with pytest.raises(RuntimeError, match="shard failed"):
        execute_stage_subtask(
            "reconstruction",
            fail,
            run_id=run_id,
            heartbeat_interval_seconds=60,
        )

    with execution_sessions() as session:
        run = session.query(MissionStageRun).filter(
            MissionStageRun.run_id == run_id
        ).one()
        assert run.status == "failed"
        assert run.error_message == "shard failed"
        assert session.query(MissionArtifact).count() == 0


def test_result_contract_rejects_non_sha256_content():
    with pytest.raises(ValueError, match="SHA-256"):
        StageExecutionResult(
            kind="orthomosaic",
            uri="s3://bucket/ortho.tif",
            checksum_sha256="NOT-A-CHECKSUM",
            size_bytes=1,
        )


def test_concurrent_late_executor_cannot_downgrade_succeeded_stage(execution_sessions):
    run_id = "9" * 32
    _mission_with_reconstruction(execution_sessions, run_id)
    first_context = stage_execution.load_stage_execution_context(run_id, "reconstruction")
    second_context = stage_execution.load_stage_execution_context(run_id, "reconstruction")
    result = StageExecutionResult(
        kind="reconstruction_workspace",
        uri="s3://drone-ai/missions/mission-9/sparse.tar.zst",
        checksum_sha256="c" * 64,
        size_bytes=1234,
        metadata={"format": "tar.zst"},
    )
    stage_execution._publish_result(first_context, result)

    conflicting = StageExecutionResult(
        kind="reconstruction_workspace",
        uri="s3://drone-ai/missions/mission-9/other.tar.zst",
        checksum_sha256="f" * 64,
        size_bytes=5678,
        metadata={"format": "tar.zst"},
    )
    with pytest.raises(ValueError, match="after status succeeded"):
        stage_execution._publish_result(second_context, conflicting)

    stage_execution._record_execution_failure(
        run_id,
        second_context.organization_id,
        ValueError("late conflicting failure"),
    )
    assert stage_execution._mark_terminal(
        run_id,
        second_context.organization_id,
        "cancelled",
        None,
    ) == "succeeded"

    with execution_sessions() as session:
        mission = session.query(Mission).filter_by(id=first_context.mission_id).one()
        mission.status = "cancelled"
    control = stage_execution.StageExecutionControl(run_id, second_context.organization_id)
    assert control.heartbeat() is False

    with execution_sessions() as session:
        reconstruction = session.query(MissionStageRun).filter_by(run_id=run_id).one()
        training = session.query(MissionStageRun).filter_by(stage="gaussian_training").one()
        assert reconstruction.status == "succeeded"
        assert reconstruction.error_message is None
        assert training.status == "queued"
        assert session.query(MissionArtifact).count() == 1


def test_duplicate_identical_publish_is_idempotent_on_succeeded_stage(execution_sessions):
    run_id = "d" * 32
    _mission_with_reconstruction(execution_sessions, run_id)
    first_context = stage_execution.load_stage_execution_context(run_id, "reconstruction")
    second_context = stage_execution.load_stage_execution_context(run_id, "reconstruction")
    result = StageExecutionResult(
        kind="reconstruction_workspace",
        uri="s3://drone-ai/missions/mission-d/sparse.tar.zst",
        checksum_sha256="c" * 64,
        size_bytes=1234,
        metadata={"format": "tar.zst"},
    )
    first_artifact = stage_execution._publish_result(first_context, result)
    second_artifact = stage_execution._publish_result(second_context, result)

    assert second_artifact == first_artifact
    with execution_sessions() as session:
        reconstruction = session.query(MissionStageRun).filter_by(run_id=run_id).one()
        training = session.query(MissionStageRun).filter_by(stage="gaussian_training").one()
        assert reconstruction.status == "succeeded"
        assert training.status == "queued"
        assert session.query(MissionArtifact).count() == 1


def test_duplicate_worker_failure_cannot_block_authoritative_publish(execution_sessions):
    run_id = "e" * 32
    _mission_with_reconstruction(execution_sessions, run_id)
    primary = stage_execution.load_stage_execution_context(run_id, "reconstruction")
    duplicate = stage_execution.load_stage_execution_context(run_id, "reconstruction")
    assert primary.authoritative_claim is True
    assert duplicate.authoritative_claim is False
    assert duplicate.execution_token != primary.execution_token

    stage_execution._record_execution_failure(
        run_id,
        duplicate.organization_id,
        RuntimeError("duplicate worker failed first"),
        execution_token=duplicate.execution_token,
    )
    conflicting = StageExecutionResult(
        kind="reconstruction_workspace",
        uri="s3://drone-ai/missions/mission-e/bad.tar.zst",
        checksum_sha256="b" * 64,
        size_bytes=99,
        metadata={"format": "tar.zst"},
    )
    with pytest.raises(ValueError, match="no longer authoritative"):
        stage_execution._publish_result(duplicate, conflicting)

    with execution_sessions() as session:
        assert session.query(MissionStageRun).filter_by(run_id=run_id).one().status == "running"

    valid = StageExecutionResult(
        kind="reconstruction_workspace",
        uri="s3://drone-ai/missions/mission-e/good.tar.zst",
        checksum_sha256="a" * 64,
        size_bytes=2048,
        metadata={"format": "tar.zst"},
    )
    artifact_id = stage_execution._publish_result(primary, valid)
    assert artifact_id
    with execution_sessions() as session:
        reconstruction = session.query(MissionStageRun).filter_by(run_id=run_id).one()
        training = session.query(MissionStageRun).filter_by(stage="gaussian_training").one()
        assert reconstruction.status == "succeeded"
        assert training.status == "queued"
        assert session.query(MissionArtifact).count() == 1


def test_expired_lease_allows_replacement_worker_and_fences_old_owner(execution_sessions):
    run_id = "f" * 32
    _mission_with_reconstruction(execution_sessions, run_id)
    old_context = stage_execution.load_stage_execution_context(run_id, "reconstruction")
    with execution_sessions() as session:
        run = session.query(MissionStageRun).filter_by(run_id=run_id).one()
        run.provenance = {
            **dict(run.provenance or {}),
            stage_execution.EXECUTION_LEASE_UNTIL_KEY: "2020-01-01T00:00:00+00:00",
        }

    replacement = stage_execution.load_stage_execution_context(run_id, "reconstruction")
    assert replacement.authoritative_claim is True
    assert replacement.execution_generation == old_context.execution_generation + 1

    stage_execution._record_execution_failure(
        run_id,
        old_context.organization_id,
        RuntimeError("stale pod died"),
        execution_token=old_context.execution_token,
    )
    assert (
        stage_execution.StageExecutionControl(
            run_id,
            old_context.organization_id,
            execution_token=old_context.execution_token,
        ).heartbeat()
        is False
    )
    valid = StageExecutionResult(
        kind="reconstruction_workspace",
        uri="s3://drone-ai/missions/mission-f/good.tar.zst",
        checksum_sha256="1" * 64,
        size_bytes=512,
        metadata={"format": "tar.zst"},
    )
    stage_execution._publish_result(replacement, valid)
    with execution_sessions() as session:
        assert session.query(MissionStageRun).filter_by(run_id=run_id).one().status == "succeeded"


def test_stale_worker_progress_and_duplicate_one_shot_are_fenced(execution_sessions):
    run_id = "9" * 32
    _mission_with_reconstruction(execution_sessions, run_id)
    old_context = stage_execution.load_stage_execution_context(run_id, "reconstruction")
    with execution_sessions() as session:
        run = session.query(MissionStageRun).filter_by(run_id=run_id).one()
        run.provenance = {
            **dict(run.provenance or {}),
            stage_execution.EXECUTION_LEASE_UNTIL_KEY: "2020-01-01T00:00:00+00:00",
        }

    replacement = stage_execution.load_stage_execution_context(run_id, "reconstruction")
    replacement_ctrl = stage_execution.StageExecutionControl(
        run_id,
        replacement.organization_id,
        execution_token=replacement.execution_token,
    )
    replacement_ctrl.report_progress(80, 100)
    with execution_sessions() as session:
        saved = session.query(MissionStageRun).filter_by(run_id=run_id).one()
        saved_progress = saved.progress
        saved_metrics = dict(saved.quality_metrics or {})
        saved_heartbeat = saved.heartbeat_at

    stale_ctrl = stage_execution.StageExecutionControl(
        run_id,
        old_context.organization_id,
        execution_token=old_context.execution_token,
    )
    with pytest.raises(StageExecutionCancelled, match="no longer authoritative"):
        stale_ctrl.report_progress(1, 100)

    with execution_sessions() as session:
        after = session.query(MissionStageRun).filter_by(run_id=run_id).one()
        assert after.progress == saved_progress == 80
        assert after.quality_metrics == saved_metrics
        assert after.heartbeat_at == saved_heartbeat

    entered = 0

    def handler(_ctx, _ctrl):
        nonlocal entered
        entered += 1
        raise AssertionError("duplicate worker must not enter handler")

    with pytest.raises(StageExecutionCancelled, match="already claimed"):
        stage_execution.execute_one_shot_stage("reconstruction", handler, run_id=run_id)
    assert entered == 0
    with execution_sessions() as session:
        assert session.query(MissionStageRun).filter_by(run_id=run_id).one().status == "running"

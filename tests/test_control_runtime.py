from __future__ import annotations

import importlib
import json
import threading
from contextlib import contextmanager

import pytest


control_runtime = importlib.import_module("app4-dashboard.api.control_runtime")
control_worker = importlib.import_module("app4-dashboard.api.control_worker")
control_worker_health = importlib.import_module("app4-dashboard.api.control_worker_health")
health = importlib.import_module("app4-dashboard.api.health")
main = importlib.import_module("app4-dashboard.api.main")


def test_embedded_control_loop_configuration_is_strict(monkeypatch):
    monkeypatch.delenv("DRONEAI_EMBED_CONTROL_LOOPS", raising=False)
    assert control_runtime.embedded_control_loops_enabled() is True
    monkeypatch.setenv("DRONEAI_EMBED_CONTROL_LOOPS", "false")
    assert control_runtime.embedded_control_loops_enabled() is False
    monkeypatch.setenv("DRONEAI_EMBED_CONTROL_LOOPS", "sometimes")
    with pytest.raises(RuntimeError, match="must be true or false"):
        control_runtime.embedded_control_loops_enabled()


def test_control_supervisor_starts_and_stops_every_loop(monkeypatch):
    observed: list[str] = []
    observed_lock = threading.Lock()
    all_started = threading.Event()

    def wait_for_stop(name, stop_event):
        with observed_lock:
            observed.append(name)
            if len(observed) == 5:
                all_started.set()
        stop_event.wait()

    def outbox(_session_scope, *, stop_event, **_kwargs):
        wait_for_stop("outbox", stop_event)

    def uploads(stop_event):
        wait_for_stop("uploads", stop_event)

    def retention(stop_event):
        wait_for_stop("retention", stop_event)

    def rate_limits(stop_event):
        wait_for_stop("rate_limits", stop_event)

    def stage_starter(stop_event):
        thread = threading.Thread(
            target=wait_for_stop,
            args=("stage", stop_event),
            daemon=True,
            name="stage-orchestrator-test",
        )
        thread.start()
        return thread

    monkeypatch.setattr(control_runtime, "run_outbox_dispatcher", outbox)
    monkeypatch.setattr(control_runtime.dataset_uploads, "run_upload_cleanup", uploads)
    monkeypatch.setattr(control_runtime, "run_retention_cleanup", retention)
    monkeypatch.setattr(control_runtime, "run_rate_limit_maintenance", rate_limits)
    monkeypatch.setattr(control_runtime, "start_stage_orchestrator", stage_starter)

    supervisor = control_runtime.start_control_loops()
    try:
        assert {thread.name for thread in supervisor.threads} == {
            "outbox-dispatcher",
            "dataset-upload-reconciler",
            "organization-retention",
            "rate-limit-maintenance",
            "stage-orchestrator-test",
        }
        assert all_started.wait(1)
        assert set(observed) == {"outbox", "uploads", "retention", "stage", "rate_limits"}
        supervisor.raise_if_unhealthy()
    finally:
        supervisor.stop()
    assert all(not thread.is_alive() for thread in supervisor.threads)


def test_control_supervisor_rejects_protected_fused_mode_before_threads_start(
    monkeypatch,
):
    started = []
    monkeypatch.setenv("DRONEAI_ENV", "staging")
    monkeypatch.setenv("DRONEAI_STAGE_JOBS_ENABLED", "false")
    monkeypatch.setattr(
        control_runtime.threading.Thread,
        "start",
        lambda self: started.append(self.name),
    )

    with pytest.raises(RuntimeError, match="require bounded stage Jobs"):
        control_runtime.start_control_loops()

    assert started == []


def test_control_supervisor_reports_an_unexpected_exit():
    thread = threading.Thread(target=lambda: None, name="exited-loop")
    thread.start()
    thread.join()
    supervisor = control_runtime.ControlLoopSupervisor(
        threading.Event(),
        (thread,),
    )
    with pytest.raises(RuntimeError, match="exited-loop"):
        supervisor.raise_if_unhealthy()


def test_elected_worker_waits_then_runs_and_releases_leadership(monkeypatch):
    process_stop = threading.Event()
    acquisition_attempts = []

    class Leadership:
        released = False

        def raise_if_unhealthy(self):
            return None

        def release(self):
            self.released = True

    lease = Leadership()

    def acquire():
        acquisition_attempts.append(True)
        return None if len(acquisition_attempts) == 1 else lease

    class Supervisor:
        stopped = False

        def raise_if_unhealthy(self):
            process_stop.set()

        def stop(self):
            self.stopped = True

    supervisor = Supervisor()
    monkeypatch.setattr(
        control_worker,
        "try_acquire_control_leadership",
        acquire,
    )
    monkeypatch.setattr(
        control_worker,
        "start_control_loops",
        lambda _stop_event: supervisor,
    )
    heartbeats = []
    monkeypatch.setattr(control_worker, "record_heartbeat", heartbeats.append)

    control_worker._run_elected_loops(process_stop, 0.001)

    assert len(acquisition_attempts) == 2
    assert supervisor.stopped is True
    assert lease.released is True
    assert heartbeats[0] == "follower"
    assert heartbeats[1:] == ["leader", "leader"]


def test_control_worker_probes_require_fresh_heartbeat_and_database(
    monkeypatch,
    tmp_path,
):
    path = tmp_path / "health.json"
    monkeypatch.setenv("DRONEAI_CONTROL_HEALTH_PATH", str(path))
    monkeypatch.setenv("DRONEAI_CONTROL_HEALTH_MAX_AGE_SECONDS", "15")
    control_worker_health.record_heartbeat("leader")

    assert control_worker_health.heartbeat_is_fresh()
    monkeypatch.setattr(control_worker_health, "database_is_available", lambda: True)
    assert control_worker_health.probe_is_healthy("ready")
    monkeypatch.setattr(control_worker_health, "database_is_available", lambda: False)
    assert not control_worker_health.probe_is_healthy("ready")
    assert control_worker_health.probe_is_healthy("live")

    payload = json.loads(path.read_text())
    payload["checked_at"] -= 16
    path.write_text(json.dumps(payload))
    assert not control_worker_health.probe_is_healthy("live")


def test_database_readiness_executes_a_real_query(monkeypatch):
    statements = []

    class Session:
        def execute(self, statement):
            statements.append(str(statement))

    @contextmanager
    def session_scope():
        yield Session()

    monkeypatch.setattr(health, "get_session", session_scope)
    assert health.database_is_ready() is True
    assert statements == ["SELECT 1"]


def test_database_readiness_fails_closed(monkeypatch):
    @contextmanager
    def failed_session_scope():
        raise RuntimeError("database unavailable")
        yield

    monkeypatch.setattr(health, "get_session", failed_session_scope)
    assert health.database_is_ready() is False


def test_database_readiness_requires_active_rls_when_configured(monkeypatch):
    class Result:
        def __init__(self, value):
            self.value = value

        def scalar_one(self):
            return self.value

    class Session:
        def execute(self, statement):
            return Result("row_security_active" in str(statement))

    @contextmanager
    def session_scope():
        yield Session()

    monkeypatch.setenv("DRONEAI_RLS_REQUIRED", "true")
    monkeypatch.setattr(health, "get_session", session_scope)
    assert health.database_is_ready() is True

    Session.execute = lambda _self, _statement: Result(False)
    assert health.database_is_ready() is False


def test_http_probes_distinguish_liveness_from_readiness(monkeypatch):
    routes = {
        route.path: route.endpoint
        for route in main.app.routes
        if hasattr(route, "path")
    }
    assert routes["/live"]() == {"status": "ok"}
    monkeypatch.setattr(main, "database_is_ready", lambda: True)
    assert routes["/ready"]() == {
        "status": "ok",
        "bootstrap_credentials_active": False,
    }
    monkeypatch.setattr(main, "database_is_ready", lambda: False)
    unavailable = routes["/ready"]()
    assert unavailable.status_code == 503
    assert unavailable.body == (
        b'{"status":"unavailable","bootstrap_credentials_active":false}'
    )


def test_control_supervisor_reports_surviving_threads_and_blocks_duplicates(monkeypatch):
    release = threading.Event()
    started = threading.Event()

    def blocked_loop(*_args, **_kwargs):
        started.set()
        release.wait(5)

    monkeypatch.setattr(control_runtime, "run_outbox_dispatcher", blocked_loop)
    monkeypatch.setattr(control_runtime.dataset_uploads, "run_upload_cleanup", lambda _e: None)
    monkeypatch.setattr(control_runtime, "run_retention_cleanup", lambda _e: None)
    monkeypatch.setattr(control_runtime, "run_rate_limit_maintenance", lambda _e: None)
    monkeypatch.setattr(control_runtime, "start_stage_orchestrator", lambda _e: None)

    supervisor = control_runtime.start_control_loops()
    try:
        assert started.wait(1)
        surviving = supervisor.stop(timeout_seconds=0.02)
        assert surviving == ("outbox-dispatcher",)
        with pytest.raises(RuntimeError, match="duplicate control loops"):
            control_runtime.start_control_loops()
    finally:
        release.set()
        supervisor.stop(timeout_seconds=2.0)


def test_elected_worker_aborts_when_threads_survive_leadership_loss(monkeypatch):
    process_stop = threading.Event()
    released = []

    class Leadership:
        def raise_if_unhealthy(self):
            raise control_worker.ControlLeadershipError("lease lost")

        def release(self):
            released.append(True)

    class StuckSupervisor:
        def raise_if_unhealthy(self):
            return None

        def stop(self):
            return ("outbox-dispatcher",)

    monkeypatch.setattr(control_worker, "try_acquire_control_leadership", lambda: Leadership())
    monkeypatch.setattr(control_worker, "start_control_loops", lambda _e: StuckSupervisor())
    monkeypatch.setattr(control_worker, "record_heartbeat", lambda _state: None)

    with pytest.raises(RuntimeError, match="survived leadership loss"):
        control_worker._run_elected_loops(process_stop, 0.001)

    assert released == [True]
    assert process_stop.is_set() is True

from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace

security = importlib.import_module("app4-dashboard.api.security")
realtime = importlib.import_module("app4-dashboard.api.realtime")


class FakeLimiter:
    def __init__(self, retry_after: float | None = None):
        self.retry_after = retry_after
        self.keys: list[str] = []

    def consume(self, key: str) -> float | None:
        self.keys.append(key)
        return self.retry_after


class FakeWebSocket:
    def __init__(
        self,
        *,
        origin: str = "https://app.example",
        token: str = "credential-token",
        peer: str = "203.0.113.10",
        received: list[str] | None = None,
    ):
        self.headers = {"origin": origin} if origin else {}
        self.cookies = {security.SESSION_COOKIE_NAME: token} if token else {}
        self.query_params: dict[str, str] = {}
        self.client = SimpleNamespace(host=peer)
        self.accepted = False
        self.closed: tuple[int, str] | None = None
        self.messages: list[str] = []
        self.received = list(received or [])

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, *, code: int, reason: str) -> None:
        self.closed = (code, reason)

    async def send_text(self, message: str) -> None:
        self.messages.append(message)

    async def receive_text(self) -> str:
        if self.received:
            return self.received.pop(0)
        return "client-ping"


def _principal(*, role: str = "viewer", auth_version: int = 1):
    return security.Principal(
        subject="member@example.com",
        role=role,
        organization_id="tenant-a",
        member_id="member-a",
        credential_id="credential-a",
        auth_version=auth_version,
        authentication_method="database",
    )


def test_websocket_rejects_untrusted_origin_before_authentication(monkeypatch):
    socket = FakeWebSocket(origin="https://attacker.example")
    monkeypatch.setattr(security, "is_production", lambda: True)
    monkeypatch.setattr(
        security,
        "configured_cors_origins",
        lambda: ["https://app.example"],
    )
    monkeypatch.setattr(
        security,
        "authenticate_token",
        lambda _token: (_ for _ in ()).throw(AssertionError("must not authenticate")),
    )

    authorization = asyncio.run(security.authorize_websocket(socket))

    assert authorization is None
    assert socket.closed == (4403, "Untrusted request origin")


def test_websocket_rate_limits_before_database_authentication(monkeypatch):
    socket = FakeWebSocket()
    peer_limiter = FakeLimiter(retry_after=2.0)
    monkeypatch.setattr(security, "is_production", lambda: True)
    monkeypatch.setattr(
        security,
        "configured_cors_origins",
        lambda: ["https://app.example"],
    )
    monkeypatch.setattr(security, "identity_peer_rate_limiter", peer_limiter)
    monkeypatch.setattr(
        security,
        "authenticate_token",
        lambda _token: (_ for _ in ()).throw(AssertionError("must not authenticate")),
    )

    authorization = asyncio.run(security.authorize_websocket(socket))

    assert authorization is None
    assert peer_limiter.keys == ["identity:peer:203.0.113.10"]
    assert socket.closed == (4429, "Identity rate limit exceeded")


def test_websocket_session_uses_public_credential_bucket_before_auth(monkeypatch):
    monkeypatch.setenv("DRONEAI_SESSION_SECRET", "s" * 32)
    token = security.issue_session_token(_principal(), max_age_seconds=300)
    socket = FakeWebSocket(token=token)
    peer_limiter = FakeLimiter()
    credential_limiter = FakeLimiter()
    monkeypatch.setattr(security, "is_production", lambda: True)
    monkeypatch.setattr(
        security,
        "configured_cors_origins",
        lambda: ["https://app.example"],
    )
    monkeypatch.setattr(security, "identity_peer_rate_limiter", peer_limiter)
    monkeypatch.setattr(
        security,
        "identity_credential_rate_limiter",
        credential_limiter,
    )
    monkeypatch.setattr(security, "authenticate_token", lambda _token: _principal())

    authorization = asyncio.run(security.authorize_websocket(socket))

    assert authorization is not None
    assert credential_limiter.keys == [
        "identity:credential:tenant:credential-a"
    ]


def test_websocket_authorization_detects_role_and_revocation_changes(monkeypatch):
    authorization = security.WebSocketAuthorization(
        principal=_principal(),
        token="credential-token",
        peer="203.0.113.10",
    )
    monkeypatch.setattr(security, "authenticate_token", lambda _token: _principal())
    assert security.websocket_authorization_status(authorization) == "valid"

    monkeypatch.setattr(
        security,
        "authenticate_token",
        lambda _token: _principal(role="operator", auth_version=2),
    )
    assert security.websocket_authorization_status(authorization) == "forbidden"

    monkeypatch.setattr(security, "authenticate_token", lambda _token: None)
    assert security.websocket_authorization_status(authorization) == "unauthenticated"


def test_status_hub_enforces_credential_quota_and_partitions_history():
    async def exercise():
        hub = realtime.StatusHub(
            history_size=2,
            max_history_audiences=1,
            max_history_messages=2,
            max_connections=10,
            max_connections_per_organization=10,
            max_connections_per_credential=1,
            max_connections_per_peer=10,
        )
        first = FakeWebSocket(peer="peer-a")
        duplicate = FakeWebSocket(peer="peer-b")
        assert await hub.connect(
            first,
            "tenant-a:alice",
            organization_id="tenant-a",
            credential_id="credential-a",
            peer="peer-a",
        )
        assert not await hub.connect(
            duplicate,
            "tenant-a:alice",
            organization_id="tenant-a",
            credential_id="credential-a",
            peer="peer-b",
        )
        hub.remember({"sequence": 1}, "tenant-a:alice")
        hub.remember({"sequence": 2}, "tenant-a:bob")
        replay = FakeWebSocket(peer="peer-c")
        assert await hub.connect(
            replay,
            "tenant-a:alice",
            organization_id="tenant-a",
            credential_id="credential-b",
            peer="peer-c",
        )
        return duplicate, replay

    duplicate, replay = asyncio.run(exercise())
    assert duplicate.closed == (4429, "WebSocket connection quota exceeded")
    assert replay.messages == []


def test_status_connection_closes_when_authorization_changes(monkeypatch):
    socket = FakeWebSocket(received=["client-ping"])
    authorization = security.WebSocketAuthorization(
        principal=_principal(),
        token="credential-token",
        peer="203.0.113.10",
    )
    hub = realtime.StatusHub(
        max_history_audiences=10,
        max_history_messages=10,
        max_connections=10,
        max_connections_per_organization=10,
        max_connections_per_credential=10,
        max_connections_per_peer=10,
    )
    ticks = iter([0.0, 0.0, 2.0, 2.0, 2.0])
    monkeypatch.setattr(realtime, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(
        realtime,
        "_positive_setting",
        lambda name, default: 1 if name == "DRONEAI_WS_REVALIDATE_SECONDS" else default,
    )
    monkeypatch.setattr(
        realtime,
        "websocket_authorization_status",
        lambda _authorization: "forbidden",
    )

    asyncio.run(
        realtime.serve_status_connection(
            socket,
            authorization,
            hub=hub,
        )
    )

    assert socket.closed == (4403, "Authorization changed")
    assert hub.connections == {}


def test_pong_keeps_idle_connection_alive_beyond_five_minutes(monkeypatch):
    from starlette.websockets import WebSocketDisconnect

    now = [0.0]
    validations = []
    socket = FakeWebSocket()
    authorization = security.WebSocketAuthorization(
        principal=_principal(), token="credential-token", peer="203.0.113.10",
    )

    async def send_text(message):
        socket.messages.append(message)
        if message == '{"type":"ping"}':
            socket.received.append('{"type":"pong"}')

    async def timed_receive(awaitable, *, timeout):
        if now[0] > 400:
            awaitable.close()
            raise WebSocketDisconnect()
        if socket.received:
            now[0] += 1
            return await awaitable
        awaitable.close()
        now[0] += timeout
        raise TimeoutError()

    def validate(_authorization):
        validations.append(now[0])
        return "valid"

    socket.send_text = send_text
    monkeypatch.setattr(realtime, "monotonic", lambda: now[0])
    monkeypatch.setattr(realtime.asyncio, "wait_for", timed_receive)
    monkeypatch.setattr(realtime, "websocket_authorization_status", validate)
    asyncio.run(realtime.serve_status_connection(socket, authorization, hub=realtime.StatusHub()))
    assert now[0] > 400
    assert socket.closed is None
    assert len(validations) >= 8  # Pongs never bypass periodic authorization.
    assert socket.messages.count('{"type":"ping"}') == len(validations)


def test_status_hub_reserves_quota_atomically_across_concurrent_accepts():
    async def exercise():
        entered = asyncio.Event()
        release = asyncio.Event()

        class PausingSocket(FakeWebSocket):
            async def accept(self) -> None:
                entered.set()
                await release.wait()
                self.accepted = True

        hub = realtime.StatusHub(
            max_connections=1,
            max_connections_per_organization=10,
            max_connections_per_credential=10,
            max_connections_per_peer=10,
        )
        first = PausingSocket(peer="peer-a")
        second = FakeWebSocket(peer="peer-b")
        first_task = asyncio.create_task(
            hub.connect(first, "tenant-a:alice", organization_id="tenant-a", credential_id="cred-a", peer="peer-a")
        )
        await entered.wait()
        second_connected = await hub.connect(
            second, "tenant-a:bob", organization_id="tenant-a", credential_id="cred-b", peer="peer-b"
        )
        release.set()
        first_connected = await first_task
        return first_connected, second_connected, second, len(hub.connections)

    first_connected, second_connected, second, active = asyncio.run(exercise())
    assert first_connected is True
    assert second_connected is False
    assert second.closed == (4429, "WebSocket connection quota exceeded")
    assert active == 1


def test_status_hub_disconnects_on_history_replay_error():
    from starlette.websockets import WebSocketDisconnect

    class DisconnectingSocket(FakeWebSocket):
        async def send_text(self, message: str) -> None:
            raise WebSocketDisconnect()

    async def exercise():
        hub = realtime.StatusHub(max_connections=5)
        hub.remember({"sequence": 1}, "tenant-a:alice")
        socket = DisconnectingSocket(peer="peer-a")
        connected = await hub.connect(
            socket, "tenant-a:alice", organization_id="tenant-a", credential_id="cred-a", peer="peer-a"
        )
        return connected, len(hub.connections)

    connected, active = asyncio.run(exercise())
    assert connected is False
    assert active == 0


def test_status_hub_broadcast_isolates_slow_socket(monkeypatch):
    monkeypatch.setenv("DRONEAI_WS_SEND_TIMEOUT_SECONDS", "0.05")

    async def exercise():
        class SlowSocket(FakeWebSocket):
            async def send_text(self, message: str) -> None:
                await asyncio.sleep(5)

        hub = realtime.StatusHub(max_connections=5)
        slow = SlowSocket(peer="peer-slow")
        fast = FakeWebSocket(peer="peer-fast")
        await hub.connect(slow, "tenant-a:alice", organization_id="tenant-a", credential_id="cred-1", peer="peer-slow")
        await hub.connect(fast, "tenant-a:alice", organization_id="tenant-a", credential_id="cred-2", peer="peer-fast")
        await hub.broadcast('{"ok":true}', "tenant-a:alice")
        return fast.messages, slow.closed, list(hub.connections.keys()), fast

    messages, slow_closed, remaining, fast = asyncio.run(exercise())
    assert messages == ['{"ok":true}']
    assert slow_closed == (1008, "Slow WebSocket consumer")
    assert remaining == [fast]


def test_status_hub_releases_quota_when_cancelled_during_accept_or_replay():
    async def exercise():
        accept_entered = asyncio.Event()
        replay_entered = asyncio.Event()

        class HangAcceptSocket(FakeWebSocket):
            async def accept(self) -> None:
                accept_entered.set()
                await asyncio.sleep(5)

        class HangReplaySocket(FakeWebSocket):
            async def send_text(self, message: str) -> None:
                replay_entered.set()
                await asyncio.sleep(5)

        hub = realtime.StatusHub(
            max_connections=1,
            max_connections_per_organization=10,
            max_connections_per_credential=10,
            max_connections_per_peer=10,
        )
        task1 = asyncio.create_task(
            hub.connect(
                HangAcceptSocket(peer="peer-a"),
                "tenant-a:alice",
                organization_id="tenant-a",
                credential_id="cred-a",
                peer="peer-a",
            )
        )
        await accept_entered.wait()
        task1.cancel()
        try:
            await task1
        except asyncio.CancelledError:
            pass
        assert hub.connections == {}

        hub.remember({"seq": 1}, "tenant-a:alice")
        task2 = asyncio.create_task(
            hub.connect(
                HangReplaySocket(peer="peer-b"),
                "tenant-a:alice",
                organization_id="tenant-a",
                credential_id="cred-b",
                peer="peer-b",
            )
        )
        await replay_entered.wait()
        task2.cancel()
        try:
            await task2
        except asyncio.CancelledError:
            pass
        assert hub.connections == {}

        healthy = FakeWebSocket(peer="peer-c")
        ok = await hub.connect(
            healthy,
            "tenant-a:alice",
            organization_id="tenant-a",
            credential_id="cred-c",
            peer="peer-c",
        )
        return ok, len(hub.connections)

    ok, active = asyncio.run(exercise())
    assert ok is True
    assert active == 1


def test_status_hub_preserves_history_then_live_order_without_duplicates():
    async def exercise():
        accept_gate = asyncio.Event()
        accept_entered = asyncio.Event()
        replay_gate = asyncio.Event()
        replay_entered = asyncio.Event()

        class OrderingSocket(FakeWebSocket):
            async def accept(self) -> None:
                accept_entered.set()
                await accept_gate.wait()
                self.accepted = True

            async def send_text(self, message: str) -> None:
                if not self.messages:
                    replay_entered.set()
                    await replay_gate.wait()
                self.messages.append(message)

        hub = realtime.StatusHub(max_connections=5)
        hub.remember({"seq": 1}, "tenant-a:alice")
        hub.remember({"seq": 2}, "tenant-a:alice")
        socket = OrderingSocket(peer="peer-order")
        task = asyncio.create_task(
            hub.connect(
                socket,
                "tenant-a:alice",
                organization_id="tenant-a",
                credential_id="cred-order",
                peer="peer-order",
            )
        )
        await accept_entered.wait()
        # Broadcast during accept must not send before accept completes.
        p_during_accept = hub.remember({"seq": 3}, "tenant-a:alice")
        await hub.broadcast(p_during_accept, "tenant-a:alice")
        assert socket.messages == []
        accept_gate.set()

        await replay_entered.wait()
        # Broadcast during replay must queue behind history without reordering or dupes.
        p_during_replay = hub.remember({"seq": 4}, "tenant-a:alice")
        await hub.broadcast(p_during_replay, "tenant-a:alice")
        replay_gate.set()
        connected = await task
        return connected, socket.messages

    connected, messages = asyncio.run(exercise())
    assert connected is True
    import json
    assert [json.loads(item)["seq"] for item in messages] == [1, 2, 3, 4]


def test_status_hub_disconnects_client_when_pending_queue_overflows(monkeypatch):
    monkeypatch.setenv("DRONEAI_WS_PENDING_QUEUE_SIZE", "2")

    async def exercise():
        replay_entered = asyncio.Event()
        replay_gate = asyncio.Event()

        class PausingReplaySocket(FakeWebSocket):
            async def send_text(self, message: str) -> None:
                replay_entered.set()
                await replay_gate.wait()
                self.messages.append(message)

        hub = realtime.StatusHub(history_size=2, max_connections=5)
        hub.remember({"seq": 1}, "tenant-a:alice")
        socket = PausingReplaySocket(peer="peer-overflow")
        task = asyncio.create_task(
            hub.connect(
                socket,
                "tenant-a:alice",
                organization_id="tenant-a",
                credential_id="cred-o",
                peer="peer-overflow",
            )
        )
        await replay_entered.wait()
        for seq in (2, 3, 4):
            payload = hub.remember({"seq": seq}, "tenant-a:alice")
            await hub.broadcast(payload, "tenant-a:alice")
        replay_gate.set()
        connected = await task
        return connected, socket.closed, hub.connections

    connected, closed, remaining = asyncio.run(exercise())
    assert connected is False
    assert closed == (1008, "Slow WebSocket consumer")
    assert remaining == {}


def test_status_hub_skips_replayed_seq_in_ready_branch_and_keeps_identical_events():
    import json

    async def exercise():
        hub = realtime.StatusHub(max_connections=5)
        seq1, payload1 = hub.remember_sequenced({"k": "same"}, "tenant-a:alice")
        socket = FakeWebSocket(peer="peer-ready-dedup")
        assert await hub.connect(
            socket,
            "tenant-a:alice",
            organization_id="tenant-a",
            credential_id="cred-dedup",
            peer="peer-ready-dedup",
        ) is True
        # Broadcast of seq1 arriving after client transitioned to ready must be skipped.
        await hub.broadcast(payload1, "tenant-a:alice", seq=seq1)
        # Distinct event with identical JSON payload must still be delivered.
        seq2, payload2 = hub.remember_sequenced({"k": "same"}, "tenant-a:alice")
        await hub.broadcast(payload2, "tenant-a:alice", seq=seq2)
        return [json.loads(item) for item in socket.messages]

    assert asyncio.run(exercise()) == [{"k": "same"}, {"k": "same"}]

"""Status Kafka consumer and WebSocket fan-out."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import threading
from collections import OrderedDict, deque
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from time import monotonic
from typing import Any

from confluent_kafka import Consumer, TopicPartition
from fastapi import WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from shared.config import (
    TOPIC_DEAD_LETTER,
    TOPIC_STATUS,
)
from shared.database import get_mission_audience, get_session
from shared.inbox_outbox import process_inbox_transaction
from shared.kafka_connection import kafka_connection_settings
from shared.kafka_reliability import (
    message_location,
    process_message,
    reliable_consumer_config,
)
from shared.observability import observe_kafka_error, observe_kafka_lag

from .messaging import get_producer
from .mission_state import apply_mission_state
from .security import WebSocketAuthorization, websocket_authorization_status


JsonObject = dict[str, Any]
STATUS_STATE_INBOX_GROUP = "dashboard-api-status-state"
logger = logging.getLogger("droneai.realtime")


def _positive_setting(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer") from error
    if value < 1:
        raise RuntimeError(f"{name} must be positive")
    return value


def _positive_float_setting(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError as error:
        raise RuntimeError(f"{name} must be numeric") from error
    if value <= 0:
        raise RuntimeError(f"{name} must be positive")
    return value


@dataclass(frozen=True)
class ConnectionIdentity:
    audience: str
    organization_id: str
    credential_id: str
    peer: str


@dataclass
class _ConnectionState:
    identity: ConnectionIdentity
    send_lock: asyncio.Lock
    pending: deque[tuple[int | None, str]]
    accepting: bool = True
    replaying: bool = False
    ready: bool = False
    snapshot_seq: int = 0
    last_sent_seq: int = 0
    overflowed: bool = False


def status_consumer_group(instance_id: str | None = None) -> str:
    """Return a stable group unique to one API pod for broadcast fan-out."""

    identity = (instance_id or socket.gethostname()).strip()
    if not identity:
        raise RuntimeError("Dashboard API realtime instance identity is empty")
    return f"dashboard-api-realtime-{identity}"


class StatusHub:
    def __init__(
        self,
        history_size: int = 300,
        *,
        max_history_audiences: int | None = None,
        max_history_messages: int | None = None,
        max_connections: int | None = None,
        max_connections_per_organization: int | None = None,
        max_connections_per_credential: int | None = None,
        max_connections_per_peer: int | None = None,
    ):
        self.history_size = history_size
        self.max_history_audiences = max_history_audiences or _positive_setting(
            "DRONEAI_WS_MAX_HISTORY_AUDIENCES", 10_000
        )
        self.max_history_messages = max_history_messages or _positive_setting(
            "DRONEAI_WS_MAX_HISTORY_MESSAGES", 10_000
        )
        self.max_connections = max_connections or _positive_setting(
            "DRONEAI_WS_MAX_CONNECTIONS", 10_000
        )
        self.max_connections_per_organization = (
            max_connections_per_organization
            or _positive_setting("DRONEAI_WS_MAX_CONNECTIONS_PER_ORGANIZATION", 500)
        )
        self.max_connections_per_credential = (
            max_connections_per_credential
            or _positive_setting("DRONEAI_WS_MAX_CONNECTIONS_PER_CREDENTIAL", 20)
        )
        self.max_connections_per_peer = max_connections_per_peer or _positive_setting(
            "DRONEAI_WS_MAX_CONNECTIONS_PER_PEER", 100
        )
        self.history: OrderedDict[str, deque[str]] = OrderedDict()
        self._history_entries: OrderedDict[str, deque[tuple[int, str]]] = OrderedDict()
        self._broadcast_seqs: dict[str, deque[tuple[str, int]]] = {}
        self._seq = 0
        self._history_messages = 0
        self.connections: dict[WebSocket, ConnectionIdentity] = {}
        self._states: dict[WebSocket, _ConnectionState] = {}
        self._history_lock = threading.Lock()

    def _at_connection_limit(self, identity: ConnectionIdentity) -> bool:
        values = list(self.connections.values())
        return (
            len(values) >= self.max_connections
            or sum(item.organization_id == identity.organization_id for item in values)
            >= self.max_connections_per_organization
            or sum(item.credential_id == identity.credential_id for item in values)
            >= self.max_connections_per_credential
            or sum(item.peer == identity.peer for item in values)
            >= self.max_connections_per_peer
        )

    async def _send_with_deadline(
        self,
        websocket: WebSocket,
        state: _ConnectionState,
        message: str,
        send_timeout: float,
        deadline: float,
    ) -> None:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("WebSocket replay deadline exceeded")
        async with state.send_lock:
            await asyncio.wait_for(
                websocket.send_text(message),
                timeout=min(send_timeout, max(0.05, remaining)),
            )

    async def _replay_and_drain(
        self,
        websocket: WebSocket,
        state: _ConnectionState,
        entries: list[tuple[int, str]],
    ) -> bool:
        send_timeout = _positive_float_setting("DRONEAI_WS_SEND_TIMEOUT_SECONDS", 2.0)
        replay_timeout = _positive_float_setting("DRONEAI_WS_REPLAY_TIMEOUT_SECONDS", 10.0)
        deadline = monotonic() + replay_timeout
        try:
            for entry_seq, message in entries:
                await self._send_with_deadline(websocket, state, message, send_timeout, deadline)
                if entry_seq > state.last_sent_seq:
                    state.last_sent_seq = entry_seq
            while state.pending:
                if state.overflowed:
                    raise TimeoutError("Slow WebSocket consumer")
                seq, message = state.pending.popleft()
                if seq is not None and seq <= state.last_sent_seq:
                    continue
                await self._send_with_deadline(websocket, state, message, send_timeout, deadline)
                if seq is not None and seq > state.last_sent_seq:
                    state.last_sent_seq = seq
            if state.overflowed or websocket not in self._states:
                raise TimeoutError("Slow WebSocket consumer")
        except TimeoutError:
            self.disconnect(websocket)
            with suppress(Exception):
                await asyncio.wait_for(
                    websocket.close(code=1008, reason="Slow WebSocket consumer"),
                    timeout=0.5,
                )
            return False
        state.replaying = False
        state.ready = True
        return True

    async def connect(
        self,
        websocket: WebSocket,
        owner_subject: str,
        *,
        organization_id: str = "legacy-unassigned",
        credential_id: str | None = None,
        peer: str = "unknown",
    ) -> bool:
        identity = ConnectionIdentity(
            audience=owner_subject,
            organization_id=organization_id,
            credential_id=credential_id or owner_subject,
            peer=peer,
        )
        if self._at_connection_limit(identity):
            await websocket.close(code=4429, reason="WebSocket connection quota exceeded")
            return False
        state = _ConnectionState(
            identity=identity,
            send_lock=asyncio.Lock(),
            pending=deque(),
        )
        self.connections[websocket] = identity
        self._states[websocket] = state
        try:
            await websocket.accept()
            with self._history_lock:
                entries = list(self._history_entries.get(owner_subject, ()))
                state.snapshot_seq = entries[-1][0] if entries else self._seq
                state.last_sent_seq = state.snapshot_seq
                state.accepting = False
                state.replaying = True
            return await self._replay_and_drain(websocket, state, entries)
        except WebSocketDisconnect:
            self.disconnect(websocket)
            return False
        except BaseException:
            self.disconnect(websocket)
            raise

    def disconnect(self, websocket: WebSocket) -> None:
        self.connections.pop(websocket, None)
        self._states.pop(websocket, None)

    async def _deliver(
        self,
        connection: WebSocket,
        state: _ConnectionState,
        message: str,
        send_timeout: float,
    ) -> None:
        try:
            async with state.send_lock:
                await asyncio.wait_for(
                    connection.send_text(message),
                    timeout=send_timeout,
                )
        except Exception:
            self.disconnect(connection)
            with suppress(Exception):
                await asyncio.wait_for(
                    connection.close(code=1008, reason="Slow WebSocket consumer"),
                    timeout=0.5,
                )

    def _consume_broadcast_seq(self, message: str, owner_subject: str) -> int | None:
        with self._history_lock:
            queue = self._broadcast_seqs.get(owner_subject)
            if not queue:
                return None
            if queue[0][0] == message:
                return queue.popleft()[1]
            for index, (payload, seq) in enumerate(queue):
                if payload == message:
                    del queue[index]
                    return seq
            return None

    async def broadcast(
        self,
        message: str,
        owner_subject: str,
        *,
        seq: int | None = None,
    ) -> None:
        resolved_seq = (
            seq if seq is not None else self._consume_broadcast_seq(message, owner_subject)
        )
        max_pending = max(
            self.history_size,
            _positive_setting("DRONEAI_WS_PENDING_QUEUE_SIZE", 512),
        )
        ready_targets: list[tuple[WebSocket, _ConnectionState]] = []
        for connection, state in list(self._states.items()):
            if state.identity.audience != owner_subject or state.accepting:
                continue
            if state.replaying:
                if len(state.pending) >= max_pending:
                    state.overflowed = True
                else:
                    state.pending.append((resolved_seq, message))
                continue
            if state.ready:
                if resolved_seq is not None and resolved_seq <= state.last_sent_seq:
                    continue
                if resolved_seq is not None:
                    state.last_sent_seq = resolved_seq
                ready_targets.append((connection, state))
        if not ready_targets:
            return
        send_timeout = _positive_float_setting(
            "DRONEAI_WS_SEND_TIMEOUT_SECONDS",
            2.0,
        )
        await asyncio.gather(
            *(
                self._deliver(connection, state, message, send_timeout)
                for connection, state in ready_targets
            )
        )

    def remember(self, event: JsonObject, owner_subject: str) -> str:
        _seq, payload = self.remember_sequenced(
            event,
            owner_subject,
            queue_for_broadcast=True,
        )
        return payload

    def remember_sequenced(
        self,
        event: JsonObject,
        owner_subject: str,
        *,
        queue_for_broadcast: bool = False,
    ) -> tuple[int, str]:
        payload = json.dumps(event)
        with self._history_lock:
            self._seq += 1
            seq = self._seq
            history = self.history.setdefault(
                owner_subject,
                deque(maxlen=self.history_size),
            )
            entries = self._history_entries.setdefault(
                owner_subject,
                deque(maxlen=self.history_size),
            )
            previous_size = len(history)
            history.append(payload)
            entries.append((seq, payload))
            if queue_for_broadcast:
                pending_seqs = self._broadcast_seqs.setdefault(
                    owner_subject,
                    deque(maxlen=self.history_size),
                )
                pending_seqs.append((payload, seq))
            self._history_messages += len(history) - previous_size
            self.history.move_to_end(owner_subject)
            self._history_entries.move_to_end(owner_subject)
            while (
                len(self.history) > self.max_history_audiences
                or self._history_messages > self.max_history_messages
            ):
                audience, evicted = self.history.popitem(last=False)
                self._history_entries.pop(audience, None)
                self._broadcast_seqs.pop(audience, None)
                self._history_messages -= len(evicted)
        return seq, payload


status_hub = StatusHub()


async def serve_status_connection(
    websocket: WebSocket,
    authorization: WebSocketAuthorization,
    *,
    hub: StatusHub = status_hub,
) -> None:
    principal = authorization.principal
    audience = f"{principal.organization_id}:{principal.subject}"
    connected = await hub.connect(
        websocket,
        audience,
        organization_id=principal.organization_id,
        credential_id=principal.credential_id or principal.member_id,
        peer=authorization.peer,
    )
    if not connected:
        return

    revalidate_seconds = _positive_setting("DRONEAI_WS_REVALIDATE_SECONDS", 45)
    idle_seconds = _positive_setting("DRONEAI_WS_IDLE_TIMEOUT_SECONDS", 300)
    max_message_bytes = _positive_setting("DRONEAI_WS_MAX_MESSAGE_BYTES", 4096)
    last_activity = monotonic()
    last_validation = last_activity
    try:
        while True:
            now = monotonic()
            wait_seconds = max(
                0.1,
                min(
                    revalidate_seconds - (now - last_validation),
                    idle_seconds - (now - last_activity),
                ),
            )
            try:
                message = await asyncio.wait_for(
                    websocket.receive_text(),
                    timeout=wait_seconds,
                )
                if len(message.encode("utf-8")) > max_message_bytes:
                    await websocket.close(code=1009, reason="WebSocket message too large")
                    return
                last_activity = monotonic()
            except TimeoutError:
                pass
            except WebSocketDisconnect:
                return

            now = monotonic()
            if now - last_activity >= idle_seconds:
                await websocket.close(code=4408, reason="WebSocket idle timeout")
                return
            if now - last_validation < revalidate_seconds:
                continue
            validation = await run_in_threadpool(
                websocket_authorization_status,
                authorization,
            )
            if validation != "valid":
                await websocket.close(
                    code=4401 if validation == "unauthenticated" else 4403,
                    reason=(
                        "Authentication expired"
                        if validation == "unauthenticated"
                        else "Authorization changed"
                    ),
                )
                return
            last_validation = now
            state = hub._states.get(websocket)
            if state is None:
                return
            async with state.send_lock:
                await websocket.send_text('{"type":"ping"}')
    finally:
        hub.disconnect(websocket)


def mission_owner_subject(
    vol_id: str,
    organization_id: str | None = None,
) -> str:
    if not vol_id:
        return "legacy-unassigned"
    audience = get_mission_audience(vol_id, organization_id)
    if audience is None:
        if organization_id is None:
            raise LookupError("Legacy status event does not match a legacy mission")
        raise LookupError(
            "Status event organization does not match its durable mission"
        )
    return f"{audience[0]}:{audience[1]}"


def handle_status_message(
    *,
    consumer: Any,
    producer: Any,
    message: Any,
    hub: StatusHub,
    loop: asyncio.AbstractEventLoop,
    consumer_group: str = "dashboard-api-realtime",
) -> bool:
    def persist_and_broadcast(event: JsonObject) -> None:
        vol_id = str(event.get("vol_id") or "")
        event_organization_id = event.get("organization_id")
        organization_id = (
            str(event_organization_id) if event_organization_id is not None else None
        )
        owner_subject = mission_owner_subject(vol_id, organization_id)
        organization_id = (
            organization_id or owner_subject.partition(":")[0] or "legacy-unassigned"
        )
        process_inbox_transaction(
            partial(get_session, organization_id=organization_id),
            consumer_group=STATUS_STATE_INBOX_GROUP,
            event=event,
            source=message_location(message),
            handler=apply_mission_state,
        )
        if hasattr(hub, "remember_sequenced"):
            seq, payload = hub.remember_sequenced(event, owner_subject)
            logger.debug("Broadcasting tenant status event %s", payload)
            coro = hub.broadcast(payload, owner_subject, seq=seq)
        else:
            payload = hub.remember(event, owner_subject)
            logger.debug("Broadcasting tenant status event %s", payload)
            coro = hub.broadcast(payload, owner_subject)
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            future.result(timeout=5)
        except Exception:
            logger.warning(
                "Realtime status broadcast timed out or failed for %s",
                owner_subject,
            )

    succeeded = process_message(
        consumer=consumer,
        producer=producer,
        message=message,
        consumer_group=consumer_group,
        expected_type="status",
        dead_letter_topic=TOPIC_DEAD_LETTER,
        handler=persist_and_broadcast,
    )
    return bool(succeeded)


def consume_status_events(
    loop: asyncio.AbstractEventLoop,
    *,
    hub: StatusHub = status_hub,
    consumer: Any | None = None,
    stop_event: threading.Event | None = None,
) -> None:
    stop_event = stop_event or threading.Event()
    consumer_group = status_consumer_group(os.getenv("POD_NAME"))
    status_consumer = consumer or Consumer(
        reliable_consumer_config(
            kafka_connection_settings(),
            consumer_group,
            offset_reset="latest",
        )
    )
    status_consumer.subscribe([TOPIC_STATUS])
    status_producer = get_producer()
    try:
        while not stop_event.is_set():
            try:
                message = status_consumer.poll(1.0)
                if message is None:
                    continue
                if message.error():
                    observe_kafka_error("status", message.error())
                    logger.error("Kafka status consumer error: %s", message.error())
                    continue
                succeeded = handle_status_message(
                    consumer=status_consumer,
                    producer=status_producer,
                    message=message,
                    hub=hub,
                    loop=loop,
                    consumer_group=consumer_group,
                )
                if succeeded:
                    try:
                        topic = str(message.topic())
                        partition = int(message.partition())
                        _, high = status_consumer.get_watermark_offsets(
                            TopicPartition(topic, partition),
                            cached=True,
                        )
                        observe_kafka_lag(
                            consumer_group,
                            topic,
                            partition,
                            int(high) - int(message.offset()) - 1,
                        )
                    except Exception:
                        # Lag is an operational signal only: a broker/client
                        # telemetry failure must never affect message handling.
                        logger.debug(
                            "Kafka lag unavailable for the current consumer",
                            exc_info=True,
                        )
            except Exception as error:
                observe_kafka_error("status", error)
                logger.exception("Kafka status consumer loop error")
    finally:
        status_consumer.close()

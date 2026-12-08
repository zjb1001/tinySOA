"""Broker reconnect/resubscribe and bounded publish backpressure."""

from __future__ import annotations

import asyncio

import pytest

from tinysoa.config import EventBusConfig, EventBusKind, create_event_bus
from tinysoa.core.errors import UnavailableError, ValidationError
from tinysoa.eventbus.broker import BrokerEventBus
from tinysoa.eventbus.message import EventMessage
from tinysoa.eventbus.stream import MessageStream


class ControlledStream(MessageStream):
    """Disconnect once, then stay connected until cancelled."""

    def __init__(self) -> None:
        self.opened = 0
        self.closed = 0
        self.writes: list[bytes] = []
        self.disconnect = asyncio.Event()
        self.never = asyncio.Event()
        self._is_open = False
        self._first_read = True

    async def open(self) -> None:
        if self._is_open:
            return
        self._is_open = True
        self.opened += 1

    async def close(self) -> None:
        self._is_open = False
        self.closed += 1

    def write(self, frame: bytes) -> None:
        self.writes.append(frame)

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        if self._first_read:
            await self.disconnect.wait()
            self._first_read = False
            return b""
        await self.never.wait()
        return b""


class ClosingStream(MessageStream):
    """Always report EOF, exercising reconnect-attempt exhaustion."""

    def __init__(self) -> None:
        self.opened = 0
        self._is_open = False

    async def open(self) -> None:
        if not self._is_open:
            self._is_open = True
            self.opened += 1

    async def close(self) -> None:
        self._is_open = False

    def write(self, frame: bytes) -> None:
        return None

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        await asyncio.sleep(0)
        return b""


class AckThenCloseStream(MessageStream):
    """Emit a control ack on every connection, then report EOF.

    Models a broker that accepts the resubscribe, acknowledges it, and then
    drops the connection.  Control acks must not be mistaken for healthy
    traffic.
    """

    def __init__(self) -> None:
        self.opened = 0
        self.writes: list[bytes] = []
        self._is_open = False
        self._acked = False

    async def open(self) -> None:
        if not self._is_open:
            self._is_open = True
            self.opened += 1
            self._acked = False

    async def close(self) -> None:
        self._is_open = False

    def write(self, frame: bytes) -> None:
        self.writes.append(frame)

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        if not self._acked:
            self._acked = True
            return b'{"type":"subscribed","topic":"demo.topic"}\n'
        await asyncio.sleep(0)
        return b""


class MessageThenCloseStream(MessageStream):
    """Deliver one event frame on every connection, then report EOF."""

    def __init__(self) -> None:
        self.opened = 0
        self.writes: list[bytes] = []
        self._is_open = False
        self._sent = False

    async def open(self) -> None:
        if not self._is_open:
            self._is_open = True
            self.opened += 1
            self._sent = False

    async def close(self) -> None:
        self._is_open = False

    def write(self, frame: bytes) -> None:
        self.writes.append(frame)

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        if not self._sent:
            self._sent = True
            return (
                b'{"type":"message","message":{"topic":"demo.topic",'
                b'"payload":{}}}\n'
            )
        await asyncio.sleep(0)
        return b""


class OneShotThenHealthyStream(MessageStream):
    """EOF on the first connection, then stay open on later connections."""

    def __init__(self) -> None:
        self.opened = 0
        self.writes: list[bytes] = []
        self.never = asyncio.Event()
        self._is_open = False

    async def open(self) -> None:
        if not self._is_open:
            self._is_open = True
            self.opened += 1

    async def close(self) -> None:
        self._is_open = False

    def write(self, frame: bytes) -> None:
        self.writes.append(frame)

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        if self.opened == 1:
            await asyncio.sleep(0)
            return b""
        await self.never.wait()
        return b""


class SlowDrainStream(MessageStream):
    """Keep the connection open but make publish drain block."""

    def __init__(self) -> None:
        self.never = asyncio.Event()

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def write(self, frame: bytes) -> None:
        return None

    async def drain(self) -> None:
        await asyncio.sleep(1)

    async def readline(self) -> bytes:
        await self.never.wait()
        return b""


async def _wait_until(predicate, timeout: float = 1.0) -> None:  # type: ignore[no-untyped-def]
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.01)


def _subscribe_count(stream: MessageStream) -> int:
    writes = getattr(stream, "writes", [])
    return sum(1 for frame in writes if b'"subscribe"' in frame)


async def test_reconnect_resubscribes_topics() -> None:
    stream = ControlledStream()
    bus = BrokerEventBus(
        stream,
        reconnect_attempts=2,
        reconnect_backoff=0.0,
        reconnect_max_delay=0.0,
    )
    await bus.start()

    async def handler(_message: EventMessage) -> None:
        return None

    bus.subscribe("demo.topic", handler)
    assert _subscribe_count(stream) == 1

    stream.disconnect.set()
    await _wait_until(
        lambda: stream.opened >= 2 and _subscribe_count(stream) >= 2 and bus.is_started
    )

    assert stream.opened >= 2
    assert _subscribe_count(stream) >= 2
    assert bus.is_started

    await bus.stop()


async def test_reconnect_attempts_are_bounded() -> None:
    stream = ClosingStream()
    bus = BrokerEventBus(
        stream,
        reconnect_attempts=2,
        reconnect_backoff=0.0,
        reconnect_max_delay=0.0,
    )
    await bus.start()

    await _wait_until(lambda: not bus.is_started and stream.opened >= 3)
    assert stream.opened == 3  # initial open + two reconnect attempts
    assert not bus.is_started

    await bus.stop()


async def test_write_timeout_raises_unavailable() -> None:
    stream = SlowDrainStream()
    bus = BrokerEventBus(stream, write_timeout=0.01)
    await bus.start()

    with pytest.raises(UnavailableError, match="drain timed out"):
        await bus.publish(EventMessage(topic="demo.topic", payload={"x": 1}))

    await bus.stop()


def test_factory_passes_reconnect_and_write_options() -> None:
    bus = create_event_bus(
        EventBusConfig(
            kind=EventBusKind.TCP,
            options={
                "reconnect_attempts": 2,
                "reconnect_backoff_s": 0.01,
                "reconnect_max_delay_s": 0.02,
                "reconnect_stable_s": 0.25,
                "write_timeout_s": 0.5,
            },
        )
    )

    assert isinstance(bus, BrokerEventBus)
    assert bus.reconnect_attempts == 2
    assert bus.reconnect_stable == 0.25
    assert bus.write_timeout == 0.5


def test_factory_defaults_preserve_old_behavior() -> None:
    bus = create_event_bus(EventBusConfig(kind=EventBusKind.TCP))

    assert isinstance(bus, BrokerEventBus)
    assert bus.reconnect_attempts == 0
    assert bus.reconnect_stable == 5.0
    assert bus.write_timeout is None


async def test_control_acks_do_not_reset_reconnect_budget() -> None:
    """A subscribed client must not reconnect forever on subscribed acks."""
    stream = AckThenCloseStream()
    bus = BrokerEventBus(
        stream,
        reconnect_attempts=2,
        reconnect_backoff=0.001,
        reconnect_max_delay=0.001,
    )
    await bus.start()

    async def handler(_message: EventMessage) -> None:
        return None

    bus.subscribe("demo.topic", handler)
    await _wait_until(lambda: not bus.is_started and stream.opened == 3)

    # Old code reset the budget on any frame, so the tight loop kept opening
    # new connections long past the configured limit.
    await asyncio.sleep(0.02)
    assert stream.opened == 3
    assert not bus.is_started

    await bus.stop()


async def test_single_message_does_not_reset_reconnect_budget() -> None:
    """A broker that sends one event then drops must still consume budget."""
    stream = MessageThenCloseStream()
    bus = BrokerEventBus(
        stream,
        reconnect_attempts=2,
        reconnect_backoff=0.001,
        reconnect_max_delay=0.001,
    )
    await bus.start()

    async def handler(_message: EventMessage) -> None:
        return None

    bus.subscribe("demo.topic", handler)
    await _wait_until(lambda: not bus.is_started and stream.opened == 3)
    await asyncio.sleep(0.02)
    assert stream.opened == 3
    assert not bus.is_started

    await bus.stop()


async def test_restart_resubscribes_retained_handlers() -> None:
    """start() after the reader ended must replay still-registered topics."""
    stream = OneShotThenHealthyStream()
    bus = BrokerEventBus(stream)
    await bus.start()
    await asyncio.sleep(0)  # let the reader capture "no handlers yet"
    bus.subscribe("demo.topic", _noop_handler)
    assert _subscribe_count(stream) == 1

    await _wait_until(lambda: not bus.is_started)
    await bus.start()
    await _wait_until(lambda: stream.opened >= 2 and _subscribe_count(stream) >= 2)
    assert bus.is_started
    assert bus.get_subscribers_count("demo.topic") == 1

    await bus.stop()


async def _noop_handler(_message: EventMessage) -> None:
    return None


async def test_reconnect_attempts_zero_is_one_shot() -> None:
    stream = ClosingStream()
    bus = BrokerEventBus(stream)
    await bus.start()

    await _wait_until(lambda: not bus.is_started)
    await asyncio.sleep(0.02)
    assert stream.opened == 1

    await bus.stop()


async def test_start_during_backoff_does_not_spawn_second_reader() -> None:
    stream = ControlledStream()
    bus = BrokerEventBus(
        stream,
        reconnect_attempts=2,
        reconnect_backoff=10.0,
        reconnect_max_delay=10.0,
    )
    await bus.start()
    reader = bus._reader_task
    assert reader is not None

    stream.disconnect.set()
    await _wait_until(lambda: not bus.is_started)
    await bus.start()

    assert bus._reader_task is reader
    assert stream.opened == 1  # still in backoff; no second open

    await bus.stop()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"reconnect_attempts": -1},
        {"reconnect_attempts": True},
        {"reconnect_backoff": float("nan")},
        {"reconnect_max_delay": -0.1},
        {"reconnect_stable": 0},
        {"reconnect_backoff": 10**400},
        {"write_timeout": 0},
    ],
)
def test_invalid_options_are_rejected(kwargs: dict) -> None:  # type: ignore[type-arg]
    with pytest.raises(ValidationError):
        BrokerEventBus(ClosingStream(), **kwargs)


def test_factory_rejects_negative_reconnect_attempts() -> None:
    with pytest.raises(ValidationError):
        create_event_bus(
            EventBusConfig(
                kind=EventBusKind.TCP,
                options={"reconnect_attempts": -1},
            )
        )

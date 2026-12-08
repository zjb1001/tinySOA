"""Broker reconnect/resubscribe and bounded publish backpressure."""

from __future__ import annotations

import asyncio

import pytest

from tinysoa.config import EventBusConfig, EventBusKind, create_event_bus
from tinysoa.core.errors import UnavailableError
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


def _subscribe_count(stream: ControlledStream | ClosingStream | SlowDrainStream) -> int:
    if not hasattr(stream, "writes"):
        return 0
    return sum(1 for frame in stream.writes if b'"subscribe"' in frame)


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
                "write_timeout_s": 0.5,
            },
        )
    )

    assert isinstance(bus, BrokerEventBus)
    assert bus.reconnect_attempts == 2
    assert bus.write_timeout == 0.5

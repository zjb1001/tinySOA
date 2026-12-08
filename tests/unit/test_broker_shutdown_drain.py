"""Graceful shutdown/drain for the broker client."""

from __future__ import annotations

import asyncio

import pytest

from tinysoa.config import EventBusConfig, EventBusKind, create_event_bus
from tinysoa.core.errors import StateError, ValidationError
from tinysoa.eventbus.broker import BrokerEventBus
from tinysoa.eventbus.message import EventMessage
from tinysoa.eventbus.stream import MessageStream


class MessageThenIdleStream(MessageStream):
    """Deliver one event frame, then stay silent."""

    def __init__(self) -> None:
        self.never = asyncio.Event()
        self.sent = False
        self.closed = 0
        self._is_open = False

    async def open(self) -> None:
        self._is_open = True

    async def close(self) -> None:
        self._is_open = False
        self.closed += 1

    def write(self, frame: bytes) -> None:
        return None

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        if not self.sent:
            self.sent = True
            return (
                b'{"type":"message","message":{"topic":"demo.topic",'
                b'"payload":{}}}\n'
            )
        await self.never.wait()
        return b""  # pragma: no cover - cancelled by stop()


class GatedDrainStream(MessageStream):
    """Record writes; hold drain until the gate opens."""

    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.gate = asyncio.Event()
        self.never = asyncio.Event()

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def write(self, frame: bytes) -> None:
        self.writes.append(frame)

    async def drain(self) -> None:
        await self.gate.wait()

    async def readline(self) -> bytes:
        await self.never.wait()
        return b""  # pragma: no cover - cancelled by stop()


async def _wait_until(predicate, timeout: float = 1.0) -> None:  # type: ignore[no-untyped-def]
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.005)


def _message() -> EventMessage:
    return EventMessage(topic="demo.topic", payload={"x": 1})


async def test_stop_waits_for_active_handler() -> None:
    stream = MessageThenIdleStream()
    started = asyncio.Event()
    finished = asyncio.Event()

    async def handler(_message: EventMessage) -> None:
        started.set()
        await asyncio.sleep(0.05)
        finished.set()

    bus = BrokerEventBus(stream, shutdown_timeout=1.0)
    await bus.start()
    bus.subscribe("demo.topic", handler)
    await asyncio.wait_for(started.wait(), timeout=1.0)

    await bus.stop()
    assert finished.is_set()
    assert bus.active_handlers == 0


async def test_stop_timeout_cancels_handler() -> None:
    stream = MessageThenIdleStream()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(_message: EventMessage) -> None:
        started.set()
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    bus = BrokerEventBus(stream, shutdown_timeout=0.02)
    await bus.start()
    bus.subscribe("demo.topic", handler)
    await asyncio.wait_for(started.wait(), timeout=1.0)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.5
    await bus.stop()
    assert loop.time() < deadline
    assert cancelled.is_set()
    assert bus.active_handlers == 0


async def test_stop_without_timeout_cancels_handler_immediately() -> None:
    stream = MessageThenIdleStream()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(_message: EventMessage) -> None:
        started.set()
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    bus = BrokerEventBus(stream)
    await bus.start()
    bus.subscribe("demo.topic", handler)
    await asyncio.wait_for(started.wait(), timeout=1.0)

    await bus.stop()
    assert cancelled.is_set()


async def test_stop_waits_for_all_subscribers_on_topic() -> None:
    """A transient zero between sequential handlers must not end the drain."""
    stream = MessageThenIdleStream()
    first_started = asyncio.Event()
    first_done = asyncio.Event()
    second_done = asyncio.Event()

    async def first(_message: EventMessage) -> None:
        first_started.set()
        await asyncio.sleep(0.03)
        first_done.set()

    async def second(_message: EventMessage) -> None:
        await asyncio.sleep(0.03)
        second_done.set()

    bus = BrokerEventBus(stream, shutdown_timeout=1.0)
    await bus.start()
    bus.subscribe("demo.topic", first)
    bus.subscribe("demo.topic", second)
    await asyncio.wait_for(first_started.wait(), timeout=1.0)

    await bus.stop()
    assert first_done.is_set()
    assert second_done.is_set()


async def test_stop_handles_handler_exception() -> None:
    stream = MessageThenIdleStream()
    started = asyncio.Event()

    async def handler(_message: EventMessage) -> None:
        started.set()
        raise RuntimeError("boom")

    bus = BrokerEventBus(stream, shutdown_timeout=1.0)
    await bus.start()
    bus.subscribe("demo.topic", handler)
    await asyncio.wait_for(started.wait(), timeout=1.0)

    await bus.stop()
    assert bus.active_handlers == 0


async def test_stop_with_timeout_and_no_work_returns_fast() -> None:
    bus = BrokerEventBus(MessageThenIdleStream(), shutdown_timeout=1.0)
    await bus.start()

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.2
    await bus.stop()
    assert loop.time() < deadline


async def test_publish_rejected_while_stop_is_draining() -> None:
    stream = MessageThenIdleStream()
    started = asyncio.Event()

    async def handler(_message: EventMessage) -> None:
        started.set()
        await asyncio.sleep(0.1)

    bus = BrokerEventBus(stream, shutdown_timeout=1.0)
    await bus.start()
    bus.subscribe("demo.topic", handler)
    await asyncio.wait_for(started.wait(), timeout=1.0)

    stop_task = asyncio.create_task(bus.stop())
    await asyncio.sleep(0.01)
    with pytest.raises(StateError):
        await bus.publish(_message())
    await stop_task


async def test_cancelled_stop_still_closes_transport() -> None:
    stream = MessageThenIdleStream()
    started = asyncio.Event()

    async def handler(_message: EventMessage) -> None:
        started.set()
        await asyncio.sleep(1)

    bus = BrokerEventBus(stream, shutdown_timeout=5.0)
    await bus.start()
    bus.subscribe("demo.topic", handler)
    await asyncio.wait_for(started.wait(), timeout=1.0)

    stop_task = asyncio.create_task(bus.stop())
    await asyncio.sleep(0.01)
    stop_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop_task
    assert stream.closed >= 1


async def test_stop_is_bounded_when_handler_swallows_cancellation() -> None:
    stream = MessageThenIdleStream()
    started = asyncio.Event()

    async def handler(_message: EventMessage) -> None:
        started.set()
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            await asyncio.sleep(0.2)
            raise

    bus = BrokerEventBus(stream, shutdown_timeout=0.05)
    await bus.start()
    bus.subscribe("demo.topic", handler)
    await asyncio.wait_for(started.wait(), timeout=1.0)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.5
    await bus.stop()
    assert loop.time() < deadline
    # Let the abandoned reader finish its swallowed cancellation.
    await asyncio.sleep(0.25)


async def test_stop_waits_for_inflight_publish() -> None:
    stream = GatedDrainStream()
    bus = BrokerEventBus(
        stream,
        max_inflight_publishes=1,
        shutdown_timeout=1.0,
    )
    await bus.start()
    task = asyncio.create_task(bus.publish(_message()))
    await _wait_until(lambda: bus.inflight_publishes == 1)

    async def open_gate() -> None:
        await asyncio.sleep(0.02)
        stream.gate.set()

    opener = asyncio.create_task(open_gate())
    await bus.stop()
    await task
    await opener
    assert bus.inflight_publishes == 0
    assert len(stream.writes) == 1


async def test_stop_timeout_with_stuck_publish() -> None:
    stream = GatedDrainStream()
    bus = BrokerEventBus(
        stream,
        max_inflight_publishes=1,
        shutdown_timeout=0.02,
    )
    await bus.start()
    task = asyncio.create_task(bus.publish(_message()))
    await _wait_until(lambda: bus.inflight_publishes == 1)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.5
    await bus.stop()
    assert loop.time() < deadline
    assert not task.done()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert bus.inflight_publishes == 0


@pytest.mark.parametrize(
    "value",
    [0, -1, float("nan"), float("inf"), True],
)
def test_invalid_shutdown_timeout_is_rejected(value: object) -> None:
    with pytest.raises(ValidationError):
        BrokerEventBus(MessageThenIdleStream(), shutdown_timeout=value)  # type: ignore[arg-type]


def test_factory_maps_shutdown_timeout() -> None:
    bus = create_event_bus(
        EventBusConfig(
            kind=EventBusKind.TCP,
            options={"shutdown_timeout_s": 0.5},
        )
    )

    assert isinstance(bus, BrokerEventBus)
    assert bus.shutdown_timeout == 0.5


def test_factory_default_disables_drain_wait() -> None:
    bus = create_event_bus(EventBusConfig(kind=EventBusKind.TCP))

    assert isinstance(bus, BrokerEventBus)
    assert bus.shutdown_timeout is None


def test_factory_accepts_explicit_null_shutdown_timeout() -> None:
    bus = create_event_bus(
        EventBusConfig(
            kind=EventBusKind.TCP,
            options={"shutdown_timeout_s": None},
        )
    )

    assert isinstance(bus, BrokerEventBus)
    assert bus.shutdown_timeout is None

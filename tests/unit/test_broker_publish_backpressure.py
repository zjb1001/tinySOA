"""Bounded in-flight publishes and overflow policy."""

from __future__ import annotations

import asyncio

import pytest

from tinysoa.config import EventBusConfig, EventBusKind, create_event_bus
from tinysoa.core.errors import UnavailableError, ValidationError
from tinysoa.eventbus.broker import BrokerEventBus
from tinysoa.eventbus.message import EventMessage
from tinysoa.eventbus.stream import MessageStream


class GatedDrainStream(MessageStream):
    """Record writes; hold drain until the test opens the gate."""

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


class SlowDrainStream(MessageStream):
    """Drain longer than the configured write timeout."""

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


async def test_error_policy_rejects_when_full() -> None:
    stream = GatedDrainStream()
    bus = BrokerEventBus(
        stream,
        max_inflight_publishes=1,
        publish_overflow="error",
    )
    await bus.start()
    first = asyncio.create_task(bus.publish(_message()))
    await _wait_until(lambda: bus.inflight_publishes == 1)

    with pytest.raises(UnavailableError, match="publish queue full"):
        await bus.publish(_message())

    stream.gate.set()
    await first
    assert bus.inflight_publishes == 0
    assert len(stream.writes) == 1

    await bus.stop()


async def test_drop_policy_skips_the_message() -> None:
    stream = GatedDrainStream()
    bus = BrokerEventBus(
        stream,
        max_inflight_publishes=1,
        publish_overflow="drop",
    )
    await bus.start()
    first = asyncio.create_task(bus.publish(_message()))
    await _wait_until(lambda: bus.inflight_publishes == 1)

    await bus.publish(_message())
    assert bus.dropped_publishes == 1
    assert len(stream.writes) == 1

    stream.gate.set()
    await first
    assert bus.inflight_publishes == 0

    await bus.stop()


async def test_block_policy_waits_for_a_slot() -> None:
    stream = GatedDrainStream()
    bus = BrokerEventBus(
        stream,
        max_inflight_publishes=1,
        publish_overflow="block",
    )
    await bus.start()
    first = asyncio.create_task(bus.publish(_message()))
    await _wait_until(lambda: bus.inflight_publishes == 1)

    second = asyncio.create_task(bus.publish(_message()))
    await asyncio.sleep(0.01)
    assert not second.done()
    assert len(stream.writes) == 1

    stream.gate.set()
    await asyncio.gather(first, second)
    assert len(stream.writes) == 2
    assert bus.inflight_publishes == 0

    await bus.stop()


async def test_default_is_unlimited() -> None:
    stream = GatedDrainStream()
    bus = BrokerEventBus(stream)
    await bus.start()
    tasks = [asyncio.create_task(bus.publish(_message())) for _ in range(3)]
    await _wait_until(lambda: bus.inflight_publishes == 3)
    assert len(stream.writes) == 3

    stream.gate.set()
    await asyncio.gather(*tasks)
    assert bus.inflight_publishes == 0

    await bus.stop()


async def test_slot_released_after_drain_timeout() -> None:
    bus = BrokerEventBus(
        SlowDrainStream(),
        write_timeout=0.01,
        max_inflight_publishes=1,
        publish_overflow="error",
    )
    await bus.start()

    with pytest.raises(UnavailableError, match="drain timed out"):
        await bus.publish(_message())
    assert bus.inflight_publishes == 0

    await bus.stop()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_inflight_publishes": 0},
        {"max_inflight_publishes": -1},
        {"max_inflight_publishes": True},
        {"publish_overflow": "nope"},
    ],
)
def test_invalid_options_are_rejected(kwargs: dict) -> None:  # type: ignore[type-arg]
    with pytest.raises(ValidationError):
        BrokerEventBus(GatedDrainStream(), **kwargs)


def test_factory_maps_publish_options() -> None:
    bus = create_event_bus(
        EventBusConfig(
            kind=EventBusKind.TCP,
            options={
                "max_inflight_publishes": 4,
                "publish_overflow": "drop",
            },
        )
    )

    assert isinstance(bus, BrokerEventBus)
    assert bus.max_inflight_publishes == 4
    assert bus.publish_overflow == "drop"


def test_factory_defaults_are_unlimited_block() -> None:
    bus = create_event_bus(EventBusConfig(kind=EventBusKind.TCP))

    assert isinstance(bus, BrokerEventBus)
    assert bus.max_inflight_publishes is None
    assert bus.publish_overflow == "block"

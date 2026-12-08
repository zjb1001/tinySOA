"""Broker heartbeat/idle detection."""

from __future__ import annotations

import asyncio

import pytest

from tinysoa.config import EventBusConfig, EventBusKind, create_event_bus
from tinysoa.core.errors import ValidationError
from tinysoa.eventbus.broker import BrokerEventBus
from tinysoa.eventbus.stream import MessageStream


class IdleStream(MessageStream):
    """Accept writes but never deliver inbound frames."""

    def __init__(self) -> None:
        self.never = asyncio.Event()
        self.writes: list[bytes] = []
        self.closed = 0

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        self.closed += 1

    def write(self, frame: bytes) -> None:
        self.writes.append(frame)

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        await self.never.wait()
        return b""  # pragma: no cover - cancelled by heartbeat timeout


class PongStream(MessageStream):
    """Answer every ping with a pong frame."""

    def __init__(self) -> None:
        self.pings = 0
        self.pending = asyncio.Event()
        self.closed = 0

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        self.closed += 1

    def write(self, frame: bytes) -> None:
        if b'"action": "ping"' in frame:
            self.pings += 1
            self.pending.set()

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        await self.pending.wait()
        self.pending.clear()
        return b'{"type":"pong"}\n'


async def _wait_until(predicate, timeout: float = 1.0) -> None:  # type: ignore[no-untyped-def]
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.005)


async def test_idle_connection_times_out() -> None:
    stream = IdleStream()
    bus = BrokerEventBus(
        stream,
        heartbeat_interval=0.01,
        heartbeat_timeout=0.03,
    )
    await bus.start()

    await _wait_until(lambda: not bus.is_started)
    assert any(b'"action": "ping"' in frame for frame in stream.writes)
    assert not bus.is_started

    await bus.stop()


async def test_pongs_keep_connection_alive() -> None:
    stream = PongStream()
    bus = BrokerEventBus(
        stream,
        heartbeat_interval=0.01,
        heartbeat_timeout=0.05,
    )
    await bus.start()

    await _wait_until(lambda: stream.pings >= 2)
    await asyncio.sleep(0.06)
    assert bus.is_started

    await bus.stop()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"heartbeat_timeout": 1.0},
        {"heartbeat_interval": 0},
        {"heartbeat_interval": float("nan")},
        {"heartbeat_interval": 0.1, "heartbeat_timeout": 0.1},
        {"heartbeat_interval": 0.1, "heartbeat_timeout": 0.05},
    ],
)
def test_invalid_heartbeat_options_are_rejected(kwargs: dict) -> None:  # type: ignore[type-arg]
    with pytest.raises(ValidationError):
        BrokerEventBus(IdleStream(), **kwargs)


def test_factory_maps_heartbeat_options() -> None:
    bus = create_event_bus(
        EventBusConfig(
            kind=EventBusKind.TCP,
            options={
                "heartbeat_interval_s": 0.5,
                "heartbeat_timeout_s": 1.5,
            },
        )
    )

    assert isinstance(bus, BrokerEventBus)
    assert bus.heartbeat_interval == 0.5
    assert bus.heartbeat_timeout == 1.5


def test_factory_defaults_disable_heartbeat() -> None:
    bus = create_event_bus(EventBusConfig(kind=EventBusKind.TCP))

    assert isinstance(bus, BrokerEventBus)
    assert bus.heartbeat_interval is None
    assert bus.heartbeat_timeout is None

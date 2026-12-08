"""TCP connect timeout: bounded startup instead of an indefinite hang."""

from __future__ import annotations

import asyncio

import pytest

from tinysoa.config import EventBusConfig, EventBusKind, create_event_bus
from tinysoa.core.errors import UnavailableError, ValidationError
from tinysoa.eventbus.tcp import TCPEventBus, TCPMessageStream


async def test_stream_open_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow_open(*_args: object, **_kwargs: object):
        await asyncio.sleep(10)

    monkeypatch.setattr(asyncio, "open_connection", slow_open)
    stream = TCPMessageStream("127.0.0.1", 1, connect_timeout=0.01)

    with pytest.raises(UnavailableError, match="timed out after 0.01s"):
        await stream.open()


def test_stream_rejects_invalid_timeout() -> None:
    for value in (0, -1, True, float("inf")):
        with pytest.raises(ValidationError):
            TCPMessageStream(connect_timeout=value)  # type: ignore[arg-type]


def test_factory_passes_connect_timeout() -> None:
    bus = create_event_bus(
        EventBusConfig(
            kind=EventBusKind.TCP,
            options={"connect_timeout_s": 0.25},
        )
    )
    assert isinstance(bus, TCPEventBus)
    assert bus.connect_timeout == 0.25


def test_factory_defaults_to_two_seconds() -> None:
    bus = create_event_bus(EventBusConfig(kind=EventBusKind.TCP))
    assert isinstance(bus, TCPEventBus)
    assert bus.connect_timeout == 2.0


def test_option_float_rejects_invalid_values() -> None:
    config = EventBusConfig(kind=EventBusKind.TCP, options={"x": True})
    with pytest.raises(ValidationError):
        config.option_float("x", 1.0)
    with pytest.raises(ValidationError):
        config.option_float("missing", 1.0, minimum=2.0)

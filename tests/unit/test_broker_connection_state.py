"""Observable broker connection state and reconnect diagnostics."""

from __future__ import annotations

import asyncio

import pytest

from tinysoa.core.errors import UnavailableError
from tinysoa.eventbus.broker import BrokerEventBus
from tinysoa.eventbus.message import EventMessage
from tinysoa.eventbus.stream import MessageStream


class ClosingStream(MessageStream):
    """Always report EOF."""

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


class SlowOpenStream(MessageStream):
    """Block inside open() until released."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.never = asyncio.Event()

    async def open(self) -> None:
        await self.gate.wait()

    async def close(self) -> None:
        return None

    def write(self, frame: bytes) -> None:
        return None

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        await self.never.wait()
        return b""  # pragma: no cover - cancelled by stop()


class OpenRaisesStream(MessageStream):
    """Fail immediately on open()."""

    async def open(self) -> None:
        raise OSError("refused")

    async def close(self) -> None:
        return None

    def write(self, frame: bytes) -> None:
        return None

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        return b""  # pragma: no cover - never reached


class OpenRaisesOnceThenHoldStream(MessageStream):
    """Fail the first open(), then stay open."""

    def __init__(self) -> None:
        self.opened = 0
        self.never = asyncio.Event()
        self._is_open = False

    async def open(self) -> None:
        self.opened += 1
        if self.opened == 1:
            raise OSError("refused")
        self._is_open = True

    async def close(self) -> None:
        self._is_open = False

    def write(self, frame: bytes) -> None:
        return None

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        await self.never.wait()
        return b""  # pragma: no cover - cancelled by stop()


class ErrorThenHoldStream(MessageStream):
    """Fail the first read, then stay open."""

    def __init__(self) -> None:
        self.opened = 0
        self.never = asyncio.Event()
        self._is_open = False
        self._failed = False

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
        if not self._failed:
            self._failed = True
            raise OSError("boom")
        await self.never.wait()
        return b""  # pragma: no cover - cancelled by stop()


class ErrorTwiceThenHoldStream(MessageStream):
    """Fail the first two reads, then stay open."""

    def __init__(self) -> None:
        self.opened = 0
        self.failures = 0
        self.never = asyncio.Event()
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
        if self.failures < 2:
            self.failures += 1
            raise OSError(f"fail{self.failures}")
        await self.never.wait()
        return b""  # pragma: no cover - cancelled by stop()


class FailedOpensThenHoldStream(MessageStream):
    """First connection fails on read; next two opens fail; fourth holds."""

    def __init__(self) -> None:
        self.opened = 0
        self.never = asyncio.Event()
        self._is_open = False

    async def open(self) -> None:
        if self._is_open:
            return
        self.opened += 1
        if self.opened in (2, 3):
            raise OSError(f"open{self.opened}")
        self._is_open = True

    async def close(self) -> None:
        self._is_open = False

    def write(self, frame: bytes) -> None:
        return None

    async def drain(self) -> None:
        return None

    async def readline(self) -> bytes:
        if self.opened == 1:
            raise OSError("read1")
        if self.opened < 4:
            await asyncio.sleep(0)
            return b""
        await self.never.wait()
        return b""  # pragma: no cover - cancelled by stop()


class FailingResubscribeStream(MessageStream):
    """Fail the first read, then fail one resubscribe drain, then hold."""

    def __init__(self) -> None:
        self.opened = 0
        self.failures = 0
        self.never = asyncio.Event()
        self._is_open = False
        self._resubscribe_failed = False

    async def open(self) -> None:
        if not self._is_open:
            self._is_open = True
            self.opened += 1

    async def close(self) -> None:
        self._is_open = False

    def write(self, frame: bytes) -> None:
        return None

    async def drain(self) -> None:
        if self.failures == 1 and not self._resubscribe_failed:
            self._resubscribe_failed = True
            raise UnavailableError("resubscribe failed")

    async def readline(self) -> bytes:
        if self.failures < 1:
            self.failures += 1
            raise OSError("fail1")
        await self.never.wait()
        return b""  # pragma: no cover - cancelled by stop()


class OneMessageStream(MessageStream):
    """Deliver one event, then stay silent."""

    def __init__(self) -> None:
        self.never = asyncio.Event()
        self.sent = False

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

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


async def _wait_until(predicate, timeout: float = 1.0) -> None:  # type: ignore[no-untyped-def]
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.005)


def test_initial_state_is_stopped() -> None:
    bus = BrokerEventBus(ClosingStream())

    assert not bus.is_started
    assert not bus.is_connected
    assert bus.connection_state == "stopped"
    assert bus.reconnect_count == 0
    assert bus.last_error is None


async def test_initial_open_is_observable_as_connecting() -> None:
    stream = SlowOpenStream()
    bus = BrokerEventBus(stream)

    start_task = asyncio.create_task(bus.start())
    await asyncio.sleep(0.01)
    assert bus.connection_state == "connecting"
    assert not bus.is_connected

    stream.gate.set()
    await start_task
    assert bus.connection_state == "connected"
    assert bus.is_connected

    await bus.stop()


async def test_failed_start_records_last_error() -> None:
    bus = BrokerEventBus(OpenRaisesStream())

    with pytest.raises(OSError, match="refused"):
        await bus.start()
    assert bus.last_error is not None
    assert "OSError" in bus.last_error
    assert "refused" in bus.last_error
    assert bus.connection_state == "stopped"
    assert not bus.is_connected


async def test_retry_after_failed_start_clears_error() -> None:
    stream = OpenRaisesOnceThenHoldStream()
    bus = BrokerEventBus(stream)

    with pytest.raises(OSError):
        await bus.start()
    assert bus.last_error is not None

    await bus.start()
    assert bus.connection_state == "connected"
    assert bus.last_error is None
    assert bus.reconnect_count == 0

    await bus.stop()


async def test_reconnect_diagnostics_and_error_clearing() -> None:
    stream = ErrorThenHoldStream()
    bus = BrokerEventBus(
        stream,
        reconnect_attempts=2,
        reconnect_backoff=0.2,
        reconnect_max_delay=0.2,
    )
    await bus.start()
    assert bus.connection_state == "connected"
    assert bus.reconnect_count == 0
    assert bus.last_error is None

    await _wait_until(lambda: bus.connection_state == "connecting")
    assert not bus.is_connected
    assert bus.last_error is not None
    assert "OSError" in bus.last_error

    await _wait_until(
        lambda: bus.connection_state == "connected" and bus.reconnect_count == 1
    )
    assert bus.last_error is None

    await bus.stop()
    assert bus.connection_state == "stopped"


async def test_backoff_reports_connecting() -> None:
    bus = BrokerEventBus(
        ErrorThenHoldStream(),
        reconnect_attempts=2,
        reconnect_backoff=10.0,
        reconnect_max_delay=10.0,
    )
    await bus.start()

    await _wait_until(lambda: bus.connection_state == "connecting")
    assert not bus.is_connected
    assert bus.last_error is not None

    await bus.stop()


async def test_clean_eof_reports_stopped_and_last_error() -> None:
    bus = BrokerEventBus(ClosingStream())
    await bus.start()

    await _wait_until(lambda: bus.connection_state == "stopped")
    assert not bus.is_connected
    assert bus.last_error == "connection closed by peer"

    await bus.stop()


async def test_stopping_state_and_is_connected() -> None:
    stream = OneMessageStream()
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
    assert bus.connection_state == "stopping"
    assert not bus.is_connected

    await stop_task
    assert bus.connection_state == "stopped"


async def test_failed_reopens_are_not_counted() -> None:
    stream = FailedOpensThenHoldStream()
    bus = BrokerEventBus(
        stream,
        reconnect_attempts=3,
        reconnect_backoff=0.0,
        reconnect_max_delay=0.0,
    )
    await bus.start()

    await _wait_until(
        lambda: bus.connection_state == "connected" and stream.opened == 4
    )
    assert bus.reconnect_count == 1
    assert bus.last_error is None

    await bus.stop()


async def test_resubscribe_failure_is_not_counted_as_reconnect() -> None:
    stream = FailingResubscribeStream()
    bus = BrokerEventBus(
        stream,
        reconnect_attempts=3,
        reconnect_backoff=0.0,
        reconnect_max_delay=0.0,
    )
    await bus.start()
    bus.subscribe("demo.topic", _noop_handler)

    await _wait_until(
        lambda: bus.connection_state == "connected" and bus.reconnect_count == 1
    )
    assert stream._resubscribe_failed is True
    assert bus.last_error is None

    await bus.stop()


async def test_reconnect_count_resets_on_restart_with_retained_handlers() -> None:
    stream = ErrorTwiceThenHoldStream()
    bus = BrokerEventBus(
        stream,
        reconnect_attempts=1,
        reconnect_backoff=0.0,
        reconnect_max_delay=0.0,
    )
    await bus.start()
    bus.subscribe("demo.topic", _noop_handler)

    await _wait_until(lambda: bus.connection_state == "stopped")
    assert bus.reconnect_count == 1
    assert bus.last_error is not None

    await bus.start()
    assert bus.reconnect_count == 0
    await _wait_until(lambda: bus.connection_state == "connected")
    assert bus.reconnect_count == 0
    assert bus.get_subscribers_count("demo.topic") == 1

    await bus.stop()


async def test_exhaustion_counts_only_successful_reconnects() -> None:
    stream = ClosingStream()
    bus = BrokerEventBus(
        stream,
        reconnect_attempts=2,
        reconnect_backoff=0.0,
        reconnect_max_delay=0.0,
    )
    await bus.start()

    await _wait_until(lambda: bus.connection_state == "stopped")
    assert stream.opened == 3
    assert bus.reconnect_count == 2
    assert bus.last_error == "connection closed by peer"

    await bus.stop()


async def _noop_handler(_message: EventMessage) -> None:
    return None

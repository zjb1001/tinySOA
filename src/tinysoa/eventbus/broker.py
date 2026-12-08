from __future__ import annotations

import asyncio
import json
import logging
import math
from typing import Dict, List, Optional

from tinysoa.core.errors import StateError, UnavailableError, ValidationError

from .bus import EventHandler, ManagedEventBus, Subscription, Topology
from .message import EventMessage
from .stream import MessageStream

logger = logging.getLogger(__name__)


class BrokerEventBus(ManagedEventBus):
    """EventBus client for the tinySOA broker wire protocol.

    Topology ``BROKER``.  The transport is an injected :class:`MessageStream`;
    this class owns subscription bookkeeping, the newline-delimited JSON
    control protocol, the reader task, and dispatch to async handlers.  It knows
    nothing about TCP or any other concrete transport.
    """

    topology = Topology.BROKER

    def __init__(
        self,
        stream: MessageStream,
        *,
        name: str = "broker",
        reconnect_attempts: int = 0,
        reconnect_backoff: float = 0.1,
        reconnect_max_delay: float = 5.0,
        write_timeout: Optional[float] = None,
    ):
        super().__init__()
        if (
            isinstance(reconnect_attempts, bool)
            or not isinstance(reconnect_attempts, int)
            or reconnect_attempts < 0
        ):
            raise ValidationError("reconnect_attempts must be an integer >= 0")
        for field_name, value in (
            ("reconnect_backoff", reconnect_backoff),
            ("reconnect_max_delay", reconnect_max_delay),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
            ):
                raise ValidationError(f"{field_name} must be a finite number >= 0")
        if write_timeout is not None:
            if (
                isinstance(write_timeout, bool)
                or not isinstance(write_timeout, (int, float))
                or not math.isfinite(write_timeout)
                or write_timeout <= 0
            ):
                raise ValidationError("write_timeout must be a positive number")

        self._stream = stream
        self._name = name
        self._reconnect_attempts = reconnect_attempts
        self._reconnect_backoff = float(reconnect_backoff)
        self._reconnect_max_delay = float(reconnect_max_delay)
        self._write_timeout = None if write_timeout is None else float(write_timeout)
        self._reader_task: Optional[asyncio.Task[None]] = None
        self._handlers: Dict[str, List[Subscription]] = {}
        self._started = False
        self._stopping = False

    @property
    def is_started(self) -> bool:
        return self._started

    @property
    def reconnect_attempts(self) -> int:
        return self._reconnect_attempts

    @property
    def write_timeout(self) -> Optional[float]:
        return self._write_timeout

    async def start(self) -> None:
        """Open the stream and start the reader/reconnect task."""
        if self._started:
            return
        if self._reader_task is not None and not self._reader_task.done():
            # A reconnect loop is already running: the connection is merely
            # degraded, not stopped.  Starting a second reader would clobber
            # ``_reader_task`` and leave an orphan reading the same stream.
            return
        await self._stream.open()
        self._stopping = False
        self._started = True
        self._reader_task = asyncio.create_task(
            self._run(),
            name=f"tinysoa-{self._name}-reader",
        )

    async def stop(self) -> None:
        """Close the stream; safe to call more than once."""
        if not self._started and self._reader_task is None:
            return
        self._stopping = True
        self._started = False
        reader_task, self._reader_task = self._reader_task, None
        if reader_task is not None:
            reader_task.cancel()
            try:
                await reader_task
            except asyncio.CancelledError:
                pass
        await self._stream.close()
        self._handlers.clear()
        self._clear_registrations()
        self._stopping = False

    async def publish(self, message: EventMessage) -> None:
        """Send one event through the broker stream."""
        stream = self._require_stream()
        frame = {"action": "publish", "message": message.to_dict()}
        stream.write(json.dumps(frame).encode("utf-8") + b"\n")
        await self._drain(label="publish")

    async def _drain(self, *, label: str) -> None:
        """Wait for the stream to flush, optionally bounded by ``write_timeout``.

        The timeout bounds the *caller's wait*, not the transport buffer: a
        frame already written may still be delivered, so a retry may duplicate
        it (at-least-once semantics).
        """
        if self._write_timeout is None:
            await self._stream.drain()
            return
        try:
            await asyncio.wait_for(self._stream.drain(), timeout=self._write_timeout)
        except asyncio.TimeoutError as exc:
            raise UnavailableError(
                f"broker {label} drain timed out after {self._write_timeout}s"
            ) from exc

    def subscribe(self, topic: str, handler: EventHandler) -> Subscription:
        """Register a local handler and ask the broker for the topic."""
        stream = self._require_stream()
        subscription = Subscription.new(topic, handler)
        self._handlers.setdefault(topic, []).append(subscription)
        stream.write(
            json.dumps({"action": "subscribe", "topic": topic}).encode("utf-8") + b"\n"
        )
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        """Remove a local handler and tell the broker to stop sending the topic.

        Cleanup is best-effort: after a disconnect the local handler is dropped
        without raising, so callers can always unwind safely.
        """
        handlers = self._handlers.get(subscription.topic, [])
        remaining = [sub for sub in handlers if sub.id != subscription.id]
        if remaining:
            self._handlers[subscription.topic] = remaining
        else:
            self._handlers.pop(subscription.topic, None)
        if not self._started:
            return
        try:
            self._stream.write(
                json.dumps(
                    {"action": "unsubscribe", "topic": subscription.topic}
                ).encode("utf-8")
                + b"\n"
            )
        except StateError:
            pass

    def get_subscribers_count(self, topic: str) -> int:
        """Return the number of *local* handlers for a topic."""
        return len(self._handlers.get(topic, []))

    def _require_stream(self) -> MessageStream:
        if not self._started:
            raise StateError("BrokerEventBus is not started; call await start() first")
        return self._stream

    async def _run(self) -> None:
        """Read frames, reconnecting and resubscribing on transport loss."""
        attempt = 0
        first_connection = True
        while not self._stopping:
            try:
                await self._stream.open()
                if not first_connection:
                    await self._resubscribe()
                first_connection = False
                self._started = True
                # Only real message traffic proves the connection is healthy;
                # control acks (e.g. "subscribed") must not reset the budget,
                # or a flapping broker would make reconnects unbounded.
                delivered = await self._read_until_closed()
                if delivered:
                    attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("broker connection lost: %s", exc)
            finally:
                self._started = False
                if not self._stopping:
                    try:
                        await self._stream.close()
                    except Exception:  # noqa: BLE001 - keep reconnect loop alive
                        logger.exception("broker stream close failed")

            if self._stopping or self._reconnect_attempts <= 0:
                break
            if attempt >= self._reconnect_attempts:
                break
            attempt += 1
            # Clamp the exponent before converting to float so a very large
            # reconnect_attempts cannot raise OverflowError out of the loop.
            exponent = min(attempt - 1, 60)
            delay = min(
                self._reconnect_backoff * (2.0**exponent),
                self._reconnect_max_delay,
            )
            if delay > 0:
                await asyncio.sleep(delay)

        self._started = False

    async def _resubscribe(self) -> None:
        for topic in list(self._handlers):
            self._stream.write(
                json.dumps({"action": "subscribe", "topic": topic}).encode("utf-8")
                + b"\n"
            )
        if self._handlers:
            await self._drain(label="resubscribe")

    async def _read_until_closed(self) -> bool:
        """Read and dispatch frames; return whether a message was delivered."""
        delivered = False
        while True:
            line = await self._stream.readline()
            if not line:
                return delivered
            try:
                data = json.loads(line.decode("utf-8").strip())
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if data.get("type") != "message":
                continue
            try:
                message = EventMessage.from_dict(data["message"])
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("dropping malformed broker event: %s", exc)
                continue
            delivered = True
            handlers = list(self._handlers.get(message.topic, []))
            for subscription in handlers:
                try:
                    await subscription.handler(message)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "broker event handler failed for topic %s", message.topic
                    )

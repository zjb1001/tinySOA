from __future__ import annotations

import asyncio
import json
import logging
import math
from collections import deque
from typing import Deque, Dict, List, Optional

from tinysoa.core.errors import StateError, UnavailableError, ValidationError

from .bus import EventHandler, ManagedEventBus, Subscription, Topology
from .message import EventMessage
from .stream import MessageStream

logger = logging.getLogger(__name__)


def _is_finite_number(value: object) -> bool:
    """Return whether ``value`` is a finite int/float; huge ints are not."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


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
        reconnect_stable: float = 5.0,
        write_timeout: Optional[float] = None,
        max_inflight_publishes: Optional[int] = None,
        publish_overflow: str = "block",
        heartbeat_interval: Optional[float] = None,
        heartbeat_timeout: Optional[float] = None,
        shutdown_timeout: Optional[float] = None,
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
            if not _is_finite_number(value) or value < 0:
                raise ValidationError(f"{field_name} must be a finite number >= 0")
        if not _is_finite_number(reconnect_stable) or reconnect_stable <= 0:
            raise ValidationError("reconnect_stable must be a positive number")
        if write_timeout is not None:
            if not _is_finite_number(write_timeout) or write_timeout <= 0:
                raise ValidationError("write_timeout must be a positive number")
        if max_inflight_publishes is not None:
            if (
                isinstance(max_inflight_publishes, bool)
                or not isinstance(max_inflight_publishes, int)
                or max_inflight_publishes < 1
            ):
                raise ValidationError("max_inflight_publishes must be an integer >= 1")
        if publish_overflow not in ("block", "error", "drop"):
            raise ValidationError(
                "publish_overflow must be one of 'block', 'error', 'drop'"
            )
        if heartbeat_interval is None:
            if heartbeat_timeout is not None:
                raise ValidationError(
                    "heartbeat_timeout requires heartbeat_interval to be set"
                )
        else:
            if not _is_finite_number(heartbeat_interval) or heartbeat_interval <= 0:
                raise ValidationError("heartbeat_interval must be a positive number")
            if heartbeat_timeout is None:
                heartbeat_timeout = heartbeat_interval * 3.0
                if not _is_finite_number(heartbeat_timeout):
                    raise ValidationError(
                        "heartbeat_timeout derived from heartbeat_interval "
                        "must be finite"
                    )
            elif (
                not _is_finite_number(heartbeat_timeout)
                or heartbeat_timeout <= heartbeat_interval
            ):
                raise ValidationError(
                    "heartbeat_timeout must be greater than heartbeat_interval"
                )
        if shutdown_timeout is not None:
            if not _is_finite_number(shutdown_timeout) or shutdown_timeout <= 0:
                raise ValidationError("shutdown_timeout must be a positive number")

        self._stream = stream
        self._name = name
        self._reconnect_attempts = reconnect_attempts
        self._reconnect_backoff = float(reconnect_backoff)
        self._reconnect_max_delay = float(reconnect_max_delay)
        self._reconnect_stable = float(reconnect_stable)
        self._write_timeout = None if write_timeout is None else float(write_timeout)
        self._max_inflight_publishes = max_inflight_publishes
        self._publish_overflow = publish_overflow
        self._inflight_publishes = 0
        self._dropped_publishes = 0
        self._publish_waiters: Deque[asyncio.Future[None]] = deque()
        self._publish_open = True
        self._heartbeat_interval = (
            None if heartbeat_interval is None else float(heartbeat_interval)
        )
        self._heartbeat_timeout = (
            None if heartbeat_timeout is None else float(heartbeat_timeout)
        )
        self._shutdown_timeout = (
            None if shutdown_timeout is None else float(shutdown_timeout)
        )
        self._active_handlers = 0
        self._publish_epoch = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._reader_task: Optional[asyncio.Task[None]] = None
        self._handlers: Dict[str, List[Subscription]] = {}
        self._started = False
        self._stopping = False
        self._connecting = False
        self._inbound_seen = False
        self._reconnect_count = 0
        self._last_error: Optional[str] = None

    @property
    def is_started(self) -> bool:
        return self._started

    @property
    def is_connected(self) -> bool:
        return self._started and not self._stopping

    @property
    def connection_state(self) -> str:
        """Return ``stopped``, ``connecting``, ``connected`` or ``stopping``."""
        if self._stopping:
            return "stopping"
        if self._started:
            return "connected"
        if self._connecting or (
            self._reader_task is not None and not self._reader_task.done()
        ):
            return "connecting"
        return "stopped"

    @property
    def reconnect_count(self) -> int:
        return self._reconnect_count

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    @property
    def reconnect_attempts(self) -> int:
        return self._reconnect_attempts

    @property
    def reconnect_stable(self) -> float:
        return self._reconnect_stable

    @property
    def write_timeout(self) -> Optional[float]:
        return self._write_timeout

    @property
    def max_inflight_publishes(self) -> Optional[int]:
        return self._max_inflight_publishes

    @property
    def publish_overflow(self) -> str:
        return self._publish_overflow

    @property
    def inflight_publishes(self) -> int:
        return self._inflight_publishes

    @property
    def dropped_publishes(self) -> int:
        return self._dropped_publishes

    @property
    def heartbeat_interval(self) -> Optional[float]:
        return self._heartbeat_interval

    @property
    def heartbeat_timeout(self) -> Optional[float]:
        return self._heartbeat_timeout

    @property
    def shutdown_timeout(self) -> Optional[float]:
        return self._shutdown_timeout

    @property
    def active_handlers(self) -> int:
        return self._active_handlers

    def _refresh_idle(self) -> None:
        if self._inflight_publishes == 0 and self._active_handlers == 0:
            self._idle.set()
        else:
            self._idle.clear()

    async def start(self) -> None:
        """Open the stream and start the reader/reconnect task."""
        if self._started:
            return
        if self._reader_task is not None and not self._reader_task.done():
            # A reconnect loop is already running: the connection is merely
            # degraded, not stopped.  Starting a second reader would clobber
            # ``_reader_task`` and leave an orphan reading the same stream.
            return
        self._stopping = False
        self._publish_open = True
        self._reconnect_count = 0
        self._last_error = None
        self._connecting = True
        try:
            await self._stream.open()
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self._connecting = False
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
        self._publish_open = False
        self._abort_publish_waiters()
        reader_task, self._reader_task = self._reader_task, None
        error: Optional[BaseException] = None
        try:
            if self._shutdown_timeout is not None:
                loop = asyncio.get_running_loop()
                deadline = loop.time() + self._shutdown_timeout
                while self._inflight_publishes or self._active_handlers:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        logger.warning(
                            "broker shutdown drain timed out after %ss",
                            self._shutdown_timeout,
                        )
                        break
                    try:
                        await asyncio.wait_for(self._idle.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        logger.warning(
                            "broker shutdown drain timed out after %ss",
                            self._shutdown_timeout,
                        )
                        break
        finally:
            self._started = False
            if reader_task is not None:
                reader_task.cancel()
                grace = (
                    self._shutdown_timeout
                    if self._shutdown_timeout is not None
                    else 1.0
                )
                try:
                    await asyncio.wait_for(reader_task, timeout=grace)
                except asyncio.CancelledError:
                    pass
                except asyncio.TimeoutError:
                    logger.warning("broker reader did not stop within %ss", grace)
                except Exception as exc:
                    # Finish cleanup, then surface an unexpected reader failure
                    # instead of silently converting it into "stopped".
                    error = exc
            await self._stream.close()
            self._handlers.clear()
            self._clear_registrations()
            self._stopping = False
            if self._inflight_publishes or self._active_handlers:
                # Work abandoned past the drain deadline: neutralise the
                # accounting so a later start()/stop() does not inherit it.
                self._publish_epoch += 1
                self._inflight_publishes = 0
                self._active_handlers = 0
                self._refresh_idle()
        if error is not None:
            raise error

    async def _acquire_publish_slot(self, epoch: int) -> bool:
        if not self._publish_open:
            raise StateError("BrokerEventBus is stopping")
        limit = self._max_inflight_publishes
        if limit is None:
            self._inflight_publishes += 1
            self._refresh_idle()
            return True
        if self._inflight_publishes < limit and not self._publish_waiters:
            self._inflight_publishes += 1
            self._refresh_idle()
            return True
        if self._publish_overflow == "error":
            raise UnavailableError(f"broker publish queue full (max {limit})")
        if self._publish_overflow == "drop":
            self._dropped_publishes += 1
            return False
        # block: queue in FIFO order; a released slot is handed directly to
        # the oldest waiter so a hot publisher cannot overtake it.
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._publish_waiters.append(waiter)
        try:
            await waiter
        except asyncio.CancelledError:
            if waiter.done() and not waiter.cancelled():
                # The slot was handed to us before cancellation: pass it on.
                self._handoff_or_release(epoch)
            else:
                try:
                    self._publish_waiters.remove(waiter)
                except ValueError:
                    pass
            raise
        return True

    def _handoff_or_release(self, epoch: int) -> None:
        if epoch != self._publish_epoch:
            return  # accounting was reset by a timed-out shutdown
        while self._publish_waiters:
            waiter = self._publish_waiters.popleft()
            if waiter.done():
                continue
            waiter.set_result(None)
            self._refresh_idle()
            return  # slot transferred; the in-flight count is unchanged
        self._inflight_publishes -= 1
        self._refresh_idle()

    def _release_publish_slot(self, epoch: int) -> None:
        self._handoff_or_release(epoch)

    def _abort_publish_waiters(self) -> None:
        while self._publish_waiters:
            waiter = self._publish_waiters.popleft()
            if not waiter.done():
                waiter.set_exception(StateError("BrokerEventBus is stopping"))

    async def publish(self, message: EventMessage) -> None:
        """Send one event through the broker stream.

        With ``max_inflight_publishes`` set, at most that many publishes may
        be in flight; overflow follows ``publish_overflow``.  The ``block``
        policy queues waiters FIFO and hands released slots to the oldest one.
        """
        stream = self._require_stream()
        epoch = self._publish_epoch
        if not await self._acquire_publish_slot(epoch):
            return
        try:
            frame = {"action": "publish", "message": message.to_dict()}
            stream.write(json.dumps(frame).encode("utf-8") + b"\n")
            await self._drain(label="publish")
        finally:
            self._release_publish_slot(epoch)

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
        if self._started:
            return self._stream
        if self._reader_task is not None and not self._reader_task.done():
            raise UnavailableError(
                "BrokerEventBus connection is unavailable while reconnecting"
            )
        raise StateError("BrokerEventBus is not started; call await start() first")

    async def _run(self) -> None:
        """Read frames, reconnecting and resubscribing on transport loss."""
        attempt = 0
        # A fresh start with no registered handlers has nothing to replay.  If
        # handlers survived an earlier run (start() again without stop()), the
        # new connection must resubscribe them.
        first_connection = not bool(self._handlers)
        had_connection = False
        while not self._stopping:
            connected_at: Optional[float] = None
            uptime = 0.0
            try:
                await self._stream.open()
                self._last_error = None
                self._started = True
                # Mark the connection usable before resubscribing so a
                # concurrent unsubscribe() still reaches the wire.
                connected_at = asyncio.get_running_loop().time()
                if not first_connection:
                    await self._resubscribe()
                first_connection = False
                if had_connection:
                    self._reconnect_count += 1
                had_connection = True
                self._inbound_seen = False
                await self._read_until_closed()
                if not self._stopping:
                    self._last_error = "connection closed by peer"
            except asyncio.CancelledError:
                raise
            except (OSError, ValueError, EOFError, UnavailableError) as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("broker connection lost: %s", exc)
            finally:
                if connected_at is not None:
                    uptime = asyncio.get_running_loop().time() - connected_at
                self._started = False
                if not self._stopping:
                    try:
                        await self._stream.close()
                    except Exception:  # noqa: BLE001 - keep reconnect loop alive
                        logger.exception("broker stream close failed")

            # Reset the budget only after a connection proved stable for a
            # while.  A flapping broker that accepts, sends one frame (ack or
            # event), and drops must keep consuming the budget.  With heartbeat
            # enabled, uptime alone is not proof: a silent half-open link looks
            # stable until the timeout fires, so require inbound traffic too.
            if uptime >= self._reconnect_stable and (
                self._heartbeat_interval is None or self._inbound_seen
            ):
                attempt = 0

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

    async def _read_until_closed(self) -> None:
        """Read and dispatch frames; probe an idle link with heartbeats."""
        loop = asyncio.get_running_loop()
        last_inbound = loop.time()
        while True:
            if self._stopping:
                return
            interval = self._heartbeat_interval
            if interval is None:
                line = await self._stream.readline()
            else:
                timeout = self._heartbeat_timeout
                assert timeout is not None  # guaranteed by __init__
                idle = loop.time() - last_inbound
                if idle >= timeout:
                    raise UnavailableError(
                        f"broker heartbeat timed out after {timeout}s"
                    )
                wait = min(interval, timeout - idle)
                try:
                    line = await asyncio.wait_for(self._stream.readline(), timeout=wait)
                except asyncio.TimeoutError:
                    # No inbound traffic for one interval: ask the broker to
                    # prove the connection is still alive.
                    try:
                        self._stream.write(
                            json.dumps({"action": "ping"}).encode("utf-8") + b"\n"
                        )
                    except StateError as exc:
                        raise UnavailableError(
                            "broker stream closed while sending heartbeat"
                        ) from exc
                    continue
            if not line:
                return
            if self._stopping:
                # Shutdown started while this read was pending: do not start
                # new handler work.
                return
            self._inbound_seen = True
            last_inbound = loop.time()
            try:
                data = json.loads(line.decode("utf-8").strip())
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict) or data.get("type") != "message":
                continue
            try:
                message = EventMessage.from_dict(data["message"])
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("dropping malformed broker event: %s", exc)
                continue
            handlers = list(self._handlers.get(message.topic, []))
            for subscription in handlers:
                self._active_handlers += 1
                self._refresh_idle()
                try:
                    await subscription.handler(message)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "broker event handler failed for topic %s", message.topic
                    )
                finally:
                    self._active_handlers -= 1
                    self._refresh_idle()
            # Handler time is not link idleness: restart the idle clock now so a
            # slow handler cannot make a healthy connection look dead.
            last_inbound = loop.time()

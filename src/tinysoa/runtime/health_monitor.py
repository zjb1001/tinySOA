"""Long-lived health monitoring that publishes control-plane health facts.

The monitor is a *decision* component in the control-plane model: it observes
service health and publishes facts on the ``InternalEventDispatcher``.  It does
not carry policy beyond transition detection, and it never touches the business
``EventBus``.

Semantics:

- one ``SERVICE_UNHEALTHY`` per transition into UNHEALTHY (including the first
  observation of an unhealthy service);
- one ``SERVICE_READY`` (with ``recovered=True``) per unhealthy -> healthy
  transition;
- ``UNKNOWN`` results update the baseline without publishing a fact;
- only ``RUNNING`` services are checked; stopped/terminated facts belong to the
  lifecycle (``SERVICE_STOPPED``), so the monitor clears their baseline;
- a checker exception is isolated into an unhealthy result for that service.

``check_once`` is not reentrant: a nested call from a subscriber is ignored so
fact ordering cannot invert.  Facts are committed before delivery; if delivery
is cancelled, the facts that were not delivered are rolled back and emitted by
the next check.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from tinysoa.core.errors import ValidationError
from tinysoa.core.model import Service, ServiceStatus
from tinysoa.runtime.container import Container
from tinysoa.runtime.internal_events import (
    InternalEvent,
    InternalEventDispatcher,
)
from tinysoa.runtime.lifecycle import (
    DefaultHealthChecker,
    HealthChecker,
    HealthCheckResult,
    HealthStatus,
)

logger = logging.getLogger(__name__)


class HealthMonitor:
    """Periodically check services and publish health transitions.

    Parameters
    ----------
    container:
        Source of the services to check.
    dispatcher:
        Control-plane dispatcher that receives the health facts.
    health_checker:
        Checker used for every service; defaults to
        :class:`~tinysoa.runtime.lifecycle.DefaultHealthChecker`.
    interval_s:
        Delay between periodic checks while :meth:`start` is active.
    service_ids:
        Optional allow-list of service ids.  ``None`` checks every service in
        the container.

    The monitor is single-event-loop oriented.  ``check_once`` is not
    reentrant: a nested call from a subscriber is ignored (and logged) to keep
    the delivered fact order consistent with the committed state.
    """

    def __init__(
        self,
        container: Container,
        dispatcher: InternalEventDispatcher,
        *,
        health_checker: Optional[HealthChecker] = None,
        interval_s: float = 5.0,
        service_ids: Optional[Iterable[int]] = None,
    ) -> None:
        if not callable(getattr(container, "list_services", None)):
            raise ValidationError("HealthMonitor.container must expose list_services()")
        if not callable(getattr(dispatcher, "publish", None)):
            raise ValidationError("HealthMonitor.dispatcher must expose publish()")
        checker = health_checker or DefaultHealthChecker()
        if not callable(getattr(checker, "check", None)):
            raise ValidationError("HealthMonitor.health_checker must expose check()")
        if interval_s <= 0:
            raise ValidationError("HealthMonitor.interval_s must be > 0")

        selected: Optional[frozenset[int]] = None
        if service_ids is not None:
            selected = frozenset(service_ids)
            for service_id in selected:
                if not isinstance(service_id, int) or service_id < 0:
                    raise ValidationError(
                        "HealthMonitor.service_ids must contain ids >= 0"
                    )

        self._container = container
        self._dispatcher = dispatcher
        self._health_checker = checker
        self._interval_s = float(interval_s)
        self._service_ids = selected
        self._last_status: Dict[int, HealthStatus] = {}
        self._checking = False
        self._lifecycle_lock = asyncio.Lock()
        self._task: Optional[asyncio.Task[None]] = None

    @property
    def running(self) -> bool:
        """Whether the periodic loop is currently active."""
        return self._task is not None and not self._task.done()

    def last_status(self, service_id: int) -> Optional[HealthStatus]:
        """Return the most recently observed health status for a service."""
        return self._last_status.get(service_id)

    async def check_once(self) -> Dict[int, HealthCheckResult]:
        """Check every monitored service and publish transition facts.

        Returns the results keyed by service id.  Repeated calls with an
        unchanged status publish nothing.  A reentrant call (from a subscriber)
        is ignored and returns an empty mapping.  If delivery is cancelled,
        facts that were not delivered are rolled back and emitted by the next
        check.
        """
        if self._checking:
            logger.warning("reentrant HealthMonitor.check_once ignored")
            return {}
        self._checking = True
        try:
            results, pending = self._collect()
            for index, (_, _, _, event) in enumerate(pending):
                try:
                    await self._dispatcher.publish(event)
                except BaseException:
                    self._rollback(pending[index:])
                    raise
            return results
        finally:
            self._checking = False

    async def start(self) -> None:
        """Create the periodic loop; its first check runs inside the task."""
        async with self._lifecycle_lock:
            if self.running:
                return
            self._task = asyncio.create_task(
                self._run(), name=f"tinysoa-health-monitor-{id(self):x}"
            )

    async def stop(self) -> None:
        """Stop the periodic loop; safe to call when not running."""
        async with self._lifecycle_lock:
            task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        if task is asyncio.current_task():
            # Called from a subscriber running inside the monitor task: do not
            # await ourselves; cancellation is delivered when the handler returns.
            return
        results = await asyncio.gather(task, return_exceptions=True)
        error = results[0]
        if isinstance(error, BaseException) and not isinstance(
            error, asyncio.CancelledError
        ):
            logger.error("health monitor task failed before stop", exc_info=error)

    async def _run(self) -> None:
        while True:
            try:
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("health monitor check failed; continuing")
            await asyncio.sleep(self._interval_s)

    def _collect(
        self,
    ) -> Tuple[
        Dict[int, HealthCheckResult],
        List[Tuple[int, Optional[HealthStatus], HealthStatus, InternalEvent]],
    ]:
        results: Dict[int, HealthCheckResult] = {}
        pending: List[
            Tuple[int, Optional[HealthStatus], HealthStatus, InternalEvent]
        ] = []
        committed: List[Tuple[int, Optional[HealthStatus], HealthStatus]] = []
        try:
            for service in self._container.list_services():
                if (
                    self._service_ids is not None
                    and service.id not in self._service_ids
                ):
                    continue
                if service.status is not ServiceStatus.RUNNING:
                    # Lifecycle owns stopped/terminated facts; a service that is
                    # not running has no health baseline to publish.
                    self._last_status.pop(service.id, None)
                    continue
                result = self._check_service(service)
                results[service.id] = result
                previous = self._last_status.get(service.id)
                event = self._transition_event(service, result, previous)
                self._last_status[service.id] = result.status
                committed.append((service.id, previous, result.status))
                if event is not None:
                    pending.append((service.id, previous, result.status, event))
        except BaseException:
            self._rollback_committed(committed)
            raise
        return results, pending

    def _rollback_committed(
        self,
        committed: List[Tuple[int, Optional[HealthStatus], HealthStatus]],
    ) -> None:
        for service_id, previous, new_status in reversed(committed):
            if self._last_status.get(service_id) is not new_status:
                continue
            if previous is None:
                self._last_status.pop(service_id, None)
            else:
                self._last_status[service_id] = previous

    def _rollback(
        self,
        pending: List[Tuple[int, Optional[HealthStatus], HealthStatus, InternalEvent]],
    ) -> None:
        for service_id, previous, new_status, _ in pending:
            if self._last_status.get(service_id) is not new_status:
                continue
            if previous is None:
                self._last_status.pop(service_id, None)
            else:
                self._last_status[service_id] = previous

    def _check_service(self, service: Service) -> HealthCheckResult:
        try:
            result = self._health_checker.check(service)
        except Exception as exc:  # isolate one bad checker from the loop
            logger.exception("health checker failed for service %s", service.id)
            return HealthCheckResult(
                HealthStatus.UNHEALTHY,
                f"health checker raised {type(exc).__name__}: {exc}",
            )
        if not isinstance(result, HealthCheckResult):
            logger.error(
                "health checker returned %s for service %s",
                type(result).__name__,
                service.id,
            )
            return HealthCheckResult(
                HealthStatus.UNHEALTHY,
                f"health checker returned {type(result).__name__}",
            )
        if not isinstance(result.status, HealthStatus):
            logger.error("health checker returned an invalid status for %s", service.id)
            return HealthCheckResult(
                HealthStatus.UNHEALTHY, "health checker returned an invalid status"
            )
        if result.checked_at is not None and not isinstance(
            result.checked_at, datetime
        ):
            result = HealthCheckResult(
                result.status,
                result.message,
                datetime.now(timezone.utc),
            )
        return result

    def _transition_event(
        self,
        service: Service,
        result: HealthCheckResult,
        previous: Optional[HealthStatus],
    ) -> Optional[InternalEvent]:
        details: Dict[str, Any] = {}
        if result.message:
            details["message"] = result.message
        if result.checked_at is not None:
            details["checked_at"] = result.checked_at.isoformat()

        if (
            result.status is HealthStatus.UNHEALTHY
            and previous is not HealthStatus.UNHEALTHY
        ):
            return InternalEvent.service_unhealthy(service.id, **details)
        if result.status is HealthStatus.HEALTHY and previous is HealthStatus.UNHEALTHY:
            return InternalEvent.service_ready(service.id, recovered=True, **details)
        return None

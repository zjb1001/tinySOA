"""HealthMonitor control-plane facts and lifecycle."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Dict, List, Union

import pytest

from tinysoa.core.errors import ValidationError
from tinysoa.core.model import Service
from tinysoa.runtime import (
    Container,
    HealthChecker,
    HealthCheckResult,
    HealthMonitor,
    HealthStatus,
    InternalEvent,
    InternalEventDispatcher,
    InternalEventType,
)


class StubChecker(HealthChecker):
    """Health checker driven by a mutable per-service status map."""

    def __init__(self, statuses: Dict[int, Union[HealthStatus, Exception]]) -> None:
        self.statuses = statuses

    def check(self, service: Service) -> HealthCheckResult:
        value = self.statuses[service.id]
        if isinstance(value, Exception):
            raise value
        return HealthCheckResult(value, f"status={value.value}")


def make_service(service_id: int = 1, name: str = "svc") -> Service:
    service = Service(name=name, id=service_id, version="1.0.0")
    service.register()
    service.start()
    return service


def capture(
    dispatcher: InternalEventDispatcher, event_type: InternalEventType
) -> List[InternalEvent]:
    events: List[InternalEvent] = []

    async def handler(event: InternalEvent) -> None:
        events.append(event)

    dispatcher.subscribe(event_type, handler)
    return events


def test_service_unhealthy_factory() -> None:
    event = InternalEvent.service_unhealthy(0x10, message="database is down")

    assert event.event_type is InternalEventType.SERVICE_UNHEALTHY
    assert event.source_service_id == 0x10
    assert event.related_service_id == 0x10
    assert event.details["health"] == "unhealthy"
    assert event.details["message"] == "database is down"


async def test_unhealthy_transition_is_published_once() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: HealthStatus.HEALTHY
    }
    dispatcher = InternalEventDispatcher()
    unhealthy = capture(dispatcher, InternalEventType.SERVICE_UNHEALTHY)
    monitor = HealthMonitor(container, dispatcher, health_checker=StubChecker(statuses))

    await monitor.check_once()
    assert unhealthy == []

    statuses[service.id] = HealthStatus.UNHEALTHY
    await monitor.check_once()
    await monitor.check_once()

    assert len(unhealthy) == 1
    assert unhealthy[0].details["health"] == "unhealthy"
    assert unhealthy[0].details["message"] == "status=unhealthy"
    assert isinstance(unhealthy[0].details["checked_at"], str)
    assert monitor.last_status(service.id) is HealthStatus.UNHEALTHY


async def test_recovery_publishes_ready_fact() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: HealthStatus.UNHEALTHY
    }
    dispatcher = InternalEventDispatcher()
    ready = capture(dispatcher, InternalEventType.SERVICE_READY)
    monitor = HealthMonitor(container, dispatcher, health_checker=StubChecker(statuses))

    await monitor.check_once()  # baseline: unhealthy
    statuses[service.id] = HealthStatus.HEALTHY
    await monitor.check_once()

    assert len(ready) == 1
    assert ready[0].details["recovered"] is True
    assert ready[0].details["status"] == "running"
    assert monitor.last_status(service.id) is HealthStatus.HEALTHY


async def test_unknown_status_does_not_publish() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: HealthStatus.UNKNOWN
    }
    dispatcher = InternalEventDispatcher()
    unhealthy = capture(dispatcher, InternalEventType.SERVICE_UNHEALTHY)
    ready = capture(dispatcher, InternalEventType.SERVICE_READY)
    monitor = HealthMonitor(container, dispatcher, health_checker=StubChecker(statuses))

    await monitor.check_once()

    assert unhealthy == []
    assert ready == []
    assert monitor.last_status(service.id) is HealthStatus.UNKNOWN


async def test_stopped_service_is_not_health_checked() -> None:
    service = make_service()
    service.stop()
    container = Container()
    container.add_service(service)
    dispatcher = InternalEventDispatcher()
    unhealthy = capture(dispatcher, InternalEventType.SERVICE_UNHEALTHY)
    monitor = HealthMonitor(container, dispatcher)

    results = await monitor.check_once()

    assert results == {}
    assert unhealthy == []
    assert monitor.last_status(service.id) is None


async def test_invalid_checker_result_is_isolated() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    dispatcher = InternalEventDispatcher()
    unhealthy = capture(dispatcher, InternalEventType.SERVICE_UNHEALTHY)

    class BadChecker(HealthChecker):
        def check(self, service: Service) -> HealthCheckResult:
            return object()  # type: ignore[return-value]

    monitor = HealthMonitor(container, dispatcher, health_checker=BadChecker())

    results = await monitor.check_once()

    assert results[service.id].status is HealthStatus.UNHEALTHY
    assert "returned object" in results[service.id].message
    assert len(unhealthy) == 1


async def test_malformed_checked_at_is_normalized() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    dispatcher = InternalEventDispatcher()

    class WeirdChecker(HealthChecker):
        def check(self, service: Service) -> HealthCheckResult:
            result = HealthCheckResult(HealthStatus.HEALTHY, "ok")
            result.checked_at = "not-a-datetime"  # type: ignore[assignment]
            return result

    monitor = HealthMonitor(container, dispatcher, health_checker=WeirdChecker())

    results = await monitor.check_once()

    assert results[service.id].status is HealthStatus.HEALTHY
    assert isinstance(results[service.id].checked_at, datetime)


async def test_service_id_filter_limits_checks() -> None:
    first = make_service(1, "first")
    second = make_service(2, "second")
    container = Container()
    container.add_service(first)
    container.add_service(second)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        first.id: HealthStatus.UNHEALTHY,
        second.id: HealthStatus.UNHEALTHY,
    }
    dispatcher = InternalEventDispatcher()
    unhealthy = capture(dispatcher, InternalEventType.SERVICE_UNHEALTHY)
    monitor = HealthMonitor(
        container,
        dispatcher,
        health_checker=StubChecker(statuses),
        service_ids=[second.id],
    )

    results = await monitor.check_once()

    assert set(results) == {second.id}
    assert [event.source_service_id for event in unhealthy] == [second.id]


async def test_checker_exception_is_isolated() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: RuntimeError("boom")
    }
    dispatcher = InternalEventDispatcher()
    unhealthy = capture(dispatcher, InternalEventType.SERVICE_UNHEALTHY)
    monitor = HealthMonitor(container, dispatcher, health_checker=StubChecker(statuses))

    results = await monitor.check_once()

    assert results[service.id].status is HealthStatus.UNHEALTHY
    assert len(unhealthy) == 1
    assert "RuntimeError" in unhealthy[0].details["message"]


async def test_start_and_stop_are_idempotent() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: HealthStatus.HEALTHY
    }
    dispatcher = InternalEventDispatcher()
    unhealthy = capture(dispatcher, InternalEventType.SERVICE_UNHEALTHY)
    monitor = HealthMonitor(
        container,
        dispatcher,
        health_checker=StubChecker(statuses),
        interval_s=0.01,
    )

    await monitor.start()
    assert monitor.running

    statuses[service.id] = HealthStatus.UNHEALTHY
    for _ in range(100):
        if unhealthy:
            break
        await asyncio.sleep(0.01)
    assert unhealthy

    await monitor.stop()
    assert not monitor.running
    await monitor.stop()  # idempotent


async def test_concurrent_start_does_not_leak_tasks() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: HealthStatus.HEALTHY
    }
    dispatcher = InternalEventDispatcher()
    monitor = HealthMonitor(
        container,
        dispatcher,
        health_checker=StubChecker(statuses),
        interval_s=0.01,
    )

    await asyncio.gather(monitor.start(), monitor.start())
    assert monitor.running

    await monitor.stop()
    assert not monitor.running
    await asyncio.sleep(0)

    leftovers = [
        task
        for task in asyncio.all_tasks()
        if task.get_name().startswith("tinysoa-health-monitor-")
    ]
    assert leftovers == []


async def test_reentrant_subscriber_does_not_deadlock() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: HealthStatus.UNHEALTHY
    }
    dispatcher = InternalEventDispatcher()
    calls: List[int] = []
    nested: List[Dict[int, HealthCheckResult]] = []

    async def reenter(event: InternalEvent) -> None:
        calls.append(event.source_service_id)
        nested.append(await monitor.check_once())

    dispatcher.subscribe(InternalEventType.SERVICE_UNHEALTHY, reenter)
    monitor = HealthMonitor(container, dispatcher, health_checker=StubChecker(statuses))

    await asyncio.wait_for(monitor.check_once(), timeout=1.0)

    assert calls == [service.id]
    assert nested == [{}]


async def test_concurrent_check_is_ignored() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: HealthStatus.UNHEALTHY
    }
    dispatcher = InternalEventDispatcher()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(event: InternalEvent) -> None:
        started.set()
        await release.wait()

    dispatcher.subscribe(InternalEventType.SERVICE_UNHEALTHY, slow)
    monitor = HealthMonitor(container, dispatcher, health_checker=StubChecker(statuses))

    first = asyncio.create_task(monitor.check_once())
    await asyncio.wait_for(started.wait(), timeout=1.0)
    assert await asyncio.wait_for(monitor.check_once(), timeout=1.0) == {}

    release.set()
    results = await asyncio.wait_for(first, timeout=1.0)
    assert set(results) == {service.id}


async def test_cancelled_publish_rolls_back_baseline() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: HealthStatus.UNHEALTHY
    }
    dispatcher = InternalEventDispatcher()
    received: List[InternalEvent] = []

    async def cancel_delivery(event: InternalEvent) -> None:
        raise asyncio.CancelledError

    async def collect(event: InternalEvent) -> None:
        received.append(event)

    subscription = dispatcher.subscribe(
        InternalEventType.SERVICE_UNHEALTHY, cancel_delivery
    )
    dispatcher.subscribe(InternalEventType.SERVICE_UNHEALTHY, collect)
    monitor = HealthMonitor(container, dispatcher, health_checker=StubChecker(statuses))

    with pytest.raises(asyncio.CancelledError):
        await monitor.check_once()

    assert monitor.last_status(service.id) is None
    assert received == []

    dispatcher.unsubscribe(subscription)
    await monitor.check_once()

    assert monitor.last_status(service.id) is HealthStatus.UNHEALTHY
    assert len(received) == 1


async def test_stop_from_subscriber_does_not_deadlock() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: HealthStatus.UNHEALTHY
    }
    dispatcher = InternalEventDispatcher()
    calls: List[int] = []

    async def stop_on_unhealthy(event: InternalEvent) -> None:
        calls.append(event.source_service_id)
        await monitor.stop()

    dispatcher.subscribe(InternalEventType.SERVICE_UNHEALTHY, stop_on_unhealthy)
    monitor = HealthMonitor(
        container,
        dispatcher,
        health_checker=StubChecker(statuses),
        interval_s=0.01,
    )

    await monitor.start()
    await asyncio.wait_for(asyncio.sleep(0.05), timeout=1.0)

    assert calls == [service.id]
    assert not monitor.running


async def test_stop_propagates_caller_cancellation() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    dispatcher = InternalEventDispatcher()
    monitor = HealthMonitor(container, dispatcher)
    release = asyncio.Event()

    async def stubborn_task_body() -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await release.wait()

    stubborn = asyncio.create_task(stubborn_task_body())
    monitor._task = stubborn  # type: ignore[attr-defined]

    stop_task = asyncio.create_task(monitor.stop())
    await asyncio.sleep(0.01)
    stop_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await stop_task

    release.set()
    try:
        await stubborn
    except asyncio.CancelledError:
        pass


async def test_periodic_loop_survives_check_failure() -> None:
    service = make_service()
    container = Container()
    container.add_service(service)
    statuses: Dict[int, Union[HealthStatus, Exception]] = {
        service.id: HealthStatus.HEALTHY
    }
    dispatcher = InternalEventDispatcher()
    monitor = HealthMonitor(
        container,
        dispatcher,
        health_checker=StubChecker(statuses),
        interval_s=0.01,
    )

    await monitor.start()

    def broken_list_services() -> List[Service]:
        raise RuntimeError("container failure")

    container.list_services = broken_list_services  # type: ignore[method-assign]
    await asyncio.sleep(0.05)
    assert monitor.running

    await monitor.stop()
    assert not monitor.running


def test_constructor_validation() -> None:
    container = Container()
    dispatcher = InternalEventDispatcher()

    with pytest.raises(ValidationError):
        HealthMonitor(object(), dispatcher)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        HealthMonitor(container, object())  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        HealthMonitor(container, dispatcher, health_checker=object())  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        HealthMonitor(container, dispatcher, interval_s=0)
    with pytest.raises(ValidationError):
        HealthMonitor(container, dispatcher, service_ids=[-1])

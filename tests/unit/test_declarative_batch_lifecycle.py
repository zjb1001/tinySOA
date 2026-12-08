"""Batch start/stop for declarative services: dependency order + hooks."""

from __future__ import annotations

import pytest

from tinysoa import Service, start_services, stop_services
from tinysoa.core.errors import ValidationError
from tinysoa.core.model import ServiceDependency, ServiceStatus
from tinysoa.runtime import Container, LifecycleManager


async def test_start_services_orders_dependencies_and_hooks() -> None:
    calls: list[str] = []

    @Service(service_id=0x7201)
    class Database:
        async def on_start(self) -> None:
            calls.append("db.start")

        async def on_stop(self) -> None:
            calls.append("db.stop")

    @Service(service_id=0x7202, dependencies=[ServiceDependency(0x7201)])
    class Application:
        async def on_start(self) -> None:
            calls.append("app.start")

        async def on_stop(self) -> None:
            calls.append("app.stop")

    container = Container()
    manager = LifecycleManager(container)

    descriptors = await start_services(
        [Application, Database], container, lifecycle=manager
    )

    assert [descriptor.id for descriptor in descriptors] == [0x7201, 0x7202]
    assert calls == ["db.start", "app.start"]
    assert Database.service_descriptor().status is ServiceStatus.RUNNING
    assert Application.service_descriptor().status is ServiceStatus.RUNNING

    stopped = await stop_services([Application, Database])

    assert [descriptor.id for descriptor in stopped] == [0x7202, 0x7201]
    assert calls == ["db.start", "app.start", "app.stop", "db.stop"]
    assert Database.service_descriptor().status is ServiceStatus.STOPPED
    assert Application.service_descriptor().status is ServiceStatus.STOPPED


async def test_start_services_uses_provided_instances() -> None:
    @Service(service_id=0x7203)
    class First:
        pass

    @Service(service_id=0x7204, dependencies=[ServiceDependency(0x7203)])
    class Second:
        pass

    first = First()
    second = Second()
    container = Container()
    manager = LifecycleManager(container)

    await start_services(
        [First, Second],
        container,
        instances={0x7203: first, 0x7204: second},
        lifecycle=manager,
    )

    assert First.service_metadata().instance is first
    assert Second.service_metadata().instance is second
    await stop_services([First, Second], lifecycle=manager)


async def test_start_services_rolls_back_on_failure() -> None:
    calls: list[str] = []

    @Service(service_id=0x7205)
    class Good:
        async def on_start(self) -> None:
            calls.append("good.start")

        async def on_stop(self) -> None:
            calls.append("good.stop")

    @Service(service_id=0x7206, dependencies=[ServiceDependency(0x7205)])
    class Bad:
        async def on_start(self) -> None:
            raise RuntimeError("boom")

    container = Container()
    manager = LifecycleManager(container)

    with pytest.raises(RuntimeError, match="boom"):
        await start_services([Good, Bad], container, lifecycle=manager)

    assert calls == ["good.start", "good.stop"]
    assert Good.service_descriptor().status is not ServiceStatus.RUNNING
    assert Bad.service_descriptor().status is not ServiceStatus.RUNNING


async def test_start_services_rejects_unknown_instance_id() -> None:
    @Service(service_id=0x7207)
    class Only:
        pass

    with pytest.raises(ValidationError, match="not present in classes"):
        await start_services([Only], Container(), instances={0xDEAD: object()})


async def test_empty_batches_are_noops() -> None:
    assert await start_services([], Container()) == []
    assert await stop_services([]) == []

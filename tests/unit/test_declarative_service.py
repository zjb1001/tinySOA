"""Declarative @Service / @rpc API."""

from __future__ import annotations

import asyncio

import pytest

from tinysoa import Service, rpc
from tinysoa.core.errors import (
    DependencyError,
    DuplicateError,
    StateError,
    ValidationError,
)
from tinysoa.core.model import (
    Endpoint,
    Event,
    ServiceDependency,
    ServiceStatus,
)
from tinysoa.runtime import (
    Container,
    InternalEventDispatcher,
    InternalEventType,
    LifecycleManager,
)


def test_service_decorator_builds_descriptor() -> None:
    @Service(service_id=0x1234, name="Calc", version=(1, 0))
    class CalcService:
        @rpc(method_id=0x0001)
        async def add(self, a: int, b: int) -> int:
            return a + b

        @rpc(method_id=0x0002)
        async def mul(self, a: int, b: int) -> int:
            return a * b

    descriptor = CalcService.service_descriptor()

    assert descriptor.name == "Calc"
    assert descriptor.id == 0x1234
    assert descriptor.version == "1.0"
    assert [method.name for method in descriptor.methods] == ["add", "mul"]
    assert [method.id for method in descriptor.methods] == [0x0001, 0x0002]
    assert descriptor.status is ServiceStatus.INIT


def test_defaults_and_version_normalization() -> None:
    @Service(service_id=2, version="2.3.4")
    class Plain:
        pass

    descriptor = Plain.service_descriptor()

    assert descriptor.name == "Plain"
    assert descriptor.version == "2.3.4"
    assert descriptor.methods == []


def test_rpc_preserves_schemas() -> None:
    @Service(service_id=3)
    class S:
        @rpc(
            method_id=1,
            input_schema={"a": "int"},
            output_schema={"result": "int"},
        )
        async def add(self, a: int) -> int:
            return a

    method = S.service_descriptor().methods[0]
    assert method.input_schema == {"a": "int"}
    assert method.output_schema == {"result": "int"}


def test_rpc_requires_async_function() -> None:
    with pytest.raises(ValidationError):

        @Service(service_id=4)
        class S:
            @rpc(method_id=1)
            def sync(self) -> None:
                return None


def test_duplicate_method_ids_rejected() -> None:
    with pytest.raises(DuplicateError):

        @Service(service_id=5)
        class S:
            @rpc(method_id=1)
            async def first(self) -> None:
                return None

            @rpc(method_id=1)
            async def second(self) -> None:
                return None


def test_invalid_ids_and_versions_rejected() -> None:
    with pytest.raises(ValidationError):
        Service(service_id=-1)
    with pytest.raises(ValidationError):
        Service(service_id=1, instance_id=-1)
    with pytest.raises(ValidationError):
        Service(service_id=1, version="")
    with pytest.raises(ValidationError):
        Service(service_id=1, version=(1,))
    with pytest.raises(ValidationError):
        rpc(method_id=-1)


def test_declared_events_endpoints_and_dependencies() -> None:
    @Service(
        service_id=6,
        events=[Event("changed", 1)],
        endpoints=[Endpoint("localhost", 9000)],
        dependencies=[ServiceDependency(7)],
    )
    class S:
        pass

    descriptor = S.service_descriptor()

    assert descriptor.events[0].name == "changed"
    assert descriptor.endpoints[0].port == 9000
    assert descriptor.dependencies[0].service_id == 7


def test_instance_id_is_kept_in_metadata() -> None:
    @Service(service_id=8, instance_id=3)
    class S:
        pass

    assert S.service_metadata().instance_id == 3


def test_reserved_attributes_rejected() -> None:
    with pytest.raises(ValidationError):

        @Service(service_id=9)
        class S:
            async def start(self) -> None:
                return None


def test_decorated_class_keeps_instance_methods() -> None:
    @Service(service_id=10)
    class S:
        @rpc(method_id=1)
        async def ping(self) -> str:
            return "pong"

    assert S().__class__ is S


async def test_register_is_idempotent_and_rejects_conflicts() -> None:
    @Service(service_id=11)
    class S:
        @rpc(method_id=1)
        async def ping(self) -> str:
            return "pong"

    container = Container()
    first = S.register(container)
    second = S.register(container)

    assert first is second
    assert container.get_service(11) is first

    @Service(service_id=11)
    class Other:
        pass

    with pytest.raises(DuplicateError):
        Other.register(container)


async def test_start_and_stop_run_hooks() -> None:
    calls: list[str] = []

    @Service(service_id=12)
    class S:
        async def on_start(self) -> None:
            calls.append("start")

        async def on_stop(self) -> None:
            calls.append("stop")

        @rpc(method_id=1)
        async def ping(self) -> str:
            return "pong"

    container = Container()
    descriptor = await S.start(container)

    assert descriptor.status is ServiceStatus.RUNNING
    assert container.get_service(12) is descriptor
    assert calls == ["start"]
    assert S.service_metadata().instance is not None

    await S.start(container)
    assert calls == ["start"]

    await S.stop()
    assert descriptor.status is ServiceStatus.STOPPED
    assert calls == ["start", "stop"]

    await S.stop()
    assert calls == ["start", "stop"]

    await S.start(container)
    assert descriptor.status is ServiceStatus.RUNNING
    assert calls == ["start", "stop", "start"]


async def test_sync_hooks_are_supported() -> None:
    calls: list[str] = []

    @Service(service_id=13)
    class S:
        def on_start(self) -> None:
            calls.append("start")

        def on_stop(self) -> None:
            calls.append("stop")

    await S.start()
    await S.stop()

    assert calls == ["start", "stop"]


async def test_start_accepts_explicit_instance() -> None:
    @Service(service_id=14)
    class S:
        def __init__(self, value: int) -> None:
            self.value = value
            self.started = False

        async def on_start(self) -> None:
            self.started = True

    instance = S(42)
    await S.start(instance=instance)

    assert S.service_metadata().instance is instance
    assert instance.started is True


async def test_start_without_instance_requires_no_arg_constructor() -> None:
    @Service(service_id=15)
    class S:
        def __init__(self, value: int) -> None:
            self.value = value

    with pytest.raises(TypeError):
        await S.start()


async def test_start_after_terminate_raises() -> None:
    @Service(service_id=16)
    class S:
        pass

    descriptor = S.service_descriptor()
    descriptor.register()
    descriptor.start()
    descriptor.stop()
    descriptor.terminate()

    with pytest.raises(StateError):
        await S.start()


async def test_start_with_container_after_running_registers() -> None:
    @Service(service_id=17)
    class S:
        pass

    descriptor = await S.start()
    assert descriptor.status is ServiceStatus.RUNNING

    container = Container()
    await S.start(container)
    assert container.get_service(17) is descriptor


def test_double_decoration_rejected() -> None:
    @Service(service_id=18)
    class S:
        pass

    with pytest.raises(ValidationError):
        Service(service_id=18)(S)


def test_undecorated_class_has_no_generated_helpers() -> None:
    class Plain:
        pass

    assert not hasattr(Plain, "service_descriptor")


async def test_start_and_stop_use_lifecycle_manager_events() -> None:
    dispatcher = InternalEventDispatcher()
    ready: list[object] = []
    stopped: list[object] = []

    async def on_ready(event: object) -> None:
        ready.append(event)

    async def on_stopped(event: object) -> None:
        stopped.append(event)

    dispatcher.subscribe(InternalEventType.SERVICE_READY, on_ready)
    dispatcher.subscribe(InternalEventType.SERVICE_STOPPED, on_stopped)

    @Service(service_id=19)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container, internal_events=dispatcher)
    descriptor = await S.start(lifecycle=manager)

    assert descriptor.status is ServiceStatus.RUNNING
    assert container.get_service(19) is descriptor
    assert len(ready) == 1

    await S.stop(lifecycle=manager)

    assert descriptor.status is ServiceStatus.STOPPED
    assert len(stopped) == 1


async def test_required_dependency_must_be_running() -> None:
    @Service(service_id=20)
    class Dependency:
        pass

    @Service(service_id=21, dependencies=[ServiceDependency(20)])
    class Dependent:
        pass

    container = Container()
    Dependency.register(container)

    with pytest.raises(DependencyError):
        await Dependent.start(container)
    assert container.get_service(21) is None

    await Dependency.start(container)
    await Dependent.start(container)

    assert Dependent.service_descriptor().status is ServiceStatus.RUNNING


def test_undecorated_subclass_does_not_share_parent_descriptor() -> None:
    @Service(service_id=22)
    class Base:
        @rpc(method_id=1)
        async def ping(self) -> str:
            return "pong"

    class Child(Base):
        pass

    with pytest.raises(StateError):
        Child.service_descriptor()


def test_decorated_subclass_inherits_rpc_methods() -> None:
    @Service(service_id=23)
    class Base:
        @rpc(method_id=1)
        async def ping(self) -> str:
            return "pong"

    @Service(service_id=24)
    class Child(Base):
        @rpc(method_id=2)
        async def echo(self, value: str) -> str:
            return value

    descriptor = Child.service_descriptor()

    assert [method.name for method in descriptor.methods] == ["ping", "echo"]
    assert [method.id for method in descriptor.methods] == [1, 2]


async def test_failing_on_start_does_not_register() -> None:
    @Service(service_id=25)
    class S:
        async def on_start(self) -> None:
            raise RuntimeError("boom")

    container = Container()

    with pytest.raises(RuntimeError):
        await S.start(container)

    assert container.get_service(25) is None
    assert S.service_descriptor().status is ServiceStatus.INIT


async def test_failing_on_stop_leaves_stopped_without_rerun() -> None:
    calls: list[str] = []

    @Service(service_id=26)
    class S:
        async def on_stop(self) -> None:
            calls.append("stop")
            raise RuntimeError("boom")

    await S.start()

    with pytest.raises(RuntimeError):
        await S.stop()

    assert S.service_descriptor().status is ServiceStatus.STOPPED
    await S.stop()
    assert calls == ["stop"]


async def test_concurrent_start_runs_on_start_once() -> None:
    calls: list[str] = []

    @Service(service_id=27)
    class S:
        async def on_start(self) -> None:
            calls.append("start")
            await asyncio.sleep(0.01)

    results = await asyncio.gather(S.start(), S.start())

    assert calls == ["start"]
    assert all(result.status is ServiceStatus.RUNNING for result in results)


async def test_concurrent_stop_runs_on_stop_once() -> None:
    calls: list[str] = []

    @Service(service_id=28)
    class S:
        async def on_stop(self) -> None:
            calls.append("stop")
            await asyncio.sleep(0.01)

    await S.start()
    results = await asyncio.gather(S.stop(), S.stop())

    assert calls == ["stop"]
    assert all(result.status is ServiceStatus.STOPPED for result in results)


async def test_reentrant_start_from_hook_raises() -> None:
    @Service(service_id=29)
    class S:
        async def on_start(self) -> None:
            await S.start()

    with pytest.raises(StateError):
        await S.start()


def test_bool_version_parts_rejected() -> None:
    with pytest.raises(ValidationError):
        Service(service_id=30, version=(True, 2))


async def test_failing_manager_on_start_hook_rolls_back() -> None:
    @Service(service_id=31)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container)

    def fail(service: object) -> None:
        raise RuntimeError("manager hook")

    manager.add_on_start_hook(fail)

    with pytest.raises(RuntimeError):
        await S.start(container, lifecycle=manager)

    assert S.service_descriptor().status is ServiceStatus.STOPPED
    assert container.get_service(31) is None
    assert S.service_metadata().lifecycle is None

    manager2 = LifecycleManager(container)
    await S.start(container, lifecycle=manager2)
    assert S.service_descriptor().status is ServiceStatus.RUNNING


async def test_failing_manager_on_stop_hook_still_runs_user_cleanup() -> None:
    calls: list[str] = []

    @Service(service_id=32)
    class S:
        async def on_stop(self) -> None:
            calls.append("user")

    container = Container()
    manager = LifecycleManager(container)
    await S.start(container, lifecycle=manager)

    def fail(service: object) -> None:
        raise RuntimeError("manager stop hook")

    manager.add_on_stop_hook(fail)

    with pytest.raises(RuntimeError):
        await S.stop(lifecycle=manager)

    assert calls == ["user"]
    assert S.service_descriptor().status is ServiceStatus.STOPPED


async def test_bare_restart_reuses_manager_and_emits_ready() -> None:
    dispatcher = InternalEventDispatcher()
    ready: list[object] = []

    async def on_ready(event: object) -> None:
        ready.append(event)

    dispatcher.subscribe(InternalEventType.SERVICE_READY, on_ready)

    @Service(service_id=33)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container, internal_events=dispatcher)
    await S.start(lifecycle=manager)
    assert len(ready) == 1

    await S.stop()
    await S.start()

    assert S.service_descriptor().status is ServiceStatus.RUNNING
    assert len(ready) == 2


async def test_attaching_manager_to_running_publishes_ready() -> None:
    dispatcher = InternalEventDispatcher()
    ready: list[object] = []

    async def on_ready(event: object) -> None:
        ready.append(event)

    dispatcher.subscribe(InternalEventType.SERVICE_READY, on_ready)

    @Service(service_id=34)
    class S:
        pass

    await S.start()

    container = Container()
    manager = LifecycleManager(container, internal_events=dispatcher)
    await S.start(container, lifecycle=manager)

    assert len(ready) == 1
    assert container.get_service(34) is S.service_descriptor()

    await S.start(container, lifecycle=manager)
    assert len(ready) == 1


async def test_stop_rejects_different_lifecycle() -> None:
    @Service(service_id=35)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container)
    await S.start(container, lifecycle=manager)

    with pytest.raises(ValidationError):
        await S.stop(lifecycle=LifecycleManager(container))

    assert S.service_descriptor().status is ServiceStatus.RUNNING
    await S.stop(lifecycle=manager)


async def test_stop_rejects_manager_without_service() -> None:
    @Service(service_id=37)
    class S:
        pass

    await S.start()

    with pytest.raises(ValidationError):
        await S.stop(lifecycle=LifecycleManager(Container()))

    assert S.service_descriptor().status is ServiceStatus.RUNNING
    await S.stop()


async def test_failed_start_runs_user_cleanup_and_resets_instance() -> None:
    calls: list[str] = []

    @Service(service_id=38)
    class S:
        async def on_start(self) -> None:
            calls.append("start")

        async def on_stop(self) -> None:
            calls.append("stop")

    container = Container()
    manager = LifecycleManager(container)

    def fail(service: object) -> None:
        raise RuntimeError("manager hook")

    manager.add_on_start_hook(fail)

    with pytest.raises(RuntimeError):
        await S.start(container, lifecycle=manager)

    assert calls == ["start", "stop"]
    assert S.service_metadata().instance is None
    assert container.get_service(38) is None

    manager2 = LifecycleManager(container)
    await S.start(container, lifecycle=manager2)

    assert calls == ["start", "stop", "start"]


async def test_concurrent_same_id_registration_is_atomic() -> None:
    @Service(service_id=36)
    class First:
        async def on_start(self) -> None:
            await asyncio.sleep(0.01)

    @Service(service_id=36)
    class Second:
        pass

    container = Container()
    results = await asyncio.gather(
        First.start(container),
        Second.start(container),
        return_exceptions=True,
    )

    assert sum(isinstance(result, DuplicateError) for result in results) == 1
    assert container.get_service(36) is not None

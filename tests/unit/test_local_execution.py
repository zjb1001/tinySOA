"""Local execution path: registry, invoker, and ServiceProxy.for_local."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tinysoa import Service as DeclarativeService
from tinysoa import rpc
from tinysoa.core.errors import (
    DuplicateError,
    NotFoundError,
    StateError,
    ValidationError,
)
from tinysoa.core.model import Message, Method, Service, ServiceStatus
from tinysoa.policies.timeout import TimeoutError as PolicyTimeoutError
from tinysoa.runtime import (
    Container,
    LifecycleManager,
    LocalServiceInvoker,
    LocalServiceRegistry,
    ServiceProxy,
    ServiceProxyConfig,
)
from tinysoa.spi.interceptor import Interceptor, InvocationContext, Invoker


def make_service() -> Service:
    return Service(
        name="calc",
        id=0x1234,
        version="1.0.0",
        methods=[
            Method("add", 1),
            Method("ping", 2),
            Method("echo", 3),
            Method("fail", 4),
        ],
    )


def make_running_service() -> Service:
    service = make_service()
    service.register()
    service.start()
    return service


class Calc:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def add(self, a: int, b: int) -> int:
        self.calls.append(("add", a, b))
        return a + b

    async def ping(self) -> str:
        self.calls.append(("ping",))
        return "pong"

    async def echo(self, value: Any) -> Any:
        self.calls.append(("echo", value))
        return value

    async def fail(self) -> None:
        raise ValueError("boom")


class Flaky:
    def __init__(self) -> None:
        self.calls = 0

    async def add(self, a: int, b: int) -> int:
        self.calls += 1
        if self.calls == 1:
            raise ValueError("transient")
        return a + b


class Slow:
    async def add(self, a: int, b: int) -> int:
        await asyncio.sleep(0.05)
        return a + b


class Recording(Interceptor):
    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

    async def intercept(
        self, context: InvocationContext, next_invoker: Invoker
    ) -> None:
        self.seen.append((context.service.name, context.method.name))
        await next_invoker(context)


def test_registry_bind_lookup_and_deregister() -> None:
    service = make_service()
    instance = Calc()
    registry = LocalServiceRegistry()

    registry.bind(service, instance)

    assert registry.find_by_id(service.id) is service
    assert list(registry.find_by_name("calc")) == [service]
    assert list(registry.list_services()) == [service]
    assert registry.get_instance(service.id) is instance

    registry.register(service)  # same object is idempotent
    with pytest.raises(DuplicateError):
        registry.register(Service(name="other", id=service.id, version="1.0.0"))

    registry.deregister(service.id)
    registry.deregister(service.id)  # no-op
    assert registry.find_by_id(service.id) is None
    assert registry.get_instance(service.id) is None
    assert list(registry.list_services()) == []


def test_registry_from_instances_skips_unbound_descriptors() -> None:
    first = make_service()
    second = Service(
        name="other", id=0x5678, version="1.0.0", methods=[Method("ping", 2)]
    )
    instance = Calc()

    registry = LocalServiceRegistry.from_instances(
        [first, second], {first.id: instance}
    )

    assert registry.find_by_id(first.id) is first
    assert registry.find_by_id(second.id) is None
    assert registry.get_instance(first.id) is instance


async def test_invoke_by_id_name_and_method_model() -> None:
    service = make_running_service()
    instance = Calc()
    registry = LocalServiceRegistry()
    registry.bind(service, instance)
    invoker = LocalServiceInvoker(registry)

    by_id = await invoker.invoke(service.id, "add", {"a": 1, "b": 2})
    assert by_id.payload == 3

    by_name = await invoker.invoke("calc", 1, Message(payload={"a": 2, "b": 3}))
    assert by_name.payload == 5

    method = service.methods[0]
    by_model = await invoker.invoke(service, method, {"a": 3, "b": 4})
    assert by_model.payload == 7


async def test_payload_shapes_none_mapping_and_positional() -> None:
    service = make_running_service()
    instance = Calc()
    registry = LocalServiceRegistry()
    registry.bind(service, instance)
    invoker = LocalServiceInvoker(registry)

    assert (await invoker.invoke(service.id, "ping", None)).payload == "pong"
    assert (await invoker.invoke(service.id, "echo", 7)).payload == 7
    assert (await invoker.invoke(service.id, "echo", {"value": 8})).payload == 8


async def test_missing_service_method_and_instance() -> None:
    service = make_running_service()
    registry = LocalServiceRegistry()
    registry.bind(service, Calc())
    invoker = LocalServiceInvoker(registry)

    with pytest.raises(NotFoundError):
        await invoker.invoke(0xDEAD, "add", {"a": 1, "b": 2})
    with pytest.raises(NotFoundError):
        await invoker.invoke(service.id, "missing", {})
    with pytest.raises(NotFoundError):
        await invoker.invoke("unknown", "add", {"a": 1, "b": 2})

    unbound = Service(
        name="unbound", id=0x9999, version="1.0.0", methods=[Method("add", 1)]
    )
    unbound.register()
    unbound.start()
    registry.register(unbound)
    with pytest.raises(NotFoundError):
        await invoker.invoke(unbound.id, "add", {"a": 1, "b": 2})


async def test_not_running_service_raises_state_error() -> None:
    service = make_service()
    registry = LocalServiceRegistry()
    registry.bind(service, Calc())
    invoker = LocalServiceInvoker(registry)

    with pytest.raises(StateError):
        await invoker.invoke(service.id, "ping", None)

    service.register()
    service.start()
    service.stop()
    assert service.status is ServiceStatus.STOPPED
    with pytest.raises(StateError):
        await invoker.invoke(service.id, "ping", None)


async def test_business_exception_propagates_unchanged() -> None:
    service = make_running_service()
    registry = LocalServiceRegistry()
    registry.bind(service, Calc())

    with pytest.raises(ValueError, match="boom"):
        await LocalServiceInvoker(registry).invoke(service.id, "fail", None)


async def test_ambiguous_service_name_is_rejected() -> None:
    first = make_running_service()
    second = Service(
        name="calc", id=0x5678, version="1.0.0", methods=[Method("add", 1)]
    )
    second.register()
    second.start()

    registry = LocalServiceRegistry()
    registry.bind(first, Calc())
    registry.bind(second, Calc())

    with pytest.raises(ValidationError, match="ambiguous"):
        await LocalServiceInvoker(registry).invoke("calc", "add", {"a": 1, "b": 2})


async def test_proxy_for_local_applies_interceptors() -> None:
    service = make_running_service()
    registry = LocalServiceRegistry()
    registry.bind(service, Calc())
    recording = Recording()

    proxy = ServiceProxy.for_local(
        service,
        registry,
        ServiceProxyConfig(interceptors=(recording,)),
    )
    response = await proxy.call("add", {"a": 2, "b": 5})

    assert response.payload == 7
    assert recording.seen == [("calc", "add")]


async def test_proxy_for_local_retries_and_times_out() -> None:
    service = make_running_service()
    flaky = Flaky()
    registry = LocalServiceRegistry()
    registry.bind(service, flaky)
    proxy = ServiceProxy.for_local(
        service,
        registry,
        ServiceProxyConfig(
            max_attempts=2,
            retry_backoff=lambda _attempt: 0.0,
            retry_on=(ValueError,),
        ),
    )
    response = await proxy.call("add", {"a": 1, "b": 1})
    assert response.payload == 2
    assert flaky.calls == 2

    slow_service = make_running_service()
    slow_registry = LocalServiceRegistry()
    slow_registry.bind(slow_service, Slow())
    slow_proxy = ServiceProxy.for_local(
        slow_service,
        slow_registry,
        ServiceProxyConfig(timeout=0.01),
    )
    with pytest.raises(PolicyTimeoutError):
        await slow_proxy.call("add", {"a": 1, "b": 2})


async def test_declarative_service_can_be_called_via_local_proxy() -> None:
    @DeclarativeService(service_id=0x7777)
    class Greeter:
        @rpc(method_id=1)
        async def hello(self, name: str) -> str:
            return f"hi {name}"

    container = Container()
    manager = LifecycleManager(container)
    instance = Greeter()
    await Greeter.start(instance=instance, lifecycle=manager)
    try:
        registry = LocalServiceRegistry()
        registry.bind(Greeter.service_descriptor(), instance)
        proxy = ServiceProxy.for_local(Greeter.service_descriptor(), registry)

        response = await proxy.call("hello", {"name": "Ada"})
        assert response.payload == "hi Ada"
    finally:
        await Greeter.stop(lifecycle=manager)

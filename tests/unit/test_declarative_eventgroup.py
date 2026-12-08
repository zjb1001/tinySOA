"""Declarative eventgroup declarations and SOME/IP transport binding."""

from __future__ import annotations

import asyncio

import pytest

import tinysoa.declarative as declarative
from tinysoa import EventGroup, Service, SomeIPBind, eventgroup, rpc
from tinysoa.core.errors import DuplicateError, StateError, ValidationError
from tinysoa.core.model import Event, ServiceStatus
from tinysoa.runtime import Container, LifecycleManager


class FakeTransport:
    """In-memory stand-in for SomeIPService."""

    def __init__(self) -> None:
        self.calls: list[object] = []
        self.started = False
        self.fail_start = False
        self.fail_stop = False
        self.sd_protocol: object | None = object()
        self.methods: dict[str, object] = {}
        self.subscriptions: dict[int, object] = {}
        self.notifications: list[tuple[int, dict[int, bytes], list[int]]] = []

    async def start(self) -> None:
        self.calls.append("start")
        if self.fail_start:
            raise RuntimeError("transport start failed")
        self.started = True

    @property
    def is_started(self) -> bool:
        return self.started

    async def stop(self) -> None:
        self.calls.append("stop")
        self.started = False
        self.subscriptions.clear()
        if self.fail_stop:
            raise RuntimeError("transport stop failed")

    def register_method(self, name: str, handler: object) -> None:
        self.methods[name] = handler
        self.calls.append(("register_method", name))

    def register_eventgroup(self, eventgroup_id: int, *, interval=None) -> None:
        self.calls.append(("register_eventgroup", eventgroup_id, interval))

    async def notify_events(
        self,
        eventgroup_id: int,
        values: dict[int, bytes],
        *,
        events: list[int] | None = None,
    ) -> None:
        self.notifications.append(
            (eventgroup_id, dict(values), list(events) if events is not None else [])
        )

    async def subscribe_eventgroup(self, eventgroup_id: int, handler: object) -> None:
        self.subscriptions[eventgroup_id] = handler
        self.calls.append(("subscribe_eventgroup", eventgroup_id))

    async def unsubscribe_eventgroup(self, eventgroup_id: int) -> None:
        self.subscriptions.pop(eventgroup_id, None)
        self.calls.append(("unsubscribe_eventgroup", eventgroup_id))


@pytest.fixture
def transports(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[FakeTransport, SomeIPBind]]:
    built: list[tuple[FakeTransport, SomeIPBind]] = []

    def build(metadata, bind):
        transport = FakeTransport()
        built.append((transport, bind))
        return transport

    monkeypatch.setattr(declarative, "_build_transport", build)
    return built


# ---------------------------------------------------------------------------
# Declarations
# ---------------------------------------------------------------------------


def test_eventgroup_collected_and_events_merged() -> None:
    @Service(service_id=1)
    class S:
        status = eventgroup(
            id=0x0010,
            events=[Event("status", 0x0001), Event("alarm", 0x0002)],
        )

    descriptor = S.service_descriptor()
    metadata = S.service_metadata()

    assert {event.name: event.id for event in descriptor.events} == {
        "status": 0x0001,
        "alarm": 0x0002,
    }
    assert list(metadata.eventgroups) == ["status"]
    assert metadata.eventgroups["status"].id == 0x0010
    assert isinstance(S.status, EventGroup)


def test_eventgroup_requires_events() -> None:
    with pytest.raises(ValidationError, match="at least one Event"):
        eventgroup(id=0x0001)


def test_eventgroup_inheritance_and_tombstone() -> None:
    @Service(service_id=3)
    class Base:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])
        alarm = eventgroup(id=0x0002, events=[Event("alarm", 2)])

    @Service(service_id=4)
    class Child(Base):
        status = eventgroup(id=0x0011, events=[Event("status", 3)])

    @Service(service_id=5)
    class Tombstone(Base):
        alarm = None

    assert {
        name: group.id for name, group in Child.service_metadata().eventgroups.items()
    } == {
        "status": 0x0011,
        "alarm": 0x0002,
    }
    assert list(Tombstone.service_metadata().eventgroups) == ["status"]


def test_duplicate_group_ids_rejected() -> None:
    with pytest.raises(DuplicateError):

        @Service(service_id=6)
        class S:
            first = eventgroup(id=0x0001, events=[Event("a", 1)])
            second = eventgroup(id=0x0001, events=[Event("b", 2)])


def test_duplicate_event_ids_within_group_rejected() -> None:
    with pytest.raises(DuplicateError):
        eventgroup(id=0x0001, events=[Event("a", 1), Event("b", 1)])


def test_duplicate_events_across_groups_rejected() -> None:
    with pytest.raises(DuplicateError):

        @Service(service_id=7)
        class S:
            first = eventgroup(id=0x0001, events=[Event("a", 1)])
            second = eventgroup(id=0x0002, events=[Event("a", 2)])


def test_invalid_event_and_group_ids_rejected() -> None:
    with pytest.raises(ValidationError):
        eventgroup(id=-1)
    with pytest.raises(ValidationError):
        eventgroup(id=0x10000)
    with pytest.raises(ValidationError):
        eventgroup(id=0x0001, events=[Event("a", 0x8000)])
    with pytest.raises(ValidationError):
        eventgroup(id=0x0001, events=[object()])  # type: ignore[list-item]


def test_explicit_service_events_range_checked() -> None:
    with pytest.raises(ValidationError):

        @Service(service_id=36, events=[Event("a", 0x8000)])
        class S:
            pass


def test_same_descriptor_on_two_attributes_rejected() -> None:
    with pytest.raises(ValidationError):
        shared = eventgroup(id=0x0001, events=[Event("a", 1)])

        class S:
            first = shared
            second = shared


def test_inherited_eventgroup_cannot_shadow_generated_api() -> None:
    class Base:
        start = eventgroup(id=0x0001, events=[Event("a", 1)])

    with pytest.raises(ValidationError, match="collide"):

        @Service(service_id=28)
        class S(Base):
            pass


def test_class_access_on_undecorated_subclass_raises() -> None:
    @Service(service_id=8)
    class Base:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])

    class Undecorated(Base):
        pass

    with pytest.raises(StateError):
        _ = Undecorated().status


# ---------------------------------------------------------------------------
# Bind normalization
# ---------------------------------------------------------------------------


def test_bind_normalization_tuple_and_version() -> None:
    @Service(service_id=9, instance_id=0x0007, version=(2, 3))
    class S:
        pass

    bind = declarative._normalize_bind(("127.0.0.1", 30999), S.service_metadata())

    assert bind == SomeIPBind(
        instance_id=0x0007,
        local_ip="127.0.0.1",
        port=30999,
        major_version=2,
        minor_version=3,
    )


def test_bind_normalization_allocates_publisher_port() -> None:
    @Service(service_id=29)
    class S:
        pass

    metadata = S.service_metadata()
    publisher = declarative._normalize_bind(SomeIPBind(), metadata)
    subscriber = declarative._normalize_bind(SomeIPBind(is_publisher=False), metadata)

    assert publisher is not None and publisher.port > 0
    assert subscriber is not None and subscriber.port == 0


def test_bind_normalization_rejects_bad_values() -> None:
    @Service(service_id=10)
    class S:
        pass

    metadata = S.service_metadata()
    with pytest.raises(ValidationError):
        declarative._normalize_bind(("127.0.0.1",), metadata)
    with pytest.raises(ValidationError):
        declarative._normalize_bind(("", 1234), metadata)
    with pytest.raises(ValidationError):
        declarative._normalize_bind(("127.0.0.1", 70000), metadata)
    with pytest.raises(ValidationError):
        declarative._normalize_bind(object(), metadata)
    with pytest.raises(ValidationError):
        SomeIPBind(port=-1)
    with pytest.raises(ValidationError):
        SomeIPBind(instance_id=0x10000)
    with pytest.raises(ValidationError):
        SomeIPBind(timeout=0)
    with pytest.raises(ValidationError):
        SomeIPBind(timeout="5")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        SomeIPBind(discovery_timeout=float("nan"))


# ---------------------------------------------------------------------------
# Lifecycle + publisher side
# ---------------------------------------------------------------------------


async def test_start_binds_transport_registers_methods_and_groups(transports) -> None:
    @Service(service_id=11, instance_id=7, version=(2, 3))
    class S:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])

        @rpc(method_id=1)
        async def ping(self, payload: dict) -> dict:
            return payload

    await S.start(bind=SomeIPBind(local_ip="127.0.0.1", port=30999))

    transport, bind = transports[-1]
    assert transport.started
    assert list(transport.methods) == ["ping"]
    assert ("register_eventgroup", 0x0001, None) in transport.calls
    assert bind.instance_id == 7
    assert (bind.major_version, bind.minor_version) == (2, 3)
    assert S.service_descriptor().status is ServiceStatus.RUNNING
    assert S.service_metadata().transport is transport

    await S.stop()
    assert not transport.started
    assert S.service_descriptor().status is ServiceStatus.STOPPED

    await S.stop()
    assert transport.calls.count("stop") == 1


async def test_notify_once_delegates_stored_values(transports) -> None:
    @Service(service_id=12)
    class S:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])

    await S.start(bind=SomeIPBind(port=30998))
    instance = S.service_metadata().instance
    transport, _ = transports[-1]

    instance.status.values[1] = b"ready"
    await instance.status.notify_once(events=[1])

    assert transport.notifications == [(0x0001, {1: b"ready"}, [1])]
    await S.stop()


async def test_notify_once_defaults_to_all_values(transports) -> None:
    @Service(service_id=13)
    class S:
        status = eventgroup(id=0x0001, events=[Event("a", 1), Event("b", 2)])

    await S.start(bind=SomeIPBind(port=30997))
    instance = S.service_metadata().instance
    transport, _ = transports[-1]

    instance.status.values[1] = b"a"
    instance.status.values[2] = b"b"
    await instance.status.notify_once()

    assert transport.notifications == [(0x0001, {1: b"a", 2: b"b"}, [1, 2])]
    await S.stop()


async def test_bound_eventgroup_validates_values(transports) -> None:
    @Service(service_id=14)
    class S:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])

    await S.start(bind=SomeIPBind(port=30996))
    instance = S.service_metadata().instance

    with pytest.raises(ValidationError):
        instance.status[1] = "not-bytes"  # type: ignore[assignment]
    with pytest.raises(ValidationError):
        instance.status[2] = b"undeclared"
    with pytest.raises(ValidationError):
        instance.status.values[1] = "not-bytes"  # type: ignore[assignment]
    with pytest.raises(ValidationError):
        instance.status.values[2] = b"undeclared"
    with pytest.raises(ValidationError):
        await instance.status.notify_once(events=[2])

    instance.status[1] = b"ready"
    with pytest.raises(ValidationError):
        await instance.status.notify_once(events=[1, 2])

    await S.stop()


async def test_unbound_eventgroup_notify_raises() -> None:
    @Service(service_id=15)
    class S:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])

    await S.start()
    instance = S.service_metadata().instance
    instance.status[1] = b"ready"

    with pytest.raises(StateError):
        await instance.status.notify_once()

    await S.stop()


def test_build_transport_uses_real_someip_service() -> None:
    from tinysoa.eventbus import SomeIPService

    @Service(service_id=40, instance_id=3, version=(2, 4))
    class S:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])

        @rpc(method_id=2)
        async def ping(self, payload: dict) -> dict:
            return payload

    metadata = S.service_metadata()
    bind = declarative._normalize_bind(SomeIPBind(port=30979), metadata)
    assert bind is not None

    transport = declarative._build_transport(metadata, bind)

    assert isinstance(transport, SomeIPService)
    assert transport.binding.service_id == 40
    assert transport.binding.instance_id == 3
    assert dict(transport.binding.methods) == {"ping": 2}
    assert transport.binding.server_port == 30979
    assert (transport.binding.major_version, transport.binding.minor_version) == (
        2,
        4,
    )


async def test_start_without_bind_builds_no_transport(transports) -> None:
    @Service(service_id=17)
    class S:
        pass

    await S.start()

    assert transports == []
    assert S.service_metadata().transport is None
    await S.stop()


# ---------------------------------------------------------------------------
# Subscriber side
# ---------------------------------------------------------------------------


async def test_subscriber_binds_handlers(transports) -> None:
    @Service(service_id=18)
    class S:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])

        async def on_status(self, event_id: int, payload: bytes) -> None:
            return None

    await S.start(bind=SomeIPBind(is_publisher=False))

    transport, bind = transports[-1]
    assert bind.is_publisher is False
    assert transport.subscriptions == {0x0001: S.service_metadata().instance.on_status}
    await S.stop()
    assert transport.subscriptions == {}


async def test_subscriber_wrong_arity_rejected(transports) -> None:
    @Service(service_id=35)
    class S:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])

        async def on_status(self, payload: bytes) -> None:
            return None

    with pytest.raises(ValidationError, match="on_status\\(event_id, payload\\)"):
        await S.start(bind=SomeIPBind(is_publisher=False))

    assert transports == []


async def test_subscriber_sync_handler_rejected(transports) -> None:
    @Service(service_id=27)
    class S:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])

        def on_status(self, event_id: int, payload: bytes) -> None:
            return None

    with pytest.raises(ValidationError, match="async on_status"):
        await S.start(bind=SomeIPBind(is_publisher=False))

    assert transports == []


async def test_subscriber_missing_handler_fails_before_transport(transports) -> None:
    @Service(service_id=19)
    class S:
        status = eventgroup(id=0x0001, events=[Event("status", 1)])

    with pytest.raises(ValidationError, match="on_status"):
        await S.start(bind=SomeIPBind(is_publisher=False))

    assert transports == []
    assert S.service_descriptor().status is ServiceStatus.INIT


# ---------------------------------------------------------------------------
# Rollback / ordering
# ---------------------------------------------------------------------------


async def test_start_failure_stops_transport_and_runs_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    transport = FakeTransport()
    transport.fail_start = True

    monkeypatch.setattr(
        declarative, "_build_transport", lambda metadata, bind: transport
    )

    @Service(service_id=20)
    class S:
        async def on_start(self) -> None:
            events.append("on_start")

        async def on_stop(self) -> None:
            events.append("on_stop")

    container = Container()
    with pytest.raises(RuntimeError, match="transport start failed"):
        await S.start(container, bind=SomeIPBind(port=30994))

    assert events == ["on_start", "on_stop"]
    assert S.service_metadata().instance is None
    assert S.service_metadata().transport is None
    assert S.service_descriptor().status is ServiceStatus.INIT
    assert container.get_service(20) is None


async def test_manager_failure_after_bind_stops_transport(transports) -> None:
    @Service(service_id=21)
    class S:
        async def on_stop(self) -> None:
            return None

    container = Container()
    manager = LifecycleManager(container)

    def fail(service: object) -> None:
        raise RuntimeError("manager hook")

    manager.add_on_start_hook(fail)

    with pytest.raises(RuntimeError, match="manager hook"):
        await S.start(container, lifecycle=manager, bind=SomeIPBind(port=30993))

    transport, _ = transports[-1]
    assert transport.calls.count("start") == 1
    assert transport.calls.count("stop") == 1
    assert S.service_metadata().transport is None


async def test_transport_start_happens_after_on_start(monkeypatch) -> None:
    events: list[str] = []
    transport = FakeTransport()

    original_start = transport.start

    async def start() -> None:
        events.append("transport_start")
        await original_start()

    transport.start = start  # type: ignore[method-assign]
    monkeypatch.setattr(
        declarative, "_build_transport", lambda metadata, bind: transport
    )

    @Service(service_id=22)
    class S:
        async def on_start(self) -> None:
            events.append("on_start")

    await S.start(bind=SomeIPBind(port=30992))

    assert events == ["on_start", "transport_start"]
    await S.stop()


async def test_stop_failure_still_runs_on_stop(transports) -> None:
    calls: list[str] = []

    @Service(service_id=23)
    class S:
        async def on_stop(self) -> None:
            calls.append("on_stop")

    await S.start(bind=SomeIPBind(port=30991))
    transport, _ = transports[-1]
    transport.fail_stop = True

    with pytest.raises(RuntimeError, match="transport stop failed"):
        await S.stop()

    assert calls == ["on_stop"]
    # A failed teardown keeps the handle so a later stop() can retry.
    assert S.service_metadata().transport is transport


async def test_restart_rebuilds_retained_stopped_transport(transports) -> None:
    @Service(service_id=37)
    class S:
        pass

    await S.start(bind=SomeIPBind(port=30981))
    first, _ = transports[-1]
    first.fail_stop = True

    with pytest.raises(RuntimeError, match="transport stop failed"):
        await S.stop()

    first.fail_stop = False
    await S.start()

    second, _ = transports[-1]
    assert second is not first
    assert second.started is True
    assert S.service_metadata().transport is second
    await S.stop()


async def test_bare_restart_reuses_bind(transports) -> None:
    @Service(service_id=24)
    class S:
        pass

    await S.start(bind=SomeIPBind(port=30990))
    await S.stop()
    await S.start()

    assert len(transports) == 2
    assert transports[0][1] == transports[1][1]
    await S.stop()


async def test_rebind_while_running_rejected(transports) -> None:
    @Service(service_id=25)
    class S:
        pass

    await S.start(bind=SomeIPBind(port=30989))

    with pytest.raises(StateError, match="already running"):
        await S.start(bind=SomeIPBind(port=30988))

    await S.stop()


async def test_manager_stop_hook_unbinds_transport(transports) -> None:
    @Service(service_id=30)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container)
    await S.start(container, lifecycle=manager, bind=SomeIPBind(port=30986))
    transport, _ = transports[-1]

    await manager.astop_all()

    assert transport.started is False
    assert S.service_metadata().transport is None
    assert S.service_descriptor().status is ServiceStatus.STOPPED


async def test_manager_stop_then_bare_start_rebinds(transports) -> None:
    @Service(service_id=33)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container)
    await S.start(container, lifecycle=manager, bind=SomeIPBind(port=30983))
    first, _ = transports[-1]

    await manager.astop_all()
    # A bare declarative restart must drain scheduled teardown and rebuild.
    await S.start()
    await asyncio.sleep(0)

    second, _ = transports[-1]
    assert second is not first
    assert second.started is True
    assert S.service_metadata().transport is second
    assert S.service_descriptor().status is ServiceStatus.RUNNING

    await S.stop()


async def test_manager_restart_requires_declarative_start(transports) -> None:
    @Service(service_id=34)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container)
    await S.start(container, lifecycle=manager, bind=SomeIPBind(port=30982))
    await manager.astop_all()

    with pytest.raises(StateError, match="Service.start"):
        await manager.astart_all()

    assert S.service_descriptor().status is ServiceStatus.STOPPED


async def test_manager_start_rejects_dead_retained_transport(transports) -> None:
    @Service(service_id=38)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container)
    await S.start(container, lifecycle=manager, bind=SomeIPBind(port=30980))
    transport, _ = transports[-1]
    transport.fail_stop = True

    with pytest.raises(RuntimeError, match="transport stop failed"):
        await S.stop()

    # Let the scheduled cleanup attempt and fail; the handle stays retained but
    # the transport is no longer started.
    await asyncio.sleep(0)
    assert S.service_metadata().transport is transport
    assert transport.is_started is False

    with pytest.raises(StateError, match="no active transport"):
        await manager.astart_all()

    assert S.service_descriptor().status is ServiceStatus.STOPPED


async def test_manager_terminate_hook_unbinds_transport(transports) -> None:
    @Service(service_id=31)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container)
    await S.start(container, lifecycle=manager, bind=SomeIPBind(port=30985))
    transport, _ = transports[-1]

    await manager.aterminate_all()

    assert transport.started is False
    assert S.service_metadata().transport is None


async def test_publisher_start_fails_without_service_discovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = FakeTransport()
    transport.sd_protocol = None
    monkeypatch.setattr(
        declarative, "_build_transport", lambda metadata, bind: transport
    )

    @Service(service_id=32)
    class S:
        pass

    with pytest.raises(StateError, match="Service Discovery"):
        await S.start(bind=SomeIPBind(port=30984))

    assert transport.started is False
    assert S.service_metadata().transport is None
    assert S.service_descriptor().status is ServiceStatus.INIT


async def test_running_without_bind_returns_unchanged(transports) -> None:
    @Service(service_id=26)
    class S:
        pass

    await S.start(bind=SomeIPBind(port=30987))
    descriptor = await S.start()

    assert descriptor.status is ServiceStatus.RUNNING
    assert len(transports) == 1
    await S.stop()

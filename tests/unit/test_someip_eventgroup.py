"""Raw SOME/IP eventgroup support on SomeIPService and the endpoint."""

from __future__ import annotations

import asyncio

import pytest
from someip.header import SOMEIPHeader, SOMEIPMessageType

from tinysoa.core.errors import StateError
from tinysoa.eventbus import SomeIPService, SomeIPServiceBinding, SomeIPSubscriber
from tinysoa.eventbus.someip import _EventGroupReceiver, notification_event_id

EVENTGROUP = 0x0010


def _binding(methods=None) -> SomeIPServiceBinding:
    return SomeIPServiceBinding(
        name="demo",
        service_id=0x4466,
        instance_id=0x0001,
        methods=methods or {},
    )


class FakePublisher:
    def __init__(self) -> None:
        self.notifications: list[tuple[int, dict[int, bytes], list[int]]] = []

    async def notify_events(self, eventgroup_id, values, *, events=None) -> None:
        self.notifications.append(
            (eventgroup_id, dict(values), list(events) if events is not None else [])
        )


class FakeServiceInstance:
    def add_eventgroup(self, eventgroup_id, on_notification, *, interval=0.5):
        return None


class FakeEndpoint:
    def __init__(self) -> None:
        self.started = False
        self.start_calls = 0
        self.stop_calls = 0
        self.publishers: dict[int, FakePublisher] = {}
        self.intervals: dict[int, object] = {}
        self.subscriptions: dict[int, tuple[object, bool]] = {}
        self.unsubscriptions: list[int] = []

    async def start(self) -> None:
        self.started = True
        self.start_calls += 1

    async def stop(self) -> None:
        self.started = False
        self.stop_calls += 1

    def get_or_create_service_instance(
        self, service_id, instance_id, major_version, *, port=None
    ) -> FakeServiceInstance:
        return FakeServiceInstance()

    async def get_or_create_publisher(
        self,
        *,
        service_id,
        instance_id,
        major_version,
        eventgroup_id,
        on_notification,
        interval=0.5,
    ) -> FakePublisher:
        self.intervals[eventgroup_id] = interval
        return self.publishers.setdefault(eventgroup_id, FakePublisher())

    async def subscribe(
        self,
        *,
        service_id,
        instance_id,
        eventgroup_id,
        major_version,
        on_notification,
        include_event_id=False,
    ) -> None:
        self.subscriptions[eventgroup_id] = (on_notification, include_event_id)

    async def unsubscribe(self, *, service_id, instance_id, eventgroup_id) -> None:
        self.unsubscriptions.append(eventgroup_id)
        self.subscriptions.pop(eventgroup_id, None)


def _service(endpoint=None, *, methods=None) -> SomeIPService:
    return SomeIPService(_binding(methods), endpoint=endpoint)


def test_register_eventgroup_queues_before_start() -> None:
    service = _service()
    service.register_eventgroup(EVENTGROUP)

    instance = service.endpoint.services[(0x4466, 0x0001)]
    assert [
        (group_id, interval) for group_id, _, interval in instance._pending_eventgroups
    ] == [(EVENTGROUP, 0.5)]
    assert service._registered_eventgroups == {EVENTGROUP}


def test_register_eventgroup_rejects_topic_mappings() -> None:
    from tinysoa.eventbus import SomeIPTopicMapping

    service = SomeIPService(
        _binding(),
        event_mappings={
            "topic": SomeIPTopicMapping(
                service_id=0x4466, instance_id=0x0001, eventgroup_id=EVENTGROUP
            )
        },
    )

    with pytest.raises(StateError, match="cannot be combined"):
        service.register_eventgroup(EVENTGROUP)


async def test_notify_requires_start() -> None:
    service = _service(FakeEndpoint())

    with pytest.raises(StateError, match="not started"):
        await service.notify(EVENTGROUP, 1, b"ready")


async def test_notify_delegates_to_shared_publisher() -> None:
    endpoint = FakeEndpoint()
    service = _service(endpoint)
    service._started = True

    await service.notify(EVENTGROUP, 1, b"ready")
    await service.notify_events(EVENTGROUP, {1: b"a", 2: b"b"}, events=[2])

    publisher = endpoint.publishers[EVENTGROUP]
    assert publisher.notifications == [
        (EVENTGROUP, {1: b"ready"}, [1]),
        (EVENTGROUP, {1: b"a", 2: b"b"}, [2]),
    ]
    assert endpoint.stop_calls == 0


async def test_notify_unregistered_group_stays_one_shot() -> None:
    endpoint = FakeEndpoint()
    service = _service(endpoint)
    service._started = True

    await service.notify(EVENTGROUP, 1, b"ready")

    assert endpoint.intervals[EVENTGROUP] is None


async def test_notify_uses_registered_interval() -> None:
    endpoint = FakeEndpoint()
    service = _service(endpoint)
    service._started = True
    service.register_eventgroup(EVENTGROUP, interval=None)

    await service.notify(EVENTGROUP, 1, b"ready")

    assert endpoint.intervals[EVENTGROUP] is None


async def test_subscribe_requires_start_and_passes_event_id() -> None:
    endpoint = FakeEndpoint()
    service = _service(endpoint)

    async def handler(event_id: int, payload: bytes) -> None:
        return None

    with pytest.raises(StateError, match="not started"):
        await service.subscribe_eventgroup(EVENTGROUP, handler)

    service._started = True
    await service.subscribe_eventgroup(EVENTGROUP, handler)

    assert endpoint.subscriptions[EVENTGROUP] == (handler, True)
    assert service._subscriptions == {EVENTGROUP: handler}

    with pytest.raises(StateError, match="already subscribed"):
        await service.subscribe_eventgroup(EVENTGROUP, handler)

    await service.unsubscribe_eventgroup(EVENTGROUP)
    assert endpoint.unsubscriptions == [EVENTGROUP]


async def test_subscribe_requires_service_discovery() -> None:
    subscriber = SomeIPSubscriber(local_addr="127.0.0.1")

    async def handler(event_id: int, payload: bytes) -> None:
        return None

    with pytest.raises(StateError, match="Service Discovery"):
        await subscriber.subscribe(
            0x4466, 0x0001, EVENTGROUP, 1, handler, include_event_id=True
        )


async def test_stop_is_safe_after_partial_start() -> None:
    endpoint = FakeEndpoint()
    endpoint.started = True
    service = _service(endpoint)
    service._owns_endpoint = True
    service._started = False

    await service.stop()

    assert endpoint.stop_calls == 1


async def test_start_rolls_back_endpoint_on_dispatcher_failure() -> None:
    endpoint = FakeEndpoint()
    service = _service(endpoint, methods={"ping": 0x0001})
    service._owns_endpoint = True
    service.register_method("ping", _async_handler)

    async def fail_start() -> None:
        raise RuntimeError("dispatcher start failed")

    service._dispatcher.start = fail_start  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="dispatcher start failed"):
        await service.start()

    assert endpoint.started is False
    assert endpoint.stop_calls == 1
    assert service.is_started is False


async def _async_handler(payload):
    return payload


def test_notification_event_id() -> None:
    assert notification_event_id(0x8001) == 1
    assert notification_event_id(0x81FF) == 0x1FF
    assert notification_event_id(0x0001) == 0x0001


async def test_receiver_dispatches_event_id_and_payload() -> None:
    received: list[tuple[int, bytes]] = []

    async def handler(event_id: int, payload: bytes) -> None:
        received.append((event_id, payload))

    receiver = _EventGroupReceiver(handler, include_event_id=True)
    receiver.message_received(
        _notification(method_id=0x8001, payload=b"ready"),
        ("127.0.0.1", 0),
        False,
    )
    await asyncio.sleep(0)

    assert received == [(1, b"ready")]


async def test_receiver_legacy_payload_only() -> None:
    received: list[bytes] = []

    async def handler(payload: bytes) -> None:
        received.append(payload)

    receiver = _EventGroupReceiver(handler)
    receiver.message_received(
        _notification(method_id=0x8002, payload=b"payload"),
        ("127.0.0.1", 0),
        False,
    )
    await asyncio.sleep(0)

    assert received == [b"payload"]


def _notification(method_id: int, payload: bytes) -> SOMEIPHeader:
    return SOMEIPHeader(
        service_id=0x4466,
        method_id=method_id,
        client_id=0,
        session_id=1,
        interface_version=1,
        message_type=SOMEIPMessageType.NOTIFICATION,
        payload=payload,
    )

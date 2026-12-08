"""Declarative @Service + SOME/IP eventgroup example (no sockets)."""

from __future__ import annotations

import asyncio

import pytest

from examples.someip_declarative_eventgroup import publisher as pub_module
from examples.someip_declarative_eventgroup import subscriber as sub_module
from examples.someip_declarative_eventgroup.contract import (
    EVENTGROUP_ID,
    METHOD_GET_STATUS,
    PUBLISHER_PORT,
    SERVICE_ID,
    SERVICE_NAME,
    STATUS_EVENT_ID,
    StatusContract,
    StatusReport,
)
from tinysoa.core.errors import ValidationError


class FakeTransport:
    def __init__(self) -> None:
        self.notifications: list[tuple[int, dict[int, bytes], list[int]]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def register_method(self, name, handler) -> None:
        return None

    def register_eventgroup(self, eventgroup_id) -> None:
        return None

    async def notify_events(self, eventgroup_id, values, *, events=None) -> None:
        self.notifications.append(
            (eventgroup_id, dict(values), list(events) if events is not None else [])
        )

    async def subscribe_eventgroup(self, eventgroup_id, handler) -> None:
        return None

    async def unsubscribe_eventgroup(self, eventgroup_id) -> None:
        return None


def test_status_report_round_trip() -> None:
    report = StatusReport("ready-1", 1, timestamp_ms=123)

    decoded = StatusReport.from_bytes(report.to_bytes())

    assert decoded == report


def test_status_report_rejects_bad_payload() -> None:
    with pytest.raises(ValidationError):
        StatusReport("", 1)
    with pytest.raises(ValidationError):
        StatusReport("ready", -1)
    with pytest.raises(ValidationError):
        StatusReport.from_bytes(b"not-json")
    with pytest.raises(ValidationError):
        StatusReport.from_bytes(b'{"level": 1}')


def test_descriptor_matches_contract() -> None:
    contract = StatusContract.service_descriptor()
    publisher = pub_module.StatusPublisher.service_descriptor()
    metadata = pub_module.StatusPublisher.service_metadata()

    assert contract.id == publisher.id == SERVICE_ID
    assert contract.name == publisher.name == SERVICE_NAME
    assert {event.name: event.id for event in contract.events} == {
        "status": STATUS_EVENT_ID
    }
    assert {method.name: method.id for method in publisher.methods} == {
        "get_status": METHOD_GET_STATUS
    }
    assert list(metadata.eventgroups) == ["status"]
    assert metadata.eventgroups["status"].id == EVENTGROUP_ID


async def test_publisher_publish_delegates_to_transport() -> None:
    metadata = pub_module.StatusPublisher.service_metadata()
    transport = FakeTransport()
    metadata.transport = transport
    instance = pub_module.StatusPublisher()
    try:
        report = await instance.publish(seq=2)

        assert report.state == "ready-2"
        assert transport.notifications == [
            (EVENTGROUP_ID, {STATUS_EVENT_ID: report.to_bytes()}, [STATUS_EVENT_ID])
        ]
        assert instance.status.values[STATUS_EVENT_ID] == report.to_bytes()
    finally:
        metadata.transport = None


async def test_subscriber_on_status_updates_state() -> None:
    instance = sub_module.StatusSubscriber(want=2)
    first = StatusReport("ready-1", 1)
    second = StatusReport("ready-2", 2)

    await instance.on_status(STATUS_EVENT_ID, first.to_bytes())
    assert not instance._done.is_set()

    await instance.on_status(STATUS_EVENT_ID, second.to_bytes())
    assert instance._done.is_set()
    assert [report.state for _, report in instance.received] == [
        "ready-1",
        "ready-2",
    ]
    assert await instance.wait(0.01) is True


async def test_subscriber_wait_times_out() -> None:
    instance = sub_module.StatusSubscriber(want=1)

    assert await instance.wait(0.01) is False


def test_cli_defaults() -> None:
    publisher_args = pub_module.parse_args([])
    subscriber_args = sub_module.parse_args([])

    assert publisher_args.port == PUBLISHER_PORT
    assert publisher_args.count == 20
    assert publisher_args.interval == 1.0
    assert subscriber_args.want == 3
    assert subscriber_args.timeout == 40.0


def test_main_rejects_non_positive_count(monkeypatch) -> None:
    monkeypatch.setattr(
        pub_module,
        "parse_args",
        lambda argv=None: type(
            "Args",
            (),
            {
                "host": "127.0.0.1",
                "port": PUBLISHER_PORT,
                "count": 0,
                "interval": 1.0,
                "log_level": "INFO",
            },
        )(),
    )

    assert asyncio.run(pub_module.main([])) == 2

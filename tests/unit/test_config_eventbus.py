"""The ``eventbus`` config section: schema, validation, and env mapping."""

from __future__ import annotations

import json

import pytest

from tinysoa.config import (
    Config,
    ConfigLoader,
    EventBusKind,
    create_event_bus_from_config,
)
from tinysoa.core.errors import ValidationError
from tinysoa.eventbus import InMemoryEventBus, TCPEventBus


def test_default_eventbus_is_inmemory() -> None:
    config = Config()
    config.validate()

    assert config.eventbus.kind == "inmemory"
    assert config.eventbus.to_event_bus_config().kind is EventBusKind.INMEMORY


def test_eventbus_tcp_options_and_roundtrip() -> None:
    config = Config.from_dict(
        {
            "eventbus": {
                "kind": "tcp",
                "options": {"host": "127.0.0.1", "port": 19000},
            }
        }
    )
    config.validate()

    bus_config = config.eventbus.to_event_bus_config()
    assert bus_config.kind is EventBusKind.TCP
    assert bus_config.option_str("host", "") == "127.0.0.1"
    assert bus_config.option_int("port", 0) == 19000

    payload = config.to_dict()
    assert payload["eventbus"]["kind"] == "tcp"
    assert Config.from_dict(payload).to_dict() == payload


def test_someip_requires_bindings() -> None:
    with pytest.raises(ValidationError, match="requires at least one binding"):
        Config.from_dict({"eventbus": {"kind": "someip"}})


def test_someip_bindings_and_duplicate_topics() -> None:
    config = Config.from_dict(
        {
            "eventbus": {
                "kind": "someip",
                "bindings": [
                    {
                        "topic": "sensor.temperature",
                        "options": {
                            "service_id": 0x1001,
                            "instance_id": 1,
                            "eventgroup_id": 1,
                            "event_id": 1,
                        },
                    }
                ],
            }
        }
    )
    config.validate()

    bus_config = config.eventbus.to_event_bus_config()
    assert bus_config.kind is EventBusKind.SOMEIP
    assert bus_config.bindings[0].topic == "sensor.temperature"

    with pytest.raises(ValidationError, match="duplicate topic"):
        Config.from_dict(
            {
                "eventbus": {
                    "kind": "inmemory",
                    "bindings": [
                        {"topic": "same.topic"},
                        {"topic": "same.topic"},
                    ],
                }
            }
        )


def test_eventbus_rejects_transport_invalid_options() -> None:
    with pytest.raises(ValidationError):
        Config.from_dict({"eventbus": {"kind": "tcp", "options": {"port": 0}}})

    with pytest.raises(ValidationError):
        Config.from_dict(
            {
                "eventbus": {
                    "kind": "someip",
                    "bindings": [{"topic": "missing.ids"}],
                }
            }
        )


def test_eventbus_rejects_unknown_kind_and_field() -> None:
    with pytest.raises(ValidationError, match="Invalid eventbus.kind"):
        Config.from_dict({"eventbus": {"kind": "quic"}})

    with pytest.raises(ValidationError, match="Unknown eventbus field"):
        Config.from_dict({"eventbus": {"bogus": 1}})


def test_eventbus_env_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    prefix = "TINYSOA_EVBUS_TEST_"
    monkeypatch.setenv(prefix + "EVENTBUS_KIND", "tcp")
    monkeypatch.setenv(prefix + "EVENTBUS_OPTIONS__HOST", "127.0.0.1")
    monkeypatch.setenv(prefix + "EVENTBUS_OPTIONS__PORT", "19001")
    monkeypatch.setenv(prefix + "EVENTBUS_OPTIONS__MAX_INFLIGHT_PUBLISHES", "1")
    monkeypatch.setenv(
        prefix + "EVENTBUS_BINDINGS",
        json.dumps([{"topic": "demo.topic", "options": {"service_id": 1}}]),
    )

    config = ConfigLoader().load(env_prefix=prefix)

    assert config.eventbus.kind == "tcp"
    assert config.eventbus.options == {
        "host": "127.0.0.1",
        "port": 19001,
        "max_inflight_publishes": 1,
    }
    assert config.eventbus.bindings[0].topic == "demo.topic"
    assert config.eventbus.to_event_bus_config().kind is EventBusKind.TCP


def test_factory_from_root_config_selects_bus() -> None:
    memory = Config()
    assert isinstance(create_event_bus_from_config(memory), InMemoryEventBus)

    tcp = Config.from_dict({"eventbus": {"kind": "tcp"}})
    assert isinstance(create_event_bus_from_config(tcp), TCPEventBus)

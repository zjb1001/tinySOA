"""Signal → message contract and declarative SOME/IP signal service."""

from __future__ import annotations

import pytest

from examples.someip_method_signal_message import client as signal_client
from examples.someip_method_signal_message import server as signal_server
from examples.someip_method_signal_message.signal_contract import (
    CLIENT_PORT,
    METHODS,
    SCHEMA_VERSION,
    SERVER_PORT,
    SERVICE_ID,
    DeclarativeServiceClient,
    SignalIngestContract,
    SignalMessage,
    SignalReading,
    decode_signal_message,
    encode_signal_message,
    server_config,
)
from tinysoa.core.errors import NotFoundError, ValidationError


def test_signal_message_round_trip() -> None:
    reading = SignalReading("vehicle_speed", 42.5, "km/h")
    message = encode_signal_message(reading, "speed-sensor")

    payload = message.to_payload()
    decoded = decode_signal_message(payload)

    assert decoded.message_id == message.message_id
    assert decoded.source == "speed-sensor"
    assert decoded.signal == reading
    assert payload["schema_version"] == SCHEMA_VERSION


def test_signal_message_rejects_bad_payloads() -> None:
    reading = SignalReading("battery_temp", 31.2, "degC")
    message = encode_signal_message(reading, "bms")
    payload = message.to_payload()

    with pytest.raises(ValidationError):
        SignalMessage.from_payload({**payload, "schema_version": 2})
    with pytest.raises(ValidationError):
        SignalMessage.from_payload({k: v for k, v in payload.items() if k != "signal"})
    with pytest.raises(ValidationError):
        SignalReading("bad_quality", 1.0, "state", quality="unknown")


def test_descriptor_matches_contract() -> None:
    contract = SignalIngestContract.service_descriptor()
    server = signal_server.SignalIngestService.service_descriptor()

    assert contract.id == server.id == SERVICE_ID
    assert contract.name == server.name == "signal_ingest"
    assert {method.name: method.id for method in contract.methods} == METHODS
    assert {method.name: method.id for method in server.methods} == METHODS


def test_client_proxy_is_generated_from_contract() -> None:
    client = DeclarativeServiceClient(SignalIngestContract)
    server = server_config(
        signal_server.SignalIngestService.service_descriptor(), SERVER_PORT
    )

    assert client.method_names == ("ingest_signal", "get_last_signal")
    assert callable(client.ingest_signal)
    assert callable(client.get_last_signal)
    assert client.binding.service_id == server.service_id == SERVICE_ID
    assert dict(client.binding.methods) == dict(server.methods) == METHODS
    assert "service_id=0x5555" in client.describe()
    assert "instance_id=0x0001" in client.describe()


async def test_ingest_and_query_handlers() -> None:
    service = signal_server.SignalIngestService()
    reading = SignalReading("door_state", 1.0, "state")
    message = encode_signal_message(reading, "bcm")

    ack = await service.ingest_signal(message.to_payload())

    assert ack["accepted"] is True
    assert ack["message_id"] == message.message_id
    assert ack["signal"] == "door_state"
    assert ack["value"] == 1.0

    result = await service.get_last_signal({"name": "door_state"})
    assert result["signal"] == "door_state"
    assert result["value"] == 1.0
    assert result["source"] == "bcm"

    with pytest.raises(NotFoundError):
        await service.get_last_signal({"name": "missing"})


def test_cli_defaults_and_samples() -> None:
    server_args = signal_server.parse_args([])
    client_args = signal_client.parse_args([])

    assert server_args.port == SERVER_PORT
    assert client_args.port == CLIENT_PORT
    assert [reading.name for reading, _ in signal_client.build_samples()] == [
        "vehicle_speed",
        "battery_temp",
        "door_state",
    ]

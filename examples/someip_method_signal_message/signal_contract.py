"""Signal → message contract for the SOME/IP signal ingest example.

A raw vehicle *signal* (speed, temperature, door state, ...) is wrapped in a
message envelope before it crosses the SOME/IP method boundary:

    SignalReading ──encode──► SignalMessage ──to_payload──► JSON dict
                  ◄─decode──  SignalMessage ◄─from_payload─ JSON dict

The envelope carries the carrier-independent facts (message id, schema
version, producer source); the signal carries the measurement and quality.
"""

from __future__ import annotations

import functools
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict

from tinysoa import Service, rpc
from tinysoa.core.errors import ValidationError
from tinysoa.core.model import Service as ServiceModel
from tinysoa.eventbus import SomeIPService, SomeIPServiceBinding

LOCAL_IP = "127.0.0.1"
SERVER_PORT = 30990
CLIENT_PORT = 31000

# Client ↔ server association key.  There is no hardcoded server URL: the
# server advertises (SERVICE_ID, INSTANCE_ID) through SOME/IP SD, and the
# client watches for the same pair.  Method ids in METHODS are part of the
# same contract.
SERVICE_NAME = "signal_ingest"
SERVICE_ID = 0x5555
INSTANCE_ID = 0x0001
MAJOR_VERSION = 1
MINOR_VERSION = 0
SCHEMA_VERSION = 1

METHODS = {
    "ingest_signal": 0x0001,
    "get_last_signal": 0x0002,
}

_ALLOWED_QUALITY = frozenset({"good", "uncertain", "bad"})


@dataclass(frozen=True)
class SignalReading:
    """One raw signal sample."""

    name: str
    value: float
    unit: str
    quality: str = "good"
    timestamp_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValidationError("SignalReading.name must be non-empty")
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)):
            raise ValidationError("SignalReading.value must be numeric")
        if not isinstance(self.unit, str) or not self.unit:
            raise ValidationError("SignalReading.unit must be non-empty")
        if self.quality not in _ALLOWED_QUALITY:
            raise ValidationError(
                f"SignalReading.quality must be one of {sorted(_ALLOWED_QUALITY)}"
            )
        if not isinstance(self.timestamp_ms, int) or self.timestamp_ms < 0:
            raise ValidationError("SignalReading.timestamp_ms must be >= 0")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "unit": self.unit,
            "quality": self.quality,
            "timestamp_ms": self.timestamp_ms,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SignalReading":
        if not isinstance(data, dict):
            raise ValidationError("signal payload must be an object")
        missing = [key for key in ("name", "value", "unit") if key not in data]
        if missing:
            raise ValidationError(f"signal payload missing fields: {missing}")
        return cls(
            name=data["name"],
            value=data["value"],
            unit=data["unit"],
            quality=data.get("quality", "good"),
            timestamp_ms=data.get("timestamp_ms", int(time.time() * 1000)),
        )


@dataclass(frozen=True)
class SignalMessage:
    """Envelope that carries a SignalReading across a SOME/IP method call."""

    message_id: str
    source: str
    signal: SignalReading
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.message_id, str) or not self.message_id:
            raise ValidationError("SignalMessage.message_id must be non-empty")
        if not isinstance(self.source, str) or not self.source:
            raise ValidationError("SignalMessage.source must be non-empty")
        if not isinstance(self.signal, SignalReading):
            raise ValidationError("SignalMessage.signal must be a SignalReading")
        if self.schema_version != SCHEMA_VERSION:
            raise ValidationError(
                f"unsupported schema_version {self.schema_version!r}; "
                f"expected {SCHEMA_VERSION}"
            )

    def to_payload(self) -> Dict[str, Any]:
        return {
            "message_id": self.message_id,
            "schema_version": self.schema_version,
            "source": self.source,
            "signal": self.signal.to_dict(),
        }

    @classmethod
    def from_payload(cls, payload: Dict[str, Any]) -> "SignalMessage":
        if not isinstance(payload, dict):
            raise ValidationError("message payload must be an object")
        schema_version = payload.get("schema_version")
        if schema_version != SCHEMA_VERSION:
            raise ValidationError(
                f"unsupported schema_version {schema_version!r}; "
                f"expected {SCHEMA_VERSION}"
            )
        message_id = payload.get("message_id")
        source = payload.get("source")
        signal_data = payload.get("signal")
        if not isinstance(message_id, str) or not message_id:
            raise ValidationError("message payload requires message_id")
        if not isinstance(source, str) or not source:
            raise ValidationError("message payload requires source")
        if not isinstance(signal_data, dict):
            raise ValidationError("message payload requires a signal object")
        return cls(
            message_id=message_id,
            source=source,
            signal=SignalReading.from_dict(signal_data),
            schema_version=schema_version,
        )


def encode_signal_message(reading: SignalReading, source: str) -> SignalMessage:
    """Wrap one raw signal sample into a message envelope."""
    return SignalMessage(
        message_id=str(uuid.uuid4()),
        source=source,
        signal=reading,
    )


def decode_signal_message(payload: Dict[str, Any]) -> SignalMessage:
    """Decode a SOME/IP method payload back into a message envelope."""
    return SignalMessage.from_payload(payload)


@Service(
    service_id=SERVICE_ID,
    name=SERVICE_NAME,
    version=(MAJOR_VERSION, MINOR_VERSION),
)
class SignalIngestContract:
    """Shared declarative contract: method names and ids come from ``@rpc``."""

    @rpc(method_id=METHODS["ingest_signal"])
    async def ingest_signal(self, payload: dict) -> dict:
        raise NotImplementedError

    @rpc(method_id=METHODS["get_last_signal"])
    async def get_last_signal(self, payload: dict) -> dict:
        raise NotImplementedError


class DeclarativeServiceClient:
    """Client proxy generated from a declarative ``@Service`` contract.

    The method names, method ids and service identity all come from
    ``contract.service_descriptor()``; the proxy only supplies the SOME/IP
    protocol adapter used to carry the request.
    """

    _RESERVED = frozenset({"start", "stop", "binding", "method_names", "descriptor"})

    def __init__(
        self,
        contract: type,
        *,
        local_ip: str = LOCAL_IP,
        local_port: int = CLIENT_PORT,
        timeout: float = 5.0,
    ) -> None:
        descriptor = contract.service_descriptor()
        methods = {method.name: method.id for method in descriptor.methods}
        if not methods:
            raise ValidationError("contract has no @rpc methods")
        collision = self._RESERVED & set(methods)
        if collision:
            raise ValidationError(
                f"contract method names collide with client API: {sorted(collision)}"
            )

        self.descriptor = descriptor
        self.method_names = tuple(methods)
        # The binding carries the association key the client will look for in
        # SD Offers.  server_port is only the expected advertisement; the
        # actual address comes from the discovered Offer.
        binding = SomeIPServiceBinding(
            name=descriptor.name,
            service_id=descriptor.id,
            instance_id=INSTANCE_ID,
            methods=methods,
            major_version=MAJOR_VERSION,
            minor_version=MINOR_VERSION,
            local_ip=local_ip,
            local_port=local_port,
            server_port=SERVER_PORT,
            timeout=timeout,
        )
        self._someip_service = SomeIPService(
            binding, local_ip=local_ip, is_publisher=False
        )
        for name in self.method_names:
            setattr(self, name, functools.partial(self._invoke, name))

    @property
    def binding(self) -> SomeIPServiceBinding:
        return self._someip_service.binding

    def describe(self) -> str:
        """Human-readable association key for logs and diagnostics."""
        methods = ", ".join(
            f"{name}=0x{method_id:04x}"
            for name, method_id in self.binding.methods.items()
        )
        return (
            f"{self.descriptor.name} "
            f"service_id=0x{self.binding.service_id:04x} "
            f"instance_id=0x{self.binding.instance_id:04x} "
            f"methods=[{methods}] "
            f"server_port={self.binding.server_port} "
            f"local_port={self.binding.local_port}"
        )

    def __repr__(self) -> str:
        return f"DeclarativeServiceClient({self.describe()})"

    async def start(self) -> None:
        await self._someip_service.start()

    async def stop(self) -> None:
        await self._someip_service.stop()

    async def _invoke(self, method: str, payload: dict) -> dict:
        response = await self._someip_service.invoke(method, payload)
        return response.payload


def server_config(
    descriptor: ServiceModel, server_port: int = SERVER_PORT
) -> SomeIPServiceBinding:
    """Derive the SOME/IP binding from the declarative service descriptor."""
    methods = {method.name: method.id for method in descriptor.methods}
    if not methods:
        raise ValidationError("declarative service has no @rpc methods")
    return SomeIPServiceBinding(
        name=descriptor.name,
        service_id=descriptor.id,
        instance_id=INSTANCE_ID,
        methods=methods,
        major_version=MAJOR_VERSION,
        minor_version=MINOR_VERSION,
        local_ip=LOCAL_IP,
        server_port=server_port,
    )

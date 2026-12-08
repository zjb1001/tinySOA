"""Contract for the declarative SOME/IP eventgroup example.

The service declares one eventgroup (``status``) and one METHOD at the class
level.  ``start(bind=...)`` turns those declarations into a ``SomeIPService``:
publishers announce the eventgroup through SD, subscribers bind
``on_status(event_id, payload)`` to it.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict

from tinysoa import Service, eventgroup, rpc
from tinysoa.core.errors import ValidationError
from tinysoa.core.model import Event

LOCAL_IP = "127.0.0.1"
PUBLISHER_PORT = 30995

SERVICE_NAME = "declarative_status"
SERVICE_ID = 0x5656
INSTANCE_ID = 0x0001
MAJOR_VERSION = 1
MINOR_VERSION = 0

EVENTGROUP_ID = 0x0001
STATUS_EVENT_ID = 0x0001
METHOD_GET_STATUS = 0x0001


@dataclass(frozen=True)
class StatusReport:
    """Payload carried inside the ``status`` event."""

    state: str
    level: int
    timestamp_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    def __post_init__(self) -> None:
        if not isinstance(self.state, str) or not self.state:
            raise ValidationError("StatusReport.state must be non-empty")
        if isinstance(self.level, bool) or not isinstance(self.level, int):
            raise ValidationError("StatusReport.level must be an int")
        if self.level < 0:
            raise ValidationError("StatusReport.level must be >= 0")
        if not isinstance(self.timestamp_ms, int) or self.timestamp_ms < 0:
            raise ValidationError("StatusReport.timestamp_ms must be >= 0")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "state": self.state,
            "level": self.level,
            "timestamp_ms": self.timestamp_ms,
        }

    def to_bytes(self) -> bytes:
        return json.dumps(self.to_dict()).encode("utf-8")

    @classmethod
    def from_bytes(cls, payload: bytes) -> "StatusReport":
        if not isinstance(payload, (bytes, bytearray)):
            raise ValidationError("status payload must be bytes")
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("status payload is not valid JSON") from exc
        if not isinstance(data, dict):
            raise ValidationError("status payload must be an object")
        try:
            return cls(
                state=data["state"],
                level=data["level"],
                timestamp_ms=data.get("timestamp_ms", int(time.time() * 1000)),
            )
        except KeyError as exc:
            raise ValidationError(
                f"status payload missing field: {exc.args[0]}"
            ) from exc


@Service(
    service_id=SERVICE_ID,
    name=SERVICE_NAME,
    version=(MAJOR_VERSION, MINOR_VERSION),
    instance_id=INSTANCE_ID,
)
class StatusContract:
    """Shared declarative contract: eventgroup id and METHOD id."""

    status = eventgroup(id=EVENTGROUP_ID, events=[Event("status", STATUS_EVENT_ID)])

    @rpc(method_id=METHOD_GET_STATUS)
    async def get_status(self, payload: dict) -> dict:
        raise NotImplementedError

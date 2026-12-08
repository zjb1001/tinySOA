"""Optional in-process TCP broker for broker-topology validation.

This is app-side test infrastructure, not business logic: the same services run
unchanged whether the configured bus is InMemory or TCP.  When
``custom.eventbus.auto_start_broker`` is true and ``kind`` is ``tcp``, the app
starts a ``TCPEventBusBroker`` before connecting its client bus and stops it on
shutdown.  Production deployments should use an external broker.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Mapping, Optional

from tinysoa.config import Config, EventBusConfig, EventBusKind
from tinysoa.core.errors import ValidationError
from tinysoa.eventbus import TCPEventBusBroker


@dataclass
class BrokerHandle:
    """Owns one in-process TCP broker lifecycle."""

    broker: TCPEventBusBroker
    host: str
    port: int

    async def stop(self) -> None:
        await asyncio.to_thread(self.broker.stop)


def maybe_start_broker(
    config: Config, bus_config: EventBusConfig
) -> Optional[BrokerHandle]:
    """Start a TCP broker when the app config explicitly asks for one."""
    if bus_config.kind is not EventBusKind.TCP:
        return None

    raw = config.custom.get("eventbus", {})
    if not isinstance(raw, Mapping):
        raise ValidationError("custom.eventbus must be a mapping")
    auto_start = raw.get("auto_start_broker", False)
    if not isinstance(auto_start, bool):
        raise ValidationError("custom.eventbus.auto_start_broker must be a boolean")
    if not auto_start:
        return None

    host = bus_config.option_str("host", "127.0.0.1")
    port = bus_config.option_int("port", 8765, minimum=1, maximum=65535)
    broker = TCPEventBusBroker(host=host, port=port)
    broker.start()
    return BrokerHandle(broker=broker, host=host, port=port)

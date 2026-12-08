"""Notification service: a pure EventBus subscriber.

The runtime registers ``on_order_confirmed`` / ``on_order_rejected`` through the
``bus.subscriber()`` facade; this service never touches the bus itself, which is
exactly the layering the facade is meant to enable.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from app.common.constants import SERVICE_ID_NOTIFICATION
from tinysoa import Service
from tinysoa.eventbus import EventMessage

logger = logging.getLogger(__name__)


@Service(service_id=SERVICE_ID_NOTIFICATION, name="NotificationService", version=(1, 0))
class NotificationService:
    """Collects order events; a real app would email/SMS here instead."""

    def __init__(self) -> None:
        self.notifications: List[Dict[str, Any]] = []

    async def on_order_confirmed(self, message: EventMessage) -> None:
        self._record(message)

    async def on_order_rejected(self, message: EventMessage) -> None:
        self._record(message)

    def _record(self, message: EventMessage) -> None:
        entry = {
            "topic": message.topic,
            "order_id": message.payload.get("order_id"),
            "status": message.payload.get("status"),
        }
        self.notifications.append(entry)
        logger.info(
            "notification: %s -> %s",
            entry["order_id"],
            entry["status"],
        )

    async def on_start(self) -> None:
        logger.info("NotificationService ready")

    async def on_stop(self) -> None:
        logger.info(
            "NotificationService stopped after %d notification(s)",
            len(self.notifications),
        )

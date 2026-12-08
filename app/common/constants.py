"""Service identities and business event topics for TinyMart."""

from __future__ import annotations

SERVICE_ID_INVENTORY = 0x2001
SERVICE_ID_PAYMENT = 0x2002
SERVICE_ID_ORDER = 0x2003
SERVICE_ID_NOTIFICATION = 0x2004

ORDER_CONFIRMED_TOPIC = "order.confirmed"
ORDER_REJECTED_TOPIC = "order.rejected"

ORDER_TOPICS = (ORDER_CONFIRMED_TOPIC, ORDER_REJECTED_TOPIC)

SERVICE_NAMES = {
    SERVICE_ID_INVENTORY: "InventoryService",
    SERVICE_ID_PAYMENT: "PaymentService",
    SERVICE_ID_ORDER: "OrderService",
    SERVICE_ID_NOTIFICATION: "NotificationService",
}

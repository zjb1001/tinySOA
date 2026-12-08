"""Inventory service: reserve and release stock.

Business rejections (unknown SKU, bad quantity, out of stock) are *results*, not
exceptions.  That keeps them out of ServiceProxy's retry and circuit-breaker
paths, which would otherwise treat every rejection as an infrastructure fault.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Mapping

from app.common.constants import SERVICE_ID_INVENTORY
from app.common.settings import CatalogItem
from tinysoa import Service, rpc

logger = logging.getLogger(__name__)


@Service(service_id=SERVICE_ID_INVENTORY, name="InventoryService", version=(1, 0))
class InventoryService:
    """In-memory stock ledger with idempotent compensation."""

    def __init__(self, catalog: Mapping[str, CatalogItem]) -> None:
        self._catalog = dict(catalog)
        self._stock: Dict[str, int] = {
            sku: item.stock for sku, item in self._catalog.items()
        }
        self._reservations: Dict[str, Dict[str, Any]] = {}

    @rpc(method_id=0x0001)
    async def reserve(self, order_id: str, sku: str, quantity: int) -> Dict[str, Any]:
        """Reserve ``quantity`` units for ``order_id``, or explain why not."""
        if not isinstance(order_id, str) or not order_id:
            return {"ok": False, "reason": "invalid_order_id"}
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            return {"ok": False, "reason": "invalid_quantity"}

        existing = self._reservations.get(order_id)
        if existing is not None:
            return {
                "ok": False,
                "reason": "duplicate_order",
                "order_id": order_id,
                "sku": existing["sku"],
                "quantity": existing["quantity"],
            }

        item = self._catalog.get(sku)
        if item is None:
            return {"ok": False, "reason": "unknown_sku", "sku": sku}

        available = self._stock[sku]
        if available < quantity:
            return {
                "ok": False,
                "reason": "out_of_stock",
                "sku": sku,
                "requested": quantity,
                "available": available,
            }

        self._stock[sku] = available - quantity
        self._reservations[order_id] = {
            "sku": sku,
            "quantity": quantity,
            "unit_price_cents": item.price_cents,
        }
        return {
            "ok": True,
            "order_id": order_id,
            "sku": sku,
            "quantity": quantity,
            "remaining": self._stock[sku],
            "unit_price_cents": item.price_cents,
            "total_cents": item.price_cents * quantity,
        }

    @rpc(method_id=0x0002)
    async def release(self, order_id: str) -> Dict[str, Any]:
        """Undo the reservation for ``order_id`` (idempotent)."""
        reservation = self._reservations.pop(order_id, None)
        if reservation is None:
            return {"ok": True, "released": False, "order_id": order_id}

        sku = reservation["sku"]
        self._stock[sku] += reservation["quantity"]
        return {
            "ok": True,
            "released": True,
            "order_id": order_id,
            "sku": sku,
            "quantity": reservation["quantity"],
            "remaining": self._stock[sku],
        }

    def snapshot(self) -> Dict[str, int]:
        """Return current stock levels (read-only view for the demo summary)."""
        return dict(self._stock)

    async def on_start(self) -> None:
        logger.info("InventoryService ready with %d SKU(s)", len(self._catalog))

    async def on_stop(self) -> None:
        logger.info("InventoryService stopped")

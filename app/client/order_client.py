"""Client-side facade for the order service.

The client owns a :class:`~tinysoa.runtime.ServiceProxy`, so retry/timeout/
circuit-breaker/interceptor composition lives in one place.  It takes an already
built invoker and proxy config instead of constructing transport itself.
"""

from __future__ import annotations

from typing import Any, Dict

from app.services.orders import OrderService
from tinysoa.api.service_api import ServiceInvoker
from tinysoa.core.errors import ValidationError
from tinysoa.runtime import ServiceProxy, ServiceProxyConfig


class OrderClient:
    """Typed-enough wrapper around the order service proxy."""

    def __init__(self, invoker: ServiceInvoker, config: ServiceProxyConfig) -> None:
        self._proxy = ServiceProxy(OrderService.service_descriptor(), invoker, config)

    @property
    def proxy(self) -> ServiceProxy:
        return self._proxy

    async def place_order(
        self, order_id: str, sku: str, quantity: int
    ) -> Dict[str, Any]:
        """Place one order and return the service's result payload."""
        response = await self._proxy.call(
            "place_order",
            {"order_id": order_id, "sku": sku, "quantity": quantity},
        )
        payload = response.payload
        if not isinstance(payload, dict):
            raise ValidationError("OrderService.place_order must return a mapping")
        return payload

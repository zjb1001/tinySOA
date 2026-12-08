"""Order orchestration: reserve inventory, charge payment, compensate on failure.

Two ServiceProxy clients are injected by the runtime, so this class never builds
transport or policy objects itself.  ``place_order`` is intentionally not
idempotent for the outer caller: the outer client is configured with one attempt
while only the payment call is retried.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional

from app.common.constants import (
    ORDER_CONFIRMED_TOPIC,
    ORDER_REJECTED_TOPIC,
    SERVICE_ID_INVENTORY,
    SERVICE_ID_ORDER,
    SERVICE_ID_PAYMENT,
)
from app.common.errors import TransientPaymentError
from tinysoa import Service, rpc
from tinysoa.core.model import Event, ServiceDependency
from tinysoa.policies.circuit_breaker import CircuitOpenError
from tinysoa.policies.timeout import TimeoutError as PolicyTimeoutError
from tinysoa.runtime import ServiceProxy

logger = logging.getLogger(__name__)

EmitCallback = Callable[[str, Mapping[str, Any]], Awaitable[None]]


def _cause_chain(error: BaseException) -> list[BaseException]:
    """Return ``error`` and its ``__cause__`` chain, deepest last."""
    chain: list[BaseException] = []
    current: Optional[BaseException] = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        chain.append(current)
        seen.add(id(current))
        current = current.__cause__
    return chain


def _classify_failure(error: BaseException) -> tuple[str, BaseException]:
    """Map a (possibly wrapped) failure to a business reason + useful instance.

    ``RetryPolicy`` wraps every terminal failure in ``RetryError``, and
    ``TimeoutPolicy`` chains the asyncio timeout underneath.  Searching the
    whole chain avoids losing the original type (a DX rough edge noted in
    app/README.md).
    """
    chain = _cause_chain(error)
    candidates = (
        (PolicyTimeoutError, "timeout"),
        (TransientPaymentError, "payment_transient"),
        (CircuitOpenError, "circuit_open"),
    )
    for kind, reason in candidates:
        for item in chain:
            if isinstance(item, kind):
                return reason, item
    return "payment_error", chain[-1]


@Service(
    service_id=SERVICE_ID_ORDER,
    name="OrderService",
    version=(1, 0),
    events=[Event("order_confirmed", 1), Event("order_rejected", 2)],
    dependencies=[
        ServiceDependency(SERVICE_ID_INVENTORY),
        ServiceDependency(SERVICE_ID_PAYMENT),
    ],
)
class OrderService:
    """Business orchestration with explicit compensation."""

    def __init__(
        self,
        inventory: ServiceProxy,
        payment: ServiceProxy,
        emit: EmitCallback,
    ) -> None:
        self._inventory = inventory
        self._payment = payment
        self._emit = emit

    @rpc(method_id=0x0001)
    async def place_order(
        self, order_id: str, sku: str, quantity: int
    ) -> Dict[str, Any]:
        """Place one order and return a confirmed/rejected result."""
        if not isinstance(order_id, str) or not order_id:
            result = {
                "order_id": order_id,
                "status": "rejected",
                "reason": "invalid_order_id",
            }
            await self._publish(ORDER_REJECTED_TOPIC, result)
            return result

        reserved = False
        confirmed = False
        try:
            reservation = (
                await self._inventory.call(
                    "reserve",
                    {"order_id": order_id, "sku": sku, "quantity": quantity},
                )
            ).payload
            reservation_detail = (
                dict(reservation) if isinstance(reservation, Mapping) else {}
            )
            if not reservation_detail.get("ok"):
                result = {
                    "order_id": order_id,
                    "status": "rejected",
                    "reason": str(
                        reservation_detail.get("reason", "inventory_rejected")
                    ),
                    "detail": reservation_detail,
                }
                await self._publish(ORDER_REJECTED_TOPIC, result)
                return result
            reservation = reservation_detail
            reserved = True

            total_cents = int(reservation["total_cents"])
            try:
                charge_payload = (
                    await self._payment.call(
                        "charge",
                        {"order_id": order_id, "amount_cents": total_cents},
                    )
                ).payload
            except Exception as exc:  # noqa: BLE001 - classify the cause chain
                reason, failure = _classify_failure(exc)
                compensation = await asyncio.shield(self._release(order_id))
                reserved = False
                if reason == "payment_error":
                    # Unknown infrastructure failure: compensate, then let the
                    # CLI surface it as a runtime failure (exit 1), instead of
                    # pretending it was a business rejection.
                    raise
                result = {
                    "order_id": order_id,
                    "status": "rejected",
                    "reason": reason,
                    "error": str(failure),
                    "compensation": compensation,
                }
                await self._publish(ORDER_REJECTED_TOPIC, result)
                return result

            charge = dict(charge_payload) if isinstance(charge_payload, Mapping) else {}
            if not charge.get("ok"):
                compensation = await asyncio.shield(self._release(order_id))
                reserved = False
                result = {
                    "order_id": order_id,
                    "status": "rejected",
                    "reason": str(charge.get("reason", "payment_rejected")),
                    "compensation": compensation,
                }
                await self._publish(ORDER_REJECTED_TOPIC, result)
                return result

            confirmed = True
            result = {
                "order_id": order_id,
                "status": "confirmed",
                "sku": reservation["sku"],
                "quantity": reservation["quantity"],
                "total_cents": total_cents,
                "transaction_id": charge.get("transaction_id"),
                "payment_attempt": charge.get("attempt"),
            }
            await self._publish(ORDER_CONFIRMED_TOPIC, result)
            return result
        finally:
            # Cancellation (outer timeout / SIGINT) does not pass through the
            # ``except Exception`` branch, so compensate here as a last resort.
            # ``shield`` keeps the release alive while the cancellation
            # propagates to the caller.
            if reserved and not confirmed:
                compensation = await asyncio.shield(self._release(order_id))
                if not compensation.get("ok"):
                    logger.warning(
                        "cancellation compensation failed for %s: %s",
                        order_id,
                        compensation,
                    )

    async def _release(self, order_id: str) -> Dict[str, Any]:
        try:
            response = await self._inventory.call("release", {"order_id": order_id})
        except Exception as exc:  # noqa: BLE001 - compensation is best effort
            return {"ok": False, "error": str(exc)}
        payload = response.payload
        if not isinstance(payload, Mapping):
            return {"ok": False, "error": "invalid release response"}
        return dict(payload)

    async def _publish(self, topic: str, payload: Dict[str, Any]) -> None:
        """Publish a result event; a bus failure must not undo the order."""
        try:
            await self._emit(topic, payload)
        except Exception as exc:  # noqa: BLE001 - keep the business result
            logger.warning("event emission failed for %s: %s", topic, exc)
            payload["event_error"] = str(exc)

    async def on_start(self) -> None:
        logger.info("OrderService ready")

    async def on_stop(self) -> None:
        logger.info("OrderService stopped")

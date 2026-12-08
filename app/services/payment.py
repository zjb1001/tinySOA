"""Payment service with deterministic fault injection.

The first ``fail_first_attempts`` calls raise ``TransientPaymentError``; the
order-level client retries exactly that type.  ``latency_ms`` lets the demo
exercise the ServiceProxy timeout path without sleeping in production code.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List

from app.common.constants import SERVICE_ID_PAYMENT
from app.common.errors import TransientPaymentError
from app.common.settings import PaymentSettings
from tinysoa import Service, rpc

logger = logging.getLogger(__name__)


@Service(service_id=SERVICE_ID_PAYMENT, name="PaymentService", version=(1, 0))
class PaymentService:
    """A fake gateway that can fail transiently and charge for real-ish."""

    def __init__(self, settings: PaymentSettings) -> None:
        self._settings = settings
        self.attempts = 0
        self.charges: List[Dict[str, Any]] = []

    @rpc(method_id=0x0001)
    async def charge(self, order_id: str, amount_cents: int) -> Dict[str, Any]:
        """Charge ``amount_cents`` once, after any injected latency."""
        self.attempts += 1
        attempt = self.attempts

        if self._settings.latency_s:
            await asyncio.sleep(self._settings.latency_s)

        if attempt <= self._settings.fail_first_attempts:
            raise TransientPaymentError(
                f"payment gateway busy (attempt {attempt}); retry is safe"
            )
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
            return {"ok": False, "reason": "invalid_amount"}
        if amount_cents <= 0:
            return {"ok": False, "reason": "invalid_amount"}

        charge = {
            "ok": True,
            "order_id": order_id,
            "amount_cents": amount_cents,
            "transaction_id": f"tx-{order_id}",
            "attempt": attempt,
        }
        self.charges.append(charge)
        return charge

    def snapshot(self) -> Dict[str, int]:
        return {"attempts": self.attempts, "charges": len(self.charges)}

    async def on_start(self) -> None:
        logger.info("PaymentService ready (fault injection: %s)", self._settings)

    async def on_stop(self) -> None:
        logger.info("PaymentService stopped after %d attempt(s)", self.attempts)

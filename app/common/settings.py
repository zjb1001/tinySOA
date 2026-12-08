"""Typed views over ``Config.custom`` and the EventBus factory settings.

The framework's :class:`~tinysoa.config.schema.Config` has no ``eventbus``
section yet, so the app keeps its transport selection under ``custom.eventbus``
and validates it here.  This module is the single place that knows that
workaround; the rest of the app only sees typed values.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

from tinysoa.config import Config, EventBusConfig, EventBusKind, TopicBinding
from tinysoa.core.errors import ValidationError


@dataclass(frozen=True)
class CatalogItem:
    """One sellable SKU and its current stock."""

    price_cents: int
    stock: int


@dataclass(frozen=True)
class PaymentSettings:
    """Fault-injection knobs for the demo payment service.

    ``timeout_ms`` is optional: when omitted, the runtime derives an inner
    timeout from ``client.timeout_ms`` and the retry budget, then enlarges the
    outer order timeout so the inner call can fail and be compensated first.
    """

    fail_first_attempts: int = 0
    latency_ms: int = 0
    timeout_ms: Optional[int] = None

    @property
    def latency_s(self) -> float:
        return self.latency_ms / 1000.0


def _require_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValidationError(f"{name} must be a mapping")
    return value


def _require_non_negative_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError(f"{name} must be a non-negative integer")
    return value


def _require_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError(f"{name} must be a positive integer")
    return value


def catalog_from_config(config: Config) -> Dict[str, CatalogItem]:
    """Parse ``custom.catalog`` into immutable catalog entries."""
    raw = _require_mapping(config.custom.get("catalog"), "custom.catalog")
    if not raw:
        raise ValidationError("custom.catalog must define at least one SKU")

    catalog: Dict[str, CatalogItem] = {}
    for sku, item in raw.items():
        if not isinstance(sku, str) or not sku:
            raise ValidationError("custom.catalog keys must be non-empty strings")
        entry = _require_mapping(item, f"custom.catalog[{sku}]")
        price = _require_non_negative_int(
            entry.get("price_cents"), f"custom.catalog[{sku}].price_cents"
        )
        stock = _require_non_negative_int(
            entry.get("stock"), f"custom.catalog[{sku}].stock"
        )
        catalog[sku] = CatalogItem(price_cents=price, stock=stock)
    return catalog


def payment_settings_from_config(config: Config) -> PaymentSettings:
    """Parse ``custom.payment`` fault-injection settings.

    Only nested keys are read.  ``ConfigLoader`` maps environment variables to
    flat ``custom.<key>`` entries, which cannot express ``custom.payment.*``;
    honouring them here would let a flat env key override a CLI ``--payment-*``
    value and invert the documented precedence.  Use JSON/CLI overrides for
    these app-specific settings.
    """
    entry = dict(_require_mapping(config.custom.get("payment", {}), "custom.payment"))
    timeout_raw = entry.get("timeout_ms")
    timeout_ms = (
        None
        if timeout_raw is None
        else _require_positive_int(timeout_raw, "custom.payment.timeout_ms")
    )
    return PaymentSettings(
        fail_first_attempts=_require_non_negative_int(
            entry.get("fail_first_attempts", 0),
            "custom.payment.fail_first_attempts",
        ),
        latency_ms=_require_non_negative_int(
            entry.get("latency_ms", 0), "custom.payment.latency_ms"
        ),
        timeout_ms=timeout_ms,
    )


def event_bus_config_from(config: Config) -> EventBusConfig:
    """Translate ``custom.eventbus`` into the framework's ``EventBusConfig``.

    Accepted shape::

        "eventbus": {
          "kind": "inmemory" | "tcp" | "someip",
          "options": {"host": "127.0.0.1", "port": 8765},
          "bindings": [{"topic": "order.confirmed", "options": {...}}]
        }
    """
    raw = dict(_require_mapping(config.custom.get("eventbus", {}), "custom.eventbus"))
    kind_raw = raw.get("kind", EventBusKind.INMEMORY.value)
    try:
        kind = EventBusKind(str(kind_raw).lower())
    except ValueError as exc:
        raise ValidationError(f"Unknown custom.eventbus.kind: {kind_raw!r}") from exc

    bindings_raw = raw.get("bindings", ())
    if not isinstance(bindings_raw, (list, tuple)):
        raise ValidationError("custom.eventbus.bindings must be a list")

    bindings = []
    for index, entry in enumerate(bindings_raw):
        item = _require_mapping(entry, f"custom.eventbus.bindings[{index}]")
        topic = item.get("topic")
        if not isinstance(topic, str) or not topic:
            raise ValidationError(
                f"custom.eventbus.bindings[{index}].topic must be a non-empty string"
            )
        options = _require_mapping(
            item.get("options", {}),
            f"custom.eventbus.bindings[{index}].options",
        )
        bindings.append(TopicBinding(topic=topic, options=dict(options)))

    options = _require_mapping(raw.get("options", {}), "custom.eventbus.options")
    return EventBusConfig(
        kind=kind,
        bindings=tuple(bindings),
        options=dict(options),
    )
